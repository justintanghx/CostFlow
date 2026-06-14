"""预算大纲 Excel/WPS 式 +/- 表头 (owner bug4)。

旧版折叠开关是行号后一个很小的 ⊟/⊞(难发现)。改成纵向表头左侧画带边框的 [+]/[−]
方框 + 组内竖向连线。本测试守住: ① 装上 _OutlineHeader; ② 分组探测与折叠/展开逻辑
仍生效(点开关行隐藏/显示子行); ③ paintSection 渲染不崩。
"""

from PyQt6.QtCore import QRect
from PyQt6.QtGui import QPainter, QPixmap

from costflow.views.budget_sheet import BudgetSheetWidget, _OutlineHeader

_PARSED = {
    "project_id": "P1",
    "header_row_number": 1,
    "summary_row_index": -1,
    "snapshot": {
        "values": [
            ["Cost Code", "Description", "Budget"],  # 0 表头
            ["01-00-0000", "General", "100"],  # 1 L1 (有子项 → 折叠开关)
            ["01-21-0000", "Allowances", "60"],  # 2 L2 (有子项 → 折叠开关)
            ["01-21-0010", "Sub item", "60"],  # 3 L3 子项
            ["02-00-0000", "Existing", "40"],  # 4 L1
        ],
        "merges": [],
        "col_widths": [12, 20, 10],
        "styles": {},
        "outline": [],
        "recog_merges": [],
        "freeze_row": 0,
        "freeze_col": 0,
        "n_rows": 5,
        "n_cols": 3,
    },
    "column_label_map": {"0": "cost_code", "1": "description", "2": "budget"},
}


def _widget(qapp):
    return BudgetSheetWidget(dict(_PARSED), editable=False)


def test_outline_header_installed(qapp):
    w = _widget(qapp)
    assert isinstance(w.table.verticalHeader(), _OutlineHeader)


def test_groups_detected_and_toggle_hides_children(qapp):
    w = _widget(qapp)
    groups = w.model._groups
    assert groups, "应探测到可折叠分组"
    assert 1 in groups  # 01-00-0000 行是折叠开关
    start, end = groups[1]
    # 折叠 → 子行隐藏
    w._toggle_group(1)
    assert w.table.isRowHidden(start)
    assert w.table.isRowHidden(end)
    # 再次切换 → 子行恢复
    w._toggle_group(1)
    assert not w.table.isRowHidden(start)


def test_frozen_band_group_collapse_hides_and_shrinks(qapp):
    """条24: 冻结表头 band 内的折叠组, 点 +/- 折叠应隐藏冻结行并收缩冻结区高度(不留空隙)。"""
    BudgetSheetWidget._shared_level = (4, 4)  # 隔离: 别的用例可能改过类级行/列级别
    parsed = {
        "project_id": "P1",
        "header_row_number": 3,  # 冻结前 3 行(含 01 组)
        "summary_row_index": -1,
        "snapshot": {
            "values": [
                ["01-00-0000", "General", "100"],  # 0 L1 折叠开关(冻结)
                ["01-21-0000", "Allowances", "60"],  # 1 L2 子(冻结)
                ["01-21-0010", "Sub", "60"],  # 2 L3 子(冻结)
                ["02-00-0000", "Existing", "40"],  # 3 L1 (body, 不冻结)
            ],
            "merges": [],
            "col_widths": [12, 20, 10],
            "styles": {},
            "outline": [],
            "recog_merges": [],
            "freeze_row": 0,
            "freeze_col": 0,
            "n_rows": 4,
            "n_cols": 3,
        },
        "column_label_map": {"0": "cost_code", "1": "description", "2": "budget"},
    }
    w = BudgetSheetWidget(parsed, editable=False)
    assert w._frozen_top is not None
    assert w._freeze_n == 3
    assert 0 in w.model._groups  # 01-00-0000 是冻结 band 内的折叠开关
    h_before = w._frozen_top.maximumHeight()  # setFixedHeight → max==min==固定高
    # 折叠 → 冻结 band 内的子行(1,2)在冻结视图隐藏, 冻结区高度收缩。
    w._toggle_group(0)
    assert w._frozen_top.isRowHidden(1)
    assert w._frozen_top.isRowHidden(2)
    assert w._frozen_top.maximumHeight() < h_before
    # 展开 → 子行恢复, 高度复原。
    w._toggle_group(0)
    assert not w._frozen_top.isRowHidden(1)
    assert w._frozen_top.maximumHeight() == h_before


def test_paint_section_does_not_crash(qapp):
    w = _widget(qapp)
    hdr = w.table.verticalHeader()
    pix = QPixmap(max(hdr.width(), 40), 20)
    painter = QPainter(pix)
    try:
        for idx in range(w.model.rowCount()):
            hdr.paintSection(painter, QRect(0, 0, pix.width(), 20), idx)
    finally:
        painter.end()
    # 开关行(idx=1)处于折叠态时也能画(+ 方框)。
    w.model.toggle_group(1)
    painter2 = QPainter(pix)
    try:
        hdr.paintSection(painter2, QRect(0, 0, pix.width(), 20), 1)
    finally:
        painter2.end()
