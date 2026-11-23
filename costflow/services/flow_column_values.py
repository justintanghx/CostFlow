"""Immutable FLOW values sharing field positions across complete-build rows."""

from collections import OrderedDict
from collections.abc import Mapping, MutableMapping, MutableSet
from types import MappingProxyType

_EMPTY_CELL_ALIASES = MappingProxyType({})
_EMPTY_DELETED_FIELDS = frozenset()


class FlowColumnValues(Mapping):
    __slots__ = ("layout", "cells")

    def __init__(self, layout, cells):
        object.__setattr__(self, "layout", layout)
        object.__setattr__(self, "cells", cells)

    def __setattr__(self, name, value):
        raise TypeError("FLOW column values are immutable")

    def __delattr__(self, name):
        raise TypeError("FLOW column values are immutable")

    def __getitem__(self, key):
        return self.cells[self.layout[key]]

    def get(self, key, default=None):
        position = self.layout.get(key)
        return default if position is None else self.cells[position]

    def __contains__(self, key):
        return key in self.layout

    def __iter__(self):
        return iter(self.layout)

    def __len__(self):
        return len(self.cells)

    def items(self):
        return zip(self.layout, self.cells, strict=True)

    def values(self):
        return iter(self.cells)

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


class FlowCellOverlay(MutableMapping):
    """Private Grid changes over verified column values, without copying facts."""

    __slots__ = ("base", "changes", "deleted", "version")

    def __init__(self, base, changes=None):
        if isinstance(base, FlowCellOverlay):
            self.base = base.base
            self.changes = dict(base.changes)
            self.deleted = set(base.deleted) if base.deleted else _EMPTY_DELETED_FIELDS
        elif isinstance(base, FlowColumnValues):
            self.base = base
            self.changes = {}
            self.deleted = _EMPTY_DELETED_FIELDS
        else:
            raise TypeError("Grid overlay requires immutable FLOW columns")
        self.version = 0
        self.update(changes or {})

    def __getitem__(self, key):
        if key in self.deleted:
            raise KeyError(key)
        if key in self.changes:
            return self.changes[key]
        return self.base[key]

    def get(self, key, default=None):
        if key in self.deleted:
            return default
        if key in self.changes:
            return self.changes[key]
        return self.base.get(key, default)

    def __contains__(self, key):
        return key not in self.deleted and (key in self.changes or key in self.base)

    def __setitem__(self, key, value):
        if self.deleted:
            self.deleted.discard(key)
        self.changes[key] = value
        self.version += 1

    def __delitem__(self, key):
        self[key]  # Missing keys must still raise.
        self.version += 1
        self.changes.pop(key, None)
        if key in self.base:
            if not self.deleted:
                self.deleted = set()
            self.deleted.add(key)

    def __iter__(self):
        yield from (key for key in self.base if key not in self.deleted)
        yield from (key for key in self.changes if key not in self.base)

    def __len__(self):
        return len(self.base) - len(self.deleted) + sum(key not in self.base for key in self.changes)

    def __bool__(self):
        # A surviving authority field proves non-emptiness without walking
        # every private override on each financial/display lookup.
        return len(self.base) > len(self.deleted) or any(key not in self.base for key in self.changes)

    def copy(self):
        return FlowCellOverlay(self)

    def __copy__(self):
        return self.copy()

    def __deepcopy__(self, memo):
        from copy import deepcopy

        result = FlowCellOverlay(self.base)
        memo[id(self)] = result
        result.changes = deepcopy(self.changes, memo)
        result.deleted = self.deleted.copy()
        return result


def freeze_bound_columns(overlay, layouts):
    """Rebind a generated contract overlay to immutable facts before publication."""
    from .flow_row_store import freeze_flow_value

    base = overlay.base
    if overlay.deleted:
        return pack_flow_values(overlay, layouts={})
    key = (id(base.layout), tuple(overlay.changes))
    plan = layouts.get(key)
    if plan is None or plan[0] is not base.layout:
        positions = dict(base.layout)
        slots = tuple(positions.setdefault(field, len(positions)) for field in overlay.changes)
        layout = base.layout if len(positions) == len(base.layout) else MappingProxyType(positions)
        plan = (base.layout, layout, slots)
        if len(layouts) < 256:
            layouts[key] = plan
    _, layout, slots = plan
    cells = list(base.cells)
    cells.extend([None] * (len(layout) - len(cells)))
    for slot, value in zip(slots, overlay.changes.values(), strict=True):
        cells[slot] = freeze_flow_value(value)
    return FlowColumnValues(layout, tuple(cells))


class FlowDisplayCache:
    """One bounded formatting cache for a prepared Grid, independent of facts."""

    def __init__(self, formatter, limit=4096, *, plain_keys=()):
        self.formatter = formatter
        self.plain_keys = frozenset(plain_keys)
        self.limit = limit
        self.entries = OrderedDict()
        self.layouts = {}

    def display(self, cells, key):
        identity = (id(cells), getattr(cells.source, "version", 0), key)
        cached = self.entries.get(identity)
        if cached is not None:
            self.entries.move_to_end(identity)
            return cached[1]
        value = cells.aliases.get(key, cells.source.get(key))
        result = self.formatter(key, value, cells.source)
        self.entries[identity] = (cells, result)
        if len(self.entries) > self.limit:
            self.entries.popitem(last=False)
        return result


