"""Scoped FLOW digest baselines inside the caller's publication transaction.

Callers authorize the scope and obtain rows/metadata from locked server facts.
These functions never commit, emit events, or treat client values as authority.
Only digest indexes are persisted; facts and shared definitions stay in their
existing stores. An index head alone does not certify current source readiness.
Acquire source/publication locks before these head locks; callers updating more
than one scope acquire them in sorted scope-hash order.
"""

from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

from costflow.services.flow_bucket_hash import (
    FlowBucketIndex,
    _hash,
    bucket_id,
    prepare_flow_bucket_patch,
    row_checksum_schema,
)
from costflow.services.flow_row_store import FlowValueDict, freeze_flow_value
from costflow.services.runtime_presentation import DISPLAY_DERIVATION_VERSION


@dataclass(frozen=True)
class FlowContentScope:
    org_id: str
    scope_key: str
    role: str
    authorized_project_ids: tuple[str, ...]
    project_ids: tuple[str, ...]
    source_keys: tuple[str, ...]
    presentation_contract_version: str
    row_content_hash_schema: str = ""

    def __post_init__(self):
        from costflow.services.flow_bucket_hash import ROW_SCHEMA, TEMPLATE_ROWS_SCHEMA

        if self.row_content_hash_schema not in {"", ROW_SCHEMA, TEMPLATE_ROWS_SCHEMA}:
            raise ValueError("FLOW row checksum scope is unsupported")
        for value in (self.org_id, self.scope_key, self.role, self.presentation_contract_version):
            if not isinstance(value, str) or not value or value != value.strip():
                raise ValueError("FLOW publication scope identity is malformed")
        for values in (self.authorized_project_ids, self.project_ids, self.source_keys):
            if (not isinstance(values, tuple) or any(not isinstance(value, str) or not value
                    or value != value.strip() for value in values) or values != tuple(sorted(set(values)))):
                raise ValueError("FLOW publication selections must be canonical")

    @property
    def identity(self):
        return {"schema": "flow_content_scope.v1", "org_id": self.org_id, "scope_key": self.scope_key,
                "role": self.role, "authorized_project_ids": list(self.authorized_project_ids),
                "project_ids": list(self.project_ids), "source_keys": list(self.source_keys),
                "presentation_contract_version": self.presentation_contract_version,
                "display_derivation_version": DISPLAY_DERIVATION_VERSION,
                **({"row_content_hash_schema": self.row_content_hash_schema,
                    "content_context_schema": "flow_context_refs.v1",
                    "revision_schema": "flow_projection_revision.v1"} if self.row_content_hash_schema else {})}

    @property
    def scope_hash(self):
        return _hash(self.identity)


def _check_context(scope, context):
    if (not isinstance(scope, FlowContentScope) or not isinstance(context, dict)
            or context.get("scope_key") != scope.scope_key or context.get("view_key") != "flow"
            or context.get("schema") != FlowBucketIndex.schema
            or not isinstance(context.get("revision"), str) or not context["revision"]
            or not isinstance(context.get("payload_metadata"), dict)
            or context["payload_metadata"].get("presentation_contract_version") != scope.presentation_contract_version):
        raise ValueError("FLOW publication context differs from its scope")
    if scope.row_content_hash_schema and row_checksum_schema(context) != scope.row_content_hash_schema:
        raise ValueError("FLOW row algorithm differs from its publication scope")
    if context.get("row_hash_schema") and not scope.row_content_hash_schema:
        raise ValueError("versioned FLOW rows require negotiated publication scope")
    footer = ((context["payload_metadata"].get("presentation") or {}).get("metadata") or {}).get("authoritative_footer") or {}
    if (scope.row_content_hash_schema and (footer.get("schema_version") != "flow_footer.bucket.v1"
            or footer.get("row_content_hash_schema") != scope.row_content_hash_schema
            or context["payload_metadata"].get("content_context_schema") != "flow_context_refs.v1")):
        raise ValueError("FLOW publication row checksum differs from its scope")
    if not scope.row_content_hash_schema and footer.get("schema_version") == "flow_footer.bucket.v1":
        raise ValueError("FLOW bucket row publication requires negotiated scope")


