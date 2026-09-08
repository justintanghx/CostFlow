import asyncio
from decimal import Decimal

import pytest

from business_api.postgres_bulk import execute_values


class Cursor:
    def __init__(self):
        self.calls = []

    async def execute(self, query, params):
        self.calls.append((query, params))


def test_multi_row_batches_preserve_bound_values_order_and_nulls():
    cur = Cursor()
    text = "原始\\\n'; select 1; -- %s"
    rows = [(index, text, None, Decimal("1.50")) for index in range(251)]
    asyncio.run(execute_values(cur, "insert into example values {values}", rows,
                               template="(%s,%s,%s,%s,now())"))
    assert [len(params) // 4 for _, params in cur.calls] == [100, 100, 51]
    reconstructed = []
    for query, params in cur.calls:
        assert text not in query and query.count("%s") == len(params)
        reconstructed.extend(params[offset:offset + 4] for offset in range(0, len(params), 4))
    assert reconstructed == rows


@pytest.mark.parametrize("statement,template,rows", [
    ("insert into example values %s", "(%s)", [(1,)]),
    ("insert into example values {values},{values}", "(%s)", [(1,)]),
    ("insert into example values {values}", "(now())", [()]),
    ("insert into example values {values}", "(%s,%s)", [(1,), (2, 3, 4)]),
])
def test_invalid_shape_fails_before_any_statement(statement, template, rows):
    cur = Cursor()
    with pytest.raises(ValueError, match="invalid bulk INSERT shape"):
        asyncio.run(execute_values(cur, statement, rows, template=template))
    assert cur.calls == []


def test_empty_batch_does_not_execute_an_invalid_empty_insert():
    cur = Cursor()
    asyncio.run(execute_values(cur, "insert into example values {values}", [], template="(%s)"))
    assert cur.calls == []
