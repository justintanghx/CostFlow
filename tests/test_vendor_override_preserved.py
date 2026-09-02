"""查证(2026-06-24): 用户手改的识别供应商名称 (vendor) 不会被加载链冲掉。

Q3 对抗验证的一个 REJECT 顺带提出疑点: hydrate_recognition_from_db(loader.py:378) 盲目
``d.update(_recognition_derived(row))`` 可能把用户手改的供应商冲回自动识别值。**查证结论: 不是 bug**。
完整链路保住用户覆盖:
1. 编辑保存(editing.py:2005)把手改供应商写进 flow_transactions.recognized_vendor_*(state="manual")
   + 另写 cell_state(跨机同步)。
2. recognize_vendors_if_missing(master_data_sync.py:270) 是 FROZEN: 只填 state 为空的行
   (`COALESCE(recognized_vendor_state,'')=''`), 不碰 state="manual"/"user" 的行。
3. hydrate 读 flow_transactions(已是用户值)→ 不冲掉。

本测试钉死这个不变量, 防将来回归。
"""

from __future__ import annotations

import os
import tempfile

import pytest

from costflow.db import Database, FlowTransactionDAO
from costflow.loader import hydrate_recognition_from_db, load_flow_transactions


@pytest.fixture()
def db():
    handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    path = handle.name
    handle.close()
    database = Database(path)
    yield database
    database.close()
    for s in ("", "-wal", "-shm"):
        try:
            os.remove(path + s)
        except FileNotFoundError:
            pass


def _seed_manual_vendor(db):
    dao = FlowTransactionDAO(db)
    dao.replace_source(
        "ramp",
        [
            {
                "record_key": "ramp:1",
                "source_key": "ramp",
                "source_row": 1,
                "flow_type": "Ramp",
                "request_no": "20260531",
                "status": "Ramp",
                "amount": "300",
                "payee": "auto-payee-text",
                "imported_at": 1,
                "updated_at": 1,
            }
        ],
    )
    # 模拟 editing._v2_set_recognized_vendor 的写库: 把手改供应商写进 flow_transactions(state=manual)。
    dao.update_vendor_recognition(
        "ramp:1",
        vendor_id="V99",
        vendor_name="用户手选供应商",
        state="manual",
        method="manual",
        score=1.0,
    )


def test_load_keeps_manual_vendor(db):
    """load_flow_transactions 后, 记录 derived 反映用户手改供应商。"""
    _seed_manual_vendor(db)
    res = load_flow_transactions(db)
    assert len(res.records) == 1
    rec = res.records[0]
    assert rec.derived.get("recognized_vendor_name") == "用户手选供应商"
    assert rec.derived.get("recognized_vendor_state") == "manual"


def test_hydrate_does_not_clobber_manual_vendor(db):
    """★查证核心: hydrate_recognition_from_db 不把用户手改供应商冲回自动值。"""
    _seed_manual_vendor(db)
    res = load_flow_transactions(db)
    rec = res.records[0]
    assert rec.derived.get("recognized_vendor_name") == "用户手选供应商"
    # 模拟"自动识别写库后再 hydrate" —— hydrate 读 flow_transactions(已是用户值)不应冲掉
    n = hydrate_recognition_from_db(db, res.records)
    assert n == 1
    assert rec.derived.get("recognized_vendor_name") == "用户手选供应商", (
        "hydrate 不应把用户手改供应商冲回自动识别值"
    )
    assert rec.derived.get("recognized_vendor_state") == "manual"
