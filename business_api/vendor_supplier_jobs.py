"""Typed persisted vendor resolution and supplier rollups.

Policy-only upgrades journal bounded before/after effects in the existing audit
and never supplement or edit supplier masters. Compensation is internal claimed
work under the previous-policy runtime; no management or authentication entry
is introduced here.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from costflow.project_map import VendorResolver, _name_text
from costflow.schema import record_id_for_key

from .canonical_cost_facts import canonical_flow_cost_facts_cte
from .dependency_scopes import lock_projection_scope, validate_projection_scope
from .flow_leaf_projection import source_record_scope
from .job_control import checkpoint_job
from .leaf_cell_overrides import unlisted_supplier_caption_sql
from .postgres_bulk import execute_values
from .project_grouping import project_directory_sql

ORG_ID = "local"
VENDOR_RESOLUTION_JOB_TYPE = "rebuild_vendor_resolution"
VENDOR_RESOLUTION_KEY = "vendor_resolution"
VENDOR_RECOGNITION_SCHEMA_VERSION = "vendor_names.v16"
SUPPLIER_ROLLUP_JOB_TYPE = "recalculate_supplier_rollups"
SUPPLIER_ROLLUP_KEY = "supplier_rollup"

# This migration supports exactly the retained old matcher and this candidate.
# A version label alone is not evidence that the matching implementation agrees.
_POLICY_MATCHER_HASHES = {
    # The shared ProjectIndex also handles sole-suite addresses. Pin the
    # reviewed module and keep the prior policy fingerprints immutable.
    "vendor_names.v16": {("b92c7d89f86ec20d235a03074adcb79a4f011d5d13d07720d42f8092840ad916",
                          "d6e7c7de2ff2066e5b1d82be5e2be27ac4fdb1a37ee084f8fad6c660a9c56784",
                          "65c45703f5dbe42404798c3d4606acc895ddb15951021362a239f81cedfd03b3",
                          "d8483a79c960a8a7bb864d75d97f94852ca62acfa522c2fe6bdbacafb1c208d3")},
    "vendor_names.v15": {("b92c7d89f86ec20d235a03074adcb79a4f011d5d13d07720d42f8092840ad916",
                          "d6e7c7de2ff2066e5b1d82be5e2be27ac4fdb1a37ee084f8fad6c660a9c56784",
                          "bca1663e798c12672a552b637a61bc687f195ffced476b6e235616cb21e68ee1",
                          "d8483a79c960a8a7bb864d75d97f94852ca62acfa522c2fe6bdbacafb1c208d3")},
    "vendor_names.v14": {("b92c7d89f86ec20d235a03074adcb79a4f011d5d13d07720d42f8092840ad916",
                          "d892c2ab49feaa400f12d9ed5ca49fb55e1d1c9e37fdb4245020b9740e11beb9",
                          "bca1663e798c12672a552b637a61bc687f195ffced476b6e235616cb21e68ee1",
                          "d8483a79c960a8a7bb864d75d97f94852ca62acfa522c2fe6bdbacafb1c208d3")},
    "vendor_names.v13": {("876f3871dd62e13cdff2c3d0bf1197ada67fd547e46f5abae4c83a596be91740",
                          "d892c2ab49feaa400f12d9ed5ca49fb55e1d1c9e37fdb4245020b9740e11beb9",
                          "bca1663e798c12672a552b637a61bc687f195ffced476b6e235616cb21e68ee1",
                          "d8483a79c960a8a7bb864d75d97f94852ca62acfa522c2fe6bdbacafb1c208d3")},
    "vendor_names.v12": {("876f3871dd62e13cdff2c3d0bf1197ada67fd547e46f5abae4c83a596be91740",
                          "d892c2ab49feaa400f12d9ed5ca49fb55e1d1c9e37fdb4245020b9740e11beb9",
                          "bca1663e798c12672a552b637a61bc687f195ffced476b6e235616cb21e68ee1",
                          "d8483a79c960a8a7bb864d75d97f94852ca62acfa522c2fe6bdbacafb1c208d3")},
    "vendor_names.v11": {("01eecb850e5fe37a5812679102e6f2b9c8b1fb716d5d4b9e85463f028d0b4202",
                          "fade7dda5f1b69ee7598b71cba491e8ecc829a76315620e7e18317af43159814",
                          "aa289db53910c50897a683f6cccb3786c30b8d7c04fc548d4fe98d8a141794a5",
                          "3e5c4dff32af90096b3ce42b1f30653d902af9725c8edab9336293c42bd45da1")},
    "vendor_names.v10": {("01eecb850e5fe37a5812679102e6f2b9c8b1fb716d5d4b9e85463f028d0b4202",
                          "fade7dda5f1b69ee7598b71cba491e8ecc829a76315620e7e18317af43159814",
                          "aa289db53910c50897a683f6cccb3786c30b8d7c04fc548d4fe98d8a141794a5",
                          "3e5c4dff32af90096b3ce42b1f30653d902af9725c8edab9336293c42bd45da1")},
    "vendor_names.v9": {("01eecb850e5fe37a5812679102e6f2b9c8b1fb716d5d4b9e85463f028d0b4202",
                         "fade7dda5f1b69ee7598b71cba491e8ecc829a76315620e7e18317af43159814",
                         "01a8f0f34feb6e3fd4b0a8bf935d9eda575550db68b9f0e8c607f8601cbfa06e",
                         "653811ba31fa9ba5b80a207fecc1e0457b1ead037a456a588f0dbfabde0324ad")},
    "vendor_names.v7": {("9682760d41a3e73e642428e77cc760c823d47dbdce6766c1179aa989d546eeae",
                         "cd37b46757925d3febb6fceb9433bf4922aa58c4ec643f91d463e3efdae8df39")},
    "vendor_names.v8": {("d6a9cea4ec4cee1c3ea82d09d6f63d00017f6bec0b9d1b7b1919cb1e711ce063",
                         "b90c375155026bb9e434c669c950da853d7000ae9250e00dd8202b4a2bdde3c8")},
    "vendor_names.v6": {("d7b12c2784541f8e530fa041fd1b1e544ef900b56c030725050c7455d035937a",
                         "a5a0f6c9467ecc19d93f9efa772fd73c7c89408848886434e9215a0df820d15f"),
                        ("ac24db49832e45afbe519f6617576ae71f16f4dcf4464376c2141111be792df3",
                         "a5a0f6c9467ecc19d93f9efa772fd73c7c89408848886434e9215a0df820d15f"),
                        ("0914685d207a539a6ffc2ad38f6475478f44553392e32b1b20a78d3e173a9fcc",
                         "a5a0f6c9467ecc19d93f9efa772fd73c7c89408848886434e9215a0df820d15f"),
                        ("81e4b2a8798d5d327357d22f380ab31e97ffcf7008df8d41b71a4f3adb7d4032",
                         "a5a0f6c9467ecc19d93f9efa772fd73c7c89408848886434e9215a0df820d15f"),
                        ("9b998268fcdd539051e1192e8d1f7d49868039a9d1ac767acbbc7d848e1cf1c6",
                         "a5a0f6c9467ecc19d93f9efa772fd73c7c89408848886434e9215a0df820d15f")},
    "vendor_names.v2": {("46b2c8abeb4b71da732b6935c2e3fd6664bfe2fdd719fed42e8043393ba1fbaf",
                         "31c877ffe04ecab18a6c3f5124396b24c474f7b27b8d2c4005e28b5cc5b28902")},
    "vendor_names.v3": {("004f74a077c47b19e05214a942800859fd4a2031da576ceffdf54bf97cc776c7",
                         "664c6691bcca59998762b98bfde6b456af46dfcd3bfb21fa5d29f0d2565b92a6"),
                        ("ff8d352c3b1fbc83c50db37be50083a6864e8a82cf9026ed1081187fb2a33b8c",
                         "664c6691bcca59998762b98bfde6b456af46dfcd3bfb21fa5d29f0d2565b92a6")},
    "vendor_names.v4": {("2ae01f467be8fbb768bd6c9d900f863ea2dd826e78fecd4f036f7f72d0e30e35",
                         "2e42184648100267108638d6074c63652a899145ef7e1c591e9f6652ac6f9900")},
    "vendor_names.v5": {("0bdca306f9a346a4e64bb5931277b00473f5d4da5b36d16f447b2f0770149dc2",
                         "a5a0f6c9467ecc19d93f9efa772fd73c7c89408848886434e9215a0df820d15f"),
                        # Project-label/address parsing only; vendor core/name
                        # helpers unchanged, retained vendor regression/oracle.
                        ("eae6576270105e11412489ced3849f476e90892f4cfb1dd3689b42dc123fe73a",
                         "a5a0f6c9467ecc19d93f9efa772fd73c7c89408848886434e9215a0df820d15f"),
                        # Exact description/global-project matching changes only;
                        # vendor definitions remain unchanged and regression-bound.
                        ("dab8447006f348c1020e6b8cf03e39b1de47715638b9716974ea114271a872d8",
                         "a5a0f6c9467ecc19d93f9efa772fd73c7c89408848886434e9215a0df820d15f")},
}


_SUPPLIER_EVIDENCE_HASHES = {
    "vendor_names.v13": "a5522fd2d7e6b74ea4fcd5163638360f832bc38153b3512697a08123fe5fa8ef",
    "vendor_names.v12": "e08a233be284679648fbaf38d0db3fd77c5db5f204f44588f0ef623af6906478",
    "vendor_names.v11": "e08a233be284679648fbaf38d0db3fd77c5db5f204f44588f0ef623af6906478",
    "vendor_names.v10": "58ad278ecdccbd0653ff8e7bb3e260870469cd4d9eb253d1e39da47ae6fd15d1",
    "vendor_names.v9": "58ad278ecdccbd0653ff8e7bb3e260870469cd4d9eb253d1e39da47ae6fd15d1",
    "vendor_names.v7": "01a19e27e875f6b9e558516d5725df99fe319a4fb501bf2494c448c4213bbf83",
    "vendor_names.v8": "075028dc31ed93a14dc5c446fdeae174c5f340280ae7680b587237864cf2cf07",
}


_SUPPLIER_EVIDENCE_HASHES["vendor_names.v14"] = _SUPPLIER_EVIDENCE_HASHES["vendor_names.v13"]
_SUPPLIER_EVIDENCE_HASHES["vendor_names.v16"] = _SUPPLIER_EVIDENCE_HASHES["vendor_names.v15"] = _SUPPLIER_EVIDENCE_HASHES["vendor_names.v14"]
_V14_RAMP_EVIDENCE_SHA256 = "837252445efd07b0c4c83c628387abcf018f663f31e50b5e1e46a8e0e353655b"
_V8_RAMP_EVIDENCE_SHA256 = "8072c0420d9f5811b5eb7c709d9b984dbf2131b5f6f884e60434f06a7a4d533f"


_V8_LINKED_SUPPLIER_SHA256 = "79bbe121b592f05bc22db915c1b65d444d17f6944e3648b5e2445106c3028ade"


def require_recognition_runtime_policy():
    import costflow.project_map
    import costflow.services.supplier_identity

    modules = (costflow.project_map, costflow.services.supplier_identity)
    if VENDOR_RECOGNITION_SCHEMA_VERSION in ("vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16"):
        from costflow.services import supplier_person_names, supplier_variants

        modules += (supplier_person_names, supplier_variants)
    hashes = tuple(hashlib.sha256(Path(m.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
                   for m in modules)
    mismatches = []
    if hashes not in _POLICY_MATCHER_HASHES.get(VENDOR_RECOGNITION_SCHEMA_VERSION, ()):
        mismatches.append("actual matcher sources")
    if VENDOR_RECOGNITION_SCHEMA_VERSION in {"vendor_names.v7", "vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16"}:
        from costflow.integrations import source_flow_evidence

        evidence = Path(source_flow_evidence.__file__).read_bytes().replace(b"\r\n", b"\n")
        expected = _SUPPLIER_EVIDENCE_HASHES[VENDOR_RECOGNITION_SCHEMA_VERSION]
        if hashlib.sha256(evidence).hexdigest() != expected:
            mismatches.append("supplier evidence source")
    if VENDOR_RECOGNITION_SCHEMA_VERSION in {"vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16"}:
        from costflow.integrations import ramp_supplier_evidence

        evidence = Path(ramp_supplier_evidence.__file__).read_bytes().replace(b"\r\n", b"\n")
        ramp_hash = (_V14_RAMP_EVIDENCE_SHA256 if VENDOR_RECOGNITION_SCHEMA_VERSION in {"vendor_names.v14", "vendor_names.v15", "vendor_names.v16"}
                     else _V8_RAMP_EVIDENCE_SHA256)
        if hashlib.sha256(evidence).hexdigest() != ramp_hash:
            mismatches.append("Ramp evidence source")
        from . import linked_supplier

        evidence = Path(linked_supplier.__file__).read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(evidence).hexdigest() != _V8_LINKED_SUPPLIER_SHA256:
            mismatches.append("linked supplier source")
    if mismatches:
        raise RuntimeError("recognition policy label does not match the " + ", ".join(mismatches))
    return VENDOR_RECOGNITION_SCHEMA_VERSION


async def advance_scalar_leaf_vendor_binding(cur, *, before, output_revision, guard):
    """Keep an unchanged record-level match bound to a scalar leaf generation.

    Called immediately after a guarded leaf-only edit. Source payee, supplier
    rules and record overrides are not edited here. A stale/missing match must
    still fail; this cannot repair an uncomputed supplier identity.
    """
    from .dependency_scopes import ScopeGuard

    held = getattr(cur.connection, "_costflow_dependency_scope", None)
    record = before["source_key"], before["record_key"]
    if (not isinstance(guard, ScopeGuard) or not held or not held[2]
            or guard.scope.org_id != before["org_id"]
            or not guard.scope.global_write and record not in guard.scope.source_records):
        raise ValueError("scalar vendor binding requires the record write guard")
    await validate_projection_scope(cur, guard)
    await cur.execute("""select resolution.flow_output_revision,resolution.source_batch_id,
        resolution.raw_payee,resolution.effective_match_key,resolution.recognition_schema_version,
        source.source_batch_id as current_batch,coalesce(source.payee,'') as current_payee,
        (select max(case when leaf.row_id=%s then %s else leaf.output_revision end)
         from business_flow_projection_leaf_rows leaf where leaf.org_id=resolution.org_id
           and leaf.source_key=resolution.source_key and leaf.record_key=resolution.record_key
           and leaf.is_leaf=true) as before_revision,
        (select max(leaf.output_revision) from business_flow_projection_leaf_rows leaf
         where leaf.org_id=resolution.org_id and leaf.source_key=resolution.source_key
           and leaf.record_key=resolution.record_key and leaf.is_leaf=true) as after_revision
        from business_vendor_resolution_rows resolution join source_transactions source
          on source.org_id=resolution.org_id and source.source_key=resolution.source_key
          and source.record_key=resolution.record_key and coalesce(source.is_deleted,0)=0
        where resolution.org_id=%s and resolution.source_key=%s and resolution.record_key=%s
        for update of resolution""", (before["row_id"], before["output_revision"], before["org_id"], *record))
    row = await cur.fetchone()
    if (not row or row["flow_output_revision"] != row["before_revision"]
            or row["source_batch_id"] != row["current_batch"]
            or _text(row["raw_payee"]) != _text(row["current_payee"])
            or row["effective_match_key"] is None
            or row["recognition_schema_version"] != VENDOR_RECOGNITION_SCHEMA_VERSION
            or row["after_revision"] != max(row["before_revision"], output_revision)):
        raise ValueError("scalar edit requires a current unchanged record supplier match")
    if row["before_revision"] != row["after_revision"]:
        await cur.execute("""update business_vendor_resolution_rows
            set flow_output_revision=%s,updated_at=now()
            where org_id=%s and source_key=%s and record_key=%s""",
            (row["after_revision"], before["org_id"], *record))


def _vendor_resolution_coverage_sql(*, record_scoped: bool = False) -> str:
    # Count the whole organization for the retained publication protocol, but
    # freshness belongs to the records this operation actually rebuilt. Each
    # selected identity includes its leaves in every project, not just one view.
    record_filter = """where exists (
      select 1 from unnest(%s::text[],%s::text[]) selected(source_key,record_key)
      where selected.source_key=active.source_key and selected.record_key=active.record_key
    )""" if record_scoped else ""
    return f"""
