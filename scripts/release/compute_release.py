#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.request

from generate_release_notes import BREAKING_RE, CC_SUBJECT_RE, build_entry, render_markdown


INITIAL_VERSION = "v0.1.0"
SEMVER_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
SHA_RE = re.compile(r"[0-9a-f]{40}")
MAIN = "refs/remotes/origin/main"
API = "https://api.github.com/"
RECORDS = ("build-record-aarch64-linux.md", "build-record-x86_64-linux.md")


def git(*args: str, check: bool = True) -> str:
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or "git command failed")
    return result.stdout.strip()


def api_get_json(url: str, token: str) -> tuple[object, str]:
    if not url.startswith(API):
        raise RuntimeError("unexpected GitHub API pagination URL")
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "repository-release-workflow",
    })
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response), response.headers.get("Link", "")


def api_items(path: str, token: str):
    url = API + path + "?per_page=100"
    seen = set()
    while url:
        if url in seen:
            raise RuntimeError("GitHub API returned a pagination loop")
        seen.add(url)
        page, links = api_get_json(url, token)
        if not isinstance(page, list) or any(not isinstance(item, dict) for item in page):
            raise RuntimeError("unexpected GitHub API list response")
        yield from page
        match = re.search(r'<([^>]+)>;\s*rel="next"', links)
        url = match.group(1) if match else ""


def merged_feature_pr(repo: str, sha: str, token: str) -> int | None:
    matches = []
    for pr in api_items(f"repos/{repo}/commits/{sha}/pulls", token):
        if (
            pr["merged_at"]
            and pr["base"]["repo"]["full_name"] == repo
            and pr["base"]["ref"] == "main"
            and pr["head"]["ref"].startswith("feature/")
            and pr["merge_commit_sha"] == sha
        ):
            number = pr["number"]
            if type(number) is not int or number < 1:
                raise RuntimeError("GitHub returned an invalid pull request number")
            matches.append(number)
    if len(matches) > 1:
        raise RuntimeError(f"multiple eligible pull requests for {sha}")
    return matches[0] if matches else None


def commit_entry(sha: str, message: str) -> dict[str, str]:
    message = message.strip()
    return {"sha": sha, "subject": message.split("\n", 1)[0], "message": message}


def fetch_pr_commits(repo: str, number: int, token: str) -> list[dict[str, str]]:
    path = f"repos/{repo}/pulls/{number}"
    pr, _ = api_get_json(API + path, token)
    count = pr["commits"]
    commits = [commit_entry(item["sha"], item["commit"]["message"])
               for item in api_items(path + "/commits", token)]
    if (
        type(count) is not int or count < 1 or len(commits) != count
        or len({entry["sha"] for entry in commits}) != count
    ):
        raise RuntimeError(f"incomplete commit list for PR #{number}")
    return commits


def pr_commits(repo: str, number: int, merge_sha: str, token: str) -> list[dict[str, str]]:
    try:
        return fetch_pr_commits(repo, number, token)
    except (RuntimeError, OSError, ValueError, KeyError, TypeError) as exc:
        parents = git("show", "-s", "--format=%P", merge_sha).split()
        if len(parents) != 2:
            raise RuntimeError(f"cannot recover the complete commit list for PR #{number}: {exc}") from exc
        shas = git("rev-list", "--reverse", f"{parents[0]}..{parents[1]}").splitlines()
        if not shas:
            raise RuntimeError(f"no commits in the two-parent merge for PR #{number}") from exc
        print(f"Using the two-parent merge history for PR #{number}: {exc}", file=sys.stderr)
        return [commit_entry(sha, git("show", "-s", "--format=%B", sha)) for sha in shas]


def latest_version_tag(ref: str) -> str:
    tags = git("tag", "--merged", ref, "--list", "v[0-9]*", "--sort=-version:refname").splitlines()
    return next((tag for tag in tags if SEMVER_RE.fullmatch(tag)), "")


def tag_commit(tag: str) -> str:
    return git("rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{}}", check=False)


def classify_release(commits: list[dict[str, str]]) -> str:
    kinds = set()
    for commit in commits:
        subject = CC_SUBJECT_RE.match(commit["subject"])
        if BREAKING_RE.search(commit["message"]) or (subject and subject["breaking"]):
            return "major"
        if subject:
            kinds.add(subject["type"].lower())
    if "feat" in kinds:
        return "minor"
    if kinds & {"fix", "hotfix"}:
        return "patch"
    return "none"


def next_tag(previous: str, kind: str) -> str:
    if not previous:
        return INITIAL_VERSION
    major, minor, patch = (int(part) for part in SEMVER_RE.fullmatch(previous).groups())
    if kind == "major":
        return f"v{major + 1}.0.0"
    if kind == "minor":
        return f"v{major}.{minor + 1}.0"
    return f"v{major}.{minor}.{patch + 1}"


