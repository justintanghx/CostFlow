from __future__ import annotations

import re
import shutil
import zipfile

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QInputDialog, QLabel, QMessageBox, QPushButton

from costflow.services.i18n import set_language, t

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


def _snapshot_current_db(db, tmp_path, name):
    try:
        db.checkpoint(truncate=False)
    except Exception:
        pass
    src = str(tmp_path / "src.db")
    shutil.copyfile(db.path, src)
    with zipfile.ZipFile(str(tmp_path / name), "w") as zf:
        zf.write(src, arcname="costflow.db")


def _seed_then_change(db, pid, cid):
    from costflow.db import ContractLedgerDAO

    ContractLedgerDAO(db).upsert_contract(
        "local",
        cid,
        contract_name="N",
        vendor_name="V",
        contract_amount=100.0,
        project_id=pid,
    )


def test_restore_dialog_constructs_no_snapshots(main_window, tmp_path):
    from costflow.views.restore_dialog import RestoreDialog

    dlg = RestoreDialog(main_window._costflow_db, str(tmp_path), parent=main_window)
    try:
        assert dlg.snap.count() >= 1
        assert not dlg.btn.isEnabled()
        assert not dlg.exec_btn.isEnabled()
    finally:
        dlg.close()


def test_restore_dialog_execute_applies_change(main_window, tmp_path, monkeypatch):
    from costflow.views.restore_dialog import RestoreDialog

    db = main_window._costflow_db
    pid, cid = "ZZEXEC-PROJ", "ZZEXEC1"
    _seed_then_change(db, pid, cid)
    try:
        _snapshot_current_db(db, tmp_path, "cache_20300101_000000.zip")
        db.execute("UPDATE cloud_contract_ledger SET contract_amount=200.0 WHERE id=?", (cid,))

        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
        monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
        monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: (pid, True))

        fired = []
        dlg = RestoreDialog(db, str(tmp_path), user_id="local", parent=main_window)
        dlg.restored.connect(lambda: fired.append(1))
        try:
            dlg.proj.setCurrentIndex(dlg.proj.findText(pid))
            dlg._do_preview()
            assert dlg.table.rowCount() == 1
            assert dlg.exec_btn.isEnabled()
            assert dlg.table.item(0, 0).checkState() == Qt.CheckState.Checked
            dlg._do_execute()
            row = db.fetchone(
                "SELECT contract_amount FROM cloud_contract_ledger WHERE id=?", (cid,)
            )
            assert row["contract_amount"] == 100.0
            assert fired == [1]
        finally:
            dlg.close()
    finally:
        db.execute("DELETE FROM cloud_contract_ledger WHERE id=?", (cid,))


def test_restore_dialog_contested_default_unchecked(main_window, tmp_path):
    from costflow.views.restore_dialog import RestoreDialog

    db = main_window._costflow_db
    pid, cid = "ZZSTALE-PROJ", "ZZSTALE1"
    _seed_then_change(db, pid, cid)
    try:
        _snapshot_current_db(db, tmp_path, "cache_20200101_000000.zip")
        db.execute("UPDATE cloud_contract_ledger SET contract_amount=200.0 WHERE id=?", (cid,))
        dlg = RestoreDialog(db, str(tmp_path), user_id="local", parent=main_window)
        try:
            dlg.proj.setCurrentIndex(dlg.proj.findText(pid))
            dlg._do_preview()
            assert dlg.table.rowCount() == 1
            assert dlg.table.item(0, 4).text() == t("common.yes")
            assert dlg.table.item(0, 0).checkState() == Qt.CheckState.Unchecked
        finally:
            dlg.close()
    finally:
        db.execute("DELETE FROM cloud_contract_ledger WHERE id=?", (cid,))


def test_restore_dialog_wrong_project_name_cancels(main_window, tmp_path, monkeypatch):
    from costflow.views.restore_dialog import RestoreDialog

    db = main_window._costflow_db
    pid, cid = "ZZEXEC2-PROJ", "ZZEXEC2"
    _seed_then_change(db, pid, cid)
    try:
        _snapshot_current_db(db, tmp_path, "cache_20300102_000000.zip")
        db.execute("UPDATE cloud_contract_ledger SET contract_amount=200.0 WHERE id=?", (cid,))
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("wrong", True))

        dlg = RestoreDialog(db, str(tmp_path), user_id="local", parent=main_window)
        try:
            dlg.proj.setCurrentIndex(dlg.proj.findText(pid))
            dlg._do_preview()
            dlg._do_execute()
            row = db.fetchone(
                "SELECT contract_amount FROM cloud_contract_ledger WHERE id=?", (cid,)
            )
            assert row["contract_amount"] == 200.0
        finally:
            dlg.close()
    finally:
        db.execute("DELETE FROM cloud_contract_ledger WHERE id=?", (cid,))


def test_restore_dialog_is_english_in_english_mode(main_window, tmp_path, monkeypatch):
    from costflow.views.restore_dialog import RestoreDialog

    db = main_window._costflow_db
    pid, cid = "ZZEN-PROJ", "ZZEN1"
    _seed_then_change(db, pid, cid)
    prompts: list[tuple[str, str]] = []
    infos: list[tuple[str, str]] = []
    dlg = None
    try:
        _snapshot_current_db(db, tmp_path, "cache_20300103_000000.zip")
        db.execute("UPDATE cloud_contract_ledger SET contract_amount=200.0 WHERE id=?", (cid,))

        monkeypatch.setattr(
            QMessageBox,
            "information",
            staticmethod(lambda _parent, title, text: infos.append((title, text))),
        )
        monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))
        monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *a, **k: None))

        def _fake_get_text(_parent, title, text, *args, **kwargs):
            prompts.append((title, text))
            return pid, True

        monkeypatch.setattr(QInputDialog, "getText", staticmethod(_fake_get_text))

        set_language("en")
        dlg = RestoreDialog(db, str(tmp_path), user_id="local", parent=main_window)
        dlg.proj.setCurrentIndex(dlg.proj.findText(pid))
        dlg._do_preview()

        texts = [
            dlg.windowTitle(),
            dlg.summary.text(),
            dlg.btn.text(),
            dlg.check_all.text(),
            dlg.uncheck_all.text(),
            dlg.exec_btn.text(),
        ]
        texts.extend(
            dlg.table.horizontalHeaderItem(i).text() for i in range(dlg.table.columnCount())
        )
        for widget in dlg.findChildren((QLabel, QPushButton)):
            text = getattr(widget, "text", lambda: "")()
            if text:
                texts.append(text)
        for row in range(dlg.table.rowCount()):
            for col in (1, 3, 4):
                item = dlg.table.item(row, col)
                if item is not None and item.text():
                    texts.append(item.text())
        _assert_no_cjk(texts, where="restore dialog")

        dlg._do_execute()
    finally:
        set_language("zh")
        if dlg is not None:
            dlg.close()
        db.execute("DELETE FROM cloud_contract_ledger WHERE id=?", (cid,))

    _assert_no_cjk(
        [value for pair in prompts + infos for value in pair],
        where="restore prompts",
    )
