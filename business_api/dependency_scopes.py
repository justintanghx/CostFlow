"""Financial input scopes shared by mutations and projection publishers.

The organization gate is shared for proven project/record work. Master changes
and legacy/global imports take its exclusive form. Candidate-number locks also
cover absent matches; Ramp uses a conservative shared candidate domain because
its match identity can change when split amounts or recipient names change.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

_GLOBAL_MUTATIONS = frozenset({
    "cost_code_dict", "project_mapping", "project_master", "vendor_master",
    "flow_amount_override", "contract_vendor_resolution_override", "vendor_resolution_override",
})

def _rejected(*args):
    from .repository import MutationRejected

    return MutationRejected(*args)


def _physical_lock(key):
    # Advisory locks occupy PostgreSQL shared memory. Bound that resource for
    # large pasted batches while preserving exact per-identity version tokens.
    # A bucket collision only makes two otherwise unrelated operations wait.
    category = key.partition(":")[0]
    if category in {"flow", "record"}:
        bucket = int.from_bytes(hashlib.sha256(key.encode()).digest()[:4], "big") % 256
        return f"{category}-bucket:{bucket:03d}"
    return key


@dataclass(frozen=True)
class DependencyScope:
    org_id: str = "local"
    global_write: bool = False
    project_ids: tuple[str, ...] = ()
    source_records: tuple[tuple[str, str], ...] = ()
    flow_numbers: tuple[str, ...] = ()
    ramp: bool = False
    candidate_write: bool = False
    comparison_write: bool = False
    # None preserves in-flight v1 semantics. Explicit empty tuples mean no
    # financial/comparison writes, even when a broad read fence is required.
    write_project_ids: tuple[str, ...] | None = None
    comparison_project_ids: tuple[str, ...] | None = None
    # Internal publication reads may include records/candidates this mutation
    # does not modify. None retains the existing task protocol's semantics.
    write_dependency_keys: tuple[str, ...] | None = None
    _keys: tuple[str, ...] = field(init=False, repr=False, compare=False, hash=False)
    _write_keys: tuple[str, ...] = field(init=False, repr=False, compare=False, hash=False)

    def __post_init__(self):
        # Freeze caller-owned containers before caching their exact keys. Keep
        # the original values and sorted/deduplicated key semantics unchanged.
        object.__setattr__(self, "project_ids", tuple(self.project_ids))
        object.__setattr__(self, "source_records", tuple(tuple(record) for record in self.source_records))
        object.__setattr__(self, "flow_numbers", tuple(self.flow_numbers))
        for name in ("write_project_ids", "comparison_project_ids"):
            values = getattr(self, name)
            if values is not None:
                values = tuple(sorted(set(values)))
                if not set(values) <= set(self.project_ids):
                    raise ValueError("write projects must be covered by the dependency fence")
                object.__setattr__(self, name, values)
        keys = tuple(sorted({*(f"project:{p}" for p in self.project_ids),
                             *(f"comparison:{p}" for p in self.project_ids),
                             *(f"record:{s}:{r}" for s, r in self.source_records),
                             *(f"flow:{n}" for n in self.flow_numbers),
                             *(("ramp",) if self.ramp else ())}))
        object.__setattr__(self, "_keys", keys)
        object.__setattr__(self, "_write_keys", keys if self.candidate_write else tuple(sorted({
            *(f"project:{p}" for p in self.project_ids),
            *(f"comparison:{p}" for p in self.project_ids if self.comparison_write)})))
        if self.write_project_ids is not None:
            writes = {f"project:{p}" for p in self.write_project_ids}
            writes.update(f"comparison:{p}" for p in (self.comparison_project_ids or ()))
            if self.candidate_write:
                writes.update(key for key in keys if not key.startswith(("project:", "comparison:")))
            object.__setattr__(self, "_write_keys", tuple(sorted(writes)))
        if self.write_dependency_keys is not None:
            dependencies = tuple(sorted(set(self.write_dependency_keys)))
            if (self.write_project_ids is None or not set(dependencies) <= set(keys)
                    or any(key.startswith(("project:", "comparison:")) for key in dependencies)
                    or dependencies and not self.candidate_write):
                raise ValueError("explicit dependency writes must be covered by the candidate fence")
            object.__setattr__(self, "write_dependency_keys", dependencies)
            projects = {key for key in self._write_keys if key.startswith(("project:", "comparison:"))}
            object.__setattr__(self, "_write_keys", tuple(sorted(projects | set(dependencies))))

    def with_read_dependencies(self, reads):
        """Expand a scalar mutation's publication fence without expanding writes."""
        if (not isinstance(reads, DependencyScope) or reads.org_id != self.org_id
                or self.global_write or reads.global_write or self.write_project_ids is None):
            raise ValueError("publication reads require an explicit same-organization mutation scope")
        return replace(self,
            project_ids=tuple(sorted(set(self.project_ids) | set(reads.project_ids))),
            source_records=tuple(sorted(set(self.source_records) | set(reads.source_records))),
            flow_numbers=tuple(sorted(set(self.flow_numbers) | set(reads.flow_numbers))),
            ramp=self.ramp or reads.ramp,
            write_dependency_keys=tuple(key for key in self.write_keys
                                        if not key.startswith(("project:", "comparison:"))))

    @property
    def keys(self):
        return self._keys

    @property
    def write_keys(self):
        return self._write_keys


