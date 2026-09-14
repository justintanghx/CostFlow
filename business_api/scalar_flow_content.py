"""Transaction-owned FLOW scope publication for scalar edits."""

from costflow.services.flow_bucket_hash import ROW_SCHEMA, _hash
from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

from .flow_content_publication import FlowContentRead, FlowContentScope, _read_inputs
from .project_analysis_outputs import _build_with_transaction_reader
from .read_models import ReadModelUnavailable


async def capture_note_flow_baselines(cur, *, user, leaf):
    """Capture existing project scopes before this operation increments inputs."""
    await cur.execute("select exists(select 1 from pg_attribute where "
        "attrelid=to_regclass('business_flow_content_heads') and attname='data_input_hash' "
        "and not attisdropped) as supported")
    if not (await cur.fetchone())["supported"]:
        return ()
    project = leaf["project_id"]
    scopes = [FlowContentScope(user.org_id, project, user.role, tuple(sorted(set(user.project_ids))),
        selected, (), PRESENTATION_CONTRACT_VERSION, ROW_SCHEMA) for selected in ((), (project,))]
    await cur.execute("select scope_hash,scope_identity,manifest->>'root' as root,data_input_hash "
        "from business_flow_content_heads where org_id=%s and scope_hash=any(%s::text[]) "
        "and data_input_hash is not null", (user.org_id, [scope.scope_hash for scope in scopes]))
    heads = {row["scope_hash"]: row for row in await cur.fetchall()}
    if not heads:
        return ()
    from .postgres_read_models import PostgresReadModelProvider

    try:
        generation = await _build_with_transaction_reader(cur, lambda fetchall:
            PostgresReadModelProvider("", org_id=user.org_id, query_runner=fetchall, query_runner_trust_jsonb=True)
                .require_runtime_project_inputs({"scope_key": project, "project_ids": ()}))
    except ReadModelUnavailable:
        generation = None
    found = []
    for scope in sorted(scopes, key=lambda item: item.scope_hash):
        head = heads.get(scope.scope_hash)
        if head is None or head["scope_identity"] != scope.identity:
            continue
        keys = tuple(sorted(("__org__", project)))
        inputs = await _read_inputs(cur, scope, keys)
        sequence = max((row["delivery_sequence"] for row in inputs["events"]), default=0)
        read = FlowContentRead(scope, keys, sequence, inputs, _hash(generation))
        if read.data_input_hash == head["data_input_hash"]:
            found.append((read, head["root"]))
    return tuple(found)


async def publish_note_flow_scopes(cur, *, admitted, before_image, after_image, publication, operation_id):
    """Publish metadata and one exact row over already-admitted, locked roots.

    Notes preserve financial values, row membership and source amounts. Other
    fields require their complete financial/membership context and never enter
    this note-only path.
    """
    from costflow.services.scope_status_summary import (
        build_flow_only_status_summary,
        build_scope_status_summary,
    )

    from .flow_content_publication import persist_flow_content_patch, prepare_flow_content_patch

    patches = []
    for read, root, head in admitted:
        context = head["edit_context"]
        metadata = context["payload_metadata"]
        presentation = metadata["presentation"]
        details = presentation["metadata"]
        revision = str(publication["flow_revision"])
        project = read.scope.scope_key
        summary = details["scope_status_summary"]
        identity = {**summary["scope"], "flow_count": summary["flow_count"], "flow_projection_revision": revision}
        if summary["schema_version"] == "scope_status_flow_only.v1":
            updated_summary = build_flow_only_status_summary(scope_key=project,
                authorized_project_ids=summary["scope"]["authorized_project_ids"], flow_identity=identity)
        else:
            updated_summary = build_scope_status_summary(scope_key=project,
                authorized_project_ids=summary["scope"]["authorized_project_ids"], flow_identity=identity,
                financial_contract=details["financial_contract"])
        rollups = [{**row, **publication["flow_rollups_after"][project]}
                   if row["recognized_project_id"] == project else row for row in details["rollups"]]
        target = {**context, "revision": revision, "payload_metadata": {
            **metadata, "generated_at": publication["flow_created_at"], "projection_revision": revision,
            "presentation": {**presentation, "metadata": {**details, "rollups": rollups,
                "scope_status_summary": updated_summary}}}}
        prepared = await prepare_flow_content_patch(cur, scope=read.scope, expected_root=root,
            target_context=target, event_sequence=None, before_rows=[before_image], upserts=[after_image])
        receipt = await persist_flow_content_patch(cur, prepared, operation_id=operation_id)
        # The note's source/financial guards and FLOW counter are still held.
        # Notification assignment happens after commit and is excluded here.
        current = FlowContentRead(read.scope, read.event_scope_keys, read.event_sequence,
            await _read_inputs(cur, read.scope, read.event_scope_keys), read.generation_hash)
        await cur.execute("update business_flow_content_heads set data_input_hash=%s "
            "where org_id=%s and scope_hash=%s and manifest->>'root'=%s",
            (current.data_input_hash, read.scope.org_id, read.scope.scope_hash, receipt["target_root"]))
        if cur.rowcount != 1:
            raise ReadModelUnavailable("scalar FLOW data fence lost its committed root")
        receipt["rows_written"] += cur.rowcount
        patches.append({"schema_version": "project_flow_scope_patch.v1", "project_ids": list(read.scope.project_ids), "receipt": receipt,
            "target_context": prepared.target_context, "upserts": [after_image], "deletes": []})
    return patches
