"""Persist the validated desktop contract in the existing project publication."""

from __future__ import annotations

import asyncio

from costflow.services.cloud_runtime import canonical_snapshot_content_hash
from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

from .read_models import ReadModelUnavailable
from .runtime_snapshot_cache import RuntimeSnapshotCache
from .runtime_snapshot_transfer import PAYLOAD_GZIP_KEY, encode_published_payload

MAX_PROJECT_RUNTIME_ROWS = 100_000


async def publish_project_runtime(cur, *, org_id, project_id, revision, previous_revision, row_counts,
                                  included_terminal_jobs=None, source_coverage=None):
    from psycopg.types.json import Jsonb

    from .models import UserContext
    from .postgres_read_models import PostgresReadModelProvider
    from .project_analysis_outputs import PROJECT_ANALYSIS_VIEWS, _build_with_transaction_reader
    from .runtime_snapshot_builder import (
        _compact_runtime_payload,
        _runtime_complete_snapshot_payload,
    )

    if any(count > MAX_PROJECT_RUNTIME_ROWS for count in row_counts):
        raise ReadModelUnavailable("project desktop output exceeds its bounded row capacity")
    # Failed/cancelled jobs already visible during this generation cannot make a later
    # successful repair unreadable. Future failures are not covered by it.
    # Job creation timestamps are transaction-start times, not commit order.
    if included_terminal_jobs is None:
        await cur.execute("select job_id from business_compute_jobs job where job_type='recalculate_project_rollups' "
                          "and status in ('dead','cancelled') and (project_ids='[]'::jsonb or project_ids ? %s "
                          "or exists(select 1 from business_mutations mutation where mutation.audit_id=job.audit_id "
                          "and mutation.entity_type in ('project_master','vendor_master','cost_code_dict'))) order by job_id limit 10001",
                          (project_id,))
        failed_jobs = [str(row["job_id"]) for row in await cur.fetchall()]
    else:
        # Copying prior financial rows only advances candidates. It cannot
        # claim to have repaired a newer failed cost/budget publication.
        failed_jobs = list(included_terminal_jobs)
        # A scoped master edit in another project only invalidates this
        # project's shared dropdowns. Those have actually been rebuilt here.
        await cur.execute("select job_id from business_compute_jobs job where job_type='recalculate_project_rollups' "
                          "and status in ('dead','cancelled') and project_ids<>'[]'::jsonb and not (project_ids ? %s) "
                          "and exists(select 1 from business_mutations mutation where mutation.audit_id=job.audit_id "
                          "and mutation.entity_type in ('project_master','vendor_master','cost_code_dict')) "
                          "order by job_id limit 10001", (project_id,))
        failed_jobs = sorted(set(failed_jobs) | {str(row["job_id"]) for row in await cur.fetchall()})
    if len(failed_jobs) > 10000:
        raise ReadModelUnavailable("project publication has too many unresolved failed jobs")

    if source_coverage is None:
        source_coverage = await _build_with_transaction_reader(cur, lambda fetchall:
            PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall).source_projection_coverage())

    def build(fetchall, view):
        # The existing injected reader runs exclusively on the owning job
        # transaction. No new database connection or HTTP application is opened.
        provider = PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall,
                                            publication_source_coverage=source_coverage)
        payload = asyncio.run(_runtime_complete_snapshot_payload(
            provider, view_key=view, scope_key=project_id,
            user=UserContext(user_id="project-publication", org_id=org_id, role="super_admin"),
            project_ids=(project_id,), preferences={}, presentation_contract_version=PRESENTATION_CONTRACT_VERSION))
        if payload.get("state") not in {"ready", "verified_empty"}:
            raise ReadModelUnavailable("project desktop output is incomplete: " + ", ".join(payload.get("missing_requirements", ())))
        payload = _compact_runtime_payload(view, payload)
        digest = canonical_snapshot_content_hash(payload)
        snapshot = (payload, digest, str(payload["projection_revision"]), str(payload["generated_at"]))
        return snapshot, encode_published_payload(payload)

    # Keep only one normalized view in construction memory at a time.
    for view in sorted(PROJECT_ANALYSIS_VIEWS):
        snapshot, encoded = await _build_with_transaction_reader(cur, lambda fetchall, view=view: build(fetchall, view))
        metadata = RuntimeSnapshotCache._manifest(snapshot)[0]
        await cur.execute("insert into business_project_runtime_snapshots"
                          "(org_id,project_id,revision,view_key,contract_version,payload,manifest,content_hash,included_terminal_jobs,payload_gzip) "
                          "values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                          (org_id, project_id, revision, view, PRESENTATION_CONTRACT_VERSION,
                           Jsonb(snapshot[0]), Jsonb(metadata), snapshot[1], Jsonb(failed_jobs), encoded))
        del snapshot, encoded
    await cur.execute("delete from business_project_runtime_snapshots where org_id=%s and project_id=%s "
                      "and revision<>all(%s::bigint[])", (org_id, project_id, [revision, previous_revision]))


def read_project_runtime(fetchall, *, org_id, project_id, view_key, metadata_only=True, expected_hash="", encoded=False):
    from .project_analysis_outputs import SCHEMA_VERSION

    column = "snapshot.manifest" if metadata_only or encoded else "snapshot.payload"
    transfer = ",snapshot.payload_gzip" if encoded and not metadata_only else ""
    rows = fetchall(
        f"""select {column} as payload{transfer},snapshot.content_hash,head.schema_version,
        exists(select 1 from business_compute_jobs job
          where job.job_type='recalculate_project_rollups'
            and job.status in ('queued','leased','running','failed','dead','cancelled')
            and (job.status in ('queued','leased','running','failed')
              or (job.status in ('dead','cancelled') and not (snapshot.included_terminal_jobs ? job.job_id)))
            and (job.project_ids='[]'::jsonb or job.project_ids ? head.project_id
              or exists(select 1 from business_mutations mutation where mutation.audit_id=job.audit_id
                and mutation.entity_type in ('project_master','vendor_master','cost_code_dict')))) as pending
        from business_project_analysis_heads head
        join cloud_project_master project on project.org_id=head.org_id and project.project_id=head.project_id
          and coalesce(project.is_deleted,0)=0
        join business_project_runtime_snapshots snapshot on snapshot.org_id=head.org_id
          and snapshot.project_id=head.project_id and snapshot.revision=head.revision
        where head.org_id=%s and head.project_id=%s and snapshot.view_key=%s and snapshot.contract_version=%s""",
        (org_id, project_id, view_key, PRESENTATION_CONTRACT_VERSION),
    )
    if len(rows) != 1 or rows[0]["schema_version"] != SCHEMA_VERSION:
        raise ReadModelUnavailable("project desktop snapshot is awaiting publication")
    row = rows[0]
    if row["pending"]:
        raise ReadModelUnavailable("project changes are awaiting publication")
    payload, digest = row["payload"], str(row["content_hash"])
    if expected_hash and digest != expected_hash:
        raise ReadModelUnavailable("project desktop generation changed during read; retry")
    if not isinstance(payload, dict) or len(digest) != 64:
        raise ReadModelUnavailable("project desktop manifest is malformed")
    if encoded and not metadata_only:
        if not isinstance(row.get("payload_gzip"), bytes) or not row["payload_gzip"]:
            raise ReadModelUnavailable("project desktop transfer is awaiting publication")
        payload = {**payload, PAYLOAD_GZIP_KEY: row["payload_gzip"]}
    return payload, digest, str(payload["projection_revision"]), str(payload["generated_at"])
