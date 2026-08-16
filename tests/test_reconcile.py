from __future__ import annotations

import re

import pytest
from PyQt6.QtWidgets import QMessageBox

from costflow.db import MasterDataMirrorDAO, open_db
from costflow.services.i18n import set_language, t
from costflow.services.reconcile import (
    RECONCILE_TABLES,
    ContentReconcile,
    reconcile,
    summarize,
)

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_no_cjk(texts: list[str], *, where: str) -> None:
    bad = [text for text in texts if text and CJK_RE.search(text)]
    assert not bad, f"{where} still has untranslated Chinese system text: {bad}"


class _FakeCloud:
    def __init__(self, counts, *, configured=True, logged_in=True):
        self.is_configured = configured
        self.is_logged_in = logged_in
        self._counts = counts

    def remote_count(self, table, *, exclude_deleted=False, user_modified_only=False):
        value = self._counts.get(table)
        if isinstance(value, Exception):
            raise value
        return int(value or 0)


def _seed_cell_state(db, record_id, column="x"):
    db.execute(
        "INSERT INTO cell_state(record_id, column, value, source, updated_at, is_user_modified) "
        "VALUES(?,?,?,?,?,1)",
        (record_id, column, "v", "user", "1.0"),
    )


def test_reconcile_match_and_mismatch(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "S1", "A", source="import")
    dao.upsert_project("local", "S2", "B", source="import")
    _seed_cell_state(db, 1)
    cloud = _FakeCloud({"cloud_project_master": 2, "cell_state": 3})
    res = reconcile(cloud, db, tables=("cloud_project_master", "cell_state"))
    by = {r.table: r for r in res}
    assert by["cloud_project_master"].match is True
    assert by["cloud_project_master"].diff == 0
    assert by["cell_state"].match is False
    assert by["cell_state"].local == 1 and by["cell_state"].remote == 3
    assert by["cell_state"].diff == -2
    assert summarize(res) == (1, 1)
    db.close()


def test_reconcile_excludes_tombstones(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "S1", "A", source="import")
    dao.upsert_project("local", "S2", "B", source="import")
    dao.soft_delete_project("local", "S1")
    cloud = _FakeCloud({"cloud_project_master": 1})
    res = reconcile(cloud, db, tables=("cloud_project_master",))
    assert res[0].local == 1 and res[0].match is True
    db.close()


def test_reconcile_remote_error_is_isolated(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud({"cloud_project_master": RuntimeError("no such table")})
    res = reconcile(cloud, db, tables=("cloud_project_master",))
    assert res[0].error and "no such table" in res[0].error
    assert res[0].match is False
    db.close()


def test_reconcile_requires_login(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud({}, logged_in=False)
    with pytest.raises(RuntimeError):
        reconcile(cloud, db, tables=("cell_state",))
    db.close()


def test_reconcile_dialog_renders(qapp, tmp_path):
    from costflow.views.reconcile_dialog import ReconcileDialog

    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "S1", "A", source="import")
    counts = {table: 0 for table in RECONCILE_TABLES}
    counts["cloud_project_master"] = 1
    dlg = ReconcileDialog(_FakeCloud(counts), db)
    try:
        assert dlg.table.rowCount() == len(counts)
        labels = [dlg.table.item(row, 0).text() for row in range(dlg.table.rowCount())]
        assert t("dlg.table.cloud_project_master") in labels
    finally:
        dlg.close()
    db.close()


def test_reconcile_progress_uses_explicit_english_keys() -> None:
    from costflow.views.reconcile_dialog import _localized_progress

    try:
        set_language("en")
        assert _localized_progress("拉取云端数据 …") == "Pulling cloud data..."
        assert _localized_progress("核对 cloud_project_master …") == (
            "Checking cloud_project_master..."
        )
        assert _localized_progress("同步下行: 应用 2 / 冲突 1 / 单元格 3。") == (
            "Download sync: 2 applied, 1 conflicts, 3 cells."
        )
        assert _localized_progress("未识别的内部进度") == "Processing data reconciliation..."
    finally:
        set_language("zh")


def test_reconcile_dialog_is_english_in_english_mode(qapp, tmp_path, monkeypatch):
    import costflow.views.reconcile_dialog as reconcile_dialog

    infos: list[tuple[str, str]] = []
    questions: list[tuple[str, str]] = []
    warnings: list[tuple[str, str]] = []

    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "S1", "A", source="import")
    counts = {table: 0 for table in RECONCILE_TABLES}
    counts["cloud_project_master"] = 1

    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _parent, title, text: infos.append((title, text))),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _parent, title, text: warnings.append((title, text))),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(
            lambda _parent, title, text, *args, **kwargs: (
                questions.append((title, text)) or QMessageBox.StandardButton.Yes
            )
        ),
    )
    monkeypatch.setattr(
        reconcile_dialog,
        "content_reconcile",
        lambda *_args, **_kwargs: [
            ContentReconcile(
                table="cloud_project_master",
                entity_type="project",
                rev_mismatch=["P1"],
            )
        ],
    )

    class _FakeSyncEngine:
        def __init__(self, cloud, db):
            self.cloud = cloud
            self.db = db

        def reconcile_and_converge(self, progress=None):
            if progress:
                progress("Running")
            return {
                "push": {"pushed": 1},
                "pulled_first": {"applied": 2},
            }

    monkeypatch.setattr("costflow.services.sync_engine.SyncEngine", _FakeSyncEngine)

    dlg = None
    try:
        set_language("en")
        dlg = reconcile_dialog.ReconcileDialog(_FakeCloud(counts), db)
        texts = [
            dlg.windowTitle(),
            dlg._hint.text(),
            dlg.btn_converge.text(),
            dlg.btn_converge.toolTip(),
            dlg.btn_deep_check.text(),
            dlg.btn_deep_check.toolTip(),
            dlg.btn_refresh.text(),
            dlg.lbl_status.text(),
        ]
        texts.extend(
            dlg.table.horizontalHeaderItem(i).text() for i in range(dlg.table.columnCount())
        )
        for row in range(dlg.table.rowCount()):
            texts.append(dlg.table.item(row, 0).text())
            texts.append(dlg.table.item(row, 4).text())
        _assert_no_cjk(texts, where="reconcile dialog")

        dlg.deep_check()
        dlg.converge()
    finally:
        set_language("zh")
        if dlg is not None:
            dlg.close()
        db.close()

    _assert_no_cjk(
        [value for pair in infos + questions + warnings for value in pair],
        where="reconcile prompts",
    )
