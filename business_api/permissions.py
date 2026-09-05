"""Server-side business permission checks for the Phase 9 cloud API."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from costflow.services.permission_contract import (
    ACTION_EDIT_BUSINESS,
    ACTION_EDIT_CONTRACTS,
    ACTION_EDIT_FLOW_AMOUNT,
    ACTION_EDIT_MAPPING,
    ACTION_EDIT_SCOPE,
    ACTION_GENERATE_REPORTS,
    ACTION_IMPORT_BUDGET,
    ACTION_IMPORT_CONTRACT_LEDGER,
    ACTION_IMPORT_COST_CODE_DICT,
    ACTION_IMPORT_OFF_PROCESS_COST,
    ACTION_IMPORT_PROJECT_AREA,
    ACTION_IMPORT_PROJECT_MASTER,
    ACTION_IMPORT_SOURCE_DATA,
    ACTION_IMPORT_VENDOR_MASTER,
    ACTION_IMPORT_WORKER_ROSTER,
    ADMIN_ROLES,
    EDITOR_ROLES,
    IMPORT_ACTIONS,
    ROLE_ADMIN,
    ROLE_EDITOR,
    ROLE_GUEST,
    ROLE_SPECIAL_EDITOR,
    ROLE_SUPER_ADMIN,
    RULE_OVERRIDABLE_ACTIONS,
    SCOPED_EDIT_ACTIONS,
)

from .models import UserContext

__all__ = [
    "ACTION_EDIT_BUSINESS",
    "ACTION_EDIT_FLOW_AMOUNT",
    "ACTION_EDIT_CONTRACTS",
    "ACTION_EDIT_MAPPING",
    "ACTION_EDIT_SCOPE",
    "ACTION_GENERATE_REPORTS",
    "ACTION_IMPORT_BUDGET",
    "ACTION_IMPORT_CONTRACT_LEDGER",
    "ACTION_IMPORT_COST_CODE_DICT",
    "ACTION_IMPORT_OFF_PROCESS_COST",
    "ACTION_IMPORT_PROJECT_AREA",
    "ACTION_IMPORT_PROJECT_MASTER",
    "ACTION_IMPORT_SOURCE_DATA",
    "ACTION_IMPORT_VENDOR_MASTER",
    "ACTION_IMPORT_WORKER_ROSTER",
    "ADMIN_ROLES",
    "EDITOR_ROLES",
    "IMPORT_ACTIONS",
    "PermissionDecision",
    "PermissionRule",
    "PermissionRuleRepository",
    "ROLE_ADMIN",
    "ROLE_EDITOR",
    "ROLE_GUEST",
    "ROLE_SPECIAL_EDITOR",
    "ROLE_SUPER_ADMIN",
    "RULE_OVERRIDABLE_ACTIONS",
    "SCOPED_EDIT_ACTIONS",
    "check_business_permission",
    "mutation_action",
]


@dataclass(frozen=True)
class PermissionRule:
    action: str
    effect: str
    scope_type: str = "global"
    scope_value: str = ""


@dataclass(frozen=True)
class PermissionDecision:
    allowed: bool
    reason: str


class PermissionRuleRepository(Protocol):
    async def permission_rules(self, *, user_id: str, action: str) -> list[PermissionRule]:
        """Return active user permission rules for an action."""

    async def project_type(self, *, project_id: str) -> str:
        """Return the project type for a project id, or an empty string."""

    async def project_cost_owner(self, *, project_id: str) -> str:
        """Return the cost owner for a project id, or an empty string."""


def mutation_action(operation: str, entity_type: str) -> str:
    clean_operation = str(operation or "").strip()
    clean_entity = str(entity_type or "").strip()
    if clean_entity in {
        "contract_row_override",
        "contract_vendor_resolution_override",
    }:
        return ACTION_EDIT_CONTRACTS
    if clean_entity == "project_budget_version" and clean_operation == "upsert":
        return ACTION_IMPORT_BUDGET
    if clean_entity == "project_master":
        return ACTION_EDIT_MAPPING
    if clean_entity == "vendor_master":
        return ACTION_EDIT_MAPPING
    if clean_entity == "project_mapping":
        return ACTION_EDIT_MAPPING
    if clean_entity in {"off_process_cost", "financial_ledger"}:
        return ACTION_IMPORT_OFF_PROCESS_COST
    if clean_entity == "flow_amount_override":
        return ACTION_EDIT_FLOW_AMOUNT
    return ACTION_EDIT_BUSINESS


async def check_business_permission(
    repository: PermissionRuleRepository,
    user: UserContext,
    *,
    action: str,
    project_ids: list[str] | tuple[str, ...] = (),
) -> PermissionDecision:
    role = str(user.role or "").strip()
    clean_action = str(action or "").strip()
    clean_project_ids = [str(pid or "").strip() for pid in project_ids if str(pid or "").strip()]
    if role == ROLE_SUPER_ADMIN:
        return PermissionDecision(True, "super_admin has all permissions")
    if clean_action in RULE_OVERRIDABLE_ACTIONS:
        rule = await _rule_effect(repository, user.user_id, clean_action, clean_project_ids)
        if rule == "deny":
            return PermissionDecision(False, "permission rule denies this action")
        base = await _role_decision(
            repository,
            user,
            action=clean_action,
            project_ids=clean_project_ids,
        )
        if base.allowed or rule != "allow":
            return base
        return PermissionDecision(True, "permission rule explicitly allows this action")
    return await _role_decision(repository, user, action=clean_action, project_ids=clean_project_ids)


async def _role_decision(
    repository: PermissionRuleRepository,
    user: UserContext,
    *,
    action: str,
    project_ids: list[str],
) -> PermissionDecision:
    role = str(user.role or "").strip()
    if role == ROLE_ADMIN:
        if action in {
            ACTION_EDIT_BUSINESS,
            ACTION_EDIT_FLOW_AMOUNT,
            ACTION_EDIT_CONTRACTS,
            ACTION_GENERATE_REPORTS,
            ACTION_EDIT_MAPPING,
        } or action in IMPORT_ACTIONS:
            return PermissionDecision(True, "admin operational permission")
    if role in EDITOR_ROLES:
        if action in IMPORT_ACTIONS or action == ACTION_GENERATE_REPORTS:
            return PermissionDecision(True, "editor default import/report permission")
        if action in SCOPED_EDIT_ACTIONS:
            return await _editor_scope_decision(repository, user, action=action, project_ids=project_ids)
        return PermissionDecision(False, "editor cannot perform management actions")
    if role == ROLE_GUEST:
        return PermissionDecision(False, "guest is read-only")
    return PermissionDecision(False, "no role grants this action")


async def _editor_scope_decision(
    repository: PermissionRuleRepository,
    user: UserContext,
    *,
    action: str,
    project_ids: list[str],
) -> PermissionDecision:
    del action
    rows = await repository.permission_rules(user_id=user.user_id, action=ACTION_EDIT_SCOPE)
    allows = [row for row in rows if row.effect == "allow"]
    if not allows:
        return PermissionDecision(True, "editor default full edit scope")
    allowed_projects = {row.scope_value for row in allows if row.scope_type == "project" and row.scope_value}
    allowed_types = {row.scope_value for row in allows if row.scope_type == "project_type" and row.scope_value}
    allowed_owners = {row.scope_value for row in allows if row.scope_type == "cost_owner" and row.scope_value}
    if not project_ids:
        return PermissionDecision(True, "global edit has no project scope")
    for project_id in project_ids:
        if project_id in allowed_projects:
            continue
        project_type = await repository.project_type(project_id=project_id)
        if project_type and project_type in allowed_types:
            continue
        cost_owner = await repository.project_cost_owner(project_id=project_id)
        if cost_owner and cost_owner in allowed_owners:
            continue
        return PermissionDecision(False, "project is outside the editor edit scope")
    return PermissionDecision(True, "project is inside the editor edit scope")


async def _rule_effect(
    repository: PermissionRuleRepository,
    user_id: str,
    action: str,
    project_ids: list[str],
) -> str | None:
    rows = await repository.permission_rules(user_id=user_id, action=action)
    effects: list[str] = []
    project_types: dict[str, str] = {}
    project_cost_owners: dict[str, str] = {}
    for row in rows:
        if row.scope_type == "global":
            effects.append(row.effect)
            continue
        if row.scope_type == "project" and row.scope_value in project_ids:
            effects.append(row.effect)
            continue
        if row.scope_type == "project_type":
            for project_id in project_ids:
                if project_id not in project_types:
                    project_types[project_id] = await repository.project_type(project_id=project_id)
                if project_types[project_id] == row.scope_value:
                    effects.append(row.effect)
                    break
        if row.scope_type == "cost_owner":
            for project_id in project_ids:
                if project_id not in project_cost_owners:
                    project_cost_owners[project_id] = await repository.project_cost_owner(
                        project_id=project_id
                    )
                if project_cost_owners[project_id] == row.scope_value:
                    effects.append(row.effect)
                    break
    if not effects:
        return None
    return "deny" if "deny" in effects else "allow"
