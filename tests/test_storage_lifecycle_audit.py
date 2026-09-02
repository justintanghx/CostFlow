from __future__ import annotations

import hashlib
import inspect
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts import storage_lifecycle_audit as audit

ROOT = Path(__file__).resolve().parents[1]
AUTHORITY_CAPTURED_AT = datetime.now(UTC).isoformat()


def _git(path: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _repository(path: Path, *, remote_url: str = "https://github.com/example/costflow.git") -> Path:
    path.mkdir()
    _git(path, "init", "--initial-branch=main")
    _git(path, "config", "user.email", "storage-audit@example.invalid")
    _git(path, "config", "user.name", "Storage Audit Test")
    (path / "tracked.txt").write_text("tracked\n", encoding="utf-8")
    _git(path, "add", "tracked.txt")
    _git(path, "commit", "-m", "initial")
    _git(path, "remote", "add", "origin", remote_url)
    _git(path, "update-ref", "refs/remotes/origin/main", "HEAD")
    return path


def _git_output(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _inspect(
    path: Path,
    *,
    authority_ref: str = "origin/main",
    live_authority_commit: str | None = None,
) -> dict[str, object]:
    commit = live_authority_commit or _git_output(path, "rev-parse", "refs/remotes/origin/main")
    return audit.inspect_git_candidate(
        path,
        authority_ref=authority_ref,
        live_authority_commit=commit,
        authority_captured_at=AUTHORITY_CAPTURED_AT,
        authority_repository_identity="example/costflow",
    )


def test_literal_candidate_rejects_roots_and_unresolved_paths(tmp_path: Path) -> None:
    child = tmp_path / "candidate"
    child.mkdir()

    assert audit.resolve_literal_candidate(child, allowed_parent=tmp_path) == child.resolve()
    with pytest.raises(ValueError, match="filesystem root"):
        audit.resolve_literal_candidate(Path(child.anchor), allowed_parent=tmp_path)
    with pytest.raises(ValueError, match="outside allowed parent"):
        audit.resolve_literal_candidate(tmp_path.parent, allowed_parent=tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="Windows junction semantics")
def test_size_scan_skips_junction_and_root_junction_is_rejected(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "large.bin").write_bytes(b"outside-bytes")
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "inside.bin").write_bytes(b"inside")
    junction = candidate / "linked-outside"
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
        check=False,
        capture_output=True,
        text=True,
    )
    if created.returncode != 0:
        pytest.skip("junction creation is unavailable")

    measured, errors = audit._size_without_following_links(candidate)

    assert measured == len(b"inside")
    assert errors == [
        {
            "stage": "nested_reparse_point",
            "path": str(junction),
            "error_type": "UnsafeReparsePoint",
        }
    ]
    row = audit.build_candidate_row(
        candidate,
        scope="gate-l",
        git_state={"repository": True, "merged_to_authority": True, "errors": []},
    )
    assert row["evidence_complete"] is False
    assert row["permanent_loss_risk"] == "UNKNOWN"
    with pytest.raises(ValueError, match="junction"):
        audit.resolve_literal_candidate(junction, allowed_parent=candidate)


def test_manifest_rows_are_read_only_and_classify_dirty_loss_risk(tmp_path: Path) -> None:
    candidate = tmp_path / "worktree"
    candidate.mkdir()
    (candidate / "payload.bin").write_bytes(b"abc")

    row = audit.build_candidate_row(
        candidate,
        scope="gate-l",
        git_state={
            "head": "a" * 40,
            "branch": "codex/example",
            "repository": True,
            "merged_to_authority": False,
            "dirty_tracked": 1,
            "untracked": 2,
            "ignored": 3,
            "evidence_complete": True,
            "errors": [],
        },
    )

    assert row["path"] == str(candidate.resolve())
    assert row["bytes"] == 3
    assert row["evidence_complete"] is True
    assert row["errors"] == []
    assert row["approval_required"] is True
    assert row["permanent_loss_risk"] == "HIGH"
    assert "delete_command" not in row


