"""Fail-closed signed-process GUI acceptance driver.

This module is imported by the packaged ``CostFlow.exe`` only when the
release-only ``--signed-gui-acceptance`` mode is requested.  The mode never
accepts caller-authored pass/fail fields.  It reopens every hash-bound input,
requires a loopback disposable authority, drives real Qt objects with
``PyQt6.QtTest``, and writes one challenge-bound receipt from the same process
image that hosts the application window.

The Windows Sandbox wrapper remains an independent witness: it verifies
Authenticode, the installed image path/hash, the random challenge, and this
process receipt before it emits the aggregate Phase 8 evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

PLAN_SCHEMA = "costflow.signed_gui_acceptance.plan.v1"
PROCESS_RECEIPT_SCHEMA = "costflow.signed_gui_process_receipt.v1"
CURRENT_PLAN_SCHEMA = "costflow.signed_gui_acceptance.plan.v2"
CURRENT_PROCESS_RECEIPT_SCHEMA = "costflow.signed_gui_process_receipt.v2"
CURRENT_RELEASE_VERSION = "2.4.6"
CANDIDATE_SCHEMA = "costflow.product_candidate_behavior.report.v1"
ENTRY_INVENTORY_SCHEMA = "costflow.product_behavior_entry_inventory.v1"
RUNTIME_MANIFEST_SCHEMA = "costflow.product_behavior_runtime_required.v1"
ACTION_MANIFEST_SCHEMA = "costflow.signed_gui_action_manifest.v1"
RELEASE_VERSION = "2.2.2"
_IMPORT_MODAL_TIMEOUT_SECONDS = 120.0

RELEASE_BINDING_FIELDS = (
    "release_version",
    "commit",
    "tree",
    "source_archive_path",
    "source_archive_sha256",
    "migration_ledger_hash",
    "canonical_snapshot_sha256",
    "fixture_manifest_sha256",
    "runtime_manifest_sha256",
    "oracle_profile_hash",
    "database_fingerprint",
)
INNER_REQUIRED_CATEGORIES = (
    "login",
    "views_14",
    "menus_toolbars_context",
    "search_filter_sort",
    "edit_delete_restore",
    "link_copy",
    "imports_11_export",
    "ramp_forms_2_preview",
    "languages_zh_en",
    "revision_hash_sse",
    "error_dialogs_diagnostics",
)
REQUIRED_VIEWS = frozenset(
    {
        "cost_summary",
        "cost_summary_detail",
        "project_info",
        "cost_code",
        "flow",
        "supplier",
        "metrics",
        "fee_category",
        "cost_code_dict",
        "project_budget",
        "contract_ledger",
        "payment",
        "cost_report",
        "off_process_cost",
    }
)
REQUIRED_IMPORTS = frozenset(
    {
        "source_speed_lark",
        "source_payment_lark",
        "source_ramp",
        "contract_ledger",
        "cost_code_dict",
        "off_process_cost",
        "project_area",
        "project_budget",
        "project_master",
        "vendor_master",
    }
)
RAMP_FORMS = frozenset({"other_ramp", "construction_ramp"})
_IMPORT_UI_TARGETS = {
    "source_speed_lark": {
        "entry_kind": "source_dialog",
        "action_id": "manual_import.source_file",
        "source_key": "speed_lark",
    },
    "source_payment_lark": {
        "entry_kind": "source_dialog",
        "action_id": "manual_import.source_file",
        "source_key": "payment_lark",
    },
    "source_ramp": {
        "entry_kind": "source_dialog",
        "action_id": "manual_import.source_file",
        "source_key": "ramp",
    },
    "contract_ledger": {
        "entry_kind": "master_toolbar",
        "view": "contract_ledger",
    },
    "cost_code_dict": {
        "entry_kind": "master_toolbar",
        "view": "cost_code_dict",
    },
    "off_process_cost": {
        "entry_kind": "master_toolbar",
        "view": "off_process_cost",
    },
    "project_area": {
        "entry_kind": "master_toolbar",
        "view": "project_info",
        "choice_action_id": "project_info.import.area",
    },
    "project_budget": {
        "entry_kind": "budget_widget",
        "view": "project_budget",
        "action_id": "project_budget.import",
    },
    "project_master": {
        "entry_kind": "master_toolbar",
        "view": "project_info",
        "choice_action_id": "project_info.import.project",
    },
    "vendor_master": {
        "entry_kind": "master_toolbar",
        "view": "supplier",
    },

}
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_HEX40 = re.compile(r"^[0-9a-fA-F]{40}$")
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
_ENV_SLOT = re.compile(r"^COSTFLOW_SIGNED_GUI_[A-Z0-9_]+$")
_ACCEPTED_OPERATION_STATUSES = frozenset({"UNCHANGED", "APPROVED_CHANGE", "KNOWN_BUG_FIXED"})
_FORBIDDEN_PLAN_KEYS = frozenset(
    {
        "password",
        "password_value",
        "token",
        "access_token",
        "refresh_token",
        "secret",
        "anon_key",
        "credential_value",
    }
)


class SignedGuiAcceptanceError(RuntimeError):
    """Raised when the signed-process evidence contract cannot be proven."""


@dataclass(frozen=True)
class CredentialReference:
    """A secret lookup reference; never the secret value itself."""

    kind: str
    name: str = ""
    service: str = ""
    account: str = ""


@dataclass(frozen=True)
class SignedGuiPlan:
    path: Path
    sha256: str
    challenge: str
    binding: dict[str, str]
    endpoint: dict[str, str]
    inputs: dict[str, dict[str, Any]]
    import_fixtures: dict[tuple[str, str], dict[str, Any]]
    credential_refs: dict[str, CredentialReference]
    actions: tuple[dict[str, Any], ...]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _json_object(path: Path, *, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SignedGuiAcceptanceError(f"{label}_unreadable") from exc
    if not isinstance(payload, dict):
        raise SignedGuiAcceptanceError(f"{label}_not_object")
    return payload


def _normalized_binding(
    value: Any, *, label: str, release_version: str = RELEASE_VERSION
) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise SignedGuiAcceptanceError(f"{label}_missing")
    binding = {field: str(value.get(field) or "").strip() for field in RELEASE_BINDING_FIELDS}
    binding["commit"] = binding["commit"].lower()
    binding["tree"] = binding["tree"].lower()
    for field in RELEASE_BINDING_FIELDS[4:]:
        binding[field] = binding[field].lower()
    if release_version not in {RELEASE_VERSION, CURRENT_RELEASE_VERSION} or binding["release_version"] != release_version:
        raise SignedGuiAcceptanceError(f"{label}_release_version_invalid")
    if not _HEX40.fullmatch(binding["commit"]):
        raise SignedGuiAcceptanceError(f"{label}_commit_invalid")
    if not _HEX40.fullmatch(binding["tree"]):
        raise SignedGuiAcceptanceError(f"{label}_tree_invalid")
    if not binding["source_archive_path"]:
        raise SignedGuiAcceptanceError(f"{label}_source_archive_path_missing")
    for field in RELEASE_BINDING_FIELDS[4:]:
        if not _HEX64.fullmatch(binding[field]):
            raise SignedGuiAcceptanceError(f"{label}_{field}_invalid")
    return binding


def _validated_descriptor(value: Any, *, label: str) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(value, Mapping):
        raise SignedGuiAcceptanceError(f"{label}_descriptor_missing")
    path = Path(str(value.get("path") or "")).resolve()
    if not path.is_file():
        raise SignedGuiAcceptanceError(f"{label}_file_missing")
    expected_size = value.get("size")
    expected_sha = str(value.get("sha256") or "").strip().lower()
    if (
        not isinstance(expected_size, int)
        or isinstance(expected_size, bool)
        or expected_size < 1
        or not _HEX64.fullmatch(expected_sha)
    ):
        raise SignedGuiAcceptanceError(f"{label}_descriptor_invalid")
    actual_size = path.stat().st_size
    actual_sha = _sha256_file(path)
    if actual_size != expected_size:
        raise SignedGuiAcceptanceError(f"{label}_size_mismatch")
    if actual_sha != expected_sha:
        raise SignedGuiAcceptanceError(f"{label}_sha256_mismatch")
    descriptor = {"path": str(path), "size": actual_size, "sha256": actual_sha}
    return descriptor, _json_object(path, label=label)


def load_current_signed_gui_binding(
    *, signed_build_path: Path, business_scenario_path: Path,
    business_gate_path: Path, expected_source: Mapping[str, str],
) -> dict[str, Any]:
    """Reopen the signed asset set and executed BUSINESS inputs for 2.4.6.

    This validates prerequisites only. The distinct unverified binding artifact
    is never a substitute for an executed BUSINESS scenario and GREEN Gate.
    """
    from business_api.performance_evidence_binding import (
        BusinessPerformanceBindingError,
        load_business_performance_binding,
    )
    from scripts.release_226_tail import _validate_signed_build

    try:
        signed, source, assets, asset_set_sha256 = _validate_signed_build(signed_build_path)
        if dict(expected_source) != {field: source[field] for field in ("commit", "tree")}:
            raise SignedGuiAcceptanceError("current_signed_build_source_mismatch")
        if signed["full_gate"]["status"] != "passed":
            raise SignedGuiAcceptanceError("current_signed_build_full_gate_not_passed")
        formal = load_business_performance_binding(
            business_scenario_path, business_gate_path,
            expected_release_version=CURRENT_RELEASE_VERSION, expected_source=expected_source,
        )
    except (BusinessPerformanceBindingError, ValueError, OSError) as exc:
        if isinstance(exc, SignedGuiAcceptanceError):
            raise
        raise SignedGuiAcceptanceError(f"current_signed_gui_prerequisite_invalid:{exc}") from None
    binding = _normalized_binding(
        formal["binding"], label="current_business_binding", release_version=CURRENT_RELEASE_VERSION
    )
    if any(binding[field] != source[field] for field in source):
        raise SignedGuiAcceptanceError("current_signed_build_business_source_mismatch")
    evidence = formal["business_evidence"]
    inputs = {}
    for label, descriptor in (
        ("signed_build", signed), ("business_scenario", evidence["scenario"]),
        ("business_gate", evidence["gate"]),
    ):
        inputs[label] = {"path": descriptor["path"], "size": descriptor["bytes"], "sha256": descriptor["sha256"]}
    return {
        "binding": binding, "assets": assets, "signed_build": signed,
        "asset_set_sha256": asset_set_sha256, "inputs": inputs,
        "business_evidence": evidence,
    }


def _loopback_url(value: Any, *, label: str) -> str:
    text = str(value or "").strip().rstrip("/")
    parsed = urlsplit(text)
    host = str(parsed.hostname or "").casefold()
    if (
        parsed.scheme not in {"http", "https"}
        or host not in _LOOPBACK_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.port
    ):
        raise SignedGuiAcceptanceError(f"{label}_not_loopback")
    if "api.costflowx.com" in text.casefold() or "tencent" in text.casefold():
        raise SignedGuiAcceptanceError(f"{label}_production_forbidden")
    return text


def _assert_no_inline_secrets(value: Any, *, path: str = "plan") -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            clean_key = str(key).strip().casefold()
            # The three direct keys under ``credential_refs`` are labels for
            # lookup references, not values.  Secret-looking keys anywhere
            # below those reference objects remain forbidden.
            if clean_key in _FORBIDDEN_PLAN_KEYS and path != "plan.credential_refs":
                raise SignedGuiAcceptanceError(f"inline_secret_forbidden:{path}.{key}")
            _assert_no_inline_secrets(nested, path=f"{path}.{key}")
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            _assert_no_inline_secrets(nested, path=f"{path}[{index}]")


def _credential_reference(value: Any, *, label: str) -> CredentialReference:
    if not isinstance(value, Mapping):
        raise SignedGuiAcceptanceError(f"credential_ref_invalid:{label}")
    kind = str(value.get("kind") or "").strip().casefold()
    if kind == "env":
        name = str(value.get("name") or "").strip()
        if set(value) != {"kind", "name"} or not _ENV_SLOT.fullmatch(name):
            raise SignedGuiAcceptanceError(f"credential_env_ref_invalid:{label}")
        return CredentialReference(kind="env", name=name)
    if kind == "dpapi_ref":
        service = str(value.get("service") or "").strip()
        account = str(value.get("account") or "").strip()
        if set(value) != {"kind", "service", "account"} or not service or not account:
            raise SignedGuiAcceptanceError(f"credential_dpapi_ref_invalid:{label}")
        if any(character in service + account for character in ("\r", "\n", "\x00")):
            raise SignedGuiAcceptanceError(f"credential_dpapi_ref_invalid:{label}")
        return CredentialReference(
            kind="dpapi_ref",
            service=service,
            account=account,
        )
    raise SignedGuiAcceptanceError(f"credential_ref_kind_invalid:{label}")


def _runtime_manifest_unsigned(payload: Mapping[str, Any]) -> dict[str, Any]:
    unsigned = dict(payload)
    fingerprint = str(unsigned.pop("content_fingerprint", "") or "").lower()
    if not _HEX64.fullmatch(fingerprint) or fingerprint != _canonical_sha256(unsigned):
        raise SignedGuiAcceptanceError("runtime_manifest_fingerprint_mismatch")
    return unsigned


def _operation_semantic_id(operation: Mapping[str, Any]) -> str:
    operation_id = str(operation.get("operation_id") or "").strip()
    if operation.get("source") == "static_inventory":
        return str(operation.get("inventory_id") or "").strip()
    return operation_id


def build_action_manifest(
    *,
    operation_manifest: Mapping[str, Any],
    candidate_operation_matrix: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Derive the signed-byte high-risk plan from the PRODUCT inventory.

    No translated label or file position is used as an action identity.  Every
    selected row is either a generated typed operation or an explicit
    ``costflow_action_id``/object-name inventory entry.
    """

    raw_operations = operation_manifest.get("operations")
    if not isinstance(raw_operations, list):
        raise SignedGuiAcceptanceError("signed_action_operation_inventory_missing")
    operations = {
        str(row.get("operation_id") or ""): row
        for row in raw_operations
        if isinstance(row, Mapping) and str(row.get("operation_id") or "").strip()
    }
    statuses = {
        str(row.get("operation_id") or ""): str(row.get("status") or "")
        for row in candidate_operation_matrix
        if isinstance(row, Mapping)
    }

    def require_operation(operation_id: str) -> Mapping[str, Any]:
        operation = operations.get(operation_id)
        if operation is None or statuses.get(operation_id) not in _ACCEPTED_OPERATION_STATUSES:
            raise SignedGuiAcceptanceError(f"signed_action_operation_not_green:{operation_id}")
        return operation

    def stable_static(
        *,
        action_id: str = "",
        object_name: str = "",
        path_suffix: str = "",
    ) -> tuple[str, Mapping[str, Any]]:
        matches: list[tuple[str, Mapping[str, Any]]] = []
        for operation_id, operation in operations.items():
            if operation.get("source") != "static_inventory":
                continue
            attributes = operation.get("static_attributes")
            if not isinstance(attributes, Mapping):
                continue
            if action_id and str(attributes.get("action_id") or "") != action_id:
                continue
            if object_name and str(attributes.get("object_name") or "") != object_name:
                continue
            if path_suffix and not str(attributes.get("path") or "").endswith(path_suffix):
                continue
            if statuses.get(operation_id) not in _ACCEPTED_OPERATION_STATUSES:
                continue
            matches.append((operation_id, operation))
        if len(matches) != 1:
            identity = action_id or object_name or path_suffix
            raise SignedGuiAcceptanceError(
                f"signed_action_static_identity_not_unique:{identity}:{len(matches)}"
            )
        return matches[0]

    actions: list[dict[str, Any]] = []

    def add(
        *,
        receipt_id: str,
        category: str,
        operation_id: str,
        target: Mapping[str, Any],
        interaction: Mapping[str, Any],
        variant: str = "",
    ) -> None:
        operation = require_operation(operation_id)
        actions.append(
            {
                "receipt_id": receipt_id,
                "category": category,
                "operation_id": operation_id,
                "semantic_control_id": _operation_semantic_id(operation),
                "target": dict(target),
                "interaction": dict(interaction),
                **({"variant": variant} if variant else {}),
            }
        )

    login_id, _login_operation = stable_static(
        object_name="Primary",
        path_suffix="costflow/views/cloud_login_dialog.py",
    )
    add(
        receipt_id="login-submit",
        category="login",
        operation_id=login_id,
        target={"kind": "login_primary"},
        interaction={"kind": "login_submit"},
    )
    add(
        receipt_id="login-empty-error",
        category="error_dialogs_diagnostics",
        operation_id=login_id,
        target={"kind": "login_primary"},
        interaction={"kind": "empty_credentials_error"},
        variant="empty_credentials",
    )
    for view in sorted(REQUIRED_VIEWS):
        add(
            receipt_id=f"view-{view}",
            category="views_14",
            operation_id=f"view:{view}:enter",
            target={"kind": "view_button", "view": view},
            interaction={"kind": "click"},
        )

    help_id, _ = stable_static(action_id="manual_import.format_help")
    add(
        receipt_id="menu-import-format-help",
        category="menus_toolbars_context",
        operation_id=help_id,
        target={
            "kind": "qt_lookup",
            "qtype": "QAction",
            "property": "costflow_action_id",
            "value": "manual_import.format_help",
        },
        interaction={"kind": "modal_cancel_trigger"},
    )
    for operation, target, interaction in (
        (
            "search",
            {"kind": "window_attr", "attribute": "btn_find", "view": "flow"},
            {"kind": "modal_cancel_click"},
        ),
        (
            "filter",
            {
                "kind": "window_attr",
                "attribute": "_v2_filter_menu_btn",
                "view": "flow",
            },
            {"kind": "modal_cancel_click"},
        ),
        (
            "sort",
            {"kind": "grid_header", "view": "flow"},
            {"kind": "header_sort", "section": 0},
        ),
    ):
        add(
            receipt_id=f"flow-{operation}",
            category="search_filter_sort",
            operation_id=f"view:flow:{operation}",
            target=target,
            interaction=interaction,
        )
    for operation, target, interaction in (
        (
            "edit",
            {"kind": "grid", "view": "project_info"},
            {"kind": "model_double_click", "row": 0, "column": 0},
        ),
        (
            "delete",
            {
                "kind": "toolbar_attr",
                "attribute": "btn_master_del_row",
                "view": "project_info",
            },
            {"kind": "modal_cancel_click"},
        ),
        (
            "restore",
            {
                "kind": "toolbar_attr",
                "attribute": "btn_master_changelog",
                "view": "project_info",
            },
            {"kind": "modal_cancel_click"},
        ),
    ):
        add(
            receipt_id=f"project-info-{operation}",
            category="edit_delete_restore",
            operation_id=f"view:project_info:{operation}",
            target=target,
            interaction=interaction,
        )
    for action_id, suffix in (
        ("source_row.open_link", "open-link"),
        ("clipboard.copy_cell", "copy-cell"),
    ):
        operation_id, _ = stable_static(action_id=action_id)
        add(
            receipt_id=suffix,
            category="link_copy",
            operation_id=operation_id,
            target={
                "kind": "grid_context_action",
                "action_id": action_id,
                "view": "flow",
            },
            interaction={"kind": "context_trigger"},
        )
    for import_type in sorted(REQUIRED_IMPORTS):
        operation_id = f"import:{import_type}:roundtrip"
        add(
            receipt_id=f"import-{import_type}",
            category="imports_11_export",
            operation_id=operation_id,
            target={
                "kind": "import_operation",
                "import_type": import_type,
                **_IMPORT_UI_TARGETS[import_type],
            },
            interaction={"kind": "import_preview_cancel"},
        )
    add(
        receipt_id="export-flow",
        category="imports_11_export",
        operation_id="view:flow:export",
        target={"kind": "toolbar_attr", "attribute": "btn_export", "view": "flow"},
        interaction={"kind": "modal_cancel_click"},
    )
    for form in sorted(RAMP_FORMS):
        add(
            receipt_id=f"ramp-preview-{form}",
            category="ramp_forms_2_preview",
            operation_id="import:source_ramp:roundtrip",
            target={
                "kind": "import_operation",
                "import_type": "source_ramp",
                "form_key": form,
                **_IMPORT_UI_TARGETS["source_ramp"],
            },
            interaction={"kind": "import_preview_cancel"},
            variant=form,
        )
    language_id, _ = stable_static(action_id="language.toggle")
    add(
        receipt_id="language-zh-en",
        category="languages_zh_en",
        operation_id=language_id,
        target={
            "kind": "qt_lookup",
            "qtype": "QAction",
            "property": "costflow_action_id",
            "value": "language.toggle",
        },
        interaction={"kind": "trigger"},
    )
    add(
        receipt_id="revision-hash-sse-refresh",
        category="revision_hash_sse",
        operation_id="view:flow:refresh",
        target={"kind": "view_button", "view": "flow"},
        interaction={"kind": "click"},
    )
    unsigned = {
        "schema": ACTION_MANIFEST_SCHEMA,
        "actions": actions,
    }
    return {**unsigned, "content_sha256": _canonical_sha256(unsigned)}


