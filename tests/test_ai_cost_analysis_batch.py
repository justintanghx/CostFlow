"""批量「AI 分析流程造价」P4.2 单测 —— 后台 worker(逐条/429停在已完成) + 选流程窗 + 汇总窗。

覆盖 owner 钉死口径:
  * 批量**逐条**分析(不打包): 每条流程一次 analyze_one, 完成发 one_done; 全跑完发 finished_all。
  * **429 停在已完成**: 网关额度用尽(GatewayQuotaError)→ 停在前面已完成的, quota_stopped=True,
    不再继续后续流程(本条不计入已完成)。其它错误(无明细)不停批、继续。
  * 选流程窗: 未下载附件**置灰不可勾**; 全选只选已下载。
  * 汇总窗: 渲染 pending 列表; 「查看并确认」「丢弃」委托控制器回调, 操作后 reload 刷新。
"""

from __future__ import annotations

import costflow.cost_code as cc
import costflow.services.ai_cost_analysis as aca
from costflow.services.cloud_ai import GatewayQuotaError
from costflow.workers.ai_cost_worker import AICostBatchWorker

# ---------------------------------------------------------------------------
# 公共夹具: 最小字典 index + 假 chat_fn(按段一/段二内容分流)
# ---------------------------------------------------------------------------

_STAGE1_REPLY = (
    '{"total":1000,"items":[{"desc":"concrete","project":"Foo","division":"03",'
    '"category":"x","location":"室内","amount":1000}]}'
)
_STAGE2_REPLY = (
    '{"rows":[{"project":"Foo","code":"03-30-0010","amount":1000,"location":"室内"}],'
    '"total":1000,"advice":"价格合理，工程量正常"}'
)


def _index():
    return cc.CostCodeIndex(
        [cc.CostCodeEntry(code="03-30-0010", description="Concrete Slab", scope_en="cast in place")]
    )


def _make_chat_fn(*, quota_at=None, stage1_reply=_STAGE1_REPLY):
    """假 chat_fn: 计第几次调用; ``quota_at`` 那次起抛 GatewayQuotaError。按 messages 内容分段一/段二。"""
    calls = {"n": 0}

    def _chat(messages):
        calls["n"] += 1
        if quota_at is not None and calls["n"] >= quota_at:
            raise GatewayQuotaError("今日额度已用完")
        joined = " ".join(m.get("content", "") for m in (messages or []))
        return _STAGE2_REPLY if "候选成本科目" in joined else stage1_reply

    return _chat, calls


def _jobs(n):
    return [
        {"record_id": 100 + i, "path": f"/fake/inv{i}.txt", "flow_amount": 1000.0, "label": f"流程{i}"}
        for i in range(n)
    ]


def _patch_text_payload(monkeypatch):
    """worker.run() 里 read_attachment_payload 走真实文件; 这里替成固定 text payload(免造文件)。"""
    monkeypatch.setattr(
        aca, "read_attachment_payload", lambda path: {"kind": "text", "text": "invoice body"}
    )


def _run_worker(worker):
    """直接调 run()(同线程, 直连信号同步触发); 收集 one_done / finished_all / progress。"""
    one, finals, progs = [], [], []
    worker.one_done.connect(lambda rid, res: one.append((rid, res)))
    worker.finished_all.connect(lambda c, n, q: finals.append((c, n, q)))
    worker.progress.connect(lambda i, n, label: progs.append((i, n, label)))
    worker.run()
    return one, finals, progs


# ---------------------------------------------------------------------------
# 1) worker: 逐条处理
# ---------------------------------------------------------------------------


def test_batch_worker_processes_each_flow(qapp, monkeypatch):
    _patch_text_payload(monkeypatch)
    chat_fn, _calls = _make_chat_fn()
    worker = AICostBatchWorker(_jobs(2), _index(), chat_fn=chat_fn)
    one, finals, progs = _run_worker(worker)

    assert [rid for rid, _ in one] == [100, 101]  # 两条都发 one_done
    for _rid, res in one:
        assert res.get("rows"), "每条都应有配码行"
        assert res["rows"][0]["code"] == "03-30-0010"  # 命中字典保留
    assert finals == [(2, 2, False)]  # completed=2, total=2, 未因额度停
    assert [p[0] for p in progs] == [1, 2]  # 进度逐条 1,2


