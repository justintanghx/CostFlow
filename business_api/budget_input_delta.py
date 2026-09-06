"""Reversible changes to budget input cells and metadata, not workbook copies."""

import json
from bisect import bisect_left
from copy import deepcopy

from .repository import MutationRejected

MAX_BUDGET_DELTA_BYTES = 2 * 1024 * 1024
MAX_BUDGET_DELTA_EDITS = 20_000


def _same(left, right):
    return json.dumps(left, sort_keys=True, ensure_ascii=False) == json.dumps(right, sort_keys=True, ensure_ascii=False)


def budget_input_delta(before, after):
    changes = []
    encoded_size = 2

    def check_count():
        if len(changes) >= MAX_BUDGET_DELTA_EDITS:
            raise MutationRejected(409, "edit_history_capacity", "this budget edit exceeds the supported changed-cell count")

    def check_size(size):
        if size > MAX_BUDGET_DELTA_BYTES:
            raise MutationRejected(409, "edit_history_capacity", "this budget edit exceeds the supported history change size")

    def measured_size(value, used):
        for chunk in json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).iterencode(value):
            used += len(chunk.encode("utf-8"))
            check_size(used)
        return used

    def add(change):
        nonlocal encoded_size
        check_count()
        encoded_size = measured_size(change, encoded_size + bool(changes))
        changes.append(change)

    def splice(path, start, old, first, end, new, last, limit):
        # Count and measure referenced rows before allocating either slice.
        check_count()
        used = measured_size({"path": path, "splice": start, "before": [], "after": []}, encoded_size + bool(changes))
        for values, begin, stop in ((old, first, end), (new, last, limit)):
            for index in range(begin, stop):
                used = measured_size(values[index], used + (index > begin))
        add({"path": path, "splice": start, "before": old[first:end], "after": new[last:limit]})

    def visit(old, new, path):
        if type(old) is dict and type(new) is dict:
            for key in sorted(old.keys() | new.keys()):
                if key in old and key in new:
                    visit(old[key], new[key], [*path, key])
                else:
                    add({"path": [*path, key], "before": {"present": key in old, "value": old.get(key)},
                                    "after": {"present": key in new, "value": new.get(key)}})
        elif type(old) is list and type(new) is list:
            if len(old) == len(new):
                for index, (first, last) in enumerate(zip(old, new, strict=True)):
                    visit(first, last, [*path, index])
            else:
                # Index exact row values once. This keeps disjoint cell edits and
                # insertions small without a quadratic longest-subsequence diff.
                tokens = [[json.dumps(value, sort_keys=True, ensure_ascii=False) for value in values]
                          for values in (old, new)]
                positions = []
                for values in tokens:
                    index = {}
                    for position, token in enumerate(values):
                        index.setdefault(token, []).append(position)
                    positions.append(index)

                def next_position(index, token, start):
                    candidates = index.get(token, [])
                    offset = bisect_left(candidates, start)
                    return candidates[offset] if offset < len(candidates) else None

                first = last = 0
                while first < len(old) and last < len(new):
                    if tokens[0][first] == tokens[1][last]:
                        first += 1
                        last += 1
                        continue
                    insert_end = next_position(positions[1], tokens[0][first], last + 1)
                    delete_end = next_position(positions[0], tokens[1][last], first + 1)
                    if insert_end is not None and (delete_end is None or insert_end - last <= delete_end - first):
                        splice(path, last, old, first, first, new, last, insert_end)
                        last = insert_end
                    elif delete_end is not None:
                        splice(path, last, old, first, delete_end, new, last, last)
                        first = delete_end
                    else:
                        visit(old[first], new[last], [*path, last])
                        first += 1
                        last += 1
                if first < len(old) or last < len(new):
                    splice(path, last, old, first, len(old), new, last, len(new))
        elif not _same(old, new):
            add({"path": path, "before": {"present": True, "value": old},
                            "after": {"present": True, "value": new}})

    visit(before, after, [])
    return changes


def restore_budget_inputs(current, changes, *, side):
    """Apply only the guarded original input changes to the current version."""
    if side not in {"before", "after"}:
        raise ValueError("invalid budget restoration side")
    expected_side = "after" if side == "before" else "before"
    result = deepcopy(current)
    # Paths describe successive forward states; undo reverses that order so
    # earlier cell coordinates remain valid across inserted/deleted rows.
    for change in reversed(changes) if side == "before" else changes:
        path = change["path"]
        expected, desired = change[expected_side], change[side]
        try:
            parent = result
            for key in path[:-1]:
                parent = parent[key]
            key = path[-1] if path else None
            if "splice" in change:
                target = parent[key] if path else result
                start = change["splice"]
                if not isinstance(target, list) or not _same(target[start:start + len(expected)], expected):
                    raise ValueError("budget rows changed")
                target[start:start + len(expected)] = deepcopy(desired)
            else:
                present = (key in parent if isinstance(parent, dict) else 0 <= key < len(parent)) if path else True
                actual = parent[key] if path and present else result if not path else None
                if present != expected["present"] or present and not _same(actual, expected["value"]):
                    raise ValueError("budget input changed")
                if not path:
                    result = deepcopy(desired["value"])
                elif desired["present"]:
                    parent[key] = deepcopy(desired["value"])
                else:
                    del parent[key]
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise MutationRejected(409, "edit_history_conflict", "budget inputs changed after your edit; nothing was restored") from error
    return result
