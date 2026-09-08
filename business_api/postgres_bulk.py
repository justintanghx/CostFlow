"""Bounded, parameterized multi-row INSERTs on the caller's transaction."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


async def execute_values(cur: Any, statement: str, rows: Sequence[Sequence[Any]], *, template: str) -> None:
    """Expand a trusted VALUES template; every business value stays a parameter.

    Callers supply already normalized rows and own conflict/deletion semantics.
    Unlike executemany, each batch is one SQL statement, not one per row.
    """
    width = template.count("%s")
    if statement.count("{values}") != 1 or not width or any(len(row) != width for row in rows):
        raise ValueError("invalid bulk INSERT shape")
    for offset in range(0, len(rows), 100):
        batch = rows[offset:offset + 100]
        query = statement.replace("{values}", ",".join([template] * len(batch)))
        await cur.execute(query, tuple(value for row in batch for value in row))
