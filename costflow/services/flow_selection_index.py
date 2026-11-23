"""Resolve selections between pristine grouped FLOW result sets by row identity."""


class FlowSelectionIndex:
    def __init__(self, known, groups, by_id):
        self.known = known
        self.groups = groups
        self.by_id = by_id

    @staticmethod
    def overlaps(rows, identities):
        """Persist only cross-row matches. A unique token can only select its owner."""
        first = {}
        shared = {}
        for index, row in enumerate(rows):
            for token in identities(row):
                if token in first:
                    shared.setdefault(token, [first[token]]).append(index)
                else:
                    first[token] = index
        return list(shared.values())

    @classmethod
    def restore(cls, rows, overlaps):
        known = {row.row_id for row in rows}
        if len(known) != len(rows) or not all(known) or "-1" in known or type(overlaps) is not list:
            raise ValueError("ambiguous FLOW selection identities")
        groups, by_id = [], {}
        for indices in overlaps:
            if (not isinstance(indices, list) or len(indices) < 2
                    or any(type(i) is not int or not 0 <= i < len(rows) for i in indices)
                    or len(set(indices)) != len(indices)):
                raise ValueError("invalid FLOW selection membership")
            members = frozenset(rows[i].row_id for i in indices)
            number = len(groups)
            groups.append(members)
            for identity in members:
                by_id.setdefault(identity, []).append(number)
        return cls(known, groups, by_id)

    def selected_ranges(self, source, ranges, target):
        selected = set()
        memberships = set()
        last = -1
        for first, end in ranges:
            for i in range(max(first, last + 1), min(end + 1, len(source))):
                identity = source[i].row_id
                if identity not in self.known:
                    return None
                selected.add(identity)
                memberships.update(self.by_id.get(identity, ()))
            last = max(last, end)
        # Expand exactly one hop, as in the original intersection of identity
        # tokens. A row matched via one token must not contribute its other tokens.
        for number in memberships:
            selected.update(self.groups[number])
        result = []
        start = None
        for i, row in enumerate(target):
            if row.row_id not in self.known:
                return None
            if row.row_id in selected:
                if start is None:
                    start = i
            elif start is not None:
                result.append((start, i - 1))
                start = None
        if start is not None:
            result.append((start, len(target) - 1))
        return tuple(result)
