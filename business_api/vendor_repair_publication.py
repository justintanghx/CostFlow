"""Recover financial outputs left behind by a failed supplier bootstrap."""

from __future__ import annotations

from dataclasses import dataclass

from .change_events import canonical_content_hash
from .read_models import ReadModelUnavailable

# Keep the planner and writer on the same durable prerequisite. An ordinary
# failed project job can never qualify as an unexecuted dependency here.
_CHILDREN = """
    select child.project_ids->>0 as project_id,child.job_id
    from business_compute_jobs child
    join business_compute_jobs vendor on vendor.operation_id=child.operation_id
      and vendor.job_type='rebuild_vendor_resolution' and vendor.status='dead'
      and vendor.request_scope->'recognition_policy_upgrade'='true'::jsonb
      and vendor.last_error='recognition policy upgrade requires one recoverable previous policy'
    join business_mutations original on original.audit_id=vendor.audit_id
      and original.entity_type='compute_projection' and original.operation='bootstrap'
    join business_compute_jobs repair on repair.job_id=%s and repair.status='succeeded'
      and repair.job_type='recalculate_project_rollups'
      and repair.request_scope->'vendor_input_repair'='true'::jsonb
      and repair.request_scope->'financial_scope_pending'='false'::jsonb
      and repair.finished_at>=vendor.finished_at
    join business_mutations completed on completed.audit_id=repair.audit_id
      and completed.entity_type='compute_projection' and completed.operation='bootstrap'
    where child.operation_id=%s and child.audit_id=vendor.audit_id
      and child.job_type='recalculate_project_rollups' and child.attempts=0
      and child.status='dead' and child.last_error='upstream compute dependency did not succeed'
      and child.output_revision is null and child.request_scope->>'scope_kind'='projects'
      and child.request_scope->'bootstrap'='true'::jsonb and jsonb_array_length(child.project_ids)=1
      and child.project_ids=child.request_scope->'write_project_ids'
      and child.project_ids=child.request_scope->'comparison_project_ids'
"""


async def publication_recovery_scopes(cur, original, statuses):
    """Calculate changed inputs, carry the prior amounts only for unchanged inputs."""
    from .project_analysis_outputs import _build_with_transaction_reader
    from .project_publication_inputs import project_input_proofs_are_current
    from .project_runtime_outputs import (
        load_publication_terminal_jobs,
        publication_terminal_coverage,
    )

    await cur.execute(
        """select repair.job_id,repair.project_ids from business_compute_jobs repair
        join business_compute_jobs vendor on vendor.operation_id=%s and vendor.job_type='rebuild_vendor_resolution'
          and vendor.status='dead' and vendor.last_error='recognition policy upgrade requires one recoverable previous policy'
        where repair.job_type='recalculate_project_rollups' and repair.status='succeeded'
          and repair.request_scope->'vendor_input_repair'='true'::jsonb and repair.finished_at>=vendor.finished_at
        order by repair.finished_at limit 1""",
        (original,),
    )
    repair = await cur.fetchone()
    if not repair:
        return None
    target = canonical_content_hash(
        {"failed_supplier_bootstrap": original, "completed_repair": repair["job_id"]}
    )
    await cur.execute(
        "select 1 from business_mutations where idempotency_key=%s",
        ("projection-bootstrap-" + target,),
    )
    if await cur.fetchone():
        return target, []
    await cur.execute(_CHILDREN, (repair["job_id"], original))
    children = {row["project_id"]: row["job_id"] for row in await cur.fetchall()}
    selected = {
        p: r for p, r in statuses.items() if p in children and r["state"] in {"failed", "unsealed"}
    }
    if not selected:
        return None
    proofs = {p: r["input_proof"] for p, r in selected.items() if r["input_proof"]}
    current = await _build_with_transaction_reader(
        cur,
        lambda fetch: project_input_proofs_are_current(
            fetch, org_id="local", proofs_by_project=proofs
        ),
    )
    terminals = await load_publication_terminal_jobs(cur, deferred=True)
    await cur.execute(
        """select job_id from business_compute_jobs where status='dead'
        and job_type='recalculate_project_rollups' and source_batch_id<>'' and request_scope->>'scope_kind'='records'
        and finished_at <= (select finished_at from business_compute_jobs where job_id=%s)
        and last_error ~ '^project financial inputs require complete source coverage: vendor[.]current_rows=[1-9][0-9]*$'""",
        (repair["job_id"],),
    )
    missing_suppliers = {row["job_id"] for row in await cur.fetchall()}
    calculate, carry = [], []
    for project, row in sorted(selected.items()):
        covered = set(row["included_terminal_jobs"] or ())
        uncovered = set(publication_terminal_coverage(terminals, project)) - covered
        if children[project] not in uncovered:
            continue
        # An unrelated failure must keep its normal recovery path. A missing
        # first publication needs a real calculation, including current coverage.
        if row["input_proof"] and uncovered - {children[project]} - missing_suppliers:
            continue
        unchanged = (
            row["input_proof"]
            and row["input_proof"]["schema_version"] == 2
            and current.get(project)
            and project not in repair["project_ids"]
            and uncovered == {children[project]}
        )
        (carry if unchanged else calculate).append(project)
    scopes = []
    for projects, width, proof_only in ((calculate, 8, False), (carry, 32, True)):
        for offset in range(0, len(projects), width):
            group = projects[offset : offset + width]
            scope = {
                "scope_version": 2,
                "scope_kind": "projects",
                "write_project_ids": group,
                "comparison_project_ids": group,
                "supplier_recovery_job": repair["job_id"],
                "failed_supplier_operation": original,
            }
            if proof_only:
                scope["unchanged_supplier_inputs"] = {p: selected[p]["input_hash"] for p in group}
            scopes.append(scope)
    return target, scopes