@dataclass(frozen=True)
class ScopeGuard:
    scope: DependencyScope
    versions: tuple[tuple[str, int], ...]
    transaction_id: int
    connection: int
    locks_preheld: bool = field(default=False, compare=False, repr=False)

    @property
    def project_ids(self):
        return self.scope.project_ids


async def _versions(cur, scope):
    keys = ("global", *scope.keys)
    await cur.execute("select scope_key,revision from business_dependency_revisions "
                      "where org_id=%s and scope_key=any(%s::text[])", (scope.org_id, list(keys)))
    values = {row["scope_key"]: int(row["revision"]) for row in await cur.fetchall()}
    return tuple((key, values.get(key, 0)) for key in keys)


async def acquire_scope(cur, scope, *, write=True, expected_versions=None):
    """Call before project, source, master and publication-counter locks."""
    await cur.execute("select txid_current() as transaction_id")
    transaction_id = (await cur.fetchone())["transaction_id"]
    connection = cur.connection
    held = getattr(connection, "_costflow_dependency_scope", None)
    if held and held[0] == transaction_id:
        previous, previous_write = held[1:]
        if previous.global_write or (not scope.global_write and set(scope.keys) <= set(previous.keys)
                                     and (not write or set(scope.write_keys) <= set(previous.write_keys))
                                     and (previous_write or not write)):
            versions = await _versions(cur, scope)
            if expected_versions is not None and versions != expected_versions:
                raise _rejected(409, "ledger_preview_stale", "Accounting inputs changed; review again")
            return ScopeGuard(scope, versions, transaction_id, id(connection), locks_preheld=True)
        raise _rejected(409, "dependency_scope_expanded", "Input scope changed; retry the complete operation")
    gate = "pg_advisory_xact_lock" if scope.global_write else "pg_advisory_xact_lock_shared"
    await cur.execute(f"select {gate}(hashtextextended(%s,0))", (f"costflow-dependency:{scope.org_id}:gate",))
    write_keys = scope.write_keys if write and not scope.global_write else ()
    if not scope.global_write:
        # Every participant takes the organization gate first. Its exclusive
        # form already fences these physical locks; retain all logical keys
        # below for the complete expected and post-write version vectors.
        physical_keys = sorted({_physical_lock(key) for key in scope.keys})
        physical_writes = sorted({_physical_lock(key) for key in write_keys})
        await cur.execute("""select case when key=any(%s::text[])
            then pg_advisory_xact_lock(hashtextextended(%s || key,0))
            else pg_advisory_xact_lock_shared(hashtextextended(%s || key,0)) end
            from (select unnest(%s::text[]) key order by key offset 0) ordered""",
            (physical_writes, f"costflow-dependency:{scope.org_id}:", f"costflow-dependency:{scope.org_id}:", physical_keys))
        await cur.fetchall()
    if expected_versions is not None and await _versions(cur, scope) != expected_versions:
        raise _rejected(409, "ledger_preview_stale", "Accounting inputs changed; review again")
    if write:
        keys = ("global",) if scope.global_write else write_keys
        if keys:
            await cur.execute("""insert into business_dependency_revisions(org_id,scope_key,revision)
                select %s,key,1 from unnest(%s::text[]) key
                on conflict(org_id,scope_key) do update
                  set revision=business_dependency_revisions.revision+1""", (scope.org_id, list(keys)))
    connection._costflow_dependency_scope = (transaction_id, scope, write)
    return ScopeGuard(scope, await _versions(cur, scope), transaction_id, id(connection))


