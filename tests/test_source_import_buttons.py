"""数据源弹窗的「导入 Excel/CSV」按钮(在线下载失败时的替代入口, owner 2026-06-07)。

- StartupDialog 给 Speed Lark / Ramp / Payment Lark 各加导入按钮(Project 不加);
- 控制器 `_import_source_artifact_manual` 走与下载相同的 `ingest_source_artifact` 流程导入本地文件。
"""

from __future__ import annotations

import pytest

from costflow.services import i18n


@pytest.fixture(autouse=True)
def _isolated_test_language():
    previous = i18n.current_language()
    i18n.set_language("zh")
    try:
        yield
    finally:
        i18n.set_language(previous)


def test_startup_dialog_per_source_import_buttons(qapp):
    from PyQt6.QtWidgets import QPushButton

    from costflow.views.startup_dialog import StartupDialog

    calls = []
    dlg = StartupDialog(on_import=lambda key: (calls.append(key), True)[1])
    import_btns = [b for b in dlg.findChildren(QPushButton) if "导入" in b.text()]
    # Speed Lark / Ramp / Payment Lark 各一个; Project 不加。
    assert len(import_btns) == 3
    import_btns[0].click()  # REFRESH_KEYS 顺序第一个可导入源 = speed_lark
    assert calls == ["speed_lark"]
    # 导入成功 → 状态行更新, 并取消该源的下载勾选。
    assert "导入成功" in dlg._status_labels["speed_lark"].text()
    assert dlg.checks["speed_lark"].isChecked() is False


def test_startup_dialog_no_import_buttons_without_callback(qapp):
    from PyQt6.QtWidgets import QPushButton

    from costflow.views.startup_dialog import StartupDialog

    dlg = StartupDialog()  # 无 on_import → 保持旧行为, 无导入按钮
    assert [b for b in dlg.findChildren(QPushButton) if "导入" in b.text()] == []


def test_startup_dialog_english_chrome_and_import_status(qapp):
    from PyQt6.QtWidgets import QPushButton

    from costflow.views.startup_dialog import StartupDialog

    i18n.set_language("en")
    try:
        dlg = StartupDialog(on_import=lambda key: key == "speed_lark")
        buttons = [b for b in dlg.findChildren(QPushButton)]
        import_btns = [b for b in buttons if b.text() == "Import Excel/CSV…"]
        assert len(import_btns) == 3
        assert dlg.windowTitle() == "Startup Check — Database Update"
        assert dlg.chk_cloud.text() == "Pull changes from others (cloud)"
        assert (
            dlg.chk_cloud.toolTip()
            == "No cloud account configured — bind one in Settings to enable this."
        )
        assert "CostFlow will import it using the same process" in import_btns[0].toolTip()
        import_btns[0].click()
        assert "Import Successful" in dlg._status_labels["speed_lark"].text()
        assert {b.text() for b in buttons} >= {"Confirm Update", "Skip"}
    finally:
        i18n.set_language("zh")


def test_manual_import_rejects_local_file_without_cloud_adapter(
    loaded_window, tmp_path, monkeypatch
):
    from openpyxl import Workbook
    from PyQt6.QtWidgets import QFileDialog

    from costflow.constants import SOURCE_SPEED_LARK

    # 合法 Speed Lark 工作簿(3 个 Construction Cost Request 表 + 一行数据)。
    path = tmp_path / "speed.xlsx"
    wb = Workbook()
    wb.remove(wb.active)
    for name in [
        "Construction Cost Request",
        "Construction Cost Request（1）",
        "Construction Cost Request（1）（2）",
    ]:
        ws = wb.create_sheet(name)
        ws.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
        ws.append(["REQ-IMPORT", "Approved"] + [""] * 127)
    wb.save(str(path))

    window = loaded_window
    window._manual_import_done = False
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(path), ""))
    )
    ok = window._import_source_artifact_manual(SOURCE_SPEED_LARK)
    assert ok is False
    assert window._manual_import_done is False


def test_find_suspicious_amounts_flags_concatenated_huge():
    # owner 2026-06-08: 金额防呆 —— 门牌/邮编误拼进金额(如 2316+94025+26500)→ 告警复核, 不改值。
    from costflow.integrations.source_ingestion import find_suspicious_amounts

    rows = [
        {
            "request_no": "202405100032",
            "amount": "23169402526500",
            "desc_reason": "2316 Loma Prieta Ln $26,500",
        },
        {
            "request_no": "202406040054",
            "amount": "231694025",
            "desc_reason": "2316 Loma Prieta Ln Sewer Permit",
        },
        {"request_no": "R-ok", "amount": "2600", "desc_reason": "normal"},
        {"request_no": "R-blank", "amount": "", "desc_reason": "blank"},
        {"request_no": "R-legit-big", "amount": "320000", "desc_reason": "big but legit"},
    ]
    flagged = {s["request_no"] for s in find_suspicious_amounts(rows)}
    assert flagged == {"202405100032", "202406040054"}


