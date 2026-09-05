"""Account for retained Python payloads without making a serialized copy."""

from collections.abc import Mapping
from sys import getsizeof
from typing import Any


def retained_payload_bytes(value: Any, *, ceiling: int) -> int:
    """Count nested payload storage once; stop as soon as it exceeds budget."""
    seen: set[int] = set()
    pending = [value]
    total = 0
    while pending:
        item = pending.pop()
        identity = id(item)
        if identity in seen:
            continue
        seen.add(identity)
        total += getsizeof(item)
        if total > ceiling:
            return total
        if isinstance(item, Mapping):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, (tuple, list, set, frozenset)):
            pending.extend(item)
    return total
