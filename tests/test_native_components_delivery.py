"""Offline workflow-to-ZIP replay; this does not invoke Docker or GitHub upload.

PG17 SQL/catalog/TOC facts are retained observations. Native source labels and
the v2 result shape are producer contracts; unavailable PG15 run facts remain
unavailable. A passing fixture is delivery evidence, not native qualification.
"""

import ast
import hashlib
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest
import yaml

from tests import native_same_host_components_recovery as native
from tests.test_native_components_ci_proposal import complete_receipt  # noqa: F401

SOURCE = "d173806ac892040542205d6d73c7b28f26150266"
TREE = "a83eadc615438b40c8d3607c36c65ca39bc0c42e"
WORKFLOW = native.ROOT / ".github/workflows/same-host-components-synthetic.yml"
SQL_EVIDENCE = native.ROOT / "docs/rehearsal/components-toc-repair-20261004/local-sql-evidence.json"
RUN_OBSERVATION = native.ROOT / "docs/rehearsal/components-template0-native-attempt-20261004/job-log-observation.json"
SUCCESS = {"QUALIFICATION_OUTCOME": "success", "RECEIPT_VALIDATION_OUTCOME": "success"}


@pytest.fixture
def replay_receipt(complete_receipt):  # noqa: F811 -- retained pytest fixture
    evidence = json.loads(SQL_EVIDENCE.read_bytes())
    record = complete_receipt
    record.update(source_commit=SOURCE, source_tree=TREE, plan=native.plan(), image_pull_attempts=0,
        offhost_transfer_performed=False, coverage_transfer_assertions_are_synthetic=True,
        coverage_service_bindings_are_synthetic=True,
        private_synthetic_files_disposal="offline fixture retained for seven days",
        replay_provenance={"purpose": "offline delivery contract only", "native_run_id": 37195408031,
            "native_run_receipt_recovered": False, "sql_facts": str(SQL_EVIDENCE.relative_to(native.ROOT)),
            "sql_facts_sha256": hashlib.sha256(SQL_EVIDENCE.read_bytes()).hexdigest(),
            "catalog_is_pg17_hstore_surrogate": True, "native_pg15_qualified": False,
            "source_journal_events_are_producer_contract_fixture": True,
            "file_members_and_native_cleanup_fields_are_contract_fixture": True})
    clean = evidence["checks"]["clean_template0_source_databases"]
    record["source_fixture_baselines"] = {name: value["baseline"] for name, value in clean.items()}
    gap = evidence["checks"]["extension_event_trigger_acl_gap"]
    record["bootstrap_graphql_catalog"] = gap["source_catalog"]
    record["dump_toc_summaries"] = {"bootstrap": gap["schema_only_toc_summary"],
        **{name: value["retained_binary_stdin_toc_summary"] for name, value in clean.items()}}
    # Exact source producer sequence, including stream and fallback observer labels.
    operations = [("verify_restore_role", None), ("capture_bootstrap_graphql", None),
        ("capture_bootstrap_schema_dump", None), ("read_bootstrap_dump_toc", None), ("seed_globals", None)]
    for ordinal in (1, 2):
        operations.extend((name, ordinal) for name in ("create_source_database", "source_clean_baseline", "seed_database"))
    operations.append(("capture_globals_oracle", None))
    for ordinal in (1, 2):
        operations.extend((name, ordinal) for name in ("capture_database_oracle", "capture_dump", "read_fixture_dump_toc"))
    operations.append(("capture_raw_globals", None))
    journal = native.SQLJournal(record)
    for operation, ordinal in operations:
        journal.record({"stage": "source", "operation": operation, "database_ordinal": ordinal,
            "returncode": 0, "sqlstate": None})
    for case in native.plan()["cases"]:
        facts = evidence["cases"][case]
        journal.case = case
        journal.record({"stage": "target", "operation": "verify_restore_role", "returncode": 0,
            "sqlstate": None, "offline_producer_contract_fixture": True})
        for event in facts["sql_journal"]["events"]:
            if event["operation"] == "restore_dump" and event["returncode"] == 0:
                journal.record({"stage": "injection", "operation": "inject_sequence_drift", "returncode": 0,
                    "database_ordinal": event["database_ordinal"], "sqlstate": None,
                    "offline_producer_contract_fixture": True})
            # Keep actual bounded stderr/input hashes, replacing only global step ordinal.
            journal.record({**event, "synthetic_stderr": event.get("stderr", "")})
        if case != "corrupt_secondary_dump":
            journal.record({"stage": "injection" if case == "late_primary_oracle_drift" else "target",
                "operation": "inject_late_oracle_drift" if case == "late_primary_oracle_drift" else "aggregate_readback",
                "returncode": 0, "sqlstate": None, "offline_producer_contract_fixture": True})
        record["cases"][case] = {"exit_code": 0 if case == "components_positive" else 2,
            "status": "passed" if case == "components_positive" else "blocked",
            "error_code": facts.get("error_code"),
            "components": {"databases": 2, "file_members": 6} if case == "components_positive" else None,
            "events": {"sequence_drift_injections": facts["sequence_drift_injections"],
                "successful_restore_targets": facts["successful_restore_targets"],
                "late_oracle_drift_injected": facts.get("late_oracle_drift_injected", False)},
            "cleanup": "passed", "failure_stage": None if case == "components_positive" else "restore_components",
            "exception_type": None if case == "components_positive" else "RestoreFailure", "errno": None,
            "component_failure": facts.get("component_failure"), "expectation": "passed",
            "owned_cleanup_and_reserve_verified": facts["owned_server_cleanup_verified"]}
    return record


