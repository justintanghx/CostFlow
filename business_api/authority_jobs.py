"""Persisted source fingerprints and contract rollups for cloud authority jobs."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from costflow.project_map import ProjectResolver
from costflow.services.contract_matching import (
    LeafKey,
    LedgerContract,
    apply_physical_singleton_matches,
    match_contracts,
)
from costflow.services.contract_source_records import source_contract_packet_from_raw
from costflow.services.project_facts import COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION

from .canonical_cost_facts import source_currency_cost_eligible_sql
from .currency import BASE_CURRENCY
from .flow_leaf_projection import source_record_scope
from .job_control import checkpoint_job
from .leaf_cell_overrides import (
    effective_recognized_code_sql,
    leaf_override_sql,
    recognized_vendor_caption_sql,
)
from .project_grouping import project_group_sql
from .source_contract_import import contract_project_identity, contract_project_resolver

ORG_ID = "local"
SOURCE_FINGERPRINT_JOB_TYPE = "fingerprint_source_rows"
CONTRACT_ROLLUP_JOB_TYPE = "recalculate_contract_rollups"
REPORT_SNAPSHOT_JOB_TYPE = "capture_cost_report_snapshot"
CONTRACT_ROLLUP_KEY = "contract_rollup"

# Capability lookup keeps old restored schemas and old proofs readable.
SOURCE_FINGERPRINT_BINDING_CAPABILITY_SQL = """select
    exists(select 1 from pg_attribute where attrelid='source_transactions'::regclass
      and attname='fingerprint_input_version' and not attisdropped)
    and exists(select 1 from pg_attribute where attrelid='business_source_fingerprint_rows'::regclass
      and attname='input_binding' and not attisdropped) as enabled"""


@dataclass(frozen=True)
class SourceFingerprintResult:
    output_revision: int
    row_count: int


@dataclass(frozen=True)
class ContractRollupResult:
    output_revision: int
    row_count: int


@dataclass(frozen=True)
class ReportSnapshotResult:
    output_revision: int
    row_count: int


async def refresh_raw_audit_fingerprints(cur, *, org_id, source_key, record_keys):
    """Rebind existing source hashes after an audit-only edit, under the import lock.

    Raw JSON participates in the source proof even when it cannot affect a
    financial leaf. Leave first publication to the normal source job and
    do not advance the financial generation or issue another split.
    """
    from .empty_flow_coverage import SOURCE_FINGERPRINT_FIELDS

    if not record_keys:
        return
    await cur.execute(SOURCE_FINGERPRINT_BINDING_CAPABILITY_SQL)
    bound = bool((await cur.fetchone() or {}).get("enabled"))
    version = ",s.fingerprint_input_version::text as input_version" if bound else ""
    binding = ",input_binding=i.version || '/' || i.digest" if bound else ""
    fields = ",".join("s." + name for name in SOURCE_FINGERPRINT_FIELDS)
    for start in range(0, len(record_keys), 250):
        await cur.execute(
            f"""select {fields}{version} from source_transactions s
              join business_source_fingerprint_rows f using(org_id,source_key,record_key)
              where s.org_id=%s and s.source_key=%s and s.record_key=any(%s::text[])
                and coalesce(s.is_deleted,0)=0 for update of f""",
            (org_id, source_key, record_keys[start:start + 250]),
        )
        batch = [dict(row) for row in await cur.fetchall()]
        if not batch:
            continue
        versions = [row.pop("input_version", "") for row in batch]
        await cur.execute(
            f"""update business_source_fingerprint_rows f
              set row_fingerprint=i.digest,updated_at=now(){binding}
              from unnest(%s::text[],%s::text[],%s::text[]) i(record_key,digest,version)
              where f.org_id=%s and f.source_key=%s and f.record_key=i.record_key""",
            ([r["record_key"] for r in batch], [_hash(r) for r in batch], versions, org_id, source_key),
        )


async def fingerprint_source_rows(
    cur: Any,
    job: dict[str, Any],
) -> SourceFingerprintResult:
    job_id = _text(job.get("job_id"))
    source_key = _text(job.get("source_key"))
    source_batch_id = _text(job.get("source_batch_id"))
    source_records = source_record_scope(job)
    if source_records is not None and not source_key:
        raise RuntimeError("source fingerprint record scope must match its source key")
    if source_records and any(pair[0] != source_key for pair in source_records):
        # Allocation owns the whole cohort. Its fingerprint publication owns only
        # physical inputs of this import, including its tombstones. Bind the
        # persisted job scope to the import receipt before narrowing the writes.
        from psycopg.types.json import Jsonb

        await cur.execute("""select version.affected_record_keys::jsonb as keys
            from business_mutations audit
            join cloud_source_import_versions version on version.org_id=%s
              and version.source_key=audit.entity_id and version.version_id=%s
              and version.raw_json::jsonb->>'operation_id'=audit.operation_id
            cross join lateral jsonb_array_elements(
                audit.payload#>'{source_import_response,response,queued_jobs}') queued
            where audit.operation_id=%s and audit.audit_id=%s and audit.operation='import'
              and audit.entity_type='source_rows' and audit.entity_id=%s
              and audit.payload->>'source_batch_id'=version.version_id
              and queued->>'job_id'=%s and queued->>'job_type'=%s
              and queued->>'source_key'=version.source_key
              and queued->>'source_batch_id'=version.version_id
              and queued#>'{request_scope,source_records}'=%s""",
            (ORG_ID, source_batch_id, job.get("operation_id"), job.get("audit_id"), source_key,
             job_id, SOURCE_FINGERPRINT_JOB_TYPE, Jsonb(job["request_scope"]["source_records"])))
        versions = await cur.fetchall()
        keys = versions[0]["keys"] if len(versions) == 1 else None
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
            raise RuntimeError("source fingerprint record scope must match its source key")
        imported = tuple(sorted({(source_key, key) for key in keys}))
        if not set(imported).issubset(source_records):
            raise RuntimeError("source fingerprint scope is missing imported records")
        source_records = imported
    await checkpoint_job(job, stage="fingerprint_source_rows", current=0, total=1)
    await cur.execute(
        """select output_revision,row_count from business_source_fingerprint_outputs
        where job_id=%s""",
        (job_id,),
    )
    replay = await cur.fetchone()
    if replay is not None:
        return SourceFingerprintResult(
            output_revision=int(replay.get("output_revision") or 0),
            row_count=int(replay.get("row_count") or 0),
        )

    # A source-wide maintenance job can be requested without an import ID.
    # Bind the receipt to the manifest we actually read. The active rows may
    # span many import batches, so a batch from any one row is not sufficient.
    # Never give a scoped refresh the coverage of an entire source.
    if source_key and not source_batch_id and source_records is None:
        await cur.execute(
            "select source_batch_id from business_source_snapshot_manifests "
            "where source_key=%s for share", (source_key,),
        )
        manifest = await cur.fetchone()
        if manifest:
            source_batch_id = _text(manifest["source_batch_id"])
    projection_key = f"source_fingerprint:{source_key or '__all__'}"
    output_revision = await _next_projection_revision(cur, projection_key)
    await cur.execute(SOURCE_FINGERPRINT_BINDING_CAPABILITY_SQL)
    binding_capability = await cur.fetchone()
    bind_inputs = bool(binding_capability and binding_capability.get("enabled"))
    version_column = ",fingerprint_input_version::text as _fingerprint_input_version" if bind_inputs else ""
    if source_records is None:
        where = "and source_key=%s" if source_key else ""
        params: tuple[Any, ...] = (source_key,) if source_key else ()
        await cur.execute(
            f"""select source_key,record_key,flow_type,request_no,status,desc_project,
                   has_attachment,url,attachment_count,desc_reason,desc_details,
                   desc_cost_code,sw_cost_code,payer,payee,amount,flow_split_amount,
                   sw_split_amount,d_door_numbers,fg_door_numbers,desc_project_addr,
                   sw_project_addr,split_row_type,split_basis,remark,source_sheet,
                   source_row,source_record_id,raw_json{version_column}
            from source_transactions
            where coalesce(is_deleted,0)=0 {where}
            order by source_key,record_key""",
            params,
        )
        rows = [dict(row) for row in await cur.fetchall()]
    elif source_records:
        source_keys, record_keys = zip(*source_records, strict=True)
        await cur.execute(
            f"""with scoped(source_key,record_key) as (
              select * from unnest(%s::text[],%s::text[])
            )
            select source.source_key,source.record_key,source.flow_type,
                   source.request_no,source.status,source.desc_project,
                   source.has_attachment,source.url,source.attachment_count,
                   source.desc_reason,source.desc_details,source.desc_cost_code,
                   source.sw_cost_code,source.payer,source.payee,source.amount,
                   source.flow_split_amount,source.sw_split_amount,
                   source.d_door_numbers,source.fg_door_numbers,
                   source.desc_project_addr,source.sw_project_addr,
                   source.split_row_type,source.split_basis,source.remark,
                   source.source_sheet,source.source_row,source.source_record_id,
                   source.raw_json{version_column}
            from source_transactions source
            join scoped on scoped.source_key=source.source_key
             and scoped.record_key=source.record_key
            where coalesce(source.is_deleted,0)=0
            order by source.source_key,source.record_key""",
            (list(source_keys), list(record_keys)),
        )
        rows = [dict(row) for row in await cur.fetchall()]
    else:
        rows = []
    if source_records is not None and source_records:
        source_keys, record_keys = zip(*source_records, strict=True)
        await cur.execute(
            """with scoped(source_key,record_key) as (
              select * from unnest(%s::text[],%s::text[])
            )
            delete from business_source_fingerprint_rows fingerprint
            using scoped
            where fingerprint.org_id=%s
              and fingerprint.source_key=scoped.source_key
              and fingerprint.record_key=scoped.record_key""",
            (list(source_keys), list(record_keys), ORG_ID),
        )
    elif source_records is None and source_key:
        await cur.execute(
            "delete from business_source_fingerprint_rows where org_id=%s and source_key=%s",
            (ORG_ID, source_key),
        )
    elif source_records is None:
        await cur.execute(
            "delete from business_source_fingerprint_rows where org_id=%s",
            (ORG_ID,),
        )
    total_rows = max(1, len(rows))
    for start in range(0, len(rows), 100):
        batch = rows[start:start + 100]
        versions = [row.pop("_fingerprint_input_version", "") for row in batch]
        hashes = [_hash(row) for row in batch]
        binding_column = ",input_binding" if bind_inputs else ""
        binding_value = ",entry.input_binding" if bind_inputs else ""
        binding_array = ",%s::text[]" if bind_inputs else ""
        await cur.execute(
            f"""insert into business_source_fingerprint_rows(
                org_id,source_key,record_key,row_fingerprint,output_revision,updated_at{binding_column}
            ) select %s,entry.source_key,entry.record_key,entry.row_fingerprint,%s,now(){binding_value}
              from unnest(%s::text[],%s::text[],%s::text[]{binding_array})
                as entry(source_key,record_key,row_fingerprint{binding_column})""",
            (
                ORG_ID,
                output_revision,
                [_text(row.get("source_key")) for row in batch],
                [_text(row.get("record_key")) for row in batch],
                hashes,
                *([list(version + "/" + digest for version, digest in zip(versions, hashes, strict=True))]
                  if bind_inputs else []),
            ),
        )
        await checkpoint_job(
            job,
            stage="fingerprint_source_rows",
            current=start + len(batch),
            total=total_rows,
        )
    if source_records is not None:
        source_keys = [item[0] for item in source_records]
        record_keys = [item[1] for item in source_records]
        await cur.execute(
            """with scoped(source_key,record_key) as (
              select * from unnest(%s::text[],%s::text[])
            ), source as (
              select value.source_key,value.record_key
              from source_transactions value
              join scoped using(source_key,record_key)
              where coalesce(value.is_deleted,0)=0
            ), fingerprint as (
              select value.source_key,value.record_key
              from business_source_fingerprint_rows value
              join scoped using(source_key,record_key)
              where value.org_id=%s
            )
            select
              count(*) filter(where source.record_key is null) as extra_count,
              count(*) filter(where fingerprint.record_key is null) as missing_count,
              count(source.record_key) as source_count,
              count(fingerprint.record_key) as fingerprint_count
            from source
            full join fingerprint using(source_key,record_key)""",
            (source_keys, record_keys, ORG_ID),
        )
    else:
        fingerprint_scope_sql = "and source_key=%s" if source_key else ""
        fingerprint_scope_params: tuple[Any, ...] = (source_key,) if source_key else ()
        await cur.execute(
            f"""select
              count(*) filter(where source.record_key is null) as extra_count,
              count(*) filter(where fingerprint.record_key is null) as missing_count,
              count(source.record_key) as source_count,
              count(fingerprint.record_key) as fingerprint_count
            from (
              select source_key,record_key from source_transactions
              where coalesce(is_deleted,0)=0 {fingerprint_scope_sql}
            ) source
            full join (
              select source_key,record_key from business_source_fingerprint_rows
              where org_id=%s {fingerprint_scope_sql}
            ) fingerprint using(source_key,record_key)""",
            (*fingerprint_scope_params, ORG_ID, *fingerprint_scope_params),
        )
    identity = await cur.fetchone() or {}
    source_count = int(identity.get("source_count") or 0)
    fingerprint_count = int(identity.get("fingerprint_count") or 0)
    if (
        int(identity.get("missing_count") or 0) != 0
        or int(identity.get("extra_count") or 0) != 0
        or source_count != fingerprint_count
    ):
        raise RuntimeError("source fingerprint identity verification failed")
    await _store_projection_revision(cur, projection_key, output_revision)
    await cur.execute(
        """insert into business_source_fingerprint_outputs(
            output_revision,job_id,job_type,source_key,source_batch_id,row_count,created_at
        ) values(%s,%s,%s,%s,%s,%s,now())""",
        (
            output_revision,
            job_id,
            SOURCE_FINGERPRINT_JOB_TYPE,
            source_key,
            source_batch_id,
            fingerprint_count,
        ),
    )
    return SourceFingerprintResult(
        output_revision=output_revision,
        row_count=fingerprint_count,
    )


