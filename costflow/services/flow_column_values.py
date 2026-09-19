"""Immutable FLOW values sharing field positions across complete-build rows."""

from collections.abc import Mapping, MutableMapping
from types import MappingProxyType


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

    __slots__ = ("base", "changes", "deleted")

    def __init__(self, base, changes=None):
        if isinstance(base, FlowCellOverlay):
            self.base = base.base
            self.changes = dict(base.changes)
            self.deleted = set(base.deleted)
        elif isinstance(base, FlowColumnValues):
            self.base = base
            self.changes = {}
            self.deleted = set()
        else:
            raise TypeError("Grid overlay requires immutable FLOW columns")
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
        self.deleted.discard(key)
        self.changes[key] = value

    def __delitem__(self, key):
        self[key]  # Missing keys must still raise.
        self.changes.pop(key, None)
        if key in self.base:
            self.deleted.add(key)

    def __iter__(self):
        yield from (key for key in self.base if key not in self.deleted)
        yield from (key for key in self.changes if key not in self.base)

    def __len__(self):
        return len(self.base) - len(self.deleted) + sum(key not in self.base for key in self.changes)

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