def test_batch_worker_quota_stops_at_completed(qapp, monkeypatch):
    """flow0 跑完(2 次 chat), flow1 段一(第 3 次)撞额度 → 停在已完成 1 条, quota_stopped=True。"""
    _patch_text_payload(monkeypatch)
    chat_fn, _calls = _make_chat_fn(quota_at=3)
    worker = AICostBatchWorker(_jobs(3), _index(), chat_fn=chat_fn)
    one, finals, _progs = _run_worker(worker)

    assert [rid for rid, _ in one] == [100]  # 只有 flow0 发了 one_done
    assert finals == [(1, 3, True)]  # 停在已完成 1 条, 总 3, quota_stopped


def test_batch_worker_empty_flow_does_not_stop(qapp, monkeypatch):
    """无明细(段一空回复)只是单条失败, 不停批: 两条都 one_done(rows 空), 不报 quota。"""
    _patch_text_payload(monkeypatch)
    chat_fn, _calls = _make_chat_fn(stage1_reply="")  # 段一空 → analyze_one 返回 rows=[]
    worker = AICostBatchWorker(_jobs(2), _index(), chat_fn=chat_fn)
    one, finals, _progs = _run_worker(worker)

    assert [rid for rid, _ in one] == [100, 101]
    for _rid, res in one:
        assert res.get("rows") == []  # 没读出明细
    assert finals == [(2, 2, False)]  # 不因额度停, 两条都"处理过"


# ---------------------------------------------------------------------------
# 2) 选流程窗: 未下载置灰不可勾
# ---------------------------------------------------------------------------


def test_select_dialog_greys_undownloaded(qapp):
    from PyQt6.QtCore import Qt

    from costflow.views.ai_cost_batch_dialog import AICostBatchSelectDialog

    flows = [
        {"record_id": 1, "label": "A", "amount": 100, "downloaded": True},
        {"record_id": 2, "label": "B", "amount": 200, "downloaded": False},
        {"record_id": 3, "label": "C", "amount": 300, "downloaded": True},
    ]
    dlg = AICostBatchSelectDialog(flows)
    assert dlg.selected_record_ids() == []  # 初始全不勾

    # 未下载行(row 1)不可勾。
    it2 = dlg._table.item(1, dlg._COL_PICK)
    assert not (it2.flags() & Qt.ItemFlag.ItemIsUserCheckable)

    # 全选(已下载)→ 只勾 1、3, 跳过未下载的 2。
    dlg._set_all(True)
    assert sorted(dlg.selected_record_ids()) == [1, 3]

    dlg._set_all(False)
    assert dlg.selected_record_ids() == []


# ---------------------------------------------------------------------------
# 3) 汇总窗: 渲染 + 查看/丢弃回调 + reload 刷新
# ---------------------------------------------------------------------------


def _entries():
    return [
        {"id": "x1", "record_id": 1, "label": "A 项目", "total": 100, "status": "pending",
         "advice": "合理", "warn_text": "", "rows": [], "warnings": {}},
        {"id": "x2", "record_id": 2, "label": "B 项目", "total": 200, "status": "pending",
         "advice": "", "warn_text": "1 行待人工配码", "rows": [], "warnings": {"out_of_dict": 1}},
    ]


def test_summary_dialog_renders_rows(qapp):
    from costflow.views.ai_cost_batch_dialog import AICostSummaryDialog

    dlg = AICostSummaryDialog(_entries(), reload_cb=_entries)
    assert dlg._table.rowCount() == 2
    # 警告列显摘要。
    assert "待人工配码" in dlg._table.item(1, dlg._COL_WARN).text()


def test_summary_dialog_open_invokes_callback_then_reloads(qapp):
    from costflow.views.ai_cost_batch_dialog import AICostSummaryDialog

    opened = []
    # reload 返回空 → 模拟该条应用后离开 pending 列表。
    dlg = AICostSummaryDialog(
        _entries(), open_cb=lambda e: opened.append(e["id"]), reload_cb=lambda: []
    )
    dlg._on_open(dlg._entries[0])
    assert opened == ["x1"]
    assert dlg._table.rowCount() == 0  # reload 清空后刷新


