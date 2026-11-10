"""Bound JSON encoder allocations without copying complete datasets."""

import json

from .flow_column_values import FlowColumnValues, flow_json_default


class CanonicalJsonFloat(float):
    """A decoded JSON number whose native encoding uses Python's exact bytes."""

    __slots__ = ()


class CanonicalJsonEncoder:
    """Encode canonical bytes without copying already-frozen row trees.

    Ordinary cache values use the original C encoder, including its exact
    float and subclass contract. Strict bundle-parser values retain their
    native traversal path and use Python's bytes for marked float scalars.
    """

    def __init__(self, *, parsed_floats=False):
        from .flow_row_store import FlowEditBindings, FlowValueDict, FlowValueList

        try:
            import orjson
        except ImportError:
            orjson = None
        self.native = orjson
        self.shared = {}  # Compatibility accounting; no prepared tree is retained.
        self.encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False, default=flow_json_default)
        self.immutable = (FlowValueDict, FlowValueList)
        self.bindings = FlowEditBindings
        self.parsed_floats = parsed_floats

    def encode(self, value):
        # Native preparation duplicates every already-frozen row subtree.
        # The standard C encoder traverses compact mappings directly and is
        # already the byte contract for arbitrary Python floats/subclasses.
        if not self.parsed_floats:
            return self.encoder.encode(value).encode("utf-8")
        if self.native is not None:
            try:
                if self.parsed_floats:
                    # Only the strict bundle parser supplies this path: all JSON
                    # floating values came through CanonicalJsonFloat. Native
                    # traversal can then reuse the frozen containers directly.
                    return self.native.dumps(value,
                        option=self.native.OPT_SORT_KEYS | self.native.OPT_PASSTHROUGH_SUBCLASS,
                        default=self._parsed_default)
            except (TypeError, ValueError, RecursionError):
                pass
        return self.encoder.encode(value).encode("utf-8")

    def _parsed_default(self, value):
        if type(value) is CanonicalJsonFloat:
            return self.native.Fragment(self.encoder.encode(float(value)).encode("utf-8"))
        if type(value) is self.bindings:
            # Match FlowEditBindings.__getitem__ exactly, without constructing
            # two frozen descriptor wrappers only to copy them in this callback.
            # Every actual binding is still encoded; no route or digest is cached.
            return {field: {**template["descriptor"], "entity_id": identity,
                           "expected_revision": revision,
                           "payload": {**template["payload"], **variable}}
                    for field, (template, identity, revision, variable) in dict.items(value)}
        if type(value) in (FlowColumnValues, self.immutable[0]):
            return dict(value.items())
        if isinstance(value, self.immutable[1]):
            return list(value)
        raise TypeError("native parsed canonical value is unsupported")



def canonical_json_parts(payload):
    """Preserve sorted JSON bytes, encoding bounded whole facts in C.

    A 4096-node probe admits ordinary nested rows instead of repeatedly probing
    their children. Both this traversal and each C allocation remain bounded;
    oversized facts fall back to smaller pieces, including long text values.
    """
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=flow_json_default)
    parsed_encoder = CanonicalJsonEncoder(parsed_floats=True)
    # Keep this public hash function's historical NaN/error behavior on fallback.
    parsed_encoder.encoder = encoder
    active = set()
    scalar_bounds = {}

    def visit(value):
        native_safe = [True]
        if small_json_subtree(value, max_nodes=4096, scalar_bounds=scalar_bounds,
                              native_safe=native_safe):
            # The existing bound traversal proves that every floating value in
            # this chunk has the strict parser marker. Arbitrary Python floats
            # retain the standard encoder; no content digest is memoized.
            yield (parsed_encoder.encode(value) if native_safe[0]
                   else encoder.encode(value).encode("utf-8"))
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
        elif scalar in (float, CanonicalJsonFloat):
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