with active_identities as (
  select distinct on (leaf.org_id,leaf.source_key,leaf.record_key)
         leaf.org_id,leaf.source_key,leaf.record_key,
         source.source_batch_id,leaf.output_revision as flow_output_revision
  from business_flow_projection_leaf_rows leaf
  join source_transactions source
    on source.org_id=leaf.org_id and source.source_key=leaf.source_key
   and source.record_key=leaf.record_key
   and coalesce(source.is_deleted,0)=0
  where leaf.org_id=%s and leaf.is_leaf=true
  order by leaf.org_id,leaf.source_key,leaf.record_key,
           leaf.output_revision desc
),
resolution_identity_constraint as (
  select count(*)::integer as constraint_count
  from pg_constraint constraint_row
  where constraint_row.conrelid=
          'business_vendor_resolution_rows'::regclass
    and constraint_row.contype='p'
    and pg_get_constraintdef(constraint_row.oid,true)=
          'PRIMARY KEY (org_id, source_key, record_key)'
)
select (select count(*)::integer from active_identities) as organization_active_identity_count,
       (select count(*)::integer from business_vendor_resolution_rows extra
        where extra.org_id='{ORG_ID}' and not exists (
          select 1 from active_identities active where active.org_id=extra.org_id
            and active.source_key=extra.source_key and active.record_key=extra.record_key
        )) as extra_resolution_count,
       count(*)::integer as active_identity_count,
       count(*) filter (
         where resolution.record_key is not null
           and resolution.source_batch_id is not distinct from active.source_batch_id
           and resolution.flow_output_revision=active.flow_output_revision
           and resolution.effective_match_key is not null
       )::integer as current_resolution_count,
       count(*) filter (
         where resolution.record_key is null
       )::integer as missing_resolution_count,
       case
         when (
           select constraint_count from resolution_identity_constraint
         )=1 then 0
         else 1
       end::integer as duplicate_resolution_count,
       count(*) filter (
         where resolution.record_key is not null
           and resolution.source_batch_id is distinct from active.source_batch_id
       )::integer as stale_batch_count,
       count(*) filter (
         where resolution.record_key is not null
           and resolution.flow_output_revision<>active.flow_output_revision
       )::integer as stale_revision_count,
       count(*) filter (
         where resolution.record_key is not null
           and resolution.effective_match_key is null
       )::integer as missing_match_key_count
