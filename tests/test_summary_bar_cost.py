"""F2改(#18, owner 2026-06-18): 底部「当前展示」状态栏加 预算/已发生/待发生/动态 4 个范围汇总数。"""

from __future__ import annotations

import re

import pytest

from costflow.services.i18n import set_language

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


@pytest.fixture(autouse=True)
def _explicit_chinese_labels():
    from costflow.services.i18n import current_language

    previous = current_language()
    set_language("zh")
    try:
        yield
    finally:
        set_language(previous)


def _footer_row():
    from costflow.views.grid import GridRow

    footer = GridRow(row_id="__totals__", record_id=-1, level=0, is_group=True)
    footer.cells.update(
        {
            "bg_amount": "100.00",
            "subject_dynamic_cost": "150.00",
            "subject_incurred_dynamic_cost": "120.00",
            "subject_unincurred_dynamic_cost": "30.00",
        }
    )
    return footer


def test_cost_totals_note_format(main_window, monkeypatch):
    win = main_window
    monkeypatch.setattr(
        type(win),
        "_v2_scope_cost_totals",
        lambda self: (284606.0, 174052.0, 110554.0, 284606.0),
        raising=False,
    )
    note = win._v2_cost_totals_note()
    assert "预算 284,606.00" in note
    assert "已发生 174,052.00" in note
    assert "待发生 110,554.00" in note
    assert "动态 284,606.00" in note


def test_cost_totals_note_reads_passed_footer(main_window):
    from costflow.views.grid_columns import ViewMode

    win = main_window
    win._v2_view_mode = ViewMode.COST_CODE

    note = win._v2_cost_totals_note_from_footer([], _footer_row())

    assert "预算 100.00" in note
    assert "动态 150.00" in note
    assert "已发生 120.00" in note
    assert "待发生 30.00" in note


def test_fee_category_footer_note_never_invents_forecast_values(main_window):
    from costflow.views.grid import GridRow
    from costflow.views.grid_columns import ViewMode

    footer = GridRow(row_id="__totals__", record_id=-1, level=0, is_group=True)
    footer.cells.update(
        {
            "fee_budget_amount": "100.00",
            "fee_incurred_dynamic_cost": "25.00",
            "fee_unincurred_dynamic_cost": "75.00",
            "fee_dynamic_cost": "100.00",
        }
    )
    main_window._v2_view_mode = ViewMode.FEE_CATEGORY

    note = main_window._v2_cost_totals_note_from_footer([], footer)

    assert "预算 100.00" in note
    assert "已发生 25.00" in note
    assert "待发生" not in note
    assert "动态" not in note


def test_cost_code_summary_bar_omits_flow_amounts_and_uses_footer(main_window):
    from costflow.views.grid import GridRow
    from costflow.views.grid_columns import ViewMode

    class _Record:
        record_id = 1
        flow_type_group = "Lark"
        display_flow_type = "Speed Lark"

        def get(self, key, default=None):
            return 999.0 if key == "amount" else default

    win = main_window
    win._v2_view_mode = ViewMode.COST_CODE
    row = GridRow(row_id="1-L3-0-0", record_id=1, level=3)
    row.raw_cells["split_amount"] = 888.0

    win._v2_update_grid_summary_bar([_Record()], [row], footer=_footer_row())

    text = win._v2_grid_summary_bar.text()
    assert "当前展示：流程 1" in text
    assert "Lark 1 / Ramp 0" in text
    assert "预算 100.00" in text
    assert "动态 150.00" in text
    assert "已发生 120.00" in text
    assert "待发生 30.00" in text
    assert "流程金额" not in text
    assert "流程拆分金额" not in text


def test_cost_totals_note_empty_when_none(main_window, monkeypatch):
    win = main_window
    monkeypatch.setattr(type(win), "_v2_scope_cost_totals", lambda self: None, raising=False)
    assert win._v2_cost_totals_note() == ""


def test_scope_cost_totals_sums_project_pending_cost(main_window, monkeypatch):
    # 2026-06-26 口径: 状态栏待发生直接汇总成本汇总行的 summary_pending_cost,
    # 与科目视角/成本汇总已算好的 Σ二级待发生保持一致。
    import costflow.services.project_views as pv
    from costflow.db import SettingsDAO

    class _Row:
        def __init__(self, pid, b, i, p):
            self.row_key = pid
            self.values = {
                "summary_budget_amount": b,
                "summary_incurred_cost": i,
                "summary_pending_cost": p,
            }

    class _View:
        rows = [_Row("P1", 100.0, 30.0, 70.0), _Row("P2", 50.0, 80.0, 0.0)]

    monkeypatch.setattr(pv.CostSummaryPresenter, "build_view", lambda self, **k: _View())
    win = main_window
    SettingsDAO(win._costflow_db).set("cloud.business_api_read_models", "0")
    win._nav_scope = None  # 全局 = 全部项目
    b, i, u, d = win._v2_scope_cost_totals()
    assert (b, i) == (150.0, 110.0)
    assert u == 70.0
    assert d == 180.0  # 已发生 + 待发生