def _check_sequence(sequence):
    if type(sequence) is not int or sequence < 0:
        raise ValueError("FLOW publication event sequence is invalid")


@dataclass(frozen=True)
class FlowContentRead:
    scope: FlowContentScope
    event_scope_keys: tuple[str, ...]
    event_sequence: int
    inputs: FlowValueDict = field(repr=False)
    generation_hash: str

    @property
    def data_input_hash(self):
        """Data inputs only; readiness and event ordering remain separate checks."""
        if not self.inputs.get("data_fence_supported"):
            return None
        return _hash({"schema": "flow_data_inputs.v1", "scope_hash": self.scope.scope_hash,
            "inputs": {key: self.inputs[key] for key in ("projections", "sources", "dependencies")},
            "generation_hash": self.generation_hash})

    @property
    def input_hash(self):
        """Bind cache reuse to the same small inputs fenced at registration."""
        return _input_hash(self.inputs, self.event_scope_keys, self.generation_hash)


async def _read_inputs(cur, scope, event_scope_keys):
    """Read small monotonic identities in one SQL snapshot, never FLOW bodies."""
    selected = scope.project_ids or ((scope.scope_key,) if scope.scope_key != "__org__" else ())
    if selected:
        dependency_where = "scope_key=any(%s::text[])"
        dependency_params = (["global", *("project:" + key for key in selected),
                              *("comparison:" + key for key in selected)],)
    else:
        dependency_where = "(scope_key='global' or scope_key like 'project:%%' or scope_key like 'comparison:%%')"
        dependency_params = ()
    # Exact pending IDs cover lower-numbered late commits which max(id) misses.
    # Every component shares this statement's snapshot, and no per-record input
    # proofs or recognized/source payloads are read or retained here.
    await cur.execute(f"""select
        exists(select 1 from pg_attribute where attrelid='business_flow_content_heads'::regclass
          and attname='data_input_hash' and not attisdropped) as data_fence_supported,
        (select coalesce(jsonb_agg(jsonb_build_object('projection_key',projection_key,'revision',revision)
          order by projection_key),'[]'::jsonb) from business_projection_revisions) as projections,
        (select coalesce(jsonb_agg(jsonb_build_object('source_key',source_key,'revision',revision,
          'content_hash',content_hash,'row_count',row_count,'hash_schema',hash_schema)
          order by source_key),'[]'::jsonb) from business_source_snapshot_manifests) as sources,
        (select coalesce(jsonb_agg(jsonb_build_object('scope_key',scope_key,'revision',revision)
          order by scope_key),'[]'::jsonb) from business_dependency_revisions
          where org_id=%s and {dependency_where}) as dependencies,
        (select coalesce(jsonb_agg(jsonb_build_object('scope_key',scope_key,'delivery_sequence',delivery_sequence)
          order by scope_key),'[]'::jsonb) from business_event_scope_heads
          where org_id=%s and scope_key=any(%s::text[])) as events,
        (select coalesce(jsonb_agg(jsonb_build_object('event_sequence',event_sequence)
          order by event_sequence),'[]'::jsonb) from business_change_events
          where org_id=%s and delivery_sequence is null and scope_key=any(%s::text[])) as pending""",
        (scope.org_id, *dependency_params, scope.org_id, list(event_scope_keys), scope.org_id, list(event_scope_keys)))
    return freeze_flow_value(await cur.fetchone())


async def capture_flow_content_read(pool, *, user, scope_key, project_ids, source_keys,
                                    presentation_contract_version, event_scope_keys, event_sequence, generation=None,
                                    row_content_hash_schema=""):
    """Capture a server-only read fence after the API has resolved access."""
    scope = FlowContentScope(user.org_id, scope_key, user.role, tuple(sorted(set(user.project_ids))),
        tuple(sorted(set(project_ids))), tuple(sorted(set(source_keys))), presentation_contract_version, row_content_hash_schema)
    keys = tuple(sorted(set(event_scope_keys or (scope_key,))))
    _check_sequence(event_sequence)
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            inputs = await _read_inputs(cur, scope, keys)
    if max((row["delivery_sequence"] for row in inputs["events"]), default=0) != event_sequence:
        from .read_models import ReadModelUnavailable

        raise ReadModelUnavailable("FLOW event cursor changed before complete read")
    return FlowContentRead(scope, keys, event_sequence, inputs, _hash(generation))


