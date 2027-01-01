"""Financial input seals and demand-driven admission for project fact packets."""

from __future__ import annotations

import os
import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

from costflow.services.project_facts import ASSEMBLER_VERSION, SCHEMA_VERSION

from .change_events import canonical_content_hash
from .project_grouping import project_directory_sql
from .read_models import ProjectRuntimeRepairRequired, ReadModelPending, ReadModelUnavailable

DEFERRED_PUBLICATION_MODE = "deferred_v1"
MATERIALIZE_PROJECT_FACTS_JOB = "materialize_project_facts"
_ADMISSION_LOCK = 0x43465046
_MAX_PENDING = 16
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")

# Scoped to one HTTP request. AnyIO passes the context to the provider's
# worker threads; results from separate users/requests never share storage.
_REQUEST_GENERATIONS = ContextVar("costflow_financial_generations", default=None)


@contextmanager
def financial_generation_read_scope(*, enabled):
    token = _REQUEST_GENERATIONS.set({} if enabled else None)
    try:
        yield
    finally:
        _REQUEST_GENERATIONS.reset(token)


def financial_generation_snapshot(fetchall):
    """Only equal primary read-only snapshots with no time-dependent jobs can reuse a verification."""
    memo = _REQUEST_GENERATIONS.get()
    if memo is None:
        return None, None
    rows = fetchall("""select pg_current_snapshot()::text as snapshot,
          pg_postmaster_start_time() as server_start,inet_server_addr()::text as host,
          inet_server_port() as port,current_database() as database,current_user as role,
          current_schemas(true)::text as schemas
        where current_setting('transaction_read_only')='on'
          and current_setting('transaction_isolation')='repeatable read' and not pg_is_in_recovery()
          and not exists(select 1 from business_compute_jobs
            where job_type='recalculate_project_rollups' and status in ('queued','leased','running','failed'))""", ())
    if not rows:
        return None, None
    row = rows[0]
    return memo, tuple(row[key] for key in ("snapshot", "server_start", "host", "port", "database", "role", "schemas"))


def deferred_publication_enabled():
    mode = os.environ.get("BUSINESS_PROJECT_PUBLICATION_MODE", "eager")
    if mode not in {"eager", DEFERRED_PUBLICATION_MODE}:
        raise ValueError("BUSINESS_PROJECT_PUBLICATION_MODE must be eager or deferred_v1")
    return mode == DEFERRED_PUBLICATION_MODE


def publication_request_scope(job_type, scope):
    """Bind new financial work to server policy; never reinterpret queued work."""
    result = dict(scope or {})
    result.pop("publication_mode", None)
    if job_type == "recalculate_project_rollups" and deferred_publication_enabled():
        result["publication_mode"] = DEFERRED_PUBLICATION_MODE
    return result


def project_facts_target_key(*, org_id, project_id, input_hash, financial_output_revision, display_revision=0):
    if (not isinstance(input_hash, str) or not _DIGEST.fullmatch(input_hash)
            or isinstance(financial_output_revision, bool)
            or not str(financial_output_revision).isdigit() or int(financial_output_revision) <= 0
            or type(display_revision) is not int or display_revision < 0
            or not org_id or not project_id):
        raise ReadModelUnavailable("project fact target identity is malformed")
    identity = {
        "org_id": org_id, "project_id": project_id, "input_hash": input_hash,
        "financial_output_revision": int(financial_output_revision),
        "schema_version": SCHEMA_VERSION, "assembler_version": ASSEMBLER_VERSION,
    }
    if display_revision:
        identity["display_revision"] = display_revision
    return canonical_content_hash(identity)


