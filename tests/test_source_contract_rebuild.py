import asyncio
import copy
import json
import tracemalloc
from decimal import Decimal
from time import perf_counter
from types import SimpleNamespace

import pytest

from business_api.source_contract_import import parse_capture_manifest, prepare_packets
from business_api.source_contract_rebuild import (
    TABLES,
    _snapshot_json_bytes,
    begin_replacement,
    finish_replacement,
    ledger_snapshot_hash,
    manual_reference_plans,
)
from tests.test_source_contract_import import CODES, PROJECTS, VENDORS, manifest


def test_snapshot_json_bytes_preserve_complete_text_and_native_adapter_contract():
    from psycopg.adapt import PyFormat, Transformer
    from psycopg.pq import Format
    from psycopg.types.json import Jsonb, JsonbDumper

    shared = [None, True, False, -0.0, 1.25, 2**62]
    value = {"z": "汉字😀\n\"é", "a": (shared, {"nested": shared})}
    before = copy.deepcopy(value)
    expected = json.dumps(value, ensure_ascii=False).encode()
    encoded = _snapshot_json_bytes(value)
    assert type(encoded) is bytes and encoded == expected
    assert value == before and value["a"][1]["nested"] is shared
    assert type(value["a"]) is tuple
    # The JSON adapter returns bytes unchanged, rather than encoding a str again.
    assert JsonbDumper(Jsonb).dump(Jsonb(value, dumps=lambda _: encoded)) is encoded
    serialized = []

    def dumps(obj):
        serialized.append(_snapshot_json_bytes(obj))
        return serialized[-1]

    transformer = Transformer()
    actual = transformer.dump_sequence((Jsonb(value, dumps=dumps),), [PyFormat.AUTO])
    assert type(actual[0]) is bytes and actual[0] is serialized[0]
    assert actual[0] == expected
    assert transformer.formats == [Format.TEXT]
    assert transformer.types == (3802,)  # PostgreSQL jsonb OID, not bytea or a JSON string.


@pytest.mark.parametrize("case", ["bigint", "numeric_key", "nan", "surrogate", "late_decimal", "cycle", "deep"])
def test_snapshot_json_fallback_preserves_native_acceptance_and_errors(case):
    values = {
        "bigint": {"value": 1 << 100},
        "numeric_key": {1: "allowed"},
        "nan": {"value": float("nan")},
        "surrogate": {"value": "\ud800"},
        "late_decimal": {"a": "\ud800", "z": Decimal("1")},
    }
    if case == "cycle":
        value = []
        value.append(value)
    elif case == "deep":
        value = None
        for _ in range(1200):
            value = [value]
    else:
        value = values[case]
    try:
        expected = json.dumps(value, ensure_ascii=False).encode()
    except (TypeError, ValueError, RecursionError) as original:
        with pytest.raises(type(original)) as actual:
            _snapshot_json_bytes(value)
        assert str(actual.value) == str(original)
        if isinstance(original, UnicodeEncodeError):
            assert (actual.value.start, actual.value.end) == (original.start, original.end)
    else:
        assert _snapshot_json_bytes(value) == expected


@pytest.mark.parametrize("error_type", [RecursionError, MemoryError])
def test_snapshot_json_only_falls_back_for_stream_recursion(monkeypatch, error_type):
    value = {"a": [1, 2]}
    expected = json.dumps(value, ensure_ascii=False).encode()
    error = error_type("stream boundary")

    def fail(self, value, _one_shot=False):
        if _one_shot:
            return original(self, value, _one_shot=True)
        raise error

    original = json.JSONEncoder.iterencode
    monkeypatch.setattr(json.JSONEncoder, "iterencode", fail)
    if error_type is RecursionError:
        assert _snapshot_json_bytes(value) == expected
    else:
        with pytest.raises(MemoryError) as actual:
            _snapshot_json_bytes(value)
        assert actual.value is error