def _validate_action_manifest(
    manifest: Any,
    *,
    operations: Mapping[str, Mapping[str, Any]],
    candidate_matrix: Mapping[str, str],
) -> tuple[dict[str, Any], ...]:
    if not isinstance(manifest, Mapping) or manifest.get("schema") != ACTION_MANIFEST_SCHEMA:
        raise SignedGuiAcceptanceError("action_manifest_schema_invalid")
    unsigned = dict(manifest)
    fingerprint = str(unsigned.pop("content_sha256", "") or "").lower()
    if not _HEX64.fullmatch(fingerprint) or fingerprint != _canonical_sha256(unsigned):
        raise SignedGuiAcceptanceError("action_manifest_fingerprint_mismatch")
    raw_actions = manifest.get("actions")
    if not isinstance(raw_actions, list) or not raw_actions:
        raise SignedGuiAcceptanceError("action_manifest_actions_missing")
    actions: list[dict[str, Any]] = []
    receipt_ids: set[str] = set()
    categories: dict[str, list[dict[str, Any]]] = {
        category: [] for category in INNER_REQUIRED_CATEGORIES
    }
    for index, raw in enumerate(raw_actions):
        if not isinstance(raw, Mapping):
            raise SignedGuiAcceptanceError(f"action_invalid:{index}")
        allowed_fields = {
            "receipt_id",
            "category",
            "operation_id",
            "semantic_control_id",
            "target",
            "interaction",
            "variant",
        }
        if set(raw) - allowed_fields:
            raise SignedGuiAcceptanceError(f"action_unknown_fields:{index}")
        receipt_id = str(raw.get("receipt_id") or "").strip()
        category = str(raw.get("category") or "").strip()
        operation_id = str(raw.get("operation_id") or "").strip()
        semantic_id = str(raw.get("semantic_control_id") or "").strip()
        if (
            not receipt_id
            or receipt_id in receipt_ids
            or category not in categories
            or operation_id not in operations
        ):
            raise SignedGuiAcceptanceError(f"action_identity_invalid:{index}")
        if candidate_matrix.get(operation_id) not in _ACCEPTED_OPERATION_STATUSES:
            raise SignedGuiAcceptanceError(f"action_not_candidate_green:{operation_id}")
        expected_semantic = _operation_semantic_id(operations[operation_id])
        if not expected_semantic or semantic_id != expected_semantic:
            raise SignedGuiAcceptanceError(f"action_semantic_control_mismatch:{operation_id}")
        target = raw.get("target")
        interaction = raw.get("interaction")
        if not isinstance(target, Mapping) or not isinstance(interaction, Mapping):
            raise SignedGuiAcceptanceError(f"action_qt_contract_missing:{operation_id}")
        if (
            not str(target.get("kind") or "").strip()
            or not str(interaction.get("kind") or "").strip()
        ):
            raise SignedGuiAcceptanceError(f"action_qt_contract_missing:{operation_id}")
        receipt_ids.add(receipt_id)
        clean = {
            "receipt_id": receipt_id,
            "category": category,
            "operation_id": operation_id,
            "semantic_control_id": semantic_id,
            "target": dict(target),
            "interaction": dict(interaction),
            **(
                {"variant": str(raw.get("variant") or "").strip()}
                if str(raw.get("variant") or "").strip()
                else {}
            ),
        }
        actions.append(clean)
        categories[category].append(clean)

    missing = sorted(category for category, rows in categories.items() if not rows)
    if missing:
        raise SignedGuiAcceptanceError(f"action_manifest_categories_missing:{missing}")
    view_actions = categories["views_14"]
    view_ids = {
        str(action["operation_id"]).split(":", 2)[1]
        for action in view_actions
        if str(action["operation_id"]).startswith("view:")
        and str(action["operation_id"]).endswith(":enter")
    }
    if view_ids != REQUIRED_VIEWS or len(view_actions) != len(REQUIRED_VIEWS):
        raise SignedGuiAcceptanceError("action_manifest_views_14_incomplete")
    import_ids = {
        str(action["operation_id"]).split(":", 2)[1]
        for action in categories["imports_11_export"]
        if str(action["operation_id"]).startswith("import:")
        and str(action["operation_id"]).endswith(":roundtrip")
    }
    has_export = any(
        str(action["operation_id"]).startswith("view:")
        and str(action["operation_id"]).endswith(":export")
        for action in categories["imports_11_export"]
    )
    if import_ids != REQUIRED_IMPORTS or not has_export:
        raise SignedGuiAcceptanceError("action_manifest_imports_11_export_incomplete")
    ramp_actions = categories["ramp_forms_2_preview"]
    ramp_forms = {str(action.get("variant") or "") for action in ramp_actions}
    if (
        ramp_forms != RAMP_FORMS
        or len(ramp_actions) != len(RAMP_FORMS)
        or any(action["operation_id"] != "import:source_ramp:roundtrip" for action in ramp_actions)
    ):
        raise SignedGuiAcceptanceError("action_manifest_ramp_forms_incomplete")
    return tuple(actions)