async def validate_projection_scope(cur, guard):
    # Locks fence all participating writers, while this check also catches an
    # accidental nested write. Compare every exact key in PostgreSQL without
    # transferring the full vector again at each publication boundary.
    keys = ("global", *guard.scope.keys)
    if (id(cur.connection) != guard.connection or type(guard.versions) is not tuple
        or len(guard.versions) != len(keys)
        or any(type(item) is not tuple or len(item) != 2 or item[0] != key
               or type(item[1]) is not int or item[1] < 0
               for key, item in zip(keys, guard.versions, strict=True))):
        raise _rejected(409, "dependency_scope_changed", "Inputs changed; refresh and retry")
    await cur.execute("""select txid_current() as transaction_id,not exists(
        select 1 from unnest(%s::text[],%s::bigint[]) expected(scope_key,revision)
        left join business_dependency_revisions actual
          on actual.org_id=%s and actual.scope_key=expected.scope_key
        where coalesce(actual.revision,0)<>expected.revision
      ) as versions_match""", (list(keys), [item[1] for item in guard.versions], guard.scope.org_id))
    current = await cur.fetchone()
    if (current["transaction_id"] != guard.transaction_id or current["versions_match"] is not True):
        raise _rejected(409, "dependency_scope_changed", "Inputs changed; refresh and retry")