def test_snapshot_adapter_avoids_the_full_unicode_peak_on_bounded_fixture():
    from psycopg.adapt import PyFormat, Transformer
    from psycopg.types.json import Jsonb

    # About 1.3 MiB of wire JSON, not a capture or arbitrary process-memory padding.
    value = {"rows": [{"id": n, "raw_json": f"{n}:" + "汉😀é\n" * 512} for n in range(256)]}

    def measure(streaming):
        tracemalloc.start()
        started = perf_counter()
        try:
            transformer = Transformer()
            parameter = Jsonb(value, dumps=_snapshot_json_bytes) if streaming else json.dumps(value, ensure_ascii=False)
            dumped = transformer.dump_sequence((parameter,), [PyFormat.AUTO])
            size = len(dumped[0])
            peak = tracemalloc.get_traced_memory()[1]
            elapsed = perf_counter() - started
        finally:
            tracemalloc.stop()
        return size, peak, elapsed

    old_size, old_peak, old_seconds = measure(False)
    new_size, new_peak, new_seconds = measure(True)
    timings = []
    for streaming in (False, True):
        started = perf_counter()
        transformer = Transformer()
        parameter = Jsonb(value, dumps=_snapshot_json_bytes) if streaming else json.dumps(value, ensure_ascii=False)
        dumped = transformer.dump_sequence((parameter,), [PyFormat.AUTO])
        timings.append(perf_counter() - started)
        assert len(dumped[0]) == old_size
        del parameter, dumped, transformer
    print(json.dumps({"snapshot_adapter_fixture_bytes": old_size,
                      "native_peak_bytes": old_peak, "stream_peak_bytes": new_peak,
                      "native_traced_seconds": old_seconds, "stream_traced_seconds": new_seconds,
                      "native_untraced_seconds": timings[0], "stream_untraced_seconds": timings[1]}))
    assert old_size == new_size
    assert new_peak < old_peak


def test_finish_binds_complete_after_snapshot_without_prebuilt_unicode():
    from psycopg.adapt import PyFormat, Transformer
    from psycopg.types.json import Jsonb

    from business_api.source_contract_import import digest

    after, packets, _, _, _ = fixture()
    after["cloud_contract_ledger"][0]["note"] = "汉字😀"
    before = {table: [] for table in TABLES}

    class FinishCursor(SnapshotCursor):
        async def execute(self, sql, params):
            if sql.startswith("update business_source_contract_rebuilds"):
                self.final_params = params
                self.wire = Transformer().dump_sequence(params, [PyFormat.AUTO] * len(params))
            elif sql.startswith("update cloud_"):
                self.result = []
            else:
                await super().execute(sql, params)

    cur = FinishCursor(after)
    summary = asyncio.run(finish_replacement(
        cur, ("rebuild", before), packets, frozenset(),
        user=SimpleNamespace(org_id="local", user_id="admin"), changed_rows=[],
    ))
    assert isinstance(cur.final_params[1], Jsonb)
    assert cur.final_params[1].obj == after
    assert bytes(cur.wire[1]) == json.dumps(after, ensure_ascii=False).encode()
    assert cur.final_params[0] == digest(after)
    assert json.loads(cur.final_params[2]) == summary
    assert cur.final_params[3] == "rebuild"


def fixture():
    data = manifest()
    rows, metadata = parse_capture_manifest(data)
    packets = prepare_packets(
        rows, metadata["schema"], projects=PROJECTS, vendors=VENDORS, codes=CODES
    )
    packet = packets[0]
    contract = packet["source_contract"]
    line = contract["details"][0]
    snapshot = {table: [] for table in TABLES}
    snapshot["cloud_contract_ledger"] = [
        {
            "id": "old",
            "project_id": "S0047",
            "vendor_id": "V1",
            "raw_json": json.dumps({"source_identity": packet["source_identity"]}),
        }
    ]
    snapshot["cloud_contract_ledger_lines"] = [
        {
            "id": "old-line",
            "contract_id": "old",
            "project_id": "S0047",
            "scope_cost_code": "06-11-0030",
        }
    ]
    snapshot["cloud_contract_row_overrides"] = [
        {
            "row_id": "manual",
            "contract_ids_json": '["old"]',
            "raw_json": '{"allocation_line_id":"old-line"}',
        }
    ]
    snapshot["split_rows"] = [
        {
            "row_id": "manual",
            "leaf_overrides_json": '{"attributed_contract":"old-line"}',
            "recognized_cost_code": "06-11-0030",
            "recognized_cost_code_state": "user",
        }
    ]
    return snapshot, packets, contract, line, metadata