def _validate_import_fixtures(
    *,
    fixture_manifest: Mapping[str, Any],
    plan_fixtures: Any,
) -> dict[tuple[str, str], dict[str, Any]]:
    declarations = fixture_manifest.get("signed_gui_import_fixtures")
    if not isinstance(declarations, list) or not isinstance(plan_fixtures, list):
        raise SignedGuiAcceptanceError("signed_gui_import_fixtures_missing")

    def identity(row: Mapping[str, Any], *, label: str) -> tuple[str, str]:
        import_type = str(row.get("import_type") or "").strip()
        form_key = str(row.get("form_key") or "").strip().casefold()
        if import_type not in REQUIRED_IMPORTS:
            raise SignedGuiAcceptanceError(f"{label}_import_type_invalid:{import_type}")
        if import_type == "source_ramp":
            if form_key not in RAMP_FORMS:
                raise SignedGuiAcceptanceError(f"{label}_ramp_form_invalid")
        elif form_key:
            raise SignedGuiAcceptanceError(f"{label}_form_forbidden:{import_type}")
        return import_type, form_key

    declared: dict[tuple[str, str], dict[str, Any]] = {}
    for index, raw in enumerate(declarations):
        if not isinstance(raw, Mapping):
            raise SignedGuiAcceptanceError(f"signed_gui_fixture_declaration_invalid:{index}")
        key = identity(raw, label="signed_gui_fixture_declaration")
        allowed = {"import_type", "file", "size", "sha256"} | (
            {"form_key"} if key[0] == "source_ramp" else set()
        )
        if set(raw) != allowed or key in declared:
            raise SignedGuiAcceptanceError(
                f"signed_gui_fixture_declaration_identity_invalid:{index}"
            )
        file_value = str(raw.get("file") or "").strip()
        size = raw.get("size")
        sha256 = str(raw.get("sha256") or "").strip().lower()
        if (
            not file_value
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 1
            or not _HEX64.fullmatch(sha256)
        ):
            raise SignedGuiAcceptanceError(
                f"signed_gui_fixture_declaration_descriptor_invalid:{index}"
            )
        declared[key] = {"size": size, "sha256": sha256}

    expected = {
        *((import_type, "") for import_type in REQUIRED_IMPORTS - {"source_ramp"}),
        *(("source_ramp", form_key) for form_key in RAMP_FORMS),
    }
    if set(declared) != expected:
        raise SignedGuiAcceptanceError("signed_gui_fixture_declarations_incomplete")

    staged: dict[tuple[str, str], dict[str, Any]] = {}
    for index, raw in enumerate(plan_fixtures):
        if not isinstance(raw, Mapping):
            raise SignedGuiAcceptanceError(f"signed_gui_plan_fixture_invalid:{index}")
        key = identity(raw, label="signed_gui_plan_fixture")
        allowed = {"import_type", "path", "size", "sha256"} | (
            {"form_key"} if key[0] == "source_ramp" else set()
        )
        if set(raw) != allowed or key in staged:
            raise SignedGuiAcceptanceError(f"signed_gui_plan_fixture_identity_invalid:{index}")
        fixture_path = Path(str(raw.get("path") or "")).resolve()
        size = raw.get("size")
        sha256 = str(raw.get("sha256") or "").strip().lower()
        if (
            not fixture_path.is_file()
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 1
            or not _HEX64.fullmatch(sha256)
            or fixture_path.stat().st_size != size
            or _sha256_file(fixture_path) != sha256
        ):
            raise SignedGuiAcceptanceError(f"signed_gui_import_fixture_{index}_descriptor_invalid")
        descriptor = {
            "path": str(fixture_path),
            "size": size,
            "sha256": sha256,
        }
        if {
            "size": descriptor["size"],
            "sha256": descriptor["sha256"],
        } != declared.get(key):
            raise SignedGuiAcceptanceError(
                f"signed_gui_plan_fixture_binding_mismatch:{key[0]}:{key[1]}"
            )
        staged[key] = {
            "import_type": key[0],
            "form_key": key[1],
            **descriptor,
        }
    if set(staged) != expected:
        raise SignedGuiAcceptanceError("signed_gui_plan_fixtures_incomplete")
    return staged


