"""批量「AI 分析流程造价」P4.2 单测 —— 后台 worker(逐条/429停在已完成) + 选流程窗 + 汇总窗。

覆盖 owner 钉死口径:
  * 批量**逐条**分析(不打包): 每条流程一次 analyze_one, 完成发 one_done; 全跑完发 finished_all。
  * **429 停在已完成**: 网关额度用尽(GatewayQuotaError)→ 停在前面已完成的, quota_stopped=True,
    不再继续后续流程(本条不计入已完成)。其它错误(无明细)不停批、继续。
  * 选流程窗: 未下载附件**置灰不可勾**; 全选只选已下载。
  * 汇总窗: 渲染 pending 列表; 「查看并确认」「丢弃」委托控制器回调, 操作后 reload 刷新。
"""

from __future__ import annotations

import pytest

import costflow.cost_code as cc
import costflow.services.ai_cost_analysis as aca
from costflow.services.cloud_ai import GatewayQuotaError
from costflow.workers.ai_cost_worker import AICostBatchWorker


@pytest.fixture(autouse=True)
def _explicit_chinese_dialog_labels():
    from costflow.services.i18n import current_language, set_language

    previous = current_language()
    set_language("zh")
    try:
        yield
    finally:
        set_language(previous)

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
        {
            "record_id": 100 + i,
            "path": f"/fake/inv{i}.txt",
            "flow_amount": 1000.0,
            "label": f"流程{i}",
        }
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
        {
            "id": "x1",
            "record_id": 1,
            "label": "A 项目",
            "total": 100,
            "status": "pending",
            "advice": "合理",
            "warn_text": "",
            "rows": [],
            "warnings": {},
        },
        {
            "id": "x2",
            "record_id": 2,
            "label": "B 项目",
            "total": 200,
            "status": "pending",
            "advice": "",
            "warn_text": "1 行待人工配码",
            "rows": [],
            "warnings": {"out_of_dict": 1},
        },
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
        rows_json=json.dumps(
            [{"project": "P", "code": "03-30-0010", "amount": 1000, "location": "室内"}]
        ),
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


# ---------------------------------------------------------------------------
# 5) owner 报障修复(2026-06-26): 富列选流程窗 + 无流程成本行 + 批量失败诊断
# ---------------------------------------------------------------------------


class _Rec:
    """最小 Record 替身: ``.get`` 读 effective, ``.derived`` 读派生, ``status_text`` 属性。"""

    def __init__(self, rid, effective, derived=None, status_text=""):
        self.record_id = rid
        self._eff = dict(effective)
        self.derived = derived or {}
        self.status_text = status_text

    def get(self, key, default=""):
        return self._eff.get(key, default)


class _Leaf:
    def __init__(self, amt):
        self.split_amount = amt


class _Eng:
    def __init__(self, leaves_by_rid):
        self._l = leaves_by_rid

    def _record_leaf_rows(self, rid):
        return self._l.get(rid, [])


def test_flow_info_collects_rich_fields(qapp):
    """Bug2: _v2_ai_cost_flow_info 汇集编号/详情/收款单位/识别供应商名称/金额/识别拆分/状态。"""
    from costflow.app.controllers.analysis import AnalysisMixin

    rec = _Rec(
        100,
        {
            "request_no": "RN-7",
            "desc_details": "买水泥",
            "desc_project_addr": "560 Madrone Ave",
            "payee": "ABC Supply",
            "amount": "1234.5",
        },
        derived={"recognized_vendor_name": "ABC 供应商"},
        status_text="已通过",
    )
    eng = _Eng({100: [_Leaf(1000.0), _Leaf(234.5)]})
    info = AnalysisMixin._v2_ai_cost_flow_info(object(), rec, engine=eng, downloaded=True)
    assert info["request_no"] == "RN-7"
    assert info["desc"] == "买水泥"
    assert info["project"] == "560 Madrone Ave"
    assert info["payee"] == "ABC Supply"
    assert info["recognized_payee"] == "ABC 供应商"  # 来自 derived(Record.get 读不到)
    assert info["amount"] == 1234.5
    assert info["recognized_split"] == 1234.5  # 取数叶子求和
    assert info["status"] == "已通过"
    assert info["downloaded"] is True


def test_flow_label_distinguishes_same_project(qapp):
    """Bug2: 同项目多条流程标签不再雷同 —— 编号·收款单位·项目 拼接。"""
    from costflow.app.controllers.analysis import AnalysisMixin

    class _S:
        def _v2_ai_cost_flow_info(self, rec):
            return {
                "request_no": "RN-7",
                "payee": "ABC",
                "recognized_payee": "",
                "project": "560 Madrone Ave",
            }

    label = AnalysisMixin._v2_ai_cost_flow_label(_S(), _Rec(100, {}))
    assert label == "RN-7 · ABC · 560 Madrone Ave"