from active_identities active
left join business_vendor_resolution_rows resolution
 on resolution.org_id=active.org_id
 and resolution.source_key=active.source_key
 and resolution.record_key=active.record_key
{record_filter}
"""


VENDOR_RESOLUTION_COVERAGE_SQL = _vendor_resolution_coverage_sql()
VENDOR_RESOLUTION_COVERAGE_FIELDS = (
    "active_identity_count",
    "current_resolution_count",
    "missing_resolution_count",
    "duplicate_resolution_count",
    "stale_batch_count",
    "stale_revision_count",
    "missing_match_key_count",
)


async def _require_record_flow_provenance(cur, job, records):
    """Bind each selected record to its completed FLOW work and current leaves.

    A bounded operation has several FLOW generations. Later overlapping work
    may supersede one record without superseding its peers. Neither the global
    head nor an unrelated successful job proves that any selected row is ready.
    The caller holds the existing record/publication guards throughout.
    """
    await cur.execute("""/* vendor_record_flow_provenance */
      with selected(source_key,record_key) as (
        select * from unnest(%s::text[],%s::text[])
      ), selected_leaves as materialized (
        select leaf.* from business_flow_projection_leaf_rows leaf
        join selected using(source_key,record_key) where leaf.org_id=%s and leaf.is_leaf
      ), completed_flow as materialized (
        select flow_job.* from business_compute_jobs flow_job
        join business_flow_projection_outputs output using(output_revision)
        where flow_job.job_type in ('rebuild_split_rows','rebuild_project_resolution')
          and flow_job.status='succeeded' and flow_job.cancel_requested_at is null
          and flow_job.output_revision>0
          and output.source_key=flow_job.source_key
          and output.source_batch_id=flow_job.source_batch_id
          and (flow_job.operation_id=%s or flow_job.output_revision in (
            select output_revision from selected_leaves))
      ), completed_records as materialized (
        select flow_job.operation_id,flow_job.output_revision,selected.source_key,selected.record_key
        from completed_flow flow_job cross join lateral jsonb_array_elements(case
          when jsonb_typeof(flow_job.request_scope->'source_records')='array'
          then flow_job.request_scope->'source_records' else '[]'::jsonb end) scoped
        join selected on selected.source_key=scoped->>'source_key' and selected.record_key=scoped->>'record_key'
        union all
        select flow_job.operation_id,flow_job.output_revision,selected.source_key,selected.record_key
        from completed_flow flow_job join selected
          on flow_job.source_key='' or flow_job.source_key=selected.source_key
        where not (flow_job.request_scope ? 'source_records')
      ), expected as (
        select selected.*,max(flow_job.output_revision) as required_revision
        from selected left join completed_records flow_job
          on flow_job.operation_id=%s and flow_job.source_key=selected.source_key
            and flow_job.record_key=selected.record_key
        group by selected.source_key,selected.record_key
      )
      select expected.source_key,expected.record_key,expected.required_revision,
        source.record_key is not null and coalesce(source.is_deleted,0)=0 as active_source,
        count(leaf.row_id)::integer as leaf_count,
        count(leaf.row_id) filter(where source.record_key is null or coalesce(source.is_deleted,0)<>0
          or leaf.source_batch_id is distinct from source.source_batch_id
          or leaf.output_revision<expected.required_revision)::integer as stale_leaf_count,
        count(leaf.row_id) filter(where not exists (
          select 1 from completed_records flow_job where flow_job.output_revision=leaf.output_revision
            and flow_job.source_key=leaf.source_key and flow_job.record_key=leaf.record_key
        ) and not exists (
          select 1 from business_mutations mutation
          join business_flow_projection_outputs output
            on output.output_revision=leaf.output_revision
          where mutation.entity_type='split_row' and mutation.entity_id=leaf.row_id
            and output.source_key=leaf.source_key and output.source_batch_id=leaf.source_batch_id
            and mutation.authoritative_result->'committed_delta'->>'schema_version'='scalar_edit.v1'
            and mutation.authoritative_result->'committed_delta'->'flow_publication'->>'output_revision'
                =leaf.output_revision::text
            and exists (
              select 1 from jsonb_each(mutation.authoritative_result->'committed_delta'->'projects') project
              where project.value->'upserted_leaves' @> jsonb_build_array(jsonb_build_object(
                'org_id',leaf.org_id,'source_key',leaf.source_key,'record_key',leaf.record_key,
                'row_id',leaf.row_id,'output_revision',leaf.output_revision))
            )
        ))::integer as unproven_leaf_count
      from expected left join source_transactions source
        on source.org_id=%s and source.source_key=expected.source_key and source.record_key=expected.record_key
      left join selected_leaves leaf
        on leaf.source_key=expected.source_key and leaf.record_key=expected.record_key
      group by expected.source_key,expected.record_key,expected.required_revision,source.record_key,source.is_deleted
      order by expected.source_key,expected.record_key""",
      ([record[0] for record in records], [record[1] for record in records], ORG_ID,
       _text(job.get('operation_id')), _text(job.get('operation_id')), ORG_ID))
    rows = [dict(row) for row in await cur.fetchall()]
    if ({(row['source_key'], row['record_key']) for row in rows} != set(records)
            or any(int(row.get('required_revision') or 0) <= 0 for row in rows)):
        raise RuntimeError("vendor resolution requires this operation's persisted flow projection for every selected record")
    stale = sum(int(row['stale_leaf_count']) for row in rows)
    if stale and job.get("lease_token") and job.get("job_type") == VENDOR_RESOLUTION_JOB_TYPE:
        # Another native page or snapshot can commit after this operation's
        # split job. Wait only for a live writer of the affected record, and
        # repeat *all* provenance checks on the next claim.
        from .compute_projection_jobs import _compute_job_live_owner_sql
        from .project_publication_inputs import ProjectPublicationInputsChanged

        waiting = [r for r in rows if r["stale_leaf_count"]]
        await cur.execute(f"""select exists (
            select 1 from business_compute_jobs pending
            join unnest(%s::text[], %s::text[]) stale(source_key,record_key)
              on pending.source_key=stale.source_key
            join source_transactions source on source.org_id=%s
              and (source.source_key,source.record_key)=(stale.source_key,stale.record_key)
            where pending.job_type='rebuild_split_rows' and pending.operation_id<>%s
              and pending.source_batch_id=source.source_batch_id
              and pending.request_scope->'source_records' @> jsonb_build_array(to_jsonb(stale))
              and {_compute_job_live_owner_sql("pending")}
        ) as awaiting_split""",
            ([r["source_key"] for r in waiting], [r["record_key"] for r in waiting], ORG_ID, job["operation_id"]))
        if (await cur.fetchone())["awaiting_split"]:
            raise ProjectPublicationInputsChanged("vendor resolution awaits newer source leaves")
    missing_proof = [r for r in rows if r["unproven_leaf_count"]]
    if missing_proof and not stale:
        from .flow_attribution_provenance import proven_vendor_input_corrections

        corrected = await proven_vendor_input_corrections(cur, missing_proof, ORG_ID)
        missing_proof = [r for r in missing_proof if (r["source_key"], r["record_key"]) not in corrected]
    unproven = sum(int(row["unproven_leaf_count"]) for row in missing_proof)
    if stale or unproven:
        raise RuntimeError("vendor resolution requires current proven flow leaves for every selected record "
                           f"(stale={stale}, unproven={unproven})")
    missing = tuple((row['source_key'], row['record_key']) for row in rows
                    if row['active_source'] and not row['leaf_count'])
    if missing:
        from .empty_flow_coverage import proven_empty_sources
        from .project_analysis_outputs import _build_with_transaction_reader

        empty = await _build_with_transaction_reader(cur, lambda fetchall:
            proven_empty_sources(fetchall, org_id=ORG_ID, source_records=missing))
        if set(empty) != set(missing):
            raise RuntimeError("vendor resolution requires current complete persisted flow coverage")
    return max(row['required_revision'] for row in rows)


def validate_vendor_resolution_coverage(row: dict[str, Any]) -> dict[str, int]:
    """Require exact current resolution coverage for every active flow identity."""
    counts = {
        key: int(row[key]) if key in row and row[key] is not None else -1
        for key in VENDOR_RESOLUTION_COVERAGE_FIELDS
    }
    if (
        counts["active_identity_count"] < 0
        or counts["current_resolution_count"] != counts["active_identity_count"]
        or any(
            counts[key] != 0
            for key in (
                "missing_resolution_count",
                "duplicate_resolution_count",
                "stale_batch_count",
                "stale_revision_count",
                "missing_match_key_count",
            )
        )
    ):
        raise RuntimeError(
            "vendor resolution coverage is incomplete "
            f"(active={counts['active_identity_count']}, "
            f"current={counts['current_resolution_count']}, "
            f"missing={counts['missing_resolution_count']}, "
            f"duplicate={counts['duplicate_resolution_count']}, "
            f"stale_batch={counts['stale_batch_count']}, "
            f"stale_revision={counts['stale_revision_count']}, "
            f"missing_key={counts['missing_match_key_count']})"
        )
    return counts


@dataclass(frozen=True)
class VendorResolutionResult:
    output_revision: int
    row_count: int
    flow_output_revision: int


@dataclass(frozen=True)
class SupplierRollupResult:
    output_revision: int
    row_count: int
    vendor_resolution_revision: int
    leaf_output_revision: int


@dataclass(frozen=True)
class _ResolvedVendor:
    source_key: str
    record_key: str
    record_id: int
    raw_payee: str
    vendor_id: str
    vendor_number: str
    vendor_name: str
    state: str
    method: str
    score: float
    is_user_override: bool
    source_batch_id: str
    flow_output_revision: int


@dataclass
class _SupplierRollupRow:
    project_id: str
    group_key: str
    section: str
    vendor_id: str
    vendor_number: str
    vendor_name: str
    vendor_scope_of_work: str
    is_master: bool
    is_unmatched: bool
    flow_count: int = 0
    split_amount: Decimal = Decimal("0")
    leaf_output_revision: int = 0


async def vendor_supplier_replay(cur: Any, *, job_id: str, job_type: str):
    """Read an immutable typed output without advancing input dependency versions."""
    if job_type == VENDOR_RESOLUTION_JOB_TYPE:
        await cur.execute("""select output_revision,row_count,flow_output_revision
            from business_vendor_resolution_outputs where job_id=%s""", (job_id,))
        row = await cur.fetchone()
        return None if row is None else VendorResolutionResult(
            int(row.get("output_revision") or 0), int(row.get("row_count") or 0),
            int(row.get("flow_output_revision") or 0))
    if job_type == SUPPLIER_ROLLUP_JOB_TYPE:
        await cur.execute("""select output_revision,row_count,vendor_resolution_revision,leaf_output_revision
            from business_supplier_rollup_outputs where job_id=%s""", (job_id,))
        row = await cur.fetchone()
        return None if row is None else SupplierRollupResult(
            int(row.get("output_revision") or 0), int(row.get("row_count") or 0),
            int(row.get("vendor_resolution_revision") or 0), int(row.get("leaf_output_revision") or 0))
    return None


async def _require_current_vendor_repair_flow(cur: Any, job: dict[str, Any]) -> None:
    """Reuse FLOW only for a fenced master repair with no FLOW prerequisite."""
    request = job.get("request_scope") or {}
    records = source_record_scope(job)
    scoped = request.get("scope_version") == 2 and request.get("vendor_input_repair") is True and bool(records)
    guard_scope = job["_dependency_guard"].scope
    if not guard_scope.global_write and not (scoped and set(records) <= set(guard_scope.source_records)):
        raise RuntimeError("vendor repair requires the organization input guard or a verified exact record guard")
    record_filter = (" and (source_key,record_key) in (select * from unnest(%s::text[],%s::text[]))"
                     if scoped else "")
    record_params = ([key for key, _ in records], [key for _, key in records]) if scoped else ()
    await cur.execute(
        f"""with active_source as (
          select source_key,record_key,source_batch_id from source_transactions
          where org_id=%s and coalesce(is_deleted,0)=0 {record_filter}
        ), leaf_rows as (
          select source_key,record_key,source_batch_id from business_flow_projection_leaf_rows
          where org_id=%s and is_leaf=true {record_filter}
        )
        select count(*) filter(where leaf.record_key is null) as missing_leaf_count,
          count(*) filter(where source.record_key is null) as extra_leaf_count,
          count(*) filter(where source.record_key is not null and leaf.record_key is not null
            and leaf.source_batch_id is distinct from source.source_batch_id) as stale_leaf_count,
          exists(select 1 from business_compute_jobs where operation_id=%s
            and job_type in ('rebuild_split_rows','rebuild_project_resolution')) as requires_operation_flow
        from active_source source full join leaf_rows leaf using(source_key,record_key)""",
        (ORG_ID, *record_params, ORG_ID, *record_params, _text(job.get("operation_id"))),
    )
    coverage = dict(await cur.fetchone() or {})
    if coverage.get("requires_operation_flow") is not False:
        raise RuntimeError("vendor resolution requires this operation's persisted flow projection")
    counts = {key: int(coverage.get(key, -1)) for key in
              ("missing_leaf_count", "extra_leaf_count", "stale_leaf_count")}
    if counts["missing_leaf_count"] > 0:
        from .empty_flow_coverage import proven_empty_sources
        from .project_analysis_outputs import _build_with_transaction_reader

        empty_sources = await _build_with_transaction_reader(cur, lambda fetchall:
            proven_empty_sources(fetchall, org_id=ORG_ID, source_records=records if scoped else None))
        counts["missing_leaf_count"] -= len(empty_sources)
    if any(count != 0 for count in counts.values()):
        raise RuntimeError(
            "vendor repair requires current complete persisted flow coverage "
            f"(missing={counts['missing_leaf_count']}, extra={counts['extra_leaf_count']}, "
            f"stale={counts['stale_leaf_count']})"
        )


async def rebuild_vendor_resolution(
    cur: Any,
    job: dict[str, Any],
) -> VendorResolutionResult:
    """Resolve each current projected flow against the active vendor master."""
    job_id = _text(job.get("job_id"))
    replay = await vendor_supplier_replay(cur, job_id=job_id, job_type=VENDOR_RESOLUTION_JOB_TYPE)
    if replay is not None:
        return replay
    scope = job.get("request_scope") or {}
    if scope.get("recognition_policy_upgrade") or scope.get("recognition_compensates_job_id"):
        require_recognition_runtime_policy()
        await _require_policy_job(cur, job)
    guard = await lock_projection_scope(cur, job)
    if scope.get("supplier_coverage_check") is True:
        from .vendor_repair_publication import verify_repaired_supplier_coverage
        return await verify_repaired_supplier_coverage(cur, job, guard)
    operation_id = _text(job.get("operation_id"))
    source_key = _text(job.get("source_key"))
    source_batch_id = _text(job.get("source_batch_id"))
    source_records = source_record_scope(job)
    repairing_stale_scope = source_records == ()
    if scope.get("recognition_compensates_job_id"):
        return await _compensate_recognition_policy(cur, job, guard)
    await checkpoint_job(job, stage="vendor_resolution", current=0, total=1)
    replay = await vendor_supplier_replay(cur, job_id=job_id, job_type=VENDOR_RESOLUTION_JOB_TYPE)
    if replay is not None:
        return replay

    from .supplier_master import lock_supplier_master

    required_flow_revision = 0
    policy_only = scope.get("recognition_policy_upgrade") is True
    policy_before = None
    if policy_only:
        await _require_policy_job(cur, job)
        if (not scope.get("bootstrap") or not guard.scope.global_write or source_key or source_batch_id
                or source_records not in (None, ())):
            raise RuntimeError("recognition policy upgrade requires the existing global repair scope")
        await _require_current_vendor_repair_flow(cur, job)
        await cur.execute("select distinct recognition_schema_version from business_vendor_resolution_rows "
                          "where org_id=%s", (ORG_ID,))
        policies = [r["recognition_schema_version"] for r in await cur.fetchall()]
        if len(policies) != 1 or not policies[0] or policies[0] == VENDOR_RECOGNITION_SCHEMA_VERSION:
            raise RuntimeError("recognition policy upgrade requires one recoverable previous policy")
        policy_before = await _recognition_policy_inputs(cur)
        source_records, repairing_stale_scope = (), True
    recognition_upgrade = False
    if scope.get("bootstrap"):
        await cur.execute("""select exists(select 1 from business_flow_projection_leaf_rows leaf
            left join business_vendor_resolution_rows resolution on resolution.org_id=leaf.org_id
              and resolution.source_key=leaf.source_key and resolution.record_key=leaf.record_key
            where leaf.org_id=%s and leaf.is_leaf
              and resolution.recognition_schema_version is distinct from %s) as needed""",
                          (ORG_ID, VENDOR_RECOGNITION_SCHEMA_VERSION))
        recognition_upgrade = bool((await cur.fetchone() or {}).get("needed"))
    if scope.get("bootstrap") and recognition_upgrade and not policy_only:
        await cur.execute("select 1 from business_vendor_resolution_rows where org_id=%s "
            "and recognition_schema_version not in ('',%s) limit 1", (ORG_ID, VENDOR_RECOGNITION_SCHEMA_VERSION))
        if await cur.fetchone():
            raise RuntimeError("recognition policy upgrade requires its audited policy-only job")
    maintain_master = not policy_only and bool(source_batch_id or recognition_upgrade or source_records is None)
    if maintain_master:
        await lock_supplier_master(cur)
    if not policy_only and (source_batch_id or recognition_upgrade):
        from .supplier_master import supplement_refresh_suppliers

        await supplement_refresh_suppliers(cur, job, source_key=source_key)
    record_flow_proven = False
    if source_records and not scope.get("vendor_input_repair"):
        if source_batch_id and scope.get("source_contract_followup_v1"):
            from .flow_attribution_provenance import project_import_successors

            covered = await project_import_successors(cur, job, source_records, ORG_ID)
            if covered:
                source_records = tuple(pair for pair in source_records if pair not in covered)
                required_flow_revision = max(covered.values())
        if source_records:
            required_flow_revision = max(required_flow_revision, await _require_record_flow_provenance(cur, job, source_records))
        record_flow_proven = True
    elif source_records is not None:
        await cur.execute(
            """
            select output_revision
            from business_compute_jobs
            where operation_id=%s
              and job_type in ('rebuild_split_rows','rebuild_project_resolution')
              and status='succeeded' and output_revision is not null
            order by finished_at desc,job_id
            limit 1
            """,
            (operation_id,),
        )
        flow_output = await cur.fetchone()
        if flow_output is None:
            scoped_repair = scope.get("scope_version") == 2 and scope.get("vendor_input_repair") is True
            if source_batch_id or (source_records and not scoped_repair):
                raise RuntimeError(
                    "vendor resolution requires this operation's persisted flow projection"
                )
            # An unchanged refresh can restore shared vendor inputs without a
            # source/FLOW job. Keep the global stale-record repair, but never
            # combine newly imported source values with unconsumed old leaves.
            await _require_current_vendor_repair_flow(cur, job)
        else:
            required_flow_revision = int(flow_output.get("output_revision") or 0)
    elif source_batch_id:
        await cur.execute(
            """
            select output_revision
            from business_flow_projection_outputs
            where source_key=%s and source_batch_id=%s
            order by output_revision desc
            limit 1
            """,
            (source_key, source_batch_id),
        )
        flow_output = await cur.fetchone()
        if flow_output is None:
            raise RuntimeError("vendor resolution requires the matching persisted leaf projection")
        required_flow_revision = int(flow_output.get("output_revision") or 0)

    # An ordinary batch fully covered by a newer directory import has no
    # remaining records. It must never enter the organization-wide repair.
    if repairing_stale_scope:
        if not policy_only:
            await cur.execute(
            """delete from business_vendor_resolution_rows resolution
            where resolution.org_id=%s
              and not exists (
                select 1
                from business_flow_projection_leaf_rows leaf
                join source_transactions source
                  on source.source_key=leaf.source_key
                 and source.record_key=leaf.record_key
                 and coalesce(source.is_deleted,0)=0
                where leaf.org_id=resolution.org_id
                  and leaf.source_key=resolution.source_key
                  and leaf.record_key=resolution.record_key
                  and leaf.is_leaf=true
              )""",
                (ORG_ID,),
            )
        await cur.execute(
            """with active_identities as (
              select distinct on (leaf.org_id,leaf.source_key,leaf.record_key)
                     leaf.org_id,leaf.source_key,leaf.record_key,
                     source.source_batch_id,
                     leaf.output_revision as flow_output_revision
              from business_flow_projection_leaf_rows leaf
              join source_transactions source
                on source.source_key=leaf.source_key
               and source.record_key=leaf.record_key
               and coalesce(source.is_deleted,0)=0
              where leaf.org_id=%s and leaf.is_leaf=true
              order by leaf.org_id,leaf.source_key,leaf.record_key,
                       leaf.output_revision desc
            )
            select active.source_key,active.record_key
            from active_identities active
            left join business_vendor_resolution_rows resolution
              on resolution.org_id=active.org_id
             and resolution.source_key=active.source_key
             and resolution.record_key=active.record_key
            where resolution.record_key is null
               or resolution.source_batch_id is distinct from active.source_batch_id
               or resolution.flow_output_revision is distinct from active.flow_output_revision
               or resolution.effective_match_key is null
               or resolution.recognition_schema_version is distinct from %s
            order by active.source_key,active.record_key""",
            (ORG_ID, VENDOR_RECOGNITION_SCHEMA_VERSION),
        )
        source_records = tuple(
            (_text(row.get("source_key")), _text(row.get("record_key")))
            for row in await cur.fetchall()
        )

    before_rows = await _recognition_policy_rows(cur, source_records) if policy_only else []
    if policy_only and len(before_rows) != len(source_records):
        raise RuntimeError("recognition policy upgrade cannot create a missing vendor identity")

    resolved_rows: list[_ResolvedVendor] = []
    if source_records != ():
        from .supplier_scope_codes import refresh_automatic_supplier_codes

        if maintain_master:
            await refresh_automatic_supplier_codes(cur, job)
        masters = await _active_vendor_masters(cur)
        master_by_id = {_text(row.get("vendor_id")): row for row in masters}
        from costflow.services.supplier_identity import supplier_resolver

        resolver = (supplier_resolver(masters, prefer_standard=True)
                    if VENDOR_RECOGNITION_SCHEMA_VERSION in {"vendor_names.v3", "vendor_names.v4", "vendor_names.v5", "vendor_names.v6", "vendor_names.v7", "vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16"}
                    else supplier_resolver(masters))
        source_rows = await _projected_source_rows(
            cur,
            source_key=source_key,
            source_records=source_records,
        )
        record_ids = [record_id_for_key(_text(row.get("record_key"))) for row in source_rows]
        overrides = await _vendor_overrides(cur, record_ids=record_ids)

        resolved_rows: list[_ResolvedVendor] = []
        source_total = max(1, len(source_rows))
        for index, row in enumerate(source_rows, start=1):
            resolved_rows.append(
                _resolve_row(
                    row,
                    resolver=resolver,
                    master_by_id=master_by_id,
                    overrides=overrides,
                )
            )
            if index % 100 == 0 or index == len(source_rows):
                await checkpoint_job(
                    job,
                    stage="resolve_vendors",
                    current=index,
                    total=source_total,
                )

    await validate_projection_scope(cur, job["_dependency_guard"])
    await cur.execute(
        """
        insert into business_projection_revisions(projection_key,revision,updated_at)
        values(%s,0,now()) on conflict(projection_key) do nothing
        """,
        (VENDOR_RESOLUTION_KEY,),
    )
    await cur.execute(
        """
        select revision from business_projection_revisions
        where projection_key=%s for update
        """,
        (VENDOR_RESOLUTION_KEY,),
    )
    current = await cur.fetchone()
    output_revision = int((current or {}).get("revision") or 0) + 1

    if (VENDOR_RECOGNITION_SCHEMA_VERSION in {"vendor_names.v7", "vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16"} and
            any(not row.vendor_id and not row.is_user_override and row.vendor_name for row in resolved_rows)):
        retained = []
        if not policy_only and (source_key or source_records is not None):
            # Serialize incremental caption choices with the vendor revision.
            # Full rebuilds choose from the original evidence in this batch.
            await cur.execute("""select distinct recognized_vendor_name from business_vendor_resolution_rows
                where org_id=%s and recognition_schema_version=%s and not is_user_override
                  and coalesce(recognized_vendor_id,'')='' and recognized_vendor_name<>''""",
                (ORG_ID, VENDOR_RECOGNITION_SCHEMA_VERSION))
            retained = [r["recognized_vendor_name"] for r in await cur.fetchall()]
        resolved_rows = _unlisted_captions(resolved_rows, retained)

    if source_records == ():
        await cur.execute(
            "select count(*) as row_count from business_vendor_resolution_rows where org_id=%s",
            (ORG_ID,),
        )
        identity = await cur.fetchone() or {}
        row_count = int(identity.get("row_count") or 0)
        await cur.execute(VENDOR_RESOLUTION_COVERAGE_SQL, (ORG_ID,))
        coverage = validate_vendor_resolution_coverage(dict(await cur.fetchone() or {}))
        if row_count != coverage["active_identity_count"]:
            raise RuntimeError(
                "vendor resolution published extra identities "
                f"(rows={row_count}, active={coverage['active_identity_count']})"
            )
        await _persist_vendor_resolution_output(
            cur,
            output_revision=output_revision,
            job_id=job_id,
            source_key=source_key,
            source_batch_id=source_batch_id,
            row_count=row_count,
            flow_output_revision=required_flow_revision,
        )
        await _publish_resolved_leaf_difference(cur, job, guard, source_key=source_key,
                                                source_records=source_records, repairing=repairing_stale_scope)
        return VendorResolutionResult(
            output_revision=output_revision,
            row_count=row_count,
            flow_output_revision=required_flow_revision,
        )

    if source_records is not None:
        source_keys = [item[0] for item in source_records]
        record_keys = [item[1] for item in source_records]
        await cur.execute(
            """with scoped(source_key,record_key) as (
              select * from unnest(%s::text[], %s::text[])
            )
            delete from business_vendor_resolution_rows target
            using scoped
            where target.org_id=%s
              and target.source_key=scoped.source_key
              and target.record_key=scoped.record_key""",
            (source_keys, record_keys, ORG_ID),
        )
    elif source_key:
        await cur.execute(
            "delete from business_vendor_resolution_rows where org_id=%s and source_key=%s",
            (ORG_ID, source_key),
        )
    else:
        await cur.execute(
            "delete from business_vendor_resolution_rows where org_id=%s",
            (ORG_ID,),
        )

    total_rows = max(1, len(resolved_rows))
    for start in range(0, len(resolved_rows), 100):
        batch = resolved_rows[start : start + 100]
        await _insert_vendor_resolution_rows(
            cur,
            batch,
            output_revision=output_revision,
        )
        await checkpoint_job(
            job,
            stage="vendor_resolution",
            current=start + len(batch),
            total=total_rows,
        )

    flow_output_revision = max(
        [required_flow_revision, *(row.flow_output_revision for row in resolved_rows)],
        default=0,
    )
    if (
        required_flow_revision
        and not record_flow_proven
        and not repairing_stale_scope
        and any(row.flow_output_revision != required_flow_revision for row in resolved_rows)
    ):
        raise RuntimeError("vendor resolution observed mixed flow revisions in one operation")
    # Output heads advance independently. Unchanged rows keep their actual
    # generation and physical tuple; coverage below verifies their source and
    # flow inputs instead of forcing every row to carry the head's revision.
    await cur.execute(
        "select count(*) as row_count from business_vendor_resolution_rows where org_id=%s",
        (ORG_ID,),
    )
    identity = await cur.fetchone() or {}
    row_count = int(identity.get("row_count") or 0)
    # A source batch can supplement the vendor directory while projecting only
    # its own proven FLOW records. Other batches publish their own generations.
    record_scoped_coverage = bool(
        source_records and (job.get("project_ids") or record_flow_proven) and not repairing_stale_scope
        and (not maintain_master or (
            source_batch_id and record_flow_proven and scope.get("scope_version") == 2
            and scope.get("scope_kind") == "records"
        ))
        and not scope.get("bootstrap")
        and scope.get("mutation_entity_type") not in {
            "project_master", "project_mapping", "vendor_master", "cost_code_dict",
        }
    )
    # A candidate-changing amount edit may hold the organization dependency
    # lock while still rebuilding only its exact persisted record set.
    coverage_params = (ORG_ID, [item[0] for item in source_records], [item[1] for item in source_records]) \
        if record_scoped_coverage else (ORG_ID,)
    await cur.execute(_vendor_resolution_coverage_sql(record_scoped=record_scoped_coverage), coverage_params)
    coverage_row = dict(await cur.fetchone() or {})
    coverage = validate_vendor_resolution_coverage(coverage_row)
    organization_active_count = int(coverage_row.get("organization_active_identity_count", -1)) \
        if record_scoped_coverage else coverage["active_identity_count"]
    extra_count = int(coverage_row.get("extra_resolution_count", -1))
    if (record_scoped_coverage and (extra_count != 0 or row_count > organization_active_count)
            or not record_scoped_coverage and row_count != organization_active_count):
        raise RuntimeError(
            "vendor resolution published extra identities "
            f"(rows={row_count}, active={organization_active_count})"
        )
    await _persist_vendor_resolution_output(
        cur,
        output_revision=output_revision,
        job_id=job_id,
        source_key=source_key,
        source_batch_id=source_batch_id,
        row_count=row_count,
        flow_output_revision=flow_output_revision,
    )
    await _publish_resolved_leaf_difference(cur, job, guard, source_key=source_key,
                                            source_records=source_records, repairing=repairing_stale_scope)
    if policy_only:
        if policy_before != await _recognition_policy_inputs(cur):
            raise RuntimeError("recognition policy upgrade changed protected inputs or supplier masters")
        after_rows = await _recognition_policy_rows(cur, source_records)
        await _save_recognition_policy_effects(cur, job, before_rows, after_rows,
            inputs=policy_before, before_revision=output_revision - 1, after_revision=output_revision)
    return VendorResolutionResult(
        output_revision=output_revision,
        row_count=row_count,
        flow_output_revision=flow_output_revision,
    )


async def _require_policy_job(cur, job):
    """Policy maintenance is internal durable work, never a caller-supplied row patch."""
    await cur.execute("select job.operation_id,job.job_type,job.status,job.request_scope,"
        "origin.user_id,origin.actor_session_id from business_compute_jobs job "
        "join business_mutations origin on origin.audit_id=job.audit_id and origin.operation_id=job.operation_id "
        "where job.job_id=%s",
                      (_text(job.get("job_id")),))
    row = await cur.fetchone()
    if (not row or row["operation_id"] != job.get("operation_id")
            or row["job_type"] != VENDOR_RESOLUTION_JOB_TYPE or row["status"] != "running"
            or row["request_scope"] != job.get("request_scope")):
        raise RuntimeError("recognition policy work requires its claimed persisted job")
    job["_recognition_policy_actor"] = (row["user_id"], row["actor_session_id"])


async def _recognition_policy_inputs(cur):
    from psycopg import sql

    hashes = {}
    for table in ("source_transactions", "cloud_vendor_master", "business_flow_projection_leaf_rows",
                  "cell_state", "split_rows"):
        await cur.execute(sql.SQL("select count(*) as rows,md5(coalesce(string_agg(md5(to_jsonb(t)::text),'' "
            "order by md5(to_jsonb(t)::text)),'')) as hash from {} t where org_id=%s").format(
                sql.Identifier(table)), (ORG_ID,))
        hashes[table] = dict(await cur.fetchone())
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


async def _recognition_policy_rows(cur, records):
    if not records:
        return []
    await cur.execute("""select to_jsonb(r)-array['created_at','updated_at'] as state
        from business_vendor_resolution_rows r where org_id=%s
        and (source_key,record_key) in(select * from unnest(%s::text[],%s::text[]))
        order by source_key,record_key""", (ORG_ID, [r[0] for r in records], [r[1] for r in records]))
    return [row["state"] for row in await cur.fetchall()]


async def _policy_audit(cur, job, suffix, payload, before, after):
    from psycopg.types.json import Jsonb

    key = f"vendor-policy:{job['job_id']}:{suffix}"
    actor, session = job["_recognition_policy_actor"]
    await cur.execute("""insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,
        entity_key,client_mutation_id,actor_session_id,idempotency_key,operation,entity_type,entity_id,
        base_revision,revision,payload,impact,authoritative_result,expected_revision,revision_scope,field_key)
        values(%s,%s,%s,%s,%s,%s,%s,%s,'recognition_policy',
        'vendor_resolution',%s,%s,%s,%s,'{}'::jsonb,'{}'::jsonb,%s,'collection','')""",
        (uuid.uuid5(uuid.NAMESPACE_URL, key).hex, job["operation_id"], _text(job.get("diagnostics_id")),
         actor, key, key, session, key, job["job_id"], before, after, Jsonb(payload), before))


async def _save_recognition_policy_effects(cur, job, before_rows, after_rows, *, inputs,
                                           before_revision, after_revision):
    if len(before_rows) != len(after_rows):
        raise RuntimeError("recognition policy identity set changed")
    effects = []
    for before, after in zip(before_rows, after_rows, strict=True):
        if (before["source_key"], before["record_key"]) != (after["source_key"], after["record_key"]):
            raise RuntimeError("recognition policy identity changed")
        if before != after:
            effects.append({"before": before, "after": after})
    versions = sorted({r["recognition_schema_version"] for r in before_rows})
    if len(versions) != 1 or not versions[0]:
        raise RuntimeError("recognition policy upgrade requires one recoverable previous policy")
    await _policy_audit(cur, job, "manifest", {"kind": "upgrade", "inputs": inputs,
        "before_policy": versions[0], "after_policy": VENDOR_RECOGNITION_SCHEMA_VERSION,
        "before_revision": before_revision, "after_revision": after_revision, "effect_count": len(effects)},
        before_revision, after_revision)
    for start in range(0, len(effects), 100):
        await _policy_audit(cur, job, f"effects:{start:08d}", {"effects": effects[start:start + 100]},
                            before_revision, after_revision)


async def _compensate_recognition_policy(cur, job, guard):
    """Restore exact effects only under the verified previous-policy runtime.

    No HTTP/CLI entry is added here. A rollback package must retain this helper
    with the previous matcher and policy version before its worker is resumed.
    Derived revisions advance; existing source, manual and master inputs never rewind.
    """
    await _require_policy_job(cur, job)
    target = _text(job["request_scope"]["recognition_compensates_job_id"])
    if not guard.scope.global_write or source_record_scope(job) not in (None, ()):
        raise RuntimeError("recognition compensation requires the global repair guard")
    await cur.execute("select payload from business_mutations where entity_key=%s and operation='recognition_policy'",
                      (f"vendor-policy:{target}:manifest",))
    manifest = await cur.fetchone()
    if not manifest or manifest["payload"].get("kind") != "upgrade":
        raise RuntimeError("recognition compensation has no committed upgrade evidence")
    manifest = manifest["payload"]
    if VENDOR_RECOGNITION_SCHEMA_VERSION != manifest["before_policy"]:
        raise RuntimeError("recognition compensation requires the previous policy runtime")
    await cur.execute("select 1 from business_mutations where operation='recognition_policy' "
                      "and payload->>'compensates_job_id'=%s limit 1", (target,))
    if await cur.fetchone():
        raise RuntimeError("recognition upgrade was already compensated by a different job")
    await cur.execute("select 1 from business_compute_jobs where operation_id<>%s and job_type=any(%s::text[]) "
        "and (status in ('queued','leased','running') or (status='failed' and attempts<max_attempts)) limit 1",
        (job["operation_id"], [VENDOR_RESOLUTION_JOB_TYPE, SUPPLIER_ROLLUP_JOB_TYPE, "recalculate_project_rollups"]))
    if await cur.fetchone():
        raise RuntimeError("recognition compensation requires other dependent work to finish")
    if manifest["inputs"] != await _recognition_policy_inputs(cur):
        raise RuntimeError("recognition compensation conflict: protected inputs changed")
    await cur.execute("select payload from business_mutations where operation='recognition_policy' and entity_id=%s "
                      "and entity_key<>%s order by entity_key", (target, f"vendor-policy:{target}:manifest"))
    effects = [effect for row in await cur.fetchall() for effect in row["payload"].get("effects", [])]
    if len(effects) != manifest["effect_count"]:
        raise RuntimeError("recognition compensation effect evidence is incomplete")
    records = tuple((e["after"]["source_key"], e["after"]["record_key"]) for e in effects)
    if await _recognition_policy_rows(cur, records) != [e["after"] for e in effects]:
        raise RuntimeError("recognition compensation conflict: matching changed")
    await _require_current_vendor_repair_flow(cur, job)
    await cur.execute("select revision from business_projection_revisions where projection_key=%s for update",
                      (VENDOR_RESOLUTION_KEY,))
    previous = (await cur.fetchone())["revision"]
    if previous != manifest["after_revision"]:
        raise RuntimeError("recognition compensation conflict: vendor head changed")
    revision = previous + 1
    from psycopg.types.json import Jsonb

    await cur.execute("delete from business_vendor_resolution_rows where org_id=%s "
        "and(source_key,record_key) in(select * from unnest(%s::text[],%s::text[]))",
        (ORG_ID, [r[0] for r in records], [r[1] for r in records]))
    await cur.execute("""insert into business_vendor_resolution_rows
        select (jsonb_populate_record(null::business_vendor_resolution_rows,
          value || jsonb_build_object('output_revision',%s,'created_at',clock_timestamp(),
                                     'updated_at',clock_timestamp()))).*
        from jsonb_array_elements(%s::jsonb)""", (revision, Jsonb([e["before"] for e in effects])))
    await validate_projection_scope(cur, guard)
    await cur.execute(VENDOR_RESOLUTION_COVERAGE_SQL, (ORG_ID,))
    coverage = validate_vendor_resolution_coverage(dict(await cur.fetchone()))
    flow_revision = max((e["before"]["flow_output_revision"] for e in effects), default=0)
    await _persist_vendor_resolution_output(cur, output_revision=revision, job_id=job["job_id"],
        source_key="", source_batch_id="", row_count=coverage["active_identity_count"],
        flow_output_revision=flow_revision)
    await _publish_resolved_leaf_difference(cur, job, guard, source_key="", source_records=None, repairing=True)
    await _policy_audit(cur, job, "manifest", {"kind": "compensation", "compensates_job_id": target,
        "restored_policy": VENDOR_RECOGNITION_SCHEMA_VERSION, "effect_count": len(effects),
        "before_revision": previous, "after_revision": revision}, previous, revision)
    return VendorResolutionResult(revision, coverage["active_identity_count"], flow_revision)


async def authorize_recognition_compensation(cur, user):
    """Reuse the current API identity and existing vendor-import permission."""
    from costflow.services.permission_contract import ACTION_IMPORT_VENDOR_MASTER, ADMIN_ROLES

    from .edit_history_mutations import TransactionPermissions
    from .permissions import check_business_permission
    from .repository import MutationRejected

    if user.org_id != ORG_ID or user.role not in ADMIN_ROLES or user.force_password_change:
        raise MutationRejected(403, "recognition_compensation_denied", "administrator authority is required")
    decision = await check_business_permission(TransactionPermissions(cur, user.org_id), user,
        action=ACTION_IMPORT_VENDOR_MASTER, project_ids=[])
    if not decision.allowed:
        raise MutationRejected(403, "recognition_compensation_denied", decision.reason)


async def prepare_recognition_compensation(cur, *, target, expected_revision):
    """Plan internal scopes from committed evidence, never from request scope flags."""
    from .dependency_scopes import lock_global_scope
    from .repository import MutationRejected

    if (not isinstance(target, str) or not target or type(expected_revision) is not int
            or expected_revision < 1):
        raise MutationRejected(400, "invalid_recognition_compensation", "target and expected revision are required")
    await lock_global_scope(cur)
    require_recognition_runtime_policy()
    await cur.execute("select payload from business_mutations where entity_key=%s and operation='recognition_policy'",
                      (f"vendor-policy:{target}:manifest",))
    row = await cur.fetchone()
    manifest = row["payload"] if row else {}
    await cur.execute("select revision from business_projection_revisions where projection_key=%s for update",
                      (VENDOR_RESOLUTION_KEY,))
    head = await cur.fetchone()
    if (manifest.get("kind") != "upgrade" or not head or head["revision"] != expected_revision
            or manifest.get("after_revision") != expected_revision
            or manifest.get("after_policy") != VENDOR_RECOGNITION_SCHEMA_VERSION
            or manifest.get("inputs") != await _recognition_policy_inputs(cur)):
        raise MutationRejected(409, "recognition_compensation_conflict", "upgrade or protected inputs changed")
    return {"bootstrap": True, "recognition_compensates_job_id": target,
            "recognition_runtime_policy": manifest["before_policy"]}


async def _queue_scoped_source_contract_attribution(cur, job, guard, *, source_key, source_records):
    """One existing contract job, for exactly this ordinary import's changed records."""
    from .dependency_scopes import validate_projection_scope
    from .file_imports import _queue_jobs
    from .impact import ImpactGraph

    request = job.get("request_scope") or {}
    if not job.get("source_batch_id") or request.get("vendor_input_repair") or request.get(
            "source_contract_rebuild") or "source_schedule_import" in request:
        return None
    global_import = guard.scope.global_write and request.get("scope_version") is None
    if global_import:
        # The vendor job repairs the whole legacy baseline. Its sibling split,
        # however, owns exact records. Use the audited import, never the global
        # repair's empty record list, to decide which contracts to publish.
        if job.get("job_type") != VENDOR_RESOLUTION_JOB_TYPE or request.get("source_records") != []:
            return None
        await cur.execute("""select f.request_scope from business_compute_jobs f
            join business_mutations m using(audit_id,operation_id)
            join business_flow_projection_outputs o on o.output_revision=f.output_revision
              and o.source_key=f.source_key and o.source_batch_id=f.source_batch_id
            where f.audit_id=%s and f.operation_id=%s and f.source_key=%s and f.source_batch_id=%s
              and f.job_type='rebuild_split_rows' and f.status='succeeded' and f.cancel_requested_at is null
              and f.request_scope->>'scope_version' is null and f.request_scope ? 'source_records'
              and m.operation='import' and m.entity_type='source_rows' and m.entity_id=f.source_key
              and m.payload->>'source_batch_id'=f.source_batch_id""",
            (job["audit_id"], job["operation_id"], job["source_key"], job["source_batch_id"]))
        split = await cur.fetchone()
        if not split:
            return None
        request = split["request_scope"]
        source_records = source_record_scope({"request_scope": request})
        source_key = job["source_key"]
        if not source_records:
            return None
        await cur.execute("select to_regclass('business_source_contract_rebuilds') is not null as supported")
        if not (await cur.fetchone())["supported"]:
            return None
        await cur.execute("""select exists(select 1 from cloud_contract_ledger where org_id=%s
            and coalesce(is_deleted,0)=0 and nullif(raw_json::text,'')::jsonb ? '_source_contract') as active""",
            (guard.scope.org_id,))
        if not (await cur.fetchone())["active"]:
            return None
    else:
        if (request.get("scope_version") != 2 or request.get("scope_kind") != "records"
                or request.get("financial_scope_pending") is not True
                or request.get("source_contract_followup_v1") is not True or not source_records or not source_key):
            return None
        if guard.scope.global_write or not set(source_records) <= set(guard.scope.source_records):
            raise ValueError("ordinary contract attribution outside its source guard")
    await validate_projection_scope(cur, guard)
    keys, records = [x[0] for x in source_records], [x[1] for x in source_records]
    await cur.execute("""with scoped(source_key,record_key) as (
      select * from unnest(%s::text[],%s::text[])), affected as (
      select baseline.project_id from business_flow_leaf_financial_fingerprints baseline
        join scoped using(source_key,record_key) where baseline.org_id=%s and baseline.input_active
      union
      select baseline.published_project_id from business_flow_leaf_financial_fingerprints baseline
        join scoped using(source_key,record_key) where baseline.org_id=%s and baseline.output_hash is not null)
      select project_id from affected where nullif(btrim(project_id),'') is not null order by project_id""",
      (keys, records, guard.scope.org_id, guard.scope.org_id))
    projects = [r["project_id"] for r in await cur.fetchall()]
    if not projects:
        return None
    from .flow_contract_scope import has_projected_contracts

    if not global_import and not await has_projected_contracts(cur, source_records):
        # A replacement split can retire the last assigned leaf. Its recorded
        # fingerprint still identifies the old attribution that must be cleared.
        await cur.execute("""select exists(select 1 from business_flow_leaf_financial_fingerprints f
            join unnest(%s::text[],%s::text[]) owned(s,r) on (f.source_key,f.record_key)=(owned.s,owned.r)
            join business_contract_attribution_rows a using(org_id,row_id)
            where f.org_id=%s and a.contract_ids_json::jsonb <> '[]'::jsonb) as previously_assigned""",
            (keys, records, guard.scope.org_id))
        if not (await cur.fetchone())["previously_assigned"]:
            return None
    comparison = sorted(set(guard.scope.project_ids) | set(projects))
    attribution_request = {
        "scope_version": 2, "scope_kind": "records", "source_records": request["source_records"],
        "write_project_ids": projects, "comparison_project_ids": comparison,
        "financial_scope_pending": False, "source_contract_attribution_stage": True,
    }
    if global_import:
        attribution_request["source_global_vendor_job_id"] = job["job_id"]
    elif len(source_records) != len(request["source_records"]):
        pending = set(source_records)
        attribution_request["source_records"] = [
            item for item in request["source_records"] if (item["source_key"], item["record_key"]) in pending
        ]
    # Vendor job replay normally exits before scheduling. Reuse only its exact
    # prior child if an idempotent recovery nevertheless reaches this point.
    await cur.execute("""select job_id,request_scope,project_ids
        from business_compute_jobs where operation_id=%s and audit_id=%s
        and job_type='recalculate_contract_rollups' order by job_id""",
        (job["operation_id"], job["audit_id"]))
    prior = await cur.fetchall()
    if prior:
        if (len(prior) != 1 or prior[0]["request_scope"] != attribution_request
                or prior[0]["project_ids"] != projects):
            raise ValueError("ordinary contract attribution operation has a competing job")
        return str(prior[0]["job_id"])
    impact = ImpactGraph().resolve("import", "source_rows").model_copy(
        update={"compute_jobs": ["recalculate_contract_rollups"]})
    queued = await _queue_jobs(cur, impact, audit_id=job["audit_id"], operation_id=job["operation_id"],
        diagnostics_id=job["diagnostics_id"], source_detail=job.get("source_detail") or source_key,
        rows_imported=int(job.get("rows_imported") or 0), rows_skipped=int(job.get("rows_skipped") or 0),
        project_ids=projects, request_scope=attribution_request, source_key=source_key,
        source_batch_id=job["source_batch_id"])
    if len(queued) != 1:
        raise RuntimeError("ordinary contract attribution requires one scoped job")
    return queued[0].job_id


