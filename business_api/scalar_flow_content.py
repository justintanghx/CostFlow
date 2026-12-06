"""Transaction-owned FLOW scope publication for scalar edits."""

from psycopg.types.json import Jsonb

from costflow.services.flow_bucket_hash import ROW_SCHEMA, TEMPLATE_ROWS_SCHEMA, _hash
from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

from .flow_content_publication import FlowContentRead, FlowContentScope, _read_inputs
from .project_analysis_outputs import _build_with_transaction_reader
from .read_models import ReadModelUnavailable


async def capture_scalar_flow_baselines(cur, *, user, leaf):
    """Capture existing complete scopes before this operation increments inputs."""
    return await capture_flow_change_baselines(cur, user=user, project_ids=(leaf["project_id"],))


async def capture_flow_change_baselines(cur, *, user, project_ids):
    """Capture valid read heads intersecting an explicit changed-project set.

    This is read-baseline selection, never a financial write authorization or a
    shared-flow closure. Capture before source/leaf inputs change in the caller's
    protected transaction; a later publisher must still lock and verify roots.
    """
    if (not isinstance(project_ids, tuple) or any(not isinstance(project, str) or not project
            or project != project.strip() for project in project_ids)):
        raise ValueError("FLOW baseline project identities are malformed")
    projects = tuple(sorted(set(project_ids)))
    if not projects:
        return ()
    await cur.execute("select exists(select 1 from pg_attribute where "
        "attrelid=to_regclass('business_flow_content_heads') and attname='data_input_hash' "
        "and not attisdropped) as supported")
    if not (await cur.fetchone())["supported"]:
        return ()
    protocol = FlowContentScope(user.org_id, "__org__", user.role, (), (), (),
        PRESENTATION_CONTRACT_VERSION, ROW_SCHEMA).identity
    protocol = {key: value for key, value in protocol.items()
                if key not in {"scope_key", "role", "authorized_project_ids", "project_ids", "row_content_hash_schema"}}
    await cur.execute("select scope_hash,scope_identity,manifest->>'root' as root,data_input_hash,edit_context "
        "from business_flow_content_heads where org_id=%s and scope_identity @> %s::jsonb "
        "and scope_identity->>'row_content_hash_schema'=any(%s::text[]) "
        "and (scope_identity->>'scope_key'=any(%s::text[]) or (scope_identity->>'scope_key'='__org__' "
        "and (scope_identity->'project_ids'='[]'::jsonb or scope_identity->'project_ids' ?| %s::text[]))) "
        "and data_input_hash is not null", (user.org_id, Jsonb(protocol), [ROW_SCHEMA, TEMPLATE_ROWS_SCHEMA], list(projects), list(projects)))
    heads = {row["scope_hash"]: row for row in await cur.fetchall()}
    scopes = []
    for key, head in heads.items():
        identity = head["scope_identity"]
        scope = FlowContentScope(user.org_id, identity["scope_key"], identity["role"],
            tuple(identity["authorized_project_ids"]), tuple(identity["project_ids"]), (),
            PRESENTATION_CONTRACT_VERSION, identity["row_content_hash_schema"])
        if scope.scope_hash == key and scope.identity == identity:
            scopes.append(scope)
    if not heads:
        return ()
    from .postgres_read_models import PostgresReadModelProvider

    generations = {}
    found = []
    for scope in sorted(scopes, key=lambda item: item.scope_hash):
        head = heads.get(scope.scope_hash)
        if head is None or head["scope_identity"] != scope.identity:
            continue
        generation_key = scope.project_ids or ((scope.scope_key,) if scope.scope_key != "__org__" else ())
        if generation_key not in generations:
            try:
                generations[generation_key] = await _build_with_transaction_reader(cur, lambda fetchall, scope=scope:
                    PostgresReadModelProvider("", org_id=user.org_id, query_runner=fetchall, query_runner_trust_jsonb=True)
                        .require_runtime_project_inputs({"view_key": "flow", "scope_key": scope.scope_key,
                                                         "project_ids": scope.project_ids}))
            except ReadModelUnavailable:
                generations[generation_key] = None
        if scope.scope_key == "__org__":
            summary = head["edit_context"]["payload_metadata"]["presentation"]["metadata"]["scope_status_summary"]
            selected = summary["scope"]["authorized_project_ids"]
            if not set(projects).intersection(selected):
                continue
            keys = tuple(sorted({"__org__", *selected}))
        else:
            keys = tuple(sorted(("__org__", scope.scope_key)))
        inputs = await _read_inputs(cur, scope, keys)
        sequence = max((row["delivery_sequence"] for row in inputs["events"]), default=0)
        read = FlowContentRead(scope, keys, sequence, inputs, _hash(generations[generation_key]))
        if read.data_input_hash == head["data_input_hash"]:
            found.append((read, head["root"]))
    return tuple(found)