def test_manual_migration_uses_source_identity_and_preserves_original_snapshot():
    before, packets, contract, line, _ = fixture()
    original = copy.deepcopy(before)
    row_id, plan = manual_reference_plans(before, packets, frozenset(r["code"] for r in CODES))[0]
    assert row_id == "manual"
    assert plan.status == "migrated"
    assert plan.new_contract_id == contract["contract_id"]
    assert plan.new_line_id == line["line_id"]
    assert plan.effective_for_deduplication
    assert plan.original_choice["contract_ids_json"] == '["old"]'
    assert before == original


def test_legacy_name_amount_is_not_identity_and_pending_keeps_original_ids():
    before, packets, _, _, _ = fixture()
    before["cloud_contract_ledger"][0]["raw_json"] = "{}"
    plan = manual_reference_plans(before, packets, frozenset(r["code"] for r in CODES))[0][1]
    assert plan.status == "pending_restore"
    assert not plan.effective_for_deduplication
    assert plan.old_contract_id == "old" and plan.old_line_id == "old-line"
    assert plan.original_choice["contract_ids_json"] == '["old"]'


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_empty_legacy_metadata_is_unproven_identity_not_a_batch_crash(raw):
    before, packets, _, _, _ = fixture()
    before["cloud_contract_ledger"][0]["raw_json"] = raw
    plan = manual_reference_plans(before, packets, frozenset(r["code"] for r in CODES))[0][1]
    assert plan.status == "pending_restore"
    assert not plan.effective_for_deduplication


def test_explicit_clear_is_preserved_and_multi_choice_is_not_partially_migrated():
    before, packets, _, _, _ = fixture()
    before["cloud_contract_row_overrides"][0].update(contract_ids_json="[]", raw_json="{}")
    before["split_rows"][0]["leaf_overrides_json"] = '{"attributed_contract":""}'
    assert (
        manual_reference_plans(before, packets, frozenset(r["code"] for r in CODES))[0][1].status
        == "manual_clear"
    )
    before["cloud_contract_row_overrides"][0]["contract_ids_json"] = '["old","another"]'
    plan = manual_reference_plans(before, packets, frozenset(r["code"] for r in CODES))[0][1]
    assert plan.status == "pending_restore"
    assert plan.basis == "manual_multi_contract_choice_requires_batch"


def test_split_only_manual_line_is_not_dropped():
    before, packets, contract, _, _ = fixture()
    before["cloud_contract_row_overrides"] = []
    plan = manual_reference_plans(before, packets, frozenset(r["code"] for r in CODES))[0][1]
    assert plan.status == "migrated"
    assert plan.new_contract_id == contract["contract_id"]


def test_explicit_replacement_requires_fresh_ledger_preview():
    data = manifest()
    data["mode"] = "replace_all_recoverable"
    data["operation_scope"] = "organization"
    with pytest.raises(ValueError, match="preview_required"):
        parse_capture_manifest(data)
    data["expected_ledger_hash"] = "0" * 64
    _, metadata = parse_capture_manifest(data)
    assert metadata["mode"] == data["mode"]
    assert metadata["expected_ledger_hash"] == data["expected_ledger_hash"]


class SnapshotCursor:
    def __init__(self, before):
        self.before, self.result, self.inserted = before, [], False

    async def execute(self, sql, params):
        if "to_jsonb(t)" in sql:
            table = sql.split(" from ")[1].split()[0]
            self.result = [{"row_data": row} for row in self.before[table]]
        elif "select status,after_snapshot from business_source_contract_rebuilds" in sql:
            self.result = getattr(self, "previous", [])
        elif "insert into business_source_contract_rebuilds" in sql:
            self.inserted = True
            self.result = [{"before_snapshot": json.loads(params[-1])}]
        else:
            raise AssertionError(sql)

    async def fetchall(self):
        return self.result

    async def fetchone(self):
        return self.result[0] if self.result else None


def test_new_manual_flow_choices_are_read_at_commit_but_new_ledger_edits_reject():
    before, _, _, _, metadata = fixture()
    metadata.update(
        mode="replace_all_recoverable", expected_ledger_hash=ledger_snapshot_hash(before)
    )
    # A new manual flow choice does not block the import and is captured now.
    before["cloud_contract_row_overrides"].append({"row_id": "new", "contract_ids_json": "[]"})
    cur = SnapshotCursor(before)
    state = asyncio.run(
        begin_replacement(
            cur,
            SimpleNamespace(source_metadata=metadata),
            user=SimpleNamespace(org_id="local", user_id="admin"),
        )
    )
    assert cur.inserted and len(state[1]["cloud_contract_row_overrides"]) == 2
    # A new ledger edit cannot be discarded by a preview prepared earlier.
    before["cloud_contract_ledger"][0]["contract_amount"] = 123
    cur = SnapshotCursor(before)
    with pytest.raises(ValueError, match="ledger_changed_repreview"):
        asyncio.run(
            begin_replacement(
                cur,
                SimpleNamespace(source_metadata=metadata),
                user=SimpleNamespace(org_id="local", user_id="admin"),
            )
        )
    assert not cur.inserted