def _input_hash(inputs, keys, generation_hash):
    return _hash({"schema": "flow_snapshot_inputs.v1", "inputs": inputs,
                  "event_scope_keys": keys, "generation_hash": generation_hash})


def _check_snapshot_metadata(metadata, context, count):
    from .runtime_snapshot_cache import RuntimeSnapshotCache

    if not isinstance(metadata, dict) or not isinstance(metadata.get("paging"), dict):
        raise ValueError("FLOW snapshot metadata is malformed")
    # Only the existing small manifest projection may be stored. It excludes
    # rows, public catalogs and per-row edit templates from the context.
    body = {**context["payload_metadata"], "paging": metadata["paging"]}
    expected = RuntimeSnapshotCache._manifest((body, "", context["revision"], ""))[0]
    paging = metadata["paging"]
    if (metadata != expected or metadata.get("projection_revision") != context["revision"]
            or metadata.get("total_count") != count or paging.get("total_count") != count
            or paging.get("cursor") or paging.get("has_more") or paging.get("next_cursor")):
        raise ValueError("FLOW snapshot metadata differs from the verified content")


async def load_flow_content_manifest(pool, *, user, scope_key, project_ids, source_keys,
                                     presentation_contract_version, event_scope_keys, event_sequence, generation=None,
                                     row_content_hash_schema=""):
    """Read a fresh small head without locks, digest rows or bundle construction."""
    scope = FlowContentScope(user.org_id, scope_key, user.role, tuple(sorted(set(user.project_ids))),
        tuple(sorted(set(project_ids))), tuple(sorted(set(source_keys))), presentation_contract_version, row_content_hash_schema)
    keys = tuple(sorted(set(event_scope_keys or (scope_key,))))
    _check_sequence(event_sequence)
    async with pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("set transaction isolation level repeatable read read only")
            async with conn.cursor() as cur:
                await cur.execute("select scope_identity,revision,event_sequence,manifest->>'root' as root,"
                    "snapshot_metadata,snapshot_metadata_hash,input_hash from business_flow_content_heads "
                    "where org_id=%s and scope_hash=%s", (scope.org_id, scope.scope_hash))
                head = await cur.fetchone()
                if head is None or head["scope_identity"] != scope.identity or head["event_sequence"] != event_sequence:
                    return None
                metadata = head["snapshot_metadata"]
                if (not isinstance(metadata, dict) or _hash(metadata) != head["snapshot_metadata_hash"]
                        or metadata.get("projection_revision") != head["revision"]):
                    return None
                inputs = await _read_inputs(cur, scope, keys)
                if _input_hash(inputs, keys, _hash(generation)) != head["input_hash"]:
                    return None
                return metadata, head["root"], head["revision"], str(metadata.get("generated_at") or "")


