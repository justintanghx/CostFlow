"""Lark parent continuity, source versions and legacy aliases on real PostgreSQL."""
import asyncio
import json
import uuid
from time import monotonic

import pytest
from psycopg.types.json import Jsonb

from business_api.impact import ImpactGraph
from business_api.models import (
    SourceDeltaCommitRequest,
    SourceInventoryRequest,
    UserContext,
)
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import RevisionConflict
from business_api.source_identity import record_id_for_key
from costflow.integrations.lark_identity import coalesce_lark_parents
from costflow.services.source_delta import build_source_inventory
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_lark_parent_identity import source_row

postgres_dsn = _postgres_dsn


def test_row(number="202506300085", **kwargs):
    row = source_row(number, **kwargs)
    row.update(flow_type="Speed Lark", payee="Acme", desc_project="Project One", sw_project_addr="Project One")
    return row


test_row.__test__ = False


async def commit(repository, rows, revision, *, mode="incremental", source="speed_lark"):
    rows = coalesce_lark_parents([{**row, "source_key": source} for row in rows])
    inventory = SourceInventoryRequest.model_validate(build_source_inventory(rows,
        source_key=source, base_revision=revision, import_mode=mode))
    user = UserContext(user_id="lark-owner", role="super_admin")
    checked = await repository.compare_source_inventory(inventory, user=user)
    body = SourceDeltaCommitRequest(source_kind="source_rows", source_key=source, base_revision=revision,
        client_import_id=uuid.uuid4().hex, import_mode=mode, inventory=inventory,
        inventory_hash=checked.inventory_hash, removed_record_keys=checked.removed_record_keys,
        rows=[row for row in rows if row["record_key"] in checked.upload_record_keys])
    async def apply(request):
        return await repository.import_source(request, user=user,
            impact=ImpactGraph().resolve("import", "source_rows"), operation_id=request.client_import_id,
            diagnostics_id="lark-parent-test")
    receipt = await apply(body)
    assert (await apply(body)).model_dump() == receipt.model_dump()
    return receipt, body, checked


async def saved(repository):
    async with repository._pool.connection() as conn:
        return [dict(row) for row in await (await conn.execute(
            "select * from source_transactions where source_key='speed_lark' order by record_key")).fetchall()]


async def finish_jobs(repository):
    """Drive the ordinary worker until its dependency-ordered queue is empty."""
    deadline, completed = monotonic() + 10, 0
    while monotonic() < deadline:
        result = await repository.run_queued_compute_jobs(max_jobs=30)
        assert not result.failed, result.model_dump()
        completed += result.completed
        counts = await repository.queue_counts()
        if not (counts.queued or counts.running or counts.leased):
            return completed
        await asyncio.sleep(.02)
    pytest.fail("source publication did not reach its authoritative terminal")


