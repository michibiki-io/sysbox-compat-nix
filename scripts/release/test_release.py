from __future__ import annotations

import io
import re
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import compute_release as cd


REPO = "example/sysbox-compat-nix"
TOKEN = "test"
ASSET_SHA = "a" * 40


def candidate(sha, number=10, branch="feature/#9", base="main"):
    return {
        "number": number,
        "merged_at": "2026-12-21T00:00:00Z",
        "merge_commit_sha": sha,
        "base": {"ref": base, "repo": {"full_name": REPO}},
        "head": {"ref": branch},
    }


def record(sha):
    return f"# Native build\n\nPackaging revision `{sha}`\n"


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Release Test")
        self.git("config", "user.email", "release-test@example.invalid")
        self.base = self.commit("chore: previous release")
        self.git("tag", "v0.3.0")
        self.notes = self.root / "notes.md"
        self.api = {}
        self.start_patch(cd, "git", self.git)
        self.start_patch(cd, "api_get_json", self.api_call)
        self.start_patch(cd, "require_previous_release")
        self.advance_main()

    def start_patch(self, obj, name, replacement=None):
        patcher = patch.object(obj, name) if replacement is None else patch.object(obj, name, replacement)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def git(self, *args, check=True):
        result = subprocess.run(["git", *args], cwd=self.root, text=True, capture_output=True, check=check)
        return result.stdout.strip()

    def commit(self, message):
        self.git("commit", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def advance_main(self):
        self.git("update-ref", cd.MAIN, "HEAD")

    def api_call(self, url, token):
        self.assertEqual(token, TOKEN)
        response = self.api[url.removeprefix(cd.API)]
        if isinstance(response, Exception):
            raise response
        return response

    def ipr(self, sha, prs, links=""):
        self.api[f"repos/{REPO}/commits/{sha}/pulls?per_page=100"] = (prs, links)

    def commits(self, number, messages, count=None):
        path = f"repos/{REPO}/pulls/{number}"
        self.api[path] = ({"commits": len(messages) if count is None else count}, "")
        self.api[path + "/commits?per_page=100"] = ([
            {"sha": f"{i:040x}", "commit": {"message": message}}
            for i, message in enumerate(messages)
        ], "")

    def test_merge_catches_up_pr_10_and_ignores_direct_commits_and_pr_titles(self):
        missed = self.commit("Squash title deliberately lacks a conventional type")
        direct = self.commit("feat!: direct commit outside the release PRs")
        target = self.commit("feat!: PR title must not determine the version")
        self.advance_main()
        self.ipr(missed, [candidate(missed)])
        self.ipr(direct, [])
        self.ipr(target, [candidate(target, 12, "feature/#11")])
        self.commits(10, ["feat(nix): package Sysbox 0.7.2 #9", "fix(nix): verify the generators #9"])
        self.commits(12, ["ci: restore release publishing #11"])
        plan = cd.plan_release(REPO, target, TOKEN, self.notes)
        self.assertEqual(plan, {
            "release_required": "true", "source_ref": target, "previous_tag": "v0.3.0", "git_tag": "v0.4.0",
        })
        notes = self.notes.read_text()
        self.assertIn("package Sysbox 0.7.2", notes)
        self.assertIn(f"https://github.com/{REPO}/pull/10", notes)
        self.assertIn(f"https://github.com/{REPO}/pull/12", notes)
        self.assertNotIn("direct commit", notes)
        self.assertNotIn("PR title", notes)

    def test_no_release_for_unmatched_push(self):
        target = self.commit("feat: plain push")
        self.ipr(target, [candidate(self.base), candidate(target, base="develop")])
        self.assertEqual(cd.plan_release(REPO, target, TOKEN, self.notes), {"release_required": "false"})
        self.assertFalse(self.notes.exists())

    def test_paginated_lookup_rejects_ambiguity_and_propagates_api_failure(self):
        path = f"repos/{REPO}/commits/{self.base}/pulls"
        second = f"{path}?page=2"
        link = f'<{cd.API}{second}>; rel="next"'
        self.ipr(self.base, [candidate(self.base, branch="other")], link)
        self.api[second] = ([candidate(self.base)], "")
        self.assertEqual(cd.merged_feature_pr(REPO, self.base, TOKEN), 10)
        self.ipr(self.base, [candidate(self.base, number=9)], link)
        with self.assertRaisesRegex(RuntimeError, "multiple eligible"):
            cd.merged_feature_pr(REPO, self.base, TOKEN)
        self.api[second] = HTTPError(cd.API + second, 503, "unavailable", {}, None)
        with self.assertRaises(HTTPError):
            cd.merged_feature_pr(REPO, self.base, TOKEN)

    def test_truncated_commit_list_uses_two_parent_history(self):
        self.git("switch", "-c", "work")
        self.commit("fix: first commit")
        self.commit("feat!: final commit")
        self.git("switch", "main")
        self.git("merge", "--no-ff", "-m", "Merge feature", "work")
        target = self.git("rev-parse", "HEAD")
        self.commits(10, ["fix: first commit"], count=2)
        entries = cd.pr_commits(REPO, 10, target, TOKEN)
        self.assertEqual(len(entries), 2)
        self.assertEqual(cd.classify_release(entries), "major")
        with self.assertRaisesRegex(RuntimeError, "cannot recover"):
            cd.pr_commits(REPO, 10, self.base, TOKEN)

    def test_initial_release_and_canonical_commit_precedence(self):
        self.git("tag", "-d", "v0.3.0")
        self.ipr(self.base, [candidate(self.base)])
        self.commits(10, ["feat: initial package", "fix: initial bug"])
        self.assertEqual(cd.plan_release(REPO, self.base, TOKEN, self.notes)["git_tag"], "v0.1.0")
        cd.require_previous_release.assert_called_once_with(REPO, "", TOKEN)
        self.assertEqual(cd.classify_release([cd.commit_entry(self.base, "hotfix: a")]), "patch")
        self.assertEqual(cd.next_tag("v0.3.0", "major"), "v1.0.0")
        self.assertEqual(cd.classify_release([
            cd.commit_entry(self.base, "fix: a\n\nBREAKING CHANGE: contract"),
        ]), "major")

    def test_main_can_advance_and_same_target_can_retry(self):
        target = self.commit("feat: planned release")
        self.commit("chore: later merge")
        self.advance_main()
        self.assertFalse(cd.verify_tag(target, "v0.3.0", "v0.4.0"))
        self.git("tag", "v0.4.0", target)
        self.assertTrue(cd.verify_tag(target, "v0.3.0", "v0.4.0"))
        self.git("tag", "v0.5.0")
        with self.assertRaisesRegex(RuntimeError, "refusing to publish"):
            cd.verify_tag(target, "v0.3.0", "v0.4.0")

    def test_conflicting_tag_and_target_outside_main_are_rejected(self):
        target = self.commit("feat: planned release")
        self.git("tag", "v0.4.0", self.base)
        with self.assertRaisesRegex(RuntimeError, "outside"):
            cd.verify_tag(target, "v0.3.0", "v0.4.0")
        self.advance_main()
        with self.assertRaisesRegex(RuntimeError, "already points"):
            cd.verify_tag(target, "v0.3.0", "v0.4.0")

    def test_build_records_must_be_present_and_match_the_merge_sha(self):
        target = self.commit("feat: planned release")
        self.advance_main()
        with self.assertRaises(FileNotFoundError):
            cd.verify_publication(target, "v0.3.0", "v0.4.0", self.root)
        for name in cd.RECORDS:
            (self.root / name).write_text(record(target))
        self.assertEqual(cd.verify_publication(target, "v0.3.0", "v0.4.0", self.root), {"tag_exists": "false"})
        path = self.root / cd.RECORDS[0]
        for invalid in (record(self.base), record(target[:7]), record(target) * 2):
            with self.subTest(invalid=invalid):
                path.write_text(invalid)
                with self.assertRaisesRegex(RuntimeError, "exactly one Packaging revision"):
                    cd.verify_publication(target, "v0.3.0", "v0.4.0", self.root)


class PreviousReleaseTests(unittest.TestCase):
    def test_existing_tag_needs_a_published_release_and_matching_records(self):
        good = record(ASSET_SHA).encode()
        valid = {
            "draft": False, "prerelease": False, "published_at": "2026-11-19T00:00:00Z",
            "assets": [{"name": name, "state": "uploaded", "size": len(good)} for name in cd.RECORDS],
        }
        with patch.object(cd, "tag_commit", return_value=ASSET_SHA), \
                patch.object(cd, "api_get_json", return_value=(valid, "")) as api, \
                patch.object(cd.urllib.request, "urlopen", side_effect=lambda *a, **k: io.BytesIO(good)) as download:
            cd.require_previous_release(REPO, "", TOKEN)
            api.assert_not_called()
            cd.require_previous_release(REPO, "v0.3.0", TOKEN)
            self.assertEqual(download.call_count, 2)
            download.side_effect = lambda *a, **k: io.BytesIO(record("b" * 40).encode())
            with self.assertRaisesRegex(RuntimeError, "Packaging revision"):
                cd.require_previous_release(REPO, "v0.3.0", TOKEN)
            api.return_value = ({**valid, "assets": valid["assets"][:1]}, "")
            with self.assertRaisesRegex(RuntimeError, "previous release v0.3.0 is incomplete"):
                cd.require_previous_release(REPO, "v0.3.0", TOKEN)
            api.side_effect = HTTPError(cd.API, 404, "not found", {}, None)
            with self.assertRaisesRegex(RuntimeError, "previous release v0.3.0 is incomplete"):
                cd.require_previous_release(REPO, "v0.3.0", TOKEN)

class WorkflowTests(unittest.TestCase):
    def test_ci_and_cd_triggers_and_release_queue(self):
        directory = Path(__file__).resolve().parents[2] / ".github/workflows"
        ci = (directory / "test.yml").read_text()
        release = (directory / "release.yml").read_text()

        def section(text, name):
            return re.search(rf"^{name}:\n((?:  .+\n)+)", text, re.MULTILINE).group(1)

        self.assertEqual(section(ci, "on"), "  pull_request:\n    branches: [main]\n")
        self.assertEqual(section(release, "on"), "  push:\n    branches: [main]\n")
        self.assertEqual(section(release, "concurrency").splitlines(), [
            "  group: release-${{ github.repository }}-main",
            "  cancel-in-progress: false",
            "  queue: max",
        ])
        self.assertIn("source-ref: ${{ github.sha }}", ci)
