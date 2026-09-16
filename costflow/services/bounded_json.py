"""Bound JSON encoder allocations without copying complete datasets."""

import json

from .flow_column_values import FlowColumnValues, flow_json_default


def canonical_json_parts(payload):
    """Preserve sorted JSON bytes, encoding bounded whole facts in C.

    A 4096-node probe admits ordinary nested rows instead of repeatedly probing
    their children. Both this traversal and each C allocation remain bounded;
    oversized facts fall back to smaller pieces, including long text values.
    """
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=flow_json_default)
    active = set()

    def visit(value):
        if small_json_subtree(value, max_nodes=4096):
            yield encoder.encode(value).encode("utf-8")
        elif isinstance(value, str):
            yield b'"'
            characters = 65536 // 6
            for start in range(0, len(value), characters):
                yield encoder.encode(value[start:start + characters])[1:-1].encode("utf-8")
            yield b'"'
        elif isinstance(value, (dict, FlowColumnValues, list, tuple)):
            identity = id(value)
            if identity in active:
                raise ValueError("Circular reference detected")
            active.add(identity)
            try:
                mapping = isinstance(value, (dict, FlowColumnValues))
                yield b"{" if mapping else b"["
                items = sorted(value.items()) if mapping else value
                for index, item in enumerate(items):
                    if index:
                        yield b","
                    if mapping:
                        key, item = item
                        if not isinstance(key, str):
                            if key is None or isinstance(key, (int, float)):
                                key = encoder.encode(key)
                            else:
                                raise TypeError("JSON object keys must be str, int, float, bool or None")
                        yield from visit(key)
                        yield b":"
                    yield from visit(item)
                yield b"}" if mapping else b"]"
            finally:
                active.remove(identity)
        else:
            yield encoder.encode(value).encode("utf-8")

    yield from visit(payload)

def _flat_small_json_subtree(value, limit):
    """Bound shallow scalar facts without emitting one Python token per value."""
    kind = type(value)
    length = len(value)
    if length > 1024:
        return False
    size = 2 + 2 * length
    values = value.values() if kind is dict else value
    for item in values:
        scalar = type(item)
        if scalar is str:
            size += 2 + 6 * len(item)
        elif scalar is int:
            size += int.bit_length(item) + 5
        elif scalar is float:
            size += 32
        elif item is None or scalar is bool:
            size += 7
        else:
            return False
        if size > limit:
            return False
    if kind is dict:
        try:
            size += 2 * length + 6 * sum(map(str.__len__, value))
        except TypeError:
            return False
    return size <= limit


def small_json_subtree(value, shared_subtrees=None, *, canonical=False, chunk_bytes=65536, max_nodes=256):
    """Bound each C encoder call without traversing a large container twice."""
    pending = [value]
    nodes, size = max_nodes, 0
    limit = min(chunk_bytes, 64 * 1024)
    while pending:
        item = pending.pop()
        nodes -= 1
        if nodes < 0:
            return False
        # Most frame nodes are native scalars. Do not route each of them through
        # every container/subclass branch before accounting for its byte bound.
        kind = type(item)
        if kind is str:
            size += 2 + 6 * len(item)
        elif item is None or kind is bool:
            size += 7
        elif kind is int:
            size += int.bit_length(item) + 5
        elif kind is float:
            size += 32
        elif isinstance(item, str):
            size += 2 + 6 * len(item)  # Worst-case JSON escaping exceeds UTF-8 width.
        elif type(item) is dict:
            if shared_subtrees and id(item) in shared_subtrees:
                return False
            length = len(item)
            if length * 2 + len(pending) > nodes:
                return item is value and _flat_small_json_subtree(item, limit)
            size += 2 + 2 * length
            try:
                # Authority descriptors repeat these string keys at every row.
                # Count their exact same conservative bound in C, without one
                # Python stack entry/type-dispatch pass per individual key.
                key_bytes = 2 * length + 6 * sum(map(str.__len__, item))
            except TypeError:
                if canonical:
                    raise TypeError("canonical project JSON requires string object keys") from None
                # JSON also accepts numeric/bool/null keys. Keep their original
                # scalar accounting, including rejection of unsupported keys.
                for key, child in item.items():
                    pending.extend((key, child))
            else:
                nodes -= length
                size += key_bytes
                pending.extend(item.values())
        elif isinstance(item, (dict, FlowColumnValues)):
            if shared_subtrees and id(item) in shared_subtrees:
                return False
            # Subclasses can expose different JSON content through items().
            if len(item) * 2 + len(pending) > nodes:
                return False
            size += 2 + 2 * len(item)
            for key, child in item.items():
                if canonical and not isinstance(key, str):
                    raise TypeError("canonical project JSON requires string object keys")
                pending.extend((key, child))
        elif isinstance(item, (list, tuple)):
            if shared_subtrees and id(item) in shared_subtrees:
                return False
            if len(item) + len(pending) > nodes:
                return item is value and type(item) in (list, tuple) and _flat_small_json_subtree(item, limit)
            size += 2 + len(item)
            pending.extend(item)
        elif item is None or isinstance(item, bool):
            size += 7  # Includes quotes when the value occurs as an object key.
        elif isinstance(item, int):
            size += int.bit_length(item) + 5
        elif isinstance(item, float):
            size += 32
        else:
            size += 5  # None/bools; the encoder still rejects unsupported values.
        if size > limit:
            return False
    return True


