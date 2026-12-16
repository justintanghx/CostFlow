"""Contract-aware source facts survive real PostgreSQL and typed row edits."""

import json
from copy import deepcopy
from decimal import Decimal

import pytest

from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_rollup_jobs import (
    _load_p1_project_financial_facts,
    compute_project_financial_facts,
    load_project_financial_inputs,
)
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_master_edit_history_postgres import _commit
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


def test_single_project_financial_read_with_forty_thousand_foreign_rows(postgres_dsn, record_testsuite_property):
    """A project calculation must not turn its source lookup into an org scan."""
    import time

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    baseline = await load_project_financial_inputs(cur, ("project-1",))
                    await cur.execute("""insert into cloud_project_master(org_id,project_id,project_name)
                        select 'local','scale-'||i,'Scale '||i from generate_series(1,437) i""")
                    await cur.execute("""insert into source_transactions(source_key,record_key,flow_type,amount)
                        select 'ramp','scale-record-'||i,'Ramp','1' from generate_series(1,40000) i""")
                    await cur.execute("""insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,
                        record_id,row_id,level,sort_order,is_leaf,recognized_project_id,recognized_project_state,
                        recognized_cost_code,split_amount,output_revision)
                        select 'local','ramp','scale-record-'||i,100000+i,'scale-leaf-'||i,0,i,true,
                        case when i%438=0 then 'project-1' else 'scale-'||(i%438) end,
                        'confirmed','01-01-0010',1,1 from generate_series(1,40000) i""")
                    await cur.execute("set local statement_timeout='8s'")
                    plans = []
                    class MeasuredCursor:
                        def __getattr__(self, key):
                            return getattr(cur, key)
                        async def execute(self, sql, params=None):
                            if "sum(fact.split_amount) as paid_amount" in sql:
                                await cur.execute("explain (analyze,buffers,format json) " + sql, params)
                                plans.append((await cur.fetchone())["QUERY PLAN"][0])
                            return await cur.execute(sql, params)
                    captured = await load_project_financial_inputs(MeasuredCursor(), ("project-1",))
                    assert sum(row["row_count"] for row in captured.flow_rows) == (
                        sum(row["row_count"] for row in baseline.flow_rows) + 40000 // 438)
                    assert sum(row["paid_amount"] for row in captured.flow_rows) == (
                        sum(row["paid_amount"] for row in baseline.flow_rows) + 40000 // 438)
                    assert {row["project_id"] for row in captured.flow_rows} == {"project-1"}
                    assert len(plans) == 1
                    nodes = [plans[0]["Plan"]]
                    for node in nodes:
                        nodes.extend(node.get("Plans", []))
                    source_scans = [node for node in nodes if node.get("Relation Name") == "source_transactions"]
                    scan_rows = sum((node["Actual Rows"] + node.get("Rows Removed by Filter", 0)) *
                                    node["Actual Loops"] for node in source_scans)
                    began = time.perf_counter_ns()
                    compute_project_financial_facts(captured)
                    record_testsuite_property("scaled_financial_inputs", json.dumps({
                        "added_source_rows": 40000, "project_count": 438,
                        "selected_added_leaves": 40000 // 438,
                        "source_scan_rows": scan_rows,
                        "planning_ms": plans[0]["Planning Time"],
                        "execution_ms": plans[0]["Execution Time"],
                        "compute_ms": (time.perf_counter_ns() - began) / 1_000_000,
                    }))
                    assert source_scans and scan_rows <= 200
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("failure_stage", [None, "manual", "leaf", "stale_vendor"])
def test_staged_leaf_write_and_typed_override_share_transaction(postgres_dsn, failure_stage):
    from business_api.dependency_scopes import DependencyScope, acquire_scope
    from business_api.financial_edit import read_financial_edit_leaf, write_projected_leaf_edit
    from business_api.models import MutationDryRunRequest
    from business_api.postgres_mutations import apply_split_row_mutation

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                peers = await (await conn.execute("select row_id,split_amount,xmin::text as physical_version "
                    "from business_flow_projection_leaf_rows where row_id<>'published-1-0' order by row_id")).fetchall()
                vendors = await (await conn.execute("select *,xmin::text as physical_version "
                    "from business_vendor_resolution_rows order by source_key,record_key")).fetchall()
            try:
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        guard = await acquire_scope(cur, DependencyScope(project_ids=("project-1",),
                            source_records=(("ramp", "published-1"),)))
                        before = await read_financial_edit_leaf(cur, org_id="local", row_id="published-1-0")
                        if failure_stage == "stale_vendor":
                            await cur.execute("update business_vendor_resolution_rows set flow_output_revision=0 "
                                              "where source_key='ramp' and record_key='published-1'")
                        body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="published-1-0",
                            client_mutation_id="staged-edit", expected_revision=before["output_revision"],
                            payload={"project_id": "project-1", "field_key": "split_amount", "new_value": "35.75"})
                        await apply_split_row_mutation(cur, body, UserContext(user_id="test", role="super_admin"))
                        if failure_stage == "manual":
                            raise RuntimeError("injected edit failure")
                        manual = await (await cur.execute("select revision from split_rows where row_id='published-1-0'")).fetchone()
                        with pytest.raises(ValueError, match="manual revision or identity"):
                            await write_projected_leaf_edit(cur, before=before, field="split_amount",
                                expected_manual_revision=manual["revision"] + 1, output_revision=2, guard=guard)
                        after = await write_projected_leaf_edit(cur, before=before, field="split_amount",
                            expected_manual_revision=manual["revision"], output_revision=2, guard=guard)
                        assert after["split_amount"] == Decimal("35.75") and after["output_revision"] == 2
                        if failure_stage == "leaf":
                            raise RuntimeError("injected edit failure")
            except RuntimeError as exc:
                assert str(exc) == "injected edit failure" and failure_stage is not None
            except ValueError as exc:
                assert failure_stage == "stale_vendor" and str(exc) == "scalar edit requires a current unchanged record supplier match"
            async with repository._pool.connection() as conn:
                leaf = await (await conn.execute("select split_amount,output_revision from business_flow_projection_leaf_rows "
                    "where row_id='published-1-0'")).fetchone()
                assert leaf["split_amount"] == (25 if failure_stage else Decimal("35.75"))
                assert leaf["output_revision"] == (1 if failure_stage else 2)
                manual = await (await conn.execute("select split_amount from split_rows where row_id='published-1-0'")).fetchone()
                assert (manual is None) if failure_stage else manual["split_amount"] == 35.75
                assert await (await conn.execute("select row_id,split_amount,xmin::text as physical_version "
                    "from business_flow_projection_leaf_rows where row_id<>'published-1-0' order by row_id")).fetchall() == peers
                assert (await (await conn.execute("select amount from source_transactions where record_key='published-1'")).fetchone())["amount"] == "50"
                current_vendors = await (await conn.execute("select *,xmin::text as physical_version "
                    "from business_vendor_resolution_rows order by source_key,record_key")).fetchall()
                for old, current in zip(vendors, current_vendors, strict=True):
                    if failure_stage or old["record_key"] != "published-1":
                        assert old == current
                    else:
                        assert current["flow_output_revision"] == 2
                        assert {key: value for key, value in current.items() if key not in {
                            "flow_output_revision", "updated_at", "physical_version"}} == {
                            key: value for key, value in old.items() if key not in {
                                "flow_output_revision", "updated_at", "physical_version"}}
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("manual_lock", [False, True])
def test_edit_input_capture_requires_guard_and_current_server_leaf(postgres_dsn, manual_lock):
    from business_api.dependency_scopes import DependencyScope, acquire_scope
    from business_api.financial_edit import (
        compute_financial_patch,
        derive_edit_impact,
        financial_patch_values,
        load_financial_inputs,
        read_financial_edit_leaf,
    )
    from business_api.project_rollup_jobs import prepare_project_rollup_inputs

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    guard = await acquire_scope(cur, DependencyScope(project_ids=("project-1",),
                        source_records=(("ramp", "published-1"),)))
                    before = await read_financial_edit_leaf(cur, org_id="local", row_id="published-1-0")
                    assert before["split_amount"] == 25 and before["manual_revision"] == 0
                    if manual_lock:
                        await cur.execute("""insert into cloud_cost_code_overrides(org_id,project_id,cost_code,
                            field_key,override_value) values
                            ('local','project-1','01-00-0000','incurred_manual','275'),
                            ('local','project-1','01-00-0000','unincurred','33')""")
                    prior = await prepare_project_rollup_inputs(cur,
                        {"job_id": "edit-reference-before", "project_ids": ["project-1"]})
                    impact = derive_edit_impact(before, {**before, "split_amount": 31}, "split_amount")
                    with pytest.raises(ValueError, match="complete dependency guard"):
                        await load_financial_inputs(cur, impact, guard=None)
                    captured = await load_financial_inputs(cur, impact, guard=guard)
                    patch = compute_financial_patch(captured, impact)
                    assert captured.project_ids == ("project-1",)
                    await cur.execute("update business_flow_projection_leaf_rows set split_amount=31 "
                                      "where row_id='published-1-0'")
                    assert patch.result == await _load_p1_project_financial_facts(cur, ("project-1",))
                    full = await prepare_project_rollup_inputs(cur,
                        {"job_id": "edit-reference-after", "project_ids": ["project-1"]})
                    original = deepcopy(prior.values_by_project)
                    values = financial_patch_values(prior.values_by_project, patch, source_tokens_by_project={
                        project: value["summary_source_project_tokens"] for project, value in full.values_by_project.items()})
                    assert values == full.values_by_project
                    assert prior.values_by_project == original
                    if manual_lock:
                        assert values["project-1"]["summary_incurred_cost"] == 275
                        assert values["project-1"]["summary_pending_cost"] == 33
                    with pytest.raises(ValueError, match="complete project baseline"):
                        financial_patch_values({}, patch, source_tokens_by_project={"project-1": []})
                    with pytest.raises(ValueError, match="changed before input capture"):
                        await load_financial_inputs(cur, impact, guard=guard)
                    with pytest.raises(ValueError, match="financial edit leaf authority is unavailable or ambiguous"):
                        await read_financial_edit_leaf(cur, org_id="local", row_id="missing")
                    await cur.execute("""insert into business_contract_attribution_rows(org_id,row_id,
                        project_id,contract_ids_json,output_revision) values
                        ('local','published-1-0','project-1','["automatic-contract"]',1)""")
                    automatic = await read_financial_edit_leaf(cur, org_id="local", row_id="published-1-0")
                    assert json.loads(automatic["contract_ids_json"]) == ["automatic-contract"]
                    await cur.execute("""insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json)
                        values('local','published-1-0','[]')""")
                    overridden = await read_financial_edit_leaf(cur, org_id="local", row_id="published-1-0")
                    assert json.loads(overridden["contract_ids_json"]) == []
        finally:
            await repository._pool.close()
    _run_async(scenario())


def test_financial_input_organization_is_bound_with_same_project_id(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("""insert into source_transactions(org_id,source_key,record_key,
                        request_no,amount,flow_type,status) values
                        ('foreign','ramp','foreign-record','foreign-flow','250','Ramp','Approved')""")
                    await cur.execute("""insert into business_flow_projection_leaf_rows(org_id,source_key,
                        record_key,record_id,row_id,level,sort_order,is_leaf,recognized_project_id,
                        recognized_project_state,recognized_cost_code,split_amount,output_revision)
                        values('foreign','ramp','foreign-record',9901,'foreign-leaf',0,0,true,
                        'project-1','confirmed','01-01-0010',250,1)""")
                    await cur.execute("""insert into cloud_off_process_cost(id,org_id,project_id,
                        cost_code,amount,include_in_dynamic) values
                        ('foreign-cost','foreign','project-1','01-01-0010','30','yes')""")
                    captured = await load_project_financial_inputs(cur, ("project-1",), org_id="local")
                    assert captured.org_id == "local"
                    result = compute_project_financial_facts(captured)[0]["project-1"]
                    assert result.incurred == 120 and result.paid == 85
                    # Financial RLS remains bound to this deployment's local
                    # organization; do not calculate a partially visible peer.
                    for projects in (("project-1",), ()):
                        with pytest.raises(ValueError, match="not supported by this deployment"):
                            await load_project_financial_inputs(cur, projects, org_id="foreign")
        finally:
            await repository._pool.close()
    _run_async(scenario())


def test_project_input_reads_keep_shared_flow_and_payments_scoped(postgres_dsn):
    from business_api.financial_edit import compute_financial_patch, derive_edit_impact

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                      "values('local','peer','Peer')")
                    await cur.execute("""insert into business_flow_projection_leaf_rows(
                        org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
                        recognized_project_id,recognized_project_state,recognized_cost_code,split_amount,output_revision)
                        select org_id,source_key,record_key,record_id,'peer-row',0,0,true,
                            'peer',recognized_project_state,recognized_cost_code,6000,output_revision
                        from business_flow_projection_leaf_rows where row_id='published-1-0'""")
                    await cur.execute("""insert into cloud_off_process_cost(id,org_id,project_id,cost_code,
                        amount,include_in_dynamic) values('peer-cost','local','peer','01-01-0010','700','yes')
                        returning off_process_cost_id""")
                    parent_id = (await cur.fetchone())["off_process_cost_id"]
                    await cur.execute("""insert into cloud_off_process_payments(org_id,off_process_cost_id,
                        amount,idempotency_key,is_deleted) values
                        ('local',%s,80,'payment',0),('local',%s,-10,'refund',0),('local',%s,999,'deleted',1)""",
                        (parent_id, parent_id, parent_id))
                    combined = compute_project_financial_facts(
                        await load_project_financial_inputs(cur, ("project-1", "peer")))
                    for project, incurred, paid in (("project-1", 120, 85), ("peer", 6700, 6070)):
                        captured = await load_project_financial_inputs(cur, (project,))
                        assert {row["project_id"] for row in captured.flow_rows} == {project}
                        assert {row["project_id"] for row in captured.off_process_rows} == {project}
                        result = compute_project_financial_facts(captured)[0][project]
                        assert result == combined[0][project]
                        assert result.incurred == Decimal(incurred) and result.paid == Decimal(paid)
                    # Loading/calculating an A scope never redistributes the
                    # shared source amount or writes the peer's recognized leaf.
                    assert (await (await cur.execute("select amount from source_transactions "
                        "where source_key='ramp' and record_key='published-1'")).fetchone())["amount"] == '50'
                    assert (await (await cur.execute("select split_amount from business_flow_projection_leaf_rows "
                        "where row_id='peer-row'")).fetchone())["split_amount"] == 6000
                    # Prepare the approved unequal-total example: only the A
                    # leaf changes; neither source nor B is rebalanced.
                    await cur.execute("update source_transactions set amount='10000' "
                                      "where source_key='ramp' and record_key='published-1'")
                    await cur.execute("update business_flow_projection_leaf_rows set split_amount=4000 "
                                      "where row_id='published-1-0'")
                    captured = await load_project_financial_inputs(cur, ("project-1", "peer"))
                    leaf = {"org_id": "local", "source_key": "ramp", "record_key": "published-1",
                            "row_id": "published-1-0", "project_id": "project-1", "cost_code": "01-01-0010",
                            "contract_ids_json": "[]", "include_in_dynamic": "yes", "split_amount": 4000}
                    patch = compute_financial_patch(captured,
                        derive_edit_impact(leaf, {**leaf, "split_amount": 3500}, "split_amount"))
                    assert patch.changed_project_ids == ("project-1",)
                    await cur.execute("update business_flow_projection_leaf_rows set split_amount=3500 "
                                      "where row_id='published-1-0'")
                    fresh = await _load_p1_project_financial_facts(cur, ("project-1", "peer"))
                    assert patch.result == fresh
                    assert fresh[0]["peer"] == combined[0]["peer"]
                    assert (await (await cur.execute("select amount from source_transactions "
                        "where source_key='ramp' and record_key='published-1'")).fetchone())["amount"] == '10000'
                    assert (await (await cur.execute("select split_amount from business_flow_projection_leaf_rows "
                        "where row_id='peer-row'")).fetchone())["split_amount"] == 6000
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("save_mode", ["create", "edit"])
@pytest.mark.parametrize("amount", [8000, 12000])
def test_unknown_allocation_saves_and_contributes_without_header_fill(postgres_dsn, save_mode, amount):
    _run_async(_unknown_allocation(postgres_dsn, save_mode, amount))


async def _unknown_allocation(dsn, save_mode, amount):
    from tests.test_edit_history_postgres import _move

    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="contract-unknown-editor", role="super_admin", project_ids=["project-1"])
    try:
        await _seed(repository)
        await _commit(repository, user, "contract_ledger", "unknown-contract", payload={
            "project_id": "project-1", "contract_name": "Unknown scope",
            "contract_amount": 10000, "award_status": "已中标",
        })
        async with repository._pool.connection() as connection:
            async with connection.cursor() as cur:
                initial, _, _, _ = await _load_p1_project_financial_facts(cur, ("project-1",))
        unknown = "01-10-9999 Unmatched scope"
        await _commit(repository, user, "contract_ledger_line", "unknown-line", payload={
            "project_id": "project-1", "contract_id": "unknown-contract",
            "scope_cost_code": unknown if save_mode == "create" else "01-01-0010",
            "split_amount": amount,
        })
        if save_mode == "edit":
            await _commit(repository, user, "contract_ledger_line", "unknown-line", revision=1, payload={
                "project_id": "project-1", "field_key": "scope_cost_code", "new_value": unknown,
            })

        async def assert_saved():
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    await cur.execute("select scope_cost_code,split_amount from cloud_contract_ledger_lines "
                                      "where id='unknown-line' and is_deleted=0")
                    assert dict(await cur.fetchone()) == {"scope_cost_code": unknown, "split_amount": amount}
                    await cur.execute("select contract_amount from cloud_contract_ledger where id='unknown-contract'")
                    assert (await cur.fetchone())["contract_amount"] == 10000
                    facts, _, _, _ = await _load_p1_project_financial_facts(cur, ("project-1",))
            result = facts["project-1"]
            unclassified = next(row for row in result.cost_codes if row["cost_code"] == "(unrecognized)")
            assert unclassified["own_contract_amount"] == amount
            assert result.incurred == initial["project-1"].incurred + amount

        await assert_saved()
        history = await repository.edit_history(user=user)
        target = history["undo"][0]["action_id"]
        undone = await _move(repository, user, direction="undo", target=target, revision=history["revision"])
        await _move(repository, user, direction="redo", target=target, revision=undone["history"]["revision"])
        await assert_saved()
    finally:
        await repository._pool.close()


