from copy import deepcopy

import pytest

from business_api.contract_reset_plan import TABLES, build_reset_plan, validate_reset_plan


def inventory():
    value = {k: [] for k in TABLES}
    value["cloud_contract_row_overrides"] = [
        {"row_id": "chosen", "revision": 3, "contract_ids_json": '["old"]', "is_deleted": 0},
        {"row_id": "clear", "revision": 4, "contract_ids_json": "[]", "is_deleted": 0},
    ]
    value["split_rows"] = [
        {
            "row_id": "chosen",
            "revision": 7,
            "leaf_overrides_json": '{"attributed_contract":"oldline","note":"keep"}',
            "split_amount": 12.34,
            "recognized_project_name": "manual project",
            "recognized_cost_code": "manual code",
        }
    ]
    return value


def test_once_reset_includes_clear_and_preserves_all_three_manual_columns():
    before = inventory()
    plan = build_reset_plan(before, run_id="approved-once", cutoff="2026-11-12T00:00:00Z")
    patches = validate_reset_plan(plan, before, run_id="approved-once")
    assert {p["identity"] for p in patches if p["table"] == "cloud_contract_row_overrides"} == {
        "chosen",
        "clear",
    }
    flow = next(p for p in patches if p["table"] == "split_rows")
    assert flow["changes"] == {
        "leaf_overrides_json": {"note": "keep"},
        "raw_json": {"contract_attribution_origin": "automatic"},
    }
    assert flow["protected_flow_values"]["split_amount"] == 12.34
    assert flow["protected_flow_values"]["recognized_project_name"] == "manual project"
    assert flow["protected_flow_values"]["recognized_cost_code"] == "manual code"
    assert before == inventory() and plan["default_protection_changed"] is False


@pytest.mark.parametrize("mutation", ["protected_amount", "raw_data", "omitted_patch"])
def test_rehashed_client_plan_cannot_change_canonical_reset_scope(mutation):
    from business_api.source_contract_import import digest

    before = inventory()
    plan = build_reset_plan(before, run_id="once", cutoff="2026-11-12T00:00:00Z")
    flow = next(p for p in plan["patches"] if p["table"] == "split_rows")
    if mutation == "protected_amount":
        flow["protected_flow_values"]["split_amount"] = 0
    elif mutation == "raw_data":
        flow["changes"]["raw_json"] = {"unapproved": "replacement"}
    else:
        plan["patches"].pop()
    plan["plan_hash"] = digest({k: v for k, v in plan.items() if k != "plan_hash"})
    with pytest.raises(ValueError, match="canonical"):
        validate_reset_plan(plan, before, run_id="once")


@pytest.mark.parametrize("change", ["new", "revision", "amount", "project", "code", "run"])
def test_new_edit_or_future_run_cannot_reuse_historical_reset(change):
    before = inventory()
    plan = build_reset_plan(before, run_id="once", cutoff="2026-11-12T00:00:00Z")
    current = deepcopy(before)
    if change == "new":
        current["cloud_contract_row_overrides"].append({"row_id": "new", "revision": 1})
    elif change != "run":
        current["split_rows"][0][
            {
                "revision": "revision",
                "amount": "split_amount",
                "project": "recognized_project_name",
                "code": "recognized_cost_code",
            }[change]
        ] = "changed"
    with pytest.raises(ValueError):
        validate_reset_plan(plan, current, run_id="future" if change == "run" else "once")


