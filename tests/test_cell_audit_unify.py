"""审计重做 Step1: 单元格改动并进统一审计账 audit_log(entity_type='cell')。

- 上云后 audit_log 汇总各机对同一格(record_id=确定性哈希, 跨机一致)的改动 → 单元格历史显示**全员**。
- 单元格改动算「数据改动」, 进主「修改记录」(kind='data'); 结构性拆分操作不并入。
"""

from __future__ import annotations

from costflow.db import AuditLogDAO, ChangeLogDAO, open_db


def _cell_payee_rows(db, record_id: str):
    return [r for r in AuditLogDAO(db).for_entity("cell", record_id) if r["field_key"] == "payee"]


def test_cell_history_aggregates_all_users(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    clog = ChangeLogDAO(db)
    # 同一格 (record 7, payee) 被两人先后改: A→B(alice), B→C(bob)。
    clog.log_modify(
        entity_type="cell",
        entity_key="7",
        field_key="payee",
        old_value="A",
        new_value="B",
        created_by="alice",
        project_id="P1",
    )
    clog.log_modify(
        entity_type="cell",
        entity_key="7",
        field_key="payee",
        old_value="B",
        new_value="C",
        created_by="bob",
        project_id="P1",
    )
    # 另一格不能串进来。
    clog.log_modify(
        entity_type="cell",
        entity_key="7",
        field_key="remark",
        old_value="",
        new_value="x",
        created_by="alice",
        project_id="P1",
    )

    rows = _cell_payee_rows(db, "7")
    assert [r["created_by"] for r in rows] == ["alice", "bob"]  # 全员、时序(旧→新)
    assert [r["new_value"] for r in rows] == ["B", "C"]
    assert [r["old_value"] for r in rows] == ["A", "B"]  # 真审计链, 非钉死首值
    # 单元格改动是「数据改动」→ 进主修改记录(kind='data'), 不进管理日志。
    data = clog.list_global(kind="data")
    assert any(r["entity_type"] == "cell" for r in data)
    assert clog.list_by_project("P1", kind="data")  # 按项目也查得到
    db.close()


def test_log_adjustment_mirrors_cell_into_audit_log(main_window):
    """控制器接线: ``_v2_log_adjustment`` 既写 adjustment_log, 也并进 audit_log; 视角/查看器一致。"""
    mw = main_window
    mw._v2_log_adjustment(
        record_id=7,
        row_id="7-L1",
        column_key="payee",
        original_value="A",
        old_value="A",
        new_value="B",
    )
    mw._v2_log_adjustment(
        record_id=7,
        row_id="7-L1",
        column_key="payee",
        original_value="A",
        old_value="B",
        new_value="C",
    )
    clog = ChangeLogDAO(mw._costflow_db)
    cell_rows = [r for r in clog.list_global(kind="data") if r["entity_type"] == "cell"]
    assert len(cell_rows) == 2

    # 查看器按 (record_id, 列) 聚合, 旧→新链, 时序。
    hist = mw._v2_cell_history_rows(7, "payee")
    assert [(h["original_value"], h["new_value"]) for h in hist] == [("A", "B"), ("B", "C")]
    assert hist[0]["user_name"]  # 有用户名(显示名/OS 账户)


def test_structural_split_actions_not_mirrored(main_window):
    """插入 / 收据拆分行有独立 ChangeLogDAO 记账, 不并入单元格审计账(避免噪声)。"""
    mw = main_window
    mw._v2_log_adjustment(
        record_id=9,
        row_id="9",
        column_key="insert_split:9-L2",
        original_value="",
        old_value="",
        new_value="9-L2",
        action="insert_split",
    )
    mw._v2_log_adjustment(
        record_id=9,
        row_id="9-L1",
        column_key="receipt_split",
        original_value="",
        old_value="",
        new_value="3行",
        action="receipt_split",
    )
    clog = ChangeLogDAO(mw._costflow_db)
    assert [r for r in clog.list_global(kind="data") if r["entity_type"] == "cell"] == []


def test_dialog_shows_view_and_readable_field(qapp):
    """可读列(owner): 加「视角」列 + 字段显列中文名 + 类型含「单元格」。"""
    from costflow.services.i18n import t
    from costflow.views.change_log_dialog import _COLUMN_KEYS, ChangeLogDialog, _field_label

    rec = {
        "id": 1,
        "action": "modify",
        "entity_type": "cell",
        "entity_key": "7",
        "field_key": "payee",
        "old_value": "A",
        "new_value": "B",
        "created_by": "张三",
        "source_window": "流程视角",
        "project_id": "P1",
        "project_name": "测试项目",
        "created_at": 0,
        "restored_at": None,
    }
    dlg = ChangeLogDialog([rec])
    headers = [dlg.table.horizontalHeaderItem(c).text() for c in range(dlg.table.columnCount())]
    assert t("dlg.change_log.col.view") in headers
    assert (
        dlg.table.item(0, _COLUMN_KEYS.index("dlg.change_log.col.view")).text()
        == "流程视角"
    )
    assert (
        dlg.table.item(0, _COLUMN_KEYS.index("dlg.change_log.col.field")).text()
        == _field_label("payee")
    )
    assert t("dlg.change_log.entity.cell") in dlg.table.item(
        0, _COLUMN_KEYS.index("dlg.change_log.col.type")
    ).text()


def test_humanize_resolves_uid_to_display_name(main_window):
    """created_by 是用户 UUID → 取 cloud_profiles.display_name(owner 抱怨"显原始UUID")。"""
    mw = main_window
    mw._costflow_db.execute(
        "INSERT OR REPLACE INTO cloud_profiles(user_id, org_id, display_name, status) "
        "VALUES(?,?,?,?)",
        ("uid-123", "local", "李四", "approved"),
    )
    recs = [{"created_by": "uid-123", "project_id": "", "project_name": "", "entity_type": "cell"}]
    out = mw._v2_humanize_change_records(recs)
    assert out[0]["created_by"] == "李四"


def test_row_insert_logged_to_change_log(main_window):
    """新增行(手动插入 / AI 拍照拆分)→ 进统一「修改记录」(split_row·insert), 记当前用户(谁点谁负责)。"""
    mw = main_window
    mw._v2_log_row_insert(record_id=5, row_id="5-L1", kind="拍照拆分行", note="AI 拍照拆成 3 行")
    data = ChangeLogDAO(mw._costflow_db).list_global(kind="data")
    inserts = [r for r in data if r["entity_type"] == "split_row" and r["action"] == "insert"]
    assert len(inserts) == 1
    assert inserts[0]["created_by"]  # 有人名 = 点击者(登录用户/OS 账户)
    assert (inserts[0].get("payload") or {}).get("label") == "拍照拆分行"


def test_cell_history_falls_back_to_legacy_adjustment_log(main_window):
    """Step1 之前的单元格历史只在旧表 adjustment_log → audit_log 无此格时回退取旧表(历史不消失)。"""
    from costflow.db import AdjustmentLogDAO

    mw = main_window
    AdjustmentLogDAO(mw._costflow_db).append(
        record_id=42,
        row_id="42-L1",
        column_key="payee",
        original_value="X",
        old_value="X",
        new_value="Y",
        user_name="老王",
    )
    hist = mw._v2_cell_history_rows(42, "payee")  # audit_log 里没有 record 42 → 回退
    assert len(hist) == 1
    assert hist[0]["new_value"] == "Y"
    assert hist[0]["user_name"] == "老王"


def test_admin_log_separate_page(main_window, monkeypatch):
    """审计重做 Step3: 「管理日志」只显管理操作(kind='admin'), 不混数据改动; 不带恢复。"""
    import costflow.views.change_log_dialog as cld
    from costflow.db import AuditLogDAO, ChangeLogDAO

    mw = main_window
    ChangeLogDAO(mw._costflow_db).log_modify(
        entity_type="cell", entity_key="7", field_key="payee", new_value="B", project_id="P1"
    )
    AuditLogDAO(mw._costflow_db).append(
        entity_type="permission_rule", entity_key="r1", action="set", new_value="deny"
    )
    captured: dict = {}

    class _FakeDlg:
        def __init__(self, records, **kw):
            captured["records"] = list(records)
            captured["title"] = kw.get("title")
            captured["on_restore"] = kw.get("on_restore")

        def exec(self):
            return 0

    monkeypatch.setattr(cld, "ChangeLogDialog", _FakeDlg)
    mw._v2_show_admin_log()
    ents = {r["entity_type"] for r in captured["records"]}
    assert "permission_rule" in ents  # 管理操作进管理日志
    assert "cell" not in ents  # 数据改动不混进来
    from costflow.services.i18n import t

    assert captured["title"] == t("ui.chrome.admin_log")
    assert captured["on_restore"] is None  # 管理操作不是可恢复的数据行


def test_admin_log_blocked_for_non_admin(main_window, monkeypatch):
    """管理日志仅管理员可开(菜单已隐藏, 方法再兜底)。"""
    import costflow.views.change_log_dialog as cld

    mw = main_window
    opened: list = []

    class _FakeDlg:
        def __init__(self, *a, **k):
            opened.append(1)

        def exec(self):
            return 0

    monkeypatch.setattr(cld, "ChangeLogDialog", _FakeDlg)
    monkeypatch.setattr(mw, "_v2_is_admin_user", lambda: False)
    mw._v2_show_admin_log()
    assert opened == []  # 非管理员不打开