async def recalculate_contract_rollups(
    cur: Any,
    job: dict[str, Any],
) -> ContractRollupResult:
    job_id = _text(job.get("job_id"))
    project_ids = _project_ids(job)
    request = job.get("request_scope") or {}
    source_contract_stage = request.get("source_contract_attribution_stage") is True
    changed_contracts = request.get("source_contract_changed_ids")
    if changed_contracts is not None and (not isinstance(changed_contracts, list) or not changed_contracts
            or request.get("source_contract_rebuild") is not True or request.get("scope_kind") != "records"
            or not all(isinstance(cid, str) and cid for cid in changed_contracts) or "source_records" not in request):
        raise ValueError("incremental contract attribution requires audited source scope")
    source_records = source_record_scope(job) if source_contract_stage or changed_contracts is not None else None
    if source_contract_stage:
        from .dependency_scopes import ScopeGuard, validate_projection_scope

        guard = job.get("_dependency_guard")
        if (not isinstance(guard, ScopeGuard) or guard.scope.global_write or not project_ids
                or request.get("scope_version") != 2 or request.get("scope_kind") != "records"
                or not source_records or not job.get("source_batch_id") or "source_schedule_import" in request
                or not set(source_records) <= set(guard.scope.source_records)):
            raise ValueError("ordinary source contract attribution requires exact owned records")
        await validate_projection_scope(cur, guard)
    await checkpoint_job(job, stage="contract_rollups", current=0, total=1)
    await cur.execute(
        """select output_revision,row_count from business_contract_rollup_outputs
        where job_id=%s""",
        (job_id,),
    )
    replay = await cur.fetchone()
    if replay is not None:
        return ContractRollupResult(
            output_revision=int(replay.get("output_revision") or 0),
            row_count=int(replay.get("row_count") or 0),
        )

    if source_contract_stage:
        source_records = await _require_ordinary_source_attribution_input(cur, job, source_records)
    writer = job.get("_dependency_guard")
    if (writer and writer.scope.global_write and not project_ids and source_records is None
            and not request.get("source_contract_rebuild") and not job.get("source_batch_id")):
        from .source_contract_import import refresh_contract_suppliers

        await refresh_contract_suppliers(cur, org_id=ORG_ID)
    output_revision = await _next_projection_revision(cur, CONTRACT_ROLLUP_KEY)
    project_resolver, project_names = await _contract_project_authority(cur)
    await cur.execute(
        """with line_rollup as (
             select l.org_id,l.contract_id,count(l.id) as line_count,
                    count(l.id) filter (
                      where coalesce(l.raw_json,'') !~*
                            '"user_edited"[[:space:]]*:[[:space:]]*(true|"true"|1)'
                    ) as automatic_count,
                    count(l.id) filter (
                      where coalesce(l.raw_json,'') ~*
                            '"user_edited"[[:space:]]*:[[:space:]]*(true|"true"|1)'
                    ) as manual_count,
                    coalesce(sum(coalesce(l.split_amount,0)) filter (
                      where coalesce(l.raw_json,'') ~*
                            '"user_edited"[[:space:]]*:[[:space:]]*(true|"true"|1)'
                    ),0) as manual_amount,
                    coalesce(sum(coalesce(l.split_amount,0)),0) as source_allocated_amount
             from cloud_contract_ledger_lines l
             where l.org_id=%s and coalesce(l.is_deleted,0)=0
               and (%s::text[] is null or l.contract_id=any(%s::text[]))
             group by l.org_id,l.contract_id
           )
           select c.id as contract_id,c.project_id,c.contract_no,c.contract_name,
                  nullif(btrim(c.raw_json),'')::jsonb ? '_source_contract' as source_bound,
                  coalesce(override_vendor.vendor_id,imported_vendor.vendor_id,
                           c.vendor_id) as vendor_id,
                  coalesce(override_vendor.vendor_name,imported_vendor.vendor_name,
                           c.vendor_name) as vendor_name,
                  c.contract_amount,c.contract_status,
                  coalesce(lines.line_count,0) as line_count,
                  case
                    when coalesce(lines.automatic_count,0)>0
                     and coalesce(lines.manual_count,0)>0
                      then greatest(coalesce(c.contract_amount,0),lines.manual_amount)
                    else coalesce(lines.source_allocated_amount,0)
                  end as allocated_amount
           from cloud_contract_ledger c
           left join line_rollup lines
             on lines.org_id=c.org_id and lines.contract_id=c.id
           left join cloud_custom_cell_values vendor_override
             on vendor_override.org_id=c.org_id
            and vendor_override.view_key='contract_ledger'
            and vendor_override.row_key=c.id
            and vendor_override.column_key='recognized_vendor_id'
            and coalesce(vendor_override.is_deleted,0)=0
           left join cloud_vendor_master override_vendor
             on override_vendor.org_id=c.org_id
            and override_vendor.vendor_id=vendor_override.value
            and coalesce(override_vendor.is_deleted,0)=0
           left join cloud_vendor_master imported_vendor
             on imported_vendor.org_id=c.org_id
            and imported_vendor.vendor_id=c.vendor_id
            and coalesce(imported_vendor.is_deleted,0)=0
           where c.org_id=%s and coalesce(c.is_deleted,0)=0
             and (%s::text[] is null or c.id=any(%s::text[]))
           order by c.project_id,c.id""",
        (ORG_ID, changed_contracts, changed_contracts, ORG_ID, changed_contracts, changed_contracts),
    )
    rows = []
    project_scope = set(project_ids)
    bound_ids = set()
    for raw_row in await cur.fetchall():
        row = dict(raw_row)
        project_token = _text(row.get("project_id"))
        source_bound = bool(row.pop("source_bound", False))
        if source_bound:
            bound_ids.add(_text(row.get("contract_id")))
        project_token, _ = contract_project_identity(
            project_token, project_names, project_resolver, source_bound=source_bound)
        if changed_contracts is None and project_scope and project_token not in project_scope:
            continue
        row["project_id"] = project_token
        rows.append(row)
    if source_records != ():
        await _rebuild_contract_attributions(
            cur,
            project_ids=project_ids,
            output_revision=output_revision,
            project_resolver=project_resolver,
            project_name_by_id=project_names,
            job=job,
            source_records=source_records,
        )
    if source_contract_stage:
        from .vendor_supplier_jobs import _publish_resolved_leaf_difference

        await _publish_resolved_leaf_difference(cur, job, guard, source_key=job["source_key"],
            source_records=source_records, repairing=False, source_contract_stage=True)
        await validate_projection_scope(cur, guard)
    if changed_contracts is not None:
        await cur.execute("delete from business_contract_rollup_rows where org_id=%s and contract_id=any(%s)",
                          (ORG_ID, changed_contracts))
    elif project_ids:
        scoped_contract_ids = {
            _text(row.get("contract_id"))
            for row in rows
            if _text(row.get("contract_id"))
        }
        await cur.execute(
            """select contract_id,project_id
            from business_contract_rollup_rows
            where org_id=%s
            order by contract_id""",
            (ORG_ID,),
        )
        for old_row in await cur.fetchall():
            # The removal side must use the same identity as the rebuild.
            # An SFH raw address can resemble a different, newly eligible
            # standard project without belonging to its financial scope.
            old_contract_id = _text(old_row.get("contract_id"))
            old_project = _text(old_row.get("project_id"))
            old_project, _ = contract_project_identity(
                old_project, project_names, project_resolver, source_bound=old_contract_id in bound_ids)
            if old_project in project_scope and old_contract_id:
                scoped_contract_ids.add(old_contract_id)
        await cur.execute(
            """delete from business_contract_rollup_rows
            where org_id=%s
              and (project_id=any(%s::text[])
                   or contract_id=any(%s::text[]))""",
            (ORG_ID, list(project_ids), sorted(scoped_contract_ids)),
        )
    else:
        await cur.execute(
            "delete from business_contract_rollup_rows where org_id=%s",
            (ORG_ID,),
        )
    total_rows = max(1, len(rows))
    for index, row in enumerate(rows, start=1):
        contract_amount = _decimal(row.get("contract_amount"))
        allocated_amount = _decimal(row.get("allocated_amount"))
        values = {
            "currency": BASE_CURRENCY,
            "contract_id": _text(row.get("contract_id")),
            "project_id": _text(row.get("project_id")),
            "contract_no": _text(row.get("contract_no")),
            "contract_name": _text(row.get("contract_name")),
            "vendor_id": _text(row.get("vendor_id")),
            "vendor_name": _text(row.get("vendor_name")),
            "contract_status": _text(row.get("contract_status")),
            "contract_amount": float(contract_amount),
            "allocated_amount": float(allocated_amount),
            "unallocated_amount": float(contract_amount - allocated_amount),
            "line_count": int(row.get("line_count") or 0),
        }
        await cur.execute(
            """insert into business_contract_rollup_rows(
                org_id,contract_id,project_id,values,output_revision,updated_at
            ) values(%s,%s,%s,%s::jsonb,%s,now())""",
            (
                ORG_ID,
                values["contract_id"],
                values["project_id"],
                _json(values),
                output_revision,
            ),
        )
        if index % 100 == 0 or index == len(rows):
            await checkpoint_job(
                job,
                stage="contract_rollups",
                current=index,
                total=total_rows,
            )
    await _store_projection_revision(cur, CONTRACT_ROLLUP_KEY, output_revision)
    await cur.execute(
        """insert into business_contract_rollup_outputs(
            output_revision,job_id,job_type,project_ids,row_count,created_at
        ) values(%s,%s,%s,%s::jsonb,%s,now())""",
        (
            output_revision,
            job_id,
            CONTRACT_ROLLUP_JOB_TYPE,
            _json(list(project_ids)),
            len(rows),
        ),
    )
    return ContractRollupResult(output_revision=output_revision, row_count=len(rows))