def test_replay_uses_saved_after_state_without_overwriting_new_flow_choice():
    before, _, _, _, metadata = fixture()
    metadata.update(mode="replace_all_recoverable", expected_ledger_hash=ledger_snapshot_hash(before))
    after = copy.deepcopy(before)
    after["cloud_contract_ledger"][0]["contract_amount"] = 100
    cur = SnapshotCursor(after)
    cur.previous = [{"status": "applied", "after_snapshot": copy.deepcopy(after)}]
    after["cloud_contract_row_overrides"].append({"row_id": "new", "contract_ids_json": "[]"})
    state = asyncio.run(begin_replacement(cur, SimpleNamespace(source_metadata=metadata),
                                         user=SimpleNamespace(org_id="local", user_id="admin")))
    assert state[1] is None and not cur.inserted
    after["cloud_contract_ledger"][0]["contract_amount"] = 101
    with pytest.raises(ValueError, match="ledger_changed_repreview"):
        asyncio.run(begin_replacement(cur, SimpleNamespace(source_metadata=metadata),
                                     user=SimpleNamespace(org_id="local", user_id="admin")))


def test_real_import_queue_is_bounded_and_keeps_one_dependency_operation(monkeypatch):
    from business_api.impact import ImpactGraph
    from business_api.source_contract_rebuild import queue_source_contract_projection_jobs

    calls = []

    class Cursor:
        async def execute(self, query, params=None):
            self.query = query
            assert "source_transactions" in query
            assert params == (["payment_lark", "speed_lark", "ramp"],)

        async def fetchall(self):
            if "source_transactions" in self.query:
                return [
                    {"source_key": "payment_lark", "record_key": f"payment:{n}"} for n in range(513)
                ]
            raise AssertionError("Financial scope must not be frozen to the old master directory")

    async def queue(cur, impact, **kwargs):
        calls.append((impact, kwargs))
        return impact.compute_jobs

    monkeypatch.setattr("business_api.file_imports._queue_jobs", queue)
    result = asyncio.run(
        queue_source_contract_projection_jobs(
            Cursor(),
            ImpactGraph().resolve("import", "contract_ledger"),
            audit_id="audit",
            operation_id="same-operation",
            diagnostics_id="diag",
            source_detail="verified-source",
            rows_imported=5498,
            rows_skipped=0,
        )
    )
    assert len(result) == 9
    assert [len(call[1]["request_scope"]["source_records"]) for call in calls[:3]] == [256, 256, 1]
    assert {call[1]["operation_id"] for call in calls} == {"same-operation"}
    from business_api.compute_projection_jobs import _COMPUTE_JOB_DEPENDENCY_ORDER
    from business_api.dependency_scopes import projection_global_write
    from business_api.flow_leaf_projection import source_record_scope

    assert all(projection_global_write({"request_scope": kwargs["request_scope"]}) for _, kwargs in calls)
    assert all(kwargs["request_scope"]["global_reason"] == "explicit_repair" for _, kwargs in calls)
    records = [record for _, kwargs in calls[:3] for record in source_record_scope(kwargs)]
    assert len(records) == len(set(records)) == 513
    assert set(records) == {("payment_lark", f"payment:{n}") for n in range(513)}
    terminal = ["recalculate_contract_rollups", "recalculate_supplier_rollups", "recalculate_project_rollups"]
    assert calls[-1][0].compute_jobs == terminal
    assert source_record_scope(calls[-1][1]) is None
    assert calls[-1][1].get("project_ids", []) == []
    assert sorted(terminal, key=_COMPUTE_JOB_DEPENDENCY_ORDER.index) == terminal


