"""Postgres-backed read-model provider for cloud deployment."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID, uuid4

from costflow.services.cloud_runtime import (
    FLOW_CANONICAL_CONTENT_FIELDS,
    canonical_flow_content_hash,
)
from costflow.services.contract_display import published_allocation_basis
from costflow.services.runtime_presentation import (
    DISPLAY_DERIVATION_VERSION,
    FLOW_CANONICAL_SOURCE_FIELDS,
    flow_display_aliases,
)

from .analysis_projections import (
    RevisionBoundAnalysisRowsCache,
    exact_metrics_widget_payload,
    read_analysis_projection,
)
from .canonical_cost_facts import effective_contract_ids_sql, flow_original_project_sql
from .currency import BASE_CURRENCY
from .financial_authority import p1_effective_in_dynamic_sql
from .financial_consistency import build_financial_contract
from .leaf_cell_overrides import leaf_override_sql, recognized_vendor_caption_sql
from .models import UserContext
from .postgres_mutations import source_project_tokens
from .project_analysis_outputs import (
    PROJECT_ANALYSIS_VIEWS,
    read_contract_links,
    read_project_analysis_page,
)
from .project_grouping import project_directory_sql, project_group_sql, project_profile_participates
from .read_models import InvalidReadModelCursor, ReadModelPending, ReadModelUnavailable
from .widget_projections import (
    cost_report_widget_payload,
    payment_widget_payload,
    project_budget_widget_payload,
)

QueryRunner = Callable[[str, tuple[Any, ...]], Sequence[Mapping[str, Any]]]

ORG_ID = "local"
YES_VALUE = "yes"
NO_VALUE = "no"

_FLOW_TEXT_MODE_ALIASES = {
    "contains": "contains",
    "not_contains": "not_contains",
    "equals": "equals",
    "not_equals": "not_equals",
    "starts_with": "starts_with",
    "ends_with": "ends_with",
    "包含": "contains",
    "不包含": "not_contains",
    "等于": "equals",
    "不等于": "not_equals",
    "开头是": "starts_with",
    "结尾是": "ends_with",
}
_FLOW_TEXT_JOIN_ALIASES = {"and": "and", "or": "or", "与": "and", "或": "or"}

_FLOW_METADATA_ONLY_EVENTS = frozenset(
    {
        ("upsert", "ai_cost_analysis"),
        ("delete", "ai_cost_analysis"),
        ("restore", "ai_cost_analysis"),
        ("upsert", "source_version_record"),
        ("delete", "source_version_record"),
        ("restore", "source_version_record"),
    }
)

PROFILE_NUMERIC_FIELDS = (
    "floor_count",
    "plot_area",
    "main_living_area",
    "main_floor_1_area",
    "main_floor_2_area",
    "main_floor_3_area",
    "main_garage_area",
    "main_porch_area",
    "main_balcony_deck_area",
    "main_exterior_wall_area",
    "main_roof_area",
    "adu_living_area",
    "adu_garage_area",
    "adu_porch_area",
    "adu_balcony_deck_area",
    "adu_exterior_wall_area",
    "adu_roof_area",
)


@dataclass(frozen=True)
class PostgresReadMetrics:
    query_count: int
    query_failure_count: int
    pool_wait_seconds_total: float
    pool_wait_seconds_max: float
    query_seconds_total: float
    query_seconds_max: float


class PostgresReadModelProvider:
    def __init__(
        self,
        dsn: str,
        *,
        org_id: str = ORG_ID,
        query_runner: QueryRunner | None = None,
        query_runner_trust_jsonb: bool = False,
        pool_min_size: int = 1,
        pool_max_size: int = 8,
        pool_timeout_seconds: int = 5,
        connection_pool: Any | None = None,
        publication_source_coverage: Mapping[str, Any] | None = None,
    ) -> None:
        if publication_source_coverage is not None and query_runner is None:
            raise ValueError("publication source coverage requires a transaction-owned reader")
        self._dsn = dsn
        self._org_id = org_id
        self._query_runner = query_runner
        # Transaction-owned psycopg callbacks already decode JSONB. Preserve
        # strings inside those documents, just as the regular pooled path does.
        self._query_runner_trust_jsonb = query_runner_trust_jsonb
        self._publication_source_coverage = deepcopy(publication_source_coverage)
        self._pool_min_size = max(1, int(pool_min_size))
        self._pool_max_size = max(self._pool_min_size, int(pool_max_size))
        self._pool_timeout_seconds = max(1, int(pool_timeout_seconds))
        self._pool = connection_pool
        self._pool_lock = threading.Lock()
        self._read_context = threading.local()
        self._metrics_lock = threading.Lock()
        self._query_count = 0
        self._query_failure_count = 0
        self._pool_wait_seconds_total = 0.0
        self._pool_wait_seconds_max = 0.0
        self._query_seconds_total = 0.0
        self._query_seconds_max = 0.0
        self._analysis_rows_cache = RevisionBoundAnalysisRowsCache()
        self._payment_widget_cache_lock = threading.Lock()
        self._payment_widget_cache_key: tuple[str, tuple[str, ...], str] | None = None
        self._payment_widget_cache_payload: dict[str, Any] | None = None
        self._flow_base_cache_lock = threading.Lock()
        self._flow_base_cache_key: tuple[int, str, str] | None = None
        self._flow_base_cache_payload: dict[str, Any] | None = None

    def metrics_snapshot(self) -> PostgresReadMetrics:
        with self._metrics_lock:
            return PostgresReadMetrics(
                query_count=self._query_count,
                query_failure_count=self._query_failure_count,
                pool_wait_seconds_total=self._pool_wait_seconds_total,
                pool_wait_seconds_max=self._pool_wait_seconds_max,
                query_seconds_total=self._query_seconds_total,
                query_seconds_max=self._query_seconds_max,
            )

    def release_transient_analysis_cache(self) -> None:
        """Release large derived pages after an uncached runtime response."""

        self._analysis_rows_cache.clear()
        with self._payment_widget_cache_lock:
            self._payment_widget_cache_key = None
            self._payment_widget_cache_payload = None

    def project_input_coverage(self, *, project_ids: tuple[str, ...],
                               source_records: tuple[tuple[str, str], ...] | None = None,
                               ledger_project_ids: tuple[str, ...] | None = None,
                               global_source_job_scan: bool = False) -> dict[str, Any]:
        """Prove project inputs, or an explicit accounting candidate record set."""
        from .authority_jobs import SOURCE_FINGERPRINT_BINDING_CAPABILITY_SQL, _hash
        from .empty_flow_coverage import SOURCE_FINGERPRINT_FIELDS, proven_empty_sources
        from .flow_leaf_projection import _project_recognition_authority_from_rows
        from .vendor_supplier_jobs import VENDOR_RECOGNITION_SCHEMA_VERSION

        projects = tuple(sorted(set(str(value).strip() for value in project_ids if str(value).strip())))
        if not projects and source_records is None:
            raise ReadModelUnavailable("project input coverage requires explicit projects")
        explicit = source_records is not None
        if ledger_project_ids is not None and not explicit:
            raise ValueError("ledger candidate coverage requires an explicit record set")
        records = tuple(sorted(set(source_records or ())))
        if explicit and not records:
            return {"complete": True, "authority": "record_scoped_source_inputs", "project_ids": list(projects),
                    "active_source_count": 0, "missing_requirements": [], "missing_counts": {}}
        scope_sql = ("select * from unnest(%s::text[],%s::text[]) as selected(source_key,record_key)" if explicit else
                     "select distinct source_key,record_key from business_flow_projection_leaf_rows leaf "
                     f"where org_id=%s and is_leaf and {project_group_sql()}=any(%s::text[])")
        scope_params = ([record[0] for record in records], [record[1] for record in records]) if explicit else (self._org_id, list(projects))
        selected_records = records if explicit else tuple(
            (row["source_key"], row["record_key"]) for row in self._fetchall(scope_sql, scope_params))
        empty_sources = proven_empty_sources(self._fetchall, org_id=self._org_id,
                                             source_records=records if explicit else None)
        selected_empty = {key: proof for key, proof in empty_sources.items()
                          if explicit or set(proof["project_ids"]).intersection(projects)}
        if selected_empty:
            selected_records = tuple(dict.fromkeys((*selected_records, *selected_empty)))
        selected_params = ([record[0] for record in selected_records], [record[1] for record in selected_records])
        fingerprint_fields = SOURCE_FINGERPRINT_FIELDS
        source_columns = ",".join([*fingerprint_fields, "org_id", "is_deleted", "source_batch_id"])
        capability = self._fetchall(SOURCE_FINGERPRINT_BINDING_CAPABILITY_SQL, ())
        bind_inputs = bool(capability and capability[0].get("enabled"))
        binding_matches = "false"
        source_body = "row_to_json(source)"
        if bind_inputs:
            source_columns += ",fingerprint_input_version"
            binding_matches = "(fingerprint.input_binding = source.fingerprint_input_version::text || '/' || fingerprint.row_fingerprint)"
            source_body = f"""case when {binding_matches} then json_build_object(
                'source_key',source.source_key,'record_key',source.record_key,
                'is_deleted',source.is_deleted,'source_batch_id',source.source_batch_id)
                else row_to_json(source) end"""
        # Pass the actual scope cardinality to PostgreSQL, even before ANALYZE.
        # A one-record estimate can prefer repeatedly scanning the source-key
        # import index over its full unique identity. Aggregate all selected
        # records once, retaining every sibling leaf of each exact identity.
        # Join other proofs via that scope, not the aggregate's low estimate.
        # Only return consumed source fields; plain JSON avoids building a
        # binary JSON object solely to serialize it back to the client.
        rows = self._iter_rows(
            f"""/* project_input_coverage */
            with scoped as materialized (
              select * from unnest(%s::text[],%s::text[]) as selected(source_key,record_key)
            ), leaves as materialized (
              select leaf.source_key,leaf.record_key,max(leaf.output_revision) as revision,
                     bool_and(leaf.source_batch_id is not distinct from source.source_batch_id) as current_batch
              from scoped join business_flow_projection_leaf_rows leaf
                on leaf.org_id=%s and leaf.is_leaf
                and leaf.source_key=scoped.source_key and leaf.record_key=scoped.record_key
              left join source_transactions source on source.org_id=leaf.org_id
                and source.source_key=leaf.source_key and source.record_key=leaf.record_key
              group by leaf.source_key,leaf.record_key
            )
            select {source_body} as source_row, {binding_matches} as fingerprint_input_verified,
                   leaves.current_batch,leaves.revision as leaf_revision,
                   fingerprint.row_fingerprint,
                   resolution.source_batch_id as vendor_batch, resolution.flow_output_revision as vendor_leaf_revision,
                   resolution.effective_match_key, resolution.recognition_schema_version
            from scoped
            left join (select {source_columns} from source_transactions) source on source.org_id=%s
              and source.source_key=scoped.source_key and source.record_key=scoped.record_key
            left join leaves on leaves.source_key=scoped.source_key and leaves.record_key=scoped.record_key
            left join business_source_fingerprint_rows fingerprint on fingerprint.org_id=%s
              and fingerprint.source_key=scoped.source_key and fingerprint.record_key=scoped.record_key
              and leaves.record_key is not null
            left join business_vendor_resolution_rows resolution on resolution.org_id=%s
              and resolution.source_key=scoped.source_key and resolution.record_key=scoped.record_key
              and leaves.record_key is not null""",
            (*selected_params, self._org_id, self._org_id, self._org_id, self._org_id),
        )
        missing: dict[str, int] = {}

        def mark(key):
            missing[key] = missing.get(key, 0) + 1

        manifests = [] if explicit else self._fetchall(
            """select manifest.source_key from business_source_snapshot_manifests manifest
            left join source_transactions source on source.source_key=manifest.source_key
              and source.org_id=%s and coalesce(source.is_deleted,0)=0
            group by manifest.source_key,manifest.row_count
            having count(source.record_key)<>manifest.row_count""", (self._org_id,),
        )
        if manifests:
            missing["source.snapshot_row_count"] = len(manifests)
        candidate_states = None
        if ledger_project_ids is not None:
            from .ledger_candidate_dependencies import (
                preserves_vendor_binding,
                read_candidate_job_state,
            )

            candidate_states = read_candidate_job_state(self._fetchall, org_id=self._org_id,
                source_records=records, ledger_project_ids=ledger_project_ids)
        source_count = 0
        with closing(rows):
            for row in rows:
                source_count += 1
                source = row.get("source_row") or {}
                if not source or _int(source.get("is_deleted")):
                    mark("leaf.extra_rows")
                    continue
                if (source.get("source_key"), source.get("record_key")) in selected_empty:
                    # A current zero-leaf proof already verifies this source.
                    continue
                if (row.get("fingerprint_input_verified") is not True
                        and row.get("row_fingerprint") != _hash({key: source.get(key) for key in fingerprint_fields})):
                    mark("source.fingerprint")
                if row.get("current_batch") is not True:
                    mark("leaf.stale_rows")
                current_vendor = row.get("vendor_leaf_revision") == row.get("leaf_revision")
                if not current_vendor and candidate_states is not None:
                    current_vendor = preserves_vendor_binding(
                        candidate_states.get((source.get("source_key"), source.get("record_key"))),
                        vendor_revision=row.get("vendor_leaf_revision"), leaf_revision=row.get("leaf_revision"))
                if (row.get("vendor_batch") != source.get("source_batch_id") or not current_vendor
                        or row.get("effective_match_key") is None
                        or row.get("recognition_schema_version") != VENDOR_RECOGNITION_SCHEMA_VERSION):
                    mark("vendor.current_rows")

        unresolved = self._fetchall(
            """select source.source_key,source.record_key,source.desc_project,source.desc_project_addr,
                      source.sw_project_addr,source.raw_json
            from source_transactions source where source.org_id=%s and coalesce(source.is_deleted,0)=0
            """ + ("and (source.source_key,source.record_key) in (select * from unnest(%s::text[],%s::text[])) " if explicit else "") + """
              and not exists(select 1 from business_flow_projection_leaf_rows leaf
                where leaf.org_id=source.org_id and leaf.source_key=source.source_key
                  and leaf.record_key=source.record_key and leaf.is_leaf
                  and leaf.source_batch_id is not distinct from source.source_batch_id)""",
            (self._org_id, *scope_params) if explicit else (self._org_id,),
        )
        unresolved = [source for source in unresolved
                      if (source["source_key"], source["record_key"]) not in empty_sources]
        if unresolved and explicit:
            missing["leaf.missing_or_stale_rows"] = len(unresolved)
        elif unresolved:
            masters = self._fetchall(
                "select project_id,project_number,project_name,raw_json from cloud_project_master "
                "where org_id=%s and coalesce(is_deleted,0)=0 order by project_id", (self._org_id,),
            )
            index, identities = _project_recognition_authority_from_rows(masters)
            mappings = {str(row["source_project_token"]): row for row in self._fetchall(
                "select source_project_token,project_id,mapping_state from cloud_project_mapping "
                "where org_id=%s and coalesce(is_deleted,0)=0", (self._org_id,),
            )}
            for source in unresolved:
                tokens = source_project_tokens(dict(source))
                known: set[str] = set()
                uncertain = not tokens
                for token in tokens:
                    mapped = mappings.get(token)
                    if mapped and mapped.get("mapping_state") == "confirmed" and mapped.get("project_id"):
                        known.add(str(mapped["project_id"]))
                    else:
                        match = index.resolve_one(token)
                        if match.is_matched:
                            known.add(str(identities[match.matched.project_id]["project_id"]))
                        else:
                            uncertain = True
                if uncertain:
                    mark("source.unknown_project_pending")
                elif known.intersection(projects):
                    mark("leaf.missing_or_stale_rows")

        records_sql = (f"select distinct selected.source_key,selected.record_key,{project_group_sql()} as project_id "
                       "from unnest(%s::text[],%s::text[]) selected(source_key,record_key) "
                       "left join business_flow_projection_leaf_rows leaf on leaf.org_id=%s and leaf.is_leaf "
                       "and leaf.source_key=selected.source_key and leaf.record_key=selected.record_key" if explicit else f"""
              select distinct source_key,record_key,{project_group_sql()} as project_id
              from business_flow_projection_leaf_rows leaf where org_id=%s
                and {project_group_sql()}=any(%s::text[])
            """)
        pending_params = (*scope_params, self._org_id) if explicit else (self._org_id, list(projects))
        if selected_empty:
            empty_projects = [(key[0], key[1], project) for key, proof in selected_empty.items()
                              for project in proof["project_ids"] or projects]
            records_sql += " union select * from unnest(%s::text[],%s::text[],%s::text[])"
            pending_params += tuple([item[index] for item in empty_projects] for index in range(3))
        # A global writer already scans the complete project directory. Huge
        # overlap arrays make the GIN prefilter slower than the exact pair join.
        # Keep the indexed lookup for ordinary scoped reads; this only changes
        # intermediate candidates, never final source identity or job authority.
        record_job_prefilter = "" if global_source_job_scan else """                and business_source_job_record_tokens(request_scope) && array(
                  select jsonb_build_array(selected.source_key,selected.record_key)::text
                  from (select distinct source_key,record_key from records) selected
                )"""
        pending = ([{"pending_count": sum(state["pending_count"] for state in candidate_states.values())}]
                   if candidate_states is not None else self._fetchall(
            f"""with records as materialized (
              {records_sql}
            ), scoped_job_ids as materialized (
              select job_id from business_compute_jobs
              where job_type in ('fingerprint_source_rows','rebuild_split_rows',
                'rebuild_project_resolution','rebuild_vendor_resolution')
                and request_scope ? 'source_records'
                {record_job_prefilter}
              union all
              select job_id from business_compute_jobs
              where job_type in ('fingerprint_source_rows','rebuild_split_rows',
                'rebuild_project_resolution','rebuild_vendor_resolution')
                and not (request_scope ? 'source_records')
            ), jobs as materialized (
              select job.job_id,job.operation_id,job.job_type,job.source_key,job.source_batch_id,
                job.status,job.cancel_requested_at,job.created_at,
                job.request_scope->>'_coalesced_into_job_id' as retained_job_id
              from scoped_job_ids selected join business_compute_jobs job using(job_id)
            ), expanded as materialized (
              select distinct job.job_id,ref->>'source_key' as source_key,ref->>'record_key' as record_key
              from scoped_job_ids selected join business_compute_jobs job using(job_id)
              cross join lateral jsonb_array_elements(
                case when jsonb_typeof(job.request_scope->'source_records')='array'
                  then job.request_scope->'source_records' else '[]'::jsonb end) ref
              where jsonb_typeof(ref->'source_key')='string' and jsonb_typeof(ref->'record_key')='string'
            ), unscoped_jobs as materialized (
              -- Never copy a bulk job's JSON record array once per source just
              -- to reject it from the legacy project-scoped branch.
              -- Identical legacy matching domains: an older job can never win
              -- the final per-record latest ordering. Keep the winner's ID and
              -- original type for the unchanged cancellation/coalescing checks.
              select distinct on (
                case when job_type='rebuild_project_resolution' then 'rebuild_split_rows' else job_type end,
                project_ids,source_key) job_id,project_ids,source_key from business_compute_jobs
              where job_type in ('fingerprint_source_rows','rebuild_split_rows',
                'rebuild_project_resolution','rebuild_vendor_resolution')
                and not (request_scope ? 'source_records')
              order by case when job_type='rebuild_project_resolution' then 'rebuild_split_rows' else job_type end,
                project_ids,source_key,created_at desc,job_id desc
            ), matches as (
              select record.source_key,record.record_key,expanded.job_id
              from records record join expanded using(source_key,record_key)
              union
              select record.source_key,record.record_key,job.job_id from records record join unscoped_jobs job
                on (job.project_ids ? record.project_id or job.project_ids='[]'::jsonb)
                  and (job.source_key='' or job.source_key=record.source_key)
            ), latest as (
              select distinct on (record.source_key,record.record_key,
                case when job.job_type='rebuild_project_resolution' then 'rebuild_split_rows' else job.job_type end)
                job.status,job.cancel_requested_at,retained.status as retained_status,
                retained.operation_id=job.operation_id and retained.job_type=job.job_type
                  and retained.source_key is not distinct from job.source_key
                  and retained.source_batch_id is not distinct from job.source_batch_id as coalesced
              from matches record join jobs job using(job_id)
              left join business_compute_jobs retained
                on retained.job_id=job.retained_job_id
              order by record.source_key,record.record_key,
                case when job.job_type='rebuild_project_resolution' then 'rebuild_split_rows' else job.job_type end,
                job.created_at desc,job.job_id desc
            ) select count(*) as pending_count from latest
              where (status not in ('succeeded','done') or cancel_requested_at is not null)
                and not (status='cancelled' and cancel_requested_at is null
                         and coalesce(coalesced,false) and coalesce(retained_status in ('succeeded','done'),false))""",
            pending_params,
        ))
        pending_count = _int((pending[0] if pending else {}).get("pending_count"))
        if pending_count:
            missing["source.project_jobs_pending"] = pending_count
        return {"complete": not missing, "authority": "record_scoped_source_inputs" if explicit else "project_scoped_source_inputs",
                "project_ids": list(projects), "active_source_count": source_count,
                "missing_requirements": sorted(missing), "missing_counts": missing}

    def source_projection_coverage(self) -> dict[str, Any]:
        """Prove every authoritative source snapshot reached the shared job chain."""

        if self._publication_source_coverage is not None:
            return deepcopy(dict(self._publication_source_coverage))

        from .empty_flow_coverage import proven_empty_sources
        from .vendor_supplier_jobs import VENDOR_RECOGNITION_SCHEMA_VERSION

        empty_sources = proven_empty_sources(self._fetchall, org_id=self._org_id)
        empty_counts: dict[str, int] = {}
        for source_key, _record_key in empty_sources:
            empty_counts[source_key] = empty_counts.get(source_key, 0) + 1

        source_job_types = (
            "fingerprint_source_rows",
            "rebuild_split_rows",
        )
        global_job_types = (
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        )
        # Scan each record set once. Full joins keep missing and orphan records
        # separate; reducing leaves first preserves record-level counts while
        # bool_or rejects even an older stale sibling of a current leaf.
        rows = self._fetchall(
            """/* source_projection_coverage */
            with active_source_records as materialized (
              select org_id,source_key,record_key,source_batch_id
              from source_transactions
              where org_id=%s and coalesce(is_deleted,0)=0
            ), active_source as (
              select manifest.source_key,
                     count(source.record_key)::bigint as active_row_count
              from business_source_snapshot_manifests manifest
              left join active_source_records source using(source_key)
              group by manifest.source_key
            ), fingerprint_rows as (
              select coalesce(source.source_key,fingerprint.source_key) as source_key,
                     count(fingerprint.record_key)::bigint as row_count,
                     count(*) filter (where fingerprint.record_key is null)::bigint as missing_count,
                     count(*) filter (where source.record_key is null)::bigint as extra_count
              from active_source_records source
              full join (select source_key,record_key
                         from business_source_fingerprint_rows where org_id=%s) fingerprint
                using(source_key,record_key)
              group by coalesce(source.source_key,fingerprint.source_key)
            ), flow_records as materialized (
              select flow.org_id,flow.source_key,flow.record_key,
                     max(flow.output_revision) as flow_output_revision,
                     bool_or(flow.source_batch_id is distinct from source.source_batch_id)
                       as stale
              from business_flow_projection_leaf_rows flow
              left join active_source_records source
                using(org_id,source_key,record_key)
              where flow.org_id=%s and flow.is_leaf=true
              group by flow.org_id,flow.source_key,flow.record_key
            ), flow_rows as (
              select manifest.source_key,
                     count(flow.record_key)::bigint as row_count,
                     count(*) filter (where flow.record_key is null)::bigint as missing_count,
                     count(*) filter (where source.record_key is null)::bigint as extra_count,
                     count(*) filter (where source.record_key is not null and flow.stale)::bigint
                       as stale_count
              from active_source_records source
              full join flow_records flow using(org_id,source_key,record_key)
              join business_source_snapshot_manifests manifest
                on manifest.source_key=coalesce(source.source_key,flow.source_key)
              group by manifest.source_key
            ), active_leaf as (
              select flow.org_id,flow.source_key,flow.record_key,
                     source.source_batch_id,flow.flow_output_revision
              from flow_records flow
              join active_source_records source using(org_id,source_key,record_key)
            ), current_revisions as (
              select
                coalesce(max(revision) filter (
                  where projection_key='vendor_resolution'
                ),0) as vendor_revision,
                coalesce(max(revision) filter (
                  where projection_key='supplier_rollup'
                ),0) as supplier_revision,
                coalesce(max(revision) filter (
                  where projection_key='project_rollup'
                ),0) as project_revision
              from business_projection_revisions
            ), latest_supplier as (
               select output.output_revision,output.row_count,
                      output.vendor_resolution_revision
               from business_supplier_rollup_outputs output
               order by output.created_at desc,output.output_revision desc
               limit 1
            ), latest_project as (
               select output.output_revision,output.row_count
               from business_project_rollup_outputs output
               order by output.created_at desc,output.output_revision desc
               limit 1
            ), global_projection as (
              select
                (select coalesce(sum(active_row_count),0) from active_source)
                  as active_source_count,
                (select count(*) from active_leaf) as active_leaf_count,
                (select coalesce(sum(missing_count),0) from flow_rows)
                  as leaf_missing_count,
                (select coalesce(sum(extra_count),0) from flow_rows)
                  as leaf_extra_count,
                (select coalesce(sum(stale_count),0) from flow_rows)
                  as leaf_stale_count,
                (select count(*) from business_vendor_resolution_rows
                  where org_id=%s) as vendor_row_count,
                (select count(*) from active_leaf active
                  join business_vendor_resolution_rows resolution
                    on resolution.org_id=active.org_id
                   and resolution.source_key=active.source_key
                   and resolution.record_key=active.record_key
                  where resolution.source_batch_id is not distinct from
                          active.source_batch_id
                    and resolution.flow_output_revision=active.flow_output_revision
                    and resolution.effective_match_key is not null
                    and resolution.recognition_schema_version=%s)
                  as current_vendor_count,
                (select count(*) from business_supplier_rollup_rows
                  where org_id=%s) as supplier_row_count,
                (select count(*) from business_project_financial_current_read
                  where org_id=%s) as project_row_count,
                revisions.vendor_revision,revisions.supplier_revision,
                revisions.project_revision,
                supplier.output_revision as supplier_output_revision,
                supplier.vendor_resolution_revision as supplier_vendor_revision,
                supplier.row_count as supplier_output_rows,
                project.output_revision as project_output_revision,
                project.row_count as project_output_rows
              from current_revisions revisions
              left join latest_supplier supplier on true
              left join latest_project project on true
            ), latest_fingerprint as (
              select distinct on (source_key)
                     source_key,source_batch_id,row_count,output_revision
              from business_source_fingerprint_outputs
              order by source_key,created_at desc,output_revision desc
            ), latest_flow as (
              select distinct on (source_key)
                     source_key,source_batch_id,detail_rows,output_revision
              from business_flow_projection_outputs
              where source_key<>''
              order by source_key,created_at desc,output_revision desc
            ), succeeded_jobs as (
              select source_key,source_batch_id,
                     array_agg(distinct job_type order by job_type) filter (
                       where status in ('succeeded','done')
                     ) as job_types
              from business_compute_jobs
              where job_type=any(%s::text[])
              group by source_key,source_batch_id
            )
            select manifest.source_key,manifest.revision,manifest.content_hash,
                   manifest.row_count,manifest.source_batch_id,
                   coalesce(active.active_row_count,0) as active_row_count,
                   coalesce(fingerprint_rows.row_count,0) as fingerprint_row_count,
                   coalesce(fingerprint_rows.missing_count,0) as fingerprint_missing_count,
                   coalesce(fingerprint_rows.extra_count,0) as fingerprint_extra_count,
                   coalesce(flow_rows.row_count,0) as flow_row_count,
                   coalesce(flow_rows.missing_count,0) as flow_missing_count,
                   coalesce(flow_rows.extra_count,0) as flow_extra_count,
                   coalesce(flow_rows.stale_count,0) as flow_stale_count,
                   coalesce(fingerprint.source_batch_id,'') as fingerprint_source_batch_id,
                   coalesce(fingerprint.row_count,0) as fingerprint_output_row_count,
                   coalesce(fingerprint.output_revision,0) as fingerprint_output_revision,
                   coalesce(flow.source_batch_id,'') as flow_source_batch_id,
                   coalesce(flow.detail_rows,0) as flow_output_row_count,
                   coalesce(flow.output_revision,0) as flow_output_revision,
                   coalesce(jobs.job_types,'{}'::text[]) as succeeded_job_types,
                   global.active_source_count,global.active_leaf_count,
                   global.leaf_missing_count,global.leaf_extra_count,
                   global.leaf_stale_count,global.vendor_row_count,
                   global.current_vendor_count,global.supplier_row_count,
                   global.project_row_count,global.vendor_revision,
                   global.supplier_revision,global.project_revision,
                   global.supplier_output_revision,
                   global.supplier_vendor_revision,global.supplier_output_rows,
                   global.project_output_revision,global.project_output_rows
            from business_source_snapshot_manifests manifest
            left join active_source active using(source_key)
            left join fingerprint_rows using(source_key)
            left join flow_rows using(source_key)
            left join latest_fingerprint fingerprint using(source_key)
            left join latest_flow flow using(source_key)
            left join succeeded_jobs jobs
              on jobs.source_key=manifest.source_key
             and jobs.source_batch_id=manifest.source_batch_id
            cross join global_projection global
            order by manifest.source_key""",
            (
                self._org_id,
                self._org_id,
                self._org_id,
                self._org_id,
                VENDOR_RECOGNITION_SCHEMA_VERSION,
                self._org_id,
                self._org_id,
                list(source_job_types),
            ),
        )
        sources: list[dict[str, Any]] = []
        for raw in rows:
            row = dict(raw)
            empty_count = empty_counts.get(_text(row.get("source_key")), 0)
            row["flow_row_count"] = _int(row.get("flow_row_count")) + empty_count
            row["flow_missing_count"] = max(0, _int(row.get("flow_missing_count")) - empty_count)
            source_batch_id = _text(row.get("source_batch_id"))
            row_count = _int(row.get("row_count"))
            succeeded = {
                _text(value)
                for value in row.get("succeeded_job_types") or ()
                if _text(value)
            }
            missing: list[str] = []
            if _int(row.get("active_row_count")) != row_count:
                missing.append("source_rows.count")
            if _text(row.get("fingerprint_source_batch_id")) != source_batch_id:
                missing.append("fingerprint.batch")
            if _int(row.get("fingerprint_row_count")) != row_count:
                missing.append("fingerprint.rows")
            if _int(row.get("fingerprint_missing_count")):
                missing.append("fingerprint.missing_rows")
            if _int(row.get("fingerprint_extra_count")):
                missing.append("fingerprint.extra_rows")
            if _text(row.get("flow_source_batch_id")) != source_batch_id:
                missing.append("flow.batch")
            if _int(row.get("flow_row_count")) != row_count:
                missing.append("flow.rows")
            if _int(row.get("flow_missing_count")):
                missing.append("flow.missing_rows")
            if _int(row.get("flow_extra_count")):
                missing.append("flow.extra_rows")
            if _int(row.get("flow_stale_count")):
                missing.append("flow.stale_rows")
            missing.extend(
                f"jobs.{job_type}"
                for job_type in sorted(set(source_job_types) - succeeded)
            )
            sources.append(
                {
                    "source_key": _text(row.get("source_key")),
                    "source_batch_id": source_batch_id,
                    "manifest_revision": _int(row.get("revision")),
                    "manifest_content_hash": _text(row.get("content_hash")),
                    "row_count": row_count,
                    "fingerprint_output_revision": _int(
                        row.get("fingerprint_output_revision")
                    ),
                    "flow_output_revision": _int(row.get("flow_output_revision")),
                    "succeeded_job_types": sorted(succeeded),
                    "complete": not missing,
                    "missing_requirements": missing,
                }
            )
        global_row = dict(rows[0]) if rows else {}
        global_row["leaf_missing_count"] = max(0, _int(global_row.get("leaf_missing_count")) - len(empty_sources))
        global_missing: list[str] = []
        active_source_count = (
            _int(global_row.get("active_source_count"))
            if "active_source_count" in global_row
            else sum(_int(row.get("active_row_count")) for row in rows)
        )
        if sources:
            if active_source_count != _int(global_row.get("active_leaf_count")) + len(empty_sources):
                global_missing.append("leaf.rows")
            if _int(global_row.get("leaf_missing_count")):
                global_missing.append("leaf.missing_rows")
            if _int(global_row.get("leaf_extra_count")):
                global_missing.append("leaf.extra_rows")
            if _int(global_row.get("leaf_stale_count")):
                global_missing.append("leaf.stale_rows")
            if _int(global_row.get("active_leaf_count")) != _int(
                global_row.get("vendor_row_count")
            ):
                global_missing.append("vendor.rows")
            if _int(global_row.get("active_leaf_count")) != _int(
                global_row.get("current_vendor_count")
            ):
                global_missing.append("vendor.current_rows")
            if _int(global_row.get("supplier_revision")) != _int(
                global_row.get("supplier_output_revision")
            ):
                global_missing.append("supplier.revision")
            if _int(global_row.get("vendor_revision")) != _int(
                global_row.get("supplier_vendor_revision")
            ):
                global_missing.append("supplier.vendor_revision")
            if _int(global_row.get("supplier_row_count")) != _int(
                global_row.get("supplier_output_rows")
            ):
                global_missing.append("supplier.rows")
            if _int(global_row.get("project_revision")) != _int(
                global_row.get("project_output_revision")
            ):
                global_missing.append("project.revision")
            if _int(global_row.get("project_row_count")) != _int(
                global_row.get("project_output_rows")
            ):
                global_missing.append("project.rows")
            # Supplier and project rollups share an operation during a source
            # import, but project rollups also run independently for contract,
            # budget, profile, and override mutations.  Current revisions and
            # row counts prove each output; requiring the two latest operation
            # ids to match makes a later valid project-only refresh mark every
            # flow-derived view incomplete.
        global_projection = {
            "complete": not global_missing,
            "required_job_types": list(global_job_types),
            "active_source_count": active_source_count,
            "active_leaf_count": _int(global_row.get("active_leaf_count")),
            "leaf_missing_count": _int(global_row.get("leaf_missing_count")),
            "leaf_extra_count": _int(global_row.get("leaf_extra_count")),
            "leaf_stale_count": _int(global_row.get("leaf_stale_count")),
            "vendor_row_count": _int(global_row.get("vendor_row_count")),
            "supplier_row_count": _int(global_row.get("supplier_row_count")),
            "project_row_count": _int(global_row.get("project_row_count")),
            "missing_requirements": global_missing,
        }
        return {
            "complete": all(source["complete"] for source in sources)
            and global_projection["complete"],
            "authority": "source_snapshot_manifest_to_projection_chain",
            "source_count": len(sources),
            "required_job_types": list((*source_job_types, *global_job_types)),
            "source_required_job_types": list(source_job_types),
            "global_projection": global_projection,
            "sources": sources,
        }

    def open(self) -> None:
        """Make the production read pool ready before the first business view."""

        if self._query_runner is None:
            self._connection_pool()

    def close(self) -> None:
        self._analysis_rows_cache.clear()
        with self._flow_base_cache_lock:
            self._flow_base_cache_key = None
            self._flow_base_cache_payload = None
        with self._pool_lock:
            pool = self._pool
            self._pool = None
        if pool is not None:
            pool.close()

    def _connection_pool(self) -> Any:
        if self._pool is not None:
            return self._pool
        with self._pool_lock:
            if self._pool is None:
                from psycopg.rows import dict_row
                from psycopg_pool import ConnectionPool

                pool = ConnectionPool(
                    conninfo=self._dsn,
                    min_size=self._pool_min_size,
                    max_size=self._pool_max_size,
                    timeout=self._pool_timeout_seconds,
                    kwargs={"row_factory": dict_row},
                    open=False,
                    name="costflow-read-models",
                )
                pool.open(wait=True, timeout=self._pool_timeout_seconds)
                self._pool = pool
        return self._pool

    def _record_query_metrics(
        self,
        *,
        pool_wait_seconds: float,
        query_seconds: float,
        failed: bool,
    ) -> None:
        with self._metrics_lock:
            self._query_count += 1
            self._query_failure_count += int(failed)
            self._pool_wait_seconds_total += pool_wait_seconds
            self._pool_wait_seconds_max = max(
                self._pool_wait_seconds_max,
                pool_wait_seconds,
            )
            self._query_seconds_total += query_seconds
            self._query_seconds_max = max(self._query_seconds_max, query_seconds)

    def project_master(self) -> list[dict[str, Any]]:
        rows = self._fetchall(
            """
            select
                p.project_id as project_uid,
                coalesce(nullif(p.project_number, ''), p.project_id) as project_number,
                p.project_name,
                p.raw_json as project_raw_json,
                coalesce(r.revision, p.revision, 0) as revision
            from cloud_project_master p
            left join business_revisions r
              on r.entity_key = 'project_master:' || p.project_id
            where p.org_id = %s and coalesce(p.is_deleted, 0) = 0
            order by coalesce(nullif(p.project_number, ''), p.project_id), p.project_name
            """,
            (self._org_id,),
        )
        return [
            {
                "project_uid": _text(row.get("project_uid")),
                "project_number": _text(row.get("project_number") or row.get("project_uid")),
                "project_name": _text(row.get("project_name")),
                "explicit_parent_uid": _project_parent_uid(row),
                "is_sub_row": _project_is_sub_row(row),
                "revision": _int(row.get("revision")),
            }
            for row in rows
        ]

    def vendor_master(self) -> list[dict[str, Any]]:
        rows = self._fetchall(
            """
            select
                v.vendor_id as vendor_uid,
                coalesce(v.vendor_number, '') as vendor_number,
                v.vendor_name,
                v.vendor_name as payee_name,
                coalesce(v.scope_of_work, '') as scope_of_work,
                v.scope_cost_codes,v.scope_codes_manual,v.retirement_notes,v.recognition_aliases,v.is_supplemental,
                coalesce(r.revision, v.revision, 0) as revision
            from cloud_vendor_master v
            left join business_revisions r
              on r.entity_key = 'vendor_master:' || v.vendor_id
            where v.org_id = %s and coalesce(v.is_deleted, 0) = 0
            order by v.is_supplemental, v.vendor_number, v.vendor_name, v.vendor_id
            """,
            (self._org_id,),
        )
        return [
            {
                "vendor_uid": _text(row.get("vendor_uid")),
                "vendor_number": _text(row.get("vendor_number")),
                "vendor_name": _text(row.get("vendor_name")),
                "payee_name": _text(row.get("payee_name") or row.get("vendor_name")),
                "scope_of_work": _text(row.get("scope_of_work")),
                "scope_cost_codes": _text(row.get("scope_cost_codes")),
                "scope_codes_manual": bool(row.get("scope_codes_manual")),
                "retirement_notes": row.get("retirement_notes") or [],
                "recognition_aliases": row.get("recognition_aliases") or [],
                "is_supplemental": bool(row.get("is_supplemental")),
                "revision": _int(row.get("revision")),
            }
            for row in rows
        ]

    def permission_self(self, *, user: UserContext, project_uid: str = "") -> dict[str, Any]:
        clean_project_uid = _text(project_uid)
        role = _text(user.role)
        allowed = role in {"super_admin", "admin", "editor"} and (
            not clean_project_uid
            or role in {"super_admin", "admin"}
            or clean_project_uid in {_text(project_id) for project_id in user.project_ids}
        )
        return {
            "user_id": user.user_id,
            "role": user.role,
            "display_name": user.display_name,
            "project_ids": list(user.project_ids),
            "project_uid": clean_project_uid,
            "actions": {
                "edit_business": {
                    "allowed": allowed,
                    "reason": "auth_metadata",
                }
            },
        }

    def project_info(self) -> dict[str, Any]:
        project_rows = self._project_rows(include_sub_rows=True)
        active_custom_columns = self._custom_columns("project_info")
        all_custom_columns = self._custom_columns("project_info", include_deleted=True)
        rows: list[dict[str, Any]] = []
        entity_revisions: dict[str, int] = {}
        custom_column_keys = [
            _text(item.get("column_key"))
            for item in active_custom_columns
            if item.get("column_key")
        ]
        custom_values = self._custom_cell_values(
            "project_info",
            row_keys=tuple(_text(row.get("project_id")) for row in project_rows),
            column_keys=tuple(custom_column_keys),
        )
        custom_revision_keys: list[str] = []
        for row in project_rows:
            project_id = _text(row.get("project_id"))
            values = _project_info_values(row)
            for column_key in custom_column_keys:
                values[column_key] = custom_values.get((project_id, column_key), "")
            rows.append(
                {
                    "row_key": project_id,
                    "section": "confirmed",
                    "values": values,
                    "lineage": {},
                    "project_revision": _int(row.get("project_revision")),
                    "profile_revision": _int(row.get("profile_revision")),
                }
            )
            entity_revisions[project_id] = _int(row.get("profile_revision"))
            for column_key in custom_column_keys:
                custom_revision_keys.append(
                    f"custom_cell_value:project_info:{project_id}:{column_key}"
                )
        for entity_key, revision in self._revision_map(custom_revision_keys).items():
            entity_revisions[entity_key.removeprefix("custom_cell_value:")] = revision
        return {
            "view_key": "project_info",
            "rows": rows,
            "source_complete": True,
            "empty_authority_verified": not rows,
            "hidden_columns": self._hidden_columns("local", "project_info"),
            "custom_columns": active_custom_columns,
            "all_custom_columns": all_custom_columns,
            "entity_revisions": entity_revisions,
        }

    def cost_summary(
        self,
        *,
        user: UserContext,
        project_ids: tuple[str, ...] = (),
        project_types: tuple[str, ...] = (),
        cost_owners: tuple[str, ...] = (),
        include_unconfirmed: bool = True,
        cached_only: bool = False,
    ) -> dict[str, Any]:
        from .deferred_project_publication import deferred_publication_enabled

        if self._needs_read_snapshot():
            return self._read_consistently(lambda include_unconfirmed=include_unconfirmed: self.cost_summary(
                user=user, project_ids=project_ids, project_types=project_types, cost_owners=cost_owners,
                include_unconfirmed=include_unconfirmed, cached_only=cached_only))
        del include_unconfirmed
        requested_project_ids = tuple(sorted({_text(item) for item in project_ids if _text(item)}))
        if deferred_publication_enabled() and self._query_runner is None:
            self.require_runtime_project_inputs({"view_key": "cost_summary", "scope_key": "__org__", "project_ids": requested_project_ids})
        snapshot = self._project_rollup_snapshot()
        output_revision = _int(snapshot.get("output_revision"))
        # Publication revisions describe financial outputs, not the editable
        # profile row. Bind the unchanged displayed values to their real OCC
        # token in this read transaction; never rebase a stale display silently.
        profiles = {row["project_id"]: row for row in self._fetchall(
            """select ids.project_id,coalesce(r.revision,pp.revision,0) as revision,
                      pp.project_type,pp.cost_owner,pp.latest_progress,pp.area_type,pp.is_deleted,pp.show_in_cost_summary,
                      pm.raw_json as project_raw_json,
                      pm.project_id as display_project_uid,pm.project_number as display_project_number,
                      pm.project_name as display_project_name
               from unnest(%s::text[]) as ids(project_id)
               left join cloud_project_profile pp on pp.org_id=%s and pp.project_id=ids.project_id
               left join cloud_project_master pm on pm.org_id=%s and pm.project_id=ids.project_id
                    and coalesce(pm.is_deleted,0)=0
               left join business_revisions r on r.entity_key='project_profile:' || ids.project_id""",
            ([row["project_id"] for row in snapshot["rows"]], self._org_id, self._org_id),
        )}
        active_custom_columns = self._custom_columns("cost_summary")
        all_custom_columns = self._custom_columns("cost_summary", include_deleted=True)
        rows: list[dict[str, Any]] = []
        requested_project_types = {_text(item) for item in project_types if _text(item)}
        requested_cost_owners = {_text(item) for item in cost_owners if _text(item)}
        custom_column_keys = [
            _text(item.get("column_key"))
            for item in active_custom_columns
            if item.get("column_key")
        ]
        custom_values = self._custom_cell_values(
            "cost_summary",
            row_keys=tuple(_text(row.get("project_id")) for row in snapshot["rows"]),
            column_keys=tuple(custom_column_keys),
        )
        revision_keys: list[str] = []
        included_project_ids: list[str] = []
        participating_ids = set()
        for row in snapshot["rows"]:
            project_id = _text(row.get("project_id"))
            values = _json_dict(row.get("values"))
            if requested_project_ids and project_id not in requested_project_ids:
                continue
            profile = profiles.get(project_id)
            if profile is None:
                raise ReadModelUnavailable("cost summary profile edit authority is missing")
            # Read-only master presentation; financial identity and OCC stay unchanged.
            values["summary_project_number"] = _text(profile.get("display_project_number"))
            if profile.get("display_project_uid") is not None:
                values["summary_project_name"] = _text(profile.get("display_project_name"))
            # Older snapshots only contain display-eligible rows.  Newer
            # snapshots retain every project's financial authority and carry
            # this explicit presentation flag; only the Cost Summary view
            # filters it out.
            if values.get("summary_show_in_cost_summary") is False:
                continue
            if (profile.get("display_project_uid") and "show_in_cost_summary" in profile
                    and (profile.get("revision") or profile.get("show_in_cost_summary") or profile.get("cost_owner"))
                    and _effective_show_in_cost_summary(profile) != YES_VALUE):
                continue
            participating_ids.add(project_id)
            for field in ("project_type", "cost_owner", "latest_progress", "area_type"):
                raw = profile.get(field) if not profile.get("is_deleted") else None
                displayed = _normalize_area_type(raw or "building_area") if field == "area_type" else _text(raw)
                if values.get("summary_" + field, displayed) != displayed:
                    raise ReadModelPending("cost summary profile publication is pending")
            if (
                requested_project_types
                and values["summary_project_type"] not in requested_project_types
            ):
                continue
            if requested_cost_owners and values["summary_cost_owner"] not in requested_cost_owners:
                continue
            for column_key in custom_column_keys:
                values[column_key] = custom_values.get((project_id, column_key), "")
            rows.append(
                {
                    "row_key": project_id,
                    "section": "confirmed",
                    "values": values,
                    "lineage": {},
                    "project_revision": output_revision,
                    "profile_revision": _int(profile["revision"]),
                }
            )
            included_project_ids.append(project_id)
            revision_keys.extend(
                (
                    f"project_cost_override:{project_id}:override_pending_cost",
                    f"project_cost_override:{project_id}:override_pending_cost_note",
                )
            )
            for column_key in custom_column_keys:
                revision_keys.append(f"custom_cell_value:cost_summary:{project_id}:{column_key}")
        revision_map = self._revision_map(revision_keys)
        entity_revisions: dict[str, int] = {}
        for project_id in included_project_ids:
            for field_key in (
                "override_pending_cost",
                "override_pending_cost_note",
            ):
                entity_revisions[f"{project_id}:{field_key}"] = _int(
                    revision_map.get(f"project_cost_override:{project_id}:{field_key}")
                )
        for entity_key, revision in revision_map.items():
            if entity_key.startswith("custom_cell_value:"):
                entity_revisions[entity_key.removeprefix("custom_cell_value:")] = revision
        return {
            "view_key": "cost_summary",
            "rows": rows,
            "source_complete": True,
            "empty_authority_verified": not rows,
            "eligible_project_ids": included_project_ids,
            "hidden_columns": self._hidden_columns(user.user_id, "cost_summary"),
            "custom_columns": active_custom_columns,
            "all_custom_columns": all_custom_columns,
            "cached_only": cached_only,
            "cache_hit": True,
            "entity_revisions": entity_revisions,
            "projection_revision": f"cost_summary:{output_revision}",
            "project_financial_revisions": {
                row["project_id"]: _int(row["values"].get("financial_output_revision", output_revision))
                for row in snapshot["rows"]
                if row["project_id"] in participating_ids
            },
            "content_hash": str(snapshot["content_hash"]),
            "generated_at": str(snapshot["generated_at"]),
        }

    def hidden_financial_projects(self, project_ids):
        """Only a known directory entry may remove a project from the financial scope."""
        if not project_ids:
            return set()
        profiles = self._fetchall("""select m.project_id,m.raw_json as project_raw_json,
            profile.show_in_cost_summary,profile.cost_owner from cloud_project_master m
            left join cloud_project_profile profile on (profile.org_id,profile.project_id)=(m.org_id,m.project_id)
                and coalesce(profile.is_deleted,0)=0
            where m.org_id=%s and m.project_id=any(%s::text[]) and coalesce(m.is_deleted,0)=0""",
            (self._org_id, list(project_ids)))
        return {row["project_id"] for row in profiles if _effective_show_in_cost_summary(row) != YES_VALUE}

    def financial_summary(
        self,
        *,
        project_ids: tuple[str, ...],
        scope_key: str,
    ) -> dict[str, Any]:
        """Return the one persisted financial definition shared by every view."""
        from .deferred_project_publication import deferred_publication_enabled

        if deferred_publication_enabled() and self._needs_read_snapshot():
            return self._read_consistently(lambda: self.financial_summary(project_ids=project_ids, scope_key=scope_key))
        clean_project_ids = {_text(item) for item in project_ids if _text(item)}
        if deferred_publication_enabled() and self._query_runner is None:
            self.require_runtime_project_inputs({"view_key": "cost_summary", "scope_key": scope_key, "project_ids": tuple(clean_project_ids)})
        snapshot = self._project_rollup_snapshot(project_ids=tuple(sorted(clean_project_ids)))
        hidden = snapshot["hidden_financial_projects"]
        rows = [
            {
                "project_id": row["project_id"],
                "values": row["values"],
                "output_revision": snapshot["output_revision"],
            }
            for row in snapshot["rows"]
            if row["project_id"] not in hidden and (not clean_project_ids or row["project_id"] in clean_project_ids)
        ]
        present = {row["project_id"] for row in rows}
        if clean_project_ids and clean_project_ids <= hidden and scope_key != "__org__":
            raise ReadModelUnavailable("financial calculation is disabled for this project")
        missing = sorted(clean_project_ids - hidden - present)
        if missing:
            raise ReadModelUnavailable(
                "project rollup snapshot is incomplete for requested projects: "
                + ", ".join(missing)
            )
        return build_financial_contract(rows, scope_key=scope_key)

    def _project_financial_snapshot_rows(self, project_ids):
        # Heads and their presentation bindings are read in the caller's same
        # consistent snapshot. Exclude per-code bodies before display expansion;
        # this contract needs project metrics, not every project's detail rows.
        head_filter = "and head.project_id=any(%s::text[])" if project_ids else ""
        legacy_filter = "and snapshot.project_id=any(%s::text[])" if project_ids else ""
        scope_params = (self._org_id, list(project_ids)) if project_ids else (self._org_id,)
        # Include requested masters without a current head so a hidden project
        # can be distinguished from an unpublished visible project in this read.
        if project_ids:
            selection = "unnest(%s::text[]) as selected(project_id) left join scoped using(project_id)"
            selection_args = (list(project_ids),)
        else:
            selection = "scoped as selected"
            selection_args = ()
        values_alias = "scoped" if project_ids else "selected"
        return self._fetchall(f"""with latest as materialized (
            select output_revision,row_count,content_hash,content_hash_schema,created_at,storage_schema
            from business_project_rollup_outputs order by output_revision desc limit 1
          ), scoped as (
            select head.project_id,business_project_financial_display(
              version.values - 'financial_by_cost_code',presentation.values) as values
            from latest join business_project_financial_heads head
              on latest.storage_schema='project_versions.v1'
              and head.org_id=%s {head_filter}
            join business_project_financial_versions version
              on version.org_id=head.org_id and version.project_id=head.project_id
              and version.financial_revision=head.financial_revision
            join business_project_financial_publications publication
              on publication.org_id=head.org_id and publication.project_id=head.project_id
              and publication.financial_revision=head.financial_revision
              and publication.output_revision=latest.output_revision
            left join business_project_financial_presentations presentation
              on presentation.org_id=publication.org_id
              and presentation.content_hash=publication.presentation_hash
            union all
            select snapshot.project_id,snapshot.values - 'financial_by_cost_code' as values
            from latest join business_project_financial_snapshot_read snapshot
              on latest.storage_schema<>'project_versions.v1'
              and snapshot.output_revision=latest.output_revision
              and snapshot.org_id=%s {legacy_filter}
          ), selected_rows as (
            select {values_alias}.project_id,{values_alias}.values,master.project_id as profile_project_id,
              master.raw_json as project_raw_json,profile.show_in_cost_summary,profile.cost_owner
            from {selection}
            left join cloud_project_master master on master.org_id=%s
              and master.project_id=selected.project_id and coalesce(master.is_deleted,0)=0
            left join cloud_project_profile profile on (profile.org_id,profile.project_id)=(master.org_id,master.project_id)
              and coalesce(profile.is_deleted,0)=0
          ) select latest.output_revision,latest.row_count,latest.content_hash,latest.content_hash_schema,
            latest.created_at as generated_at,selected_rows.*
          from latest left join selected_rows on true order by selected_rows.project_id""",
          (*scope_params, *scope_params, *selection_args, self._org_id))

    def _project_rollup_snapshot(self, *, project_ids=()) -> dict[str, Any]:
        """Read the publication header and full catalog or selected project heads."""
        try:
            rows = self._project_financial_snapshot_rows(project_ids)
        except Exception as exc:
            if _is_projection_schema_unavailable(exc):
                raise ReadModelUnavailable(
                    "project financial snapshot schema is unavailable"
                ) from exc
            raise
        if not rows:
            raise ReadModelUnavailable("project rollup snapshot is unavailable")
        manifest = rows[0]
        output_revision = _int(manifest.get("output_revision"))
        generated_at = _text(manifest.get("generated_at"))
        expected_count = _int(manifest.get("row_count"))
        expected_hash = _text(manifest.get("content_hash"))
        snapshot_rows = [
            {
                "project_id": _text(row.get("project_id")),
                "values": _json_dict(row.get("values")),
            }
            for row in rows
            if _text(row.get("project_id"))
        ]
        if (
            output_revision <= 0
            or not generated_at
            or (not project_ids and len(snapshot_rows) != expected_count)
            or (project_ids and len(snapshot_rows) > expected_count)
            or len(expected_hash) != 64
            or len({row["project_id"] for row in snapshot_rows}) != len(snapshot_rows)
        ):
            raise ReadModelUnavailable("project rollup snapshot manifest is incomplete")
        return {
            "output_revision": output_revision,
            "generated_at": generated_at,
            "content_hash": expected_hash,
            "content_hash_schema": manifest.get("content_hash_schema", "project_values.v1"),
            "rows": snapshot_rows,
            "hidden_financial_projects": {
                row["profile_project_id"] for row in rows
                if row.get("profile_project_id") and _effective_show_in_cost_summary(row) != YES_VALUE
            },
        }

    def off_process_costs(self) -> dict[str, Any]:
        try:
            rows = self._fetchall(
                """
            select
                cost.id,
                cost.off_process_cost_id,
                cost.org_id,
                cost.project_name,
                cost.cost_code,
                coalesce(dictionary.description, '') as cost_code_description,
                cost.amount,
                cost.cost_item,
                cost.cost_desc,
                cost.vendor_id,
                cost.payee,
                cost.pay_date,
                cost.include_in_dynamic,
                cost.project_id,
                cost.created_at,
                cost.updated_at,
                coalesce((select business.revision from business_revisions business
                          where business.entity_key='off_process_cost:' || cost.id), cost.revision) as revision,
                cost.is_deleted,
                cost.deleted_at,
                cost.raw_json
            from cloud_off_process_cost cost
            left join cloud_cost_code_dict dictionary
              on dictionary.org_id=cost.org_id
             and dictionary.code=cost.cost_code
             and coalesce(dictionary.is_deleted, 0)=0
            where cost.org_id = %s and coalesce(cost.is_deleted, 0) = 0
            order by cost.pay_date, cost.id
            """,
                (self._org_id,),
            )
            payments = self._fetchall(
                """select payment_id,off_process_cost_id,amount,paid_at,payee,source_link,
                      idempotency_key,revision,created_at,updated_at
               from cloud_off_process_payments
               where org_id=%s and coalesce(is_deleted,0)=0
               order by paid_at,payment_id""",
                (self._org_id,),
            )
        except Exception as exc:
            if _is_undefined_table(exc):
                raise ReadModelUnavailable("off-process snapshot is unavailable") from exc
            raise
        by_parent: dict[str, list[dict[str, Any]]] = {}
        for payment in payments:
            normalized = _row_dict(payment)
            by_parent.setdefault(_text(payment.get("off_process_cost_id")), []).append(normalized)
        payload_rows = []
        for row in rows:
            normalized = _row_dict(row)
            normalized["include_in_dynamic"] = _canonical_yes_no(
                normalized.get("include_in_dynamic"),
                default=YES_VALUE,
            )
            raw = _json_value(normalized.get("raw_json"))
            normalized["contract_ids"] = list(raw.get("contract_ids") or []) if isinstance(raw, dict) else []
            child_payments = by_parent.get(_text(normalized.get("off_process_cost_id")), [])
            normalized["payments"] = child_payments
            normalized["op_paid_amount"] = round(
                sum(_to_float(payment.get("amount")) for payment in child_payments),
                2,
            )
            payload_rows.append(normalized)
        assigned_ids = sorted({cid for row in payload_rows for cid in row["contract_ids"]})
        if assigned_ids:
            contracts = {row["id"]: _row_dict(row) for row in self._fetchall(
                """select id,contract_name as name,vendor_name as vendor,
                contract_amount as total_amount,contracting_method as contract_method,true as resolved
                from cloud_contract_ledger where org_id=%s and id=any(%s)
                and coalesce(is_deleted,0)=0""", (self._org_id, assigned_ids),
            )}
            for row in payload_rows:
                row["attributed_contract_entries"] = [contracts.get(cid, {"id": cid, "resolved": False})
                                                       for cid in row["contract_ids"]]
        return {
            "rows": payload_rows,
            "source_complete": True,
            "empty_authority_verified": not payload_rows,
        }

    def source_transactions(
        self,
        *,
        source_keys: tuple[str, ...] = (),
        limit: int = 500,
        offset: int = 0,
        cursor: str = "",
    ) -> dict[str, Any]:
        if self._query_runner is not None:
            return self._source_transactions_snapshot(
                source_keys=source_keys,
                limit=limit,
                offset=offset,
                cursor=cursor,
            )
        pool_wait_started = time.perf_counter()
        pool = self._connection_pool()
        with pool.connection(timeout=self._pool_timeout_seconds) as conn:
            pool_wait_seconds = time.perf_counter() - pool_wait_started
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("set transaction isolation level repeatable read read only")
                self._read_context.connection = conn
                self._read_context.pool_wait_seconds = pool_wait_seconds
                try:
                    return self._source_transactions_snapshot(
                        source_keys=source_keys,
                        limit=limit,
                        offset=offset,
                        cursor=cursor,
                    )
                finally:
                    self._read_context.connection = None
                    self._read_context.pool_wait_seconds = 0.0

    def _source_transactions_snapshot(
        self,
        *,
        source_keys: tuple[str, ...] = (),
        limit: int = 500,
        offset: int = 0,
        cursor: str = "",
    ) -> dict[str, Any]:
        clean_source_keys = tuple(dict.fromkeys(_text(item) for item in source_keys if _text(item)))
        clean_limit = max(1, min(int(limit or 500), 1000))
        if int(offset or 0) != 0:
            raise InvalidReadModelCursor(
                "source transactions requires revision-bound keyset cursor pagination"
            )
        manifest_where = ""
        manifest_params: tuple[Any, ...] = ()
        if clean_source_keys:
            manifest_where = "where source_key = any(%s)"
            manifest_params = (list(clean_source_keys),)
        manifest_rows = self._fetchall(
            f"""
            select source_key,revision,content_hash,row_count,source_batch_id,generated_at,hash_schema
            from business_source_snapshot_manifests
            {manifest_where}
            order by source_key
            """,
            manifest_params,
        )
        if not manifest_rows:
            raise ReadModelUnavailable("source transaction snapshot manifest is unavailable")
        if clean_source_keys and {_text(row.get("source_key")) for row in manifest_rows} != set(
            clean_source_keys
        ):
            raise ReadModelUnavailable(
                "source transaction snapshot manifest is incomplete for the requested scope"
            )
        manifest_canonical = json.dumps(
            [
                {
                    "source_key": _text(row.get("source_key")),
                    "revision": _int(row.get("revision")),
                    "content_hash": _text(row.get("content_hash")),
                    "row_count": _int(row.get("row_count")),
                    "source_batch_id": _text(row.get("source_batch_id")),
                    **({"hash_schema": row["hash_schema"]} if row.get("hash_schema", "legacy") != "legacy" else {}),
                }
                for row in manifest_rows
            ],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        aggregate_hash = hashlib.sha256(manifest_canonical.encode("utf-8")).hexdigest()
        if len(manifest_rows) == 1:
            projection_revision = f"source_transactions:{_int(manifest_rows[0].get('revision'))}"
        else:
            projection_revision = f"source_transactions:{aggregate_hash[:24]}"
        scope_hash = _source_scope_hash(clean_source_keys)
        after = _decode_source_cursor(
            cursor,
            projection_revision=projection_revision,
            scope_hash=scope_hash,
        )
        where = "where coalesce(is_deleted,0)=0"
        params: list[Any] = []
        if clean_source_keys:
            where += " and source_key = any(%s)"
            params.append(list(clean_source_keys))
        if after:
            where += " and (source_key, record_key) > (%s, %s)"
            params.extend(after)
        rows = self._fetchall(
            f"""
            select
                source_key,
                record_key,
                flow_type,
                request_no,
                status,
                desc_project,
                has_attachment,
                url,
                attachment_count,
                desc_reason,
                desc_details,
                desc_cost_code,
                sw_cost_code,
                payer,
                payee,
                amount,
                flow_split_amount,
                sw_split_amount,
                d_door_numbers,
                fg_door_numbers,
                desc_project_addr,
                sw_project_addr,
                split_row_type,
                split_basis,
                remark,
                source_artifact_path,
                source_sheet,
                source_row,
                source_record_id,
                imported_at,
                updated_at,
                raw_json,
                source_batch_id
            from source_transactions
            {where}
            order by source_key asc, record_key asc
            limit %s
            """,
            tuple(params + [clean_limit + 1]),
        )
        manifest_sources = {_text(row.get("source_key")) for row in manifest_rows}
        if any(_text(row.get("source_key")) not in manifest_sources for row in rows):
            raise ReadModelUnavailable(
                "source transaction rows are not covered by the authoritative manifest"
            )
        has_more = len(rows) > clean_limit
        page_rows = rows[:clean_limit]
        next_cursor = ""
        if has_more and page_rows:
            last = page_rows[-1]
            next_cursor = _encode_source_cursor(
                projection_revision=projection_revision,
                scope_hash=scope_hash,
                key=(_text(last.get("source_key")), _text(last.get("record_key"))),
            )
        payload = {
            "schema_version": "source_transactions.v2",
            "source_hash_schemas": {row["source_key"]: row.get("hash_schema", "legacy") for row in manifest_rows},
            "base_currency": BASE_CURRENCY,
            "rows": [_row_dict(row) for row in page_rows],
            "limit": clean_limit,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "source_complete": True,
            "empty_authority_verified": not page_rows and not has_more and not cursor,
            "source_keys": list(clean_source_keys),
            "projection_revision": projection_revision,
            "aggregate_hash": aggregate_hash,
            "generated_at": max(
                (_text(row.get("generated_at")) for row in manifest_rows),
                default="",
            ),
        }
        payload["canonical_hash"] = _a8_canonical_hash(payload)
        return payload

    def cost_code_dict(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        return self._a8_page(
            read_model="cost_code_dict",
            table="cloud_cost_code_dict",
            select="""
                code as row_key, code, description, desc_zh, scope_en, scope_zh,
                level, sort_index, source, revision, updated_at
            """,
            order_by="sort_index asc, code asc",
            cursor_columns=("sort_index", "code"),
            limit=limit,
            cursor=cursor,
        )


    def _a8_page(
        self,
        *,
        read_model: str,
        table: str,
        select: str,
        order_by: str,
        cursor_columns: tuple[str, str],
        limit: int,
        cursor: str,
    ) -> dict[str, Any]:
        clean_limit = max(1, min(int(limit or 200), 250))
        revision_row = self._fetchall(
            f"""
            select coalesce(max(revision), 0) as revision, coalesce(max(updated_at::text), '') as generated_at
            from {table}
            where org_id = %s and coalesce(is_deleted, 0) = 0
            """,
            (self._org_id,),
        )[0]
        projection_revision = _int(revision_row.get("revision"))
        generated_at = _text(revision_row.get("generated_at"))
        scope_hash = _a8_scope_hash(read_model)
        after = _decode_a8_cursor(
            cursor, projection_revision=projection_revision, scope_hash=scope_hash
        )
        first_column, second_column = cursor_columns
        where = ""
        params: tuple[Any, ...] = (self._org_id,)
        if after:
            where = f" and ({first_column}, {second_column}) > (%s, %s)"
            params += after
        rows = self._fetchall(
            f"""
            select {select}
            from {table}
            where org_id = %s and coalesce(is_deleted, 0) = 0 {where}
            order by {order_by}
            limit %s
            """,
            params + (clean_limit + 1,),
        )
        has_more = len(rows) > clean_limit
        page_rows = rows[:clean_limit]
        next_cursor = ""
        if has_more and page_rows:
            last = page_rows[-1]
            next_cursor = _encode_a8_cursor(
                projection_revision=projection_revision,
                scope_hash=scope_hash,
                key=(_text(last.get(first_column)), _text(last.get(second_column))),
            )
        payload = {
            "schema_version": "a8_read_model.v1",
            "rows": page_rows,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "source_complete": True,
            "empty_authority_verified": not page_rows and not has_more and not cursor,
            "projection_revision": projection_revision,
            "generated_at": generated_at,
        }
        payload["canonical_hash"] = _a8_canonical_hash(payload)
        return payload

    def project_mapping(self, *, source_project_token: str) -> dict[str, Any]:
        token = _text(source_project_token)
        if not token or ":" in token:
            raise ReadModelUnavailable("project mapping token is invalid")
        rows = self._fetchall(
            """select source_project_token,project_id,mapping_state,mapping_method,
              confidence,flow_count,split_amount_total,revision,is_deleted,updated_at
            from cloud_project_mapping
            where org_id=%s and source_project_token=%s""",
            (self._org_id, token),
        )
        mapping = _row_dict(rows[0]) if rows else {}
        if not mapping:
            return {
                "mapping": {
                    "source_project_token": token,
                    "project_id": "",
                    "mapping_state": "unmatched",
                    "mapping_method": "system",
                    "confidence": 0,
                    "flow_count": 0,
                    "split_amount_total": 0,
                    "revision": 0,
                    "is_deleted": 0,
                    "updated_at": "1970-01-01T00:00:00+00:00",
                },
                "affected_sources": [],
                "projection_refresh": {},
            }
        source_rows = self._fetchall(
            """select source_key,record_key,desc_project,desc_project_addr,
              sw_project_addr,raw_json from source_transactions
            where coalesce(is_deleted,0)=0
            order by source_key,record_key""",
            (),
        )
        affected = [
            {"source_key": _text(row.get("source_key")), "record_key": _text(row.get("record_key"))}
            for row in source_rows
            if token in source_project_tokens(dict(row))
        ]
        outputs = self._fetchall(
            """select output_revision,created_at,source_key,source_batch_id
            from business_flow_projection_outputs
            order by output_revision desc limit 1""",
            (),
        )
        return {
            "mapping": mapping,
            "affected_sources": affected,
            "projection_refresh": _row_dict(outputs[0]) if outputs else {},
        }

    def project_mappings(self, *, source_project_tokens: tuple[str, ...]) -> dict[str, Any]:
        tokens = tuple(_text(token) for token in source_project_tokens)
        if (
            not tokens
            or any(not token or ":" in token for token in tokens)
            or len(set(tokens)) != len(tokens)
            or len({token.casefold() for token in tokens}) != len(tokens)
        ):
            raise ReadModelUnavailable("project mapping token scope is invalid")
        rows = self._fetchall(
            """
            with requested(source_project_token, ordinal) as (
              select source_project_token, ordinal
              from unnest(%s::text[]) with ordinality
                   as input(source_project_token, ordinal)
            )
            select requested.source_project_token,
                   coalesce(mapping.project_id, '') as project_id,
                   coalesce(mapping.mapping_state, 'unmatched') as mapping_state,
                   coalesce(mapping.mapping_method, 'system') as mapping_method,
                   coalesce(mapping.confidence, 0) as confidence,
                   coalesce(mapping.flow_count, 0) as flow_count,
                   coalesce(mapping.split_amount_total, 0) as split_amount_total,
                   coalesce(mapping.revision, 0) as revision,
                   coalesce(mapping.updated_at::text, '') as updated_at
            from requested
            left join cloud_project_mapping mapping
              on mapping.org_id=%s
             and mapping.source_project_token=requested.source_project_token
             and coalesce(mapping.is_deleted,0)=0
            order by requested.ordinal
            """,
            (list(tokens), self._org_id),
        )
        mappings = [_row_dict(row) for row in rows]
        identities = [_text(row.get("source_project_token")) for row in mappings]
        if (
            tuple(identities) != tokens
            or len(set(identities)) != len(identities)
            or len({identity.casefold() for identity in identities}) != len(identities)
        ):
            raise ReadModelUnavailable(
                "project mapping snapshot identities are missing, duplicated, or reordered"
            )
        rows_hash = _a8_canonical_hash(
            {
                "source_project_tokens": list(tokens),
                "mappings": mappings,
            }
        )
        max_revision = max((_int(row.get("revision")) for row in mappings), default=0)
        generated_at = max(
            (_text(row.get("updated_at")) for row in mappings if _text(row.get("updated_at"))),
            default="1970-01-01T00:00:00+00:00",
        )
        payload = {
            "schema_version": "project_mappings.v1",
            "source_project_tokens": list(tokens),
            "mappings": mappings,
            "projection_revision": f"project_mappings:{max_revision}:{rows_hash[:16]}",
            "generated_at": generated_at,
        }
        payload["canonical_hash"] = _a8_canonical_hash(payload)
        return payload

    def flow_projection(
        self,
        *,
        project_ids: tuple[str, ...],
        limit: int = 200,
        cursor: str = "",
    ) -> dict[str, Any]:
        return self._flow_projection_transaction(
            project_ids=project_ids,
            limit=limit,
            cursor=cursor,
            max_limit=1_000,
        )

    def flow_patch_rows(self, *, project_ids: tuple[str, ...], row_ids: tuple[str, ...]) -> list[dict[str, Any]]:
        """Read exact FLOW before/after images on the caller's locked transaction.

        This internal reader makes no completeness or publication claim. Its
        caller owns authorization, dependency locks, revision and outbox fences.
        Empty identities mean no rows; absent/deleted/foreign rows stay absent.
        """
        if self._query_runner is None:
            raise ValueError("FLOW patch rows require a transaction-owned reader")
        if not isinstance(row_ids, tuple) or any(not isinstance(key, str) or not key or key != key.strip() for key in row_ids):
            raise ValueError("FLOW patch row identities are malformed")
        if not isinstance(project_ids, tuple) or any(not isinstance(key, str) or not key or key != key.strip() for key in project_ids):
            raise ValueError("FLOW patch project identities are malformed")
        if not row_ids:
            return []
        return self._flow_projection(project_ids=project_ids, limit=1, cursor="", max_limit=1,
                                     patch_row_ids=tuple(sorted(set(row_ids))))["details"]

    def flow_source_patch_rows(self, *, project_ids: tuple[str, ...],
                               source_records: tuple[tuple[str, str], ...]) -> list[dict[str, Any]]:
        """Read current leaf images for changed source identities, in one query.

        The caller owns authorization and the locked publication transaction.
        Deleted/missing records yield no rows; an empty record set is never global.
        This returns current images, not a complete delta or its publication proof.
        """
        if self._query_runner is None:
            raise ValueError("FLOW source patch rows require a transaction-owned reader")
        if (not isinstance(source_records, tuple) or any(not isinstance(pair, tuple) or len(pair) != 2
                or any(not isinstance(key, str) or not key or key != key.strip() for key in pair)
                for pair in source_records)):
            raise ValueError("FLOW patch source identities are malformed")
        if not isinstance(project_ids, tuple) or any(not isinstance(key, str) or not key or key != key.strip() for key in project_ids):
            raise ValueError("FLOW patch project identities are malformed")
        if not source_records:
            return []
        return self._flow_projection(project_ids=project_ids, limit=1, cursor="", max_limit=1,
            patch_source_records=tuple(sorted(set(source_records))))["details"]

    def flow_patch_rollups(self, *, project_ids: tuple[str, ...]) -> list[dict[str, Any]]:
        """Read only affected FLOW totals in the owning edit transaction."""
        if self._query_runner is None:
            raise ValueError("FLOW patch rollups require a transaction-owned reader")
        if not isinstance(project_ids, tuple) or any(not isinstance(key, str) or not key or key != key.strip() for key in project_ids):
            raise ValueError("FLOW patch project identities are malformed")
        if not project_ids:
            return []
        return [_flow_rollup(row) for row in self._flow_rollup_rows(tuple(sorted(set(project_ids))))]

    def _flow_rollup_rows(self, project_ids, *, fetch=None):
        selected = f" and {project_group_sql()}=any(%s::text[])" if project_ids is not None else ""
        fetch_rows = fetch or self._fetchall
        return fetch_rows(f"""select {project_group_sql()} as recognized_project_id,
            sum(leaf.split_amount) as split_amount,count(*) as row_count,
            max(leaf.output_revision) as output_revision
            from business_flow_projection_leaf_rows leaf
            join source_transactions source on source.org_id=leaf.org_id
              and source.source_key=leaf.source_key and source.record_key=leaf.record_key
              and coalesce(source.is_deleted,0)=0
            where leaf.org_id=%s and leaf.is_leaf=true""" + selected + f"""
            group by {project_group_sql()} order by {project_group_sql()}""",
            (self._org_id, list(project_ids)) if project_ids is not None else (self._org_id,))

    def flow_record(self, *, source_key: str, record_key: str) -> dict[str, Any]:
        """Return one complete source record and every current authoritative leaf."""

        clean_source_key = _text(source_key)
        clean_record_key = _text(record_key)
        if not clean_source_key or not clean_record_key:
            raise ValueError("source_key and record_key are required")
        return self._flow_projection_transaction(
            project_ids=(),
            limit=1,
            cursor="",
            max_limit=1,
            exact_record=(clean_source_key, clean_record_key),
        )

    def scope_status_flow_identity(
        self,
        *,
        scope_key: str,
        authorized_project_ids: tuple[str, ...],
        expected_output_revision: str = "",
        explicit_project_scope: bool = False,
    ) -> dict[str, Any]:
        """Count source workflows once and optionally pin them to a FLOW snapshot."""

        clean_scope = _text(scope_key)
        clean_projects = tuple(
            sorted(
                {
                    _text(project_id)
                    for project_id in authorized_project_ids
                    if _text(project_id)
                }
            )
        )
        if not clean_scope or (clean_scope != "__org__" and clean_projects != (clean_scope,)):
            raise ReadModelUnavailable("scope status flow identity is unavailable")
        project_clause = ""
        params: tuple[Any, ...] = (self._org_id,)
        scoped = clean_scope != "__org__" or explicit_project_scope
        if scoped:
            project_clause = f"and {project_group_sql()}=any(%s::text[])"
            params = (self._org_id, list(clean_projects))
        try:
            rows = self._fetchall(
                f"""
                select latest.output_revision,
                       (
                         select count(distinct (leaf.source_key, leaf.record_key))::bigint
                         from business_flow_projection_leaf_rows leaf
                         join source_transactions source
                           on source.source_key=leaf.source_key
                          and source.record_key=leaf.record_key
                          and coalesce(source.is_deleted,0)=0
                         where leaf.org_id=%s
                           and leaf.is_leaf=true
                           {project_clause}
                       ) as flow_count
                from (
                  select output_revision
                  from business_flow_projection_outputs
                  order by output_revision desc
                  limit 1
                ) latest
                """,
                params,
            )
        except Exception as exc:
            if _is_projection_schema_unavailable(exc):
                raise ReadModelUnavailable(
                    "scope status flow projection is unavailable"
                ) from exc
            raise
        if len(rows) != 1:
            raise ReadModelUnavailable("scope status flow identity is unavailable")
        output_revision = _int(rows[0].get("output_revision"))
        raw_flow_count = rows[0].get("flow_count")
        if isinstance(raw_flow_count, bool) or raw_flow_count is None:
            raise ReadModelUnavailable("scope status flow identity is unavailable")
        try:
            flow_count = int(raw_flow_count)
        except (TypeError, ValueError) as exc:
            raise ReadModelUnavailable("scope status flow identity is unavailable") from exc
        if (
            output_revision <= 0
            or flow_count < 0
            or str(raw_flow_count).strip() != str(flow_count)
        ):
            raise ReadModelUnavailable("scope status flow identity is unavailable")
        if scoped:
            output_revision, _ = self._flow_scope_generation(
                clean_projects, output_revision, "", allow_unpublished=not expected_output_revision,
            )
        expected_revision = _text(expected_output_revision)
        if expected_revision and str(output_revision) != expected_revision:
            raise ReadModelUnavailable(
                "flow projection revision changed during scope status read"
            )
        return {
            "scope_key": clean_scope,
            "authorized_project_ids": list(clean_projects),
            "flow_projection_revision": str(output_revision),
            "flow_count": flow_count,
        }

    def publication_flow_identities(self, *, project_ids: tuple[str, ...]) -> dict[str, dict[str, Any]]:
        """Read physical workflow identities once for a guarded publication.

        The caller owns the transaction and its dependency scope. Deferred
        publication uses the physical FLOW revision, as does the singleton
        reader. Legacy eager mode retains its project-head fallback semantics.
        """
        from .deferred_project_publication import deferred_publication_enabled

        if self._query_runner is None:
            raise ValueError("publication flow identities require a transaction-owned reader")
        projects = tuple(sorted({_text(project) for project in project_ids if _text(project)}))
        if not projects:
            return {}
        if "__org__" in projects:
            raise ReadModelUnavailable("scope status flow identity is unavailable")
        try:
            rows = self._fetchall(f"""with latest as materialized (
                select output_revision from business_flow_projection_outputs order by output_revision desc limit 1
            ), counts as materialized (
                select {project_group_sql()} as project_id,
                       count(distinct (leaf.source_key, leaf.record_key))::bigint as flow_count
                from business_flow_projection_leaf_rows leaf
                join source_transactions source on source.source_key=leaf.source_key
                  and source.record_key=leaf.record_key and coalesce(source.is_deleted,0)=0
                where leaf.org_id=%s and leaf.is_leaf=true and {project_group_sql()}=any(%s::text[])
                group by {project_group_sql()}
            )
            select selected.project_id,latest.output_revision,head.revision as project_revision,
                   coalesce(counts.flow_count,0) as flow_count
            from unnest(%s::text[]) selected(project_id) cross join latest
            left join counts on counts.project_id=selected.project_id
            left join business_project_analysis_heads head on head.org_id=%s and head.project_id=selected.project_id
            order by selected.project_id""", (self._org_id, list(projects), list(projects), self._org_id))
        except Exception as exc:
            if _is_projection_schema_unavailable(exc):
                raise ReadModelUnavailable("scope status flow projection is unavailable") from exc
            raise
        if len(rows) != len(projects) or {row.get("project_id") for row in rows} != set(projects):
            raise ReadModelUnavailable("scope status flow identity is unavailable")
        result = {}
        physical_revision = deferred_publication_enabled()
        for row in rows:
            output_revision = _int(row.get("output_revision"))
            raw_flow_count = row.get("flow_count")
            if isinstance(raw_flow_count, bool) or raw_flow_count is None:
                raise ReadModelUnavailable("scope status flow identity is unavailable")
            try:
                flow_count = int(raw_flow_count)
            except (TypeError, ValueError) as exc:
                raise ReadModelUnavailable("scope status flow identity is unavailable") from exc
            if output_revision <= 0 or flow_count < 0 or str(raw_flow_count).strip() != str(flow_count):
                raise ReadModelUnavailable("scope status flow identity is unavailable")
            project = row["project_id"]
            project_revision = _int(row.get("project_revision"))
            result[project] = {
                "scope_key": project, "authorized_project_ids": [project],
                "flow_projection_revision": str(output_revision if physical_revision
                                                else project_revision if project_revision > 0 else output_revision),
                "flow_count": flow_count,
            }
        return {project: result[project] for project in projects}

    def _flow_scope_generation(self, project_ids, global_revision, generated_at, *, allow_unpublished=False):
        """Bind pages to their published projects, including projects now empty."""
        from .deferred_project_publication import deferred_publication_enabled

        if deferred_publication_enabled():
            # FLOW pages are bound to the actual physical FLOW publication.
            # Financial readiness is guarded separately; demand for a fact
            # packet must not invent or delay a physical FLOW revision.
            return global_revision, generated_at
        if not project_ids:
            return global_revision, generated_at
        heads = self._fetchall(
            "select project_id,revision,generated_at from business_project_analysis_heads "
            "where org_id=%s and project_id=any(%s::text[]) order by project_id",
            (self._org_id, list(project_ids)),
        )
        if ({str(row["project_id"]) for row in heads} != set(project_ids)
                or any(_int(row["revision"]) <= 0 for row in heads)):
            if allow_unpublished:
                # Initial facts preparation has no head yet. Its final binding
                # replaces this temporary identity before making it visible.
                return global_revision, generated_at
            raise ReadModelUnavailable("flow project generation is awaiting publication")
        return max(_int(row["revision"]) for row in heads), max(_text(row["generated_at"]) for row in heads)

    def complete_flow_projection(
        self,
        *,
        project_ids: tuple[str, ...],
        limit: int = 1_000,
        cursor: str = "",
    ) -> dict[str, Any]:
        """Compatibility wrapper over the revision-bound flow page reader."""

        return self._flow_projection_transaction(
            project_ids=project_ids,
            limit=limit,
            cursor=cursor,
            max_limit=1_000,
        )

    def complete_flow_projection_at_event(
        self,
        *,
        project_ids: tuple[str, ...],
        limit: int = 1_000,
        cursor: str = "",
        event_sequence: int,
    ) -> dict[str, Any]:
        """Bind runtime pages and hashes to the durable change-event cursor."""

        return self._flow_projection_transaction(
            project_ids=project_ids,
            limit=limit,
            cursor=cursor,
            max_limit=1_000,
            event_sequence=event_sequence,
        )

    def warm_flow_projection(self, *, event_sequence: int) -> None:
        """Prepare the organization manifest hash before the API reports ready."""

        if self._query_runner is not None:
            return
        self.complete_flow_projection_at_event(
            project_ids=(),
            limit=1,
            event_sequence=event_sequence,
        )

    def read_complete_flow_projection_at_event(
        self, *, project_ids: tuple[str, ...], event_sequence: int = 0,
    ) -> dict[str, Any]:
        """Read complete runtime inputs, with their row checksum and footer.

        The runtime normalizer discards native canonical_hash; complete inputs
        omit that unused whole-object encoding. The published runtime envelope
        still computes and verifies its own complete content identity.
        """
        return self._flow_projection_transaction(
            project_ids=project_ids, limit=1, cursor="", max_limit=1,
            event_sequence=event_sequence, complete_scan=True,
        )

    def _flow_projection_transaction(
        self,
        *,
        project_ids: tuple[str, ...],
        limit: int,
        cursor: str,
        max_limit: int,
        event_sequence: int = 0,
        exact_record: tuple[str, str] | None = None,
        complete_scan: bool = False,
    ) -> dict[str, Any]:
        if self._query_runner is not None:
            return self._flow_projection(
                project_ids=project_ids,
                limit=limit,
                cursor=cursor,
                max_limit=max_limit,
                event_sequence=event_sequence,
                exact_record=exact_record,
                complete_scan=complete_scan,
            )
        pool_wait_started = time.perf_counter()
        pool = self._connection_pool()
        with pool.connection(timeout=self._pool_timeout_seconds) as conn:
            pool_wait_seconds = time.perf_counter() - pool_wait_started
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("set transaction isolation level repeatable read read only")
                self._read_context.connection = conn
                self._read_context.pool_wait_seconds = pool_wait_seconds
                try:
                    if complete_scan:
                        # Avoid compile overhead for this interactive full read;
                        # SET LOCAL is restored on transaction exit.
                        conn.execute("set local jit=off")
                        # A complete scan joins materialized sibling/history
                        # sets. Missing or stale statistics can estimate one
                        # leaf and repeatedly scan those full sets per row.
                        # Prefer set joins only for this complete-read transaction;
                        # necessary lateral loops remain available to PostgreSQL.
                        conn.execute("set local enable_nestloop=off")
                    return self._flow_projection(
                        project_ids=project_ids,
                        limit=limit,
                        cursor=cursor,
                        max_limit=max_limit,
                        event_sequence=event_sequence,
                        exact_record=exact_record,
                        complete_scan=complete_scan,
                    )
                finally:
                    self._read_context.connection = None
                    self._read_context.pool_wait_seconds = 0.0

    def _flow_projection(
        self,
        *,
        project_ids: tuple[str, ...],
        limit: int,
        cursor: str,
        max_limit: int,
        event_sequence: int = 0,
        exact_record: tuple[str, str] | None = None,
        complete_scan: bool = False,
        patch_row_ids: tuple[str, ...] | None = None,
        patch_source_records: tuple[tuple[str, str], ...] | None = None,
    ) -> dict[str, Any]:
        patch_scan = patch_row_ids is not None or patch_source_records is not None
        if patch_row_ids is not None and patch_source_records is not None:
            raise ValueError("FLOW patch cannot combine row and source identities")
        if patch_scan and (complete_scan or cursor or exact_record is not None):
            raise ValueError("FLOW patch cannot combine complete or paged reads")
        if complete_scan and (cursor or exact_record is not None):
            raise ValueError("complete FLOW scan cannot accept a cursor or record filter")
        clean_project_ids = tuple(
            sorted({_text(project_id) for project_id in project_ids if _text(project_id)})
        )
        clean_limit = max(1, min(int(limit or 200), int(max_limit)))

        def fetch(query: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
            try:
                return self._fetchall(query, params)
            except Exception as exc:
                if _is_projection_schema_unavailable(exc):
                    raise ReadModelUnavailable(
                        "flow projection migration 019 is unavailable"
                    ) from exc
                raise

        output_revision, generated_at = 0, ""
        if not patch_scan:
            outputs = fetch(
                """select output_revision, source_key, source_batch_id,
                          detail_rows, rollup_rows, created_at
                from business_flow_projection_outputs
                order by output_revision desc
                limit 1""",
                (),
            )
            if not outputs:
                raise ReadModelUnavailable("flow projection output is unavailable")
            output = outputs[0]
            output_revision = _int(output.get("output_revision"))
            if output_revision <= 0:
                raise ReadModelUnavailable("flow projection output revision is unavailable")
            generated_at = _text(output.get("created_at"))
            if not generated_at:
                raise ReadModelUnavailable("flow projection output timestamp is unavailable")
            output_revision, generated_at = self._flow_scope_generation(
                clean_project_ids, output_revision, generated_at,
            )
        # Cursor identity is bound to the projection revision and authority
        # scope.  The durable event cursor is validated independently by the
        # runtime envelope, so including it here would invalidate every cached
        # page after an unrelated one-row edit.
        scope_hash = _flow_scope_hash(clean_project_ids)
        flow_query, query_offset = _decode_flow_query_cursor(
            cursor,
            output_revision=output_revision,
            scope_hash=scope_hash,
        )
        cursor_key = (
            None
            if flow_query is not None
            else _decode_flow_cursor(
                cursor,
                output_revision=output_revision,
                scope_hash=scope_hash,
            )
        )
        details: list[dict[str, Any]] = []
        rollups: list[dict[str, Any]] = []
        total_count = 0
        base_total_count = 0
        has_more = False
        next_cursor = ""
        if True:
            project_scope_sql = f"and {project_group_sql('scoped')}=any(%s)"
            if clean_project_ids:
                scope_cte_sql = f"""
                with recursive selected_scope_rows as (
                  select scoped.org_id,scoped.source_key,scoped.record_key,
                         scoped.row_id,scoped.parent_row_id,
                         scoped.row_id as origin_row_id,
                         {project_group_sql("scoped")} as project_id,
                         scoped.split_amount as selected_split_amount
                  from business_flow_projection_leaf_rows scoped
                  where scoped.org_id=%s
                    and scoped.is_leaf=true
                    {project_scope_sql}
                  union
                  select parent.org_id,parent.source_key,parent.record_key,
                         parent.row_id,parent.parent_row_id,
                         selected.origin_row_id,selected.project_id,
                         selected.selected_split_amount
                  from business_flow_projection_leaf_rows parent
                  join selected_scope_rows selected
                    on selected.org_id=parent.org_id
                   and selected.source_key=parent.source_key
                   and selected.record_key=parent.record_key
                   and selected.parent_row_id=parent.row_id
                ), scoped_records as materialized (
                  select org_id,source_key,record_key,row_id,
                         coalesce(min(nullif(project_id,'')), '') as project_id,
                         sum(selected_split_amount) as scoped_split_amount
                  from selected_scope_rows
                  group by org_id,source_key,record_key,row_id
                )
                """
                # Project-scoped Flow is only a filtered presentation of the
                # same revision-bound leaf facts used by Total Flow.  Never
                # resolve the name again from the live project master here:
                # a rename/delete between projection rebuilds would make the
                # same row_id display differently or disappear by scope.
                recognized_project_sql = "leaf.recognized_project_id"
                recognized_project_state_sql = "leaf.recognized_project_state"
                recognized_project_name_sql = "leaf.recognized_project_name"
                split_amount_sql = "coalesce(leaf.split_amount, 0)"
                # Cursor routing uses the same stable group identity as scope
                # selection. Original-name leaves deliberately keep an empty
                # recognized_project_id; that is not a valid continuation key.
                cursor_project_sql = project_group_sql()
                detail_from_sql = """
                from scoped_records scope
                join business_flow_projection_leaf_rows leaf
                  on leaf.org_id=scope.org_id
                 and leaf.source_key=scope.source_key
                 and leaf.record_key=scope.record_key
                 and leaf.row_id=scope.row_id
                """
                detail_params = (
                    self._org_id,
                    list(clean_project_ids),
                    self._org_id,
                )
                if complete_scan or patch_scan:
                    # Complete FLOW publishes leaves, never ancestor rows. Keep
                    # the selected facts directly instead of recursively expanding
                    # parents and joining their multi-column identities back to
                    # the same leaf table (which severely underestimates cardinality).
                    scope_cte_sql = f"""
                    with scoped_records as not materialized (
                      select scoped.* from business_flow_projection_leaf_rows scoped
                      where scoped.org_id=%s and scoped.is_leaf=true
                        and {project_group_sql("scoped")}=any(%s)
                    )
                    """
                    detail_from_sql = "from scoped_records leaf"
            else:
                scope_cte_sql = ""
                # Organization-wide Total Flow is already leaf-scoped.  Each
                # split leaf owns its recognized project identity; borrowing
                # the minimum project id from sibling leaves corrupts
                # multi-project records by pairing that id with this leaf's
                # project name.
                recognized_project_sql = "leaf.recognized_project_id"
                recognized_project_state_sql = "leaf.recognized_project_state"
                recognized_project_name_sql = "leaf.recognized_project_name"
                split_amount_sql = "coalesce(leaf.split_amount, 0)"
                cursor_project_sql = "leaf.org_id"
                detail_from_sql = """
                from business_flow_projection_leaf_rows leaf
                """
                detail_params = (self._org_id,)
            if complete_scan:
                # Expand each history once, then hash-join its typed identities to
                # the authorized leaves. DISTINCT is by history identity, not log
                # text: one history may match several keys on the same leaf.
                # Materialize only keys that can match history, rather than
                # retaining five candidates for every unrelated leaf.
                history_ctes = f"""
                flow_history_keys as materialized (
                  select history.source_key, history.migrated_at,
                         concat_ws(' → ', history.payload->>'old_value',
                                   history.payload->>'new_value') as entry,
                         history_key.kind, history_key.identity
                  from business_adjustment_history history
                  cross join lateral (values
                    ('reference', history.reference_key),
                    ('row', history.payload->>'row_id'),
                    ('record', history.payload->>'record_id')
                  ) history_key(kind, identity)
                ), flow_history_targets as materialized (
                  select leaf.org_id,leaf.row_id,leaf_key.kind,leaf_key.identity
                  {detail_from_sql}
                  cross join lateral (values
                    ('reference', leaf.row_id), ('reference', leaf.record_key),
                    ('reference', leaf.record_id::text), ('row', leaf.row_id),
                    ('record', leaf.record_id::text)
                  ) leaf_key(kind, identity)
                  where leaf.org_id=%s and leaf.is_leaf=true
                    and exists(select 1 from flow_history_keys matching_history
                      where matching_history.kind=leaf_key.kind
                        and matching_history.identity=leaf_key.identity)
                ), flow_history_matches as (
                  select distinct target.org_id, target.row_id, history.source_key,
                         history.migrated_at, history.entry
                  from flow_history_targets target
                  join flow_history_keys history
                    on history.kind=target.kind and history.identity=target.identity
                ), flow_history_logs as materialized (
                  select org_id,row_id,
                         string_agg(entry, E'\\n' order by migrated_at,source_key) as adjustment_log
                  from flow_history_matches group by org_id,row_id
                )
                """
                scope_cte_sql = (scope_cte_sql.rstrip() + "," if scope_cte_sql else "with ") + history_ctes
                detail_params = (*detail_params[:-1], self._org_id, detail_params[-1])
            canonical_content_row_sql = _flow_canonical_row_sql(
                recognized_project_sql,
                split_amount_sql=split_amount_sql,
                recognized_project_name_sql=recognized_project_name_sql,
                materialize_values=complete_scan,
            ) if not patch_scan else "''::text"
            adjustment_join_sql = (
                "left join flow_history_logs adjustment "
                "on adjustment.org_id=leaf.org_id and adjustment.row_id=leaf.row_id"
                if complete_scan else """
                left join lateral (
                  select string_agg(
                    concat_ws(' → ', history.payload->>'old_value', history.payload->>'new_value'),
                    E'\n' order by history.migrated_at, history.source_key
                  ) as adjustment_log
                  from business_adjustment_history history
                  where history.reference_key in (
                    leaf.row_id, leaf.record_key, leaf.record_id::text
                  )
                     or history.payload->>'row_id'=leaf.row_id
                     or history.payload->>'record_id'=leaf.record_id::text
                ) adjustment on true
                """
            )
            source_code_input = "coalesce(nullif(source.sw_cost_code, ''), source.desc_cost_code, '')"
            source_code_input_sql = "source.code_text" if complete_scan else source_code_input
            source_code_org_sql = "source.org_id" if complete_scan else "leaf.org_id"
            source_code_join_sql = f"""
                left join lateral (
                  select
                    string_agg(
                      concat_ws(
                        ' ',
                        coalesce(
                          dictionary.code,
                          nullif(btrim(source_code.token), '')
                        ),
                        nullif(dictionary.description, '')
                      ),
                      ' | ' order by source_code.ordinal
                    ) as display,
                    string_agg(
                      coalesce(dictionary.description, ''),
                      ' | ' order by source_code.ordinal
                    ) as description,
                    bool_and(
                      nullif(btrim(dictionary.description), '') is not null
                    ) as all_matched
                  from unnest(
                    regexp_split_to_array(
                      translate(
                        {source_code_input_sql},
                        chr(10) || chr(13),
                        '||'
                      ),
                      '[[:space:]]*[|;,；，]+[[:space:]]*'
                    )
                  ) with ordinality as source_code(token, ordinal)
                  left join lateral (
                    select case
                      when btrim(source_code.token) ~
                           '^[0-9]{{3}}[[:space:]]*-[[:space:]]*[0-9]{{4}}([^0-9]|$)'
                      then concat(
                        lpad(
                          ((regexp_match(
                            btrim(source_code.token),
                            '^([0-9]{{3}})[[:space:]]*-[[:space:]]*([0-9]{{2}})([0-9]{{2}})'
                          ))[1])::integer::text,
                          2,
                          '0'
                        ),
                        '-',
                        lpad(
                          ((regexp_match(
                            btrim(source_code.token),
                            '^([0-9]{{3}})[[:space:]]*-[[:space:]]*([0-9]{{2}})([0-9]{{2}})'
                          ))[2])::integer::text,
                          2,
                          '0'
                        ),
                        '-',
                        lpad(
                          ((regexp_match(
                            btrim(source_code.token),
                            '^([0-9]{{3}})[[:space:]]*-[[:space:]]*([0-9]{{2}})([0-9]{{2}})'
                          ))[3])::integer::text,
                          4,
                          '0'
                        )
                      )
                      when btrim(source_code.token) ~
                           '^[0-9]{{1,2}}[[:space:]]*-[[:space:]]*[0-9]{{1,2}}[[:space:]]*-[[:space:]]*[0-9]{{1,4}}([^0-9]|$)'
                      then concat(
                        lpad(
                          ((regexp_match(
                            btrim(source_code.token),
                            '^([0-9]{{1,2}})[[:space:]]*-[[:space:]]*([0-9]{{1,2}})[[:space:]]*-[[:space:]]*([0-9]{{1,4}})'
                          ))[1])::integer::text,
                          2,
                          '0'
                        ),
                        '-',
                        lpad(
                          ((regexp_match(
                            btrim(source_code.token),
                            '^([0-9]{{1,2}})[[:space:]]*-[[:space:]]*([0-9]{{1,2}})[[:space:]]*-[[:space:]]*([0-9]{{1,4}})'
                          ))[2])::integer::text,
                          2,
                          '0'
                        ),
                        '-',
                        lpad(
                          ((regexp_match(
                            btrim(source_code.token),
                            '^([0-9]{{1,2}})[[:space:]]*-[[:space:]]*([0-9]{{1,2}})[[:space:]]*-[[:space:]]*([0-9]{{1,4}})'
                          ))[3])::integer::text,
                          4,
                          '0'
                        )
                      )
                      else btrim(source_code.token)
                    end as normalized_code
                  ) source_code_identity on true
                  left join cloud_cost_code_dict dictionary
                    on dictionary.org_id={source_code_org_sql}
                   and dictionary.code=source_code_identity.normalized_code
                   and coalesce(dictionary.is_deleted,0)=0
                  where nullif(btrim(source_code.token), '') is not null
                ) flow_code_dictionary on true
            """
            if complete_scan:
                # Keep the active-source predicate on the column itself so its
                # statistics remain usable; NULL retains the legacy active meaning.
                scope_cte_sql += f""",
                flow_code_inputs as materialized (
                  select distinct leaf.org_id, {source_code_input} as code_text
                  {detail_from_sql}
                  join source_transactions source
                    on source.source_key=leaf.source_key and source.record_key=leaf.record_key
                   and (source.is_deleted=0 or source.is_deleted is null)
                  where leaf.org_id=%s and leaf.is_leaf=true
                ), flow_code_displays as materialized (
                  select source.org_id, source.code_text, flow_code_dictionary.*
                  from flow_code_inputs source
                  {source_code_join_sql}
                )
                """
                detail_params = (*detail_params[:-1], self._org_id, detail_params[-1])
                source_code_join_sql = f"""
                left join flow_code_displays flow_code_dictionary
                  on flow_code_dictionary.org_id=leaf.org_id
                 and flow_code_dictionary.code_text={source_code_input}
                """
            record_sibling_columns = f"""
                       array(
                         select distinct {project_group_sql("sibling")}
                         from business_flow_projection_leaf_rows sibling
                         where sibling.org_id=leaf.org_id
                           and sibling.source_key=leaf.source_key
                           and sibling.record_key=leaf.record_key
                           and sibling.is_leaf=true
                           and {project_group_sql("sibling")} is not null
                         order by {project_group_sql("sibling")}
                       ) as record_project_ids,
                       array(
                         select sibling.row_id from business_flow_projection_leaf_rows sibling
                         where sibling.org_id=leaf.org_id and sibling.source_key=leaf.source_key
                           and sibling.record_key=leaf.record_key and sibling.is_leaf=true
                         order by sibling.row_id
                       ) as record_row_ids
            """
            record_sibling_join = ""
            if complete_scan:
                scope_cte_sql += f""",
                flow_record_targets as materialized (
                  select distinct leaf.org_id,leaf.source_key,leaf.record_key
                  {detail_from_sql}
                  where leaf.org_id=%s and leaf.is_leaf=true
                ), flow_record_siblings as materialized (
                  select sibling.org_id,sibling.source_key,sibling.record_key,
                         array_agg(sibling.row_id order by sibling.row_id) as record_row_ids,
                         coalesce(array_agg(distinct {project_group_sql("sibling")}
                           order by {project_group_sql("sibling")}) filter
                           (where {project_group_sql("sibling")} is not null),
                           array[]::text[]) as record_project_ids
                  from flow_record_targets target
                  join business_flow_projection_leaf_rows sibling
                    on sibling.org_id=target.org_id and sibling.source_key=target.source_key
                   and sibling.record_key=target.record_key and sibling.is_leaf=true
                  group by sibling.org_id,sibling.source_key,sibling.record_key
                )
                """
                detail_params = (*detail_params[:-1], self._org_id, detail_params[-1])
                record_sibling_columns = "record_siblings.record_project_ids, record_siblings.record_row_ids"
                record_sibling_join = """
                left join flow_record_siblings record_siblings
                  on record_siblings.org_id=leaf.org_id and record_siblings.source_key=leaf.source_key
                 and record_siblings.record_key=leaf.record_key
                """
            # Assigned-contract display follows contract_ledger() visibility.
            # Keep unresolved IDs without exposing out-of-scope header details.
            contract_scope_sql = ""
            if clean_project_ids:
                contract_scope_sql = """ and (
                    contract.project_id=any(%s::text[]) or exists (
                        select 1 from cloud_contract_ledger_lines scoped_contract_line
                        where scoped_contract_line.org_id=contract.org_id
                          and scoped_contract_line.contract_id=contract.id
                          and scoped_contract_line.project_id=any(%s::text[])
                          and coalesce(scoped_contract_line.is_deleted,0)=0
                    )
                )"""
                detail_params = (*detail_params[:-1], list(clean_project_ids), list(clean_project_ids), detail_params[-1])
            detail_query = f"""
                {scope_cte_sql}
                select {recognized_project_sql} as recognized_project_id,
                       {cursor_project_sql} as cursor_project_id,
                       leaf.source_key, leaf.record_key,
                       leaf.record_id, leaf.row_id, leaf.parent_row_id, leaf.level,
                       {record_sibling_columns},
                       leaf.sort_order, leaf.is_leaf,
                       leaf.project_name as split_project_name,
                       leaf.cost_code as split_cost_code,
                       {flow_original_project_sql()} as project_name,
                       coalesce(nullif(source.sw_cost_code, ''),
                                source.desc_cost_code, '') as cost_code,
                       {recognized_project_state_sql} as recognized_project_state,
                       {recognized_project_name_sql} as recognized_project_name,
                       leaf.recognized_cost_code, leaf.recognized_cost_code_state,
                       leaf.recognized_cost_code_desc,
                       coalesce(flow_code_dictionary.description, '')
                         as flow_cost_code_description,
                       coalesce(flow_code_dictionary.display, '')
                         as flow_cost_code_display,
                       coalesce(flow_code_dictionary.all_matched, false)
                         as flow_cost_code_all_matched,
                       {_flow_recognized_description_sql()}
                         as recognized_cost_code_description,
                       {split_amount_sql} as split_amount,
                        {_flow_query_cell_sql('split_basis', split_amount_sql=split_amount_sql)} as split_basis,
                       coalesce(leaf.warning_flags::text, manual.warning_flags, '[]') as warning_flags,
                       leaf.is_user_modified, leaf.source_batch_id, leaf.output_revision,
                       leaf.contract_allocation,
                       coalesce(manual.revision, leaf.output_revision, 0) as row_revision,
                       {_flow_effective_in_dynamic_value_sql()} as include_in_dynamic,
                       coalesce(cell.value, '') as _source_include_in_dynamic,
                       coalesce(cell.revision, 0) as cell_state_revision,
                       {leaf_override_sql("remark", "coalesce(remark_override.value, source.remark, '')")} as remark,
                       coalesce(remark_override.revision, 0)
                         as remark_state_revision,
                       {effective_contract_ids_sql()} as contract_ids_json,
                       coalesce(attribution.allocations_json, '[]') as contract_allocations_json,
                       (
                         select coalesce(jsonb_agg(jsonb_build_object(
                           'id', selected.contract_id,
                           'resolved', contract.id is not null,
                           'name', contract.contract_name,
                           'vendor', coalesce(contract_manual_vendor.vendor_name,contract_vendor.vendor_name,
                             contract.vendor_name,''),
                           'contract_method', contract.contracting_method,
                           'total_amount', contract.contract_amount
                         ) order by selected.position), '[]'::jsonb)
                         from jsonb_array_elements_text(({effective_contract_ids_sql()})::jsonb)
                           with ordinality selected(contract_id, position)
                         left join cloud_contract_ledger contract
                           on contract.org_id=leaf.org_id and contract.id=selected.contract_id
                          and coalesce(contract.is_deleted,0)=0{contract_scope_sql}
                         left join cloud_custom_cell_values contract_vendor_override
                           on contract_vendor_override.org_id=contract.org_id
                          and contract_vendor_override.view_key='contract_ledger'
                          and contract_vendor_override.row_key=contract.id
                          and contract_vendor_override.column_key='recognized_vendor_id'
                          and coalesce(contract_vendor_override.is_deleted,0)=0
                         left join cloud_vendor_master contract_manual_vendor
                           on contract_manual_vendor.org_id=contract.org_id
                          and contract_manual_vendor.vendor_id=contract_vendor_override.value
                          and coalesce(contract_manual_vendor.is_deleted,0)=0
                         left join cloud_vendor_master contract_vendor
                           on contract_vendor.org_id=contract.org_id
                          and contract_vendor.vendor_id=contract.vendor_id
                          and coalesce(contract_vendor.is_deleted,0)=0
                       ) as attributed_contract_entries,
                       coalesce(override.revision, attribution.output_revision, 0)
                         as contract_override_revision,
                       coalesce(override.revision,0) as allocation_assignment_revision,
                        override.contract_ids_json as override_contract_ids_json,
                       coalesce(manual.leaf_overrides_json::jsonb->>'attributed_contract','') as allocation_line_id,
                       coalesce(vendor_override_revision.revision, 0)
                         as vendor_override_revision,
                       coalesce(nullif(amount_override.value, ''), source.amount)
                         as flow_amount,
                       coalesce(flow_amount_override_revision.revision, 0)
                         as flow_amount_override_revision,
                        coalesce(source.desc_cost_code, '') as desc_cost_code,
                        coalesce(source.sw_cost_code, '') as sw_cost_code,
                        coalesce(source.payer, '') as payer,
                        coalesce(source.payee, '') as raw_payee,
                        {leaf_override_sql("recognized_vendor_id", "coalesce(vendor.recognized_vendor_id, '')")} as vendor_id,
                        {leaf_override_sql("recognized_vendor_name", recognized_vendor_caption_sql())} as vendor_name,
                        vendor.recognition_schema_version as vendor_recognition_schema_version,
                        case when manual.leaf_overrides_json::jsonb ? 'recognized_vendor_name' then 'user'
                             else coalesce(vendor.recognized_vendor_state, '') end as vendor_state,
                        coalesce(source.flow_type, '') as flow_type,
                        coalesce(source.request_no, '') as request_no,
                        coalesce(source.status, '') as flow_status,
                        coalesce(source.has_attachment, '') as has_attachment,
                        coalesce(source.attachment_count, '') as attachment_count,
                        coalesce(source.url, '') as attachment,
                        coalesce(source.split_row_type, '') as split_row_type,
                        coalesce(source.desc_reason, '') as desc_reason,
                        coalesce(source.desc_details, '') as desc_details,
                        coalesce(source.desc_project, '') as desc_project,
                        coalesce(source.desc_project_addr, '') as desc_project_addr,
                        coalesce(source.sw_project_addr, '') as sw_project_addr,
                        coalesce(adjustment.adjustment_log, '') as adjustment_log,
                        ''::text as download_info,
                       {canonical_content_row_sql}
                          as canonical_content_row
                {detail_from_sql}
                {record_sibling_join}
                join source_transactions source
                  on source.source_key=leaf.source_key and source.record_key=leaf.record_key
                 and (source.is_deleted=0 or source.is_deleted is null)
                left join business_vendor_resolution_rows vendor
                  on vendor.org_id=leaf.org_id and vendor.source_key=leaf.source_key
                 and vendor.record_key=leaf.record_key
                {source_code_join_sql}
                left join cloud_cost_code_dict recognized_code_dictionary
                  on recognized_code_dictionary.org_id=leaf.org_id
                 and recognized_code_dictionary.code=leaf.recognized_cost_code
                 and coalesce(recognized_code_dictionary.is_deleted,0)=0
                left join split_rows manual
                  on manual.org_id=leaf.org_id and manual.row_id=leaf.row_id
                 and coalesce(manual.is_deleted,0)=0
                left join cell_state cell
                  on cell.org_id=leaf.org_id
                 and cell.record_id=leaf.record_id
                 and cell.column='include_in_dynamic'
                 and coalesce(cell.is_deleted,0)=0
                left join cell_state remark_override
                  on remark_override.org_id=leaf.org_id
                 and remark_override.record_id=leaf.record_id
                 and remark_override.column='remark'
                 and coalesce(remark_override.is_deleted,0)=0
                left join cloud_contract_row_overrides override
                  on override.org_id=leaf.org_id and override.row_id=leaf.row_id
                 and coalesce(override.is_deleted,0)=0
                left join business_revisions vendor_override_revision
                  on vendor_override_revision.entity_key=
                     'vendor_resolution_override:' || leaf.record_id::text
                left join cell_state amount_override
                  on amount_override.org_id=leaf.org_id
                 and amount_override.record_id=leaf.record_id
                 and amount_override.column='amount'
                 and coalesce(amount_override.is_deleted,0)=0
                left join business_revisions flow_amount_override_revision
                  on flow_amount_override_revision.entity_key=
                     'flow_amount_override:' || leaf.record_id::text
                left join business_contract_attribution_rows attribution
                  on attribution.org_id=leaf.org_id and attribution.row_id=leaf.row_id
                {adjustment_join_sql}
                where leaf.org_id=%s and leaf.is_leaf=true
            """
            if patch_scan:
                if patch_source_records is not None:
                    detail_query += " and (leaf.source_key,leaf.record_key) in (select * from unnest(%s::text[],%s::text[]))"
                    patch_params = ([pair[0] for pair in patch_source_records], [pair[1] for pair in patch_source_records])
                else:
                    detail_query += " and leaf.row_id=any(%s::text[])"
                    patch_params = (list(patch_row_ids),)
                detail_query += f" order by {cursor_project_sql},leaf.record_id,leaf.sort_order,leaf.row_id,leaf.source_key"
                return {"details": [_flow_detail(row) for row in fetch(detail_query, (*detail_params, *patch_params))]}
            if exact_record is not None:
                exact_source_key, exact_record_key = exact_record
                detail_query += """
                  and leaf.source_key=%s and leaf.record_key=%s
                  order by leaf.record_id, leaf.sort_order, leaf.row_id
                """
                fetched = fetch(
                    detail_query,
                    (*detail_params, exact_source_key, exact_record_key),
                )
                details = [_flow_detail(row) for row in fetched]
                if not details:
                    raise ReadModelUnavailable(
                        "authoritative flow record has no current leaf rows"
                    )
                if any(
                    row["source_key"] != exact_source_key
                    or row["record_key"] != exact_record_key
                    for row in details
                ):
                    raise ReadModelUnavailable(
                        "authoritative flow record identity changed during read"
                    )
                record_ids = {
                    _int(row.get("record_id")) for row in details
                }
                if len(record_ids) != 1 or next(iter(record_ids)) <= 0:
                    raise ReadModelUnavailable(
                        "authoritative flow record identity is inconsistent"
                    )
                from .source_data_read import _SOURCE_ROW_SQL, _source_data_row

                source_rows = fetch(
                    _SOURCE_ROW_SQL,
                    (
                        self._org_id,
                        self._org_id,
                        exact_source_key,
                        exact_record_key,
                    ),
                )
                if len(source_rows) != 1:
                    raise ReadModelUnavailable(
                        "authoritative flow record source row is unavailable"
                    )
                event_rows = fetch(
                    "select coalesce(max(delivery_sequence),0) as event_sequence "
                    "from business_change_events where org_id=%s",
                    (self._org_id,),
                )
                event_sequence = _int(
                    (event_rows[0] if event_rows else {}).get("event_sequence")
                )
                project_ids = sorted(
                    {
                        _text(row.get("recognized_project_id"))
                        for row in details
                        if _text(row.get("recognized_project_id"))
                    }
                )
                full_content_hash = _flow_details_content_hash(details)
                payload = {
                    "schema_version": "flow_record.v1",
                    "output_revision": output_revision,
                    "projection_revision": output_revision,
                    "event_sequence": event_sequence,
                    "generated_at": generated_at,
                    "source_key": exact_source_key,
                    "record_key": exact_record_key,
                    "record_id": details[0]["record_id"],
                    "project_ids": project_ids,
                    "source": _source_data_row(
                        source_rows[0],
                        projection_revision=output_revision,
                    ),
                    "details": details,
                    "total_count": len(details),
                    # The source parent is intentionally carried in ``source``
                    # rather than repeated as a presentation row.  Mark the
                    # leaf-only bundle like a bounded FLOW page so the shared
                    # runtime validator accepts those external parent keys.
                    "page_cursor": "exact-record",
                    "next_cursor": "",
                    "has_more": False,
                    "logical_hash": full_content_hash,
                    "base_total_count": len(details),
                    "base_logical_hash": full_content_hash,
                    "full_content_hash": full_content_hash,
                    "result_content_hash": full_content_hash,
                    "source_complete": True,
                    "empty_authority_verified": False,
                }
                payload["canonical_hash"] = _a8_canonical_hash(payload)
                return payload
            unpaged_detail_query = detail_query
            params: tuple[Any, ...]
            org_keyset_page = not complete_scan and not clean_project_ids and flow_query is None
            if org_keyset_page:
                leaf_cursor_sql = ""
                leaf_cursor_params: tuple[Any, ...] = ()
                if cursor_key is not None:
                    leaf_cursor_sql = """
                      and (org_id,record_id,sort_order,row_id,source_key)
                          > (%s,%s,%s,%s,%s)
                    """
                    leaf_cursor_params = cursor_key
                page_leaf_sql = f"""
                from (
                  select * from business_flow_projection_leaf_rows
                  where org_id=%s and is_leaf=true {leaf_cursor_sql}
                  order by org_id,record_id,sort_order,row_id,source_key
                  limit %s
                ) leaf
                """
                page_detail_from_sql = detail_from_sql.replace(
                    "from business_flow_projection_leaf_rows leaf",
                    page_leaf_sql,
                    1,
                )
                detail_query = detail_query.replace(
                    detail_from_sql,
                    page_detail_from_sql,
                    1,
                )
                params = (
                    *detail_params[:-1],
                    self._org_id,
                    *leaf_cursor_params,
                    clean_limit + 1,
                    detail_params[-1],
                )
            elif flow_query is not None:
                query_cells_sql = ",\n                       ".join(
                    _flow_query_cell_sql(
                        key,
                        split_amount_sql=split_amount_sql,
                        recognized_project_name_sql=recognized_project_name_sql,
                    )
                    + f" as _query_{key}"
                    for key in _FLOW_QUERY_COLUMNS
                )
                query_base_sql = detail_query.replace(
                    f"select {recognized_project_sql} as recognized_project_id,",
                    f"select {recognized_project_sql} as recognized_project_id,\n"
                    f"                       {query_cells_sql},",
                    1,
                )
                query_base_sql = query_base_sql.replace(
                    f"{canonical_content_row_sql}\n                          as canonical_content_row",
                    "''::text as canonical_content_row",
                    1,
                )
                where_sql, query_params, order_sql = _flow_query_sql(
                    flow_query,
                    recognized_project_sql="flow.recognized_project_id",
                    materialized_alias="flow",
                )
                detail_query = f"""
                with authoritative_flow as materialized (
                  {query_base_sql}
                )
                select count(*) over() as query_total_count, flow.*
                from authoritative_flow flow
                where true{where_sql}
                """
                params = (*detail_params, *query_params, clean_limit, query_offset)
            elif cursor_key is not None:
                detail_query += f"""
                  and ({cursor_project_sql}, leaf.record_id,
                       leaf.sort_order, leaf.row_id, leaf.source_key) > (%s,%s,%s,%s,%s)
                """
                params = (
                    *detail_params,
                    cursor_key[0],
                    cursor_key[1],
                    cursor_key[2],
                    cursor_key[3],
                    cursor_key[4],
                    clean_limit + 1,
                )
            else:
                params = detail_params if complete_scan else (*detail_params, clean_limit + 1)
            if flow_query is not None:
                detail_query += order_sql + " limit %s offset %s"
            elif org_keyset_page or complete_scan:
                detail_query += f"""
                    order by {cursor_project_sql}, leaf.record_id,
                             leaf.sort_order, leaf.row_id, leaf.source_key
                """
            else:
                detail_query += f"""
                    order by {cursor_project_sql}, leaf.record_id,
                             leaf.sort_order, leaf.row_id, leaf.source_key
                    limit %s
                """
            complete_inventory = None
            if complete_scan:
                # One SQL cursor, consumed completely in this read transaction.
                # Release raw rows as they become final details, retaining neither
                # a full driver buffer nor a second complete Python collection.
                with closing(self._iter_rows(detail_query, params, stream=True)) as raw_rows:
                    fetched, complete_inventory = self._complete_flow_details_from_rows(raw_rows)
            else:
                fetched = fetch(detail_query, params)
            if flow_query is not None:
                total_count = _int(fetched[0].get("query_total_count")) if fetched else 0
                details = [_flow_detail(row) for row in fetched]
                has_more = query_offset + len(details) < total_count
                if has_more:
                    next_cursor = _encode_flow_query_cursor(
                        output_revision=output_revision,
                        scope_hash=scope_hash,
                        query=flow_query,
                        offset=query_offset + len(details),
                    )
            else:
                has_more = not complete_scan and len(fetched) > clean_limit
                details = fetched if complete_scan else [_flow_detail(row) for row in fetched[:clean_limit]]
            if flow_query is None and has_more and details:
                last = details[-1]
                next_cursor = _encode_flow_cursor(
                    output_revision=output_revision,
                    scope_hash=scope_hash,
                    key=(
                        last["_cursor_project_id"],
                        last["record_id"],
                        last["sort_order"],
                        last["row_id"],
                        last["source_key"],
                    ),
                )
            base_cache_key = (output_revision, _flow_scope_hash(clean_project_ids), DISPLAY_DERIVATION_VERSION)
            with self._flow_base_cache_lock:
                cached_base = (
                    self._flow_base_cache_payload
                    if not complete_scan and self._flow_base_cache_key == base_cache_key
                    else None
                )
            if cached_base is not None and _int(cached_base.get("event_sequence")) != int(
                event_sequence
            ):
                cached_base = self._advance_flow_content_cache(
                    cached_base,
                    unpaged_detail_query=unpaged_detail_query,
                    detail_params=detail_params,
                    project_ids=clean_project_ids,
                    event_sequence=int(event_sequence),
                )
                if cached_base is not None:
                    with self._flow_base_cache_lock:
                        self._flow_base_cache_payload = cached_base
            if cached_base is not None:
                rollups = [deepcopy(row) for row in cached_base["rollups"]]
                base_total_count = _int(cached_base.get("total_count"))
                full_content_hash = _text(cached_base.get("full_content_hash"))
                content_inventory = tuple(cached_base.get("content_inventory") or ())
                base_footer_totals = dict(cached_base.get("footer_totals") or {})
            else:
                if clean_project_ids:
                    raw_rollups = fetch(
                        f"""with recursive selected_scope_rows as (
                      select scoped.org_id,scoped.source_key,scoped.record_key,
                             scoped.row_id,scoped.parent_row_id
                      from business_flow_projection_leaf_rows scoped
                      where scoped.org_id=%s
                        and scoped.is_leaf=true
                        {project_scope_sql}
                      union
                      select parent.org_id,parent.source_key,parent.record_key,
                             parent.row_id,parent.parent_row_id
                      from business_flow_projection_leaf_rows parent
                      join selected_scope_rows selected
                        on selected.org_id=parent.org_id
                       and selected.source_key=parent.source_key
                       and selected.record_key=parent.record_key
                       and selected.parent_row_id=parent.row_id
                    ), scoped_records as materialized (
                      select distinct org_id,source_key,record_key,row_id
                      from selected_scope_rows
                    ), exact_count as (
                      select count(*) as row_count
                      from scoped_records scope
                      join business_flow_projection_leaf_rows leaf
                        on leaf.org_id=scope.org_id
                       and leaf.source_key=scope.source_key
                       and leaf.record_key=scope.record_key
                       and leaf.row_id=scope.row_id
                      join source_transactions source
                        on source.source_key=leaf.source_key
                       and source.record_key=leaf.record_key
                       and coalesce(source.is_deleted,0)=0
                      where leaf.org_id=%s and leaf.is_leaf=true
                    )
                    select {project_group_sql("rollup_leaf")} as recognized_project_id, sum(split_amount) as split_amount,
                           count(*) as row_count, max(output_revision) as output_revision,
                           (select row_count from exact_count) as total_count
                    from business_flow_projection_leaf_rows rollup_leaf
                    where org_id=%s
                      and (%s::boolean or {project_group_sql("rollup_leaf")}=any(%s::text[]))
                      and is_leaf=true
                    group by {project_group_sql("rollup_leaf")}
                    order by {project_group_sql("rollup_leaf")}""",
                        (
                            self._org_id,
                            list(clean_project_ids),
                            self._org_id,
                            self._org_id,
                            False,
                            list(clean_project_ids),
                        ),
                    )
                else:
                    raw_rollups = self._flow_rollup_rows(None, fetch=fetch)
                rollups = [_flow_rollup(row) for row in raw_rollups]
                base_total_count = (
                    _int(raw_rollups[0].get("total_count"))
                    if raw_rollups and "total_count" in raw_rollups[0]
                    else sum(_int(row.get("row_count")) for row in rollups)
                )
                (
                    base_total_count,
                    full_content_hash,
                    content_inventory,
                    base_footer_totals,
                    encoded_inventory,
                ) = (
                    complete_inventory
                    if complete_scan else self._flow_content_inventory(
                        unpaged_detail_query, detail_params,
                    )
                )
                if (
                    raw_rollups
                    and "total_count" in raw_rollups[0]
                    and _int(raw_rollups[0].get("total_count")) != base_total_count
                ):
                    raise ReadModelUnavailable(
                        "flow projection full-content hash input count changed during read"
                    )
                with self._flow_base_cache_lock:
                    if not complete_scan:
                        self._flow_base_cache_key = base_cache_key
                        self._flow_base_cache_payload = {
                            "rollups": tuple(deepcopy(row) for row in rollups),
                            "total_count": base_total_count,
                            "full_content_hash": full_content_hash,
                            "event_sequence": int(event_sequence),
                            "content_inventory": content_inventory,
                            "encoded_inventory": encoded_inventory,
                            "footer_totals": dict(base_footer_totals),
                        }
            if flow_query is None:
                total_count = base_total_count
                result_content_hash = full_content_hash
                footer_totals = base_footer_totals
            else:
                (
                    query_inventory_count,
                    inventory_page_row_ids,
                    result_content_hash,
                    footer_totals,
                ) = _flow_query_inventory_result(
                    content_inventory,
                    flow_query,
                    offset=query_offset,
                    page_size=len(details),
                )
                if query_inventory_count != total_count:
                    raise ReadModelUnavailable(
                        "flow query canonical inventory count differs from PostgreSQL"
                    )
                if list(inventory_page_row_ids) != [
                    row.get("row_id") for row in details
                ]:
                    raise ReadModelUnavailable(
                        "flow query canonical inventory order differs from PostgreSQL"
                    )
        from costflow.services.flow_bucket_hash import flow_projection_logical_hash

        base_logical_hash = flow_projection_logical_hash(
            output_revision=output_revision, scope_hash=scope_hash, total_count=base_total_count)
        query_hash = _flow_query_hash(flow_query) if flow_query is not None else ""
        logical_hash = (
            _a8_canonical_hash(
                {
                    "schema_version": "flow_projection.query.logical.v1",
                    "base_logical_hash": base_logical_hash,
                    "query_hash": query_hash,
                    "total_count": total_count,
                }
            )
            if flow_query is not None
            else base_logical_hash
        )
        projection_revision = (
            f"flow:{output_revision}:{int(event_sequence)}"
            if int(event_sequence) > 0
            else output_revision
        )
        footer_identity = {
            "schema_version": "flow_footer.v1",
            "projection_revision": projection_revision,
            "scope_hash": scope_hash,
            "query_hash": query_hash,
            "total_count": total_count,
            "result_content_hash": result_content_hash,
            "values": footer_totals,
        }
        payload = {
            "schema_version": "flow_projection.v1",
            "output_revision": output_revision,
            "projection_revision": projection_revision,
            "generated_at": generated_at,
            "project_ids": list(clean_project_ids),
            "details": details,
            "rollups": rollups,
            "total_count": total_count,
            "logical_hash": logical_hash,
            "base_total_count": base_total_count,
            "base_logical_hash": base_logical_hash,
            "query_hash": query_hash,
            "full_content_hash": full_content_hash,
            "result_content_hash": (
                result_content_hash if flow_query is not None else full_content_hash
            ),
            "authoritative_footer": {
                **footer_identity,
                "content_hash": _a8_canonical_hash(footer_identity),
            },
            "has_more": has_more,
            "next_cursor": next_cursor,
            "source_complete": True,
            "empty_authority_verified": not details and not has_more and not cursor,
        }
        if not complete_scan:
            payload["canonical_hash"] = _flow_canonical_hash(payload)
        return payload

    def project_budget(
        self, *, project_id: str, limit: int = 100, cursor: str = ""
    ) -> dict[str, Any]:
        clean_project_id = _text(project_id)
        clean_limit = max(1, min(int(limit or 100), 250))
        revision_row = self._fetchall(
            """select coalesce(max(revision), 0) as revision,
                      coalesce(max(updated_at::text), '') as generated_at
               from cloud_project_budget_versions
               where org_id=%s and project_id=%s and coalesce(is_deleted, 0)=0""",
            (self._org_id, clean_project_id),
        )[0]
        tab_revision = self._fetchall(
            """select coalesce(max(revision), 0) as revision
               from cloud_project_budget_tabs
               where org_id=%s and project_id=%s and coalesce(is_deleted, 0)=0""",
            (self._org_id, clean_project_id),
        )[0]
        projection_revision = _a8_component_revision(
            "project_budget",
            {
                "versions": _int(revision_row.get("revision")),
                "tabs": _int(tab_revision.get("revision")),
            },
        )
        scope_hash = _a8_scope_hash(f"project_budget:{clean_project_id}")
        after = _decode_a8_cursor(
            cursor, projection_revision=projection_revision, scope_hash=scope_hash
        )
        where = ""
        params: tuple[Any, ...] = (self._org_id, clean_project_id)
        if after:
            where = " and (coalesce(imported_at::text, ''), version_id) < (%s, %s)"
            params += after
        rows = self._fetchall(
            f"""select version_id, imported_at, imported_by, budget_amount, source_file_name,
                       source_sheet_name, header_row_number, summary_row_index,
                       summary_row_manual, original_columns_json, snapshot_json,
                       column_label_map_json, recognized_json, is_current, revision, updated_at
                from cloud_project_budget_versions
                where org_id=%s and project_id=%s and coalesce(is_deleted, 0)=0 {where}
                order by coalesce(imported_at::text, '') desc, version_id desc
                limit %s""",
            params + (clean_limit + 1,),
        )
        page_rows = [_row_dict(row) for row in rows[:clean_limit]]
        has_more = len(rows) > clean_limit
        next_cursor = ""
        if has_more and page_rows:
            last = page_rows[-1]
            next_cursor = _encode_a8_cursor(
                projection_revision=projection_revision,
                scope_hash=scope_hash,
                key=(_text(last.get("imported_at")), _text(last.get("version_id"))),
            )
        tabs = self._fetchall(
            """select tab_alias, tab_order, revision, updated_at
               from cloud_project_budget_tabs
               where org_id=%s and project_id=%s and coalesce(is_deleted, 0)=0
               order by tab_order, tab_alias""",
            (self._org_id, clean_project_id),
        )
        payload = {
            "schema_version": "a8_project_budget.v1",
            "project_id": clean_project_id,
            "versions": page_rows,
            "tabs": [_row_dict(row) for row in tabs],
            "has_more": has_more,
            "next_cursor": next_cursor,
            "source_complete": True,
            "empty_authority_verified": not page_rows and not tabs and not has_more and not cursor,
            "projection_revision": projection_revision,
            "generated_at": _text(revision_row.get("generated_at")),
        }
        payload["widget_payload"] = project_budget_widget_payload(payload)
        payload["canonical_hash"] = _a8_canonical_hash(payload)
        return payload

    def contract_ledger(
        self, *, project_ids: tuple[str, ...], limit: int = 200, cursor: str = ""
    ) -> dict[str, Any]:
        return self._contract_ledger_page(project_ids=project_ids, limit=limit, cursor=cursor, max_limit=250)

    def contract_candidate_page(self, *, project_ids, cursor):
        # Complete FLOW needs every candidate. Reuse the scoped line/override reader
        # in larger bounded pages, without changing pagination for UI callers.
        return self._contract_ledger_page(project_ids=project_ids, limit=2048, cursor=cursor, max_limit=2048)

    def _contract_ledger_page(self, *, project_ids, limit, cursor, max_limit):
        project_scope = tuple(sorted({_text(value) for value in project_ids if _text(value)}))
        header_scope_sql = (
            """ and (
                  cloud_contract_ledger.project_id=any(%s)
                  or exists (
                    select 1 from cloud_contract_ledger_lines scoped_line
                    where scoped_line.org_id=cloud_contract_ledger.org_id
                      and scoped_line.contract_id=cloud_contract_ledger.id
                      and scoped_line.project_id=any(%s)
                      and coalesce(scoped_line.is_deleted,0)=0
                  )
                )"""
            if project_scope
            else ""
        )
        header_scope_values: tuple[Any, ...] = (
            (list(project_scope), list(project_scope)) if project_scope else ()
        )
        line_scope_sql = (
            """ and exists (
                  select 1 from cloud_contract_ledger scoped_contract
                  where scoped_contract.org_id=cloud_contract_ledger_lines.org_id
                    and scoped_contract.id=cloud_contract_ledger_lines.contract_id
                    and coalesce(scoped_contract.is_deleted,0)=0
                    and coalesce(
                      nullif(btrim(cloud_contract_ledger_lines.project_id),''),
                      scoped_contract.project_id
                    )=any(%s)
                )"""
            if project_scope
            else ""
        )
        line_scope_values: tuple[Any, ...] = (list(project_scope),) if project_scope else ()
        line_revision = self._fetchall(
            f"""select coalesce(max(revision), 0) as revision
               from cloud_contract_ledger_lines
               where org_id=%s{line_scope_sql} and coalesce(is_deleted, 0)=0""",
            (self._org_id, *line_scope_values),
        )[0]
        header_revision = self._fetchall(
            f"""select coalesce(max(revision), 0) as revision
               from cloud_contract_ledger
               where org_id=%s{header_scope_sql} and coalesce(is_deleted, 0)=0""",
            (self._org_id, *header_scope_values),
        )[0]
        vendor_override_revision = self._fetchall(
            """select coalesce(max(revision), 0) as revision
               from cloud_custom_cell_values
               where org_id=%s and view_key='contract_ledger'
                 and column_key='recognized_vendor_id'
                 and coalesce(is_deleted,0)=0""",
            (self._org_id,),
        )[0]
        payload = self._project_scoped_page(
            read_model="contract_ledger",
            project_ids=project_ids,
            max_limit=max_limit,
            limit=limit,
            cursor=cursor,
            table="cloud_contract_ledger",
            select="""id as row_key, id, project_id, contract_no, contract_name, vendor_id, vendor_name,
                      contract_amount, payment_terms, signed_date, remark,
                      contract_plan_no, contract_plan_name, contract_type, contract_status,
                      contract_kind, contracting_method, award_status, raw_json as award_evidence,
                      attachment_url, preview_url, download_url,
                      coalesce((select business.revision from business_revisions business
                        where business.entity_key='contract_ledger:' || cloud_contract_ledger.id),
                        revision) as revision, updated_at""",
            cursor_columns=("project_id", "id"),
            rows_key="contracts",
            projection_revision=_a8_component_revision(
                "contract_ledger",
                {
                    "headers": _int(header_revision.get("revision")),
                    "lines": _int(line_revision.get("revision")),
                    "vendor_overrides": _int(vendor_override_revision.get("revision")),
                },
            ),
            scope_clause=header_scope_sql,
            scope_values=header_scope_values,
        )
        from costflow.services.contract_award_status import ledger_award_category
        from costflow.services.contract_matching import ordinary_vendor_ambiguity

        ambiguous_imports = set()
        source_owned = set()
        for contract in payload["contracts"]:
            evidence = contract.pop("award_evidence", None)
            contract["effective_award_status"] = ledger_award_category(
                contract.get("award_status"), evidence,
            )
            decoded_evidence = _json_dict(evidence)
            if "_source_contract" in decoded_evidence:
                source_owned.add(contract["id"])
            if pending := decoded_evidence.get("_contract_file_details_pending"):
                contract["file_details_pending"] = pending
            review = decoded_evidence.get("_source_contract_upsert_review")
            if isinstance(review, dict):
                contract["source_sync_review"] = {"reasons": review.get("reasons", [])}
            if ordinary_vendor_ambiguity(evidence):
                ambiguous_imports.add(contract["id"])
        contract_ids = [
            _text(row.get("id")) for row in payload["contracts"] if _text(row.get("id"))
        ]
        if contract_ids:
            # Read the page against each directory once. Unbound ordinary
            # contracts use the shared supplier matcher for legacy display.
            # Pin the header inputs so a concurrent edit cannot mix raw and recognized values.
            directory_rows = self._fetchall(
                """/* contract_page_directories */
                with page as materialized (
                  select %s::text as org_id,input.* from jsonb_to_recordset(%s::jsonb)
                    as input(id text,project_id text,vendor_id text,vendor_name text,ambiguous_import boolean)
                ), vendors as materialized (
                  select vendor_id,vendor_name,vendor_number,is_supplemental,recognition_aliases
                  from cloud_vendor_master where org_id=%s and coalesce(is_deleted,0)=0
                ), ambiguous_names as (
                  select lower(btrim(vendor_name)) as match_key
                  from vendors group by 1 having count(*)>1
                ), page_lines as materialized (
                  select contract_id,project_id from cloud_contract_ledger_lines
                  where org_id=%s and contract_id=any(%s) and coalesce(is_deleted,0)=0
                ), members as materialized (
                  select id as contract_id,project_id from page
                  union
                  select contract_id,project_id from page_lines
                ), project_labels as (
                  select members.contract_id,members.project_id,
                    coalesce(nullif(project.project_name,''),
                      case when left(members.project_id,4)='raw:'
                        then substring(members.project_id from 5) end) as project_name
                  from members left join cloud_project_master project
                    on project.org_id=%s and project.project_id=members.project_id
                   and coalesce(project.is_deleted,0)=0
                ), projects as (
                  select contract_id,
                    array_agg(project_id order by project_id)
                      filter (where nullif(btrim(project_id),'') is not null) as project_ids,
                    string_agg(distinct project_name,' | ' order by project_name)
                      filter (where nullif(btrim(project_name),'') is not null) as project_name
                  from project_labels group by contract_id
                )
                select page.id,coalesce(projects.project_name,'') as project_name,
                  coalesce(projects.project_ids,'{}'::text[]) as project_ids,
                  coalesce(manual.vendor_id,direct.vendor_id,'') as recognized_vendor_id,
                  coalesce(manual.vendor_name,direct.vendor_name,page.vendor_name,'') as recognized_vendor_name,
                  case when manual.vendor_id is not null then 'user'
                       when direct.vendor_id is not null then 'confirmed'
                       when page.ambiguous_import or ambiguous_names.match_key is not null then 'ambiguous'
                       when nullif(btrim(page.vendor_name),'') is null then 'empty'
                       else 'unmatched' end as recognized_vendor_state,
                  coalesce(override.revision,0) as contract_vendor_override_revision,
                  case when page.id=(select min(id) from page) then
                    (select jsonb_agg(to_jsonb(vendors) order by vendor_id) from vendors)
                  end as supplier_directory_rows
                from page
                left join cloud_custom_cell_values override on override.org_id=page.org_id
                  and override.view_key='contract_ledger' and override.row_key=page.id
                  and override.column_key='recognized_vendor_id' and coalesce(override.is_deleted,0)=0
                left join vendors manual on manual.vendor_id=override.value
                left join vendors direct on direct.vendor_id=page.vendor_id
                left join ambiguous_names on ambiguous_names.match_key=lower(btrim(page.vendor_name))
                left join projects on projects.contract_id=page.id""",
                (self._org_id, json.dumps([
                    {**{key: row.get(key) for key in ("id", "project_id", "vendor_id", "vendor_name")},
                     "ambiguous_import": row["id"] in ambiguous_imports}
                    for row in payload["contracts"]
                ], ensure_ascii=False), self._org_id, self._org_id, contract_ids, self._org_id),
            )
            catalog = []
            by_contract = {}
            for directory_row in directory_rows:
                row = dict(directory_row)
                catalog = row.pop("supplier_directory_rows", None) or catalog
                by_contract[_text(row.get("id"))] = row
            if set(by_contract) != set(contract_ids):
                raise ReadModelUnavailable("contract ledger changed during directory read")
            resolver = None
            for contract in payload["contracts"]:
                contract.update(by_contract[_text(contract.get("id"))])
                if (not catalog or contract["id"] in source_owned
                        or contract.get("recognized_vendor_state") != "unmatched"):
                    continue
                from costflow.services.supplier_directory import resolve_ordinary_contract_supplier
                from costflow.services.supplier_identity import supplier_resolver

                if resolver is None:
                    resolver = supplier_resolver(catalog, prefer_standard=True)
                caption, identity, state = resolve_ordinary_contract_supplier(contract.get("vendor_name"), resolver)
                contract.update(recognized_vendor_name=caption, recognized_vendor_id=identity,
                                recognized_vendor_state=state)
        contract_lines = (
            [
                _row_dict(row)
                for row in self._fetchall(
                    """select id, contract_id, project_id,
                              coalesce((select project.project_name
                                from cloud_project_master project
                                where project.org_id=cloud_contract_ledger_lines.org_id
                                  and project.project_id=cloud_contract_ledger_lines.project_id
                                  and coalesce(project.is_deleted,0)=0
                                  and nullif(btrim(project.project_name),'') is not null
                                limit 1), case when left(cloud_contract_ledger_lines.project_id,4)='raw:'
                                  then substring(cloud_contract_ledger_lines.project_id from 5) end, '') as project_name,
                              scope_cost_code,
                              coalesce((
                                select nullif(btrim(scope_dictionary.description),'')
                                from cloud_cost_code_dict scope_dictionary
                                where scope_dictionary.org_id=cloud_contract_ledger_lines.org_id
                                  and scope_dictionary.code=
                                      cloud_contract_ledger_lines.scope_cost_code
                                  and coalesce(scope_dictionary.is_deleted,0)=0
                                limit 1
                              ), '') as scope_cost_code_description,
                              split_amount, raw_json as line_raw_json, revision as allocation_revision,
                              coalesce((select business.revision from business_revisions business
                                where business.entity_key='contract_ledger_line:' || cloud_contract_ledger_lines.id),
                                revision) as revision, updated_at
                       from cloud_contract_ledger_lines
                       where org_id=%s and contract_id=any(%s)
                         and coalesce(is_deleted, 0)=0
                       order by contract_id, project_id, id""",
                    (self._org_id, contract_ids),
                )
            ]
            if contract_ids
            else []
        )
        if contract_lines:
            from costflow.services.contract_ledger_split import (
                reconcile_effective_contract_line_amounts,
            )

            contract_amounts = {
                _text(contract.get("id")): contract.get("contract_amount")
                for contract in payload["contracts"]
                if _text(contract.get("id"))
            }
            enriched_lines = [
                {
                    **line,
                    "line_id": line.get("id"),
                    "contract_amount": contract_amounts.get(_text(line.get("contract_id"))),
                }
                for line in contract_lines
            ]
            reconciled_lines = reconcile_effective_contract_line_amounts(enriched_lines)
            for line in reconciled_lines:
                evidence = _json_dict(line.get("line_raw_json"))
                source = evidence.get("_contract_file_line")
                if isinstance(source, dict) and not line.get("scope_cost_code"):
                    line["file_cost_code_pending"] = {
                        "raw": _text(source.get("cost_code")),
                        "suggested": _text(evidence.get("suggested_cost_code")),
                    }
            # Bind the full allocation amount before hiding foreign project
            # lines. The difference is for the contract, not this scoped slice.
            allocated_by_contract = {}
            for line in reconciled_lines:
                cid = _text(line.get("contract_id"))
                allocated_by_contract[cid] = allocated_by_contract.get(cid, Decimal(0)) + Decimal(
                    str(line.get("split_amount") or 0))
            for contract in payload["contracts"]:
                allocated = allocated_by_contract.get(_text(contract.get("id")), Decimal(0))
                contract["allocation_total"] = str(allocated)
                contract["allocation_difference"] = str(Decimal(str(contract.get("contract_amount") or 0)) - allocated)
            if project_scope:
                contract_projects = {
                    _text(contract.get("id")): _text(contract.get("project_id"))
                    for contract in payload["contracts"]
                    if _text(contract.get("id"))
                }
                project_scope_set = set(project_scope)
                reconciled_lines = [
                    line
                    for line in reconciled_lines
                    if (
                        _text(line.get("project_id"))
                        or contract_projects.get(_text(line.get("contract_id")), "")
                    )
                    in project_scope_set
                ]
                names_by_contract: dict[str, set[str]] = {}
                for line in reconciled_lines:
                    project_name = _text(line.get("project_name"))
                    if project_name:
                        names_by_contract.setdefault(_text(line.get("contract_id")), set()).add(
                            project_name
                        )
                for contract in payload["contracts"]:
                    scoped_names = names_by_contract.get(_text(contract.get("id")), set())
                    if scoped_names:
                        contract["project_name"] = " | ".join(sorted(scoped_names))
            payload["lines"] = reconciled_lines
        else:
            payload["lines"] = []
        payload["canonical_hash"] = _a8_canonical_hash(
            {key: value for key, value in payload.items() if key != "canonical_hash"}
        )
        return payload

    def cost_report(
        self, *, project_ids: tuple[str, ...], limit: int = 100, cursor: str = ""
    ) -> dict[str, Any]:
        payload = self._project_scoped_page(
            read_model="cost_report",
            project_ids=project_ids,
            limit=limit,
            cursor=cursor,
            table="cloud_cost_snapshots",
            select="""id as row_key, id, project_id, label, snapshot_json, budget_version_id,
                      author, total_budget, total_dynamic, created_at, updated_at, revision,
                      coalesce((select project_name from cloud_project_master project
                        where project.org_id=cloud_cost_snapshots.org_id
                          and project.project_id=cloud_cost_snapshots.project_id
                          and coalesce(project.is_deleted,0)=0 limit 1),'') as project_name""",
            cursor_columns=("project_id", "id"),
            rows_key="snapshots",
        )
        payload["widget_payload"] = cost_report_widget_payload(payload)
        payload["canonical_hash"] = _a8_canonical_hash(
            {key: value for key, value in payload.items() if key != "canonical_hash"}
        )
        return payload

    def _project_scoped_page(
        self,
        *,
        read_model: str,
        project_ids: tuple[str, ...],
        limit: int,
        cursor: str,
        table: str,
        select: str,
        cursor_columns: tuple[str, str],
        rows_key: str,
        projection_revision: str = "",
        scope_clause: str = "",
        scope_values: tuple[Any, ...] = (),
        max_limit: int = 250,
    ) -> dict[str, Any]:
        project_scope = tuple(sorted({_text(value) for value in project_ids if _text(value)}))
        clean_limit = max(1, min(int(limit or 200), max_limit))
        scope_sql = scope_clause or (" and project_id=any(%s)" if project_scope else "")
        effective_scope_values = (
            scope_values if scope_clause else ((list(project_scope),) if project_scope else ())
        )
        scope_params: tuple[Any, ...] = (self._org_id, *effective_scope_values)
        revision_row = self._fetchall(
            f"""select coalesce(max(revision), 0) as revision,
                       coalesce(max(updated_at::text), '') as generated_at
                from {table}
                where org_id=%s{scope_sql} and coalesce(is_deleted, 0)=0""",
            scope_params,
        )[0]
        projection_revision = projection_revision or str(_int(revision_row.get("revision")))
        contract_ledger = read_model == "contract_ledger"
        cursor_scope = f"{read_model}:{','.join(project_scope)}"
        if contract_ledger:
            # Cursors issued with the old NULL ordering must start a new scan.
            cursor_scope += ":null_project_id_as_empty"
        scope_hash = _a8_scope_hash(cursor_scope)
        after = _decode_a8_cursor(
            cursor, projection_revision=projection_revision, scope_hash=scope_hash,
            contract_ledger=contract_ledger,
        )
        first_column, second_column = cursor_columns
        # Contract headers without a project share one sort key, including SQL NULL.
        first_sort_key = f"coalesce({first_column}, '')" if contract_ledger else first_column
        where = ""
        params = scope_params
        if after:
            where = f" and ({first_sort_key}, {second_column}) > (%s, %s)"
            params += after
        rows = self._fetchall(
            f"""select {select}
                from {table}
                where org_id=%s{scope_sql} and coalesce(is_deleted, 0)=0 {where}
                order by {first_sort_key} asc, {second_column} asc
                limit %s""",
            params + (clean_limit + 1,),
        )
        page_rows = [_row_dict(row) for row in rows[:clean_limit]]
        has_more = len(rows) > clean_limit
        next_cursor = ""
        if has_more and page_rows:
            last = page_rows[-1]
            key = (
                (last[first_column] or "", last[second_column])
                if contract_ledger else (_text(last.get(first_column)), _text(last.get(second_column)))
            )
            next_cursor = _encode_a8_cursor(
                projection_revision=projection_revision,
                scope_hash=scope_hash,
                key=key,
            )
        payload = {
            "schema_version": f"a8_{read_model}.v1",
            "project_ids": list(project_scope),
            rows_key: page_rows,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "source_complete": True,
            "empty_authority_verified": not page_rows and not has_more and not cursor,
            "projection_revision": projection_revision,
            "generated_at": _text(revision_row.get("generated_at")),
        }
        payload["canonical_hash"] = _a8_canonical_hash(payload)
        return payload

    def analysis_projection(
        self, *, view_key: str, project_ids: tuple[str, ...], limit: int = 100,
        cursor: str = "", granularity: str = "month", record_keys: tuple[str, ...] = (),
        max_limit: int = 250, _include_payment_widget: bool = True,
    ) -> dict[str, Any]:
        from .deferred_project_publication import deferred_publication_enabled

        clean_projects = tuple(sorted({_text(item) for item in project_ids if _text(item)}))
        if view_key == "cost_summary_detail" and len(clean_projects) != 1:
            raise ReadModelUnavailable("cost summary detail requires one project")
        if len(clean_projects) == 1 and view_key in PROJECT_ANALYSIS_VIEWS and (view_key != "payment" or not record_keys):
            input_target = None
            if deferred_publication_enabled():
                from .deferred_project_publication import (
                    read_project_input_status,
                    target_for_status,
                )

                # Admission commits independently before the read transaction.
                # Recheck inside that transaction so an intervening financial
                # publication cannot make this legacy page certify old facts.
                if self._needs_read_snapshot():
                    self.project_runtime_snapshot(project_id=clean_projects[0], view_key="project_facts")
                    return self._read_consistently(lambda: self.analysis_projection(
                        view_key=view_key, project_ids=clean_projects, limit=limit, cursor=cursor,
                        granularity=granularity, record_keys=record_keys, max_limit=max_limit,
                        _include_payment_widget=_include_payment_widget))
                self.project_runtime_snapshot(project_id=clean_projects[0], view_key="project_facts")
                status = read_project_input_status(self._fetchall, org_id=self._org_id, project_id=clean_projects[0])
                input_target = target_for_status(org_id=self._org_id, project_id=clean_projects[0], status=status)
            try:
                return read_project_analysis_page(
                    self._fetchall, org_id=self._org_id, project_id=clean_projects[0], view_key=view_key,
                    limit=max(1, min(int(limit or 100), int(max_limit))), cursor=cursor,
                    granularity=granularity, include_payment_widget=_include_payment_widget, input_target=input_target,
                )
            except Exception as exc:
                if _is_projection_schema_unavailable(exc):
                    raise ReadModelUnavailable("project analysis migration 048 is unavailable") from exc
                raise
        return self._scoped_analysis_projection(
            view_key=view_key, project_ids=project_ids, limit=limit, cursor=cursor,
            granularity=granularity, record_keys=record_keys, max_limit=max_limit,
            _include_payment_widget=_include_payment_widget,
        )

    def active_project_ids(self):
        """Scope validation reads identities only, without decoding project data."""
        return tuple(str(row["project_id"]) for row in self._fetchall(
            f"select project_id from {project_directory_sql()} project where org_id=%s and coalesce(is_deleted,0)=0 order by project_id",
            (self._org_id,)))

    def require_runtime_project_inputs(self, query):
        """Reuse publication-head and terminal-job guards before certifying a view."""
        from .deferred_project_publication import (
            deferred_publication_enabled,
            financial_generation_snapshot,
            read_project_input_statuses,
            require_ready_project_inputs,
        )
        from .project_runtime_outputs import read_project_generations

        def selected_projects():
            selected = tuple(query["project_ids"]) or ((query["scope_key"],)
                if query["scope_key"] != "__org__" else self.active_project_ids())
            if (query.get("view_key") == "cost_summary" and query["scope_key"] == "__org__"
                    and not query["project_ids"]):
                from .legacy_project_owners import read_source_owners

                owners = read_source_owners(self._fetchall, org_id=self._org_id)
                if owners:
                    published = {row["project_id"] for row in self._project_rollup_snapshot()["rows"]}
                    # Reviewed aliases are retained in the directory, but their
                    # financial publication belongs to the canonical project.
                    # Never hide an unbound/missing project or an absent owner.
                    selected = tuple(project for project in selected
                                     if project not in owners or owners[project] not in published
                                     or owners[project] not in selected)
            view = query.get("view_key")
            if view in {"flow", "cost_summary", "project_info"} or (
                len(selected) > 1 and view in {"cost_code", "fee_category"}
            ):
                hidden = self.hidden_financial_projects(selected)
                selected = tuple(p for p in selected if p not in hidden)
            return selected

        if deferred_publication_enabled():
            def read():
                selected = selected_projects()
                memo, snapshot = (financial_generation_snapshot(self._fetchall)
                                  if self._query_runner is None else (None, None))
                if memo is not None:
                    key = (self, self._org_id, tuple(sorted(set(selected))), snapshot)
                    cached = memo.get(key)
                    if cached is not None:
                        return cached
                conn = getattr(self._read_context, "connection", None)
                if conn is not None and self._query_runner is None:
                    # The interactive financial guard runs once per read snapshot.
                    # Compiling its coverage query costs more than executing it.
                    conn.execute("set local jit=off")
                statuses = read_project_input_statuses(self._fetchall, org_id=self._org_id,
                    project_ids=selected, include_financial_values=False)
                require_ready_project_inputs(statuses)
                # The batch output revision advances when any project publishes.
                # Bind runtime generations to each validated project's own
                # financial identity, as project-fact targets already do.
                generation = tuple(
                    (project, status["input_hash"], str(int(status["financial_values"]["financial_output_revision"])))
                    for project, status in sorted(statuses.items())
                )
                if memo is not None:
                    memo.clear()
                    memo[key] = generation
                return generation

            return self._read_consistently(read)
        return self._read_consistently(lambda: read_project_generations(
            self._fetchall, org_id=self._org_id, project_ids=selected_projects()))

    def runtime_query_snapshot(self, *, query_key, query, encoded=False, expected_hash=""):
        from .runtime_query_transfers import (
            RuntimeTransferPending,
            queue_runtime_query,
            read_runtime_query,
        )

        if query["view_key"] == "flow" and query["cursor"]:
            outputs = self._fetchall(
                "select output_revision from business_flow_projection_outputs order by output_revision desc limit 1", ())
            if not outputs:
                raise ReadModelUnavailable("flow projection output is unavailable")
            projects = tuple(query["project_ids"]) or ((query["scope_key"],) if query["scope_key"] != "__org__" else ())
            generation, _ = self._flow_scope_generation(projects, _int(outputs[0]["output_revision"]), "")
            identity = dict(output_revision=generation, scope_hash=_flow_scope_hash(projects))
            flow_query, _offset = _decode_flow_query_cursor(query["cursor"], **identity)
            if flow_query is None:
                _decode_flow_cursor(query["cursor"], **identity)
        self.require_runtime_project_inputs(query)
        snapshot, _generation = read_runtime_query(self._fetchall, query_key=query_key, query=query,
                                                    encoded=encoded, expected_hash=expected_hash)
        if snapshot is not None:
            return snapshot
        with self._connection_pool().connection(timeout=self._pool_timeout_seconds) as conn:
            state = queue_runtime_query(conn, query_key=query_key, query=query)
        if state == "ready":
            snapshot, _generation = read_runtime_query(self._fetchall, query_key=query_key, query=query,
                                                        encoded=encoded, expected_hash=expected_hash)
            if snapshot is not None:
                return snapshot
        raise RuntimeTransferPending("desktop transfer publication " + state + "; retry after preparation")

    def project_runtime_snapshot(self, *, project_id, view_key, metadata_only=True, expected_hash="", encoded=False):
        from .deferred_project_publication import (
            deferred_publication_enabled,
            queue_project_facts,
            read_project_input_status,
            target_for_status,
        )
        from .project_runtime_outputs import read_project_runtime

        if deferred_publication_enabled():
            from .project_analysis_outputs import _validated_manifest
            from .runtime_query_transfers import RuntimeTransferPending

            def read():
                status = read_project_input_status(self._fetchall, org_id=self._org_id, project_id=project_id)
                target = target_for_status(org_id=self._org_id, project_id=project_id, status=status)
                rows = self._fetchall("select manifest from business_project_analysis_heads "
                                     "where org_id=%s and project_id=%s", (self._org_id, project_id))
                if not rows:
                    return None
                manifest = _validated_manifest(rows[0]["manifest"])
                if manifest.get("target_key") != target:
                    return None
                if manifest.get("input_hash") != status["input_hash"]:
                    raise ReadModelUnavailable("project fact target disagrees with its financial input seal")
                return read_project_runtime(self._fetchall, org_id=self._org_id, project_id=project_id,
                    view_key=view_key, metadata_only=metadata_only, expected_hash=expected_hash, encoded=encoded,
                    input_target=target)

            result = self._read_consistently(read)
            if result is not None:
                return result
            if self._query_runner is not None or not self._needs_read_snapshot():
                raise ReadModelUnavailable("project fact materialization requires a durable admission connection")
            with self._connection_pool().connection(timeout=self._pool_timeout_seconds) as conn:
                state = queue_project_facts(conn, org_id=self._org_id, project_id=project_id)
            if state == "ready":
                result = self._read_consistently(read)
                if result is not None:
                    return result
                raise ReadModelUnavailable("project fact target changed during admission; retry")
            raise RuntimeTransferPending("project facts are being prepared; retry after publication")
        return read_project_runtime(self._fetchall, org_id=self._org_id, project_id=project_id,
                                    view_key=view_key, metadata_only=metadata_only, expected_hash=expected_hash, encoded=encoded)

    def _scoped_analysis_projection(
        self,
        *,
        view_key: str,
        project_ids: tuple[str, ...],
        limit: int = 100,
        cursor: str = "",
        granularity: str = "month",
        record_keys: tuple[str, ...] = (),
        max_limit: int = 250,
        _include_payment_widget: bool = True,
    ) -> dict[str, Any]:
        from .deferred_project_publication import deferred_publication_enabled

        if deferred_publication_enabled() and self._needs_read_snapshot():
            return self._read_consistently(lambda: self._scoped_analysis_projection(
                view_key=view_key, project_ids=project_ids, limit=limit, cursor=cursor, granularity=granularity,
                record_keys=record_keys, max_limit=max_limit, _include_payment_widget=_include_payment_widget))
        financial_projects = project_ids
        if len(project_ids) > 1 and view_key in {"cost_code", "fee_category"}:
            # This is still a multi-project aggregate even if just one member
            # participates. Keep the single-project facts publication independent.
            hidden = self.hidden_financial_projects(project_ids)
            financial_projects = tuple(project for project in project_ids if project not in hidden)
            if not financial_projects:
                raise ReadModelUnavailable("financial calculation is disabled for this selection")
        if deferred_publication_enabled() and self._query_runner is None:
            self.require_runtime_project_inputs({"scope_key": "__org__", "project_ids": financial_projects})
        try:
            payload = read_analysis_projection(
                self._fetchall,
                org_id=self._org_id,
                view_key=view_key,
                project_ids=project_ids,
                financial_project_ids=financial_projects,
                limit=limit,
                cursor=cursor,
                granularity=granularity,
                record_keys=record_keys,
                derived_rows_cache=(
                    None
                    if view_key == "payment" and len(project_ids) > 1
                    else self._analysis_rows_cache
                ),
                max_limit=max_limit,
            )
            if view_key == "cost_code":
                contract_links = self._contract_links(project_ids=financial_projects)
                base_revision = _text(payload.get("projection_revision"))
                projection_revision = _a8_canonical_hash(
                    {
                        "base_projection_revision": base_revision,
                        "contract_links_revision": contract_links["revision"],
                    }
                )[:24]
                contract_links["projection_revision"] = projection_revision
                payload["base_projection_revision"] = base_revision
                payload["projection_revision"] = projection_revision
                payload["contract_links"] = contract_links
            elif view_key == "payment" and _include_payment_widget:
                payload["widget_payload"] = self._revision_bound_payment_widget(
                    project_ids=project_ids,
                    projection_revision=_text(payload.get("projection_revision")),
                )
            elif view_key == "metrics":
                widget_fetchall = self._fetchall
                project_info: Mapping[str, Any] = self.project_info()
                if not project_ids:

                    def widget_fetchall(
                        _query: str,
                        _params: tuple[Any, ...],
                    ) -> list[dict[str, Any]]:
                        return []

                    project_info = {"rows": []}
                payment = payment_widget_payload(
                    widget_fetchall,
                    org_id=self._org_id,
                    project_ids=project_ids,
                )
                payload["widget_payload"] = exact_metrics_widget_payload(
                    widget_fetchall,
                    org_id=self._org_id,
                    project_ids=project_ids,
                    project_info=project_info,
                    payment=payment,
                )
            if "widget_payload" in payload or "contract_links" in payload:
                payload["canonical_hash"] = _a8_canonical_hash(
                    {key: value for key, value in payload.items() if key != "canonical_hash"}
                )
            return payload
        except (InvalidReadModelCursor, ReadModelUnavailable):
            raise
        except Exception as exc:
            if _is_projection_schema_unavailable(exc):
                raise ReadModelUnavailable(
                    "analysis projection migrations 019, 026, and 028 are unavailable"
                ) from exc
            raise

    def complete_analysis_projection(
        self,
        *,
        view_key: str,
        project_ids: tuple[str, ...],
        limit: int = 1_000,
        cursor: str = "",
    ) -> dict[str, Any]:
        """Read one larger internal page for a complete runtime snapshot."""

        return self.analysis_projection(
            view_key=view_key,
            project_ids=project_ids,
            limit=limit,
            cursor=cursor,
            max_limit=1_000,
            _include_payment_widget=not bool(str(cursor or "").strip()),
        )

    def _revision_bound_payment_widget(
        self,
        *,
        project_ids: tuple[str, ...],
        projection_revision: str,
    ) -> dict[str, Any]:
        clean_projects = tuple(
            sorted({_text(project_id) for project_id in project_ids if _text(project_id)})
        )
        key = (self._org_id, clean_projects, projection_revision)
        with self._payment_widget_cache_lock:
            if (
                self._payment_widget_cache_key == key
                and self._payment_widget_cache_payload is not None
            ):
                return dict(self._payment_widget_cache_payload)
            payload = payment_widget_payload(
                self._fetchall,
                org_id=self._org_id,
                project_ids=clean_projects,
            )
            self._payment_widget_cache_key = key
            self._payment_widget_cache_payload = deepcopy(payload)
            return dict(self._payment_widget_cache_payload)

    def _contract_links(self, *, project_ids: tuple[str, ...]) -> dict[str, Any]:
        return read_contract_links(self._fetchall, org_id=self._org_id, project_ids=project_ids)

    def _project_rows(
        self,
        *,
        include_sub_rows: bool,
        project_ids: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        project_scope = tuple(
            sorted({_text(project_id) for project_id in project_ids if _text(project_id)})
        )
        project_filter = " and p.project_id = any(%s)" if project_scope else ""
        params: tuple[Any, ...] = (
            (self._org_id, list(project_scope)) if project_scope else (self._org_id,)
        )
        rows = self._fetchall(
            f"""
            select
                p.project_id,
                coalesce(p.project_number, '') as project_number,
                p.project_name,
                p.raw_json as project_raw_json,
                coalesce(pm_rev.revision, p.revision, 0) as project_revision,
                pp.project_type,
                pp.cost_owner,
                pp.latest_progress,
                pp.area_type,
                pp.house_type,
                pp.floor_count,
                pp.construction_type,
                pp.zone,
                pp.occupancy_group,
                pp.plot_area,
                pp.main_living_area,
                pp.main_floor_1_area,
                pp.main_floor_2_area,
                pp.main_floor_3_area,
                pp.main_garage_area,
                pp.main_porch_area,
                pp.main_balcony_deck_area,
                pp.main_exterior_wall_area,
                pp.main_roof_area,
                pp.adu_living_area,
                pp.adu_garage_area,
                pp.adu_porch_area,
                pp.adu_balcony_deck_area,
                pp.adu_exterior_wall_area,
                pp.adu_roof_area,
                pp.show_in_cost_summary,
                coalesce(profile_rev.revision, pp.revision, 0) as profile_revision,
                coalesce(pending_rev.revision, 0) as override_pending_cost_revision,
                coalesce(pending_note_rev.revision, 0) as override_pending_cost_note_revision
            from {project_directory_sql()} p
            left join cloud_project_profile pp
              on pp.org_id = p.org_id
             and pp.project_id = p.project_id
             and coalesce(pp.is_deleted, 0) = 0
            left join business_revisions pm_rev
              on pm_rev.entity_key = 'project_master:' || p.project_id
            left join business_revisions profile_rev
              on profile_rev.entity_key = 'project_profile:' || p.project_id
            left join business_revisions pending_rev
              on pending_rev.entity_key = 'project_cost_override:' || p.project_id || ':override_pending_cost'
            left join business_revisions pending_note_rev
              on pending_note_rev.entity_key = 'project_cost_override:' || p.project_id || ':override_pending_cost_note'
            where p.org_id = %s and coalesce(p.is_deleted, 0) = 0{project_filter}
            order by coalesce(nullif(p.project_number, ''), p.project_id), p.project_name
            """,
            params,
        )
        normalized = [_row_dict(row) for row in rows]
        if include_sub_rows:
            return normalized
        return [row for row in normalized if not _project_is_sub_row(row)]

    def _custom_columns(
        self, view_key: str, *, include_deleted: bool = False
    ) -> list[dict[str, Any]]:
        deleted_filter = "" if include_deleted else "and coalesce(is_deleted, 0) = 0"
        return [
            _row_dict(row)
            for row in self._fetchall_optional(
                f"""
                select *
                from cloud_custom_columns
                where org_id = %s and view_key = %s {deleted_filter}
                order by order_index asc, column_key asc
                """,
                (self._org_id, _text(view_key)),
            )
        ]

    def _custom_cell_values(
        self,
        view_key: str,
        *,
        row_keys: tuple[str, ...],
        column_keys: tuple[str, ...],
    ) -> dict[tuple[str, str], str]:
        clean_rows = tuple(dict.fromkeys(_text(value) for value in row_keys if _text(value)))
        clean_columns = tuple(dict.fromkeys(_text(value) for value in column_keys if _text(value)))
        if not clean_rows or not clean_columns:
            return {}
        rows = self._fetchall_optional(
            """
            select row_key, column_key, value
            from cloud_custom_cell_values
            where org_id=%s
              and view_key=%s
              and row_key=any(%s)
              and column_key=any(%s)
              and coalesce(is_deleted,0)=0
            """,
            (self._org_id, _text(view_key), list(clean_rows), list(clean_columns)),
        )
        return {
            (_text(row.get("row_key")), _text(row.get("column_key"))): _text(row.get("value"))
            for row in rows
            if _text(row.get("row_key")) and _text(row.get("column_key"))
        }

    def _hidden_columns(self, user_id: str, view_key: str) -> list[str]:
        rows = self._fetchall_optional(
            """
            select preferences_json
            from cloud_user_column_preferences
            where org_id = %s and user_id = %s and view_key = %s
              and coalesce(is_deleted, 0) = 0
            order by updated_at desc
            limit 1
            """,
            (self._org_id, _text(user_id) or "local", _text(view_key)),
        )
        if not rows:
            return []
        payload = _json_dict(rows[0].get("preferences_json"))
        return [_text(item) for item in payload.get("hidden_columns") or () if _text(item)]

    def _paid_amounts_by_project(
        self,
        *,
        project_ids: tuple[str, ...] = (),
    ) -> dict[str, float]:
        project_scope = tuple(
            sorted({_text(project_id) for project_id in project_ids if _text(project_id)})
        )
        project_filter = " and recognized_project_id = any(%s)" if project_scope else ""
        params: tuple[Any, ...] = (
            (self._org_id, list(project_scope)) if project_scope else (self._org_id,)
        )
        rows = self._fetchall_optional(
            f"""
            select recognized_project_id as project_id, sum(split_amount) as paid_amount
            from business_flow_projection_leaf_rows
            where org_id = %s
              and is_leaf = true
              and coalesce(recognized_project_id, '') <> ''
              {project_filter}
            group by recognized_project_id
            """,
            params,
        )
        return {_text(row.get("project_id")): _to_float(row.get("paid_amount")) for row in rows}

    def _budget_amounts_by_project(
        self,
        *,
        project_ids: tuple[str, ...] = (),
    ) -> dict[str, float]:
        project_scope = tuple(
            sorted({_text(project_id) for project_id in project_ids if _text(project_id)})
        )
        project_filter = " and project_id = any(%s)" if project_scope else ""
        params: tuple[Any, ...] = (
            (self._org_id, list(project_scope)) if project_scope else (self._org_id,)
        )
        rows = self._fetchall_optional(
            f"""
            select project_id, max(budget_amount) as budget_amount
            from cloud_project_budget_versions
            where org_id = %s and coalesce(is_deleted, 0) = 0
              {project_filter}
            group by project_id
            """,
            params,
        )
        return {_text(row.get("project_id")): _to_float(row.get("budget_amount")) for row in rows}

    def _dynamic_costs_by_project(
        self,
        *,
        project_ids: tuple[str, ...] = (),
    ) -> dict[str, float]:
        project_scope = tuple(
            sorted({_text(project_id) for project_id in project_ids if _text(project_id)})
        )
        project_filter = " and project_id = any(%s)" if project_scope else ""
        params: tuple[Any, ...] = (
            (self._org_id, list(project_scope)) if project_scope else (self._org_id,)
        )
        rows = self._fetchall_optional(
            f"""
            select project_id,
                   coalesce(nullif(values->>'summary_dynamic_cost', ''), '0')::numeric
                     as dynamic_cost
            from business_project_financial_current_read
            where org_id = %s
              {project_filter}
            """,
            params,
        )
        return {_text(row.get("project_id")): _to_float(row.get("dynamic_cost")) for row in rows}

    def _revision_map(self, entity_keys: Sequence[str]) -> dict[str, int]:
        clean_keys = tuple(dict.fromkeys(_text(key) for key in entity_keys if _text(key)))
        if not clean_keys:
            return {}
        rows = self._fetchall(
            """
            select entity_key, revision
            from business_revisions
            where entity_key = any(%s)
            """,
            (list(clean_keys),),
        )
        return {_text(row.get("entity_key")): _int(row.get("revision")) for row in rows}

    def source_metadata(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        if self._needs_read_snapshot():
            return self._read_consistently(lambda: self.source_metadata(limit=limit, cursor=cursor))
        page = self._authority_page(
            read_model="source_metadata",
            table="business_source_metadata",
            select_columns=(
                "source_key,updated_at,status,detail,excel_path,revision,source_key as cursor_key"
            ),
            cursor_expression="source_key",
            where_sql="org_id=%s and coalesce(is_deleted,0)=0",
            params=(self._org_id,),
            revision_expression="coalesce(sum(revision),0)::text",
            generated_expression="coalesce(max(updated_at),0)::text",
            limit=limit,
            cursor=cursor,
        )
        # The successful database snapshot proves this metadata page; the
        # runtime still checks the entire revision-bound cursor chain.
        page["source_complete"] = True
        page["empty_authority_verified"] = not page["rows"] and not page["has_more"]
        page.pop("canonical_hash", None)
        page["canonical_hash"] = _a8_canonical_hash(page)
        return page

    def knowledge_base(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        return self._authority_page(
            read_model="knowledge_base",
            table="cloud_knowledge_base_entries",
            select_columns=(
                "id,title,content,tags,encode(embedding,'base64') as embedding,"
                "embed_model,author,created_at,updated_at,revision,id::text as cursor_key"
            ),
            cursor_expression="id::text",
            where_sql="org_id=%s and coalesce(is_deleted,0)=0",
            params=(self._org_id,),
            revision_expression="coalesce(max(revision),0)::text",
            generated_expression="coalesce(max(updated_at),0)::text",
            limit=limit,
            cursor=cursor,
        )

    def reconciliation_results(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        return self._authority_page(
            read_model="reconciliation_results",
            table="cloud_reconciliation_results",
            select_columns=(
                "record_id,status,confidence,payload,source_file,updated_at,revision,"
                "record_id::text as cursor_key"
            ),
            cursor_expression="record_id::text",
            where_sql="org_id=%s and coalesce(is_deleted,0)=0",
            params=(self._org_id,),
            revision_expression="coalesce(max(revision),0)::text",
            generated_expression="coalesce(max(updated_at),0)::text",
            limit=limit,
            cursor=cursor,
        )

    def ai_cost_analysis(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        if self._needs_read_snapshot():
            return self._read_consistently(lambda: self.ai_cost_analysis(limit=limit, cursor=cursor))
        page = self._authority_page(
            read_model="ai_cost_analysis",
            table="ai_cost_analysis",
            select_columns=(
                "id,record_id,project_id,status,reported_total,rows_json,advice,"
                "warnings_json,created_by,created_at,updated_at,revision,content_hash,"
                "id as cursor_key"
            ),
            cursor_expression="id",
            where_sql="org_id=%s and coalesce(is_deleted,0)=0",
            params=(self._org_id,),
            revision_expression="coalesce(max(revision),0)::text",
            generated_expression="coalesce(max(updated_at),'')::text",
            limit=limit,
            cursor=cursor,
        )
        page["source_complete"] = True
        page["empty_authority_verified"] = not cursor and not page["rows"] and not page["has_more"]
        page.pop("canonical_hash", None)
        page["canonical_hash"] = _a8_canonical_hash(page)
        return page

    def source_versions(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        cursor_expression = "source_key || chr(31) || version_id"
        return self._authority_page(
            read_model="source_versions",
            table="cloud_source_version_records",
            select_columns=(
                "source_key,version_id,source_updated_at,artifact_name,artifact_hash,"
                "row_count,insert_count,update_count,delete_or_missing_count,"
                "row_fingerprint_hash,created_by,created_at,updated_at,revision,"
                f"{cursor_expression} as cursor_key"
            ),
            cursor_expression=cursor_expression,
            where_sql="org_id=%s and coalesce(is_deleted,0)=0",
            params=(self._org_id,),
            revision_expression="coalesce(max(revision),0)::text",
            generated_expression="coalesce(max(updated_at),'')::text",
            limit=limit,
            cursor=cursor,
        )

    def source_import_versions(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        cursor_expression = "source_key || chr(31) || version_id || chr(31) || client_id"
        return self._authority_page(
            read_model="source_import_versions",
            table="cloud_source_import_versions",
            select_columns=(
                "source_key,version_id,client_id,imported_at,affected_record_keys,"
                "rollback_payload_ref,created_at,updated_at,revision,"
                f"{cursor_expression} as cursor_key"
            ),
            cursor_expression=cursor_expression,
            where_sql="org_id=%s and coalesce(is_deleted,0)=0",
            params=(self._org_id,),
            revision_expression="coalesce(max(revision),0)::text",
            generated_expression="coalesce(max(updated_at),'')::text",
            limit=limit,
            cursor=cursor,
        )

    def user_column_preferences(self, *, user_id: str, view_key: str) -> dict[str, Any]:
        rows = self._fetchall_optional(
            """select view_key,preferences_json,revision,updated_at
               from cloud_user_column_preferences
               where org_id=%s and user_id=%s and view_key=%s
                 and coalesce(is_deleted,0)=0""",
            (self._org_id, _text(user_id), _text(view_key)),
        )
        if not rows:
            return {"view_key": _text(view_key), "preferences": {}, "revision": 0}
        row = _row_dict(rows[0])
        return {
            "view_key": _text(row.get("view_key")),
            "preferences": _json_dict(row.get("preferences_json")),
            "revision": _int(row.get("revision")),
            "updated_at": _text(row.get("updated_at")),
        }

    def _authority_page(
        self,
        *,
        read_model: str,
        table: str,
        select_columns: str,
        cursor_expression: str,
        where_sql: str,
        params: tuple[Any, ...],
        revision_expression: str,
        generated_expression: str,
        limit: int,
        cursor: str,
    ) -> dict[str, Any]:
        clean_limit = max(1, min(int(limit or 200), 250))
        manifest = self._fetchall(
            f"""select {revision_expression} as revision,
                       {generated_expression} as generated_at
                from {table} where {where_sql}""",
            params,
        )[0]
        projection_revision = _text(manifest.get("revision")) or "0"
        scope_hash = _a8_scope_hash(read_model)
        decoded = _decode_a8_cursor(
            cursor,
            projection_revision=projection_revision,
            scope_hash=scope_hash,
        )
        after = decoded[0] if decoded else ""
        cursor_where = f" and {cursor_expression} > %s" if after else ""
        query_params = params + ((after,) if after else ()) + (clean_limit + 1,)
        rows = self._fetchall(
            f"""select {select_columns}
                from {table}
                where {where_sql}{cursor_where}
                order by {cursor_expression}
                limit %s""",
            query_params,
        )
        has_more = len(rows) > clean_limit
        page_rows = rows[:clean_limit]
        next_cursor = ""
        if has_more and page_rows:
            next_cursor = _encode_a8_cursor(
                projection_revision=projection_revision,
                scope_hash=scope_hash,
                key=(_text(page_rows[-1].get("cursor_key")), "authority"),
            )
        normalized_rows: list[dict[str, Any]] = []
        for row in page_rows:
            normalized = _row_dict(row)
            normalized.pop("cursor_key", None)
            normalized_rows.append(normalized)
        payload = {
            "schema_version": "cloud_authority.v1",
            "rows": normalized_rows,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "projection_revision": projection_revision,
            "generated_at": _text(manifest.get("generated_at")),
        }
        payload["canonical_hash"] = _a8_canonical_hash(payload)
        return payload

    def _needs_read_snapshot(self):
        return self._query_runner is None and getattr(self._read_context, "connection", None) is None

    def _read_consistently(self, read):
        """Keep financial values, custom cells and their OCC in one snapshot."""
        if not self._needs_read_snapshot():
            return read()
        started = time.perf_counter()
        with self._connection_pool().connection(timeout=self._pool_timeout_seconds) as conn:
            wait = time.perf_counter() - started
            with conn.transaction():
                conn.execute("set transaction isolation level repeatable read read only")
                self._read_context.connection = conn
                self._read_context.pool_wait_seconds = wait
                try:
                    return read()
                finally:
                    self._read_context.connection = None
                    self._read_context.pool_wait_seconds = 0.0

    def _fetchall(self, query: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        with closing(self._iter_rows(query, params)) as rows:
            return list(rows)

    def _iter_rows(self, query: str, params: tuple[Any, ...], *, stream: bool = False):
        """Yield converted rows; consumers close this iterator on early exit."""
        consumer_seconds = 0.0

        def measured_rows(converted):
            nonlocal consumer_seconds
            for row in converted:
                suspended_at = time.perf_counter()
                try:
                    yield row
                finally:
                    consumer_seconds += time.perf_counter() - suspended_at

        if self._query_runner is not None:
            started = time.perf_counter()
            failed = False
            try:
                yield from measured_rows(
                    _row_dict(row, trust_jsonb=self._query_runner_trust_jsonb)
                    for row in self._query_runner(query, params)
                )
                return
            except Exception:
                failed = True
                raise
            finally:
                self._record_query_metrics(
                    pool_wait_seconds=0.0,
                    query_seconds=max(0.0, time.perf_counter() - started - consumer_seconds),
                    failed=failed,
                )
        active_connection = getattr(self._read_context, "connection", None)
        if active_connection is not None:
            query_started = time.perf_counter()
            failed = False
            pool_wait_seconds = float(getattr(self._read_context, "pool_wait_seconds", 0.0) or 0.0)
            self._read_context.pool_wait_seconds = 0.0
            try:
                cursor_options = {"name": "costflow_complete_" + uuid4().hex} if stream else {}
                with active_connection.cursor(**cursor_options) as cur:
                    if stream:
                        cur.itersize = 1000
                    cur.execute(query, params)
                    # Convert each driver row before asking for the next one;
                    # fetchall() retains a second complete dictionary collection.
                    yield from measured_rows(_row_dict(row) for row in cur)
                    return
            except Exception:
                failed = True
                raise
            finally:
                self._record_query_metrics(
                    pool_wait_seconds=pool_wait_seconds,
                    query_seconds=max(0.0, time.perf_counter() - query_started - consumer_seconds),
                    failed=failed,
                )
        pool_wait_started = time.perf_counter()
        pool_wait_seconds = 0.0
        query_started = pool_wait_started
        failed = False
        try:
            pool = self._connection_pool()
            with pool.connection(timeout=self._pool_timeout_seconds) as conn:
                pool_wait_seconds = time.perf_counter() - pool_wait_started
                query_started = time.perf_counter()
                with conn.cursor() as cur:
                    cur.execute(query, params)
                    yield from measured_rows(_row_dict(row) for row in cur)
        except Exception:
            failed = True
            raise
        finally:
            self._record_query_metrics(
                pool_wait_seconds=pool_wait_seconds,
                query_seconds=max(0.0, time.perf_counter() - query_started - consumer_seconds),
                failed=failed,
            )

    def _flow_content_inventory(
        self,
        unpaged_detail_query: str,
        params: tuple[Any, ...],
    ) -> tuple[
        int,
        str,
        tuple[tuple[str, int, str, bool], ...],
        dict[str, float],
        tuple[bytes, ...],
    ]:
        ordered_query = (
            "select source_key,record_key,row_id,record_id,is_leaf,split_amount,"
            "flow_amount,canonical_content_row,recognized_project_name from ("
            + unpaged_detail_query
            + ") canonical_rows order by cursor_project_id,record_id,"
            "sort_order,row_id,source_key"
        )
        rows = self._fetchall(ordered_query, params)
        return self._flow_inventory_from_rows(rows)

    @staticmethod
    def _complete_flow_details_from_rows(rows):
        digest = hashlib.sha256()
        details = []

        def scanned_rows():
            for row in rows:
                digest.update(_flow_inventory_line(_text(row.get("canonical_content_row"))))
                details.append(_flow_detail(row))
                yield row

        # Use the existing exact-money and source-identity deduplication rules.
        footer = _flow_footer_totals(scanned_rows())
        return details, (len(details), digest.hexdigest(), (), footer, ())

    @staticmethod
    def _flow_inventory_from_rows(
        rows: Sequence[Mapping[str, Any]],
        *, retain_inventory: bool = True,
    ) -> tuple[int, str, tuple[tuple[str, int, str, bool], ...], dict[str, float], tuple[bytes, ...]]:
        digest = hashlib.sha256()
        inventory: list[tuple[str, int, str, bool]] = []
        encoded_inventory: list[bytes] = []
        for row in rows:
            entry = (
                _text(row.get("row_id")),
                _int(row.get("record_id")),
                _text(row.get("canonical_content_row")),
                bool(_text(row.get("recognized_project_name"))),
            )
            encoded = _flow_inventory_line(entry[2])
            digest.update(encoded)
            if retain_inventory:
                inventory.append(entry)
                encoded_inventory.append(encoded)
        return (
            len(rows),
            digest.hexdigest(),
            tuple(inventory),
            _flow_footer_totals(rows),
            tuple(encoded_inventory),
        )

    def _advance_flow_content_cache(
        self,
        cached: Mapping[str, Any],
        *,
        unpaged_detail_query: str,
        detail_params: tuple[Any, ...],
        project_ids: tuple[str, ...],
        event_sequence: int,
    ) -> dict[str, Any] | None:
        previous_sequence = _int(cached.get("event_sequence"))
        if previous_sequence <= 0 or event_sequence <= previous_sequence:
            return None
        scope_sql = ""
        scope_params: tuple[Any, ...] = ()
        if project_ids:
            scope_sql = "and (scope_key=%s or scope_key=any(%s::text[]))"
            scope_params = ("__org__", list(project_ids))
        events = self._fetchall(
            f"""select delivery_sequence as event_sequence,operation,entity_type,field_key,authoritative_result
                from business_change_events
                where org_id=%s and delivery_sequence>%s and delivery_sequence<=%s
                  {scope_sql}
                order by delivery_sequence""",
            (self._org_id, previous_sequence, event_sequence, *scope_params),
        )
        if not events or _int(events[-1].get("event_sequence")) != event_sequence:
            return None
        flow_events: list[dict[str, Any]] = []
        for event in events:
            event_identity = (
                _text(event.get("operation")),
                _text(event.get("entity_type")),
            )
            if event_identity in _FLOW_METADATA_ONLY_EVENTS:
                continue
            if (
                event_identity[1] != "cell_state"
                or _text(event.get("field_key")) != "include_in_dynamic"
            ):
                return None
            flow_events.append(event)
        if not flow_events:
            return {**dict(cached), "event_sequence": event_sequence}
        record_ids = sorted(
            {
                _int(_json_value(event.get("authoritative_result")).get("record_id"))
                for event in flow_events
            }
            - {0}
        )
        if not record_ids:
            return None
        changed_rows = self._fetchall(
            "select row_id,record_id,canonical_content_row,recognized_project_name from ("
            + unpaged_detail_query
            + ") canonical_rows where record_id=any(%s::bigint[])",
            (*detail_params, record_ids),
        )
        changed = {
            _text(row.get("row_id")): (
                _text(row.get("row_id")),
                _int(row.get("record_id")),
                _text(row.get("canonical_content_row")),
                bool(_text(row.get("recognized_project_name"))),
            )
            for row in changed_rows
        }
        inventory = tuple(cached.get("content_inventory") or ())
        expected_keys = {entry[0] for entry in inventory if entry[1] in record_ids}
        if not expected_keys or set(changed) != expected_keys:
            return None
        updated_inventory = tuple(changed.get(entry[0], entry) for entry in inventory)
        encoded_inventory = list(cached.get("encoded_inventory") or ())
        if len(encoded_inventory) != len(inventory):
            encoded_inventory = [_flow_inventory_line(entry[2]) for entry in inventory]
        for index, entry in enumerate(updated_inventory):
            if entry is not inventory[index]:
                encoded_inventory[index] = _flow_inventory_line(entry[2])
        digest = hashlib.sha256()
        for encoded in encoded_inventory:
            digest.update(encoded)
        return {
            **dict(cached),
            "event_sequence": event_sequence,
            "full_content_hash": digest.hexdigest(),
            "content_inventory": updated_inventory,
            "encoded_inventory": tuple(encoded_inventory),
        }

    def _fetchall_optional(self, query: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        try:
            return self._fetchall(query, params)
        except Exception as exc:
            if _is_undefined_table(exc):
                return []
            raise


def _project_info_values(row: Mapping[str, Any]) -> dict[str, Any]:
    values = {
        "project_id": _text(row.get("project_id")),
        "project_number": _text(row.get("project_number")),
        "project_name": _text(row.get("project_name")),
        "project_type": _text(row.get("project_type")),
        "project_cost_owner": _text(row.get("cost_owner")),
        "project_latest_progress": _text(row.get("latest_progress")),
        "area_type": _normalize_area_type(row.get("area_type") or "building_area"),
        "house_type": _text(row.get("house_type")),
        "construction_type": _text(row.get("construction_type")),
        "zone": _text(row.get("zone")),
        "occupancy_group": _text(row.get("occupancy_group")),
        "show_in_cost_summary": _effective_show_in_cost_summary(row),
        "is_sub_row": _project_is_sub_row(row),
    }
    for key in PROFILE_NUMERIC_FIELDS:
        values[key] = (
            _number_or_none(row.get(key)) if key == "floor_count" else _to_float(row.get(key))
        )
    values["main_building_area"] = values["main_living_area"] + values["main_garage_area"]
    values["adu_building_area"] = values["adu_living_area"] + values["adu_garage_area"]
    values["building_area"] = values["main_building_area"] + values["adu_building_area"]
    values["living_area"] = values["main_living_area"] + values["adu_living_area"]
    values["garage_area"] = values["main_garage_area"] + values["adu_garage_area"]
    values["porch_balcony_deck_area"] = (
        values["main_porch_area"]
        + values["main_balcony_deck_area"]
        + values["adu_porch_area"]
        + values["adu_balcony_deck_area"]
    )
    values["exterior_wall_area"] = (
        values["main_exterior_wall_area"] + values["adu_exterior_wall_area"]
    )
    values["roof_area"] = values["main_roof_area"] + values["adu_roof_area"]
    return values


def _summary_values(
    row: Mapping[str, Any],
    *,
    info: Mapping[str, Any],
    budget_amount: float,
    incurred_amount: float,
    paid_amount: float,
    pending_cost_override: Any | None = None,
    pending_cost_note: Any | None = None,
) -> dict[str, Any]:
    from decimal import Decimal

    from .financial_authority import calculate_financial_facts_from_totals

    area_type = _normalize_area_type(row.get("area_type") or "building_area")
    area = _to_float(info.get(area_type))
    facts = calculate_financial_facts_from_totals(
        budget=Decimal(str(budget_amount)),
        incurred=Decimal(str(incurred_amount)),
        paid=Decimal(str(paid_amount)),
    )
    incurred_cost = float(facts.incurred)
    paid_cost = float(facts.paid)
    if pending_cost_override is None:
        pending = facts.pending
    else:
        pending = Decimal(str(pending_cost_override or "0"))
    dynamic = facts.incurred + pending
    remaining = max(dynamic - facts.paid, Decimal("0"))
    pending_cost = float(pending)
    dynamic_cost = float(dynamic)
    remaining_payment = float(remaining)
    return {
        "summary_project_id": _text(row.get("project_id")),
        "summary_project_name": _text(row.get("project_name")),
        "summary_project_type": _text(row.get("project_type")),
        "summary_cost_owner": _text(row.get("cost_owner")),
        "summary_latest_progress": _text(row.get("latest_progress")),
        "summary_area_type": _normalize_area_type(row.get("area_type") or "building_area"),
        "summary_area": area,
        "summary_budget_amount": float(budget_amount),
        "summary_budget_unit_metric": _metric_or_none(float(budget_amount), area),
        "summary_incurred_cost": incurred_cost,
        "summary_pending_cost": pending_cost,
        "summary_pending_cost_note": str(pending_cost_note or ""),
        "summary_dynamic_cost": float(dynamic_cost),
        "summary_dynamic_unit_metric": _metric_or_none(float(dynamic_cost), area),
        "summary_budget_overrun": max(0.0, dynamic_cost - float(budget_amount)),
        "summary_budget_surplus": max(0.0, float(budget_amount) - dynamic_cost),
        "summary_paid_amount": paid_cost,
        "summary_paid_dynamic_ratio": None if dynamic_cost <= 0 else paid_cost / dynamic_cost,
        "summary_remaining_payment": remaining_payment,
    }


def _project_is_sub_row(row: Mapping[str, Any]) -> bool:
    raw = _json_dict(row.get("project_raw_json"))
    raw_flag = raw.get("is_sub_row")
    if isinstance(raw_flag, bool):
        return raw_flag
    if _text(raw_flag).casefold() in {"1", "true", "yes", "on", "子行"}:
        return True
    return bool(_project_parent_uid(row)) or _text(raw.get("parent_id")) == "__child__"


def _project_parent_uid(row: Mapping[str, Any]) -> str:
    raw = _json_dict(row.get("project_raw_json"))
    parent_uid = _text(raw.get("parent_id"))
    if parent_uid and parent_uid != "__child__":
        return parent_uid
    return ""


def _effective_show_in_cost_summary(row: Mapping[str, Any]) -> str:
    visible = project_profile_participates(row,
        original_name_group=_json_dict(row.get("project_raw_json")).get("original_name_group") is True)
    return YES_VALUE if visible else NO_VALUE


def _canonical_yes_no(value: Any, *, default: str) -> str:
    if isinstance(value, bool):
        return YES_VALUE if value else NO_VALUE
    folded = _text(value).casefold()
    if folded in {"yes", "y", "true", "1", "是", "有"}:
        return YES_VALUE
    if folded in {"no", "n", "false", "0", "否", "无"}:
        return NO_VALUE
    return default


def _normalize_area_type(value: Any) -> str:
    text = _text(value)
    if text in {"生活面积", "living", "living_area"}:
        return "living_area"
    if text in {"建筑面积", "总建筑面积", "building", "building_area", ""}:
        return "building_area"
    return text


def _area_type_label(value: Any) -> str:
    """Compatibility alias for callers that still request the canonical area token."""

    return _normalize_area_type(value)


def _metric_or_none(amount: float, area: float) -> float | None:
    if area == 0:
        return None
    return round(float(amount) / float(area), 2)


def _row_dict(
    row: Mapping[str, Any],
    *,
    trust_jsonb: bool = True,
) -> dict[str, Any]:
    if trust_jsonb:
        # psycopg already distinguishes SQL text from JSON/JSONB. Native
        # scalar cells must retain that distinction, including text which
        # happens to contain valid JSON. Only SQL-specific types need coercion.
        return {str(key): value if value is None or type(value) in (str, int, float, bool)
                else _json_value(value, trust_jsonb=True) for key, value in row.items()}
    return {
        str(key): _json_value(value, trust_jsonb=trust_jsonb) for key, value in row.items()
    }


def _json_value(value: Any, *, trust_jsonb: bool = True) -> Any:
    # Most FLOW cells are already scalar SQL values. Keep their existing
    # conversion semantics without sending millions through the Mapping ABC.
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{") or text.startswith("["):
            try:
                return _json_value(json.loads(text), trust_jsonb=trust_jsonb)
            except (json.JSONDecodeError, RecursionError):
                return value
        return value
    if type(value) in (int, float, bool):
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if trust_jsonb and isinstance(value, dict):
        # psycopg's JSON/JSONB loader has already produced JSON-native values.
        # Walking those large projection objects again is pure CPU cost and
        # cannot discover UUID/Decimal/date instances that JSON cannot encode.
        return value
    if isinstance(value, Mapping):
        return {str(key): _json_value(item, trust_jsonb=trust_jsonb) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        if trust_jsonb:
            return [item if item is None or type(item) in (str, int, float, bool)
                    else _json_value(item, trust_jsonb=True) for item in value]
        return [_json_value(item, trust_jsonb=trust_jsonb) for item in value]
    return value


def _json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _flow_detail(row: Mapping[str, Any]) -> dict[str, Any]:
    recognized_code = _text(row.get("recognized_cost_code"))
    flow_code = _text(
        row.get("sw_cost_code")
        or row.get("desc_cost_code")
        or row.get("cost_code")
    )
    flow_project_name = _text(
        (row.get("desc_project") if row.get("source_key") == "ramp" else "")
        or row.get("sw_project_addr")
        or row.get("desc_project_addr")
        or row.get("desc_project")
        or row.get("project_name")
    )
    flow_description = _text(row.get("flow_cost_code_description"))
    flow_code_display = _text(row.get("flow_cost_code_display")) or (
        f"{flow_code} {flow_description}" if flow_code and flow_description else flow_code
    )
    recognized_description = _text(row.get("recognized_cost_code_description"))
    recognized_code_display = (
        f"{recognized_code} {recognized_description}"
        if recognized_code and recognized_description
        else recognized_code or flow_code_display
    )
    if row.get("recognized_cost_code_state") in {"user", "manual_override"} and not recognized_code:
        recognized_code_display = ""
    detail_parts = (
        _text(row.get("desc_reason")),
        _text(row.get("desc_details")),
        _text(row.get("desc_project")),
    )
    return {
        "recognized_project_id": _text(row.get("recognized_project_id")),
        "_cursor_project_id": _text(row.get("cursor_project_id")),
        "source_key": _text(row.get("source_key")),
        "record_key": _text(row.get("record_key")),
        "record_id": _int(row.get("record_id")),
        "record_row_ids": [_text(value) for value in (_json_value(row.get("record_row_ids")) or ()) if _text(value)],
        "project_ids": [
            _text(value)
            for value in (_json_value(row.get("record_project_ids")) or ())
            if _text(value)
        ],
        "row_id": _text(row.get("row_id")),
        "parent_row_id": _text(row.get("parent_row_id")),
        # FLOW publishes only leaves. Keep the source tree identity above for
        # split editing, but do not point the visible row at an absent parent.
        "parent_row_key": "" if bool(row.get("is_leaf")) else _text(row.get("parent_row_id")),
        "row_kind": "detail" if bool(row.get("is_leaf")) else "group",
        "is_group": not bool(row.get("is_leaf")),
        "level": _int(row.get("level")),
        "sort_order": _int(row.get("sort_order")),
        "is_leaf": bool(row.get("is_leaf")),
        "project_name": flow_project_name,
        "cost_code": flow_code,
        "split_project_name": _text(row.get("split_project_name")),
        "split_cost_code": _text(row.get("split_cost_code")),
        "recognized_project_state": _text(row.get("recognized_project_state")),
        "recognized_project_name": _text(row.get("recognized_project_name")),
        "recognized_cost_code_state": _text(row.get("recognized_cost_code_state")),
        "recognized_cost_code_desc": _text(row.get("recognized_cost_code_desc")),
        "flow_cost_code": flow_code,
        "flow_cost_code_description": flow_description,
        "flow_cost_code_display": flow_code_display,
        "flow_cost_code_all_matched": bool(row.get("flow_cost_code_all_matched")),
        "recognized_cost_code_key": recognized_code,
        "recognized_cost_code_description": recognized_description,
        "flow_amount": _to_float(row.get("flow_amount")),
        "split_amount": _money_float(row.get("split_amount")),
        "split_basis": published_allocation_basis(row),
        "warning_flags": _json_value(row.get("warning_flags")),
        "is_user_modified": bool(row.get("is_user_modified")),
        "source_batch_id": _text(row.get("source_batch_id")),
        "output_revision": _int(row.get("output_revision")),
        "row_revision": _int(row.get("row_revision")),
        "include_in_dynamic": _text(row.get("include_in_dynamic")),
        "_include_in_dynamic_resolved": True,
        "_source_include_in_dynamic": _text(row.get("_source_include_in_dynamic")),
        "cell_state_revision": _int(row.get("cell_state_revision")),
        "remark_state_revision": _int(row.get("remark_state_revision")),
        "contract_ids": _json_value(row.get("contract_ids_json")),
        "contract_allocation": _json_value(row.get("contract_allocation")) or {},
        "contract_allocations": _json_value(row.get("contract_allocations_json")) or [],
        "attributed_contract_entries": [
            {"id": entry["id"], "resolved": False} if not entry.get("resolved") else {
                "id": entry["id"], "resolved": True,
                **{key: str(entry.get(key) or "") for key in ("name", "vendor", "contract_method")},
                "total_amount": None if entry.get("total_amount") is None else float(entry["total_amount"]),
            } for entry in (_json_value(row.get("attributed_contract_entries")) or [])
        ],
        "contract_override_revision": _int(row.get("contract_override_revision")),
        "allocation_line_id": _text(row.get("allocation_line_id")),
        "allocation_assignment_revision": _int(row.get("allocation_assignment_revision")),
        "vendor_override_revision": _int(row.get("vendor_override_revision")),
        "flow_amount_override_revision": _int(
            row.get("flow_amount_override_revision")
        ),
        "raw_payee": _text(row.get("raw_payee")),
        "vendor_id": _text(row.get("vendor_id")),
        "vendor_name": _text(row.get("vendor_name")),
        "vendor_state": _text(row.get("vendor_state")),
        **({"vendor_recognition_schema_version": row["vendor_recognition_schema_version"]}
           if row.get("vendor_recognition_schema_version") else {}),
        "desc_reason": _text(row.get("desc_reason")),
        "desc_details": _text(row.get("desc_details")),
        "desc_project": _text(row.get("desc_project")),
        "attributed_contract": " | ".join(
            _text(item) for item in (_json_value(row.get("contract_ids_json")) or ()) if _text(item)
        ),
        "sw_cost_code": flow_code_display,
        "recognized_cost_code": recognized_code_display,
        "flow_detail": "\n".join(value for value in detail_parts if value),
        "payer": _text(row.get("payer")),
        "payee": _text(row.get("raw_payee")),
        "recognized_vendor_name": _text(row.get("vendor_name") if "vendor_name" in row else row.get("raw_payee")),
        "flow_type": _text(row.get("flow_type")),
        "request_no": _text(row.get("request_no")),
        "flow_status": _text(row.get("flow_status")),
        "has_attachment": _text(row.get("has_attachment")),
        "attachment_count": _text(row.get("attachment_count")),
        "attachment": _text(row.get("attachment")),
        "flow_url": _text(row.get("flow_url") or row.get("attachment")),
        "split_row_type": _text(row.get("split_row_type")),
        "remark": _text(row.get("remark")),
        "adjustment_log": _text(row.get("adjustment_log")),
        "download_info": _text(row.get("download_info")),
    }


def _flow_rollup(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "recognized_project_id": _text(row.get("recognized_project_id")),
        "split_amount": _to_float(row.get("split_amount")),
        "row_count": _int(row.get("row_count")),
        "output_revision": _int(row.get("output_revision")),
    }


def _flow_footer_totals(rows: Iterable[Mapping[str, Any]]) -> dict[str, float]:
    split_total = Decimal()
    flow_total = Decimal()
    seen_flows: set[tuple[str, str]] = set()
    for raw in rows:
        row = dict(raw)
        if row.get("canonical_content_row") and not row.get("source_key"):
            row.update(_decode_flow_inventory_values(_text(row["canonical_content_row"])))
        is_leaf = row.get("is_leaf")
        if is_leaf is None:
            is_leaf = _text(row.get("is_group")).lower() not in {"1", "true", "yes"}
        if bool(is_leaf):
            # The grid publishes each split as a cent-quantized money value.
            # Sum that same visible authority so the all-results footer cannot
            # differ by a cent from adding the detail rows when legacy numeric
            # values retain sub-cent floating-point residue.
            split_total += _flow_split_cent_value(row.get("split_amount"))
        flow_identity = (_text(row.get("source_key")), _text(row.get("record_key")))
        if not all(flow_identity) or flow_identity in seen_flows:
            continue
        seen_flows.add(flow_identity)
        flow_total += _flow_amount_cent_value(row.get("flow_amount"))
    quantum = Decimal("0.01")
    return {
        "flow_amount": float(flow_total.quantize(quantum, rounding=ROUND_HALF_EVEN)),
        "split_amount": float(split_total.quantize(quantum, rounding=ROUND_HALF_EVEN)),
    }


def _decode_flow_inventory_values(serialized: str) -> dict[str, str]:
    encoded = serialized.encode("utf-8")
    offset = 0
    values: dict[str, str] = {}
    for field in FLOW_CANONICAL_CONTENT_FIELDS:
        separator = encoded.find(b":", offset)
        if separator < 0:
            return {}
        try:
            length = int(encoded[offset:separator])
        except ValueError:
            return {}
        start = separator + 1
        end = start + length
        if end > len(encoded):
            return {}
        values[field] = encoded[start:end].decode("utf-8")
        offset = end
    marker = b"allocation_line_id:"
    if encoded[offset:].startswith(marker):
        separator = encoded.find(b":", offset + len(marker))
        try:
            length = int(encoded[offset + len(marker):separator])
        except ValueError:
            return {}
        start = separator + 1
        end = start + length
        if separator < 0 or length <= 0 or end != len(encoded):
            return {}
        values["allocation_line_id"] = encoded[start:end].decode("utf-8")
        offset = end
    return values if offset == len(encoded) else {}


def _flow_details_content_hash(rows: Sequence[Mapping[str, Any]]) -> str:
    canonical_rows = []
    for raw in rows:
        row = dict(raw)
        # Native details need the same authority preservation as the formal
        # runtime normalizer before visible aliases replace these seven fields.
        for field in FLOW_CANONICAL_SOURCE_FIELDS:
            row.setdefault(f"_source_{field}", row.get(field, ""))
        row.update(flow_display_aliases(row))
        canonical_rows.append(row)
    return canonical_flow_content_hash(canonical_rows)


def _flow_serialized_content_hash(rows: Sequence[Mapping[str, Any]]) -> str:
    digest = hashlib.sha256()
    for row in rows:
        serialized = _text(row.get("canonical_content_row")).encode("utf-8")
        digest.update(base64.b64encode(serialized))
        digest.update(b"\n")
    return digest.hexdigest()


def _flow_inventory_line(serialized: str) -> bytes:
    return base64.b64encode(serialized.encode("utf-8")) + b"\n"


def _money_float(value: Any) -> float:
    return float(
        Decimal(str(value or "0")).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_EVEN,
        )
    )


def _flow_scope_hash(project_ids: tuple[str, ...]) -> str:
    canonical = json.dumps(list(project_ids), separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _source_scope_hash(source_keys: tuple[str, ...]) -> str:
    canonical = json.dumps(list(source_keys), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _encode_source_cursor(
    *,
    projection_revision: str,
    scope_hash: str,
    key: tuple[str, str],
) -> str:
    raw = json.dumps(
        [projection_revision, scope_hash, *key],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_source_cursor(
    cursor: str,
    *,
    projection_revision: str,
    scope_hash: str,
) -> tuple[str, str] | None:
    clean = _text(cursor)
    if not clean:
        return None
    try:
        padded = clean + "=" * (-len(clean) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeError, binascii.Error, json.JSONDecodeError) as exc:
        raise InvalidReadModelCursor("source transaction cursor is invalid") from exc
    if (
        not isinstance(value, list)
        or len(value) != 4
        or _text(value[0]) != projection_revision
        or _text(value[1]) != scope_hash
        or not all(_text(item) for item in value[2:])
    ):
        raise InvalidReadModelCursor(
            "source transaction cursor does not match this revision or scope"
        )
    return _text(value[2]), _text(value[3])


def _encode_flow_cursor(
    *,
    output_revision: int,
    scope_hash: str,
    key: tuple[str, int, int, str, str],
) -> str:
    raw = json.dumps(
        [output_revision, scope_hash, *key],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_flow_cursor(
    cursor: str,
    *,
    output_revision: int,
    scope_hash: str,
) -> tuple[str, int, int, str, str] | None:
    clean = _text(cursor)
    if not clean:
        return None
    try:
        padded = clean + "=" * (-len(clean) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeError, binascii.Error, json.JSONDecodeError) as exc:
        raise InvalidReadModelCursor("flow projection cursor is invalid") from exc
    if (
        not isinstance(value, list)
        or len(value) != 7
        or _int(value[0]) != output_revision
        or _text(value[1]) != scope_hash
        or not _text(value[2])
        or isinstance(value[3], bool)
        or isinstance(value[4], bool)
        or not _text(value[5])
        or not _text(value[6])
    ):
        raise InvalidReadModelCursor("flow projection cursor does not match this revision or scope")
    return (
        _text(value[2]),
        _int(value[3]),
        _int(value[4]),
        _text(value[5]),
        _text(value[6]),
    )


_FLOW_QUERY_COLUMNS = (
    "attributed_contract",
    "sw_cost_code",
    "recognized_cost_code",
    "flow_detail",
    "flow_amount",
    "split_amount",
    "include_in_dynamic",
    "payer",
    "payee",
    "recognized_vendor_name",
    "project_name",
    "recognized_project_name",
    "flow_type",
    "request_no",
    "flow_status",
    "attachment",
    "split_row_type",
    "split_basis",
    "remark",
    "adjustment_log",
    "download_info",
)
_FLOW_QUERY_COLUMN_SET = frozenset(_FLOW_QUERY_COLUMNS)


def _decode_flow_query_cursor(
    cursor: str,
    *,
    output_revision: int,
    scope_hash: str,
) -> tuple[dict[str, Any] | None, int]:
    clean = _text(cursor)
    if not clean or not clean.startswith(("fq1.", "fq2.")):
        return None, 0
    prefix, encoded = clean.split(".", 1)
    try:
        padded = encoded + "=" * (-len(encoded) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeError, binascii.Error, json.JSONDecodeError) as exc:
        raise InvalidReadModelCursor("flow query cursor is invalid") from exc
    if prefix == "fq1":
        query = _normalize_flow_query(value)
        return query, 0
    if (
        not isinstance(value, list)
        or len(value) != 4
        or _int(value[0]) != output_revision
        or _text(value[1]) != scope_hash
        or isinstance(value[3], bool)
    ):
        raise InvalidReadModelCursor("flow query cursor does not match this revision or scope")
    try:
        offset = int(value[3])
    except (TypeError, ValueError) as exc:
        raise InvalidReadModelCursor("flow query cursor offset is invalid") from exc
    if offset <= 0:
        raise InvalidReadModelCursor("flow query cursor offset is invalid")
    return _normalize_flow_query(value[2]), offset


def _encode_flow_query_cursor(
    *,
    output_revision: int,
    scope_hash: str,
    query: Mapping[str, Any],
    offset: int,
) -> str:
    raw = json.dumps(
        [output_revision, scope_hash, dict(query), int(offset)],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "fq2." + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _normalize_flow_query(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise InvalidReadModelCursor("flow query cursor payload is invalid")
    raw_filters = value.get("filters") or {}
    raw_sorts = value.get("sorts") or []
    if not isinstance(raw_filters, Mapping) or len(raw_filters) > len(_FLOW_QUERY_COLUMNS):
        raise InvalidReadModelCursor("flow query filters are invalid")
    filters: dict[str, dict[str, Any]] = {}
    for raw_key, raw_spec in raw_filters.items():
        key = _text(raw_key)
        if key not in _FLOW_QUERY_COLUMN_SET or not isinstance(raw_spec, Mapping):
            raise InvalidReadModelCursor("flow query filter column is invalid")
        spec = dict(raw_spec)
        selected_values = spec.get("selected_values")
        selected_colors = spec.get("selected_colors")
        if selected_values is not None and (
            not isinstance(selected_values, list)
            or len(selected_values) > 2_000
            or any(not isinstance(item, str) for item in selected_values)
        ):
            raise InvalidReadModelCursor("flow query selected values are invalid")
        if selected_colors is not None and (
            not isinstance(selected_colors, list)
            or any(not isinstance(item, str) for item in selected_colors)
        ):
            raise InvalidReadModelCursor("flow query selected colors are invalid")
        if selected_colors is not None:
            raise InvalidReadModelCursor(
                "flow authoritative queries do not support presentation color filters"
            )
        normalized = {
            "text_mode": _canonical_flow_text_mode(spec.get("text_mode")),
            "text_query": str(spec.get("text_query") or ""),
            "text_mode2": _canonical_flow_text_mode(spec.get("text_mode2")),
            "text_query2": str(spec.get("text_query2") or ""),
            "text_join": _canonical_flow_text_join(spec.get("text_join")),
        }
        if normalized["text_mode"] not in set(_FLOW_TEXT_MODE_ALIASES.values()):
            raise InvalidReadModelCursor("flow query text mode is unsupported")
        if normalized["text_mode2"] not in set(_FLOW_TEXT_MODE_ALIASES.values()):
            raise InvalidReadModelCursor("flow query secondary text mode is unsupported")
        if normalized["text_join"] not in {"and", "or"}:
            raise InvalidReadModelCursor("flow query text join is unsupported")
        if selected_values is not None:
            normalized["selected_values"] = sorted(set(selected_values))
        for bound in ("num_min", "num_max"):
            raw_bound = spec.get(bound)
            if raw_bound is not None:
                try:
                    normalized[bound] = float(raw_bound)
                except (TypeError, ValueError) as exc:
                    raise InvalidReadModelCursor(f"flow query {bound} is invalid") from exc
        filters[key] = normalized
    if not isinstance(raw_sorts, list) or len(raw_sorts) > len(_FLOW_QUERY_COLUMNS):
        raise InvalidReadModelCursor("flow query sorts are invalid")
    sorts: list[list[str]] = []
    seen_sorts: set[str] = set()
    for entry in raw_sorts:
        if not isinstance(entry, list) or len(entry) != 2:
            raise InvalidReadModelCursor("flow query sort is invalid")
        key, direction = _text(entry[0]), _text(entry[1])
        if key not in _FLOW_QUERY_COLUMN_SET or direction not in {"asc", "desc"}:
            raise InvalidReadModelCursor("flow query sort is invalid")
        if key not in seen_sorts:
            sorts.append([key, direction])
            seen_sorts.add(key)
    search = re.sub(
        r"[^a-z0-9\u4e00-\u9fff]+",
        "",
        str(value.get("search") or "").lower(),
    )
    if len(search) > 200:
        raise InvalidReadModelCursor("flow query search is too long")
    if not filters and not sorts and not search:
        raise InvalidReadModelCursor("flow query is empty")
    return {"filters": filters, "sorts": sorts, "search": search}


def _canonical_flow_text_mode(value: Any) -> str:
    text = _text(value) or "contains"
    return _FLOW_TEXT_MODE_ALIASES.get(text, text)


def _canonical_flow_text_join(value: Any) -> str:
    text = _text(value) or "and"
    return _FLOW_TEXT_JOIN_ALIASES.get(text, text)


def _flow_query_hash(query: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        dict(query),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_FLOW_SQL_NUMBER_PATTERN = r"^[+-]?([0-9]+([.][0-9]*)?|[.][0-9]+)([eE][+-]?[0-9]+)?$"


def _flow_query_sql(
    query: Mapping[str, Any],
    *,
    recognized_project_sql: str = "scope.project_id",
    materialized_alias: str = "",
) -> tuple[str, tuple[Any, ...], str]:
    """Compile a validated flow query onto the complete PostgreSQL projection."""

    def query_cell(key: str) -> str:
        if materialized_alias:
            return f"{materialized_alias}._query_{key}"
        return _flow_query_cell_sql(key)

    conditions: list[str] = []
    params: list[Any] = []
    for key, spec in dict(query.get("filters") or {}).items():
        cell = query_cell(str(key))
        selected_colors = spec.get("selected_colors")
        if selected_colors is not None and "" not in selected_colors:
            conditions.append("false")
        selected_values = spec.get("selected_values")
        if selected_values is not None:
            conditions.append(f"({cell}) = any(%s)")
            params.append(list(selected_values))
        text_conditions: list[str] = []
        for mode_key, query_key in (
            ("text_mode", "text_query"),
            ("text_mode2", "text_query2"),
        ):
            text_query = str(spec.get(query_key) or "")
            if text_query:
                text_conditions.append(
                    _flow_text_condition_sql(
                        cell,
                        str(spec.get(mode_key) or "contains"),
                    )
                )
                params.append(text_query.lower())
        if text_conditions:
            joiner = " or " if spec.get("text_join") == "or" else " and "
            conditions.append("(" + joiner.join(text_conditions) + ")")
        numeric = _flow_numeric_cell_sql(cell)
        if spec.get("num_min") is not None:
            conditions.append(f"({numeric}) >= %s")
            params.append(float(spec["num_min"]))
        if spec.get("num_max") is not None:
            conditions.append(f"({numeric}) <= %s")
            params.append(float(spec["num_max"]))

    search = str(query.get("search") or "")
    if search:
        searchable = {query_cell(key) for key in _FLOW_QUERY_COLUMNS if query_cell(key) != "''"}
        search_conditions = []
        for cell in sorted(searchable):
            search_conditions.append(
                "position(%s in regexp_replace(lower("
                f"{cell}), '[^a-z0-9\u4e00-\u9fff]+', '', 'g')) > 0"
            )
            params.append(search)
        conditions.append("(" + " or ".join(search_conditions) + ")")

    order_parts: list[str] = []
    for key, direction in list(query.get("sorts") or []):
        clean_direction = "desc" if direction == "desc" else "asc"
        if key == "flow_amount" and not materialized_alias:
            order_parts.append(f"{_flow_amount_numeric_sql()} {clean_direction}")
            continue
        if key == "split_amount" and not materialized_alias:
            order_parts.append(
                "round(coalesce(leaf.split_amount, 0)::numeric, 2) " + clean_direction
            )
            continue
        cell = query_cell(str(key))
        numeric = _flow_numeric_cell_sql(cell)
        if key in {"flow_amount", "split_amount"}:
            order_parts.append(f"{numeric} {clean_direction}")
            continue
        order_parts.extend(
            (
                f"case when {numeric} is not null then 0 else 1 end {clean_direction}",
                f"{numeric} {clean_direction}",
                f'lower({cell}) collate "C" {clean_direction}',
            )
        )
    order_parts.extend(
        (
            f"{recognized_project_sql} asc",
            f"{'flow.' if materialized_alias else 'leaf.'}record_id asc",
            f"{'flow.' if materialized_alias else 'leaf.'}sort_order asc",
            f"{'flow.' if materialized_alias else 'leaf.'}row_id asc",
            f"{'flow.' if materialized_alias else 'leaf.'}source_key asc",
        )
    )
    where_sql = "" if not conditions else " and " + " and ".join(conditions)
    return where_sql, tuple(params), " order by " + ", ".join(order_parts)


def _published_allocation_basis_sql(*, split_amount_sql: str) -> str:
    """SQL twin of published_allocation_basis for filtering and content hashes.

    Consume one already-published attribution, never infer or rematch contracts.
    JSONB array operations are shape-guarded. Published allocations_json TEXT is never parsed;
    it must equal the existing attribution writer's sorted compact JSON.
    """
    from costflow.services.contract_display import AUTOMATIC_ALLOCATION_DISPLAY_BASES
    from costflow.services.contract_source_allocation import SOURCE_CONTRACT_REVIEW_BASES

    old = "coalesce(nullif(manual.split_basis, ''), leaf.split_basis, source.split_basis, '')"
    success = sorted(AUTOMATIC_ALLOCATION_DISPLAY_BASES)
    bases = ",".join("'" + prefix + basis + "'" for prefix in ("", "equal_contract_then_code:", "remaining_contract_amount:") for basis in success)
    reviews = ",".join("'" + basis + "'" for basis in sorted(SOURCE_CONTRACT_REVIEW_BASES))
    def array(value):
        return f"case when jsonb_typeof({value})='array' then {value} else '[]'::jsonb end"
    lines = array("allocation->'contract_line_ids'")
    warning_flags = array("leaf.warning_flags")
    fields = ("amount_minor", "assumed_average", "basis", "code", "contract_id",
              "contract_line_ids", "project_id", "source_item_id")
    compact_lines = ("'[' || (select string_agg(item::text, ',' order by ordinal) "
                     f"from jsonb_array_elements({lines}) with ordinality entries(item,ordinal)) || ']'")
    parts = ["'[{'"]
    for index, field in enumerate(fields):
        parts.append("'" + ("," if index else "") + '"' + field + '":' + "'")
        parts.append(f"({compact_lines})" if field == "contract_line_ids" else f"(allocation->'{field}')::text")
    parts.append("'}]'")
    expected_publication = " || ".join(parts)
    return f"""case when {old} in ({reviews}) then (select case when
        not coalesce(leaf.is_user_modified,false)
        and coalesce(leaf.recognized_project_state,'') not in ('user','manual_override','ignored')
        and coalesce(leaf.recognized_cost_code_state,'') not in ('user','manual_override')
        and override.row_id is null
        and coalesce(manual.leaf_overrides_json::jsonb->>'attributed_contract','')=''
        and jsonb_typeof(leaf.warning_flags)='array'
        and not exists (select 1 from jsonb_array_elements_text({warning_flags}) flag
                        where starts_with(flag,'manual_contract_pending_restore:'))
        and jsonb_typeof(allocation)='object'
        and allocation->>'basis' in ({bases})
        and nullif(btrim(allocation->>'source_item_id'),'') is not null
        and jsonb_typeof(allocation->'source_item_id')='string'
        and allocation->>'source_item_id'=allocation#>>'{{source_work,source_item_id}}'
        and jsonb_typeof(allocation#>'{{source_work,source_item_id}}')='string'
        and jsonb_typeof(allocation#>'{{source_work,description}}')='string'
        and jsonb_typeof(allocation->'project_id')='string'
        and allocation->>'project_id'={project_group_sql()}
        and jsonb_typeof(allocation->'code')='string'
        and allocation->>'code'=leaf.recognized_cost_code
        and nullif(btrim(allocation->>'code'),'') is not null
        and jsonb_typeof(allocation->'amount_minor')='number'
        and allocation->>'amount_minor' ~ '^-?[0-9]+$'
        and allocation->'amount_minor'=to_jsonb(round(({split_amount_sql})::numeric*100))
        and nullif(btrim(allocation->>'contract_id'),'') is not null
        and jsonb_typeof(allocation->'contract_id')='string'
        and jsonb_typeof(allocation->'assumed_average')='boolean'
        and jsonb_array_length({lines})>0
        and not exists (select 1 from jsonb_array_elements({lines}) item
                        where jsonb_typeof(item)<>'string' or btrim(item#>>'{{}}')='')
        and (select count(distinct item) from jsonb_array_elements({lines}) item)=jsonb_array_length({lines})
        and attribution.allocations_json=({expected_publication})
        and ({effective_contract_ids_sql()})::jsonb=jsonb_build_array(allocation->>'contract_id')
      then allocation->>'basis' else {old} end
      from (select leaf.contract_allocation as allocation) display_basis)
      else {old} end"""


def _flow_recognized_description_sql() -> str:
    """Original subjects retain their form description. Only dictionary entries name standard codes."""
    return (
        "coalesce(case when leaf.recognized_cost_code_state='original' "
        "then leaf.recognized_cost_code_desc end, recognized_code_dictionary.description, '')"
    )


def _flow_query_cell_sql(
    key: str,
    *,
    split_amount_sql: str = "coalesce(leaf.split_amount, 0)",
    recognized_project_name_sql: str = "leaf.recognized_project_name",
) -> str:
    if key == "attributed_contract":
        raw = effective_contract_ids_sql()
        return (
            "coalesce((select string_agg(value, ' | ' order by ordinal) "
            f"from jsonb_array_elements_text(({raw})::jsonb) "
            "with ordinality as contracts(value, ordinal)), '')"
        )
    if key == "recognized_cost_code":
        source_display = _flow_query_cell_sql("sw_cost_code")
        return (
            "case when nullif(btrim(leaf.recognized_cost_code),'') is not null then "
            "concat_ws(' ', btrim(leaf.recognized_cost_code), "
            f"nullif(btrim({_flow_recognized_description_sql()}),'')) "
            "when leaf.recognized_cost_code_state in ('user','manual_override') then '' "
            f"else btrim({source_display}) end"
        )
    if key == "sw_cost_code":
        return (
            "coalesce(nullif(flow_code_dictionary.display, ''), "
            "coalesce(nullif(source.sw_cost_code, ''), source.desc_cost_code, ''))"
        )
    if key == "flow_detail":
        return (
            "concat_ws(E'\\n', "
            "nullif(source.desc_reason,''), "
            "nullif(source.desc_details,''), "
            "nullif(source.desc_project,''))"
        )
    if key == "flow_amount":
        return _flow_float_text_sql(_flow_amount_numeric_sql())
    if key == "split_amount":
        return _flow_float_text_sql(
            _flow_half_even_money_sql(f"({split_amount_sql})::numeric")
            + "::double precision"
        )
    if key == "include_in_dynamic":
        return _flow_effective_in_dynamic_value_sql()
    if key == "project_name":
        return flow_original_project_sql()
    if key == "recognized_project_name":
        return f"coalesce(({recognized_project_name_sql}), '')"
    if key == "split_basis":
        return _published_allocation_basis_sql(split_amount_sql=split_amount_sql)
    if key == "payer":
        return "coalesce(source.payer, '')"
    if key == "payee":
        return "coalesce(source.payee, '')"
    if key == "recognized_vendor_name":
        return leaf_override_sql("recognized_vendor_name", recognized_vendor_caption_sql())
    if key == "flow_type":
        return "coalesce(source.flow_type, '')"
    if key == "request_no":
        return "coalesce(source.request_no, '')"
    if key == "flow_status":
        return "coalesce(source.status, '')"
    if key == "attachment":
        count = "coalesce(nullif(substring(source.attachment_count from '[0-9]+'), '')::integer, 0)"
        return (
            f"case when {count}>0 then 'yes' "
            "when lower(coalesce(source.has_attachment,'')) in ('yes','y','是','有','true','1') "
            "or (coalesce(source.has_attachment,'')='' and coalesce(source.url,'')<>'') "
            "then 'yes' else 'no' end"
        )
    if key == "split_row_type":
        return (
            "case leaf.level when 0 then 'split.row_type.none' "
            "when 1 then 'split.row_type.flow' "
            "when 2 then 'split.row_type.project' "
            "when 3 then 'split.row_type.cost_code' "
            "else coalesce(source.split_row_type,'') end"
        )
    if key == "remark":
        return leaf_override_sql("remark", "coalesce(remark_override.value, source.remark, '')")
    if key == "adjustment_log":
        return "coalesce(adjustment.adjustment_log, '')"
    if key == "download_info":
        return "'0 / —'"
    raise InvalidReadModelCursor(f"flow query column is unsupported: {key}")


def _flow_effective_in_dynamic_value_sql() -> str:
    return leaf_override_sql("include_in_dynamic", f"case when {p1_effective_in_dynamic_sql()} then 'yes' else 'no' end")


def _flow_canonical_row_sql(
    recognized_project_sql: str = "scope.project_id",
    *,
    split_amount_sql: str = "coalesce(leaf.split_amount, 0)",
    recognized_project_name_sql: str = "leaf.recognized_project_name",
    materialize_values: bool = False,
) -> str:
    identity = {
        "row_key": "leaf.row_id",
        "source_key": "leaf.source_key",
        "record_key": "leaf.record_key",
        "row_id": "leaf.row_id",
        "record_id": "leaf.record_id::text",
        "parent_row_key": "coalesce(leaf.parent_row_id, '')",
        "level": "leaf.level::text",
        "sort_order": "leaf.sort_order::text",
        "is_group": "case when leaf.is_leaf then 'false' else 'true' end",
        "entity_type": "'split_row'",
        "entity_id": "leaf.row_id",
        "recognized_project_id": recognized_project_sql,
        # Existing clients hash the preserved source fields even when the
        # presentation shows the resolved leaf caption or an explicit clear.
        "recognized_project_name": (
            f"coalesce(nullif(({recognized_project_name_sql}), ''), "
            f"{_flow_query_cell_sql('project_name')})"
        ),
    }
    expressions = []
    values = []
    for field in FLOW_CANONICAL_CONTENT_FIELDS:
        expression = identity.get(field)
        if expression is None:
            expression = _flow_query_cell_sql(
                field,
                split_amount_sql=split_amount_sql,
                recognized_project_name_sql=recognized_project_name_sql,
            )
        value = f"coalesce(({expression})::text, '')"
        values.append(value)
        expressions.append(f"octet_length(convert_to({value}, 'UTF8'))::text || ':' || {value}")
    if materialize_values:
        # Evaluate expensive display/money expressions once per field. The
        # ordinality keeps the existing length-prefixed canonical byte order.
        expressions = ["(select string_agg(octet_length(convert_to(canonical.value,'UTF8'))::text "
            "|| ':' || canonical.value, '' order by canonical.position) "
            "from unnest(array[" + ",".join(values) + "]) with ordinality canonical(value,position))"]
    allocation = "coalesce(manual.leaf_overrides_json::jsonb->>'attributed_contract','')"
    expressions.append(f"case when {allocation}='' then '' else 'allocation_line_id:' || "
                       f"octet_length(convert_to({allocation},'UTF8'))::text || ':' || {allocation} end")
    return " || ".join(expressions)


def _flow_float_text_sql(numeric: str) -> str:
    return (
        "(case when ("
        + numeric
        + ") = trunc(("
        + numeric
        + ")) then trunc(("
        + numeric
        + "))::numeric::text || '.0' else ("
        + numeric
        + ")::text end)"
    )


def _flow_half_even_money_sql(numeric: str) -> str:
    scaled = f"(({numeric}) * 100::numeric)"
    truncated = f"trunc({scaled})"
    return (
        "(case when abs("
        + scaled
        + " - "
        + truncated
        + ") = 0.5::numeric and mod(abs("
        + truncated
        + "), 2::numeric) = 0::numeric then "
        + truncated
        + " / 100::numeric else round(("
        + numeric
        + "), 2) end)"
    )


def _flow_amount_numeric_sql() -> str:
    raw = (
        "regexp_replace(trim(coalesce(nullif(amount_override.value, ''), "
        "source.amount::text, '')), '[,$]', '', 'g')"
    )
    return (
        f"(case when ({raw}) ~ '{_FLOW_SQL_NUMBER_PATTERN}' "
        f"then ({raw})::double precision "
        f"when ({raw}) ~ '^\\([+-]?([0-9]+([.][0-9]*)?|[.][0-9]+)"
        "([eE][+-]?[0-9]+)?\\)$' "
        f"then -(trim(both '()' from ({raw})))::double precision "
        "else 0::double precision end)"
    )


def _flow_split_cent_value(value: Any) -> Decimal:
    """Use the same visible split precision for full and incremental footers."""
    return Decimal(str(value or "0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)


def _flow_amount_cent_value(value: Any) -> Decimal:
    """Return the cent value published for one canonical flow amount."""

    return Decimal(str(value or "0")).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )


def _flow_numeric_cell_sql(cell: str) -> str:
    return (
        f"case when ({cell}) ~ '{_FLOW_SQL_NUMBER_PATTERN}' "
        f"then ({cell})::double precision else null end"
    )


def _flow_text_condition_sql(cell: str, mode: str) -> str:
    if mode == "contains":
        return f"position(%s in lower({cell})) > 0"
    if mode == "not_contains":
        return f"position(%s in lower({cell})) = 0"
    if mode == "equals":
        return f"lower({cell}) = %s"
    if mode == "not_equals":
        return f"lower({cell}) <> %s"
    if mode == "starts_with":
        return f"lower({cell}) like %s || '%%'"
    if mode == "ends_with":
        return f"lower({cell}) like '%%' || %s"
    return "%s is not null"


def _apply_flow_query(
    rows: list[dict[str, Any]],
    query: Mapping[str, Any],
) -> list[dict[str, Any]]:
    ordered_rows = sorted(
        rows,
        key=lambda row: (
            _text(row.get("recognized_project_id")),
            _int(row.get("record_id")),
            _int(row.get("sort_order")),
            _text(row.get("row_id")),
            _text(row.get("source_key")),
        ),
    )
    filtered = [row for row in ordered_rows if _flow_query_matches(row, query)]

    for key, direction in reversed(list(query.get("sorts") or [])):
        filtered.sort(
            key=lambda row, key=key: _flow_query_sort_key(row, key),
            reverse=direction == "desc",
        )
    return filtered


def _flow_query_inventory_result(
    inventory: tuple[tuple[str, int, str, bool], ...],
    query: Mapping[str, Any],
    *,
    offset: int,
    page_size: int,
) -> tuple[int, tuple[str, ...], str, dict[str, float]]:
    """Evaluate a query without retaining a second full decoded inventory.

    The canonical inventory is already a compact tuple of serialized rows.
    Keeping a decoded dict for every FLOW row roughly doubled the widest
    organisation snapshot and allowed one filter/sort request to exhaust the
    production host.  This path decodes each row only while matching, retains
    compact sort metadata plus the inventory index, and hashes the selected
    canonical rows directly.
    """

    sorts = list(query.get("sorts") or [])
    matches: list[
        tuple[
            tuple[str, int, int, str, str],
            tuple[tuple[int, float, str], ...],
            int,
        ]
    ] = []
    split_total = Decimal()
    flow_total = Decimal()
    seen_flows: set[tuple[str, str]] = set()
    for index, entry in enumerate(inventory):
        row = _flow_query_inventory_row(entry)
        if not _flow_query_matches(row, query):
            continue
        matches.append(
            (
                (
                    _text(row.get("recognized_project_id")),
                    _int(row.get("record_id")),
                    _int(row.get("sort_order")),
                    _text(row.get("row_id")),
                    _text(row.get("source_key")),
                ),
                tuple(_flow_query_sort_key(row, str(key)) for key, _direction in sorts),
                index,
            )
        )
        is_leaf = row.get("is_leaf")
        if is_leaf is None:
            is_leaf = _text(row.get("is_group")).lower() not in {"1", "true", "yes"}
        if bool(is_leaf):
            split_total += _flow_split_cent_value(row.get("split_amount"))
        flow_identity = (_text(row.get("source_key")), _text(row.get("record_key")))
        if all(flow_identity) and flow_identity not in seen_flows:
            seen_flows.add(flow_identity)
            flow_total += _flow_amount_cent_value(row.get("flow_amount"))

    matches.sort(key=lambda match: match[0])
    for sort_index in reversed(range(len(sorts))):
        _key, direction = sorts[sort_index]
        matches.sort(
            key=lambda match, sort_index=sort_index: match[1][sort_index],
            reverse=direction == "desc",
        )

    digest = hashlib.sha256()
    for match in matches:
        digest.update(_flow_inventory_line(inventory[match[2]][2]))
    clean_offset = max(0, int(offset))
    clean_page_size = max(0, int(page_size))
    page = matches[clean_offset : clean_offset + clean_page_size]
    quantum = Decimal("0.01")
    footer_totals = {
        "flow_amount": float(flow_total.quantize(quantum, rounding=ROUND_HALF_EVEN)),
        "split_amount": float(split_total.quantize(quantum, rounding=ROUND_HALF_EVEN)),
    }
    return (
        len(matches),
        tuple(inventory[match[2]][0] for match in page),
        digest.hexdigest(),
        footer_totals,
    )


def _flow_query_inventory_row(entry: tuple[str, int, str, bool]) -> dict[str, Any]:
    row_id, record_id, serialized = entry[:3]
    values = _decode_flow_inventory_values(serialized)
    if not values:
        raise ReadModelUnavailable("flow query canonical inventory row is invalid")
    if len(entry) == 4 and not entry[3]:
        # Historical content digest carries the source caption for a blank recognition.
        values["recognized_project_name"] = ""
    row = {
        **values,
        "row_id": row_id,
        "record_id": record_id,
        "canonical_content_row": serialized,
    }
    return row


def _flow_query_matches(row: Mapping[str, Any], query: Mapping[str, Any]) -> bool:
    filters = dict(query.get("filters") or {})
    search = str(query.get("search") or "")
    search_cells = row.get("_flow_search_cells")
    if search and not isinstance(search_cells, tuple):
        search_cells = tuple(
            _normalize_flow_search(_flow_query_cell(row, key)) for key in _FLOW_QUERY_COLUMNS
        )
    if search and not any(search in value for value in search_cells):
        return False
    return not any(
        not _flow_filter_matches(_flow_query_cell(row, key), spec)
        for key, spec in filters.items()
    )


def _flow_query_sort_key(
    row: Mapping[str, Any],
    key: str,
) -> tuple[int, float, str]:
    value = _flow_query_cell(row, key)
    numeric = _flow_numeric_value(value)
    if numeric is None:
        return 1, 0.0, value.lower()
    return 0, numeric, "" if key in {"flow_amount", "split_amount"} else value.lower()


def _flow_query_cell(row: Mapping[str, Any], key: str) -> str:
    if key == "attributed_contract":
        value = row.get("attributed_contract")
        if value is None:
            value = row.get("contract_ids")
    elif key == "flow_detail":
        value = row.get("flow_detail")
        if value is None:
            value = row.get("desc_details")
    elif key in {
        "recognized_cost_code",
        "flow_amount",
        "split_amount",
        "include_in_dynamic",
        "project_name",
        "recognized_project_name",
        "split_basis",
    }:
        value = row.get(key)
    elif key in _FLOW_QUERY_COLUMN_SET:
        value = row.get(key)
    else:
        raise InvalidReadModelCursor(f"flow query column is unsupported: {key}")
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


def _normalize_flow_search(value: Any) -> str:
    return re.sub(
        r"[^a-z0-9\u4e00-\u9fff]+",
        "",
        str(value or "").lower(),
    )


def _flow_filter_matches(value: str, spec: Mapping[str, Any]) -> bool:
    selected_colors = spec.get("selected_colors")
    if selected_colors is not None and "" not in selected_colors:
        return False
    selected_values = spec.get("selected_values")
    if selected_values is not None and value not in selected_values:
        return False
    query1 = str(spec.get("text_query") or "")
    query2 = str(spec.get("text_query2") or "")
    if query1 or query2:
        result1 = _flow_text_condition(str(spec.get("text_mode") or "contains"), query1, value)
        result2 = _flow_text_condition(str(spec.get("text_mode2") or "contains"), query2, value)
        if query1 and query2:
            matched = result1 or result2 if spec.get("text_join") == "or" else result1 and result2
        else:
            matched = result1 if query1 else result2
        if not matched:
            return False
    num_min = spec.get("num_min")
    num_max = spec.get("num_max")
    if num_min is not None or num_max is not None:
        numeric = _flow_numeric_value(value)
        if numeric is None:
            return False
        if num_min is not None and numeric < float(num_min):
            return False
        if num_max is not None and numeric > float(num_max):
            return False
    return True


def _flow_numeric_value(value: str) -> float | None:
    """Mirror the authoritative PostgreSQL numeric-cell expression exactly."""

    if re.fullmatch(_FLOW_SQL_NUMBER_PATTERN, value) is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return numeric if math.isfinite(numeric) else None


def _flow_text_condition(mode: str, query: str, value: str) -> bool:
    if not query:
        return True
    query = query.lower()
    value = value.lower()
    if mode == "contains":
        return query in value
    if mode == "not_contains":
        return query not in value
    if mode == "equals":
        return value == query
    if mode == "not_equals":
        return value != query
    if mode == "starts_with":
        return value.startswith(query)
    if mode == "ends_with":
        return value.endswith(query)
    return True


def _flow_canonical_hash(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        dict(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _a8_scope_hash(read_model: str) -> str:
    return hashlib.sha256(_text(read_model).encode("utf-8")).hexdigest()[:16]


def _a8_component_revision(read_model: str, components: Mapping[str, int]) -> str:
    canonical = json.dumps([read_model, dict(components)], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def _encode_a8_cursor(
    *,
    projection_revision: str,
    scope_hash: str,
    key: tuple[str, ...],
) -> str:
    raw = json.dumps(
        [projection_revision, scope_hash, *key],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_a8_cursor(
    cursor: str,
    *,
    projection_revision: str,
    scope_hash: str,
    key_size: int = 2,
    contract_ledger: bool = False,
) -> tuple[str, ...] | None:
    clean = _text(cursor)
    if not clean:
        return None
    try:
        padded = clean + "=" * (-len(clean) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeError, binascii.Error, json.JSONDecodeError) as exc:
        raise InvalidReadModelCursor("A8 read-model cursor is invalid") from exc
    if (
        not isinstance(value, list)
        or len(value) != key_size + 2
        or _text(value[0]) != _text(projection_revision)
        or _text(value[1]) != scope_hash
    ):
        raise InvalidReadModelCursor("A8 read-model cursor does not match this revision or scope")
    if contract_ledger:
        project_id, contract_id = value[2:]
        if isinstance(project_id, str) and isinstance(contract_id, str) and contract_id.strip():
            return project_id, contract_id
    elif all(_text(item) for item in value[2:]):
        return tuple(_text(item) for item in value[2:])
    raise InvalidReadModelCursor("A8 read-model cursor does not match this revision or scope")


def _a8_canonical_hash(payload: Mapping[str, Any]) -> str:
    if isinstance(payload.get("rows"), list) and len(payload["rows"]) > 1000:
        from .analysis_projections import _large_projection_hash

        return _large_projection_hash(payload)
    canonical = json.dumps(
        dict(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _is_undefined_table(exc: Exception) -> bool:
    return exc.__class__.__name__ == "UndefinedTable" or getattr(exc, "sqlstate", "") == "42P01"


def _is_projection_schema_unavailable(exc: Exception) -> bool:
    return _is_undefined_table(exc) or getattr(exc, "sqlstate", "") == "42703"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _to_float(value: Any) -> float:
    text = _text(value).replace(",", "").replace("$", "")
    if not text:
        return 0.0
    neg = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    try:
        parsed = float(text)
    except (TypeError, ValueError):
        return 0.0
    return -parsed if neg else parsed


def _number_or_none(value: Any) -> float | None:
    if value in (None, ""):
        return None
    return _to_float(value)


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
