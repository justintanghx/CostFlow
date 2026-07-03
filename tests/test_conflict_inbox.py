"""硬化 B4 同步冲突收件箱 —— 列出「云端显示 / 本地草稿」记录, 可逐条 / 一键处理。

DAO 层(unresolved_count / has_unresolved / resolve_all)纯本地, 无网络; 对话框用 qapp 冒烟。
"""

from __future__ import annotations

from costflow.db import ConflictLogDAO, open_db
from costflow.services.source_change_service import SOURCE_ROW_ENTITY, SOURCE_ROW_TABLE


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


def test_inbox_renders_reimport_conflict(qapp, tmp_path):
    """R2/R3: flow_transaction 重导冲突 → 位置显示「流程·重导」、说明按事实/解释列分语气。"""
    from costflow.views.conflict_inbox_dialog import ConflictInboxDialog

    db = open_db(str(tmp_path / "t.db"))
    _append(
        db,
        "flow_transaction",
        "speed_lark:request:REQ-1",
        field_key="amount",
        local_value="你手改过此流程(拆分行/单元格), 源已变请复核",
        remote_value="金额 1000→1500",
        payload={"reimport_kind": "fact", "changed": {"amount": {"old": 1000, "new": 1500}}},
    )
    _append(
        db,
        "flow_transaction",
        "speed_lark:request:REQ-2",
        field_key="sw_cost_code",
        local_value="你手改的识别值保持不变",
        remote_value="成本码 03-12→05-00",
        payload={
            "reimport_kind": "interp",
            "changed": {"sw_cost_code": {"old": "03-12", "new": "05-00"}},
        },
    )
    dlg = ConflictInboxDialog(db, resolved_by="me")
    try:
        assert dlg.table.rowCount() == 2
        locs = {dlg.table.item(r, 1).text() for r in range(2)}
        assert all("流程·重导" in loc for loc in locs)
        notes = {dlg.table.item(r, 4).text() for r in range(2)}
        assert any("需复核" in n for n in notes)  # fact
        assert any("仅告知" in n for n in notes)  # interp
    finally:
        dlg.close()
    db.close()


def test_inbox_renders_split_conflict_with_business_context(qapp, tmp_path):
    from costflow.views.conflict_inbox_dialog import ConflictInboxDialog

    db = open_db(str(tmp_path / "t.db"))
    db.execute(
        """
        INSERT INTO cloud_project_master(
            org_id, project_id, project_name, updated_at, revision, is_deleted
        ) VALUES(?,?,?,?,?,0)
        """,
        ("local", "S0042", "560 Madrone Ave, Sunnyvale, CA 94085", "1.0", 1),
    )
    _append(
        db,
        "split_row",
        "1377319732579977065-L3-3",
        local_value="(本地手改拆分行·已保存为冲突草稿)",
        remote_value="(云端较新版本·当前已显示)",
        payload={
            "local_row": {
                "row_id": "1377319732579977065-L3-3",
                "recognized_project_id": "S0042",
                "recognized_project_name": "560 Madrone Ave, Sunnyvale, CA 94085",
                "recognized_cost_code": "04-1400 Material",
                "split_amount": 100,
                "split_basis": "old local",
            },
            "server_row": {
                "row_id": "1377319732579977065-L3-3",
                "recognized_project_id": "S0042",
                "recognized_project_name": "560 Madrone Ave, Sunnyvale, CA 94085",
                "recognized_cost_code": "04-1400 Material",
                "split_amount": 200,
                "split_basis": "cloud current",
            },
        },
    )
    dlg = ConflictInboxDialog(db, resolved_by="me")
    try:
        location = dlg.table.item(0, 1).text()
        local_value = dlg.table.item(0, 2).text()
        cloud_value = dlg.table.item(0, 3).text()
        assert "拆分行" in location
        assert "560 Madrone" in location
        assert "04-1400 Material" in location
        assert "金额=100" in local_value
        assert "金额=200" in cloud_value
        assert "1377319732579977065-L3-3" not in location
    finally:
        dlg.close()
    db.close()


def _reimport_conflict(db, rk, field="sw_cost_code", kind="interp"):
    _append(
        db,
        "flow_transaction",
        rk,
        field_key=field,
        payload={"reimport_kind": kind, "changed": {field: {"old": "03", "new": "05"}}},
    )


def test_inbox_adopt_source_clears_override(qapp, tmp_path, monkeypatch):
    """R3 采用源值: 清掉变化列的本地手改 + 标记已处理 + 发 changed_applied 信号。"""
    from costflow.db import CellStateDAO
    from costflow.schema import record_id_for_key
    from costflow.views import conflict_inbox_dialog as cid

    monkeypatch.setattr(cid.QMessageBox, "information", lambda *a, **k: None)
    db = open_db(str(tmp_path / "t.db"))
    rk = "speed_lark:request:REQ-9"
    rid = record_id_for_key(rk)
    CellStateDAO(db).upsert(rid, "sw_cost_code", "07-00-0000", source="user")
    _reimport_conflict(db, rk)

    dlg = cid.ConflictInboxDialog(db, resolved_by="me")
    try:
        assert dlg.btn_adopt.isEnabled() and dlg.btn_keep.isEnabled()  # 有重导冲突 → 可点
        fired = []
        dlg.changed_applied.connect(lambda: fired.append(1))
        dlg.table.selectRow(0)
        dlg._on_adopt_source()
        assert (rid, "sw_cost_code") not in CellStateDAO(db).all_overrides(), "采用源值应清掉覆盖"
        assert ConflictLogDAO(db).unresolved_count() == 0, "应标记已处理"
        assert fired == [1], "数据变了应发 changed_applied 刷新信号"
    finally:
        dlg.close()
    db.close()


