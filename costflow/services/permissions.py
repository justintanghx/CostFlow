"""Local Supabase Auth and permission abstractions for the UI redesign."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from typing import Any, Mapping

from ..db import AuditLogDAO, Database, SyncQueueDAO
from ..master_data_sync import LOCAL_ORG_ID

ROLE_SUPER_ADMIN = "super_admin"
ROLE_ADMIN = "admin"
ROLE_SPECIAL_EDITOR = "special_editor"
ROLE_EDITOR = "editor"
ROLE_GUEST = "guest"

#: 权限重做(owner 2026-06-16): UI 只给管理员 3 个角色可选(超管/编辑/访客)。admin/special_editor
#: 是历史遗留(引擎仍认, 不破老测), 新分配不再用; 见 plans 权限重做 + memory costflow-permission-redo。
SURFACE_ROLES = (ROLE_SUPER_ADMIN, ROLE_EDITOR, ROLE_GUEST)
ROLE_LABELS_ZH = {
    ROLE_SUPER_ADMIN: "超级管理员",
    ROLE_EDITOR: "编辑者",
    ROLE_GUEST: "访客",
    ROLE_ADMIN: "管理员(旧)",
    ROLE_SPECIAL_EDITOR: "特殊编辑(旧)",
}

STATUS_PENDING = "pending"
STATUS_ACTIVE = "active"
STATUS_DISABLED = "disabled"

ACTION_VIEW = "view"
ACTION_EDIT_BUSINESS = "edit_business_data"
ACTION_MANAGE_USERS = "manage_users"
ACTION_MANAGE_PERMISSIONS = "manage_permissions"
ACTION_MANAGE_SYSTEM_CONFIG = "manage_system_config"
ACTION_REMOVE_SUPER_ADMIN = "remove_super_admin"
ACTION_IMPORT_BUDGET = "import_budget"
ACTION_EDIT_CONTRACTS = "edit_contracts"
ACTION_GENERATE_REPORTS = "generate_reports"
ACTION_EDIT_MAPPING = "edit_mapping"

#: Phase 5 个性化: 只有这些「业务操作」可被 ``cloud_permission_rules`` 的 per-user 规则覆盖
#: (allow 越权授予 / deny 单独禁用)。用户/权限/系统管理等敏感操作**绝不可经规则授予**——它们
#: 始终只看基础角色(否则一条 allow 规则就能让访客管用户, 危险)。owner 决策: 3 基础角色 + 业务操作可个性化。
RULE_OVERRIDABLE_ACTIONS = frozenset(
    {
        ACTION_VIEW,
        ACTION_EDIT_BUSINESS,
        ACTION_IMPORT_BUDGET,
        ACTION_EDIT_CONTRACTS,
        ACTION_GENERATE_REPORTS,
        ACTION_EDIT_MAPPING,
    }
)


@dataclass(frozen=True)
class UserContext:
    user_id: str
    status: str
    roles: frozenset[str]

    @property
    def is_active(self) -> bool:
        return self.status == STATUS_ACTIVE


@dataclass(frozen=True)
class ProjectPermission:
    user_id: str
    project_id: str
    can_view: bool = False
    can_edit_profile: bool = False
    can_edit_mapping: bool = False
    can_import_budget: bool = False
    can_edit_contracts: bool = False
    can_generate_reports: bool = False


@dataclass(frozen=True)
class PermissionDecision:
    allowed: bool
    reason: str
    action: str
    user_id: str
    scope: Mapping[str, Any]


class PermissionService:
    """Permission-aware action service backed by local cloud mirror tables."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id
        self.audit = AuditLogDAO(db)
        self.sync_queue = SyncQueueDAO(db)

    def submit_account_request(
        self,
        *,
        email: str,
        display_name: str,
        user_id: str | None = None,
    ) -> str:
        request_id = str(uuid.uuid4())
        user_id = user_id or request_id
        now = str(time.time())
        raw_json = json.dumps({"user_id": user_id}, ensure_ascii=False, sort_keys=True)
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO cloud_profiles(
                    user_id, org_id, display_name, email, status,
                    created_at, updated_at, raw_json
                ) VALUES(?,?,?,?,?,?,?,?)
                """,
                (user_id, self.org_id, display_name, email, STATUS_PENDING, now, now, raw_json),
            )
            conn.execute(
                """
                INSERT INTO cloud_account_requests(
                    id, org_id, display_name, email, status, requested_at,
                    created_at, updated_at, raw_json
                ) VALUES(?,?,?,?,?,?,?,?,?)
                """,
                (
                    request_id,
                    self.org_id,
                    display_name,
                    email,
                    STATUS_PENDING,
                    now,
                    now,
                    now,
                    raw_json,
                ),
            )
        self.audit.append(
            entity_type="account_request",
            entity_key=request_id,
            action="submit",
            created_by=user_id,
            source_window="permissions",
            payload={"email": email, "user_id": user_id},
        )
        self.sync_queue.enqueue(
            entity_type="account_request",
            entity_key=request_id,
            action="upsert",
            payload={"org_id": self.org_id, "user_id": user_id, "status": STATUS_PENDING},
        )
        return request_id

    def approve_account_request(
        self,
        request_id: str,
        *,
        approved_by: str,
        roles: set[str] | None = None,
    ) -> str:
        request = self.db.fetchone(
            """
            SELECT * FROM cloud_account_requests
            WHERE org_id=? AND id=? AND is_deleted=0
            """,
            (self.org_id, request_id),
        )
        if not request:
            raise ValueError(f"Unknown account request: {request_id}")
        raw = _loads(request["raw_json"])
        user_id = str(raw.get("user_id") or request_id)
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE cloud_account_requests SET
                    status=?, approved_by=?, approved_at=?, updated_at=?, revision=revision+1
                WHERE org_id=? AND id=?
                """,
                (STATUS_ACTIVE, approved_by, now, now, self.org_id, request_id),
            )
            conn.execute(
                """
                UPDATE cloud_profiles SET
                    status=?, approved_by=?, approved_at=?, updated_at=?, revision=revision+1
                WHERE org_id=? AND user_id=?
                """,
                (STATUS_ACTIVE, approved_by, now, now, self.org_id, user_id),
            )
        if roles:
            self.set_roles(user_id, roles, updated_by=approved_by)
        self.audit.append(
            entity_type="account_request",
            entity_key=request_id,
            action="approve",
            created_by=approved_by,
            source_window="permissions",
            payload={"user_id": user_id, "roles": sorted(roles or ())},
        )
        return user_id

    def set_roles(self, user_id: str, roles: set[str], *, updated_by: str = "local") -> None:
        invalid = set(roles) - {
            ROLE_SUPER_ADMIN,
            ROLE_ADMIN,
            ROLE_SPECIAL_EDITOR,
            ROLE_EDITOR,
            ROLE_GUEST,
        }
        if invalid:
            raise ValueError(f"Unsupported roles: {', '.join(sorted(invalid))}")
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_user_roles SET is_deleted=1, deleted_at=?, updated_at=? "
                "WHERE org_id=? AND user_id=?",
                (now, now, self.org_id, user_id),
            )
            for role in roles:
                conn.execute(
                    """
                    INSERT INTO cloud_user_roles(
                        user_id, org_id, role, created_at, updated_at, is_deleted, deleted_at
                    ) VALUES(?,?,?,?,?,0,NULL)
                    ON CONFLICT(user_id, org_id, role) DO UPDATE SET
                        updated_at=excluded.updated_at,
                        is_deleted=0,
                        deleted_at=NULL,
                        revision=cloud_user_roles.revision+1
                    """,
                    (user_id, self.org_id, role, now, now),
                )
        self.audit.append(
            entity_type="user_role",
            entity_key=user_id,
            action="set_roles",
            field_key="role",
            new_value=",".join(sorted(roles)),
            created_by=updated_by,
            source_window="permissions",
        )

    def set_project_permission(
        self,
        permission: ProjectPermission,
        *,
        updated_by: str = "local",
    ) -> None:
        now = str(time.time())
        self.db.execute(
            """
            INSERT INTO cloud_user_project_permissions(
                user_id, org_id, project_id, can_view, can_edit_profile,
                can_edit_mapping, can_import_budget, can_edit_contracts,
                can_generate_reports, created_at, updated_at, is_deleted, deleted_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,NULL)
            ON CONFLICT(user_id, org_id, project_id) DO UPDATE SET
                can_view=excluded.can_view,
                can_edit_profile=excluded.can_edit_profile,
                can_edit_mapping=excluded.can_edit_mapping,
                can_import_budget=excluded.can_import_budget,
                can_edit_contracts=excluded.can_edit_contracts,
                can_generate_reports=excluded.can_generate_reports,
                updated_at=excluded.updated_at,
                is_deleted=0,
                deleted_at=NULL,
                revision=cloud_user_project_permissions.revision+1
            """,
            (
                permission.user_id,
                self.org_id,
                permission.project_id,
                int(permission.can_view),
                int(permission.can_edit_profile),
                int(permission.can_edit_mapping),
                int(permission.can_import_budget),
                int(permission.can_edit_contracts),
                int(permission.can_generate_reports),
                now,
                now,
                0,
            ),
        )
        self.audit.append(
            entity_type="user_project_permission",
            entity_key=f"{permission.user_id}:{permission.project_id}",
            action="upsert",
            created_by=updated_by,
            source_window="permissions",
        )

    def user_context(self, user_id: str) -> UserContext:
        profile = self.db.fetchone(
            """
            SELECT status FROM cloud_profiles
            WHERE org_id=? AND user_id=? AND is_deleted=0
            """,
            (self.org_id, user_id),
        )
        if not profile and user_id == "local":
            return UserContext(
                user_id=user_id,
                status=STATUS_ACTIVE,
                roles=frozenset({ROLE_SUPER_ADMIN}),
            )
        status = str(profile["status"] if profile else STATUS_PENDING)
        roles = {
            str(row["role"])
            for row in self.db.fetchall(
                """
                SELECT role FROM cloud_user_roles
                WHERE org_id=? AND user_id=? AND is_deleted=0
                """,
                (self.org_id, user_id),
            )
        }
        return UserContext(user_id=user_id, status=status, roles=frozenset(roles))

    def check(
        self,
        user_id: str,
        action: str,
        *,
        scope: Mapping[str, Any] | None = None,
    ) -> PermissionDecision:
        scope = scope or {}
        user = self.user_context(user_id)
        if not user.is_active:
            return self._deny(user, action, scope, f"user status is {user.status}")
        if ROLE_SUPER_ADMIN in user.roles:
            return self._allow(user, action, scope, "super_admin has all permissions")
        # Phase 5 个性化 per-user 规则层(仅作用于业务操作): 显式 deny 一票否决; 显式 allow 可越过
        # 基础角色授权。无规则(默认)→ 完全回落到下面的基础角色矩阵, 行为与历史一致(守 test_redesign)。
        if action in RULE_OVERRIDABLE_ACTIONS:
            rule = self._rule_effect(user.user_id, action, scope)
            if rule == "deny":
                return self._deny(user, action, scope, "个性化权限规则: 已禁用该操作")
            base = self._role_decision(user, action, scope)
            if base.allowed or rule != "allow":
                return base
            return self._allow(user, action, scope, "个性化权限规则: 已单独授权该操作")
        return self._role_decision(user, action, scope)

    def _role_decision(
        self,
        user: UserContext,
        action: str,
        scope: Mapping[str, Any],
    ) -> PermissionDecision:
        """基础角色矩阵判定(不含 super_admin 直通 / 不含个性化规则层)。"""
        if action in {ACTION_REMOVE_SUPER_ADMIN, ACTION_MANAGE_SYSTEM_CONFIG}:
            return self._deny(user, action, scope, "only super_admin may perform this action")
        if ROLE_ADMIN in user.roles:
            if action in {
                ACTION_VIEW,
                ACTION_EDIT_BUSINESS,
                ACTION_MANAGE_USERS,
                ACTION_MANAGE_PERMISSIONS,
                ACTION_IMPORT_BUDGET,
                ACTION_EDIT_CONTRACTS,
                ACTION_GENERATE_REPORTS,
                ACTION_EDIT_MAPPING,
            }:
                return self._allow(user, action, scope, "admin operational permission")
        if ROLE_SPECIAL_EDITOR in user.roles:
            if action in {
                ACTION_VIEW,
                ACTION_EDIT_BUSINESS,
                ACTION_IMPORT_BUDGET,
                ACTION_EDIT_CONTRACTS,
                ACTION_GENERATE_REPORTS,
                ACTION_EDIT_MAPPING,
            }:
                return self._allow(user, action, scope, "special_editor business permission")
            return self._deny(user, action, scope, "special_editor cannot manage users or settings")
        project_id = str(scope.get("project_id") or "")
        if ROLE_EDITOR in user.roles:
            return self._check_project_permission(user, action, scope, project_id)
        if ROLE_GUEST in user.roles:
            if action == ACTION_VIEW and self._project_flag(user.user_id, project_id, "can_view"):
                return self._allow(user, action, scope, "guest approved read-only scope")
            return self._deny(user, action, scope, "guest is read-only after approval")
        return self._deny(user, action, scope, "no role grants this action")

    def _rule_effect(
        self, user_id: str, action: str, scope: Mapping[str, Any]
    ) -> str | None:
        """该用户对该 action 的个性化规则效果: ``'deny'`` / ``'allow'`` / ``None``(无规则)。

        适用规则 = 全局规则, 或 (项目级规则且 ``scope.project_id`` 匹配), 或 (项目类型级规则且
        ``scope.project_type`` 匹配, 权限重做新增——按项目类型授/禁)。deny 优先于 allow。"""
        project_id = str(scope.get("project_id") or "")
        project_type = str(scope.get("project_type") or "")
        rows = self.db.fetchall(
            """
            SELECT scope_type, scope_value, effect FROM cloud_permission_rules
            WHERE org_id=? AND subject_type='user' AND subject_id=? AND action=? AND is_deleted=0
            """,
            (self.org_id, user_id, action),
        )
        effects: list[str] = []
        for r in rows:
            st = str(r["scope_type"] or "global")
            sv = str(r["scope_value"] or "")
            if (
                st == "global"
                or (st == "project" and project_id and sv == project_id)
                or (st == "project_type" and project_type and sv == project_type)
            ):
                effects.append(str(r["effect"] or "allow"))
        if not effects:
            return None
        return "deny" if "deny" in effects else "allow"

    # ---- Phase 5 个性化权限规则 (cloud_permission_rules) ----
    def set_permission_rule(
        self,
        *,
        subject_id: str,
        action: str,
        effect: str = "allow",
        scope_type: str = "global",
        scope_value: str = "",
        subject_type: str = "user",
        updated_by: str = "local",
    ) -> str:
        """新增/更新一条个性化权限规则(按 主体×范围×操作 唯一: 已存在则原地改 effect, 否则新建)。

        ``effect`` ∈ {allow, deny}。返回规则 id。写本地 + 入队同步(别机也照此判权)。"""
        if effect not in ("allow", "deny"):
            raise ValueError(f"effect must be allow/deny, got {effect!r}")
        now = str(time.time())
        existing = self.db.fetchone(
            """
            SELECT id FROM cloud_permission_rules
            WHERE org_id=? AND subject_type=? AND subject_id=? AND scope_type=?
              AND COALESCE(scope_value,'')=? AND action=? AND is_deleted=0
            """,
            (self.org_id, subject_type, subject_id, scope_type, scope_value, action),
        )
        rid = str(existing["id"]) if existing else str(uuid.uuid4())
        if existing:
            self.db.execute(
                "UPDATE cloud_permission_rules SET effect=?, updated_at=?, revision=revision+1, "
                "is_deleted=0, deleted_at=NULL WHERE org_id=? AND id=?",
                (effect, now, self.org_id, rid),
            )
        else:
            self.db.execute(
                """
                INSERT INTO cloud_permission_rules(
                    id, org_id, subject_type, subject_id, scope_type, scope_value,
                    action, effect, created_at, updated_at, revision, is_deleted, deleted_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,1,0,NULL)
                """,
                (
                    rid,
                    self.org_id,
                    subject_type,
                    subject_id,
                    scope_type,
                    scope_value,
                    action,
                    effect,
                    now,
                    now,
                ),
            )
        self.audit.append(
            entity_type="permission_rule",
            entity_key=rid,
            action="set",
            field_key=action,
            new_value=effect,
            created_by=updated_by,
            source_window="permissions",
        )
        self.sync_queue.enqueue(
            entity_type="permission_rule",
            entity_key=rid,
            action="upsert",
            payload={"org_id": self.org_id, "id": rid},
        )
        return rid

    def clear_permission_rule(
        self,
        *,
        subject_id: str,
        action: str,
        scope_type: str = "global",
        scope_value: str = "",
        subject_type: str = "user",
        updated_by: str = "local",
    ) -> None:
        """软删一条个性化规则(该用户该操作恢复为基础角色判定)。"""
        now = str(time.time())
        row = self.db.fetchone(
            """
            SELECT id FROM cloud_permission_rules
            WHERE org_id=? AND subject_type=? AND subject_id=? AND scope_type=?
              AND COALESCE(scope_value,'')=? AND action=? AND is_deleted=0
            """,
            (self.org_id, subject_type, subject_id, scope_type, scope_value, action),
        )
        if not row:
            return
        rid = str(row["id"])
        self.db.execute(
            "UPDATE cloud_permission_rules SET is_deleted=1, deleted_at=?, updated_at=?, "
            "revision=revision+1 WHERE org_id=? AND id=?",
            (now, now, self.org_id, rid),
        )
        self.audit.append(
            entity_type="permission_rule",
            entity_key=rid,
            action="clear",
            field_key=action,
            created_by=updated_by,
            source_window="permissions",
        )
        self.sync_queue.enqueue(
            entity_type="permission_rule",
            entity_key=rid,
            action="delete",
            payload={"org_id": self.org_id, "id": rid},
        )

    def list_permission_rules(
        self, subject_id: str, *, subject_type: str = "user"
    ) -> list[dict[str, str]]:
        """列某用户当前生效的个性化规则(供配权 UI 显示当前覆盖项)。"""
        return [
            {
                "action": str(r["action"]),
                "effect": str(r["effect"] or "allow"),
                "scope_type": str(r["scope_type"] or "global"),
                "scope_value": str(r["scope_value"] or ""),
            }
            for r in self.db.fetchall(
                """
                SELECT action, effect, scope_type, scope_value FROM cloud_permission_rules
                WHERE org_id=? AND subject_type=? AND subject_id=? AND is_deleted=0
                ORDER BY action
                """,
                (self.org_id, subject_type, subject_id),
            )
        ]

    def _check_project_permission(
        self,
        user: UserContext,
        action: str,
        scope: Mapping[str, Any],
        project_id: str,
    ) -> PermissionDecision:
        if not project_id:
            return self._deny(user, action, scope, "editor action requires project scope")
        flag_by_action = {
            ACTION_VIEW: "can_view",
            ACTION_EDIT_BUSINESS: "can_edit_profile",
            ACTION_EDIT_MAPPING: "can_edit_mapping",
            ACTION_IMPORT_BUDGET: "can_import_budget",
            ACTION_EDIT_CONTRACTS: "can_edit_contracts",
            ACTION_GENERATE_REPORTS: "can_generate_reports",
        }
        flag = flag_by_action.get(action)
        if flag and self._project_flag(user.user_id, project_id, flag):
            return self._allow(user, action, scope, f"editor has {flag} on {project_id}")
        return self._deny(user, action, scope, f"editor lacks {action} on {project_id}")

    def _project_flag(self, user_id: str, project_id: str, flag: str) -> bool:
        if not project_id:
            return False
        row = self.db.fetchone(
            f"""
            SELECT {flag} AS allowed FROM cloud_user_project_permissions
            WHERE org_id=? AND user_id=? AND project_id=? AND is_deleted=0
            """,
            (self.org_id, user_id, project_id),
        )
        return bool(row and row["allowed"])

    @staticmethod
    def _allow(
        user: UserContext, action: str, scope: Mapping[str, Any], reason: str
    ) -> PermissionDecision:
        return PermissionDecision(True, reason, action, user.user_id, dict(scope))

    @staticmethod
    def _deny(
        user: UserContext, action: str, scope: Mapping[str, Any], reason: str
    ) -> PermissionDecision:
        return PermissionDecision(False, reason, action, user.user_id, dict(scope))


def distinct_project_types(db: Database, *, org_id: str = LOCAL_ORG_ID) -> list[str]:
    """当前数据里出现过的「项目类型」去重列表(权限重做: 给配权界面动态填类型下拉)。

    **动态读取**(owner 要求: 类型以后会不断变化, 绝不写死)——直接 SELECT DISTINCT
    ``cloud_project_profile.project_type``, 排除空与软删。新增类型自动出现, 无需改代码。"""
    rows = db.fetchall(
        "SELECT DISTINCT project_type FROM cloud_project_profile "
        "WHERE org_id=? AND COALESCE(is_deleted,0)=0 AND COALESCE(project_type,'')<>'' "
        "ORDER BY project_type",
        (org_id,),
    )
    return [str(r["project_type"]) for r in rows]


def _loads(payload: Any) -> dict[str, Any]:
    try:
        return json.loads(payload or "{}")
    except json.JSONDecodeError:
        return {}
