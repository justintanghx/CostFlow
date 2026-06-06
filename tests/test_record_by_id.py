"""_record_by_id must look up by the 63-bit hash record_id (not a list index).

Regression: the old code did `record_id >= len(records) → None`, so with hash ids
(always huge) it always returned None — breaking the parent-row popup (⑥) and the
summary bar's Lark/Ramp/流程金额 (⑦).
"""

import types

from costflow.app.controllers.editing import EditingMixin
from costflow.schema import Record, record_id_for_key


def _rec(key, amount):
    rid = record_id_for_key(key)
    return Record(record_id=rid, excel_row=0, raw={"amount": amount}, effective={"amount": amount})


def test_record_by_id_resolves_hash_ids():
    r1 = _rec("k1", "100")
    r2 = _rec("k2", "200")
    stub = types.SimpleNamespace(_costflow_records=[r1, r2])
    lookup = types.MethodType(EditingMixin._record_by_id, stub)

    assert lookup(r1.record_id) is r1  # huge hash id, not index 0
    assert lookup(r2.record_id) is r2
    assert lookup(999999999999999999) is None  # unknown id → None, no crash
    assert lookup(-1) is None
