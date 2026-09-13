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
)
from costflow.services.flow_row_store import FlowValueDict, freeze_flow_value


@dataclass(frozen=True)
class FlowContentScope:
    org_id: str
    scope_key: str
    role: str
    authorized_project_ids: tuple[str, ...]
    project_ids: tuple[str, ...]
    source_keys: tuple[str, ...]
    presentation_contract_version: str

    def __post_init__(self):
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
                "presentation_contract_version": self.presentation_contract_version}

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


def _check_sequence(sequence):
    if type(sequence) is not int or sequence < 0:
        raise ValueError("FLOW publication event sequence is invalid")


async def _read_head(cur, scope):
    await cur.execute("select scope_identity,revision,event_sequence,delta_sequence,manifest "
                      "from business_flow_content_heads where org_id=%s and scope_hash=%s for update",
                      (scope.org_id, scope.scope_hash))
    head = await cur.fetchone()
    if head is not None and head["scope_identity"] != scope.identity:
        raise ValueError("FLOW publication scope binding is corrupt")
    return head


async def _write_hashes(cur, scope, rows):
    if not rows:
        return 0
    await cur.execute("insert into business_flow_content_nodes(org_id,scope_hash,row_id,bucket_id,row_hash) "
        "select %s,%s,node_key,bucket_id,node_hash from jsonb_to_recordset(%s::jsonb) "
        "as input(node_key text,bucket_id smallint,node_hash text) "
        "on conflict(org_id,scope_hash,row_id) do update set row_hash=excluded.row_hash "
        "where business_flow_content_nodes.row_hash is distinct from excluded.row_hash",
        (scope.org_id, scope.scope_hash, Jsonb(rows)))
    return cur.rowcount


async def persist_flow_content_index(cur, *, scope, context, index, event_sequence, expected_root=None):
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
    # Serializes only first-registration races; normal patches lock the head.
    await cur.execute("select pg_advisory_xact_lock(hashtextextended(%s,0))",
                      ("flow-content:" + scope.org_id + ":" + scope.scope_hash,))
    head = await _read_head(cur, scope)
    if head is not None:
        if head["manifest"] == manifest and head["event_sequence"] == event_sequence:
            if (head["revision"] != context["revision"]
                    or expected_root is not None and head["manifest"]["root"] != expected_root):
                raise ValueError("FLOW full publication lost its baseline")
            return {"root": manifest["root"], "rows_written": 0}
        if (expected_root != head["manifest"].get("root") or event_sequence <= head["event_sequence"]):
            raise ValueError("FLOW full publication lost its baseline")
    elif expected_root is not None:
        raise ValueError("FLOW full publication baseline is missing")
    await cur.execute("insert into business_flow_content_heads"
        "(org_id,scope_hash,scope_identity,revision,event_sequence,manifest) values(%s,%s,%s,%s,%s,%s) "
        "on conflict(org_id,scope_hash) do update set revision=excluded.revision,event_sequence=excluded.event_sequence,"
        "manifest=excluded.manifest,delta_sequence=0,last_operation_id=null",
        (scope.org_id, scope.scope_hash, Jsonb(scope.identity), context["revision"], event_sequence, Jsonb(manifest)))
    rows = [{"node_key": key, "bucket_id": number, "node_hash": digest}
            for number in range(256) for key, digest in index.row_hashes(number).items()]
    written = 1 + await _write_hashes(cur, scope, rows)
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


async def prepare_flow_content_patch(cur, *, scope, expected_root, base_context, target_context,
                                     event_sequence, before_rows, upserts=(), deletes=()):
    """Verify exact before-images against only the necessary persisted buckets."""
    _check_context(scope, base_context)
    _check_context(scope, target_context)
    _check_sequence(event_sequence)
    upserts, deletes, before_rows = list(upserts), list(deletes), list(before_rows)
    touched = sorted({bucket_id(row["row_key"]) for row in upserts} | {bucket_id(key) for key in deletes})
    head = await _read_head(cur, scope)
    if (head is None or head["manifest"].get("root") != expected_root
            or head["revision"] != base_context["revision"] or event_sequence <= head["event_sequence"]):
        raise ValueError("FLOW patch baseline changed or is unavailable")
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
    count = sum(map(len, buckets.values()))
    return PreparedFlowContentPatch(scope, head["revision"], head["event_sequence"], head["delta_sequence"],
        target_context["revision"], event_sequence, freeze_flow_value(changes), count, count + 1, 2 if touched else 1)


async def persist_flow_content_patch(cur, prepared, *, operation_id):
    """CAS the head and actual changed digests in the caller's financial/outbox transaction."""
    if (not isinstance(prepared, PreparedFlowContentPatch) or not isinstance(operation_id, str)
            or not operation_id or operation_id != operation_id.strip()):
        raise ValueError("FLOW patch commit requires a prepared operation")
    scope, changes = prepared.scope, prepared.changes
    target = changes["target_manifest"]
    # Metadata-only publication still advances the CAS head; zero row writes
    # must not leave a newly committed context/root unrecorded.
    await cur.execute("update business_flow_content_heads set revision=%s,event_sequence=%s,manifest=%s,"
        "delta_sequence=delta_sequence+1,last_operation_id=%s where org_id=%s and scope_hash=%s "
        "and revision=%s and event_sequence=%s and delta_sequence=%s and manifest->>'root'=%s returning delta_sequence",
        (prepared.target_revision, prepared.target_event_sequence, Jsonb(target), operation_id,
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
    return {"schema_version": "flow_content_delta.v1", "root_schema": FlowBucketIndex.schema,
            "operation_id": operation_id, "scope_hash": scope.scope_hash,
            "base_revision": prepared.base_revision, "target_revision": prepared.target_revision,
            "base_event_sequence": prepared.base_event_sequence, "event_sequence": prepared.target_event_sequence,
            "base_delta_sequence": prepared.base_delta_sequence, "target_delta_sequence": head["delta_sequence"],
            "base_root": changes["base_root"], "target_root": target["root"],
            "changed_bucket_hashes": changes["changed_bucket_hashes"], "total_count": target["row_count"],
            "rows_written": written}