def test_explicit_parser_and_original_begin_transaction_bind_reset():
    import asyncio
    from types import SimpleNamespace

    from business_api.source_contract_import import parse_capture_manifest
    from business_api.source_contract_rebuild import begin_replacement, ledger_snapshot_hash
    from tests.test_source_contract_import import manifest
    from tests.test_source_contract_rebuild import SnapshotCursor

    before = inventory()
    plan = build_reset_plan(before, run_id="once", cutoff="2026-11-12T00:00:00Z")
    payload = manifest()
    payload.update(
        mode="replace_all_recoverable",
        operation_scope="organization",
        expected_ledger_hash=ledger_snapshot_hash(before),
        historical_contract_reset=plan,
    )
    _, metadata = parse_capture_manifest(payload)

    class Cursor(SnapshotCursor):
        async def execute(self, query, params=None):
            if query.startswith("lock table"):
                self.locked = True
                return
            await super().execute(query, params)

    cur = Cursor(before)
    state = asyncio.run(
        begin_replacement(
            cur,
            SimpleNamespace(source_metadata=metadata),
            user=SimpleNamespace(org_id="local", user_id="admin"),
        )
    )
    assert cur.locked and cur.inserted and state[2] == plan
    assert metadata["historical_reset_rebuild_id"] == state[0]


def test_worker_binding_does_not_reset_newer_manual_edit():
    import asyncio

    from business_api.contract_reset_plan import SCOPE, bind_reset_sources
    from business_api.source_contract_import import digest

    row = {"row_id": "r", "record_key": "source", "revision": 3, "split_amount": 12}
    expected = {"row_id": "r", "revision": 3, "row_hash": digest(row)}

    class Cursor:
        async def execute(self, *args):
            pass

        async def fetchone(self):
            return {
                "status": "applied",
                "result": {
                    "historical_contract_reset": {
                        "scope": SCOPE,
                        "plan_hash": "bound",
                        "post_reset_flow_rows": [expected],
                    }
                },
            }

        async def fetchall(self):
            return [{"row_data": row}]

    job = {"request_scope": {"source_contract_rebuild": True, "historical_reset_rebuild_id": "r"}}
    sources = [{"record_key": "source"}]
    asyncio.run(bind_reset_sources(Cursor(), job, sources))
    assert sources[0]["_historical_contract_reset_rows"] == ["r"]
    row["revision"] = 4
    asyncio.run(bind_reset_sources(Cursor(), job, sources))
    assert sources[0]["_historical_contract_reset_rows"] == []


@pytest.mark.parametrize("once", [False, True])
def test_one_run_contract_overlay_preserves_three_fields_and_future_default(once):
    from dataclasses import replace

    from business_api.flow_leaf_projection import _automatic_projection_rows, _merge_manual_leaf
    from tests.test_leaf_flow_projection_jobs import _oracle_rows, _source_row

    automatic = next(
        r
        for r in _automatic_projection_rows(
            _source_row(), _oracle_rows(_source_row()), output_revision=1, project_identities={}
        )
        if r.is_leaf
    )
    automatic = replace(
        automatic,
        contract_allocation={
            "contract_id": "new",
            "amount_minor": int(automatic.split_amount * 100),
        },
    )
    manual = replace(
        automatic,
        is_user_modified=True,
        recognized_project_state="user",
        recognized_cost_code_state="user",
        contract_allocation={"contract_id": "old"},
        historical_contract_reset=once,
    )
    out = _merge_manual_leaf(automatic, manual)
    assert (out.split_amount, out.recognized_project_name, out.recognized_cost_code) == (
        manual.split_amount,
        manual.recognized_project_name,
        manual.recognized_cost_code,
    )
    assert out.contract_allocation["contract_id"] == ("new" if once else "old")
    conflict = replace(manual, split_amount=manual.split_amount + 1, protected_fields=('split_amount',))
    out = _merge_manual_leaf(automatic, conflict)
    assert out.split_amount == conflict.split_amount
    if once:
        assert (
            not out.contract_allocation
            and "historical_contract_reset_protected_flow_conflict" in out.warning_flags
        )


def test_ordinary_future_job_never_inherits_reset_from_capture_or_old_source_object():
    import asyncio

    from business_api.contract_reset_plan import bind_reset_sources

    class NoQueries:
        async def execute(self, *a):
            raise AssertionError("ordinary job queried reset journal")

    sources = [
        {
            "record_key": "r",
            "_historical_contract_reset_rows": ["r"],
            "raw_json": {"historical_contract_reset": {"run_id": "old"}},
        }
    ]
    asyncio.run(bind_reset_sources(NoQueries(), {"request_scope": {}}, sources))
    assert "_historical_contract_reset_rows" not in sources[0]