def load_plan(
    *,
    plan_path: Path,
    expected_sha256: str,
    challenge: str,
) -> SignedGuiPlan:
    """Reopen and validate one immutable, one-challenge acceptance plan."""

    resolved = plan_path.resolve()
    expected_sha = str(expected_sha256 or "").strip().lower()
    clean_challenge = str(challenge or "").strip().lower()
    if not resolved.is_file():
        raise SignedGuiAcceptanceError("plan_missing")
    if not _HEX64.fullmatch(expected_sha) or _sha256_file(resolved) != expected_sha:
        raise SignedGuiAcceptanceError("plan_sha256_mismatch")
    if not _HEX64.fullmatch(clean_challenge):
        raise SignedGuiAcceptanceError("challenge_invalid")
    payload = _json_object(resolved, label="plan")
    _assert_no_inline_secrets(payload)
    schema = payload.get("schema")
    versions = {PLAN_SCHEMA: RELEASE_VERSION, CURRENT_PLAN_SCHEMA: CURRENT_RELEASE_VERSION}
    if schema not in versions:
        raise SignedGuiAcceptanceError("plan_schema_invalid")
    release_version = versions[schema]
    if payload.get("release_version") != release_version:
        raise SignedGuiAcceptanceError("plan_release_version_invalid")
    if bool(getattr(sys, "frozen", False)):
        from costflow import __version__

        if __version__ != release_version:
            raise SignedGuiAcceptanceError(
                "current_packaged_version_mismatch"
                if schema == CURRENT_PLAN_SCHEMA else "historical_packaged_version_mismatch"
            )
    if (
        str(payload.get("challenge_sha256") or "").strip().lower()
        != hashlib.sha256(clean_challenge.encode("ascii")).hexdigest()
    ):
        raise SignedGuiAcceptanceError("challenge_binding_mismatch")
    binding = _normalized_binding(payload.get("binding"), label="plan_binding", release_version=release_version)
    if schema == CURRENT_PLAN_SCHEMA:
        current_inputs = payload.get("current_candidate_inputs")
        if not isinstance(current_inputs, Mapping) or set(current_inputs) != {"signed_build", "business_scenario", "business_gate"}:
            raise SignedGuiAcceptanceError("current_candidate_inputs_incomplete")
        current_paths = {}
        for label, descriptor in current_inputs.items():
            actual, _ = _validated_descriptor(descriptor, label=f"current_{label}")
            current_paths[label] = Path(actual["path"])
        current = load_current_signed_gui_binding(
            signed_build_path=current_paths["signed_build"],
            business_scenario_path=current_paths["business_scenario"],
            business_gate_path=current_paths["business_gate"],
            expected_source={field: binding[field] for field in ("commit", "tree")},
        )
        if current["binding"] != binding:
            raise SignedGuiAcceptanceError("current_business_binding_mismatch")

    endpoint_raw = payload.get("candidate_endpoint")
    if not isinstance(endpoint_raw, Mapping):
        raise SignedGuiAcceptanceError("candidate_endpoint_missing")
    if endpoint_raw.get("production") is not False:
        raise SignedGuiAcceptanceError("candidate_endpoint_production_forbidden")
    if str(endpoint_raw.get("environment") or "").strip().casefold() not in {
        "disposable",
        "isolated_staging",
    }:
        raise SignedGuiAcceptanceError("candidate_endpoint_environment_invalid")
    endpoint = {
        "business_api_url": _loopback_url(
            endpoint_raw.get("business_api_url"),
            label="business_api_url",
        ),
        "supabase_url": _loopback_url(
            endpoint_raw.get("supabase_url"),
            label="supabase_url",
        ),
        "admin_api_url": _loopback_url(
            endpoint_raw.get("admin_api_url"),
            label="admin_api_url",
        ),
        "database_fingerprint": str(endpoint_raw.get("database_fingerprint") or "").strip().lower(),
        "environment": str(endpoint_raw.get("environment") or "").strip().casefold(),
    }
    if endpoint["database_fingerprint"] != binding["database_fingerprint"] or not _HEX64.fullmatch(
        endpoint["database_fingerprint"]
    ):
        raise SignedGuiAcceptanceError("candidate_database_fingerprint_mismatch")

    raw_inputs = payload.get("inputs")
    if not isinstance(raw_inputs, Mapping):
        raise SignedGuiAcceptanceError("plan_inputs_missing")
    required_inputs = {
        "candidate_behavior",
        "fixture_manifest",
        "runtime_manifest",
        "operation_manifest",
    }
    if set(raw_inputs) != required_inputs:
        raise SignedGuiAcceptanceError("plan_inputs_incomplete")
    inputs: dict[str, dict[str, Any]] = {}
    payloads: dict[str, dict[str, Any]] = {}
    for label in sorted(required_inputs):
        inputs[label], payloads[label] = _validated_descriptor(
            raw_inputs[label],
            label=label,
        )
    candidate = payloads["candidate_behavior"]
    if (
        candidate.get("schema") != CANDIDATE_SCHEMA
        or candidate.get("evidence_type") != "candidate_behavior"
        or candidate.get("status") != "GREEN"
        or candidate.get("candidate_behavior_ready") is not True
        or candidate.get("execution_performed") is False
        or str(candidate.get("acceptance_status") or "").casefold() == "unverified"
        or str(candidate.get("terminal_status") or "").casefold() == "unverified"
    ):
        raise SignedGuiAcceptanceError("candidate_behavior_not_green")
    if schema == CURRENT_PLAN_SCHEMA and (
        candidate.get("ready") is not True
        or candidate.get("release_version") != release_version
        or candidate.get("business_evidence") != current["business_evidence"]
    ):
        raise SignedGuiAcceptanceError("current_candidate_business_evidence_mismatch")
    if (
        _normalized_binding(
            candidate.get("release_binding"),
            label="candidate_behavior_binding",
            release_version=release_version,
        )
        != binding
    ):
        raise SignedGuiAcceptanceError("candidate_behavior_binding_mismatch")
    candidate_inputs = candidate.get("signed_gui_input_binding")
    expected_candidate_inputs = {
        "candidate_fixture": "fixture_manifest",
        "runtime_required_manifest": "runtime_manifest",
        "operation_manifest": "operation_manifest",
    }
    if not isinstance(candidate_inputs, Mapping) or set(candidate_inputs) != set(
        expected_candidate_inputs
    ):
        raise SignedGuiAcceptanceError("candidate_signed_gui_input_binding_incomplete")
    for candidate_label, input_label in expected_candidate_inputs.items():
        declared = candidate_inputs.get(candidate_label)
        if not isinstance(declared, Mapping) or {
            "size": declared.get("size"),
            "sha256": str(declared.get("sha256") or "").strip().lower(),
        } != {
            "size": inputs[input_label]["size"],
            "sha256": inputs[input_label]["sha256"],
        }:
            raise SignedGuiAcceptanceError(
                f"candidate_signed_gui_input_binding_mismatch:{candidate_label}"
            )

    operation_manifest = payloads["operation_manifest"]
    if (
        operation_manifest.get("schema") != ENTRY_INVENTORY_SCHEMA
        or operation_manifest.get("ready") is not True
        or operation_manifest.get("scan_errors") != []
    ):
        raise SignedGuiAcceptanceError("operation_manifest_not_ready")
    operation_binding = operation_manifest.get("binding")
    if not isinstance(operation_binding, Mapping) or {
        "commit": str(operation_binding.get("commit") or "").lower(),
        "tree": str(operation_binding.get("tree") or "").lower(),
    } != {"commit": binding["commit"], "tree": binding["tree"]}:
        raise SignedGuiAcceptanceError("operation_manifest_binding_mismatch")
    raw_operations = operation_manifest.get("operations")
    if not isinstance(raw_operations, list):
        raise SignedGuiAcceptanceError("operation_manifest_operations_missing")
    operations: dict[str, Mapping[str, Any]] = {}
    for raw in raw_operations:
        if not isinstance(raw, Mapping):
            raise SignedGuiAcceptanceError("operation_manifest_operation_invalid")
        operation_id = str(raw.get("operation_id") or "").strip()
        if not operation_id or operation_id in operations:
            raise SignedGuiAcceptanceError("operation_manifest_operation_identity_invalid")
        operations[operation_id] = raw

    runtime = payloads["runtime_manifest"]
    if (
        runtime.get("schema") != RUNTIME_MANIFEST_SCHEMA
        or runtime.get("ready") is not True
        or runtime.get("errors") != []
    ):
        raise SignedGuiAcceptanceError("runtime_manifest_not_ready")
    _runtime_manifest_unsigned(runtime)
    runtime_binding = runtime.get("binding")
    current_binding = (
        runtime_binding.get("current") if isinstance(runtime_binding, Mapping) else None
    )
    if not isinstance(current_binding, Mapping) or {
        "commit": str(current_binding.get("commit") or "").lower(),
        "tree": str(current_binding.get("tree") or "").lower(),
    } != {"commit": binding["commit"], "tree": binding["tree"]}:
        raise SignedGuiAcceptanceError("runtime_manifest_binding_mismatch")
    runtime_inputs = runtime.get("inputs")
    runtime_operation = (
        runtime_inputs.get("current_entry_inventory")
        if isinstance(runtime_inputs, Mapping)
        else None
    )
    if not isinstance(runtime_operation, Mapping):
        raise SignedGuiAcceptanceError("runtime_operation_manifest_missing")
    if (
        int(runtime_operation.get("size") or -1) != inputs["operation_manifest"]["size"]
        or str(runtime_operation.get("sha256") or "").strip().lower()
        != inputs["operation_manifest"]["sha256"]
    ):
        raise SignedGuiAcceptanceError("runtime_operation_manifest_mismatch")

    import_fixtures = _validate_import_fixtures(
        fixture_manifest=payloads["fixture_manifest"],
        plan_fixtures=payload.get("import_fixtures"),
    )

    raw_matrix = candidate.get("entry_operation_matrix")
    if not isinstance(raw_matrix, list):
        raise SignedGuiAcceptanceError("candidate_operation_matrix_missing")
    candidate_matrix: dict[str, str] = {}
    for raw in raw_matrix:
        if not isinstance(raw, Mapping):
            raise SignedGuiAcceptanceError("candidate_operation_matrix_invalid")
        operation_id = str(raw.get("operation_id") or "").strip()
        status = str(raw.get("status") or "").strip()
        if not operation_id or operation_id in candidate_matrix:
            raise SignedGuiAcceptanceError("candidate_operation_identity_invalid")
        candidate_matrix[operation_id] = status
    actions = _validate_action_manifest(
        candidate.get("signed_gui_action_manifest"),
        operations=operations,
        candidate_matrix=candidate_matrix,
    )

    raw_refs = payload.get("credential_refs")
    if not isinstance(raw_refs, Mapping) or set(raw_refs) != {
        "username",
        "password",
        "anon_key",
    }:
        raise SignedGuiAcceptanceError("credential_refs_incomplete")
    credential_refs = {
        label: _credential_reference(raw_refs[label], label=label)
        for label in ("username", "password", "anon_key")
    }
    return SignedGuiPlan(
        path=resolved,
        sha256=expected_sha,
        challenge=clean_challenge,
        binding=binding,
        endpoint=endpoint,
        inputs=inputs,
        import_fixtures=import_fixtures,
        credential_refs=credential_refs,
        actions=actions,
    )


def _resolve_credential(reference: CredentialReference, *, label: str) -> str:
    if reference.kind == "env":
        value = str(os.environ.get(reference.name) or "")
    elif reference.kind == "dpapi_ref":
        try:
            import keyring

            value = str(keyring.get_password(reference.service, reference.account) or "")
        except Exception as exc:  # noqa: BLE001 - provider errors are contract RED
            raise SignedGuiAcceptanceError(f"credential_dpapi_lookup_failed:{label}") from exc
    else:  # pragma: no cover - CredentialReference construction is closed above.
        value = ""
    if not value:
        raise SignedGuiAcceptanceError(f"credential_missing:{label}")
    return value


def _credential_receipt(reference: CredentialReference) -> dict[str, str]:
    if reference.kind == "env":
        return {"kind": "env", "name": reference.name}
    return {
        "kind": "dpapi_ref",
        "service": reference.service,
        "account": reference.account,
    }


def _window_state(window) -> dict[str, Any]:
    snapshot = getattr(window, "_v2_cloud_snapshot", None)
    manifest = getattr(snapshot, "manifest", None)
    revision = str(
        getattr(snapshot, "projection_revision", None)
        or getattr(snapshot, "revision", None)
        or getattr(manifest, "projection_revision", None)
        or getattr(manifest, "revision", None)
        or ""
    )
    content_hash = str(
        getattr(snapshot, "content_hash", None) or getattr(manifest, "content_hash", None) or ""
    )
    mode = str(getattr(getattr(window, "_v2_view_mode", None), "value", "") or "")
    grid = getattr(window, "_v2_dyn_grid", None)
    model = grid.model() if grid is not None and hasattr(grid, "model") else None
    row_count = int(model.rowCount()) if model is not None else 0
    return {
        "view": mode,
        "revision": revision,
        "content_hash": content_hash,
        "row_count": row_count,
    }


def _qt_snapshot(target) -> dict[str, Any]:
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QAbstractButton, QWidget

    snapshot: dict[str, Any] = {
        "class_name": type(target).__name__,
        "object_name": str(target.objectName() or ""),
    }
    if isinstance(target, QWidget):
        snapshot.update(
            {
                "enabled": target.isEnabled(),
                "visible": target.isVisible(),
                "window_title": target.window().windowTitle(),
            }
        )
    if isinstance(target, (QAction, QAbstractButton)):
        snapshot.update(
            {
                "text": str(target.text() or ""),
                "enabled": target.isEnabled(),
                "checkable": target.isCheckable(),
                "checked": target.isChecked() if target.isCheckable() else False,
            }
        )
    return snapshot