async def _require_ordinary_source_attribution_input(cur, job, source_records):
    """Only publish records still owned by this split, preserving newer completed work."""
    from .flow_attribution_provenance import (
        COMPLETED_ATTRIBUTION_SUCCESSORS_SQL,
        project_import_successors,
    )

    covered = await project_import_successors(cur, job, source_records, ORG_ID)
    if covered:
        source_records = tuple(pair for pair in source_records if pair not in covered)
    if await _ordinary_attribution_matches(cur, job, source_records):
        return source_records
    from psycopg.types.json import Jsonb

    from .project_publication_inputs import ProjectPublicationInputsChanged

    scope = Jsonb([{"source_key": src, "record_key": key} for src, key in source_records])
    await cur.execute(
        """with old as (
            select output_revision,request_scope from business_compute_jobs
            where audit_id=%s and operation_id=%s and source_batch_id=%s
              and job_type='rebuild_split_rows' and status='succeeded'),
        record_revisions as (
            select key.source_key,key.record_key,source.source_batch_id as record_batch,
                   array_agg(distinct l.output_revision order by l.output_revision) as revisions,
                   max(l.output_revision) as current_revision,old.output_revision+1 as minimum_split_revision
            from jsonb_to_recordset(%s) key(source_key text,record_key text)
            join source_transactions source using(source_key,record_key)
            join business_flow_projection_leaf_rows l using(org_id,source_key,record_key) cross join old
            where source.org_id=%s and source.is_deleted=0
              and old.request_scope->'source_records' @> jsonb_build_array(to_jsonb(key))
            group by key.source_key,key.record_key,source.source_batch_id,old.output_revision
            having min(l.output_revision)>old.output_revision and bool_or(l.is_leaf)
               and bool_and(l.source_batch_id is not distinct from source.source_batch_id)),
        leaves as (
            select source_key,record_key,record_batch,current_revision as revision from record_revisions
            where cardinality(revisions)=1),
        producers as (
            select leaf.source_key,leaf.record_key,leaf.revision,flow.audit_id,flow.operation_id,flow.source_batch_id,
                   flow.source_key as import_source,flow.request_scope as scope,vendor.output_revision as record_vendor_revision,
                   jsonb_build_array(jsonb_build_object('source_key',leaf.source_key,'record_key',leaf.record_key)) as pair
            from leaves leaf join business_compute_jobs flow on flow.output_revision=leaf.revision
              and flow.job_type='rebuild_split_rows' and flow.status='succeeded' and flow.cancel_requested_at is null
              and flow.request_scope->'source_records' @> jsonb_build_array(jsonb_build_object(
                  'source_key',leaf.source_key,'record_key',leaf.record_key))
            join business_flow_projection_outputs split on split.output_revision=leaf.revision
              and split.source_key=flow.source_key and split.source_batch_id=flow.source_batch_id
            left join business_vendor_resolution_rows vendor on vendor.org_id=%s
              and (vendor.source_key,vendor.record_key)=(leaf.source_key,leaf.record_key)
              and vendor.source_batch_id=leaf.record_batch and vendor.flow_output_revision=leaf.revision)
        select leaf.source_key,leaf.record_key,
               case when v.status='succeeded' and v.output_detail->>'source_contract_attribution_job_id' is not null
                    then contract.status else v.status end as owner_state,
               v.status='succeeded' and (vendor_receipt.flow_output_revision=leaf.revision
                 or (vendor_receipt.flow_output_revision>leaf.revision and leaf.record_vendor_revision=v.output_revision)) and
                 (v.output_detail->>'source_contract_attribution_job_id' is null
                  or (contract.status='succeeded' and receipt.output_revision>0)) as settled
        from producers leaf
        join business_mutations audit on (audit.audit_id,audit.operation_id)=(leaf.audit_id,leaf.operation_id)
          and audit.operation='import' and audit.entity_type='source_rows' and audit.entity_id=leaf.import_source
          and audit.payload->>'source_batch_id'=leaf.source_batch_id and leaf.scope->>'scope_kind'='records'
        join business_compute_jobs v on (v.audit_id,v.operation_id,v.source_batch_id)=
            (leaf.audit_id,leaf.operation_id,leaf.source_batch_id) and v.job_type='rebuild_vendor_resolution'
          and v.request_scope->'source_records' @> leaf.pair
        left join business_vendor_resolution_outputs vendor_receipt on vendor_receipt.job_id=v.job_id
          and vendor_receipt.output_revision=v.output_revision and vendor_receipt.source_batch_id=v.source_batch_id
        left join business_compute_jobs contract on contract.job_id=v.output_detail->>'source_contract_attribution_job_id'
          and contract.operation_id=v.operation_id and contract.audit_id=v.audit_id
          and contract.source_batch_id=v.source_batch_id and contract.job_type='recalculate_contract_rollups'
          and contract.request_scope->>'source_contract_attribution_stage'='true'
          and contract.request_scope->'source_records' @> leaf.pair
        left join business_contract_rollup_outputs receipt on receipt.job_id=contract.job_id
          and receipt.output_revision=contract.output_revision
        union all
        select leaf.source_key,leaf.record_key,contract.status,
               contract.status='succeeded' and receipt.output_revision>0
        from producers leaf
        join business_mutations audit using(audit_id,operation_id)
        join business_compute_jobs v on (v.audit_id,v.operation_id,v.source_batch_id)=
          (leaf.audit_id,leaf.operation_id,leaf.source_batch_id)
          and v.job_type='rebuild_vendor_resolution' and v.status='succeeded'
          and v.cancel_requested_at is null and v.source_key=leaf.import_source
          and v.request_scope->'source_records'='[]'::jsonb
        join business_vendor_resolution_outputs vr on vr.job_id=v.job_id and vr.output_revision=v.output_revision
          and vr.source_batch_id=v.source_batch_id and (vr.flow_output_revision=leaf.revision
            or (vr.flow_output_revision>leaf.revision and leaf.record_vendor_revision=v.output_revision))
        join business_compute_jobs contract on contract.audit_id=v.audit_id and contract.operation_id=v.operation_id
          and contract.source_batch_id=v.source_batch_id and contract.source_key=v.source_key
          and contract.job_type='recalculate_contract_rollups' and contract.cancel_requested_at is null
          and contract.request_scope->>'source_global_vendor_job_id'=v.job_id
          and contract.request_scope->>'source_contract_attribution_stage'='true'
          and contract.request_scope->'source_records'=leaf.scope->'source_records'
        left join business_contract_rollup_outputs receipt on receipt.job_id=contract.job_id
          and receipt.output_revision=contract.output_revision
        where leaf.scope->>'scope_version' is null and audit.operation='import' and audit.entity_type='source_rows'
          and audit.entity_id=leaf.import_source and audit.payload->>'source_batch_id'=leaf.source_batch_id
        union all
        select leaf.source_key,leaf.record_key,contract.status,contract.status='succeeded' and receipt.output_revision>0
        from producers leaf join business_mutations audit using(audit_id,operation_id)
        join business_compute_jobs contract using(audit_id,operation_id)
        left join business_contract_rollup_outputs receipt on receipt.job_id=contract.job_id
          and receipt.output_revision=contract.output_revision
        where audit.operation='import' and audit.entity_type='contract_ledger'
          and audit.entity_id='contract_ledger' and leaf.scope->>'source_contract_rebuild'='true'
          and contract.job_type='recalculate_contract_rollups'
          and contract.request_scope->>'source_contract_rebuild'='true'
          and ((contract.request_scope->>'scope_kind'='global'
            and leaf.scope->'source_schedule_import'->>'source_id'='sfh_contracts'
            and contract.request_scope->'source_schedule_import'=leaf.scope->'source_schedule_import')
          or (contract.request_scope->>'scope_kind'='records'
            and contract.request_scope->'source_contract_changed_ids'=leaf.scope->'source_contract_changed_ids'
            and contract.request_scope->'source_records' @> leaf.pair
            and contract.request_scope->'source_schedule_import' is not distinct from leaf.scope->'source_schedule_import'))
        union all
""" + COMPLETED_ATTRIBUTION_SUCCESSORS_SQL,
        (job["audit_id"], job["operation_id"], job["source_batch_id"], scope, ORG_ID, ORG_ID, ORG_ID),
    )
    completed = set()
    for row in await cur.fetchall():
        if row["settled"]:
            completed.add((row["source_key"], row["record_key"]))
        elif row["owner_state"] in {"queued", "leased", "running", "failed"}:
            raise ProjectPublicationInputsChanged("waiting for the newer source attribution")
    remaining = tuple(pair for pair in source_records if pair not in completed)
    if not completed or not await _ordinary_attribution_matches(cur, job, remaining):
        raise ValueError("ordinary source contract attribution input was superseded")
    return remaining


