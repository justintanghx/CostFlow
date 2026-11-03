"""Explicit retained-set compensation, never infer deletion from capture absence."""

import hashlib

from psycopg import sql

from costflow.schema import record_id_for_key

from .api_source_staging import digest, encoded


async def flow_withdrawals(cur, *, source, revision, replay_origin, apply=False, batch_id=None):
    if not replay_origin:
        return {"count": 0, "hash": hashlib.sha256().hexdigest()}
    if replay_origin.get("kind") != "retained_source_compensation":
        raise ValueError("api_compensation_origin_invalid")
    # Only explicit API creation evidence qualifies. Adopted/manual rows retain
    # membership. A later writer or any overlay blocks the entire compensation.
    sha, count, last = hashlib.sha256(), 0, ""
    while True:
        await cur.execute(
            """select s.record_key,s.source_record_id,o.source_fingerprint,
              f.content_hash,f.source_xmin,s.xmin::text as actual_xmin
            from source_transactions s join business_api_flow_ownership o
              using(org_id,source_key,record_key)
            left join business_source_content_fingerprints f using(org_id,source_key,record_key)
            where s.source_key=%s and coalesce(s.is_deleted,0)=0 and o.active and o.api_created
              and s.record_key>%s and not exists(select 1 from business_api_identity_decisions d
                where d.candidate_revision=%s and d.record_key=s.record_key)
            order by s.record_key limit 500""",
            (source, last, revision),
        )
        rows = await cur.fetchall()
        if not rows:
            return {"count": count, "hash": sha.hexdigest()}
        from .lark_source_reconciliation import protected_lark_keys

        if await protected_lark_keys(cur, rows, org_id="local"):
            raise ValueError("api_compensation_flow_manual_dependency:" + source)
        keys = [row["record_key"] for row in rows]
        ids = [record_id_for_key(key) for key in keys]
        await cur.execute(
            "select exists(select 1 from split_rows where org_id='local' and is_deleted=0 "
            "and (record_key=any(%s) or record_id=any(%s)) union all select 1 from cell_state "
            "where org_id='local' and record_id=any(%s) and is_user_modified<>0) as protected",
            (keys, ids, ids),
        )
        if (await cur.fetchone())["protected"]:
            raise ValueError("api_compensation_flow_manual_dependency:" + source)
        for row in rows:
            if (
                row["content_hash"] != row["source_fingerprint"]
                or row["source_xmin"] != row["actual_xmin"]
            ):
                raise ValueError("api_compensation_flow_writer_changed:" + row["record_key"])
            sha.update(encoded([row["record_key"], row["source_fingerprint"]]))
        if apply:
            await cur.execute(
                "update source_transactions set is_deleted=1,deleted_at=now(),revision=revision+1 "
                "where source_key=%s and record_key=any(%s)",
                (source, keys),
            )
            await cur.execute(
                "update business_api_flow_ownership set active=false,suspended_by=%s "
                "where source_key=%s and record_key=any(%s)",
                (batch_id, source, keys),
            )
        count += len(rows)
        last = rows[-1]["record_key"]


async def withdraw_business_set(cur, sources, *, batch_id=None, wanted_keys=None):
    """Withdraw only proven independent API additions. Dependencies fail closed.

    This runs on private relations; final input CAS covers retained manual tables.
    Conservative references can block connected API additions as well as manual
    additions; no reference is guessed or cascaded away.
    """
    kinds = {
        "contract_ledger": ("sfh_contracts", "adu_contracts"),
        "project_budget": ("budget_directory", "sfh_budget"),
        "vendor_master": ("vendor_master",),
        "project_master": ("project_master",),
    }
    result = {}
    for kind, roles in kinds.items():
        wanted = (sorted(wanted_keys[kind]) if wanted_keys is not None else
                  sorted({digest(row["identity"]) for role in roles for row in sources[role]}))
        count = 0
        async for binding in _extra_bindings(cur, kind, wanted):
            entity_id = binding["entity_id"]
            if binding["api_created"] is not True or binding["manual_values"]:
                raise ValueError("api_compensation_business_ownership_conflict:" + kind)
            if kind == "project_budget":
                expected = binding["effective_values"]
                await cur.execute(
                    "select version_id,revision from cloud_project_budget_versions where org_id='local' "
                    "and project_id=%s and is_current=1 and is_deleted=0",
                    (entity_id,),
                )
                current = await cur.fetchall()
                if len(current) != 1 or dict(current[0]) != expected:
                    raise ValueError("api_compensation_budget_manual_revision_changed")
                await cur.execute(
                    "select revision from cloud_project_budget_tabs where org_id='local' and project_id=%s",
                    (entity_id,),
                )
                tab = await cur.fetchone()
                if not tab or tab["revision"] != binding["source_values"].get("tab_revision"):
                    raise ValueError("api_compensation_budget_manual_tab_changed")
                await cur.execute(
                    "update cloud_project_budget_versions set is_current=0,revision=revision+1,updated_at=now() "
                    "where org_id='local' and version_id=%s",
                    (expected["version_id"],),
                )
            else:
                from .api_entity_bindings import ENTITY_TABLES, entity_values

                existing = await entity_values(cur, kind, entity_id)
                if (
                    not existing
                    or existing["is_deleted"]
                    or any(
                        existing.get(key) != value
                        for key, value in binding["effective_values"].items()
                    )
                ):
                    raise ValueError("api_compensation_business_writer_changed:" + kind)
                await _require_independent(cur, kind, entity_id, existing)
                table, key, _ = ENTITY_TABLES[kind]
                await cur.execute(
                    sql.SQL(
                        "update {} set is_deleted=1,deleted_at=now(),revision=revision+1 "
                        "where org_id='local' and {}=%s"
                    ).format(sql.Identifier(table), sql.Identifier(key)),
                    (entity_id,),
                )
            await cur.execute(
                "update business_api_entity_bindings set source_active=false,suspended_by=%s,suspended_revision=%s,revision=revision+1 "
                "where org_id='local' and entity_type=%s and provider_key=%s",
                (
                    batch_id,
                    (current[0]["revision"] if kind == "project_budget" else existing["revision"])
                    + 1,
                    kind,
                    binding["provider_key"],
                ),
            )
            count += 1
        result[kind] = count
    return result


