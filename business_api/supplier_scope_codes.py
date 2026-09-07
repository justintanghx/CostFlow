"""Validate or refresh supplier defaults at write/job boundaries, never on reads."""

from costflow.services.supplier_scope_codes import parse_supplier_codes, suggest_supplier_codes

from .change_events import canonical_content_hash
from .flow_leaf_projection import _cost_code_index, _cost_code_index_from_rows, _cost_code_rows


async def supplier_codes(cur, value, *, manual):
    index = await _cost_code_index(cur)
    codes = parse_supplier_codes(value, index) if manual else suggest_supplier_codes(value, index)
    return "; ".join(codes)


async def supplier_import_defaults(cur, rows):
    if any(not str(row.get("vendor_name") or "").strip() for row in rows):
        raise ValueError("vendor_name_required")
    index = await _cost_code_index(cur)
    defaults = []
    for number, row in enumerate(rows, 1):
        supplied = str(row.get("scope_cost_codes") or "").strip()
        try:
            codes = (parse_supplier_codes(supplied, index) if supplied else
                     suggest_supplier_codes(str(row.get("scope_of_work") or ""), index))
        except ValueError as exc:
            raise ValueError(f"supplier_import_row_{row.get('source_row', number)}: {exc}") from exc
        defaults.append(("; ".join(codes), bool(supplied)))
    return defaults


async def refresh_automatic_supplier_codes(cur, job=None):
    """Persist only changed suggestions when a master-dependent job runs."""
    import uuid

    from psycopg.types.json import Jsonb

    from .supplier_master import lock_supplier_master

    await lock_supplier_master(cur)
    await cur.execute("select master.vendor_id,master.scope_of_work,master.scope_cost_codes,master.revision,"
                      "cache.input_hash,cache.scope_cost_codes as cached_codes from cloud_vendor_master master "
                      "left join business_supplier_scope_code_cache cache using(org_id,vendor_id) "
                      "where master.org_id=%s and coalesce(master.is_deleted,0)=0 and not master.scope_codes_manual",
                      ("local",))
    rows = await cur.fetchall()
    if not rows:
        return
    dictionary_rows = await _cost_code_rows(cur)
    dictionary_hash = canonical_content_hash(dictionary_rows)
    index = _cost_code_index_from_rows(dictionary_rows)
    cache_updates = []
    for row in rows:
        scope = row.get("scope_of_work") or ""
        input_hash = canonical_content_hash(["supplier.scope.v1", dictionary_hash, scope])
        if input_hash == row.get("input_hash") and row.get("cached_codes") == row["scope_cost_codes"]:
            continue
        codes = "; ".join(suggest_supplier_codes(scope, index))
        identity = row["vendor_id"]
        if codes != row["scope_cost_codes"]:
            await cur.execute(
                "update cloud_vendor_master set scope_cost_codes=%s,updated_at=now(),revision=revision+1 "
                "where org_id=%s and vendor_id=%s and revision=%s and not scope_codes_manual "
                "and coalesce(is_deleted,0)=0 returning revision",
                (codes, "local", identity, row["revision"]),
            )
            updated = await cur.fetchone()
            if updated is None:
                raise RuntimeError("supplier_scope_revision_conflict")
            revision = int(updated["revision"])
            await cur.execute(
                """insert into business_revisions(entity_key,revision,entity_type,entity_id,revision_scope,updated_at)
                values(%s,%s,'vendor_master',%s,'row',now()) on conflict(entity_key) do update set
                revision=excluded.revision,updated_at=excluded.updated_at""",
                (f"vendor_master:{identity}", revision, identity),
            )
            audit_id = uuid.uuid4().hex
            audit_key = f"supplier-scope:{audit_id}"
            await cur.execute(
                """insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,entity_key,
                client_mutation_id,actor_session_id,idempotency_key,operation,entity_type,entity_id,
                base_revision,revision,guard_revisions,payload,impact,authoritative_result,expected_revision,revision_scope,field_key)
                values(%s,%s,%s,'system:supplier-scope',%s,%s,'',%s,'refresh','vendor_master',%s,
                %s,%s,'{}'::jsonb,%s,'{}'::jsonb,%s,%s,'row','vendor_scope_cost_codes')""",
                (audit_id, str((job or {}).get("operation_id") or ""), str((job or {}).get("diagnostics_id") or ""),
                 f"vendor_master:{identity}", audit_key, audit_key, identity, revision - 1, revision,
                 Jsonb({"job_id": str((job or {}).get("job_id") or ""), "previous_codes": row["scope_cost_codes"]}),
                 Jsonb({"scope_cost_codes": codes, "revision": revision}), revision - 1),
            )
        cache_updates.append(("local", identity, input_hash, codes))
    if cache_updates:
        await cur.executemany(
            """insert into business_supplier_scope_code_cache(org_id,vendor_id,input_hash,scope_cost_codes)
            values(%s,%s,%s,%s) on conflict(org_id,vendor_id) do update set
            input_hash=excluded.input_hash,scope_cost_codes=excluded.scope_cost_codes,updated_at=now()""",
            cache_updates,
        )