async def _expand_scope(cur, *, org_id="local", projects=(), records=(), numbers=(), ramp=False,
                        global_write=False, candidate_write=False, expand_ledgers=False, comparison_write=False,
                        expand_project_candidates=False, candidate_dependencies=True):
    from .project_grouping import project_group_sql

    projects, records, numbers = set(filter(None, projects)), set(records), set(filter(None, numbers))
    if global_write:
        return DependencyScope(org_id=org_id, global_write=True,
                               project_ids=tuple(sorted(projects)))
    # Include old and manually edited project ownership before taking any lock.
    # Repeating this derivation after acquisition detects a move while waiting.
    scoped_records = set(records)
    source_keys = [item[0] for item in records]
    record_keys = [item[1] for item in records]
    # Keep every existing standard ownership fence. Original-name fallback,
    # however, belongs only to financial leaves: an aggregate parent's joined
    # label is not another project. Retain tombstoned terminal manual owners so
    # a delete/move still fences the former bucket until publication retires it.
    leaf_project = (f"case when leaf.is_leaf then {project_group_sql('leaf')} "
                    "else nullif(btrim(leaf.recognized_project_id),'') end")
    # Match _manual_projection_rows: an unsplit level-0 root becomes a leaf
    # after its active children disappear; level-1/2 groups with historical
    # children stay empty. Do not turn their tombstoned children into parents.
    manual_leaf = """not exists(select 1 from split_rows child
        where child.org_id=split.org_id and child.record_id=split.record_id
          and child.parent_row_id=split.row_id and coalesce(child.is_deleted,0)=0)
        and ((split.level=0 and nullif(btrim(split.parent_row_id),'') is null)
          or not exists(select 1 from split_rows child
            where child.org_id=split.org_id and child.record_id=split.record_id
              and child.parent_row_id=split.row_id))"""
    manual_project = ("coalesce(nullif(btrim(split.recognized_project_id),''),"
                      f"case when {manual_leaf} then {project_group_sql('split')} end)")
    await cur.execute(f"""with selected(source_key,record_key) as (
        select * from unnest(%s::text[],%s::text[])), inputs as (
        select leaf.org_id,leaf.source_key,leaf.record_key,{leaf_project} project_id
          from business_flow_projection_leaf_rows leaf
          where leaf.org_id=%s and {leaf_project}=any(%s::text[])
        union all
        select leaf.org_id,leaf.source_key,leaf.record_key,{leaf_project}
          from selected join business_flow_projection_leaf_rows leaf
            on leaf.source_key=selected.source_key and leaf.record_key=selected.record_key
          where leaf.org_id=%s
        union all
        select split.org_id,source.source_key,split.record_key,{manual_project}
          from split_rows split join source_transactions source
            on source.org_id=split.org_id and source.record_key=split.record_key
          where split.org_id=%s and {manual_project}=any(%s::text[])
        union all
        select split.org_id,source.source_key,split.record_key,{manual_project}
          from selected join source_transactions source
            on source.source_key=selected.source_key and source.record_key=selected.record_key
          join split_rows split on split.org_id=source.org_id and split.record_key=source.record_key
          where source.org_id=%s)
        select distinct input.source_key,input.record_key,input.project_id,source.request_no
        from inputs input left join source_transactions source on source.org_id=input.org_id
          and source.source_key=input.source_key and source.record_key=input.record_key
        union
        select source.source_key,source.record_key,null::text,source.request_no
          from selected join source_transactions source
            on source.source_key=selected.source_key and source.record_key=selected.record_key
          where source.org_id=%s
        """, (source_keys, record_keys, org_id, sorted(projects), org_id,
              org_id, sorted(projects), org_id, org_id))
    for row in await cur.fetchall():
        if row["project_id"]:
            projects.add(str(row["project_id"]))
        records.add((row["source_key"], row["record_key"]))
        candidate = expand_project_candidates or (row["source_key"], row["record_key"]) in scoped_records
        if row["request_no"] and candidate:
            numbers.add(str(row["request_no"]).strip())
        ramp = ramp or (row["source_key"] == "ramp" and candidate)
    if not candidate_dependencies:
        if candidate_write or comparison_write or expand_ledgers or expand_project_candidates:
            raise ValueError("candidate writes require candidate dependencies")
        return DependencyScope(org_id=org_id, project_ids=tuple(sorted(projects)),
                               source_records=tuple(sorted(scoped_records)))
    # The membership query also retains explicit sources without a leaf or
    # manual owner, so their number/Ramp absence fences need no second read.
    # A flow appearing or changing in B can change an imported ledger in A.
    # Close over saved candidate references before acquiring sorted project locks.
    while True:
        await cur.execute("""select ledger.project_id,ledger.ledger_lines from business_financial_ledgers ledger
          where ledger.org_id=%s and (ledger.project_id=any(%s::text[]) or (%s and exists(
            select 1 from jsonb_array_elements(ledger.ledger_lines) line
            where btrim(coalesce(line->>'flow_no',''))=any(%s::text[])
              or (%s and lower(coalesce(line->>'ledger_type','')) like '%%ramp%%'))))""",
          (org_id, sorted(projects), expand_ledgers, sorted(numbers), ramp))
        previous = (len(projects), len(numbers), ramp)
        for row in await cur.fetchall():
            projects.add(str(row["project_id"]))
            for line in row["ledger_lines"]:
                if line.get("flow_no"):
                    numbers.add(str(line["flow_no"]).strip())
                ramp = ramp or "ramp" in str(line.get("ledger_type") or "").lower()
        if not expand_ledgers or previous == (len(projects), len(numbers), ramp):
            break
    return DependencyScope(org_id, False, tuple(sorted(projects)), tuple(sorted(scoped_records)),
                           tuple(sorted(numbers)), ramp, candidate_write, comparison_write)


_GLOBAL_SCOPE_REASONS = frozenset({"bootstrap", "shared_rule_change", "explicit_repair"})


