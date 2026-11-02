"""主数据编辑按钮按视角上下文化文案 + 显隐(owner: 合同台账增删改按钮在哪/怎么操作)。

合同台账/科目释义/项目信息/供应商视角是可编辑主数据表, 顶部「新增/删除」按钮应显示且
文案随视角变(合同台账=「＋新增合同」而非通用「新增行」), 让 owner 一眼找到。导入按钮
只对项目信息/供应商有意义。其它视角(流程等)隐藏这些按钮。
"""

import pytest

from costflow.views.grid_columns import ViewMode


@pytest.fixture(autouse=True)
def _explicit_chinese_labels():
    from costflow.services.i18n import current_language, set_language

    previous = current_language()
    set_language("zh")
    try:
        yield
    finally:
        set_language(previous)


def _btns(w):
    tb = w._v2_top_toolbar
    return tb.btn_master_add_row, tb.btn_master_del_row, tb.btn_master_import


def test_contract_ledger_shows_contract_labels(main_window):
    w = main_window
    w._v2_on_view_mode_changed(ViewMode.CONTRACT_LEDGER)
    add, dele, imp = _btns(w)
    assert not add.isHidden() and not dele.isHidden()
    assert "合同" in add.text()
    assert "合同" in dele.text()
    assert not imp.isHidden()  # owner #1: 合同台账也有导入按钮


def test_cost_code_dict_shows_subject_labels(main_window):
    w = main_window
    w._v2_on_view_mode_changed(ViewMode.COST_CODE_DICT)
    add, dele, imp = _btns(w)
    assert not add.isHidden()
    assert "科目" in add.text()
    # owner 反馈1: 科目释义视角必须有导入按钮, 且文案点明导入「科目释义」。
    assert not imp.isHidden()
    assert "科目释义" in imp.text()


def test_supplier_shows_supplier_labels_and_import(main_window):
    w = main_window
    w._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    add, dele, imp = _btns(w)
    assert not add.isHidden()
    assert "供应商" in add.text()
    assert not imp.isHidden()


def test_flow_view_hides_master_buttons(main_window):
    w = main_window
    w._v2_on_view_mode_changed(ViewMode.FLOW)
    add, dele, imp = _btns(w)
    assert add.isHidden() and dele.isHidden() and imp.isHidden()
