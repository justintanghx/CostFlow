#!/usr/bin/env python3
"""Recoverable, fail-closed Git/GitHub finalization for CostFlow 2.4.20.

The finalizer accepts only the immutable release-tail receipts, finishes the
fast-forward main/tag/GitHub steps without force or clobber, and independently
downloads every published asset before emitting tail-compatible readbacks.
Dry-run is the default; the apply path requires an exact confirmation phrase.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

try:
    from scripts import release_226_tail
except ImportError:  # pragma: no cover - direct script execution
    import release_226_tail  # type: ignore[no-redef]


RELEASE_VERSION = release_226_tail.RELEASE_VERSION
TAG_NAME = f"v{RELEASE_VERSION}"
APPLY_CONFIRMATION = f"FINALIZE COSTFLOW {RELEASE_VERSION}"
MAIN_SCHEMA = "costflow.product_recovery_main.v1"
TAG_SCHEMA = "costflow.product_recovery_tag.v1"
GITHUB_RELEASE_SCHEMA = "costflow.product_recovery_github_release.v1"
FINALIZER_SCHEMA = "costflow.product_recovery_git_github_finalization.v1"
_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_ASSET_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


@dataclass(frozen=True)
class CommandResult:
    """Sanitized command outcome used by injected and real runners."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


class Runner(Protocol):
    """No-shell process seam used for deterministic finalization tests."""

    def run(self, args: list[str], *, cwd: Path) -> CommandResult: ...


