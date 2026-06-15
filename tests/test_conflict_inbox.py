"""硬化 B4 同步冲突收件箱 —— 列出「被覆盖 / 与云端不一致」记录, 可逐条 / 一键标记已处理。

DAO 层(unresolved_count / has_unresolved / resolve_all)纯本地, 无网络; 对话框用 qapp 冒烟。
"""

from __future__ import annotations

from costflow.db import ConflictLogDAO, open_db


def _append(db, etype, key, **kw):
    ConflictLogDAO(db).append(
        entity_type=etype,
        entity_key=key,
        field_key=kw.get("field_key", ""),
        local_value=kw.get("local_value", "L"),
        remote_value=kw.get("remote_value", "R"),
        payload=kw.get("payload"),
    )


def test_unresolved_count_and_has_unresolved(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = ConflictLogDAO(db)
    assert dao.unresolved_count() == 0
    assert not dao.has_unresolved("cell_state", "1:x")
    _append(db, "cell_state", "1:x")
    assert dao.unresolved_count() == 1
    assert dao.has_unresolved("cell_state", "1:x")
    assert not dao.has_unresolved("cell_state", "2:y")
    db.close()


def test_resolve_all_clears_then_count_zero(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = ConflictLogDAO(db)
    _append(db, "cell_state", "1:x")
    _append(db, "project_profile", "S0001")
    assert dao.unresolved_count() == 2
    n = dao.resolve_all(resolution="acknowledged", resolved_by="tester")
    assert n == 2
    assert dao.unresolved_count() == 0
    # resolved rows no longer block a fresh conflict on the same key.
    assert not dao.has_unresolved("cell_state", "1:x")
    db.close()


def test_inbox_dialog_renders_and_resolves(qapp, tmp_path):
    from costflow.views.conflict_inbox_dialog import (
        ConflictInboxDialog,
        unresolved_conflict_count,
    )

    db = open_db(str(tmp_path / "t.db"))
    _append(
        db,
        "cell_state",
        "42:amount",
        field_key="amount",
        local_value="100",
        remote_value="200",
        payload={"note": "本地保留了你的修改; 云端有一条更新的修改未被采用。"},
    )
    _append(db, "project_profile", "S0001", local_value="(本地待同步修改)")
    assert unresolved_conflict_count(db) == 2

    dlg = ConflictInboxDialog(db, resolved_by="justin")
    try:
        assert dlg.table.rowCount() == 2
        # 位置列把 entity_type 映射成中文。
        locations = {dlg.table.item(r, 1).text() for r in range(2)}
        assert any("单元格" in loc for loc in locations)
        assert any("项目信息" in loc for loc in locations)
        # 全部标记已处理 → 计数归零、表清空。
        dlg._dao.resolve_all(resolution="acknowledged", resolved_by="justin")
        dlg.refresh()
        assert dlg.table.rowCount() == 0
        assert unresolved_conflict_count(db) == 0
    finally:
        dlg.close()
    db.close()
