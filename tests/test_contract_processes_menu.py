"""Bug2(owner 2026-06-26): 合同台账视角右键「打开该合同涉及流程…」误报「数据尚未加载或合同无效」。

真因: 合同台账视角只读 DB 台账、不建 split engine → _costflow_split_engine 可能为 None →
旧守卫误报。修复=诚实区分提示(引擎缺→「流程数据尚未加载」) + 台账菜单把合同范围名当 label 传入。

守卫:
- 引擎为 None 时 _v2_show_contract_processes 弹「流程数据尚未加载」诚实提示, 不抛异常;
- 台账行右键「打开该合同涉及流程…」回调以 (contract_id, 合同范围名) 调用。
"""

from __future__ import annotations

from types import SimpleNamespace


def test_engine_none_shows_honest_loading_message(loaded_window, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()

    win = loaded_window
    win._costflow_split_engine = None  # 模拟台账视角下引擎未建
    captured = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda *a, **k: captured.append(a[2] if len(a) > 2 else "")),
    )
    try:
        set_language("zh")
        win._v2_show_contract_processes("some-cid", "Some Contract")
        set_language("en")
        win._v2_show_contract_processes("some-cid", "Some Contract")
    finally:
        set_language(previous_language)
    assert "流程数据尚未加载" in captured[-2]
    assert "Flow data has not been loaded" in captured[-1]


class _Row:
    def __init__(self, contract_id: str, led_scope: str = ""):
        self.raw_cells = {"contract_id": contract_id}
        self.cells = {"led_scope": led_scope} if led_scope else {}


class _Model:
    def __init__(self, rows):
        self._rows = rows

    def rows(self):
        return self._rows


class _Grid:
    def __init__(self, rows):
        self._model = _Model(rows)

    def grid_model(self):
        return self._model


def test_ledger_menu_passes_contract_label():
    from costflow.app.controllers.grid_interaction import GridInteractionMixin
    from costflow.services.i18n import current_language, set_language, t

    previous_language = current_language()

    calls = []
    fake = SimpleNamespace(
        _costflow_cost_codes=None,  # 跳过「显示科目详细解释」分支
        _v2_dyn_grid=None,
        _v2_cloud_authority_active=lambda: False,
        _v2_record_id_for_grid_row=lambda grid, row_id: -1,  # 台账行无 record
        _v2_source_data_context_actions=lambda grid, row_id: [],
        _v2_show_contract_processes=lambda cid, label="": calls.append((cid, label)),
    )
    cid = "CT99"
    grid = _Grid([_Row(cid, "Asbestos Removal"), _Row(cid, "")])
    try:
        for language in ("zh", "en"):
            set_language(language)
            sections = GridInteractionMixin._v2_build_grid_context_extra_sections(
                fake, f"ledger-{cid}::L1", "led_scope", grid=grid
            )
            callback = next(
                callback
                for section in sections
                for label, callback, _enabled in section.actions
                if label == t("ui.chrome.open_flows_of_this_contract")
            )
            callback()
    finally:
        set_language(previous_language)
    assert calls == [
        ("CT99", "Asbestos Removal"),
        ("CT99", "Asbestos Removal"),
    ]
