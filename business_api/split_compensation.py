"""Exact record compensation and one bound successor of an unconsumed native batch.

The existing mutation, job, FLOW handler and dependency fences own persistence.
This is deliberately not a general job retry or source refresh interface.
"""

from .change_events import canonical_content_hash
from .dependency_scopes import lock_source_import_inputs, projection_write_projects
from .flow_leaf_projection import source_record_scope
from .recovery_inputs import capture_recovery_inputs
from .repository import MutationRejected
from .source_identity import record_id_for_key

_DOWNSTREAM = ("rebuild_vendor_resolution", "recalculate_supplier_rollups",
               "recalculate_contract_rollups", "recalculate_project_rollups")


def _conflict(message):
    return MutationRejected(409, "split_compensation_conflict", message)


def _native_global_repair(job):
    """Only the native import's exact global fence, not arbitrary global jobs."""
    scope = job.get("request_scope") or {}
    if (scope.get("scope_version") != 2 or scope.get("scope_kind") != "global"
            or scope.get("global_reason") != "explicit_repair"
            or scope.get("source_contract_rebuild") is not True
            or job.get("project_ids") != []
            or scope.get("comparison_project_ids") != []):
        return False
    try:
        return projection_write_projects(job) == ()
    except ValueError:
        return False


async def authorize_split_compensation(cur, user):
    from .edit_history_mutations import TransactionPermissions
    from .permissions import ACTION_IMPORT_SOURCE_DATA, check_business_permission

    if (user.org_id != "local" or user.role not in {"admin", "super_admin"}
            or not user.user_id or user.user_id == "local" or user.force_password_change):
        raise MutationRejected(403, "split_compensation_denied", "organization administrator required")
    decision = await check_business_permission(TransactionPermissions(cur, user.org_id), user,
        action=ACTION_IMPORT_SOURCE_DATA, project_ids=[])
    if not decision.allowed:
        raise MutationRejected(403, "split_compensation_denied", decision.reason)


async def _target(cur, *, target, revision, records, owner):
    await cur.execute("""/* split_compensation_target */
        select job.*,mutation.user_id as owner_user_id,
          output.source_key as output_source_key,output.source_batch_id as output_source_batch_id
        from business_compute_jobs job
        join business_mutations mutation on mutation.audit_id=job.audit_id
        left join business_flow_projection_outputs output on output.output_revision=job.output_revision
        where job.job_id=%s for update of job""", (target,))
    old = await cur.fetchone()
    if (not old or old["job_type"] != "rebuild_split_rows" or old["status"] != "succeeded"
            or old["cancel_requested_at"] is not None or old["output_revision"] != revision
            or old["owner_user_id"] != owner or not old["operation_id"]
            or old["output_source_key"] != old["source_key"]
            or old["output_source_batch_id"] != old["source_batch_id"]):
        raise _conflict("completed split job, owner or output evidence differs")
    scope = old.get("request_scope") or {}
    if "source_schedule_import" in scope:
        raise _conflict("scheduled split work requires its original authorized run")
    # Empty/deleted siblings need not be republished to repair an active record.
    if (scope.get("scope_version") != 2
            or scope.get("scope_kind") != "records" and not _native_global_repair(old)
            or scope.get("source_contract_rebuild") is not True
            or not records or not set(records) <= set(source_record_scope(dict(old)) or ())):
        raise _conflict("compensation records must belong to the original native record batch")
    return old


async def _predecessor(cur, proof, records, owner):
    predecessor_id = proof.get("predecessor_job_id")
    revision = proof.get("expected_predecessor_output_revision")
    if predecessor_id is None and revision is None:
        return None
    if (not predecessor_id or predecessor_id == proof["compensates_job_id"]
            or type(revision) is not int or revision <= proof["expected_output_revision"]):
        raise _conflict("successor predecessor identity or output revision differs")
    predecessor = await _target(cur, target=predecessor_id, revision=revision,
        records=records, owner=owner)
    prior = predecessor["request_scope"].get("split_compensation") or {}
    if (prior.get("compensates_job_id") != proof["compensates_job_id"]
            or prior.get("expected_output_revision") != proof["expected_output_revision"]
            or prior.get("owner_user_id") != owner or not prior.get("input_hash")
            or prior.get("predecessor_job_id") is not None
            or prior.get("expected_predecessor_output_revision") is not None):
        raise _conflict("successor requires a first compensation of the same native root and owner")
    return predecessor


async def _no_other_compensation(cur, *, root, records, allowed=()):
    await cur.execute("""select job_id,request_scope from business_compute_jobs
        where request_scope->'split_compensation'->>'compensates_job_id'=%s""", (root,))
    if any(prior.get("job_id") not in allowed
            and set(records) & set(source_record_scope(dict(prior)) or ())
            for prior in await cur.fetchall()):
        raise _conflict("selected records already have a compensation job")


