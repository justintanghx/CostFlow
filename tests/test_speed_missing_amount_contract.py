"""Synthetic checks for source retention and financial status separation."""

import asyncio
import copy
import selectors
from unittest.mock import AsyncMock, Mock, patch

import pytest

from business_api.api_paged_preparation import _blank_speed
from business_api.api_speed_source_bootstrap import (
    SpeedBootstrapUnready,
    _active_speed_amounts,
    _financial_state,
)
from business_api.flow_leaf_projection import _projection_engine_from_rows, _record_from_source
from business_api.lark_source_reconciliation import _adopt_speed_provisional_predecessors
from business_api.lark_speed_mapper import map_speed_record
from business_api.postgres_read_models import _flow_detail
from costflow.constants import SOURCE_SPEED_LARK
from costflow.integrations.lark_source_observations import flow_source_observation


def _source_module_path(module_name, candidate):
    """Prefer the reviewed external candidate, then the installed repository module."""
    if candidate.is_file():
        return candidate
    from pathlib import Path

    import business_api

    short = module_name.removeprefix("business_api.")
    for directory in business_api.__path__:
        standard = Path(directory) / (short + ".py")
        if standard.is_file():
            return standard
    raise FileNotFoundError(f"source module unavailable: {module_name}")


def _provider_row(source, number, *, table="table", amount="10"):
    return {"source_key": source, "record_key": f"{source}:request:{number.lower()}",
            "source_record_id": "123", "request_no": number, "amount": amount,
            "status": "Approved", "is_deleted": 0,
            "raw_json": {"__api_provider_identity": ["tenant", "international", "app", table, "record"]}}


class _ProviderCursor:
    """Synthetic existing-row reader; no database or external transport."""
    def __init__(self, old):
        self.old = old
        self.rows = []

    async def execute(self, sql, params):
        if "record_key like 'speed_lark:fingerprint:" in sql:
            self.rows = []
            return
        assert "select * from source_transactions where org_id=%s and (" in sql
        old = self.old
        numbered = old["request_no"].lower() in params[2]
        keyed = old["record_key"] in params[3] or old["record_key"] in params[5]
        provider = (len(params) == 8 and old["raw_json"]["__api_provider_identity"] in params[7].obj
                    and old["source_key"] == params[6])
        self.rows = [copy.deepcopy(old)] if numbered or keyed or provider else []

    async def fetchall(self):
        return self.rows


def _reconcile_provider_case(source, *, same_table=True):
    from business_api.lark_source_reconciliation import reconcile_lark_import
    from business_api.models import SourceImportRequest
    from business_api.source_import_changes import SourceImportChanges

    old = _provider_row(source, "OLD-1")
    before = copy.deepcopy(old)
    new = _provider_row(source, "NEW-1", table="table" if same_table else "another-table")
    body = SourceImportRequest(source_kind="source_rows", source_key=source,
                               base_revision=1, import_mode="incremental", rows=[new])
    resolved = []
    with patch("business_api.lark_source_reconciliation.protected_lark_keys",
               new=AsyncMock(return_value={old["record_key"]})):
        result = asyncio.run(reconcile_lark_import(
            _ProviderCursor(old), body, SourceImportChanges([], [], 1),
            org_id="local", resolved_rows=resolved))
    assert old == before
    return result, resolved, old


@pytest.mark.parametrize("source", ["speed_lark", "payment_lark"])
def test_same_provider_cannot_duplicate_numbered_flow_after_request_number_changes(source):
    (changes, conflicts, _), resolved, old = _reconcile_provider_case(source)
    assert not resolved
    assert not changes.changed_rows and not changes.removed_keys
    assert conflicts == [{"request_no": "new-1", "reason": "provider_record_request_number_changed",
                          "record_keys": sorted([old["record_key"], f"{source}:request:new-1"])}]


@pytest.mark.parametrize("source", ["speed_lark", "payment_lark"])
def test_record_id_in_another_provider_table_is_a_distinct_new_flow(source):
    (changes, conflicts, _), resolved, _ = _reconcile_provider_case(source, same_table=False)
    assert not conflicts and len(resolved) == 1
    assert changes.added_count == 1


def _synthetic_postgres_dsn():
    import os

    from psycopg.conninfo import conninfo_to_dict

    value = os.environ.get("COSTFLOW_TEST_POSTGRES_DSN", "")
    if not value:
        pytest.skip("explicit existing synthetic PostgreSQL fixture not supplied")
    fields = conninfo_to_dict(value)
    assert (fields.get("host"), fields.get("port"), fields.get("dbname"), fields.get("user")) == (
        "127.0.0.1", "55443", "costflow_shadow", "costflow_business")
    return value


@pytest.mark.parametrize("source", ["speed_lark", "payment_lark"])
def test_provider_renumbering_is_held_by_original_postgres_reconciliation(source):
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb

    from business_api.lark_source_reconciliation import reconcile_lark_import
    from business_api.models import SourceImportRequest
    from business_api.source_import_changes import SourceImportChanges

    dsn = _synthetic_postgres_dsn()

    async def check():
        conn = await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("select current_database() as db,current_user as role")
                assert await cur.fetchone() == {"db": "costflow_shadow", "role": "costflow_business"}
                await cur.execute("create temporary table source_transactions (org_id text, "
                    "source_key text,record_key text,request_no text,source_record_id text, "
                    "amount text,status text,is_deleted integer,raw_json jsonb) on commit drop")
                old = _provider_row(source, "OLD-1")
                await cur.execute("insert into source_transactions values "
                    "('local',%s,%s,%s,%s,%s,%s,0,%s)",
                    (source, old["record_key"], old["request_no"], old["source_record_id"],
                     old["amount"], old["status"], Jsonb(old["raw_json"])))
                body = SourceImportRequest(source_kind="source_rows", source_key=source,
                    base_revision=1, import_mode="incremental", rows=[_provider_row(source, "NEW-1")])
                resolved = []
                # The existing financial/manual guard is unchanged. Only the new
                # provider lookup/reconciliation SQL is exercised on real PG here.
                with patch("business_api.lark_source_reconciliation.protected_lark_keys",
                           new=AsyncMock(return_value={old["record_key"]})):
                    changes, conflicts, _ = await reconcile_lark_import(
                        cur, body, SourceImportChanges([], [], 1), org_id="local", resolved_rows=resolved)
                assert not resolved and not changes.changed_rows and not changes.removed_keys
                assert conflicts[0]["reason"] == "provider_record_request_number_changed"
                await cur.execute("select record_key,request_no,amount from source_transactions")
                assert await cur.fetchall() == [{"record_key": old["record_key"],
                    "request_no": "OLD-1", "amount": "10"}]
    asyncio.run(check(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))


def test_api_preparation_counts_provider_predecessor_before_loading_oversized_row():
    from types import SimpleNamespace

    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb

    from business_api.api_leaf_preparation import PAGE_BYTES, resolve_sources

    dsn = _synthetic_postgres_dsn()

    async def check():
        conn = await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("select current_database() as db,current_user as role")
                assert await cur.fetchone() == {"db": "costflow_shadow", "role": "costflow_business"}
                await cur.execute("create temporary table source_transactions (org_id text, "
                    "source_key text,record_key text,request_no text,raw_json jsonb) on commit drop")
                old = _provider_row("speed_lark", "OLD-1")
                raw = {**old["raw_json"], "synthetic_padding": "x" * PAGE_BYTES}
                await cur.execute("insert into source_transactions values ('local',%s,%s,%s,%s)",
                    (old["source_key"], old["record_key"], old["request_no"], Jsonb(raw)))
                with pytest.raises(ValueError, match="api_reconciliation_input_byte_bound"):
                    await resolve_sources(cur, [_provider_row("speed_lark", "NEW-1")],
                        SimpleNamespace(source_key="speed_lark"), None, SimpleNamespace(org_id="local"))
    asyncio.run(check(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))