async def seed_legacy(repository, rows):
    async with repository._pool.connection() as conn:
        for row in rows:
            raw = json.loads(row["raw_json"])
            raw.pop("__lark_source_times", None)
            await conn.execute("""insert into source_transactions(source_key,record_key,request_no,amount,
                flow_split_amount,status,desc_details,flow_type,payee,desc_project,sw_project_addr,
                source_record_id,raw_json) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                tuple(row.get(k, "") for k in ("source_key", "record_key", "request_no", "amount", "flow_split_amount",
                    "status", "desc_details", "flow_type", "payee", "desc_project", "sw_project_addr"))
                + (str(record_id_for_key(row["record_key"])), Jsonb(raw)))


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_parent_update_replay_old_version_and_independent_complete_clients(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            from business_api.models import MutationDryRunRequest
            from business_api.postgres_mutations import apply_project_master_mutation
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await apply_project_master_mutation(cur, MutationDryRunRequest(operation="upsert",
                        entity_type="project_master", entity_id="project-1", client_mutation_id=uuid.uuid4().hex,
                        payload={"field_key": "project_info_project_name", "new_value": "Project One"}),
                        UserContext(user_id="lark-owner", role="super_admin"))
                    from business_api.authority_jobs import recalculate_contract_rollups
                    await recalculate_contract_rollups(cur, {"job_id": uuid.uuid4().hex,
                        "project_ids": ["project-1"], "job_type": "recalculate_contract_rollups"})
            original = test_row(amount="100", status="Under Review")
            first, _, _ = await commit(repository, [original], 0)
            assert await finish_jobs(repository) == 5
            again, _, inventory = await commit(repository, [original], first.revision)
            assert not again.business_changed and not inventory.upload_record_keys
            latest = test_row(amount="125.37", status="Approved", completed="2025-12-24 00:52")
            changed, _, _ = await commit(repository, [latest], again.revision)
            assert changed.business_changed and not changed.source_conflicts
            rows = await saved(repository)
            assert len(rows) == 1 and rows[0]["amount"] == "125.37"
            before = rows
            stale, _, _ = await commit(repository, [original], changed.revision)
            assert not stale.business_changed and stale.source_conflicts
            assert stale.source_meta.status == "conflict"
            assert stale.source_meta.updated_at == changed.source_meta.updated_at
            assert await saved(repository) == before
            # Same facts at an older source timestamp must not rewind the
            # version watermark and permit a later stale-content update.
            older_same = test_row(amount="125.37", status="Approved", completed="2025-11-01 00:52")
            stale_same, _, _ = await commit(repository, [older_same], changed.revision)
            assert not stale_same.business_changed and stale_same.source_conflicts
            assert await saved(repository) == before
            with pytest.raises(RevisionConflict):
                await commit(repository, [latest], 0)
            assert await finish_jobs(repository) == 5
            from tests.test_source_refresh_postgres import _complete_source_flow
            user = UserContext(user_id="lark-owner", role="super_admin")
            one = await asyncio.to_thread(_complete_source_flow, postgres_dsn, user, "__org__")
            two = await asyncio.to_thread(_complete_source_flow, postgres_dsn, user.model_copy(update={"user_id": "independent-owner"}), "__org__")
            assert one["payload"]["rows"] == two["payload"]["rows"]
            assert len(one["payload"]["rows"]) == 1
            assert {key: one[key] for key in ("revision", "content_hash", "event_sequence")} == {
                key: two[key] for key in ("revision", "content_hash", "event_sequence")}
            assert one["payload"]["presentation"] == two["payload"]["presentation"]
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_unchanged_inventory_detects_legacy_duplicate_and_rejects_other_org(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            row = test_row()
            first, _, _ = await commit(repository, [row], 0)
            await seed_legacy(repository, [dict(row, record_key=row["record_key"] + ":dup:old")])
            result, body, checked = await commit(repository, [row], first.revision)
            assert checked.upload_record_keys == [row["record_key"]]
            assert len(result.source_identity_mappings) == 1
            assert len([r for r in await saved(repository) if not r["is_deleted"]]) == 1
            next_result, _, next_check = await commit(repository, [row], result.revision)
            assert not next_result.business_changed and not next_check.upload_record_keys
            from business_api.models import SourceImportRequest
            from business_api.repository import MutationRejected
            foreign = SourceImportRequest(source_kind="source_rows", source_key="speed_lark",
                base_revision=result.revision, rows=[test_row("foreign")], client_import_id=uuid.uuid4().hex)
            before = await saved(repository)
            with pytest.raises(MutationRejected, match="organization"):
                await repository.import_source(foreign, user=UserContext(user_id="foreign", org_id="other", role="super_admin"),
                    impact=ImpactGraph().resolve("import", "source_rows"), operation_id=foreign.client_import_id,
                    diagnostics_id="foreign-org")
            assert await saved(repository) == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_legacy_aliases_keep_identity_and_one_manual_parent(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            old = test_row()
            latest = test_row(amount="6750", status="Under Review", submitted="2025-06-30 23:13")
            alias = dict(latest, record_key=latest["record_key"] + ":dup:historical")
            peer = test_row("other-project", amount="70")
            await seed_legacy(repository, [old, alias, peer])
            async with repository._pool.connection() as conn:
                await conn.execute('''insert into cell_state(record_id,"column",value,source,updated_at,is_user_modified)
                    values(%s,'remark','keep this decision','user',1,1)''', (record_id_for_key(alias["record_key"]),))
            before_peer = [r for r in await saved(repository) if r["request_no"] == "other-project"]
            receipt, _, _ = await commit(repository, [old, latest], 0)
            assert not receipt.source_conflicts and len(receipt.source_identity_mappings) == 1
            mapping = receipt.source_identity_mappings[0]
            assert mapping["retained_key"] == alias["record_key"]
            rows = await saved(repository)
            assert [r for r in rows if r["request_no"] == "other-project"] == before_peer
            active = [r for r in rows if r["request_no"] == old["request_no"] and not r["is_deleted"]]
            assert len(active) == 1 and active[0]["record_key"] == alias["record_key"] and active[0]["amount"] == "6750"
            async with repository._pool.connection() as conn:
                cell = await (await conn.execute('select value,revision from cell_state where record_id=%s',
                    (record_id_for_key(alias["record_key"]),))).fetchone()
                assert cell == {"value": "keep this decision", "revision": 1}
            repeated, _, _ = await commit(repository, [latest, dict(old, source_row=999)], receipt.revision)
            assert not repeated.source_conflicts
            assert len([r for r in await saved(repository) if not r["is_deleted"]]) == 2
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_ambiguous_manual_and_cross_source_groups_hold_while_resolved_rows_continue(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            one, two = test_row(), dict(test_row(), record_key="speed_lark:request:202506300085:dup:old")
            await seed_legacy(repository, [one, two])
            async with repository._pool.connection() as conn:
                for row in (one, two):
                    await conn.execute('''insert into cell_state(record_id,"column",value,updated_at,is_user_modified)
                        values(%s,'remark',%s,1,1)''', (record_id_for_key(row["record_key"]), row["record_key"]))
            before = await saved(repository)
            result, _, _ = await commit(repository, [one, test_row("new-parent")], 0, mode="snapshot")
            assert result.source_conflicts[0]["reason"] == "multiple_protected_parents"
            assert result.business_changed and result.source_meta.status == "conflict"
            assert [r for r in await saved(repository) if r["request_no"] == one["request_no"]] == before
            cross, _, _ = await commit(repository, [one], 0, source="payment_lark")
            assert not cross.business_changed and cross.source_conflicts[0]["reason"] == "cross_source_parent_requires_mapping"
            async with repository._pool.connection() as conn:
                assert (await (await conn.execute("select count(*) n from source_transactions where source_key='payment_lark'")).fetchone())["n"] == 0
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
@pytest.mark.parametrize("reference", ["contract", "ledger", "history", "legacy_audit", "ledger_flag"])
def test_reconciliation_keeps_referenced_legacy_parent_even_without_projection(postgres_dsn, reference):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            original = test_row()
            alias = dict(original, record_key=original["record_key"] + ":dup:referenced")
            await seed_legacy(repository, [original, alias])
            row_id, record_id = "durable-old-leaf", record_id_for_key(alias["record_key"])
            async with repository._pool.connection() as conn:
                await conn.execute('''insert into split_rows(row_id,record_id,record_key,level,sort_order,split_amount)
                    values(%s,%s,%s,1,0,150)''', (row_id, record_id, alias["record_key"]))
                if reference == "contract":
                    table = "cloud_contract_row_overrides"
                    await conn.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json) values('local',%s,'[\"contract-a\"]')", (row_id,))
                elif reference == "ledger":
                    table = "business_financial_ledger_comparisons"
                    await conn.execute('''insert into business_financial_ledger_comparisons
                        (org_id,project_id,row_kind,row_id,ledger_revision,status,line_refs)
                        values('local','project-1','flow',%s,1,'matched','["ledger-line"]')''', (row_id,))
                elif reference == "history":
                    table = "business_edit_history"
                    await conn.execute("insert into business_edit_history(org_id,user_id,actions) values('local','old-editor',%s)",
                        (Jsonb([{"undo": {"row_id": row_id, "before": "source-owned"}}]),))
                elif reference == "legacy_audit":
                    table = "business_audit_history"
                    await conn.execute("insert into business_audit_history(source_key,source_name,payload,reference_key) values('audit-id','legacy',%s,%s)",
                        (Jsonb({"record_id": record_id}), row_id))
                else:
                    table = "business_financial_ledger_flags"
                    await conn.execute('''insert into business_financial_ledger_flags
                        (org_id,project_id,record_id,source_key,record_key,before_state,applied_revision,retired)
                        values('local','project-1',%s,'speed_lark',%s,'{}',1,true)''', (record_id, alias["record_key"]))
                before = await (await conn.execute(f"select to_jsonb(t) as data from {table} t")).fetchall()
                split_before = await (await conn.execute("select to_jsonb(t) as data from split_rows t")).fetchall()
            result, _, _ = await commit(repository, [original], 0)
            assert not result.source_conflicts
            assert result.source_identity_mappings[0]["retained_key"] == alias["record_key"]
            async with repository._pool.connection() as conn:
                assert await (await conn.execute(f"select to_jsonb(t) as data from {table} t")).fetchall() == before
                assert await (await conn.execute("select to_jsonb(t) as data from split_rows t")).fetchall() == split_before
            snapshot, _, _ = await commit(repository, [test_row("new-parent")], result.revision, mode="snapshot")
            assert snapshot.source_conflicts == [{"request_no": original["request_no"],
                "reason": "protected_snapshot_removal", "record_keys": [alias["record_key"]]}]
            assert not next(row for row in await saved(repository) if row["record_key"] == alias["record_key"])["is_deleted"]
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_nested_non_usd_source_version_rejects_without_mutation(postgres_dsn):
    async def scenario():
        from business_api.currency import CurrencyAuthorityError

        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            old = {**test_row(), "currency": "EUR"}
            latest = test_row(submitted="2025-06-30 23:13")
            with pytest.raises(CurrencyAuthorityError):
                await commit(repository, [old, latest], 0)
            assert await saved(repository) == []
            async with repository._pool.connection() as conn:
                for table in ("business_mutations", "business_compute_jobs", "business_change_events", "business_source_metadata"):
                    assert (await (await conn.execute(f"select count(*) n from {table}")).fetchone())["n"] == 0
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
@pytest.mark.parametrize("manual_field", ["split_amount", "remark", "include_in_dynamic", "recognized_vendor_name", "remark_undo_amount", "legacy_unknown", "remark_full_amount", "remark_same_amount"])
def test_new_source_version_preserves_manual_split_deleted_child_and_other_project(postgres_dsn, manual_field):
    async def scenario():
        from decimal import Decimal

        from business_api.authority_jobs import recalculate_contract_rollups
        from business_api.models import MutationDryRunRequest
        from tests.test_leaf_flow_projection_jobs import _cost_code_rows, _project_rows, _source_row

        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="manual-editor", role="super_admin")
        async def rows(table):
            async with repository._pool.connection() as conn:
                return [dict(row) for row in await (await conn.execute(f"select * from {table} order by row_id")).fetchall()]
        async def mutate(row, operation, **payload):
            body = MutationDryRunRequest(operation=operation, entity_type="split_row", entity_id=row["row_id"],
                field_key=payload.get("field_key"), expected_revision=row.get("revision", row.get("output_revision")),
                revision_scope="row", client_mutation_id=uuid.uuid4().hex,
                payload={"row_id": row["row_id"], "project_id": row["recognized_project_id"], **payload})
            return await repository.commit_mutation(body, user=user, impact=ImpactGraph().resolve(operation, "split_row"),
                operation_id=body.client_mutation_id, diagnostics_id="lark-manual-preservation")
        try:
            async with repository._pool.connection() as conn:
                for project in _project_rows():
                    await conn.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name) values('local',%s,%s,%s)",
                        (project["project_id"], project["project_number"], project["project_name"]))
                for code in _cost_code_rows():
                    await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values('local',%s,%s,%s)",
                        (code["code"], code["description"], code["level"]))
                async with conn.cursor() as cur:
                    await recalculate_contract_rollups(cur, {"job_id": uuid.uuid4().hex,
                        "project_ids": ["P1", "P2"], "job_type": "recalculate_contract_rollups"})
            source = {**test_row(amount="100"), **{k: v for k, v in _source_row().items()
                if k not in {"source_key", "record_key", "source_batch_id", "revision"}}}
            first, _, _ = await commit(repository, [source], 0)
            await finish_jobs(repository)
            leaves = [r for r in await rows("business_flow_projection_leaf_rows") if r["is_leaf"]]
            target = next(r for r in leaves if r["recognized_project_id"] == "P1")
            peer = next(r for r in leaves if r["recognized_project_id"] == "P2")
            assert target["split_amount"] == 60 and peer["split_amount"] == 40
            field = "remark" if manual_field in {"remark_undo_amount", "legacy_unknown", "remark_full_amount", "remark_same_amount"} else manual_field
            await mutate(target, "update", field_key=field,
                         new_value={"split_amount": "55.55", "remark": "", "include_in_dynamic": "no",
                                    "recognized_vendor_name": ""}[field])
            if manual_field == "legacy_unknown":
                # Exact pre-upgrade intent: modified row, no field provenance.
                async with repository._pool.connection() as conn:
                    await conn.execute("update split_rows set leaf_overrides_json='{}' where row_id=%s", (target["row_id"],))
            if manual_field == "remark_same_amount":
                persisted_target = next(r for r in await rows("split_rows") if r["row_id"] == target["row_id"])
                await mutate(persisted_target, "update", field_key="split_amount", new_value="60")
            if manual_field == "remark_full_amount":
                persisted_target = next(r for r in await rows("split_rows") if r["row_id"] == target["row_id"])
                payload = {k: persisted_target[k] for k in (
                    "record_id", "level", "sort_order", "recognized_project_id", "recognized_project_name",
                    "recognized_project_state", "recognized_cost_code", "recognized_cost_code_state")}
                await mutate(persisted_target, "update", **payload, split_amount="55.55")
            if manual_field == "remark_undo_amount":
                from tests.test_edit_history_postgres import _move

                await finish_jobs(repository)
                persisted_target = next(r for r in await rows("split_rows") if r["row_id"] == target["row_id"])
                await mutate(persisted_target, "update", field_key="split_amount", new_value="55.55")
                for direction, expected in (("undo", False), ("redo", True), ("undo", False)):
                    history = await repository.edit_history(user=user)
                    await _move(repository, user, direction=direction,
                                target=history[direction][0]["action_id"], revision=history["revision"])
                    restored = next(r for r in await rows("split_rows") if r["row_id"] == target["row_id"])
                    assert json.loads(restored["leaf_overrides_json"])["__split_amount_manual_v1"] is expected

            await finish_jobs(repository)
            changed_leaves = await rows("business_flow_projection_leaf_rows")
            after_peer = next(r for r in changed_leaves if r["row_id"] == peer["row_id"])
            assert {k: after_peer[k] for k in ("split_amount", "recognized_project_id", "row_id")} == {
                k: peer[k] for k in ("split_amount", "recognized_project_id", "row_id")}
            assert next(r for r in changed_leaves if r["row_id"] == target["row_id"])["split_amount"] == (
                Decimal("55.55") if manual_field in {"split_amount", "remark_full_amount"} else Decimal("60"))
            persisted = await rows("split_rows")
            await mutate(next(r for r in persisted if r["row_id"] == peer["row_id"]), "delete")
            await finish_jobs(repository)
            before = await rows("split_rows")
            assert next(r for r in before if r["row_id"] == peer["row_id"])["is_deleted"] == 1
            raw = json.loads(source["raw_json"])
            raw["流程金额"] = "200"
            raw["__lark_source_times"]["submitted_at"] = "2025-06-30 23:13"
            latest = {**source, "amount": "200", "flow_split_amount": "120 | 80", "raw_json": json.dumps(raw)}
            result, _, _ = await commit(repository, [latest], first.revision)
            assert result.business_changed and not result.source_conflicts
            await finish_jobs(repository)
            assert await rows("split_rows") == before
            final = [r for r in await rows("business_flow_projection_leaf_rows") if r["is_leaf"]]
            assert len(final) == 1 and final[0]["row_id"] == target["row_id"]
            assert final[0]["split_amount"] == (Decimal("55.55") if manual_field in {"split_amount", "remark_full_amount"} else Decimal("60" if manual_field in {"legacy_unknown", "remark_same_amount"} else "120"))
            assert final[0]["recognized_project_id"] == "P1"
            assert (await saved(repository))[0]["amount"] == "200"
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_physical_key_cannot_replace_another_parent_and_legacy_inventory_checks_numbers(postgres_dsn):
    async def scenario():
        from business_api.models import SourceImportRequest
        from business_api.repository import MutationRejected

        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="physical-owner", role="super_admin")
        async def apply(rows, revision, mode="incremental"):
            request = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", rows=rows,
                base_revision=revision, import_mode=mode, client_import_id=uuid.uuid4().hex)
            return await repository.import_source(request, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                operation_id=request.client_import_id, diagnostics_id="physical-owner")
        try:
            original = dict(test_row(), record_key="historical-physical-key")
            first = await apply([original], 0)
            inventory = SourceInventoryRequest.model_validate(build_source_inventory([original], source_key="speed_lark",
                base_revision=first.revision, import_mode="incremental"))
            assert not (await repository.compare_source_inventory(inventory, user=user)).upload_record_keys
            before = await saved(repository)
            with pytest.raises(MutationRejected) as rejected:
                await apply([dict(test_row("other-parent"), record_key=original["record_key"])], first.revision, "snapshot")
            assert rejected.value.code == "lark_source_conflict_requires_client_update"
            assert await saved(repository) == before
            with pytest.raises(MutationRejected):
                await apply([dict(test_row("one"), record_key="collision"),
                             dict(test_row("two"), record_key="collision")], first.revision)
            assert await saved(repository) == before
            foreign = SourceImportRequest(source_kind="source_rows", source_key="payment_lark", base_revision=0,
                client_import_id=uuid.uuid4().hex, rows=[dict(test_row("foreign-number"), record_key=original["record_key"])])
            with pytest.raises(MutationRejected):
                await repository.import_source(foreign, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                    operation_id=foreign.client_import_id, diagnostics_id="foreign-physical-key")
            async with repository._pool.connection() as conn:
                assert (await (await conn.execute("select count(*) n from source_transactions where source_key='payment_lark'")).fetchone())["n"] == 0
            await seed_legacy(repository, [dict(original, record_key="old-physical-alias")])
            assert (await repository.compare_source_inventory(inventory, user=user)).upload_record_keys == [original["record_key"]]
            repaired = await apply([original], first.revision)
            assert not repaired.source_conflicts and len(repaired.source_identity_mappings) == 1
            assert len([row for row in await saved(repository) if not row["is_deleted"]]) == 1
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_legacy_delta_cannot_ack_conflicts_or_apply_partial_rows(postgres_dsn):
    async def scenario():
        from business_api.repository import MutationRejected

        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="legacy-client", role="super_admin")
        try:
            original = test_row()
            first, _, _ = await commit(repository, [original], 0)
            candidate = coalesce_lark_parents([test_row(amount="999"), test_row("valid-new-parent")])
            inventory = SourceInventoryRequest.model_validate({**build_source_inventory(candidate,
                source_key="speed_lark", base_revision=first.revision, import_mode="incremental"), "protocol": "source.delta.v1"})
            checked = await repository.compare_source_inventory(inventory, user=user)
            body = SourceDeltaCommitRequest(source_kind="source_rows", source_key="speed_lark", base_revision=first.revision,
                client_import_id=uuid.uuid4().hex, rows=candidate, inventory=inventory, inventory_hash=checked.inventory_hash)
            tables = ("source_transactions", "business_revisions", "business_mutations", "business_compute_jobs",
                      "business_change_events", "business_source_metadata", "business_source_snapshot_manifests")
            async def state():
                async with repository._pool.connection() as conn:
                    return {table: await (await conn.execute(f"select to_jsonb(t) as data from {table} t order by to_jsonb(t)::text")).fetchall()
                            for table in tables}
            before = await state()
            with pytest.raises(MutationRejected) as rejected:
                await repository.commit_source_delta(body, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                    operation_id=body.client_import_id, diagnostics_id="legacy-conflict")
            assert rejected.value.status_code == 409 and rejected.value.code == "lark_source_conflict_requires_client_update"
            assert await state() == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_concurrent_lark_sources_cannot_create_two_parents(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            results = await asyncio.gather(commit(repository, [test_row()], 0, source="speed_lark"),
                                           commit(repository, [test_row()], 0, source="payment_lark"))
            receipts = [result[0] for result in results]
            assert sum(receipt.business_changed for receipt in receipts) == 1
            conflicts = [item for receipt in receipts for item in receipt.source_conflicts]
            assert len(conflicts) == 1 and conflicts[0]["reason"] == "cross_source_parent_requires_mapping"
            async with repository._pool.connection() as conn:
                rows = await (await conn.execute("select source_key,request_no,amount from source_transactions where is_deleted=0")).fetchall()
                assert len(rows) == 1 and rows[0]["request_no"] == "202506300085" and rows[0]["amount"] == "150"
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_same_source_concurrent_occ_and_identical_idempotency_retries(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="concurrent-owner", role="super_admin")
        async def prepare(rows, revision):
            rows = coalesce_lark_parents(rows)
            inventory = SourceInventoryRequest.model_validate(build_source_inventory(rows,
                source_key="speed_lark", base_revision=revision, import_mode="incremental"))
            checked = await repository.compare_source_inventory(inventory, user=user)
            return SourceDeltaCommitRequest(source_kind="source_rows", source_key="speed_lark",
                base_revision=revision, client_import_id=uuid.uuid4().hex, inventory=inventory,
                inventory_hash=checked.inventory_hash, rows=rows)
        async def apply(body):
            return await repository.import_source(body, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                operation_id=body.client_import_id, diagnostics_id="concurrent-synthetic")
        try:
            first = await prepare([test_row()], 0)
            receipts = await asyncio.gather(apply(first), apply(first))
            assert receipts[0].model_dump() == receipts[1].model_dump()
            assert len(await saved(repository)) == 1
            revision = receipts[0].revision
            one = await prepare([test_row(amount="200", submitted="2026-01-01 00:00")], revision)
            two = await prepare([test_row(amount="300", submitted="2026-01-02 00:00")], revision)
            results = await asyncio.gather(apply(one), apply(two), return_exceptions=True)
            assert sum(isinstance(r, RevisionConflict) for r in results) == 1
            accepted = [r for r in results if not isinstance(r, Exception)]
            assert len(accepted) == 1 and accepted[0].business_changed
            assert (await saved(repository))[0]["amount"] in {"200", "300"}
            async with repository._pool.connection() as conn:
                count = await (await conn.execute("select count(*) n from business_mutations")).fetchone()
                assert count["n"] == 2
        finally:
            await repository._pool.close()
    _run_async(scenario())