def write_source(root, record=None, raw=None):
    output = root / "components-recovery-receipt"
    output.mkdir(mode=0o700)
    if raw is not None:
        (output / "receipt.json").write_bytes(raw)
        (output / "receipt.json").chmod(0o644)
    elif record is not None:
        diagnostics = native.base.Diagnostics(record)
        native.fit_receipt_diagnostics(record, diagnostics)
        context = {"output": output, "written": False}
        native.base.write_receipt(record, diagnostics, context)
        assert context["written"]
    return output


def replay_workflow(root, *, qualification="success", source=SOURCE, tree=TREE, workflow_path=WORKFLOW):
    """Execute the actual validator and preservation shell, with local interpreter."""
    steps = yaml.safe_load(workflow_path.read_text())["jobs"]["linux"]["steps"]
    validator = next(step for step in steps if step.get("id") == "receipt")
    preservation = next(step for step in steps if step.get("id") == "evidence")
    upload = steps[-1]
    assert validator["if"] == preservation["if"] == upload["if"] == "always()"
    assert upload["uses"] == "actions/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f"
    environment = dict(os.environ, RUNNER_TEMP=str(root), FROZEN_SOURCE_SHA=source,
        FROZEN_SOURCE_TREE=tree, GITHUB_OUTPUT=str(root / "step-outputs.txt"))
    def shell(step):
        command = step["run"].replace("/usr/bin/python3", shlex.quote(sys.executable))
        # Local replay has no sudo/root; the production command's argv stays intact.
        command = command.replace("sudo --preserve-env=QUALIFICATION_OUTCOME,RECEIPT_VALIDATION_OUTCOME \\\n", "")
        return subprocess.run(["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", command],
            cwd=native.ROOT, env=environment, capture_output=True, timeout=10)
    validation = shell(validator)
    environment.update(QUALIFICATION_OUTCOME=qualification,
        RECEIPT_VALIDATION_OUTCOME="success" if validation.returncode == 0 else "failure")
    preservation_result = shell(preservation)
    outputs_file = root / "step-outputs.txt"
    outputs = dict(line.split("=", 1) for line in outputs_file.read_text().splitlines()) if outputs_file.exists() else {}
    declared = upload["with"]["path"].splitlines()
    assert declared == ["${{ steps.evidence.outputs.receipt_path }}", "${{ steps.evidence.outputs.delivery_path }}"]
    # Emulate only the declared uploader paths, not a staging directory glob.
    paths = [Path(outputs[key]) for key in ("receipt_path", "delivery_path") if outputs.get(key)]
    available = [path for path in paths if path.is_file()]
    if not available:
        assert upload["with"]["if-no-files-found"] == "error"
        return validation, preservation_result, None, {}
    archive = root / "offline-upload-path-roundtrip.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as packaged:
        for path in available:
            assert path.parent == root / "components-recovery-evidence"
            packaged.write(path, path.name)
    with zipfile.ZipFile(archive) as packaged:
        recovered = {name: packaged.read(name) for name in packaged.namelist()}
        assert sum(info.file_size for info in packaged.infolist()) <= 128 * 1024
    assert archive.stat().st_size <= 128 * 1024
    metadata = json.loads(recovered["delivery.json"])
    assert len(recovered["delivery.json"]) <= native.DELIVERY_MAX
    if "receipt.json" in recovered:
        raw = recovered["receipt.json"]
        assert len(raw) <= native.base.TEXT_MAX
        assert metadata["captured_bytes"] == len(raw)
        assert metadata["captured_sha256"] == hashlib.sha256(raw).hexdigest()
    qualified = False
    if "receipt.json" in recovered and not metadata["receipt_truncated"] and not metadata["source_file_changed"] and "capture_error" not in metadata:
        try:
            record = native.validate_record(recovered["receipt.json"])
            qualified = bool(record["status"] == "passed" and record.get("source_commit") == source
                and record.get("source_tree") == tree and len(source) == len(tree) == 40
                and qualification == "success" and validation.returncode == 0)
        except Exception:
            pass
    assert metadata["native_components_qualified"] is qualified
    return validation, preservation_result, metadata, recovered


