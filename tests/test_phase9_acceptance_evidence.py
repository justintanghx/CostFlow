from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_acceptance_evidence as mod  # noqa: E402


def _evidence_files(tmp_path: Path, required: tuple[str, ...]) -> dict[str, list[str]]:
    refs: dict[str, list[str]] = {}
    for key in required:
        path = tmp_path / f"{key}.png"
        path.write_bytes(b"proof")
        refs[key] = [str(path)]
    return refs


def test_multi_machine_evidence_fails_closed_without_files(tmp_path: Path) -> None:
    payload = mod.collect_acceptance_evidence(
        "multi-machine",
        passed_checks=set(mod.MULTI_MACHINE_CHECKS),
        evidence_refs={},
        artifact_dir=tmp_path,
    )

    assert payload["ready"] is False
    assert payload["two_real_machines"] is True
    assert "two_real_machines has no evidence reference" in payload["blocking_failures"]


def test_multi_machine_evidence_passes_with_all_flags_and_files(tmp_path: Path) -> None:
    payload = mod.collect_acceptance_evidence(
        "multi-machine",
        passed_checks=set(mod.MULTI_MACHINE_CHECKS),
        evidence_refs=_evidence_files(tmp_path, mod.MULTI_MACHINE_CHECKS),
        artifact_dir=tmp_path,
        operator="phase9",
    )

    assert payload["ready"] is True
    assert payload["blocking_failures"] == []
    assert payload["operator"] == "phase9"
    assert all(payload[key] is True for key in mod.MULTI_MACHINE_CHECKS)


def test_admin_workflow_evidence_requires_every_check(tmp_path: Path) -> None:
    refs = _evidence_files(tmp_path, mod.ADMIN_WORKFLOW_CHECKS)
    passed = set(mod.ADMIN_WORKFLOW_CHECKS) - {"force_offline"}

    payload = mod.collect_acceptance_evidence(
        "admin-workflow",
        passed_checks=passed,
        evidence_refs=refs,
        artifact_dir=tmp_path,
    )

    assert payload["ready"] is False
    assert payload["force_offline"] is False
    assert "force_offline was not explicitly marked pass" in payload["blocking_failures"]


def test_cli_writes_ready_admin_workflow_artifact(tmp_path: Path) -> None:
    refs = _evidence_files(tmp_path, mod.ADMIN_WORKFLOW_CHECKS)
    out = tmp_path / "admin.json"
    argv = ["admin-workflow", "--artifact-dir", str(tmp_path), "--json-out", str(out)]
    for key, paths in refs.items():
        argv.extend(["--pass-check", key, "--evidence", f"{key}={paths[0]}"])

    exit_code = mod.main(argv)
    payload = json.loads(out.read_text(encoding="utf-8"))

    assert exit_code == 0
    assert payload["ready"] is True
    assert payload["server_audit_visible"] is True
