"""Create read-only Gate-L/Gate-F storage inventory manifests.

This module intentionally has no cleanup mode. It resolves literal candidates,
measures their contents without following links, and records permanent-loss
risk for later human approval.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SCHEMA = "costflow.storage_lifecycle_audit.v2"
_GIT_OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
LITERAL_COLUMNS = ("relative_path", "kind", "device", "inode", "uid", "gid", "mode", "size", "blocks", "links", "mtime_ns")


def literal_stat(relative: str, info: os.stat_result) -> list[Any]:
    kind = "d" if stat.S_ISDIR(info.st_mode) else "f" if stat.S_ISREG(info.st_mode) else "l" if stat.S_ISLNK(info.st_mode) else "other"
    return [relative, kind, info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode,
            info.st_size, info.st_blocks, info.st_nlink, info.st_mtime_ns]


def literal_mounts() -> list[Path]:
    """Read mount identities, including same-device bind mounts, without output."""
    rows = Path("/proc/self/mountinfo").read_text().splitlines()
    return [Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), row.split()[4])) for row in rows]


def literal_directory_fd(path: Path, identities: Mapping[str, list[int]] | None = None) -> tuple[int, dict[str, list[int]]]:
    """Open from / one no-follow component at a time; capture/verify identities."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("literal directory path rejected")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open("/", flags)
    current, observed = Path("/"), {}
    try:
        for component in (None, *path.parts[1:]):
            if component is not None:
                nested = os.open(component, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = nested
                current = current / component
            info = os.fstat(descriptor)
            identity = [info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode]
            if identities is not None and identities.get(str(current)) != identity:
                raise ValueError("literal ancestor identity changed")
            observed[str(current)] = identity
        return descriptor, observed
    except BaseException:
        os.close(descriptor)
        raise


def literal_tree_inventory(path: Path, *, deadline: float, maximum_entries: int = 30000,
        identities: Mapping[str, list[int]] | None = None) -> list[list[Any]]:
    """Read one same-device tree through no-follow directory FDs; never mutate it.

    Symlink leaves are inventoried without reading their target. Directory/mount
    escapes, special files, changing roots, excessive entries and time fail closed.
    """
    path = path.absolute()
    if path.resolve(strict=True) != path or path == Path(path.anchor):
        raise ValueError("literal inventory root rejected")
    if any(mount == path or path in mount.parents for mount in literal_mounts()):
        raise ValueError("literal inventory mount rejected")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor, _ = literal_directory_fd(path, identities)
    rows: list[list[Any]] = []
    pending = [(descriptor, "")]
    try:
        opened = os.fstat(descriptor)
        rows.append(literal_stat("", opened))
        while pending:
            directory, relative = pending.pop()
            try:
                for name in sorted(os.listdir(directory)):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("literal inventory deadline")
                    if len(rows) >= maximum_entries or not name or any(c in name for c in ("/", "\n", "\r")):
                        raise ValueError("literal inventory entry bound")
                    child = relative + "/" + name if relative else name
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    row = literal_stat(child, info)
                    if info.st_dev != opened.st_dev or row[1] == "other":
                        raise ValueError("literal inventory device or type rejected")
                    rows.append(row)
                    if row[1] == "d":
                        if len(pending) >= 256:
                            raise ValueError("literal inventory descriptor bound")
                        nested = os.open(name, flags, dir_fd=directory)
                        actual = os.fstat(nested)
                        if (actual.st_dev, actual.st_ino) != (info.st_dev, info.st_ino):
                            os.close(nested)
                            raise ValueError("literal inventory directory changed")
                        pending.append((nested, child))
            finally:
                os.close(directory)
    finally:
        for directory, _ in pending:
            os.close(directory)
    return rows


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _has_reparse_attribute(info: os.stat_result) -> bool:
    attribute = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(attribute and getattr(info, "st_file_attributes", 0) & attribute)


def _path_is_link_like(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    junction = getattr(path, "is_junction", None)
    return bool(path.is_symlink() or (junction and junction()) or _has_reparse_attribute(info))


def resolve_literal_candidate(path: Path, *, allowed_parent: Path) -> Path:
    """Resolve one existing literal child and reject roots or parent escapes."""

    literal = path.absolute()
    if _path_is_link_like(literal):
        raise ValueError("candidate must not be a symlink, junction, or reparse point")
    resolved = path.resolve(strict=True)
    parent = allowed_parent.resolve(strict=True)
    if resolved == Path(resolved.anchor):
        raise ValueError("refusing to audit a filesystem root as a cleanup candidate")
    if resolved == parent or not _is_relative_to(resolved, parent):
        raise ValueError("candidate is outside allowed parent")
    return resolved


def _evidence_error(*, stage: str, path: Path, exc: BaseException) -> dict[str, str]:
    """Return a stable error without copying exception text into a manifest."""

    return {
        "stage": stage,
        "path": str(path),
        "error_type": type(exc).__name__,
    }


def _size_without_following_links(path: Path) -> tuple[int, list[dict[str, str]]]:
    """Measure a literal path and retain every incomplete-read signal."""

    errors: list[dict[str, str]] = []
    try:
        root_stat = path.lstat()
    except OSError as exc:
        return 0, [_evidence_error(stage="lstat", path=path, exc=exc)]
    if stat.S_ISLNK(root_stat.st_mode) or _has_reparse_attribute(root_stat):
        return 0, [
            {
                "stage": "root_reparse_point",
                "path": str(path),
                "error_type": "UnsafeReparsePoint",
            }
        ]
    if stat.S_ISREG(root_stat.st_mode):
        return root_stat.st_size, errors
    if not stat.S_ISDIR(root_stat.st_mode):
        return root_stat.st_size, errors
    total = 0
    pending = [path]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    entry_path = Path(entry.path)
                    try:
                        entry_info = entry.stat(follow_symlinks=False)
                        is_junction = getattr(entry, "is_junction", None)
                        if (
                            entry.is_symlink()
                            or (is_junction and is_junction())
                            or _has_reparse_attribute(entry_info)
                        ):
                            errors.append(
                                {
                                    "stage": "nested_reparse_point",
                                    "path": str(entry_path),
                                    "error_type": "UnsafeReparsePoint",
                                }
                            )
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry_path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry_info.st_size
                    except OSError as exc:
                        errors.append(
                            _evidence_error(stage="directory_entry", path=entry_path, exc=exc)
                        )
        except OSError as exc:
            errors.append(_evidence_error(stage="scandir", path=current, exc=exc))
    return total, errors


def build_candidate_row(
    path: Path,
    *,
    scope: str,
    git_state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Describe one exact candidate without proposing or performing a mutation."""

    resolved = path.resolve(strict=True)
    state = dict(git_state or {})
    dirty = int(state.get("dirty_tracked") or 0)
    untracked = int(state.get("untracked") or 0)
    ignored = int(state.get("ignored") or 0)
    merged = state.get("merged_to_authority") is True
    measured_bytes, size_errors = _size_without_following_links(resolved)
    errors = [*list(state.get("errors") or []), *size_errors]
    if errors or state.get("evidence_complete") is False:
        risk = "UNKNOWN"
    elif dirty or untracked or ignored:
        risk = "HIGH"
    elif state.get("repository") is True and merged:
        risk = "LOW"
    elif state:
        risk = "HIGH"
    else:
        risk = "MEDIUM"
    return {
        "path": str(resolved),
        "scope": scope,
        "kind": "directory" if resolved.is_dir() else "file",
        "bytes": measured_bytes,
        "git": state or None,
        "evidence_complete": not errors and state.get("evidence_complete") is not False,
        "errors": errors,
        "approval_required": True,
        "permanent_loss_risk": risk,
    }


def _git(workdir: Path, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    command = ["git", "-C", str(workdir), *args]
    try:
        return subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(command, -1, stdout="", stderr="")


def _git_command_error(stage: str, result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    return {
        "stage": stage,
        "error_type": "GitCommandFailed",
        "returncode": result.returncode,
    }


def _remote_host(remote_url: str) -> str | None:
    """Extract a host without retaining credentials or the full remote URL."""

    value = remote_url.strip()
    if not value:
        return None
    if "://" in value:
        return urlsplit(value).hostname
    match = re.match(r"^(?:[^@/:]+@)?([^/:]+):.+$", value)
    return match.group(1) if match else None


def _github_repository_identity(remote_url: str) -> str | None:
    """Return a case-insensitive owner/repository identity without credentials."""

    value = remote_url.strip()
    if (_remote_host(value) or "").casefold() != "github.com":
        return None
    if "://" in value:
        path = urlsplit(value).path
    else:
        match = re.match(r"^(?:[^@/:]+@)?github\.com:(.+)$", value, re.IGNORECASE)
        path = match.group(1) if match else ""
    parts = [part for part in path.strip("/").split("/") if part]
    if len(parts) != 2:
        return None
    owner, repository = parts
    if repository.casefold().endswith(".git"):
        repository = repository[:-4]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(
        r"[A-Za-z0-9_.-]+", repository
    ):
        return None
    return f"{owner}/{repository}".casefold()


def read_live_github_authority(
    repository: Path,
    *,
    authority_ref: str = "origin/main",
) -> tuple[str, str, str]:
    """Query the current GitHub branch head without mutating local refs."""

    if "/" not in authority_ref or authority_ref.startswith("refs/"):
        raise ValueError("authority ref must be a remote-tracking name")
    remote_name, remote_branch = authority_ref.split("/", 1)
    remote_result = _git(repository, ["remote", "get-url", remote_name])
    repository_identity = (
        _github_repository_identity(remote_result.stdout) if remote_result.returncode == 0 else None
    )
    if repository_identity is None:
        raise ValueError("authority remote must resolve to github.com")
    result = _git(
        repository,
        ["ls-remote", "--exit-code", remote_name, f"refs/heads/{remote_branch}"],
    )
    rows = [row.split() for row in result.stdout.splitlines() if row.strip()]
    if (
        result.returncode != 0
        or len(rows) != 1
        or len(rows[0]) != 2
        or rows[0][1] != f"refs/heads/{remote_branch}"
        or not _GIT_OID.fullmatch(rows[0][0].lower())
    ):
        raise ValueError("live GitHub authority readback is incomplete")
    return rows[0][0].lower(), datetime.now(UTC).isoformat(), repository_identity


def inspect_git_candidate(
    path: Path,
    *,
    authority_ref: str = "origin/main",
    live_authority_commit: str | None = None,
    authority_captured_at: str | None = None,
    authority_repository_identity: str | None = None,
) -> dict[str, Any]:
    """Inspect Git state against a caller-supplied live GitHub readback."""

    errors: list[dict[str, Any]] = []
    if "/" not in authority_ref or authority_ref.startswith("refs/"):
        return {
            "repository": None,
            "authority_ref": authority_ref,
            "evidence_complete": False,
            "errors": [
                {
                    "stage": "authority_ref",
                    "error_type": "InvalidRemoteTrackingRef",
                }
            ],
        }
    remote_name, remote_branch = authority_ref.split("/", 1)
    if not remote_name or not remote_branch:
        return {
            "repository": None,
            "authority_ref": authority_ref,
            "evidence_complete": False,
            "errors": [
                {
                    "stage": "authority_ref",
                    "error_type": "InvalidRemoteTrackingRef",
                }
            ],
        }

    root_result = _git(path, ["rev-parse", "--show-toplevel"])
    if root_result.returncode != 0:
        return {
            "repository": None,
            "authority_ref": authority_ref,
            "evidence_complete": False,
            "errors": [_git_command_error("repository", root_result)],
        }
    repository_root = Path(root_result.stdout.strip()).resolve()
    candidate_root = path.resolve()
    repository_root_matches_candidate = repository_root == candidate_root
    if not repository_root_matches_candidate:
        errors.append(
            {
                "stage": "repository_root",
                "error_type": "CandidateNotRepositoryRoot",
            }
        )

    head_result = _git(path, ["rev-parse", "HEAD"])
    if head_result.returncode != 0:
        errors.append(_git_command_error("head", head_result))
    head = head_result.stdout.strip() if head_result.returncode == 0 else None

    remote_result = _git(path, ["remote", "get-url", remote_name])
    remote_host = None
    candidate_repository_identity = None
    if remote_result.returncode != 0:
        errors.append(_git_command_error("authority_remote", remote_result))
    else:
        remote_host = _remote_host(remote_result.stdout)
        candidate_repository_identity = _github_repository_identity(remote_result.stdout)
        if remote_host is None or remote_host.casefold() != "github.com":
            errors.append(
                {
                    "stage": "authority_remote",
                    "error_type": "NonGitHubAuthorityRemote",
                }
            )
        elif (
            not authority_repository_identity
            or candidate_repository_identity != authority_repository_identity.casefold()
        ):
            errors.append(
                {
                    "stage": "authority_remote",
                    "error_type": "CrossRepositoryAuthority",
                }
            )

    canonical_ref = f"refs/remotes/{remote_name}/{remote_branch}"
    authority_result = _git(path, ["rev-parse", "--verify", f"{canonical_ref}^{{commit}}"])
    if authority_result.returncode != 0:
        errors.append(_git_command_error("authority_ref", authority_result))
    tracking_commit = authority_result.stdout.strip() if authority_result.returncode == 0 else None

    authority_commit = str(live_authority_commit or "").strip().lower()
    if not _GIT_OID.fullmatch(authority_commit):
        authority_commit = ""
        errors.append(
            {
                "stage": "live_authority_commit",
                "error_type": "MissingLiveAuthorityCommit",
            }
        )
    captured_at = str(authority_captured_at or "").strip()
    try:
        parsed_captured_at = datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
        if parsed_captured_at.tzinfo is None:
            raise ValueError("timezone missing")
        parsed_captured_at = parsed_captured_at.astimezone(UTC)
        age = datetime.now(UTC) - parsed_captured_at
        if age.total_seconds() < -60 or age.total_seconds() > 600:
            raise ValueError("capture time is stale or from the future")
        captured_at = parsed_captured_at.isoformat()
    except ValueError:
        captured_at = ""
        errors.append(
            {
                "stage": "authority_captured_at",
                "error_type": "InvalidAuthorityCaptureTime",
            }
        )
    if tracking_commit and authority_commit and tracking_commit != authority_commit:
        errors.append(
            {
                "stage": "authority_ref",
                "error_type": "StaleRemoteTrackingRef",
            }
        )

    branch_result = _git(path, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    if branch_result.returncode not in (0, 1):
        errors.append(_git_command_error("branch", branch_result))
    status = _git(path, ["status", "--porcelain=v1", "--untracked-files=all"])
    if status.returncode != 0:
        errors.append(_git_command_error("status", status))
    ignored = _git(path, ["ls-files", "--others", "--ignored", "--exclude-standard"])
    if ignored.returncode != 0:
        errors.append(_git_command_error("ignored", ignored))

    merged_to_authority: bool | None = None
    if (
        head
        and repository_root_matches_candidate
        and authority_commit
        and tracking_commit == authority_commit
        and candidate_repository_identity == str(authority_repository_identity or "").casefold()
    ):
        ancestor = _git(path, ["merge-base", "--is-ancestor", head, authority_commit])
        if ancestor.returncode == 0:
            merged_to_authority = True
        elif ancestor.returncode == 1:
            merged_to_authority = False
        else:
            errors.append(_git_command_error("authority_reachability", ancestor))

    rows = [line for line in status.stdout.splitlines() if line] if status.returncode == 0 else []
    return {
        "repository": True,
        "repository_root": str(repository_root),
        "repository_root_matches_candidate": repository_root_matches_candidate,
        "head": head,
        "branch": branch_result.stdout.strip() if branch_result.returncode == 0 else None,
        "detached": branch_result.returncode != 0,
        "authority_ref": authority_ref,
        "authority_commit": authority_commit or None,
        "authority_tracking_commit": tracking_commit,
        "authority_captured_at": captured_at or None,
        "authority_source": "caller-supplied git ls-remote readback",
        "authority_remote_host": remote_host,
        "authority_repository_identity": authority_repository_identity,
        "candidate_repository_identity": candidate_repository_identity,
        "merged_to_authority": merged_to_authority,
        "dirty_tracked": (
            sum(1 for row in rows if not row.startswith("??")) if status.returncode == 0 else None
        ),
        "untracked": (
            sum(1 for row in rows if row.startswith("??")) if status.returncode == 0 else None
        ),
        "ignored": (
            len([line for line in ignored.stdout.splitlines() if line])
            if ignored.returncode == 0
            else None
        ),
        "evidence_complete": not errors,
        "errors": errors,
    }


def build_manifest(
    candidates: Sequence[Path],
    *,
    allowed_parent: Path,
    scope: str,
    authority_ref: str = "origin/main",
    live_authority_commit: str | None = None,
    authority_captured_at: str | None = None,
    authority_repository_identity: str | None = None,
) -> dict[str, Any]:
    parent = allowed_parent.resolve(strict=True)
    rows: list[dict[str, Any]] = []
    for candidate in candidates:
        try:
            resolved = resolve_literal_candidate(candidate, allowed_parent=parent)
            candidate_mode = resolved.lstat().st_mode
            state = (
                inspect_git_candidate(
                    resolved,
                    authority_ref=authority_ref,
                    live_authority_commit=live_authority_commit,
                    authority_captured_at=authority_captured_at,
                    authority_repository_identity=authority_repository_identity,
                )
                if scope == "gate-l" and stat.S_ISDIR(candidate_mode)
                else None
            )
            rows.append(build_candidate_row(resolved, scope=scope, git_state=state))
        except (OSError, ValueError) as exc:
            rows.append(
                {
                    "path": str(candidate.absolute()),
                    "scope": scope,
                    "kind": "unknown",
                    "bytes": None,
                    "git": None,
                    "evidence_complete": False,
                    "errors": [_evidence_error(stage="resolve_candidate", path=candidate, exc=exc)],
                    "approval_required": True,
                    "permanent_loss_risk": "UNKNOWN",
                }
            )
            continue
    errors = [{"candidate": row["path"], **error} for row in rows for error in row["errors"]]
    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "read-only",
        "allowed_parent": str(parent),
        "authority_ref": authority_ref,
        "live_authority_commit": live_authority_commit,
        "authority_captured_at": authority_captured_at,
        "authority_repository_identity": authority_repository_identity,
        "candidates": rows,
        "total_bytes": sum(row["bytes"] or 0 for row in rows),
        "evidence_complete": not errors,
        "errors": errors,
        "approval_required": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=("gate-l", "gate-f"), required=True)
    parser.add_argument("--allowed-parent", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, action="append", required=True)
    parser.add_argument("--authority-ref", default="origin/main")
    parser.add_argument("--authority-repository", type=Path)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    live_authority_commit = None
    authority_captured_at = None
    authority_repository_identity = None
    if args.scope == "gate-l":
        if args.authority_repository is None:
            parser.error("gate-l requires --authority-repository for live git ls-remote")
        (
            live_authority_commit,
            authority_captured_at,
            authority_repository_identity,
        ) = read_live_github_authority(
            args.authority_repository,
            authority_ref=args.authority_ref,
        )
    report = build_manifest(
        args.candidate,
        allowed_parent=args.allowed_parent,
        scope=args.scope,
        authority_ref=args.authority_ref,
        live_authority_commit=live_authority_commit,
        authority_captured_at=authority_captured_at,
        authority_repository_identity=authority_repository_identity,
    )
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.json_out:
        output = args.json_out.resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        try:
            with output.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        except FileExistsError as exc:
            raise ValueError(f"refusing to overwrite audit manifest: {output}") from exc
    else:
        print(payload, end="")
    return 0 if report["evidence_complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
