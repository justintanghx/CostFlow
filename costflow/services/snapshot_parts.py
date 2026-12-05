"""Read changed parts of an authoritative JSON publication by content digest."""

import base64
import hashlib
import json
import re
import zlib

from .cloud_runtime import _canonical_json_bytes

ATOM = re.compile(rb"[^,]{1,1024},?|,")
BATCH = 64
BLOCK_BYTES = 60 * 1024


def _leaves(parts):
    # Commas occur in both JSON syntax and values. Either is a valid byte
    # boundary. Preserve incomplete atoms across encoder buffers.
    pending = b""
    leaf = bytearray()
    for part in parts:
        data = pending + part
        pending = b""
        for match in ATOM.finditer(data):
            atom = match[0]
            if match.end() == len(data) and not atom.endswith(b","):
                pending = atom
                break
            leaf.extend(atom)
            if len(leaf) >= 1024 or (len(leaf) >= 128 and zlib.crc32(atom) % 8 == 0):
                yield bytes(leaf)
                leaf.clear()
    leaf.extend(pending)
    if leaf:
        yield bytes(leaf)


def _node(nodes, raw):
    identity = hashlib.sha256(raw).digest()
    nodes.setdefault(identity, raw)
    return identity


def _wire_parts(payload, *, blocks=False):
    # Contract override revisions are repeated in every FLOW row. Keep their
    # exact presence, type and order separately so a single cloud revision
    # change does not invalidate the unchanged bytes of thousands of rows.
    field = "contract_override_revision"
    rows = payload.get("rows") if isinstance(payload, dict) else None
    runs = []
    if isinstance(rows, list) and payload.get("view_key") == "flow":
        for row in rows:
            values = row.get("values", {})
            item = [values[field]] if field in values else []
            if item and type(item[0]) not in (type(None), int, str):
                runs.clear()
                break
            if runs and runs[-1][1:] == item:
                runs[-1][0] += 1
            else:
                runs.append([1, *item])
    normalize = bool(runs and any(len(run) > 1 for run in runs))
    if not normalize and not (blocks and isinstance(rows, list)):
        yield b"[null,"
        yield from _canonical_json_bytes(payload)
    else:
        yield b"["
        yield from _canonical_json_bytes(runs if normalize else None)
        yield b",{"
        for index, key in enumerate(sorted(payload)):
            if index:
                yield b","
            yield from _canonical_json_bytes(key)
            yield b":"
            if key != "rows":
                yield from _canonical_json_bytes(payload[key])
                continue
            yield b"["
            from .flow_column_values import flow_json_default

            encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=flow_json_default)
            for position, row in enumerate(rows):
                if position:
                    yield b","
                if normalize and field in row.get("values", {}):
                    values = dict(row["values"])
                    del values[field]
                    row = {**row, "values": values}
                if blocks:
                    yield encoder.encode(row).encode("utf-8")
                else:
                    yield from _canonical_json_bytes(row)
            yield b"]"
        yield b"}"
    yield b"]"


def _decode_wire(raw):
    runs, payload = json.loads(raw)
    if runs is None:
        return payload
    rows = payload["rows"]
    cursor = 0
    for run in runs:
        count = run[0]
        if (len(run) not in (1, 2) or type(count) is not int or count <= 0 or cursor + count > len(rows)):
            raise ValueError("invalid FLOW revision range")
        if len(run) == 2:
            for pos in range(cursor, cursor + count):
                rows[pos]["values"]["contract_override_revision"] = run[1]
        cursor += count
    if cursor != len(rows):
        raise ValueError("incomplete FLOW revision column")
    return payload


def _row_blocks(parts):
    """Anchor boundaries on encoded rows so a local insertion only shifts nearby blocks."""
    buffer = bytearray()
    for part in parts:
        if len(buffer) + len(part) > BLOCK_BYTES and buffer:
            yield bytes(buffer)
            buffer.clear()
        for start in range(0, len(part) - BLOCK_BYTES + 1, BLOCK_BYTES):
            yield part[start:start + BLOCK_BYTES]
        buffer.extend(part[len(part) // BLOCK_BYTES * BLOCK_BYTES:])
        if len(buffer) >= 8192 and len(part) > 16 and zlib.crc32(part) % 8 == 0:
            yield bytes(buffer)
            buffer.clear()
    if buffer:
        yield bytes(buffer)


def index_payload(payload, *, nodes=None, blocks=False):
    """Index canonical bytes. Local and cloud storage formats can differ."""
    if nodes is None:
        nodes = {}
    wire = _wire_parts(payload, blocks=blocks)
    leaves = _row_blocks(wire) if blocks else _leaves(wire)
    level = [_node(nodes, b"L" + leaf) for leaf in leaves]
    while len(level) > 1:
        parents = []
        children = []
        for identity in level:
            children.append(identity)
            if len(children) >= 32 or (len(children) >= 8 and identity[0] % 8 == 0):
                parents.append(_node(nodes, b"B" + b"".join(children)))
                children.clear()
        if children:
            parents.append(_node(nodes, b"B" + b"".join(children)))
        level = parents
    return level[0].hex(), nodes


def read_changed_payload(base, root, fetch, *, blocks=False, local_nodes=None):
    if not isinstance(root, str) or not re.fullmatch("[0-9a-f]{64}", root):
        raise ValueError("invalid snapshot directory root")
    nodes = local_nodes if local_nodes is not None else (index_payload(base, blocks=blocks)[1] if base is not None else {})
    max_leaf = BLOCK_BYTES + 1 if blocks else 2050
    pending = {bytes.fromhex(root)}
    seen = set()
    while pending:
        missing = [key for key in pending if key not in nodes]
        for start in range(0, len(missing), BATCH):
            batch = missing[start:start + BATCH]
            requested = [key.hex() for key in batch]
            received = fetch(requested)
            if not isinstance(received, dict) or set(received) != set(requested):
                raise ValueError("incomplete snapshot part response")
            for key in batch:
                raw = base64.b64decode(received[key.hex()], validate=True)
                if hashlib.sha256(raw).digest() != key:
                    raise ValueError("snapshot part content mismatch")
                nodes[key] = raw
        seen.update(pending)
        children = set()
        for key in pending:
            raw = nodes[key]
            if raw[:1] == b"B":
                if len(raw) <= 1 or len(raw) > 1025 or (len(raw) - 1) % 32:
                    raise ValueError("invalid snapshot directory")
                children.update(raw[i:i+32] for i in range(1, len(raw), 32))
            elif raw[:1] != b"L" or not 1 < len(raw) <= max_leaf:
                raise ValueError("invalid snapshot data")
        pending = children - seen

    def parts(key):
        raw = nodes[key]
        if raw[:1] == b"L":
            yield raw[1:]
        else:
            for i in range(1, len(raw), 32):
                yield from parts(raw[i:i+32])

    return _decode_wire(b"".join(parts(bytes.fromhex(root))))
