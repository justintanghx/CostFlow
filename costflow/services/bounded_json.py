"""Bound JSON encoder allocations without copying complete datasets."""

import json

from .flow_column_values import FlowColumnValues, flow_json_default


class CanonicalJsonFloat(float):
    """A decoded JSON number whose native encoding uses Python's exact bytes."""

    __slots__ = ()


class CanonicalJsonEncoder:
    """Encode the existing canonical bytes, sharing only immutable subtrees.

    Native JSON float formatting is not the Python canonical contract. Encode
    those scalars with the original encoder; unsupported native values fall
    back to that encoder for the whole fact, preserving legacy rejection rules.
    The cache belongs to one complete index build and is strictly bounded.
    """

    def __init__(self, *, parsed_floats=False):
        from .flow_row_store import FlowEditBindings, FlowValueDict, FlowValueList

        try:
            import orjson
        except ImportError:
            orjson = None
        self.native = orjson
        self.encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False, default=flow_json_default)
        self.shared = {}
        self.immutable = (FlowValueDict, FlowValueList)
        self.bindings = FlowEditBindings
        self.parsed_floats = parsed_floats

    def encode(self, value):
        if self.native is not None:
            try:
                if self.parsed_floats:
                    # Only the strict bundle parser supplies this path: all JSON
                    # floating values came through CanonicalJsonFloat. Native
                    # traversal can then reuse the frozen containers directly.
                    return self.native.dumps(value,
                        option=self.native.OPT_SORT_KEYS | self.native.OPT_PASSTHROUGH_SUBCLASS,
                        default=self._parsed_default)
                return self.native.dumps(self._prepare(value), option=self.native.OPT_SORT_KEYS)
            except (TypeError, ValueError, RecursionError):
                pass
        return self.encoder.encode(value).encode("utf-8")

    def _parsed_default(self, value):
        if type(value) is CanonicalJsonFloat:
            return self.native.Fragment(self.encoder.encode(float(value)).encode("utf-8"))
        if type(value) in (FlowColumnValues, self.bindings, self.immutable[0]):
            return dict(value.items())
        if isinstance(value, self.immutable[1]):
            return list(value)
        raise TypeError("native parsed canonical value is unsupported")

    def _prepare(self, value):
        kind = type(value)
        if value is None or kind in (str, int, bool):
            return value
        if kind in (float, CanonicalJsonFloat):
            return self.native.Fragment(self.encoder.encode(value).encode("utf-8"))
        shared = kind in self.immutable and len(value) <= 64
        if shared:
            saved = self.shared.get(id(value))
            if saved is not None and saved[0] is value:
                return saved[1]
        if kind is self.bindings:
            result = {}
            for key, (template, identity, revision, variable) in dict.items(value):
                result[key] = {**self._prepare(template["descriptor"]), "entity_id": self._prepare(identity),
                    "expected_revision": self._prepare(revision),
                    "payload": {**self._prepare(template["payload"]), **self._prepare(variable)}}
        elif kind in (dict, FlowColumnValues, self.immutable[0]):
            if any(type(key) is not str for key in value):
                raise TypeError("native canonical objects require string keys")
            result = {key: self._prepare(item) for key, item in value.items()}
        elif kind in (list, tuple, self.immutable[1]):
            result = [self._prepare(item) for item in value]
        else:
            raise TypeError("native canonical value is unsupported")
        if shared and len(self.shared) < 256:
            self.shared[id(value)] = (value, result)
        return result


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
            if type(item) not in (list, tuple):
                pending.extend(item)
            else:
                # Compact FLOW arrays contain mostly scalar cells. Account for
                # those directly instead of pushing and popping every cell through
                # the general container dispatcher. Containers still use the same
                # bounded traversal, including subclass and circular-value handling.
                for child in item:
                    child_kind = type(child)
                    if child_kind is str:
                        size += 2 + 6 * len(child)
                    elif child is None or child_kind is bool:
                        size += 7
                    elif child_kind is int:
                        size += int.bit_length(child) + 5
                    elif child_kind is float:
                        size += 32
                    else:
                        pending.append(child)
                        continue
                    nodes -= 1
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


