"""大改造III B2b-ii: 导出 Excel 走带样式路径(所见即所得)。

表头第 1 行加粗即证明走的是 export_snapshot+export_views(带样式), 而非旧的零样式 pandas.to_excel。
"""

from openpyxl import load_workbook
from PyQt6.QtWidgets import QFileDialog


def test_export_excel_uses_styled_path(loaded_window, monkeypatch, tmp_path):
    win = loaded_window
    assert win._v2_dyn_grid is not None
    if not win._v2_grid_export_rows():
        return  # 该视图无可导出行 → 走不到带样式 v2 路径, 跳过
    out = tmp_path / "export.xlsx"
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *a, **k: (str(out), "Excel Files (*.xlsx)")),
    )
    win.export_data("excel")

    assert out.exists()
    wb = load_workbook(str(out))
    ws = wb[wb.sheetnames[0]]
    assert ws.cell(1, 1).value is not None
    assert ws.cell(1, 1).font.bold  # 零样式 pandas 不会加粗表头


def test_current_view_label_falls_back(main_window):
    # 取不到 mode 时回退"数据"(不抛)。
    main_window._v2_dyn_grid = None
    assert main_window._v2_current_view_label() == "数据"