async def register_flow_content_read(pool, read, *, context, index, snapshot_metadata):
    """Register the already-built index while briefly fencing participating writes.

    The full scan, normalization and row hashing finish before this lock.
    Encoding may overlap registration, but its end frame waits for success.
    write=False never increments dependency versions or schedules computation.
    """
    from .dependency_scopes import DependencyScope, acquire_scope
    from .read_models import ReadModelUnavailable

    if not isinstance(read, FlowContentRead):
        raise ValueError("FLOW registration requires its captured read")
    _check_snapshot_metadata(snapshot_metadata, context, index.row_count)
    async with pool.connection() as conn:
        async with conn.transaction():
            async with conn.cursor() as cur:
                await acquire_scope(cur, DependencyScope(org_id=read.scope.org_id, global_write=True), write=False)
                if await _read_inputs(cur, read.scope, read.event_scope_keys) != read.inputs:
                    raise ReadModelUnavailable("FLOW inputs changed during complete read")
                await cur.execute("select pg_advisory_xact_lock(hashtextextended(%s,0))",
                    ("flow-content:" + read.scope.org_id + ":" + read.scope.scope_hash,))
                head = await _read_head(cur, read.scope)
                try:
                    result = await persist_flow_content_index(cur, scope=read.scope, context=context, index=index,
                        event_sequence=read.event_sequence, expected_root=head["manifest"]["root"] if head else None,
                        snapshot_metadata=snapshot_metadata,
                        input_hash=read.input_hash)
                except ValueError as exc:
                    raise ReadModelUnavailable("FLOW full registration baseline changed") from exc
                if read.data_input_hash is not None:
                    await cur.execute("update business_flow_content_heads set data_input_hash=%s "
                        "where org_id=%s and scope_hash=%s and data_input_hash is distinct from %s",
                        (read.data_input_hash, read.scope.org_id, read.scope.scope_hash, read.data_input_hash))
                    result["rows_written"] += cur.rowcount
                # Delivery assignment uses its own ordering lock. Check it again
                # before commit; a newer delivered cursor needs its own manifest.
                if await _read_inputs(cur, read.scope, read.event_scope_keys) != read.inputs:
                    raise ReadModelUnavailable("FLOW event cursor changed during registration")
                return result


async def _read_head(cur, scope):
    await cur.execute("select scope_identity,revision,event_sequence,delta_sequence,manifest,"
                      "snapshot_metadata,snapshot_metadata_hash,input_hash,edit_context,"
                      "to_jsonb(head)->>'data_input_hash' as data_input_hash,"
                      "to_jsonb(head) ? 'data_input_hash' as data_fence_supported "
                      "from business_flow_content_heads head where org_id=%s and scope_hash=%s for update",
                      (scope.org_id, scope.scope_hash))
    head = await cur.fetchone()
    if head is not None and head["scope_identity"] != scope.identity:
        raise ValueError("FLOW publication scope binding is corrupt")
    return head


async def _write_hashes(cur, scope, rows, *, new_scope=False):
    if not rows:
        return 0
    conflict = "" if new_scope else (
        "on conflict(org_id,scope_hash,row_id) do update set row_hash=excluded.row_hash "
        "where business_flow_content_nodes.row_hash is distinct from excluded.row_hash")
    await cur.execute("insert into business_flow_content_nodes(org_id,scope_hash,row_id,bucket_id,row_hash) "
        "select %s,%s,node_key,bucket_id,node_hash from jsonb_to_recordset(%s::jsonb) "
        "as input(node_key text,bucket_id smallint,node_hash text) " + conflict,
        (scope.org_id, scope.scope_hash, Jsonb(rows)))
    return cur.rowcount


