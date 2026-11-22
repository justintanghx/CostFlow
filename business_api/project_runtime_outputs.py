"""Persist the validated desktop contract in the existing project publication."""

from __future__ import annotations

import gzip
import zlib

from costflow.services.cloud_runtime import canonical_snapshot_content_hash
from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

from .project_grouping import project_directory_sql
from .read_models import ReadModelPending, ReadModelUnavailable
from .runtime_snapshot_cache import RuntimeSnapshotCache
from .runtime_snapshot_transfer import PAYLOAD_GZIP_KEY, encode_published_payload

MAX_PROJECT_RUNTIME_ROWS = 100_000


async def load_publication_terminal_jobs(cur, *, deferred=False):
    """Capture failure coverage once; never share it across publication transactions."""
    extra = ",job.job_type,job.source_batch_id,job.request_scope" if deferred else ""
    await cur.execute("select job.job_id,job.project_ids" + extra + ",coalesce(job.audit_id in ("
                      "select mutation.audit_id from business_mutations mutation where mutation.entity_type "
                      "in ('project_master','vendor_master','cost_code_dict')),false) as directory_change "
                      "from business_compute_jobs job where job_type='recalculate_project_rollups' "
                      "and status in ('dead','cancelled') order by job_id")
    from .dependency_scopes import projection_global_write

    return [(str(row["job_id"]), frozenset(row["project_ids"]),
             bool(row["directory_change"]) or (deferred and projection_global_write(row)))
            for row in await cur.fetchall()]


def publication_terminal_coverage(terminal_jobs, project_id, included_terminal_jobs=None):
    if included_terminal_jobs is not None:
        # Only the foreign directory dependency was refreshed. Keep prior
        # financial coverage; never acknowledge this project's failed costs.
        failed_jobs = sorted(set(included_terminal_jobs) | {
            job_id for job_id, projects, directory in terminal_jobs if projects and project_id not in projects and directory
        })
    else:
        failed_jobs = [job_id for job_id, projects, directory in terminal_jobs
                       if not projects or project_id in projects or directory]
    if len(failed_jobs) > 10000:
        raise ReadModelUnavailable("project publication has too many unresolved failed jobs")
    return failed_jobs


async def persist_terminal_coverage(cur, *, org_id, job_ids):
    """Reuse the existing PostgreSQL canonical set hash for financial proofs."""
    from psycopg.types.json import Jsonb

    ids = sorted(set(job_ids))
    if len(ids) > 10000 or any(not isinstance(item, str) or not item for item in ids):
        raise ReadModelUnavailable("project publication coverage is malformed")
    await cur.execute("insert into business_project_terminal_coverage(org_id,content_hash,job_ids) "
        "values(%s,encode(sha256(convert_to(%s::jsonb::text,'UTF8')),'hex'),%s) "
        "on conflict(org_id,content_hash) do nothing "
        "returning content_hash,job_ids", (org_id, Jsonb(ids), Jsonb(ids)))
    row = await cur.fetchone()
    if row is None:
        await cur.execute("select content_hash,job_ids from business_project_terminal_coverage where org_id=%s "
            "and content_hash=encode(sha256(convert_to(%s::jsonb::text,'UTF8')),'hex')", (org_id, Jsonb(ids)))
        row = await cur.fetchone()
    if row is None or row["job_ids"] != ids:
        raise ReadModelUnavailable("project publication coverage hash collision or corruption")
    return row["content_hash"]


def read_terminal_coverages(fetchall, *, org_id, hashes):
    """Read and verify each referenced set once within the caller's snapshot."""
    if not hashes:
        return {}
    rows = fetchall("select content_hash,job_ids,content_hash="
        "encode(sha256(convert_to(job_ids::text,'UTF8')),'hex') as valid "
        "from business_project_terminal_coverage where org_id=%s and content_hash=any(%s::text[])",
        (org_id, sorted(set(hashes))))
    result = {}
    for row in rows:
        ids = row["job_ids"]
        if (row["valid"] is not True or not isinstance(ids, list) or len(ids) > 10000
                or any(not isinstance(item, str) or not item for item in ids) or ids != sorted(set(ids))):
            raise ReadModelUnavailable("project publication coverage is corrupt")
        result[row["content_hash"]] = ids
    if set(result) != set(hashes):
        raise ReadModelUnavailable("project publication coverage reference is missing")
    return result