def test_manual_import_cancelled_is_noop(loaded_window, monkeypatch):
    from PyQt6.QtWidgets import QFileDialog

    from costflow.constants import SOURCE_RAMP

    window = loaded_window
    window._manual_import_done = False
    from PyQt6.QtWidgets import QInputDialog
    monkeypatch.setattr(QInputDialog, "getItem", lambda *_a, **_k: pytest.fail("Ramp must not ask for a form"))
    # 用户取消选择文件 → 返回 False, 不标记导入。
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("", "")))
    assert window._import_source_artifact_manual(SOURCE_RAMP) is False
    assert window._manual_import_done is False


def test_flow_api_adapter_builder_when_enabled(loaded_window, monkeypatch):
    window = loaded_window
    captured = {}

    class _FakeAdapter:
        def __init__(self, db, cloud, **_kwargs):
            captured["db"] = db
            captured["cloud"] = cloud

    monkeypatch.setattr(
        "costflow.services.business_api_read_models.business_api_read_models_enabled",
        lambda _db: True,
    )
    monkeypatch.setattr(
        "costflow.services.business_api_source_imports.BusinessApiFlowSourceImportAdapter",
        _FakeAdapter,
    )

    business_api_mode, adapter, error = window._build_flow_source_import_adapter()

    assert business_api_mode is True
    assert isinstance(adapter, _FakeAdapter)
    assert error is None
    assert captured == {
        "db": window._costflow_db,
        "cloud": window._costflow_cloud,
    }


def test_manual_import_blocks_when_flow_api_setup_fails(loaded_window, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QFileDialog

    from costflow.constants import SOURCE_SPEED_LARK

    window = loaded_window
    path = tmp_path / "speed.xlsx"
    path.write_text("stub", encoding="utf-8")
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(path), ""))
    )
    monkeypatch.setattr(
        "costflow.services.business_api_read_models.business_api_read_models_enabled",
        lambda _db: True,
    )

    class _BoomAdapter:
        def __init__(self, *_args, **_kwargs):
            raise RuntimeError("adapter boom")

    monkeypatch.setattr(
        "costflow.services.business_api_source_imports.BusinessApiFlowSourceImportAdapter",
        _BoomAdapter,
    )
    monkeypatch.setattr(
        "costflow.integrations.source_ingestion.ingest_source_artifact",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("should not import locally")
        ),
    )

    assert window._import_source_artifact_manual(SOURCE_SPEED_LARK) is False


def test_create_source_refresh_worker_uses_flow_api_adapter_when_enabled(
    loaded_window, monkeypatch
):
    from costflow.constants import SOURCE_PAYMENT_LARK, SOURCE_RAMP, SOURCE_SPEED_LARK

    window = loaded_window
    captured = []
    capture_calls = []
    capture_context = object()

    class _FakeAdapter:
        def __init__(self, *_args, **_kwargs):
            pass

        def begin_capture(self, *, source_key, download_root):
            capture_calls.append((source_key, download_root))
            return capture_context

    class _FakeWorker:
        def __init__(self, script_dir, *, import_adapter=None, defer_import=False, capture_factory=None):
            captured.append((script_dir, import_adapter, defer_import, capture_factory))

    monkeypatch.setattr(
        "costflow.services.business_api_read_models.business_api_read_models_enabled",
        lambda _db: True,
    )
    monkeypatch.setattr(
        "costflow.services.business_api_source_imports.BusinessApiFlowSourceImportAdapter",
        _FakeAdapter,
    )
    monkeypatch.setattr("costflow.app.controllers.refresh.SpeedLarkRefreshWorker", _FakeWorker)
    monkeypatch.setattr("costflow.app.controllers.refresh.PaymentLarkRefreshWorker", _FakeWorker)
    monkeypatch.setattr("costflow.app.controllers.refresh.RampDataRefreshWorker", _FakeWorker)

    window._create_source_refresh_worker(SOURCE_SPEED_LARK)
    window._create_source_refresh_worker(SOURCE_PAYMENT_LARK)
    window._create_source_refresh_worker(SOURCE_RAMP)

    assert len(captured) == 3
    assert all(script_dir == window.script_dir() for script_dir, _adapter, _defer, _factory in captured)
    assert all(adapter is None for _script_dir, adapter, _defer, _factory in captured)
    assert all(defer is True for _script_dir, _adapter, defer, _factory in captured)
    for item in captured[:2]:
        assert callable(item[3])
        assert item[3]() is capture_context
    assert captured[2][3] is None
    assert capture_calls == [(SOURCE_SPEED_LARK, window.script_dir()),
                             (SOURCE_PAYMENT_LARK, window.script_dir())]


def test_analysis_online_source_import_method_is_retired(loaded_window):
    assert not hasattr(loaded_window, "_v2_import_online_source_file")