def test_linked_blank_amount_source_row_is_not_a_discardable_template():
    fields = {
        "Request No.": "",
        "Status": "Approved",
        "__api_source_evidence": {"parent_items": {"kind": "object"}},
    }
    assert _blank_speed(fields) is False
    fields["__api_source_evidence"]["parent_items"]["kind"] = "empty_object"
    assert _blank_speed(fields) is True


def test_missing_amount_keeps_source_finance_not_ready_even_with_old_output():
    assert _financial_state(3, 1) == "not_ready"
    assert _financial_state(0, 0) == "not_ready"
    assert _financial_state(4, 0) == "ready"
    with pytest.raises(SpeedBootstrapUnready, match="speed_missing_amount_count_invalid"):
        _financial_state(4, -1)


def test_same_provider_adopts_old_blank_total_identity_after_amount_arrives():
    provider = ["speed_1", "app", "table", "record", "form"]
    old = {"source_key": "speed_lark", "request_no": "",
           "record_key": "speed_lark:fingerprint:old-content",
           "raw_json": {"__api_provider_identity": provider}}
    new = {"source_key": "speed_lark", "request_no": "",
           "record_key": "speed_lark:fingerprint:new-amount",
           "raw_json": {"__api_provider_identity": provider}}
    assert _adopt_speed_provisional_predecessors([new], [old]) == {old["record_key"]}
    assert new["record_key"] == old["record_key"]


def test_project_detail_displays_missing_amount_as_absent_not_zero():
    source = {"source_key": "speed_lark", "record_key": "speed_lark:request:r-1",
              "recognized_project_id": "project-1", "desc_project": "100 Main St",
              "flow_amount": "", "is_leaf": True}
    blank = _flow_detail(source)
    assert blank["recognized_project_id"] == "project-1"
    assert blank["record_key"] == source["record_key"]
    assert blank["flow_amount"] is None
    assert blank["amount_missing"] is True
    zero = _flow_detail({**source, "flow_amount": "0"})
    assert zero["flow_amount"] == 0.0
    assert zero["amount_missing"] is False


def test_shared_projection_keeps_blank_amount_flow_under_project():
    source = map_speed_record(SOURCE_SPEED_LARK, {
        "fields": {"Request No.": "R-BLANK", "Project": "100 Main St",
                   "Status": "Approved", "Currency": ["USD"]}}, source_id="speed_1")
    engine, _ = _projection_engine_from_rows(
        project_rows=[{"project_id": "project-1", "project_number": "",
                       "project_name": "100 Main St", "raw_json": {}}],
        cost_code_rows=[], vendor_rows=[], contract_rows=[],
    )
    rows = engine.auto_split(_record_from_source(source))
    assert rows
    assert any(row.recognized_project_id for row in rows)


def test_no_project_name_keeps_existing_unresolved_relation_diagnostic():
    record = {"fields": {"Status": "Approved", "Currency": ["USD"],
                         "__api_source_evidence": {"parent_items": {
                             "kind": "object", "reference_count": 0,
                             "sha256": "a" * 64, "references_hash": "b" * 64}}}}
    assert _blank_speed(record["fields"]) is False
    source = map_speed_record(SOURCE_SPEED_LARK, record, source_id="speed_1")
    assert source["amount"] == ""
    assert source["desc_project"] == ""
    observed = flow_source_observation("speed_1", record)
    assert observed["diagnostic"] == "missing_request_with_nonempty_parent_unresolved"


def test_final_amount_count_includes_retained_rows_and_later_fill():
    class Cursor:
        def __init__(self, amounts):
            self.amounts = amounts

        async def execute(self, sql, params):
            assert "from source_transactions" in sql
            assert params == ("local", "speed_lark")

        async def fetchone(self):
            return {"flow_count": len(self.amounts),
                    "missing_amount_count": sum(value == "" for value in self.amounts)}

    def run(coro):
        try:
            coro.send(None)
        except StopIteration as result:
            return result.value
        raise AssertionError("synthetic cursor unexpectedly performed I/O")

    # The new mapped page has a valid amount; one older live row is retained.
    assert run(_active_speed_amounts(Cursor(["", "100"]), org_id="local")) == {
        "flow_count": 2, "missing_amount_count": 1}
    assert _financial_state(4, 1) == "not_ready"
    # Refeeding that same physical source record with its amount fills the gap.
    assert run(_active_speed_amounts(Cursor(["125", "100"]), org_id="local")) == {
        "flow_count": 2, "missing_amount_count": 0}
    assert _financial_state(5, 0) == "ready"



def test_speed_configured_worker_resolves_each_run_and_does_not_capture_when_unconfigured(monkeypatch):
    from types import SimpleNamespace

    from business_api import api_speed_source_nightly_binding as binding
    from business_api.models import UserContext

    monkeypatch.setenv(binding.FEATURE, "1")
    monkeypatch.setenv("BUSINESS_API_LARK_API_SYNC_ENABLED", "1")
    first = UserContext(user_id="synthetic-configurer", role="admin", org_id="local")
    second = first.model_copy(update={"project_ids": ["changed-scope"]})
    actors = iter([first, second, None])
    guard = AsyncMock()
    schedule = SimpleNamespace(configured_import_actor=AsyncMock(side_effect=lambda source: next(actors)),
                               require_backend_flow_import_authorization=guard)
    built = []

    def build(repo, **kwargs):
        built.append(kwargs)
        return SimpleNamespace(run_once=AsyncMock(return_value={"status": "synthetic"}),
                               original_import_adapter=SimpleNamespace(reconcile_pending=AsyncMock()))

    monkeypatch.setattr(binding, "build_speed_worker", build)
    app = SimpleNamespace()
    worker = binding.ConfiguredSpeedSourceWorker(SimpleNamespace(), app=app, transport=None, schedule=schedule)
    assert asyncio.run(worker.run_once()) == {"status": "synthetic"}
    assert asyncio.run(worker.run_once()) == {"status": "synthetic"}
    assert asyncio.run(worker.run_once()) == {"status": "not_configured"}
    assert [item["user"] for item in built] == [first, second]
    assert all(item["app"] is app and item["schedule"] is schedule for item in built)
    monkeypatch.setenv(binding.FEATURE, "0")
    assert asyncio.run(worker.run_once()) == {"status": "disabled"}
    assert schedule.configured_import_actor.await_count == 3


def test_speed_binds_original_guarded_adapter_without_a_second_publisher(monkeypatch):
    from types import SimpleNamespace

    from business_api import api_source_nightly_worker as native
    from business_api import api_speed_source_nightly_binding as binding
    from business_api.models import UserContext

    user = UserContext(user_id="synthetic-configurer", role="admin", org_id="local")
    app, schedule = SimpleNamespace(), SimpleNamespace()
    repo = SimpleNamespace(_pool=None)
    adapter = SimpleNamespace(collect=AsyncMock(), publish=AsyncMock(), reconcile_pending=AsyncMock())
    factory = Mock(return_value=adapter)
    monkeypatch.setattr(native, "build_scheduled_original_flow_import_factory", factory)
    worker = binding.build_speed_worker(repo, user=user, app=app, schedule=schedule)
    assert worker.collector is adapter.collect and worker.publisher is adapter.publish
    assert worker.original_import_adapter is adapter
    assert worker.schedule is schedule and worker.user is user
    assert factory.call_args.kwargs["app"] is app
    assert factory.call_args.kwargs["source_id"] == "speed_lark"
    assert factory.call_args.kwargs["user"] is user
    assert callable(factory.call_args.kwargs["capture_file"])
    adapter.publish.assert_not_awaited()