def test_repeated_reset_plan_with_new_manual_input_rejects_before_journal_write():
    import asyncio
    from types import SimpleNamespace

    from business_api.source_contract_rebuild import begin_replacement, ledger_snapshot_hash
    from tests.test_source_contract_rebuild import SnapshotCursor

    before = inventory()
    plan = build_reset_plan(before, run_id="once", cutoff="2026-11-12T00:00:00Z")
    metadata = {
        "mode": "replace_all_recoverable",
        "source_hash": "a" * 64,
        "expected_ledger_hash": ledger_snapshot_hash(before),
        "historical_contract_reset": plan,
    }
    current = deepcopy(before)
    current["cloud_contract_row_overrides"][0]["revision"] += 1

    class Cursor(SnapshotCursor):
        async def execute(self, query, params=None):
            if query.startswith("lock table"):
                return
            await super().execute(query, params)

    cur = Cursor(current)
    with pytest.raises(ValueError, match="new or changed input protected"):
        asyncio.run(
            begin_replacement(
                cur,
                SimpleNamespace(source_metadata=metadata),
                user=SimpleNamespace(org_id="local", user_id="admin"),
            )
        )
    assert not cur.inserted


def test_real_http_import_preview_separates_ordinary_replacement_from_historical_reset(monkeypatch):
    import asyncio
    import json

    from business_api import secure_file_imports
    from business_api.source_contract_rebuild import ledger_snapshot_hash
    from tests.test_secure_file_import_app_entry import _app, _headers, _request
    from tests.test_source_contract_import import manifest

    before = inventory()
    plan = build_reset_plan(before, run_id="http-once", cutoff="2026-11-12T00:00:00Z")
    payload = manifest()
    payload.update(
        mode="replace_all_recoverable",
        operation_scope="organization",
        expected_ledger_hash=ledger_snapshot_hash(before),
        historical_contract_reset=plan,
    )
    original = secure_file_imports.parse_import_path
    seen = []

    def parse(**kwargs):
        parsed = original(**kwargs)
        seen.append(parsed.source_metadata.get("historical_contract_reset"))
        return parsed

    monkeypatch.setattr(secure_file_imports, "parse_import_path", parse)
    headers = _headers(
        **{"X-CostFlow-Import-Type": "contract_ledger", "X-CostFlow-Filename": "capture.json"}
    )
    status, response, reads = asyncio.run(
        _request(_app(), headers=headers, body=json.dumps(payload).encode())
    )
    assert reads == 1 and seen == [plan]
    assert status == 400 and response["code"] == "invalid_import_file"
    assert response["message"] == "source_contract_replacement_ack_does_not_authorize_historical_reset"
    assert "preview_token" not in response

    del payload["historical_contract_reset"]
    status, response, reads = asyncio.run(
        _request(_app(), headers=headers, body=json.dumps(payload).encode())
    )
    assert status == 200 and response["status"] == "awaiting_confirmation" and reads == 1
    assert seen == [plan, None]