class FlowDisplayCells(MutableMapping):
    """On-demand strings over the existing verified values, with private edits."""

    __slots__ = ("source", "fields", "aliases", "overrides", "deleted", "cache", "search_record")

    def __init__(self, source, display_values, cache, *, aliases=None):
        self.source = source
        keys = tuple(display_values)
        fields = cache.layouts.get(keys)
        if fields is None:
            fields = MappingProxyType(dict.fromkeys(keys))
            if len(cache.layouts) < 256:
                cache.layouts[keys] = fields
        self.fields = fields
        self.aliases = ((dict(aliases) or _EMPTY_CELL_ALIASES) if aliases is not None else
                        ({key: value for key, value in display_values.items()
                          if key not in source or value != source[key]} or _EMPTY_CELL_ALIASES))
        self.overrides = {}
        self.deleted = _EMPTY_DELETED_FIELDS
        self.cache = cache
        self.search_record = None

    def bind_search(self, keys, text):
        self.search_record = (keys, text, getattr(self.source, "version", 0))

    def search_text(self, keys):
        record = self.search_record
        if record and record[0] == keys and record[2] == getattr(self.source, "version", 0):
            return record[1]
        return None

    def __getitem__(self, key):
        if key in self.deleted:
            raise KeyError(key)
        if key in self.overrides:
            return self.overrides[key]
        if key not in self.fields:
            raise KeyError(key)
        return self.cache.display(self, key)

    def get(self, key, default=None):
        if key in self.deleted:
            return default
        if key in self.overrides:
            return self.overrides[key]
        if key not in self.fields:
            return default
        if key in self.cache.plain_keys:
            value = self.aliases[key] if key in self.aliases else self.source.get(key)
            return "" if value is None else str(value)
        return self.cache.display(self, key)

    def __contains__(self, key):
        return key not in self.deleted and (key in self.fields or key in self.overrides)

    def __iter__(self):
        yield from (key for key in self.fields if key not in self.deleted)
        yield from (key for key in self.overrides if key not in self.fields)

    def __len__(self):
        return len(self.fields) - len(self.deleted) + sum(key not in self.fields for key in self.overrides)

    def __setitem__(self, key, value):
        if self.deleted:
            self.deleted.discard(key)
        self.search_record = None
        self.overrides[key] = value

    def __delitem__(self, key):
        if key not in self:
            raise KeyError(key)
        self.search_record = None
        self.overrides.pop(key, None)
        if key in self.fields:
            if not self.deleted:
                self.deleted = set()
            self.deleted.add(key)

    def __deepcopy__(self, memo):
        from copy import deepcopy

        result = object.__new__(type(self))
        memo[id(self)] = result
        result.source = deepcopy(self.source, memo)
        result.fields = self.fields
        result.aliases = (self.aliases if self.aliases is _EMPTY_CELL_ALIASES
                          else deepcopy(self.aliases, memo))
        result.overrides = deepcopy(self.overrides, memo)
        result.deleted = self.deleted.copy()
        result.cache = self.cache
        result.search_record = None
        if self.search_record and self.search_text(self.search_record[0]) is not None:
            result.bind_search(*self.search_record[:2])
        return result

    def __copy__(self):
        return self.__deepcopy__({})


class FlowFieldSet(MutableSet):
    """Share a Grid field profile until that row's presentation rights change."""

    __slots__ = ("base", "private")

    def __init__(self, values=()):
        self.base = values if isinstance(values, frozenset) else frozenset(values)
        self.private = None

    def __contains__(self, value):
        return value in (self.base if self.private is None else self.private)

    def __iter__(self):
        return iter(self.base if self.private is None else self.private)

    def __len__(self):
        return len(self.base if self.private is None else self.private)

    def _write(self):
        if self.private is None:
            self.private = set(self.base)
        return self.private

    def add(self, value):
        if value not in self:
            self._write().add(value)

    def discard(self, value):
        if value in self:
            self._write().discard(value)

    def update(self, *values):
        self._write().update(*values)

    def difference_update(self, *values):
        self._write().difference_update(*values)

    def clear(self):
        self.private = set()

    def __copy__(self):
        result = FlowFieldSet(self.base)
        result.private = None if self.private is None else self.private.copy()
        return result

    def __deepcopy__(self, memo):
        return self.__copy__()


def pack_flow_values(values, layouts):
    from .flow_row_store import freeze_flow_value

    fields = tuple(values)
    layout = layouts.get(fields)
    if layout is None:
        # A pathological schema cannot grow the shared directory unboundedly.
        if len(layouts) >= 256:
            return values
        layout = MappingProxyType({key: index for index, key in enumerate(fields)})
        layouts[fields] = layout
    return FlowColumnValues(layout, tuple(value if value is None or type(value) in (str, int, float, bool)
                                          else freeze_flow_value(value) for value in values.values()))


def flow_json_default(value):
    if isinstance(value, FlowColumnValues):
        return dict(value.items())
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")