def test_speed_runtime_binds_only_the_real_app_schedule_without_creating_actor_or_task(monkeypatch):
    from types import SimpleNamespace

    from fastapi import FastAPI

    from business_api import api_speed_source_nightly_runtime as runtime
    from business_api.api_source_nightly_schedule import ApiSourceNightlySchedule

    app, pool = FastAPI(), object()
    repo = SimpleNamespace(_pool=pool)
    app.state.repository, app.state.async_postgres_pool = repo, pool
    schedule = ApiSourceNightlySchedule(pool, repository=repo, current_actor_resolver=AsyncMock())
    app.state.scheduled_original_import_authorizer = schedule.require_backend_import_authorization
    monkeypatch.setattr(runtime, "PostgresBusinessRepository", type(repo))
    for flag in [runtime.ENABLED, runtime.FEATURE, "BUSINESS_API_LARK_API_SYNC_ENABLED",
                 "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED"]:
        monkeypatch.setenv(flag, "1")
    runtime.install_speed_source_nightly_runtime(app, lambda: None)
    assert app.state.speed_source_nightly_worker.schedule is schedule
    assert app.state.speed_source_nightly_worker.user is None
    assert app.state.speed_source_nightly_task is None
    app.state.async_postgres_pool = object()
    with pytest.raises(RuntimeError, match="api_speed_backend_identity_unwired"):
        runtime.install_speed_source_nightly_runtime(app, lambda: None)
    monkeypatch.setenv(runtime.ENABLED, "0")
    runtime.install_speed_source_nightly_runtime(app, lambda: None)
    assert app.state.speed_source_nightly_worker is None


class _CompleteSourceCursor:
    """Read-only synthetic source rows; no durable stage or external connection."""

    def __init__(self, rows):
        self.old_rows = copy.deepcopy(rows)
        self.rows = []
        self.sql = []

    async def execute(self, sql, params=None):
        self.sql.append(sql)
        assert "business_api_" not in sql
        assert sql.lstrip().lower().startswith("select")
        if ("record_key like 'speed_lark:fingerprint:" in sql
                or "business_source_content_fingerprints" in sql):
            self.rows = []
        elif "from source_transactions" in sql:
            self.rows = copy.deepcopy(self.old_rows)
        else:
            raise AssertionError(sql)

    async def fetchall(self):
        return self.rows


def _complete_api_speed_delta():
    from business_api.lark_source_identity import TIMES, coalesce_lark_parents
    from business_api.models import SourceDeltaCommitRequest, SourceInventoryRequest
    from business_api.source_import_changes import SourceImportChanges
    from costflow.services.source_delta import build_source_inventory

    old = _provider_row("speed_lark", "OLD-1")
    old["raw_json"].update({TIMES: {"updated_at": "2026-01-01T00:00:00Z"},
                            "__api_origin": ["speed_1", "old-record"]})
    new = copy.deepcopy(old)
    new["amount"] = "12"
    new["raw_json"][TIMES] = {"updated_at": "2026-02-01T00:00:00Z"}
    new["raw_json"]["__api_provider_identity"][-1] = "new-record"
    new["raw_json"]["__api_origin"] = ["speed_2", "new-record"]
    selected, = coalesce_lark_parents([old, new])
    unchanged = _provider_row("speed_lark", "UNCHANGED-1", amount="7")
    inventory = SourceInventoryRequest(**build_source_inventory(
        [selected, unchanged], source_key="speed_lark", base_revision=3, import_mode="incremental"))
    body = SourceDeltaCommitRequest(source_kind="source_rows", source_key="speed_lark",
        base_revision=3, import_mode="incremental", rows=[selected], inventory=inventory,
        inventory_hash="a" * 64, preview_only=True)
    return body, SourceImportChanges([selected], [], 2), old


@pytest.mark.parametrize("lock_rows", [False, True], ids=["preview", "commit"])
def test_complete_api_source_reuses_same_reconciliation_and_restores_full_history(lock_rows):
    from types import SimpleNamespace

    from business_api.api_leaf_preparation import reconcile_complete_api_source
    from business_api.lark_source_identity import VERSIONS, raw_values
    from business_api.source_refresh import ValidatedRefresh

    body, changes, old = _complete_api_speed_delta()
    original = body.model_dump(mode="json")
    cursor = _CompleteSourceCursor([old])
    context = ValidatedRefresh(SimpleNamespace(), SimpleNamespace(source_key="speed_lark"))
    with patch("business_api.lark_source_reconciliation.protected_lark_keys",
               new=AsyncMock(return_value=set())):
        result, conflicts, mappings = asyncio.run(reconcile_complete_api_source(
            cursor, body, changes, org_id="local", lock_rows=lock_rows, refresh_context=context))
    assert not conflicts and not mappings
    assert result.accepted_count == 2  # Includes the inventory's hash-only unchanged row.
    assert len(result.changed_rows) == 1 and not result.removed_keys
    assert result.changed_rows[0]["amount"] == "12"
    assert raw_values(result.changed_rows[0])[VERSIONS] == raw_values(body.rows[0])[VERSIONS]
    assert len(raw_values(result.changed_rows[0])[VERSIONS]) == 2
    assert body.model_dump(mode="json") == original
    identity_reads = [sql for sql in cursor.sql if "select * from source_transactions" in sql]
    assert identity_reads and all(("for update" in sql) is lock_rows for sql in identity_reads)


def test_complete_api_source_does_not_change_ordinary_strict_generation_conflicts():
    from types import SimpleNamespace

    from business_api.lark_source_reconciliation import reconcile_lark_import
    from business_api.source_refresh import ValidatedRefresh

    body, changes, old = _complete_api_speed_delta()
    context = ValidatedRefresh(SimpleNamespace(), SimpleNamespace(source_key="speed_lark"))
    with patch("business_api.lark_source_reconciliation.protected_lark_keys",
               new=AsyncMock(return_value=set())):
        result, conflicts, _ = asyncio.run(reconcile_lark_import(
            _CompleteSourceCursor([old]), body, changes, org_id="local", refresh_context=context))
    assert not result.changed_rows
    assert conflicts[0]["reason"] == "source_version_ambiguous"
    assert result.accepted_count == 1  # The unchanged inventory item is still represented.


def test_complete_api_source_refuses_forged_selected_winner_before_source_queries():
    from business_api.api_leaf_preparation import reconcile_complete_api_source

    body, changes, old = _complete_api_speed_delta()
    row = {**body.rows[0], "amount": "999"}
    body = body.model_copy(update={"rows": [row]})
    cursor = _CompleteSourceCursor([old])
    with pytest.raises(ValueError, match="does not match|api_projection_identity_conflict"):
        asyncio.run(reconcile_complete_api_source(cursor, body, changes, org_id="local"))
    assert not cursor.sql


def test_complete_api_source_conflicts_do_not_reappear_in_restored_changes():
    from business_api.api_leaf_preparation import reconcile_complete_api_source
    from business_api.source_import_changes import SourceImportChanges

    body, changes, old = _complete_api_speed_delta()
    conflict = {"request_no": "old-1", "reason": "multiple_protected_parents", "record_keys": ["old"]}
    returned = SourceImportChanges([], ["retained-alias"], 1)
    reconcile = AsyncMock(return_value=(returned, [conflict], []))
    with patch("business_api.lark_source_reconciliation.reconcile_lark_import", new=reconcile):
        result, conflicts, mappings = asyncio.run(reconcile_complete_api_source(
            _CompleteSourceCursor([old]), body, changes, org_id="local"))
    assert not result.changed_rows
    assert result.removed_keys == ["retained-alias"] and result.accepted_count == 1
    assert conflicts == [conflict] and not mappings


def test_complete_api_source_payment_uses_original_reconciler_without_replanning():
    from types import SimpleNamespace

    from business_api.api_leaf_preparation import reconcile_complete_api_source
    from business_api.source_import_changes import SourceImportChanges

    body = SimpleNamespace(source_key="payment_lark", rows=[])
    changes, cursor = SourceImportChanges([], [], 4), object()
    expected = (changes, [], [])
    reconcile = AsyncMock(return_value=expected)
    with patch("business_api.lark_source_reconciliation.reconcile_lark_import", new=reconcile), \
            patch("business_api.source_import_changes.plan_source_import_changes", new=AsyncMock()) as plan:
        assert asyncio.run(reconcile_complete_api_source(
            cursor, body, changes, org_id="local", lock_rows=False)) == expected
    reconcile.assert_awaited_once_with(cursor, body, changes, org_id="local",
                                      lock_rows=False, refresh_context=None)
    plan.assert_not_awaited()


