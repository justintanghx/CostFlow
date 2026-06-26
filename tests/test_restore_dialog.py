"""数据恢复对话框(§5.5)烟测: 构造 / 无快照禁用 / **执行恢复端到端** / 决策①陈旧默认不勾 / 决策④输名确认。

写回 diff 逻辑在 tests/test_project_restore_apply.py 全覆盖; 这里只验 UI 接线(预览→勾选→输项目名确认→
apply_restore→restored 信号)。``contested`` = 当前行 updated_at > 快照时间(由**快照文件名日期**控制):
未来日期快照 → 非陈旧(默认勾); 过去日期快照 → 陈旧(默认不勾)。
"""

from __future__ import annotations

import shutil
import zipfile

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QInputDialog, QMessageBox


def _snapshot_current_db(db, tmp_path, name):
    """把当前库做成一个快照 zip(含 costflow.db)放 tmp_path。``name`` 的日期决定 contested。"""
    try:
        db.checkpoint(truncate=False)
    except Exception:
        pass
    src = str(tmp_path / "src.db")
    shutil.copyfile(db.path, src)
    with zipfile.ZipFile(str(tmp_path / name), "w") as zf:
        zf.write(src, arcname="costflow.db")


def _seed_then_change(db, pid, cid):
    """种 C=100 → 返回前做快照(调用方) → 再把当前库改成 200。返回 seed 函数式: 先 seed。"""
    from costflow.db import ContractLedgerDAO

    ContractLedgerDAO(db).upsert_contract(
        "local", cid, contract_name="N", vendor_name="V", contract_amount=100.0, project_id=pid
    )


def test_restore_dialog_constructs_no_snapshots(main_window, tmp_path):
    from costflow.views.restore_dialog import RestoreDialog

    d = RestoreDialog(main_window._costflow_db, str(tmp_path), parent=main_window)
    try:
        assert d.snap.count() >= 1  # 无快照 → 占位项「(无本地快照)」
        assert not d.btn.isEnabled()  # 无快照 → 预览按钮禁用
        assert not d.exec_btn.isEnabled()  # 没预览 → 执行恢复禁用
    finally:
        d.close()


def test_restore_dialog_execute_applies_change(main_window, tmp_path, monkeypatch):
    """端到端: 快照(未来日期, 非陈旧默认勾)里 C=100, 当前库改成 200 → 预览 1 处 change → 输对项目名 → 执行 → 恢复到 100 + 发 restored。"""
    from costflow.views.restore_dialog import RestoreDialog

    db = main_window._costflow_db
    pid, cid = "ZZEXEC-PROJ", "ZZEXEC1"
    _seed_then_change(db, pid, cid)
    try:
        _snapshot_current_db(db, tmp_path, "cache_20300101_000000.zip")  # 未来日期 → 非陈旧
        db.execute("UPDATE cloud_contract_ledger SET contract_amount=200.0 WHERE id=?", (cid,))

        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
        monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
        monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: (pid, True))

        fired = []
        d = RestoreDialog(db, str(tmp_path), user_id="local", parent=main_window)
        d.restored.connect(lambda: fired.append(1))
        try:
            d.proj.setCurrentIndex(d.proj.findText(pid))
            d._do_preview()
            assert d.table.rowCount() == 1
            assert d.exec_btn.isEnabled()  # local=super_admin → 有项目写权限
            assert d.table.item(0, 0).checkState() == Qt.CheckState.Checked  # 非陈旧默认勾
            d._do_execute()
            r = db.fetchone("SELECT contract_amount FROM cloud_contract_ledger WHERE id=?", (cid,))
            assert r["contract_amount"] == 100.0  # 已恢复
            assert fired == [1]  # restored 信号发出
        finally:
            d.close()
    finally:
        db.execute("DELETE FROM cloud_contract_ledger WHERE id=?", (cid,))


def test_restore_dialog_contested_default_unchecked(main_window, tmp_path):
    """决策①: 快照(过去日期)→ 当前行快照后被改过 = contested → 复选框**默认不勾**。"""
    from costflow.views.restore_dialog import RestoreDialog

    db = main_window._costflow_db
    pid, cid = "ZZSTALE-PROJ", "ZZSTALE1"
    _seed_then_change(db, pid, cid)
    try:
        _snapshot_current_db(db, tmp_path, "cache_20200101_000000.zip")  # 过去日期 → 陈旧
        db.execute("UPDATE cloud_contract_ledger SET contract_amount=200.0 WHERE id=?", (cid,))
        d = RestoreDialog(db, str(tmp_path), user_id="local", parent=main_window)
        try:
            d.proj.setCurrentIndex(d.proj.findText(pid))
            d._do_preview()
            assert d.table.rowCount() == 1
            assert d.table.item(0, 4).text() == "是"  # 标记陈旧
            assert d.table.item(0, 0).checkState() == Qt.CheckState.Unchecked  # 默认不勾
        finally:
            d.close()
    finally:
        db.execute("DELETE FROM cloud_contract_ledger WHERE id=?", (cid,))


def test_restore_dialog_wrong_project_name_cancels(main_window, tmp_path, monkeypatch):
    """决策④: 二次审批输错项目名 → 取消, 不改数据。"""
    from costflow.views.restore_dialog import RestoreDialog

    db = main_window._costflow_db
    pid, cid = "ZZEXEC2-PROJ", "ZZEXEC2"
    _seed_then_change(db, pid, cid)
    try:
        _snapshot_current_db(db, tmp_path, "cache_20300102_000000.zip")  # 未来日期 → 默认勾
        db.execute("UPDATE cloud_contract_ledger SET contract_amount=200.0 WHERE id=?", (cid,))
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("打错了", True))  # 输错名

        d = RestoreDialog(db, str(tmp_path), user_id="local", parent=main_window)
        try:
            d.proj.setCurrentIndex(d.proj.findText(pid))
            d._do_preview()
            d._do_execute()  # 名字不匹配 → 取消
            r = db.fetchone("SELECT contract_amount FROM cloud_contract_ledger WHERE id=?", (cid,))
            assert r["contract_amount"] == 200.0  # 未改动
        finally:
            d.close()
    finally:
        db.execute("DELETE FROM cloud_contract_ledger WHERE id=?", (cid,))
