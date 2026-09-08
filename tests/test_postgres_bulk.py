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


def test_source_copy_streams_bound_rows_and_yields_without_collecting_the_input():
    from business_api.postgres_bulk import _SOURCE_IMPORT_COPY_COLUMNS, _copy_source_import_rows

    columns = ",".join(_SOURCE_IMPORT_COPY_COLUMNS)
    statement = (f"insert into source_transactions({columns},is_deleted,deleted_at) values {{values}} "
                 "on conflict(source_key,record_key) do update set remark=excluded.remark,is_deleted=0,deleted_at=null")
    text = "原始\t\\\n'; select 1; -- %s"
    written, queries, peer_progress = [], [], []

    class Stream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def write_row(self, row):
            written.append(row)

    class SourceCursor:
        async def execute(self, query):
            queries.append(query)

        def copy(self, query):
            queries.append(query)
            return Stream()

    def rows():
        for index in range(251):
            assert len(written) == index, "COPY must consume each tuple before requesting the next"
            yield (index, text, None, *([""] * 31))

    async def scenario():
        done = False

        async def peer():
            while not done:
                peer_progress.append(len(written))
                await asyncio.sleep(0)

        task = asyncio.create_task(peer())
        try:
            await _copy_source_import_rows(SourceCursor(), statement, rows())
        finally:
            done = True
            await task

    asyncio.run(scenario())
    assert peer_progress == [100, 200]
    assert all(row == (index, text, None, *([""] * 31), index) for index, row in enumerate(written))
    assert len(queries) == 3 and all(text not in query for query in queries)
    assert "on commit drop" in queries[0] and "with no data" in queries[0]
    assert queries[1].startswith("copy pg_temp.costflow_source_import_stage (")
    assert queries[2] == statement.replace("values {values}",
        f"select {columns},0,null from pg_temp.costflow_source_import_stage order by _input_ordinal")


@pytest.mark.parametrize("statement", [
    "insert into other values {values}",
    "insert into source_transactions(source_key,record_key) values {values}",
])
def test_source_copy_rejects_another_destination_or_column_order_before_sql(statement):
    from business_api.postgres_bulk import _copy_source_import_rows

    cur = Cursor()
    with pytest.raises(ValueError, match="invalid source COPY INSERT shape"):
        asyncio.run(_copy_source_import_rows(cur, statement, iter(())))
    assert cur.calls == []
