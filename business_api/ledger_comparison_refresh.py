"""Refresh saved ledger annotations with the background project publication."""

from dataclasses import replace

from costflow.services.financial_ledger import (
    EXCLUDED,
    MATCHED,
    MAX_COMPARISON_LINKS,
    MISMATCH,
    MISSING_PAYMENT,
    PENDING,
    RULE_VERSION,
    compare_ledger,
    ledger_group_content_hash,
)

from .change_events import canonical_content_hash
from .financial_ledger_accounting import (
    _lines,
    ledger_flow_input_coverage,
    load_flow_comparison_context,
    read_ledger,
)
from .job_control import checkpoint_job
from .ledger_projection import comparison_content_hash, store_comparisons
from .read_models import ReadModelUnavailable


def _annotations(results, lines, groups, costs, flags, project_id):
    line_map = {line.line_id: line for line in lines}
    by_group = {group.group_id: group for group in groups}
    output = {}
    references_by_target = {}
    reference_count = 0
    for result in results:
        if result.status in {MATCHED, MISMATCH} and any(
            (by_group[identity].source_key, record) in flags
            for identity in result.group_ids for record in by_group[identity].record_keys
        ):
            result = replace(result, status=EXCLUDED)
        references = [{"line_id": identity, "sheet": line_map[identity].sheet,
                       "row_number": line_map[identity].row_number} for identity in result.line_ids]
        leaves = set(result.leaf_ids)
        if result.status == PENDING:
            leaves.update(leaf for identity in result.candidate_ids for leaf in by_group[identity].leaf_ids
                          if by_group[identity].project_id == project_id)
        targets = [("flow", leaf) for leaf in sorted(leaves)]
        targets.extend(("off_process", costs[identity]) for identity in result.line_ids if identity in costs)
        targets = list(dict.fromkeys(targets))
        reference_count += max(1, len(references)) * len(targets)
        if reference_count > MAX_COMPARISON_LINKS:
            raise ReadModelUnavailable("ledger comparison references exceed the bounded analysis input; review ambiguous payments")
        for kind, row_id in targets:
            overlap = kind == "off_process" and result.status in {MATCHED, MISMATCH, EXCLUDED}
            row = {"row_kind": kind, "row_id": row_id, "status": PENDING if overlap else result.status,
                   "ledger_amount": result.ledger_amount, "flow_amount": result.flow_amount,
                   "project_names": list(result.project_names),
                   "reason": "existing_cost_requires_review" if overlap else result.reason}
            key = (kind, row_id)
            previous = output.get(key)
            refs = references_by_target.setdefault(key, {})
            if previous and (previous != row or any(refs.get(item["line_id"]) != item for item in references)):
                row.update(status=PENDING, ledger_amount=None, flow_amount=None,
                           reason="candidate_claimed_by_multiple_payments")
            refs.update((item["line_id"], item) for item in references)
            output[key] = row
    for key, row in output.items():
        refs = references_by_target[key]
        row["line_refs"] = [refs[identity] for identity in sorted(refs)]
    return list(output.values())