async def persist_project_facts(cur, *, org_id, project_id, revision, previous_revision,
                                 facts, digest, metadata, encoded, included_terminal_jobs=None, terminal_jobs=None,
                                 previous_content_hash=None):
    from psycopg.types.json import Jsonb

    if len(facts["leaves"]) > MAX_PROJECT_RUNTIME_ROWS:
        raise ReadModelUnavailable("project facts exceed their bounded leaf capacity")
    if terminal_jobs is None:
        terminal_jobs = await load_publication_terminal_jobs(cur)
    failed_jobs = publication_terminal_coverage(terminal_jobs, project_id, included_terminal_jobs)
    # Persist the publisher's canonical compressed body once. The manifest
    # remains queryable without expanding the facts or carrying a JSONB copy.
    await cur.execute("insert into business_project_terminal_coverage(org_id,content_hash,job_ids) "
                      "values(%s,encode(sha256(convert_to(%s::jsonb::text,'UTF8')),'hex'),%s) "
                      "on conflict(org_id,content_hash) do nothing",
                      (org_id, Jsonb(failed_jobs), Jsonb(failed_jobs)))
    await cur.execute("insert into business_project_runtime_snapshots"
                      "(org_id,project_id,revision,view_key,contract_version,payload,manifest,content_hash,terminal_coverage_hash,payload_gzip) "
                      "values(%s,%s,%s,'project_facts',%s,%s,%s,%s,encode(sha256(convert_to(%s::jsonb::text,'UTF8')),'hex'),%s)",
                      (org_id, project_id, revision, PRESENTATION_CONTRACT_VERSION,
                       None, Jsonb(metadata), digest, Jsonb(failed_jobs), encoded))
    await cur.execute("delete from business_project_runtime_snapshots where org_id=%s and project_id=%s "
                      "and not (revision=%s and content_hash=%s) "
                      "and not (revision=%s and (%s::text is null or content_hash=%s))",
                      (org_id, project_id, revision, digest, previous_revision, previous_content_hash, previous_content_hash))
    from .project_content_publication import persist_project_content_index

    await persist_project_content_index(cur, org_id=org_id, project_id=project_id,
                                        revision=revision, facts=facts, digest=digest)


def _published_rows(fetchall, *, org_id, project_ids, full=False, encoded=False, input_target=None):
    column = "snapshot.payload" if full else "snapshot.manifest"
    transfer = ",snapshot.payload_gzip" if encoded or full else ""
    selected_transfer = ",selected.payload_gzip" if encoded or full else ""
    if input_target is not None:
        if not isinstance(input_target, str) or len(input_target) != 64 or len(project_ids) != 1:
            raise ReadModelUnavailable("project input target is malformed")
        # The caller already verified the complete financial input seal in
        # this transaction. Bind the exact target here instead of reapplying
        # eager jobs' empty-projects-means-global presentation barrier.
        return fetchall(
            f"select head.project_id,{column} as payload{transfer},snapshot.content_hash,head.schema_version,"
            "false as pending,false as terminal_blocked from business_project_analysis_heads head "
            f"join {project_directory_sql()} project on project.org_id=head.org_id and project.project_id=head.project_id "
            "and coalesce(project.is_deleted,0)=0 "
            "join business_project_runtime_snapshots snapshot on snapshot.org_id=head.org_id "
            "and snapshot.project_id=head.project_id and snapshot.revision=head.revision and snapshot.content_hash=head.manifest#>>'{facts,content_hash}' "
            "where head.org_id=%s and head.project_id=any(%s::text[]) and snapshot.view_key=%s "
            "and snapshot.contract_version=%s and head.manifest->>'target_key'=%s order by head.project_id",
            (org_id, list(project_ids), "project_facts", PRESENTATION_CONTRACT_VERSION, input_target),
        )
    return fetchall(
        # Hundreds of projects share one terminal-job coverage array. Check
        # that array once per coverage identity, not once per project/job pair.
        # Active jobs and uncovered terminal jobs still block their exact scope.
        f"""with selected as materialized (
          select head.org_id,head.project_id,{column} as payload{transfer},
            snapshot.content_hash,head.schema_version,
            snapshot.terminal_coverage_hash,snapshot.included_terminal_jobs
          from business_project_analysis_heads head
          join {project_directory_sql()} project on project.org_id=head.org_id and project.project_id=head.project_id
            and coalesce(project.is_deleted,0)=0
          join business_project_runtime_snapshots snapshot on snapshot.org_id=head.org_id
            and snapshot.project_id=head.project_id and snapshot.revision=head.revision and snapshot.content_hash=head.manifest#>>'{{facts,content_hash}}'
          where head.org_id=%s and head.project_id=any(%s::text[])
            and snapshot.view_key=%s and snapshot.contract_version=%s
        ), jobs as materialized (
          select job.job_id,job.project_ids,job.status,
            job.audit_id in (select mutation.audit_id from business_mutations mutation
              where mutation.entity_type in ('project_master','vendor_master','cost_code_dict')) as global_dependency
          from business_compute_jobs job where job.job_type='recalculate_project_rollups'
            and job.status in ('queued','leased','running','failed','dead','cancelled')
        ), coverage_sets as materialized (
          select distinct org_id,terminal_coverage_hash,included_terminal_jobs from selected
        ), uncovered_terminal as materialized (
          select sets.org_id,sets.terminal_coverage_hash,sets.included_terminal_jobs,
            job.project_ids,job.global_dependency
          from coverage_sets sets
          left join business_project_terminal_coverage coverage on coverage.org_id=sets.org_id
            and coverage.content_hash=sets.terminal_coverage_hash
          cross join jobs job where job.status in ('dead','cancelled')
            and not (coalesce(coverage.job_ids,sets.included_terminal_jobs) ? job.job_id)
        ) select selected.project_id,selected.payload{selected_transfer},selected.content_hash,selected.schema_version,
          exists(select 1 from jobs job where job.status in ('queued','leased','running','failed')
            and (job.project_ids='[]'::jsonb or job.project_ids ? selected.project_id or job.global_dependency)) as pending,
          exists(select 1 from uncovered_terminal job where job.org_id=selected.org_id
             and job.terminal_coverage_hash is not distinct from selected.terminal_coverage_hash
             and job.included_terminal_jobs is not distinct from selected.included_terminal_jobs
             and (job.project_ids='[]'::jsonb or job.project_ids ? selected.project_id or job.global_dependency)) as terminal_blocked
        from selected order by selected.project_id""",
        (org_id, list(project_ids), "project_facts", PRESENTATION_CONTRACT_VERSION),
    )


