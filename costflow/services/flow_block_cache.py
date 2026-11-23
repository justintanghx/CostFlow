"""FLOW bucket persistence inside the existing verified-cache transaction."""

from .flow_bucket_hash import bucket_id, bundle_root_context
from .flow_edit_routes import compact_flow_edit_routes
from .flow_row_store import FlowRowStore, freeze_flow_row, freeze_flow_value, identity_order_hash

REFERENCE = "_verified_flow_blocks_v1"


def initialize(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS verified_flow_blocks (scope_key TEXT NOT NULL, "
                 "bucket_id INTEGER NOT NULL, payload BLOB NOT NULL, PRIMARY KEY(scope_key,bucket_id))")
    conn.execute("CREATE TABLE IF NOT EXISTS verified_flow_order (scope_key TEXT PRIMARY KEY, payload BLOB NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS verified_flow_content_checks "
                 "(scope_key TEXT PRIMARY KEY, protected_digest BLOB NOT NULL)")


def clear(conn, scope_key):
    conn.execute("DELETE FROM verified_flow_content_checks WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM verified_flow_blocks WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM verified_flow_order WHERE scope_key=?", (scope_key,))


def write(conn, scope_key, payload, encode, *, previous=None):
    """Return an encrypted-head payload; caller commits blocks and head together."""
    store = payload["rows"]
    if not isinstance(store, FlowRowStore) or store.context != bundle_root_context(store.context, payload):
        raise ValueError("FLOW cache requires a payload-bound row store")
    previous = previous or {}
    if previous and previous.get("scope_key") != scope_key:
        raise ValueError("FLOW cache base scope mismatch")
    manifest = store.bucket_index.manifest()
    previous_hashes = previous.get("manifest", {}).get("bucket_hashes", [None] * 256)
    changed = {number for number in range(256) if manifest["bucket_hashes"][number] != previous_hashes[number]}
    for number in changed:
        rows = [store.row(identity) for identity in store.bucket_index.row_ids(number)]
        conn.execute("INSERT OR REPLACE INTO verified_flow_blocks(scope_key,bucket_id,payload) VALUES(?,?,?)",
                     (scope_key, number, encode({"scope_key": scope_key, "bucket_id": number, "rows": rows})))
    identities, order_hash = store.identity_order, store.order_hash
    if order_hash != previous.get("order_hash"):
        conn.execute("INSERT OR REPLACE INTO verified_flow_order(scope_key,payload) VALUES(?,?)",
                     (scope_key, encode({"scope_key": scope_key, "identities": identities})))
    return {REFERENCE: {"scope_key": scope_key, "manifest": manifest, "order_hash": order_hash,
                        "context": {key: value for key, value in store.context.items() if key != "payload_metadata"}},
            "metadata": {key: value for key, value in payload.items() if key != "rows"}}


def read(conn, scope_key, stub, decode, *, parsed_floats=False):
    reference = stub[REFERENCE]
    if reference.get("scope_key") != scope_key:
        raise ValueError("FLOW cache scope mismatch")
    order_record = conn.execute("SELECT payload FROM verified_flow_order WHERE scope_key=?", (scope_key,)).fetchone()
    if order_record is None:
        raise ValueError("FLOW cache order is missing")
    order = decode(bytes(order_record["payload"]))
    identities = order["identities"]
    if order.get("scope_key") != scope_key or identity_order_hash(identities) != reference["order_hash"]:
        raise ValueError("FLOW cache order binding mismatch")
    # Keep ciphertext residency bounded while the verified rows accumulate in
    # the caller's existing SQLite read transaction.
    rows = {}
    value_layouts, edit_templates = {}, {}
    seen_buckets = set()
    for record in conn.execute("SELECT bucket_id,payload FROM verified_flow_blocks WHERE scope_key=?", (scope_key,)):
        number = record["bucket_id"]
        if type(number) is not int or not 0 <= number < 256 or number in seen_buckets:
            raise ValueError("FLOW cache bucket coverage is incomplete")
        seen_buckets.add(number)
        block = decode(bytes(record["payload"]))
        if block.get("scope_key") != scope_key or block.get("bucket_id") != number:
            raise ValueError("FLOW cache bucket binding mismatch")
        for row in block["rows"]:
            identity = row["row_key"]
            if identity in rows or bucket_id(identity) != number:
                raise ValueError("FLOW cache row identity mismatch")
            if "field_mutations" in row:
                row["field_mutations"] = compact_flow_edit_routes(row["field_mutations"], edit_templates)
            rows[identity] = freeze_flow_row(row, value_layouts)
        del block, record
    if len(seen_buckets) != 256:
        raise ValueError("FLOW cache bucket coverage is incomplete")
    if len(identities) != len(rows) or len(set(identities)) != len(identities) or set(identities) != rows.keys():
        raise ValueError("FLOW cache row order coverage mismatch")
    payload = {key: freeze_flow_value(value) for key, value in stub["metadata"].items()}
    context = bundle_root_context(reference["context"], payload)
    payload["rows"] = FlowRowStore(context, (rows[identity] for identity in identities),
                                   expected_manifest=reference["manifest"], parsed_floats=parsed_floats,
                                   _cache_value_layouts=value_layouts)
    return payload
