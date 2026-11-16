from decimal import Decimal
from types import SimpleNamespace

import pytest

from business_api.postgres_read_models import _flow_footer_totals
from costflow.services.cloud_financial_display import _sum_authoritative_column


def row(identity, value, source="source", record=None, **kw):
    raw = {
        "flow_amount": value,
        "split_amount": value,
        "source_key": source,
        "record_key": record or identity,
    }
    raw.update(kw.pop("raw", {}))
    return SimpleNamespace(
        row_id=identity, raw_cells=raw, is_group=False, level=0, record_id=1, **kw
    )


def total(rows, key="flow_amount", view="flow"):
    return _sum_authoritative_column(rows, key=key, view_key=view)


@pytest.mark.parametrize(
    "values",
    [
        ("1.005", "1.005"),
        ("1.015", "1.015"),
        ("-1.005", "-1.005"),
        ("0.004", "0.004"),
        ("-0.005", "0.005"),
        ("10.001", "2.009"),
    ],
)
def test_exact_server_per_item_contract(values):
    rows = [row(str(i), v) for i, v in enumerate(values)]
    for subset in (rows, rows[:1]):
        server = _flow_footer_totals([x.raw_cells for x in subset])
        for key in ("flow_amount", "split_amount"):
            assert total(subset, key) == Decimal(str(server[key]))


def test_same_flow_dedup_and_distinct_source():
    rows = [
        row("a", "1.005", record="shared"),
        row("b", "1.005", record="shared"),
        row("c", "1.005", source="other", record="shared"),
    ]
    assert total(rows) == Decimal("2.02")
    assert total(rows, "split_amount") == Decimal("3.00")


def test_existing_deleted_totals_and_visual_merge():
    a = row("a", "1.005", shared_columns={"flow_amount"}, merge_group="visual")
    b = row("b", "9.005", shared_columns={"flow_amount"}, merge_group="visual")
    deleted = row("deleted", "90", raw={"is_deleted": True})
    totals = row("__totals__", "100")
    assert total([a, b, deleted, totals]) == Decimal("1.01")


def test_group_and_split_parent_excluded():
    parent = row("1-L1", "9.99")
    parent.is_group = True
    child = row("1-L3-1-1", "1.015")
    child.level = 3
    assert total([parent, child], "split_amount") == Decimal("1.02")


def test_authority_owned_contribution_unchanged():
    rows = [
        row("a", "99", footer_own={"flow_amount": "1.005"}),
        row("b", "99", footer_own={"flow_amount": "1.005"}),
    ]
    assert total(rows) == Decimal("2.01")


@pytest.mark.parametrize("view", ["cost_code", "cost_summary", "project_info"])
def test_other_views_not_changed(view):
    assert total([row("a", "1.005"), row("b", "1.005")], view=view) == Decimal("2.01")
