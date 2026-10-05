"""Offline fixture/oracle and request contracts; no PostgreSQL or concurrency qualification."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import threading
from dataclasses import asdict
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
    import socket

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
