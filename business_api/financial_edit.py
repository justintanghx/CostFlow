"""Exact leaf contribution patches over the shared authoritative calculation."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC
from decimal import Decimal

from .project_rollup_jobs import (
    ProjectFinancialInputs,
    compute_project_financial_pair,
    load_project_financial_inputs,
    project_financial_detail_values,
)


@dataclass(frozen=True)
class EditImpact:
    before: dict
    after: dict
    field: str
    project_ids: tuple[str, ...]
    financial_changed: bool


@dataclass(frozen=True)
class FinancialPatch:
    inputs: ProjectFinancialInputs
    changed_project_ids: tuple[str, ...]
    result: tuple | None


@dataclass(frozen=True)
class ScalarEditPreparation:
    field: str
    before: dict
    inputs: ProjectFinancialInputs
    snapshot: object
    guard: object
    job: dict
    content_baselines: dict | None = None
    presentation_before: dict | None = None
    contract_contexts: dict | None = None
    flow_image_before: dict | None = None
    flow_reads: tuple = ()
    org_flow_image_before: dict | None = None
    selected_flow_images_before: dict | None = None


def scalar_edit_enabled(body):
    """Staged server rollout; old clients/protocols remain available at cutover."""
    import os

    from .manual_source_amounts import enabled as manual_amounts_enabled
    from .postgres_mutations import _descriptor_field_key

    # Amount changes also change record-wide split-difference warnings. The
    # single-leaf delta cannot publish siblings, so use the existing queued
    # record publication until that protocol can carry the complete group.
    return (os.environ.get("BUSINESS_SCALAR_EDIT_MODE") == "atomic_v1"
            and body.entity_type == "split_row" and body.operation == "update"
            and _descriptor_field_key(body) in _FIELDS
            and not (manual_amounts_enabled() and _descriptor_field_key(body) == "split_amount"))


def scalar_committed_delta(prepared, publication, *, client_mutation_id):
    """Project-scoped business patches; no initiating user's permission grants.

    Financial hashes identify these value bodies only. They are not FLOW bucket
    roots, whose protocol/cache integration is a separate publication contract.
    """
    from costflow.services.project_facts import cost_code_dictionary_ref, split_project_flow_values
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

    from .change_events import canonical_content_hash
    from .project_facts_publication import unrecognized_scope_authority

    before, after = prepared.before, publication["leaf"]
    previous = {project: entry["values"] for project, entry in prepared.snapshot.financial_baseline.items()}
    current = publication["financial_values"]
    projects = {}
    dictionary_refs = {"cost_code_dict": cost_code_dictionary_ref(prepared.inputs.cost_code_rows)}
    for project in sorted({before["project_id"], after["project_id"], *current}):
        item = {"upserted_leaves": [after] if after["project_id"] == project else [],
                "deleted_leaf_ids": [before["row_id"]] if before["project_id"] == project != after["project_id"] else [],
                "edited_field": prepared.field,
                "base_leaf_revision": before["output_revision"] if before["project_id"] == project else None,
                "target_leaf_revision": after["output_revision"], "dictionary_refs": dictionary_refs}
        item["flow_identity_delta"] = {"schema_version": "project_flow_identity_delta.v1", "project_id": project,
            "target_revision": str(publication["flow_revision"]),
            "record_count_delta": publication.get("record_count_deltas", {}).get(project, 0)}
        flow_before, flow_after = prepared.flow_image_before, publication["flow_image_after"]
        item["flow_leaf_change"] = {
            "schema_version": "flow_leaf_change.v1", "project_id": project, "row_id": after["row_id"],
            "normalization_scope": {"scope_key": project, "project_ids": [project],
                                    "presentation_contract_version": PRESENTATION_CONTRACT_VERSION},
            "base_row_hash": canonical_content_hash(flow_before) if before["project_id"] == project else None,
            "target_row_hash": canonical_content_hash(flow_after) if after["project_id"] == project else None,
            "upsert": flow_after if after["project_id"] == project else None,
        }
        item["flow_rollup_after"] = publication["flow_rollups_after"].get(project)
        item["flow_footer_delta"] = scalar_flow_footer_delta(
            before, after, project_id=project,
            flow_amount=flow_after["values"]["flow_amount"],
            record_count_delta=publication.get("record_count_deltas", {}).get(project, 0))
        if project in publication.get("flow_scope_patches", {}):
            item["flow_scope_patches"] = publication["flow_scope_patches"][project]
        item["scope_header_authority"] = unrecognized_scope_authority()
        if project in publication.get("project_bindings", {}):
            item["project_binding"] = publication["project_bindings"][project]
        if project in publication.get("content_deltas", {}):
            item["content_delta"] = publication["content_deltas"][project]
        if "presentation_leaf" in publication:
            item["presentation_schema"] = "project_flow_input.v1"
            item["presentation_leaf"] = publication["presentation_leaf"] if after["project_id"] == project else None
            item["presentation_authority"] = publication["presentation_authority"] if after["project_id"] == project else None
            item["normalized_presentation_leaf"] = publication["normalized_presentation_leaf"] if after["project_id"] == project else None
            item["display_context_refs"] = {"contracts": publication["contract_context_refs"][project]}
            item["source_record"] = split_project_flow_values(publication["normalized_presentation_leaf"])[0]
        if "supplier_master_delta" in publication:
            item["supplier_master_delta"] = (publication["supplier_master_delta"] if after["project_id"] == project else
                {"schema_version": "project_supplier_delta.v1", "checked_vendor_ids": [], "masters": [], "authority": {}})
        if project in current:
            old, new = previous[project], current[project]
            old_facts = {row["cost_code"]: row for row in old["financial_by_cost_code"]}
            new_facts = {row["cost_code"]: row for row in new["financial_by_cost_code"]}
            item["financial"] = {
                "base_revision": old["financial_output_revision"], "target_revision": new["financial_output_revision"],
                "value_hash_schema": "project_values.v1",
                "base_value_hash": canonical_content_hash(old), "target_value_hash": canonical_content_hash(new),
                "changed_values": {key: value for key, value in new.items()
                    if key != "financial_by_cost_code" and (key not in old or old[key] != value)},
                "deleted_value_keys": sorted(old.keys() - new.keys()),
                "upserted_cost_facts": [new_facts[code] for code in sorted(new_facts)
                    if new_facts[code] != old_facts.get(code)],
                "cost_fact_positions": {row["cost_code"]: index for index, row in enumerate(new["financial_by_cost_code"])
                    if row != old_facts.get(row["cost_code"])},
                "deleted_cost_codes": sorted(old_facts.keys() - new_facts.keys())}
        elif project in publication.get("unchanged_financial_refs", {}):
            item["unchanged_financial_ref"] = publication["unchanged_financial_refs"][project]
        if project in prepared.job.get("_ledger_comparison_deltas", {}):
            item["ledger_comparison_delta"] = prepared.job["_ledger_comparison_deltas"][project]
        projects[project] = item
    return {"schema_version": "scalar_edit.v1", "operation_id": prepared.job["operation_id"],
            "client_mutation_id": client_mutation_id, "projects": projects,
            "flow_publication": {"schema_version": "flow_publication_binding.v1",
                "output_revision": publication["flow_revision"], "generated_at": publication["flow_created_at"]}}


def scalar_flow_footer_delta(before, after, *, project_id, flow_amount, record_count_delta):
    """Project-local visible totals; source membership is resolved by the server.

    A project delta must not be summed into an organization flow-amount total:
    one source may still have leaves in several selected projects.
    """
    from .postgres_read_models import _flow_amount_cent_value, _flow_split_cent_value

    if (project_id not in {before["project_id"], after["project_id"]}
            or type(record_count_delta) is not int or record_count_delta not in {-1, 0, 1}):
        raise ValueError("scalar FLOW footer scope is invalid")
    old = _flow_split_cent_value(before["split_amount"]) if before["project_id"] == project_id else Decimal(0)
    new = _flow_split_cent_value(after["split_amount"]) if after["project_id"] == project_id else Decimal(0)
    split_delta = new - old
    flow_delta = _flow_amount_cent_value(flow_amount) * record_count_delta
    return {"schema_version": "project_flow_footer_delta.v1", "project_id": project_id,
        "flow_amount": format(flow_delta if flow_delta else Decimal(0), ".2f"),
        "split_amount": format(split_delta if split_delta else Decimal(0), ".2f"),
        "leaf_count_delta": int(after["project_id"] == project_id) - int(before["project_id"] == project_id)}


async def prepare_scalar_edit(cur, body, user, *, operation_id):
    """Capture server authority before the existing typed mutation is applied.

    The repository still owns request authorization, OCC, idempotency, history,
    audit and commit. Call before its row locks, in that same transaction.
    """
    from .deferred_project_publication import read_project_input_statuses
    from .dependency_scopes import mutation_changes_candidates, mutation_scope
    from .postgres_mutations import _descriptor_field_key
    from .project_analysis_outputs import _build_with_transaction_reader
    from .project_publication_inputs import (
        capture_project_publication_snapshot,
        lock_project_publication_snapshot,
    )
    from .read_models import ReadModelUnavailable

    field = _descriptor_field_key(body)
    from .manual_source_amounts import enabled as manual_amounts_enabled

    if manual_amounts_enabled() and field == "split_amount":
        raise ValueError("manual amount warnings require record publication")
    if (body.entity_type != "split_row" or body.operation != "update" or field not in _FIELDS
            or user.org_id != "local" or not operation_id):
        raise ValueError("scalar preparation requires a supported deployment leaf edit")
    from .contract_allocation_edits import ALLOCATION_INPUT_FIELDS, requires_contract_reattribution

    if field in ALLOCATION_INPUT_FIELDS | {"recognized_vendor_name", "attributed_contract", "include_in_dynamic"}:
        candidate = await read_financial_edit_leaf(cur, org_id=user.org_id, row_id=body.entity_id)
        if field in {"attributed_contract", "include_in_dynamic"} and (candidate.get("contract_allocation") or {}).get("source_item_id"):
            return None
        if requires_contract_reattribution(candidate, field, body.payload.get("new_value")):
            # Keep the typed transaction/history intact and let its existing
            # bounded jobs rebuild attribution before publishing financials.
            return None
    scope = await mutation_scope(cur, (body,), user)
    if scope.global_write or scope.write_project_ids is None:
        raise ValueError("scalar preparation requires resolved leaf ownership")
    projects = scope.write_project_ids
    from .project_rollup_jobs import hidden_cost_projects

    if await hidden_cost_projects(cur, user.org_id, projects):
        # Hidden projects may lack a financial baseline. The ordinary edit
        # persists FLOW and recomputes any visible side of a project move.
        return None
    job = {"job_id": "scalar:" + operation_id, "operation_id": operation_id,
        "job_type": "recalculate_project_rollups", "project_ids": list(projects),
        "_edit_mutation_scope": scope, "request_scope": {
            "scope_version": 2, "scope_kind": "records", "global_reason": None,
            "source_records": [{"source_key": source, "record_key": record} for source, record in scope.source_records],
            "write_project_ids": list(projects), "comparison_project_ids": list(scope.comparison_project_ids or ()),
            "candidate_change": mutation_changes_candidates(body), "requires_supplier_rollup": False}}
    snapshot = await capture_project_publication_snapshot(cur, job, write=True)
    statuses = await _build_with_transaction_reader(cur, lambda fetchall:
        read_project_input_statuses(fetchall, org_id=user.org_id, project_ids=projects,
                                   include_financial_values=False)) if projects else {}
    for project in projects:
        if statuses[project]["state"] != "ready" or project not in snapshot.financial_baseline:
            raise ReadModelUnavailable("scalar edit requires a current sealed financial baseline")
    flow_reads = ()
    before = None
    if field in {"remark", "split_amount", "recognized_cost_code", "include_in_dynamic", "recognized_vendor_name", "attributed_contract"}:
        from .scalar_flow_content import capture_scalar_flow_baselines

        before = await read_financial_edit_leaf(cur, org_id=user.org_id, row_id=body.entity_id)
        flow_reads = await capture_scalar_flow_baselines(cur, user=user, leaf=before)
    guard = await lock_project_publication_snapshot(cur, job, snapshot)
    if before is None:
        before = await read_financial_edit_leaf(cur, org_id=user.org_id, row_id=body.entity_id)
    if requires_contract_reattribution(before, field, body.payload.get("new_value")):
        return None  # Recheck the locked image if attribution changed during capture.
    inputs = await load_project_financial_inputs(cur, projects, org_id=user.org_id)
    if not projects:
        from .project_rollup_jobs import load_project_cost_code_rows

        # Notes do not load/recompute financial projects, but their display
        # and dictionary receipt must use the same dictionary as full views.
        inputs = replace(inputs, cost_code_rows=await load_project_cost_code_rows(cur, org_id=user.org_id))
    await cur.execute("select project_id,manifest->>'root' as root,edit_metadata "
                      "from business_project_content_heads where org_id=%s and project_id=any(%s::text[]) "
                      "and manifest->>'schema'='project_bucket_root.v2' and edit_metadata is not null "
                      "order by project_id for update", (user.org_id, sorted({before["project_id"], *projects})))
    content_baselines = {row["project_id"]: {"root": row["root"], "metadata": row["edit_metadata"]}
                         for row in await cur.fetchall()}
    presentation_before, contract_contexts = None, None
    if content_baselines:
        from .analysis_projections import read_cost_scope_contract_rows, read_cost_scope_flow_rows

        contract_contexts = await _build_with_transaction_reader(cur, lambda fetchall: {
            project: read_cost_scope_contract_rows(fetchall, org_id=user.org_id, project_ids=(project,))
            for project in sorted({before["project_id"], *projects})})
        previous_rows = await _build_with_transaction_reader(cur, lambda fetchall: read_cost_scope_flow_rows(
            fetchall, org_id=user.org_id, project_ids=(before["project_id"],),
            leaf_identity=(before["source_key"], before["record_key"], before["row_id"]), include_non_dynamic=True))
        if len(previous_rows) != 1 or previous_rows[0]["row_id"] != before["row_id"]:
            raise ReadModelUnavailable("scalar content baseline leaf is unavailable")
        presentation_before = previous_rows[0]
    flow_image_before = await _read_scalar_flow_image(cur, org_id=user.org_id, leaf=before)
    org_flow_image_before = await _read_scalar_flow_image(cur, org_id=user.org_id, leaf=before, organization=True) if any(
        read.scope.scope_key == "__org__" and not read.scope.project_ids for read, _ in flow_reads) else None
    selected_flow_images_before = {
        selected: (flow_image_before if selected == (before["project_id"],) else
                   await _read_scalar_flow_image(cur, org_id=user.org_id, leaf=before, project_ids=selected))
        for selected in sorted({read.scope.project_ids for read, _ in flow_reads
                                if read.scope.scope_key == "__org__" and read.scope.project_ids})}
    return ScalarEditPreparation(field, before, inputs, snapshot, guard, job, content_baselines,
                                 presentation_before, contract_contexts, flow_image_before, flow_reads, org_flow_image_before, selected_flow_images_before)


async def publish_scalar_edit(cur, prepared: ScalarEditPreparation, *, expected_manual_revision):
    """Finish FLOW and financial authority after the repository's typed write.

    Returns server data for the committed delta; the caller must persist its
    audit/outbox and commit before reporting success or delivering any event.
    """
    from .flow_projection_jobs import publish_scalar_flow_edit
    from .project_analysis_outputs import (
        _publish_project_financial_inputs,
        prepare_financial_publication_from_values,
    )
    from .project_rollup_jobs import PreparedProjectRollup, _load_summary_source_project_tokens

    after, flow = await publish_scalar_flow_edit(cur, before=prepared.before, field=prepared.field,
        expected_manual_revision=expected_manual_revision, guard=prepared.guard, flow_reads=prepared.flow_reads)
    if prepared.field == "remark":
        # The existing record/publication fences protect this display input.
        # Its FLOW generation is monotonic and is not a financial dependency.
        await cur.execute("insert into business_dependency_revisions(org_id,scope_key,revision) values(%s,%s,%s) "
                          "on conflict(org_id,scope_key) do update set revision=excluded.revision",
                          (after["org_id"], "project-display:" + after["project_id"], flow.output_revision))
    patch = compute_financial_patch(prepared.inputs, derive_edit_impact(prepared.before, after, prepared.field))
    prior = {project: entry["values"] for project, entry in prepared.snapshot.financial_baseline.items()}
    tokens = await _load_summary_source_project_tokens(cur, patch.changed_project_ids)
    changed = financial_patch_values(prior, patch,
        source_tokens_by_project={project: tokens.get(project, ()) for project in patch.changed_project_ids})
    projects = prepared.snapshot.financial_project_ids
    revision = prepared.snapshot.financial_revision
    values = {**prior, **changed}
    publication_revisions = {}
    if projects:
        # A no-op amount/code change may advance its input version but must not
        # allocate a new immutable financial body. The shared publisher dedupes
        # equal bodies while sealing the new exact dependency vector.
        financial = PreparedProjectRollup(projects, values, financial_changed=bool(patch.changed_project_ids))
        plan = await prepare_financial_publication_from_values(cur, prepared.snapshot, financial)
        result = await _publish_project_financial_inputs(cur, prepared.job, prepared.guard, plan)
        revision = result.output_revision
        await cur.execute("select project_id,values,output_revision from business_project_financial_current_read "
                          "where org_id=%s and project_id=any(%s::text[])", (prepared.before["org_id"], list(projects)))
        financial_rows = await cur.fetchall()
        values = {row["project_id"]: row["values"] for row in financial_rows}
        publication_revisions.update({row["project_id"]: row["output_revision"] for row in financial_rows})
    from costflow.services.project_facts import project_contract_context_ref

    from .analysis_projections import read_cost_scope_contract_rows, read_cost_scope_flow_rows
    from .project_analysis_outputs import _build_with_transaction_reader

    display_rows = await _build_with_transaction_reader(cur, lambda fetchall: read_cost_scope_flow_rows(
        fetchall, org_id=after["org_id"], project_ids=(after["project_id"],),
        leaf_identity=(after["source_key"], after["record_key"], after["row_id"]), include_non_dynamic=True))
    if len(display_rows) != 1 or display_rows[0]["row_id"] != after["row_id"]:
        raise ValueError("committed display leaf identity is unavailable")
    from .project_facts_publication import scalar_project_leaf_authority

    context_projects = sorted({prepared.before["project_id"], after["project_id"], *values})
    from .change_events import canonical_content_hash

    # A display-only edit still names the financial generation the client may
    # retain. This read does not create a financial version or financial work.
    unchanged_refs = {}
    unchanged_values = {}
    unchanged_projects = sorted(set(context_projects) - values.keys())
    if unchanged_projects:
        await cur.execute("select project_id,values,output_revision from business_project_financial_current_read "
                          "where org_id=%s and project_id=any(%s::text[])", (after["org_id"], unchanged_projects))
        financial_rows = await cur.fetchall()
        unchanged_refs = {row["project_id"]: {"value_hash_schema": "project_values.v1",
            "value_hash": canonical_content_hash(row["values"]),
            "revision": row["values"]["financial_output_revision"]} for row in financial_rows}
        publication_revisions.update({row["project_id"]: row["output_revision"] for row in financial_rows})
        unchanged_values = {row["project_id"]: row["values"] for row in financial_rows}
    contract_contexts = dict(prepared.contract_contexts or {})
    missing_contexts = sorted(set(context_projects) - contract_contexts.keys())
    contract_contexts.update(await _build_with_transaction_reader(cur, lambda fetchall: {
        project: read_cost_scope_contract_rows(fetchall, org_id=after["org_id"], project_ids=(project,))
        for project in missing_contexts}) if missing_contexts else {})
    contract_context_refs = {project: project_contract_context_ref(rows, project_id=project)
                             for project, rows in contract_contexts.items()}
    # Comparisons are refreshed by the same publication transaction above.
    # Read this leaf's current annotation, never borrow it from a cached view.
    await cur.execute("select row_kind,row_id,status,ledger_amount,flow_amount,line_refs,project_names,reason "
                      "from business_financial_ledger_comparisons where org_id=%s and project_id=%s "
                      "and row_kind='flow' and row_id=%s and is_deleted=0",
                      (after["org_id"], after["project_id"], after["row_id"]))
    comparison = await cur.fetchone()
    annotation = {} if comparison is None else {**comparison, **{
        key: str(comparison[key]) if comparison[key] is not None else None for key in ("ledger_amount", "flow_amount")}}
    from costflow.services.project_fact_views import (
        normalize_project_flow_input,
        project_contract_entries,
    )

    normalized = normalize_project_flow_input(display_rows[0],
        entries={row["code"]: row for row in prepared.inputs.cost_code_rows},
        contract_entries=project_contract_entries(contract_contexts[after["project_id"]]),
        ledger_annotations={("flow", after["row_id"]): annotation})
    record_count_deltas = {}
    supplier_delta = {}
    if prepared.field in {"recognized_vendor_name", "recognized_project_name", "include_in_dynamic"}:
        from .analysis_projections import read_project_supplier_masters
        from .project_facts_publication import project_supplier_authority

        vendor_ids = [normalized["vendor_id"]] if normalized.get("vendor_id") and normalized["include_in_dynamic"] == "yes" else []
        masters = await _build_with_transaction_reader(cur, lambda fetchall: read_project_supplier_masters(
            fetchall, org_id=after["org_id"], vendor_ids=vendor_ids)) if vendor_ids else []
        supplier_delta["supplier_master_delta"] = {"schema_version": "project_supplier_delta.v1",
            "checked_vendor_ids": vendor_ids, "masters": masters,
            "authority": project_supplier_authority(masters,
                native={"project_id": after["project_id"], "project_ids": [after["project_id"]]})}
    if prepared.before["project_id"] != after["project_id"]:
        await cur.execute("select distinct recognized_project_id from business_flow_projection_leaf_rows "
                          "where org_id=%s and source_key=%s and record_key=%s and is_leaf=true "
                          "and row_id<>%s and recognized_project_id=any(%s::text[])",
                          (after["org_id"], after["source_key"], after["record_key"], after["row_id"],
                           [prepared.before["project_id"], after["project_id"]]))
        peers = {row["recognized_project_id"] for row in await cur.fetchall()}
        record_count_deltas = {prepared.before["project_id"]: 0 if prepared.before["project_id"] in peers else -1,
                               after["project_id"]: 0 if after["project_id"] in peers else 1}
    from datetime import datetime

    generated_at = datetime.now(UTC).isoformat()
    if set(publication_revisions) != set(context_projects):
        raise ValueError("scalar project publication binding is incomplete")
    bindings = {project: {"schema_version": "project_scalar_binding.v1", "project_id": project,
        "project_revision": publication_revisions[project], "flow_revision": flow.output_revision,
        "generated_at": generated_at} for project in context_projects}
    from costflow.services.project_bucket_hash import (
        advance_project_edit_metadata,
        project_financial_node_changes,
        project_leaf_node_changes,
        project_node_key,
    )

    metadata_changes = {project: {"base_root": baseline["root"], **advance_project_edit_metadata(
        baseline["metadata"], bindings[project], project_id=project, record_count_delta=record_count_deltas.get(project, 0))}
        for project, baseline in (prepared.content_baselines or {}).items() if project in bindings}
    financial_nodes = {}
    for project, baseline in (prepared.content_baselines or {}).items():
        if project not in bindings:
            continue
        old = prior[project] if project in prior else unchanged_values[project]
        current = values[project] if project in values else unchanged_values[project]
        old_revision = int(baseline["metadata"][project_node_key("metadata", "revision")]["value"])
        financial_nodes[project] = project_financial_node_changes(
            {"project_id": project, "values": old, "output_revision": old_revision},
            {"project_id": project, "values": current, "output_revision": bindings[project]["project_revision"]})
    leaf_nodes = {}
    presentation_authority = scalar_project_leaf_authority(display_rows[0], cost_code_rows=prepared.inputs.cost_code_rows)
    if prepared.presentation_before is not None and prepared.before["project_id"] == after["project_id"]:
        previous_normalized = normalize_project_flow_input(prepared.presentation_before,
            entries={row["code"]: row for row in prepared.inputs.cost_code_rows},
            contract_entries=project_contract_entries(contract_contexts[after["project_id"]]), ledger_annotations={})
        leaf_nodes[after["project_id"]] = project_leaf_node_changes(previous_normalized, normalized,
            before_authority=scalar_project_leaf_authority(prepared.presentation_before, cost_code_rows=prepared.inputs.cost_code_rows),
            after_authority=presentation_authority)
    content_deltas = {}
    if prepared.field in {"split_amount", "recognized_cost_code", "remark", "attributed_contract",
                          "recognized_vendor_name", "include_in_dynamic"} and after["project_id"] in leaf_nodes:
        # Same-project edits cover source, leaf, finance, suppliers and routes.
        # Cross-project movement still needs source membership and identity patches.
        from .project_content_publication import (
            persist_project_content_patch,
            prepare_project_content_patch,
        )

        project = after["project_id"]
        groups = [metadata_changes[project], financial_nodes[project], leaf_nodes[project]]
        if prepared.field in {"recognized_vendor_name", "include_in_dynamic"}:
            groups.append(await _scalar_supplier_content_changes(cur, previous_normalized, normalized, org_id=after["org_id"]))
        comparison = prepared.job.get("_ledger_comparison_node_changes", {}).get(project)
        if comparison is not None:
            groups.append(comparison)
        content_patch = await prepare_project_content_patch(cur, org_id=after["org_id"], project_id=project,
            expected_root=metadata_changes[project]["base_root"],
            before_nodes=[row for group in groups for row in group["before_nodes"]],
            upserts=[row for group in groups for row in group["upserts"]],
            deletes=[key for group in groups for key in group.get("deletes", [])])
        content_deltas[project] = {"schema_version": "project_content_delta.v1", "root_schema": "project_bucket_root.v2",
            **await persist_project_content_patch(cur, content_patch, operation_id=prepared.job["operation_id"])}
    flow_image_after = await _read_scalar_flow_image(cur, org_id=after["org_id"], leaf=after)
    from .postgres_read_models import PostgresReadModelProvider

    rollup_projects = tuple(sorted({prepared.before["project_id"], after["project_id"]}))
    rollups = await _build_with_transaction_reader(cur, lambda fetchall:
        PostgresReadModelProvider("", org_id=after["org_id"], query_runner=fetchall,
            query_runner_trust_jsonb=True).flow_patch_rollups(project_ids=rollup_projects))
    flow_rollups_after = {row["recognized_project_id"]: row for row in rollups}
    publication = {"leaf": after, "flow_rollups_after": flow_rollups_after, "flow_image_after": flow_image_after, "presentation_leaf": display_rows[0], **supplier_delta, "project_bindings": bindings,
            "metadata_changes": metadata_changes, "financial_node_changes": financial_nodes,
            "comparison_node_changes": prepared.job.get("_ledger_comparison_node_changes", {}),
            "leaf_node_changes": leaf_nodes,
            "content_deltas": content_deltas,
            "unchanged_financial_refs": unchanged_refs,
            "normalized_presentation_leaf": normalized,
            "contract_context_refs": contract_context_refs,
            "presentation_authority": presentation_authority,
            "flow_revision": flow.output_revision, "flow_created_at": flow.created_at, "financial_revision": revision,
            "record_count_deltas": record_count_deltas,
            "changed_project_ids": patch.changed_project_ids, "financial_values": values}
    if prepared.field in {"remark", "split_amount", "recognized_cost_code", "include_in_dynamic", "recognized_vendor_name", "attributed_contract"} and flow.content_baselines:
        from .scalar_flow_content import publish_scalar_flow_scopes

        publication["flow_scope_patches"] = {after["project_id"]: await publish_scalar_flow_scopes(cur,
            admitted=flow.content_baselines, before_image=prepared.flow_image_before, after_image=flow_image_after,
            publication=publication, operation_id=prepared.job["operation_id"],
            financial_changed=prepared.field != "remark",
            org_before_image=prepared.org_flow_image_before,
            selected_before_images=prepared.selected_flow_images_before,
            selected_after_images={
                selected: (flow_image_after if selected == (after["project_id"],) else
                           await _read_scalar_flow_image(cur, org_id=after["org_id"], leaf=after, project_ids=selected))
                for selected in sorted({read.scope.project_ids for read, _, _ in flow.content_baselines
                                        if read.scope.scope_key == "__org__" and read.scope.project_ids})},
            org_after_image=await _read_scalar_flow_image(cur, org_id=after["org_id"], leaf=after, organization=True) if any(
                read.scope.scope_key == "__org__" and not read.scope.project_ids for read, _, _ in flow.content_baselines) else None,
            footer_delta=scalar_flow_footer_delta(prepared.before, after, project_id=after["project_id"],
                flow_amount=0, record_count_delta=0))}
    return publication


async def _read_scalar_flow_image(cur, *, org_id, leaf, organization=False, project_ids=None):
    """Read one normalized FLOW image on the owning financial transaction.

    This is a row image, not a complete scope delta or a cache activation proof.
    Scope roots, changed siblings and shared metadata must be bound separately.
    """
    from .postgres_read_models import PostgresReadModelProvider
    from .project_analysis_outputs import _build_with_transaction_reader
    from .read_models import ReadModelUnavailable
    from .runtime_snapshots import normalize_runtime_snapshot

    def read(fetchall):
        provider = PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall, query_runner_trust_jsonb=True)
        rows = provider.flow_patch_rows(project_ids=(project_ids if project_ids is not None else
            (() if organization else (leaf["project_id"],))), row_ids=(leaf["row_id"],))
        if len(rows) != 1 or rows[0]["row_id"] != leaf["row_id"]:
            raise ReadModelUnavailable("scalar FLOW image is absent from its project")
        return normalize_runtime_snapshot("flow", {"details": rows})["rows"][0]

    return await _build_with_transaction_reader(cur, read)


async def _scalar_supplier_content_changes(cur, before, after, *, org_id):
    """Read only the old/new vendors and membership of their unchanged peers."""
    from costflow.services.project_bucket_hash import project_supplier_node_changes

    from .analysis_projections import read_project_supplier_masters
    from .canonical_cost_facts import canonical_flow_cost_facts_cte
    from .project_analysis_outputs import _build_with_transaction_reader
    from .project_facts_publication import project_supplier_authority

    identities = sorted({row["vendor_id"] for row in (before, after) if row.get("vendor_id")})
    if not identities:
        return {"before_nodes": [], "upserts": [], "deletes": []}
    org, project = org_id, after["project_id"]
    await cur.execute(f"""with {canonical_flow_cost_facts_cte(project_scoped=True)}
        select distinct coalesce(fact.leaf_vendor_id,resolution.recognized_vendor_id,'') as vendor_id
        from canonical_flow_cost_facts fact
        left join business_vendor_resolution_rows resolution on resolution.org_id=fact.org_id
          and resolution.source_key=fact.source_key and resolution.record_key=fact.record_key
        where fact.project_id=%s and fact.row_id<>%s and fact.include_in_dynamic='yes'
          and coalesce(fact.leaf_vendor_id,resolution.recognized_vendor_id,'')=any(%s::text[])
        """, (org, [project], org, project, after["row_id"], identities))
    peers = {row["vendor_id"] for row in await cur.fetchall()}
    masters = await _build_with_transaction_reader(cur, lambda fetchall: read_project_supplier_masters(
        fetchall, org_id=org, vendor_ids=identities))
    def selected(leaf):
        active = peers | ({leaf["vendor_id"]} if leaf.get("vendor_id") and leaf["include_in_dynamic"] == "yes" else set())
        return [master for master in masters if master["vendor_id"] in active]
    old, new = selected(before), selected(after)
    native = {"project_id": project, "project_ids": [project]}
    return project_supplier_node_changes(old, new,
        before_authority=project_supplier_authority(old, native=native),
        after_authority=project_supplier_authority(new, native=native))


def financial_patch_values(prior_values: dict, patch: FinancialPatch, *, source_tokens_by_project: dict) -> dict:
    """Render only changed projects with the full publisher's financial fields.

    Prior bodies and current source tokens must come from the protected edit
    snapshot. New projects without a baseline require initial publication.
    """
    from .postgres_read_models import _summary_values
    from .project_rollup_jobs import COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION

    if not patch.changed_project_ids:
        return {}
    if patch.result is None:
        raise ValueError("financial edit patch has no authoritative calculation")
    facts_by_project, version_ids, row_counts, allocations = patch.result
    result = {}
    for project in patch.changed_project_ids:
        previous = prior_values.get(project)
        if (not isinstance(previous, dict) or previous.get("summary_project_id") != project
                or previous.get("financial_by_cost_code_schema_version") != COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
                or project not in source_tokens_by_project):
            raise ValueError("financial edit requires a current complete project baseline")
        row = {key: previous["summary_" + key] for key in (
            "project_id", "project_name", "project_type", "cost_owner", "latest_progress", "area_type")}
        facts = facts_by_project[project]
        values = {**previous, **_summary_values(row, info={row["area_type"]: previous["summary_area"]},
            budget_amount=float(facts.budget), incurred_amount=float(facts.incurred), paid_amount=float(facts.paid),
            pending_cost_override=facts.pending, pending_cost_note=previous.get("summary_pending_cost_note"))}
        values.update(project_financial_detail_values(project, facts, allocations[project], version_ids[project], row_counts))
        values["summary_source_project_tokens"] = list(source_tokens_by_project[project])
        values.pop("financial_output_revision", None)  # The atomic publisher assigns the committed version.
        result[project] = values
    return result


_FIELDS = frozenset({"recognized_cost_code", "recognized_project_name", "split_amount",
                     "include_in_dynamic", "recognized_vendor_name", "remark", "attributed_contract"})


async def read_financial_edit_leaf(cur, *, org_id: str, row_id: str) -> dict:
    """Resolve one published leaf, using the same contract precedence as rollups."""
    from .canonical_cost_facts import canonical_flow_cost_facts_cte, effective_contract_ids_sql

    # Keep the one-row canonical derivation separate from the outer contract,
    # supplier and dictionary joins. Inlining both join graphs spends more
    # time planning alternatives than executing this indexed singleton read.
    await cur.execute(f"""with {canonical_flow_cost_facts_cte(row_scoped=True, materialized=True)}
        select (select count(*) from canonical_flow_cost_facts_row_leaves) as identity_count,fact.org_id,fact.source_key,fact.record_key,fact.row_id,fact.project_id,
          fact.cost_code,fact.split_amount,fact.include_in_dynamic,fact.output_revision,fact.contract_allocation,
          fact.leaf_vendor_id,fact.leaf_vendor_name,fact.allocation_line_id,
          coalesce(manual.revision,0) as manual_revision,
          coalesce(dictionary.description,fact.recognized_cost_code_desc,'') as cost_code_description,
          fact.recognized_cost_code_state as cost_code_state,
          fact.recognized_project_name as project_name,fact.is_user_modified,fact.warning_flags,fact.remark,
          coalesce(fact.leaf_vendor_id,resolution.recognized_vendor_id,'') as supplier_id,
          coalesce(fact.leaf_vendor_name,resolution.recognized_vendor_name,fact.payee,'') as supplier_name,
          coalesce(manual.leaf_overrides_json,'{{}}') as leaf_overrides_json,
          {effective_contract_ids_sql()} as contract_ids_json,
          (override.row_id is not null) as has_manual_contract_override,
          coalesce(attribution.allocations_json,'[]') as contract_allocations_json
        from canonical_flow_cost_facts fact
        left join cloud_cost_code_dict dictionary on dictionary.org_id=fact.org_id and dictionary.code=fact.cost_code
          and coalesce(dictionary.is_deleted,0)=0
        left join business_vendor_resolution_rows resolution on resolution.org_id=fact.org_id
          and resolution.source_key=fact.source_key and resolution.record_key=fact.record_key
        left join split_rows manual on manual.org_id=fact.org_id and manual.row_id=fact.row_id
          and coalesce(manual.is_deleted,0)=0
        left join cloud_contract_row_overrides override on override.org_id=fact.org_id and override.row_id=fact.row_id
          and coalesce(override.is_deleted,0)=0
        left join business_contract_attribution_rows attribution
          on attribution.org_id=fact.org_id and attribution.row_id=fact.row_id and attribution.project_id=fact.project_id
        where fact.row_id=%s""", (org_id, [row_id], org_id, row_id))
    rows = await cur.fetchall()
    if len(rows) != 1:
        raise ValueError("financial edit leaf authority is unavailable or ambiguous")
    result = dict(rows[0])
    if result.pop("identity_count") != 1:
        raise ValueError("financial edit requires one current leaf identity")
    return result


async def load_financial_inputs(cur, impact: EditImpact, *, guard) -> ProjectFinancialInputs:
    """Bind captured aggregates and the old leaf to an existing transaction guard."""
    from .dependency_scopes import ScopeGuard, validate_projection_scope

    org_id = impact.before["org_id"]
    record = impact.before["source_key"], impact.before["record_key"]
    if (not isinstance(guard, ScopeGuard) or guard.scope.org_id != org_id
            or not set(impact.project_ids) <= set(guard.scope.project_ids)
            or not guard.scope.global_write and record not in guard.scope.source_records):
        raise ValueError("financial edit inputs require the complete dependency guard")
    await validate_projection_scope(cur, guard)
    current = await read_financial_edit_leaf(cur, org_id=org_id, row_id=impact.before["row_id"])
    if current != impact.before:
        raise ValueError("financial edit leaf changed before input capture")
    return await load_project_financial_inputs(cur, impact.project_ids if impact.financial_changed else (), org_id=org_id)


async def write_projected_leaf_edit(cur, *, before: dict, field: str, expected_manual_revision: int,
                                    output_revision: int, guard) -> dict:
    """Stage one typed edit's leaf in the caller's atomic financial transaction.

    This does not publish a FLOW head, financial version or event. It must not
    be used as a standalone successful mutation endpoint.
    """
    from .dependency_scopes import ScopeGuard, validate_projection_scope
    from .flow_leaf_projection import (
        FlowLeafProjectionRow,
        _text,
        _warning_flags,
        project_manual_leaf_update,
    )
    from .manual_source_amounts import enabled as manual_amounts_enabled

    if manual_amounts_enabled() and field == "split_amount":
        raise ValueError("manual amount warnings require record publication")

    record = before["source_key"], before["record_key"]
    held = getattr(cur.connection, "_costflow_dependency_scope", None)
    if (field not in _FIELDS or not isinstance(guard, ScopeGuard) or not held or not held[2]
            or guard.scope.org_id != before["org_id"]
            or not guard.scope.global_write and record not in guard.scope.source_records):
        raise ValueError("projected edit requires the existing write dependency guard")
    await validate_projection_scope(cur, guard)
    await cur.execute("select * from business_flow_projection_leaf_rows where org_id=%s "
                      "and source_key=%s and record_key=%s and row_id=%s for update",
                      (before["org_id"], *record, before["row_id"]))
    persisted = await cur.fetchone()
    if not persisted or persisted["output_revision"] != before["output_revision"]:
        raise ValueError("projected edit before version changed")
    # amount_origin is derived from the manual overlay, not a projection column.
    current = FlowLeafProjectionRow(**{key: persisted[key] for key in FlowLeafProjectionRow.__dataclass_fields__
                                      if key in persisted and key != "amount_origin"})
    current = replace(current, warning_flags=_warning_flags(current.warning_flags))
    await cur.execute("select * from split_rows where org_id=%s and row_id=%s for update",
                      (before["org_id"], before["row_id"]))
    manual = await cur.fetchone()
    if (not manual or manual["revision"] != expected_manual_revision or manual["is_deleted"]
            or manual["record_id"] != current.record_id or manual["record_key"] != current.record_key):
        raise ValueError("projected edit manual revision or identity changed")
    fields = ("row_id", "parent_row_id", "level", "sort_order", "project_name", "cost_code",
              "recognized_project_id", "recognized_project_state", "recognized_project_name",
              "recognized_cost_code", "recognized_cost_code_state", "recognized_cost_code_desc")
    from costflow.services.contract_manual_migration import manual_allocation_protection

    from .manual_source_amounts import amount_origin

    protection = manual_allocation_protection(manual)
    # Full projection canonicalizes nullable raw captions before storing them.
    # Match that boundary without relaxing the scalar identity/structure guard.
    manual_fields = {key: _text(manual[key]) if key in {"project_name", "cost_code"} else manual[key]
                     for key in fields}
    candidate = replace(current, **manual_fields, amount_origin=amount_origin(manual),
                        attribution_locked=protection.attribution_locked,
                        protected_fields=tuple(sorted(protection.protected_fields)),
                        split_amount=_amount(manual["split_amount"]), is_user_modified=bool(manual["is_user_modified"]))
    after = project_manual_leaf_update(current, candidate, output_revision=output_revision)
    if field != "remark" and not guard.scope.global_write:
        required = {f"project:{project}" for project in (current.recognized_project_id, after.recognized_project_id) if project}
        if not required <= set(guard.scope.write_keys):
            raise ValueError("projected edit omits a financial project write lock")
    await cur.execute("""update business_flow_projection_leaf_rows set
        recognized_project_id=%s,recognized_project_state=%s,recognized_project_name=%s,
        recognized_cost_code=%s,recognized_cost_code_state=%s,recognized_cost_code_desc=%s,
        split_amount=%s,is_user_modified=true,contract_allocation=%s::jsonb,output_revision=%s,updated_at=now()
        where org_id=%s and source_key=%s and record_key=%s and row_id=%s and output_revision=%s
        returning row_id""", (after.recognized_project_id, after.recognized_project_state, after.recognized_project_name,
        after.recognized_cost_code, after.recognized_cost_code_state, after.recognized_cost_code_desc,
        after.split_amount, json.dumps(after.contract_allocation, ensure_ascii=False), output_revision, before["org_id"], *record, before["row_id"], before["output_revision"]))
    if not await cur.fetchone():
        raise ValueError("projected edit lost its before version")
    from .vendor_supplier_jobs import advance_scalar_leaf_vendor_binding

    await advance_scalar_leaf_vendor_binding(cur, before=before, output_revision=output_revision, guard=guard)
    return await read_financial_edit_leaf(cur, org_id=before["org_id"], row_id=before["row_id"])


def _amount(value):
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError("financial edit amount must be finite")
    return amount


def _group(row):
    contracts = row["contract_ids_json"]
    if isinstance(contracts, str):
        contracts = json.loads(contracts)
    if not isinstance(contracts, list) or any(not isinstance(item, str) for item in contracts):
        raise ValueError("financial edit requires resolved contract identities")
    return row["project_id"], row["cost_code"], json.dumps(contracts, separators=(",", ":"))


def _contribution(row):
    if row["include_in_dynamic"] not in {"yes", "no"}:
        raise ValueError("financial edit requires canonical dynamic membership")
    if row["include_in_dynamic"] != "yes":
        return None
    key = _group(row)
    return (*key, _amount(row["split_amount"]),
            _allocation_leaf(row) if len(json.loads(key[2])) > 1 else None)



def _allocation_leaf(row):
    from .project_rollup_jobs import _allocation_array

    return {"row_id": row["row_id"], "split_amount": _amount(row["split_amount"]),
            "allocations": deepcopy(_allocation_array(row.get("contract_allocations_json")))}


def derive_edit_impact(before: dict, after: dict, field: str) -> EditImpact:
    """Accept server-resolved before/after leaves, never client scope hints."""
    if field not in _FIELDS:
        raise ValueError("unsupported financial leaf edit field")
    for key in ("org_id", "source_key", "record_key", "row_id"):
        if not before.get(key) or before[key] != after.get(key):
            raise ValueError("financial edit leaf identity changed")
    for key in ("project_id", "cost_code"):
        if any(not isinstance(row.get(key), str) or not row[key] for row in (before, after)):
            raise ValueError("financial edit requires resolved project and cost code")
    changed = _contribution(before) != _contribution(after)
    if field == "remark" and changed:
        raise ValueError("remark edit changed financial contribution")
    return EditImpact(deepcopy(before), deepcopy(after), field,
                      tuple(sorted({before["project_id"], after["project_id"]})), changed)


def compute_financial_patch(inputs: ProjectFinancialInputs, impact: EditImpact) -> FinancialPatch:
    """Replace one contribution, then reuse contract/budget/manual-lock rules.

    This function performs no reads or writes. Its caller must capture the
    inputs and resolved leaf in the same protected database snapshot.
    """
    if inputs.org_id != impact.before["org_id"] or inputs.org_id != impact.after["org_id"]:
        raise ValueError("financial edit inputs belong to another organization")
    if not impact.financial_changed:
        return FinancialPatch(inputs, (), None)
    if not set(impact.project_ids) <= set(inputs.project_ids):
        raise ValueError("financial edit inputs omit an affected project")
    grouped, allocated_leaves = {}, {}
    for row in inputs.flow_rows:
        key = _group(row)
        count = row["row_count"]
        if type(count) is not int or count <= 0:
            raise ValueError("financial input row count is invalid")
        amount, previous_count = grouped.get(key, (Decimal(0), 0))
        grouped[key] = amount + _amount(row["paid_amount"]), previous_count + count
        if len(json.loads(key[2])) > 1:
            from .project_rollup_jobs import _allocation_array

            allocated_leaves.setdefault(key, []).extend(deepcopy(
                _allocation_array(row.get("contract_allocation_leaves"))))
    for row, direction in ((impact.before, -1), (impact.after, 1)):
        contribution = _contribution(row)
        if contribution is None:
            continue
        key, value = contribution[:3], contribution[3]
        if contribution[4] is not None:
            leaves = allocated_leaves.setdefault(key, [])
            matches = [leaf for leaf in leaves if leaf.get("row_id") == row["row_id"]]
            if direction == -1:
                if len(matches) != 1:
                    raise ValueError("financial input does not contain the old allocated leaf")
                retained = matches[0]
                retained_value = {**retained, "split_amount": _amount(retained["split_amount"]),
                                  "allocations": _allocation_array(retained.get("allocations"))}
                if retained_value != contribution[4]:
                    raise ValueError("financial input differs from the old contract allocations")
                leaves.remove(retained)
            elif matches:
                raise ValueError("financial input duplicates an allocated leaf")
            else:
                leaves.append(contribution[4])
        amount, count = grouped.get(key, (Decimal(0), 0))
        if direction == -1 and count == 0:
            raise ValueError("financial input does not contain the old leaf contribution")
        amount, count = amount + direction * value, count + direction
        if count == 0:
            if amount != 0:
                raise ValueError("financial input differs from the old leaf contribution")
            grouped.pop(key, None)
        else:
            grouped[key] = amount, count
    updated = replace(inputs, flow_rows=[{
        "project_id": key[0], "cost_code": key[1], "contract_ids_json": key[2],
        "paid_amount": amount, "row_count": count,
        **({"contract_allocation_leaves": allocated_leaves[key]} if key in allocated_leaves else {}),
    } for key, (amount, count) in sorted(grouped.items())])
    before_result, after_result = compute_project_financial_pair(inputs, updated.flow_rows)
    changed = tuple(project for project in impact.project_ids
                    if before_result[0][project] != after_result[0][project]
                    or {key: value for key, value in before_result[2].items() if key[0] == project}
                    != {key: value for key, value in after_result[2].items() if key[0] == project})
    return FinancialPatch(updated, changed, after_result)