@dataclass(frozen=True)
class UnchangedSupplierInputs:
    snapshot: object
    proofs: dict
    coverage: dict


async def verified_skipped_financial_jobs(cur):
    """Share one receipt for the never-started children of each verified supplier operation.

    Each child refers to a single immutable project. A financial publication can
    record having considered the same set for every project. Failed calculations
    that actually ran stay in the normal, project-specific coverage.
    """
    await cur.execute("""select v.request_scope->>'supplier_recovery_job' as repair,
            v.request_scope->>'failed_supplier_operation' as original
        from business_compute_jobs v join business_vendor_resolution_outputs o using(job_id,output_revision)
        where v.job_type='rebuild_vendor_resolution' and v.status='succeeded' and v.cancel_requested_at is null
          and v.request_scope->'supplier_coverage_check'='true'::jsonb""")
    checks = await cur.fetchall()
    ids = set()
    for check in checks:
        await cur.execute(_CHILDREN, (check["repair"], check["original"]))
        ids.update(row["job_id"] for row in await cur.fetchall())
    return ids


async def prepare_unchanged_inputs(cur, job, snapshot):
    from .deferred_project_publication import read_project_input_statuses
    from .project_analysis_outputs import (
        _build_with_transaction_reader,
        _serialized_preparation_bytes,
    )
    from .project_facts_publication import MAX_PREPARED_BYTES
    from .project_publication_inputs import project_input_proofs_are_current

    scope = job["request_scope"]
    expected = scope["unchanged_supplier_inputs"]
    projects = list(snapshot.financial_project_ids)
    recovery = canonical_content_hash(
        {
            "failed_supplier_bootstrap": scope["failed_supplier_operation"],
            "completed_repair": scope["supplier_recovery_job"],
        }
    )
    if job.get("operation_id") != "projection-bootstrap-" + recovery:
        raise ReadModelUnavailable(
            "unchanged supplier publication has no matching recovery operation"
        )
    if (
        snapshot.scope.global_write
        or not projects
        or set(expected) != set(projects)
        or set(snapshot.financial_baseline) != set(projects)
    ):
        raise ReadModelUnavailable("unchanged supplier publication scope is invalid")
    await cur.execute(
        _CHILDREN
        + """ and child.project_ids->>0=any(%s::text[])
            and not (repair.project_ids ? (child.project_ids->>0))""",
        (scope["supplier_recovery_job"], scope["failed_supplier_operation"], projects),
    )
    children = {row["project_id"]: row["job_id"] for row in await cur.fetchall()}
    if set(children) != set(projects):
        raise ReadModelUnavailable("supplier publication has no verified unexecuted predecessor")

    skipped = await verified_skipped_financial_jobs(cur)
    if not set(children.values()) <= skipped:
        raise ReadModelUnavailable("supplier publication has no completed coverage check")

    def verify(fetch):
        rows = read_project_input_statuses(
            fetch, org_id="local", project_ids=projects, include_financial_values=False
        )
        proofs, coverage = {}, {}
        for p, row in rows.items():
            if (
                row["input_hash"] != expected[p]
                or row["input_hash"] != snapshot.financial_baseline[p]["input_hash"]
                or not row["input_proof"]
                or row["input_proof"]["schema_version"] != 2
            ):
                raise ReadModelUnavailable("supplier publication financial baseline changed")
            proofs[p] = row["input_proof"]
            coverage[p] = tuple(sorted(set(row["included_terminal_jobs"]) | skipped))
        current = project_input_proofs_are_current(fetch, org_id="local", proofs_by_project=proofs)
        if set(current) != set(projects) or not all(current.values()):
            raise ReadModelUnavailable("supplier publication inputs require recalculation")
        if (
            _serialized_preparation_bytes([proofs, coverage, snapshot.retained_inputs()])
            > MAX_PREPARED_BYTES
        ):
            raise ReadModelUnavailable("supplier publication exceeds the bounded preparation size")
        return proofs, coverage

    proofs, coverage = await _build_with_transaction_reader(cur, verify)
    return UnchangedSupplierInputs(snapshot, proofs, coverage)