def test_inbox_keep_local_keeps_override(qapp, tmp_path, monkeypatch):
    """R3 保持我的: 保留手改、仅标记已处理、不发刷新信号(没动数据)。"""
    from costflow.db import CellStateDAO
    from costflow.schema import record_id_for_key
    from costflow.views import conflict_inbox_dialog as cid

    monkeypatch.setattr(cid.QMessageBox, "information", lambda *a, **k: None)
    db = open_db(str(tmp_path / "t.db"))
    rk = "speed_lark:request:REQ-8"
    rid = record_id_for_key(rk)
    CellStateDAO(db).upsert(rid, "sw_cost_code", "07-00-0000", source="user")
    _reimport_conflict(db, rk)

    dlg = cid.ConflictInboxDialog(db, resolved_by="me")
    try:
        fired = []
        dlg.changed_applied.connect(lambda: fired.append(1))
        dlg.table.selectRow(0)
        dlg._on_keep_local()
        assert (rid, "sw_cost_code") in CellStateDAO(db).all_overrides(), "保持我的应保留覆盖"
        assert ConflictLogDAO(db).unresolved_count() == 0, "应标记已处理"
        assert fired == [], "没动数据不应发刷新信号"
    finally:
        dlg.close()
    db.close()


def test_inbox_adopt_buttons_disabled_without_reimport(qapp, tmp_path):
    """非重导同步冲突 → 采用/保持源值两键禁用(对它们无意义)。"""
    from costflow.views.conflict_inbox_dialog import ConflictInboxDialog

    db = open_db(str(tmp_path / "t.db"))
    _append(db, "cell_state", "1:x")  # 普通同步冲突, 无 reimport_kind
    dlg = ConflictInboxDialog(db, resolved_by="me")
    try:
        assert dlg.table.rowCount() == 1
        assert not dlg.btn_adopt.isEnabled()
        assert not dlg.btn_keep.isEnabled()
        assert dlg.btn_resolve.isEnabled()  # 通用「标记已处理」仍可用
    finally:
        dlg.close()
    db.close()


def test_inbox_force_local_requires_edit_permission(qapp, tmp_path):
    from costflow.views.conflict_inbox_dialog import ConflictInboxDialog

    db = open_db(str(tmp_path / "t.db"))
    _append(db, "cell_state", "1:x")
    dlg = ConflictInboxDialog(db, resolved_by="viewer", can_force_local=False)
    try:
        assert dlg.table.rowCount() == 1
        assert dlg.btn_adopt_cloud.isEnabled()
        assert dlg.btn_copy_local.isEnabled()
        assert not dlg.btn_force_local.isEnabled()
    finally:
        dlg.close()
    db.close()


def test_force_local_source_row_rebases_to_current_cloud_hash(tmp_path, monkeypatch):
    import costflow.services.sync_engine as se
    from costflow.services.conflict_resolution import force_local_over_cloud

    monkeypatch.setitem(
        se.MIRROR_ENTITIES,
        SOURCE_ROW_ENTITY,
        se._Mirror(SOURCE_ROW_TABLE, ("source_key", "record_key")),
    )
    db = open_db(str(tmp_path / "t.db"))
    local_row = {
        "org_id": "local",
        "source_key": "speed_lark",
        "record_key": "lark-1",
        "row_hash": "local-draft-hash",
        "base_row_hash": "old-cloud-hash",
        "payload_json": '{"amount":"150"}',
        "updated_at": "1.0",
        "revision": 2,
        "is_deleted": 0,
    }
    db.execute(
        """
        INSERT INTO cloud_source_rows(
            org_id, source_key, record_key, row_hash, base_row_hash,
            payload_json, updated_at, revision, is_deleted
        ) VALUES(?,?,?,?,?,?,?,?,?)
        """,
        (
            local_row["org_id"],
            local_row["source_key"],
            local_row["record_key"],
            local_row["row_hash"],
            local_row["base_row_hash"],
            local_row["payload_json"],
            local_row["updated_at"],
            local_row["revision"],
            local_row["is_deleted"],
        ),
    )
    _append(
        db,
        SOURCE_ROW_ENTITY,
        "speed_lark:lark-1",
        payload={
            "table": SOURCE_ROW_TABLE,
            "entity_type": SOURCE_ROW_ENTITY,
            "entity_key": "speed_lark:lark-1",
            "local_row": local_row,
            "server_row": {"row_hash": "current-cloud-hash", "revision": 7},
            "server_revision": 7,
        },
    )

    conflict = ConflictLogDAO(db).unresolved()[0]
    assert force_local_over_cloud(db, conflict, resolved_by="me") is True

    row = db.fetchone("SELECT base_row_hash, revision FROM cloud_source_rows")
    assert row["base_row_hash"] == "current-cloud-hash"
    assert int(row["revision"]) == 8
    queued = db.fetchone(
        "SELECT entity_type, entity_key, status FROM sync_queue WHERE entity_type=?",
        (SOURCE_ROW_ENTITY,),
    )
    assert (queued["entity_key"], queued["status"]) == ("speed_lark:lark-1", "pending")
    assert ConflictLogDAO(db).unresolved_count() == 0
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