@pytest.fixture
def _secure_flow_module(monkeypatch):
    import importlib.util
    import sys
    from pathlib import Path

    import business_api

    candidate = Path(__file__).resolve().parents[2] / "private-source-test-api-candidate"
    modules = [
        ("file_imports", "production_file_imports_project_channel_candidate.py"),
        ("import_lifecycle", "production_import_lifecycle_unlimited_same_run_recovery_candidate.py"),
        ("secure_file_imports", "production_secure_file_imports_backend_same_run_recovery_candidate.py"),
    ]
    for short, filename in modules:
        name = "business_api." + short
        spec = importlib.util.spec_from_file_location(name, _source_module_path(short, candidate / filename))
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        monkeypatch.setattr(business_api, short, module, raising=False)
        spec.loader.exec_module(module)
    return module


def _secure_flow_request(module, logical="speed_lark"):
    from business_api.api_source_staging import digest
    from costflow.integrations.lark_api_registry import registered_sources

    source_id = logical
    import_type = "source_payment_lark" if source_id == "payment" else "source_speed_lark"
    run_id = "10000000-0000-0000-0000-000000000001"
    source_run = "20000000-0000-0000-0000-000000000002"
    configured_by = "synthetic-configurer"
    ids = {"payment"} if source_id == "payment" else {"speed_1", "speed_2", "speed_3"}
    registrations = [{"source_id": row.source_id, "registered_sheet_id": row.sheet_id,
                      "registration_hash": row.registration_hash}
                     for row in sorted(registered_sources(), key=lambda value: value.source_id)
                     if row.source_id in ids]
    capture = {"run_id": source_run, "generation": 1, "export_scope_id": "synthetic-export",
               "artifact_sha256": "b" * 64, "artifact_bytes": 123}
    origin = {"protocol": "source-config-import-v1", "source_id": source_id,
              "slot_date": "2026-11-03", "config_revision": 3, "generation": 1,
              "claim_id": "30000000-0000-0000-0000-000000000003", "run_id": run_id,
              "configured_by": configured_by, "backend_actor": "api-source-nightly:" + source_id.replace("_", "-")}
    binding = {"source_id": source_id, "registration_hash": digest(registrations),
               "file_hash": "c" * 64, "capture_session_id": "api-source:" + run_id,
               "capture": capture}
    return module.ImportRequest(import_type=import_type, filename="source.json", org_id="local",
        actor_session_id="", base_revision=3,
        idempotency_key="source-master-run-" + digest(["local", configured_by, source_id, run_id]),
        source_binding=binding, scheduled_authorization=origin)


@pytest.mark.parametrize("logical", ["payment", "speed_lark"])
def test_secure_complete_api_authorizes_exact_source_and_original_lifecycle_identity(
        _secure_flow_module, monkeypatch, logical):
    from types import SimpleNamespace

    from business_api.models import UserContext

    module = _secure_flow_module
    request = _secure_flow_request(module, logical)
    authorizer = AsyncMock()
    store = SimpleNamespace(find_idempotent_preview=AsyncMock(return_value=None))
    service = module.SecureImportService(repository=object(), org_id="local", lifecycle_store=store,
                                         scheduled_authorizer=authorizer)
    monkeypatch.setattr(module, "check_business_permission",
                        AsyncMock(return_value=SimpleNamespace(allowed=True)))
    user = UserContext(user_id="synthetic-configurer", role="admin", org_id="local")
    asyncio.run(service.authorize(user=user, request=request))
    authorizer.assert_awaited_once_with(logical, user=user, request=request)
    assert request.actor_session_id == "" and not request.form_key


@pytest.mark.parametrize("damage", ["human", "owner", "registration", "extra"])
def test_secure_complete_api_binding_rejects_human_owner_or_registration_drift(
        _secure_flow_module, monkeypatch, damage):
    from dataclasses import replace
    from types import SimpleNamespace

    from business_api.models import UserContext

    module = _secure_flow_module
    request = _secure_flow_request(module)
    binding = copy.deepcopy(request.source_binding)
    if damage == "human":
        request = replace(request, scheduled_authorization=None, actor_session_id="human-session")
    elif damage == "owner":
        binding["capture_session_id"] = "api-source:other-run"
    elif damage == "registration":
        binding["registration_hash"] = "a" * 64
    else:
        binding["manual_file"] = True
    request = replace(request, source_binding=binding)
    guard = AsyncMock()
    service = module.SecureImportService(repository=object(), org_id="local",
        lifecycle_store=SimpleNamespace(find_idempotent_preview=AsyncMock()), scheduled_authorizer=guard)
    monkeypatch.setattr(module, "check_business_permission",
                        AsyncMock(return_value=SimpleNamespace(allowed=True)))
    with pytest.raises(ValueError, match="import_source_binding_invalid"):
        asyncio.run(service.authorize(user=UserContext(user_id="synthetic-configurer", role="admin"),
                                      request=request))
    guard.assert_not_awaited()


def test_secure_complete_api_json_parse_dispatch_requires_scheduled_origin(
        _secure_flow_module, monkeypatch, tmp_path):
    from dataclasses import replace

    from business_api import file_imports

    module = _secure_flow_module
    request = _secure_flow_request(module)
    payload = tmp_path / "synthetic.json"
    payload.write_bytes(b"{}")
    marker = object()
    def parser(raw, *, source_binding):
        return marker if raw == b"{}" and source_binding is request.source_binding else None

    def legacy(**kwargs):
        return "legacy"

    monkeypatch.setattr(file_imports, "parse_flow_source_json", parser)
    monkeypatch.setattr(module, "parse_import_path", legacy)
    service = module.SecureImportService(repository=object(), org_id="local")
    assert service._parse_staged(request, str(payload)) is marker
    assert service._parse_staged(replace(request, scheduled_authorization=None), str(payload)) == "legacy"
    assert service._parse_staged(replace(request, filename="source.xlsx"), str(payload)) == "legacy"


def _secure_parsed_delta(module, request):
    from business_api.models import SourceCaptureBinding

    body, _, _ = _complete_api_speed_delta()
    capture = SourceCaptureBinding(**request.source_binding["capture"])
    inventory = body.inventory.model_copy(update={"capture": capture})
    body = body.model_copy(update={"capture": capture, "inventory": inventory,
        "actor_session_id": request.source_binding["capture_session_id"],
        "preview_hash": "d" * 64, "preview_only": False})
    state = body.model_dump(mode="json", exclude={"rows"})
    return module.ParsedImportFile(import_type=request.import_type, entity_type="source_rows",
        source_kind="source_rows", source_key="speed_lark", rows=body.rows, source_delta=state)


def test_secure_complete_api_preview_rechecks_original_hash_and_preserves_payload_state(
        _secure_flow_module):
    from business_api.models import SourceDeltaPreviewResponse, UserContext

    module = _secure_flow_module
    request = _secure_flow_request(module)
    parsed = _secure_parsed_delta(module, request)
    state = copy.deepcopy(parsed.source_delta)
    user = UserContext(user_id="synthetic-configurer", role="admin")
    preview = SourceDeltaPreviewResponse(source_key="speed_lark", base_revision=3,
        preview_hash="d" * 64, counts={"added_rows": 1}, source_conflicts=[])
    repo = type("SyntheticPreviewRepo", (), {})()
    repo.preview_source_delta = AsyncMock(return_value=preview)
    service = module.SecureImportService(repository=repo, org_id="local")
    report = asyncio.run(service._preview_report(request=request, parsed=parsed,
                                                payload=b"{}", user=user))
    sent = repo.preview_source_delta.await_args
    assert sent.kwargs == {"user": user, "api_complete_source": True}
    assert sent.args[0].preview_only is True and sent.args[0].preview_hash == "d" * 64
    assert sent.args[0].actor_session_id == request.source_binding["capture_session_id"]
    assert parsed.source_delta == state
    assert report["preview_hash"] == "d" * 64
    assert report["source_inventory_rows"] == 2 and report["delta_upload_rows"] == 1
    repo.preview_source_delta.return_value = preview.model_copy(update={"preview_hash": "e" * 64})
    with pytest.raises(module.ImportConflictError, match="scheduled_flow_preview_binding_changed"):
        asyncio.run(service._preview_report(request=request, parsed=parsed, payload=b"{}", user=user))
    assert parsed.source_delta == state
    repo.preview_source_delta.return_value = preview.model_copy(update={"source_conflicts": [{"reason": "held"}]})
    with pytest.raises(module.ImportConflictError, match="scheduled_flow_source_conflict"):
        asyncio.run(service._preview_report(request=request, parsed=parsed, payload=b"{}", user=user))
    assert parsed.source_delta == state


