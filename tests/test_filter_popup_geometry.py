import pytest
from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtWidgets import QApplication, QDialogButtonBox

from costflow.views.excel_header_menu import ExcelHeaderMenu


@pytest.mark.parametrize("corner", ["topLeft", "topRight", "bottomLeft", "bottomRight"])
def test_filter_popup_and_buttons_stay_inside_own_screen(qapp, monkeypatch, corner):
    from types import SimpleNamespace

    available = QRect(-1200, 100, 480, 360)
    monkeypatch.setattr(QApplication, "screenAt", lambda anchor: SimpleNamespace(availableGeometry=lambda: available))
    menu = ExcelHeaderMenu("amount", "Amount", [str(i) for i in range(300)])
    menu.position_at(getattr(available, corner)())
    menu.show()
    qapp.processEvents()
    assert available.contains(menu.geometry())
    for button in menu.findChild(QDialogButtonBox).buttons():
        assert menu.rect().contains(QRect(button.mapTo(menu, QPoint()), button.size()))
    menu.close()
