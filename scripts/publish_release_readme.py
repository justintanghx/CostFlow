#!/usr/bin/env python3
"""Publish an accepted release's reviewed homepage from a separate clean worktree.

Dry-run is read-only to the remote. Apply uses a normal fast-forward push with
`[skip ci]`; branch protection yields a draft PR. It never rewrites history.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

try:
    from scripts import sync_release_readme as readme
except ImportError:  # direct execution
    import sync_release_readme as readme

ROOT = Path(__file__).resolve().parents[1]
REPO = "justintanghx/CostFlow"
GENERATED = ("README.md", "README.zh-CN.md", readme.STATE_PATH)
EDITORIAL = (*readme.REVIEW_PATHS,)
ALLOWED_EVENTS = {"push", "pull_request", "workflow_dispatch"}


def command(root: Path, args: list[str], *, allow_failure: bool = False) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        args, cwd=root, check=False, text=True, encoding="utf-8", capture_output=True
    )
    if result.returncode and not allow_failure:
        raise ValueError(f"{args[0]} {args[1]} failed with rc={result.returncode}")
    return result


def git(root: Path, *args: str, allow_failure: bool = False) -> subprocess.CompletedProcess[str]:
    return command(root, ["git", *args], allow_failure=allow_failure)


def verified_origin(root: Path) -> None:
    origin = git(root, "remote", "get-url", "origin").stdout.strip()
    if origin not in {
        f"https://github.com/{REPO}.git",
        f"git@github.com:{REPO}.git",
        f"ssh://git@github.com/{REPO}.git",
    }:
        raise ValueError("origin must be the exact approved CostFlow repository")


def remote_ref(root: Path, ref: str) -> str | None:
    rows = git(root, "ls-remote", "origin", ref).stdout.splitlines()
    exact = [row.split()[0] for row in rows if len(row.split()) == 2 and row.split()[1] == ref]
    if len(exact) > 1 or any(re.fullmatch(r"[0-9a-f]{40}", sha) is None for sha in exact):
        raise ValueError("remote ref readback is malformed")
    return exact[0] if exact else None


def check_workflows(root: Path) -> None:
    """Fail closed on event triggers that a skip instruction would not stop."""
    paths = git(root, "ls-tree", "-r", "--name-only", "origin/main", ".github/workflows").stdout.splitlines()
    for path in paths:
        if not path.endswith((".yml", ".yaml")):
            continue
        content = git(root, "show", f"origin/main:{path}").stdout
        match = re.search(r"(?m)^(?:on|'on'|\"on\"):\s*(?:#.*)?$", content)
        if match is None:
            raise ValueError(f"unknown workflow triggers in {path}; check CI cost before publishing")
        tail = content[match.end():]
        events = []
        for line in tail.splitlines():
            if line and not line[0].isspace() and not line.startswith("#"):
                break
            event = re.match(r"^  ([A-Za-z_]+):", line)
            if event:
                events.append(event[1])
        if not events or set(events) - ALLOWED_EVENTS:
            raise ValueError(f"workflow {path} has an event not covered by [skip ci]")


def check_remote_tag(root: Path, state: dict) -> None:
    version = state["version"]
    ref = f"refs/tags/v{version}^{{}}"
    peeled = remote_ref(root, ref)
    if peeled != state["source_commit"]:
        # A lightweight tag has no peeled ref.
        direct = remote_ref(root, f"refs/tags/v{version}")
        if peeled is not None or direct != state["source_commit"]:
            raise ValueError("remote release tag does not match the published source")


def preview_state(root: Path, feed: dict, version: str) -> dict:
    """Bind feed and tagged application identity before copying any editorial files."""
    rows = feed.get("Assets")
    if not isinstance(rows, list):
        raise ValueError("official feed has no Assets list")
    full = [row for row in rows if isinstance(row, dict) and row.get("PackageId") == "CostFlow" and row.get("Type") == "Full"]
    if not full:
        raise ValueError("official feed has no CostFlow full package")
    latest = max(full, key=lambda row: readme.version_key(row["Version"]))
    if latest["Version"] != version or sum(row["Version"] == version for row in full) != 1:
        raise ValueError("latest official full package does not uniquely match expected version")
    commit = git(root, "rev-parse", f"refs/tags/v{version}^{{commit}}").stdout.strip()
    source = git(root, "show", f"refs/tags/v{version}:costflow/__init__.py").stdout
    match = re.search(r'^__version__\s*=\s*[\'"]([^\'"]+)[\'"]', source, re.MULTILINE)
    if match is None or match[1] != version:
        raise ValueError("tagged application version differs from official feed")
    return {
        "version": version,
        "source_commit": commit,
        "full_package": {
            "name": latest["FileName"],
            "sha256": latest["SHA256"].lower(),
            "size": latest["Size"],
        },
    }


def tagged_editorial_paths(version: str) -> tuple[str, ...]:
    return (*EDITORIAL, f"docs/releases/{version}.json")


def stage_tagged_editorial(root: Path, version: str, *, apply: bool) -> list[str]:
    """Import only reviewed docs, rejecting overlap with concurrent main edits."""
    tag = f"refs/tags/v{version}"
    paths = tagged_editorial_paths(version)
    base = git(root, "merge-base", "origin/main", tag).stdout.strip()
    main_changed = set(git(root, "diff", "--name-only", base, "origin/main", "--", *paths).stdout.splitlines())
    tag_changed = set(git(root, "diff", "--name-only", base, tag, "--", *paths).stdout.splitlines())
    overlap = main_changed & tag_changed
    for path in overlap:
        main_blob = git(root, "rev-parse", f"origin/main:{path}", allow_failure=True)
        tag_blob = git(root, "rev-parse", f"{tag}:{path}", allow_failure=True)
        if main_blob.returncode or tag_blob.returncode or main_blob.stdout != tag_blob.stdout:
            raise ValueError(f"main and release tag both changed {path}; resolve before publishing")
    changed = []
    for path in paths:
        item = git(root, "cat-file", "-e", f"{tag}:{path}", allow_failure=True)
        if item.returncode:
            raise ValueError(f"published tag lacks reviewed homepage file: {path}")
        content = git(root, "show", f"{tag}:{path}").stdout
        target = root / path
        if not target.exists() or target.read_text(encoding="utf-8") != content:
            changed.append(path)
            if apply:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8", newline="\n")
    return changed


def readback_main(root: Path, commit: str) -> None:
    if remote_ref(root, "refs/heads/main") != commit:
        raise ValueError("main readback differs from the documentation commit")
    for path in GENERATED:
        expected = git(root, "rev-parse", f"HEAD:{path}").stdout.strip()
        result = command(root, ["gh", "api", f"repos/{REPO}/contents/{path}?ref=main", "--jq", ".sha"])
        if result.stdout.strip() != expected:
            raise ValueError(f"GitHub main has not served the expected {path} blob")


def protected_main(root: Path) -> bool:
    result = command(root, ["gh", "api", f"repos/{REPO}/branches/main", "--jq", ".protected"])
    if result.stdout.strip() not in {"true", "false"}:
        raise ValueError("main branch-protection readback is invalid")
    return result.stdout.strip() == "true"


def draft_pr(root: Path, version: str, commit: str) -> str:
    branch = f"docs/costflow-readme-v{version}"
    ref = f"refs/heads/{branch}"
    existing = remote_ref(root, ref)
    if existing is not None and existing != commit:
        raise ValueError("documentation PR branch already exists at another commit")
    if existing is None:
        git(root, "push", "origin", f"HEAD:{ref}")
    prior = command(root, ["gh", "pr", "list", "--repo", REPO, "--head", branch, "--state", "open", "--json", "url,isDraft"])
    listed = json.loads(prior.stdout)
    if listed:
        if len(listed) == 1 and listed[0].get("isDraft") and str(listed[0].get("url", "")).startswith(f"https://github.com/{REPO}/pull/"):
            return listed[0]["url"]
        raise ValueError("documentation branch already has a non-draft or ambiguous PR")
    title = f"docs: publish CostFlow X v{version} homepage"
    body = (
        f"The official update feed, tagged source and published full-package hash agree on {version}. "
        "The reviewed English/Chinese README blocks and download link are generated from those sources. "
        "This draft contains only release documentation; merge it after normal review."
    )
    result = command(
        root,
        ["gh", "pr", "create", "--draft", "--repo", REPO, "--base", "main", "--head", branch,
         "--title", title, "--body", body],
        allow_failure=True,
    )
    if result.returncode:
        followup = command(root, ["gh", "pr", "list", "--repo", REPO, "--head", branch, "--state", "open", "--json", "url,isDraft"])
        recovered = json.loads(followup.stdout)
        if len(recovered) == 1 and recovered[0].get("isDraft"):
            return recovered[0]["url"]
        raise ValueError("draft PR creation was not confirmed; inspect GitHub before retrying")
    url = result.stdout.strip()
    if not url.startswith(f"https://github.com/{REPO}/pull/"):
        raise ValueError("draft PR creation has an uncertain outcome; inspect GitHub before retrying")
    return url


def publish(root: Path, version: str, *, apply: bool) -> str:
    readme.version_key(version)
    verified_origin(root)
    if git(root, "status", "--porcelain=v1").stdout.strip():
        raise ValueError("documentation worktree must be clean before publication")
    # Fetch is local only. Never reset/rebase a divergent release handoff.
    git(root, "fetch", "origin", "main", "--tags")
    remote_main = remote_ref(root, "refs/heads/main")
    if remote_main != git(root, "rev-parse", "origin/main").stdout.strip():
        raise ValueError("remote main moved during fetch; retry from fresh evidence")
    head = git(root, "rev-parse", "HEAD").stdout.strip()
    if head != remote_main:
        if git(root, "merge-base", "--is-ancestor", "HEAD", "origin/main", allow_failure=True).returncode:
            raise ValueError("documentation worktree diverged from main; resolve separately")
        if apply:
            git(root, "merge", "--ff-only", "origin/main")
    check_workflows(root)
    feed = readme.read_official_feed()
    state = preview_state(root, feed, version)
    readme.verify_installer(version)
    check_remote_tag(root, state)
    current_state = root / readme.STATE_PATH
    if current_state.exists():
        existing = json.loads(current_state.read_text(encoding="utf-8"))
        if existing == state:
            try:
                readme.update(root, state, check=True)
            except ValueError:
                pass
            else:
                readback_main(root, git(root, "rev-parse", "HEAD").stdout.strip())
                return "already_published" if apply else "dry_run:already_published"
    editorial = stage_tagged_editorial(root, version, apply=apply)
    if not apply:
        print(f"DRY RUN: official {version} matches feed/tag; reviewed files: {', '.join(editorial) or 'unchanged'}; full-package SHA-256 readback and publication pending")
        return "dry_run"
    readme.verify_full_package(state)
    state = readme.state_from_feed(root, feed, version)
    if remote_ref(root, "refs/heads/main") != git(root, "rev-parse", "HEAD").stdout.strip():
        raise ValueError("main changed during release readback; retry from fresh main")
    generated = readme.update(root, state, check=False)
    if sorted(generated) != sorted(GENERATED):
        raise ValueError("generated release files are incomplete; no commit was created")
    if preview_state(root, readme.read_official_feed(), version) != state:
        raise ValueError("official feed advanced during documentation publication")
    check_remote_tag(root, state)
    changed = git(root, "diff", "--name-only", "HEAD").stdout.splitlines()
    status = git(root, "status", "--porcelain=v1", "--untracked-files=all").stdout.splitlines()
    changed.extend(line[3:] for line in status if line.startswith("?? "))
    allowed = set((*GENERATED, *tagged_editorial_paths(version)))
    if not changed or set(changed) - allowed:
        raise ValueError("documentation worktree changed outside the reviewed release files")
    git(root, "add", "--", *sorted(set(changed)))
    git(root, "commit", "-m", f"docs: publish CostFlow X v{version} homepage [skip ci]")
    commit = git(root, "rev-parse", "HEAD").stdout.strip()
    if remote_ref(root, "refs/heads/main") != remote_main:
        raise ValueError("main advanced before documentation push; no remote write occurred")
    pushed = git(root, "push", "origin", "HEAD:refs/heads/main", allow_failure=True)
    if pushed.returncode == 0:
        readback_main(root, commit)
        return "published"
    after_push = remote_ref(root, "refs/heads/main")
    if after_push == commit:
        readback_main(root, commit)
        return "published"
    if after_push != remote_main:
        raise ValueError("main advanced while pushing; no force push or PR was attempted")
    if not protected_main(root) and re.search(
        r"protected branch|repository rule|GH006|GH013", pushed.stderr, re.IGNORECASE
    ) is None:
        raise ValueError("main push failed for a reason other than branch protection")
    url = draft_pr(root, version, commit)
    return f"draft_pr:{url}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-version", required=True)
    parser.add_argument("--apply", action="store_true", help="commit and publish after all readbacks")
    args = parser.parse_args(argv)
    try:
        result = publish(ROOT, args.expected_version, apply=args.apply)
        print(json.dumps({"version": args.expected_version, "result": result}))
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"README publication stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