def test_secure_complete_api_optional_state_preserves_legacy_fingerprint(_secure_flow_module):
    import hashlib
    import json
    from dataclasses import asdict, replace

    module = _secure_flow_module
    parsed = module.ParsedImportFile(import_type="vendor_master", entity_type="vendor_master",
        rows=[{"vendor_id": "synthetic", "updated_at": "transport-receipt"}])
    legacy = asdict(parsed)
    legacy.pop("source_delta")
    for row in legacy["rows"]:
        row.pop("updated_at")
    expected = hashlib.sha256(json.dumps(legacy, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), default=str).encode()).hexdigest()
    assert module._parsed_fingerprint(parsed) == expected
    assert "source_delta" not in module._parsed_state(parsed)
    changed = replace(parsed, source_delta={"preview_hash": "d" * 64})
    assert module._parsed_fingerprint(changed) != expected
    assert module._parsed_state(changed)["source_delta"] == {"preview_hash": "d" * 64}


class _PGTempTransactionPool:
    """Only lend the one owned PG connection, preserving its temporary tables."""

    def __init__(self, connection):
        self.connection_object = connection

    async def acquire(self):
        pool = self

        class Borrowed:
            async def __aenter__(self):
                self.transaction = pool.connection_object.transaction()
                await self.transaction.__aenter__()
                return self

            async def __aexit__(self, *args):
                return await self.transaction.__aexit__(*args)

            def cursor(self):
                return pool.connection_object.cursor()

        return Borrowed()


@pytest.fixture
def _actual_source_transaction_modules(monkeypatch):
    import importlib.util
    import sys
    from pathlib import Path

    import business_api

    candidate = Path(__file__).resolve().parents[2] / "private-source-test-api-candidate"
    loaded = {}
    for short, filename in [
        ("import_lifecycle", "production_import_lifecycle_unlimited_same_run_recovery_candidate.py"),
        ("postgres_repository", "production_postgres_repository_source_candidate.py"),
    ]:
        name = "business_api." + short
        spec = importlib.util.spec_from_file_location(name, _source_module_path(short, candidate / filename))
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        monkeypatch.setattr(business_api, short, module, raising=False)
        spec.loader.exec_module(module)
        loaded[short] = module
    return loaded


async def _pg_source_transaction_seed(connection, source):
    from psycopg import sql
    from psycopg.types.json import Jsonb

    from business_api.impact import ImpactGraph
    from business_api.models import (
        SourceCaptureBinding,
        SourceImportRequest,
        SourceImportResponse,
        SourceMetaRecord,
        UserContext,
    )
    from business_api.repository import (
        _source_import_payload_with_response,
        _source_import_request_payload,
    )

    async with connection.transaction():
        async with connection.cursor() as cur:
            await cur.execute("select current_database() as db,current_user as role")
            assert await cur.fetchone() == {"db": "costflow_shadow", "role": "costflow_business"}
            for name in ["source_transactions", "business_mutations", "business_compute_jobs", "file_import_runs"]:
                await cur.execute(sql.SQL("create temporary table {} (like public.{} including defaults "
                                          "including constraints including indexes) on commit preserve rows").format(
                                              sql.Identifier(name), sql.Identifier(name)))
                await cur.execute("select relnamespace=pg_my_temp_schema() as own_temp from pg_class where oid=to_regclass(%s)", (name,))
                assert (await cur.fetchone())["own_temp"] is True
            # Any unexpected unqualified fresh-path table fails rather than falling
            # through to a public fixture relation. No persistent schema is changed.
            await cur.execute("set search_path to pg_temp")
            row = _provider_row(source, "PG-1")
            body = SourceImportRequest(source_kind="source_rows", source_key=source,
                base_revision=2, rows=[row], idempotency_key="synthetic-committed-source-key",
                actor_session_id="api-source:synthetic-original-run",
                capture=SourceCaptureBinding(run_id="40000000-0000-0000-0000-000000000004",
                    generation=1, export_scope_id="synthetic-export", artifact_sha256="a" * 64, artifact_bytes=2))
            user = UserContext(user_id="synthetic-configurer", role="admin", org_id="local")
            impact = ImpactGraph().resolve("import", "source_rows")
            response = SourceImportResponse(revision=3, source_kind="source_rows", source_key=source,
                source_batch_id="synthetic-committed-batch", rows_imported=1,
                source_meta=SourceMetaRecord(source_key=source), operation_id="synthetic-original-operation",
                diagnostics_id="synthetic-original-diagnostics", impacted=impact, queued_jobs=[])
            payload = _source_import_payload_with_response(_source_import_request_payload(body), response)
            await cur.execute("insert into source_transactions(source_key,record_key,request_no,amount,remark,raw_json) "
                              "values(%s,%s,'PG-1','10','before',%s)",
                              (source, row["record_key"], Jsonb(row["raw_json"])))
            await cur.execute("insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,"
                "entity_key,idempotency_key,operation,entity_type,entity_id,base_revision,revision,payload,impact) "
                "values('synthetic-committed-audit','synthetic-original-operation','synthetic-original-diagnostics',"
                "%s,%s,%s,'import','source_rows',%s,2,3,%s,%s)",
                (user.user_id, "source_rows:" + source, body.idempotency_key, source,
                 Jsonb(payload), Jsonb(impact.model_dump(mode="json"))))
            await cur.execute("insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,job_type) "
                              "values('synthetic-original-job','synthetic-committed-audit','synthetic-original-operation',"
                              "'synthetic-original-diagnostics','rebuild_split_rows')")
            run_id = "50000000-0000-0000-0000-000000000005"
            claim_id = "60000000-0000-0000-0000-000000000006"
            await cur.execute("insert into file_import_runs(run_id,org_id,user_id,actor_session_id,import_type,"
                "idempotency_key,base_revision,file_hash,file_bytes,parser_version,status,apply_claim_id) "
                "values(%s,'local',%s,'',%s,'synthetic-file-key',2,%s,2,'synthetic-parser','applying',%s)",
                (run_id, user.user_id, "source_payment_lark" if source == "payment_lark" else "source_speed_lark",
                 "a" * 64, claim_id))
    return body, user, impact, response, run_id, claim_id


