"""修#14-18 (卡顿·启动/拆分提速·2026-06-24): verified-safe 提速的算法等价裁判测试。

每修一个独立 flag, 本测试守卫 flag ON/OFF(或缓存有/无)产出逐字节相同。真库 oracle 已证 4视角×19
金额键同 sha256(234,867 单元格不变); 这些单测在合成数据上钉死纯函数级等价(不 importlib.reload,
用 monkeypatch.setattr 切模块 flag, 避免污染)。修#17(auto_split amount 读一次)是纯局部重构无 flag,
由真库 oracle 覆盖。
"""

from __future__ import annotations

import os
import tempfile

import pytest

import costflow.db as dbmod
import costflow.loader as loader_mod
import costflow.schema as schema_mod
from costflow.db import Database, FlowTransactionDAO
from costflow.loader import _clean, _parse_payment_date
from costflow.schema import record_id_for_key


# ---------------------------------------------------------------------------
# 修#14: all_rows dict(zip) == 逐键推导
# ---------------------------------------------------------------------------
@pytest.fixture()
def db_with_rows():
    handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    path = handle.name
    handle.close()
    db = Database(path)
    FlowTransactionDAO(db).replace_source(
        "ramp",
        [
            {
                "record_key": f"ramp:{i}",
                "source_key": "ramp",
                "source_row": i,
                "flow_type": "Ramp",
                "request_no": f"2026053{i}",
                "status": "Ramp",
                "amount": str(100 * i),
                "remark": f"r{i}",
                "imported_at": 1,
                "updated_at": 1,
            }
            for i in range(1, 6)
        ],
    )
    yield db
    db.close()
    for s in ("", "-wal", "-shm"):
        try:
            os.remove(path + s)
        except FileNotFoundError:
            pass


def test_all_rows_zip_equals_per_key(db_with_rows, monkeypatch):
    dao = FlowTransactionDAO(db_with_rows)
    monkeypatch.setattr(dbmod, "_FAST_ALL_ROWS_ZIP", False)
    off = dao.all_rows()
    monkeypatch.setattr(dbmod, "_FAST_ALL_ROWS_ZIP", True)
    on = dao.all_rows()
    assert on == off, "dict(zip) 应与逐键推导逐字节相同"
    assert len(on) == 5


# ---------------------------------------------------------------------------
# 修#15: _parse_payment_date 手工切片 == strptime
# ---------------------------------------------------------------------------
_DATE_INPUTS = [
    "20260527",
    "REQ-20260527-001",
    "2026/05/27 paid",
    "20261340",
    "no date",
    "",
    None,
    "20260229",  # 2026 非闰 → 无效
    "20250229",
    "99991231",
    "20260000",
    "20260532",
    "20261231",
    "00000101",  # year 0 → 无效
    "1899/12/31",
    "2400-02-29",  # 2400 闰(div400) → 有效
    "21000229",  # 2100 非闰(div100 not 400) → 无效
]


def test_parse_payment_date_fast_equals_strptime(monkeypatch):
    for v in _DATE_INPUTS:
        monkeypatch.setattr(loader_mod, "_FAST_PARSE_DATE", False)
        slow = _parse_payment_date(v)
        monkeypatch.setattr(loader_mod, "_FAST_PARSE_DATE", True)
        fast = _parse_payment_date(v)
        assert fast == slow, f"date 解析不一致 input={v!r} slow={slow} fast={fast}"


# ---------------------------------------------------------------------------
# 修#16: _clean str 快路 == 慢路; 非 str 不受影响
# ---------------------------------------------------------------------------
_CLEAN_STR_INPUTS = [
    "text",
    "  spaced  ",
    "1234.0",
    "0.0",
    "abc.0",
    "12.50",
    "nan",
    "NaN",
    "None",
    "NaT",
    "NULL",
    "",
    "  ",
    "12",
    "-5",
    "1e20",
    "true",
    ".0",
    "100.00",
]


def test_clean_fastpath_equals_slow_for_str(monkeypatch):
    for v in _CLEAN_STR_INPUTS:
        monkeypatch.setattr(loader_mod, "_CLEAN_FASTPATH", False)
        slow = _clean(v)
        monkeypatch.setattr(loader_mod, "_CLEAN_FASTPATH", True)
        fast = _clean(v)
        assert fast == slow, f"_clean str 不一致 input={v!r} slow={slow!r} fast={fast!r}"


def test_clean_nonstr_unaffected(monkeypatch):
    for v in [None, 12.0, 12.5, 0, -5, float("nan"), 1e20, True, False]:
        monkeypatch.setattr(loader_mod, "_CLEAN_FASTPATH", False)
        slow = _clean(v)
        monkeypatch.setattr(loader_mod, "_CLEAN_FASTPATH", True)
        fast = _clean(v)
        assert fast == slow, f"非 str _clean 不一致 input={v!r} slow={slow!r} fast={fast!r}"


# ---------------------------------------------------------------------------
# 修#18: record_id_for_key 缓存 == 无缓存
# ---------------------------------------------------------------------------
def test_record_id_cache_equals_uncached(monkeypatch):
    keys = ["ramp:1", "speed_lark:request:1001", "  spaced:key  ", "", None, "ramp:1", "x" * 200]
    monkeypatch.setattr(schema_mod, "_RID_CACHE_ENABLED", False)
    uncached = [record_id_for_key(k) for k in keys]
    monkeypatch.setattr(schema_mod, "_RID_CACHE_ENABLED", True)
    cached = [record_id_for_key(k) for k in keys]
    assert cached == uncached, "缓存与无缓存应给出完全相同的 id"
    assert record_id_for_key("ramp:1") == record_id_for_key("ramp:1")
    assert record_id_for_key("") == 0  # 空 key 不进缓存, 仍返 0
