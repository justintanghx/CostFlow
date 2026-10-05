"""Offline fixture/oracle and request contracts; no PostgreSQL or concurrency qualification."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import socket
import subprocess
import sys
import threading
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from business_api.flow_leaf_projection import (
    _manual_projection_rows,
    _merge_manual_projection_rows,
    _pack_manual_projection_rows,
    _project_automatic_chunk,
    _project_recognition_authority_from_rows,
)
from business_api.models import (
    MutationDryRunRequest,
    SourceImportRequest,
    SourceInventoryRequest,
    UserContext,
)
from business_api.postgres_mutations import apply_split_row_mutation
from costflow.services.source_delta import build_source_inventory
from scripts import cloud_workload_fixture as mod
from scripts.cloud_workload import same_row_edit_race
from tests.test_source_refresh_field_protection import InputCursor


def projected(count, phase):
    projects = [{"project_id": "project-1", "project_name": "Project A", "project_number": "P1", "raw_json": {}}]
    _, identities = _project_recognition_authority_from_rows(projects)
    sources = [{**row, "source_key": "speed_lark"} for row in mod.source_snapshot(count, phase)]
    results = _project_automatic_chunk((list(enumerate(sources)), projects,
                                     [{"code": "01-01-0010", "description": "Original", "level": 3}],
                                     [], [], identities, phase + 1, None, None))
    return sources, results


def leaf_rows(projected):
    return [asdict(row) for _, rows in projected for row in rows if row.is_leaf]


@pytest.mark.parametrize("count", [0, 2, 3, 30002, True, "30000"])
def test_fixture_size_is_bounded_and_not_coerced(count):
    with pytest.raises(ValueError, match="even, 4..30000"):
        mod.source_snapshot(count)


@pytest.mark.parametrize("phase", [-1, 3, True, "1"])
def test_fixture_phase_rejects_unknown_or_coerced_inputs(phase):
    with pytest.raises(ValueError, match="phase must be"):
        mod.source_snapshot(4, phase)
    with pytest.raises(ValueError, match="phase must be"):
        list(mod.expected_leaves(4, phase))


@pytest.mark.parametrize("phase,total,amounts", [
    (0, 25010, [1092, 2186, 574, 1148, 10004, 10006]),
    (1, 25810, [1159, 2319, 640, 1282, 10204, 10206]),
    (2, 26610, [1226, 2452, 707, 1415, 10404, 10406]),
])
def test_small_literal_money_control_and_real_automatic_projection(phase, total, amounts):
    expected = list(mod.expected_leaves(4, phase))
    assert [row["amount_cents"] for row in expected] == amounts
    sources, actual = projected(4, phase)
    proof = mod.verify_leaf_readback(leaf_rows(actual), 4, phase)
    assert proof["leaf_rows"] == 6 and proof["total_cents"] == total
    assert mod.verify_source_readback(sources, 4, phase)["source_total_cents"] == total


def test_real_manual_input_overlay_keeps_note_and_refreshes_only_automatic_amount():
    class FixtureCursor(InputCursor):
        async def execute(self, query, params):
            if query.startswith("select 1 from cloud_project_master"):
                assert params == ("local", "project-1")
                self.result = {"exists": 1}  # SQL argument/model check; no DB authority claim.
                return
            await super().execute(query, params)

    def edit(row, field, value):
        cursor = FixtureCursor(row)
        command = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=row["row_id"],
                                        client_mutation_id="synthetic-fixture", payload={"field_key": field, "new_value": value})
        asyncio.run(apply_split_row_mutation(cursor, command, UserContext(user_id="test", role="super_admin")))
        return cursor.row

    initial_sources, initial = projected(4, 0)
    _, refreshed = projected(4, 2)
    manual = []
    controls = {}
    for index in (0, 1):
        original = next(row for row in initial[index][1] if row.is_leaf)
        persisted = {**asdict(original), "raw_json": '{"materialized_from":"flow_projection"}',
                     "leaf_overrides_json": "{}", "is_deleted": 0}
        persisted = edit(persisted, "remark", f"synthetic-note-{index}")
        if index == 1:
            persisted = edit(persisted, "split_amount", "17.00")
            controls[original.row_id] = "17.00"
        assert json.loads(persisted["leaf_overrides_json"])["remark"] == f"synthetic-note-{index}"
        manual.append(_manual_projection_rows(
            initial_sources[index], record_id=original.record_id,
            manual_rows=_pack_manual_projection_rows([persisted]), output_revision=3)[0])
    merged = []
    for index, automatic in refreshed:
        overlay = [row for row in manual if row.record_key == initial_sources[index]["record_key"]]
        merged.extend(_merge_manual_projection_rows(automatic, overlay))
    actual = [asdict(row) for row in merged if row.is_leaf]
    proof = mod.verify_leaf_readback(actual, 4, 2, manual_amounts=controls)
    assert proof["manual_amount_controls"] == 1 and proof["total_cents"] == 26610 + 1700 - 707
    note_only = next(row for row in actual if row["row_id"] == manual[0].row_id)
    assert mod.cents(note_only["split_amount"]) == 1226  # 1092 before refresh; never accept a frozen note-only amount.


@pytest.mark.parametrize("change", ["missing", "duplicate", "offsetting", "project", "manual-missing", "fractional-cent"])
def test_independent_oracle_rejects_wrong_identity_money_and_controls(change):
    _, result = projected(4, 0)
    rows = leaf_rows(result)
    controls = {}
    if change == "missing":
        rows.pop()
    elif change == "duplicate":
        rows.append(dict(rows[0]))
    elif change == "offsetting":
        rows[0]["split_amount"] += 1
        rows[1]["split_amount"] -= 1
    elif change == "project":
        rows[0]["recognized_project_id"] = "wrong-project"
    elif change == "manual-missing":
        controls["missing-id"] = "1.00"
    else:
        rows[0]["split_amount"] = "10.921"
    with pytest.raises((AssertionError, ValueError)):
        mod.verify_leaf_readback(rows, 4, manual_amounts=controls)


def test_input_tampering_does_not_change_oracle_and_source_totals_cannot_mask_it():
    rows = mod.source_snapshot(4)
    rows[0]["amount"], rows[1]["amount"] = rows[1]["amount"], rows[0]["amount"]
    with pytest.raises(AssertionError, match="source identity/amount"):
        mod.verify_source_readback(rows, 4)
    assert mod.phase_summary(4, 0)["automatic_total_cents"] == 25010


@pytest.mark.parametrize("count", [4, 8])
def test_declared_edit_targets_ignore_input_and_opaque_runtime_id_order(count):
    _, result = projected(count, 0)
    rows = leaf_rows(result)
    for index, row in enumerate(rows):
        row["row_id"] = f"runtime-{len(rows) - index:03d}"
    targets = mod.select_edit_targets(list(reversed(rows)), count)
    controls = mod.edit_controls(count)
    assert [row["record_key"] for row in targets] == [row["record_key"] for row in controls]
    for target, control in zip(targets, controls, strict=True):
        group = [row for row in rows if row["record_key"] == control["record_key"]]
        assert target["sort_order"] == min(row["sort_order"] for row in group)
    first_group = [row for row in rows if row["record_key"] == "load:00000"]
    assert targets[0]["row_id"] != min(row["row_id"] for row in first_group)
    assert controls[1]["phase_values"] == ["152.00", "153.00"]
    assert controls[3]["phase_values"] == ["154.00", "155.00"]


@pytest.mark.parametrize("fault", ["missing", "duplicate"])
def test_declared_edit_targets_reject_missing_or_duplicate_runtime_identities(fault):
    _, result = projected(4, 0)
    rows = leaf_rows(result)
    if fault == "missing":
        rows = [row for row in rows if row["record_key"] != "load:00000"]
    else:
        rows.append(dict(rows[0]))
    with pytest.raises(AssertionError):
        mod.select_edit_targets(rows, 4)


@pytest.mark.parametrize("fault", [
    "", "missing-sql", "zero-revision", "coerced-revision", "sql-money", "api-money",
    "incomplete", "coerced-complete", "missing-row", "extra-row", "project", "revision", "fractional-cent",
])
def test_financial_readback_requires_exact_oracle_money_coverage_and_sql_api_revision(fault):
    published = {"output_revision": 7, "values": {"summary_dynamic_cost": "250.10"}}
    payload = {"projection_revision": "cost_summary:7", "source_complete": True,
               "rows": [{"row_key": "project-1", "values": {"summary_dynamic_cost": "250.10"}}]}
    if fault == "missing-sql":
        published = None
    elif fault == "zero-revision":
        published["output_revision"] = 0
    elif fault == "coerced-revision":
        published["output_revision"] = "7"
    elif fault == "sql-money":
        published["values"]["summary_dynamic_cost"] = "250.11"
    elif fault == "api-money":
        payload["rows"][0]["values"]["summary_dynamic_cost"] = "250.09"
    elif fault in {"incomplete", "coerced-complete"}:
        payload["source_complete"] = False if fault == "incomplete" else "true"
    elif fault == "missing-row":
        payload["rows"] = []
    elif fault == "extra-row":
        payload["rows"].append(copy.deepcopy(payload["rows"][0]))
    elif fault == "project":
        payload["rows"][0]["row_key"] = "wrong-project"
    elif fault == "revision":
        payload["projection_revision"] = "cost_summary:6"
    elif fault == "fractional-cent":
        payload["rows"][0]["values"]["summary_dynamic_cost"] = "250.101"
    if fault:
        with pytest.raises((AssertionError, ValueError)):
            mod.verify_financial_readback(published, payload, 25010)
    else:
        assert mod.verify_financial_readback(published, payload, 25010) == {
            "financial_sql_and_api_match": True, "financial_projection_revision": "cost_summary:7"}


def test_supported_inputs_and_exact_100_then_1000_change_sets():
    baseline = mod.source_snapshot(1200)
    previous = baseline
    for phase, changes in ((1, 100), (2, 1000)):
        current = mod.source_snapshot(1200, phase)
        assert sum(left != right for left, right in zip(previous, current, strict=True)) == changes
        body = SourceImportRequest.model_validate({"source_kind": "source_rows", "source_key": "speed_lark",
                                                  "base_revision": phase, "rows": current[:changes]})
        assert len(body.rows) == changes and {row["currency"] for row in body.rows} == {"USD"}
        previous = current
    inventory = build_source_inventory(baseline, source_key="speed_lark", base_revision=0, import_mode="snapshot")
    assert len(SourceInventoryRequest.model_validate(inventory).items) == 1200


def test_generation_is_reproducible_and_labels_actual_execution_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("Fixture preparation opened a network socket"))
    outputs = [tmp_path / "a", tmp_path / "b"]
    manifests = []
    for output in outputs:
        report = mod.prepare_fixture(output, 4)
        manifest = json.loads((output / "fixture-manifest.json").read_text())
        assert report["leaf_rows_generated"] == 6
        assert manifest["execution_performed"] is manifest["business_acceptance_qualified"] is False
        assert manifest["performance_qualified"] is False
        assert manifest["edit_controls"] == mod.edit_controls(4)
        for name, row in manifest["files"].items():
            assert hashlib.sha256((output / name).read_bytes()).hexdigest() == row["sha256"]
        assert len((output / "expected-leaves.jsonl").read_text().splitlines()) == 6
        manifests.append(manifest)
    assert manifests[0] == manifests[1]
    before = (outputs[0] / "initial-source.json").read_bytes()
    with pytest.raises(FileExistsError):
        mod.prepare_fixture(outputs[0], 4)
    assert (outputs[0] / "initial-source.json").read_bytes() == before


def pinned_fixture(tmp_path):
    output = tmp_path / "fixture"
    report = mod.prepare_fixture(output, 4)
    return output, report["manifest"]["sha256"]


def repin_fixture(output):
    """Tamper-test pin, never an authority to qualify the rewritten contents."""
    path = output / "fixture-manifest.json"
    manifest = json.loads(path.read_bytes())
    for name in manifest["files"]:
        raw = (output / name).read_bytes()
        manifest["files"][name] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    raw = json.dumps(manifest).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def test_pinned_fixture_intake_reads_each_payload_once_without_network_or_mutation(tmp_path, monkeypatch):
    output, pin = pinned_fixture(tmp_path)
    before = {p.name: p.read_bytes() for p in output.iterdir()}
    reads = Counter()
    original = mod._read_fixture_file

    def read(path, limit):
        reads[path.name] += 1
        return original(path, limit)

    monkeypatch.setattr(mod, "_read_fixture_file", read)
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("Read-only intake opened a socket"))
    proof = mod.validate_fixture(output, pin.upper())
    assert proof["fixture_validated"] and proof["manifest_sha256"] == pin
    assert proof["source_rows"] == 4 and proof["leaf_rows"] == 6 and proof["network_requests"] == 0
    assert proof["business_acceptance_qualified"] is proof["performance_qualified"] is False
    assert reads == Counter({name: 1 for name in before if name != "generation.json"})
    assert {p.name: p.read_bytes() for p in output.iterdir()} == before


@pytest.mark.parametrize("fault", [
    "pin", "invalid-pin", "payload-hash", "missing-file", "source-money", "source-base",
    "source-kind", "oracle-money", "oracle-missing", "oracle-extra", "schema", "mode", "size",
    "leaf-count", "phases", "edit-controls", "races", "execution", "business", "performance", "file-list",
])
def test_pinned_intake_rejects_byte_and_semantic_tampering_even_with_recomputed_pin(tmp_path, fault):
    output, pin = pinned_fixture(tmp_path)
    manifest_path = output / "fixture-manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    if fault == "pin":
        pin = "0" * 64
    elif fault == "invalid-pin":
        pin = "owner-private-value"
    elif fault == "payload-hash":
        with (output / "initial-source.json").open("ab") as stream:
            stream.write(b" ")
    elif fault == "missing-file":
        (output / "expected-leaves.jsonl").rename(output / "removed-oracle.jsonl")
    elif fault.startswith("source-"):
        path = output / "delta-2.json"
        body = json.loads(path.read_bytes())
        if fault == "source-money":
            body["rows"][0]["amount"] = "0.00"
        else:
            body["base_revision" if fault == "source-base" else "source_kind"] = 1 if fault == "source-base" else "wrong"
        path.write_text(json.dumps(body), encoding="utf-8")
        pin = repin_fixture(output)
    elif fault.startswith("oracle-"):
        path = output / "expected-delta-2.jsonl"
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        if fault == "oracle-money":
            rows[0]["amount_cents"] += 1
        elif fault == "oracle-missing":
            rows.pop()
        else:
            rows.append(rows[0])
        path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
        pin = repin_fixture(output)
    else:
        fields = {"schema": ("schema", "wrong"), "mode": ("mode", "historical-smoke"),
                  "size": ("source_rows", True), "leaf-count": ("target_leaf_rows", 5),
                  "phases": ("phases", []), "edit-controls": ("edit_controls", []),
                  "races": ("same_row_race_editors", [2, 4]), "execution": ("execution_performed", True),
                  "business": ("business_acceptance_qualified", True), "performance": ("performance_qualified", True),
                  "file-list": ("files", {})}
        key, value = fields[fault]
        manifest[key] = value
        raw = json.dumps(manifest).encode()
        manifest_path.write_bytes(raw)
        pin = hashlib.sha256(raw).hexdigest()
    with pytest.raises((AssertionError, KeyError, ValueError, OSError)):
        mod.validate_fixture(output, pin)


def test_intake_file_guard_rejects_oversize_directory_and_symlink_before_read(tmp_path, monkeypatch):
    path = tmp_path / "bounded.json"
    path.write_bytes(b"abcd")
    with pytest.raises(ValueError):
        mod._read_fixture_file(path, 3)
    with pytest.raises(ValueError):
        mod._read_fixture_file(tmp_path, 10)
    monkeypatch.setattr(Path, "is_symlink", lambda _path: True)
    with pytest.raises(ValueError):
        mod._read_fixture_file(path, 10)
    with pytest.raises(ValueError):
        mod.validate_fixture(tmp_path, "0" * 64)


def simulated_final_readback():
    """Pure projection plus supplied excerpts; no API/PG/thread execution claim."""
    sources, result = projected(4, 2)
    leaves = leaf_rows(result)
    targets = mod.select_edit_targets(leaves, 4)
    amounts = {targets[1]["row_id"]: "153.00", targets[3]["row_id"]: "155.00"}
    notes = {targets[0]["row_id"]: "same-cell-2", targets[2]["row_id"]: "manual-2-2"}
    for row in leaves:
        if row["row_id"] in amounts:
            row["split_amount"] = amounts[row["row_id"]]
    observer = {"revision": "flow:7", "content_hash": "a" * 64, "transport": "compatibility-json",
                "rows": [{"row_key": row["row_id"], "values": {"split_amount": row["split_amount"],
                         "remark": notes.get(row["row_id"], "")}} for row in leaves]}
    return {"schema": "costflow.synthetic_business_readback.v1", "fixture_mode": mod.MODE,
            "source_rows": 4, "phase": 2, "sources": sources, "leaves": leaves, "manual_amounts": amounts,
            "financial_sql": {"output_revision": 7, "values": {"summary_dynamic_cost": "462.97"}},
            "financial_api_payload": {"projection_revision": "cost_summary:7", "source_complete": True,
                "rows": [{"row_key": "project-1", "values": {"summary_dynamic_cost": "462.97"}}]},
            "import_replay_checks": [{"round": phase, "same_key_identical": True,
                                       "overlap_stale_code": "revision_conflict"} for phase in (1, 2)],
            "same_row_occ": [{"editors": editors, "statuses": [409, 409, 200, *([409] if editors == 4 else [])],
                "conflict_codes": ["revision_conflict"] * (editors - 1),
                "identical_winner_replay": True, "losers_retried": False} for editors in (3, 4)],
            "observers": {"observer-a": copy.deepcopy(observer), "observer-b": copy.deepcopy(observer)}}


@pytest.mark.parametrize("transport", ["compatibility-json", "default-bundle-v6"])
def test_final_readback_matches_independent_money_but_never_qualifies_execution(transport):
    observed = simulated_final_readback()
    for observer in observed["observers"].values():
        observer["transport"] = transport
    proof = mod.verify_final_readback(observed, 4)
    assert proof["readback_matches_oracle"] and proof["financial_sql_and_api_match"]
    assert proof["leaf_oracle"]["total_cents"] == 46297
    assert proof["verified_occ_editor_counts"] == [3, 4] and proof["verified_import_replays"] == 2
    assert proof["verified_observers"] == 2 and proof["verified_note_controls"] == 2
    assert all(proof[key] is False for key in ("execution_witnessed", "snapshot_hash_verified_from_excerpts",
               "job_terminals_verified", "business_acceptance_qualified", "performance_qualified"))


@pytest.mark.parametrize("fault", [
    "schema", "mode", "count", "phase", "source-money", "leaf-offsetting", "manual-value", "manual-extra",
    "note-amount", "sql-money", "api-money", "api-revision", "replay-false", "stale-code", "replay-missing",
    "occ-extra-winner", "occ-code", "winner-replay", "loser-retry", "occ-missing", "observer-missing",
    "observer-duplicate", "observer-money", "note-value", "race-note", "revision", "hash", "bad-hash", "transport",
])
def test_final_readback_rejects_control_and_convergence_gaps(fault):
    observed = simulated_final_readback()
    other = observed["observers"]["observer-b"]
    if fault in {"schema", "mode", "count", "phase"}:
        key = {"mode": "fixture_mode", "count": "source_rows"}.get(fault, fault)
        observed[key] = "wrong" if fault in {"schema", "mode"} else 6 if fault == "count" else 1
    elif fault == "source-money":
        observed["sources"][0]["amount"] = "0.00"
    elif fault == "leaf-offsetting":
        observed["leaves"][0]["split_amount"] += 1
        observed["leaves"][1]["split_amount"] -= 1
    elif fault == "manual-value":
        observed["manual_amounts"][next(iter(observed["manual_amounts"]))] = "999.00"
    elif fault in {"manual-extra", "note-amount"}:
        observed["manual_amounts"][observed["leaves"][0]["row_id"]] = "999.00"
        if fault == "note-amount":
            observed["leaves"][0]["split_amount"] = "999.00"
    elif fault in {"sql-money", "api-money", "api-revision"}:
        if fault == "sql-money":
            observed["financial_sql"]["values"]["summary_dynamic_cost"] = "462.96"
        elif fault == "api-money":
            observed["financial_api_payload"]["rows"][0]["values"]["summary_dynamic_cost"] = "462.98"
        else:
            observed["financial_api_payload"]["projection_revision"] = "cost_summary:6"
    elif fault in {"replay-false", "stale-code", "replay-missing"}:
        if fault == "replay-missing":
            observed["import_replay_checks"].pop()
        else:
            key = "same_key_identical" if fault == "replay-false" else "overlap_stale_code"
            observed["import_replay_checks"][0][key] = False if fault == "replay-false" else "unauthorized"
    elif fault.startswith("occ-") or fault in {"winner-replay", "loser-retry"}:
        race = observed["same_row_occ"][1]
        if fault == "occ-missing":
            observed["same_row_occ"].pop()
        elif fault == "occ-extra-winner":
            race["statuses"][0] = 200
        elif fault == "occ-code":
            race["conflict_codes"][0] = "ledger_accounting_busy"
        else:
            race["identical_winner_replay" if fault == "winner-replay" else "losers_retried"] = fault == "loser-retry"
    elif fault == "observer-missing":
        observed["observers"].pop("observer-b")
    elif fault == "observer-duplicate":
        other["rows"].append(copy.deepcopy(other["rows"][0]))
    elif fault == "observer-money":
        other["rows"][0]["values"]["split_amount"] = "0.00"
    elif fault in {"note-value", "race-note"}:
        target = mod.select_edit_targets(observed["leaves"], 4)[2 if fault == "note-value" else 0]["row_id"]
        next(row for row in other["rows"] if row["row_key"] == target)["values"]["remark"] = "wrong-note"
    else:
        key = "content_hash" if fault in {"hash", "bad-hash"} else fault
        other[key] = "b" * 64 if fault == "hash" else "invalid" if fault == "bad-hash" else "different"
    with pytest.raises((AssertionError, ValueError)):
        mod.verify_final_readback(observed, 4)


def test_readonly_cli_uses_pinned_size_and_sanitizes_invalid_readback(tmp_path, capsys):
    output, pin = pinned_fixture(tmp_path)
    args = ["--verify-fixture", str(output), "--expected-manifest-sha256", pin]
    assert mod.main(args) == 0
    assert json.loads(capsys.readouterr().out)["fixture_validated"]
    readback = tmp_path / "supplied-readback.json"
    observed = simulated_final_readback()
    readback.write_text(json.dumps(observed, default=str), encoding="utf-8")
    assert mod.main([*args, "--readback", str(readback)]) == 0
    assert json.loads(capsys.readouterr().out)["readback"]["execution_witnessed"] is False
    observed["sources"][0]["amount"] = "owner-private-value"
    readback.write_text(json.dumps(observed, default=str), encoding="utf-8")
    assert mod.main([*args, "--readback", str(readback)]) == 2
    result = capsys.readouterr()
    assert json.loads(result.out) == {"status": "blocked", "error_type": "ValueError"}
    assert "owner-private-value" not in result.out + result.err
    with pytest.raises(SystemExit) as invalid:
        mod.main([*args, "--source-rows", "4"])
    assert invalid.value.code == 2
    capsys.readouterr()
    unused = tmp_path / "must-not-exist"
    with pytest.raises(SystemExit) as invalid:
        mod.main(["--output", str(unused), "--expected-manifest-sha256", pin])
    assert invalid.value.code == 2 and not unused.exists()


def test_optimized_python_cannot_bypass_readonly_intake_or_readback_assertions(tmp_path):
    output, pin = pinned_fixture(tmp_path)
    result = subprocess.run([sys.executable, "-O", "-B", "-m", "scripts.cloud_workload_fixture",
        "--verify-fixture", str(output), "--expected-manifest-sha256", pin],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=10)
    assert result.returncode == 2 and json.loads(result.stdout) == {"status": "blocked", "error_type": "ValueError"}
    result = subprocess.run([sys.executable, "-O", "-B", "-c",
        "from scripts.cloud_workload_fixture import verify_final_readback; verify_final_readback({}, 4)"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=10)
    assert result.returncode != 0 and "requires Python assertions enabled" in result.stderr


@pytest.mark.parametrize("editors", [3, 4])
@pytest.mark.parametrize("fault", ["", "all-success", "all-conflict", "replay-drift", "wrong-conflict-code", "missing-conflict-code"])
def test_same_row_request_contract_reuses_revision_and_never_retries_conflicts(editors, fault):
    lock, calls, stored = threading.Lock(), [], {}

    def request(client, label, path, command, user, key):
        model = MutationDryRunRequest.model_validate(command)
        assert path == "/mutations" and model.expected_revision == 7 and model.revision_scope == "row"
        assert model.entity_id == "real-runtime-leaf" and model.field_key == "remark"
        with lock:
            calls.append((key, user))
            if key in stored:
                status, payload = stored[key]
                if fault == "replay-drift":
                    payload = {**payload, "revision": 999}
            else:
                status = (200 if fault == "all-success" else 409 if fault == "all-conflict"
                          else 200 if len(stored) == 0 else 409)
                payload = {"revision": 8} if status == 200 else {"code": "revision_conflict"}
                if status == 409 and fault == "wrong-conflict-code":
                    payload = {"code": "ledger_accounting_busy"}
                if status == 409 and fault == "missing-conflict-code":
                    payload = {}
                stored[key] = status, payload
        return SimpleNamespace(status_code=status, json=lambda: payload)

    target = {"row_id": "real-runtime-leaf", "edit_revision": 7}
    if fault:
        with pytest.raises(AssertionError):
            same_row_edit_race(request, object(), target, label="offline-model", editors=editors)
    else:
        note, proof = same_row_edit_race(request, object(), target, label="offline-model", editors=editors)
        assert note.startswith("same-cell-") and proof["losers_retried"] is False
        assert sorted(proof["statuses"]) == [200, *([409] * (editors - 1))]
        assert proof["conflict_codes"] == ["revision_conflict"] * (editors - 1)
        assert len(calls) == editors + 1


def test_historical_cloud_perf_environment_default_and_explicit_fixture_selection():
    from scripts.cloud_perf import environment

    state = {"driver_output": "/output", "image": "synthetic-image", "postgres_image": "synthetic-pg", "rows": 1000}
    assert environment(state)["COSTFLOW_PERF_FIXTURE_MODE"] == "historical-smoke"
    assert environment({**state, "fixture_mode": mod.MODE})["COSTFLOW_PERF_FIXTURE_MODE"] == mod.MODE


def test_historical_smoke_refuses_representative_fixture_before_any_docker(tmp_path, monkeypatch):
    import sys

    from scripts import cloud_perf

    monkeypatch.setattr(cloud_perf, "smoke", lambda *a, **kw: pytest.fail("Changed historical smoke reached Docker"))
    output = tmp_path / "unused"
    monkeypatch.setattr(sys, "argv", ["cloud_perf", "smoke", "--fixture-mode", mod.MODE,
                                     "--output", str(output), "--image", "sha256:" + "a" * 64])
    with pytest.raises(SystemExit) as raised:
        cloud_perf.main()
    assert raised.value.code == 2 and not output.exists()