@pytest.mark.parametrize("failure", ["wrong_claim", "after_persist"])
def test_actual_source_pg_finalize_denial_rolls_back_source_job_and_durable_result(
        _actual_source_transaction_modules, failure):
    import psycopg
    from psycopg.rows import dict_row

    modules = _actual_source_transaction_modules
    dsn = _synthetic_postgres_dsn()

    async def check():
        connection = await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row, autocommit=True)
        try:
            body, user, impact, response, run_id, claim_id = await _pg_source_transaction_seed(connection, "payment_lark")
            pool = _PGTempTransactionPool(connection)
            repo = modules["postgres_repository"].PostgresBusinessRepository(dsn, connection_pool=pool)
            lifecycle = modules["import_lifecycle"].PostgresImportLifecycleStore(dsn, connection_pool=pool)
            cursors = []

            async def validate(cur):
                cursors.append(cur)
                await cur.execute("update source_transactions set remark='validated' where source_key=%s", (body.source_key,))
                await cur.execute("update business_compute_jobs set progress_stage='validated'")

            async def finalize(cur, result):
                cursors.append(cur)
                assert result["audit_id"] == "synthetic-committed-audit"
                await lifecycle.mark_succeeded_in_transaction(cur, run_id=run_id, org_id="local",
                    user_id=user.user_id, claim_id=claim_id if failure == "after_persist" else "70000000-0000-0000-0000-000000000007",
                    result=result)
                raise RuntimeError("synthetic rejection after durable mark")

            expected = "no longer authoritative" if failure == "wrong_claim" else "after durable mark"
            with pytest.raises(RuntimeError, match=expected):
                await repo.import_source(body, user=user, impact=impact,
                    operation_id="synthetic-replay-operation", diagnostics_id="synthetic-replay-diagnostics",
                    validate_in_transaction=validate, finalize_in_transaction=finalize, api_complete_source=True)
            assert len(cursors) == 2 and cursors[0] is cursors[1]
            async with connection.cursor() as cur:
                await cur.execute("select remark,amount from source_transactions")
                assert await cur.fetchone() == {"remark": "before", "amount": "10"}
                await cur.execute("select progress_stage from business_compute_jobs")
                assert (await cur.fetchone())["progress_stage"] == "queued"
                await cur.execute("select status,result,apply_claim_id::text as claim from file_import_runs")
                assert await cur.fetchone() == {"status": "applying", "result": None, "claim": claim_id}
                await cur.execute("select count(*) as count from business_mutations")
                assert (await cur.fetchone())["count"] == 1
        finally:
            await connection.close()

    asyncio.run(check(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))


@pytest.mark.parametrize("source", ["payment_lark", "speed_lark"])
def test_actual_source_pg_cold_idempotent_receipt_does_not_upsert_source_or_queue_again(
        _actual_source_transaction_modules, source):
    import psycopg
    from psycopg.rows import dict_row

    from business_api.models import SourceImportRequest

    modules = _actual_source_transaction_modules
    dsn = _synthetic_postgres_dsn()

    async def check():
        connection = await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row, autocommit=True)
        try:
            body, user, impact, response, run_id, claim_id = await _pg_source_transaction_seed(connection, source)
            pool = _PGTempTransactionPool(connection)
            async with connection.cursor() as cur:
                await cur.execute("select xmin::text as version,record_key,remark,amount from source_transactions")
                before = await cur.fetchall()
            for _attempt in range(2):
                repo = modules["postgres_repository"].PostgresBusinessRepository(dsn, connection_pool=pool)
                lifecycle = modules["import_lifecycle"].PostgresImportLifecycleStore(dsn, connection_pool=pool)
                cursors = []

                async def validate(cur, *, cursors=cursors):
                    cursors.append(cur)
                    await cur.execute("select count(*) as count from business_mutations where idempotency_key=%s", (body.idempotency_key,))
                    assert (await cur.fetchone())["count"] == 1

                async def finalize(cur, result, *, cursors=cursors, lifecycle=lifecycle):
                    cursors.append(cur)
                    assert result["audit_id"] == "synthetic-committed-audit"
                    saved = await lifecycle.mark_succeeded_in_transaction(cur, run_id=run_id, org_id="local",
                        user_id=user.user_id, claim_id=claim_id, result=result)
                    assert saved["status"] == "succeeded"

                # The second call uses a fresh service and model reloaded from
                # durable-shaped JSON, never an in-memory publication cache.
                resumed = SourceImportRequest.model_validate(body.model_dump(mode="json"))
                result = await repo.import_source(resumed, user=user, impact=impact,
                    operation_id="synthetic-replay-operation", diagnostics_id="synthetic-replay-diagnostics",
                    validate_in_transaction=validate, finalize_in_transaction=finalize, api_complete_source=True)
                assert result == response
                assert len(cursors) == 2 and cursors[0] is cursors[1]
                async with connection.cursor() as cur:
                    await cur.execute("select xmin::text as version,record_key,remark,amount from source_transactions")
                    assert await cur.fetchall() == before
                    await cur.execute("select count(*) as count from business_compute_jobs")
                    assert (await cur.fetchone())["count"] == 1
                    await cur.execute("select count(*) as count from business_mutations")
                    assert (await cur.fetchone())["count"] == 1
                    await cur.execute("select status,result->>'audit_id' as audit from file_import_runs")
                    assert await cur.fetchone() == {"status": "succeeded", "audit": "synthetic-committed-audit"}
        finally:
            await connection.close()

    asyncio.run(check(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))


async def _pg_recovery_run_state(connection):
    async with connection.cursor() as cur:
        await cur.execute("select run_id::text as run_id,org_id,user_id,import_type,idempotency_key,"
            "status,preview_token_hash,result,error,confirmed_at,apply_claim_id::text as claim,"
            "apply_lease_until,apply_attempt_count,updated_at from file_import_runs")
        rows = await cur.fetchall()
        assert len(rows) == 1
        return rows[0]


async def _pg_ready_expired_recovery(connection, source):
    from business_api.import_lifecycle import PostgresImportLifecycleStore

    body, user, impact, response, run_id, claim_id = await _pg_source_transaction_seed(connection, source)
    async with connection.transaction():
        async with connection.cursor() as cur:
            await cur.execute("update file_import_runs set confirmed_at=clock_timestamp(),"
                "preview_token_hash=%s,apply_lease_until=clock_timestamp()-interval '1 second'",
                (PostgresImportLifecycleStore._token_hash("synthetic-original-preview"),))
    return user, response, run_id, claim_id


@pytest.mark.parametrize("source", ["payment_lark", "speed_lark"])
def test_actual_source_pg_recovery_cas_live_is_held_then_expired_claim_is_rotated(
        _actual_source_transaction_modules, source):
    import psycopg
    from psycopg.rows import dict_row

    modules = _actual_source_transaction_modules
    dsn = _synthetic_postgres_dsn()

    async def check():
        connection = await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row, autocommit=True)
        try:
            user, response, run_id, claim_id = await _pg_ready_expired_recovery(connection, source)
            store = modules["import_lifecycle"].PostgresImportLifecycleStore(
                dsn, connection_pool=_PGTempTransactionPool(connection))
            async with connection.cursor() as cur:
                await cur.execute("update file_import_runs set apply_lease_until=clock_timestamp()+interval '1 day'")
            before = await _pg_recovery_run_state(connection)
            resumed = await store.resume_preview(org_id="local", user_id=user.user_id,
                import_type=before["import_type"], idempotency_key=before["idempotency_key"],
                replacement_token="synthetic-replacement-preview", allow_expired_apply=True)
            assert resumed["preview_token_hash"] == before["preview_token_hash"]
            assert await _pg_recovery_run_state(connection) == before
            with pytest.raises(RuntimeError, match="token is invalid"):
                await store.claim_confirmation(run_id=run_id, org_id="local", user_id=user.user_id,
                    token="synthetic-replacement-preview", base_revision=2)
            with pytest.raises(RuntimeError, match="active apply lease"):
                await store.claim_confirmation(run_id=run_id, org_id="local", user_id=user.user_id,
                    token="synthetic-original-preview", base_revision=2)
            assert await _pg_recovery_run_state(connection) == before
            async with connection.cursor() as cur:
                await cur.execute("update file_import_runs set apply_lease_until=clock_timestamp()-interval '1 second'")
            expired = await _pg_recovery_run_state(connection)
            held = await store.resume_preview(org_id="local", user_id=user.user_id,
                import_type=before["import_type"], idempotency_key=before["idempotency_key"],
                replacement_token="synthetic-replacement-preview", allow_expired_apply=False)
            assert held["preview_token_hash"] == expired["preview_token_hash"]
            assert await _pg_recovery_run_state(connection) == expired
            rotated = await store.resume_preview(org_id="local", user_id=user.user_id,
                import_type=before["import_type"], idempotency_key=before["idempotency_key"],
                replacement_token="synthetic-replacement-preview", allow_expired_apply=True)
            assert rotated["preview_token_hash"] == store._token_hash("synthetic-replacement-preview")
            assert rotated["apply_claim_id"] == claim_id and rotated["status"] == "applying"
            claimed = await store.claim_confirmation(run_id=run_id, org_id="local", user_id=user.user_id,
                token="synthetic-replacement-preview", base_revision=2)
            assert claimed["apply_claim_id"] != claim_id
            assert claimed["apply_attempt_count"] == before["apply_attempt_count"] + 1
            assert claimed["idempotency_key"] == before["idempotency_key"]
            async with connection.cursor() as cur:
                await cur.execute("select apply_lease_until>clock_timestamp() as active from file_import_runs")
                assert (await cur.fetchone())["active"] is True
            current = await _pg_recovery_run_state(connection)
            await store.resume_preview(org_id="local", user_id=user.user_id,
                import_type=before["import_type"], idempotency_key=before["idempotency_key"],
                replacement_token="synthetic-cannot-rotate-again", allow_expired_apply=True)
            assert await _pg_recovery_run_state(connection) == current
        finally:
            await connection.close()

    asyncio.run(check(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))


