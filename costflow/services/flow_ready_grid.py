"""Direct display columns and private edit materialization for a verified complete FLOW."""
from __future__ import annotations

import copy
from collections.abc import MutableMapping, Sequence, Set

from costflow.services.bounded_json import CanonicalJsonFloat
from costflow.services.flow_prepared_metadata import DeferredHeadValues
from costflow.views.grid_columns import FlowGridRow

HEAD = ("record_id", "level", "is_group", "background", "cost_code_level", "default_collapsed",
        "source_key", "record_key", "source_row_id", "parent_row_key", "merge_group")
STYLES = ("cell_backgrounds", "cell_fg", "cell_bold", "shared_columns", "span_overrides", "footer_own",
          "editable_override", "readonly_override", "tooltips", "semantic_edit_values")
SET_FIELDS = frozenset({"cell_bold", "shared_columns", "editable_override", "readonly_override"})
RAW_KEYS = ("_canonical_row_id", "row_id", "source_key", "is_deleted", "ledger_comparison", "__cloud_authoritative", "warning_flags", "row_kind", "record_key", "project_uid", "project_id", "entity_id", "id",
            "recognized_cost_code_key", "_source_recognized_cost_code", "flow_cost_code",
            "_source_sw_cost_code", "cost_code", "sw_cost_code", "recognized_cost_code_description")
_MISSING = object()
_FALLBACK = object()


def _pack_column(rows, name, raw):
    """Index scalars by type, retaining the difference between missing, null and empty."""
    pool = []
    positions = []
    lookup = {}
    for row in rows:
        cells = row.raw_cells if raw else row.cells
        value = cells.get(name, _MISSING)
        if value is _MISSING:
            positions.append(0)
        elif value is None or type(value) in (str, bool, int, float, CanonicalJsonFloat):
            key = type(value), value
            slot = lookup.get(key)
            if slot is None:
                slot = len(pool) + 2
                lookup[key] = slot
                pool.append(["canonical-float", float(value)] if type(value) is CanonicalJsonFloat else value)
            positions.append(slot)
        else:
            positions.append(1)
    return pool, positions


def columns_for_storage(rows, columns, cancelled, *, first_positions=()):
    """Generate one column at a time. Large edit-route dictionaries stay in the facts."""
    keys = tuple(dict.fromkeys(column.key for column in columns))
    heads = []
    for field in HEAD:
        values = [getattr(row, field) for row in rows]
        heads.append(values[0] if values and values.count(values[0]) == len(values) else values)
    for raw in (False, True):
        values = [bool(row.raw_cells if raw else row.cells) for row in rows]
        heads.append(values[0] if values and values.count(values[0]) == len(values) else values)
    yield "head", heads
    from costflow.services.flow_search_projection import PackedFlowSearch

    yield "search", PackedFlowSearch.encode(rows, keys)
    del heads
    # Most rows have no non-default styles. These are row-owned values on access.
    # Use only losslessly JSON-encodable scalar maps or sets. Other values take
    # the existing single-row presentation route.
    style_pool = []
    positions = []
    style_ids = {}
    for row in rows:
        data = vars(row)
        entries = []
        for field in STYLES:
            value = data.get(field)
            if not value:
                continue
            if field == "semantic_edit_values":
                # These are per-row editor values. Reading them through the
                # authenticated fact page keeps the paint/style dictionary small.
                entries.append((field, "source", ()))
            elif field in SET_FIELDS and isinstance(value, Set) and all(isinstance(k, str) for k in value):
                entries.append((field, "set", tuple(sorted(value))))
            elif isinstance(value, dict) and all(type(k) is str and (x is None or type(x) in (str, bool, int, float))
                                                  for k, x in value.items()):
                # Include the scalar type so 1 and True remain distinct in the pool.
                entries.append((field, "dict", tuple((k, type(x).__name__, x) for k, x in value.items())))
            else:
                entries.append((field, "source", ()))
        signature = tuple(entries)
        index = style_ids.get(signature)
        if index is None:
            index = style_ids[signature] = len(style_pool)
            style_pool.append(entries)
        positions.append(index)
    yield "style", [style_pool, positions]
    fields = ((False, keys), (True, tuple(dict.fromkeys((*keys, *RAW_KEYS)))))
    if first_positions:
        first_rows = [rows[i] for i in first_positions]
        first = {("raw/" if raw else "cell/") + name: _pack_column(first_rows, name, raw)
                 for raw, names in fields for name in names}
        yield "viewport", [first_positions, first]
    for raw, names in fields:
        for name in names:
            if cancelled is not None and cancelled.is_set():
                raise InterruptedError("FLOW display preparation cancelled")
            yield ("raw/" if raw else "cell/") + name, _pack_column(rows, name, raw)


