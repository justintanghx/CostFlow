"""「AI 分析此流程造价」单条端到端控制器(P4) —— 假 worker/对话框, 真 SplitEngine + 真 db。

覆盖(对齐计划 §3.4/§3.5 + 验证段):
  * vision_fn 适配器: GatewayClient.vision 的 dict 返回 → JSON 文本(给 parse_stage1);
  * 已下载路径: read_attachment_payload + analyze_one 经正确参数被调用(假 worker 捕获);
  * 应用: apply_ai_cost_split 落地 → Σ叶子 == flow_amount + AICostAnalysisDAO 落 applied 记录;
  * 保存待确认: 只落 pending 记录, 不动流程拆分行;
  * 未下载: 弹窗点否 → 不分析、不下载。

后台 QThread 用同步假 worker(立刻 emit done)替代, 避免事件循环依赖; 对话框 exec 被 monkeypatch
成直接返回 Accepted + 预设 outcome。
"""

from __future__ import annotations

import json

from costflow.views.grid_columns import ViewMode


def _first_record(window):
    """取 fixture 里第一条带链接 + 金额的记录(REQ-001: amount=1000, 100 Main St)。"""
    for rec in getattr(window, "_costflow_records", []) or []:
        if str(rec.get("amount") or "").strip() and rec.get("request_no") == "REQ-001":
            return rec
    return next(iter(getattr(window, "_costflow_records", []) or []), None)


# ---------------------------------------------------------------------------
# vision_fn 适配器
# ---------------------------------------------------------------------------


class _VisionClient:
    def __init__(self, resp):
        self._resp = resp
        self.calls = []

    def vision(self, image_bytes, prompt=""):
        self.calls.append((image_bytes, prompt))
        return self._resp


def test_vision_fn_adapter_wraps_result_dict(loaded_window):
    window = loaded_window
    client = _VisionClient({"result": {"total": 500, "items": []}})
    fn = window._v2_ai_cost_vision_fn(client)
    out = fn(b"img", "PROMPT")
    # dict result → JSON 文本(parse_stage1 可解析); 调用透传 prompt。
    assert json.loads(out) == {"total": 500, "items": []}
    assert client.calls == [(b"img", "PROMPT")]


def test_vision_fn_adapter_none_client():
    from costflow.app.controllers.analysis import AnalysisMixin

    # client None → None(analyze_one 段一无 vision_fn → error 分支)。
    assert AnalysisMixin._v2_ai_cost_vision_fn(object(), None) is None


def test_vision_fn_adapter_swallows_errors(loaded_window):
    class _Boom:
        def vision(self, *a, **k):
            raise RuntimeError("network down")

    fn = loaded_window._v2_ai_cost_vision_fn(_Boom())
    assert fn(b"x", "p") == ""  # 异常 → 空回复, 不抛


# ---------------------------------------------------------------------------
# 已下载 → 后台 worker 用正确参数被调
# ---------------------------------------------------------------------------


def test_run_analysis_invokes_worker_with_payload_and_flow_amount(
    loaded_window, tmp_path, monkeypatch
):
    window = loaded_window
    rec = _first_record(window)
    assert rec is not None

    # 造一个真附件文件(txt → text payload)。
    p = tmp_path / "invoice.txt"
    p.write_text("Invoice REQ-001 concrete $1000", encoding="utf-8")

    captured = {}

    class _FakeWorker:
        def __init__(
            self, payload, index, flow_amount, *, vision_fn=None, chat_fn=None, parent=None
        ):
            captured["payload"] = payload
            captured["flow_amount"] = flow_amount
            captured["index"] = index

            class _Sig:
                def connect(self, *a, **k):
                    pass

            self.done = _Sig()
            self.failed = _Sig()

        def start(self):
            captured["started"] = True

    monkeypatch.setattr("costflow.workers.ai_cost_worker.AICostAnalysisWorker", _FakeWorker)
    # chat_fn 可用(避免"云端不可用"早退)。
    monkeypatch.setattr(window, "_v2_gateway_code_matcher", lambda: lambda m: "{}")

    window._v2_ai_cost_run_analysis(rec.record_id, rec, str(p))
    assert captured.get("started") is True
    assert captured["payload"]["kind"] == "text"
    assert "REQ-001" in captured["payload"]["text"]
    assert captured["flow_amount"] == 1000.0
    # 清理 in-flight 守卫(假 worker 不触发 cleanup)。
    window._v2_ai_cost_worker = None


