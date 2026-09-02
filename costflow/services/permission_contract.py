"""Cloud-safe CostFlow role and operation identifiers.

This module contains no database, queue, fallback, or local-authority code.  It
is the only permission vocabulary imported by the shipping desktop.  Legacy
permission implementations may re-export these names for migration-only tests.
"""

from __future__ import annotations

ROLE_SUPER_ADMIN = "super_admin"
ROLE_ADMIN = "admin"
ROLE_SPECIAL_EDITOR = "special_editor"
ROLE_EDITOR = "editor"
ROLE_GUEST = "guest"

SURFACE_ROLES = (ROLE_SUPER_ADMIN, ROLE_EDITOR, ROLE_GUEST)
ROLE_LABELS_ZH = {
    ROLE_SUPER_ADMIN: "超级管理员",
    ROLE_EDITOR: "编辑者",
    ROLE_GUEST: "访客",
    ROLE_ADMIN: "管理员(旧)",
    ROLE_SPECIAL_EDITOR: "特殊编辑(旧)",
}

ACTION_VIEW = "view"
ACTION_EDIT_BUSINESS = "edit_business_data"
ACTION_EDIT_FLOW_AMOUNT = "edit_flow_amount"
ACTION_MANAGE_USERS = "manage_users"
ACTION_MANAGE_PERMISSIONS = "manage_permissions"
ACTION_MANAGE_SYSTEM_CONFIG = "manage_system_config"
ACTION_REMOVE_SUPER_ADMIN = "remove_super_admin"
ACTION_IMPORT_BUDGET = "import_budget"
ACTION_EDIT_CONTRACTS = "edit_contracts"
ACTION_GENERATE_REPORTS = "generate_reports"
ACTION_EDIT_MAPPING = "edit_mapping"
ACTION_IMPORT_COST_CODE_DICT = "import_cost_code_dict"
ACTION_IMPORT_PROJECT_MASTER = "import_project_master"
ACTION_IMPORT_VENDOR_MASTER = "import_vendor_master"
ACTION_IMPORT_PROJECT_AREA = "import_project_area"
ACTION_IMPORT_CONTRACT_LEDGER = "import_contract_ledger"
ACTION_IMPORT_WORKER_ROSTER = "import_worker_roster"
ACTION_IMPORT_OFF_PROCESS_COST = "import_off_process_cost"
ACTION_IMPORT_SOURCE_DATA = "import_source_data"
ACTION_EDIT_SCOPE = "edit_scope"

IMPORT_ACTIONS = frozenset(
    {
        ACTION_IMPORT_BUDGET,
        ACTION_IMPORT_COST_CODE_DICT,
        ACTION_IMPORT_PROJECT_MASTER,
        ACTION_IMPORT_VENDOR_MASTER,
        ACTION_IMPORT_PROJECT_AREA,
        ACTION_IMPORT_CONTRACT_LEDGER,
        ACTION_IMPORT_WORKER_ROSTER,
        ACTION_IMPORT_OFF_PROCESS_COST,
        ACTION_IMPORT_SOURCE_DATA,
    }
)
EDITOR_ROLES = frozenset({ROLE_EDITOR, ROLE_SPECIAL_EDITOR})
ADMIN_ROLES = frozenset({ROLE_SUPER_ADMIN, ROLE_ADMIN})
SCOPED_EDIT_ACTIONS = frozenset(
    {ACTION_EDIT_BUSINESS, ACTION_EDIT_CONTRACTS, ACTION_EDIT_MAPPING}
)
RULE_OVERRIDABLE_ACTIONS = frozenset(
    {
        ACTION_EDIT_BUSINESS,
        ACTION_EDIT_CONTRACTS,
        ACTION_GENERATE_REPORTS,
        ACTION_EDIT_MAPPING,
        *IMPORT_ACTIONS,
    }
)


def canonical_role(role: str) -> str:
    """Map legacy compatibility aliases onto the three assignable roles."""
    clean = str(role or "").strip()
    if clean == ROLE_ADMIN:
        return ROLE_SUPER_ADMIN
    if clean == ROLE_SPECIAL_EDITOR:
        return ROLE_EDITOR
    return clean