def _resolve_qt_target(window, action: Mapping[str, Any]):
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QAbstractButton

    target = action["target"]
    kind = str(target.get("kind") or "")
    if kind == "view_button":
        view = str(target.get("view") or "")
        buttons = getattr(window, "_v2_home_view_buttons", None)
        candidate = buttons.get(view) if isinstance(buttons, Mapping) else None
        if candidate is None:
            raise SignedGuiAcceptanceError(f"qt_target_missing:{action['receipt_id']}")
        return candidate
    if kind == "window_attr":
        attribute = str(target.get("attribute") or "")
        candidate = getattr(window, attribute, None)
        if candidate is None:
            raise SignedGuiAcceptanceError(f"qt_target_missing:{action['receipt_id']}")
        return candidate
    if kind == "toolbar_attr":
        toolbar = getattr(window, "_v2_top_toolbar", None)
        attribute = str(target.get("attribute") or "")
        candidate = getattr(toolbar, attribute, None) if toolbar is not None else None
        if candidate is None:
            raise SignedGuiAcceptanceError(f"qt_target_missing:{action['receipt_id']}")
        return candidate
    if kind in {"grid", "grid_context_action"}:
        candidate = getattr(window, "_v2_dyn_grid", None)
        if candidate is None:
            raise SignedGuiAcceptanceError(f"qt_target_missing:{action['receipt_id']}")
        return candidate
    if kind == "import_operation":
        return window
    if kind == "grid_header":
        grid = getattr(window, "_v2_dyn_grid", None)
        if grid is None:
            raise SignedGuiAcceptanceError(f"qt_target_missing:{action['receipt_id']}")
        return grid.horizontalHeader()
    if kind == "qt_lookup":
        qtype = str(target.get("qtype") or "")
        property_name = str(target.get("property") or "")
        value = str(target.get("value") or "")
        if qtype not in {"QAction", "QAbstractButton"} or not property_name or not value:
            raise SignedGuiAcceptanceError(f"qt_lookup_invalid:{action['receipt_id']}")
        candidates = (
            list(window.findChildren(QAction))
            if qtype == "QAction"
            else list(window.findChildren(QAbstractButton))
        )
        matches = []
        for candidate in candidates:
            if property_name == "costflow_action_id":
                observed = str(candidate.property(property_name) or "")
            elif property_name == "objectName":
                observed = str(candidate.objectName() or "")
            elif property_name == "text":
                observed = str(candidate.text() or "")
            else:
                raise SignedGuiAcceptanceError(
                    f"qt_lookup_property_forbidden:{action['receipt_id']}"
                )
            if observed == value:
                matches.append(candidate)
        if len(matches) != 1:
            raise SignedGuiAcceptanceError(
                f"qt_target_not_unique:{action['receipt_id']}:{len(matches)}"
            )
        return matches[0]
    raise SignedGuiAcceptanceError(f"qt_target_kind_invalid:{action['receipt_id']}")


def _activate_prerequisite_view(window, action: Mapping[str, Any]) -> str:
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication

    target = action.get("target")
    target = target if isinstance(target, Mapping) else {}
    view = str(target.get("view") or "").strip()
    if not view or target.get("kind") == "view_button":
        return ""
    buttons = getattr(window, "_v2_home_view_buttons", None)
    button = buttons.get(view) if isinstance(buttons, Mapping) else None
    if button is None:
        raise SignedGuiAcceptanceError(
            f"qt_prerequisite_view_missing:{action['receipt_id']}:{view}"
        )
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        current = str(getattr(getattr(window, "_v2_view_mode", None), "value", "") or "")
        if current == view:
            return view
        time.sleep(0.002)
    raise SignedGuiAcceptanceError(f"qt_prerequisite_view_not_active:{action['receipt_id']}:{view}")


def _perform_grid_context_action(
    window,
    grid,
    action: Mapping[str, Any],
    *,
    before: Mapping[str, Any],
    before_target: Mapping[str, Any],
    prerequisite_view: str,
) -> dict[str, Any]:
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox

    action_id = str(action["target"].get("action_id") or "").strip()
    model = grid.model()
    if model is None or model.rowCount() < 1 or model.columnCount() < 1:
        raise SignedGuiAcceptanceError(f"qt_context_grid_empty:{action['receipt_id']}")
    row_index = 0
    if action_id == "source_row.open_link" and hasattr(grid, "grid_model"):
        rows = list(grid.grid_model().rows())
        row_index = next(
            (
                index
                for index, row in enumerate(rows)
                if str(getattr(row, "record_id", "") or "").strip() not in {"", "-1"}
            ),
            -1,
        )
        if row_index < 0:
            raise SignedGuiAcceptanceError(f"qt_context_source_row_missing:{action['receipt_id']}")
    index = model.index(row_index, 0)
    if not index.isValid():
        raise SignedGuiAcceptanceError(f"qt_context_index_invalid:{action['receipt_id']}")
    rect = grid.visualRect(index)
    if rect.isEmpty():
        grid.scrollTo(index)
        QApplication.processEvents()
        rect = grid.visualRect(index)
    if rect.isEmpty():
        raise SignedGuiAcceptanceError(f"qt_context_index_not_visible:{action['receipt_id']}")

    state: dict[str, Any] = {
        "menu_observed": False,
        "action_triggered": False,
        "followup_modal": None,
    }
    followup_modal_active = True
    attempts = 0

    def select_action() -> None:
        nonlocal attempts
        attempts += 1
        popup = QApplication.activePopupWidget()
        if isinstance(popup, QMenu):
            matches = [
                candidate
                for candidate in popup.actions()
                if str(candidate.property("costflow_action_id") or "") == action_id
            ]
            if len(matches) != 1:
                popup.close()
                state["identity_count"] = len(matches)
                return
            selected = matches[0]
            state["menu_observed"] = True
            selected.triggered.connect(
                lambda _checked=False: state.__setitem__("action_triggered", True)
            )
            QTest.mouseClick(
                popup,
                Qt.MouseButton.LeftButton,
                pos=popup.actionGeometry(selected).center(),
            )
            return
        if attempts == 20:
            # Some headless Qt platform plugins do not synthesize a native
            # context-menu event from a right mouse release.  The keyboard
            # Menu key is still a real QTest user event through the same
            # widget signal and keeps the acceptance path UI-only.
            QTest.keyClick(grid, Qt.Key.Key_Menu)
        elif attempts == 40:
            # The offscreen plugin can also discard the Menu key.  Dispatching
            # the corresponding Qt context event still enters the shipping
            # widget signal/slot path; it never calls a menu handler or service
            # method directly.
            from PyQt6.QtGui import QContextMenuEvent

            local = grid.viewport().mapTo(grid, rect.center())
            event = QContextMenuEvent(
                QContextMenuEvent.Reason.Keyboard,
                local,
                grid.mapToGlobal(local),
            )
            QTimer.singleShot(10, select_action)
            QApplication.sendEvent(grid, event)
            return
        if attempts < 200:
            QTimer.singleShot(10, select_action)

    modal_attempts = 0

    def close_followup_modal() -> None:
        nonlocal modal_attempts
        if not followup_modal_active:
            return
        modal_attempts += 1
        modal = QApplication.activeModalWidget()
        if state["action_triggered"] and isinstance(modal, QMessageBox):
            state["followup_modal"] = {
                "class_name": type(modal).__name__,
                "object_name": str(modal.objectName() or ""),
            }
            button = modal.button(QMessageBox.StandardButton.Cancel) or modal.button(
                QMessageBox.StandardButton.Ok
            )
            if button is not None:
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            else:
                modal.reject()
            return
        if modal_attempts < 250:
            QTimer.singleShot(10, close_followup_modal)

    started = time.perf_counter()
    try:
        QTimer.singleShot(0, select_action)
        QTimer.singleShot(0, close_followup_modal)
        grid.setCurrentIndex(index)
        grid.setFocus()
        QTest.mouseClick(
            grid.viewport(),
            Qt.MouseButton.RightButton,
            pos=rect.center(),
        )
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and not state["action_triggered"]:
            QApplication.processEvents()
            time.sleep(0.002)
        if state["menu_observed"] is not True or state["action_triggered"] is not True:
            raise SignedGuiAcceptanceError(
                f"qt_context_action_not_observed:{action['receipt_id']}:"
                f"{state.get('identity_count', -1)}"
            )
        QApplication.processEvents()
    finally:
        followup_modal_active = False
    return {
        "receipt_id": action["receipt_id"],
        "category": action["category"],
        "operation_id": action["operation_id"],
        "semantic_control_id": action["semantic_control_id"],
        "variant": str(action.get("variant") or ""),
        "interaction": "context_trigger",
        "prerequisite_view": prerequisite_view,
        "target_before": dict(before_target),
        "target_after": _qt_snapshot(grid),
        "before": dict(before),
        "after": _window_state(window),
        "signal_count": 1,
        "repaint_count": 0,
        "modal": state["followup_modal"],
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
        "result": "PASS",
    }