def projection_write_projects(job: Mapping) -> tuple[str, ...] | None:
    """Validate server-owned v2 scope; None alone selects legacy semantics."""
    request = job.get("request_scope") or {}
    if not isinstance(request, Mapping):
        raise ValueError("projection request scope must be an object")
    if "scope_version" not in request:
        return None
    if type(request["scope_version"]) is not int or request["scope_version"] != 2:
        raise ValueError("unsupported projection scope version")
    kind = request.get("scope_kind")
    if kind not in {"records", "projects", "global"}:
        raise ValueError("invalid projection scope kind")
    reason = request.get("global_reason")
    if (kind == "global" and reason not in _GLOBAL_SCOPE_REASONS
            or kind != "global" and reason is not None):
        raise ValueError("global projection requires an explicit server reason")
    for key in ("write_project_ids", "comparison_project_ids"):
        values = request.get(key)
        if (not isinstance(values, list)
                or any(not isinstance(value, str) or not value.strip() for value in values)):
            raise ValueError("projection project set is malformed")
    projects = tuple(sorted(set(request["write_project_ids"])))
    if tuple(sorted(set(job.get("project_ids") or ()))) != projects:
        raise ValueError("financial write scope differs from persisted project ids")
    return projects


def _explicit_projection_scope(scope, job):
    writes = projection_write_projects(job)
    if writes is None or scope.global_write:
        return scope
    comparison = tuple(sorted(set(job["request_scope"]["comparison_project_ids"])))
    return replace(scope,
        project_ids=tuple(sorted(set(scope.project_ids) | set(writes) | set(comparison))),
        write_project_ids=writes, comparison_project_ids=comparison)


def projection_global_write(job: Mapping):
    from .flow_leaf_projection import source_record_scope

    # AI apply replaces a record's manual rows after resolving its new owners.
    # Its project_ids are authorization, not an exact old/new input footprint.
    # Take the existing global gate before any analysis/row locks, including
    # legacy jobs with __all__; do not upgrade an incomplete fence mid-apply.
    if job.get("job_type") == "apply_ai_cost_analysis":
        return True
    if projection_write_projects(job) is not None:
        return job["request_scope"]["scope_kind"] == "global"
    projects = tuple(str(p) for p in (job.get("project_ids") or ()) if p)
    records = source_record_scope(dict(job))
    # This field is stamped from the typed mutation by the repository. It is
    # absent from the public start-job request and survives project fan-out.
    mutation_type = (job.get("request_scope") or {}).get("mutation_entity_type")
    global_write = ((not projects and not records) or bool(job.get("source_batch_id"))
                    or mutation_type in _GLOBAL_MUTATIONS)
    if records is None and job.get("job_type") in {
        "fingerprint_source_rows", "rebuild_split_rows", "rebuild_project_resolution", "scan_cost_code_projection_changes"
    }:
        global_write = True
    if job.get("job_type") == "rebuild_vendor_resolution" and (
        records is None or (job.get("request_scope") or {}).get("bootstrap")
        or (job.get("request_scope") or {}).get("candidate_change", False)
    ):
        global_write = True
    return global_write


async def candidate_directory_hash(cur, *, org_id="local"):
    from .change_events import canonical_content_hash

    await cur.execute("select 'project' as kind,count(*) as count,coalesce(sum(revision),0) as revision "
                      "from cloud_project_master where org_id=%s union all "
                      "select 'vendor',count(*),coalesce(sum(revision),0) from cloud_vendor_master where org_id=%s union all "
                      "select 'code',count(*),coalesce(sum(revision),0) from cloud_cost_code_dict where org_id=%s order by kind",
                      (org_id, org_id, org_id))
    return canonical_content_hash([dict(row) for row in await cur.fetchall()])