async def refresh_ledger_comparisons(cur, job, *, input_generation=None, org_id="local"):
    """Refresh only ledger projects fenced by the caller's dependency scope."""
    from .analysis_projections import _ANALYSIS_INPUT_ROW_LIMIT
    from .dependency_scopes import lock_projection_scope
    from .project_analysis_outputs import _build_with_transaction_reader

    guard = await lock_projection_scope(cur, job)
    capture_deltas = job.get("_edit_mutation_scope") is not None
    if capture_deltas:
        job["_ledger_comparison_deltas"] = {}
        job["_ledger_comparison_node_changes"] = {}
    scope = guard.scope
    # An explicit comparison write set may be narrower than the dependency
    # read closure. Keep foreign candidates readable without publishing them.
    comparison_projects = (scope.project_ids if scope.comparison_project_ids is None
                           else scope.comparison_project_ids)
    await cur.execute(
        """select ledger.project_id from business_financial_ledgers ledger
        join cloud_project_master project on project.org_id=ledger.org_id and project.project_id=ledger.project_id
        where ledger.org_id=%s and coalesce(project.is_deleted,0)=0
          and (%s or ledger.project_id=any(%s::text[])) order by ledger.project_id limit %s""",
        (org_id, scope.global_write and scope.comparison_project_ids is None,
         list(comparison_projects), _ANALYSIS_INPUT_ROW_LIMIT + 1),
    )
    projects = [row["project_id"] for row in await cur.fetchall()]
    if len(projects) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("saved ledger projects exceed the bounded analysis input")
    await cur.execute("select scope_key,revision from business_dependency_revisions where org_id=%s "
                      "and scope_key=any(%s::text[])", (org_id, [f"comparison:{project}" for project in projects]))
    revisions = {row["scope_key"]: int(row["revision"]) for row in await cur.fetchall()}
    global_revision = dict(guard.versions)["global"]
    hashes = {project: canonical_content_hash({"rules": RULE_VERSION, "shared": global_revision,
        "project": revisions.get(f"comparison:{project}", 0)}) for project in projects}
    job["_ledger_comparison_input_hashes"] = hashes
    plan = job.get("_deferred_prepared")
    if plan is None:
        await cur.execute("select project_id,manifest->>'ledger_comparison_input_hash' as input_hash "
                          "from business_project_analysis_heads where org_id=%s and project_id=any(%s::text[])",
                          (org_id, projects))
        published = {row["project_id"]: row["input_hash"] for row in await cur.fetchall()}
        projects = [project for project in projects if published.get(project) != hashes[project]]
    else:
        # Deferred financial authority exists before any desktop head. Its
        # sealed comparison identity is the cache anchor. The worker already
        # checked every RR input token before the guard's own version bump.
        from .project_analysis_outputs import PreparedFinancialPublication

        if not isinstance(plan, PreparedFinancialPublication):
            raise ReadModelUnavailable("ledger publication has no prepared financial inputs")
        original_versions = dict(plan.snapshot.versions)
        await cur.execute("select project_id,input_proof,input_hash from business_project_financial_snapshot_read "
                          "where org_id=%s and project_id=any(%s::text[]) and output_revision="
                          "(select max(output_revision) from business_project_rollup_outputs)", (org_id, projects))
        cached = {}
        for row in await cur.fetchall():
            proof = row["input_proof"]
            if proof is None and row["input_hash"] is None:
                continue  # A legacy publication cannot certify a deferred cache.
            if (not isinstance(proof, dict) or canonical_content_hash(proof) != row["input_hash"]
                    or proof.get("org_id") != org_id or proof.get("project_id") != row["project_id"]
                    or not isinstance(proof.get("publication"), dict)):
                raise ReadModelUnavailable("ledger financial input seal is malformed")
            original_hash = canonical_content_hash({"rules": RULE_VERSION, "shared": original_versions["global"],
                "project": original_versions.get(f"comparison:{row['project_id']}", 0)})
            publication = proof["publication"]
            if publication.get("ledger_comparison_input_hash") == original_hash:
                cached[row["project_id"]] = publication.get("ledger_comparison_hash")
        if cached:
            await cur.execute("select project_id,row_kind,row_id,status,ledger_amount,flow_amount,line_refs,project_names,reason "
                              "from business_financial_ledger_comparisons where org_id=%s "
                              "and project_id=any(%s::text[]) and is_deleted=0 limit %s",
                              (org_id, sorted(cached), _ANALYSIS_INPUT_ROW_LIMIT + 1))
            stored = await cur.fetchall()
            if len(stored) > _ANALYSIS_INPUT_ROW_LIMIT:
                raise ReadModelUnavailable("cached ledger comparisons exceed the bounded analysis input")
            grouped = {project: [] for project in cached}
            for row in stored:
                grouped[row["project_id"]].append(row)
            cached = {project: digest for project, digest in cached.items()
                      if comparison_content_hash(grouped[project]) == digest}
        projects = [project for project in projects if project not in cached]
    changed = set()
    if projects:
        if not (await ledger_flow_input_coverage(cur, scope, ledger_project_ids=projects))["complete"]:
            raise ReadModelUnavailable("ledger comparison awaits complete Flow publication")
        rows, groups, aliases = await load_flow_comparison_context(cur, org_id=org_id, scope=scope, ledger_project_ids=projects)
        del rows
        flow_hash = ledger_group_content_hash(groups)
        candidates_hash = ledger_group_content_hash(groups, include_dynamic=False)
    for index, project_id in enumerate(projects):
        await checkpoint_job(job, stage="ledger_comparisons", current=index, total=len(projects))
        ledger = await read_ledger(cur, project_id, org_id=org_id)
        if ledger["rule_version"] != RULE_VERSION:
            raise ReadModelUnavailable("saved ledger comparison rules require review")
        lines = _lines(ledger["ledger_lines"])
        context = ledger.get("import_context") or {}
        prior = context.get("prior_links") or {}
        decisions_current = (context.get("comparison_candidates_hash") == candidates_hash
                             or ledger["flow_content_hash"] == flow_hash)
        decisions = {prior.get(key, key) if prior.get(key) != "new" else key: value
                     for key, value in (context.get("decisions") or {}).items()}
        stale_decisions = {key: value for key, value in decisions.items() if value != "no_match"} if not decisions_current else {}
        if not decisions_current:
            decisions = {}
        await cur.execute(
            """select flag.source_key,flag.record_key from business_financial_ledger_flags flag
            join cell_state cell on cell.org_id=flag.org_id and cell.record_id=flag.record_id
              and cell.column='include_in_dynamic' and cell.revision=flag.applied_revision
            where flag.org_id=%s and flag.project_id=%s and not flag.retired and coalesce(cell.is_deleted,0)=0 limit %s""",
            (org_id, project_id, _ANALYSIS_INPUT_ROW_LIMIT + 1),
        )
        flag_rows = await cur.fetchall()
        if len(flag_rows) > _ANALYSIS_INPUT_ROW_LIMIT:
            raise ReadModelUnavailable("ledger inclusion links exceed the bounded analysis input")
        flags = {(row["source_key"], row["record_key"]) for row in flag_rows}
        await cur.execute(
            """select link.line_id,link.cost_id from business_financial_ledger_links link
            join cloud_off_process_cost cost on cost.org_id=link.org_id and cost.id=link.cost_id
              and cost.project_id=link.project_id and coalesce(cost.is_deleted,0)=0
            where link.org_id=%s and link.project_id=%s and not link.retired limit %s""",
            (org_id, project_id, _ANALYSIS_INPUT_ROW_LIMIT + 1),
        )
        cost_rows = await cur.fetchall()
        if len(cost_rows) > _ANALYSIS_INPUT_ROW_LIMIT:
            raise ReadModelUnavailable("ledger cost links exceed the bounded analysis input")
        costs = {row["line_id"]: row["cost_id"] for row in cost_rows}

        def build(_fetchall, lines=lines, project_id=project_id, decisions=decisions,
                  stale_decisions=stale_decisions, costs=costs, flags=flags):
            results = compare_ledger(lines, groups, project_id=project_id, complete=True,
                                     aliases=aliases, decisions=decisions)
            group_ids = {group.group_id for group in groups}
            results = [replace(result, status=PENDING, group_ids=(), leaf_ids=(),
                               candidate_ids=tuple(sorted(set(result.candidate_ids) | set(result.group_ids) | {
                                   stale_decisions[key] for key in result.line_ids
                                   if stale_decisions.get(key) in group_ids})), reason="selected_candidate_is_stale")
                       if any(key in stale_decisions for key in result.line_ids) else result for result in results]
            referenced = {identity for result in results if result.line_ids
                          for identity in (*result.group_ids, *result.candidate_ids)}
            results = [result for result in results if result.status != MISSING_PAYMENT
                       or not referenced.intersection(result.group_ids)]
            return _annotations(results, lines, groups, costs, flags, project_id)

        if context.get("decision_protocol") == "ledger_decisions.v1":
            from .ledger_decision_accounting import published_comparisons

            manual_results, manual_groups = await published_comparisons(cur, ledger, context, org_id=org_id)
            annotations = _annotations(manual_results, lines, manual_groups, costs, set(), project_id)
        else:
            annotations = await _build_with_transaction_reader(cur, build)
        await cur.execute(
            """select row_kind,row_id,status,ledger_amount,flow_amount,line_refs,project_names,reason
            from business_financial_ledger_comparisons where org_id=%s and project_id=%s and is_deleted=0 limit %s""",
            (org_id, project_id, _ANALYSIS_INPUT_ROW_LIMIT + 1),
        )
        previous = await cur.fetchall()
        if max(len(previous), len(annotations)) > _ANALYSIS_INPUT_ROW_LIMIT:
            raise ReadModelUnavailable("ledger comparison exceeds the bounded analysis input")
        base_hash, target_hash = comparison_content_hash(previous), comparison_content_hash(annotations)
        if base_hash != target_hash:
            changes = await store_comparisons(cur, org_id=org_id, project_id=project_id, revision=ledger["revision"], rows=annotations)
            if capture_deltas:
                changed_keys = {(item["row_kind"], item["row_id"]) for item in changes if item["action"] == "upsert"}
                job["_ledger_comparison_deltas"][project_id] = {
                    "schema_version": "ledger_comparison_delta.v1", "project_id": project_id,
                    "base_hash": base_hash, "target_hash": target_hash,
                    "upserts": [{**row, **{key: str(row[key]) if row[key] is not None else None
                                           for key in ("ledger_amount", "flow_amount")}}
                                for row in annotations if (row["row_kind"], row["row_id"]) in changed_keys],
                    "deletes": [{"row_kind": item["row_kind"], "row_id": item["row_id"]}
                                for item in changes if item["action"] == "delete"],
                }
                from costflow.services.project_bucket_hash import project_comparison_node_changes

                job["_ledger_comparison_node_changes"][project_id] = project_comparison_node_changes(
                    previous, job["_ledger_comparison_deltas"][project_id])
            changed.add(project_id)
    return changed