def _perform_import_preview_action(
    window,
    action: Mapping[str, Any],
    *,
    fixture: Mapping[str, Any],
    before: Mapping[str, Any],
    before_target: Mapping[str, Any],
    prerequisite_view: str,
) -> dict[str, Any]:
    from PyQt6.QtCore import QEvent, QMetaObject, QObject, Qt, QTimer
    from PyQt6.QtGui import QAction
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import (
        QAbstractButton,
        QApplication,
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QFileDialog,
        QInputDialog,
        QMessageBox,
    )

    target_spec = action["target"]
    import_type = str(target_spec.get("import_type") or "").strip()
    form_key = str(target_spec.get("form_key") or "").strip().casefold()
    if import_type != fixture.get("import_type") or form_key != str(fixture.get("form_key") or ""):
        raise SignedGuiAcceptanceError(
            f"qt_import_fixture_identity_mismatch:{action['receipt_id']}"
        )
    fixture_path = Path(str(fixture.get("path") or "")).resolve()
    if (
        not fixture_path.is_file()
        or fixture_path.stat().st_size != int(fixture.get("size") or -1)
        or _sha256_file(fixture_path) != fixture.get("sha256")
    ):
        raise SignedGuiAcceptanceError(f"qt_import_fixture_changed:{action['receipt_id']}")
    state: dict[str, Any] = {
        "entry_signal_count": 0,
        "startup_clicked": False,
        "form_selected": not form_key,
        "file_dialog_observed": False,
        "project_choice_selected": not bool(target_spec.get("choice_action_id")),
        "preview_observed": False,
        "cancel_clicked": False,
        "cancel_acknowledged": False,
        "terminal_observed": False,
        "modal_sequence": [],
        "error": "",
    }
    modal_attempts = 0
    unwind_attempts = 0
    trigger_returned = False
    operation_deadline = time.monotonic() + _IMPORT_MODAL_TIMEOUT_SECONDS
    tracked_modals: dict[int, tuple[Any, dict[str, Any]]] = {}
    tracked_modals_lock = threading.Lock()
    watchdog_stop = threading.Event()

    def modal_row(modal, operation: str) -> None:
        state["modal_sequence"].append(
            {
                "class_name": type(modal).__name__,
                "object_name": str(modal.objectName() or ""),
                "window_title": str(modal.windowTitle() or ""),
                "operation": operation,
            }
        )

    def semantic_buttons(root, action_id: str) -> list[QAbstractButton]:
        return [
            button
            for button in root.findChildren(QAbstractButton)
            if str(button.property("costflow_action_id") or "") == action_id
        ]

    def click_dialog_button(
        dialog,
        standard_button: QDialogButtonBox.StandardButton,
    ) -> bool:
        boxes = dialog.findChildren(QDialogButtonBox)
        matches = [
            box.button(standard_button) for box in boxes if box.button(standard_button) is not None
        ]
        if len(matches) != 1:
            return False
        QTest.mouseClick(matches[0], Qt.MouseButton.LeftButton)
        return True

    def click_dialog_role(
        dialog,
        role: QDialogButtonBox.ButtonRole,
    ) -> bool:
        matches = [
            button
            for box in dialog.findChildren(QDialogButtonBox)
            for button in box.buttons()
            if box.buttonRole(button) == role
        ]
        if len(matches) != 1:
            return False
        QTest.mouseClick(matches[0], Qt.MouseButton.LeftButton)
        return True

    def is_task_owned_modal(modal) -> bool:
        current = modal
        while current is not None:
            if current is window:
                return True
            parent_widget = getattr(current, "parentWidget", None)
            current = parent_widget() if callable(parent_widget) else None
        return False

    class TaskOwnedModalTracker(QObject):
        def eventFilter(self, watched, event):  # noqa: N802
            if (
                isinstance(watched, QDialog)
                and event.type() == QEvent.Type.Show
                and is_task_owned_modal(watched)
            ):
                try:
                    native_window_id = int(watched.winId())
                except (RuntimeError, TypeError, ValueError):
                    native_window_id = 0
                row = {
                    "class_name": type(watched).__name__,
                    "object_name": str(watched.objectName() or ""),
                    "window_title": str(watched.windowTitle() or ""),
                    "native_window_id": native_window_id,
                    "visible": bool(watched.isVisible()),
                }
                with tracked_modals_lock:
                    tracked_modals[id(watched)] = (watched, row)
            return False

    modal_tracker = TaskOwnedModalTracker(window)
    QApplication.instance().installEventFilter(modal_tracker)

    def watchdog_unwind() -> None:
        remaining = max(0.0, operation_deadline - time.monotonic())
        if watchdog_stop.wait(remaining):
            return
        if not state["error"]:
            state["error"] = "modal_driver_deadline_exceeded"
        reported: set[int] = set()
        while not watchdog_stop.is_set():
            with tracked_modals_lock:
                tracked = list(tracked_modals.items())
            for identity, (modal, snapshot) in tracked:
                if identity not in reported:
                    state["modal_sequence"].append({**snapshot, "operation": "watchdog_expired"})
                    reported.add(identity)
                native_window_id = int(snapshot["native_window_id"])
                if sys.platform == "win32" and native_window_id:
                    try:
                        import ctypes

                        ctypes.windll.user32.PostMessageW(
                            native_window_id,
                            0x0010,
                            0,
                            0,
                        )
                    except (AttributeError, OSError, ValueError):
                        pass
                try:
                    QMetaObject.invokeMethod(
                        modal,
                        "reject",
                        Qt.ConnectionType.QueuedConnection,
                    )
                except RuntimeError:
                    pass
            watchdog_stop.wait(0.05)

    def unwind_task_modal_path() -> None:
        nonlocal unwind_attempts
        if trigger_returned:
            return
        unwind_attempts += 1
        modals = [
            widget
            for widget in QApplication.topLevelWidgets()
            if isinstance(widget, QDialog) and widget.isVisible() and is_task_owned_modal(widget)
        ]
        for modal in modals:
            modal_row(modal, f"unwind_after:{state['error']}")
            modal.reject()
        if not trigger_returned and unwind_attempts < 500:
            QTimer.singleShot(10, unwind_task_modal_path)

    def fail_and_unwind(error: str) -> None:
        if not state["error"]:
            state["error"] = error
            QTimer.singleShot(0, unwind_task_modal_path)

    def drive_modal() -> None:
        nonlocal modal_attempts
        if state["terminal_observed"] or state["error"]:
            return
        if time.monotonic() >= operation_deadline:
            fail_and_unwind("modal_driver_deadline_exceeded")
            return
        modal_attempts += 1
        modal = QApplication.activeModalWidget()
        if modal is None:
            if modal_attempts >= 12_000:
                fail_and_unwind("modal_driver_exhausted")
            else:
                QTimer.singleShot(10, drive_modal)
            return
        class_name = type(modal).__name__
        if class_name == "StartupDialog":
            if state["cancel_clicked"]:
                if not state["cancel_acknowledged"]:
                    QTimer.singleShot(10, drive_modal)
                    return
                modal_row(modal, "close_after_cancel")
                QTimer.singleShot(10, drive_modal)
                if not click_dialog_role(
                    modal,
                    QDialogButtonBox.ButtonRole.RejectRole,
                ):
                    state["error"] = "source_dialog_reject_button_missing"
                    modal.reject()
                    return
                state["terminal_observed"] = True
                return
            source_key = str(target_spec.get("source_key") or "")
            matches = semantic_buttons(modal, f"source_import.{source_key}")
            if len(matches) != 1:
                state["error"] = "source_import_button_not_unique"
                modal.reject()
                return
            state["startup_clicked"] = True
            modal_row(modal, f"click_source_import:{source_key}")
            QTimer.singleShot(10, drive_modal)
            QTest.mouseClick(matches[0], Qt.MouseButton.LeftButton)
            return
        if isinstance(modal, QInputDialog):
            if not form_key:
                state["error"] = "unexpected_input_dialog"
                modal.reject()
                return
            combo = modal.findChild(QComboBox)
            desired = "Construction Ramp" if form_key == "construction_ramp" else "Other Ramp"
            if combo is None:
                state["error"] = "ramp_form_combo_missing"
                modal.reject()
                return
            desired_index = combo.findText(desired)
            if desired_index < 0:
                state["error"] = "ramp_form_option_missing"
                modal.reject()
                return
            combo.setFocus()
            QTest.keyClick(combo, Qt.Key.Key_Home)
            for _index in range(desired_index):
                QTest.keyClick(combo, Qt.Key.Key_Down)
            if combo.currentText() != desired:
                state["error"] = "ramp_form_qtest_selection_failed"
                modal.reject()
                return
            state["form_selected"] = True
            modal_row(modal, f"select_form:{form_key}")
            QTimer.singleShot(10, drive_modal)
            if not click_dialog_button(modal, QDialogButtonBox.StandardButton.Ok):
                state["error"] = "ramp_form_ok_missing"
                modal.reject()
                return
            return
        if isinstance(modal, QFileDialog):
            modal.selectFile(str(fixture_path))
            state["file_dialog_observed"] = True
            modal_row(modal, "select_bound_fixture")
            QTimer.singleShot(10, drive_modal)
            if not click_dialog_button(
                modal,
                QDialogButtonBox.StandardButton.Open,
            ):
                state["error"] = "file_dialog_open_button_missing"
                modal.reject()
                return
            return
        if isinstance(modal, QMessageBox):
            choice_action_id = str(target_spec.get("choice_action_id") or "")
            if modal.objectName() == "project_info_import_choice_dialog" and choice_action_id:
                matches = semantic_buttons(modal, choice_action_id)
                if len(matches) != 1:
                    state["error"] = "project_import_choice_not_unique"
                    modal.reject()
                    return
                state["project_choice_selected"] = True
                modal_row(modal, f"select_project_choice:{choice_action_id}")
                QTimer.singleShot(10, drive_modal)
                QTest.mouseClick(matches[0], Qt.MouseButton.LeftButton)
                return
            text = " ".join(
                (
                    str(modal.windowTitle() or ""),
                    str(modal.text() or ""),
                    str(modal.informativeText() or ""),
                )
            )
            cancel = modal.button(QMessageBox.StandardButton.Cancel)
            if not state["preview_observed"] and cancel is not None:
                state["preview_observed"] = True
                state["cancel_clicked"] = True
                modal_row(modal, "cancel_preview")
                QTimer.singleShot(10, drive_modal)
                QTest.mouseClick(cancel, Qt.MouseButton.LeftButton)
                return
            if state["cancel_clicked"] and (
                "cancel" in text.casefold()
                or "lifecycle finished" in text.casefold()
                or "取消" in text
            ):
                ok = modal.button(QMessageBox.StandardButton.Ok)
                modal_row(modal, "acknowledge_cancelled")
                QTimer.singleShot(10, drive_modal)
                state["cancel_acknowledged"] = True
                if ok is not None:
                    QTest.mouseClick(ok, Qt.MouseButton.LeftButton)
                else:
                    modal.accept()
                if entry_kind != "source_dialog":
                    state["terminal_observed"] = True
                return
            state["error"] = "unexpected_import_message_box"
            modal_row(modal, "unexpected_message")
            modal.reject()
            return
        state["error"] = f"unexpected_import_modal:{class_name}"
        if hasattr(modal, "reject"):
            modal.reject()

    entry_kind = str(target_spec.get("entry_kind") or "")
    signal = None
    entry_target: Any = None
    if entry_kind == "source_dialog":
        action_id = str(target_spec.get("action_id") or "")
        matches = [
            candidate
            for candidate in window.findChildren(QAction)
            if str(candidate.property("costflow_action_id") or "") == action_id
        ]
        if len(matches) != 1:
            raise SignedGuiAcceptanceError(
                f"qt_import_entry_not_unique:{action['receipt_id']}:{len(matches)}"
            )
        entry_target = matches[0]
        signal = entry_target.triggered
    elif entry_kind == "master_toolbar":
        toolbar = getattr(window, "_v2_top_toolbar", None)
        entry_target = getattr(toolbar, "btn_master_import", None) if toolbar is not None else None
        if entry_target is None or not entry_target.isVisible():
            raise SignedGuiAcceptanceError(f"qt_import_entry_missing:{action['receipt_id']}")
        signal = entry_target.clicked
    elif entry_kind == "budget_widget":
        action_id = str(target_spec.get("action_id") or "")
        matches = semantic_buttons(window, action_id)
        if len(matches) != 1:
            raise SignedGuiAcceptanceError(
                f"qt_import_entry_not_unique:{action['receipt_id']}:{len(matches)}"
            )
        entry_target = matches[0]
        signal = entry_target.clicked
    else:
        raise SignedGuiAcceptanceError(f"qt_import_entry_kind_invalid:{action['receipt_id']}")

    def entry_observed(*_args) -> None:
        state["entry_signal_count"] = int(state["entry_signal_count"]) + 1

    signal.connect(entry_observed)
    started = time.perf_counter()
    watchdog_thread = threading.Thread(
        target=watchdog_unwind,
        name="costflow-signed-gui-modal-watchdog",
        daemon=True,
    )
    watchdog_thread.start()
    deadline_timer = QTimer(window)
    deadline_timer.setSingleShot(True)
    deadline_timer.timeout.connect(lambda: fail_and_unwind("modal_driver_deadline_exceeded"))
    deadline_timer.start(max(1, round(_IMPORT_MODAL_TIMEOUT_SECONDS * 1000)))
    QTimer.singleShot(0, drive_modal)
    try:
        if isinstance(entry_target, QAction):
            entry_target.trigger()
        else:
            QTest.mouseClick(entry_target, Qt.MouseButton.LeftButton)
        trigger_returned = True
        while (
            time.monotonic() < operation_deadline
            and not state["terminal_observed"]
            and not state["error"]
        ):
            QApplication.processEvents()
            time.sleep(0.002)
        if (
            time.monotonic() >= operation_deadline
            and not state["terminal_observed"]
            and not state["error"]
        ):
            state["error"] = "modal_driver_deadline_exceeded"
    finally:
        trigger_returned = True
        watchdog_stop.set()
        deadline_timer.stop()
        QApplication.instance().removeEventFilter(modal_tracker)
        watchdog_thread.join(timeout=1.0)
        if watchdog_thread.is_alive() and not state["error"]:
            state["error"] = "modal_watchdog_cleanup_failed"
        with tracked_modals_lock:
            tracked_modals.clear()
        try:
            signal.disconnect(entry_observed)
        except (TypeError, RuntimeError):
            pass
    required = {
        "entry_signal_count": state["entry_signal_count"] == 1,
        "startup_clicked": (
            state["startup_clicked"] is True if entry_kind == "source_dialog" else True
        ),
        "form_selected": state["form_selected"] is True,
        "file_dialog_observed": state["file_dialog_observed"] is True,
        "project_choice_selected": state["project_choice_selected"] is True,
        "preview_observed": state["preview_observed"] is True,
        "cancel_clicked": state["cancel_clicked"] is True,
        "cancel_acknowledged": state["cancel_acknowledged"] is True,
        "terminal_observed": state["terminal_observed"] is True,
    }
    if state["error"] or not all(required.values()):
        modal_trace = [
            (
                str(row.get("class_name") or ""),
                str(row.get("operation") or ""),
            )
            for row in state["modal_sequence"]
        ]
        raise SignedGuiAcceptanceError(
            f"qt_import_preview_incomplete:{action['receipt_id']}:"
            f"{state['error'] or sorted(key for key, value in required.items() if not value)}:"
            f"{modal_trace}"
        )
    return {
        "receipt_id": action["receipt_id"],
        "category": action["category"],
        "operation_id": action["operation_id"],
        "semantic_control_id": action["semantic_control_id"],
        "variant": str(action.get("variant") or ""),
        "interaction": "import_preview_cancel",
        "prerequisite_view": prerequisite_view,
        "fixture": {
            "import_type": import_type,
            "form_key": form_key,
            "size": fixture["size"],
            "sha256": fixture["sha256"],
        },
        "target_before": dict(before_target),
        "target_after": _qt_snapshot(window),
        "before": dict(before),
        "after": _window_state(window),
        "signal_count": 1,
        "repaint_count": 0,
        "modal_sequence": list(state["modal_sequence"]),
        "preview_cancelled": True,
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
        "result": "PASS",
    }