async def _ordinary_attribution_matches(cur, job, source_records):
    keys, records = [r[0] for r in source_records], [r[1] for r in source_records]
    await cur.execute("""with scoped(source_key,record_key) as (
        select * from unnest(%s::text[],%s::text[])),
        upstream as (
          select flow.output_revision,audit.revision as source_revision,flow.source_key,
            flow.request_scope->'source_records' as owned,
            audit.payload#>'{source_import_response,response,changed_record_keys}' as changed,
            audit.payload#>'{ramp_reconciliation,source_attribution_promotions}' as promotions
          from business_compute_jobs flow join business_mutations audit
            on audit.audit_id=flow.audit_id and audit.operation_id=flow.operation_id
          where flow.audit_id=%s and flow.operation_id=%s
            and flow.job_type='rebuild_split_rows' and flow.status='succeeded'
            and flow.source_key=%s and flow.source_batch_id=%s
            and flow.output_revision>0
            and audit.operation='import' and audit.entity_type='source_rows' and audit.entity_id=%s
            and audit.payload->>'source_batch_id'=%s),
        allowed_missing as (
          select old.source_key,old.record_key from upstream
          cross join lateral jsonb_to_recordset(coalesce(promotions,'[]'::jsonb))
            as proof(old_record_key text,new_record_key text)
          join scoped old on old.source_key='ramp' and old.record_key=proof.old_record_key
          join scoped target on target.source_key=old.source_key and target.record_key=proof.new_record_key
          join source_transactions replacement on replacement.source_key=target.source_key
            and replacement.record_key=target.record_key
          where target.record_key<>old.record_key and replacement.revision=upstream.source_revision
            and coalesce(replacement.is_deleted,0)=0
          group by old.source_key,old.record_key having count(*)=1)
        select (select count(*) from upstream)=1 and not exists(
          select 1 from scoped
          left join source_transactions source using(source_key,record_key)
          left join allowed_missing using(source_key,record_key)
          cross join upstream
          where not coalesce(upstream.owned @> jsonb_build_array(jsonb_build_object(
                    'source_key',scoped.source_key,'record_key',scoped.record_key)), false)
             or (source.revision is distinct from upstream.source_revision
                 and (source.record_key is not null or allowed_missing.record_key is null)
                 and not coalesce((source.org_id=%s and coalesce(source.is_deleted,0)=0
                     and jsonb_typeof(upstream.changed)='array'
                     and (scoped.source_key<>upstream.source_key or not (upstream.changed ? scoped.record_key))
                     and exists (select 1 from business_flow_projection_leaf_rows peer
                       where peer.org_id=source.org_id and peer.source_key=source.source_key
                         and peer.record_key=source.record_key and peer.is_leaf
                         and peer.source_batch_id=source.source_batch_id
                         and peer.output_revision=upstream.output_revision)),false))) and not exists(
          select 1 from business_flow_projection_leaf_rows leaf
          join scoped using(source_key,record_key) cross join upstream
          where leaf.org_id=%s and leaf.output_revision<>upstream.output_revision) as matches""",
        (keys, records, job["audit_id"], job["operation_id"], job["source_key"],
         job["source_batch_id"], job["source_key"], job["source_batch_id"], ORG_ID, ORG_ID))
    return bool((await cur.fetchone() or {}).get("matches"))