def test_permission_and_disappearing_path_errors_are_not_silently_skipped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    real_scandir = os.scandir

    def denied(path: str | os.PathLike[str]):
        if Path(path) == candidate:
            raise PermissionError("not included in manifest")
        return real_scandir(path)

    monkeypatch.setattr(audit.os, "scandir", denied)
    row = audit.build_candidate_row(candidate, scope="gate-f")

    assert row["bytes"] == 0
    assert row["evidence_complete"] is False
    assert row["permanent_loss_risk"] == "UNKNOWN"
    assert row["errors"] == [
        {
            "stage": "scandir",
            "path": str(candidate.resolve()),
            "error_type": "PermissionError",
        }
    ]

    missing = tmp_path / "disappeared"
    report = audit.build_manifest(
        [missing],
        allowed_parent=tmp_path,
        scope="gate-f",
    )
    assert report["evidence_complete"] is False
    assert report["candidates"][0]["permanent_loss_risk"] == "UNKNOWN"
    assert report["errors"][0]["stage"] == "resolve_candidate"
    assert report["errors"][0]["error_type"] == "FileNotFoundError"


def test_git_reachability_uses_verified_github_remote_tracking_ref(tmp_path: Path) -> None:
    repository = _repository(tmp_path / "repository")

    state = _inspect(repository)
    row = audit.build_candidate_row(repository, scope="gate-l", git_state=state)

    assert state["authority_ref"] == "origin/main"
    assert state["authority_remote_host"] == "github.com"
    assert state["authority_commit"] == state["head"]
    assert state["authority_tracking_commit"] == state["authority_commit"]
    assert state["authority_source"] == "caller-supplied git ls-remote readback"
    assert state["merged_to_authority"] is True
    assert state["evidence_complete"] is True
    assert state["errors"] == []
    assert row["permanent_loss_risk"] == "LOW"


def test_non_github_or_missing_authority_evidence_fails_closed(tmp_path: Path) -> None:
    wrong_remote = _repository(
        tmp_path / "wrong-remote",
        remote_url="https://gitlab.example.invalid/example/costflow.git",
    )
    state = _inspect(wrong_remote)
    row = audit.build_candidate_row(wrong_remote, scope="gate-l", git_state=state)

    assert state["evidence_complete"] is False
    assert state["merged_to_authority"] is None
    assert {error["error_type"] for error in state["errors"]} == {"NonGitHubAuthorityRemote"}
    assert row["permanent_loss_risk"] == "UNKNOWN"
    assert row["errors"]

    invalid_ref = _inspect(wrong_remote, authority_ref="main")
    assert invalid_ref["evidence_complete"] is False
    assert invalid_ref["errors"][0]["error_type"] == "InvalidRemoteTrackingRef"


def test_unmerged_head_is_high_risk_even_with_complete_authority_evidence(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path / "repository")
    (repository / "tracked.txt").write_text("changed\n", encoding="utf-8")
    _git(repository, "add", "tracked.txt")
    _git(repository, "commit", "-m", "local-only")

    state = _inspect(repository)
    row = audit.build_candidate_row(repository, scope="gate-l", git_state=state)

    assert state["evidence_complete"] is True
    assert state["merged_to_authority"] is False
    assert row["permanent_loss_risk"] == "HIGH"


def test_stale_tracking_ref_or_missing_live_readback_is_unknown(tmp_path: Path) -> None:
    repository = _repository(tmp_path / "repository")
    live_commit = _git_output(repository, "rev-parse", "refs/remotes/origin/main")
    (repository / "tracked.txt").write_text("remote moved\n", encoding="utf-8")
    _git(repository, "add", "tracked.txt")
    _git(repository, "commit", "-m", "remote-moved")
    _git(repository, "update-ref", "refs/remotes/origin/main", "HEAD")

    stale = _inspect(repository, live_authority_commit=live_commit)
    stale_row = audit.build_candidate_row(repository, scope="gate-l", git_state=stale)
    assert stale["merged_to_authority"] is None
    assert {error["error_type"] for error in stale["errors"]} == {"StaleRemoteTrackingRef"}
    assert stale_row["permanent_loss_risk"] == "UNKNOWN"

    missing = audit.inspect_git_candidate(
        repository, authority_repository_identity="example/costflow"
    )
    missing_row = audit.build_candidate_row(repository, scope="gate-l", git_state=missing)
    assert missing["evidence_complete"] is False
    assert {error["error_type"] for error in missing["errors"]} == {
        "MissingLiveAuthorityCommit",
        "InvalidAuthorityCaptureTime",
    }
    assert missing_row["permanent_loss_risk"] == "UNKNOWN"

    stale_time = audit.inspect_git_candidate(
        repository,
        live_authority_commit=_git_output(repository, "rev-parse", "refs/remotes/origin/main"),
        authority_captured_at=(datetime.now(UTC) - timedelta(hours=1)).isoformat(),
        authority_repository_identity="example/costflow",
    )
    assert "InvalidAuthorityCaptureTime" in {error["error_type"] for error in stale_time["errors"]}