def _perform_qt_action(
    window,
    action: Mapping[str, Any],
    *,
    import_fixture: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Perform one manifest-bound Qt interaction and return its raw receipt."""

    from PyQt6.QtCore import QEvent, QObject, Qt, QTimer
    from PyQt6.QtGui import QAction
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import (
        QAbstractButton,
        QAbstractItemView,
        QApplication,
        QHeaderView,
        QMenu,
    )

    before = _window_state(window)
    prerequisite_view = _activate_prerequisite_view(window, action)
    target = _resolve_qt_target(window, action)
    interaction = action["interaction"]
    kind = str(interaction.get("kind") or "")
    before_target = _qt_snapshot(target)
    if kind == "context_trigger":
        return _perform_grid_context_action(
            window,
            target,
            action,
            before=before,
            before_target=before_target,
            prerequisite_view=prerequisite_view,
        )
    if kind == "import_preview_cancel":
        if import_fixture is None:
            raise SignedGuiAcceptanceError(f"qt_import_fixture_missing:{action['receipt_id']}")
        return _perform_import_preview_action(
            window,
            action,
            fixture=import_fixture,
            before=before,
            before_target=before_target,
            prerequisite_view=prerequisite_view,
        )
    signal_count = 0
    repaint_count = 0

    class PaintCounter(QObject):
        def eventFilter(self, _watched, event):  # noqa: N802
            nonlocal repaint_count
            if event.type() == QEvent.Type.Paint:
                repaint_count += 1
            return False

    paint_counter = PaintCounter(window)
    window.installEventFilter(paint_counter)

    def observed(*_args) -> None:
        nonlocal signal_count
        signal_count += 1

    signal = None
    if kind in {"click", "modal_cancel_click"} and isinstance(target, QAbstractButton):
        signal = target.clicked
    elif kind in {"trigger", "modal_cancel_trigger"} and isinstance(target, QAction):
        signal = target.triggered
    elif kind == "model_double_click" and isinstance(target, QAbstractItemView):
        signal = target.doubleClicked
    elif kind == "header_sort" and isinstance(target, QHeaderView):
        signal = target.sectionClicked
    else:
        window.removeEventFilter(paint_counter)
        raise SignedGuiAcceptanceError(f"qt_interaction_target_mismatch:{action['receipt_id']}")
    signal.connect(observed)
    modal_receipt: dict[str, Any] = {}
    timer = None
    started = time.perf_counter()
    try:
        if kind.startswith("modal_cancel_"):
            timer = QTimer(window)
            attempts = 0

            def reject_modal() -> None:
                nonlocal attempts
                attempts += 1
                candidate = QApplication.activeModalWidget() or QApplication.activePopupWidget()
                if candidate is not None and candidate is not window:
                    modal_receipt.update(
                        {
                            "observed": True,
                            "class_name": type(candidate).__name__,
                            "object_name": str(candidate.objectName() or ""),
                        }
                    )
                    if isinstance(candidate, QMenu):
                        candidate.close()
                    elif hasattr(candidate, "reject"):
                        candidate.reject()
                    else:
                        candidate.close()
                    timer.stop()
                elif attempts >= 200:
                    timer.stop()

            timer.timeout.connect(reject_modal)
            timer.start(10)
        if kind in {"click", "modal_cancel_click"}:
            if target.isVisible():
                QTest.mouseClick(target, Qt.MouseButton.LeftButton)
            else:
                target.click()
        elif kind in {"trigger", "modal_cancel_trigger"}:
            target.trigger()
        elif kind == "model_double_click":
            row = int(interaction.get("row", 0))
            column = int(interaction.get("column", 0))
            index = target.model().index(row, column)
            if not index.isValid():
                raise SignedGuiAcceptanceError(f"qt_model_index_invalid:{action['receipt_id']}")
            QTest.mouseDClick(
                target.viewport(),
                Qt.MouseButton.LeftButton,
                pos=target.visualRect(index).center(),
            )
        elif kind == "header_sort":
            section = int(interaction.get("section", 0))
            if section < 0 or section >= target.count():
                raise SignedGuiAcceptanceError(f"qt_header_section_invalid:{action['receipt_id']}")
            point = target.rect().center()
            point.setX(target.sectionViewportPosition(section) + target.sectionSize(section) // 2)
            QTest.mouseClick(
                target.viewport(),
                Qt.MouseButton.LeftButton,
                pos=point,
            )
        deadline = time.monotonic() + float(interaction.get("settle_seconds") or 1.0)
        while time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.002)
            if signal_count and (
                not kind.startswith("modal_cancel_") or modal_receipt.get("observed")
            ):
                break
    finally:
        if timer is not None and timer.isActive():
            timer.stop()
        try:
            signal.disconnect(observed)
        except (TypeError, RuntimeError):
            pass
        window.removeEventFilter(paint_counter)
    if signal_count < 1:
        raise SignedGuiAcceptanceError(f"qt_signal_not_observed:{action['receipt_id']}")
    if kind.startswith("modal_cancel_") and modal_receipt.get("observed") is not True:
        raise SignedGuiAcceptanceError(f"qt_modal_not_observed:{action['receipt_id']}")
    QApplication.processEvents()
    return {
        "receipt_id": action["receipt_id"],
        "category": action["category"],
        "operation_id": action["operation_id"],
        "semantic_control_id": action["semantic_control_id"],
        "variant": str(action.get("variant") or ""),
        "interaction": kind,
        "prerequisite_view": prerequisite_view,
        "target_before": before_target,
        "target_after": _qt_snapshot(target),
        "before": before,
        "after": _window_state(window),
        "signal_count": signal_count,
        "repaint_count": repaint_count,
        "modal": modal_receipt or None,
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
        "result": "PASS",
    }


def _drive_real_signed_window(
    plan: SignedGuiPlan,
    *,
    credentials: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Construct the real cloud-authoritative MainWindow and drive its Qt entries."""

    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication

    from costflow.app.controllers.cloud_authority import run_cloud_startup_gate
    from costflow.app.main_window import MainWindow
    from costflow.db import SettingsDAO, open_db
    from costflow.services.business_api_client import SETTING_BUSINESS_API_URL
    from costflow.services.business_api_read_models import (
        SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK,
        SETTING_BUSINESS_API_READ_MODELS,
    )
    from costflow.services.cloud import CloudClient

    if QApplication.instance() is None:
        QApplication.setAttribute(
            Qt.ApplicationAttribute.AA_DontUseNativeDialogs,
            True,
        )
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    receipts: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="costflow-signed-gui-") as temp_dir:
        profile_root = Path(temp_dir).resolve()
        print("SIGNED_GUI_STAGE main_window_construct", flush=True)
        window = MainWindow()
        print("SIGNED_GUI_STAGE main_window_ready", flush=True)
        window.script_dir = lambda: str(profile_root)  # type: ignore[method-assign]
        database = open_db(profile_root / "device-settings.db", device_settings_only=True)
        cloud = CloudClient(
            database,
            admin_api_url=plan.endpoint["admin_api_url"],
        )
        cloud.configure(plan.endpoint["supabase_url"], credentials["anon_key"])
        settings = SettingsDAO(database)
        settings.set(SETTING_BUSINESS_API_URL, plan.endpoint["business_api_url"])
        settings.set(SETTING_BUSINESS_API_READ_MODELS, "1")
        settings.set(SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK, "0")
        window._costflow_db = database
        window._costflow_cloud = cloud
        login_receipts = [
            action
            for action in plan.actions
            if action["category"] in {"login", "error_dialogs_diagnostics"}
        ]
        login_operation_ids = {action["operation_id"] for action in login_receipts}
        if len(login_operation_ids) != 1:
            raise SignedGuiAcceptanceError("login_action_identity_not_unique")
        login_started = time.perf_counter()
        login_state: dict[str, Any] = {
            "empty_error_observed": False,
            "submit_signal_count": 0,
        }
        login_modal_deadline = time.monotonic() + 30.0

        def automate_login_with_qt_enum() -> None:
            from costflow.views.shell.login_window import LoginWindow

            modal = QApplication.activeModalWidget()
            if not isinstance(modal, LoginWindow):
                modal = next(
                    (
                        candidate
                        for candidate in QApplication.topLevelWidgets()
                        if isinstance(candidate, LoginWindow) and candidate.isVisible()
                    ),
                    None,
                )
            if not isinstance(modal, LoginWindow):
                if time.monotonic() >= login_modal_deadline:
                    login_state["modal_timeout"] = True
                    active = QApplication.activeModalWidget()
                    reject = getattr(active, "reject", None)
                    if callable(reject):
                        reject()
                    else:
                        QApplication.quit()
                    return
                QTimer.singleShot(10, automate_login_with_qt_enum)
                return
            print("SIGNED_GUI_STAGE login_window_ready", flush=True)
            form = modal.form
            QTest.mouseClick(form.btn_login, Qt.MouseButton.LeftButton)
            QApplication.processEvents()
            login_state["empty_error_observed"] = bool(
                form.lbl_error.isVisible() and str(form.lbl_error.text() or "").strip()
            )
            form.edt_username.clear()
            form.edt_password.clear()
            QTest.keyClicks(form.edt_username, credentials["username"])
            QTest.keyClicks(form.edt_password, credentials["password"])
            form.btn_login.clicked.connect(
                lambda: login_state.__setitem__(
                    "submit_signal_count",
                    int(login_state["submit_signal_count"]) + 1,
                )
            )
            QTest.mouseClick(form.btn_login, Qt.MouseButton.LeftButton)

        QTimer.singleShot(0, automate_login_with_qt_enum)
        admitted = run_cloud_startup_gate(window)
        if not admitted:
            if login_state.get("modal_timeout") is True:
                raise SignedGuiAcceptanceError("real_login_window_not_observed")
            raise SignedGuiAcceptanceError("real_login_gate_rejected")
        if (
            login_state["empty_error_observed"] is not True
            or int(login_state["submit_signal_count"]) != 1
        ):
            raise SignedGuiAcceptanceError("real_login_qt_receipt_incomplete")
        window.show()
        app.processEvents()
        login_elapsed = round((time.perf_counter() - login_started) * 1000.0, 3)
        for action in login_receipts:
            receipts.append(
                {
                    "receipt_id": action["receipt_id"],
                    "category": action["category"],
                    "operation_id": action["operation_id"],
                    "semantic_control_id": action["semantic_control_id"],
                    "variant": str(action.get("variant") or ""),
                    "interaction": (
                        "empty_credentials_error"
                        if action["category"] == "error_dialogs_diagnostics"
                        else "login_submit"
                    ),
                    "before": {
                        "authenticated": False,
                        "database_fingerprint": plan.endpoint["database_fingerprint"],
                    },
                    "after": {
                        "authenticated": True,
                        **_window_state(window),
                    },
                    "signal_count": 1,
                    "repaint_count": 1,
                    "elapsed_ms": login_elapsed,
                    "result": "PASS",
                }
            )
        try:
            for action in plan.actions:
                if action in login_receipts:
                    continue
                receipt_id = str(action["receipt_id"])
                print(f"SIGNED_GUI_ACTION start {receipt_id}", flush=True)
                target = action.get("target")
                target = target if isinstance(target, Mapping) else {}
                import_fixture = None
                if action.get("interaction", {}).get("kind") == "import_preview_cancel":
                    import_type = str(target.get("import_type") or "")
                    form_key = str(target.get("form_key") or "")
                    if import_type == "source_ramp" and not form_key:
                        form_key = "other_ramp"
                    import_fixture = plan.import_fixtures.get((import_type, form_key))
                receipt = _perform_qt_action(
                    window,
                    action,
                    import_fixture=import_fixture,
                )
                receipts.append(receipt)
                print(f"SIGNED_GUI_ACTION done {receipt_id}", flush=True)
        finally:
            workers = list(window.__dict__.get("_v2_cloud_workers") or ())
            stop_authority = getattr(window, "_v2_on_cloud_session_lost", None)
            if callable(stop_authority):
                stop_authority("window closed")
            try:
                window._v2_cancel_cloud_change_listener()
            except Exception:
                pass
            worker_deadline = time.monotonic() + 35.0
            while time.monotonic() < worker_deadline:
                running = [
                    worker
                    for worker in workers
                    if bool(getattr(worker, "isRunning", lambda: False)())
                ]
                if not running:
                    break
                app.processEvents()
                for worker in running:
                    wait = getattr(worker, "wait", None)
                    if callable(wait):
                        wait(10)
            window.close()
            app.processEvents()
            try:
                cloud.logout()
            except Exception:
                pass
            database.close()
    return receipts


