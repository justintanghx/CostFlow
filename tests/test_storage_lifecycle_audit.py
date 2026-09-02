from __future__ import annotations

import inspect
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts import storage_lifecycle_audit as audit


def _completed(args: list[str], code: int = 0, output: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args, code, stdout=output, stderr="")


def test_literal_candidates_stay_below_the_allowed_parent(tmp_path: Path) -> None:
    child = tmp_path / "candidate"
    child.mkdir()

    assert audit.resolve_literal_candidate(child, allowed_parent=tmp_path) == child.resolve()
    with pytest.raises(ValueError, match="outside allowed parent"):
        audit.resolve_literal_candidate(tmp_path, allowed_parent=tmp_path)
    with pytest.raises((FileNotFoundError, OSError)):
        audit.resolve_literal_candidate(tmp_path / "missing", allowed_parent=tmp_path)


def test_candidate_rows_fail_closed_for_uncommitted_content(tmp_path: Path) -> None:
    candidate = tmp_path / "worktree"
    candidate.mkdir()
    (candidate / "tracked.txt").write_text("payload", encoding="utf-8")

    row = audit.build_candidate_row(
        candidate,
        scope="gate-l",
        git_state={
            "repository": True,
            "merged_to_authority": True,
            "dirty_tracked": 1,
            "untracked": 1,
            "ignored": 0,
            "evidence_complete": True,
        },
    )

    assert row["bytes"] == len("payload")
    assert row["approval_required"] is True
    assert row["permanent_loss_risk"] == "HIGH"


def test_git_inspection_records_identity_and_dirty_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate = tmp_path / "repo"
    candidate.mkdir()
    head = "1" * 40
    authority = "2" * 40

    def fake_git(_path: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        key = tuple(args)
        outputs = {
            ("rev-parse", "--show-toplevel"): str(candidate),
            ("rev-parse", "HEAD"): head,
            ("remote", "get-url", "origin"): "https://github.com/example/costflow.git",
            ("rev-parse", "--verify", "refs/remotes/origin/main^{commit}"): authority,
            ("symbolic-ref", "--quiet", "--short", "HEAD"): "codex/task",
            ("status", "--porcelain=v1", "--untracked-files=all"): " M tracked\n?? new\n",
            ("ls-files", "--others", "--ignored", "--exclude-standard"): "cache.bin\n",
        }
        if key == ("merge-base", "--is-ancestor", head, authority):
            return _completed(args, code=1)
        return _completed(args, output=outputs[key])

    monkeypatch.setattr(audit, "_git", fake_git)
    state = audit.inspect_git_candidate(
        candidate,
        live_authority_commit=authority,
        authority_captured_at=datetime.now(UTC).isoformat(),
        authority_repository_identity="example/costflow",
    )

    assert state["head"] == head
    assert state["branch"] == "codex/task"
    assert state["merged_to_authority"] is False
    assert (state["dirty_tracked"], state["untracked"], state["ignored"]) == (1, 1, 1)
    assert state["evidence_complete"] is True


def test_live_github_readback_is_remote_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    authority = "a" * 40
    calls: list[tuple[str, ...]] = []

    def fake_git(_path: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(tuple(args))
        if args[:2] == ["remote", "get-url"]:
            return _completed(args, output="git@github.com:Example/CostFlow.git\n")
        return _completed(args, output=f"{authority}\trefs/heads/main\n")

    monkeypatch.setattr(audit, "_git", fake_git)
    commit, captured_at, repository = audit.read_live_github_authority(tmp_path)

    assert commit == authority
    assert datetime.fromisoformat(captured_at).tzinfo is not None
    assert repository == "example/costflow"
    assert calls == [
        ("remote", "get-url", "origin"),
        ("ls-remote", "--exit-code", "origin", "refs/heads/main"),
    ]


def test_gate_f_manifest_is_read_only_and_counts_literal_bytes(tmp_path: Path) -> None:
    candidate = tmp_path / "obsolete"
    candidate.mkdir()
    (candidate / "one.bin").write_bytes(b"1234")

    manifest = audit.build_manifest(
        [candidate],
        allowed_parent=tmp_path,
        scope="gate-f",
    )

    assert manifest["mode"] == "read-only"
    assert manifest["total_bytes"] == 4
    assert manifest["approval_required"] is True
    assert manifest["candidates"][0]["permanent_loss_risk"] == "MEDIUM"


def test_audit_module_contains_no_delete_mode() -> None:
    source = inspect.getsource(audit).casefold()
    forbidden = ("rmtree(", ".unlink(", "git clean", "reset --hard", "docker system prune")

    assert not any(token in source for token in forbidden)