@pytest.mark.parametrize("missing", ["confirmation", "token", "claim", "lease", "result_present", "error_present"])
def test_actual_source_pg_recovery_missing_proof_never_issues_replacement_claim(
        _actual_source_transaction_modules, missing):
    import psycopg
    from psycopg.rows import dict_row

    modules = _actual_source_transaction_modules
    dsn = _synthetic_postgres_dsn()

    async def check():
        connection = await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row, autocommit=True)
        try:
            user, response, run_id, claim_id = await _pg_ready_expired_recovery(connection, "payment_lark")
            changes = {
                "confirmation": "confirmed_at=null",
                "token": "preview_token_hash=null",
                "claim": "apply_claim_id=null",
                "lease": "apply_lease_until=null",
                "result_present": "result='{}'::jsonb",
                "error_present": "error='synthetic previous failure'",
            }
            async with connection.cursor() as cur:
                await cur.execute("update file_import_runs set " + changes[missing])
            before = await _pg_recovery_run_state(connection)
            store = modules["import_lifecycle"].PostgresImportLifecycleStore(
                dsn, connection_pool=_PGTempTransactionPool(connection))
            resumed = await store.resume_preview(org_id="local", user_id=user.user_id,
                import_type=before["import_type"], idempotency_key=before["idempotency_key"],
                replacement_token="synthetic-new-proof-required", allow_expired_apply=True)
            assert resumed["preview_token_hash"] != store._token_hash("synthetic-new-proof-required")
            assert await _pg_recovery_run_state(connection) == before
            # The recovery caller must use the new token. It may not fall back
            # to the old secret after resume failed its evidence predicate.
            with pytest.raises(RuntimeError, match="token is invalid"):
                await store.claim_confirmation(run_id=run_id, org_id="local", user_id=user.user_id,
                    token="synthetic-new-proof-required", base_revision=2)
            assert await _pg_recovery_run_state(connection) == before
        finally:
            await connection.close()

    asyncio.run(check(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))


def test_actual_source_pg_recovery_committed_result_is_replayed_without_new_claim(
        _actual_source_transaction_modules):
    import psycopg
    from psycopg.rows import dict_row

    modules = _actual_source_transaction_modules
    dsn = _synthetic_postgres_dsn()

    async def check():
        connection = await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row, autocommit=True)
        try:
            user, response, run_id, claim_id = await _pg_ready_expired_recovery(connection, "speed_lark")
            store = modules["import_lifecycle"].PostgresImportLifecycleStore(
                dsn, connection_pool=_PGTempTransactionPool(connection))
            async with connection.transaction():
                async with connection.cursor() as cur:
                    await store.mark_succeeded_in_transaction(cur, run_id=run_id, org_id="local",
                        user_id=user.user_id, claim_id=claim_id, result={"audit_id": "synthetic-committed-audit"})
            before = await _pg_recovery_run_state(connection)
            returned = await store.resume_preview(org_id="local", user_id=user.user_id,
                import_type=before["import_type"], idempotency_key=before["idempotency_key"],
                replacement_token="synthetic-new-unused", allow_expired_apply=True)
            assert returned["status"] == "succeeded" and returned["result"] == before["result"]
            assert await _pg_recovery_run_state(connection) == before
            replay = await store.claim_confirmation(run_id=run_id, org_id="local", user_id=user.user_id,
                token="synthetic-original-preview", base_revision=2)
            assert replay["status"] == "succeeded" and replay["apply_claim_id"] == claim_id
            assert await _pg_recovery_run_state(connection) == before
        finally:
            await connection.close()

    asyncio.run(check(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))


def test_actual_source_pg_recovery_keeps_owner_and_same_key_binding(_actual_source_transaction_modules):
    import psycopg
    from psycopg.rows import dict_row

    modules = _actual_source_transaction_modules
    dsn = _synthetic_postgres_dsn()

    async def check():
        connection = await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row, autocommit=True)
        try:
            user, response, run_id, claim_id = await _pg_ready_expired_recovery(connection, "payment_lark")
            store = modules["import_lifecycle"].PostgresImportLifecycleStore(
                dsn, connection_pool=_PGTempTransactionPool(connection))
            before = await _pg_recovery_run_state(connection)
            for change in [{"user_id": "different-owner"}, {"idempotency_key": "different-key"}]:
                arguments = {"org_id": "local", "user_id": user.user_id,
                    "import_type": before["import_type"], "idempotency_key": before["idempotency_key"],
                    "replacement_token": "synthetic-new-unused", "allow_expired_apply": True, **change}
                with pytest.raises(KeyError):
                    await store.resume_preview(**arguments)
                assert await _pg_recovery_run_state(connection) == before
        finally:
            await connection.close()

    asyncio.run(check(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))


@pytest.fixture
def _full_flow_postgres_dsn():
    """Reuse the original disposable-schema fixture, never initialize public."""
    from types import SimpleNamespace

    from tests.test_business_api_postgres_roundtrip import postgres_dsn

    lifecycle = postgres_dsn.__wrapped__(SimpleNamespace(param="086_production_occ"))
    dsn = next(lifecycle)
    try:
        from tests.test_business_api_postgres_roundtrip import _schema_scoped_sql
        from tests.test_source_generation_lease_postgres import _refresh_test_admin

        # Same three native-file migrations as the retained app-entry fixture.
        with _refresh_test_admin(dsn) as admin:
            schema = admin.execute("select current_schema()").fetchone()[0]
            for name in ("020_secure_file_import_runs.sql", "023_import_lifecycle.sql", "024_import_lifecycle_payload.sql"):
                admin.execute(_schema_scoped_sql("business_api/sql/" + name, schema))
            admin.execute(f'grant select,insert,update on "{schema}".file_import_runs to costflow_business')
        yield dsn
    finally:
        lifecycle.close()


