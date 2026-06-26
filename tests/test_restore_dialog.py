"""数据恢复·只读预览对话框 烟测(§5.5)。验证构造/无快照禁用/有快照预览端到端不崩。

diff 逻辑本身在 tests/test_project_restore.py 全覆盖; 这里只验 UI 接线 + 走通 engine 不崩。
"""

from __future__ import annotations

import shutil
import zipfile


def test_restore_dialog_constructs_no_snapshots(main_window, tmp_path):
    from costflow.views.restore_dialog import RestoreDialog

    d = RestoreDialog(main_window._costflow_db, str(tmp_path), parent=main_window)
    try:
        assert d.snap.count() >= 1  # 无快照 → 占位项「(无本地快照)」
        assert not d.btn.isEnabled()  # 无快照 → 预览按钮禁用(不让点)
        assert not d.exec_btn.isEnabled()  # 写回按钮始终禁用(待 owner 决策)
    finally:
        d.close()


def test_restore_dialog_preview_runs_end_to_end(main_window, tmp_path):
    from costflow.db import ContractLedgerDAO
    from costflow.views.restore_dialog import RestoreDialog

    db = main_window._costflow_db
    # 临时塞一个带项目的合同(让下拉有项目可选), 用完即删(不污染夹具库)。
    ContractLedgerDAO(db).upsert_contract(
        "local",
        "ZZRESTORE",
        contract_name="N",
        vendor_name="V",
        contract_amount=1.0,
        project_id="ZZRESTORE-PROJ",
    )
    try:
        try:
            db.checkpoint(truncate=False)
        except Exception:
            pass
        # 用当前库做一个"快照"zip(含刚塞的合同 → 与 live 相同 → 预览应 0 改动, 验证整条 UI→engine 路径不崩)。
        snap_src = str(tmp_path / "src.db")
        shutil.copyfile(db.path, snap_src)
        with zipfile.ZipFile(str(tmp_path / "cache_20260101_000000.zip"), "w") as zf:
            zf.write(snap_src, arcname="costflow.db")

        d = RestoreDialog(db, str(tmp_path), parent=main_window)
        try:
            assert d.snap.count() == 1 and d.btn.isEnabled()
            idx = d.proj.findText("ZZRESTORE-PROJ")
            assert idx >= 0, "刚塞的项目应出现在下拉里"
            d.proj.setCurrentIndex(idx)
            d._do_preview()  # 走通 UI→engine(用 self._db._conn 做 live); live==快照 → 0 改动
            assert d.table.rowCount() == 0
        finally:
            d.close()
    finally:
        db.execute("DELETE FROM cloud_contract_ledger WHERE id='ZZRESTORE'")
