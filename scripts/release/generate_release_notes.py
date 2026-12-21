from __future__ import annotations

import re


CC_SUBJECT_RE = re.compile(r"^(?P<type>[a-zA-Z][\w-]*)(?:\([^)]+\))?(?P<breaking>!)?:\s+(?P<summary>.+)$")
BREAKING_RE = re.compile(r"(^|\n)BREAKING CHANGES?:", re.IGNORECASE)
ISSUE_RE = re.compile(r"(?<!\w)#\d+\b")


def normalize_subject(subject: str) -> tuple[str, str | None, bool]:
    parsed = CC_SUBJECT_RE.match(subject)
    if not parsed:
        return subject, None, False
    commit_type = parsed.group("type").lower()
    summary = parsed.group("summary").strip()
    breaking = bool(parsed.group("breaking"))
    return summary, commit_type, breaking


def release_group(subject: str, body: str) -> str | None:
    summary, commit_type, breaking = normalize_subject(subject)
    if breaking or BREAKING_RE.search(body):
        return "Breaking Changes"
    if commit_type == "feat":
        return "Features"
    if commit_type == "hotfix":
        return "Hot Fixes"
    if commit_type == "fix":
        return "Bug Fixes"
    return None


def pr_link(repo: str, number: int) -> str:
    return f"[#{number}](https://github.com/{repo}/pull/{number})"


def build_entry(repo: str, number: int, entry: dict[str, str]) -> tuple[str, str] | None:
    subject = entry["subject"]
    body = entry["message"]
    group = release_group(subject, body)
    if not group:
        return None
    summary, _, _ = normalize_subject(subject)
    issue_refs = sorted(set(ISSUE_RE.findall(subject + "\n" + body)))
    metadata = [f"PR {pr_link(repo, number)}"]
    missing_issue_refs = [ref for ref in issue_refs if ref not in summary]
    if missing_issue_refs:
        metadata.append("Issues " + ", ".join(missing_issue_refs))
    suffix = f" ({'; '.join(metadata)})" if metadata else ""
    return group, f"- {summary}{suffix}"


def render_markdown(
    repo: str, previous_tag: str, target: str, selected_prs: list[int], grouped_entries: dict[str, list[str]],
) -> str:
    lines = ["## Release Notes", ""]
    if previous_tag:
        lines.append(f"Range: `{previous_tag}..{target}`")
    else:
        lines.append(f"Target: `{target}`")
    lines.extend(("", "Pull requests: " + ", ".join(pr_link(repo, number) for number in selected_prs), ""))
    order = ["Breaking Changes", "Features", "Hot Fixes", "Bug Fixes"]
    wrote_section = False
    for section in order:
        entries = grouped_entries.get(section, [])
        if not entries:
            continue
        wrote_section = True
        lines.append(f"### {section}")
        lines.extend(entries)
        lines.append("")
    if not wrote_section:
        lines.append("No releasable commit subjects were found in the selected range.")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
