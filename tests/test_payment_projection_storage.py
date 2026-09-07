"""Stored payment rows scale with sourced periods; the visible matrix stays complete."""

import asyncio
import json
import time
import uuid
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QStackedWidget

from business_api.analysis_projections import (
    _build_payment_rows,
    _load_payment_rows,
    _load_payment_source_rows,
)
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import PAYMENT_VARIANTS, rebuild_project_analysis
from business_api.runtime_snapshots import normalize_runtime_snapshot
from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.views.payment_widget import PaymentViewWidget
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _read, _seed

postgres_dsn = _postgres_dsn


def test_sparse_payment_scale_follows_events_instead_of_code_period_product():
    events = [dict(project_id="p1", cost_code=f"01-01-{code:04}", split_amount=1,
                   request_no=paid, project_name="Project")
              for code in range(84) for paid in ("20230102", "20261231")]
    events[0]["split_amount"] = 0
    events.append({**events[-1], "split_amount": -1})
    query_count = 0

    def fetchall(query, params):
        nonlocal query_count
        query_count += 1
        return events if "from canonical_flow_cost_facts fact" in query else []

    before = json.dumps(events, sort_keys=True)
    started = time.perf_counter()
    dense = {variant: _load_payment_rows(fetchall, org_id="local", project_ids=("p1",),
                                        record_keys=(), granularity=variant) for variant in PAYMENT_VARIANTS}
    dense_seconds = time.perf_counter() - started
    assert query_count == 8
    query_count = 0
    started = time.perf_counter()
    sources = _load_payment_source_rows(fetchall, org_id="local", project_ids=("p1",), record_keys=())
    sparse = {variant: _build_payment_rows(*sources, granularity=variant, sourced_periods_only=True)
              for variant in PAYMENT_VARIANTS}
    sparse_seconds = time.perf_counter() - started
    assert query_count == 2
    assert {variant: len(rows) for variant, rows in dense.items()} == {
        "month": 4032, "week": 17556, "half_month": 8064, "quarter": 1344,
    }
    assert all(len(rows) == 168 for rows in sparse.values())
    for variant, rows in sparse.items():
        assert sum(row["values"]["payment_amount"] for row in rows) == 166
        assert sum(row["values"]["payment_amount"] == 0 for row in rows) == 2
        assert all(row in dense[variant] for row in rows)
    assert json.dumps(events, sort_keys=True) == before
    dense_bytes, sparse_bytes = (len(json.dumps(value).encode()) for value in (dense, sparse))
    assert sparse_bytes < dense_bytes * .03
    print(f"payment 84-code scale dense_rows=30996 sparse_rows=672 bytes={dense_bytes}/{sparse_bytes} "
          f"local_elapsed={dense_seconds:.3f}s/{sparse_seconds:.3f}s")


def _render_exports(native, qapp):
    payload = normalize_runtime_snapshot("payment", native)
    stack = QStackedWidget()
    widget = PaymentViewWidget()
    stack.addWidget(widget)
    failures = []
    window = SimpleNamespace(_v2_payment_widget=widget, _v2_center_stack=stack,
                             _v2_publish_cloud_candidate_error=lambda *args, **kwargs: failures.append(args))
    snapshot = SimpleNamespace(presentation=payload["presentation"])
    rendered = {}
    try:
        for variant in PAYMENT_VARIANTS:
            widget._granularity_combo.setCurrentIndex(widget._granularity_combo.findData(variant))
            assert CloudAuthorityMixin._v2_publish_cloud_payment(window, snapshot)
            qapp.processEvents()
            assert stack.currentWidget() is widget
            sheets = widget.export_sheets(language="en")
            assert sheets
            rendered[variant] = [
                ([column.key for column in sheet.columns],
                 [[cell.value for cell in row] for row in sheet.rows]) for sheet in sheets
            ]
        assert failures == []
        return rendered
    finally:
        stack.close()
        stack.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
def test_publication_stores_only_sourced_periods_and_keeps_zero_matrix_exports(postgres_dsn, qapp, monkeypatch):
    import business_api.project_analysis_outputs as publication

    queries = []
    original_reader = publication._build_with_transaction_reader

    async def measured_reader(cursor, build):
        def measured_build(fetchall):
            def counted(query, params):
                if "from canonical_flow_cost_facts fact" in query and "as budget_amount" in query:
                    queries.append(query)
                return fetchall(query, params)
            return build(counted)
        return await original_reader(cursor, measured_build)

    monkeypatch.setattr(publication, "_build_with_transaction_reader", measured_reader)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("update source_transactions set request_no=case when record_key='published-1' "
                                   "then '2023010201' else '2026123101' end")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values"
                                   "('local','01-01-0020','Zero payment',3),('local','01-01-0030','Refunded payment',3)")
                for index, (code, amount, paid) in enumerate([
                    ("01-01-0020", 0, "2024040101"),
                    ("01-01-0030", 5, "2024070101"),
                    ("01-01-0030", -5, "2024070102"),
                ]):
                    key = f"payment-zero-{index}"
                    await conn.execute("insert into source_transactions(source_key,record_key,request_no,amount,flow_type,status) "
                                       "values('ramp',%s,%s,%s,'Ramp','Approved')", (key, paid, amount))
                    await conn.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,row_id,"
                                       "level,sort_order,is_leaf,recognized_project_id,recognized_project_state,recognized_cost_code,"
                                       "recognized_cost_code_state,cost_code,split_amount,output_revision) values"
                                       "('local','ramp',%s,%s,%s,0,0,true,'project-1','confirmed',%s,'confirmed',%s,%s,1)",
                                       (key, 980 + index, key, code, code, amount))
                await conn.execute("update business_flow_projection_outputs set detail_rows=5,leaf_rows=6")
            started = time.perf_counter()
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
                    await cur.execute("select variant,count(*) as count from business_project_analysis_rows "
                                      "where view_key='payment' group by variant")
                    counts = {row["variant"]: row["count"] for row in await cur.fetchall()}
            print(f"payment publication local elapsed={time.perf_counter() - started:.3f}s rows={counts}")
            # Each variant has 3 sourced periods for code0010, an actual zero,
            # and a payment/refund pair whose same-period sum is zero.
            assert counts == dict.fromkeys(PAYMENT_VARIANTS, 5)
            assert len(queries) == 1, "four period variants must reuse one transaction source read"
            result = await asyncio.to_thread(_read, postgres_dsn, view_key="payment", limit=1000)
            zero_rows = {row["values"]["cost_code_key"]: row["values"]["payment_amount"]
                         for row in result["rows"] if row["values"]["cost_code_key"] != "01-01-0010"}
            assert zero_rows == {"01-01-0020": 0, "01-01-0030": 0}
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    dense = await original_reader(cur, lambda fetchall: _load_payment_rows(
                        fetchall, org_id="local", project_ids=("project-1",), record_keys=(), granularity="month"))
            assert len(dense) == 144, "legacy flat read compatibility keeps the full 3-code/48-month matrix"
            legacy = {**result, "rows": dense, "total_count": len(dense)}
            return result, legacy
        finally:
            await repository._pool.close()

    stored, legacy = _run_async(scenario())
    current_exports = _render_exports(stored, qapp)
    assert current_exports == _render_exports(legacy, qapp)
    month_columns, month_rows = current_exports["month"][0]
    assert len([key for key in month_columns if key.startswith("pay_m_")]) == 48
    code_column = month_columns.index("pay_code")
    assert any("01-01-0020" in str(row[code_column]) for row in month_rows)