async def projection_scope(cur, job: Mapping):
    from .flow_leaf_projection import source_record_scope

    projects = tuple(str(p) for p in (job.get("project_ids") or ()) if p)
    records = source_record_scope(dict(job))
    global_write = projection_global_write(job)
    contract_projects = (tuple(sorted(set(projects))) if projects and records is None and not global_write
                         and job.get("job_type") == "recalculate_contract_rollups" else ())
    if contract_projects:
        from .project_grouping import project_group_sql

        # A project contract job may correct automatic codes before attribution.
        # Resolve its record fence before acquiring locks, then repeat this query
        # through lock_projection_scope's normal membership recheck. These are
        # server-derived records, not an expansion supplied by the client.
        await cur.execute(f"""select distinct leaf.source_key,leaf.record_key
            from business_flow_projection_leaf_rows leaf
            where leaf.org_id='local' and leaf.is_leaf=true
              and {project_group_sql()}=any(%s::text[])
            order by leaf.source_key,leaf.record_key""", (list(contract_projects),))
        records = tuple((row["source_key"], row["record_key"]) for row in await cur.fetchall())
    if (projection_write_projects(job) is None and not global_write
            and job.get("job_type", "recalculate_project_rollups") == "recalculate_project_rollups"):
        # A manual retry may have no original mutation metadata. Persisted
        # directory drift still requires the shared master publication fence.
        identity = await candidate_directory_hash(cur)
        await cur.execute("select exists(select 1 from business_project_analysis_heads head "
                          "join cloud_project_master project using(org_id,project_id) "
                          "where head.org_id='local' and coalesce(project.is_deleted,0)=0 "
                          "and head.manifest->>'candidate_inputs_hash' is distinct from %s) as stale", (identity,))
        global_write = bool((await cur.fetchone())["stale"])
    # Master/global source repair may not yet know which projects it will create.
    candidate_write = (job.get("job_type") in {"rebuild_split_rows", "rebuild_project_resolution", "rebuild_vendor_resolution"}
                       and (job.get("request_scope") or {}).get("candidate_change", True))
    scope = await _expand_scope(cur, projects=projects, records=records or (), global_write=global_write,
                               candidate_write=candidate_write,
                               expand_ledgers=bool((job.get("request_scope") or {}).get("candidate_change", candidate_write)),
                               expand_project_candidates=(records is None and bool(
                                   (job.get("request_scope") or {}).get("candidate_change", False))))
    scope = _explicit_projection_scope(scope, job)
    if contract_projects and projection_write_projects(job) is None:
        # Shared records can have sibling owners. Fence those dependencies but
        # keep a public project-only request's financial writes exactly scoped.
        scope = replace(scope, write_project_ids=contract_projects, comparison_project_ids=())
    return scope


async def lock_projection_scope(cur, job: Mapping):
    existing = job.get("_dependency_guard")
    if isinstance(existing, ScopeGuard):
        await cur.execute("select txid_current() as transaction_id")
        if id(cur.connection) == existing.connection and (await cur.fetchone())["transaction_id"] == existing.transaction_id:
            return existing
    scope = await projection_scope(cur, job)
    verify_only = (job.get("job_type") == "rebuild_vendor_resolution"
                   and (job.get("request_scope") or {}).get("supplier_coverage_check") is True)
    # A verified read of every supplier row holds the exclusive organization gate.
    # Its durable coverage receipt does not itself change any financial input.
    guard = await acquire_scope(cur, scope, write=not verify_only)
    if await projection_scope(cur, job) != scope:
        raise _rejected(409, "project_scope_changed", "Project ownership changed; retry the projection")
    if isinstance(job, dict):
        job["_dependency_guard"] = guard
        if not scope.global_write and projection_write_projects(job) is None:
            job["project_ids"] = list(scope.write_project_ids if scope.write_project_ids is not None else scope.project_ids)
    return guard


async def lock_global_scope(cur, *, org_id="local"):
    return await acquire_scope(cur, DependencyScope(org_id=org_id, global_write=True))


async def lock_source_import_inputs(cur, *, org_id="local"):
    """Fence import planning; only a changed plan advances dependency versions."""
    await cur.execute("select pg_advisory_xact_lock(hashtextextended(%s,0))",
                      (f"costflow-dependency:{org_id}:gate",))


