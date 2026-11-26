"""Immutable FLOW values, shared column layouts and verified delta candidates."""

import hashlib
import json
from collections.abc import ItemsView, ValuesView
from functools import cached_property
from types import MappingProxyType

from .flow_bucket_hash import FlowBucketIndex, bucket_id


def _readonly(*args, **kwargs):
    raise TypeError("verified FLOW values are immutable; prepare a separate edit")


def identity_order_hash(identities):
    return hashlib.sha256(json.dumps(identities, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


class FlowValueList(list):
    """Read-only through normal collection APIs; still encodes as a JSON array."""

    __setitem__ = __delitem__ = __iadd__ = __imul__ = _readonly
    append = clear = extend = insert = pop = remove = reverse = sort = _readonly

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


class FlowValueDict(dict):
    """Verified nested values shared by snapshots; drafts copy affected fields."""

    __setitem__ = __delitem__ = __ior__ = _readonly
    clear = pop = popitem = setdefault = update = _readonly

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


class FlowEditBindings(FlowValueDict):
    """Immutable edit mapping retaining shared templates instead of full routes.

    Keys stay native dict keys for existing consumers. Values are assembled on
    access; JSON encoding, copying and equality expose the complete descriptors.
    Bindings contain only frozen templates/payloads and validated scalar identity.
    """

    def __getitem__(self, key):
        template, identity, revision, variable = dict.__getitem__(self, key)
        payload = FlowValueDict({**template["payload"], **variable})
        return FlowValueDict({**template["descriptor"], "entity_id": identity,
            "expected_revision": revision, "payload": payload})

    def __iter__(self):
        return dict.__iter__(self)

    def get(self, key, default=None):
        return self[key] if key in self else default

    def items(self):
        return ItemsView(self)

    def values(self):
        return ValuesView(self)

    def copy(self):
        return {key: self[key] for key in self}

    def without(self, key):
        """Filter a presentation-forbidden field without expanding other routes."""
        if key not in self:
            return self
        return FlowEditBindings({field: dict.__getitem__(self, field)
                                 for field in self if field != key})

    def __eq__(self, other):
        if not isinstance(other, dict):
            return NotImplemented
        return self.keys() == other.keys() and all(self[key] == other[key] for key in self)

    def __ne__(self, other):
        equal = self.__eq__(other)
        return NotImplemented if equal is NotImplemented else not equal

    def __or__(self, other):
        return self.copy() | other

    def __ror__(self, other):
        return other | self.copy()

    def __repr__(self):
        return repr(self.copy())


_EMPTY_FLOW_DICT = FlowValueDict()
_EMPTY_FLOW_LIST = FlowValueList()


def freeze_flow_value(value):
    # Native JSON scalars are already immutable. Most values in a complete FLOW
    # are scalars; avoid three container/subclass checks for each occurrence.
    if value is None or type(value) in (str, int, float, bool):
        return value
    if isinstance(value, (FlowValueDict, FlowValueList)):
        return value
    if isinstance(value, dict):
        if type(value) is dict and not value:
            return _EMPTY_FLOW_DICT
        # Keep scalar cells in this traversal instead of calling back into
        # Python for every cell of a complete FLOW. Containers still recurse.
        # A comprehension avoids a generator resume and pair allocation per
        # cell; its temporary mapping lasts only for this container's copy.
        return FlowValueDict({key: item if item is None or type(item) in (str, int, float, bool)
                              else freeze_flow_value(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        if type(value) in (list, tuple) and not value:
            return _EMPTY_FLOW_LIST
        return FlowValueList([item if item is None or type(item) in (str, int, float, bool)
                             else freeze_flow_value(item) for item in value])
    return value


def thaw_flow_value(value):
    """Explicit mutable copy for legacy adapters, never for ordinary edits."""
    from copy import deepcopy

    from .flow_column_values import FlowColumnValues

    if isinstance(value, (dict, FlowColumnValues)):
        return {key: thaw_flow_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [thaw_flow_value(item) for item in value]
    return deepcopy(value)


def freeze_flow_row(row, layouts):
    """Retain one immutable value vector with a bounded shared column layout."""
    from .flow_column_values import FlowColumnValues, pack_flow_values

    values = row.get("values")
    if isinstance(values, FlowColumnValues):
        # Reuse layouts on subsequent row deltas without copying their values.
        fields = tuple(values)
        if len(layouts) < 256:
            layouts.setdefault(fields, values.layout)
    elif isinstance(values, dict):
        row = {**row, "values": pack_flow_values(values, layouts)}
    return freeze_flow_value(row)


class FlowFactPages:
    """Hold the authenticated bytes of this read transaction through later edits."""
    def __init__(self, open_bucket):
        from threading import RLock

        self._open_bucket = open_bucket
        self._lock = RLock()
        self._decoded = {}
        self._layouts = {}

    def read(self, number, identity):
        with self._lock:
            if number not in self._decoded:
                self._decoded[number] = self._open_bucket(number, self._layouts)
            return self._decoded[number][identity]


class _FlowFactReference(FlowValueDict):
    """Immutable row mapping with resolution from a pinned, verified cache generation."""

    __slots__ = ("_pages", "_number", "_identity")
    __ior__ = _readonly

    def __init__(self, pages, number, identity):
        dict.__setitem__(self, "row_key", identity)
        self._pages = pages
        self._number = number
        self._identity = identity

    def _row(self):
        if self._number is None:
            self._number = bucket_id(self._identity)
        return self._pages.read(self._number, self._identity)

    def __getitem__(self, key):
        return self._identity if key == "row_key" else self._row()[key]

    def get(self, key, default=None):
        return self._identity if key == "row_key" else self._row().get(key, default)

    def __contains__(self, key):
        return key == "row_key" or key in self._row()

    def __iter__(self):
        return iter(self._row())

    def __reversed__(self):
        return reversed(self._row())

    def __len__(self):
        return len(self._row())

    def keys(self):
        return self._row().keys()

    def items(self):
        return self._row().items()

    def values(self):
        return self._row().values()

    def copy(self):
        return self._row().copy()

    def __eq__(self, other):
        return self._row() == (other._row() if isinstance(other, _FlowFactReference) else other)

    def __ne__(self, other):
        return not self == other

    def __or__(self, other):
        return self._row() | other

    def __ror__(self, other):
        return other | self._row()

    def __repr__(self):
        return repr(self._row())


class FlowRowStore(FlowValueList):
    """One base collection, identity positions and its versioned bucket index.

    Display order and pending drafts belong to the presentation layer. Iterating
    this collection always visits every authoritative row, including hidden rows.
    """

    def __init__(self, context, rows, *, expected_manifest=None, parsed_floats=False,
                 _cache_value_layouts=None, _cache_bucket_index=None):
        layouts = {}
        if _cache_value_layouts is None:
            list.__init__(self, (freeze_flow_row(row, layouts) for row in rows))
        else:
            # The private SQLite reader already froze these rows with its
            # bounded table of freshly made layouts. Retain the original
            # first-seen layout order by walking the verified row order here,
            # but do not enumerate the same compact column names for every row.
            from .flow_column_values import FlowColumnValues

            known = {id(layout): (fields, layout)
                     for fields, layout in _cache_value_layouts.items()
                     if type(layout) is MappingProxyType and tuple(layout) == fields}
            seen = set()

            def prepare(row):
                if (type(row) is FlowValueDict
                        and type(values := row.get("values")) is FlowColumnValues
                        and type(values.cells) is tuple):
                    identity = id(values.layout)
                    cached = known.get(identity)
                    if cached is not None and cached[1] is values.layout:
                        if len(layouts) < 256 and identity not in seen:
                            layouts.setdefault(*cached)
                            seen.add(identity)
                        return row
                return freeze_flow_row(row, layouts)

            list.__init__(self, map(prepare, rows))
        self.value_layouts = MappingProxyType(layouts)
        self.context = freeze_flow_value(context)
        self.bucket_index = (_cache_bucket_index if _cache_bucket_index is not None else
                             FlowBucketIndex(self.context, self, parsed_floats=parsed_floats))
        if expected_manifest is not None and self.bucket_index.manifest() != expected_manifest:
            raise ValueError("FLOW row store bucket manifest mismatch")
        self.row_id_to_position = MappingProxyType({row["row_key"]: index for index, row in enumerate(self)})
        self.identity_order = FlowValueList(self.row_id_to_position)
        self.order_hash = identity_order_hash(self.identity_order)

    @classmethod
    def from_verified_pages(cls, context, index, identities, order_hash, bucket_numbers, pages, *, load_context=None):
        result = list.__new__(_PagedFlowRows)
        list.__init__(result, identities)
        result._pages = pages
        result._buckets = bucket_numbers
        if load_context is None:
            result.context = freeze_flow_value(context)
        else:
            result._load_context = load_context
        result.value_layouts = MappingProxyType({})
        result.bucket_index = index
        result.row_id_to_position = MappingProxyType({key: i for i, key in enumerate(identities)})
        result.identity_order = FlowValueList(identities)
        result.order_hash = order_hash
        return result

    def row(self, identity):
        return self[self.row_id_to_position[identity]]

    def prepare_delta(self, *, base_root, target_context, target_root,
                      changed_bucket_hashes, upserts=(), deletes=()):
        """Return a verified candidate; caller still checks event/OCC/permissions.

        A failed candidate never edits the currently visible base. Unchanged row
        objects and hash buckets are retained, not deep-copied or re-serialized.
        """
        if base_root != self.bucket_index.root:
            raise ValueError("FLOW delta base root mismatch")
        if any(target_context.get(key) != self.context.get(key) for key in ("scope_key", "view_key", "schema")):
            raise ValueError("FLOW delta scope or schema mismatch")
        frozen_context = freeze_flow_value(target_context)
        layouts = dict(self.value_layouts)
        upserts = [freeze_flow_row(row, layouts) for row in upserts]
        deletes = tuple(deletes)
        index = self.bucket_index.changed(context=frozen_context, upserts=upserts, deletes=deletes)
        changed = {number: value for number, value in enumerate(index.bucket_hashes)
                   if value != self.bucket_index.bucket_hashes[number]}
        if index.root != target_root or changed != changed_bucket_hashes:
            raise ValueError("FLOW delta target root or buckets mismatch")
        replacements = {row["row_key"]: row for row in upserts}
        removed = set(deletes)
        candidate = list.__new__(FlowRowStore)
        candidate.context = frozen_context
        candidate.value_layouts = MappingProxyType(layouts)
        candidate.bucket_index = index
        if not deletes and all(identity in self.row_id_to_position for identity in replacements):
            # Copy references for atomic activation, not business values. Existing
            # identities keep their positions, so no unchanged row needs inspection
            # and the immutable position/order indexes can be shared verbatim.
            list.__init__(candidate, iter(self))
            for identity, row in replacements.items():
                list.__setitem__(candidate, self.row_id_to_position[identity], row)
            candidate.row_id_to_position = self.row_id_to_position
            candidate.identity_order, candidate.order_hash = self.identity_order, self.order_hash
        else:
            list.__init__(candidate, (replacements.get(row["row_key"], row)
                                     for row in self if row["row_key"] not in removed))
            list.extend(candidate, (row for row in upserts if row["row_key"] not in self.row_id_to_position))
            candidate.row_id_to_position = MappingProxyType({row["row_key"]: position
                                                             for position, row in enumerate(candidate)})
            candidate.identity_order = FlowValueList(candidate.row_id_to_position)
            candidate.order_hash = identity_order_hash(candidate.identity_order)
        return candidate


class _PagedFlowRows(FlowRowStore):
    """List of verified rows with stable row handles, instantiated only on access."""

    @cached_property
    def context(self):
        return freeze_flow_value(self._load_context())

    def __getitem__(self, position):
        if isinstance(position, slice):
            return [self[i] for i in range(*position.indices(len(self)))]
        item = list.__getitem__(self, position)
        if type(item) is str:
            with self._pages._lock:
                item = list.__getitem__(self, position)
                if type(item) is str:
                    number = None if self._buckets is None else self._buckets[item]
                    item = _FlowFactReference(self._pages, number, item)
                    list.__setitem__(self, position, item)
        return item

    def __iter__(self):
        return (self[i] for i in range(len(self)))

    def __reversed__(self):
        return (self[i] for i in range(len(self) - 1, -1, -1))

    def copy(self):
        return list(self)

    def __contains__(self, value):
        return any(row is value or row == value for row in self)

    def count(self, value):
        return sum(row is value or row == value for row in self)

    def index(self, value, start=0, stop=None):
        for i in range(*slice(start, stop).indices(len(self))):
            row = self[i]
            if row is value or row == value:
                return i
        raise ValueError("row is not in this FLOW snapshot")

    def __repr__(self):
        return repr(list(self))

    def __add__(self, other):
        return list(self) + other

    def __radd__(self, other):
        return other + list(self)

    def __mul__(self, count):
        return list(self) * count

    __rmul__ = __mul__

    def __eq__(self, other):
        if self is other:
            return True
        if not isinstance(other, list):
            return NotImplemented
        return len(self) == len(other) and all(a is b or a == b for a, b in zip(self, other, strict=False))

    def __ne__(self, other):
        equal = self.__eq__(other)
        return NotImplemented if equal is NotImplemented else not equal

    def __lt__(self, other):
        return list(self) < list(other) if isinstance(other, list) else NotImplemented

    def __le__(self, other):
        return list(self) <= list(other) if isinstance(other, list) else NotImplemented

    def __gt__(self, other):
        return list(self) > list(other) if isinstance(other, list) else NotImplemented

    def __ge__(self, other):
        return list(self) >= list(other) if isinstance(other, list) else NotImplemented