async def publish_unchanged_inputs(cur, job, prepared):
    from .project_facts_publication import MAX_PREPARED_BYTES

    # The runner has already reacquired the precise dependency guard and checked
    # the immutable financial baseline. Add only the never-started predecessor,
    # never a newer failure, and preserve every financial and presentation value.
    from .project_publication_inputs import capture_project_input_proofs
    from .project_rollup_jobs import PreparedProjectRollup, publish_prepared_project_rollup
    from .project_runtime_outputs import persist_terminal_coverage

    inputs = await capture_project_input_proofs(
        cur,
        org_id="local",
        project_ids=sorted(prepared.proofs),
        guard=job["_dependency_guard"],
        snapshot=prepared.snapshot,
        include_hash=False,
        financial_only=True,
    )
    refs = {}
    seals = {}
    for project, old in prepared.proofs.items():
        ids = prepared.coverage[project]
        if ids not in refs:
            refs[ids] = await persist_terminal_coverage(cur, org_id="local", job_ids=ids)
        ref = refs[ids]
        proof = {
            **inputs[project]["proof"],
            "schema_version": 2,
            "publication": {**old["publication"], "terminal_coverage_hash": ref},
        }
        seals[project] = {"proof": proof, "hash": canonical_content_hash(proof)}
    values = {p: r["values"] for p, r in prepared.snapshot.financial_baseline.items()}
    return await publish_prepared_project_rollup(
        cur,
        job,
        PreparedProjectRollup(tuple(sorted(values)), values, financial_changed=False),
        input_proofs_by_project=seals,
        previous_values_by_project=values,
        seal_page_bytes=MAX_PREPARED_BYTES,
    )


