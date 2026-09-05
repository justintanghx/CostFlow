"""A cancelled publication must drain its thread before releasing its cursor."""

import asyncio

import pytest

from business_api.project_analysis_outputs import _build_with_transaction_reader


def test_repeated_cancellation_does_not_return_a_still_used_transaction():
    asyncio.run(_cancel())


async def _cancel():
    started, release = asyncio.Event(), asyncio.Event()
    calls = []
    class Cursor:
        async def execute(self, sql, params):
            calls.append(sql)
            started.set()
            await release.wait()
        async def fetchall(self):
            return [{"value": 1}]
    def build(fetchall):
        fetchall("first", ())
        fetchall("must not run after cancellation", ())
    task = asyncio.create_task(_build_with_transaction_reader(Cursor(), build))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert calls == ["first"]