def read_project_input_statuses(fetchall, *, org_id, project_ids, include_financial_values=True):
    """Read one sealed financial generation and batch-check its actual inputs.

    The caller must use one transaction snapshot, or hold the corresponding
    dependency guard. A financial seal never implies that fact bytes exist.
    """
    from .compute_projection_jobs import (
        _coalesced_dependency_sql,
        _compute_job_dependency_order_sql,
    )
    from .dependency_scopes import _GLOBAL_MUTATIONS
    from .project_publication_inputs import (
        _GLOBAL_FINANCIAL_REPAIR_SQL,
        project_input_proofs_are_current,
    )

    selected = tuple(sorted(set(project_ids)))
    if not selected:
        return {}
    # Generation guards need the financial identity, not the per-code amounts
    # and presentation notes. Preserve malformed values for the same rejection
    # path rather than disguising them as a valid compact object.
    def identity_values(body):
        return f"""case when jsonb_typeof({body})='object' then jsonb_build_object(
          'financial_output_revision',{body}->'financial_output_revision') else {body} end"""

    version_values = ("business_project_financial_display(version.values,presentation.values)"
                      if include_financial_values else identity_values("version.values"))
    legacy_values = "snapshot.values" if include_financial_values else identity_values("snapshot.values")
    # Projects sharing a coverage hash and terminal jobs sharing an affected
    # scope need only one coverage check per pair. Keep inline legacy proofs
    # and still resolve the global repair predicate for pending legacy jobs.
    rows = fetchall(f"""with latest as materialized (
        select output_revision,storage_schema from business_project_rollup_outputs
        order by output_revision desc limit 1
      ), jobs as materialized (
        select job.job_id,case when job.attempts>=job.max_attempts and
          (job.status in ('queued','failed') or
            (job.status in ('leased','running') and job.lease_expires_at<=clock_timestamp()))
          then 'dead' else job.status end as status,
          case when job.request_scope->'scope_version'='2'::jsonb
            and job.request_scope->'financial_scope_pending'='true'::jsonb
            then coalesce(job.request_scope->'comparison_project_ids','[]'::jsonb)
            else job.project_ids end as project_ids,job.audit_id in (
          select audit_id from business_mutations where entity_type in
          ('project_master','vendor_master','cost_code_dict')) as directory,
        (case when job.request_scope->'scope_version'='2'::jsonb
          then job.request_scope->>'scope_kind'='global'
          else ((case when job.status in ('queued','leased','running','failed')
            and job.request_scope->>'publication_mode'='deferred_v1'
            then ({_GLOBAL_FINANCIAL_REPAIR_SQL}) else false end)
          or coalesce(job.source_batch_id,'')<>''
          or job.request_scope->>'mutation_entity_type'=any(%s::text[])) end) as global_financial,
        (job.request_scope->'scope_version' is distinct from '2'::jsonb
          and coalesce(job.request_scope->'source_records','[]'::jsonb)='[]'::jsonb) as empty_scope_global,
        case when job.status in ('queued','leased','running','failed') then
        exists(select 1 from business_compute_jobs dependency
          where dependency.operation_id=job.operation_id
            and {_compute_job_dependency_order_sql('dependency.job_type')}
                < {_compute_job_dependency_order_sql('job.job_type')}
            and (dependency.status in ('dead','cancelled') or
              (dependency.attempts>=dependency.max_attempts and
                (dependency.status in ('queued','failed') or
                  (dependency.status in ('leased','running') and dependency.lease_expires_at<=clock_timestamp()))))
            and not {_coalesced_dependency_sql(require_success=False)}) else false end as dependency_failed
        from business_compute_jobs job where job.job_type='recalculate_project_rollups'
          and job.status in ('queued','leased','running','failed','dead','cancelled')
          and not {_coalesced_dependency_sql(require_success=False, dependency_alias='job')}
      ), pending_jobs as materialized (
        select project_ids,global_financial or (empty_scope_global and project_ids='[]'::jsonb)
          as global_financial,directory from jobs
        where status in ('queued','leased','running','failed') and not dependency_failed
      ), requested as materialized (
        select %s::text as org_id,%s::text[] as project_ids
      ), snapshots as materialized (
        select publication.org_id,publication.project_id,publication.output_revision,
          coalesce(seal.input_proof,version.input_proof) as input_proof,
          coalesce(publication.input_hash,version.input_hash) as input_hash,{version_values} as values
        from latest join business_project_financial_publications publication
          on latest.storage_schema='project_versions.v1' and publication.output_revision=latest.output_revision
        join requested on publication.org_id=requested.org_id and publication.project_id=any(requested.project_ids)
        join business_project_financial_versions version
          on version.org_id=publication.org_id and version.project_id=publication.project_id
          and version.financial_revision=publication.financial_revision
        left join business_project_financial_seals seal
          on seal.org_id=publication.org_id and seal.input_hash=publication.input_hash
        left join business_project_financial_presentations presentation
          on presentation.org_id=publication.org_id and presentation.content_hash=publication.presentation_hash
        union all
        select snapshot.org_id,snapshot.project_id,snapshot.output_revision,
          snapshot.input_proof,snapshot.input_hash,{legacy_values} as values
        from latest join business_project_rollup_snapshot_rows snapshot
          on latest.storage_schema is distinct from 'project_versions.v1'
          and snapshot.output_revision=latest.output_revision
        join requested on snapshot.org_id=requested.org_id and snapshot.project_id=any(requested.project_ids)
      ), snapshot_coverage as materialized (
        select org_id,project_id,input_proof->'publication'->>'terminal_coverage_hash' as content_hash
        from snapshots where input_proof->>'schema_version'='2'
      ), shared_terminal_ids as materialized (
        select shared.org_id,shared.content_hash,
          (select coalesce(jsonb_object_agg(shared_terminal.job_id,true)
             filter(where shared_terminal.job_id is not null),'{{}}'::jsonb)
           from jsonb_array_elements_text(shared.job_ids) shared_terminal(job_id)) as terminal_ids
        from business_project_terminal_coverage shared
        join (select distinct org_id,content_hash from snapshot_coverage) refs
          on refs.org_id=shared.org_id and refs.content_hash=shared.content_hash
      ), terminal_scopes as materialized (
        select case when global_financial or directory or (empty_scope_global and project_ids='[]'::jsonb)
          then null else project_ids end as project_ids,array_agg(job_id) as job_ids
        from jobs where status in ('dead','cancelled') and exists (
          select 1 from shared_terminal_ids coverage where not (coverage.terminal_ids ? jobs.job_id)
        ) group by 1
      ), uncovered_shared_projects as materialized (
        -- Check just the relevant scopes for each published project. Testing
        -- all historical jobs against every other project's proof is quadratic.
        select refs.org_id,refs.content_hash,refs.project_id
        from snapshot_coverage refs join shared_terminal_ids coverage using(org_id,content_hash)
        where exists (select 1 from terminal_scopes scope
          where (scope.project_ids is null or scope.project_ids ? refs.project_id)
            and not (coverage.terminal_ids ?& scope.job_ids))
      ), failed_dependency_jobs as materialized (
        select project_ids,global_financial,empty_scope_global,directory from jobs
        where status in ('queued','leased','running','failed') and dependency_failed
      ) select project.project_id,latest.output_revision,snapshot.values,
        snapshot.input_proof,snapshot.input_hash,
        coalesce(display.revision,0) as display_revision,
        exists(select 1 from pending_jobs
          where global_financial or project_ids ? project.project_id or directory) as pending,
        (exists(select 1 from failed_dependency_jobs
           where global_financial or directory or (empty_scope_global and project_ids='[]'::jsonb)
             or project_ids ? project.project_id)
         or case when reference.content_hash is not null then
           exists(select 1 from uncovered_shared_projects uncovered
             where uncovered.org_id=reference.org_id and uncovered.content_hash=reference.content_hash
               and uncovered.project_id=project.project_id)
         else exists(select 1 from (
             select project_ids,global_financial,empty_scope_global,directory from jobs
             where status in ('dead','cancelled') and not (coverage.terminal_ids ? job_id)
             offset 0
           ) uncovered where global_financial or directory or (empty_scope_global and project_ids='[]'::jsonb)
             or project_ids ? project.project_id)
         end) as blocked
      from {project_directory_sql()} project left join latest on true
      left join business_dependency_revisions display on display.org_id=project.org_id
        and display.scope_key='project-display:' || project.project_id
      left join snapshots snapshot
        on snapshot.org_id=project.org_id and snapshot.project_id=project.project_id
        and snapshot.output_revision=latest.output_revision
      left join (select scope.org_id,scope.project_id,scope.content_hash from snapshot_coverage scope
                 join business_project_terminal_coverage shared using (org_id,content_hash)) reference
        on reference.org_id=project.org_id and reference.project_id=project.project_id
      left join lateral (
        select case when snapshot.input_proof->>'schema_version'='2'
          then '{{}}'::jsonb
          else (select coalesce(jsonb_object_agg(terminal.job_id,true)
            filter(where terminal.job_id is not null),'{{}}'::jsonb)
            from jsonb_array_elements_text(case
              when jsonb_typeof(snapshot.input_proof->'publication'->'included_terminal_jobs')='array'
              then snapshot.input_proof->'publication'->'included_terminal_jobs'
              else '[]'::jsonb end) terminal(job_id)) end as terminal_ids
      ) coverage on true
      where project.org_id=%s and project.project_id=any(%s::text[])
        and coalesce(project.is_deleted,0)=0""",
        (org_id, org_id, sorted(_GLOBAL_MUTATIONS), org_id, list(selected), org_id, list(selected)))
    # Financial scope identity is independent of the database collation.
    rows = sorted(rows, key=lambda row: row["project_id"])
    if tuple(row["project_id"] for row in rows) != selected:
        raise ReadModelUnavailable("project financial scope is unavailable")
    from .project_runtime_outputs import read_terminal_coverages

    references = set()
    for row in rows:
        proof = row.get("input_proof")
        if isinstance(proof, dict) and proof.get("schema_version") == 2:
            publication = proof.get("publication")
            ref = publication.get("terminal_coverage_hash") if isinstance(publication, dict) else None
            if not isinstance(ref, str) or not _DIGEST.fullmatch(ref):
                raise ReadModelUnavailable("project financial coverage reference is malformed")
            references.add(ref)
    shared = read_terminal_coverages(fetchall, org_id=org_id, hashes=references)
    statuses, proofs = {}, {}
    for row in rows:
        project = row["project_id"]
        proof, digest = row.get("input_proof"), row.get("input_hash")
        values = row.get("values")
        state = "failed" if row["blocked"] else "pending" if row["pending"] else "unsealed"
        coverage = None
        if proof is not None or digest is not None:
            if (not isinstance(proof, dict) or type(proof.get("schema_version")) is not int or proof["schema_version"] not in (1, 2)
                    or proof.get("org_id") != org_id or proof.get("project_id") != project
                    or not isinstance(digest, str) or not _DIGEST.fullmatch(digest)
                    or canonical_content_hash(proof) != digest or not isinstance(values, dict)
                    or not isinstance(proof.get("publication"), dict)):
                raise ReadModelUnavailable("project financial input seal is malformed")
            coverage = (shared[proof["publication"]["terminal_coverage_hash"]] if proof["schema_version"] == 2
                        else proof["publication"].get("included_terminal_jobs"))
            # Shared v2 coverage was content- and shape-checked once per digest.
            # Legacy coverage belongs to this single seal and still needs its own check.
            if ((proof["schema_version"] == 1 and (
                    not isinstance(coverage, list) or len(coverage) > 10000
                    or any(not isinstance(job_id, str) or not job_id for job_id in coverage)
                    or coverage != sorted(set(coverage))))
                    or int(row.get("output_revision") or 0) <= 0):
                raise ReadModelUnavailable("project financial publication coverage is malformed")
            project_facts_target_key(org_id=org_id, project_id=project, input_hash=digest,
                                     financial_output_revision=values.get("financial_output_revision"))
            if state == "unsealed":
                state = "ready"
                proofs[project] = proof
        statuses[project] = {
            "state": state, "financial_revision": int(row.get("output_revision") or 0),
            "financial_values": values, "input_proof": proof, "input_hash": digest,
            "included_terminal_jobs": coverage,
            "display_revision": int(row.get("display_revision") or 0),
        }
    current = project_input_proofs_are_current(fetchall, org_id=org_id, proofs_by_project=proofs) if proofs else {}
    if set(current) != set(proofs):
        raise ReadModelUnavailable("project financial input verification is incomplete")
    for project, matches in current.items():
        if not matches:
            # No active durable financial job was found above. Do not pretend
            # this stale seal is progressing, or certify old financial values.
            statuses[project]["state"] = "unsealed"
    return statuses


