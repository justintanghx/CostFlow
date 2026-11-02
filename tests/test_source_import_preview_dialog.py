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


def test_project_review_keeps_full_names_and_disables_expired_decisions(qapp):
    from PyQt6.QtWidgets import QComboBox, QPushButton

    from costflow.services.i18n import t

    pending = [
        {"standard_name": "1031 Example Drive, Example City, CA 90001",
         "previous_name": "1031 Example Dr, Example City, CA 90001",
         "review_state": "pending", "actionable": True, "origin_run_id": "origin"},
        {"standard_name": "Removed Example Project, Example City, CA 90001",
         "previous_name": "Old Removed Example Project, Example City, CA 90001",
         "review_state": "source_missing", "actionable": False, "origin_run_id": "origin"},
    ]
    dialog = SourceImportPreviewDialog.project_reviews(None, pending, [
        {"project_uid": "existing", "project_name": pending[0]["previous_name"],
         "project_number": "", "master_revision": 1}])
    try:
        assert pending[0]["standard_name"] in dialog.details.toPlainText()
        assert pending[0]["previous_name"] in dialog.details.toPlainText()
        assert dialog.review_selection() == []
        accept = next(b for b in dialog.buttons.buttons()
                      if dialog.buttons.buttonRole(b) == QDialogButtonBox.ButtonRole.AcceptRole)
        assert not accept.isEnabled()
        dialog.findChild(QComboBox, "project_directory_review_items").setCurrentIndex(1)
        qapp.processEvents()
        choices = {button.text(): button for button in dialog.findChildren(QPushButton)}
        assert not choices[t("project_review.existing")].isEnabled()
        assert not choices[t("project_review.new")].isEnabled()
        assert pending[1]["previous_name"] in dialog.details.toPlainText()
        assert dialog.review_selection() == []
    finally:
        dialog.close()