def test_contract_max_reads_persisted_flow_and_off_process_relations(postgres_dsn):
    _run_async(_scenario(postgres_dsn))


async def _scenario(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="contract-accounting", role="super_admin", project_ids=["project-1"])
    try:
        await _seed(repository)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "insert into cloud_project_budget_versions(org_id,project_id,version_id,budget_amount,"
                    "snapshot_json,column_label_map_json,recognized_json) "
                    "values('local','project-1','contract-budget',2000,%s,%s,%s)",
                    (json.dumps({"values": [["01-01-0010", 2000]]}),
                     json.dumps({"0": "cost_code", "1": "budget"}),
                     json.dumps({"0": {"cost_code": "01-01-0010"}})))
                await cur.execute(
                    "insert into cloud_contract_ledger(id,org_id,project_id,contract_name,contract_amount,award_status) "
                    "values('scoped-contract','local','project-1','Signed scope',1000,'已中标')")
                await cur.execute(
                    "insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,scope_cost_code,split_amount) "
                    "values('scoped-line','local','scoped-contract','project-1','01-01-0000',1000)")
                for row_id in ("published-1-0", "published-1-1"):
                    await cur.execute(
                        "insert into business_contract_attribution_rows(org_id,row_id,project_id,contract_ids_json,output_revision) "
                        "values('local',%s,'project-1','[\"scoped-contract\"]',1)", (row_id,))

        fields = {"project_id": "project-1", "project_name": "Published project",
                  "cost_code": "01-01-0010", "amount": "900", "include_in_dynamic": "yes",
                  "payee": "Recipient A", "cost_desc": "Imported payment detail"}
        await _commit(repository, user, "off_process_cost", "linked-expense", payload=fields)
        await _commit(repository, user, "off_process_cost", "linked-expense", revision=1,
                      payload={"project_id": "project-1", "field_key": "contract_ids", "new_value": "scoped-contract"})
        await _commit(repository, user, "off_process_cost", "unassigned-expense", payload={**fields, "amount": "300"})

        async def assert_facts(incurred):
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    captured = await load_project_financial_inputs(cur, ("project-1",))
                    existing_path = await _load_p1_project_financial_facts(cur, ("project-1",))
            before = deepcopy(captured)
            # No transaction/cursor is available to this calculation. Real
            # budgets, contract relations and manual rows remain replayable.
            result = compute_project_financial_facts(captured)
            assert result == existing_path
            assert captured == before
            facts, _, _, allocations = result
            diagnostics = allocations["project-1"].diagnostics
            assert diagnostics["calculated_total"] == 2000
            assert diagnostics["rows"][0]["version_id"] == "contract-budget"
            assert diagnostics["rows"][0]["row_index"] == 0
            result = facts["project-1"]
            assert result.incurred == Decimal(incurred)
            assert result.pending == Decimal("2000") - Decimal(incurred)
            assert result.dynamic == Decimal("2000")
            assert result.paid == Decimal("85")
            assert sum(Decimal(str(row["own_incurred_amount"])) for row in result.cost_codes) == Decimal(incurred)

        # max(1000, linked flows 50 + linked cost 900) + unassigned flow 20
        # + user cost 300 + retained fixture cost 50 (its net payments are 15).
        await assert_facts("1370")
        await _commit(repository, user, "off_process_cost", "linked-expense", revision=2,
                      payload={**fields, "amount": "1100"})
        await assert_facts("1520")
        await _commit(repository, user, "off_process_cost", "linked-expense", operation="delete", revision=3,
                      payload={"project_id": "project-1"})
        await assert_facts("1370")
        # An explicit unassignment wins over the persisted automatic matcher.
        for row_id in ("published-1-0", "published-1-1"):
            await _commit(repository, user, "contract_row_override", row_id,
                          payload={"project_id": "project-1", "field_key": "contract_ids", "new_value": []})
        await assert_facts("1420")
        manual_payload = {
            "project_id": "project-1", "cost_code": "01-00-0000", "cost_code_level": 1,
            "field_key": "incurred_manual", "new_value": "-25",
        }
        manual_id = "project-1:01-00-0000:incurred_manual"
        await _commit(repository, user, "cost_code_override", manual_id, payload=manual_payload)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                facts, _, _, _ = await _load_p1_project_financial_facts(cur, ("project-1",))
        result = facts["project-1"]
        assert result.incurred == Decimal("-25")
        assert result.paid == Decimal("85")
        assert sum(Decimal(str(row["own_incurred_amount"])) for row in result.cost_codes) == Decimal("1420")
        assert sum(Decimal(str(row["footer_incurred_amount"])) for row in result.cost_codes) == Decimal("-25")
        await _commit(repository, user, "cost_code_override", manual_id, revision=1,
                      payload={**manual_payload, "restore_auto": True})
        await assert_facts("1420")
    finally:
        await repository._pool.close()


