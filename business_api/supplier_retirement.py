"""One transactional retirement; ordinary requests never merge master data."""

import uuid

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.retained_recognition import RECOGNITION_INPUT_FIELDS, recognition_input_hash
from costflow.services.supplier_identity import supplier_resolver
from costflow.services.supplier_retirement import plan_supplier_retirement, retired_code_defaults

from .supplier_master import lock_supplier_master


async def ensure_supplier_retirement(cur):
    await cur.execute("select summary from business_supplier_retirement where org_id='local'")
    if await cur.fetchone() is not None:
        return False
    from .dependency_scopes import lock_global_scope, lock_source_import_inputs
    from .recovery_inputs import advance_input_revision

    # Retirement changes the shared supplier directory and recognition inputs.
    # Take the organization gate before the supplier/bootstrap locks, and only
    # advance G if this transaction will actually perform the one-time change.
    await lock_source_import_inputs(cur)
    await cur.execute("select summary from business_supplier_retirement where org_id='local'")
    if await cur.fetchone() is not None:
        return False
    guard = await lock_global_scope(cur)
    await lock_supplier_master(cur)
    await cur.execute("select summary from business_supplier_retirement where org_id='local'")
    if await cur.fetchone() is not None:
        return False
    await cur.execute("select * from business_retired_worker_master where org_id='local' order by id")
    workers = [dict(row) for row in await cur.fetchall()]
    await cur.execute("select * from cloud_vendor_master where org_id='local' order by vendor_id for update")
    suppliers = [dict(row) for row in await cur.fetchall()]
    await cur.execute("select code,description,desc_zh,scope_en,scope_zh,level,sort_index from cloud_cost_code_dict "
                      "where org_id='local' and coalesce(is_deleted,0)=0")
    dictionary = CostCodeIndex([CostCodeEntry(**dict(row)) for row in await cur.fetchall()])
    plan = plan_supplier_retirement(workers, suppliers, dictionary)
    pin_count = await _retain_old_results(cur, retired_code_defaults(workers, suppliers, dictionary), suppliers)
    old_by_id = {str(row["vendor_id"]): row for row in suppliers}
    for row in plan["suppliers"]:
        identity = row["vendor_id"]
        before = old_by_id.get(identity, {})
        await cur.execute("""insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name,scope_of_work,
            scope_cost_codes,scope_codes_manual,recognition_aliases,is_supplemental,retirement_notes,
            source,raw_json,created_at,updated_at,revision,is_deleted)
            values('local',%s,%s,%s,%s,%s,%s,%s,%s,%s,'roster_retirement','{}'::jsonb,now(),now(),1,0)
            on conflict(org_id,vendor_id) do update set scope_of_work=excluded.scope_of_work,
            scope_cost_codes=excluded.scope_cost_codes,scope_codes_manual=excluded.scope_codes_manual,
            recognition_aliases=excluded.recognition_aliases,retirement_notes=excluded.retirement_notes,
            updated_at=now(),revision=cloud_vendor_master.revision+1 returning revision""",
            (identity, row.get("vendor_number") or "", row["vendor_name"], row.get("scope_of_work") or "",
             row.get("scope_cost_codes") or "", bool(row.get("scope_codes_manual")), Jsonb(row["recognition_aliases"]),
             bool(row.get("is_supplemental")), Jsonb(row["retirement_notes"])))
        revision = int((await cur.fetchone())["revision"])
        await cur.execute("""insert into business_revisions(entity_key,revision,entity_type,entity_id,revision_scope,updated_at)
            values(%s,%s,'vendor_master',%s,'row',now()) on conflict(entity_key) do update set
            revision=excluded.revision,updated_at=excluded.updated_at""", (f"vendor_master:{identity}", revision, identity))
        # Original roster rows and rates remain in the immutable archive; only
        # changed supplier fields are included here to keep the audit bounded.
        keys = ("vendor_name", "scope_of_work", "scope_cost_codes", "scope_codes_manual", "recognition_aliases")
        audit_key = "roster-retirement:" + identity
        await cur.execute("""insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,entity_key,
            client_mutation_id,actor_session_id,idempotency_key,operation,entity_type,entity_id,
            base_revision,revision,guard_revisions,payload,impact,authoritative_result,expected_revision,revision_scope,field_key)
            values(%s,'roster-retirement','roster-retirement','system:supplier-retirement',%s,%s,'',%s,'migrate','vendor_master',%s,
            %s,%s,'{}'::jsonb,%s,'{}'::jsonb,%s,%s,'row','retirement_notes')""",
            (uuid.uuid4().hex, f"vendor_master:{identity}", audit_key, audit_key, identity, revision - 1, revision,
             Jsonb({"before": {key: before.get(key) for key in keys}, "retirement_notes": row["retirement_notes"]}),
             Jsonb({key: row.get(key) for key in keys}), revision - 1))
    by_worker = {str(worker["id"]): worker for worker in workers}
    for worker_id, vendor_id in plan["links"].items():
        worker = by_worker[worker_id]
        await cur.execute("insert into business_supplier_retirement_links values('local',%s,%s,%s)",
                          (worker_id, vendor_id, Jsonb({"worker_name": worker["worker_name"],
                           "labor_trade": worker.get("labor_trade"), "cost_code": worker.get("scope_cost_code")})))
    if plan["suppliers"]:
        await cur.execute("update business_vendor_resolution_rows set recognition_schema_version='' where org_id='local'")
    await cur.execute("insert into business_supplier_retirement(org_id,summary) values('local',%s)",
                      (Jsonb({"archived_rows": len(workers), "active_links": len(plan["links"]),
                              "suppliers": len(plan["suppliers"]), "conflicts": len(plan["issues"]), "retained_codes": pin_count}),))
    await advance_input_revision(cur, guard.scope)
    return True


