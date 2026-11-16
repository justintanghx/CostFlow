"""Memory-only edits must not be advertised as restart-recoverable on exit."""
import pytest
from PyQt6.QtWidgets import QMessageBox, QWidget

from costflow.services.i18n import t
from costflow.views.close_confirmation import confirm_application_close


@pytest.mark.parametrize("has_unsaved", [False, True])
@pytest.mark.parametrize("answer", [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
def test_close_warning_retains_memory_and_discloses_only_recovery_limit(qapp, monkeypatch, has_unsaved, answer):
    parent = QWidget()
    proposals = {("other-org", "other-account", "cell"): {"context": {"proposed_value": "private-other-input"}}} if has_unsaved else {}
    parent._v2_cloud_unsaved_edits = proposals
    seen = []

    def choose(box):
        seen.append((box.text(), box.informativeText(), box.defaultButton() == box.button(QMessageBox.StandardButton.No)))
        return answer

    monkeypatch.setattr(QMessageBox, "exec", choose)
    try:
        assert confirm_application_close(parent) is (answer == QMessageBox.StandardButton.Yes)
        text, detail, default_no = seen[0]
        assert text == t("close.confirm.text") and default_no
        assert detail == (t("close.confirm.unsaved_input") if has_unsaved else "")
        assert "other-account" not in detail and "private-other-input" not in detail
        assert parent._v2_cloud_unsaved_edits is proposals
        assert bool(proposals) is has_unsaved
    finally:
        parent.close()
        parent.deleteLater()
        qapp.processEvents()