async def verify_repaired_supplier_coverage(cur, job, guard):
    """Publish an organization coverage receipt without rewriting any supplier rows."""
    from .dependency_scopes import validate_projection_scope
    from .recovery_inputs import recovery_target
    from .vendor_supplier_jobs import (
        VENDOR_RECOGNITION_SCHEMA_VERSION,
        VENDOR_RESOLUTION_COVERAGE_SQL,
        VendorResolutionResult,
        _persist_vendor_resolution_output,
        _require_current_vendor_repair_flow,
        validate_vendor_resolution_coverage,
    )

    req = job["request_scope"]
    original = req.get("failed_supplier_operation")
    repair = req.get("supplier_recovery_job")
    expected = canonical_content_hash(
        {"failed_supplier_bootstrap": original, "completed_repair": repair}
    )
    if (
        not guard.scope.global_write
        or job["operation_id"] != "projection-bootstrap-" + expected
        or original != "projection-bootstrap-" + await recovery_target(cur)
        or job.get("source_batch_id")
        or job.get("source_key")
        or job.get("project_ids")
        or "source_records" in req
    ):
        raise ReadModelUnavailable("supplier coverage verification inputs changed")
    await cur.execute(_CHILDREN + " limit 1", (repair, original))
    if not await cur.fetchone():
        raise ReadModelUnavailable("supplier coverage has no repaired policy predecessor")
    await _require_current_vendor_repair_flow(cur, job)
    await cur.execute(VENDOR_RESOLUTION_COVERAGE_SQL, ("local",))
    observed = await cur.fetchone()
    counts = validate_vendor_resolution_coverage(observed)
    if int(observed["extra_resolution_count"]) != 0:
        raise ReadModelUnavailable("supplier coverage contains extra rows")
    await cur.execute(
        """with origins as materialized (
        select distinct output_revision from business_vendor_resolution_rows where org_id='local'
      ), writers as materialized (
        select origin.output_revision,producer.job_id,producer.status,producer.cancel_requested_at,producer.created_at
        from origins origin left join business_vendor_resolution_outputs o using(output_revision)
        left join business_compute_jobs producer on producer.job_id=o.job_id and producer.job_type='rebuild_vendor_resolution'
      ) select not exists(select 1 from writers where job_id is null or status not in ('succeeded','done')
          or cancel_requested_at is not null) as origins_succeeded,
        not exists(select 1 from business_vendor_resolution_rows where org_id='local'
          and recognition_schema_version is distinct from %s) as policy_current,
        not exists(select 1 from business_compute_jobs conflicting
          where conflicting.job_type='rebuild_vendor_resolution' and conflicting.job_id<>%s
            and conflicting.operation_id<>%s and (conflicting.status not in ('succeeded','done')
              or conflicting.cancel_requested_at is not null)
            and conflicting.created_at >= (select min(created_at) from writers)) as no_other_failure,
        coalesce((select max(flow_output_revision) from business_vendor_resolution_rows where org_id='local'),0) as flow""",
        (VENDOR_RECOGNITION_SCHEMA_VERSION, job["job_id"], original),
    )
    result = await cur.fetchone()
    if not all(result[k] for k in ("origins_succeeded", "policy_current", "no_other_failure")):
        raise ReadModelUnavailable(
            "supplier coverage has incomplete or conflicting originating work"
        )
    await cur.execute(
        """select head.revision from business_projection_revisions head
        join business_vendor_resolution_outputs o on o.output_revision=head.revision
        join business_compute_jobs v on v.job_id=o.job_id and v.status='succeeded'
        join business_compute_jobs r on r.operation_id=v.operation_id and r.job_id=%s
        where head.projection_key='vendor_resolution' and v.request_scope->'vendor_input_repair'='true'::jsonb
        for update of head""",
        (repair,),
    )
    head = await cur.fetchone()
    if not head:
        raise ReadModelUnavailable("current vendor output no longer belongs to the verified repair")
    await validate_projection_scope(cur, guard)
    revision = int(head["revision"]) + 1
    n = counts["active_identity_count"]
    await _persist_vendor_resolution_output(
        cur,
        output_revision=revision,
        job_id=job["job_id"],
        source_key="",
        source_batch_id="",
        row_count=n,
        flow_output_revision=result["flow"],
    )
    return VendorResolutionResult(revision, n, result["flow"])


async def queue_coverage_check(cur, *, audit_id, operation_id, diagnostics_id, predecessor):
    from .file_imports import _queue_jobs
    from .impact import ImpactGraph

    base = ImpactGraph().resolve("upsert", "vendor_master")
    for kind, scope in (
        (
            "rebuild_vendor_resolution",
            {
                "scope_version": 2,
                "scope_kind": "global",
                "global_reason": "bootstrap",
                "write_project_ids": [],
                "comparison_project_ids": [],
                "supplier_coverage_check": True,
                "supplier_recovery_job": predecessor["supplier_recovery_job"],
                "failed_supplier_operation": predecessor["failed_supplier_operation"],
            },
        ),
        (
            "recalculate_supplier_rollups",
            {
                "scope_version": 2,
                "scope_kind": "records",
                "source_records": [],
                "write_project_ids": [],
                "comparison_project_ids": [],
            },
        ),
    ):
        await _queue_jobs(
            cur,
            base.model_copy(update={"compute_jobs": [kind]}),
            audit_id=audit_id,
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
            source_detail="verify repaired supplier coverage",
            rows_imported=0,
            rows_skipped=0,
            request_scope=scope,
        )
