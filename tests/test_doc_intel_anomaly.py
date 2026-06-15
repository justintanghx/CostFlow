"""大改造III F-M5: 规则异常检测单测(纯代码)。"""

from __future__ import annotations

from costflow.services.doc_intelligence.anomaly import scan_anomalies, sort_findings


def _kinds(findings):
    return {f.kind for f in findings}


def test_duplicate_payment():
    recs = [
        {"record_id": 1, "payee": "Home Depot", "amount": 800},
        {"record_id": 2, "payee": "home depot", "amount": 800.0},
        {"record_id": 3, "payee": "Lowes", "amount": 800},
    ]
    f = [x for x in scan_anomalies(recs) if x.kind == "duplicate_payment"]
    assert len(f) == 1
    assert sorted(f[0].record_ids) == [1, 2] and f[0].severity == "high"


def test_round_amount_and_split_imbalance():
    recs = [
        {"record_id": 5, "payee": "X", "amount": 10000, "split_amounts": [6000, 3000]},
        {"record_id": 6, "payee": "Y", "amount": 1234.56, "split_amounts": [1234.56]},
    ]
    found = scan_anomalies(recs)
    assert "round_amount" in _kinds(found)  # 10000 整千
    imbalance = [x for x in found if x.kind == "split_imbalance"]
    assert len(imbalance) == 1 and imbalance[0].record_ids == [5]  # 9000 ≠ 10000


def test_missing_attachment_only_when_zero():
    recs = [
        {"record_id": 7, "payee": "Z", "amount": 2000, "attachment_count": "0"},
        {"record_id": 8, "payee": "W", "amount": 2000, "attachment_count": "2"},
        {"record_id": 9, "payee": "Q", "amount": 2000},  # 未知附件数 → 不报
    ]
    miss = [x for x in scan_anomalies(recs) if x.kind == "missing_attachment"]
    assert len(miss) == 1 and miss[0].record_ids == [7]


def test_over_budget():
    found = scan_anomalies(
        [],
        budget_by_code={"06-12-0000": 1000.0},
        occurred_by_code={"06-12-0000": 1500.0},
    )
    ob = [x for x in found if x.kind == "over_budget"]
    assert len(ob) == 1 and ob[0].code == "06-12-0000"


def test_sort_by_severity():
    recs = [
        {"record_id": 1, "payee": "A", "amount": 10000},  # round → low
        {"record_id": 2, "payee": "A", "amount": 10000},  # dup → high (A×10000 ×2)
    ]
    ordered = sort_findings(scan_anomalies(recs))
    assert ordered[0].severity == "high"