def test_complete_source_labels_and_retained_pg17_result_shape_reach_delivery(tmp_path, replay_receipt):
    write_source(tmp_path, replay_receipt)
    original = (tmp_path / "components-recovery-receipt/receipt.json").read_bytes()
    validation, preservation, metadata, recovered = replay_workflow(tmp_path)
    assert validation.returncode == preservation.returncode == 0
    assert metadata["native_components_qualified"] is True  # Fixture contract only.
    assert recovered["receipt.json"] == original
    record = native.validate_record(recovered["receipt.json"])
    assert record["source_commit"] == SOURCE and record["source_tree"] == TREE
    assert record["bootstrap_graphql_catalog"]["routines"][0]["extension"] == "hstore"
    assert record["dump_toc_summaries"]["bootstrap"]["graphql_wrapper_acl_count"] == 1
    assert len(record["sql_journal"]["events"]) == 88
    assert all(record["cases"][case]["cleanup"] == "passed" for case in native.plan()["cases"])
    assert record["replay_provenance"]["native_run_receipt_recovered"] is False


def test_actual_frozen_label_containing_zero_keeps_catalog_toc_and_cleanup_after_validator_failure(tmp_path, replay_receipt):
    old_label = json.loads(RUN_OBSERVATION.read_bytes())["frozen_operation_label"]
    assert old_label == "source_template0_baseline"
    for event in replay_receipt["sql_journal"]["events"]:
        if event["operation"] == "source_clean_baseline":
            event["operation"] = old_label
    write_source(tmp_path, replay_receipt)
    original = (tmp_path / "components-recovery-receipt/receipt.json").read_bytes()
    validation, preservation, metadata, recovered = replay_workflow(tmp_path)
    assert validation.returncode != 0 and b"receipt_sql_operation_contract" in validation.stderr
    assert preservation.returncode == 0
    assert metadata["native_components_qualified"] is False
    assert metadata["receipt_validation"] == "rejected"
    assert metadata["validation_error"]["error_code"] == "receipt_sql_operation_contract"
    assert recovered["receipt.json"] == original
    record = json.loads(recovered["receipt.json"])
    assert record["bootstrap_graphql_catalog"] == replay_receipt["bootstrap_graphql_catalog"]
    assert record["dump_toc_summaries"] == replay_receipt["dump_toc_summaries"]
    assert record["cases"] == replay_receipt["cases"] and record["owned_container_cleanup"] is True


@pytest.mark.parametrize("fault", ["missing", "empty", "truncated_json", "oversize", "invalid_utf8", "not_object",
    "bad_schema", "wrong_nested_type", "production_scope", "cleanup_incomplete", "blocked"])