def test_live_github_authority_is_queried_without_refreshing_local_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = _repository(tmp_path / "repository")
    expected = _git_output(repository, "rev-parse", "HEAD")
    calls: list[tuple[str, ...]] = []
    real_git = audit._git

    def fake_git(path: Path, args: list[str]):
        calls.append(tuple(args))
        if args[:2] == ["ls-remote", "--exit-code"]:
            return subprocess.CompletedProcess(
                ["git"], 0, stdout=f"{expected}\trefs/heads/main\n", stderr=""
            )
        return real_git(path, args)

    monkeypatch.setattr(audit, "_git", fake_git)
    commit, captured_at, repository_identity = audit.read_live_github_authority(repository)

    assert commit == expected
    assert datetime.fromisoformat(captured_at).tzinfo is not None
    assert repository_identity == "example/costflow"
    assert any(call[:2] == ("ls-remote", "--exit-code") for call in calls)
    assert not any("fetch" in call for call in calls)


def test_git_candidate_rejects_cross_repository_authority(tmp_path: Path) -> None:
    candidate = _repository(
        tmp_path / "candidate",
        remote_url="git@github.com:someone/forked-costflow.git",
    )
    state = audit.inspect_git_candidate(
        candidate,
        live_authority_commit=_git_output(candidate, "rev-parse", "HEAD"),
        authority_captured_at=AUTHORITY_CAPTURED_AT,
        authority_repository_identity="example/costflow",
    )

    assert state["evidence_complete"] is False
    assert state["merged_to_authority"] is None
    assert "CrossRepositoryAuthority" in {error["error_type"] for error in state["errors"]}


def test_git_candidate_subdirectory_is_never_low_risk(tmp_path: Path) -> None:
    repository = _repository(tmp_path / "repository")
    child = repository / "nested"
    child.mkdir()

    state = _inspect(child)
    row = audit.build_candidate_row(child, scope="gate-l", git_state=state)

    assert state["repository_root_matches_candidate"] is False
    assert state["merged_to_authority"] is None
    assert "CandidateNotRepositoryRoot" in {error["error_type"] for error in state["errors"]}
    assert row["evidence_complete"] is False
    assert row["permanent_loss_risk"] == "UNKNOWN"


def test_failed_git_command_is_explicit_unknown_risk(tmp_path: Path) -> None:
    candidate = tmp_path / "not-a-repository"
    candidate.mkdir()

    state = audit.inspect_git_candidate(candidate)
    row = audit.build_candidate_row(candidate, scope="gate-l", git_state=state)

    assert state["repository"] is None
    assert state["evidence_complete"] is False
    assert state["errors"][0]["stage"] == "repository"
    assert row["permanent_loss_risk"] == "UNKNOWN"
    assert row["errors"]


def test_audit_module_contains_no_destructive_filesystem_or_git_operation() -> None:
    source = inspect.getsource(audit).casefold()
    forbidden = (
        "rmtree(",
        ".unlink(",
        "remove-item",
        "git clean",
        "reset --hard",
        "docker system prune",
        "shutil.move",
    )

    assert not any(token in source for token in forbidden)


@pytest.mark.parametrize(
    "index_name",
    [
        "gate-l-v2-index-20260902.json",
        "gate-l-v2r1-index-20260902.json",
        "gate-l-v2r2-index-20260902.json",
    ],
)
def test_gate_l_v2_indexes_bind_each_immutable_manifest(index_name: str) -> None:
    index_path = ROOT / "ops" / "manifests" / index_name
    index = json.loads(index_path.read_text(encoding="utf-8"))

    assert index["schema"] == "costflow.gate_l_audit_index.v1"
    assert index["destructive_actions_performed"] is False
    assert index["summary"]["low_risk_is_not_delete_authority"] is True
    totals = {
        "candidates": 0,
        "total_bytes": 0,
        "high_risk": 0,
        "low_risk": 0,
        "unknown_risk": 0,
        "evidence_errors": 0,
    }
    for entry in index["manifests"]:
        path = ROOT / Path(entry["file"])
        raw = path.read_bytes()
        assert hashlib.sha256(raw).hexdigest() == entry["sha256"]
        totals["candidates"] += entry["candidates"]
        totals["total_bytes"] += entry["total_bytes"]
        totals["high_risk"] += entry["risk"]["high"]
        totals["low_risk"] += entry["risk"]["low"]
        totals["unknown_risk"] += entry["risk"]["unknown"]
        totals["evidence_errors"] += entry["error_count"]

    assert totals == {key: index["summary"][key] for key in totals}