def test_select_dialog_shows_rich_columns(qapp):
    """Bug2: 选流程窗渲染富列(编号/详情/收款单位/识别供应商名称/状态/附件)。"""
    from costflow.views.ai_cost_batch_dialog import AICostBatchSelectDialog

    flows = [
        {
            "record_id": 1,
            "request_no": "RN-1",
            "desc": "买水泥",
            "project": "560 Madrone Ave",
            "payee": "ABC Supply",
            "recognized_payee": "ABC 供应商",
            "amount": 1234.5,
            "recognized_split": 1234.5,
            "status": "已通过",
            "downloaded": True,
        }
    ]
    dlg = AICostBatchSelectDialog(flows)
    assert dlg._table.item(0, dlg._COL_PICK).text() == "RN-1"
    assert dlg._table.item(0, dlg._COL_DESC).text() == "买水泥"
    assert dlg._table.item(0, dlg._COL_PAYEE).text() == "ABC Supply"
    assert dlg._table.item(0, dlg._COL_RECOG).text() == "ABC 供应商"
    assert dlg._table.item(0, dlg._COL_STATUS).text() == "已通过"
    assert dlg._table.item(0, dlg._COL_DL).text() == "已下载"


def test_single_ai_record_not_found_logs_diagnostics(qapp, monkeypatch, tmp_path):
    """Bug1: rec=None 时记诊断日志(rid/记录数/是否在集合内/视角)供真机复现一次即定位。"""
    import costflow.app.controllers.analysis as anmod
    import costflow.services.ai_cost_log as logmod
    from costflow.app.controllers.analysis import AnalysisMixin

    monkeypatch.setattr(anmod.QMessageBox, "information", lambda *a, **k: None)
    logfile = tmp_path / "ai_cost.log"
    monkeypatch.setattr(logmod, "_log_path", lambda: str(logfile))

    class _S:
        _costflow_records = []
        _v2_view_mode = "COST_CODE"

        def _record_by_id(self, rid):
            return None

        def _v2_ai_cost_reload_record_from_db(self, rid):
            return None  # DB 兜底也取不到 → 走「未找到」提示

    AnalysisMixin._v2_ai_cost_analysis_single(_S(), 12345)
    body = logfile.read_text(encoding="utf-8")
    assert "record_not_found" in body and "12345" in body


def test_record_by_id_linear_scan_recovers_cache_miss():
    """Bug1 根因兜底(多代理工作流定位): 记录确在 _costflow_records, 但缓存 dict 偶发 miss
    (后台同步重载重绑 + 事件泵动期的时刻态/键失配)→ 线性扫一遍现网记录回收, 不再死在「未找到」。
    这一处修在 _record_by_id, 让 AI分析/下载此行/打开文件夹/父行弹窗/汇总栏 所有调用方同时受益。"""
    from costflow.app.controllers.editing import EditingMixin

    class _R:
        def __init__(self, rid):
            self.record_id = rid

    rec = _R(270582915925571850)

    class _S:
        pass

    s = _S()
    s._costflow_records = [rec]
    # 毒化缓存: cache[0] IS records(不触发重建) 但映射为空 → dict.get 必 miss, 精确模拟该偶发。
    s._v2_record_by_id_cache = (s._costflow_records, {})

    assert EditingMixin._record_by_id(s, 270582915925571850) is rec  # 线性扫兜底命中
    assert EditingMixin._record_by_id(s, 999) is None  # 真不在 → 仍 None(不引入假阳)


def test_ai_reload_record_from_cloud_snapshot_recovers(qapp, monkeypatch):
    """Bug1 recovery now uses the loaded cloud snapshot, not local flow rows."""
    import costflow.loader as loadermod
    from costflow.app.controllers.analysis import AnalysisMixin

    class _Rec2:
        record_id = 777

    def fail_local_reload(*_args, **_kwargs):
        raise AssertionError("AI record recovery must not read local flow_transactions")

    monkeypatch.setattr(loadermod, "load_flow_transactions", fail_local_reload)
    monkeypatch.setattr(loadermod, "hydrate_recognition_from_db", fail_local_reload)

    class _S:
        _costflow_records = [_Rec2()]

    rec = AnalysisMixin._v2_ai_cost_reload_record_from_db(_S(), 777)
    assert rec is not None and rec.record_id == 777
    assert AnalysisMixin._v2_ai_cost_reload_record_from_db(_S(), 999) is None

    class _S2:
        _costflow_records = []

    assert AnalysisMixin._v2_ai_cost_reload_record_from_db(_S2(), 777) is None