def small_json_subtree(value, shared_subtrees=None, *, canonical=False, chunk_bytes=65536,
                       max_nodes=256, scalar_bounds=None, native_safe=None):
    """Bound each C encoder call without traversing a large container twice."""
    from .flow_row_store import FlowEditBindings, FlowValueDict, FlowValueList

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
        if kind is FlowValueDict and scalar_bounds is not None:
            if shared_subtrees and id(item) in shared_subtrees:
                return False
            bound = scalar_bounds.get(id(item))
            if bound is None and len(scalar_bounds) < 256 and all(
                type(key) is str and type(child) is str for key, child in item.items()
            ):
                # Only closed, string-only immutable leaves qualify. This is a
                # bounded allocation estimate, not a digest or authority memo.
                length = len(item)
                bound = (item, 2 * length, 2 + 6 * length
                         + 6 * sum(map(len, item)) + 6 * sum(map(len, item.values())))
                scalar_bounds[id(item)] = bound
            if bound is not None:
                nodes -= bound[1]
                size += bound[2]
                if nodes < 0 or size > limit:
                    return False
                continue
        if kind is str:
            size += 2 + 6 * len(item)
        elif item is None or kind is bool:
            size += 7
        elif kind is int:
            size += int.bit_length(item) + 5
        elif kind in (float, CanonicalJsonFloat):
            if kind is float and native_safe is not None:
                native_safe[0] = False
            size += 32
        elif isinstance(item, str):
            size += 2 + 6 * len(item)  # Worst-case JSON escaping exceeds UTF-8 width.
        elif kind is FlowEditBindings:
            if shared_subtrees and id(item) in shared_subtrees:
                return False
            if len(item) * 2 + len(pending) > nodes:
                return False
            # Bound the expanded JSON descriptor without constructing it just
            # for this probe. The encoder still visits every actual descriptor.
            # Counting both payload pieces (and overridden template keys) is a
            # conservative upper bound, never a cached content/hash decision.
            size += 2 + 2 * len(item)
            for key, (template, identity, revision, variable) in dict.items(item):
                if canonical and not isinstance(key, str):
                    raise TypeError("canonical project JSON requires string object keys")
                pending.extend((key, template["descriptor"], template["payload"],
                                variable, identity, revision))
                size += 6 + 6 + 6 * (len("entity_id") + len("expected_revision") + len("payload"))
                nodes -= 3  # The three expanded descriptor keys above.
        elif kind in (dict, FlowValueDict, FlowColumnValues):
            if shared_subtrees and id(item) in shared_subtrees:
                return False
            length = len(item)
            if length * 2 + len(pending) > nodes:
                if native_safe is not None:
                    native_safe[0] = False
                return item is value and kind is dict and _flat_small_json_subtree(item, limit)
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
                # Most FLOW fields are scalar cells. Account for their bounds
                # here, rather than allocating and popping a second work stack.
                for child in item.values():
                    child_kind = type(child)
                    if child_kind is str:
                        size += 2 + 6 * len(child)
                    elif child is None or child_kind is bool:
                        size += 7
                    elif child_kind is int:
                        size += int.bit_length(child) + 5
                    elif child_kind in (float, CanonicalJsonFloat):
                        if child_kind is float and native_safe is not None:
                            native_safe[0] = False
                        size += 32
                    else:
                        pending.append(child)
                        continue
                    nodes -= 1
        elif isinstance(item, (dict, FlowColumnValues)):
            if native_safe is not None:
                native_safe[0] = False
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
                if native_safe is not None:
                    native_safe[0] = False
                return item is value and type(item) in (list, tuple) and _flat_small_json_subtree(item, limit)
            size += 2 + len(item)
            if kind not in (list, tuple, FlowValueList):
                if native_safe is not None:
                    native_safe[0] = False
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
                    elif child_kind in (float, CanonicalJsonFloat):
                        if child_kind is float and native_safe is not None:
                            native_safe[0] = False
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
            if native_safe is not None:
                native_safe[0] = False
            size += 32
        else:
            if native_safe is not None:
                native_safe[0] = False
            size += 5  # None/bools; the encoder still rejects unsupported values.
        if size > limit:
            return False
    return True