async def _publish_resolved_leaf_difference(cur, job, guard, *, source_key, source_records, repairing,
                                            source_contract_stage=False):
    from .dependency_scopes import ScopeGuard
    from .flow_financial_changes import (
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
        read_financial_leaf_baseline,
    )

    if not isinstance(guard, ScopeGuard):
        return
    # Legacy stale-repair scans may restore a shared supplier across sources.
    # Explicit record-scoped jobs retain their bounded source identities.
    if repairing:
        source_key, source_records = "", None
    baseline = await read_financial_leaf_baseline(cur, org_id=guard.scope.org_id,
        source_key=source_key, source_records=source_records)
    if baseline.missing_leaf_count:
        await publish_financial_leaf_baseline(cur, org_id=guard.scope.org_id,
            source_key=source_key, source_records=source_records, before=baseline)
    if not source_contract_stage and (not repairing or guard.scope.global_write):
        attribution_job_id = await _queue_scoped_source_contract_attribution(
            cur, job, guard, source_key=source_key, source_records=source_records)
        if attribution_job_id:
            # Keep the old resolved fingerprint/tombstone until attribution and
            # leaf code are both current, then finalize the changed projects once.
            job["_source_contract_attribution_job_id"] = attribution_job_id
            if not guard.scope.global_write:
                return
    job["_resolved_financial_leaf_difference"] = await publish_resolved_financial_leaf_outputs(
        cur, org_id=guard.scope.org_id, source_key=source_key, source_records=source_records)
    request = job.get("request_scope") or {}
    if (request.get("scope_version") == 2 and not request.get("source_global_vendor_job_id")
            and (request.get("financial_scope_pending") or source_contract_stage)):
        from psycopg.types.json import Jsonb

        difference = job["_resolved_financial_leaf_difference"]
        projects = list(difference.candidate_project_ids)
        comparisons = sorted(set(guard.scope.project_ids) | set(projects))
        publication_scope = {"write_project_ids": projects, "comparison_project_ids": comparisons,
                             "financial_scope_pending": False, "work_counts_version": 1,
                             "financial_changed_leaf_rows": len(difference.changed_leaf_ids)}
        await cur.execute("""update business_compute_jobs set project_ids=%s,
            request_scope=request_scope || %s::jsonb
            where operation_id=%s and job_type in ('recalculate_supplier_rollups','recalculate_project_rollups')
              and status not in ('succeeded','cancelled','dead')""",
            (Jsonb(projects), Jsonb(publication_scope), job["operation_id"]))
        if not source_contract_stage:
            job["project_ids"] = projects
            job["request_scope"] = {**request, **publication_scope}