async def _contract_project_authority(cur):
    from .flow_leaf_projection import _project_authority_rows

    rows = await _project_authority_rows(cur, include_original_names=True)
    return contract_project_resolver(rows), {row["project_id"]: row["project_name"] for row in rows if row.get("project_id")}


def _attribution_source_supplier_name(row: dict[str, Any]) -> str:
    """Use the same source-bound supplier observation as FLOW/vendor rebuild."""
    if row.get("supplier_recognition_state") != "unmatched" or row.get("vendor_is_manual"):
        return ""
    if row.get("vendor_recognition_schema_version") in ("vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16"):
        return _text(row.get("vendor_name"))
    from costflow.integrations.source_flow_evidence import source_supplier_name

    return _text(source_supplier_name(row))


async def _rebuild_contract_attributions(
    cur: Any,
    *,
    project_ids: tuple[str, ...],
    output_revision: int,
    project_resolver: ProjectResolver | None = None,
    project_name_by_id: dict[str, str] | None = None,
    job: dict | None = None,
    source_records: tuple[tuple[str, str], ...] | None = None,
) -> None:
    """Persist the shared pure contract matcher result for authoritative reads."""
    if source_records == ():
        raise ValueError("an empty attribution record scope must not widen to all")
    scoped_sql = ("and (leaf.source_key,leaf.record_key) in "
                  "(select * from unnest(%s::text[],%s::text[]))" if source_records is not None else "")
    scoped_params = (([r[0] for r in source_records], [r[1] for r in source_records])
                     if source_records is not None else ())
    from .financial_authority import p1_effective_in_dynamic_sql
    default_include = p1_effective_in_dynamic_sql(source_alias="source", cell_alias="cell")
    include = leaf_override_sql("include_in_dynamic", f"case when {default_include} then 'yes' else 'no' end")
    await cur.execute(
        f"""select leaf.row_id,leaf.source_key,leaf.record_key,leaf.org_id,leaf.output_revision,({include})='yes' as participates_in_cost,{project_group_sql()} as recognized_project_id,
          coalesce(leaf.recognized_project_name,'') as project_name,
          {effective_recognized_code_sql()} as cost_code,
          leaf.split_amount,
          leaf.contract_allocation,leaf.warning_flags,
          (leaf.recognized_cost_code_state in ('user','manual_override') or
            (coalesce(nullif(manual.leaf_overrides_json,''),'{{}}')::jsonb
              ?| array['recognized_cost_code','attributed_contract'])) as code_is_manual,
          (coalesce(nullif(manual.leaf_overrides_json,''),'{{}}')::jsonb ? 'attributed_contract') as contract_is_manual,
          {leaf_override_sql("recognized_vendor_id", "coalesce(vendor.recognized_vendor_id,'')")} as vendor_id,
          {leaf_override_sql("recognized_vendor_name", recognized_vendor_caption_sql())} as vendor_name,
          (coalesce(vendor.is_user_override,false) or
            (coalesce(nullif(manual.leaf_overrides_json,''),'{{}}')::jsonb
              ?| array['recognized_vendor_id','recognized_vendor_name'])) as vendor_is_manual,
          {leaf_override_sql("recognized_vendor_id", "coalesce(vendor.recognized_vendor_id,'')")} as current_vendor_id,
          leaf.recognized_project_state as current_project_state,
          leaf.cost_code as materialized_base_cost_code,
          vendor.recognized_vendor_state as supplier_recognition_state,vendor.recognition_schema_version as vendor_recognition_schema_version,
          source.source_record_id,source.request_no,source.amount,source.status,
          case when vendor.recognized_vendor_state='unmatched' then source.payee end as payee,
          case when vendor.recognized_vendor_state='unmatched' and source.source_key='payment_lark'
            then coalesce(nullif(source.raw_json::text,''),'{{}}')::jsonb->'_original_form'
          end as original_form,
          concat_ws(' ',source.desc_details,source.desc_reason) as detail
        from business_flow_projection_leaf_rows leaf
        join source_transactions source using(source_key,record_key)
        left join split_rows manual on manual.org_id=leaf.org_id and manual.row_id=leaf.row_id
          and coalesce(manual.is_deleted,0)=0
        left join business_vendor_resolution_rows vendor
          on vendor.org_id=leaf.org_id and vendor.source_key=leaf.source_key
         and vendor.record_key=leaf.record_key
        left join cell_state cell
          on cell.org_id=leaf.org_id and cell.record_id=leaf.record_id
         and cell.column='include_in_dynamic' and coalesce(cell.is_deleted,0)=0
        where leaf.org_id=%s and leaf.is_leaf=true and coalesce(source.is_deleted,0)=0
          and {source_currency_cost_eligible_sql()}
          and (leaf.recognized_project_state in ('confirmed','suggested','manual_override','user')
               or nullif(btrim(leaf.recognized_project_id),'') is null)
          and {project_group_sql()} is not null
          and (cardinality(%s::text[])=0 or {project_group_sql()}=any(%s::text[]))
          {scoped_sql}
        order by leaf.row_id""",
        (ORG_ID, list(project_ids), list(project_ids), *scoped_params),
    )
    from costflow.services.contract_source_allocation import effective_supplier_key

    leaf_rows = [dict(row) for row in await cur.fetchall()]
    for row in leaf_rows:
        row["vendor_id"] = effective_supplier_key({
            "recognized_vendor_id": row.get("vendor_id"),
            "recognized_vendor_state": row.get("supplier_recognition_state"),
            "vendor_is_manual": row.get("vendor_is_manual"),
        }, _json_object(row.get("contract_allocation")))
    leaves = [
        LeafKey(
            row_id=_text(row.get("row_id")),
            code=_text(row.get("cost_code")),
            project=_text(row.get("project_name")),
            vendor=_text(row.get("vendor_name")),
            amount=float(_decimal(row.get("split_amount"))),
            detail=_text(row.get("detail")),
            project_id=_text(row.get("recognized_project_id")),
            vendor_id=_text(row.get("vendor_id")),
            vendor_is_manual=bool(row.get("vendor_is_manual")),
            vendor_resolved=bool(row.get("supplier_recognition_state")),
            source_supplier_name=_attribution_source_supplier_name(row),
            participates_in_cost=bool(row.get("participates_in_cost")),
            contract_allocation=_json_object(row.get("contract_allocation")),
            warning_flags=_contract_warning_flags(row.get("warning_flags")),
        )
        for row in leaf_rows
    ]
    if project_resolver is None or project_name_by_id is None:
        project_resolver, project_name_by_id = await _contract_project_authority(cur)

    from .flow_leaf_projection import contract_vendor_name_ambiguity_sql

    vendor_name = "coalesce(override_vendor.vendor_name,imported_vendor.vendor_name,c.vendor_name)"
    ambiguous_name = contract_vendor_name_ambiguity_sql("c.org_id", vendor_name)
    await cur.execute(
        f"""select c.id,c.contract_name,
          {vendor_name} as vendor_name,{ambiguous_name} as vendor_name_ambiguous,
          c.project_id,c.vendor_id,c.raw_json as contract_raw_json,
          imported_vendor.vendor_id as active_vendor_id,vendor_override.value as vendor_override_id,
          override_vendor.vendor_id as active_override_vendor_id,
          l.id as line_id,l.project_id as line_project_id,
          c.contract_amount,c.signed_date,c.contract_status,
          c.contracting_method,c.award_status,
          l.scope_cost_code,l.split_amount
        from cloud_contract_ledger c
        left join cloud_contract_ledger_lines l
          on l.org_id=c.org_id and l.contract_id=c.id and coalesce(l.is_deleted,0)=0
        left join cloud_custom_cell_values vendor_override
          on vendor_override.org_id=c.org_id
         and vendor_override.view_key='contract_ledger'
         and vendor_override.row_key=c.id
         and vendor_override.column_key='recognized_vendor_id'
         and coalesce(vendor_override.is_deleted,0)=0
        left join cloud_vendor_master override_vendor
          on override_vendor.org_id=c.org_id
         and override_vendor.vendor_id=vendor_override.value
         and coalesce(override_vendor.is_deleted,0)=0
        left join cloud_vendor_master imported_vendor
          on imported_vendor.org_id=c.org_id
         and imported_vendor.vendor_id=c.vendor_id
         and coalesce(imported_vendor.is_deleted,0)=0
        where c.org_id=%s and coalesce(c.is_deleted,0)=0
        order by c.id,l.id""",
        (ORG_ID,),
    )
    contract_rows = [dict(row) for row in await cur.fetchall()]
    physical_lines = {}
    for row in contract_rows:
        if _text(row.get("line_id")):
            physical_lines.setdefault(_text(row.get("id")), []).append(row)
    contracts_by_key: dict[tuple[str, str], LedgerContract] = {}
    for row in contract_rows:
        contract_id = _text(row.get("id"))
        packet = source_contract_packet_from_raw(row.get("contract_raw_json"))
        project_id, project_name = contract_project_identity(
            _text(row.get("line_project_id") or row.get("project_id")), project_name_by_id, project_resolver,
            source_bound=packet is not None,
        )
        contract_key = (contract_id, project_name)
        contract = contracts_by_key.get(contract_key)
        if contract is None:
            contract = LedgerContract(
                contract_id=contract_id,
                name=_text(row.get("contract_name")),
                vendor=_text(row.get("vendor_name")),
                project=project_name,
                amount=float(_decimal(row.get("contract_amount"))),
                signed_date=_text(row.get("signed_date")),
                contract_method=_text(row.get("contracting_method")),
                award_status=_text(row.get("award_status")),
                raw=row.get("contract_raw_json"),
                lines=[],
                project_id=project_id,
                vendor_id=_text(row.get("vendor_id") if packet is not None else
                                row.get("active_override_vendor_id") or row.get("active_vendor_id")),
                vendor_name_ambiguous=bool(row.get("vendor_name_ambiguous")),
                source_packet=packet,
                physical_lines=physical_lines.get(contract_id, []),
            )
            contracts_by_key[contract_key] = contract
        scope_cost_code = _text(row.get("scope_cost_code"))
        if (
            _text(row.get("line_id"))
            or scope_cost_code
            or row.get("split_amount") is not None
        ):
            contract.lines.append(
                (scope_cost_code, float(_decimal(row.get("split_amount"))))
            )
    await cur.execute(
        """select row_id,contract_ids_json,raw_json from cloud_contract_row_overrides
        where org_id=%s and coalesce(is_deleted,0)=0""",
        (ORG_ID,),
    )
    overrides: dict[str, list[str]] = {}
    from costflow.services.contract_override_state import pending_contract_restore

    for row in await cur.fetchall():
        try:
            values = json.loads(_text(row.get("contract_ids_json")) or "[]")
        except json.JSONDecodeError as exc:
            raise RuntimeError("contract override JSON is invalid") from exc
        if not isinstance(values, list):
            raise RuntimeError("contract override JSON must be an array")
        # Keep the override present: unresolved choices lock out automatic
        # matching without deleting the original IDs or excluding the expense.
        overrides[_text(row.get("row_id"))] = (
            [] if pending_contract_restore(row.get("raw_json")) is not None
            else [_text(value) for value in values if _text(value)]
        )
    await cur.execute(
        "select code from cloud_cost_code_dict where org_id=%s and coalesce(is_deleted,0)=0",
        (ORG_ID,),
    )
    dictionary = frozenset(_text(row.get("code")) for row in await cur.fetchall())
    physical_matches = {}
    leaves = await _synchronize_automatic_leaf_allocations(
        cur, leaves, list(contracts_by_key.values()), overrides, dictionary,
        protected_row_ids={_text(row.get("row_id")) for row in leaf_rows if row.get("code_is_manual")},
        leaf_rows=leaf_rows, job=job, physical_matches=physical_matches,
        current_projects=frozenset(project_name_by_id),
    )
    matching = match_contracts(
        [leaf for leaf in leaves if leaf.row_id not in physical_matches],
        list(contracts_by_key.values()), overrides, cost_code_dictionary=dictionary
    )
    apply_physical_singleton_matches(matching, physical_matches)
    matched = matching.contracts_by_row
    if source_records is not None:
        # Include earlier resolved leaves removed by a new split tree. Their
        # record-bound fingerprints remain until this phase publishes outputs.
        # Never clear all other leaves in the same project.
        await cur.execute("""with scoped(source_key,record_key) as (
              select * from unnest(%s::text[],%s::text[])), owned_rows as (
              select leaf.row_id from business_flow_projection_leaf_rows leaf
                join scoped using(source_key,record_key) where leaf.org_id=%s
              union
              select baseline.row_id from business_flow_leaf_financial_fingerprints baseline
                join scoped using(source_key,record_key) where baseline.org_id=%s)
            delete from business_contract_attribution_rows attribution
            where attribution.org_id=%s and attribution.row_id in (select row_id from owned_rows)""",
            (*scoped_params, ORG_ID, ORG_ID, ORG_ID))
    elif project_ids:
        # A stable row identity can move between independently rebuilt project
        # batches. Remove its previous attribution even if its old project is
        # outside this batch, including leaves that are no longer matchable.
        # Keep the old-project predicate to clear removed/superseded leaves too.
        await cur.execute(
            f"""delete from business_contract_attribution_rows
            where org_id=%s and (project_id=any(%s::text[]) or row_id in (
              select leaf.row_id from business_flow_projection_leaf_rows leaf
              where leaf.org_id=%s and leaf.is_leaf=true
                and {project_group_sql()}=any(%s::text[])
            ))""",
            (ORG_ID, list(project_ids), ORG_ID, list(project_ids)),
        )
    else:
        await cur.execute(
            "delete from business_contract_attribution_rows where org_id=%s",
            (ORG_ID,),
        )
    if matched or matching.allocations_by_row:
        project_by_row = {
            _text(row.get("row_id")): _text(row.get("recognized_project_id"))
            for row in leaf_rows
        }
        await cur.executemany(
            """insert into business_contract_attribution_rows(
              org_id,row_id,project_id,contract_ids_json,allocations_json,output_revision,updated_at
            ) values(%s,%s,%s,%s,%s,%s,now())""",
            [
                (
                    ORG_ID,
                    row_id,
                    project_by_row.get(row_id, ""),
                    _json(_matched_contract_ids(matched.get(row_id, {}))),
                    _json([asdict(item) for item in matching.allocations_by_row.get(row_id, ())]),
                    output_revision,
                )
                for row_id in sorted(set(matched) | set(matching.allocations_by_row))
            ],
        )

    if source_records is None and job and job.get("_automatic_allocation_source_records"):
        from .flow_financial_changes import publish_resolved_financial_leaf_outputs

        job["_resolved_financial_leaf_difference"] = await publish_resolved_financial_leaf_outputs(
            cur, org_id=ORG_ID, source_key="", source_records=job["_automatic_allocation_source_records"])