def test_run_analysis_blocks_when_gateway_unavailable(loaded_window, tmp_path, monkeypatch):
    window = loaded_window
    rec = _first_record(window)
    p = tmp_path / "inv.txt"
    p.write_text("text invoice", encoding="utf-8")

    started = {"v": False}

    class _NoStartWorker:
        def __init__(self, *a, **k):
            started["v"] = True

        def start(self):
            started["v"] = True

    monkeypatch.setattr("costflow.workers.ai_cost_worker.AICostAnalysisWorker", _NoStartWorker)
    # 网关不可用: chat_fn=None + 文本 payload → 应早退、不起 worker。
    monkeypatch.setattr(window, "_v2_gateway_code_matcher", lambda: None)
    monkeypatch.setattr(window, "_v2_gateway_token_provider", lambda: lambda: None)

    window._v2_ai_cost_run_analysis(rec.record_id, rec, str(p))
    assert started["v"] is False
    assert getattr(window, "_v2_ai_cost_worker", None) is None


# ---------------------------------------------------------------------------
# on_analyzed → 应用 / 保存待确认
# ---------------------------------------------------------------------------


def _patch_dialog(monkeypatch, outcome, result_rows):
    """把确认窗换成立即 Accepted + 预设 outcome/result_rows 的桩。"""
    from PyQt6.QtWidgets import QDialog

    class _StubDialog:
        def __init__(self, rows, flow_amount, **kw):
            self.outcome = outcome
            self._rows = result_rows

        def exec(self):
            return QDialog.DialogCode.Accepted

        def result_rows(self):
            return self._rows

    monkeypatch.setattr("costflow.views.ai_cost_analysis_dialog.AICostAnalysisDialog", _StubDialog)


def test_on_analyzed_apply_lands_split_and_records_applied(loaded_window, monkeypatch):
    window = loaded_window
    rec = _first_record(window)
    rid = rec.record_id
    flow_amount = 1000.0
    # AI 两笔合 990(同项目) → 应用时差 +10 吸收末项 → Σ=1000=flow_amount。
    rows = [
        {"project": "100 Main St", "code": "04-02-0010", "amount": 500.0, "location": "室内"},
        {
            "project": "100 Main St",
            "code": "04-02-0010",
            "amount": 490.0,
            "location": "室外红线场内",
        },
    ]
    _patch_dialog(monkeypatch, "apply", rows)
    result = {"rows": rows, "total": 990.0, "advice": "价格合理", "warnings": {"out_of_dict": 0}}

    window._v2_ai_cost_on_analyzed(rec, flow_amount, result)

    # 引擎里该 record 的叶子 Σ == flow_amount(锚流程额)。
    eng = window._costflow_split_engine
    leaves = list(eng._record_leaf_rows(rid))
    assert leaves, "应已落拆分叶子"
    assert round(sum(float(getattr(lf, "split_amount", 0) or 0) for lf in leaves), 2) == flow_amount

    # AICostAnalysisDAO 落了 applied 记录(record_id 命中 + status=applied)。
    from costflow.db import AICostAnalysisDAO

    rows_db = AICostAnalysisDAO(window._costflow_db).db.fetchall(
        "SELECT status, record_id, reported_total FROM ai_cost_analysis WHERE record_id=?",
        (rid,),
    )
    assert any(r["status"] == "applied" for r in rows_db)


