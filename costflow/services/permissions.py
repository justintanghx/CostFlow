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


def _loads(payload: Any) -> dict[str, Any]:
    try:
        return json.loads(payload or "{}")
    except json.JSONDecodeError:
        return {}