async def _physical_vendor_binding_snapshot(cur, pairs):
    """Re-use the scalar writer's vendor proof also for no-change deductions."""
    if not pairs:
        return {}
    from .vendor_supplier_jobs import VENDOR_RECOGNITION_SCHEMA_VERSION

    await cur.execute("""with selected(source_key,record_key) as (
        select * from unnest(%s::text[],%s::text[])
      )
      select r.source_key,r.record_key,r.recognized_vendor_id
      from selected join business_vendor_resolution_rows r using(source_key,record_key)
      join source_transactions s on s.org_id=r.org_id and s.source_key=r.source_key
        and s.record_key=r.record_key and coalesce(s.is_deleted,0)=0
      where r.org_id=%s and r.recognized_vendor_state='confirmed'
        and r.source_batch_id is not distinct from s.source_batch_id
        and btrim(coalesce(r.raw_payee,''))=btrim(coalesce(s.payee,''))
        and r.effective_match_key is not null and r.recognition_schema_version=%s
        and r.flow_output_revision=(select max(l.output_revision)
          from business_flow_projection_leaf_rows l
          where l.org_id=r.org_id and l.source_key=r.source_key and l.record_key=r.record_key and l.is_leaf)
      order by r.source_key,r.record_key""",
      ([key[0] for key in pairs], [key[1] for key in pairs], ORG_ID, VENDOR_RECOGNITION_SCHEMA_VERSION))
    return {(row["source_key"], row["record_key"]): row["recognized_vendor_id"]
            for row in await cur.fetchall()}