def verify_revision(record: str, name: str, expected: str) -> None:
    fields = [line for line in record.splitlines() if line.startswith("Packaging revision ")]
    if not SHA_RE.fullmatch(expected) or fields != [f"Packaging revision `{expected}`"]:
        raise RuntimeError(f"{name} must contain exactly one Packaging revision line for {expected}")


def require_previous_release(repo: str, tag: str, token: str) -> None:
    if not tag:
        return
    try:
        release, _ = api_get_json(f"{API}repos/{repo}/releases/tags/{tag}", token)
        if release["draft"] or release["prerelease"] or not release["published_at"]:
            raise RuntimeError("the release is not published as a stable release")
        records = {asset["name"]: asset for asset in release["assets"]}
        expected = tag_commit(tag)
        for name in RECORDS:
            asset = records[name]
            if asset["state"] != "uploaded" or not 0 < asset["size"] <= 256 * 1024:
                raise RuntimeError(f"{name} is missing or invalid")
            # Public assets can redirect to a download host. Do not send the API token.
            url = f"https://github.com/{repo}/releases/download/{tag}/{name}"
            with urllib.request.urlopen(url, timeout=30) as response:
                content = response.read(256 * 1024 + 1)
            if len(content) != asset["size"]:
                raise RuntimeError(f"{name} has an unexpected size")
            verify_revision(content.decode("utf-8"), name, expected)
    except (RuntimeError, OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"previous release {tag} is incomplete or unverified; check it before publishing a new release: {exc}") from exc


def verify_tag(target: str, previous: str, tag: str) -> bool:
    if not SHA_RE.fullmatch(target) or not SEMVER_RE.fullmatch(tag):
        raise RuntimeError("invalid release SHA or tag")
    if target not in git("rev-list", "--first-parent", MAIN).splitlines():
        raise RuntimeError(f"{target} is outside the first-parent history of main")
    existing = tag_commit(tag)
    if existing and existing != target:
        raise RuntimeError(f"{tag} already points to {existing}, not {target}")
    latest = latest_version_tag(MAIN)
    if latest != (tag if existing else previous):
        raise RuntimeError(f"main now has release tag {latest}; refusing to publish {tag} from {target}")
    return bool(existing)


def plan_release(repo: str, target: str, token: str, notes_file: Path) -> dict[str, str]:
    if not SHA_RE.fullmatch(target) or target != git("rev-parse", "HEAD"):
        raise RuntimeError("the checkout does not match the push SHA")
    tip = merged_feature_pr(repo, target, token)
    if tip is None:
        return skip_release(f"No eligible merged feature PR matches {target}.")
    first_parent = git("rev-parse", "-q", "--verify", f"{target}^1", check=False)
    previous = latest_version_tag(first_parent) if first_parent else ""
    revision_range = f"{previous}..{target}" if previous else target
    commits = []
    selected_prs = []
    grouped = {}
    for sha in git("rev-list", "--first-parent", "--reverse", revision_range).splitlines():
        number = tip if sha == target else merged_feature_pr(repo, sha, token)
        if number is None:
            continue
        selected_prs.append(number)
        entries = pr_commits(repo, number, sha, token)
        commits.extend(entries)
        for entry in entries:
            note = build_entry(repo, number, entry)
            if note:
                group, line = note
                grouped.setdefault(group, []).append(line)

    kind = classify_release(commits)
    if kind == "none":
        return skip_release("No releasable commits in the eligible merged PRs.")
    tag = next_tag(previous, kind)
    verify_tag(target, previous, tag)
    require_previous_release(repo, previous, token)
    notes_file.parent.mkdir(parents=True, exist_ok=True)
    notes_file.write_text(render_markdown(repo, previous, target, selected_prs, grouped), encoding="utf-8")
    return {"release_required": "true", "source_ref": target, "previous_tag": previous, "git_tag": tag}


def skip_release(reason: str) -> dict[str, str]:
    print(reason)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as output:
            print(reason, file=output)
    return {"release_required": "false"}


def verify_publication(target: str, previous: str, tag: str, records_dir: Path) -> dict[str, str]:
    if target != git("rev-parse", "HEAD"):
        raise RuntimeError("the checkout does not match the planned release SHA")
    for name in RECORDS:
        verify_revision((records_dir / name).read_text(encoding="utf-8"), name, target)
    exists = verify_tag(target, previous, tag)
    return {"tag_exists": str(exists).lower()}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("plan", "verify"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.operation == "plan":
        outputs = plan_release(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"],
                               os.environ["GITHUB_TOKEN"], args.path)
    else:
        outputs = verify_publication(os.environ["RELEASE_SHA"], os.environ["PREVIOUS_TAG"],
                                     os.environ["RELEASE_TAG"], args.path)
    payload = "".join(f"{name}={value}\n" for name, value in outputs.items())
    if output_path := os.environ.get("GITHUB_OUTPUT"):
        with Path(output_path).open("a", encoding="utf-8") as output:
            output.write(payload)
    else:
        print(payload, end="")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, KeyError, ValueError, TypeError) as exc:
        raise SystemExit(f"error: {exc}") from None
