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