def _process_receipt(
    *,
    plan: SignedGuiPlan,
    actions: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    image_path = Path(sys.executable).resolve()
    if not image_path.is_file():
        raise SignedGuiAcceptanceError("process_image_missing")
    image_sha = _sha256_file(image_path)
    action_rows = [dict(action) for action in actions]
    expected_ids = {str(action["receipt_id"]) for action in plan.actions}
    observed_ids = {str(action.get("receipt_id") or "") for action in action_rows}
    if (
        expected_ids != observed_ids
        or len(observed_ids) != len(action_rows)
        or any(action.get("result") != "PASS" for action in action_rows)
    ):
        raise SignedGuiAcceptanceError("action_receipts_incomplete")
    matrix: dict[str, dict[str, Any]] = {}
    for category in INNER_REQUIRED_CATEGORIES:
        expected = sorted(
            str(action["receipt_id"]) for action in plan.actions if action["category"] == category
        )
        passed = sorted(
            str(action["receipt_id"])
            for action in action_rows
            if action.get("category") == category and action.get("result") == "PASS"
        )
        matrix[category] = {
            "required": expected,
            "passed": passed,
            "ready": expected == passed and bool(expected),
        }
    if any(row["ready"] is not True for row in matrix.values()):
        raise SignedGuiAcceptanceError("action_matrix_incomplete")
    actions_sha = _canonical_sha256(action_rows)
    response_payload = {
        "challenge": plan.challenge,
        "plan_sha256": plan.sha256,
        "pid": os.getpid(),
        "image_sha256": image_sha,
        "actions_sha256": actions_sha,
    }
    challenge_response = _canonical_sha256(response_payload)
    return {
        "schema": CURRENT_PROCESS_RECEIPT_SCHEMA if plan.binding["release_version"] == CURRENT_RELEASE_VERSION else PROCESS_RECEIPT_SCHEMA,
        "release_version": plan.binding["release_version"],
        "ready": True,
        "binding": dict(plan.binding),
        "challenge": plan.challenge,
        "challenge_sha256": hashlib.sha256(plan.challenge.encode("ascii")).hexdigest(),
        "challenge_response": challenge_response,
        "challenge_response_payload": response_payload,
        "plan": {
            "path": str(plan.path),
            "size": plan.path.stat().st_size,
            "sha256": plan.sha256,
        },
        "process": {
            "pid": os.getpid(),
            "image_path": str(image_path),
            "image_sha256": image_sha,
            "frozen": bool(getattr(sys, "frozen", False)),
        },
        "candidate_endpoint": {
            "business_api_url": plan.endpoint["business_api_url"],
            "supabase_url": plan.endpoint["supabase_url"],
            "admin_api_url": plan.endpoint["admin_api_url"],
            "environment": plan.endpoint["environment"],
            "production": False,
            "database_fingerprint": plan.endpoint["database_fingerprint"],
        },
        "inputs": {label: dict(value) for label, value in plan.inputs.items()},
        "import_fixtures": [
            dict(plan.import_fixtures[key]) for key in sorted(plan.import_fixtures)
        ],
        "credential_refs": {
            label: _credential_receipt(reference)
            for label, reference in plan.credential_refs.items()
        },
        "actions": action_rows,
        "actions_sha256": actions_sha,
        "matrix": matrix,
    }


def run_signed_gui_acceptance(
    *,
    plan_path: Path,
    plan_sha256: str,
    challenge: str,
    output_path: Path,
) -> dict[str, Any]:
    """Run once from the actual frozen process and atomically create its receipt."""

    resolved_output = output_path.resolve()
    if resolved_output.exists():
        raise SignedGuiAcceptanceError("output_path_already_exists")
    if sys.platform != "win32" or not bool(getattr(sys, "frozen", False)):
        raise SignedGuiAcceptanceError("signed_gui_requires_frozen_windows_process")
    try:
        import pyi_splash

        pyi_splash.close()
    except Exception:
        pass
    print("SIGNED_GUI_STAGE plan_load", flush=True)
    plan = load_plan(
        plan_path=plan_path,
        expected_sha256=plan_sha256,
        challenge=challenge,
    )
    print("SIGNED_GUI_STAGE plan_ready", flush=True)
    credentials = {
        label: _resolve_credential(reference, label=label)
        for label, reference in plan.credential_refs.items()
    }
    try:
        action_receipts = _drive_real_signed_window(plan, credentials=credentials)
    finally:
        for label in list(credentials):
            credentials[label] = ""
    receipt = _process_receipt(plan=plan, actions=action_receipts)
    resolved_output.parent.mkdir(parents=True, exist_ok=True)
    with resolved_output.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
    return receipt


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--signed-gui-acceptance", action="store_true")
    parser.add_argument("--signed-gui-plan", type=Path, required=True)
    parser.add_argument("--signed-gui-plan-sha256", required=True)
    parser.add_argument("--signed-gui-challenge", required=True)
    parser.add_argument("--signed-gui-receipt", type=Path, required=True)
    return parser


def run_cli(argv: Sequence[str]) -> int:
    args = build_parser().parse_args(list(argv))
    if not args.signed_gui_acceptance:
        raise SignedGuiAcceptanceError("signed_gui_mode_flag_missing")
    try:
        run_signed_gui_acceptance(
            plan_path=args.signed_gui_plan,
            plan_sha256=args.signed_gui_plan_sha256,
            challenge=args.signed_gui_challenge,
            output_path=args.signed_gui_receipt,
        )
    except SignedGuiAcceptanceError as exc:
        print(f"SIGNED_GUI_ERROR {exc}", file=sys.stderr, flush=True)
        return 2
    return 0


__all__ = [
    "ACTION_MANIFEST_SCHEMA",
    "INNER_REQUIRED_CATEGORIES",
    "PLAN_SCHEMA",
    "PROCESS_RECEIPT_SCHEMA",
    "SignedGuiAcceptanceError",
    "build_action_manifest",
    "load_plan",
    "run_cli",
    "run_signed_gui_acceptance",
]
