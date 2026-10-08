"""The cloud preparation receipt must never certify operational execution."""

import copy
import hashlib
import json
import sys
from pathlib import Path

from scripts.cloud_full_plan_preflight import FIELDS, ROOT, evaluate, main

TEMPLATE = ROOT / "docs" / "cloud_full_plan_manifest.template.json"
IDENTITY = ("a" * 40, "b" * 40, True)


def _filled(tmp_path: Path):
    manifest = copy.deepcopy(json.loads(TEMPLATE.read_text(encoding="utf-8")))
    manifest["source"] = {
        "commit": IDENTITY[0], "tree": IDENTITY[1],
        "lock_sha256": hashlib.sha256((ROOT / "requirements/cloud-locks.json").read_bytes()).hexdigest(),
    }
    record = tmp_path / "operator-record.json"
    record.write_text('{"status":"illustrative; not accepted"}\n', encoding="utf-8")
    evidence = {"path": str(record), "sha256": hashlib.sha256(record.read_bytes()).hexdigest()}
    manifest["cost_policy"]["included_usage"] = dict(evidence)
    manifest["cost_policy"]["overage_block"] = dict(evidence)
    for section, spec in FIELDS.items():
        for field in spec["text"]:
            manifest[section][field] = f"{section}-{field}"
        for field in spec["evidence"]:
            manifest[section][field] = dict(evidence)
    manifest["staging"]["api_url"] = "https://stage.example.test"
    manifest["staging"]["tls_hostname"] = "stage.example.test"
    manifest["staging"]["test_data_kind"] = "synthetic"
    manifest["signing"]["certificate_thumbprint"] = "c" * 40
    manifest["restore"]["production_provider"] = "Tencent Lighthouse"
    return manifest, record


def test_blank_manifest_blocks_every_operational_gate():
    result = evaluate(json.loads(TEMPLATE.read_text(encoding="utf-8")), identity=IDENTITY)
    assert result["status"] == "blocked"
    assert result["operational_gates_verified"] is False
    assert {"staging.approval", "windows.license", "signing.subject_eligibility",
            "restore.backup_target"} <= set(result["blockers"])


def test_bound_files_remain_unverified(tmp_path):
    manifest, _ = _filled(tmp_path)
    result = evaluate(manifest, identity=IDENTITY)
    assert result == {"schema": manifest["schema"], "status": "evidence_bound_unverified",
                      "blockers": [], "operational_gates_verified": False}


def test_evidence_tamper_and_dirty_source_fail_closed(tmp_path):
    manifest, record = _filled(tmp_path)
    record.write_text('{"status":"changed"}\n', encoding="utf-8")
    result = evaluate(manifest, identity=(IDENTITY[0], IDENTITY[1], False))
    assert result["status"] == "blocked"
    assert "source.clean_commit_tree" in result["blockers"]
    assert "windows.license.sha256" in result["blockers"]


def test_same_restore_target_and_unexpected_secret_field_fail_closed(tmp_path):
    manifest, _ = _filled(tmp_path)
    manifest["restore"]["isolated_target_id"] = manifest["restore"]["production_instance_id"]
    assert "restore.distinct_target" in evaluate(manifest, identity=IDENTITY)["blockers"]
    manifest["windows"]["password"] = "must not be recorded"
    result = evaluate(manifest, identity=IDENTITY)
    assert "windows.shape" in result["blockers"]
    assert "must not be recorded" not in str(result)


def test_additional_spending_and_missing_overage_guard_fail_closed(tmp_path):
    manifest, _ = _filled(tmp_path)
    manifest["cost_policy"]["max_incremental_usd"] = 1
    manifest["cost_policy"]["overage_block"] = {"path": "", "sha256": ""}
    result = evaluate(manifest, identity=IDENTITY)
    assert result["status"] == "blocked"
    assert {"cost_policy.max_incremental_usd", "cost_policy.overage_block"} <= set(result["blockers"])


def test_cli_never_returns_success_for_unverified_evidence(tmp_path, monkeypatch, capsys):
    manifest, _ = _filled(tmp_path)
    input_path = tmp_path / "manifest.json"
    output_path = tmp_path / "report.json"
    input_path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr("scripts.cloud_full_plan_preflight.source_identity", lambda: IDENTITY)
    monkeypatch.setattr(sys, "argv", ["preflight", "--manifest", str(input_path), "--output", str(output_path)])

    assert main() == 3
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["status"] == "evidence_bound_unverified"
    assert report["operational_gates_verified"] is False
    assert json.loads(capsys.readouterr().out) == report
