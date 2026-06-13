"""大改造III F-M2: 代码对账引擎单测(纯代码, 零模型)。

验证: 拆分额合计数学校验、文件总额 vs 录入金额、收款单位 fuzzy、项目佐证、造价指标、
无附件只做数学体检、整体状态汇总。
"""

from __future__ import annotations

from costflow.services.doc_intelligence.reconcile import reconcile, reconcile_status
from costflow.services.doc_intelligence.schema import (
    VERDICT_MISMATCH,
    VERDICT_OK,
    VERDICT_WARN,
    ExtractedDocument,
)


def _item(items, field):
    for it in items:
        if it.field == field:
            return it
    return None


def test_split_sum_match_and_mismatch():
    ok = reconcile({"amount": 1000, "split_amounts": [600, 400]})
    assert _item(ok, "split_sum").verdict == VERDICT_OK
    bad = reconcile({"amount": 1000, "split_amounts": [600, 300]})
    it = _item(bad, "split_sum")
    assert it.verdict == VERDICT_MISMATCH and not it.writable


def test_no_document_does_only_math():
    items = reconcile({"amount": 500, "split_amounts": [500]})
    assert {it.field for it in items} == {"split_sum"}


def test_total_vs_amount():
    doc = ExtractedDocument(total=1000.0)
    ok = reconcile({"amount": 1000.0}, doc)
    assert _item(ok, "amount").verdict == VERDICT_OK
    warn = reconcile({"amount": 900.0}, doc)
    assert _item(warn, "amount").verdict == VERDICT_WARN  # OCR 不准只 warn


def test_payee_fuzzy():
    doc = ExtractedDocument(vendor="Home Depot USA Inc")
    ok = reconcile({"amount": 1, "payee": "Home Depot"}, doc)
    pit = _item(ok, "payee")
    assert pit.verdict == VERDICT_OK and pit.writable
    warn = reconcile({"amount": 1, "payee": "Pacific Gas Electric"}, doc)
    assert _item(warn, "payee").verdict == VERDICT_WARN


def test_payee_missing_is_writable_suggestion():
    doc = ExtractedDocument(vendor="ACME Lumber")
    items = reconcile({"amount": 1, "payee": ""}, doc)
    pit = _item(items, "payee")
    assert pit.verdict == "missing" and pit.writable and pit.ai_value == "ACME Lumber"


def test_project_evidence():
    doc = ExtractedDocument(raw_text="Invoice for 560 Madrone Ave job site lumber")
    ok = reconcile(
        {"amount": 1, "project_name": "560 Madrone", "project_addr": "560 Madrone Ave"}, doc
    )
    assert _item(ok, "project").verdict == VERDICT_OK
    miss = reconcile({"amount": 1, "project_name": "999 Nowhere Street"}, doc)
    assert _item(miss, "project").verdict == VERDICT_WARN


def test_area_metric():
    items = reconcile({"amount": 200000, "area": 2000, "area_type": "建筑面积"})
    mit = _item(items, "area_metric")
    assert mit is not None and "100.00" in mit.system_value and mit.verdict == VERDICT_OK


def test_reconcile_status_rollup():
    doc = ExtractedDocument(total=900.0, vendor="X")
    items = reconcile({"amount": 1000, "split_amounts": [600, 300], "payee": "X"}, doc)
    # split mismatch → 整体 mismatch
    assert reconcile_status(items) == VERDICT_MISMATCH
