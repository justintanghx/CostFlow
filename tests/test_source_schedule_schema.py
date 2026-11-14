"""Offline fail-closed checks; real database shape is verified separately."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from business_api import source_schedule_schema as schema


def test_schema_readback_requires_exact_positive_evidence():
    accepted = dict.fromkeys(schema.schema_checks(), True)
    schema.validate_schema_readback(accepted)
    for key in accepted:
        for value in (False, None, 1, "true"):
            with pytest.raises(ValueError, match="source_schedule_schema_not_ready"):
                schema.validate_schema_readback({**accepted, key: value})
        with pytest.raises(ValueError, match="source_schedule_schema_not_ready"):
            schema.validate_schema_readback({name: value for name, value in accepted.items() if name != key})
    with pytest.raises(ValueError, match="source_schedule_schema_not_ready"):
        schema.validate_schema_readback({**accepted, "extra": True})


@pytest.mark.parametrize("ready", [True, False])
def test_async_readiness_executes_only_readback(ready):
    cursor = AsyncMock()
    cursor.fetchone.return_value = dict.fromkeys(schema.schema_checks(), ready)
    if ready:
        asyncio.run(schema.require_schema_ready(cursor))
    else:
        with pytest.raises(ValueError, match="source_schedule_schema_not_ready"):
            asyncio.run(schema.require_schema_ready(cursor))
    cursor.execute.assert_awaited_once_with(schema.schema_readback_sql())