async def _leaf_value_write_projects(cur, bodies, user):
    """Resolve leaf ownership, never a client project hint or sibling closure.

    None retains structure/legacy semantics. Both persisted ownerships are
    needed if a prior edit has not yet reached the projection publisher.
    """
    from .postgres_mutations import _descriptor_field_key, _project_identity_for_name

    if bodies and all(body.entity_type == "financial_ledger" and body.payload.get("decision_protocol") == "ledger_decisions.v1" for body in bodies):
        return tuple(sorted({body.entity_id for body in bodies}))

    allowed = {"recognized_project_name", "recognized_cost_code", "split_amount",
               "include_in_dynamic", "remark", "recognized_vendor_name", "attributed_contract"}
    if not bodies or any(body.entity_type != "split_row" or body.operation != "update"
                         or _descriptor_field_key(body) not in allowed for body in bodies):
        return None
    row_ids = sorted({body.entity_id for body in bodies})
    await cur.execute("""select leaf.row_id,leaf.is_leaf,leaf.recognized_project_id,
        manual.recognized_project_id as manual_project_id
        from business_flow_projection_leaf_rows leaf
        left join split_rows manual on manual.org_id=leaf.org_id and manual.row_id=leaf.row_id
          and coalesce(manual.is_deleted,0)=0
        where leaf.org_id=%s and leaf.row_id=any(%s::text[])""", (user.org_id, row_ids))
    rows = {row["row_id"]: row for row in await cur.fetchall()}
    if set(rows) != set(row_ids) or any(not row["is_leaf"] for row in rows.values()):
        return None
    projects = set()
    for body in bodies:
        if _descriptor_field_key(body) == "remark":
            continue
        row = rows[body.entity_id]
        projects.update(value for value in (row["recognized_project_id"], row["manual_project_id"]) if value)
        if _descriptor_field_key(body) == "recognized_project_name":
            project_id, _ = await _project_identity_for_name(cur, str(body.payload.get("new_value") or ""), user)
            if project_id:
                projects.add(project_id)
    return tuple(sorted(projects))


