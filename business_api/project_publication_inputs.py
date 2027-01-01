"""Dependency proofs for a sealed financial input and one requested fact packet.

The proof records the existing protected input keys, including absent candidates.
It does not use a fact head, output counter, event maximum, or job status as an
input version. Callers retain the independent source/output and job checks.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace

from .change_events import canonical_content_hash
from .dependency_scopes import (
    DependencyScope,
    ScopeGuard,
    _expand_scope,
    _explicit_projection_scope,
    acquire_scope,
    projection_global_write,
    projection_write_projects,
    validate_projection_scope,
)
from .project_grouping import cost_project_directory_sql, project_directory_sql, project_group_sql
from .read_models import ReadModelUnavailable

_SCOPE_RULES = "costflow.project-publication-inputs.v1"
_FINANCIAL_SCOPE_RULES = "costflow.project-financial-inputs.v3"


class ProjectPublicationInputsChanged(Exception):
    """A prepared publication must wait for a fresh input snapshot, not fail."""


@dataclass(frozen=True)
class ProjectPublicationInputSnapshot:
    scope: DependencyScope
    versions: tuple[tuple[str, int], ...]
    requested_projects: tuple[str, ...]
    financial_revision: int
    financial_baseline: dict
    write: bool
    project_scopes: dict[str, DependencyScope]

    @property
    def financial_project_ids(self):
        return (self.scope.project_ids if self.scope.write_project_ids is None
                else self.scope.write_project_ids)

    def retained_inputs(self):
        """Serialized-representation accounting; no copy of the financial tree."""
        return {**vars(self), "scope": vars(self.scope),
                "project_scopes": {project: vars(scope) for project, scope in self.project_scopes.items()}}


async def _financial_baseline(cur, org_id, projects, *, snapshot=None):
    if snapshot is not None and (snapshot.scope.org_id != org_id or snapshot.financial_project_ids != tuple(projects)):
        raise ReadModelUnavailable("prepared financial baseline has a different project scope")
    known_revision = snapshot.financial_revision if snapshot is not None else -1
    await cur.execute("""with latest as materialized (
        select coalesce((select output_revision from business_project_rollup_outputs
          order by output_revision desc limit 1),0) as output_revision)
        select latest.output_revision,financial.project_id,financial.values,financial.input_hash
        from latest left join lateral (
          select project_id,values,input_hash from business_project_financial_snapshot_read
          where org_id=%s and output_revision=latest.output_revision
            and project_id=any(%s::text[]) and latest.output_revision<>%s offset 0
        ) financial on true
        order by financial.project_id""", (org_id, list(projects), known_revision))
    rows = await cur.fetchall()
    revision = int(rows[0]["output_revision"])
    if snapshot is not None and revision == snapshot.financial_revision:
        # The unchanged immutable generation returns only its version header.
        return revision, snapshot.financial_baseline
    return revision, {row["project_id"]: {"values": row["values"], "input_hash": row["input_hash"]}
                      for row in rows if row["project_id"] is not None}


async def _snapshot_scope(cur, job, *, org_id, selected, write, global_write, captured_scopes=None):
    from .flow_leaf_projection import source_record_scope

    if not global_write:
        records = (source_record_scope(dict(job)) or ()) if write else ()
        scope = await _requested_scope(cur, org_id, selected, records, write, captured_scopes=captured_scopes,
                                       exact_write=projection_write_projects(job) is not None)
        scope = _explicit_projection_scope(scope, job)
        if write and scope.write_project_ids is None:
            # A legacy fence follows old split owners as well as current ones.
            # An inferred raw owner needs financial work only if it still has
            # business references or a current publication to retire.
            inferred = sorted(p for p in set(scope.project_ids) - set(selected) if p.startswith("raw:"))
            if inferred:
                await cur.execute(f"""select project_id from {project_directory_sql()} project
                    where org_id=%s and coalesce(is_deleted,0)=0 and project_id=any(%s::text[])
                    union select project_id from business_project_financial_snapshot_read
                    where org_id=%s and project_id=any(%s::text[]) and output_revision=(
                        select max(output_revision) from business_project_rollup_outputs)""",
                    (org_id, inferred, org_id, inferred))
                current = {row["project_id"] for row in await cur.fetchall()}
                if removed := set(inferred) - current:
                    scope = replace(scope, write_project_ids=tuple(p for p in scope.project_ids if p not in removed),
                                    comparison_project_ids=scope.project_ids if scope.comparison_write else ())
        mutation_scope = job.get("_edit_mutation_scope")
        if mutation_scope is not None:
            if (not isinstance(mutation_scope, DependencyScope)
                    or mutation_scope.write_project_ids != scope.write_project_ids):
                raise ReadModelUnavailable("edit publication scope differs from its financial mutation")
            scope = mutation_scope.with_read_dependencies(scope)
        return scope
    await cur.execute(f"select project_id from {project_directory_sql()} project where org_id=%s "
                      "and coalesce(is_deleted,0)=0 order by project_id", (org_id,))
    projects = tuple(row["project_id"] for row in await cur.fetchall())
    scopes = _batch_scopes(await _scope_inputs(cur, org_id), org_id, projects, expand_projects=True)
    if captured_scopes is not None:
        captured_scopes.update(scopes)
    combined = _combined_scope(scopes.values(), org_id, comparison_write=True)
    # Global preparation also observes unassigned sources and missing matches.
    # Their exact record/number keys must participate in the before-write check.
    await cur.execute("select source_key,record_key,request_no from source_transactions "
                      "where org_id=%s order by source_key,record_key", (org_id,))
    sources = await cur.fetchall()
    return DependencyScope(org_id=org_id, global_write=True,
        project_ids=combined.project_ids,
        source_records=tuple(sorted(set(combined.source_records) | {
            (row["source_key"], row["record_key"]) for row in sources})),
        flow_numbers=tuple(sorted(set(combined.flow_numbers) | {
            str(row["request_no"]).strip() for row in sources if str(row["request_no"] or "").strip()})),
        ramp=combined.ramp or any(row["source_key"] == "ramp" for row in sources), comparison_write=True)


async def capture_project_publication_snapshot(cur, job, *, write):
    """Read a complete input vector without acquiring any business lock."""
    request = job.get("request_scope") or {}
    if not isinstance(request, Mapping):
        raise ReadModelUnavailable("project publication request scope is malformed")
    organizations = [value["org_id"] for value in (job, request) if "org_id" in value]
    if (any(not isinstance(value, str) or not value.strip() for value in organizations)
            or len(set(organizations)) > 1):
        raise ReadModelUnavailable("project publication organization is inconsistent")
    org_id = organizations[0] if organizations else "local"
    selected = _projects(job.get("project_ids") or ())
    if not write and len(selected) != 1:
        raise ReadModelUnavailable("project materialization requires one explicit project")
    global_write = write and (projection_global_write(job) or (
        projection_write_projects(job) is None and await _global_repair_required(cur, org_id)))
    project_scopes = {}
    scope = await _snapshot_scope(cur, job, org_id=org_id, selected=selected, write=write,
                                  global_write=global_write, captured_scopes=project_scopes)
    keys = ("global", *scope.keys)
    await cur.execute("select scope_key,revision from business_dependency_revisions "
                      "where org_id=%s and scope_key=any(%s::text[])", (org_id, list(keys)))
    versions = _version_rows(await cur.fetchall(), set(keys))
    financial_projects = scope.project_ids if scope.write_project_ids is None else scope.write_project_ids
    revision, baseline = await _financial_baseline(cur, org_id, financial_projects)
    return ProjectPublicationInputSnapshot(scope, tuple((key, versions[key]) for key in keys),
                                            selected, revision, baseline, write, project_scopes)


async def lock_project_publication_snapshot(cur, job, snapshot):
    """Validate the old RR vector in a new transaction, before our own writes."""
    from .repository import MutationRejected

    if not isinstance(snapshot, ProjectPublicationInputSnapshot):
        raise ReadModelUnavailable("project publication input snapshot is missing")
    try:
        guard = await acquire_scope(cur, snapshot.scope, write=snapshot.write, expected_versions=snapshot.versions)
    except MutationRejected as exc:
        if exc.code in {"ledger_preview_stale", "dependency_scope_expanded"}:
            raise ProjectPublicationInputsChanged("project inputs changed after preparation") from exc
        raise
    if (snapshot.write and projection_write_projects(job) is None and not snapshot.scope.global_write
            and await _global_repair_required(cur, snapshot.scope.org_id)):
        raise ProjectPublicationInputsChanged("project publication now requires global financial repair")
    current = await _snapshot_scope(cur, job, org_id=snapshot.scope.org_id, selected=snapshot.requested_projects,
                                   write=snapshot.write, global_write=snapshot.scope.global_write)
    if current != snapshot.scope:
        raise ProjectPublicationInputsChanged("project input scope changed after preparation")
    _revision, baseline = await _financial_baseline(cur, snapshot.scope.org_id, snapshot.financial_project_ids,
                                                   snapshot=snapshot)
    if baseline != snapshot.financial_baseline:
        raise ProjectPublicationInputsChanged("project financial baseline changed after preparation")
    # A disjoint project can advance the observed global F while the exact
    # prepared project's baseline remains unchanged; the publisher merges it.
    job["_dependency_guard"] = guard
    if snapshot.write and not snapshot.scope.global_write:
        job["project_ids"] = list(snapshot.financial_project_ids)
    return guard
_GLOBAL_FINANCIAL_REPAIR_SQL = f"""with latest as materialized (
    select output_revision from business_project_rollup_outputs order by output_revision desc limit 1
  ), current_global as (
    select coalesce((select revision from business_dependency_revisions
      where org_id=%s and scope_key='global'),0)::text as revision
  ) select not exists(select 1 from latest) or exists(
    select 1 from {cost_project_directory_sql()} project cross join current_global
    left join latest on true left join business_project_financial_snapshot_read snapshot
      on snapshot.org_id=project.org_id and snapshot.project_id=project.project_id
      and snapshot.output_revision=latest.output_revision
    where project.org_id=%s and coalesce(project.is_deleted,0)=0
      and (snapshot.input_proof is null or snapshot.input_hash is null
        or exists(select 1 from business_project_financial_publications publication
          where publication.org_id=project.org_id and publication.project_id=project.project_id
            and publication.output_revision=latest.output_revision and publication.input_hash is null)
        or snapshot.input_proof->'inputs'->'versions'->>'global'
          is distinct from current_global.revision)
  ) as required"""


def _repair_result(rows):
    if len(rows) != 1 or type(rows[0].get("required")) is not bool:
        raise ReadModelUnavailable("global financial input status is malformed")
    return rows[0]["required"]


def global_financial_repair_required(fetchall, *, org_id):
    """Shared admission/worker predicate; no F job implies no pending state."""
    return _repair_result(fetchall(_GLOBAL_FINANCIAL_REPAIR_SQL, (org_id, org_id)))


async def _global_repair_required(cur, org_id):
    await cur.execute(_GLOBAL_FINANCIAL_REPAIR_SQL, (org_id, org_id))
    return _repair_result(await cur.fetchall())


def _projects(values):
    values = tuple(values)
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise ReadModelUnavailable("project input scope is malformed")
    return tuple(sorted(set(values)))


async def _scope_inputs(cur, org_id, *, projects=None):
    # This is the same membership union as dependency_scopes._expand_scope.
    # Read it once for the entire financial batch, never once per project. Keep
    # parents and tombstones: old ownership and manual rows also protect moves.
    selected_sql = ""
    leaf_join = split_join = ""
    params = []
    if projects is not None:
        # Read every owner of the selected projects' records, but not those
        # owners' other records. Ledger closure below still sees all candidates.
        selected_sql = f"""selected_records as materialized (
            select source_key,record_key from business_flow_projection_leaf_rows leaf
              where org_id=%s and {project_group_sql()}=any(%s::text[])
            union select source.source_key,split.record_key
              from split_rows split join source_transactions source
                on source.org_id=split.org_id and source.record_key=split.record_key
              where split.org_id=%s and {project_group_sql("split")}=any(%s::text[])
          ), """
        params.extend((org_id, list(projects), org_id, list(projects)))
        leaf_join = """ join selected_records selected
            using(source_key,record_key) """
        split_join = """ join selected_records selected
            on selected.source_key=source.source_key and selected.record_key=split.record_key """
    params.extend((org_id, org_id, org_id))
    await cur.execute("with " + selected_sql + f"""membership as materialized (
        select source_key,record_key,{project_group_sql()} project_id
        from business_flow_projection_leaf_rows leaf """ + leaf_join + f""" where org_id=%s
        union select source.source_key,split.record_key,{project_group_sql("split")}
          from split_rows split join source_transactions source
            on source.org_id=split.org_id and source.record_key=split.record_key
          """ + split_join + """ where split.org_id=%s
      ) select member.source_key,member.record_key,member.project_id,source.request_no
        from membership member left join source_transactions source
          on source.org_id=%s and source.source_key=member.source_key
          and source.record_key=member.record_key
        order by member.source_key,member.record_key,member.project_id""", params)
    records_by_project, projects_by_record, numbers_by_record = defaultdict(set), defaultdict(set), {}
    for row in await cur.fetchall():
        record = (row["source_key"], row["record_key"])
        if not all(isinstance(value, str) and value for value in record):
            raise ReadModelUnavailable("project source membership is malformed")
        project = row["project_id"]
        if project:
            records_by_project[str(project)].add(record)
            projects_by_record[record].add(str(project))
        numbers_by_record[record] = str(row["request_no"] or "").strip()
    await cur.execute("select project_id,ledger_lines from business_financial_ledgers where org_id=%s", (org_id,))
    ledger_numbers, ledger_ramp, projects_by_number = defaultdict(set), set(), defaultdict(set)
    for row in await cur.fetchall():
        project, lines = str(row["project_id"]), row["ledger_lines"]
        if not project or not isinstance(lines, list):
            raise ReadModelUnavailable("project ledger input scope is malformed")
        for line in lines:
            if not isinstance(line, dict):
                raise ReadModelUnavailable("project ledger input scope is malformed")
            number = str(line.get("flow_no") or "").strip()
            if number:
                ledger_numbers[project].add(number)
                projects_by_number[number].add(project)
            if "ramp" in str(line.get("ledger_type") or "").lower():
                ledger_ramp.add(project)
    return records_by_project, projects_by_record, numbers_by_record, ledger_numbers, ledger_ramp, projects_by_number


def _project_scope(inputs, org_id, project_id):
    records_by_project, projects_by_record, numbers_by_record, ledger_numbers, ledger_ramp, projects_by_number = inputs
    # Explicit records are essential: _expand_scope intentionally only retains
    # its caller's records, not every record it discovers through a project.
    records = records_by_project[project_id]
    projects, numbers = {project_id}, set()
    ramp = False
    for record in records:
        projects.update(projects_by_record[record])
        if numbers_by_record[record]:
            numbers.add(numbers_by_record[record])
        ramp = ramp or record[0] == "ramp"
    while True:
        previous = (len(projects), len(numbers), ramp)
        for number in tuple(numbers):
            projects.update(projects_by_number[number])
        if ramp:
            projects.update(ledger_ramp)
        for project in tuple(projects):
            numbers.update(ledger_numbers[project])
            ramp = ramp or project in ledger_ramp
        if previous == (len(projects), len(numbers), ramp):
            return DependencyScope(org_id=org_id, project_ids=tuple(sorted(projects)),
                source_records=tuple(sorted(records)), flow_numbers=tuple(sorted(numbers)), ramp=ramp)


def _combined_scope(scopes, org_id, *, comparison_write=False):
    return DependencyScope(org_id=org_id,
        project_ids=tuple(sorted({project for scope in scopes for project in scope.project_ids})),
        source_records=tuple(sorted({record for scope in scopes for record in scope.source_records})),
        flow_numbers=tuple(sorted({number for scope in scopes for number in scope.flow_numbers})),
        ramp=any(scope.ramp for scope in scopes), comparison_write=comparison_write)


def _batch_scopes(inputs, org_id, projects, *, expand_projects=False):
    scopes = {project: _project_scope(inputs, org_id, project) for project in projects}
    if expand_projects:
        while missing := {project for scope in scopes.values() for project in scope.project_ids} - scopes.keys():
            scopes.update((project, _project_scope(inputs, org_id, project)) for project in sorted(missing))
    return scopes


async def _requested_scope(cur, org_id, selected, records, write, *, captured_scopes=None, exact_write=False):
    # Removed/unassigned source records may have no current project but still
    # own a number/Ramp domain referenced by a saved foreign ledger.
    record_scope = await _expand_scope(cur, org_id=org_id, projects=selected, records=records,
        expand_ledgers=True, expand_project_candidates=True) if records else None
    projects = selected if exact_write else tuple(sorted(
        set(selected) | (set(record_scope.project_ids) if record_scope else set())))
    scopes = _batch_scopes(await _scope_inputs(cur, org_id,
        projects=projects if exact_write or not write else None), org_id, projects,
                           expand_projects=write and not exact_write)
    if captured_scopes is not None:
        captured_scopes.update(scopes)
    return _combined_scope((*scopes.values(), *((record_scope,) if record_scope else ())),
                           org_id, comparison_write=write)


async def lock_project_publication_inputs(cur, job, *, write=False):
    """Take the complete scope before any job, ledger, head or counter lock.

    A materializer keeps its one requested project; financial work expands to
    the affected ledger projects. Re-derive after waiting, never upgrade a guard.
    """
    from .flow_leaf_projection import source_record_scope
    from .repository import MutationRejected

    request = job.get("request_scope") or {}
    if not isinstance(request, Mapping):
        raise ReadModelUnavailable("project publication request scope is malformed")
    organizations = [value["org_id"] for value in (job, request) if "org_id" in value]
    if (any(not isinstance(value, str) or not value.strip() for value in organizations)
            or len(set(organizations)) > 1):
        raise ReadModelUnavailable("project publication organization is inconsistent")
    org_id = organizations[0] if organizations else "local"
    selected = _projects(job.get("project_ids") or ())
    if not write and len(selected) != 1:
        raise ReadModelUnavailable("project materialization requires one explicit project")
    exact = projection_write_projects(job) is not None
    repair_global = write and not exact and await _global_repair_required(cur, org_id)
    if write and (projection_global_write(job) or repair_global):
        guard = await acquire_scope(cur, DependencyScope(org_id=org_id, global_write=True,
                                                        project_ids=selected), write=True)
    else:
        records = source_record_scope(dict(job)) or () if write else ()
        scope = _explicit_projection_scope(await _requested_scope(
            cur, org_id, selected, records, write, exact_write=exact), job)
        guard = await acquire_scope(cur, scope, write=write)
        current = _explicit_projection_scope(await _requested_scope(
            cur, org_id, selected, records, write, exact_write=exact), job)
        if current != scope or write and not exact and await _global_repair_required(cur, org_id):
            raise MutationRejected(409, "project_scope_changed", "Project inputs changed; retry the complete operation")
        if write and not exact:
            job["project_ids"] = list(scope.project_ids)
    job["_dependency_guard"] = guard
    return guard


def _scope_payload(scope):
    return {"project_ids": list(scope.project_ids),
            "source_records": [list(record) for record in scope.source_records],
            "flow_numbers": list(scope.flow_numbers), "ramp": scope.ramp}


async def capture_project_input_proofs(cur, *, org_id, project_ids, guard, snapshot=None, include_hash=True,
                                      financial_only=False):
    """Seal input keys; a caller adding publication metadata can defer hashing."""
    from .repository import MutationRejected

    selected = _projects(project_ids)
    if not isinstance(guard, ScopeGuard) or guard.scope.org_id != org_id:
        raise ReadModelUnavailable("project publication input guard is missing")
    await validate_projection_scope(cur, guard)
    if not selected:
        return {}
    if snapshot is None:
        scopes = _batch_scopes(await _scope_inputs(cur, org_id, projects=selected), org_id, selected)
    else:
        if (not isinstance(snapshot, ProjectPublicationInputSnapshot) or snapshot.scope != guard.scope
                or not set(selected) <= snapshot.project_scopes.keys()):
            raise ReadModelUnavailable("prepared project input scopes do not match the publication guard")
        # The final lock acquisition compared all RR keys before incrementing,
        # then re-derived this entire scope. Seal its actual post-write vector.
        scopes = {project: snapshot.project_scopes[project] for project in selected}
    keys = {"global", *(key for scope in scopes.values() for key in scope.keys)}
    if (snapshot is not None or not guard.scope.global_write) and not (keys - {"global"}) <= set(guard.scope.keys):
        raise MutationRejected(409, "dependency_scope_expanded", "Publication input scope changed; retry the complete operation")
    if snapshot is None:
        await cur.execute("select scope_key,revision from business_dependency_revisions "
                          "where org_id=%s and scope_key=any(%s::text[])", (org_id, sorted(keys)))
        versions = _version_rows(await cur.fetchall(), keys)
        await validate_projection_scope(cur, guard)
    else:
        # No database access or await follows the entry validation on this
        # branch. The publisher still independently checks the full vector.
        versions = dict(guard.versions)
    results = {}
    for project, scope in scopes.items():
        # Candidate/read locks protect preparation, but their versions do not
        # turn foreign costs into this project's financial inputs. Every
        # financial writer advances the owning project (or legacy global) key.
        proof_keys = ("global", f"project:{project}") if financial_only else ("global", *scope.keys)
        proof = {"schema_version": 1, "org_id": org_id, "project_id": project,
                 "inputs": {"rules": _FINANCIAL_SCOPE_RULES if financial_only else _SCOPE_RULES,
                            "scope": _scope_payload(scope),
                            "versions": {key: versions[key] for key in proof_keys}}}
        results[project] = {"proof": proof}
        if include_hash:
            results[project]["hash"] = canonical_content_hash(proof)
    return results


def _version_rows(rows, keys):
    values = {key: 0 for key in keys}
    seen = set()
    for row in rows:
        key, revision = row["scope_key"], row["revision"]
        if key not in values or key in seen or type(revision) is not int or revision < 0:
            raise ReadModelUnavailable("project dependency versions are malformed")
        seen.add(key)
        values[key] = revision
    return values


def _proof_versions(proof, *, org_id, project_id):
    try:
        if (not isinstance(proof, dict) or type(proof["schema_version"]) is not int
                or proof["schema_version"] not in (1, 2) or proof["org_id"] != org_id
                or proof["project_id"] != project_id):
            raise ValueError
        inputs = proof["inputs"]
        if (not isinstance(inputs, dict) or set(inputs) != {"rules", "scope", "versions"}
                or inputs["rules"] not in {_SCOPE_RULES, _FINANCIAL_SCOPE_RULES}):
            raise ValueError
        payload = inputs["scope"]
        if not isinstance(payload, dict) or set(payload) != {"project_ids", "source_records", "flow_numbers", "ramp"}:
            raise ValueError
        if any(not isinstance(payload[key], list) for key in ("project_ids", "source_records", "flow_numbers")):
            raise ValueError
        if type(payload["ramp"]) is not bool:
            raise ValueError
        projects = _projects(payload["project_ids"])
        numbers = _projects(payload["flow_numbers"])
        records = payload["source_records"]
        if any(not isinstance(record, list) or len(record) != 2
               or any(not isinstance(value, str) or not value for value in record) for record in records):
            raise ValueError
        scope = DependencyScope(org_id=org_id, project_ids=projects,
            source_records=tuple(sorted({tuple(record) for record in records})),
            flow_numbers=numbers, ramp=payload["ramp"])
        if project_id not in projects or _scope_payload(scope) != payload:
            raise ValueError
        versions = inputs["versions"]
        expected_keys = ({"global", f"project:{project_id}"} if inputs["rules"] == _FINANCIAL_SCOPE_RULES
                         else {"global", *scope.keys})
        if (not isinstance(versions, dict) or set(versions) != expected_keys
                or any(type(value) is not int or value < 0 for value in versions.values())):
            raise ValueError
        return versions
    except (KeyError, TypeError, ValueError) as exc:
        raise ReadModelUnavailable("project financial input proof is malformed") from exc


def project_input_proofs_are_current(fetchall, *, org_id, proofs_by_project):
    """One query validates a summary's entire input vector under its read guard."""
    if not isinstance(proofs_by_project, Mapping):
        raise ReadModelUnavailable("project financial input proofs are malformed")
    selected = _projects(proofs_by_project)
    expected = {project: _proof_versions(proofs_by_project[project], org_id=org_id, project_id=project)
                for project in selected}
    keys = {key for versions in expected.values() for key in versions}
    if not keys:
        return {}
    rows = fetchall("select scope_key,revision from business_dependency_revisions "
                    "where org_id=%s and scope_key=any(%s::text[])", (org_id, sorted(keys)))
    current = _version_rows(rows, keys)
    for index, versions in enumerate(expected.values()):
        bad = [(key.partition(":")[0], value, current[key]) for key, value in versions.items() if current[key] != value]
        if bad:
            print("CHECK-DIFFERENCE", index, bad, flush=True)
    return {project: all(current[key] == value for key, value in versions.items())
            for project, versions in expected.items()}


def project_input_proof_is_current(fetchall, *, org_id, project_id, proof):
    return project_input_proofs_are_current(fetchall, org_id=org_id,
                                           proofs_by_project={project_id: proof})[project_id]
