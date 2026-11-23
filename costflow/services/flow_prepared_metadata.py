"""Lossless storage for repeated immutable values in a prepared FLOW metadata head."""
import json
import struct

from .flow_row_store import FlowValueDict, FlowValueList


def _pack(metadata):
    """Share exact typed values and ordered object shapes within this head."""
    shapes = {}
    nodes = {}
    values = []

    def encode(value):
        if isinstance(value, dict):
            keys = tuple(value)
            shape = shapes.setdefault(keys, len(shapes))
            children = tuple(encode(child) for child in value.values())
            key = ("map", shape, children)
            entry = [shape, *children]
        elif isinstance(value, list):
            children = tuple(encode(child) for child in value)
            key = ("list", children)
            entry = [-1, *children]
        else:
            key = (type(value), struct.pack(">d", value) if type(value) is float else value)
            entry = value
        index = nodes.get(key)
        if index is None:
            index = nodes[key] = len(values)
            values.append(entry)
        return index

    root = encode(metadata)
    return [list(shapes), values, root]


def _unpack(data):
    """Rebuild ordinary read-only JSON mappings and lists in dependency order."""
    shapes, nodes, root = data
    values = []
    for node in nodes:
        if isinstance(node, list):
            shape, *children = node
            if shape == -1:
                value = FlowValueList(map(values.__getitem__, children))
            else:
                value = FlowValueDict(zip(shapes[shape], map(values.__getitem__, children), strict=True))
        else:
            value = node
        values.append(value)
    return values[root]


def read_head(conn, scope_key, protected, digest, decode, protector):
    """Use a lossless derivative only for this exact transaction's source ciphertext."""
    if len(protected) < 262144:
        return decode(protected)
    try:
        from compression import zstd
    except ImportError:
        return decode(protected)

    import sqlite3

    from .business_api_read_cache import ReadCacheProtectionError

    prefix = b"CostFlow FLOW metadata v1\0" + scope_key.encode("utf8") + b"\0" + bytes.fromhex(digest)
    errors = (sqlite3.Error, ValueError, TypeError, IndexError, KeyError, OSError,
              ReadCacheProtectionError, zstd.ZstdError)
    try:
        row = conn.execute("SELECT payload FROM flow_prepared_metadata WHERE scope_key=? AND source_digest=?",
                           (scope_key, digest)).fetchone()
        if row is not None:
            packet = protector.unprotect(row[0])
            if packet.startswith(prefix):
                head, graph = json.loads(zstd.decompress(packet[len(prefix):]))
                head["metadata"] = _unpack(graph)
                return head
    except errors:
        pass

    head = decode(protected)
    if not isinstance(head, dict) or not isinstance(head.get("metadata"), dict):
        return head
    try:
        data = [{k: v for k, v in head.items() if k != "metadata"}, _pack(head["metadata"])]
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")
        packet = protector.protect(prefix + zstd.compress(raw, level=8))
        # Source and derivative are read/written through the same SQLite snapshot.
        # An intervening writer makes an upgrade fail without invalidating business data.
        conn.execute("INSERT OR REPLACE INTO flow_prepared_metadata(scope_key,source_digest,payload) VALUES(?,?,?)",
                     (scope_key, digest, packet))
    except errors:
        pass
    return head