async def persist_flow_content_index(cur, *, scope, context, index, event_sequence, expected_root=None,
                                     snapshot_metadata=None, input_hash=None):
    """Register a verified full read, or explicitly CAS a newer full baseline.

    The caller must separately fence the source/dependency revision used by that
    read. Late full reads cannot replace a more advanced event head. Identical
    registration is a no-op, preserving existing row physical versions.
    """
    _check_context(scope, context)
    _check_sequence(event_sequence)
    if not isinstance(index, FlowBucketIndex) or index.schema != FlowBucketIndex.schema:
        raise ValueError("FLOW publication requires its verified index")
    manifest = index.manifest()
    prepare_flow_bucket_patch(manifest, base_context=context, target_context=context,
                              buckets={}, before_rows=[])
    metadata_hash = None
    edit_context = context if scope.row_content_hash_schema else None
    if snapshot_metadata is not None:
        _check_snapshot_metadata(snapshot_metadata, context, index.row_count)
        if (scope.row_content_hash_schema
                and snapshot_metadata["paging"].get("full_content_hash") != index.row_content_hash):
            raise ValueError("FLOW snapshot row checksum differs from its index")
        if not isinstance(input_hash, str) or len(input_hash) != 64 or any(c not in "0123456789abcdef" for c in input_hash):
            raise ValueError("FLOW snapshot input hash is malformed")
        metadata_hash = _hash(snapshot_metadata)
    elif input_hash is not None:
        raise ValueError("FLOW snapshot input hash lacks metadata")
    # Serializes only first-registration races; normal patches lock the head.
    await cur.execute("select pg_advisory_xact_lock(hashtextextended(%s,0))",
                      ("flow-content:" + scope.org_id + ":" + scope.scope_hash,))
    head = await _read_head(cur, scope)
    if head is not None:
        if head["manifest"] == manifest:
            if (head["revision"] != context["revision"]
                    or event_sequence < head["event_sequence"]
                    or expected_root is not None and head["manifest"]["root"] != expected_root):
                raise ValueError("FLOW full publication lost its baseline")
            if (head["event_sequence"] != event_sequence or head["edit_context"] != edit_context or snapshot_metadata is not None and (head["snapshot_metadata"] != snapshot_metadata
                    or head["snapshot_metadata_hash"] != metadata_hash or head["input_hash"] != input_hash)):
                if snapshot_metadata is None:
                    snapshot_metadata, metadata_hash, input_hash = head["snapshot_metadata"], head["snapshot_metadata_hash"], head["input_hash"]
                await cur.execute("update business_flow_content_heads set event_sequence=%s,edit_context=%s,snapshot_metadata=%s,snapshot_metadata_hash=%s,"
                    "input_hash=%s where org_id=%s and scope_hash=%s",
                    (event_sequence, Jsonb(edit_context) if edit_context is not None else None,
                     Jsonb(snapshot_metadata) if snapshot_metadata is not None else None,
                     metadata_hash, input_hash, scope.org_id, scope.scope_hash))
                return {"root": manifest["root"], "rows_written": cur.rowcount}
            return {"root": manifest["root"], "rows_written": 0}
        # Data commits and notification delivery advance independently. A fresh
        # complete read may observe the next data generation before delivery has
        # assigned a new cursor. Keep both dimensions monotonic; knowing the
        # current root does not authorize replacing it with older data.
        data_advance, data_regression = False, False
        previous_context = head["edit_context"]
        if (scope.row_content_hash_schema and previous_context is not None
                and previous_context["payload_metadata"].get("content_revision_schema") == "flow_projection_revision.v1"):
            from .runtime_snapshot_transfer import flow_projection_data_revision

            for item in (previous_context, context):
                if (item["payload_metadata"].get("content_revision_schema") != "flow_projection_revision.v1"
                        or item["payload_metadata"].get("projection_revision") != item["revision"]
                        or flow_projection_data_revision(item["revision"]) != item["revision"]):
                    raise ValueError("FLOW full publication lost its baseline")
            data_advance = int(context["revision"]) > int(head["revision"])
            data_regression = int(context["revision"]) < int(head["revision"])
        if (expected_root != head["manifest"].get("root") or data_regression
                or event_sequence < head["event_sequence"]
                or event_sequence == head["event_sequence"] and not data_advance):
            raise ValueError("FLOW full publication lost its baseline")
    elif expected_root is not None:
        raise ValueError("FLOW full publication baseline is missing")
    await cur.execute("insert into business_flow_content_heads"
        "(org_id,scope_hash,scope_identity,revision,event_sequence,manifest,snapshot_metadata,snapshot_metadata_hash,input_hash,edit_context) "
        "values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "on conflict(org_id,scope_hash) do update set revision=excluded.revision,event_sequence=excluded.event_sequence,"
        "manifest=excluded.manifest,delta_sequence=0,last_operation_id=null,snapshot_metadata=excluded.snapshot_metadata,"
        "snapshot_metadata_hash=excluded.snapshot_metadata_hash,input_hash=excluded.input_hash,edit_context=excluded.edit_context"
        + (",data_input_hash=null" if head and head["data_fence_supported"] else ""),
        (scope.org_id, scope.scope_hash, Jsonb(scope.identity), context["revision"], event_sequence, Jsonb(manifest),
         Jsonb(snapshot_metadata) if snapshot_metadata is not None else None, metadata_hash, input_hash,
         Jsonb(edit_context) if edit_context is not None else None))
    rows = [{"node_key": key, "bucket_id": number, "node_hash": digest}
            for number in range(256) for key, digest in index.row_hashes(number).items()]
    # The scope lock and absent parent head prove there are no prior nodes:
    # their immediate FK prevents orphan rows. Existing baselines still upsert.
    written = 1 + await _write_hashes(cur, scope, rows, new_scope=head is None)
    if head is None:
        return {"root": manifest["root"], "rows_written": written}
    await cur.execute("delete from business_flow_content_nodes where org_id=%s and scope_hash=%s "
                      "and not(row_id=any(%s::text[]))",
                      (scope.org_id, scope.scope_hash, [row["node_key"] for row in rows]))
    return {"root": manifest["root"], "rows_written": written + cur.rowcount}