def test_reset_sql_compare_and_swap_preserves_three_values_and_retains_old_ids(monkeypatch):
    import asyncio

    from business_api.contract_reset_plan import apply_reset_patches

    before = inventory()
    plan = build_reset_plan(before, run_id="once", cutoff="2026-11-12T00:00:00Z")
    current = deepcopy(before)

    class Cursor:
        async def execute(self, query, params):
            if query.startswith("update cloud_contract_row_overrides"):
                row = next(
                    r for r in current["cloud_contract_row_overrides"] if r["row_id"] == params[1]
                )
                assert row["revision"] == params[2]
                row["is_deleted"] = 1
                row["revision"] += 1
                self.row = row
            elif query.startswith("update split_rows"):
                row = current["split_rows"][0]
                assert params[-1] == row["revision"]
                row["leaf_overrides_json"] = params[0]
                row["raw_json"] = params[1]
                row["revision"] += 1
                self.row = row
            else:
                raise AssertionError(query)

        async def fetchone(self):
            return {"row_data": deepcopy(self.row)}

    revisions = []

    async def publish(cur, table, rows):
        revisions.append(table)

    monkeypatch.setattr(
        "business_api.source_contract_rebuild.publish_recovery_input_revisions", publish
    )
    result = asyncio.run(apply_reset_patches(Cursor(), plan, before, org_id="local"))
    assert result["counts"] == {"choices": 2, "flow_contract_keys": 1}
    assert current["cloud_contract_row_overrides"][0]["contract_ids_json"] == '["old"]'
    assert current["split_rows"][0]["split_amount"] == 12.34
    assert current["split_rows"][0]["recognized_project_name"] == "manual project"
    assert current["split_rows"][0]["recognized_cost_code"] == "manual code"
    assert len(revisions) == 3 and before == inventory()