async def recalculate_supplier_rollups(
    cur: Any,
    job: dict[str, Any],
) -> SupplierRollupResult:
    """Persist project-scoped leaf totals plus one seed for every active vendor."""
    job_id = _text(job.get("job_id"))
    replay = await vendor_supplier_replay(cur, job_id=job_id, job_type=SUPPLIER_ROLLUP_JOB_TYPE)
    if replay is not None:
        return replay
    await lock_projection_scope(cur, job)
    operation_id = _text(job.get("operation_id"))
    project_ids = _project_ids(job)
    source_records = source_record_scope(job)
    await checkpoint_job(job, stage="supplier_rollups", current=0, total=1)
    replay = await vendor_supplier_replay(cur, job_id=job_id, job_type=SUPPLIER_ROLLUP_JOB_TYPE)
    if replay is not None:
        return replay

    await cur.execute(
        """
        select output_revision from business_compute_jobs
        where operation_id=%s and job_type='rebuild_vendor_resolution'
          and status='succeeded' and output_revision is not null
        order by finished_at desc,job_id
        limit 1
        """,
        (operation_id,),
    )
    upstream = await cur.fetchone()
    if upstream is None:
        raise RuntimeError("supplier rollup requires this operation's persisted vendor resolution")
    vendor_resolution_revision = await _lock_current_vendor_resolution_revision(
        cur, minimum_revision=int(upstream.get("output_revision") or 0))
    if source_records is None:
        # Final project publications consume complete current vendor inputs,
        # never an intermediate bounded vendor output as organization authority.
        await cur.execute(VENDOR_RESOLUTION_COVERAGE_SQL, (ORG_ID,))
        coverage_row = dict(await cur.fetchone() or {})
        validate_vendor_resolution_coverage(coverage_row)
        if int(coverage_row.get("extra_resolution_count", -1)) != 0:
            raise RuntimeError("supplier rollup requires exact current vendor resolution coverage")
    if source_records is not None:
        await cur.execute(
            """select project_ids,request_scope from business_compute_jobs
            where job_id=%s and operation_id=%s""",
            (job_id, operation_id),
        )
        persisted_job = await cur.fetchone()
        if persisted_job is None or source_record_scope(persisted_job) is None:
            raise RuntimeError("scoped supplier rollup lost its persisted record scope")
        project_ids = _project_ids(persisted_job)
        source_records = source_record_scope(persisted_job)

    grouped = []
    if source_records is None or project_ids:
        masters = await _active_vendor_masters(cur)
        leaf_rows = await _resolved_leaf_rows(cur, project_ids=project_ids)

        grouped = _supplier_rollup_rows(masters=masters, leaf_rows=leaf_rows)

    await validate_projection_scope(cur, job["_dependency_guard"])
    await cur.execute(
        """
        insert into business_projection_revisions(projection_key,revision,updated_at)
        values(%s,0,now()) on conflict(projection_key) do nothing
        """,
        (SUPPLIER_ROLLUP_KEY,),
    )
    await cur.execute(
        """
        select revision from business_projection_revisions
        where projection_key=%s for update
        """,
        (SUPPLIER_ROLLUP_KEY,),
    )
    current = await cur.fetchone()
    current_revision = int((current or {}).get("revision") or 0)
    output_revision = current_revision + 1

    if source_records is not None and not project_ids:
        if current_revision <= 0:
            raise RuntimeError(
                "scoped supplier rollup without affected projects requires a prior output"
            )
        await cur.execute(
            """select row_count,leaf_output_revision
            from business_supplier_rollup_outputs
            where output_revision=%s""",
            (current_revision,),
        )
        prior_output = await cur.fetchone()
        if prior_output is None:
            raise RuntimeError(
                "scoped supplier rollup without affected projects requires a prior output"
            )
        await cur.execute(
            """select count(*) as row_count,
              coalesce(max(leaf_output_revision),0) as leaf_output_revision
            from business_supplier_rollup_rows where org_id=%s""",
            (ORG_ID,),
        )
        identity = await cur.fetchone() or {}
        row_count = int(identity.get("row_count") or 0)
        if row_count != int(prior_output.get("row_count") or 0):
            raise RuntimeError("scoped supplier rollup copy-forward identity mismatch")
        await _validate_supplier_row_versions(cur, output_revision=output_revision,
                                             vendor_resolution_revision=vendor_resolution_revision)
        leaf_output_revision = int(identity.get("leaf_output_revision") or 0)
        await _persist_supplier_rollup_output(
            cur,
            output_revision=output_revision,
            job_id=job_id,
            project_ids=project_ids,
            row_count=row_count,
            vendor_resolution_revision=vendor_resolution_revision,
            leaf_output_revision=leaf_output_revision,
        )
        return SupplierRollupResult(
            output_revision=output_revision,
            row_count=row_count,
            vendor_resolution_revision=vendor_resolution_revision,
            leaf_output_revision=leaf_output_revision,
        )

    if project_ids:
        await cur.execute(
            """
            delete from business_supplier_rollup_rows
            where org_id=%s and (project_id='' or project_id=any(%s::text[]))
            """,
            (ORG_ID, list(project_ids)),
        )
    else:
        await cur.execute(
            "delete from business_supplier_rollup_rows where org_id=%s",
            (ORG_ID,),
        )

    total_grouped = max(1, len(grouped))
    for start in range(0, len(grouped), 100):
        batch = grouped[start : start + 100]
        await _insert_supplier_rollup_rows(
            cur,
            batch,
            output_revision=output_revision,
            vendor_resolution_revision=vendor_resolution_revision,
        )
        await checkpoint_job(
            job,
            stage="supplier_rollups",
            current=start + len(batch),
            total=total_grouped,
        )

    await cur.execute(
        """select count(*) as row_count,
          coalesce(max(leaf_output_revision),0) as leaf_output_revision
        from business_supplier_rollup_rows where org_id=%s""",
        (ORG_ID,),
    )
    identity = await cur.fetchone() or {}
    row_count = int(identity.get("row_count") or 0)
    await _validate_supplier_row_versions(cur, output_revision=output_revision,
                                         vendor_resolution_revision=vendor_resolution_revision)
    leaf_output_revision = int(identity.get("leaf_output_revision") or 0)

    await _persist_supplier_rollup_output(
        cur,
        output_revision=output_revision,
        job_id=job_id,
        project_ids=project_ids,
        row_count=row_count,
        vendor_resolution_revision=vendor_resolution_revision,
        leaf_output_revision=leaf_output_revision,
    )
    return SupplierRollupResult(
        output_revision=output_revision,
        row_count=row_count,
        vendor_resolution_revision=vendor_resolution_revision,
        leaf_output_revision=leaf_output_revision,
    )