class SubprocessRunner:
    """Run Git/GitHub commands without a shell or credentials in arguments."""

    def run(self, args: list[str], *, cwd: Path) -> CommandResult:
        env = dict(os.environ)
        env.update(
            {
                "GIT_TERMINAL_PROMPT": "0",
                "GH_PROMPT_DISABLED": "1",
                "GH_PAGER": "",
                "PAGER": "",
            }
        )
        completed = subprocess.run(
            args,
            cwd=cwd,
            env=env,
            check=False,
            capture_output=True,
            text=True,
            shell=False,
        )
        return CommandResult(
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _file_descriptor(path: Path) -> dict[str, Any]:
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise ValueError(f"finalization evidence is missing: {resolved.name}")
    return {
        "path": str(resolved),
        "bytes": resolved.stat().st_size,
        "sha256": _sha256(resolved),
    }


def _require_hex(value: object, length: int, *, field: str) -> str:
    clean = str(value or "").strip().lower()
    matcher = _HEX40 if length == 40 else _HEX64
    if matcher.fullmatch(clean) is None:
        raise ValueError(f"{field} must be a {length}-character hexadecimal value")
    return clean


def _run(
    runner: Runner,
    args: list[str],
    *,
    cwd: Path,
    stage: str,
    allowed: set[int] | None = None,
) -> CommandResult:
    """Run a command while keeping stdout, stderr, and credentials out of errors."""

    result = runner.run(args, cwd=cwd)
    accepted = allowed if allowed is not None else {0}
    if result.returncode not in accepted:
        raise ValueError(f"{stage} failed with rc={result.returncode}")
    return result


def _parse_remote_ref(stdout: str, *, expected_ref: str, field: str) -> str:
    matches: list[str] = []
    for raw in stdout.splitlines():
        parts = raw.strip().split()
        if len(parts) == 2 and parts[1] == expected_ref:
            matches.append(_require_hex(parts[0], 40, field=field))
    if len(matches) != 1:
        raise ValueError(f"{field} readback must contain exactly one matching ref")
    return matches[0]


def _parse_remote_tag(stdout: str, *, commit: str) -> bool:
    if not stdout.strip():
        return False
    direct_ref = f"refs/tags/{TAG_NAME}"
    peeled_ref = f"{direct_ref}^{{}}"
    direct: list[str] = []
    peeled: list[str] = []
    for raw in stdout.splitlines():
        parts = raw.strip().split()
        if len(parts) != 2:
            raise ValueError("remote tag readback is malformed")
        value = _require_hex(parts[0], 40, field="remote tag object")
        if parts[1] == direct_ref:
            direct.append(value)
        elif parts[1] == peeled_ref:
            peeled.append(value)
        else:
            raise ValueError("remote tag readback contains an unexpected ref")
    if len(direct) != 1 or len(peeled) != 1:
        raise ValueError("existing remote tag is not one exact annotated tag")
    if peeled[0] != commit:
        raise ValueError("existing remote annotated tag targets a different commit")
    return True


def _repository_from_origin(origin: str) -> tuple[str, str]:
    value = origin.strip()
    host = ""
    path = ""
    if "://" in value:
        from urllib.parse import urlparse

        parsed = urlparse(value)
        host = str(parsed.hostname or "")
        path = parsed.path.strip("/")
    elif value.startswith("git@") and ":" in value:
        host_part, path = value.split(":", 1)
        host = host_part.split("@", 1)[1]
    if path.endswith(".git"):
        path = path[:-4]
    if not host or _REPOSITORY.fullmatch(path) is None:
        raise ValueError("origin is not a supported GitHub repository URL")
    return host, path


def _release_view_args(repository: str) -> list[str]:
    return [
        "gh",
        "release",
        "view",
        TAG_NAME,
        "--repo",
        repository,
        "--json",
        "tagName,targetCommitish,isDraft,isPrerelease,isImmutable,url,publishedAt,assets",
    ]


def _release_not_found(result: CommandResult) -> bool:
    text = f"{result.stdout}\n{result.stderr}".casefold()
    return "not found" in text or "404" in text


def _validate_release_view(
    result: CommandResult,
    *,
    commit: str,
    expected_by_name: Mapping[str, Mapping[str, Any]],
    require_complete_immutable: bool,
) -> tuple[dict[str, Any], set[str]]:
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("GitHub Release readback is not valid JSON") from exc
    if not isinstance(payload, Mapping):
        raise ValueError("GitHub Release readback must be an object")
    release = dict(payload)
    if (
        release.get("tagName") != TAG_NAME
        or str(release.get("targetCommitish") or "").strip().lower() not in {commit, "main"}
        or release.get("isPrerelease") is not False
        or not str(release.get("url") or "").strip()
    ):
        raise ValueError("GitHub Release identity is not exact")
    draft = release.get("isDraft")
    immutable = release.get("isImmutable") is True
    if draft is True:
        if release.get("isImmutable") is not False or release.get("publishedAt") is not None:
            raise ValueError("GitHub draft Release has inconsistent publication state")
    elif draft is False:
        if not immutable or not str(release.get("publishedAt") or "").strip():
            raise ValueError("published GitHub Release must already be immutable")
    else:
        raise ValueError("GitHub Release draft state must be a boolean")
    raw_assets = release.get("assets")
    if not isinstance(raw_assets, list):
        raise ValueError("GitHub Release asset list is missing")
    observed: dict[str, Mapping[str, Any]] = {}
    for raw in raw_assets:
        if not isinstance(raw, Mapping):
            raise ValueError("GitHub Release contains an invalid asset")
        name = str(raw.get("name") or "")
        if not name or name in observed:
            raise ValueError("GitHub Release contains a duplicate or unnamed asset")
        observed[name] = raw
    unexpected = set(observed) - set(expected_by_name)
    if unexpected:
        raise ValueError("GitHub Release contains unexpected asset names")
    for name, raw in observed.items():
        expected = expected_by_name[name]
        digest = str(raw.get("digest") or "").strip().lower()
        if (
            raw.get("size") != expected["bytes"]
            or digest != f"sha256:{expected['sha256']}"
        ):
            raise ValueError(f"GitHub Release asset identity drifted: {name}")
    present = set(observed)
    if immutable and present != set(expected_by_name):
        raise ValueError("immutable GitHub Release has an incomplete asset set")
    if require_complete_immutable and (
        draft is not False or not immutable or present != set(expected_by_name)
    ):
        raise ValueError("GitHub Release is not complete and immutable")
    return release, present


def _write_json_exclusive(path: Path, payload: Mapping[str, Any]) -> None:
    try:
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
    except FileExistsError as exc:
        raise ValueError(f"immutable finalization receipt already exists: {path.name}") from exc


def _validate_prerequisites(
    *,
    prepared_manifest_path: Path,
    feed_readback_path: Path,
    canary_path: Path,
    floor_path: Path,
) -> tuple[Path, dict[str, Any]]:
    """Revalidate every release-tail prerequisite before command execution."""

    prepared_path = Path(prepared_manifest_path).resolve()
    prepared = release_226_tail.load_prepared_manifest(prepared_path)
    release_226_tail._validate_feed_readback(  # noqa: SLF001
        Path(feed_readback_path),
        prepared_path=prepared_path,
        prepared=prepared,
    )
    release_226_tail._validate_canary(  # noqa: SLF001
        Path(canary_path),
        prepared=prepared,
    )
    release_226_tail._validate_floor(  # noqa: SLF001
        Path(floor_path),
        prepared=prepared,
        canary_path=Path(canary_path),
    )
    return prepared_path, prepared


def finalize_git_github(
    *,
    prepared_manifest_path: Path,
    feed_readback_path: Path,
    canary_path: Path,
    floor_path: Path,
    checkout_path: Path,
    output_dir: Path,
    runner: Runner | None = None,
    repository: str | None = None,
    apply: bool = False,
    confirmation: str | None = None,
) -> dict[str, Any]:
    """Preflight and optionally finish the exact-H Git/GitHub release tail."""

    prepared_path, prepared = _validate_prerequisites(
        prepared_manifest_path=prepared_manifest_path,
        feed_readback_path=feed_readback_path,
        canary_path=canary_path,
        floor_path=floor_path,
    )
    if apply and confirmation != APPLY_CONFIRMATION:
        raise ValueError(f"apply requires exact confirmation: {APPLY_CONFIRMATION}")

    checkout = Path(checkout_path).resolve()
    if not checkout.is_dir():
        raise ValueError("release finalization checkout is missing")
    output = Path(output_dir).resolve()
    receipt_paths = {
        "main": output / "main-readback.json",
        "tag": output / "tag-readback.json",
        "github": output / "github-release-readback.json",
    }
    for path in receipt_paths.values():
        if path.exists():
            raise ValueError(f"immutable finalization receipt already exists: {path.name}")
    if output.exists() and not output.is_dir():
        raise ValueError("finalization output path is not a directory")

    command_runner = runner or SubprocessRunner()
    status = _run(
        command_runner,
        ["git", "status", "--porcelain=v1", "--untracked-files=all"],
        cwd=checkout,
        stage="clean-checkout preflight",
    )
    if status.stdout.strip():
        raise ValueError("release finalization requires a clean checkout")
    commit = _require_hex(
        _run(
            command_runner,
            ["git", "rev-parse", "HEAD"],
            cwd=checkout,
            stage="checkout HEAD preflight",
        ).stdout,
        40,
        field="checkout HEAD",
    )
    tree = _require_hex(
        _run(
            command_runner,
            ["git", "rev-parse", "HEAD^{tree}"],
            cwd=checkout,
            stage="checkout tree preflight",
        ).stdout,
        40,
        field="checkout tree",
    )
    binding = dict(prepared["binding"])
    if commit != binding["commit"] or tree != binding["tree"]:
        raise ValueError("checkout does not match the prepared exact H/tree")

    origin = _run(
        command_runner,
        ["git", "remote", "get-url", "origin"],
        cwd=checkout,
        stage="origin preflight",
    ).stdout
    host, detected_repository = _repository_from_origin(origin)
    selected_repository = str(repository or detected_repository).strip()
    if _REPOSITORY.fullmatch(selected_repository) is None:
        raise ValueError("GitHub repository must use owner/name form")
    if repository is not None and selected_repository != detected_repository:
        raise ValueError("GitHub repository does not match origin")

    remote_main = _parse_remote_ref(
        _run(
            command_runner,
            ["git", "ls-remote", "--heads", "origin", "refs/heads/main"],
            cwd=checkout,
            stage="origin/main preflight",
        ).stdout,
        expected_ref="refs/heads/main",
        field="origin/main",
    )
    ancestor = _run(
        command_runner,
        ["git", "merge-base", "--is-ancestor", remote_main, commit],
        cwd=checkout,
        stage="origin/main fast-forward preflight",
        allowed={0, 1},
    )
    if ancestor.returncode != 0:
        raise ValueError("origin/main is not an ancestor of the prepared exact H")
    _run(
        command_runner,
        ["gh", "auth", "status", "--hostname", host],
        cwd=checkout,
        stage="GitHub authentication preflight",
    )
    immutable_settings = _run(
        command_runner,
        [
            "gh",
            "api",
            f"repos/{selected_repository}/immutable-releases",
            "--hostname",
            host,
            "--method",
            "GET",
        ],
        cwd=checkout,
        stage="GitHub immutable releases preflight",
    )
    try:
        immutable_policy = json.loads(immutable_settings.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("GitHub immutable releases policy is not valid JSON") from exc
    if not isinstance(immutable_policy, Mapping) or immutable_policy.get("enabled") is not True:
        raise ValueError("repository immutable releases must be enabled before finalization")

    local_tag_query = _run(
        command_runner,
        ["git", "show-ref", "--verify", "--quiet", f"refs/tags/{TAG_NAME}"],
        cwd=checkout,
        stage="local tag preflight",
        allowed={0, 1},
    )
    local_tag_exists = local_tag_query.returncode == 0
    if local_tag_exists:
        object_type = _run(
            command_runner,
            ["git", "cat-file", "-t", f"refs/tags/{TAG_NAME}"],
            cwd=checkout,
            stage="local annotated-tag preflight",
        ).stdout.strip()
        target = _require_hex(
            _run(
                command_runner,
                ["git", "rev-list", "-n", "1", TAG_NAME],
                cwd=checkout,
                stage="local tag target preflight",
            ).stdout,
            40,
            field="local tag target",
        )
        if object_type != "tag" or target != commit:
            raise ValueError("existing local tag is not the exact annotated release tag")

    remote_tag_args = [
        "git",
        "ls-remote",
        "--tags",
        "origin",
        f"refs/tags/{TAG_NAME}",
        f"refs/tags/{TAG_NAME}^{{}}",
    ]
    remote_tag_stdout = _run(
        command_runner,
        remote_tag_args,
        cwd=checkout,
        stage="remote tag preflight",
    ).stdout
    remote_tag_exists = _parse_remote_tag(remote_tag_stdout, commit=commit)

    github_assets = [item for item in prepared["assets"] if item["label"] != "feed"]
    expected_by_name = {str(item["name"]): item for item in github_assets}
    if len(expected_by_name) != len(github_assets):
        raise ValueError("prepared GitHub asset names are duplicated")
    if any(_ASSET_NAME.fullmatch(name) is None for name in expected_by_name):
        raise ValueError("prepared GitHub asset name is unsafe")
    view_args = _release_view_args(selected_repository)
    release_view = _run(
        command_runner,
        view_args,
        cwd=checkout,
        stage="GitHub Release preflight",
        allowed={0, 1},
    )
    release_exists = release_view.returncode == 0
    present_assets: set[str] = set()
    release_immutable = False
    if release_exists:
        if not remote_tag_exists:
            raise ValueError("existing GitHub Release has no exact remote annotated tag")
        release_payload, present_assets = _validate_release_view(
            release_view,
            commit=commit,
            expected_by_name=expected_by_name,
            require_complete_immutable=False,
        )
        release_immutable = release_payload.get("isImmutable") is True
    elif not _release_not_found(release_view):
        raise ValueError("GitHub Release preflight failed without an exact not-found result")

    missing_assets = [name for name in expected_by_name if name not in present_assets]
    actions = {
        "push_main": remote_main != commit,
        "create_local_annotated_tag": not local_tag_exists and not remote_tag_exists,
        "push_annotated_tag": not remote_tag_exists,
        "create_github_release": not release_exists,
        "upload_missing_github_assets": missing_assets,
        "publish_github_release": not release_immutable,
        "download_and_hash_all_github_assets": list(expected_by_name),
    }
    plan = {
        "schema": FINALIZER_SCHEMA,
        "mode": "apply" if apply else "dry-run",
        "ready": True,
        "release_version": RELEASE_VERSION,
        "binding": binding,
        "asset_set_sha256": prepared["asset_set_sha256"],
        "prepared_manifest": _file_descriptor(prepared_path),
        "feed_readback": _file_descriptor(Path(feed_readback_path)),
        "post_promotion_canary": _file_descriptor(Path(canary_path)),
        "minimum_client_floor": _file_descriptor(Path(floor_path)),
        "repository": selected_repository,
        "actions": actions,
        "remote_writes": False,
    }
    if not apply:
        return plan

    wrote_remote = False
    if actions["push_main"]:
        _run(
            command_runner,
            ["git", "push", "origin", f"{commit}:refs/heads/main"],
            cwd=checkout,
            stage="fast-forward main push",
        )
        wrote_remote = True
    main_readback = _parse_remote_ref(
        _run(
            command_runner,
            ["git", "ls-remote", "--heads", "origin", "refs/heads/main"],
            cwd=checkout,
            stage="origin/main readback",
        ).stdout,
        expected_ref="refs/heads/main",
        field="origin/main",
    )
    if main_readback != commit:
        raise ValueError("origin/main readback does not match prepared exact H")

    tag_message = (
        f"CostFlow {RELEASE_VERSION}\n\n"
        f"commit: {commit}\n"
        f"tree: {tree}\n"
        f"asset_set_sha256: {prepared['asset_set_sha256']}\n"
        f"feed_sha256: {prepared['feed']['sha256']}\n"
    )
    if actions["create_local_annotated_tag"]:
        _run(
            command_runner,
            [
                "git",
                "tag",
                "--annotate",
                TAG_NAME,
                commit,
                "--message",
                tag_message,
            ],
            cwd=checkout,
            stage="annotated tag creation",
        )
        local_tag_exists = True
    if local_tag_exists:
        object_type = _run(
            command_runner,
            ["git", "cat-file", "-t", f"refs/tags/{TAG_NAME}"],
            cwd=checkout,
            stage="local annotated-tag readback",
        ).stdout.strip()
        local_target = _require_hex(
            _run(
                command_runner,
                ["git", "rev-list", "-n", "1", TAG_NAME],
                cwd=checkout,
                stage="local tag target readback",
            ).stdout,
            40,
            field="local tag target",
        )
        if object_type != "tag" or local_target != commit:
            raise ValueError("local annotated tag changed during finalization")
    if actions["push_annotated_tag"]:
        _run(
            command_runner,
            ["git", "push", "origin", f"refs/tags/{TAG_NAME}"],
            cwd=checkout,
            stage="annotated tag push",
        )
        wrote_remote = True
    remote_tag_readback = _run(
        command_runner,
        remote_tag_args,
        cwd=checkout,
        stage="remote annotated-tag readback",
    ).stdout
    if not _parse_remote_tag(remote_tag_readback, commit=commit):
        raise ValueError("remote annotated tag is missing after finalization")

    if actions["create_github_release"]:
        _run(
            command_runner,
            [
                "gh",
                "release",
                "create",
                TAG_NAME,
                "--draft",
                "--repo",
                selected_repository,
                "--verify-tag",
                "--target",
                commit,
                "--title",
                f"CostFlow {RELEASE_VERSION}",
                "--notes",
                f"CostFlow {RELEASE_VERSION} signed release.",
            ],
            cwd=checkout,
            stage="GitHub draft Release creation",
        )
        wrote_remote = True
        draft_view = _run(
            command_runner,
            view_args,
            cwd=checkout,
            stage="GitHub draft Release creation readback",
        )
        draft_payload, _present = _validate_release_view(
            draft_view,
            commit=commit,
            expected_by_name=expected_by_name,
            require_complete_immutable=False,
        )
        if draft_payload["isDraft"] is not True or _present:
            raise ValueError("new GitHub draft Release is not empty and unpublished")
    if not release_immutable:
        for name in missing_assets:
            _run(
                command_runner,
                [
                    "gh",
                    "release",
                    "upload",
                    TAG_NAME,
                    str(Path(str(expected_by_name[name]["path"])).resolve()),
                    "--repo",
                    selected_repository,
                ],
                cwd=checkout,
                stage=f"GitHub asset upload ({name})",
            )
            wrote_remote = True
        complete_draft_view = _run(
            command_runner,
            view_args,
            cwd=checkout,
            stage="GitHub complete draft Release readback",
        )
        draft_payload, draft_assets = _validate_release_view(
            complete_draft_view,
            commit=commit,
            expected_by_name=expected_by_name,
            require_complete_immutable=False,
        )
        if draft_payload["isDraft"] is not True or draft_assets != set(expected_by_name):
            raise ValueError("GitHub Release must be a complete exact draft before publication")
        _run(
            command_runner,
            [
                "gh",
                "release",
                "edit",
                TAG_NAME,
                "--repo",
                selected_repository,
                "--draft=false",
            ],
            cwd=checkout,
            stage="GitHub Release publication",
        )
        wrote_remote = True

    final_view = _run(
        command_runner,
        view_args,
        cwd=checkout,
        stage="GitHub Release final readback",
    )
    release_payload, _present = _validate_release_view(
        final_view,
        commit=commit,
        expected_by_name=expected_by_name,
        require_complete_immutable=True,
    )

    output.mkdir(parents=True, exist_ok=True)
    download_dir = Path(tempfile.mkdtemp(prefix="github-assets-readback-", dir=output))
    for name, expected in expected_by_name.items():
        _run(
            command_runner,
            [
                "gh",
                "release",
                "download",
                TAG_NAME,
                "--repo",
                selected_repository,
                "--pattern",
                name,
                "--dir",
                str(download_dir),
            ],
            cwd=checkout,
            stage=f"GitHub asset download ({name})",
        )
        downloaded = download_dir / name
        if (
            not downloaded.is_file()
            or downloaded.stat().st_size != expected["bytes"]
            or _sha256(downloaded) != expected["sha256"]
        ):
            raise ValueError(f"downloaded GitHub asset bytes drifted: {name}")

    common = {
        "ready": True,
        "release_version": RELEASE_VERSION,
        "binding": binding,
        "asset_set_sha256": prepared["asset_set_sha256"],
    }
    main_receipt = {
        "schema": MAIN_SCHEMA,
        **common,
        "ref": "refs/heads/main",
        "before_commit": remote_main,
        "commit": commit,
        "fast_forward": True,
        "ancestor_verified": True,
    }
    tag_receipt = {
        "schema": TAG_SCHEMA,
        **common,
        "name": TAG_NAME,
        "target_commit": commit,
        "object_type": "tag",
        "annotated": True,
    }
    github_receipt = {
        "schema": GITHUB_RELEASE_SCHEMA,
        **common,
        "tag": TAG_NAME,
        "target_commit": commit,
        "draft": False,
        "prerelease": False,
        "immutable": True,
        "url": str(release_payload["url"]),
        "assets": [
            {
                "name": item["name"],
                "bytes": item["bytes"],
                "sha256": item["sha256"],
            }
            for item in github_assets
        ],
        "download_readback_directory": str(download_dir),
    }
    _write_json_exclusive(receipt_paths["main"], main_receipt)
    _write_json_exclusive(receipt_paths["tag"], tag_receipt)
    _write_json_exclusive(receipt_paths["github"], github_receipt)

    finalized = release_226_tail.finalize_release(
        prepared_manifest_path=prepared_path,
        feed_readback_path=Path(feed_readback_path),
        canary_path=Path(canary_path),
        floor_path=Path(floor_path),
        main_path=receipt_paths["main"],
        tag_path=receipt_paths["tag"],
        github_release_path=receipt_paths["github"],
    )
    return {
        **plan,
        "mode": "apply",
        "terminal_status": "passed",
        "remote_writes": wrote_remote,
        "receipts": {
            name: _file_descriptor(path) for name, path in receipt_paths.items()
        },
        "tail_finalization": finalized,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepared", type=Path, required=True)
    parser.add_argument("--feed-readback", type=Path, required=True)
    parser.add_argument("--canary", type=Path, required=True)
    parser.add_argument("--floor", type=Path, required=True)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--repository")
    parser.add_argument(
        "--readme-checkout", type=Path,
        help="separate linked documentation worktree; required for apply",
    )
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.apply:
            if args.readme_checkout is None:
                raise ValueError("apply requires --readme-checkout for homepage generation")
            args.readme_checkout = args.readme_checkout.resolve()
            if args.readme_checkout == args.checkout.resolve():
                raise ValueError("README worktree must be separate from the frozen source checkout")
            if not Path(__file__).with_name("publish_release_readme.py").is_file():
                raise ValueError("reviewed release operator must contain the documentation publisher")
            # Review before any external effect; generation waits for the real
            # feed/tag readbacks below. Never manufacture published features.
            try:
                from scripts.sync_release_readme import load_review
            except ImportError:
                from sync_release_readme import load_review
            load_review(args.checkout, RELEASE_VERSION)
        result = finalize_git_github(
            prepared_manifest_path=args.prepared,
            feed_readback_path=args.feed_readback,
            canary_path=args.canary,
            floor_path=args.floor,
            checkout_path=args.checkout,
            output_dir=args.output_dir,
            repository=args.repository,
            apply=args.apply,
            confirmation=args.confirm,
        )
    except (ValueError, OSError) as exc:
        print(f"release finalization failed: {exc}", file=os.sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    if args.apply:
        readme_result = subprocess.run(
            [
                os.sys.executable,
                "-m", "scripts.publish_release_readme",
                "--checkout", str(args.readme_checkout),
                "--apply", "--expected-version", RELEASE_VERSION,
                "--verification-receipt", str(args.feed_readback.resolve()),
            ],
            cwd=Path(__file__).resolve().parents[1],
            check=False,
        )
        if readme_result.returncode:
            print(
                "Product finalization completed; homepage publication stopped. "
                "Inspect main/PR state, repair only documentation and rerun Documentation; "
                "do not republish assets.",
                file=os.sys.stderr,
            )
            return 1
        print("Homepage publisher completed; inspect its published or draft-PR result.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