def test_summary_dialog_discard_confirms_and_reloads(qapp, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.views.ai_cost_batch_dialog import AICostSummaryDialog

    monkeypatch.setattr(
        "costflow.views.ai_cost_batch_dialog.QMessageBox.question",
        lambda *a, **k: QMessageBox.StandardButton.Yes,
    )
    discarded = []
    remaining = _entries()

    def reload_cb():
        return [e for e in remaining if e["id"] not in discarded]

    dlg = AICostSummaryDialog(
        _entries(), discard_cb=lambda e: discarded.append(e["id"]), reload_cb=reload_cb
    )
    dlg._on_discard(dlg._entries[0])
    assert discarded == ["x1"]
    assert dlg._table.rowCount() == 1  # 丢弃后只剩 1 条


def test_summary_dialog_discard_cancel_keeps_row(qapp, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.views.ai_cost_batch_dialog import AICostSummaryDialog

    monkeypatch.setattr(
        "costflow.views.ai_cost_batch_dialog.QMessageBox.question",
        lambda *a, **k: QMessageBox.StandardButton.No,  # 用户取消丢弃
    )
    discarded = []
    dlg = AICostSummaryDialog(
        _entries(), discard_cb=lambda e: discarded.append(e["id"]), reload_cb=_entries
    )
    dlg._on_discard(dlg._entries[0])
    assert discarded == []  # 取消 → 不调 discard_cb
    assert dlg._table.rowCount() == 2  # 两条都在


# ---------------------------------------------------------------------------
# 4) 控制器接缝: 菜单接线 + 汇总 entries 解析(DAO → 汇总窗的唯一未测胶水)
# ---------------------------------------------------------------------------


def test_menu_has_batch_and_summary_entries(qapp):
    """菜单「AI」含「批量分析」「汇总」两入口(守卫接线不被误删)。"""
    from PyQt6.QtWidgets import QWidget

    from costflow.views.shell.top_menu_bar import build_menus

    parent = QWidget()
    menus = build_menus(object(), parent)  # window 仅触发时才用, 构建不需真窗口
    ai_menu = next(m for (_label, key, m) in menus if key == "ai")
    texts = [a.text() for a in ai_menu.actions()]
    assert any("批量" in t for t in texts), texts
    assert any("汇总" in t for t in texts), texts


def test_summary_entries_parse_from_dao(tmp_path):
    """控制器 _v2_ai_cost_summary_entries: 读 pending 表 → 反序列化 rows + 拼警告摘要。"""
    import json

    from costflow.app.controllers.analysis import AnalysisMixin
    from costflow.db import AICostAnalysisDAO, Database

    db = Database(str(tmp_path / "sum.db"))
    dao = AICostAnalysisDAO(db)
    dao.upsert(
        org_id="local",
        record_id=42,
        status="pending",
        reported_total=1000.0,
        rows_json=json.dumps([{"project": "P", "code": "03-30-0010", "amount": 1000, "location": "室内"}]),
        advice="价格合理",
        warnings_json=json.dumps({"bad_json": False, "out_of_dict": 2}),
        created_by="justin",
    )

    class _Stub:
        _costflow_db = db

        def _record_by_id(self, rid):  # 解析不出 Record → 标签回退「流程 N」
            return None

    entries = AnalysisMixin._v2_ai_cost_summary_entries(_Stub())
    assert len(entries) == 1
    e = entries[0]
    assert e["record_id"] == 42
    assert e["label"] == "流程 42"  # rec=None 回退
    assert e["rows"] == [{"project": "P", "code": "03-30-0010", "amount": 1000, "location": "室内"}]
    assert e["status"] == "pending"
    assert e["advice"] == "价格合理"
    assert "2 行待人工配码" in e["warn_text"]  # out_of_dict=2 → 摘要

    # 应用后(标 applied)不再出现在 pending 列表。
    dao.mark_applied(e["id"])
    assert AnalysisMixin._v2_ai_cost_summary_entries(_Stub()) == []