async def _lock_current_vendor_resolution_revision(cur, *, minimum_revision):
    # The operation receipt proves its prerequisite completed, not that its
    # generation is still the organization head. Freeze the existing counter
    # while consuming current rows; later independent manual publications must
    # neither be overwritten nor rejected as unbound future supplier inputs.
    await cur.execute("""/* supplier_current_vendor_revision */
        select head.revision from business_projection_revisions head
        join business_vendor_resolution_outputs output on output.output_revision=head.revision
        join business_compute_jobs job on job.job_id=output.job_id
          and job.output_revision=output.output_revision and job.status='succeeded'
          and job.job_type='rebuild_vendor_resolution' and job.cancel_requested_at is null
        where head.projection_key=%s and head.revision>0 and head.revision>=%s
        for share of head""", (VENDOR_RESOLUTION_KEY, minimum_revision))
    current = await cur.fetchone()
    if current is None or int(current['revision']) < minimum_revision:
        raise RuntimeError("supplier rollup requires the current persisted vendor resolution head")
    return int(current['revision'])


async def _validate_supplier_row_versions(cur, *, output_revision, vendor_resolution_revision):
    # Unchanged rows retain their real derivation versions. Each older version
    # must have a persisted publication covering that row's project; a newer
    # head is not permission to certify unbound or future rows.
    await cur.execute("""select count(*) as invalid_supplier_versions
        from business_supplier_rollup_rows row
        where row.org_id=%s and (
          row.output_revision<=0 or row.output_revision>%s
          or row.vendor_resolution_revision<=0 or row.vendor_resolution_revision>%s
          or (row.output_revision<>%s and not exists (
            select 1 from business_supplier_rollup_outputs output
            where output.output_revision=row.output_revision
              and output.vendor_resolution_revision=row.vendor_resolution_revision
              and (row.project_id='' or output.project_ids='[]'::jsonb
                or output.project_ids ? row.project_id))))""",
        (ORG_ID, output_revision, vendor_resolution_revision, output_revision))
    result = await cur.fetchone()
    if result is None or int(result["invalid_supplier_versions"]):
        raise RuntimeError("supplier rollup contains unbound row versions")