def test_original_name_group_reaches_financial_summary_without_changing_manual_rows(postgres_dsn):
    from business_api.canonical_cost_facts import canonical_flow_cost_facts_cte
    from business_api.dependency_scopes import _expand_scope
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.project_analysis_outputs import _build_with_transaction_reader
    from business_api.project_grouping import project_directory_sql
    from business_api.project_publication_inputs import _project_scope, _scope_inputs
    from business_api.project_rollup_jobs import prepare_project_rollup_inputs
    from business_api.vendor_supplier_jobs import _resolved_leaf_rows, _supplier_rollup_rows

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into source_transactions(source_key,record_key,request_no,amount,"
                                      "flow_type,status,sw_project_addr) values"
                                      "('speed_lark','request:202602130109','202602130109',2000,'Speed Lark','Approved','344 Morse | 346 Morse')")
                    await cur.execute("""insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,
                        project_name,recognized_project_id,recognized_project_state,split_amount,is_user_modified)
                        values('local','L3-9',481578611471259461,'request:202602130109',3,9,'345 Morse','','user',1755.29,1)""")
                    await cur.execute("""insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,
                        record_id,row_id,level,sort_order,is_leaf,project_name,recognized_project_id,
                        recognized_project_state,recognized_cost_code,split_amount,is_user_modified,output_revision)
                        values('local','speed_lark','request:202602130109',481578611471259461,'L3-9',3,9,true,'345 Morse','',
                          'user','01-01-0010',1755.29,true,1),
                          ('local','speed_lark','request:202602130109',481578611471259461,'raw-auto',3,10,true,'Unknown exact name','',
                          'unmatched','01-01-0010',20,false,1),
                          ('local','speed_lark','request:202602130109',481578611471259461,'ignored-name',3,11,true,'Ignored','',
                          'ignored','01-01-0010',10,false,1)""")
                    await cur.execute("update business_flow_projection_leaf_rows set recognized_project_name=project_name "
                                      "where row_id in ('L3-9','raw-auto')")
                    await cur.execute("update split_rows set recognized_project_name=project_name where row_id='L3-9'")
                    await cur.execute("""insert into business_vendor_resolution_rows(org_id,source_key,record_key,
                        record_id,raw_payee,recognized_vendor_id,recognized_vendor_name,recognized_vendor_state,
                        output_revision,flow_output_revision) values('local','speed_lark','request:202602130109',
                        481578611471259461,'Recipient A','A','Recipient A','confirmed',1,1)""")
                    from business_api.vendor_supplier_jobs import VENDOR_RECOGNITION_SCHEMA_VERSION
                    await cur.execute("update business_vendor_resolution_rows set recognition_schema_version=%s "
                                      "where record_key='request:202602130109'", (VENDOR_RECOGNITION_SCHEMA_VERSION,))
                    supplier_leaves = await _resolved_leaf_rows(cur, project_ids=('raw:345 Morse',))
                    assert len(supplier_leaves) == 1 and supplier_leaves[0]['row_id'] == 'L3-9'
                    await cur.execute("select * from cloud_vendor_master where org_id='local'")
                    supplier_rows = _supplier_rollup_rows(masters=await cur.fetchall(), leaf_rows=supplier_leaves)
                    assert [(row.project_id, row.vendor_id, row.split_amount) for row in supplier_rows
                            if row.project_id] == [('raw:345 Morse', 'A', Decimal('1755.29'))]
                    await cur.execute("select * from split_rows where row_id='L3-9'")
                    before = await cur.fetchone()
                    await cur.execute(f"with {canonical_flow_cost_facts_cte(project_scoped=True)} "
                                      "select * from canonical_flow_cost_facts order by row_id",
                                      ('local', ['raw:345 Morse'], 'local'))
                    facts = await cur.fetchall()
                    assert len(facts) == 1 and facts[0]['row_id'] == 'L3-9'
                    assert facts[0]['split_amount'] == Decimal('1755.29')
                    assert facts[0]['recognized_project_id'] == ''
                    assert facts[0]['recognized_project_state'] == 'user'
                    assert facts[0]['is_user_modified'] is True
                    await cur.execute(f"select project_id,project_name from {project_directory_sql()} project "
                                      "where org_id='local' and project_id like 'raw:%%' order by project_id")
                    assert [(row['project_id'], row['project_name']) for row in await cur.fetchall()] == [
                        ('raw:345 Morse', '345 Morse'), ('raw:Unknown exact name', 'Unknown exact name')]
                    scope = await _expand_scope(cur, org_id='local', projects=('raw:345 Morse',))
                    assert 'raw:345 Morse' in scope.project_ids
                    inputs = await _scope_inputs(cur, 'local', projects=('raw:345 Morse',))
                    assert ('speed_lark', 'request:202602130109') in _project_scope(inputs, 'local', 'raw:345 Morse').source_records
                    prepared = await prepare_project_rollup_inputs(cur, {'job_id': 'raw-summary',
                        'project_ids': ['raw:345 Morse']})
                    summary = prepared.values_by_project['raw:345 Morse']
                    assert summary['summary_project_name'] == '345 Morse'
                    assert summary['summary_paid_amount'] == 1755.29
                    assert summary['summary_incurred_cost'] == 1755.29
                    assert summary['summary_show_in_cost_summary'] is True
                    await cur.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name,"
                                      "contract_amount,vendor_id) values('raw-caption','local','raw:345 Morse','Raw scope',0,'A')")
                    await cur.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,"
                                      "scope_cost_code,split_amount) values('raw-caption-line','local','raw-caption',"
                                      "'raw:345 Morse','01-01-0010',0)")
                    ledger = await _build_with_transaction_reader(cur, lambda fetchall:
                        PostgresReadModelProvider('', org_id='local', query_runner=fetchall).contract_ledger(
                            project_ids=('raw:345 Morse',)))
                    assert ledger['contracts'][0]['project_name'] == '345 Morse'
                    assert ledger['lines'][0]['project_name'] == '345 Morse'
                    assert ledger['lines'][0]['project_id'] == 'raw:345 Morse'
                    await cur.execute("select * from split_rows where row_id='L3-9'")
                    assert await cur.fetchone() == before
                    await cur.execute("select count(*) as count from cloud_project_master where project_id like 'raw:%%'")
                    assert (await cur.fetchone())['count'] == 0
        finally:
            await repository._pool.close()
    _run_async(scenario())