def compact_legacy_editor_styles(value):
    """Fold the old per-editor style pools without rebuilding any business row."""
    import json

    pool, positions = value
    if not any(field == "semantic_edit_values" and kind == "dict"
               for record in pool for field, kind, _ in record):
        return None
    compact, lookup, slots = [], {}, []
    for record in pool:
        entry = [[field, "source", []] if field == "semantic_edit_values" and kind == "dict"
                 else [field, kind, items] for field, kind, items in record]
        signature = json.dumps(entry, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        index = lookup.get(signature)
        if index is None:
            index = lookup[signature] = len(compact)
            compact.append(entry)
        slots.append(index)
    if any(type(i) is not int or not 0 <= i < len(slots) for i in positions):
        raise ValueError("invalid FLOW style positions")
    return [compact, [slots[i] for i in positions]]


class FlowReadyGrid:
    def __init__(self, read_column, names, identities, query_index, row_factory, *, structure=None):
        self.read_column = read_column
        self.names = frozenset(names)
        self.ids = identities
        self.queries = query_index
        self.row_factory = row_factory
        self.heads, (styles, self.style_positions) = (
            structure if structure is not None else (read_column("head"), read_column("style"))
        )
        self.styles = [{field: (kind, items) for field, kind, items in record} for record in styles]
        if (type(self.heads) is not list or len(self.heads) != len(HEAD) + 2
                or any(isinstance(column, list) and len(column) != len(identities) for column in self.heads)
                or any(isinstance(column, DeferredHeadValues) and column.size != len(identities) for column in self.heads)
                or len(self.style_positions) != len(identities)
                or any(type(i) is not int or not 0 <= i < len(self.styles) for i in self.style_positions)):
            raise ValueError("invalid FLOW display heads")
        self.columns = {}
        self.viewport_positions = {}
        self.viewport_columns = {}
        if "viewport" in self.names:
            positions, columns = read_column("viewport")
            if (len(positions) > 128 or len(set(positions)) != len(positions)
                    or any(type(i) is not int or not 0 <= i < len(identities) for i in positions)):
                raise ValueError("invalid FLOW viewport positions")
            self.viewport_positions = {position: i for i, position in enumerate(positions)}
            self.viewport_columns = {field: self._unpack_column(value, len(positions)) for field, value in columns.items()}
        self.original = {}

    def bind_group_codes(self, layout, hide_split_rows):
        codes = [None] * len(self.ids)
        for code, positions, _stats in layout:
            for position in positions:
                codes[position] = code
        self.group_codes = codes
        self.hide_split_rows = hide_split_rows

    def is_flat(self):
        for field in ("cost_code_level", "parent_row_key", "level"):
            column = self.heads[HEAD.index(field)]
            if (any(column) if isinstance(column, list) else bool(column)):
                return False
        return True

    def concrete(self, position):
        if position not in self.original:
            self.original[position] = self.row_factory(position)
        return self.original[position]

    @staticmethod
    def _unpack_column(value, count):
        pool, positions = value
        if not isinstance(pool, list) or not isinstance(positions, list) or len(positions) != count:
            raise ValueError("invalid FLOW display column")
        return ([CanonicalJsonFloat(v[1]) if isinstance(v, list) and len(v) == 2
                 and v[0] == "canonical-float" else v for v in pool], positions)

    def _column(self, field):
        column = self.columns.get(field)
        if column is None:
            if field not in self.names:
                return _FALLBACK
            packed = self.read_column(field)
            column = self.columns[field] = _FALLBACK if packed is None else self._unpack_column(packed, len(self.ids))
        return column

    def _complete_pristine_rows(self, rows, field, *, require_leaf=False):
        if len(rows) != len(self.ids):
            return False
        checked = rows.materialized.items() if isinstance(rows, ReadyCanonicalRows) and rows.ready is self else enumerate(rows)
        for position, row in checked:
            if (not isinstance(row, ReadyGridRow) or row.ready is not self or row.position != position
                    or row._private is not None or row.group_parent is not None):
                return False
            data = vars(row)
            if require_leaf and ("parent_row_key" in data or "is_group" in data):
                return False
            if field in data:
                cells = data[field]
                if not isinstance(cells, _Cells) or cells.row is not row or cells.raw != (field == "raw_cells"):
                    return False
        return True

    def contract_row_counts(self, rows):
        if not self._complete_pristine_rows(rows, "raw_cells"):
            return None
        column = self._column("raw/row_kind")
        if column is _FALLBACK:
            return None
        pool, positions = column
        if 1 in positions:
            return None
        counts = {"contract": 0, "line": 0}
        for slot, value in enumerate(pool, 2):
            kind = str(value or "").strip().casefold()
            if kind in counts:
                counts[kind] += positions.count(slot)
        return counts["contract"], counts["line"]

    def financial_columns(self, rows, keys):
        """Return verified raw vectors only for an unmodified, uniform set of ordinary FLOW leaves."""
        if not keys or not set(keys) <= {"flow_amount", "split_amount"}:
            return None
        if self.heads[HEAD.index("is_group")] is not False or self.heads[HEAD.index("merge_group")]:
            return None
        if any({"footer_own", "shared_columns", "span_overrides"} & style.keys() for style in self.styles):
            return None
        kind = self._uniform_raw("row_kind")
        deleted = self._uniform_raw("is_deleted")
        if kind is _FALLBACK or deleted is _FALLBACK or deleted not in (None, False, ""):
            return None
        columns = {}
        for key in keys:
            column = self._column("raw/" + key)
            if column is _FALLBACK or 0 in column[1] or 1 in column[1]:
                return None
            columns[key] = column
        for row in rows:
            if (type(row) is not ReadyGridRow or row.ready is not self or row.group_parent is not None
                    or row._private is not None or row.row_id != self.ids[row.position] or row.row_id == "__totals__"):
                return None
            overrides = vars(row)
            if ("is_group" in overrides or "merge_group" in overrides or "footer_own" in overrides
                    and (type(overrides["footer_own"]) is not dict or overrides["footer_own"])
                    or overrides.get("shared_columns") or overrides.get("span_overrides")):
                return None
            raw = overrides.get("raw_cells")
            if "raw_cells" in overrides and not (type(raw) is _Cells and raw.row is row and raw.raw):
                return None
        return str(kind or "").strip().casefold(), columns

    def _uniform_raw(self, name):
        column = self._column("raw/" + name)
        if column is _FALLBACK:
            return _FALLBACK
        pool, positions = column
        slot = positions[0]
        if type(slot) is not int or positions.count(slot) != len(positions):
            return _FALLBACK
        if slot == 0:
            return None
        return pool[slot - 2] if 2 <= slot < len(pool) + 2 else _FALLBACK

    def header_choices(self, rows, key):
        """Read distinct values and colours from a complete, pristine canonical column."""
        checked = rows.materialized.values() if isinstance(rows, ReadyCanonicalRows) and rows.ready is self else rows
        if not self._complete_pristine_rows(rows, "cells") or any("cell_backgrounds" in vars(row) for row in checked):
            return None
        column = self._column("cell/" + key)
        if column is _FALLBACK:
            return None
        pool, positions = column
        slots = dict.fromkeys(positions)
        if 1 in slots:
            return None
        values = {}
        for slot in slots:
            if type(slot) is not int or not 0 <= slot < len(pool) + 2:
                raise ValueError("invalid FLOW display position")
            value = "" if slot == 0 else pool[slot - 2]
            if value is not None:
                values[str(value)] = None
        colors = {}
        for style in dict.fromkeys(self.style_positions):
            saved = self.styles[style].get("cell_backgrounds")
            if saved is not None and saved[0] != "dict":
                return None
            color = next((v for k, _, v in saved[1] if k == key), "") if saved else ""
            colors[str(color or "")] = None
        return tuple(values), tuple(colors)

    def get(self, raw, position, name, default):
        field = ("raw/" if raw else "cell/") + name
        column = self.columns.get(field)
        if column is None:
            offset = self.viewport_positions.get(position)
            if offset is not None and field in self.viewport_columns:
                position = offset
                column = self.viewport_columns[field]
            else:
                column = self._column(field)
        if column is _FALLBACK:
            return _FALLBACK
        pool, positions = column
        slot = positions[position]
        if type(slot) is not int or not 0 <= slot < len(pool) + 2:
            raise ValueError("invalid FLOW display position")
        if slot == 0:
            return default
        return _FALLBACK if slot == 1 else pool[slot - 2]


class _Cells(MutableMapping):
    """Read cached fields directly and keep row writes in a private mapping."""
    def __init__(self, row, raw):
        self.row = row
        self.raw = raw

    def _real_cells(self):
        row = self.row.materialize()
        return row.raw_cells if self.raw else row.cells

    def get(self, key, default=None):
        owner = self.row
        if owner._private is None:
            if self.raw and key == "_canonical_row_id" and owner.group_parent is not None:
                return owner.ready.ids[owner.position]
            value = owner.ready.get(self.raw, owner.position, key, default)
            if value is not _FALLBACK:
                return value
        return self._real_cells().get(key, default)

    def search_text(self, keys):
        owner = self.row
        if not self.raw and owner._private is None and owner.ready.queries is not None:
            bound, by_id = owner.ready.queries
            if keys == bound:
                return by_id[owner.ready.ids[owner.position]]
        cells = self._real_cells()
        read = getattr(cells, "search_text", None)
        return read(keys) if read is not None else None

    def __getitem__(self, key):
        value = self.get(key, _MISSING)
        if value is _MISSING:
            raise KeyError(key)
        return value

    def __contains__(self, key):
        return self.get(key, _MISSING) is not _MISSING

    def __setitem__(self, key, value):
        self._real_cells()[key] = value

    def __delitem__(self, key):
        del self._real_cells()[key]

    def __iter__(self):
        return iter(self._real_cells())

    def __bool__(self):
        if self.row._private is not None:
            return bool(self._real_cells())
        presence = self.row.ready.heads[len(HEAD) + int(self.raw)]
        return presence[self.row.position] if isinstance(presence, list) else presence

    def __len__(self):
        return len(self._real_cells())

    def items(self):
        return self._real_cells().items()

    def copy(self):
        return copy.copy(self._real_cells())

    __copy__ = copy

    def __deepcopy__(self, memo):
        return copy.deepcopy(self._real_cells(), memo)


class ReadyCanonicalRows(Sequence):
    """Stable canonical identities with private row handles created on access."""

    def __init__(self, ready):
        self.ready = ready
        self.materialized = {}

    def __len__(self):
        return len(self.ready.ids)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        import operator

        index = operator.index(index)
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        row = self.materialized.get(index)
        if row is None:
            row = self.materialized[index] = ReadyGridRow(self.ready, index)
        return row

    def select_flat_column(self, filters, sorts, keys):
        """Select by the same display strings without opening nonmatching business rows."""
        from costflow.services.header_filter_spec import HeaderFilterSpec

        if sorts or len(filters) != 1:
            return None
        key, spec = next(iter(filters.items()))
        if (type(spec) is not HeaderFilterSpec or spec.selected_colors is not None
                or keys and key not in keys or not self.ready._complete_pristine_rows(self, "cells", require_leaf=True)):
            return None
        heads = self.ready.heads
        if heads[HEAD.index("is_group")] is not False or heads[HEAD.index("parent_row_key")]:
            return None
        column = self.ready._column("cell/" + key)
        if column is _FALLBACK:
            return None
        pool, positions = column
        accepted = {i for i, value in enumerate(pool, 2) if spec.matches(str(value), "")}
        if spec.matches("", ""):
            accepted.add(0)
        limit = len(pool) + 2
        matches = []
        for position, slot in enumerate(positions):
            if type(slot) is not int or slot == 1 or not 0 <= slot < limit:
                return None
            if slot in accepted:
                matches.append(position)
        return [self[i] for i in matches]

    def __deepcopy__(self, memo):
        return copy.deepcopy(list(self), memo)


def canonical_row_sequence(rows):
    """Keep the immutable order or give the caller its own mutable list."""
    return rows if isinstance(rows, ReadyCanonicalRows) else list(rows)


class FlowGroupedRows(Sequence):
    """Ordered grid identities and headers with one private leaf per accessed business row."""

    def __init__(self, ready):
        self.ready = ready
        self.entries = []
        self.row_ids = []
        self.parents = []
        self.headers = {}
        self.children = {}
        self.accessed = {}
        self.display_positions = {}

    def retained_leaf(self, position, parent):
        identity = self.ready.ids[position] + "::local-cost-code::leaf"
        index = self.display_positions.get(identity)
        if index is not None and self.entries[index] == position and self.parents[index] == parent:
            return self[index]
        return None

    def append_header(self, row):
        self.headers[len(self.entries)] = row
        self.entries.append(row)
        self.row_ids.append(row.row_id)
        self.parents.append(None)

    def append_leaf(self, position, identity, parent):
        self.entries.append(position)
        self.row_ids.append(identity)
        self.parents.append(parent)

    def __len__(self):
        return len(self.entries)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        entry = self.entries[index]
        if not isinstance(entry, int):
            return entry
        identity = self.ready.ids[entry]
        row = self.children.get(identity)
        if row is None:
            row = ReadyGridRow(self.ready, entry, self.parents[index], display_id=self.row_ids[index])
            self.children[identity] = row
            self.accessed[index % len(self.entries)] = row
        return row

    def identity_positions(self):
        from itertools import chain

        for index, row in chain(self.headers.items(), self.accessed.items()):
            original = self.row_ids[index]
            if row.row_id != original:
                return {self[i].row_id: i for i in range(len(self))}
        if len(self.display_positions) == len(self.entries):
            return self.display_positions.copy()
        return dict(zip(self.row_ids, range(len(self.entries)), strict=True))

    def ordered_ids(self):
        ids = self.row_ids.copy()
        for index, row in self.headers.items():
            ids[index] = str(row.row_id or "")
        for index, row in self.accessed.items():
            ids[index] = str(row.row_id or "")
        return tuple(ids)

    def selection_cell_reader(self, key):
        """Read one displayed column without creating unopened leaves for a header selection."""
        column = self.ready._column("cell/" + key)
        if column is _FALLBACK:
            return None
        pool, slots = column

        def read(index):
            entry = self.entries[index]
            if type(entry) is int and index not in self.accessed:
                slot = slots[entry]
                if type(slot) is not int or not 0 <= slot < len(pool) + 2:
                    raise ValueError("invalid FLOW selection cell position")
                if slot == 0:
                    return ""
                if slot != 1:
                    return pool[slot - 2]
            return self[index].cells.get(key, "")

        return read

    def search_entries(self):
        for index, entry in enumerate(self.entries):
            yield index, self.accessed.get(index, entry)

    def outline_levels(self):
        levels = [2] * len(self)
        for index, row in self.headers.items():
            levels[index] = int(row.cost_code_level or 0)
        for index, row in self.accessed.items():
            levels[index] = int(row.cost_code_level or 0)
        return levels

    def has_merge_groups(self):
        column = self.ready.heads[HEAD.index("merge_group")]
        if any(column) if isinstance(column, list) else bool(column):
            return True
        return any(row.merge_group for row in self.headers.values()) or any(row.merge_group for row in self.accessed.values())


class _HeadValue:
    """Read an immutable structural column unless this private row overrides it."""
    def __init__(self, index):
        self.index = index

    def __get__(self, row, owner):
        if row is None:
            return self
        column = row.ready.heads[self.index]
        if type(column) is list:
            return column[row.position]
        if isinstance(column, DeferredHeadValues):
            return column.at(row.position)
        return column


class ReadyGridRow(FlowGridRow):
    __slots__ = ("ready", "position", "group_parent", "_private", "row_id")

    for _index, _field in enumerate(HEAD):
        locals()[_field] = _HeadValue(_index)
    del _index, _field

    def __init__(self, ready, position, parent=None, *, display_id=None):
        self.ready = ready
        self.position = position
        self.group_parent = parent
        self._private = None
        self.row_id = ready.ids[position]
        if parent is not None:
            self.row_id = display_id or self.row_id + "::local-cost-code::leaf"
            self.parent_row_key = parent
            self.cost_code_level = 2

    def prepared_group_code(self, hide_split_rows):
        directory = getattr(self.ready, "group_codes", None)
        raw = vars(self).get("raw_cells")
        if (directory is None or self.ready.hide_split_rows != hide_split_rows
                or self._private is not None or self.group_parent is not None
                or self.row_id != self.ready.ids[self.position]
                or "is_group" in vars(self)
                or raw is not None and not (isinstance(raw, _Cells) and raw.row is self and raw.raw)):
            return None
        return directory[self.position]

    def append_search_matches(self, keys, query, destination, offset):
        binding = self.ready.queries
        if self._private is not None or binding is None or keys != binding[0]:
            return False
        current = vars(self).get("cells")
        if current is not None and (not isinstance(current, _Cells) or current.row is not self or current.raw):
            return False
        search = getattr(binding[1], "append_matches", None)
        if search is None:
            return False
        search(self.position, query, destination, offset)
        return True

    def materialize(self):
        if self._private is None:
            original = self.ready.concrete(self.position)[0]
            row = copy.deepcopy(original)
            if self.group_parent is not None:
                row.raw_cells["_canonical_row_id"] = original.row_id
            row.row_id, row.parent_row_key, row.cost_code_level = self.row_id, self.parent_row_key, self.cost_code_level
            self._private = row
        return self._private

    def __getattr__(self, name):
        if name in ("cells", "raw_cells"):
            value = _Cells(self, name == "raw_cells")
        elif name in STYLES and self._private is None:
            saved = self.ready.styles[self.ready.style_positions[self.position]].get(name)
            if saved is None:
                value = set() if name in SET_FIELDS else {}
            elif saved[0] == "set":
                value = set(saved[1])
            elif saved[0] == "dict":
                value = {key: item for key, _kind, item in saved[1]}
            else:
                value = getattr(self.materialize(), name)
        elif name in ("editable_override", "readonly_override", "semantic_edit_values", "tooltips", *STYLES):
            value = getattr(self.materialize(), name)
        else:
            raise AttributeError(name)
        setattr(self, name, value)
        return value

    def __deepcopy__(self, memo):
        result = copy.deepcopy(self.materialize(), memo)
        result.row_id = self.row_id
        for name in (*HEAD, *STYLES):
            if name in vars(self):
                setattr(result, name, copy.deepcopy(vars(self)[name], memo))
        return result


class FlowRowMetadata(MutableMapping):
    """One immutable authority index with local metadata overrides and display aliases."""
    def __init__(self, ready, positions):
        self.ready = ready
        self.positions = positions
        self.aliases = {}
        self.changes = {}
        self.deleted = set()

    def copy(self):
        result = type(self)(self.ready, self.positions)
        result.aliases = self.aliases.copy()
        result.changes = self.changes.copy()
        result.deleted = self.deleted.copy()
        return result

    def canonical_copy(self):
        result = type(self)(self.ready, self.positions)
        result.changes = {key: v for key, v in self.changes.items() if key not in self.aliases}
        result.deleted = {key for key in self.deleted if key in self.positions}
        return result

    def alias(self, key, canonical):
        self.deleted.discard(key)
        self.aliases[key] = canonical

    def __contains__(self, key):
        return key not in self.deleted and (key in self.changes or key in self.aliases or key in self.positions)

    def __getitem__(self, key):
        if key in self.deleted:
            raise KeyError(key)
        if key in self.changes:
            return self.changes[key]
        canonical = self.aliases.get(key, key)
        if canonical in self.changes:
            return self.changes[canonical]
        return self.ready.concrete(self.positions[canonical])[1]

    def __setitem__(self, key, value):
        self.deleted.discard(key)
        self.changes[key] = value

    def __delitem__(self, key):
        if key not in self:
            raise KeyError(key)
        self.deleted.add(key)
        self.changes.pop(key, None)

    def __iter__(self):
        return (key for key in dict.fromkeys((*self.positions, *self.aliases, *self.changes)) if key not in self.deleted)

    def __len__(self):
        return (len(self.positions) + len(self.aliases) - len(self.deleted)
                + sum(key not in self.positions and key not in self.aliases for key in self.changes))