async def _persist_vendor_resolution_output(
    cur: Any,
    *,
    output_revision: int,
    job_id: str,
    source_key: str,
    source_batch_id: str,
    row_count: int,
    flow_output_revision: int,
) -> None:
    await cur.execute(
        """
        insert into business_projection_revisions(projection_key,revision,updated_at)
        values(%s,%s,now()) on conflict(projection_key) do update
        set revision=excluded.revision,updated_at=excluded.updated_at
        """,
        (VENDOR_RESOLUTION_KEY, output_revision),
    )
    await cur.execute(
        """
        insert into business_vendor_resolution_outputs(
          output_revision,job_id,job_type,source_key,source_batch_id,
          row_count,flow_output_revision,created_at
        ) values(%s,%s,%s,%s,%s,%s,%s,now())
        """,
        (
            output_revision,
            job_id,
            VENDOR_RESOLUTION_JOB_TYPE,
            source_key,
            source_batch_id,
            row_count,
            flow_output_revision,
        ),
    )


async def _persist_supplier_rollup_output(
    cur: Any,
    *,
    output_revision: int,
    job_id: str,
    project_ids: tuple[str, ...],
    row_count: int,
    vendor_resolution_revision: int,
    leaf_output_revision: int,
) -> None:
    await cur.execute(
        """
        insert into business_projection_revisions(projection_key,revision,updated_at)
        values(%s,%s,now()) on conflict(projection_key) do update
        set revision=excluded.revision,updated_at=excluded.updated_at
        """,
        (SUPPLIER_ROLLUP_KEY, output_revision),
    )
    await cur.execute(
        """
        insert into business_supplier_rollup_outputs(
          output_revision,job_id,job_type,project_ids,row_count,
          vendor_resolution_revision,leaf_output_revision,created_at
        ) values(%s,%s,%s,%s::jsonb,%s,%s,%s,now())
        """,
        (
            output_revision,
            job_id,
            SUPPLIER_ROLLUP_JOB_TYPE,
            json.dumps(list(project_ids), separators=(",", ":")),
            row_count,
            vendor_resolution_revision,
            leaf_output_revision,
        ),
    )


async def _active_vendor_masters(cur: Any) -> list[dict[str, Any]]:
    await cur.execute(
        """
        select vendor_id,coalesce(vendor_number,'') as vendor_number,
               coalesce(vendor_name,'') as vendor_name,
               coalesce(scope_of_work,'') as scope_of_work,recognition_aliases,is_supplemental
        from cloud_vendor_master
        where org_id=%s and coalesce(is_deleted,0)=0
        order by vendor_id
        """,
        (ORG_ID,),
    )
    return [dict(row) for row in await cur.fetchall()]


async def _projected_source_rows(
    cur: Any,
    *,
    source_key: str,
    source_records: tuple[tuple[str, str], ...] | None,
    supplement_payees: list[str] | None = None,
) -> list[dict[str, Any]]:
    from .flow_leaf_projection import RAMP_SUPPLIER_EVIDENCE_SQL

    if source_records is not None:
        source_keys = [item[0] for item in source_records]
        record_keys = [item[1] for item in source_records]
        scope_cte = """with scoped(source_key,record_key) as (
          select * from unnest(%s::text[], %s::text[])
        )"""
        scope_join = """join scoped on scoped.source_key=source.source_key
          and scoped.record_key=source.record_key"""
        scope_predicate = "coalesce(source.is_deleted,0)=0"
        params: tuple[Any, ...] = (source_keys, record_keys, ORG_ID)
    else:
        scope_cte = ""
        scope_join = ""
        scope_predicate = "coalesce(source.is_deleted,0)=0 and (%s='' or source.source_key=%s)"
        params = (ORG_ID, source_key, source_key)
    if supplement_payees is not None:
        scope_predicate += """ and btrim(source.payee)=any(%s::text[]) and not exists(
            select 1 from cell_state manual where manual.org_id=leaf.org_id
              and manual.record_id=leaf.record_id and manual."column" in ('recognized_vendor_id','recognized_vendor_name')
              and coalesce(manual.is_user_modified,0)=1 and coalesce(manual.is_deleted,0)=0)"""
        params = (*params, supplement_payees)
    await cur.execute(
        f"""
        {scope_cte}
        select source.source_key,source.record_key,coalesce(source.payee,'') as payee,
               source.source_record_id,source.request_no,source.amount,source.status,
               coalesce(nullif(source.raw_json::text,''),'{{}}')::jsonb->'_original_form' as original_form,
               {RAMP_SUPPLIER_EVIDENCE_SQL} as ramp_source_evidence,
               source.source_batch_id,max(leaf.output_revision) as flow_output_revision
        from source_transactions source
        {scope_join}
        join business_flow_projection_leaf_rows leaf
          on leaf.org_id=%s and leaf.source_key=source.source_key
         and leaf.record_key=source.record_key and leaf.is_leaf=true
        where {scope_predicate}
        group by source.source_key,source.record_key,source.payee,source.source_batch_id,
                 source.source_record_id,source.request_no,source.amount,source.status,ramp_source_evidence,
                 coalesce(nullif(source.raw_json::text,''),'{{}}')::jsonb->'_original_form'
        order by source.source_key,source.record_key
        """,
        params,
    )
    from .linked_supplier import enrich_sources

    rows = [dict(row, raw_json=row["ramp_source_evidence"]) if row.get("ramp_source_evidence") else dict(row)
            for row in await cur.fetchall()]
    await enrich_sources(cur, ORG_ID, rows)
    return rows