async def _unconsumed_downstream(cur, old, records):
    await cur.execute("""/* split_compensation_downstream */
        select * from business_compute_jobs where operation_id=%s and job_type=any(%s::text[])
        order by job_id for update""", (old["operation_id"], list(_DOWNSTREAM)))
    downstream = await cur.fetchall()
    if (not downstream or any(row["status"] != "queued" or row["attempts"] != 0
            or row["started_at"] is not None or row["output_revision"] is not None
            or row["cancel_requested_at"] is not None for row in downstream)):
        raise _conflict("original downstream work has started, completed or been cancelled")
    vendors = set()
    covered = {kind: set() for kind in _DOWNSTREAM[1:]}
    global_root = _native_global_repair(old)
    global_covered = set()
    for row in downstream:
        scope = row.get("request_scope") or {}
        if scope.get("source_contract_rebuild") is not True or scope.get("scope_version") != 2:
            raise _conflict("original downstream evidence is not native scoped work")
        if global_root and not _native_global_repair(row):
            raise _conflict("original downstream global repair fence differs")
        if row["job_type"] == _DOWNSTREAM[0]:
            vendors.update(source_record_scope(dict(row)) or ())
        elif global_root:
            if source_record_scope(dict(row)) is not None:
                raise _conflict("original global terminal has a partial record scope")
            global_covered.add(row["job_type"])
        else:
            if (scope.get("scope_kind") != "projects"
                    or set(scope.get("write_project_ids", ())) != set(row["project_ids"])):
                raise _conflict("original downstream project scope differs")
            covered[row["job_type"]].update(row["project_ids"])
    if global_root:
        if not set(records) <= vendors or global_covered != set(covered):
            raise _conflict("original downstream does not cover compensated records and projects")
        return
    # Native import queues every master project, including tombstones. Retain
    # that exact conservative coverage before permitting a corrected owner.
    await cur.execute("select project_id from cloud_project_master where org_id='local' order by project_id")
    projects = {row["project_id"] for row in await cur.fetchall() if row["project_id"]}
    if not set(records) <= vendors or any(not projects <= ids for ids in covered.values()):
        raise _conflict("original downstream does not cover compensated records and projects")


async def _inputs(cur, records, *, expected_revision=None):
    await cur.execute("""/* split_compensation_sources */
        select source.source_key,source.record_key,to_jsonb(source) as source_input,
          count(leaf.row_id)::integer as leaf_count,
          count(leaf.row_id) filter(where leaf.source_batch_id is distinct from source.source_batch_id
            or (%s::bigint is not null and leaf.output_revision<>%s))::integer as stale_count
        from source_transactions source
        join unnest(%s::text[],%s::text[]) selected(source_key,record_key)
          using(source_key,record_key)
        left join business_flow_projection_leaf_rows leaf on leaf.org_id=source.org_id
          and leaf.source_key=source.source_key and leaf.record_key=source.record_key and leaf.is_leaf
        where source.org_id='local' and coalesce(source.is_deleted,0)=0
        group by source.org_id,source.source_key,source.record_key
        order by source.source_key,source.record_key""",
        (expected_revision, expected_revision, [s for s, _ in records], [r for _, r in records]))
    rows = sorted(await cur.fetchall(), key=lambda row: (row["source_key"], row["record_key"]))
    if (tuple((row["source_key"], row["record_key"]) for row in rows) != records
            or any(not row["leaf_count"] or row["stale_count"] for row in rows)):
        raise _conflict("source was deleted, its batch changed or its FLOW output differs")
    return canonical_content_hash({"sources": [row["source_input"] for row in rows],
        "manual_masters": await _manual_master_hashes(cur, records),
        "input_revisions": await capture_recovery_inputs(cur)})


async def _fixed_predecessor_inputs(cur, predecessor):
    # A successor may select a strict subset. Recheck the predecessor's complete
    # fixed-input proof read-only; never widen the successor's write scope.
    if await _inputs(cur, source_record_scope(dict(predecessor))) != (
            predecessor["request_scope"]["split_compensation"]["input_hash"]):
        raise _conflict("fixed inputs changed since the predecessor compensation")