def test_failed_and_abnormal_receipts_are_retrievable_but_unqualified(tmp_path, replay_receipt, fault):
    original = None
    if fault == "missing":
        pass
    elif fault == "empty":
        original = b""
    elif fault == "truncated_json":
        original = json.dumps(replay_receipt).encode()[:-37]
    elif fault == "oversize":
        original = json.dumps(replay_receipt).encode() + b" " * native.base.TEXT_MAX
    elif fault == "invalid_utf8":
        original = b'{"diagnostic":"\xff"}'
    elif fault == "not_object":
        original = b"[]\n"
    else:
        if fault == "bad_schema":
            replay_receipt["schema"] = "invalid"
        elif fault == "wrong_nested_type":
            replay_receipt["sql_journal"]["events"][0]["operation"] = 0
        elif fault == "production_scope":
            replay_receipt["production_data_used"] = True
        else:
            replay_receipt["status"] = fault
            replay_receipt["owned_container_cleanup"] = False
        original = json.dumps(replay_receipt).encode()
    if original is not None:
        write_source(tmp_path, raw=original)
    validation, preservation, metadata, recovered = replay_workflow(tmp_path, qualification="failure")
    assert preservation.returncode == 0
    assert metadata["native_components_qualified"] is False
    assert metadata["production_backup_restore_qualified"] is metadata["full_stack_qualified"] is False
    if fault == "missing":
        assert "receipt.json" not in recovered and metadata["receipt_validation"] == "unavailable"
    else:
        assert recovered["receipt.json"] == original[:native.base.TEXT_MAX]
    if fault in {"blocked", "cleanup_incomplete"}:
        assert validation.returncode == 0 and metadata["receipt_validation"] == "passed"
    else:
        assert validation.returncode != 0
    if fault == "oversize":
        assert metadata["receipt_truncated"] is True and metadata["original_bytes_observed"] == len(original)
    if fault == "truncated_json":
        assert metadata["receipt_truncated"] is False and metadata["validation_error"]["json_position"] > 0
    assert "message" not in metadata.get("validation_error", {})


@pytest.mark.parametrize("qualification", ["failure", "cancelled", "skipped", "unknown"])
def test_valid_receipt_never_overrides_failed_or_unknown_qualification(tmp_path, replay_receipt, qualification):
    write_source(tmp_path, replay_receipt)
    validation, preservation, metadata, _ = replay_workflow(tmp_path, qualification=qualification)
    assert validation.returncode == preservation.returncode == 0
    assert metadata["receipt_validation"] == "passed" and metadata["native_components_qualified"] is False


@pytest.mark.parametrize("source,tree", [("f" * 40, TREE), (SOURCE, "e" * 40), ("", TREE)])
def test_delivery_requires_frozen_source_and_tree(tmp_path, replay_receipt, source, tree):
    write_source(tmp_path, replay_receipt)
    _, preservation, metadata, _ = replay_workflow(tmp_path, source=source, tree=tree)
    assert preservation.returncode == 0
    assert metadata["source_identity_matches"] is metadata["native_components_qualified"] is False


@pytest.mark.parametrize("fault", ["symlink", "hardlink", "fifo", "directory", "writable", "source_symlink"])
def test_unsafe_source_is_not_read_or_uploaded(tmp_path, fault):
    output = write_source(tmp_path)
    leaf = output / "receipt.json"
    unrelated = tmp_path / "unrelated.txt"
    unrelated.write_bytes(b"must-not-upload")
    if fault == "symlink":
        leaf.symlink_to(unrelated)
    elif fault == "hardlink":
        os.link(unrelated, leaf)
    elif fault == "fifo":
        os.mkfifo(leaf, 0o600)
    elif fault == "directory":
        leaf.mkdir()
    elif fault == "writable":
        leaf.write_bytes(b"must-not-upload")
        leaf.chmod(0o666)
    else:
        output.rename(tmp_path / "original-source")
        output.symlink_to(tmp_path / "original-source", target_is_directory=True)
    metadata = native.preserve_receipt(output, tmp_path / "components-recovery-evidence", environment=SUCCESS)
    assert metadata["receipt_available"] is metadata["native_components_qualified"] is False
    assert not (tmp_path / "components-recovery-evidence/receipt.json").exists()
    assert unrelated.read_bytes() == b"must-not-upload"