async def mutation_scope(cur, bodies, user, *, extra_project_ids=()):
    from .financial_ledger_accounting import accounting_mutation_projects
    from .postgres_mutations import _cell_state_identity, _descriptor_field_key

    bodies = tuple(bodies)
    projects = set(extra_project_ids)
    records = set()
    ids, row_ids, numbers = set(), set(), set()
    ramp = False
    global_write = bool({b.entity_type for b in bodies} & _GLOBAL_MUTATIONS)
    candidate_write = any(mutation_changes_candidates(body) for body in bodies)
    comparison_write = candidate_write or any(body.entity_type in {
        "off_process_cost", "off_process_payment"} for body in bodies)
    for body in bodies:
        projects.update(await accounting_mutation_projects(cur, body, user))
        if (body.entity_type == "project_profile" and body.operation == "upsert"
                and body.payload.get("field_key") in {"show_in_cost_summary", "cost_owner"}):
            from .flow_contract_scope import accounting_family
            projects.update(await accounting_family(cur, body.entity_id))
        if body.entity_type == "cell_state":
            ids.add(_cell_state_identity(body)[0])
        elif body.entity_type == "vendor_resolution_override":
            ids.add(int(body.entity_id))
        elif body.entity_type in {"split_row", "contract_row_override"}:
            row_ids.add(body.entity_id)
            if body.payload.get("parent_row_id"):
                row_ids.add(str(body.payload["parent_row_id"]))
            if body.payload.get("record_id"):
                ids.add(int(body.payload["record_id"]))
        elif body.entity_type == "financial_ledger":
            if body.payload.get("decision_protocol") == "ledger_decisions.v1":
                row_ids.update(leaf for decision in body.payload.get("match_decisions", [])
                               for leaf in decision.get("leaf_ids", []))
            for line in [*body.payload.get("lines", ()),
                         *(body.payload.get("private_base") or {}).get("lines", ())]:
                if line.get("flow_no"):
                    numbers.add(str(line["flow_no"]).strip())
                ramp = ramp or "ramp" in str(line.get("ledger_type") or "").lower()
            for change in [*(body.payload.get("payment_changes") or ()),
                           *(body.payload.get("private_base") or {}).get("changes", ())]:
                values = change.get("values") or {}
                if values.get("flow_no"):
                    numbers.add(str(values["flow_no"]).strip())
                ramp = ramp or "ramp" in str(values.get("ledger_type") or "").lower()
    if ids or row_ids:
        await cur.execute("""select source_key,record_key from business_flow_projection_leaf_rows where org_id=%s
          and (record_id=any(%s::bigint[]) or row_id=any(%s::text[]))
          union select source.source_key,split.record_key from split_rows split
          join source_transactions source on source.org_id=split.org_id and source.record_key=split.record_key
          where split.org_id=%s and (split.record_id=any(%s::bigint[]) or split.row_id=any(%s::text[]))""",
          (user.org_id, sorted(ids), sorted(row_ids), user.org_id, sorted(ids), sorted(row_ids)))
        records.update((r["source_key"], r["record_key"]) for r in await cur.fetchall())
    from .flow_contract_scope import edited_allocation_peers
    peers, peer_projects = await edited_allocation_peers(cur, bodies, user, records)
    records.update(peers)
    projects.update(peer_projects)
    classification_only = bool(bodies) and all(
        (body.entity_type, body.operation, _descriptor_field_key(body)) in {
            ("split_row", "update", "recognized_cost_code"), ("split_row", "update", "remark"),
            ("cell_state", "upsert", "remark")}
        for body in bodies
    )
    scope = await _expand_scope(cur, org_id=user.org_id, projects=projects, records=records,
                                numbers=numbers, ramp=ramp, global_write=global_write,
                                candidate_write=candidate_write, expand_ledgers=candidate_write,
                                comparison_write=comparison_write, candidate_dependencies=not classification_only)
    leaf_writes = await _leaf_value_write_projects(cur, bodies, user)
    if leaf_writes is not None:
        leaf_writes = tuple(sorted(set(leaf_writes) | set(peer_projects)))
        if extra_project_ids and any(body.entity_type == "split_row" and body.operation == "update"
                and _descriptor_field_key(body) == "recognized_project_name" for body in bodies):
            # Internal history restoration supplies already-authorized original
            # and restored owners. Do not drop one when its original command
            # now resolves to the row's current (opposite) side of the move.
            leaf_writes = tuple(sorted(set(leaf_writes) | set(extra_project_ids)))
        scope = replace(scope, project_ids=tuple(sorted(set(scope.project_ids) | set(leaf_writes))),
                        write_project_ids=leaf_writes,
                        comparison_project_ids=scope.project_ids if comparison_write else ())
    return scope


def mutation_changes_candidates(body):
    from .postgres_mutations import _descriptor_field_key

    if (body.entity_type == "project_profile" and body.operation == "upsert"
            and body.payload.get("field_key") in {"show_in_cost_summary", "cost_owner"}):
        return True
    if body.entity_type in {"vendor_master", "vendor_resolution_override", "project_master", "project_mapping", "financial_ledger"}:
        return True
    if body.entity_type == "split_row":
        return body.operation in {"insert", "delete", "restore"} or _descriptor_field_key(body) in {
            "split_amount", "recognized_project_id", "recognized_project_name",
            "recognized_vendor_name", "include_in_dynamic"}
    if body.entity_type == "cell_state":
        return _descriptor_field_key(body) in {"include_in_dynamic", "payee", "amount", "request_no"}
    return False


async def lock_mutation_scope(cur, bodies, user, *, extra_project_ids=(), expected_versions=None):
    bodies = tuple(bodies)
    scope = await mutation_scope(cur, bodies, user, extra_project_ids=extra_project_ids)
    guard = await acquire_scope(cur, scope, expected_versions=expected_versions)
    # With an already-held covering fence, the initial derivation was itself
    # protected. Newly acquired locks still require the post-wait ownership read.
    if not guard.locks_preheld and await mutation_scope(cur, bodies, user, extra_project_ids=extra_project_ids) != scope:
        raise _rejected(409, "project_scope_changed", "Project ownership changed; refresh and retry")
    return guard