def read_project_input_status(fetchall, *, org_id, project_id):
    return read_project_input_statuses(fetchall, org_id=org_id, project_ids=(project_id,))[project_id]


def require_ready_project_inputs(statuses):
    if any(status["state"] in {"failed", "unsealed"} for status in statuses.values()):
        print("CHECK-BLOCKED", [(r["state"], r["financial_revision"], r["display_revision"], bool(r["input_proof"])) for r in statuses.values()], flush=True)
        raise ReadModelUnavailable("project financial inputs require a complete successful publication")
    if any(status["state"] == "pending" for status in statuses.values()):
        raise ReadModelPending("project financial inputs are being published")
    if any(status["state"] != "ready" for status in statuses.values()):
        raise ReadModelUnavailable("project financial input state is invalid")


def target_for_status(*, org_id, project_id, status):
    require_ready_project_inputs({project_id: status})
    return project_facts_target_key(
        org_id=org_id, project_id=project_id, input_hash=status["input_hash"],
        financial_output_revision=status["financial_values"].get("financial_output_revision"),
        display_revision=status.get("display_revision", 0),
    )


def queue_project_facts(conn, *, org_id, project_id):
    """Admit one durable job per current target after authorized project reads.

    This transaction creates cache work only. Its narrow admission lock does
    not participate in business dependency locks or enclose packet assembly.
    """
    from psycopg.types.json import Jsonb

    with conn.transaction(), conn.cursor() as cur:
        cur.execute("select pg_advisory_xact_lock(%s)", (_ADMISSION_LOCK,))

        def fetchall(query, params):
            cur.execute(query, params)
            return list(cur.fetchall())

        status = read_project_input_status(fetchall, org_id=org_id, project_id=project_id)
        target = target_for_status(org_id=org_id, project_id=project_id, status=status)
        cur.execute("select manifest from business_project_analysis_heads where org_id=%s and project_id=%s",
                    (org_id, project_id))
        head = cur.fetchone()
        if head:
            from .project_analysis_outputs import _validated_manifest

            _validated_manifest(head["manifest"])
        if head and head["manifest"].get("target_key") == target:
            from .project_runtime_outputs import read_project_runtime

            if head["manifest"].get("input_hash") != status["input_hash"]:
                raise ReadModelUnavailable("project fact target disagrees with its financial input seal")
            read_project_runtime(fetchall, org_id=org_id, project_id=project_id,
                                 view_key="project_facts", metadata_only=True, input_target=target)
            return "ready"
        scope = {"org_id": org_id, "project_id": project_id, "target_key": target}
        cur.execute("select job_id,status,attempts,max_attempts,lease_expires_at>clock_timestamp() as live_lease "
                    "from business_compute_jobs where job_type=%s and request_scope @> %s "
                    "order by created_at desc,job_id desc limit 1", (MATERIALIZE_PROJECT_FACTS_JOB, Jsonb(scope)))
        existing = cur.fetchone()
        if existing:
            if ((existing["status"] in {"leased", "running"} and
                    (existing["live_lease"] or existing["attempts"] < existing["max_attempts"])) or
                    (existing["status"] in {"queued", "failed"} and existing["attempts"] < existing["max_attempts"])):
                return "pending"
            # A successful job without its head, or a dead/cancelled target,
            # needs explicit repair. Repeated GETs cannot hide failed work.
            raise ProjectRuntimeRepairRequired("project detail preparation failed; recalculate this project to retry "
                                               f"(job {existing['job_id']})")
        cur.execute("select count(*) as count from business_compute_jobs where job_type=%s "
                    "and request_scope->>'org_id'=%s and status in ('queued','leased','running','failed')",
                    (MATERIALIZE_PROJECT_FACTS_JOB, org_id))
        if int(cur.fetchone()["count"]) >= _MAX_PENDING:
            raise ReadModelUnavailable("project fact preparation capacity is currently full; retry")
        scope.update(publication_mode=DEFERRED_PUBLICATION_MODE,
                     financial_revision=status["financial_revision"], input_hash=status["input_hash"])
        job_id = uuid.uuid4().hex
        cur.execute("insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,entity_key,"
                    "operation,entity_type,entity_id,base_revision,revision,payload,impact) "
                    "values(%s,%s,%s,'system:project-facts',%s,'publish','project_facts',%s,0,0,%s,'{}'::jsonb)",
                    (job_id, job_id, job_id, "project-facts:" + project_id, project_id, Jsonb(scope)))
        cur.execute("insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,job_type,"
                    "cache_scopes,project_ids,status,request_scope,request_payload) "
                    "values(%s,%s,%s,%s,%s,%s,%s,'queued',%s,'{}'::jsonb)",
                    (job_id, job_id, job_id, job_id, MATERIALIZE_PROJECT_FACTS_JOB,
                     Jsonb(["project"]), Jsonb([project_id]), Jsonb(scope)))
    return "pending"