async def _extra_bindings(cur, kind, wanted):
    last = ""
    while True:
        await cur.execute(
            "select provider_key,octet_length(row_to_json(b)::text) as bytes "
            "from business_api_entity_bindings b where entity_type=%s and source_active "
            "and not(provider_key=any(%s)) and provider_key>%s order by provider_key limit 500",
            (kind, wanted, last),
        )
        keys, size = [], 0
        for item in await cur.fetchall():
            if item["bytes"] > 8 * 1024 * 1024:
                raise ValueError("api_compensation_binding_byte_bound")
            if size + item["bytes"] > 8 * 1024 * 1024:
                break
            keys.append(item["provider_key"])
            size += item["bytes"]
        if not keys:
            return
        await cur.execute(
            "select * from business_api_entity_bindings where entity_type=%s "
            "and provider_key=any(%s) order by provider_key",
            (kind, keys),
        )
        for binding in await cur.fetchall():
            yield binding
        last = keys[-1]


async def _require_independent(cur, kind, entity_id, values):
    # User domain references often predate FK constraints. Include all typed
    # references rather than assuming the financial attribution projection is
    # a complete account of manual contracts, labor, profiles or off-process cost.
    column = {
        "contract_ledger": "contract_id",
        "project_master": "project_id",
        "vendor_master": "vendor_id",
    }[kind]
    await cur.execute(
        "select distinct table_name from information_schema.columns "
        "where table_schema=any(current_schemas(false)) and column_name=%s "
        "and (table_name like 'cloud_%%' or table_name='ai_cost_analysis') "
        "and table_name<>%s order by table_name",
        (
            column,
            {
                "contract_ledger": "cloud_contract_ledger",
                "project_master": "cloud_project_master",
                "vendor_master": "cloud_vendor_master",
            }[kind],
        ),
    )
    for row in await cur.fetchall():
        await cur.execute(
            sql.SQL("select exists(select 1 from {} where {}=%s) as linked").format(
                sql.Identifier(row["table_name"]), sql.Identifier(column)
            ),
            (entity_id,),
        )
        if (await cur.fetchone())["linked"]:
            raise ValueError("api_compensation_business_dependency:" + kind)
    if kind == "contract_ledger":
        # Retained attribution includes automatically and manually related facts.
        await cur.execute(
            "select exists(select 1 from business_contract_attribution_rows "
            "where contract_ids_json::jsonb ? %s) as linked",
            (entity_id,),
        )
    elif kind == "vendor_master":
        await cur.execute(
            "select exists(select 1 from cloud_contract_ledger where vendor_id=%s and is_deleted=0 "
            "union all select 1 from source_transactions where payee=%s and is_deleted=0) as linked",
            (entity_id, values["vendor_name"]),
        )
    else:
        await cur.execute(
            "select exists(select 1 from cloud_contract_ledger where project_id=%s and is_deleted=0 "
            "union all select 1 from cloud_project_budget_versions where project_id=%s and is_current=1 and is_deleted=0 "
            "union all select 1 from split_rows where recognized_project_id=%s and is_deleted=0 "
            "union all select 1 from source_transactions where is_deleted=0 and "
            "(desc_project like %s or sw_project_addr like %s)) as linked",
            (
                entity_id,
                entity_id,
                entity_id,
                "%" + values["project_name"] + "%",
                "%" + values["project_name"] + "%",
            ),
        )
    if (await cur.fetchone())["linked"]:
        raise ValueError("api_compensation_business_dependency:" + kind)