@pytest.mark.parametrize("change", ["leaf_replace", "directory_replace", "content_change"])
def test_source_identity_drift_retains_captured_bytes_without_qualification(tmp_path, replay_receipt, monkeypatch, change):
    output = write_source(tmp_path, replay_receipt)
    leaf = output / "receipt.json"
    original = leaf.read_bytes()
    read = os.read
    changed = False
    def drifting_read(fd, count):
        nonlocal changed
        data = read(fd, count)
        if not changed:
            changed = True
            if change == "leaf_replace":
                leaf.rename(output / "old-receipt.json")
                leaf.write_bytes(b"replacement")
            elif change == "directory_replace":
                output.rename(tmp_path / "old-source")
                output.mkdir(mode=0o700)
                leaf.write_bytes(b"replacement")
            else:
                with leaf.open("ab") as handle:
                    handle.write(b" ")
        return data
    monkeypatch.setattr(os, "read", drifting_read)
    metadata = native.preserve_receipt(output, tmp_path / "components-recovery-evidence",
        source_commit=SOURCE, source_tree=TREE, environment=SUCCESS)
    assert metadata["source_file_changed"] is True and metadata["native_components_qualified"] is False
    captured = (tmp_path / "components-recovery-evidence/receipt.json").read_bytes()
    assert captured.startswith(original)


def test_preexisting_staging_never_becomes_an_upload_path(tmp_path, replay_receipt):
    write_source(tmp_path, replay_receipt)
    stage = tmp_path / "components-recovery-evidence"
    stage.mkdir(mode=0o700)
    stale = stage / "receipt.json"
    stale.write_bytes(b"unbounded-stale" * native.base.TEXT_MAX)
    _, preservation, metadata, recovered = replay_workflow(tmp_path)
    assert preservation.returncode != 0 and metadata is None and recovered == {}
    assert not (tmp_path / "step-outputs.txt").exists()
    assert stale.stat().st_size > 128 * 1024


def test_partial_preservation_failure_never_publishes_paths(tmp_path, replay_receipt):
    write_source(tmp_path, replay_receipt)
    # A child wrapper substitutes only publisher I/O to simulate an actual write failure.
    wrapper = tmp_path / "write-failure.py"
    wrapper.write_text("import sys, os, errno\n"
        f"sys.path.insert(0, {str(native.ROOT)!r})\n"
        "from tests import native_same_host_components_recovery as native\n"
        "original = os.fsync\n"
        "def failing(fd):\n"
        "    if os.readlink('/proc/self/fd/'+str(fd)).endswith('/receipt.json'):\n"
        "        raise OSError(errno.ENOSPC, 'fixture write failure')\n"
        "    return original(fd)\n"
        "os.fsync = failing\n"
        "raise SystemExit(native.main(sys.argv[1:]))\n")
    text = WORKFLOW.read_text()
    altered = tmp_path / "workflow-write-failure.yml"
    # Validator stays real; only preservation interpreter target is instrumented.
    step = yaml.safe_load(text)["jobs"]["linux"]["steps"][-2]["run"]
    modified = step.replace("tests/native_same_host_components_recovery.py --preserve-receipt",
        shlex.quote(str(wrapper)) + " --preserve-receipt")
    # YAML re-serialization avoids multiline indentation dependence.
    workflow = yaml.safe_load(text)
    workflow["jobs"]["linux"]["steps"][-2]["run"] = modified
    altered.write_text(yaml.safe_dump(workflow))
    _, preservation, metadata, recovered = replay_workflow(tmp_path, workflow_path=altered)
    assert preservation.returncode != 0 and b"fixture write failure" in preservation.stderr
    assert metadata is None and recovered == {} and not (tmp_path / "step-outputs.txt").exists()
    assert (tmp_path / "components-recovery-evidence/receipt.json").exists()


def test_bound_staging_private_permissions_and_no_descriptor_leak(tmp_path, replay_receipt):
    output = write_source(tmp_path, replay_receipt)
    before = set(os.listdir("/proc/self/fd"))
    stage = tmp_path / "components-recovery-evidence"
    metadata = native.preserve_receipt(output, stage, source_commit=SOURCE, source_tree=TREE, environment=SUCCESS)
    assert metadata["native_components_qualified"] is True
    assert set(os.listdir("/proc/self/fd")) == before
    owner = native.ROOT.stat()
    for path in (stage, stage / "receipt.json", stage / "delivery.json"):
        info = path.stat()
        assert (info.st_uid, info.st_gid) == (owner.st_uid, owner.st_gid)
        assert stat.S_IMODE(info.st_mode) == (0o700 if path == stage else 0o600)


