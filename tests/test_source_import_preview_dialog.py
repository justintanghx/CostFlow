from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QDialog, QDialogButtonBox

from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog


def test_long_preview_scrolls_and_cancel_stays_on_screen(qapp):
    text = "\n".join(f"Manual edit {index}: preserve old value" for index in range(10000))
    dialog = SourceImportPreviewDialog(None, "Import preview", text)
    dialog.show()
    qapp.processEvents()
    try:
        assert dialog.details.toPlainText() == text
        assert dialog.details.verticalScrollBar().maximum() > 0
        available = dialog.screen().availableGeometry()
        assert dialog.frameGeometry().height() <= available.height()
        assert dialog.frameGeometry().width() <= available.width()
        cancel = next(
            b
            for b in dialog.buttons.buttons()
            if dialog.buttons.buttonRole(b) == QDialogButtonBox.ButtonRole.RejectRole
        )
        assert cancel.isDefault()
        assert dialog.rect().contains(cancel.mapTo(dialog, cancel.rect().center()))
        QTest.mouseClick(cancel, Qt.MouseButton.LeftButton)
        assert dialog.result() == QDialog.DialogCode.Rejected
        assert not dialog.isVisible()
    finally:
        dialog.close()


def test_blocked_preview_has_no_confirm_button(qapp):
    dialog = SourceImportPreviewDialog(
        None, "Import blocked", "Needs explicit row matching", confirm=False
    )
    assert all(
        dialog.buttons.buttonRole(b) != QDialogButtonBox.ButtonRole.AcceptRole
        for b in dialog.buttons.buttons()
    )
    dialog.close()