async def publish_scalar_flow_scopes(cur, *, admitted, before_image, after_image, publication, operation_id,
                                    financial_changed, footer_delta, org_before_image=None, org_after_image=None,
                                    selected_before_images=None, selected_after_images=None):
    """Publish metadata and one exact row over already-admitted, locked roots.

    Supported same-project edits preserve FLOW membership and source amounts.
    Financial metadata is read after the authoritative publication in this
    transaction, using the same summary reader as a complete FLOW read.
    """
    from decimal import Decimal

    from costflow.services.scope_status_summary import (
        build_flow_only_status_summary,
        build_scope_status_summary,
    )

    from .flow_content_publication import persist_flow_content_patch, prepare_flow_content_patch
    from .postgres_read_models import PostgresReadModelProvider

    financial_by_scope = {}
    source_coverage = None
    if any(read.scope.scope_key == "__org__" and not read.scope.project_ids for read, _, _ in admitted):
        source_coverage = await _build_with_transaction_reader(cur, lambda fetchall:
            PostgresReadModelProvider("", org_id=admitted[0][0].scope.org_id,
                query_runner=fetchall, query_runner_trust_jsonb=True).source_projection_coverage())
        if source_coverage.get("complete") is not True:
            raise ReadModelUnavailable("scalar FLOW source coverage is incomplete")
    if financial_changed:
        for project, selected in sorted({(read.scope.scope_key, read.scope.project_ids or
                ((read.scope.scope_key,) if read.scope.scope_key != "__org__" else ())) for read, _, _ in admitted}):
            def read_financial(fetchall, project=project, selected=selected):
                provider = PostgresReadModelProvider("", org_id=admitted[0][0].scope.org_id,
                    query_runner=fetchall, query_runner_trust_jsonb=True)
                return (provider.financial_summary(project_ids=selected or (() if project == "__org__" else (project,)), scope_key=project),
                    provider.require_runtime_project_inputs({"view_key": "flow", "scope_key": project, "project_ids": selected}))

            financial_by_scope[(project, selected)] = await _build_with_transaction_reader(cur, read_financial)

    patches = []
    wire_identities = {}
    for read, root, head in admitted:
        context = head["edit_context"]
        metadata = context["payload_metadata"]
        presentation = metadata["presentation"]
        details = presentation["metadata"]
        revision = str(publication["flow_revision"])
        project = read.scope.scope_key
        financial_key = (project, read.scope.project_ids or ((project,) if project != "__org__" else ()))
        summary = details["scope_status_summary"]
        financial = financial_by_scope[financial_key][0] if financial_changed else details.get("financial_contract")
        identity = {**summary["scope"], "flow_count": summary["flow_count"], "flow_projection_revision": revision}
        if financial is None:
            updated_summary = build_flow_only_status_summary(scope_key=project,
                authorized_project_ids=summary["scope"]["authorized_project_ids"], flow_identity=identity)
        else:
            updated_summary = build_scope_status_summary(scope_key=project,
                authorized_project_ids=summary["scope"]["authorized_project_ids"], flow_identity=identity,
                financial_contract=financial)
        changed_project = footer_delta["project_id"]
        rollups = [{**row, **publication["flow_rollups_after"][changed_project]}
                   if row["recognized_project_id"] == changed_project else row for row in details["rollups"]]
        footer = details["authoritative_footer"]
        footer_values = {**footer["values"], **{key: float(Decimal(str(footer["values"][key])) + Decimal(footer_delta[key]))
            for key in ("flow_amount", "split_amount")}}
        target_details = {**details, "rollups": rollups, "scope_status_summary": updated_summary,
            "authoritative_footer": {**footer, "values": footer_values}}
        if financial is not None:
            target_details["financial_contract"] = financial
        target = {**context, "revision": revision, "payload_metadata": {
            **metadata, "generated_at": publication["flow_created_at"], "projection_revision": revision,
            "presentation": {**presentation, "metadata": target_details}}}
        coverage_changed = False
        if project == "__org__" and not read.scope.project_ids:
            coverage_key = '["presentation","metadata","source_projection_coverage"]'
            coverage_hash = _hash(source_coverage)
            coverage_changed = metadata["shared_refs"].get(coverage_key) != coverage_hash
            target["payload_metadata"]["shared_refs"] = {**metadata["shared_refs"], coverage_key: coverage_hash}
        if project == "__org__" and read.scope.project_ids:
            old_row = (selected_before_images or {}).get(read.scope.project_ids)
            new_row = (selected_after_images or {}).get(read.scope.project_ids)
        else:
            old_row, new_row = (org_before_image, org_after_image) if project == "__org__" else (before_image, after_image)
        if old_row is None or new_row is None:
            raise ReadModelUnavailable("scalar FLOW scope images are missing")
        prepared = await prepare_flow_content_patch(cur, scope=read.scope, expected_root=root,
            target_context=target, event_sequence=None, before_rows=[old_row], upserts=[new_row])
        receipt = await persist_flow_content_patch(cur, prepared, operation_id=operation_id)
        # The edit's source/financial guards and FLOW counter are still held.
        # Notification assignment happens after commit and is excluded here.
        current = FlowContentRead(read.scope, read.event_scope_keys, read.event_sequence,
            await _read_inputs(cur, read.scope, read.event_scope_keys),
            _hash(financial_by_scope[financial_key][1]) if financial_changed else read.generation_hash)
        await cur.execute("update business_flow_content_heads set data_input_hash=%s "
            "where org_id=%s and scope_hash=%s and manifest->>'root'=%s",
            (current.data_input_hash, read.scope.org_id, read.scope.scope_hash, receipt["target_root"]))
        if cur.rowcount != 1:
            raise ReadModelUnavailable("scalar FLOW data fence lost its committed root")
        receipt["rows_written"] += cur.rowcount
        patch = {"schema_version": "flow_scope_patch.v2" if project == "__org__" else "project_flow_scope_patch.v1",
            **({"scope_key": project} if project == "__org__" else {}),
            "project_ids": list(read.scope.project_ids), "receipt": receipt,
            "target_context": prepared.target_context, "upserts": [new_row], "deletes": []}
        if coverage_changed:
            patch.update(schema_version="flow_scope_patch.v3", source_projection_coverage=source_coverage)
        # Different permission profiles can have identical read content. Persist
        # every head, but send an identical content transition only once. The
        # scope receipt remains server-owned; edit permission is never inferred
        # from a matching read root.
        wire_identity = _hash({**patch, "receipt": {
            key: value for key, value in receipt.items() if key not in {
                "scope_hash", "base_event_sequence", "base_delta_sequence", "target_delta_sequence", "rows_written"}}})
        position = wire_identities.get(wire_identity)
        if position is None:
            wire_identities[wire_identity] = len(patches)
            patches.append(patch)
        elif receipt["base_event_sequence"] < patches[position]["receipt"]["base_event_sequence"]:
            # Notification-only refreshes can advance one profile's envelope
            # without changing content. Use the oldest admitted event floor;
            # exact base root/revision checks still bind the actual data.
            patches[position] = patch
    return patches