async def _synchronize_automatic_leaf_allocations(cur, leaves, contracts, overrides, dictionary, *, protected_row_ids,
                                                  leaf_rows=(), job=None, physical_matches=None, current_projects=()):
    """Save a single automatic scope correction before attribution reads it.

    This runs in the existing contract job transaction and project scope. It
    changes neither amounts nor topology nor any split_rows/manual input. A
    multi-code result still requires the normal SplitEngine projection rebuild.
    """
    from dataclasses import replace

    from costflow.services.contract_matching import (
        PHYSICAL_SINGLETON_BASIS,
        assess_ledger_source_contract,
        physical_singleton_flow_choice,
        verified_physical_singleton_candidates,
    )
    from costflow.services.contract_source_allocation import (
        FlowAllocation,
        contract_supplier_pools,
        money_minor,
        source_supplier_name_key,
    )

    from .flow_leaf_projection import automatic_leaf_allocation

    assessments = tuple({c.contract_id: assess_ledger_source_contract(c, dictionary)
        for c in contracts if c.source_packet is not None}.values())
    candidates = contract_supplier_pools(assessments)
    by_contract = {a.contract.contract_id: a.contract.supplier_key for a in assessments}
    physical, complex_scopes = (verified_physical_singleton_candidates(contracts, dictionary, project_ids=current_projects)
                                if physical_matches is not None else ({}, set()))
    competitors = complex_scopes | {(line.project_id, a.contract.supplier_key)
                                    for a in assessments if a.eligible and a.contract.supplier_key
                                    for line in a.contract.details}
    competing_names = {(line.project_id, key) for a in assessments if a.eligible and not a.contract.supplier_key
                       if (key := source_supplier_name_key(a.contract.source_supplier_name))
                       for line in a.contract.details}
    vendors = {_text(row.get("row_id")): _text(row.get("current_vendor_id")) for row in leaf_rows
               if row.get("current_project_state") in {"confirmed", "manual_override", "user"}
               and row.get("supplier_recognition_state") == "confirmed"}
    authority_rows = {row["row_id"]: row for row in leaf_rows}
    vendor_pairs = {leaf.row_id: (authority_rows[leaf.row_id]["source_key"], authority_rows[leaf.row_id]["record_key"])
                    for leaf in leaves if physical_matches is not None and leaf.row_id in vendors
                    and vendors[leaf.row_id] == leaf.vendor_id
                    and leaf.row_id not in protected_row_ids and leaf.row_id not in overrides
                    and ((leaf.project_id, vendors[leaf.row_id]) in physical
                         or (leaf.contract_allocation or {}).get("basis") == PHYSICAL_SINGLETON_BASIS)}
    live_vendors = await _physical_vendor_binding_snapshot(cur, tuple(sorted(set(vendor_pairs.values()))))
    refreshed = []
    writes = []
    for leaf in leaves:
        previous = leaf.contract_allocation or {}
        from costflow.services.contract_source_allocation import selected_expense_work

        code_locked = leaf.row_id in protected_row_ids
        baseline = authority_rows.get(leaf.row_id, {}).get("materialized_base_cost_code")
        # The split writer stores the selected expense independently of both
        # the automatic caption and the deductible contract line. Repair drift
        # only when the original item, project, amount and base agree.
        restore_expense = (not code_locked and leaf.row_id not in overrides and baseline in dictionary
                and baseline != leaf.code and selected_expense_work(previous, baseline)
                and previous.get("project_id") == leaf.project_id
                and previous.get("amount_minor") == money_minor(leaf.amount))
        if restore_expense:
            leaf = replace(leaf, code=baseline)
        selected_expense = selected_expense_work(previous, leaf.code)
        assigned = previous.get("contract_id")
        changed_owner = bool(assigned in by_contract and leaf.vendor_id and by_contract[assigned] != leaf.vendor_id)
        rebind_only = (code_locked and (changed_owner or "supplier_key" in previous and previous["supplier_key"] != leaf.vendor_id)
                       and authority_rows.get(leaf.row_id, {}).get("contract_is_manual") is False)
        if leaf.row_id in overrides or (code_locked and not rebind_only):
            refreshed.append(leaf)
            continue
        pool = candidates(leaf.project_id, leaf.vendor_id, leaf.source_supplier_name)
        was_physical = previous.get("basis") == PHYSICAL_SINGLETON_BASIS
        vendor = vendors.get(leaf.row_id, "")
        # The correction writer cannot change leaf.cost_code. Require the old
        # effective code to equal that independently materialized authority,
        # or a previous server marker to agree with the same stable leaf.
        base_matches = (isinstance(baseline, str) and baseline ==
                        (previous.get("pre_physical_code") if was_physical else leaf.code))
        vendor_live = bool(vendor and live_vendors.get(vendor_pairs.get(leaf.row_id)) == vendor)
        choice = physical_singleton_flow_choice(leaf, physical, competitors,
            authoritative_vendor_id=vendor, competing_names=competing_names
        ) if physical_matches is not None and base_matches and vendor_live and not selected_expense else None
        if choice is not None:
            contract, selected = choice
            physical_matches[leaf.row_id] = choice
            allocation = {**previous, **asdict(selected), "supplier_key": contract.vendor_id,
                          "pre_physical_code": baseline}
            # PostgreSQL's JSON reader returns the list form.
            allocation["contract_line_ids"] = list(allocation["contract_line_ids"])
        else:
            if physical_matches is not None and was_physical:
                if not vendor_live:
                    # Confirmed-looking but unverified old input cannot retain
                    # an automatic deduction; source code stays untouched.
                    physical_matches[leaf.row_id] = (None, FlowAllocation(leaf.row_id,
                        leaf.project_id, leaf.code, money_minor(leaf.amount),
                        basis="physical_contract_supplier_binding_unverified"))
                    refreshed.append(leaf)
                    continue
                # Recheck old physical choices; a new competing row or deletion
                # may not retain a stale contract ID merely because code/amount agree.
                # Keep the original item evidence available to the normal allocator.
                if not base_matches:
                    # No trustworthy correction history: keep the persisted
                    # code unmodified, but do not silently retain a deduction.
                    physical_matches[leaf.row_id] = (None, FlowAllocation(leaf.row_id,
                        leaf.project_id, leaf.code, money_minor(leaf.amount),
                        basis="physical_contract_original_code_unverified"))
                    refreshed.append(leaf)
                    continue
                payload = {key: previous[key] for key in ("source_item_id", "source_work")
                           if key in previous}
                allocation = automatic_leaf_allocation(
                    replace(leaf, code=baseline, contract_allocation=payload), pool)
                if allocation is None:
                    retired = FlowAllocation(previous.get("source_item_id") or leaf.row_id,
                        leaf.project_id, baseline, money_minor(leaf.amount),
                        basis="physical_contract_not_unique_or_ineligible")
                    physical_matches[leaf.row_id] = (None, retired)
                    allocation = {**payload, **asdict(retired), "contract_line_ids": []}
            else:
                allocation = automatic_leaf_allocation(leaf, pool, code_protected=code_locked, changed_owner=changed_owner)
        expense_code = leaf.code if selected_expense or allocation is None else allocation["code"]
        if restore_expense:
            allocation = allocation or previous
        elif allocation is None or (leaf.contract_allocation == allocation and leaf.code == expense_code):
            refreshed.append(leaf)
            continue
        refreshed.append(replace(leaf, code=expense_code, contract_allocation=allocation))
        writes.append((expense_code, expense_code, _json(allocation), ORG_ID, leaf.row_id))
    if writes:
        await _publish_automatic_leaf_allocations(cur, writes, leaf_rows=leaf_rows, job=job)
    return refreshed


