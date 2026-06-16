"""审计重做 Step1: 主「修改记录」只显数据改动, 权限/角色等管理操作走 kind='admin'(另开页)。"""

from __future__ import annotations

from costflow.db import AuditLogDAO, ChangeLogDAO, open_db


def test_change_log_data_vs_admin_split(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    clog = ChangeLogDAO(db)
    audit = AuditLogDAO(db)
    # 数据改动: 改了某项目的名称。
    clog.log_modify(
        entity_type="project",
        entity_key="P1",
        field_key="name",
        old_value="旧",
        new_value="新",
        project_id="P1",
        created_by="u1",
    )
    # 管理操作: 配了一条权限规则(应进"管理日志", 不进数据修改记录)。
    audit.append(
        entity_type="permission_rule",
        entity_key="r1",
        action="set",
        new_value="deny",
        created_by="u1",
        source_window="permissions",
    )

    data = clog.list_global(kind="data")
    admin = clog.list_global(kind="admin")
    allx = clog.list_global(kind="all")
    assert [r["entity_type"] for r in data] == ["project"]  # 默认/数据视图: 只数据改动
    assert [r["entity_type"] for r in admin] == ["permission_rule"]  # 管理视图: 只管理操作
    assert len(allx) == 2  # all 不过滤
    # 默认就是 data(主修改记录默认干净)。
    assert clog.list_global() == data
    db.close()


def test_change_log_by_project_data_only(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    clog = ChangeLogDAO(db)
    clog.log_modify(
        entity_type="project", entity_key="P1", field_key="name", new_value="x", project_id="P1"
    )
    AuditLogDAO(db).append(
        entity_type="user_role", entity_key="u1", action="set_roles", new_value="editor"
    )
    # user_role 无 project_id → 即便在全局 admin 视图能看到, 按项目 data 视图里不混进来。
    by_proj = clog.list_by_project("P1", kind="data")
    assert [r["entity_type"] for r in by_proj] == ["project"]
    db.close()
