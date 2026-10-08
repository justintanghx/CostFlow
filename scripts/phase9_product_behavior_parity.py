"""Fail-closed product-behavior parity gate for the CostFlow 2.2.2 cutover.

The gate compares two independent evidence layers:

* a deterministic source inventory extracted from an approved mature-local Git
  ref and the release candidate ref; and
* structured observations produced by isolated old/current UI runners.

Screenshots are deliberately ignored during comparison.  They may accompany
runner evidence, but the release decision is based on widget structure, row
identity, operations, values, spans, formats, actions, and state preservation.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""} and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from costflow.app.signed_gui_acceptance import (  # noqa: E402, I001
    RAMP_FORMS as SIGNED_GUI_RAMP_FORMS,
    REQUIRED_IMPORTS as SIGNED_GUI_REQUIRED_IMPORTS,
    REQUIRED_VIEWS as SIGNED_GUI_REQUIRED_VIEWS,
    SignedGuiAcceptanceError,
    build_action_manifest,
)

try:
    from scripts.phase9_product_behavior_runner import (
        RELEASE_VERSION,
        SUPPORTED_RELEASE_VERSIONS,
        EvidenceError,
        _validated_content_proof,
        validate_entry_operations,
        validate_formal_business_evidence,
    )
    from scripts.phase9_semantic_parity_cloud_adapter import _semantic_runtime_contract
    from scripts.product_behavior_runtime_required import (
        SCHEMA as RUNTIME_REQUIRED_SCHEMA,
    )
    from scripts.product_behavior_runtime_required import (
        canonical_sha256,
        file_descriptor,
    )
except ModuleNotFoundError:  # direct ``python scripts/...`` execution
    from phase9_product_behavior_runner import (
        RELEASE_VERSION,
        SUPPORTED_RELEASE_VERSIONS,
        EvidenceError,
        _validated_content_proof,
        validate_entry_operations,
        validate_formal_business_evidence,
    )
    from phase9_semantic_parity_cloud_adapter import _semantic_runtime_contract
    from product_behavior_runtime_required import (
        SCHEMA as RUNTIME_REQUIRED_SCHEMA,
    )
    from product_behavior_runtime_required import (
        canonical_sha256,
        file_descriptor,
    )

DEFAULT_CONTRACT = Path(__file__).with_name("product_behavior_parity_contract_v1.json")
ENTRY_INVENTORY_SCHEMA = "costflow.product_behavior_entry_inventory.v1"

STATUS_UNCHANGED = "UNCHANGED"
STATUS_APPROVED = "APPROVED_CHANGE"
STATUS_BUG_FIXED = "KNOWN_BUG_FIXED"
STATUS_OBSOLETE_LOCAL = "OBSOLETE_LOCAL_ARCHITECTURE"
STATUS_DRIFTED = "MISSING_OR_DRIFTED"
STATUS_UNRESOLVED = "UNRESOLVED"
STATUSES = (
    STATUS_UNCHANGED,
    STATUS_APPROVED,
    STATUS_BUG_FIXED,
    STATUS_OBSOLETE_LOCAL,
    STATUS_DRIFTED,
    STATUS_UNRESOLVED,
)

_IGNORED_RUNTIME_KEYS = {
    "captured_at",
    "diagnostic_path",
    "diagnostics_path",
    "screenshot",
    "screenshots",
}


def _run_git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return completed.stdout.strip()


def _resolve_ref(repo: Path, ref: str) -> tuple[str, str]:
    commit = _run_git(repo, "rev-parse", f"{ref}^{{commit}}")
    tree = _run_git(repo, "rev-parse", f"{commit}^{{tree}}")
    return commit, tree


def _git_text(repo: Path, ref: str, path: str) -> str:
    return _run_git(repo, "show", f"{ref}:{path}")


def _git_python_sources(repo: Path, ref: str) -> Iterable[tuple[str, str]]:
    completed = subprocess.run(
        ["git", "archive", "--format=tar", ref, "--", "costflow", "tests"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    with tarfile.open(fileobj=io.BytesIO(completed.stdout), mode="r:") as archive:
        members = sorted(
            (
                member
                for member in archive.getmembers()
                if member.isfile() and member.name.endswith(".py")
            ),
            key=lambda member: member.name,
        )
        for member in members:
            extracted = archive.extractfile(member)
            if extracted is None:
                continue
            yield member.name, extracted.read().decode("utf-8")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _path_value(payload: Mapping[str, Any], dotted_path: str) -> tuple[bool, Any]:
    current: Any = payload
    for part in dotted_path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return False, None
        current = current[part]
    return True, current


def _normalized_runtime(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _normalized_runtime(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
            if str(key) not in _IGNORED_RUNTIME_KEYS
        }
    if isinstance(value, list):
        return [_normalized_runtime(item) for item in value]
    return value


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _literal(node: ast.AST | None) -> Any:
    if node is None:
        return None
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError):
        return ast.dump(node, annotate_fields=True, include_attributes=False)


def _translation_key(node: ast.AST | None) -> str:
    if not isinstance(node, ast.Call) or _call_name(node.func) not in {"t", "_t"} or not node.args:
        return ""
    value = _literal(node.args[0])
    return value if isinstance(value, str) else ""


def _string_literal(node: ast.AST | None) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


def _safe_id_part(value: Any) -> str:
    clean = re.sub(r"\s+", " ", str(value or "").strip()).casefold()
    return re.sub(r"[^0-9a-zA-Z_.:/\-\u4e00-\u9fff]+", "_", clean)[:180]


@dataclass(frozen=True)
class _InventoryEntry:
    category: str
    identity: str
    attributes: Mapping[str, Any]

    def as_dict(self) -> dict[str, Any]:
        attributes = dict(self.attributes)
        return {
            "id": f"static:{self.category}:{self.identity}",
            "category": self.category,
            "attributes": attributes,
            "fingerprint": _fingerprint(attributes),
        }


class _InventoryVisitor(ast.NodeVisitor):
    def __init__(self, *, path: str) -> None:
        self.path = path.replace("\\", "/")
        self.stack: list[str] = []
        self.entries: list[_InventoryEntry] = []
        self._occurrences: dict[tuple[str, str], int] = {}
        self._stable_control_ids: list[dict[str, dict[str, str]]] = []
        self._context_menu_action_lists: list[dict[str, list[ast.AST]]] = []
        self._handled_control_calls: set[int] = set()

    @property
    def owner(self) -> str:
        return ".".join(self.stack) or "<module>"

    def _add(self, category: str, key: Any, attributes: Mapping[str, Any]) -> None:
        stable_control_id = str(
            attributes.get("action_id") or attributes.get("object_name") or ""
        ).strip()
        base_identity = (
            f"stable:{_safe_id_part(stable_control_id)}"
            if stable_control_id
            else ":".join((_safe_id_part(self.path), _safe_id_part(self.owner), _safe_id_part(key)))
        )
        occurrence_key = (category, base_identity)
        occurrence = self._occurrences.get(occurrence_key, 0) + 1
        self._occurrences[occurrence_key] = occurrence
        identity = f"{base_identity}:occurrence-{occurrence}"
        self.entries.append(_InventoryEntry(category, identity, attributes))

    def visit_ClassDef(self, node: ast.ClassDef) -> None:  # noqa: N802
        self.stack.append(node.name)
        if node.name == "ViewMode":
            for child in node.body:
                if isinstance(child, (ast.Assign, ast.AnnAssign)):
                    target = child.target if isinstance(child, ast.AnnAssign) else child.targets[0]
                    value_node = child.value
                    if isinstance(target, ast.Name) and value_node is not None:
                        value = _literal(value_node)
                        self._add(
                            "view_mode",
                            value,
                            {"name": target.id, "value": value, "path": self.path},
                        )
        self.generic_visit(node)
        self.stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:  # noqa: N802
        self._visit_function(node)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.stack.append(node.name)
        stable_ids: dict[str, dict[str, str]] = {}
        scope_nodes: list[ast.AST] = []
        pending_nodes = list(reversed(node.body))
        while pending_nodes:
            child = pending_nodes.pop()
            scope_nodes.append(child)
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            nested = list(ast.iter_child_nodes(child))
            pending_nodes.extend(reversed(nested))
        context_menu_names = {
            keyword.value.id
            for child in scope_nodes
            if isinstance(child, ast.Call) and _call_name(child.func) == "GridContextMenuSection"
            for keyword in child.keywords
            if keyword.arg == "actions" and isinstance(keyword.value, ast.Name)
        }
        context_menu_actions = {name: [] for name in context_menu_names}
        initialized_action_lists: set[str] = set()
        for child in scope_nodes:
            if isinstance(child, (ast.Assign, ast.AnnAssign)):
                targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                value = child.value
                for target in targets:
                    if (
                        isinstance(target, ast.Name)
                        and target.id in context_menu_actions
                        and isinstance(value, (ast.List, ast.Tuple))
                    ):
                        if target.id in initialized_action_lists:
                            raise ValueError(
                                f"ambiguous context-menu action-list reassignment: {target.id}"
                            )
                        initialized_action_lists.add(target.id)
                        context_menu_actions[target.id] = list(value.elts)
            elif (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and isinstance(child.func.value, ast.Name)
                and child.func.value.id in context_menu_actions
                and child.args
            ):
                name = child.func.value.id
                if child.func.attr == "extend" and isinstance(child.args[0], (ast.List, ast.Tuple)):
                    context_menu_actions[name].extend(child.args[0].elts)
                elif child.func.attr == "append" and isinstance(
                    child.args[0], (ast.List, ast.Tuple)
                ):
                    context_menu_actions[name].append(child.args[0])
        for child in scope_nodes:
            if not isinstance(child, ast.Call) or not isinstance(child.func, ast.Attribute):
                continue
            owner = ast.unparse(child.func.value)
            if child.func.attr == "setObjectName" and child.args:
                value = _string_literal(child.args[0])
                if value:
                    stable_ids.setdefault(owner, {})["object_name"] = value
            elif child.func.attr == "setProperty" and len(child.args) >= 2:
                key = _string_literal(child.args[0])
                value = _string_literal(child.args[1])
                if key == "costflow_action_id" and value:
                    stable_ids.setdefault(owner, {})["action_id"] = value
        self._stable_control_ids.append(stable_ids)
        self._context_menu_action_lists.append(context_menu_actions)
        if self.path.startswith("tests/") and node.name.startswith("test_"):
            self._add(
                "ui_test",
                node.name,
                {"name": node.name, "path": self.path, "owner": self.owner},
            )
        if "export" in node.name.casefold():
            self._add(
                "export_definition",
                node.name,
                {
                    "name": node.name,
                    "path": self.path,
                    "signature": ast.dump(
                        node.args, annotate_fields=True, include_attributes=False
                    ),
                },
            )
        self.generic_visit(node)
        self._context_menu_action_lists.pop()
        self._stable_control_ids.pop()
        self.stack.pop()

    def visit_Assign(self, node: ast.Assign) -> None:  # noqa: N802
        for target in node.targets:
            call_name = _call_name(node.value.func) if isinstance(node.value, ast.Call) else ""
            target_name = ast.unparse(target)
            stable_ids = self._stable_control_ids[-1] if self._stable_control_ids else {}
            if (
                call_name in {"QAction", "QPushButton", "QToolButton", "addAction"}
                and target_name in stable_ids
            ):
                first = _literal(node.value.args[0]) if node.value.args else "<none>"
                attributes = {
                    "path": self.path,
                    "owner": self.owner,
                    "label_or_key": first,
                    "definition": ast.dump(
                        node.value, annotate_fields=True, include_attributes=False
                    ),
                    **stable_ids[target_name],
                }
                translation_key = _translation_key(node.value.args[0] if node.value.args else None)
                if translation_key:
                    attributes["translation_key"] = translation_key
                identity_key = attributes.get("action_id") or attributes.get("object_name") or first
                self._add(
                    (
                        "context_menu"
                        if call_name == "addAction" and "context" in self.path.casefold()
                        else ("qaction" if call_name in {"QAction", "addAction"} else "button")
                    ),
                    identity_key,
                    attributes,
                )
                self._handled_control_calls.add(id(node.value))
            if not isinstance(target, ast.Name):
                continue
            name = target.id
            normalized = ast.dump(node.value, annotate_fields=True, include_attributes=False)
            upper = name.upper()
            is_registry_definition = name.isupper() or self.owner == "<module>"
            if "EXPORT" in upper and is_registry_definition:
                self._add(
                    "export_definition",
                    name,
                    {"name": name, "path": self.path, "definition": normalized},
                )
            if is_registry_definition and any(
                token in upper for token in ("FIELD", "REGISTRY", "SCHEMA")
            ):
                self._add(
                    "field_registry",
                    name,
                    {"name": name, "path": self.path, "definition": normalized},
                )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802
        call_name = _call_name(node.func)
        first = _literal(node.args[0]) if node.args else "<none>"
        call_shape = ast.dump(node, annotate_fields=True, include_attributes=False)
        if (
            self.path == "costflow/views/shell/top_menu_bar.py"
            and self.owner == "build_menus"
            and call_name in {"add", "add_call"}
        ):
            action_id: Any = None
            if call_name == "add" and len(node.args) >= 3:
                action_id = _string_literal(node.args[2])
            else:
                action_id = next(
                    (
                        _string_literal(keyword.value)
                        for keyword in node.keywords
                        if keyword.arg == "action_id"
                    ),
                    None,
                )
            if isinstance(action_id, str) and action_id:
                self._add(
                    "qaction",
                    action_id,
                    {
                        "path": self.path,
                        "owner": self.owner,
                        "label_or_key": (_literal(node.args[1]) if len(node.args) >= 2 else ""),
                        "action_id": action_id,
                        "definition": call_shape,
                    },
                )
        if call_name == "GridContextMenuSection":
            actions_node = next(
                (keyword.value for keyword in node.keywords if keyword.arg == "actions"),
                None,
            )
            action_entries = (
                list(actions_node.elts)
                if isinstance(actions_node, (ast.List, ast.Tuple))
                else list(self._context_menu_action_lists[-1].get(actions_node.id, ()))
                if isinstance(actions_node, ast.Name) and self._context_menu_action_lists
                else []
            )
            for entry in action_entries:
                if not isinstance(entry, (ast.List, ast.Tuple)) or len(entry.elts) < 4:
                    continue
                action_id = _string_literal(entry.elts[3])
                if not action_id:
                    continue
                self._add(
                    "context_menu",
                    action_id,
                    {
                        "path": self.path,
                        "owner": self.owner,
                        "label_or_key": _literal(entry.elts[0]),
                        "action_id": action_id,
                        "definition": ast.dump(
                            entry,
                            annotate_fields=True,
                            include_attributes=False,
                        ),
                    },
                )
        if call_name == "QAction" and id(node) not in self._handled_control_calls:
            self._add(
                "qaction",
                first,
                {
                    "path": self.path,
                    "owner": self.owner,
                    "label_or_key": first,
                    "definition": call_shape,
                },
            )
        elif call_name == "GridColumn":
            key = first
            self._add(
                "table_schema",
                key,
                {
                    "path": self.path,
                    "owner": self.owner,
                    "column_id": key,
                    "definition": call_shape,
                },
            )
        elif (
            call_name in {"QPushButton", "QToolButton"}
            and id(node) not in self._handled_control_calls
        ):
            translation_key = _translation_key(node.args[0] if node.args else None)
            self._add(
                "button",
                first,
                {
                    "path": self.path,
                    "owner": self.owner,
                    "label_or_key": first,
                    **({"translation_key": translation_key} if translation_key else {}),
                    "definition": call_shape,
                },
            )
        elif call_name == "addTab":
            label = _literal(node.args[1]) if len(node.args) > 1 else first
            self._add(
                "subtab",
                label,
                {"path": self.path, "owner": self.owner, "definition": call_shape},
            )
        elif (
            call_name in {"addToolBar", "addWidget", "addSeparator"}
            and "toolbar" in (self.owner + self.path).casefold()
        ):
            self._add(
                "toolbar",
                f"{call_name}:{first}",
                {"path": self.path, "owner": self.owner, "definition": call_shape},
            )
        elif call_name in {"addAction", "addMenu"} and id(node) not in self._handled_control_calls:
            category = (
                "context_menu"
                if any(
                    token in (self.owner + self.path).casefold()
                    for token in ("context", "right_click")
                )
                else "menu"
            )
            self._add(
                category,
                f"{call_name}:{first}",
                {"path": self.path, "owner": self.owner, "definition": call_shape},
            )
        self.generic_visit(node)


def collect_static_inventory(
    *, repo: Path, ref: str, contract: Mapping[str, Any]
) -> dict[str, Any]:
    categories = {str(item) for item in contract.get("inventory_categories", [])}
    entries: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, str]] = []
    try:
        sources = list(_git_python_sources(repo, ref))
    except (subprocess.CalledProcessError, tarfile.TarError, UnicodeError) as exc:
        return {"entries": [], "errors": [{"path": "<archive>", "error": str(exc)}]}
    for path, source in sources:
        try:
            tree = ast.parse(source, filename=path)
        except SyntaxError as exc:
            errors.append({"path": path, "error": str(exc)})
            continue
        visitor = _InventoryVisitor(path=path)
        visitor.visit(tree)
        for entry in visitor.entries:
            # Test modules are reference evidence only.  Their synthetic
            # QPushButton/QAction objects are not shipping product controls and
            # must never enter the operation manifest.
            if path.replace("\\", "/").startswith("tests/") and entry.category != "ui_test":
                continue
            if categories and entry.category not in categories:
                continue
            payload = entry.as_dict()
            existing = entries.get(payload["id"])
            if existing is not None and existing["fingerprint"] != payload["fingerprint"]:
                errors.append({"path": path, "error": f"duplicate inventory id: {payload['id']}"})
                continue
            entries[payload["id"]] = payload
    return {"entries": [entries[key] for key in sorted(entries)], "errors": errors}


def _not_applicable_view_operations(
    contract: Mapping[str, Any], *, templates: Sequence[str]
) -> tuple[dict[tuple[str, str], dict[str, str]], list[dict[str, str]]]:
    required_views = {str(item) for item in contract.get("required_views", [])}
    required_operations = set(templates)
    raw_groups = contract.get("not_applicable_view_operations", [])
    if not isinstance(raw_groups, list):
        return {}, [
            {
                "path": "<contract.not_applicable_view_operations>",
                "error": "must be a list",
            }
        ]
    exclusions: dict[tuple[str, str], dict[str, str]] = {}
    errors: list[dict[str, str]] = []
    for index, group in enumerate(raw_groups):
        path = f"<contract.not_applicable_view_operations[{index}]>"
        if not isinstance(group, Mapping):
            errors.append({"path": path, "error": "must be an object"})
            continue
        views = group.get("views")
        operations = group.get("operations")
        reason = str(group.get("reason") or "").strip()
        instruction_ref = str(group.get("user_instruction_ref") or "").strip()
        group_errors: list[str] = []
        if (
            not isinstance(views, list)
            or not views
            or any(not isinstance(item, str) or not item.strip() for item in views)
        ):
            group_errors.append("views must be a non-empty list of strings")
        if (
            not isinstance(operations, list)
            or not operations
            or any(not isinstance(item, str) or not item.strip() for item in operations)
        ):
            group_errors.append("operations must be a non-empty list of strings")
        if not reason:
            group_errors.append("reason is required")
        if not instruction_ref:
            group_errors.append("user_instruction_ref is required")
        view_values = [str(item).strip() for item in views] if isinstance(views, list) else []
        operation_values = (
            [str(item).strip() for item in operations] if isinstance(operations, list) else []
        )
        unknown_views = sorted(set(view_values) - required_views)
        unknown_operations = sorted(set(operation_values) - required_operations)
        if unknown_views:
            group_errors.append(f"unknown views: {unknown_views}")
        if unknown_operations:
            group_errors.append(f"unknown operations: {unknown_operations}")
        duplicates = sorted(
            f"{view}:{operation}"
            for view in view_values
            for operation in operation_values
            if (view, operation) in exclusions
        )
        if duplicates:
            group_errors.append(f"duplicate exclusions: {duplicates}")
        if group_errors:
            errors.extend({"path": path, "error": error} for error in group_errors)
            continue
        evidence = {"reason": reason, "user_instruction_ref": instruction_ref}
        for view in view_values:
            for operation in operation_values:
                exclusions[(view, operation)] = evidence
    return ({}, errors) if errors else (exclusions, [])


def build_entry_inventory(*, repo: Path, ref: str, contract: Mapping[str, Any]) -> dict[str, Any]:
    commit, tree = _resolve_ref(repo, ref)
    static = collect_static_inventory(repo=repo, ref=commit, contract=contract)
    baseline = (
        contract.get("feature_baseline")
        if isinstance(contract.get("feature_baseline"), Mapping)
        else {}
    )
    reference_role = (
        "PRODUCT_FEATURE_BASELINE"
        if baseline.get("commit") == commit and baseline.get("tree") == tree
        else "CURRENT_CANDIDATE"
    )
    operations: dict[str, dict[str, Any]] = {}
    templates = [str(item) for item in contract.get("entry_operation_templates", [])]
    not_applicable, contract_errors = _not_applicable_view_operations(contract, templates=templates)
    not_applicable_rows: list[dict[str, str]] = []
    scenario_for_view_operation = {
        "enter": "structure",
        "filter": "filter_query_sort",
        "search": "filter_query_sort",
        "sort": "filter_query_sort",
        "expand": "filter_query_sort",
        "column_display": "filter_query_sort",
        "create": "crud_refresh",
        "edit": "crud_refresh",
        "delete": "crud_refresh",
        "restore": "crud_refresh",
        "refresh": "crud_refresh",
        "export": "export",
    }
    for view in contract.get("required_views", []):
        for operation in templates:
            operation_id = f"view:{view}:{operation}"
            exclusion = not_applicable.get((str(view), operation))
            if exclusion is not None:
                not_applicable_rows.append(
                    {
                        "operation_id": operation_id,
                        "classification": "NOT_APPLICABLE",
                        **exclusion,
                    }
                )
                continue
            operations[operation_id] = {
                "operation_id": operation_id,
                "scenario_id": f"view.{view}.{scenario_for_view_operation[operation]}",
                "source": "contract_view_operation",
            }
    for import_type in contract.get("required_imports", []):
        operation_id = f"import:{import_type}:roundtrip"
        operations[operation_id] = {
            "operation_id": operation_id,
            "scenario_id": f"import.{import_type}.roundtrip",
            "source": "contract_import_operation",
        }
    actionable = {"qaction", "toolbar", "menu", "context_menu", "button", "subtab"}
    for entry in static["entries"]:
        if entry.get("category") not in actionable:
            continue
        operation_id = f"inventory:{entry['id']}"
        operations[operation_id] = {
            "operation_id": operation_id,
            "scenario_id": "shell.actions",
            "source": "static_inventory",
            "inventory_id": entry["id"],
            "static_category": entry.get("category"),
            "static_attributes": dict(entry.get("attributes") or {}),
            "static_fingerprint": entry.get("fingerprint"),
        }
    return {
        "schema": ENTRY_INVENTORY_SCHEMA,
        "binding": {"commit": commit, "tree": tree},
        "reference_role": reference_role,
        "operations": [operations[key] for key in sorted(operations)],
        "not_applicable_operations": sorted(
            not_applicable_rows, key=lambda item: item["operation_id"]
        ),
        "scan_errors": [*static["errors"], *contract_errors],
        "ready": not static["errors"] and not contract_errors,
    }


def _source_version(repo: Path, ref: str) -> str:
    try:
        source = _git_text(repo, ref, "costflow/__init__.py")
    except subprocess.CalledProcessError:
        return ""
    match = re.search(r"^__version__\s*=\s*['\"]([^'\"]+)['\"]", source, re.MULTILINE)
    return match.group(1).strip() if match else ""


def validate_oracle_identity(
    *,
    repo: Path,
    old_ref: str,
    identity: Mapping[str, Any],
    contract: Mapping[str, Any],
) -> dict[str, Any]:
    errors: list[str] = []
    baseline = (
        dict(contract.get("feature_baseline"))
        if isinstance(contract.get("feature_baseline"), Mapping)
        else {}
    )
    recognition = (
        dict(contract.get("recognition_provenance"))
        if isinstance(contract.get("recognition_provenance"), Mapping)
        else {}
    )
    expected_version = str(baseline.get("version") or "").strip()
    expected_role = str(baseline.get("role") or "").strip()
    evidence_mode = str(baseline.get("evidence_mode") or "").strip()
    forbidden = {
        str(item).strip()
        for item in contract.get("forbidden_product_feature_baseline_versions", [])
    }
    try:
        commit, tree = _resolve_ref(repo, old_ref)
    except subprocess.CalledProcessError as exc:
        return {"valid": False, "errors": [f"old ref cannot be resolved: {exc}"]}

    version = str(identity.get("version") or "").strip()
    if not baseline:
        errors.append("product feature baseline contract is missing")
    if expected_role != "PRODUCT_FEATURE_BASELINE":
        errors.append("product feature baseline role is invalid")
    if evidence_mode != "STATIC_REFERENCE_ONLY":
        errors.append("product feature baseline evidence mode is invalid")
    if str(identity.get("role") or "").strip() != expected_role:
        errors.append("oracle identity is not the product feature baseline")
    if str(identity.get("evidence_mode") or "").strip() != evidence_mode:
        errors.append("oracle identity evidence mode does not match product feature baseline")
    if identity.get("status") != "CONFIRMED_BY_USER":
        errors.append("oracle identity was not explicitly confirmed by the user")
    if not str(identity.get("confirmation_ref") or "").strip():
        errors.append("oracle confirmation_ref is missing")
    if version in forbidden:
        errors.append(f"version {version} is forbidden as the product feature baseline")
    if version != expected_version:
        errors.append(
            f"oracle version {version!r} does not equal product feature baseline "
            f"version {expected_version!r}"
        )
    if str(baseline.get("commit") or "") != commit:
        errors.append("product feature baseline commit does not match resolved old ref")
    if str(baseline.get("tree") or "") != tree:
        errors.append("product feature baseline tree does not match resolved old ref")
    if str(identity.get("commit") or "") != commit:
        errors.append("oracle commit does not match resolved old ref")
    if str(identity.get("tree") or "") != tree:
        errors.append("oracle tree does not match resolved old ref")
    if _source_version(repo, commit) != expected_version:
        errors.append("oracle source version file does not match the approved version")

    expected_tag = str(baseline.get("tag") or "").strip()
    tag = str(identity.get("tag") or "").strip()
    if tag != expected_tag:
        errors.append("oracle tag does not match the product feature baseline")
    if expected_tag:
        try:
            tag_commit, _ = _resolve_ref(repo, expected_tag)
            if tag_commit != commit:
                errors.append(
                    "product feature baseline tag does not resolve to the approved commit"
                )
        except subprocess.CalledProcessError:
            errors.append("product feature baseline tag cannot be resolved")
    elif identity.get("tag_status") != "ABSENT_CONFIRMED":
        errors.append(
            "missing tag must be recorded as ABSENT_CONFIRMED; tags may not be fabricated"
        )

    if recognition.get("role") != "RECOGNITION_ONLY":
        errors.append("2.1.27 provenance must be recognition-only")
    if recognition.get("version") != "2.1.27":
        errors.append("recognition-only provenance version must be 2.1.27")
    if recognition.get("rule_ids") != [
        "recognition.project",
        "recognition.vendor",
        "recognition.cost_code",
    ]:
        errors.append("recognition-only provenance rule scope is invalid")
    if recognition.get("cost_code_scope") != "includes_final_automatic_contract_alignment":
        errors.append("cost-code recognition provenance omits final automatic contract alignment")
    reference_evidence = (
        recognition.get("reference_evidence")
        if isinstance(recognition.get("reference_evidence"), Mapping)
        else {}
    )
    if reference_evidence != {
        "role": "RECOGNITION_ONLY",
        "file_name": "old-reference-observations-r2.json",
        "sha256": "EB534309F72E65D6AD203A62BAABAE5FB8E7467FA979913D0D3BA75BBC2B5627",
    }:
        errors.append("recognition-only immutable reference evidence binding is invalid")

    assets = identity.get("assets")
    if not isinstance(assets, list):
        errors.append("oracle auxiliary assets must be a list")
    else:
        for index, raw in enumerate(assets):
            asset = raw if isinstance(raw, Mapping) else {}
            path = Path(str(asset.get("path") or ""))
            if not path.is_file():
                errors.append(f"asset[{index}] is missing")
                continue
            if int(asset.get("size") or -1) != path.stat().st_size:
                errors.append(f"asset[{index}] size mismatch")
            actual_sha = hashlib.sha256(path.read_bytes()).hexdigest()
            if str(asset.get("sha256") or "").casefold() != actual_sha.casefold():
                errors.append(f"asset[{index}] SHA-256 mismatch")
            signature = (
                asset.get("signature") if isinstance(asset.get("signature"), Mapping) else {}
            )
            if signature.get("status") != "Valid" or not signature.get("signer_thumbprint"):
                errors.append(f"asset[{index}] lacks valid executable signature metadata")
            if asset.get("source_commit_binding") != "UNBOUND":
                errors.append(
                    f"asset[{index}] must truthfully record the absent source-commit binding"
                )
            if asset.get("usage") != "AUXILIARY_ISOLATED_UI_ONLY":
                errors.append(f"asset[{index}] may only be used for auxiliary isolated UI evidence")
            embedded = asset.get("embedded_executable")
            if not isinstance(embedded, Mapping):
                errors.append(f"asset[{index}] lacks embedded executable identity")
                continue
            embedded_path = str(embedded.get("path") or "")
            try:
                with zipfile.ZipFile(path) as archive:
                    executable = archive.read(embedded_path)
            except (OSError, KeyError, zipfile.BadZipFile):
                errors.append(f"asset[{index}] embedded executable is unreadable")
                continue
            if int(embedded.get("size") or -1) != len(executable):
                errors.append(f"asset[{index}] embedded executable size mismatch")
            if (
                str(embedded.get("sha256") or "").casefold()
                != hashlib.sha256(executable).hexdigest()
            ):
                errors.append(f"asset[{index}] embedded executable SHA-256 mismatch")

    return {
        "valid": not errors,
        "errors": errors,
        "binding": {
            "role": expected_role,
            "evidence_mode": evidence_mode,
            "version": version,
            "commit": commit,
            "tree": tree,
            "tag": tag or None,
        },
    }


def _decision_for(identity: str, decisions: Mapping[str, Any]) -> tuple[str, dict[str, Any] | None]:
    for collection, status in (
        ("known_bug_fixes", STATUS_BUG_FIXED),
        ("approved_changes", STATUS_APPROVED),
        ("obsolete_local_architecture", STATUS_OBSOLETE_LOCAL),
    ):
        raw_entries = decisions.get(collection, [])
        if not isinstance(raw_entries, list):
            continue
        for raw in raw_entries:
            decision = raw if isinstance(raw, Mapping) else {}
            pattern = str(decision.get("pattern") or "")
            if pattern and fnmatch.fnmatchcase(identity, pattern):
                if (
                    not str(decision.get("reason") or "").strip()
                    or not str(decision.get("user_instruction_ref") or "").strip()
                ):
                    continue
                return status, dict(decision)
    return STATUS_DRIFTED, None


def _classify(
    *,
    identity: str,
    category: str,
    old: Mapping[str, Any] | None,
    current: Mapping[str, Any] | None,
    decisions: Mapping[str, Any],
) -> dict[str, Any]:
    if (
        old is not None
        and current is not None
        and old.get("fingerprint") == current.get("fingerprint")
    ):
        status, decision = STATUS_UNCHANGED, None
    else:
        status, decision = _decision_for(identity, decisions)
    return {
        "id": identity,
        "category": category,
        "status": status,
        "old_fingerprint": old.get("fingerprint") if old else None,
        "current_fingerprint": current.get("fingerprint") if current else None,
        "decision": decision,
    }


def _terminal_runtime_coverage(
    payload: Mapping[str, Any],
    *,
    old_binding: Mapping[str, Any],
    current_binding: Mapping[str, Any],
) -> tuple[set[str], set[str], list[dict[str, Any]]]:
    """Return only exact-bound, file-backed terminal evidence coverage."""

    covered_operations: set[str] = set()
    covered_scenarios: set[str] = set()
    accepted: list[dict[str, Any]] = []
    nodes = payload.get("evidence_nodes")
    iterable = nodes.values() if isinstance(nodes, Mapping) else []
    for raw in iterable:
        node = raw if isinstance(raw, Mapping) else {}
        if node.get("terminal_product_evidence") is not True:
            continue
        if node.get("old_binding") != dict(old_binding) or node.get("current_binding") != dict(
            current_binding
        ):
            continue
        descriptor = node.get("evidence")
        if not isinstance(descriptor, Mapping):
            continue
        path = Path(str(descriptor.get("path") or ""))
        if not path.is_file():
            continue
        actual = file_descriptor(path)
        if any(
            str(descriptor.get(field) or "").casefold() != str(actual[field]).casefold()
            for field in ("size", "sha256")
        ):
            continue
        operation_ids = node.get("operation_ids")
        scenario_ids = node.get("scenario_ids")
        if not isinstance(operation_ids, list) or not isinstance(scenario_ids, list):
            continue
        classification = str(node.get("classification") or STATUS_UNCHANGED)
        if classification not in {STATUS_UNCHANGED, STATUS_APPROVED, STATUS_BUG_FIXED}:
            continue
        operations = {str(item) for item in operation_ids if str(item)}
        scenarios = {str(item) for item in scenario_ids if str(item)}
        if len(operations) != len(operation_ids) or len(scenarios) != len(scenario_ids):
            continue
        covered_operations.update(operations)
        covered_scenarios.update(scenarios)
        accepted.append(
            {
                "node": str(node.get("node") or ""),
                "operation_ids": sorted(operations),
                "scenario_ids": sorted(scenarios),
                "evidence": actual,
                "status": classification,
            }
        )
    return covered_operations, covered_scenarios, accepted


def _decision_runtime_coverage(decisions: Mapping[str, Any]) -> Mapping[str, Any]:
    nodes: dict[str, Any] = {}
    for collection in ("approved_changes", "known_bug_fixes"):
        rows = decisions.get(collection)
        if not isinstance(rows, list):
            continue
        for index, raw in enumerate(rows):
            decision = raw if isinstance(raw, Mapping) else {}
            if (
                not str(decision.get("reason") or "").strip()
                or not str(decision.get("user_instruction_ref") or "").strip()
            ):
                continue
            terminal = decision.get("terminal_evidence")
            if not isinstance(terminal, Mapping):
                continue
            nodes[f"{collection}:{index}"] = {
                **dict(terminal),
                "node": str(terminal.get("node") or decision.get("user_instruction_ref") or ""),
                "classification": (
                    STATUS_APPROVED if collection == "approved_changes" else STATUS_BUG_FIXED
                ),
            }
    return {"evidence_nodes": nodes}


def build_runtime_required_manifest(
    *,
    repo: Path,
    old_ref: str,
    current_ref: str,
    contract: Mapping[str, Any],
    old_entry_inventory_path: Path,
    current_entry_inventory_path: Path,
    decisions_path: Path,
    evidence_map_path: Path,
) -> dict[str, Any]:
    """Generate the only runtime subset accepted by harness/runner/evaluator."""

    repo = repo.resolve()
    old_commit, old_tree = _resolve_ref(repo, old_ref)
    current_commit, current_tree = _resolve_ref(repo, current_ref)
    old_binding = {"commit": old_commit, "tree": old_tree}
    current_binding = {"commit": current_commit, "tree": current_tree}
    old_inventory = _load_json(old_entry_inventory_path)
    current_inventory = _load_json(current_entry_inventory_path)
    decisions = _load_json(decisions_path)
    evidence_map = _load_json(evidence_map_path)
    expected_old = build_entry_inventory(repo=repo, ref=old_commit, contract=contract)
    expected_current = build_entry_inventory(repo=repo, ref=current_commit, contract=contract)
    errors: list[str] = []
    if old_inventory != expected_old:
        errors.append("old entry inventory does not match exact source inventory")
    if current_inventory != expected_current:
        errors.append("current entry inventory does not match exact source inventory")
    if not isinstance(decisions, Mapping):
        errors.append("decisions must be an object")
        decisions = {}
    if not isinstance(evidence_map, Mapping):
        errors.append("existing evidence map must be an object")
        evidence_map = {}
    elif evidence_map.get("schema") != "costflow.existing_ui_evidence_map.v1":
        errors.append("existing evidence map schema mismatch")

    old_rows = {
        str(row.get("operation_id") or ""): row
        for row in expected_old.get("operations", [])
        if isinstance(row, Mapping)
    }
    current_rows = {
        str(row.get("operation_id") or ""): row
        for row in expected_current.get("operations", [])
        if isinstance(row, Mapping)
    }
    old_required = set(old_rows)
    current_required = set(current_rows)
    satisfied: list[dict[str, Any]] = []
    for operation_id in sorted(set(old_rows) & set(current_rows)):
        old_row = old_rows[operation_id]
        current_row = current_rows[operation_id]
        if (
            old_row.get("source") == "static_inventory"
            and current_row.get("source") == "static_inventory"
            and old_row.get("inventory_id") == current_row.get("inventory_id")
            and old_row.get("static_fingerprint") == current_row.get("static_fingerprint")
        ):
            old_required.discard(operation_id)
            current_required.discard(operation_id)
            satisfied.append(
                {
                    "identity": str(old_row.get("inventory_id") or ""),
                    "operation_id": operation_id,
                    "category": str(old_row.get("static_category") or ""),
                    "status": STATUS_UNCHANGED,
                    "reason": "exact_identity_and_fingerprint",
                }
            )

    covered_operations: set[str] = set()
    covered_scenarios: set[str] = set()
    accepted_evidence: list[dict[str, Any]] = []
    for source in (evidence_map, _decision_runtime_coverage(decisions)):
        operations, scenarios, accepted = _terminal_runtime_coverage(
            source,
            old_binding=old_binding,
            current_binding=current_binding,
        )
        covered_operations.update(operations)
        covered_scenarios.update(scenarios)
        accepted_evidence.extend(accepted)
    unknown_covered_operations = covered_operations - (set(old_rows) | set(current_rows))
    all_scenarios = {str(item.get("id") or "") for item in _expanded_scenarios(contract)}
    unknown_covered_scenarios = covered_scenarios - all_scenarios
    if unknown_covered_operations:
        errors.append("terminal evidence references unknown operation IDs")
    if unknown_covered_scenarios:
        errors.append("terminal evidence references unknown scenario IDs")
    old_required.difference_update(covered_operations)
    current_required.difference_update(covered_operations)
    scenario_required = all_scenarios - covered_scenarios
    feature_baseline = (
        contract.get("feature_baseline")
        if isinstance(contract.get("feature_baseline"), Mapping)
        else {}
    )
    reference_only = feature_baseline.get("evidence_mode") == "STATIC_REFERENCE_ONLY"
    if reference_only:
        old_required.clear()
    for accepted in accepted_evidence:
        satisfied.append(
            {
                "identity": str(accepted.get("node") or ""),
                "category": "terminal_test_evidence",
                "status": str(accepted.get("status") or STATUS_UNCHANGED),
                "reason": "exact_bound_real_test_node",
                "evidence": accepted,
                "operation_ids": list(accepted.get("operation_ids") or []),
                "scenario_ids": list(accepted.get("scenario_ids") or []),
            }
        )

    payload: dict[str, Any] = {
        "schema": RUNTIME_REQUIRED_SCHEMA,
        "ready": not errors,
        "errors": errors,
        "binding": {"old": old_binding, "current": current_binding},
        "inputs": {
            "old_entry_inventory": {
                **file_descriptor(old_entry_inventory_path),
                "binding": old_binding,
            },
            "current_entry_inventory": {
                **file_descriptor(current_entry_inventory_path),
                "binding": current_binding,
            },
            "decisions": file_descriptor(decisions_path),
            "evidence_map": file_descriptor(evidence_map_path),
        },
        "runtime_required": {
            "old": {
                "operation_ids": sorted(old_required),
                "scenario_ids": [] if reference_only else sorted(scenario_required),
            },
            "current": {
                "operation_ids": sorted(current_required),
                "scenario_ids": sorted(scenario_required),
            },
        },
        "satisfied_without_runtime": sorted(
            satisfied, key=lambda item: (str(item.get("category")), str(item.get("identity")))
        ),
    }
    payload["content_fingerprint"] = canonical_sha256(payload)
    return payload


def validate_runtime_required_manifest(
    *,
    manifest: Mapping[str, Any],
    repo: Path,
    old_ref: str,
    current_ref: str,
    contract: Mapping[str, Any],
    old_entry_inventory_path: Path,
    current_entry_inventory_path: Path,
    decisions_path: Path,
    evidence_map_path: Path,
) -> dict[str, Any]:
    expected = build_runtime_required_manifest(
        repo=repo,
        old_ref=old_ref,
        current_ref=current_ref,
        contract=contract,
        old_entry_inventory_path=old_entry_inventory_path,
        current_entry_inventory_path=current_entry_inventory_path,
        decisions_path=decisions_path,
        evidence_map_path=evidence_map_path,
    )
    if dict(manifest) != expected:
        raise ValueError("runtime-required manifest does not match generated runtime gaps")
    if expected["ready"] is not True:
        raise ValueError("runtime-required manifest inputs are not ready")
    return expected


def _semantic_control_inventory(
    evidence: Mapping[str, Any],
) -> dict[str, tuple[str, dict[str, Any]]]:
    """Return only unique static controls proven by stable runtime semantics."""

    grouped: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for raw in evidence.get("entry_operations", []):
        if not isinstance(raw, Mapping):
            continue
        operation_id = str(raw.get("operation_id") or "")
        semantic_id = str(raw.get("semantic_control_id") or "")
        if not operation_id.startswith("inventory:") or not semantic_id:
            continue
        state = dict(raw.get("state") or {}) if isinstance(raw.get("state"), Mapping) else {}
        state.pop("qt_observation", None)
        grouped.setdefault(semantic_id, []).append(
            (operation_id.removeprefix("inventory:"), {"fingerprint": _fingerprint(state)})
        )
    return {semantic_id: rows[0] for semantic_id, rows in grouped.items() if len(rows) == 1}


def _expanded_scenarios(contract: Mapping[str, Any]) -> list[dict[str, Any]]:
    expanded: list[dict[str, Any]] = []
    for raw in contract.get("runtime_scenarios", []):
        if not isinstance(raw, Mapping):
            continue
        template = str(raw.get("id") or "")
        expansion = str(raw.get("expand") or "")
        if expansion:
            values = contract.get(expansion, [])
            token = "view" if expansion == "required_views" else "import_type"
            for value in values:
                item = dict(raw)
                item["id"] = template.format(**{token: value})
                expanded.append(item)
        else:
            expanded.append(dict(raw))
    return expanded


def _validate_file_descriptor(
    descriptor: Mapping[str, Any], *, scenario: str, prefix: str
) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    path = Path(str(descriptor.get("path") or ""))
    if not path.is_file():
        return [{"scenario": scenario, "missing_path": f"{prefix}.path"}]
    if int(descriptor.get("size") or -1) != path.stat().st_size:
        errors.append({"scenario": scenario, "missing_path": f"{prefix}.size"})
    if (
        str(descriptor.get("sha256") or "").casefold()
        != hashlib.sha256(path.read_bytes()).hexdigest()
    ):
        errors.append({"scenario": scenario, "missing_path": f"{prefix}.sha256"})
    return errors


def _validate_runner_evidence(
    *,
    evidence: Mapping[str, Any],
    expected_commit: str,
    expected_tree: str,
    contract: Mapping[str, Any],
    kind: str,
    oracle_identity: Mapping[str, Any] | None = None,
    expected_entry_inventory: Mapping[str, Any] | None = None,
    expected_operation_ids: set[str] | None = None,
    expected_scenario_ids: set[str] | None = None,
    runtime_manifest_descriptor: Mapping[str, Any] | None = None,
    expected_entry_inventory_descriptor: Mapping[str, Any] | None = None,
    expected_release_version: str = RELEASE_VERSION,
) -> tuple[dict[str, Mapping[str, Any]], list[dict[str, str]]]:
    errors: list[dict[str, str]] = []
    phase = str(evidence.get("runner_phase") or ("behavior" if kind == "old" else "terminal"))
    candidate_behavior = kind == "current" and phase == "candidate_behavior"
    if (
        phase not in {"behavior", "candidate_behavior", "terminal"}
        or (kind == "old" and phase != "behavior")
        or (kind == "current" and phase == "behavior")
    ):
        errors.append({"scenario": "<schema>", "missing_path": "runner_phase"})
    expected_schema = (
        "costflow.product_candidate_behavior.runner.v1"
        if candidate_behavior
        else "costflow.product_behavior_runner.v1"
    )
    if evidence.get("schema") != expected_schema:
        errors.append({"scenario": "<schema>", "missing_path": "schema"})
    if candidate_behavior and evidence.get("evidence_type") != "candidate_behavior":
        errors.append({"scenario": "<schema>", "missing_path": "evidence_type.candidate_behavior"})
    if evidence.get("runner_kind") != kind:
        errors.append({"scenario": "<runtime_asset>", "missing_path": "runner_kind"})

    if kind == "old":
        if "binding" in evidence:
            errors.append(
                {
                    "scenario": "<runtime_asset>",
                    "missing_path": "binding.forbidden_for_unbound_runtime",
                }
            )
        source = (
            evidence.get("oracle_source")
            if isinstance(evidence.get("oracle_source"), Mapping)
            else {}
        )
        source_prefix = "oracle_source"
    else:
        source = evidence.get("binding") if isinstance(evidence.get("binding"), Mapping) else {}
        source_prefix = "binding"
    if source.get("commit") != expected_commit:
        errors.append({"scenario": "<binding>", "missing_path": f"{source_prefix}.commit"})
    if source.get("tree") != expected_tree:
        errors.append({"scenario": "<binding>", "missing_path": f"{source_prefix}.tree"})
    if candidate_behavior:
        if (
            evidence.get("execution_performed") is False
            or str(evidence.get("acceptance_status") or "").casefold() == "unverified"
            or str(evidence.get("terminal_status") or "").casefold() == "unverified"
        ):
            errors.append({"scenario": "<formal_business_binding>", "missing_path": "candidate.not_executed"})
        release_binding = (
            evidence.get("release_binding")
            if isinstance(evidence.get("release_binding"), Mapping)
            else {}
        )
        business_evidence = (
            evidence.get("business_evidence")
            if isinstance(evidence.get("business_evidence"), Mapping)
            else {}
        )
        try:
            validate_formal_business_evidence(
                release_binding=release_binding,
                business_evidence=business_evidence,
                expected_source={
                    "commit": expected_commit,
                    "tree": expected_tree,
                },
                expected_release_version=expected_release_version,
            )
        except EvidenceError:
            errors.append(
                {
                    "scenario": "<formal_business_binding>",
                    "missing_path": "release_binding.actual_input_bytes",
                }
            )
        if evidence.get("release_version") != expected_release_version:
            errors.append(
                {
                    "scenario": "<formal_business_binding>",
                    "missing_path": f"release_version.{expected_release_version}",
                }
            )

    asset_key = "source_asset" if candidate_behavior else "runtime_asset"
    runtime_asset = evidence.get(asset_key) if isinstance(evidence.get(asset_key), Mapping) else {}
    if kind == "old":
        if runtime_asset.get("source_commit_binding") != "UNBOUND":
            errors.append(
                {
                    "scenario": "<runtime_asset>",
                    "missing_path": "runtime_asset.source_commit_binding.UNBOUND",
                }
            )
        if runtime_asset.get("usage") != "AUXILIARY_ISOLATED_UI_ONLY":
            errors.append(
                {
                    "scenario": "<runtime_asset>",
                    "missing_path": "runtime_asset.usage.AUXILIARY_ISOLATED_UI_ONLY",
                }
            )
        assets = oracle_identity.get("assets") if isinstance(oracle_identity, Mapping) else None
        expected_asset = assets[0] if isinstance(assets, list) and len(assets) == 1 else {}
        package = (
            runtime_asset.get("package")
            if isinstance(runtime_asset.get("package"), Mapping)
            else {}
        )
        executable = (
            runtime_asset.get("executable")
            if isinstance(runtime_asset.get("executable"), Mapping)
            else {}
        )
        expected_executable = (
            expected_asset.get("embedded_executable")
            if isinstance(expected_asset, Mapping)
            and isinstance(expected_asset.get("embedded_executable"), Mapping)
            else {}
        )
        errors.extend(
            _validate_file_descriptor(
                package,
                scenario="<runtime_asset>",
                prefix="runtime_asset.package",
            )
        )
        for field in ("size", "sha256"):
            if (
                str(package.get(field) or "").casefold()
                != str(expected_asset.get(field) or "").casefold()
            ):
                errors.append(
                    {
                        "scenario": "<runtime_asset>",
                        "missing_path": f"runtime_asset.package.{field}",
                    }
                )
            if (
                str(executable.get(field) or "").casefold()
                != str(expected_executable.get(field) or "").casefold()
            ):
                errors.append(
                    {
                        "scenario": "<runtime_asset>",
                        "missing_path": f"runtime_asset.executable.{field}",
                    }
                )
    else:
        if runtime_asset.get("source_commit_binding") != "BOUND":
            errors.append(
                {
                    "scenario": f"<{asset_key}>",
                    "missing_path": f"{asset_key}.source_commit_binding.BOUND",
                }
            )
        expected_usage = "SOURCE_CANDIDATE_REAL_UI" if candidate_behavior else "FINAL_SIGNED_UI"
        if runtime_asset.get("usage") != expected_usage:
            errors.append(
                {
                    "scenario": f"<{asset_key}>",
                    "missing_path": f"{asset_key}.usage.{expected_usage}",
                }
            )
        for field, expected in (("commit", expected_commit), ("tree", expected_tree)):
            if runtime_asset.get(field) != expected:
                errors.append(
                    {"scenario": f"<{asset_key}>", "missing_path": f"{asset_key}.{field}"}
                )
        if candidate_behavior:
            if "signature" in runtime_asset:
                errors.append(
                    {
                        "scenario": "<source_asset>",
                        "missing_path": "source_asset.signature.forbidden",
                    }
                )
        else:
            signature = (
                runtime_asset.get("signature")
                if isinstance(runtime_asset.get("signature"), Mapping)
                else {}
            )
            if signature.get("status") != "Valid" or not signature.get("thumbprint"):
                errors.append(
                    {
                        "scenario": "<runtime_asset>",
                        "missing_path": "runtime_asset.signature.Valid",
                    }
                )
        executable = (
            runtime_asset.get("executable")
            if isinstance(runtime_asset.get("executable"), Mapping)
            else {}
        )
        errors.extend(
            _validate_file_descriptor(
                executable,
                scenario=f"<{asset_key}>",
                prefix=f"{asset_key}.executable",
            )
        )

    fixture = evidence.get("fixture") if isinstance(evidence.get("fixture"), Mapping) else {}
    fixture_path = Path(str(fixture.get("path") or ""))
    if fixture.get("schema") != "costflow.product_behavior_fixture.v1":
        errors.append({"scenario": "<fixture>", "missing_path": "fixture.schema"})
    if not str(fixture.get("fixture_id") or "").strip():
        errors.append({"scenario": "<fixture>", "missing_path": "fixture.fixture_id"})
    if not fixture_path.is_file():
        errors.append({"scenario": "<fixture>", "missing_path": "fixture.path"})
    else:
        if int(fixture.get("size") or -1) != fixture_path.stat().st_size:
            errors.append({"scenario": "<fixture>", "missing_path": "fixture.size"})
        if (
            str(fixture.get("sha256") or "").casefold()
            != hashlib.sha256(fixture_path.read_bytes()).hexdigest()
        ):
            errors.append({"scenario": "<fixture>", "missing_path": "fixture.sha256"})
        try:
            fixture_payload = _load_json(fixture_path)
        except (OSError, UnicodeError, json.JSONDecodeError):
            fixture_payload = {}
        if not isinstance(fixture_payload, Mapping) or fixture_payload.get("schema") != fixture.get(
            "schema"
        ):
            errors.append({"scenario": "<fixture>", "missing_path": "fixture.content.schema"})
        if not isinstance(fixture_payload, Mapping) or fixture_payload.get(
            "fixture_id"
        ) != fixture.get("fixture_id"):
            errors.append({"scenario": "<fixture>", "missing_path": "fixture.content.fixture_id"})

    harness = evidence.get("harness") if isinstance(evidence.get("harness"), Mapping) else {}
    if harness.get("exit_code") != 0 or harness.get("structured_real_ui") is not True:
        errors.append({"scenario": "<harness>", "missing_path": "harness.structured_real_ui"})
    isolation = evidence.get("isolation") if isinstance(evidence.get("isolation"), Mapping) else {}
    for field, expected in (
        ("disposable_profile", True),
        ("host_business_data_access", False),
        ("fixture_reset", True),
    ):
        if isolation.get(field) is not expected:
            errors.append({"scenario": "<harness>", "missing_path": f"isolation.{field}"})

    if candidate_behavior:
        lifecycle = (
            evidence.get("candidate_runtime_lifecycle")
            if isinstance(evidence.get("candidate_runtime_lifecycle"), Mapping)
            else {}
        )
        working_database = str(lifecycle.get("working_database") or "")
        template_database = str(lifecycle.get("template_database") or "")
        proofs = [
            lifecycle.get("expected_content_proof"),
            lifecycle.get("content_proof_before"),
            lifecycle.get("release_content_proof_before"),
            lifecycle.get("release_content_proof_after"),
        ]
        validated_proofs: list[dict[str, Any]] = []
        try:
            validated_proofs = [
                _validated_content_proof(proof)
                for proof in proofs
                if isinstance(proof, Mapping)
            ]
        except EvidenceError:
            validated_proofs = []
        cleanup_steps = lifecycle.get("cleanup_steps")
        expected_cleanup_steps = [
            "driver_tree",
            "taskkill_tree",
            "parent_wait",
            "listener_absence",
            "candidate_clone_drop",
            "release_content_proof",
        ]
        if (
            lifecycle.get("lifecycle_entered") is not True
            or lifecycle.get("lifecycle_exited") is not True
            or not working_database.startswith("costflow_semantic_")
            or not template_database.startswith("costflow_semantic_")
            or working_database == template_database
            or len(validated_proofs) != len(proofs)
            or not all(proof == validated_proofs[0] for proof in validated_proofs[1:])
            or not isinstance(cleanup_steps, list)
            or [str(row.get("step") or "") for row in cleanup_steps if isinstance(row, Mapping)]
            != expected_cleanup_steps
            or any(
                not isinstance(row, Mapping) or row.get("status") != "GREEN"
                for row in (cleanup_steps if isinstance(cleanup_steps, list) else [])
            )
        ):
            errors.append(
                {
                    "scenario": "<candidate_runtime_lifecycle>",
                    "missing_path": "candidate_runtime_lifecycle.closed_task_owned_clone",
                }
            )
        runtime_contract = (
            lifecycle.get("semantic_runtime_contract")
            if isinstance(lifecycle.get("semantic_runtime_contract"), Mapping)
            else {}
        )
        runtime_contract_path = Path(str(runtime_contract.get("path") or ""))
        if (
            not runtime_contract_path.is_file()
            or int(runtime_contract.get("bytes") or -1)
            != (runtime_contract_path.stat().st_size if runtime_contract_path.is_file() else -1)
            or str(runtime_contract.get("sha256") or "").lower()
            != (
                hashlib.sha256(runtime_contract_path.read_bytes()).hexdigest()
                if runtime_contract_path.is_file()
                else ""
            )
        ):
            errors.append(
                {
                    "scenario": "<candidate_runtime_lifecycle>",
                    "missing_path": "candidate_runtime_lifecycle.semantic_runtime_contract",
                }
            )
        try:
            runtime_contract_payload = _semantic_runtime_contract(
                runtime_contract_path, expected_release_version=expected_release_version,
                expected_source={"commit": expected_commit, "tree": expected_tree},
            )
        except Exception:
            runtime_contract_payload = {}
        runtime_release_identity = (
            runtime_contract_payload.get("release_identity")
            if isinstance(runtime_contract_payload, Mapping)
            and isinstance(runtime_contract_payload.get("release_identity"), Mapping)
            else {}
        )
        runtime_database_fingerprint = str(
            runtime_contract_payload.get("database_fingerprint")
            if isinstance(runtime_contract_payload, Mapping)
            else ""
        ).lower()
        if (
            not isinstance(runtime_contract_payload, Mapping)
            or runtime_contract_payload.get("schema")
            != "costflow.semantic_loopback_runtime.v1"
            or runtime_contract_payload.get("formal_terminal") is not True
            or runtime_contract_payload.get("dsn_env")
            != "COSTFLOW_PRODUCT_BEHAVIOR_RUNTIME_DSN"
            or any(
                str(runtime_release_identity.get(field) or "")
                != str(release_binding.get(field) or "")
                for field in ("commit", "tree", "source_archive_sha256")
            )
            or re.fullmatch(r"[0-9a-f]{64}", runtime_database_fingerprint) is None
            or str(runtime_release_identity.get("database_fingerprint") or "").lower()
            != runtime_database_fingerprint
        ):
            errors.append(
                {
                    "scenario": "<candidate_runtime_lifecycle>",
                    "missing_path": "candidate_runtime_lifecycle.semantic_runtime_contract.binding",
                }
            )

    entry_descriptor = (
        evidence.get("entry_inventory")
        if isinstance(evidence.get("entry_inventory"), Mapping)
        else {}
    )
    errors.extend(
        _validate_file_descriptor(
            entry_descriptor,
            scenario="<entry_inventory>",
            prefix="entry_inventory",
        )
    )
    if expected_entry_inventory_descriptor is not None:
        for field in ("path", "size", "sha256"):
            if (
                str(entry_descriptor.get(field) or "").casefold()
                != str(expected_entry_inventory_descriptor.get(field) or "").casefold()
            ):
                errors.append(
                    {
                        "scenario": "<entry_inventory>",
                        "missing_path": f"runtime_manifest.{field}",
                    }
                )
    try:
        entry_inventory = _load_json(Path(str(entry_descriptor.get("path") or "")))
    except (OSError, UnicodeError, json.JSONDecodeError):
        entry_inventory = {}
    if not isinstance(entry_inventory, Mapping) or entry_inventory.get("schema") != (
        ENTRY_INVENTORY_SCHEMA
    ):
        errors.append({"scenario": "<entry_inventory>", "missing_path": "entry_inventory.schema"})
    elif entry_inventory.get("binding") != source:
        errors.append({"scenario": "<entry_inventory>", "missing_path": "entry_inventory.binding"})
    elif not isinstance(expected_entry_inventory, Mapping) or any(
        entry_inventory.get(key) != expected_entry_inventory.get(key)
        for key in ("operations", "not_applicable_operations")
    ):
        errors.append(
            {
                "scenario": "<entry_inventory>",
                "missing_path": "entry_inventory.expected_operations_and_applicability",
            }
        )
    else:
        try:
            _operations, calculated_summary = validate_entry_operations(
                evidence.get("entry_operations"),
                entry_inventory=entry_inventory,
                contract=contract,
                kind=kind,
                phase=phase,
                expected_operation_ids=expected_operation_ids,
            )
        except EvidenceError:
            errors.append(
                {"scenario": "<entry_operations>", "missing_path": "entry_operations.GREEN"}
            )
        else:
            if evidence.get("entry_operation_summary") != calculated_summary:
                errors.append(
                    {
                        "scenario": "<entry_operations>",
                        "missing_path": "entry_operation_summary",
                    }
                )

    required_views = {str(item) for item in contract.get("required_views", [])}
    actual_views = {str(item) for item in evidence.get("views", [])}
    for missing in sorted(required_views - actual_views):
        errors.append({"scenario": "<views>", "missing_path": f"views.{missing}"})
    required_imports = {str(item) for item in contract.get("required_imports", [])}
    actual_imports = {str(item) for item in evidence.get("imports", [])}
    for missing in sorted(required_imports - actual_imports):
        errors.append({"scenario": "<imports>", "missing_path": f"imports.{missing}"})

    scenarios: dict[str, Mapping[str, Any]] = {}
    for raw in evidence.get("scenarios", []):
        if not isinstance(raw, Mapping):
            continue
        scenario_id = str(raw.get("id") or "")
        if scenario_id and scenario_id not in scenarios:
            scenarios[scenario_id] = raw
        elif scenario_id:
            errors.append({"scenario": scenario_id, "missing_path": "unique_scenario_id"})

    required_scenarios = {str(row.get("id") or ""): row for row in _expanded_scenarios(contract)}
    if expected_scenario_ids is not None:
        if not expected_scenario_ids <= set(required_scenarios):
            errors.append(
                {"scenario": "<runtime_manifest>", "missing_path": "unknown_scenario_ids"}
            )
        required_scenarios = {
            key: required_scenarios[key]
            for key in sorted(expected_scenario_ids & set(required_scenarios))
        }
    if set(scenarios) != set(required_scenarios):
        errors.append(
            {"scenario": "<runtime_manifest>", "missing_path": "exact_required_scenarios"}
        )
    if runtime_manifest_descriptor is not None and evidence.get(
        "runtime_required_manifest"
    ) != dict(runtime_manifest_descriptor):
        errors.append({"scenario": "<runtime_manifest>", "missing_path": "descriptor_binding"})

    for required in required_scenarios.values():
        scenario_id = str(required.get("id") or "")
        scenario = scenarios.get(scenario_id)
        if scenario is None:
            errors.append({"scenario": scenario_id, "missing_path": "scenario"})
            continue
        if scenario.get("status") != "PASS":
            errors.append({"scenario": scenario_id, "missing_path": "status.PASS"})
        execution = (
            scenario.get("execution") if isinstance(scenario.get("execution"), Mapping) else {}
        )
        if execution.get("driver") != "real_ui":
            errors.append({"scenario": scenario_id, "missing_path": "execution.driver.real_ui"})
        if not str(execution.get("entrypoint") or "").strip():
            errors.append({"scenario": scenario_id, "missing_path": "execution.entrypoint"})
        for field in ("actions", "observed_control_ids"):
            values = execution.get(field)
            if not isinstance(values, list) or not values:
                errors.append({"scenario": scenario_id, "missing_path": f"execution.{field}"})
        state = scenario.get("state") if isinstance(scenario.get("state"), Mapping) else {}
        for dotted_path in required.get("required_state_paths", []):
            present, _ = _path_value(state, str(dotted_path))
            if not present:
                errors.append({"scenario": scenario_id, "missing_path": str(dotted_path)})
    return scenarios, errors


def evaluate_product_behavior(
    *,
    repo: Path,
    old_ref: str,
    current_ref: str,
    oracle_identity: Mapping[str, Any],
    old_evidence: Mapping[str, Any] | None,
    current_evidence: Mapping[str, Any],
    decisions: Mapping[str, Any],
    contract: Mapping[str, Any],
    runtime_required_manifest: Mapping[str, Any] | None = None,
    runtime_required_manifest_path: Path | None = None,
    release_version: str = RELEASE_VERSION,
    expected_source: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    if release_version not in SUPPORTED_RELEASE_VERSIONS:
        raise ValueError("candidate release version is unsupported")
    repo = repo.resolve()
    old_evidence = old_evidence if isinstance(old_evidence, Mapping) else {}
    current_phase = str(current_evidence.get("runner_phase") or "terminal")
    candidate_behavior = current_phase == "candidate_behavior"
    if release_version != RELEASE_VERSION and not candidate_behavior:
        raise ValueError("explicit current release is valid only for candidate evaluation")
    old_commit, old_tree = _resolve_ref(repo, old_ref)
    current_commit, current_tree = _resolve_ref(repo, current_ref)
    if release_version != RELEASE_VERSION and expected_source is None:
        raise ValueError("current candidate evaluation requires explicit source commit/tree")
    if expected_source is not None and dict(expected_source) != {
        "commit": current_commit, "tree": current_tree,
    }:
        raise ValueError("candidate evaluation source pins do not match current ref")
    oracle = validate_oracle_identity(
        repo=repo, old_ref=old_ref, identity=oracle_identity, contract=contract
    )
    old_inventory = collect_static_inventory(repo=repo, ref=old_commit, contract=contract)
    current_inventory = collect_static_inventory(repo=repo, ref=current_commit, contract=contract)
    old_entries = {item["id"]: item for item in old_inventory["entries"]}
    current_entries = {item["id"]: item for item in current_inventory["entries"]}
    expected_old_entry_inventory = build_entry_inventory(
        repo=repo, ref=old_commit, contract=contract
    )
    expected_current_entry_inventory = build_entry_inventory(
        repo=repo, ref=current_commit, contract=contract
    )
    manifest_descriptor: Mapping[str, Any] | None = None
    if runtime_required_manifest is not None:
        if runtime_required_manifest_path is None:
            raise ValueError("runtime-required manifest path is required for evidence binding")
        if _load_json(runtime_required_manifest_path) != dict(runtime_required_manifest):
            raise ValueError("runtime-required manifest file content mismatch")
        inputs = runtime_required_manifest.get("inputs")
        if not isinstance(inputs, Mapping):
            raise ValueError("runtime-required manifest inputs are missing")
        old_inventory_path = Path(str(inputs.get("old_entry_inventory", {}).get("path") or ""))
        current_inventory_path = Path(
            str(inputs.get("current_entry_inventory", {}).get("path") or "")
        )
        decisions_path = Path(str(inputs.get("decisions", {}).get("path") or ""))
        evidence_map_path = Path(str(inputs.get("evidence_map", {}).get("path") or ""))
        validate_runtime_required_manifest(
            manifest=runtime_required_manifest,
            repo=repo,
            old_ref=old_commit,
            current_ref=current_commit,
            contract=contract,
            old_entry_inventory_path=old_inventory_path,
            current_entry_inventory_path=current_inventory_path,
            decisions_path=decisions_path,
            evidence_map_path=evidence_map_path,
        )
        if _load_json(decisions_path) != dict(decisions):
            raise ValueError("runtime-required decisions do not match evaluator decisions")
        required = runtime_required_manifest["runtime_required"]
        old_required_operations = set(required["old"]["operation_ids"])
        old_required_scenarios = set(required["old"]["scenario_ids"])
        current_required_operations = set(required["current"]["operation_ids"])
        current_required_scenarios = set(required["current"]["scenario_ids"])
        manifest_descriptor = file_descriptor(runtime_required_manifest_path)
        old_inventory_descriptor = runtime_required_manifest["inputs"]["old_entry_inventory"]
        current_inventory_descriptor = runtime_required_manifest["inputs"][
            "current_entry_inventory"
        ]
    else:
        old_required_operations = {
            str(row.get("operation_id") or "")
            for row in expected_old_entry_inventory.get("operations", [])
            if isinstance(row, Mapping)
        }
        current_required_operations = {
            str(row.get("operation_id") or "")
            for row in expected_current_entry_inventory.get("operations", [])
            if isinstance(row, Mapping)
        }
        all_scenarios = {str(row.get("id") or "") for row in _expanded_scenarios(contract)}
        old_required_scenarios = set(all_scenarios)
        current_required_scenarios = set(all_scenarios)
        old_inventory_descriptor = None
        current_inventory_descriptor = None
    if candidate_behavior:
        old_required_operations.clear()
        old_required_scenarios.clear()

    classifications: list[dict[str, Any]] = []
    old_semantic = {} if candidate_behavior else _semantic_control_inventory(old_evidence)
    current_semantic = _semantic_control_inventory(current_evidence)
    aligned_old: set[str] = set()
    aligned_current: set[str] = set()
    for semantic_id in sorted(set(old_semantic) & set(current_semantic)):
        old_identity, old_runtime = old_semantic[semantic_id]
        current_identity, current_runtime = current_semantic[semantic_id]
        if old_identity == current_identity and old_entries.get(old_identity, {}).get(
            "fingerprint"
        ) == current_entries.get(current_identity, {}).get("fingerprint"):
            continue
        aligned_old.add(old_identity)
        aligned_current.add(current_identity)
        classifications.append(
            _classify(
                identity=f"semantic-control:{semantic_id}",
                category="runtime_semantic_control",
                old=old_runtime,
                current=current_runtime,
                decisions=decisions,
            )
        )
    entry_identities = set() if candidate_behavior else set(old_entries) | set(current_entries)
    for identity in sorted(entry_identities):
        if identity in aligned_old or identity in aligned_current:
            continue
        old = old_entries.get(identity)
        current = current_entries.get(identity)
        category = str((current or old or {}).get("category") or "unknown")
        classifications.append(
            _classify(
                identity=identity,
                category=category,
                old=old,
                current=current,
                decisions=decisions,
            )
        )

    if candidate_behavior:
        old_scenarios: dict[str, Mapping[str, Any]] = {}
        old_runtime_errors: list[dict[str, str]] = []
    else:
        old_scenarios, old_runtime_errors = _validate_runner_evidence(
            evidence=old_evidence,
            expected_commit=old_commit,
            expected_tree=old_tree,
            contract=contract,
            kind="old",
            oracle_identity=oracle_identity,
            expected_entry_inventory=expected_old_entry_inventory,
            expected_operation_ids=old_required_operations,
            expected_scenario_ids=old_required_scenarios,
            runtime_manifest_descriptor=manifest_descriptor,
            expected_entry_inventory_descriptor=old_inventory_descriptor,
        )
    current_scenarios, current_runtime_errors = _validate_runner_evidence(
        evidence=current_evidence,
        expected_commit=current_commit,
        expected_tree=current_tree,
        contract=contract,
        kind="current",
        expected_entry_inventory=expected_current_entry_inventory,
        expected_operation_ids=current_required_operations,
        expected_scenario_ids=current_required_scenarios,
        runtime_manifest_descriptor=manifest_descriptor,
        expected_entry_inventory_descriptor=current_inventory_descriptor,
        expected_release_version=release_version,
    )
    runtime_errors = old_runtime_errors + current_runtime_errors
    if not candidate_behavior:
        old_fixture = (
            old_evidence.get("fixture") if isinstance(old_evidence.get("fixture"), Mapping) else {}
        )
        current_fixture = (
            current_evidence.get("fixture")
            if isinstance(current_evidence.get("fixture"), Mapping)
            else {}
        )
        for field in ("schema", "fixture_id", "size", "sha256"):
            if old_fixture.get(field) != current_fixture.get(field):
                runtime_errors.append(
                    {"scenario": "<fixture>", "missing_path": f"same_fixture.{field}"}
                )

    manifest_satisfied_scenarios = {
        str(scenario_id): str(row.get("status") or STATUS_UNCHANGED)
        for row in (
            runtime_required_manifest.get("satisfied_without_runtime", [])
            if isinstance(runtime_required_manifest, Mapping)
            else []
        )
        if isinstance(row, Mapping)
        for scenario_id in row.get("scenario_ids", [])
    }
    for required in _expanded_scenarios(contract):
        scenario_id = str(required.get("id") or "")
        identity = f"runtime:{scenario_id}"
        old_scenario = old_scenarios.get(scenario_id)
        current_scenario = current_scenarios.get(scenario_id)
        old_payload = (
            {
                "fingerprint": _fingerprint(
                    {
                        "status": old_scenario.get("status"),
                        "state": _normalized_runtime(old_scenario.get("state", {})),
                    }
                )
            }
            if old_scenario
            else None
        )
        current_payload = (
            {
                "fingerprint": _fingerprint(
                    {
                        "status": current_scenario.get("status"),
                        "state": _normalized_runtime(current_scenario.get("state", {})),
                    }
                )
            }
            if current_scenario
            else None
        )
        if scenario_id in manifest_satisfied_scenarios and not old_payload and not current_payload:
            classifications.append(
                {
                    "id": identity,
                    "category": "runtime",
                    "status": manifest_satisfied_scenarios[scenario_id],
                    "old_fingerprint": None,
                    "current_fingerprint": None,
                    "decision": None,
                    "evidence": "exact_bound_real_test_node",
                }
            )
        elif candidate_behavior and current_payload:
            classifications.append(
                {
                    "id": identity,
                    "category": "runtime",
                    "status": STATUS_UNCHANGED,
                    "old_fingerprint": None,
                    "current_fingerprint": current_payload["fingerprint"],
                    "decision": None,
                    "evidence": "exact_bound_candidate_real_ui_contract",
                }
            )
        else:
            classifications.append(
                _classify(
                    identity=identity,
                    category="runtime",
                    old=old_payload,
                    current=current_payload,
                    decisions=decisions,
                )
            )

    old_operation_rows = {
        str(row.get("operation_id") or ""): row
        for row in old_evidence.get("entry_operations", [])
        if isinstance(row, Mapping)
    }
    current_operation_rows = {
        str(row.get("operation_id") or ""): row
        for row in current_evidence.get("entry_operations", [])
        if isinstance(row, Mapping)
    }
    satisfied_operations = {
        str(operation_id): str(row.get("status") or STATUS_UNCHANGED)
        for row in (
            runtime_required_manifest.get("satisfied_without_runtime", [])
            if isinstance(runtime_required_manifest, Mapping)
            else []
        )
        if isinstance(row, Mapping)
        for operation_id in (
            [row.get("operation_id")] if row.get("operation_id") else row.get("operation_ids", [])
        )
    }
    operation_inventories = (
        (expected_current_entry_inventory,)
        if candidate_behavior
        else (expected_old_entry_inventory, expected_current_entry_inventory)
    )
    all_operation_ids = {
        str(row.get("operation_id") or "")
        for inventory in operation_inventories
        for row in inventory.get("operations", [])
        if isinstance(row, Mapping)
    }
    operation_matrix: list[dict[str, Any]] = []
    old_not_applicable = {
        str(row.get("operation_id") or ""): row
        for row in expected_old_entry_inventory.get("not_applicable_operations", [])
        if isinstance(row, Mapping)
    }
    current_not_applicable = {
        str(row.get("operation_id") or ""): row
        for row in expected_current_entry_inventory.get("not_applicable_operations", [])
        if isinstance(row, Mapping)
    }
    not_applicable_ids = (
        set(current_not_applicable)
        if candidate_behavior
        else set(old_not_applicable) | set(current_not_applicable)
    )
    for operation_id in sorted(not_applicable_ids):
        old_exclusion = old_not_applicable.get(operation_id)
        current_exclusion = current_not_applicable.get(operation_id)
        matches = (
            current_exclusion is not None
            if candidate_behavior
            else old_exclusion is not None and old_exclusion == current_exclusion
        )
        exclusion = current_exclusion if candidate_behavior else old_exclusion
        classification = {
            "id": f"operation:{operation_id}",
            "category": "entry_operation",
            "status": STATUS_APPROVED if matches else STATUS_UNRESOLVED,
            "old_fingerprint": (
                None
                if candidate_behavior
                else _fingerprint(old_exclusion)
                if old_exclusion
                else None
            ),
            "current_fingerprint": _fingerprint(current_exclusion) if current_exclusion else None,
            "decision": (
                str(exclusion.get("user_instruction_ref") or "") if matches and exclusion else None
            ),
            "evidence": (
                "current_candidate_not_applicable"
                if matches and candidate_behavior
                else "confirmed_not_applicable"
                if matches
                else "applicability_mismatch"
            ),
        }
        classifications.append(classification)
        operation_matrix.append(
            {
                "operation_id": operation_id,
                "status": classification["status"],
                "applicability": "NOT_APPLICABLE" if matches else "MISMATCH",
                "reason": str((exclusion or {}).get("reason") or ""),
                "user_instruction_ref": str((exclusion or {}).get("user_instruction_ref") or ""),
            }
        )
    for operation_id in sorted(all_operation_ids):
        old_row = old_operation_rows.get(operation_id)
        current_row = current_operation_rows.get(operation_id)
        if operation_id in satisfied_operations and old_row is None and current_row is None:
            classification = {
                "id": f"operation:{operation_id}",
                "category": "entry_operation",
                "status": satisfied_operations[operation_id],
                "old_fingerprint": None,
                "current_fingerprint": None,
                "decision": None,
                "evidence": "satisfied_without_runtime",
            }
        elif candidate_behavior and current_row is not None:
            classification = {
                "id": f"operation:{operation_id}",
                "category": "entry_operation",
                "status": STATUS_UNCHANGED,
                "old_fingerprint": None,
                "current_fingerprint": _fingerprint(
                    _normalized_runtime(current_row.get("state", {}))
                ),
                "decision": None,
                "evidence": "exact_bound_candidate_real_ui_contract",
            }
        else:
            classification_identity = (
                operation_id.removeprefix("inventory:")
                if operation_id.startswith("inventory:")
                else f"operation:{operation_id}"
            )
            classification = _classify(
                identity=classification_identity,
                category="entry_operation",
                old=(
                    {"fingerprint": _fingerprint(_normalized_runtime(old_row.get("state", {})))}
                    if old_row
                    else None
                ),
                current=(
                    {"fingerprint": _fingerprint(_normalized_runtime(current_row.get("state", {})))}
                    if current_row
                    else None
                ),
                decisions=decisions,
            )
        classifications.append(classification)
        measurements = (
            current_row.get("measurements", []) if isinstance(current_row, Mapping) else []
        )
        operation_matrix.append(
            {
                "operation_id": operation_id,
                "status": classification["status"],
                **(
                    {
                        "stable_ms": max(
                            (
                                float(row.get("stable_ms") or 0)
                                for row in measurements
                                if isinstance(row, Mapping)
                            ),
                            default=0.0,
                        )
                    }
                    if current_phase == "terminal"
                    else {}
                ),
            }
        )

    signed_gui_action_manifest: dict[str, Any] | None = None
    signed_gui_input_binding: dict[str, Any] | None = None
    signed_gui_release_scope = {str(value) for value in contract.get("required_views", [])} == set(
        SIGNED_GUI_REQUIRED_VIEWS
    ) and {str(value) for value in contract.get("required_imports", [])} == set(
        SIGNED_GUI_REQUIRED_IMPORTS
    )
    if candidate_behavior and signed_gui_release_scope:
        try:
            signed_gui_action_manifest = build_action_manifest(
                operation_manifest=expected_current_entry_inventory,
                candidate_operation_matrix=operation_matrix,
            )
        except SignedGuiAcceptanceError as exc:
            runtime_errors.append(
                {
                    "scenario": "<signed-gui-action-manifest>",
                    "missing_path": str(exc),
                }
            )
        fixture_descriptor = (
            current_evidence.get("fixture")
            if isinstance(current_evidence.get("fixture"), Mapping)
            else None
        )
        if all(
            isinstance(value, Mapping)
            for value in (
                fixture_descriptor,
                manifest_descriptor,
                current_inventory_descriptor,
            )
        ):
            fixture_path = Path(str(fixture_descriptor.get("path") or ""))
            try:
                fixture_payload = _load_json(fixture_path)
            except (OSError, UnicodeError, ValueError):
                fixture_payload = {}
            declarations = fixture_payload.get("signed_gui_import_fixtures")
            identities = {
                (
                    str(row.get("import_type") or ""),
                    str(row.get("form_key") or "").strip().casefold(),
                )
                for row in declarations
                if isinstance(row, Mapping)
            } if isinstance(declarations, list) else set()
            expected_identities = {
                *((import_type, "") for import_type in SIGNED_GUI_REQUIRED_IMPORTS - {"source_ramp"}),
                *(("source_ramp", form_key) for form_key in SIGNED_GUI_RAMP_FORMS),
            }
            if identities == expected_identities and len(declarations) == len(identities):
                signed_gui_input_binding = {
                    "candidate_fixture": dict(fixture_descriptor),
                    "runtime_required_manifest": dict(manifest_descriptor),
                    "operation_manifest": dict(current_inventory_descriptor),
                }
            else:
                runtime_errors.append(
                    {
                        "scenario": "<signed-gui-input-binding>",
                        "missing_path": "candidate_fixture.signed_gui_import_fixtures",
                    }
                )

    for error in runtime_errors:
        classifications.append(
            {
                "id": f"runtime-evidence:{error['scenario']}:{error['missing_path']}",
                "category": "runtime_evidence",
                "status": STATUS_UNRESOLVED,
                "old_fingerprint": None,
                "current_fingerprint": None,
                "decision": None,
            }
        )

    counts = {status: 0 for status in STATUSES}
    for item in classifications:
        counts[item["status"]] += 1
    scan_errors = [
        *([] if candidate_behavior else old_inventory["errors"]),
        *current_inventory["errors"],
        *([] if candidate_behavior else expected_old_entry_inventory.get("scan_errors", [])),
        *expected_current_entry_inventory.get("scan_errors", []),
    ]
    accepted_statuses = {
        STATUS_UNCHANGED,
        STATUS_APPROVED,
        STATUS_BUG_FIXED,
        STATUS_OBSOLETE_LOCAL,
    }
    operation_covered = sum(1 for row in operation_matrix if row.get("status") in accepted_statuses)
    operation_required = len(operation_matrix)
    scenario_classifications = [row for row in classifications if row.get("category") == "runtime"]
    scenario_covered = sum(
        1 for row in scenario_classifications if row.get("status") in accepted_statuses
    )
    scenario_required = len(_expanded_scenarios(contract))
    coverage = {
        "operations": {
            "required": operation_required,
            "covered": operation_covered,
            "percent": (
                int(operation_covered * 100 / operation_required) if operation_required else 100
            ),
        },
        "scenarios": {
            "required": scenario_required,
            "covered": scenario_covered,
            "percent": (
                int(scenario_covered * 100 / scenario_required) if scenario_required else 100
            ),
        },
    }
    behavior_ready = (
        oracle["valid"]
        and not scan_errors
        and not runtime_errors
        and counts[STATUS_DRIFTED] == 0
        and counts[STATUS_UNRESOLVED] == 0
        and coverage["operations"]["percent"] == 100
        and coverage["scenarios"]["percent"] == 100
    )
    if candidate_behavior:
        return {
            "schema": "costflow.product_candidate_behavior.report.v1",
            "gate_name": "PRODUCT_CANDIDATE_BEHAVIOR_GATE",
            "evidence_type": "candidate_behavior",
            "evidence_phase": "candidate_behavior",
            "status": "GREEN" if behavior_ready else "RED",
            "candidate_behavior_ready": behavior_ready,
            "ready": behavior_ready,
            "oracle": oracle,
            "release_version": current_evidence.get("release_version"),
            "release_binding": (
                dict(current_evidence["release_binding"])
                if isinstance(current_evidence.get("release_binding"), Mapping)
                else {}
            ),
            "business_evidence": (
                dict(current_evidence["business_evidence"])
                if isinstance(current_evidence.get("business_evidence"), Mapping)
                else {}
            ),
            "references": {
                "feature_inventory": dict(contract.get("feature_baseline") or {}),
                "recognition": dict(contract.get("recognition_provenance") or {}),
            },
            "binding": {
                "old": {"commit": old_commit, "tree": old_tree},
                "current": {"commit": current_commit, "tree": current_tree},
            },
            "coverage": coverage,
            "counts": counts,
            "old_feature_total": len(old_entries) + scenario_required,
            "current_feature_total": len(current_entries) + scenario_required,
            "scan_errors": scan_errors,
            "runtime_evidence_errors": runtime_errors,
            "runtime_required_manifest": manifest_descriptor,
            "entry_operation_matrix": operation_matrix,
            "signed_gui_action_manifest": signed_gui_action_manifest,
            "signed_gui_input_binding": signed_gui_input_binding,
            "classifications": classifications,
            "differences": [item for item in classifications if item["status"] != STATUS_UNCHANGED],
        }
    performance_ready = behavior_ready and current_phase == "terminal"
    return {
        "schema": "costflow.product_behavior_and_performance.report.v1",
        "gate_name": "PRODUCT_BEHAVIOR_AND_PERFORMANCE_GATE",
        "performance_target": ("2.2.2_exact_h" if performance_ready else "PENDING_FINAL_H"),
        "oracle_performance_usage": "REFERENCE_ONLY_NOT_MEASURED",
        "behavior_ready": behavior_ready,
        "performance_ready": performance_ready,
        "ready": behavior_ready and performance_ready,
        "oracle": oracle,
        "binding": {
            "old": {"commit": old_commit, "tree": old_tree},
            "current": {"commit": current_commit, "tree": current_tree},
        },
        "counts": counts,
        "old_feature_total": len(old_entries) + len(_expanded_scenarios(contract)),
        "current_feature_total": len(current_entries) + len(_expanded_scenarios(contract)),
        "scan_errors": scan_errors,
        "runtime_evidence_errors": runtime_errors,
        "runtime_required_manifest": manifest_descriptor,
        "entry_operation_matrix": operation_matrix,
        "slowest_top_n": (
            current_evidence.get("entry_operation_summary", {}).get("slowest_top_n", [])
            if current_phase == "terminal"
            and isinstance(current_evidence.get("entry_operation_summary"), Mapping)
            else []
        ),
        "classifications": classifications,
        "differences": [item for item in classifications if item["status"] != STATUS_UNCHANGED],
    }


def _write_report(path: Path, report: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    evaluate = subparsers.add_parser("evaluate", help="evaluate source and UI-runner parity")
    evaluate.add_argument("--repo", type=Path, default=ROOT)
    evaluate.add_argument("--old-ref", required=True)
    evaluate.add_argument("--current-ref", required=True)
    evaluate.add_argument("--release-version", choices=SUPPORTED_RELEASE_VERSIONS, default=RELEASE_VERSION)
    evaluate.add_argument("--source-commit", default="")
    evaluate.add_argument("--source-tree", default="")
    evaluate.add_argument("--oracle-identity", type=Path, required=True)
    evaluate.add_argument("--old-evidence", type=Path)
    evaluate.add_argument("--current-evidence", type=Path, required=True)
    evaluate.add_argument("--decisions", type=Path, required=True)
    evaluate.add_argument("--contract", type=Path, default=DEFAULT_CONTRACT)
    evaluate.add_argument("--runtime-required-manifest", type=Path)
    evaluate.add_argument("--output", type=Path, required=True)
    inventory = subparsers.add_parser(
        "entry-inventory", help="generate exact-ref UI entry inventory"
    )
    inventory.add_argument("--repo", type=Path, default=ROOT)
    inventory.add_argument("--ref", required=True)
    inventory.add_argument("--contract", type=Path, default=DEFAULT_CONTRACT)
    inventory.add_argument("--output", type=Path, required=True)
    runtime_required = subparsers.add_parser(
        "runtime-required", help="generate exact-bound runtime gap manifest"
    )
    runtime_required.add_argument("--repo", type=Path, default=ROOT)
    runtime_required.add_argument("--old-ref", required=True)
    runtime_required.add_argument("--current-ref", required=True)
    runtime_required.add_argument("--contract", type=Path, default=DEFAULT_CONTRACT)
    runtime_required.add_argument("--old-entry-inventory", type=Path, required=True)
    runtime_required.add_argument("--current-entry-inventory", type=Path, required=True)
    runtime_required.add_argument("--decisions", type=Path, required=True)
    runtime_required.add_argument("--evidence-map", type=Path, required=True)
    runtime_required.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "entry-inventory":
        inventory = build_entry_inventory(
            repo=args.repo,
            ref=args.ref,
            contract=_load_json(args.contract),
        )
        _write_report(args.output, inventory)
        return 0 if inventory["ready"] else 1
    if args.command == "runtime-required":
        manifest = build_runtime_required_manifest(
            repo=args.repo,
            old_ref=args.old_ref,
            current_ref=args.current_ref,
            contract=_load_json(args.contract),
            old_entry_inventory_path=args.old_entry_inventory,
            current_entry_inventory_path=args.current_entry_inventory,
            decisions_path=args.decisions,
            evidence_map_path=args.evidence_map,
        )
        _write_report(args.output, manifest)
        return 0 if manifest["ready"] else 1
    if args.command != "evaluate":
        raise AssertionError(f"unexpected command: {args.command}")
    runtime_manifest = (
        _load_json(args.runtime_required_manifest)
        if args.runtime_required_manifest is not None
        else None
    )
    report = evaluate_product_behavior(
        repo=args.repo,
        old_ref=args.old_ref,
        current_ref=args.current_ref,
        oracle_identity=_load_json(args.oracle_identity),
        old_evidence=(_load_json(args.old_evidence) if args.old_evidence is not None else {}),
        current_evidence=_load_json(args.current_evidence),
        decisions=_load_json(args.decisions),
        contract=_load_json(args.contract),
        runtime_required_manifest=runtime_manifest,
        runtime_required_manifest_path=args.runtime_required_manifest,
        release_version=args.release_version,
        expected_source=(
            {"commit": args.source_commit, "tree": args.source_tree}
            if args.source_commit or args.source_tree else None
        ),
    )
    _write_report(args.output, report)
    digest = hashlib.sha256(args.output.read_bytes()).hexdigest()
    print(
        json.dumps(
            {
                "ready": report["ready"],
                "output": str(args.output),
                "sha256": digest,
                "counts": report["counts"],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