async def _publish_automatic_leaf_allocations(cur, writes, *, leaf_rows, job):
    """Use the normal FLOW generation and financial baselines for scope fixes."""
    from .dependency_scopes import ScopeGuard, validate_projection_scope
    from .flow_financial_changes import (
        publish_financial_leaf_baseline,
        read_financial_leaf_baseline,
    )
    from .flow_projection_jobs import _next_flow_revision, _publish_flow_output

    guard = (job or {}).get("_dependency_guard")
    if not isinstance(guard, ScopeGuard):
        raise ValueError("automatic allocation synchronization requires the FLOW dependency guard")
    ids = {row[-1] for row in writes}
    records = tuple(sorted({(row["source_key"], row["record_key"]) for row in leaf_rows if row["row_id"] in ids}))
    if not records or not guard.scope.global_write and not set(records) <= set(guard.scope.source_records):
        raise ValueError("automatic allocation synchronization exceeds its record guard")
    await validate_projection_scope(cur, guard)
    baseline = await read_financial_leaf_baseline(cur, org_id=ORG_ID, source_key="", source_records=records)
    if baseline.missing_leaf_count:
        raise ValueError("automatic allocation synchronization requires complete financial leaf baselines")
    revision = await _next_flow_revision(cur)
    from .vendor_supplier_jobs import advance_scalar_leaf_vendor_binding

    before_by_id = {row["row_id"]: row for row in leaf_rows}
    for row in writes:
        before = before_by_id[row[-1]]
        # A supplier-only correction must not reset the provenance of an
        # unchanged code (in particular a manually protected or empty code).
        code_sql = ""
        code_args = ()
        if before.get("cost_code") != row[0]:
            code_sql = """recognized_cost_code=%s, recognized_cost_code_state='confirmed',
                recognized_cost_code_desc=coalesce((select description from cloud_cost_code_dict
                  where org_id=business_flow_projection_leaf_rows.org_id and code=%s
                  and coalesce(is_deleted,0)=0),''),"""
            code_args = row[:2]
        await cur.execute(
            f"""update business_flow_projection_leaf_rows set {code_sql} contract_allocation=%s::jsonb,
                output_revision=%s,updated_at=now()
                where org_id=%s and row_id=%s and is_leaf=true and output_revision=%s returning row_id""",
            (*code_args, row[2], revision, *row[3:], before["output_revision"]))
        if not await cur.fetchone():
            raise ValueError("automatic allocation synchronization lost its before version")
        # Rebind immediately, before another leaf in the same record advances.
        # This retains the scalar writer's source/rule/override freshness proof.
        await advance_scalar_leaf_vendor_binding(cur, before=before, output_revision=revision, guard=guard)
    await validate_projection_scope(cur, guard)
    await _publish_flow_output(cur, output_revision=revision, source_key="", source_batch_id="",
        detail_rows=len(records), rollup_rows=len({(row["source_key"], row["recognized_project_id"]) for row in leaf_rows if row["row_id"] in ids}),
        leaf_rows=len(writes))
    difference = await publish_financial_leaf_baseline(cur, org_id=ORG_ID, source_key="",
        source_records=records, before=baseline)
    job["_financial_leaf_input_difference"] = difference
    job["_automatic_allocation_source_records"] = records
    job["_automatic_allocation_flow_revision"] = revision


def _contract_warning_flags(value):
    flags = json.loads(value) if isinstance(value, str) else value or ()
    if not isinstance(flags, (list, tuple)) or any(not isinstance(flag, str) for flag in flags):
        raise ValueError("invalid projection warning flags")
    return tuple(flags)


def _json_object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return {}
    return value if isinstance(value, dict) else {}


def _matched_contract_ids(contract):
    values = contract.get("contracts", []) if contract.get("multiple") else [contract]
    return sorted({_text(item.get("contract_id")) for item in values
                   if item.get("cost_eligible") is not False and _text(item.get("contract_id"))})


async def capture_cost_report_snapshot(
    cur: Any,
    job: dict[str, Any],
) -> ReportSnapshotResult:
    """Persist immutable report inputs computed only from current cloud authority."""
    job_id = _text(job.get("job_id"))
    await checkpoint_job(job, stage="capture_report_snapshots", current=0, total=1)
    await cur.execute(
        """select output_revision,row_count from business_report_capture_outputs
        where job_id=%s""",
        (job_id,),
    )
    replay = await cur.fetchone()
    if replay is not None:
        return ReportSnapshotResult(
            output_revision=int(replay.get("output_revision") or 0),
            row_count=int(replay.get("row_count") or 0),
        )
    project_ids = _project_ids(job)
    if not project_ids:
        raise ValueError("capture_cost_report_snapshot requires at least one project_id")
    request_payload = job.get("request_payload") or {}
    if isinstance(request_payload, str):
        try:
            request_payload = json.loads(request_payload)
        except json.JSONDecodeError:
            request_payload = {}
    request_payload = request_payload if isinstance(request_payload, dict) else {}
    label = _text(request_payload.get("label")) or "Cost report snapshot"
    report_type = _text(request_payload.get("report_type")) or "dynamic"
    output_revision = await _next_projection_revision(cur, "cost_report_snapshot")
    row_count = 0
    total_projects = max(1, len(project_ids))
    for index, project_id in enumerate(project_ids, start=1):
        await cur.execute(
            """select values,output_revision from business_project_financial_current_read
            where org_id=%s and project_id=%s order by output_revision desc limit 1""",
            (ORG_ID, project_id),
        )
        await checkpoint_job(
            job,
            stage="capture_report_snapshots",
            current=index,
            total=total_projects,
        )
        rollup = await cur.fetchone()
        if rollup is None:
            raise ValueError(f"authoritative project rollup is unavailable for {project_id!r}")
        values = rollup.get("values") or {}
        if isinstance(values, str):
            try:
                values = json.loads(values)
            except json.JSONDecodeError:
                values = {}
        values = values if isinstance(values, dict) else {}
        if _text(values.get("financial_authority_profile")) != "calculation_2_2_0_p1":
            raise ValueError(
                f"authoritative P1 financial profile is unavailable for {project_id!r}"
            )
        if values.get("financial_by_cost_code_schema_version") != COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION:
            raise ValueError("source-authoritative financial facts must be rebuilt before report capture")
        budget_version_id = _text(values.get("budget_version_id"))
        if not budget_version_id:
            raise ValueError(
                f"authoritative current budget version is unavailable for {project_id!r}"
            )
        by_code = values.get("financial_by_cost_code")
        if not isinstance(by_code, list) or any(
            not isinstance(row, dict) or not _text(row.get("cost_code"))
            for row in by_code
        ):
            raise ValueError(
                f"authoritative cost-code financial facts are unavailable for {project_id!r}"
            )
        snapshot = {
            "schema_version": "cost_report_snapshot.v1",
            "currency": BASE_CURRENCY,
            "report_type": report_type,
            "project_id": project_id,
            "project_rollup_revision": int(rollup.get("output_revision") or 0),
            "project_rollup": values,
            "dynamic_by_cost_code": by_code,
            "captured_by_job_id": job_id,
            "output_revision": output_revision,
        }
        snapshot_id = f"report-{job_id}-{project_id}"
        total_budget = _decimal((values or {}).get("summary_budget_amount"))
        total_dynamic = _decimal((values or {}).get("summary_dynamic_cost"))
        await cur.execute(
            """insert into cloud_cost_snapshots(
                id,org_id,project_id,label,snapshot_json,budget_version_id,author,
                total_budget,total_dynamic,created_at,updated_at,revision,is_deleted,
                deleted_at,raw_json,content_hash
            ) values(%s,%s,%s,%s,%s,%s,'server',%s,%s,now()::text,now()::text,
                     1,0,null,%s,%s)
            on conflict(id) do nothing""",
            (
                snapshot_id,
                ORG_ID,
                project_id,
                label,
                _json(snapshot),
                budget_version_id,
                total_budget,
                total_dynamic,
                _json({"job_id": job_id, "report_type": report_type}),
                _hash(snapshot),
            ),
        )
        row_count += int(cur.rowcount or 0)
    await _store_projection_revision(cur, "cost_report_snapshot", output_revision)
    await cur.execute(
        """insert into business_report_capture_outputs(
            output_revision,job_id,job_type,project_ids,row_count,created_at
        ) values(%s,%s,%s,%s::jsonb,%s,now())""",
        (
            output_revision,
            job_id,
            REPORT_SNAPSHOT_JOB_TYPE,
            _json(list(project_ids)),
            row_count,
        ),
    )
    return ReportSnapshotResult(output_revision=output_revision, row_count=row_count)


async def _next_projection_revision(cur: Any, projection_key: str) -> int:
    await cur.execute(
        """insert into business_projection_revisions(projection_key,revision,updated_at)
        values(%s,0,now()) on conflict(projection_key) do nothing""",
        (projection_key,),
    )
    await cur.execute(
        "select revision from business_projection_revisions where projection_key=%s for update",
        (projection_key,),
    )
    row = await cur.fetchone()
    return int((row or {}).get("revision") or 0) + 1


async def _store_projection_revision(cur: Any, projection_key: str, revision: int) -> None:
    await cur.execute(
        """update business_projection_revisions set revision=%s,updated_at=now()
        where projection_key=%s""",
        (revision, projection_key),
    )


def _project_ids(job: dict[str, Any]) -> tuple[str, ...]:
    raw = job.get("project_ids") or ()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = ()
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(dict.fromkeys(_text(item) for item in raw if _text(item)))


def _hash(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )


def _json_default(value: Any) -> str:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return str(value)


def _decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value or 0))
    except (ValueError, ArithmeticError):
        return Decimal("0")


def _text(value: Any) -> str:
    return str(value or "").strip()