def test_on_analyzed_pending_records_only(loaded_window, monkeypatch):
    window = loaded_window
    rec = _first_record(window)
    rid = rec.record_id
    rows = [{"project": "100 Main St", "code": "04-02-0010", "amount": 1000.0, "location": "室内"}]
    _patch_dialog(monkeypatch, "pending", rows)
    result = {"rows": rows, "total": 1000.0, "advice": "", "warnings": {}}

    # 保存待确认前先记录引擎叶子数, 之后应不变(不写流程)。
    eng = window._costflow_split_engine
    before = len(list(eng._record_leaf_rows(rid)))

    window._v2_ai_cost_on_analyzed(rec, 1000.0, result)

    after = len(list(eng._record_leaf_rows(rid)))
    assert after == before  # pending 不动拆分行

    from costflow.db import AICostAnalysisDAO

    rows_db = AICostAnalysisDAO(window._costflow_db).list_pending("local")
    assert any(r["record_id"] == rid for r in rows_db)


def test_on_analyzed_error_no_rows_aborts(loaded_window, monkeypatch):
    window = loaded_window
    rec = _first_record(window)
    # error + 空 rows → 提示退回, 不弹窗不落账。
    called = {"dialog": False}

    class _NeverDialog:
        def __init__(self, *a, **k):
            called["dialog"] = True

    monkeypatch.setattr("costflow.views.ai_cost_analysis_dialog.AICostAnalysisDialog", _NeverDialog)
    window._v2_ai_cost_on_analyzed(rec, 1000.0, {"rows": [], "error": "段一失败"})
    assert called["dialog"] is False


# ---------------------------------------------------------------------------
# 未下载分支
# ---------------------------------------------------------------------------


def test_single_entry_not_downloaded_prompts_no_analyze(loaded_window, monkeypatch):
    window = loaded_window
    rec = _first_record(window)
    window.save_dir = ""  # 保证 _v2_attachment_path_for 返回 None(未下载)

    # 默认 _silence_dialogs 把 question 桩成 No → 点否。
    triggered = {"download": False, "run": False}
    monkeypatch.setattr(
        window,
        "_v2_ai_cost_download_then_analyze",
        lambda rid: triggered.__setitem__("download", True),
    )
    monkeypatch.setattr(
        window, "_v2_ai_cost_run_analysis", lambda *a, **k: triggered.__setitem__("run", True)
    )
    window._v2_ai_cost_analysis_single(rec.record_id)
    # 点否 → 不下载、不分析。
    assert triggered == {"download": False, "run": False}


def test_single_entry_not_downloaded_yes_triggers_download(loaded_window, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    window = loaded_window
    rec = _first_record(window)
    window.save_dir = ""
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    triggered = {"download": False}
    monkeypatch.setattr(
        window,
        "_v2_ai_cost_download_then_analyze",
        lambda rid: triggered.__setitem__("download", True),
    )
    window._v2_ai_cost_analysis_single(rec.record_id)
    assert triggered["download"] is True


# ---------------------------------------------------------------------------
# 右键入口门控(FLOW/COST_CODE 才出现)
# ---------------------------------------------------------------------------


def _extra_section_labels(window, rec_id, *, view_mode):
    """在给定视角下取该 record 的右键菜单项标签(grid=None → 经 row_id 解析 record_id, 不依赖网格已填充)。"""
    window._v2_view_mode = view_mode
    row_id = f"{rec_id}-L0"
    sections = window._v2_build_grid_context_extra_sections(row_id, "amount", grid=None)
    return [a[0] for sec in sections for a in sec.actions]


def test_right_click_entry_present_in_flow_and_cost_code_views(loaded_window, request):
    from costflow.services.i18n import current_language, set_language

    previous = current_language()
    set_language("zh")
    request.addfinalizer(lambda: set_language(previous))
    window = loaded_window
    rec = _first_record(window)
    assert "AI 分析此流程造价" in _extra_section_labels(
        window, rec.record_id, view_mode=ViewMode.FLOW
    )
    assert "AI 分析此流程造价" in _extra_section_labels(
        window, rec.record_id, view_mode=ViewMode.COST_CODE
    )


def test_right_click_entry_absent_in_supplier_view(loaded_window):
    window = loaded_window
    rec = _first_record(window)
    # 供应商等其它视角不出现(同"下载此行附件"门控)。
    assert "AI 分析此流程造价" not in _extra_section_labels(
        window, rec.record_id, view_mode=ViewMode.SUPPLIER
    )