@pytest.mark.parametrize("scope_kind,version,full_scope", [
    ("global", 2, True), ("records", 2, False), ("projects", 2, False), ("global", None, False),
])
def test_eager_project_preparation_only_expands_explicit_global_scope(monkeypatch, scope_kind, version, full_scope):
    from business_api import project_rollup_jobs

    calls = []

    async def lock(cur, job):
        return SimpleNamespace(scope=SimpleNamespace(global_write=True))

    async def prepare(cur, job, *, full_scope):
        calls.append(full_scope)
        return "prepared"

    monkeypatch.setattr(project_rollup_jobs, "lock_projection_scope", lock)
    monkeypatch.setattr(project_rollup_jobs, "prepare_project_rollup_inputs", prepare)
    job = {"request_scope": {"scope_kind": scope_kind, "scope_version": version}}
    assert asyncio.run(project_rollup_jobs.prepare_project_rollup(None, job)) == "prepared"
    assert calls == [full_scope]


def test_eager_global_preparation_still_requires_the_organization_fence(monkeypatch):
    from business_api import project_rollup_jobs

    async def lock(cur, job):
        return SimpleNamespace(scope=SimpleNamespace(global_write=False))

    monkeypatch.setattr(project_rollup_jobs, "lock_projection_scope", lock)
    job = {"request_scope": {"scope_kind": "global", "scope_version": 2}}
    with pytest.raises(RuntimeError, match="organization input guard"):
        asyncio.run(project_rollup_jobs.prepare_project_rollup(None, job))


@pytest.mark.parametrize("request_changes,job_changes,expected_full", [
    ({}, {}, False),
    ({"candidate_change": False}, {}, True),
    ({"candidate_change": 1}, {}, True),
    ({"global_reason": "explicit_repair"}, {}, True),
    ({"global_reason": "shared_rule_change"}, {}, True),
    ({"source_contract_rebuild": True}, {}, True),
    ({"source_records": []}, {}, True),
    ({"source_records": [{"source_key": "ramp", "record_key": "one"}]}, {}, True),
    ({"write_project_ids": ["project-1"]}, {"project_ids": ["project-1"]}, True),
    ({}, {"project_ids": ["project-1"]}, True),
    ({"comparison_project_ids": ["project-1"]}, {}, True),
    ({"financial_change": True}, {}, True),
    ({}, {"source_key": "speed_lark"}, True),
    ({}, {"source_batch_id": "new-batch"}, True),
])
def test_eager_global_directory_bootstrap_is_the_only_copy_forward_exception(
        monkeypatch, request_changes, job_changes, expected_full):
    from business_api import project_rollup_jobs

    async def lock(cur, job):
        return SimpleNamespace(scope=SimpleNamespace(global_write=True))
    async def prepare(cur, job, *, full_scope):
        return full_scope
    monkeypatch.setattr(project_rollup_jobs, "lock_projection_scope", lock)
    monkeypatch.setattr(project_rollup_jobs, "prepare_project_rollup_inputs", prepare)
    job = {"project_ids": [], **job_changes, "request_scope": {
        "scope_version": 2, "scope_kind": "global", "global_reason": "bootstrap",
        "write_project_ids": [], "comparison_project_ids": [], "candidate_change": True, **request_changes}}
    assert asyncio.run(project_rollup_jobs.prepare_project_rollup(None, job)) is expected_full
    assert asyncio.run(project_rollup_jobs.prepare_project_rollup(None, job, full_scope=True)) is True


@pytest.mark.parametrize("source_key,source_batch_id", [("", ""), ("speed_lark", "current-batch")])
def test_internal_queue_keeps_explicit_source_binding(source_key, source_batch_id):
    from business_api.file_imports import _queue_jobs
    from business_api.impact import ImpactGraph

    calls = []

    class Cursor:
        async def execute(self, query, params):
            calls.append((query, params))

    scope = {"scope_version": 2, "scope_kind": "records",
             "source_records": [{"source_key": "speed_lark", "record_key": "one"}]}
    jobs = asyncio.run(_queue_jobs(Cursor(),
        ImpactGraph().resolve("import", "contract_ledger").model_copy(update={
            "compute_jobs": ["fingerprint_source_rows"]}),
        audit_id="audit", operation_id="one-operation", diagnostics_id="diagnostics",
        source_detail="bounded prerequisite", rows_imported=0, rows_skipped=0,
        request_scope=scope, source_key=source_key, source_batch_id=source_batch_id))
    assert len(jobs) == len(calls) == 1
    assert calls[0][1][7:9] == (source_key, source_batch_id)
    assert jobs[0].request_scope["source_records"] == scope["source_records"]