async def _manual_master_hashes(cur, records):
    # Hash authoritative content in PostgreSQL, transferring only small digests.
    # No projection/output revision enters this proof. Content also protects
    # legacy rows whose input_revision has not yet been initialized.
    keys = [key for _, key in records]
    ids = [record_id_for_key(key) for key in keys]
    split_filter = "(t.record_key=any(%s::text[]) or t.record_id=any(%s::bigint[]))"
    tables = (
        ("split_rows", split_filter, (keys, ids)),
        ("cell_state", "t.record_id=any(%s::bigint[])", (ids,)),
        ("business_retained_flow_recognition", "exists(select 1 from "
         "unnest(%s::text[],%s::text[]) selected(source_key,record_key) where "
         "selected.source_key=t.source_key and selected.record_key=t.record_key)",
         ([source for source, _ in records], keys)),
        ("cloud_contract_row_overrides", "exists(select 1 from split_rows s where "
         "s.org_id=t.org_id and s.row_id=t.row_id and "
         "(s.record_key=any(%s::text[]) or s.record_id=any(%s::bigint[])))", (keys, ids)),
        ("cloud_project_master", "true", ()),
        ("cloud_vendor_master", "true", ()),
        ("cloud_cost_code_dict", "true", ()),
        ("cloud_contract_ledger", "true", ()),
        ("cloud_contract_ledger_lines", "true", ()),
        ("cloud_custom_cell_values", "t.view_key='contract_ledger'", ()),
    )
    result = {}
    for table, predicate, params in tables:
        await cur.execute(f"""/* split_compensation_manual_masters */
            select encode(sha256(convert_to(coalesce(string_agg(row_hash,'' order by row_hash),''),
              'UTF8')),'hex') as content_hash from (
              select encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') as row_hash
              from {table} t where org_id='local' and ({predicate})
            ) protected_inputs""", params)
        result[table] = (await cur.fetchone())["content_hash"]
    return result


async def prepare_split_compensation(cur, request, *, user):
    # Claim uses this same mutex followed by a fresh SQL statement/snapshot.
    # Serialize admission through commit so no consumer can miss the new job
    # after seeing the old dependency set, even with background workers active.
    await cur.execute("select pg_advisory_xact_lock(hashtextextended('costflow:compute-job-claim',0))")
    # Freeze admission without advancing any business/input/dependency revision.
    await lock_source_import_inputs(cur, org_id=user.org_id)
    records = tuple(sorted((row.source_key, row.record_key) for row in request.source_records))
    old = await _target(cur, target=request.compensates_job_id,
        revision=request.expected_output_revision, records=records, owner=user.user_id)
    if old["request_scope"].get("split_compensation") is not None:
        raise _conflict("compensation must retain its original native root")
    proof = {"compensates_job_id": request.compensates_job_id,
        "expected_output_revision": request.expected_output_revision,
        "predecessor_job_id": request.predecessor_job_id,
        "expected_predecessor_output_revision": request.expected_predecessor_output_revision}
    predecessor = await _predecessor(cur, proof, records, user.user_id)
    # The repository still locks the original root, not the predecessor or the
    # caller's idempotency key. Only this proven predecessor can be superseded.
    await _no_other_compensation(cur, root=request.compensates_job_id, records=records,
        allowed=(predecessor["job_id"],) if predecessor else ())
    await _unconsumed_downstream(cur, old, records)
    expected_revision = (request.expected_predecessor_output_revision
                         if predecessor else request.expected_output_revision)
    input_hash = await _inputs(cur, records, expected_revision=expected_revision)
    if predecessor:
        await _fixed_predecessor_inputs(cur, predecessor)
    scope = {"scope_version": 2, "scope_kind": "records", "global_reason": None,
        "source_records": [{"source_key": s, "record_key": r} for s, r in records],
        "write_project_ids": [], "comparison_project_ids": [], "candidate_change": True,
        "source_contract_rebuild": True,
        "split_compensation": {"compensates_job_id": request.compensates_job_id,
            "expected_output_revision": request.expected_output_revision,
            "owner_user_id": user.user_id, "input_hash": input_hash}}
    if _native_global_repair(old):
        # Keep the exact subset while protecting owners that a corrected FLOW
        # can create. A dependency fence is not permission to expand records.
        scope.update(scope_kind="global", global_reason="explicit_repair")
    if predecessor:
        scope["split_compensation"].update(predecessor_job_id=predecessor["job_id"],
            expected_predecessor_output_revision=expected_revision)
    if old["request_scope"].get("historical_reset_rebuild_id"):
        scope["historical_reset_rebuild_id"] = old["request_scope"]["historical_reset_rebuild_id"]
    return scope


async def validate_split_compensation(cur, job, *, after_output=False):
    proof = (job.get("request_scope") or {}).get("split_compensation")
    if proof is None:
        return
    if job["job_type"] != "rebuild_split_rows" or not job.get("_dependency_guard"):
        raise _conflict("split compensation requires its existing projection fence")
    records = source_record_scope(job)
    old = await _target(cur, target=proof["compensates_job_id"],
        revision=proof["expected_output_revision"], records=records, owner=proof["owner_user_id"])
    if old["request_scope"].get("split_compensation") is not None:
        raise _conflict("compensation must retain its original native root")
    predecessor = await _predecessor(cur, proof, records, proof["owner_user_id"])
    if predecessor:
        await _no_other_compensation(cur, root=proof["compensates_job_id"], records=records,
            allowed=(predecessor["job_id"], job["job_id"]))
        await _fixed_predecessor_inputs(cur, predecessor)
    await _unconsumed_downstream(cur, old, records)
    revision = None if after_output else (
        proof["expected_predecessor_output_revision"] if predecessor else proof["expected_output_revision"])
    if await _inputs(cur, records, expected_revision=revision) != proof["input_hash"]:
        raise _conflict("fixed source, manual or master inputs changed after compensation admission")
