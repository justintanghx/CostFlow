from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal

import pytest
from openpyxl import load_workbook
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from costflow.services.financial_ledger import PaymentLine
from costflow.services.financial_ledger_export import MONEY_FORMAT, export_ledger
from costflow.services.i18n import current_language, set_language, t
from costflow.views.financial_ledger_dialog import LedgerAnalysisDialog
from tests.test_financial_ledger_dialog import _draft


@pytest.fixture(autouse=True)
def _preserve_language():
    previous = current_language()
    try:
        yield
    finally:
        set_language(previous)


def test_workbook_reads_back_one_snapshot_exact_signs_formats_and_all_categories(tmp_path):
    set_language("en")
    draft = _draft()
    draft.update(candidate_revision="generation-17", flow_content_hash="verified-root", published_revision=4,
        file_name="original.xlsx", file_sha256="original-digest", phase="local")
    draft["lines"].append(asdict(PaymentLine("refund", "Refunds", 4, "10.01", payee="=1+1")))
    before = deepcopy(draft)
    path = tmp_path / "comparison.xlsx"
    export_ledger(draft, path)
    assert draft == before
    book = load_workbook(path)
    try:
        assert len(book.sheetnames) == 12
        overview = dict(book.worksheets[0].iter_rows(min_row=2, values_only=True))
        assert overview["candidate_revision"] == "generation-17"
        assert overview["flow_content_hash"] == "verified-root"
        assert overview["published_revision"] == 4
        assert overview["snapshot_state"] == "Private draft"
        assert Decimal(str(overview["payment_signed_total"])) == Decimal("-89.99")
        payments = book[t("ledger.export_payments")]
        assert payments.max_row == 3
        assert payments["H2"].value == "-100"
        assert payments["I3"].value == 10.01 and payments["I3"].number_format == MONEY_FORMAT
        assert payments["G3"].value == "=1+1" and payments["G3"].data_type == "s"
        assert all(sheet.freeze_panes == "A2" and sheet.auto_filter.ref for sheet in book)
        assert book.worksheets[1]["A1"].fill.fgColor.rgb.endswith("DCE7F7")
    finally:
        book.close()
    original = path.read_bytes()
    with pytest.raises(FileExistsError):
        export_ledger(draft, path)
    assert path.read_bytes() == original


def test_real_dialog_export_and_cancel_have_no_accounting_or_draft_side_effects(qtbot, tmp_path, monkeypatch):
    set_language("en")
    dialog = LedgerAnalysisDialog(_draft())
    qtbot.addWidget(dialog)
    accounted, saved = [], []
    dialog.accountingRequested.connect(accounted.append)
    dialog.draftChanged.connect(saved.append)
    initial = deepcopy(dialog.current_draft())
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a: ("", ""))
    dialog.export_button.click()
    assert not accounted and not saved and dialog.current_draft() == initial
    path = tmp_path / "review.xlsx"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a: (str(path), ""))
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_a: warnings.append(_a[-1]))
    dialog.export_button.click()
    assert path.exists() and not warnings
    book = load_workbook(path)
    assert len(book.sheetnames) == 12 and book[t("ledger.export_payments")].max_row == 2
    book.close()
    dialog.export_button.click()
    assert warnings and not accounted and not saved and dialog.current_draft() == initial


def test_export_preserves_corrected_originals_deleted_rows_and_private_audit(tmp_path):
    from tests.test_financial_ledger_adjustments import _change
    set_language("en")
    draft = _draft()
    first = PaymentLine(**draft["lines"][0])
    refund = PaymentLine("refund", "Refunds", 4, "10.01", payee="=1+1")
    draft["lines"].append(asdict(refund))
    draft.update(payment_changes=[_change(first, "correct", raw_amount="-120.01"), _change(refund, "delete")],
        candidate_rows=[{"row_id": "leaf", "source_key": "source", "record_key": "record", "split_amount": "80.01", "source_amount": "100.01"}],
        private_base={"audit": [{"change_id": "prior-private", "action": "correct"}]})
    path = tmp_path / "overrides.xlsx"
    export_ledger(draft, path)
    book = load_workbook(path)
    try:
        overview = dict(book.worksheets[0].iter_rows(min_row=2, values_only=True))
        assert Decimal(str(overview["payment_signed_total"])) == Decimal("-120.01")
        sheet = book[t("ledger.export_payments")]
        labels = [c.value for c in sheet[1]]
        records = [dict(zip(labels, row, strict=True)) for row in sheet.iter_rows(min_row=2, values_only=True)]
        assert records[0][t("ledger.field.raw_amount")] == first.raw_amount
        assert records[0][t("ledger.field.effective_amount")] == "-120.01"
        assert records[1][t("ledger.field.raw_amount")] == "10.01"
        assert records[1][t("ledger.field.deleted")] is True
        assert records[1][t("ledger.field.cost")] == 0
        leaves = book[t("ledger.export_leaves")]
        assert leaves.cell(2, 7).value == "100.01" and leaves.cell(2, 8).value == "80.01"
        assert "prior-private" in str(list(book[t("ledger.export_adjustments")].values))
    finally:
        book.close()
    draft["complete"] = False
    with pytest.raises(ValueError):
        export_ledger(draft, tmp_path / "incomplete.xlsx")
    assert not (tmp_path / "incomplete.xlsx").exists()
