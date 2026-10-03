import base64
import hashlib
import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts import phase9_local_dump_restore as restore

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("same_host_native", ROOT / "tests/native_same_host_supabase_recovery.py")
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


def reviewed():
    return {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "justintanghx/CostFlow",
        "GITHUB_REF": native.ACTIVATION_REF, "GITHUB_RUN_ATTEMPT": "1",
        "MAX_INCREMENTAL_USD": "0", "REVIEWED_PLAN": "GitHubFree", "REVIEWED_ZERO_USD_STOP_USAGE": "true",
        "ALLOWANCE_REUSE_REFERENCE": native.REUSE, "BUDGET_REVIEW_UTC": "2026-10-03T15:33:00Z",
        "FREE_MINUTES_REMAINING": "1657.7"}


@pytest.mark.parametrize("field,value", [("GITHUB_ACTIONS", "false"), ("GITHUB_REPOSITORY", "other/CostFlow"),
    ("GITHUB_REF", "refs/heads/prep/cloud-recovery-zero-spend-20261003"), ("GITHUB_RUN_ATTEMPT", "2"),
    ("MAX_INCREMENTAL_USD", "1"), ("REVIEWED_PLAN", "GitHubTeam"), ("REVIEWED_ZERO_USD_STOP_USAGE", "false"),
    ("ALLOWANCE_REUSE_REFERENCE", "new-unreviewed"), ("FREE_MINUTES_REMAINING", "9999")])
def test_runtime_rejects_unreviewed_activation_or_spend(field, value):
    environment = reviewed()
    environment[field] = value
    with pytest.raises(restore.RestoreFailure):
        native.reviewed_ci(environment, datetime(2026, 10, 3, 17, tzinfo=UTC))


def test_parent_allowance_reuse_has_expiry_and_no_fresh_billing_claim():
    environment = reviewed()
    then = datetime(2026, 10, 3, 15, 33, tzinfo=UTC)
    result = native.reviewed_ci(environment, then + timedelta(hours=29))
    assert result["current_billing_api_read"] is False and result["worst_job_minutes"] == 25
    for when in (then - timedelta(seconds=1), then + timedelta(hours=30, seconds=1)):
        with pytest.raises(restore.RestoreFailure):
            native.reviewed_ci(environment, when)


def test_owner_update_changes_content_only_with_exact_archived_bytes():
    folder = ROOT / "docs/rehearsal/daily-diagnostic-owner-update-proposal-20261003"
    plan = json.loads((folder / "plan.json").read_bytes())
    for request_file, section, body_file in (
        ("modify-existing-command.input.json", "new_body", "new.command.txt"),
        ("rollback-content-only.input.json", "old_body", "old.accepted-wire.command.txt"),
    ):
        request = json.loads((folder / request_file).read_bytes())
        body = (folder / body_file).read_bytes()
        assert set(request) == {"CommandId", "Content"} and request["CommandId"] == "cmd-580w5nc8"
        assert base64.b64decode(request["Content"], validate=True) == body
        assert len(body) == plan[section]["bytes"] and hashlib.sha256(body).hexdigest() == plan[section]["sha256"]
        assert not body.endswith(b"\n")
    archive = ROOT / "docs/rehearsal/daily-file-diagnostic-preparation-20261003/daily-diagnostic.command.txt"
    assert (folder / "new.command.txt").read_bytes() == archive.read_bytes()
    assert plan["consumed_old_ledger_preserved"] and plan["current_old_caller_intentionally_rejects_updated_body"]
    assert not plan["implemented_or_invoked"] and not plan["new_commands_policies_permissions_keys_or_storage"]


def test_public_defaults_are_bound_to_exact_image_and_original_registry_layers():
    folder = ROOT / "docs/rehearsal/same-host-recovery-ci-proposal-20261003"
    manifest_raw = (folder / "linux-amd64.manifest.json").read_bytes()
    config_raw = (folder / "linux-amd64.config.json").read_bytes()
    assert hashlib.sha256(manifest_raw).hexdigest() == "caae3d066f437332d593011e3e7ecf78ab005ce9b89378efd53f97f0410563ad"
    assert "sha256:" + hashlib.sha256(config_raw).hexdigest() == native.IMAGE_ID
    provenance = json.loads((folder / "public-image-defaults-provenance.json").read_bytes())
    manifest, config = json.loads(manifest_raw), json.loads(config_raw)
    assert sum(layer["size"] for layer in manifest["layers"]) == native.plan()["compressed_layers_bytes"]
    records = {item["filename"]: item for item in provenance["files"]}
    for relative, digest in restore.SUPABASE_IMAGE_DEFAULTS.items():
        raw = (ROOT / "deployment/server-reference/vendor/supabase/pg15-image-defaults" / relative).read_bytes()
        item = records[relative]
        assert hashlib.sha256(raw).hexdigest() == digest == item["sha256"]
        assert item["layer_digest"] == manifest["layers"][item["layer_index"]]["digest"]
        assert item["uncompressed_diff_id"] == config["rootfs"]["diff_ids"][item["layer_index"]]
    assert provenance["Docker_pull_performed"] is False and provenance["runtime_qualified"] is False


def test_workflow_remains_disabled_and_uploads_only_bounded_public_receipt():
    workflow = (ROOT / ".github/workflows/same-host-recovery-synthetic.yml").read_text()
    assert "false &&" in workflow and "FROZEN_SOURCE_SHA: ''" in workflow and "FROZEN_SOURCE_TREE: ''" in workflow
    assert "runs-on: ubuntu-24.04" in workflow and "timeout-minutes: 25" in workflow
    assert "retention-days: 1" in workflow and "path: ${{ runner.temp }}/same-host-recovery-receipt/receipt.json" in workflow
    assert "workflow_dispatch" not in workflow and "secrets." not in workflow
    assert native.ACTIVATION_REF in workflow


def test_receipt_cannot_promote_synthetic_or_incomplete_result_to_qualification(tmp_path):
    record = {"schema": "costflow.same_host_synthetic_ci_receipt.v1", "status": "passed",
        "production_backup_restore_qualified": False, "full_stack_qualified": False, "production_data_used": False,
        "owned_container_cleanup": True, "checks": {}}
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps(record))
    with pytest.raises(restore.RestoreFailure, match="receipt_complete"):
        native.validate(tmp_path)
    record["status"] = "blocked"
    path.write_text(json.dumps(record))
    assert native.validate(tmp_path)["status"] == "blocked"
    record["production_backup_restore_qualified"] = True
    path.write_text(json.dumps(record))
    with pytest.raises(restore.RestoreFailure, match="receipt_scope"):
        native.validate(tmp_path)
