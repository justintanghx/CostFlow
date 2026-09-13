"""Project content buckets written inside the existing cache transaction."""

from .flow_bucket_hash import _hash, bucket_id
from .flow_row_store import freeze_flow_value
from .project_bucket_hash import ProjectBucketIndex, prepare_project_bucket_patch
from .project_fact_layout import project_layout, restore_project_nodes
from .project_fact_store import ProjectFactStore


def initialize(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS verified_project_blocks (scope_key TEXT NOT NULL, "
                 "bucket_id INTEGER NOT NULL CHECK(bucket_id BETWEEN 0 AND 255), payload BLOB NOT NULL, "
                 "PRIMARY KEY(scope_key,bucket_id))")
    conn.execute("CREATE TABLE IF NOT EXISTS verified_project_layout (scope_key TEXT PRIMARY KEY, payload BLOB NOT NULL)")


def clear(conn, scope_key):
    conn.execute("DELETE FROM verified_project_blocks WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM verified_project_layout WHERE scope_key=?", (scope_key,))


def write(conn, scope_key, store, encode, *, previous=None):
    """Encode only changed buckets; caller commits their encrypted head with them.

    ``previous`` must come from the caller's authenticated current cache head,
    read in this same transaction. The callback is the existing cache protector
    over compressed JSON. This helper neither commits nor activates a view.
    """
    if not conn.in_transaction:
        raise ValueError("project bucket writes require the cache transaction")
    if (not isinstance(scope_key, str) or not scope_key or not isinstance(store, ProjectFactStore)
            or store.bucket_index.schema != ProjectBucketIndex.schema):
        raise ValueError("project bucket write scope or store is invalid")
    manifest = store.bucket_index.manifest()
    old_hashes = [None] * 256
    if previous is not None:
        if (not isinstance(previous, dict) or previous.get("schema") != "project_blocks.v1"
                or previous.get("scope_key") != scope_key
                or previous.get("org_id") != store["org_id"] or previous.get("project_id") != store["project_id"]
                or type(previous.get("publication_revision")) is not int
                or previous["publication_revision"] != store.publication_revision
                or type(previous.get("delta_sequence")) is not int or previous["delta_sequence"] < 0):
            raise ValueError("project bucket previous head binding is invalid")
        old = previous.get("manifest")
        prepare_project_bucket_patch(old, org_id=store["org_id"], project_id=store["project_id"],
                                     buckets={}, before_nodes=[])
        if old["schema"] != ProjectBucketIndex.schema:
            raise ValueError("project bucket previous schema is unsupported")
        changed = manifest["root"] != old["root"]
        if store.delta_sequence != previous["delta_sequence"] + int(changed):
            raise ValueError("project bucket write skips its current generation")
        old_hashes = old["bucket_hashes"]
    elif store.delta_sequence != 0:
        raise ValueError("incremental project buckets require their previous head")
    for number, digest in enumerate(manifest["bucket_hashes"]):
        if digest == old_hashes[number]:
            continue
        nodes = [store.content_node(key) for key in store.bucket_index.row_ids(number)]
        protected = encode({"scope_key": scope_key, "bucket_id": number, "nodes": nodes})
        if not isinstance(protected, bytes) or not protected:
            raise ValueError("project cache protector returned no bytes")
        conn.execute("INSERT OR REPLACE INTO verified_project_blocks(scope_key,bucket_id,payload) VALUES(?,?,?)",
                     (scope_key, number, protected))
    layout = project_layout(store)
    layout_hash = _hash(layout)
    if previous is None or previous.get("layout_hash") != layout_hash:
        protected = encode({"scope_key": scope_key, "layout": layout})
        if not isinstance(protected, bytes) or not protected:
            raise ValueError("project cache protector returned no layout bytes")
        conn.execute("INSERT OR REPLACE INTO verified_project_layout(scope_key,payload) VALUES(?,?)",
                     (scope_key, protected))
    return {"schema": "project_blocks.v1", "scope_key": scope_key, "org_id": store["org_id"],
            "project_id": store["project_id"], "publication_revision": store.publication_revision,
            "delta_sequence": store.delta_sequence, "manifest": manifest, "layout_hash": layout_hash}


def read_nodes(conn, scope_key, head, decode, *, org_id, project_id):
    """Verify complete protected buckets against an authenticated head.

    Caller reads the head and these blocks in the same SQLite transaction.
    Returned nodes are immutable content, not an activated project view: order
    reconstruction and the surrounding snapshot authority remain caller duties.
    """
    if not conn.in_transaction:
        raise ValueError("project bucket reads require the cache transaction")
    if (not isinstance(scope_key, str) or not scope_key or not isinstance(head, dict)
            or head.get("schema") != "project_blocks.v1" or head.get("scope_key") != scope_key
            or not isinstance(org_id, str) or not org_id or head.get("org_id") != org_id
            or not isinstance(project_id, str) or not project_id or head.get("project_id") != project_id
            or type(head.get("publication_revision")) is not int or head["publication_revision"] < 1
            or type(head.get("delta_sequence")) is not int or head["delta_sequence"] < 0):
        raise ValueError("project bucket read head binding is invalid")
    manifest = head.get("manifest")
    prepare_project_bucket_patch(manifest, org_id=org_id, project_id=project_id, buckets={}, before_nodes=[])
    if manifest["schema"] != ProjectBucketIndex.schema:
        raise ValueError("project bucket read schema is unsupported")
    nodes, covered = {}, set()
    for number, protected in conn.execute(
            "SELECT bucket_id,payload FROM verified_project_blocks WHERE scope_key=?", (scope_key,)):
        block = decode(bytes(protected))
        if (type(number) is not int or not 0 <= number < 256 or number in covered
                or not isinstance(block, dict) or block.get("scope_key") != scope_key
                or type(block.get("bucket_id")) is not int or block["bucket_id"] != number
                or not isinstance(block.get("nodes"), list)):
            raise ValueError("project cache bucket binding mismatch")
        covered.add(number)
        for node in block["nodes"]:
            if not isinstance(node, dict) or not isinstance(node.get("row_key"), str):
                raise ValueError("project cache node is malformed")
            key = node["row_key"]
            if key in nodes or bucket_id(key) != number:
                raise ValueError("project cache node identity mismatch")
            nodes[key] = freeze_flow_value(node)
    if len(covered) != 256:
        raise ValueError("project cache bucket coverage is incomplete")
    index = ProjectBucketIndex({"schema": ProjectBucketIndex.schema, "org_id": org_id,
                                "project_id": project_id}, nodes.values())
    if index.manifest() != manifest:
        raise ValueError("project cache content differs from its authenticated head")
    return freeze_flow_value(nodes), index


def read(conn, scope_key, head, decode, *, org_id, project_id):
    """Restore canonical facts after both content and ordering are authenticated."""
    nodes, _ = read_nodes(conn, scope_key, head, decode, org_id=org_id, project_id=project_id)
    record = conn.execute("SELECT payload FROM verified_project_layout WHERE scope_key=?", (scope_key,)).fetchone()
    if record is None:
        raise ValueError("project cache layout is missing")
    body = decode(bytes(record[0]))
    if (not isinstance(body, dict) or body.get("scope_key") != scope_key
            or not isinstance(head.get("layout_hash"), str) or _hash(body.get("layout")) != head["layout_hash"]):
        raise ValueError("project cache layout binding mismatch")
    return restore_project_nodes(nodes, body["layout"], org_id=org_id, project_id=project_id,
                                 manifest=head["manifest"])