async def _retain_old_results(cur, defaults, suppliers):
    """Only previously possible roster fallback codes are saved, in bounded pages."""
    if not defaults:
        return 0
    resolver = supplier_resolver([row for row in suppliers if not row.get("is_deleted")])
    count = 0
    fields = ",".join(f'source."{field}"' for field in RECOGNITION_INPUT_FIELDS)
    # Keep a single query open in the caller's transaction. Repeating this join
    # with LIMIT made PostgreSQL rescan the sources for every 500-row page.
    async with cur.connection.cursor(name="supplier_retirement_" + uuid.uuid4().hex, row_factory=dict_row) as reader:
        await reader.execute(f"""select {fields},leaf.row_id,leaf.recognized_project_id,leaf.recognized_cost_code
            from business_flow_projection_leaf_rows leaf join source_transactions source
              on source.source_key=leaf.source_key and source.record_key=leaf.record_key
            where leaf.org_id='local' and leaf.is_leaf and coalesce(source.is_deleted,0)=0
              and coalesce(leaf.recognized_cost_code,'')<>'' and leaf.recognized_cost_code_state<>'user'
              and (leaf.source_key,leaf.record_key,leaf.row_id)>('','','')
            order by leaf.source_key,leaf.record_key,leaf.row_id""")
        while rows := await reader.fetchmany(500):
            pins = []
            for row in rows:
                match = resolver.resolve(str(row.get("payee") or ""))
                if match.state not in {"confirmed", "suggested"} or not match.vendor_id:
                    continue
                if defaults.get(str(match.vendor_name or "").casefold()) != row["recognized_cost_code"]:
                    continue
                pins.append(("local", row["source_key"], row["record_key"], row["row_id"],
                             row["recognized_project_id"], row["recognized_cost_code"], recognition_input_hash(row)))
            if pins:
                await cur.executemany("insert into business_retained_flow_recognition values(%s,%s,%s,%s,%s,%s,%s)", pins)
                count += len(pins)
    return count


async def attach_retained_recognition(cur, sources):
    if not sources:
        return sources
    source_by_key = {(row["source_key"], row["record_key"]): row for row in sources}
    keys = list(source_by_key)
    for offset in range(0, len(keys), 500):
        source_keys, record_keys = zip(*keys[offset:offset + 500], strict=True)
        await cur.execute("""select pin.* from business_retained_flow_recognition pin
            join unnest(%s::text[],%s::text[]) scope(source_key,record_key)
            on pin.source_key=scope.source_key and pin.record_key=scope.record_key where pin.org_id='local'""",
            (list(source_keys), list(record_keys)))
        for row in await cur.fetchall():
            source_by_key[(row["source_key"], row["record_key"])].setdefault("_retained_recognition", {})[row["row_id"]] = dict(row)
    return sources