async def _vendor_overrides(
    cur: Any,
    *,
    record_ids: list[int],
) -> dict[int, dict[str, str]]:
    if not record_ids:
        return {}
    await cur.execute(
        """
        select record_id,"column",coalesce(value,'') as value
        from cell_state
        where org_id=%s and record_id=any(%s::bigint[])
          and "column"=any(%s::text[])
          and coalesce(is_user_modified,0)=1 and coalesce(is_deleted,0)=0
        order by record_id,"column"
        """,
        (
            ORG_ID,
            record_ids,
            ["recognized_vendor_id", "recognized_vendor_name"],
        ),
    )
    values: dict[int, dict[str, str]] = {}
    for row in await cur.fetchall():
        record_id = int(row.get("record_id") or 0)
        values.setdefault(record_id, {})[_text(row.get("column"))] = _text(row.get("value"))
    return values


async def _resolved_leaf_rows(
    cur: Any,
    *,
    project_ids: tuple[str, ...],
) -> list[dict[str, Any]]:
    await cur.execute(
        f"""
        with {canonical_flow_cost_facts_cte()}
        select fact.project_id,fact.row_id,fact.source_key,fact.record_key,
               resolution.record_id,fact.split_amount,
               fact.output_revision as leaf_output_revision,
               {unlisted_supplier_caption_sql()} as raw_payee,
               coalesce(fact.leaf_vendor_id,resolution.recognized_vendor_id) as recognized_vendor_id,
               resolution.vendor_number,resolution.recognition_schema_version,
               coalesce(fact.leaf_vendor_name,resolution.recognized_vendor_name) as recognized_vendor_name
        from canonical_flow_cost_facts fact
        join business_vendor_resolution_rows resolution
          on resolution.org_id=fact.org_id
         and resolution.source_key=fact.source_key
         and resolution.record_key=fact.record_key
        join {project_directory_sql()} project
          on project.org_id=fact.org_id
         and project.project_id=fact.project_id
         and coalesce(project.is_deleted,0)=0
        where fact.include_in_dynamic='yes'
          and (
            cardinality(%s::text[])=0
            or fact.project_id=any(%s::text[])
          )
        order by fact.project_id,fact.source_key,fact.record_key,
                 fact.sort_order,fact.row_id
        """,
        (ORG_ID, list(project_ids), list(project_ids)),
    )
    rows = [dict(row) for row in await cur.fetchall()]
    stale = [r for r in rows if r.get("recognition_schema_version") != VENDOR_RECOGNITION_SCHEMA_VERSION]
    if stale and all(r.get("recognition_schema_version") == "" for r in stale):
        # A later refresh may have added a supplier shared by this project.
        # Only wait for a live producer of the actual invalidated records.
        from .compute_projection_jobs import _compute_job_live_owner_sql
        from .project_publication_inputs import ProjectPublicationInputsChanged

        await cur.execute(f"""select exists (
            select 1 from business_compute_jobs j
            join unnest(%s::text[],%s::text[]) pending(source_key,record_key)
              on (j.request_scope->'source_records' @> jsonb_build_array(to_jsonb(pending))
                  or (coalesce(j.request_scope->'source_records','[]')='[]'
                      and j.source_key in ('',pending.source_key)))
            where j.job_type='rebuild_vendor_resolution' and {_compute_job_live_owner_sql('j')}
            ) as waiting""", ([r["source_key"] for r in stale], [r["record_key"] for r in stale]))
        if (await cur.fetchone())["waiting"]:
            raise ProjectPublicationInputsChanged("supplier rollup awaits refreshed vendor inputs")
    if stale:
        raise RuntimeError("supplier rollup requires current supplier recognition for every included record")
    return rows


def _supplier_rollup_rows(
    *,
    masters: list[dict[str, Any]],
    leaf_rows: list[dict[str, Any]],
) -> list[_SupplierRollupRow]:
    master_by_id = {_text(row.get("vendor_id")): row for row in masters}
    grouped: dict[tuple[str, str], _SupplierRollupRow] = {}
    for master in masters:
        vendor_id = _text(master.get("vendor_id"))
        group_key = f"master:{vendor_id}"
        grouped[("", group_key)] = _master_rollup_row("", master)

    for leaf in leaf_rows:
        project_id = _text(leaf.get("project_id"))
        vendor_id = _text(leaf.get("recognized_vendor_id"))
        master = master_by_id.get(vendor_id)
        raw_payee = _text(leaf.get("raw_payee"))
        if master is not None:
            group_key = f"master:{vendor_id}"
            row = grouped.setdefault(
                (project_id, group_key),
                _master_rollup_row(project_id, master),
            )
        elif raw_payee:
            group_key = f"unmatched:{raw_payee}"
            row = grouped.setdefault(
                (project_id, group_key),
                _SupplierRollupRow(
                    project_id=project_id,
                    group_key=group_key,
                    section="unconfirmed",
                    vendor_id="",
                    vendor_number="",
                    vendor_name=raw_payee,
                    vendor_scope_of_work="",
                    is_master=False,
                    is_unmatched=True,
                ),
            )
        else:
            group_key = "empty:"
            row = grouped.setdefault(
                (project_id, group_key),
                _SupplierRollupRow(
                    project_id=project_id,
                    group_key=group_key,
                    section="unconfirmed",
                    vendor_id="",
                    vendor_number="",
                    vendor_name="",
                    vendor_scope_of_work="",
                    is_master=False,
                    is_unmatched=True,
                ),
            )
        row.flow_count += 1
        row.split_amount += _decimal(leaf.get("split_amount"))
        row.leaf_output_revision = max(
            row.leaf_output_revision,
            int(leaf.get("leaf_output_revision") or 0),
        )
    return [grouped[key] for key in sorted(grouped)]


def _master_rollup_row(
    project_id: str,
    master: dict[str, Any],
) -> _SupplierRollupRow:
    vendor_id = _text(master.get("vendor_id"))
    return _SupplierRollupRow(
        project_id=project_id,
        group_key=f"master:{vendor_id}",
        section="confirmed",
        vendor_id=vendor_id,
        vendor_number=_text(master.get("vendor_number")),
        vendor_name=_text(master.get("vendor_name")),
        vendor_scope_of_work=_text(master.get("scope_of_work")),
        is_master=True,
        is_unmatched=False,
    )


def _resolve_row(
    row: dict[str, Any],
    *,
    resolver: VendorResolver,
    master_by_id: dict[str, dict[str, Any]],
    overrides: dict[int, dict[str, str]],
) -> _ResolvedVendor:
    record_key = _text(row.get("record_key"))
    record_id = record_id_for_key(record_key)
    raw_payee = _name_text(row.get("payee"))
    user_values = overrides.get(record_id, {})
    user_vendor_id = _text(user_values.get("recognized_vendor_id"))
    if user_values:
        master = master_by_id.get(user_vendor_id, {})
        vendor_name = (
            _text(user_values.get("recognized_vendor_name"))
            if "recognized_vendor_name" in user_values
            else _text(master.get("vendor_name"))
        )
        return _ResolvedVendor(
            source_key=_text(row.get("source_key")),
            record_key=record_key,
            record_id=record_id,
            raw_payee=raw_payee,
            vendor_id=user_vendor_id,
            vendor_number=_text(master.get("vendor_number")),
            vendor_name=vendor_name,
            state="user",
            method="user",
            score=1.0,
            is_user_override=True,
            source_batch_id=_text(row.get("source_batch_id")),
            flow_output_revision=int(row.get("flow_output_revision") or 0),
        )

    if VENDOR_RECOGNITION_SCHEMA_VERSION in {"vendor_names.v7", "vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16"}:
        from costflow.services.supplier_identity import observed_vendor_resolution

        resolution = observed_vendor_resolution(row, resolver)
        name = resolution.vendor_name
    else:
        from costflow.integrations.source_flow_evidence import source_supplier_name

        observed_supplier = _name_text(source_supplier_name(row))
        resolution = resolver.resolve(observed_supplier)
        name = resolution.vendor_name or (observed_supplier if observed_supplier != raw_payee else "")
    vendor_id = _text(resolution.vendor_id)
    resolved_master = master_by_id.get(vendor_id, {})
    return _ResolvedVendor(
        source_key=_text(row.get("source_key")),
        record_key=record_key,
        record_id=record_id,
        raw_payee=raw_payee,
        vendor_id=vendor_id,
        vendor_number=_text(resolved_master.get("vendor_number")),
        vendor_name=name,
        state=_text(getattr(resolution, "state", "")) or "unmatched",
        method=_text(getattr(resolution, "method", "")),
        score=float(getattr(resolution, "score", 0.0) or 0.0),
        is_user_override=False,
        source_batch_id=_text(row.get("source_batch_id")),
        flow_output_revision=int(row.get("flow_output_revision") or 0),
    )


def _unlisted_captions(rows: list[_ResolvedVendor], retained: list[str]) -> list[_ResolvedVendor]:
    from costflow.services.supplier_identity import unlisted_supplier_captions

    names = [row.vendor_name for row in rows if not row.vendor_id and not row.is_user_override]
    captions = unlisted_supplier_captions(names, retained)
    return [replace(row, vendor_name=captions[row.vendor_name])
            if not row.vendor_id and not row.is_user_override and row.vendor_name else row
            for row in rows]


async def _insert_vendor_resolution_rows(
    cur: Any,
    rows: list[_ResolvedVendor],
    *,
    output_revision: int,
) -> None:
    await execute_values(
        cur,
        """
        insert into business_vendor_resolution_rows(
          org_id,source_key,record_key,record_id,raw_payee,
          recognized_vendor_id,vendor_number,recognized_vendor_name,
          recognized_vendor_state,recognized_vendor_method,recognized_vendor_score,
          is_user_override,source_batch_id,flow_output_revision,output_revision,
          effective_match_key,recognition_schema_version,created_at,updated_at
        ) values {values}
        """,
        [
            (
                ORG_ID,
                row.source_key,
                row.record_key,
                row.record_id,
                row.raw_payee,
                row.vendor_id,
                row.vendor_number,
                row.vendor_name,
                row.state,
                row.method,
                row.score,
                row.is_user_override,
                row.source_batch_id,
                row.flow_output_revision,
                output_revision,
                _effective_vendor_match_key(row.vendor_name, row.raw_payee, VENDOR_RECOGNITION_SCHEMA_VERSION),
                VENDOR_RECOGNITION_SCHEMA_VERSION,
            )
            for row in rows
        ],
        template="(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),now())",
    )


async def _insert_supplier_rollup_rows(
    cur: Any,
    rows: list[_SupplierRollupRow],
    *,
    output_revision: int,
    vendor_resolution_revision: int,
) -> None:
    await execute_values(
        cur,
        """
        insert into business_supplier_rollup_rows(
          org_id,project_id,group_key,section,vendor_id,vendor_number,vendor_name,
          vendor_scope_of_work,is_master,is_unmatched,flow_count,split_amount,
          vendor_resolution_revision,leaf_output_revision,output_revision,
          created_at,updated_at
        ) values {values}
        """,
        [
            (
                ORG_ID,
                row.project_id,
                row.group_key,
                row.section,
                row.vendor_id,
                row.vendor_number,
                row.vendor_name,
                row.vendor_scope_of_work,
                row.is_master,
                row.is_unmatched,
                row.flow_count,
                row.split_amount,
                vendor_resolution_revision,
                row.leaf_output_revision,
                output_revision,
            )
            for row in rows
        ],
        template="(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),now())",
    )


def _project_ids(job: dict[str, Any]) -> tuple[str, ...]:
    raw = job.get("project_ids")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            raw = []
    if not isinstance(raw, (list, tuple)):
        raw = []
    return tuple(sorted({_text(value) for value in raw if _text(value)}))


def _decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value or "0").replace(",", "").replace("$", ""))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _text(value: Any) -> str:
    return str(value or "").strip()


def _effective_vendor_match_key(recognized_vendor_name: Any, raw_payee: Any, policy: str = "") -> str:
    # An explicitly cleared or invalid recipient must not retain the rejected
    # source text as a searchable identity. Retain the old migration contract.
    if policy in ("vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16"):
        return _text(recognized_vendor_name).casefold()
    return _text(recognized_vendor_name or raw_payee).casefold()