@dataclass(frozen=True)
class PreparedFlowContentPatch:
    scope: FlowContentScope
    base_revision: str
    base_event_sequence: int
    base_delta_sequence: int
    target_revision: str
    target_event_sequence: int
    changes: FlowValueDict = field(repr=False)
    hash_rows_read: int
    rows_read: int
    sql_statement_count: int
    target_context: FlowValueDict | None = field(repr=False)
    event_binding: str = "receipt"
    data_fence_supported: bool = False


async def lock_flow_content_edit_baseline(cur, read, *, expected_root, dependency_guard=None):
    """Check data identity under the caller's already-held mutation guards.

    This does not authorize a scope or acquire source/project guards. Capture
    the read from server inputs before changing them; event continuity remains
    a separate ACK/SSE concern. A matching root alone cannot certify freshness.
    """
    from .read_models import ReadModelUnavailable

    if not isinstance(read, FlowContentRead) or read.data_input_hash is None:
        raise ReadModelUnavailable("FLOW edit requires a registered data input fence")
    expected = read
    if dependency_guard is not None:
        from .dependency_scopes import ScopeGuard, validate_projection_scope

        guard = dependency_guard
        held = getattr(cur.connection, "_costflow_dependency_scope", None)
        if (not isinstance(guard, ScopeGuard) or guard.scope.org_id != read.scope.org_id
                or guard.scope.global_write or guard.locks_preheld
                or held != (guard.transaction_id, guard.scope, True)):
            raise ReadModelUnavailable("FLOW edit requires its newly acquired write guard")
        await validate_projection_scope(cur, guard)
        # Reconcile only the bookkeeping increment performed by this guard.
        # Preserve absent-versus-zero input representation for untouched keys.
        # Any earlier competing increment will disagree with baseline + 1.
        selected = read.scope.project_ids or ((read.scope.scope_key,) if read.scope.scope_key != "__org__" else ())
        dependencies = {row["scope_key"]: row["revision"] for row in read.inputs["dependencies"]}
        versions = dict(guard.versions)
        for key in guard.scope.write_keys:
            kind, _, project = key.partition(":")
            if kind not in {"project", "comparison"} or selected and project not in selected:
                continue
            target = dependencies.get(key, 0) + 1
            if versions.get(key) != target:
                raise ReadModelUnavailable("FLOW edit dependency baseline advanced before its write guard")
            dependencies[key] = target
        expected = FlowContentRead(read.scope, read.event_scope_keys, read.event_sequence,
            freeze_flow_value({**read.inputs, "dependencies": [
                {"scope_key": key, "revision": dependencies[key]} for key in sorted(dependencies)]}), read.generation_hash)
    head = await _read_head(cur, read.scope)
    if (head is None or head["manifest"].get("root") != expected_root
            or head["data_input_hash"] != read.data_input_hash):
        raise ReadModelUnavailable("FLOW edit data baseline changed or is unavailable")
    current = FlowContentRead(read.scope, read.event_scope_keys, read.event_sequence,
        await _read_inputs(cur, read.scope, read.event_scope_keys), read.generation_hash)
    if dependency_guard is not None:
        # Mutation preparation may materialize a previously absent dependency
        # at zero. Only reconcile current zero rows covered by this guard;
        # never invent absent rows or mask another writer's revision advance.
        dependencies = {row["scope_key"]: row["revision"] for row in expected.inputs["dependencies"]}
        readonly_keys = set(guard.scope.keys) - set(guard.scope.write_keys)
        for row in current.inputs["dependencies"]:
            key = row["scope_key"]
            if (key in readonly_keys and key not in dependencies
                    and row["revision"] == 0 and versions.get(key) == 0):
                dependencies[key] = 0
        expected = FlowContentRead(read.scope, read.event_scope_keys, read.event_sequence,
            freeze_flow_value({**expected.inputs, "dependencies": [
                {"scope_key": key, "revision": dependencies[key]} for key in sorted(dependencies)]}), read.generation_hash)
    if current.data_input_hash != expected.data_input_hash:
        raise ReadModelUnavailable("FLOW data inputs changed before edit preparation")
    return head


