"""Resolve selections between pristine grouped FLOW result sets by row identity."""


def ordered_row_ids(rows):
    if hasattr(rows, "ordered_ids"):
        return rows.ordered_ids()
    return (row.row_id for row in rows)


class FlowSelectionIndex:
    def __init__(self, positions, groups, membership):
        self.positions = positions
        self.groups = groups
        self.membership = membership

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

    @staticmethod
    def prepare_membership(count, overlaps):
        if type(overlaps) is not list:
            raise ValueError("invalid FLOW selection overlaps")
        membership = [None] * count
        groups = []
        for indices in overlaps:
            if (not isinstance(indices, list) or len(indices) < 2
                    or any(type(i) is not int or not 0 <= i < count for i in indices)
                    or len(set(indices)) != len(indices)):
                raise ValueError("invalid FLOW selection membership")
            number = len(groups)
            groups.append(tuple(indices))
            for position in indices:
                members = membership[position]
                if members is None:
                    membership[position] = number
                elif type(members) is int:
                    membership[position] = [members, number]
                else:
                    members.append(number)
        return groups, membership

    @classmethod
    def restore(cls, rows, overlaps, *, prepared=None):
        from .flow_ready_grid import FlowGroupedRows

        positions = (rows.identity_positions() if isinstance(rows, FlowGroupedRows)
                     else {row.row_id: i for i, row in enumerate(rows)})
        if len(positions) != len(rows) or not all(positions) or "-1" in positions:
            raise ValueError("ambiguous FLOW selection identities")
        if prepared is None:
            groups, membership = cls.prepare_membership(len(rows), overlaps)
        else:
            groups, membership = prepared
            if len(membership) != len(rows):
                raise ValueError("FLOW selection layout changed")
        return cls(positions, groups, membership)

    def selected_ranges(self, source, ranges, target):
        selected = set()
        memberships = set()
        last = -1
        for first, end in ranges:
            for i in range(max(first, last + 1), min(end + 1, len(source))):
                identity = source[i].row_id
                position = self.positions.get(identity)
                if position is None:
                    return None
                selected.add(position)
                member = self.membership[position]
                if type(member) is int:
                    memberships.add(member)
                elif member is not None:
                    memberships.update(member)
            last = max(last, end)
        # Expand exactly one hop, as in the original intersection of identity
        # tokens. A row matched via one token must not contribute its other tokens.
        for number in memberships:
            selected.update(self.groups[number])
        result = []
        start = None
        for i, identity in enumerate(ordered_row_ids(target)):
            position = self.positions.get(identity)
            if position is None:
                return None
            if position in selected:
                if start is None:
                    start = i
            elif start is not None:
                result.append((start, i - 1))
                start = None
        if start is not None:
            result.append((start, len(target) - 1))
        return tuple(result)