def test_good_raw_receipt_does_not_override_failed_validation_step(tmp_path, replay_receipt):
    output = write_source(tmp_path, replay_receipt)
    metadata = native.preserve_receipt(output, tmp_path / "components-recovery-evidence",
        source_commit=SOURCE, source_tree=TREE, environment={**SUCCESS, "RECEIPT_VALIDATION_OUTCOME": "failure"})
    assert metadata["receipt_validation"] == "passed" and metadata["native_components_qualified"] is False


def test_replacement_during_staging_bind_is_rejected_without_writing_replacement(tmp_path, replay_receipt, monkeypatch):
    output = write_source(tmp_path, replay_receipt)
    stage = tmp_path / "components-recovery-evidence"
    opened = os.open
    def replace_before_open(path, flags, *args, **kwargs):
        if path == stage.name:
            stage.rename(tmp_path / "original-new-stage")
            stage.mkdir(mode=0o700)
            (stage / "unrelated.txt").write_bytes(b"retained")
        return opened(path, flags, *args, **kwargs)
    monkeypatch.setattr(os, "open", replace_before_open)
    with pytest.raises(native.restore.RestoreFailure, match="receipt_delivery_directory_changed"):
        native.preserve_receipt(output, stage, environment=SUCCESS)
    assert list(stage.iterdir()) == [stage / "unrelated.txt"]


def test_sticky_exception_is_only_namespace_root_owned_literal_tmp(tmp_path, monkeypatch):
    root = Path(tempfile.mkdtemp(prefix="costflow-delivery-sticky-", dir="/tmp"))
    # Intentionally retained owned diagnostic tree; no recursive test cleanup.
    nested = root / "tmp"
    nested.mkdir(mode=0o700)
    nested.chmod(0o1777)
    with pytest.raises(native.restore.RestoreFailure, match="receipt_directory_permissions"):
        native.preserve_receipt(nested / "components-recovery-receipt", nested / "components-recovery-evidence")
    fstat = os.fstat
    def wrong_tmp_owner(fd):
        info = fstat(fd)
        if os.readlink("/proc/self/fd/" + str(fd)) == "/tmp":
            fields = list(info)
            fields[4] = native.ROOT.stat().st_uid if info.st_uid != native.ROOT.stat().st_uid else 424242
            return os.stat_result(fields)
        return info
    monkeypatch.setattr(os, "fstat", wrong_tmp_owner)
    with pytest.raises(native.restore.RestoreFailure, match="receipt_directory_permissions"):
        native.preserve_receipt(root / "components-recovery-receipt", root / "components-recovery-evidence")
    (tmp_path / "retained-sticky-test-path.txt").write_text(str(root) + "\n")


def test_replay_covers_producer_stream_and_fallback_labels(replay_receipt):
    run = next(node for node in ast.parse(Path(native.__file__).read_text()).body
        if isinstance(node, ast.FunctionDef) and node.name == "run")
    labels = set()
    for node in ast.walk(run):
        if isinstance(node, ast.Call):
            labels.update(value.value for value in node.args[:1]
                if isinstance(node.func, ast.Name) and node.func.id == "stream_diagnostics"
                and isinstance(value, ast.Constant))
            labels.update(key.value.value for key in node.keywords if key.arg == "operation"
                and isinstance(key.value, ast.Constant))
        if isinstance(node, ast.Tuple) and len(node.elts) >= 2:
            first, second = node.elts[:2]
            if isinstance(first, ast.Constant) and first.value == "source" and isinstance(second, ast.Constant):
                labels.add(second.value)
    produced = {event["operation"] for event in replay_receipt["sql_journal"]["events"]}
    assert labels <= produced
    assert {"capture_bootstrap_schema_dump", "capture_dump", "capture_raw_globals", "verify_restore_role"} <= labels