async def prepare_flow_content_patch(cur, *, scope, expected_root, base_context=None, target_context,
                                     event_sequence, before_rows, upserts=(), deletes=(), baseline_read=None, dependency_guard=None):
    """Verify exact before-images against only the necessary persisted buckets.

    event_sequence=None prepares a transaction-owned data publication whose
    delivered cursor belongs to the later ACK/SSE envelope. Never substitute
    the outbox allocation ID for that cursor. The scope delta sequence and root
    CAS order these data commits independently of notification delivery.
    """
    _check_context(scope, target_context)
    envelope_delivery = event_sequence is None
    if not envelope_delivery:
        _check_sequence(event_sequence)
    upserts, deletes, before_rows = list(upserts), list(deletes), list(before_rows)
    touched = sorted({bucket_id(row["row_key"]) for row in upserts} | {bucket_id(key) for key in deletes})
    if baseline_read is not None and (not isinstance(baseline_read, FlowContentRead) or baseline_read.scope != scope):
        raise ValueError("FLOW edit read fence belongs to another scope")
    if dependency_guard is not None and baseline_read is None:
        raise ValueError("FLOW edit write guard requires its captured read fence")
    head = (await lock_flow_content_edit_baseline(cur, baseline_read, expected_root=expected_root, dependency_guard=dependency_guard)
            if baseline_read is not None else await _read_head(cur, scope))
    if base_context is None:
        base_context = head["edit_context"] if head else None
    _check_context(scope, base_context)
    if (head is None or head["manifest"].get("root") != expected_root
            or head["revision"] != base_context["revision"]
            or not envelope_delivery and event_sequence <= head["event_sequence"]):
        raise ValueError("FLOW patch baseline changed or is unavailable")
    if envelope_delivery:
        from .runtime_snapshot_transfer import flow_projection_data_revision

        for context in (base_context, target_context):
            if (not scope.row_content_hash_schema
                    or context["payload_metadata"].get("content_revision_schema") != "flow_projection_revision.v1"
                    or context["payload_metadata"].get("projection_revision") != context["revision"]
                    or flow_projection_data_revision(context["revision"]) != context["revision"]):
                raise ValueError("FLOW pre-delivery patch requires independent data revisions")
        if int(target_context["revision"]) <= int(base_context["revision"]):
            raise ValueError("FLOW pre-delivery data revision must advance")
        event_sequence = head["event_sequence"]
    buckets = {number: {} for number in touched}
    if touched:
        await cur.execute("select row_id,bucket_id,row_hash from business_flow_content_nodes "
                          "where org_id=%s and scope_hash=%s and bucket_id=any(%s::smallint[]) "
                          "order by bucket_id,row_id", (scope.org_id, scope.scope_hash, touched))
        for row in await cur.fetchall():
            number, key = row["bucket_id"], row["row_id"]
            if number not in buckets or key in buckets[number]:
                raise ValueError("FLOW content bucket identities are corrupt")
            buckets[number][key] = row["row_hash"]
    changes = prepare_flow_bucket_patch(head["manifest"], base_context=base_context, target_context=target_context,
        buckets=buckets, before_rows=before_rows, upserts=upserts, deletes=deletes)
    if scope.row_content_hash_schema:
        from costflow.services.flow_bucket_hash import bind_compact_flow_patch_context

        target_context, target_manifest = bind_compact_flow_patch_context(target_context, changes["target_manifest"])
        changes["target_manifest"] = target_manifest
    count = sum(map(len, buckets.values()))
    return PreparedFlowContentPatch(scope, head["revision"], head["event_sequence"], head["delta_sequence"],
        target_context["revision"], event_sequence, freeze_flow_value(changes), count,
        count + 1 + int(baseline_read is not None) + int(dependency_guard is not None),
        (2 if touched else 1) + int(baseline_read is not None) + int(dependency_guard is not None),
        freeze_flow_value(target_context) if scope.row_content_hash_schema else None,
        "envelope" if envelope_delivery else "receipt", head["data_fence_supported"])


