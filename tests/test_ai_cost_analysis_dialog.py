"""「AI 分析此流程造价」确认窗(P4·UI 纯逻辑) —— 不 exec, 只构造 + 读改 result_rows。

覆盖:
  * 初始渲染 → result_rows 读回 AI 原始 rows(项目/码/金额/部位);
  * 改下拉(项目/码)+ 改金额格 → result_rows 反映新值;
  * 插入行 / 删除选中行 → 行数与内容随之变;
  * Σ金额实时合计 + 与流程金额一致/不一致的状态文案;
  * 重置回 AI 原始; warnings.out_of_dict 顶部提示。
"""

from __future__ import annotations

import pytest
from PyQt6.QtWidgets import QComboBox, QTableWidgetItem

from costflow.services.i18n import current_language, set_language
from costflow.views.ai_cost_analysis_dialog import (
    _COL_AMOUNT,
    _COL_CODE,
    _COL_PROJECT,
    AICostAnalysisDialog,
)

_PROJECTS = [("924 Magnolia Dr", "924 Magnolia Dr"), ("9 Oak Avenue", "9 Oak Avenue")]
_CODES = [("03-30-0010", "Concrete Slab"), ("06-11-0010", "Framing Labor")]


@pytest.fixture(params=("zh", "en"))
def language(request):
    previous = current_language()
    set_language(request.param)
    try:
        yield request.param
    finally:
        set_language(previous)


def _rows():
    return [
        {"project": "924 Magnolia Dr", "code": "03-30-0010", "amount": 500.0, "location": "室内"},
        {
            "project": "924 Magnolia Dr",
            "code": "06-11-0010",
            "amount": 500.0,
            "location": "室外红线场内",
        },
    ]


def _dlg(qapp, rows=None, flow_amount=1000.0, **kw):
    return AICostAnalysisDialog(
        rows if rows is not None else _rows(),
        flow_amount,
        project_picklist=_PROJECTS,
        cost_code_picklist=_CODES,
        **kw,
    )


def test_result_rows_reads_back_original(qapp):
    dlg = _dlg(qapp)
    first_code = dlg._table.cellWidget(0, _COL_CODE)
    assert first_code.currentText() == "03-30-0010 Concrete Slab"
    out = dlg.result_rows()
    assert len(out) == 2
    assert out[0] == {
        "project": "924 Magnolia Dr",
        "code": "03-30-0010",
        "amount": 500.0,
        "location": "室内",
    }
    assert out[1]["code"] == "06-11-0010"
    assert out[1]["location"] == "室外红线场内"


def test_edit_values_reflected(qapp):
    dlg = _dlg(qapp)
    # 改第 0 行项目下拉 → 9 Oak Avenue。
    proj = dlg._table.cellWidget(0, _COL_PROJECT)
    assert isinstance(proj, QComboBox)
    proj.setCurrentText("9 Oak Avenue")
    # 改第 0 行码下拉 → 06-11-0010。
    code = dlg._table.cellWidget(0, _COL_CODE)
    code.setCurrentText("06-11-0010 Framing Labor")
    # 改第 1 行金额 → 750。
    dlg._table.setItem(1, _COL_AMOUNT, QTableWidgetItem("750"))
    out = dlg.result_rows()
    assert out[0]["project"] == "9 Oak Avenue"
    assert out[0]["code"] == "06-11-0010"
    assert out[1]["amount"] == 750.0


def test_typing_known_bare_code_is_canonicalized_to_combined_label(qapp):
    dlg = _dlg(qapp)
    code = dlg._table.cellWidget(0, _COL_CODE)
    code.setCurrentText("06-11-0010")
    assert code.currentText() == "06-11-0010 Framing Labor"
    assert dlg.result_rows()[0]["code"] == "06-11-0010"


def test_insert_row_adds_blank(qapp):
    dlg = _dlg(qapp)
    dlg._on_insert()
    out = dlg.result_rows()
    assert len(out) == 3
    # 新行空码/空项目/0 金额。
    assert out[2] == {"project": "", "code": "", "amount": 0.0, "location": ""}


def test_delete_selected_row(qapp):
    dlg = _dlg(qapp)
    dlg._table.setCurrentCell(0, 0)
    dlg._on_delete()
    out = dlg.result_rows()
    assert len(out) == 1
    assert out[0]["code"] == "06-11-0010"  # 剩第二行


def test_total_matches_flow_amount(qapp, language):
    dlg = _dlg(qapp, flow_amount=1000.0)  # 两行各 500 = 1000
    assert ("一致" if language == "zh" else "Matches the flow amount") in dlg._lbl_total.text()
    assert "1000" in dlg._lbl_total.text()


def test_total_mismatch_shows_diff(qapp, language):
    dlg = _dlg(qapp, flow_amount=1200.0)  # Σ=1000, 流程=1200
    txt = dlg._lbl_total.text()
    assert ("差" if language == "zh" else "difference") in txt
    assert "1200" in txt
    assert "1000" in txt and "-200" in txt


def test_amount_edit_recomputes_total(qapp, language):
    dlg = _dlg(qapp, flow_amount=1000.0)
    # 改成 Σ=1100 → 不再一致。
    dlg._table.setItem(0, _COL_AMOUNT, QTableWidgetItem("600"))
    assert ("差" if language == "zh" else "difference") in dlg._lbl_total.text()
    assert "1100" in dlg._lbl_total.text() and "1000" in dlg._lbl_total.text()
    assert [row["amount"] for row in dlg.result_rows()] == [600.0, 500.0]


def test_reset_restores_original(qapp):
    dlg = _dlg(qapp)
    dlg._on_insert()
    dlg._table.setItem(0, _COL_AMOUNT, QTableWidgetItem("999"))
    assert len(dlg.result_rows()) == 3
    dlg._on_reset()
    out = dlg.result_rows()
    assert len(out) == 2
    assert out[0]["amount"] == 500.0


def test_out_of_dict_warning_in_header(qapp, language):
    dlg = _dlg(qapp, warnings={"out_of_dict": 2, "bad_json": False})
    # 顶部说明含未配码提示。
    assert ("2 行" if language == "zh" else "2 row(s)") in dlg._head_text()


def test_outcome_apply_and_pending(qapp):
    dlg = _dlg(qapp)
    dlg._finish("apply")
    assert dlg.outcome == "apply"
    dlg2 = _dlg(qapp)
    dlg2._finish("pending")
    assert dlg2.outcome == "pending"


def test_blank_code_row_kept_in_result(qapp):
    # 空码行(交人工)也应在 result_rows 里(后端 apply 才能落账标黄), 不被吞。
    rows = [{"project": "924 Magnolia Dr", "code": "", "amount": 300.0, "location": "室内"}]
    dlg = _dlg(qapp, rows=rows, flow_amount=300.0)
    out = dlg.result_rows()
    assert len(out) == 1
    assert out[0]["code"] == ""
    assert out[0]["amount"] == 300.0


def test_out_of_dictionary_code_is_preserved_and_yellow(qapp):
    rows = [
        {
            "project": "924 Magnolia Dr",
            "code": "99-99-9999",
            "amount": 300.0,
            "location": "室内",
        }
    ]
    dlg = _dlg(qapp, rows=rows, flow_amount=300.0)
    code = dlg._table.cellWidget(0, _COL_CODE)
    assert code.currentText() == "99-99-9999"
    assert "#fff3cd" in code.styleSheet().lower()
    assert dlg.result_rows()[0]["code"] == "99-99-9999"