def test_only_original_rebuild_record_queue_carries_reset_id(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from business_api.source_contract_rebuild import queue_source_contract_projection_jobs

    class Impact:
        def model_copy(self, update):
            return SimpleNamespace(**update)

    class Cursor:
        async def execute(self, query, params=None):
            self.query = query

        async def fetchall(self):
            return (
                [{"source_key": "speed_lark", "record_key": "r"}]
                if "source_transactions" in self.query
                else [{"project_id": "P"}]
            )

    scopes = []

    async def queue(cur, impact, **kwargs):
        scopes.append(kwargs["request_scope"])
        return []

    monkeypatch.setattr("business_api.file_imports._queue_jobs", queue)
    asyncio.run(
        queue_source_contract_projection_jobs(
            Cursor(),
            Impact(),
            audit_id="a",
            operation_id="o",
            diagnostics_id="d",
            source_detail="capture",
            rows_imported=1,
            rows_skipped=0,
            historical_reset_rebuild_id="f" * 64,
        )
    )
    assert scopes[0]["historical_reset_rebuild_id"] == "f" * 64
    assert "historical_reset_rebuild_id" not in scopes[1]


@pytest.mark.parametrize("new_choice", [None, "chosen", "clear"])
def test_reset_publication_then_ordinary_job_keeps_automatic_origin_but_new_choice_wins(new_choice):
    from dataclasses import replace

    from business_api.flow_leaf_projection import (
        _automatic_projection_rows,
        _manual_projection_rows,
        _merge_manual_leaf,
    )
    from tests.test_leaf_flow_projection_jobs import _oracle_rows, _source_row

    source = _source_row()
    automatic = next(
        r
        for r in _automatic_projection_rows(
            source, _oracle_rows(source), output_revision=1, project_identities={}
        )
        if r.is_leaf
    )
    automatic = replace(
        automatic,
        contract_allocation={
            "contract_id": "new",
            "amount_minor": int(automatic.split_amount * 100),
        },
    )
    row = {
        "row_id": automatic.row_id,
        "split_amount": automatic.split_amount,
        "recognized_project_id": automatic.recognized_project_id,
        "recognized_project_name": automatic.recognized_project_name,
        "recognized_project_state": "user",
        "recognized_cost_code": automatic.recognized_cost_code,
        "recognized_cost_code_state": "user",
        "is_user_modified": 1,
        "leaf_overrides_json": "{}",
        "raw_json": '{"contract_attribution_origin":"automatic"}',
    }
    if new_choice:
        row["has_manual_contract_override"] = True
        row["raw_json"] = {
            "contract_attribution_origin": "automatic",
            "contract_allocation": {"contract_id": "later"} if new_choice == "chosen" else {},
        }
    ordinary = _manual_projection_rows(
        source, record_id=automatic.record_id, manual_rows=[row], output_revision=2
    )[0]
    assert not ordinary.historical_contract_reset
    assert ordinary.automatic_contract_attribution is (new_choice is None)
    published = _merge_manual_leaf(automatic, ordinary)
    # Publication itself never writes the one-run permission into persisted input.
    next_manual = _manual_projection_rows(
        source, record_id=automatic.record_id, manual_rows=[row], output_revision=3
    )[0]
    again = _merge_manual_leaf(replace(automatic, output_revision=3), next_manual)
    expected = "new" if new_choice is None else "later" if new_choice == "chosen" else None
    assert published.contract_allocation.get("contract_id") == expected
    assert again.contract_allocation.get("contract_id") == expected
    assert (again.split_amount, again.recognized_project_name, again.recognized_cost_code) == (
        row["split_amount"],
        row["recognized_project_name"],
        row["recognized_cost_code"],
    )


@pytest.mark.parametrize(
    "changed", ["split_amount", "recognized_project_name", "recognized_cost_code", "missing"]
)
def test_recovery_cannot_omit_reset_row_after_contract_keys_removed(monkeypatch, changed):
    import asyncio

    from business_api.models import UserContext
    from business_api.source_contract_import import digest
    from business_api.source_contract_rebuild import restore_replacement

    before = inventory()
    before["cloud_contract_row_overrides"] = []
    after = deepcopy(before)
    after["split_rows"][0]["leaf_overrides_json"] = "{}"
    after["split_rows"][0]["revision"] += 1
    current = deepcopy(after)
    if changed == "missing":
        current["split_rows"] = []
    else:
        current["split_rows"][0][changed] = "new manual value"
    saved = {
        "status": "applied",
        "before_snapshot": before,
        "after_snapshot": after,
        "before_hash": digest(before),
        "after_hash": digest(after),
    }

    class Cursor:
        async def execute(self, query, params=None):
            assert not str(query).lower().startswith("update"), (
                "recovery must reject before mutation"
            )
            self.query = query
            self.params = params

        async def fetchone(self):
            return saved

        async def fetchall(self):
            table = self.query.split(" from ")[1].split()[0]
            if table == "split_rows":
                assert "t.row_id=any" in self.query and self.params[1] == ["chosen"]
            return [{"row_data": r} for r in current[table]]

    async def lock(*args, **kwargs):
        pass

    monkeypatch.setattr("business_api.dependency_scopes.lock_global_scope", lock)
    with pytest.raises(ValueError, match="inputs_changed_no_overwrite"):
        asyncio.run(
            restore_replacement(Cursor(), "r", user=UserContext(user_id="operator", role="admin"))
        )


@pytest.mark.parametrize("choice", [None, "selected", "clear"])
def test_projection_mapping_conflict_reaches_real_rollup_matcher_without_blocking_manual_or_other_row(
    choice,
):
    import asyncio
    import json
    from dataclasses import replace

    from business_api.authority_jobs import _rebuild_contract_attributions
    from business_api.flow_leaf_projection import (
        _automatic_projection_rows,
        _merge_manual_projection_rows,
    )
    from tests.test_contract_financial_rollup import CODE, _source_contract
    from tests.test_leaf_flow_projection_jobs import _oracle_rows, _source_row

    automatic = next(
        r
        for r in _automatic_projection_rows(
            _source_row(), _oracle_rows(_source_row()), output_revision=1, project_identities={}
        )
        if r.is_leaf
    )
    automatic = replace(
        automatic,
        row_id="original-item",
        recognized_project_id="project-1",
        recognized_project_name="Project",
        recognized_cost_code=CODE,
        split_amount=10,
        contract_allocation={"source_item_id": "original-item"},
    )
    manual = replace(
        automatic,
        row_id="retained-manual",
        is_user_modified=True,
        recognized_project_state="user",
        recognized_cost_code_state="user",
        contract_allocation={},
        historical_contract_reset=True,
    )
    projected = _merge_manual_projection_rows([automatic], [manual], source_bound=True)[0]
    assert "manual_source_item_mapping_required" in projected.warning_flags
    assert not projected.contract_allocation and projected.split_amount == 10
    contract = _source_contract("safe-current", 100)
    cid = contract["contract_id"]
    contract = {**contract, "id": cid, "line_project_id": "project-1"}
    leaf = {
        "row_id": manual.row_id,
        "recognized_project_id": "project-1",
        "project_name": "Project",
        "cost_code": CODE,
        "split_amount": 10,
        "contract_allocation": {},
        "vendor_id": "supplier-1",
        "vendor_name": "Supplier",
        "warning_flags": list(projected.warning_flags),
        "code_is_manual": projected.recognized_cost_code_state == "user",
    }
    # This matcher fixture reads an already published automatic allocation.
    # Creating a new allocation remains guarded by the real worker/job scope.
    control = {**leaf, "row_id": "unaffected", "warning_flags": [], "code_is_manual": False,
               "contract_allocation": {"contract_id": cid, "code": CODE,
                   "project_id": "project-1", "amount_minor": 1000,
                   "source_item_id": "unaffected", "contract_line_ids": [contract["line_id"]]}}

    class Cursor:
        def __init__(self):
            self.writes = []

        async def execute(self, query, params=None):
            self.query = query
            if query.lstrip().startswith("select") and "from business_flow_projection_leaf_rows leaf" in query:
                assert "leaf.warning_flags" in query
            if query.lstrip().startswith("delete from business_contract_attribution_rows"):
                from business_api.project_grouping import project_group_sql

                assert project_group_sql() + "=any" in query
                assert params == ("local", ["project-1"], "local", ["project-1"])

        async def fetchall(self):
            if "from business_flow_projection_leaf_rows leaf" in self.query:
                return [leaf, control]
            if "from cloud_contract_ledger c" in self.query:
                return [contract]
            if "from cloud_contract_row_overrides" in self.query:
                return (
                    []
                    if choice is None
                    else [
                        {
                            "row_id": manual.row_id,
                            "contract_ids_json": json.dumps([cid] if choice == "selected" else []),
                            "raw_json": {},
                        }
                    ]
                )
            if "select code from cloud_cost_code_dict" in self.query:
                return [{"code": CODE}]
            if self.query.lstrip().startswith("select source_key,record_key,request_no,status,amount,payee,sw_project_addr,desc_details"):
                assert "from source_transactions" in self.query
                return []
            if self.query.lstrip().startswith(("select caption as original_name", "select s.source_key,s.record_key,item->>'project' caption")):
                return []
            if "from cloud_project_master" in self.query:
                return [
                    {
                        "project_id": "project-1",
                        "project_number": "P1",
                        "project_name": "Project",
                        "raw_json": {},
                    }
                ]
            raise AssertionError(self.query)

        async def executemany(self, query, params):
            self.writes.extend(params)

    cur = Cursor()
    asyncio.run(
        _rebuild_contract_attributions(
            cur,
            project_ids=("project-1",),
            output_revision=2,
            project_name_by_id={"project-1": "Project"},
        )
    )
    writes = {r[1]: r for r in cur.writes}
    assert "unaffected" in writes
    assert json.loads(writes["unaffected"][3]) == [cid]
    assert manual.row_id in writes
    assert json.loads(writes[manual.row_id][3]) == ([] if choice == "clear" else [cid])
    for row_id in ("unaffected", manual.row_id):
        allocations = json.loads(writes[row_id][4])
        assert sum(item["amount_minor"] for item in allocations) == 1000
        assert all(item["project_id"] == "project-1" and item["code"] == CODE for item in allocations)
    assert leaf["contract_allocation"] == {} and leaf["split_amount"] == 10
    assert leaf["warning_flags"] == list(projected.warning_flags)
