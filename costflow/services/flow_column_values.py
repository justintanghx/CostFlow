"""Immutable FLOW values sharing field positions across complete-build rows."""

from collections.abc import Mapping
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
