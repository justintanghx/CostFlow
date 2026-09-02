"""Bug4(owner 2026-06-26): 科目视角右键「查看该笔合同」弹窗合同多份时占满整屏不可查看。

守卫结构(不断像素, 尺寸会随屏幕浮动): 多合同时有 QScrollArea(可滚)、空时无滚动区有提示、
每张明细表高度封顶。``contracts`` = [(head_dict, [line_dict,...]), ...]; head/line 用 dict 即可
(_head_label/_lines_table 以 d[key] 取值, KeyError 自吞)。
"""

from __future__ import annotations

from PyQt6.QtWidgets import QScrollArea


def _fake_contract(name: str, n_lines: int):
    head = {
        "contract_name": name,
        "vendor_name": "MSE Environmental",
        "project_id": "S0042",
        "contracting_method": "Labor and Materials",
        "contract_amount": 3240,
        "signed_date": "2026-04-06",
        "remark": "",
    }
    lines = [
        {"project_id": "S0042", "scope_cost_code": "02-60-0000", "split_amount": 100 + i}
        for i in range(n_lines)
    ]
    return head, lines


def test_scroll_area_present_with_many_contracts(qapp):
    from costflow.views.contract_view_dialog import ContractViewDialog

    contracts = [_fake_contract(f"Asbestos Removal {i}", 1) for i in range(8)]
    dlg = ContractViewDialog(contracts)
    scroll = dlg.findChild(QScrollArea)
    assert scroll is not None
    assert scroll.widgetResizable() is True


def test_no_scroll_area_when_empty(qapp):
    from costflow.views.contract_view_dialog import ContractViewDialog

    dlg = ContractViewDialog([])
    assert dlg.findChild(QScrollArea) is None


def test_each_table_height_capped(qapp):
    from PyQt6.QtWidgets import QTableWidget

    from costflow.views.contract_view_dialog import ContractViewDialog

    dlg = ContractViewDialog([_fake_contract("Big Contract", 50)])
    tables = dlg.findChildren(QTableWidget)
    assert tables
    for t in tables:
        assert t.maximumHeight() <= 280


def test_cost_code_uses_combined_display_or_raw_yellow(qapp):
    from PyQt6.QtGui import QColor
    from PyQt6.QtWidgets import QTableWidget

    from costflow import ui_colors
    from costflow.views.contract_view_dialog import ContractViewDialog

    head, lines = _fake_contract("Big Contract", 2)
    lines[0]["scope_cost_code_display"] = "02-60-0000 Site Demolition"
    lines[1]["scope_cost_code"] = "99-99-9999"
    dlg = ContractViewDialog([(head, lines)])
    table = dlg.findChild(QTableWidget)
    assert table.item(0, 1).text() == "02-60-0000 Site Demolition"
    assert table.item(1, 1).text() == "99-99-9999"
    assert table.item(1, 1).background().color() == QColor(
        ui_colors.RECOGNITION_UNMATCHED
    )


def test_cost_code_uses_parent_master_dictionary(qapp):
    from PyQt6.QtWidgets import QTableWidget, QWidget

    from costflow.cost_code import CostCodeEntry, CostCodeIndex
    from costflow.views.contract_view_dialog import ContractViewDialog

    parent = QWidget()
    parent._costflow_cost_codes = CostCodeIndex(
        [CostCodeEntry(code="02-60-0000", description="Site Demolition")]
    )
    dlg = ContractViewDialog([_fake_contract("Big Contract", 1)], parent=parent)
    table = dlg.findChild(QTableWidget)
    assert table.item(0, 1).text() == "02-60-0000 Site Demolition"
