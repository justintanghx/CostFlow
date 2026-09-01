"""硬化 A3 导入前预览 —— 算这次导入会「覆盖」多少已有数据(改名 / replace 软删), 不写库。

新增不算覆盖风险; source='manual' 的手动行永远跳过(导入不动它们)。
"""

from __future__ import annotations

from types import SimpleNamespace

from costflow.db import MasterDataMirrorDAO, open_db
from costflow.master_data_sync import LOCAL_ORG_ID, preview_master_import
from costflow.project_map import (
    ProjectIndex,
    VendorIndex,
    make_project,
    make_vendor,
)


def _seed(db):
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(LOCAL_ORG_ID, "S1", "Alpha", source="import")
    dao.upsert_project(LOCAL_ORG_ID, "S2", "Beta", source="import")
    dao.upsert_project(LOCAL_ORG_ID, "S3", "Gamma", source="manual")  # 手动行
    dao.upsert_project(LOCAL_ORG_ID, "S5", "Epsilon", source="import")  # replace 会软删
    dao.upsert_vendor(LOCAL_ORG_ID, "V1", "ACME", source="import")
    return dao


def _incoming():
    projects = ProjectIndex(
        [
            make_project("S1", "Alpha"),  # 不变
            make_project("S2-renumbered", "Beta"),  # 同名改编号 → 覆盖展示编号
            make_project("S3-renumbered", "Gamma"),  # 手动行 → 跳过(不算)
            make_project("S4", "Delta"),  # 新增 → 不算覆盖
        ]
    )
    vendors = VendorIndex([make_vendor("V1", "ACME LLC")])  # 改名 → 覆盖
    return projects, vendors


def test_preview_merge_counts_only_real_changes(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = _seed(db)
    projects, vendors = _incoming()
    pv = preview_master_import(dao, LOCAL_ORG_ID, projects, vendors, mode="merge")
    assert pv.projects_added == 1  # S4
    assert pv.projects_changed == 1  # S2(S3 manual 跳过, S1 不变)
    assert pv.projects_deleted == 0  # merge 不软删
    assert pv.vendors_changed == 1  # V1 改名
    assert pv.overwrites == 2  # 改 2 行(S2 + V1)
    # 抽样里有 S2 与 V1。
    ids = {sid for (_k, sid, _o, _n) in pv.changed_samples}
    assert "S2" in ids and "V1" in ids
    db.close()


def test_preview_replace_counts_soft_deletes(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = _seed(db)
    projects, vendors = _incoming()
    pv = preview_master_import(dao, LOCAL_ORG_ID, projects, vendors, mode="replace")
    # S5 存在但文件里没有 → replace 会软删它(S3 手动不算)。
    assert pv.projects_deleted == 1
    assert pv.overwrites == 3  # S2 改 + V1 改 + S5 软删
    db.close()


def test_preview_no_overwrite_when_only_adds(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)  # 空库
    projects = ProjectIndex([make_project("S1", "Alpha"), make_project("S2", "Beta")])
    vendors = VendorIndex([])
    pv = preview_master_import(dao, LOCAL_ORG_ID, projects, vendors, mode="merge")
    assert pv.projects_added == 2
    assert pv.overwrites == 0  # 纯新增 → 不需要弹确认
    db.close()


def test_master_overwrite_confirmation_is_bilingual_and_keeps_business_values(
    loaded_window, monkeypatch
):
    import PyQt6.QtWidgets as qt_widgets

    from costflow.services.i18n import set_language

    captured = []

    class _MessageBox:
        class Icon:
            Warning = object()

        class ButtonRole:
            AcceptRole = object()
            RejectRole = object()

        def __init__(self, _parent):
            self.text = ""
            self.detail = ""
            self.buttons = []
            self.accept_button = None
            captured.append(self)

        def setIcon(self, _icon):
            return None

        def setWindowTitle(self, title):
            self.title = title

        def setText(self, text):
            self.text = text

        def setDetailedText(self, text):
            self.detail = text

        def addButton(self, label, role):
            button = object()
            self.buttons.append((label, role, button))
            if role is self.ButtonRole.AcceptRole:
                self.accept_button = button
            return button

        def exec(self):
            return 0

        def clickedButton(self):
            return self.accept_button

    monkeypatch.setattr(qt_widgets, "QMessageBox", _MessageBox)
    preview = SimpleNamespace(
        overwrites=3,
        projects_changed=2,
        vendors_changed=1,
        projects_deleted=1,
        vendors_deleted=0,
        changed_samples=(("project", "S2", "Beta", "Beta2"),),
    )

    try:
        for language in ("zh", "en"):
            set_language(language)
            assert loaded_window._v2_confirm_master_overwrite(preview, "replace")
    finally:
        set_language("zh")

    zh_box, en_box = captured
    assert "改动 3 行" in zh_box.text and "软删 1 行" in zh_box.text
    assert "[项目] S2" in zh_box.detail
    assert "[project] S2" in en_box.detail
    assert "Beta" in zh_box.detail and "Beta2" in zh_box.detail
    assert "Beta" in en_box.detail and "Beta2" in en_box.detail
    assert "仅显示前若干条" in zh_box.detail
    assert "only the first few" in en_box.detail