def read_project_generations(fetchall, *, org_id, project_ids):
    """One metadata-only query guards every selected project, including cache hits."""
    from .project_analysis_outputs import SCHEMA_VERSION

    selected = tuple(sorted(set(project_ids)))
    if not selected:
        return ()
    # PostgreSQL collation may order mixed-case IDs differently from Python.
    # Compare and emit the same canonical order without weakening membership.
    rows = sorted(_published_rows(fetchall, org_id=org_id, project_ids=selected),
                  key=lambda row: row["project_id"])
    if any(row["terminal_blocked"] for row in rows):
        raise ReadModelUnavailable("project changes are awaiting publication; failed or cancelled jobs are unresolved")
    if tuple(row["project_id"] for row in rows) != selected or any(row["schema_version"] != SCHEMA_VERSION for row in rows):
        _raise_unpublished_scope(fetchall, org_id=org_id, project_ids=selected, rows=rows)
    if any(not isinstance(row["payload"], dict) or len(str(row["content_hash"])) != 64
           or not row["payload"].get("projection_revision") for row in rows):
        raise ReadModelUnavailable("project desktop manifest is malformed")
    if any(row["pending"] for row in rows):
        raise ReadModelPending("project changes are awaiting publication")
    return tuple((row["project_id"], str(row["content_hash"]), str(row["payload"]["projection_revision"])) for row in rows)


def _raise_unpublished_scope(fetchall, *, org_id, project_ids, rows):
    """Missing/stale heads are pending only with durable work for every gap."""
    from .project_analysis_outputs import SCHEMA_VERSION

    stale = [row for row in rows if row["schema_version"] != SCHEMA_VERSION]
    missing = sorted(set(project_ids) - {row["project_id"] for row in rows})
    if not stale and not missing:
        raise ReadModelUnavailable("project desktop scope is inconsistent")
    if any(not row["pending"] or row["terminal_blocked"] for row in stale):
        raise ReadModelUnavailable("project desktop snapshot is awaiting publication")
    if missing:
        # A missing head has no terminal-job coverage to acknowledge old errors.
        work = fetchall(f"""with jobs as materialized (
            select status,project_ids,audit_id in (select audit_id from business_mutations
              where entity_type in ('project_master','vendor_master','cost_code_dict')) as directory
            from business_compute_jobs where job_type='recalculate_project_rollups'
              and status in ('queued','leased','running','failed','dead','cancelled'))
          select project.project_id,
            exists(select 1 from jobs where status in ('queued','leased','running','failed')
              and (project_ids='[]'::jsonb or project_ids ? project.project_id or directory)) as pending,
            exists(select 1 from jobs where status in ('dead','cancelled')
              and (project_ids='[]'::jsonb or project_ids ? project.project_id or directory)) as blocked
          from {project_directory_sql()} project where org_id=%s and project_id=any(%s::text[])
            and coalesce(is_deleted,0)=0 order by project_id""", (org_id, missing))
        if len(work) != len(missing) or any(not row["pending"] or row["blocked"] for row in work):
            raise ReadModelUnavailable("project desktop snapshot is awaiting publication")
    raise ReadModelPending("project desktop snapshot is awaiting publication")