def test_scope_cost_totals_prefers_business_api_cached_view_when_flag_enabled(
    main_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models
    from costflow.services.project_views import PresentedRow, PresentedView

    win = main_window
    SettingsDAO(win._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    api_view = PresentedView(
        view_key="cost_summary",
        rows=(
            PresentedRow(
                row_key="P-API-1",
                section="confirmed",
                values={
                    "summary_budget_amount": 100.0,
                    "summary_incurred_cost": 25.0,
                    "summary_pending_cost": 75.0,
                },
            ),
            PresentedRow(
                row_key="P-API-2",
                section="confirmed",
                values={
                    "summary_budget_amount": 40.0,
                    "summary_incurred_cost": 10.0,
                    "summary_pending_cost": 30.0,
                },
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_cost_summary_view_for_desktop",
        lambda db, cloud, filters=None, user_id="local", include_unconfirmed=True, cached_only=False, fallback_view=None: (
            read_models.ReadModelViewResult(
                view=api_view,
                source="api_cache",
                snapshot_version="cost_summary:snap-status",
            )
        ),
    )

    assert win._v2_scope_cost_totals() == (140.0, 35.0, 105.0, 140.0)


def test_scope_cost_totals_verified_empty_scope_does_not_fall_back_to_all_projects(
    main_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models
    from costflow.services.project_views import PresentedRow, PresentedView

    win = main_window
    SettingsDAO(win._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    win._nav_scope = object()
    win._nav_resolve_project_ids = lambda scope: set()
    api_view = PresentedView(
        view_key="cost_summary",
        rows=(
            PresentedRow(
                row_key="P1",
                section="confirmed",
                values={
                    "summary_budget_amount": 100.0,
                    "summary_incurred_cost": 25.0,
                    "summary_pending_cost": 75.0,
                },
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_cost_summary_view_for_desktop",
        lambda *args, **kwargs: read_models.ReadModelViewResult(
            view=api_view,
            source="api_cache",
            snapshot_version="cost_summary:verified-empty-scope",
        ),
    )

    assert win._v2_scope_cost_totals() == (0.0, 0.0, 0.0, 0.0)


def test_cost_code_summary_bar_is_english_in_english_mode(main_window):
    from costflow.views.grid import GridRow
    from costflow.views.grid_columns import ViewMode

    class _Record:
        record_id = 1
        flow_type_group = "Lark"
        display_flow_type = "Speed Lark"

        def get(self, key, default=None):
            return 999.0 if key == "amount" else default

    win = main_window
    win._v2_view_mode = ViewMode.COST_CODE
    row = GridRow(row_id="1-L3-0-0", record_id=1, level=3)
    row.raw_cells["split_amount"] = 888.0

    set_language("en")
    try:
        win._v2_update_grid_summary_bar([_Record()], [row], footer=_footer_row())
        text = win._v2_grid_summary_bar.text()
    finally:
        set_language("zh")

    assert "Current view: Flows 1" in text
    assert "Budget 100.00" in text
    assert "Dynamic 150.00" in text
    assert "Incurred 120.00" in text
    assert "Pending 30.00" in text
    assert not CJK_RE.search(text), text


def test_download_summary_uses_semantic_counters_not_display_text(main_window):
    from costflow.views.grid import GridRow
    from costflow.views.grid_columns import ViewMode

    class _Record:
        record_id = 1
        flow_type_group = "Lark"
        display_flow_type = "Speed Lark"

        def get(self, key, default=None):
            return 0.0 if key == "amount" else default

    win = main_window
    win._v2_view_mode = ViewMode.FLOW
    win.download_active = True
    win._v2_download_status_by_record = {
        1: {
            "status_event": {
                "message_key": "download.task.complete",
                "params": {
                    "source": "Lark",
                    "downloaded": 1,
                    "skipped": 0,
                    "failed": 0,
                },
            }
        }
    }
    win._v2_download_state().update(
        {
            "total_tasks": 3,
            "downloaded_tasks": 2,
            "succeeded_tasks": 1,
            "failed_tasks": 1,
            "skipped_tasks": 0,
        }
    )
    row = GridRow(row_id="1-L0-0-0", record_id=1, level=0)
    row.raw_cells["split_amount"] = 0.0
    try:
        win._v2_update_grid_summary_bar([_Record()], [row], footer=None)
        text = win._v2_grid_summary_bar.text()
    finally:
        win.download_active = False

    assert "下载 2/3" in text
    assert "成功 1" in text
    assert "失败 1" in text


def test_selection_stats_text_is_english_in_english_mode(main_window):
    set_language("en")
    try:
        text = main_window.selection_stats_text(main_window.table)
    finally:
        set_language("zh")

    assert "Selection: Amount Count 0" in text
    assert "Total 0.00" in text
    assert not CJK_RE.search(text), text