async def persist_flow_content_patch(cur, prepared, *, operation_id):
    """CAS the head and actual changed digests in the caller's financial/outbox transaction."""
    if (not isinstance(prepared, PreparedFlowContentPatch) or not isinstance(operation_id, str)
            or not operation_id or operation_id != operation_id.strip()):
        raise ValueError("FLOW patch commit requires a prepared operation")
    if prepared.event_binding not in {"receipt", "envelope"}:
        raise ValueError("FLOW patch event binding is unsupported")
    scope, changes = prepared.scope, prepared.changes
    target = changes["target_manifest"]
    # Metadata-only publication still advances the CAS head; zero row writes
    # must not leave a newly committed context/root unrecorded.
    await cur.execute("update business_flow_content_heads set revision=%s,event_sequence=%s,manifest=%s,"
        "delta_sequence=delta_sequence+1,last_operation_id=%s,edit_context=%s,snapshot_metadata=null,snapshot_metadata_hash=null,input_hash=null "
        + (",data_input_hash=null " if prepared.data_fence_supported else "")
        + "where org_id=%s and scope_hash=%s "
        "and revision=%s and event_sequence=%s and delta_sequence=%s and manifest->>'root'=%s returning delta_sequence",
        (prepared.target_revision, prepared.target_event_sequence, Jsonb(target), operation_id,
         Jsonb(prepared.target_context) if prepared.target_context is not None else None,
         scope.org_id, scope.scope_hash, prepared.base_revision, prepared.base_event_sequence,
         prepared.base_delta_sequence, changes["base_root"]))
    head = await cur.fetchone()
    if head is None:
        raise ValueError("FLOW patch commit lost its baseline")
    written = 1 + await _write_hashes(cur, scope, changes["upserted_hashes"])
    deletes = changes["deleted_node_keys"]
    if deletes:
        await cur.execute("delete from business_flow_content_nodes where org_id=%s and scope_hash=%s "
                          "and row_id=any(%s::text[])", (scope.org_id, scope.scope_hash, list(deletes)))
        if cur.rowcount != len(deletes):
            raise ValueError("FLOW patch deletion lost its baseline")
        written += cur.rowcount
    return {"schema_version": "flow_content_delta.v2" if prepared.event_binding == "envelope" else "flow_content_delta.v1",
            "root_schema": FlowBucketIndex.schema,
            "operation_id": operation_id, "scope_hash": scope.scope_hash,
            "base_revision": prepared.base_revision, "target_revision": prepared.target_revision,
            "base_event_sequence": prepared.base_event_sequence,
            **({"event_binding": "envelope"} if prepared.event_binding == "envelope" else {"event_sequence": prepared.target_event_sequence}),
            "base_delta_sequence": prepared.base_delta_sequence, "target_delta_sequence": head["delta_sequence"],
            "base_root": changes["base_root"], "target_root": target["root"],
            "changed_bucket_hashes": changes["changed_bucket_hashes"], "total_count": target["row_count"],
            "rows_written": written}