def read_project_runtime(fetchall, *, org_id, project_id, view_key, metadata_only=True, expected_hash="", encoded=False,
                         input_target=None):
    from costflow.services.project_fact_snapshot import materialize_project_view

    from .project_analysis_outputs import PROJECT_ANALYSIS_VIEWS, SCHEMA_VERSION

    if view_key != "project_facts" and view_key not in PROJECT_ANALYSIS_VIEWS:
        raise ReadModelUnavailable("unsupported project facts view")
    legacy_view = view_key != "project_facts"
    rows = _published_rows(fetchall, org_id=org_id, project_ids=(project_id,),
                           full=legacy_view or (not metadata_only and not encoded),
                           encoded=encoded and not metadata_only and not legacy_view, input_target=input_target)
    if any(row["terminal_blocked"] for row in rows):
        raise ReadModelUnavailable("project changes are awaiting publication; failed or cancelled jobs are unresolved")
    if len(rows) != 1 or rows[0]["schema_version"] != SCHEMA_VERSION:
        _raise_unpublished_scope(fetchall, org_id=org_id, project_ids=(project_id,), rows=rows)
    row = rows[0]
    if row["payload"] is None and (legacy_view or (not metadata_only and not encoded)):
        from costflow.services.project_facts import decode_project_facts

        try:
            row = {**row, "payload": decode_project_facts(gzip.decompress(row["payload_gzip"]),
                expected_hash=str(row["content_hash"]), expected_org_id=org_id, expected_project_id=project_id)[0]}
        except (KeyError, TypeError, ValueError, OSError, EOFError, zlib.error) as exc:
            raise ReadModelUnavailable("project stored facts are malformed") from exc
    if (not isinstance(row["payload"], dict) or len(str(row["content_hash"])) != 64
            or (not legacy_view and (metadata_only or encoded) and not row["payload"].get("projection_revision"))):
        raise ReadModelUnavailable("project desktop manifest is malformed")
    if row["pending"]:
        raise ReadModelPending("project changes are awaiting publication")
    payload, digest = row["payload"], str(row["content_hash"])
    if legacy_view:
        payload = materialize_project_view(payload, view_key, expected_hash=digest,
                                           expected_org_id=org_id, expected_project_id=project_id)
        payload.pop("source_authority", None)  # Legacy HTTP binds these server-built view bytes.
        digest = canonical_snapshot_content_hash(payload)
        if metadata_only:
            payload = RuntimeSnapshotCache._manifest((payload, digest, payload["projection_revision"], payload["generated_at"]))[0]
        elif encoded:
            payload = {**RuntimeSnapshotCache._manifest((payload, digest, payload["projection_revision"], payload["generated_at"]))[0],
                       PAYLOAD_GZIP_KEY: encode_published_payload(payload)}
    if expected_hash and digest != expected_hash:
        raise ReadModelUnavailable("project desktop generation changed during read; retry")
    if not isinstance(payload, dict) or len(digest) != 64:
        raise ReadModelUnavailable("project desktop manifest is malformed")
    if encoded and not metadata_only and not legacy_view:
        if not isinstance(row.get("payload_gzip"), bytes) or not row["payload_gzip"]:
            raise ReadModelUnavailable("project desktop transfer is awaiting publication")
        payload = {**payload, PAYLOAD_GZIP_KEY: row["payload_gzip"]}
    return payload, digest, str(payload.get("projection_revision") or payload.get("revision")), str(payload.get("generated_at") or (payload.get("presentation_context") or {}).get("native", {}).get("generated_at") or "")