def test_wrap_logged_reraises_and_logs(qapp, monkeypatch, tmp_path):
    """Bug3: wrap_logged 记录原始回复; 异常原样抛(不吞), 先记 ai_call_error。"""
    import pytest

    import costflow.services.ai_cost_log as logmod

    logfile = tmp_path / "ai_cost.log"
    monkeypatch.setattr(logmod, "_log_path", lambda: str(logfile))

    # 正常回复 → 记 ai_call_reply。
    wrapped = logmod.wrap_logged(lambda *_a: '{"items":[]}', "vision")
    assert wrapped(b"x", "p") == '{"items":[]}'

    # 抛错 → 记 ai_call_error 后原样抛。
    def _boom(*_a):
        raise RuntimeError("gw down")

    werr = logmod.wrap_logged(_boom, "chat")
    with pytest.raises(RuntimeError):
        werr([])
    body = logfile.read_text(encoding="utf-8")
    assert "ai_call_reply" in body and "ai_call_error" in body and "gw down" in body


def test_read_digital_text_pdf_via_pymupdf(tmp_path):
    """Bug3 根因守卫: pdfplumber 未装时, 有文字层的 PDF 也要能抽出文字(走 pymupdf), 不被误判扫描件。"""
    import pytest

    fitz = pytest.importorskip("fitz")
    from costflow.services.ai_cost_analysis import read_attachment_payload
    from costflow.services.doc_intelligence.extract import read_digital_text

    pdfp = tmp_path / "receipt.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Home Depot Receipt\nConcrete Mix 60lb 12.98\nTotal 260.66")
    doc.save(str(pdfp))
    doc.close()

    text = read_digital_text(str(pdfp))
    assert "Home Depot" in text and "Concrete" in text  # 文字层抽出(非空)
    # → read_attachment_payload 走文本/chat 路径(3000 token), 不再误转视觉(1024 截断)。
    assert read_attachment_payload(str(pdfp)).get("kind") == "text"


def test_confirm_dialog_shows_flow_context(qapp):
    """Bug3-1: 确认窗顶部显示本流程上下文(编号/详情/收款单位/识别供应商名称/金额)。"""
    from costflow.views.ai_cost_analysis_dialog import AICostAnalysisDialog

    dlg = AICostAnalysisDialog(
        [{"project": "P", "code": "03-30-0010", "amount": 100, "location": "室内"}],
        100.0,
        flow_info={
            "request_no": "RN-9",
            "desc": "买水泥",
            "payee": "Home Depot",
            "recognized_payee": "Home Depot",
            "amount": 100.0,
        },
    )
    ctx = dlg._flow_context_text()
    assert "RN-9" in ctx and "买水泥" in ctx and "Home Depot" in ctx and "流程金额" in ctx


def test_vision_fn_reraises_gateway_quota(qapp):
    """Bug3: vision_fn 不再吞 GatewayQuotaError(让真因冒出 + 批量 429 停生效)。"""
    import pytest

    from costflow.app.controllers.analysis import AnalysisMixin
    from costflow.services.cloud_ai import GatewayQuotaError

    class _Client:
        def vision(self, b, p):
            raise GatewayQuotaError("额度用尽")

    vfn = AnalysisMixin._v2_ai_cost_vision_fn(object(), _Client())
    with pytest.raises(GatewayQuotaError):
        vfn(b"x", "p")


def test_vision_fn_swallows_other_errors(qapp):
    """Bug3: 非网关错(解析/IO)仍降级为空回复, 不连累流程。"""
    from costflow.app.controllers.analysis import AnalysisMixin

    class _Client:
        def vision(self, b, p):
            raise ValueError("boom")

    vfn = AnalysisMixin._v2_ai_cost_vision_fn(object(), _Client())
    assert vfn(b"x", "p") == ""


def test_batch_on_one_records_failure_reason(qapp, monkeypatch):
    """Bug3: 批量逐条空结果收集真因(完成弹窗据此逐条列出可诊断)。"""
    from costflow.app.controllers.analysis import AnalysisMixin

    class _S:
        _v2_ai_cost_batch_stats = {"saved": 0, "empty": 0, "failures": []}
        _v2_ai_cost_batch_recs = {}  # rec=None → 标签回退 f"流程 {rid}"

    monkeypatch.setattr(
        "costflow.app.controllers.analysis.record_error_diagnostic",
        lambda *_args, **_kwargs: "diag-batch-7",
    )
    s = _S()
    AnalysisMixin._v2_ai_cost_batch_on_one(s, 7, {"rows": [], "error": "段一分析失败: 网关不可用"})
    assert s._v2_ai_cost_batch_stats["empty"] == 1
    fails = s._v2_ai_cost_batch_stats["failures"]
    assert fails == [
        {
            "label": "流程 7",
            "reason_code": "analysis_failed",
            "diagnostics_id": "diag-batch-7",
        }
    ]
    assert "网关不可用" not in repr(fails)