@pytest.mark.parametrize("logical", ["payment", "speed_lark"])
def test_complete_native_flow_refresh_commit_compute_and_cold_readback(
        _full_flow_postgres_dsn, _actual_source_transaction_modules, monkeypatch, logical):
    """Missing fresh-write lane: original lease, native packet, SQL, jobs and reads."""
    import hashlib
    import importlib.util
    import json
    import sys
    from pathlib import Path
    from types import SimpleNamespace
    from uuid import uuid4

    import httpx
    from psycopg import connect

    import business_api
    from business_api.impact import ImpactGraph
    from business_api.models import SourceDeltaCommitRequest, UserContext
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.source_refresh import PostgresSourceRefresh
    from costflow.integrations import lark_candidate_projection as projection
    from costflow.integrations.lark_api_registry import registered_sources
    from tests.test_source_generation_lease_postgres import _install_refresh_schema

    root = Path(__file__).resolve().parents[2]
    for short, path in [
        ("api_leaf_preparation", root / "speed-missing-amount-candidate/business_api/api_leaf_preparation.py"),
        ("lark_source_reconciliation", root / "speed-missing-amount-candidate/business_api/lark_source_reconciliation.py"),
        ("file_imports", root / "private-source-test-api-candidate/production_file_imports_project_channel_candidate.py"),
        ("api_payment_source_nightly_binding", root / "payment_binding_candidate/business_api/api_payment_source_nightly_binding.py"),
        ("api_speed_source_nightly_binding", root / "speed-missing-amount-candidate/business_api/api_speed_source_nightly_binding.py"),
    ]:
        name = "business_api." + short
        spec = importlib.util.spec_from_file_location(name, _source_module_path(short, path))
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        monkeypatch.setattr(business_api, short, module, raising=False)
        spec.loader.exec_module(module)
    payment = sys.modules["business_api.api_payment_source_nightly_binding"]
    parser = sys.modules["business_api.file_imports"]
    modules = _actual_source_transaction_modules
    dsn = _full_flow_postgres_dsn
    _install_refresh_schema(dsn)
    # Only the captured fake transport may supply external source responses.
    monkeypatch.setattr(httpx.AsyncClient, "request", AsyncMock(side_effect=AssertionError("external HTTP forbidden")))
    monkeypatch.setattr(httpx.Client, "request", Mock(side_effect=AssertionError("external HTTP forbidden")))

    async def scenario():
        repo = modules["postgres_repository"].PostgresBusinessRepository(dsn)
        repo.source_refresh = PostgresSourceRefresh(repo._pool)
        store = modules["import_lifecycle"].PostgresImportLifecycleStore(dsn, connection_pool=repo._pool)
        user = UserContext(user_id="synthetic-configurer", role="super_admin", org_id="local")
        claim = SimpleNamespace(source_id=logical, run_id=str(uuid4()))
        ids = ["payment"] if logical == "payment" else ["speed_1", "speed_2", "speed_3"]
        profiles = json.loads(projection._PROFILES.read_text(encoding="utf-8"))["sources"]
        targets = {item.source_id: item for item in registered_sources()}
        records = {}
        for source in ids:
            fields = {"Request No.": "synthetic-" + source, "Status": "Approved", "Currency": "USD",
                "Amount": 10, "Amount(Please enter)": 10, "Payee": "Acme", "Payee Name": "Acme",
                "Payee's full name": "Acme", "Vendor Name": "Acme",
                "Project": "123 Synthetic Drive", "Project (Street #+Street Name Only)": "123 Synthetic Drive",
                "Cost Code Detail": "01-01-0010", "Payment Details-Hard Cost Cost Code": "01-01-0010"}
            if source == "payment":
                fields.update({"Level": "Project Expense (Hard Cost)", "Confirm Total Amount": 10,
                    "Payment Details (Project Expense - Hard Cost)-Project": "123 Synthetic Drive",
                    "Payment Details (Project Expense - Hard Cost)-Amount": "10",
                    "Payment Details (Project Expense - Hard Cost)-Cost Code": "01-01-0010"})
            records[source] = {"record_id": "recSynthetic" + source.replace("_", ""), "fields": fields}

        async def fields(reader, source):
            return [{"field_id": item["field_id"], "field_name": item["canonical_name"],
                "type": item["type"]} for item in profiles[source.source_id]], "c" * 64

        async def request(method, path, *, params, body):
            assert method == "POST" and body == {} and params == {"page_size": 500}
            source = next(key for key in ids if targets[key].table_id in path)
            return {"code": 0, "data": {"has_more": False, "total": 1, "items": [records[source]]}}

        async def read(sql, params=()):
            async with repo._pool.connection() as conn:
                return [dict(row) for row in await (await conn.execute(sql, params)).fetchall()]

        async def snapshot():
            return {table: await read(f"select to_jsonb(t) as row from {table} t order by to_jsonb(t)::text")
                for table in ("source_transactions", "business_mutations", "business_compute_jobs",
                    "business_source_refresh_heads", "business_source_refresh_runs", "file_import_runs")}

        try:
            with connect(dsn) as conn:
                conn.execute("update cloud_project_master set project_name='123 Synthetic Drive',"
                    "revision=revision+1 where project_id='project-1'")
                conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                    "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),('local','01-01-0010','Labor',3)")
                conn.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                    "values(1,'synthetic-contracts','recalculate_contract_rollups',0)")
            with patch.object(payment.LarkLiveCapture, "fields", new=fields):
                captured = await payment.capture_flow_file(repo, logical, claim=claim, user=user,
                    transport=SimpleNamespace(request=AsyncMock(side_effect=request)))
            parsed = parser.parse_flow_source_json(captured["payload"], source_binding=captured["source_binding"])
            body = SourceDeltaCommitRequest(**parsed.source_delta, rows=parsed.rows)
            assert len(body.inventory.items) == len(ids) and len(body.rows) == len(ids)
            assert body.lark_import_intent is None and body.capture is not None
            run_id, apply_claim = str(uuid4()), str(uuid4())
            with connect(dsn) as conn:
                conn.execute("insert into file_import_runs(run_id,org_id,user_id,actor_session_id,import_type,"
                    "idempotency_key,base_revision,file_hash,file_bytes,parser_version,status,apply_claim_id,upload_payload) "
                    "values(%s,'local',%s,'',%s,%s,%s,%s,%s,%s,'applying',%s,%s)",
                    (run_id, user.user_id, parsed.import_type, 'synthetic-file-' + claim.run_id, body.base_revision,
                        hashlib.sha256(captured['payload']).hexdigest(), len(captured['payload']),
                        'synthetic-native-parser', apply_claim, captured['payload']))

            async def validate(cur):
                row = await store._locked_run(cur, run_id, org_id=user.org_id, user_id=user.user_id)
                assert str(row["apply_claim_id"]) == apply_claim
                assert row["status"] in {"applying", "succeeded"}

            async def finalize(cur, result):
                await store.mark_succeeded_in_transaction(cur, run_id=run_id, org_id=user.org_id,
                    user_id=user.user_id, claim_id=apply_claim, result=result)

            async def fail_after_mark(cur, result):
                await finalize(cur, result)
                raise RuntimeError("synthetic-after-native-mark")

            arguments = dict(user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                operation_id=claim.run_id, diagnostics_id="synthetic-full-flow",
                validate_in_transaction=validate, api_complete_source=True)
            before = await snapshot()
            with pytest.raises(RuntimeError, match="synthetic-after-native-mark"):
                await repo.import_source(body, finalize_in_transaction=fail_after_mark, **arguments)
            assert await snapshot() == before
            result = await repo.import_source(body, finalize_in_transaction=finalize, **arguments)
            assert result.business_changed and not result.source_conflicts
            assert len(await read("select * from source_transactions")) == len(ids)
            lease = (await read("select state from business_source_refresh_runs"))[0]["state"]
            assert lease["status"] == "succeeded"
            durable = (await read("select status,result from file_import_runs where run_id=%s", (run_id,)))[0]
            assert durable["status"] == "succeeded" and durable["result"]["source_batch_id"] == result.source_batch_id
            committed = await snapshot()
            cold = modules["postgres_repository"].PostgresBusinessRepository(dsn)
            cold.source_refresh = PostgresSourceRefresh(cold._pool)
            try:
                rebuilt = SourceDeltaCommitRequest.model_validate_json(body.model_dump_json())
                recovered = await cold.source_delta_result(rebuilt, user=user)
                assert recovered.model_dump(mode="json") == result.model_dump(mode="json")
                replay = await cold.import_source(rebuilt, finalize_in_transaction=finalize, **arguments)
                assert replay.model_dump(mode="json") == result.model_dump(mode="json")
                assert await snapshot() == committed
            finally:
                await cold._pool.close()
            computed = await repo.run_queued_compute_jobs(max_jobs=10)
            assert computed.failed == 0 and computed.completed == len(result.queued_jobs), computed.model_dump()
            reader = PostgresReadModelProvider(dsn)
            try:
                coverage = reader.source_projection_coverage()
                assert coverage["complete"], coverage
                financial = reader.financial_summary(project_ids=("project-1",), scope_key="project-1")
                assert financial["metrics"]["dynamic_cost"] == 10 * len(ids), financial
            finally:
                reader.close()
            print("FRESH_NATIVE_FLOW_LEASE_ROLLBACK_COLD_RECOVERY_COMPUTE_READBACK", logical,
                "sources", len(ids), "completed_jobs", computed.completed)
        finally:
            await repo._pool.close()

    asyncio.run(scenario(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))
