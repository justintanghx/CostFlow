"""Bounded, parameterized multi-row INSERTs on the caller's transaction."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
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


_SOURCE_IMPORT_COPY_COLUMNS = (
    "source_key", "record_key", "flow_type", "request_no", "status", "desc_project",
    "has_attachment", "url", "attachment_count", "desc_reason", "desc_details", "desc_cost_code",
    "sw_cost_code", "payer", "payee", "amount", "flow_split_amount", "sw_split_amount",
    "d_door_numbers", "fg_door_numbers", "desc_project_addr", "sw_project_addr",
    "split_row_type", "split_basis", "remark", "source_artifact_path", "source_sheet",
    "source_row", "source_record_id", "imported_at", "updated_at", "raw_json",
    "source_batch_id", "revision",
)


async def _copy_source_import_rows(cur: Any, statement: str, rows: Iterable[Sequence[Any]]) -> None:
    """Stream normalized source tuples on the caller's existing transaction.

    COPY only fills a connection-private temporary table. The original final
    INSERT still enforces source RLS, constraints, defaults and conflict rules.
    The caller keeps audit, revisions, receipts and jobs in that transaction.
    """
    columns = ",".join(_SOURCE_IMPORT_COPY_COLUMNS)
    head, separator, _ = statement.partition("values {values}")
    if (not separator or statement.count("{values}") != 1
            or "".join(head.split()) != f"insertintosource_transactions({columns},is_deleted,deleted_at)"):
        raise ValueError("invalid source COPY INSERT shape")
    stage = "pg_temp.costflow_source_import_stage"
    # WITH NO DATA copies column types, not source policies/defaults/constraints.
    # They apply once, on the real destination INSERT below.
    await cur.execute(
        f"create temporary table costflow_source_import_stage on commit drop as "
        f"select {columns},0::bigint as _input_ordinal from source_transactions with no data"
    )
    async with cur.copy(f"copy {stage} ({columns},_input_ordinal) from stdin") as stream:
        for ordinal, row in enumerate(rows):
            if len(row) != 34:
                raise ValueError("invalid source COPY row width")
            await stream.write_row((*row, ordinal))
            if (ordinal + 1) % 100 == 0:
                # write_row can buffer locally. Keep the original 100-row
                # scheduling boundary for request cancellation and other work.
                await asyncio.sleep(0)
    selection = f"select {columns},0,null from {stage} order by _input_ordinal"
    await cur.execute(statement.replace("values {values}", selection))
    # One outer API transaction can apply Speed and Payment. Release this
    # private scratch table after successful use, rather than retaining it until
    # COMMIT and colliding with the next source. Errors still roll it back.
    await cur.execute(f"drop table {stage}")
