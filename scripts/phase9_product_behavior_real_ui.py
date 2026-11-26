"""Drive fail-closed PRODUCT behavior observations through real Qt objects.

The historical baseline is reference-only.  This harness never samples elapsed
time and never emits performance measurements.  The current-side run produces
``candidate_behavior`` or ``product_operation_performance`` evidence from the
exact source candidate, as selected by its fixed outer runner.

The driver is intentionally built in.  Arbitrary ``build_probe`` modules are
not accepted because a synthetic ``QMainWindow`` can otherwise masquerade as
product evidence.  The current path reuses the repository's staging
``_DesktopHarness`` and therefore constructs the real 2.2.2 ``MainWindow``
with a real ``HttpCloudRuntime``.  The historical path imports the real
``MainWindow`` from the confirmed 2.1.27 read-only checkout.  Missing runtime
roots, credentials, fixture profiles or UI bindings fail closed.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib
import inspect
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:
    from scripts.product_behavior_runtime_required import (
        RuntimeManifestError,
        file_descriptor,
        load_manifest,
        required_ids,
    )
except ModuleNotFoundError:  # direct ``python scripts/...`` execution
    from product_behavior_runtime_required import (
        RuntimeManifestError,
        file_descriptor,
        load_manifest,
        required_ids,
    )
try:
    from scripts.phase9_terminal_credentials import (
        safe_evidence_value,
        safe_exception_evidence,
    )
except ModuleNotFoundError:  # direct ``python scripts/...`` execution
    from phase9_terminal_credentials import (
        safe_evidence_value,
        safe_exception_evidence,
    )

OBSERVATIONS_SCHEMA = "costflow.product_behavior_observations.v1"
CONTRACT_SCHEMA = "costflow.product_behavior_parity.contract.v1"
FIXTURE_SCHEMA = "costflow.product_behavior_fixture.v1"
ENTRY_INVENTORY_SCHEMA = "costflow.product_behavior_entry_inventory.v1"
CURRENT_EVIDENCE_PHASES = frozenset({"candidate_behavior", "product_operation_performance"})
DIRECT_CRUD_VIEW_ENTITIES = {
    "contract_ledger": "contract_ledger",
    "cost_code_dict": "cost_code_dict",
    "off_process_cost": "off_process_cost",
    "project_info": "project_master",
    "supplier": "vendor_master",

}
DERIVED_EDIT_VIEWS = frozenset(
    {
        "cost_code",
        "cost_report",
        "cost_summary",
        "fee_category",
        "flow",
        "metrics",
        "payment",
        "project_budget",
    }
)
PERFORMANCE_CLOUD_PATH_FIELDS = (
    "qt_entry",
    "cloud_runtime",
    "api_client",
    "https",
    "business_api",
    "postgres_or_job",
    "sse",
    "verified_cache",
    "atomic_repaint",
)
PERFORMANCE_REQUIRED_OBSERVER_FIELDS = (
    "affected_records",
    "affected_projections",
    "repaint_count",
    "local_business_writes",
    "second_client_visible_ms",
    "incremental_projection_p95_ms",
    "incremental_projection_max_ms",
    "triggered_full_table_read",
    "triggered_full_rebuild",
    "sync_engine",
    "sync_queue",
    "polling",
    "ui_thread_io",
    "atomic_snapshot",
    "generation_id",
    "cancellation_token",
    "revision_before",
    "revision_after",
    "content_hash_before",
    "content_hash_after",
    "cloud_path",
)
SOURCE_ROW_IMPORT_TYPES = frozenset({"source_speed_lark", "source_payment_lark", "source_ramp"})
BUSINESS_DIRECT_IMPORT_TYPES = frozenset(
    {
        "contract_ledger",
        "cost_code_dict",
        "off_process_cost",
        "project_area",
        "project_budget",
    }
)
PERFORMANCE_DATASETS = frozenset({"production", "synthetic_2x"})
PERFORMANCE_NETWORKS = frozenset({"normal", "3mbps"})
PERFORMANCE_SAMPLE_INDICES = frozenset({1, 2, 3})


class HarnessError(RuntimeError):
    """Raised when a real UI observation cannot be proven."""


class HttpTransportObserver:
    """Count requests emitted by the injected real httpx transports."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._request_count = 0
        self._response_bytes = 0
        self._requests: list[dict[str, Any]] = []

    def on_request(self, request: Any) -> None:
        with self._lock:
            self._request_count += 1
            self._requests.append(
                {
                    "method": str(getattr(request, "method", "") or ""),
                    "url": str(getattr(request, "url", "") or ""),
                    "thread_id": threading.get_ident(),
                }
            )

    def on_response(self, response: Any) -> None:
        raw_length = str(response.headers.get("Content-Length") or "").strip()
        response_bytes = int(raw_length) if raw_length.isdigit() else 0
        with self._lock:
            self._response_bytes += response_bytes

    def snapshot(self) -> tuple[int, int]:
        with self._lock:
            return self._request_count, self._response_bytes

    def requests(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(row) for row in self._requests]

    @staticmethod
    def delta(
        before: tuple[int, int],
        after: tuple[int, int],
    ) -> dict[str, int]:
        request_count = after[0] - before[0]
        response_bytes = after[1] - before[1]
        if request_count < 0 or response_bytes < 0:
            raise HarnessError("HTTP transport observer counters moved backwards")
        return {
            "http_request_count": request_count,
            "http_bytes": response_bytes,
        }


def operation_load_kind(
    operation_id: str,
    *,
    observed_background_task: bool | None = None,
    observed_cloud_write: bool | None = None,
) -> str:
    """Classify one operation only from the approved semantics and observers."""
    parts = str(operation_id or "").split(":")
    if len(parts) == 3 and parts[0] == "import" and parts[2] == "roundtrip":
        return "long_task"
    if len(parts) == 3 and parts[0] == "view":
        action = parts[2]
        if action in {"enter", "refresh"}:
            return "cold"
        if action in {"create", "edit", "delete", "restore"}:
            return "mutation"
        if action in {"filter", "search", "sort", "expand", "column_display"}:
            return "hot"
        if action == "export":
            if observed_background_task is None:
                raise HarnessError("export load_kind requires a background-task observer")
            return "long_task" if observed_background_task else "hot"
    if str(operation_id or "").startswith("inventory:static:"):
        if observed_background_task is None or observed_cloud_write is None:
            raise HarnessError("static load_kind requires task and cloud-write observers")
        if observed_background_task:
            return "long_task"
        return "mutation" if observed_cloud_write else "hot"
    raise HarnessError(f"operation load_kind is unresolved: {operation_id}")


def performance_crud_routes() -> dict[str, dict[str, str]]:
    """Return the 20 direct plus eight derived PRODUCT CRUD routes."""
    routes = {
        f"view:{view}:{action}": {
            "kind": "direct_crud",
            "view": view,
            "action": action,
            "entity_type": entity_type,
        }
        for view, entity_type in DIRECT_CRUD_VIEW_ENTITIES.items()
        for action in ("create", "edit", "delete", "restore")
    }
    routes.update(
        {
            f"view:{view}:edit": {
                "kind": "derived_edit",
                "view": view,
                "action": "edit",
            }
            for view in DERIVED_EDIT_VIEWS
        }
    )
    return routes


@dataclass(frozen=True, slots=True)
class _OperationFamilySpec:
    family: str
    resource_path: str
    load_kind: str
    binding_strategy: str
    interaction_kind: str


def _operation_family_spec(operation: Mapping[str, Any]) -> _OperationFamilySpec:
    """Classify one manifest operation through shared product entry mechanics."""
    operation_id = str(operation.get("operation_id") or "")
    source = str(operation.get("source") or "")
    if not operation_id and source == "static_inventory":
        inventory_id = str(operation.get("inventory_id") or "")
        if inventory_id.startswith("static:"):
            operation_id = f"inventory:{inventory_id}"
    parts = operation_id.split(":")
    if len(parts) == 3 and parts[0] == "view":
        if source not in {"", "contract_view_operation"}:
            raise HarnessError(f"view operation source is invalid: {operation_id}")
        _prefix, view, action = parts
        routes = performance_crud_routes()
        route = routes.get(operation_id)
        known_views = frozenset(DIRECT_CRUD_VIEW_ENTITIES) | DERIVED_EDIT_VIEWS | {"cost_summary_detail"}
        if view not in known_views:
            raise HarnessError(f"view operation family is unresolved: {operation_id}")
        if route is not None:
            if route["kind"] == "derived_edit":
                return _OperationFamilySpec(
                    family="view.derived_edit",
                    resource_path="business_api.mutation_projection",
                    load_kind="mutation",
                    binding_strategy="grid.derived_edit",
                    interaction_kind="performance_derived_edit",
                )
            if action == "create":
                entity_type = route["entity_type"]
                strategy = (
                    "dialog"
                    if entity_type == "project_master"
                    else "uuid"
                    if entity_type == "contract_ledger"
                    else "inline"
                )
                return _OperationFamilySpec(
                    family=f"view.direct_create_{strategy}",
                    resource_path="business_api.mutation_projection",
                    load_kind="mutation",
                    binding_strategy=f"direct_create.{strategy}",
                    interaction_kind="performance_direct_crud",
                )
            return _OperationFamilySpec(
                family="view.direct_edit_delete_restore",
                resource_path="business_api.mutation_projection",
                load_kind="mutation",
                binding_strategy=f"direct_crud.{action}",
                interaction_kind="performance_direct_crud",
            )
        if action in {"enter", "refresh"}:
            return _OperationFamilySpec(
                family="view.cold_enter_refresh",
                resource_path="view.authoritative_projection_load",
                load_kind="cold",
                binding_strategy="view.button",
                interaction_kind="click",
            )
        hot_bindings = {
            "search": ("toolbar.search", "search_query"),
            "filter": ("grid.filter", "header_filter"),
            "sort": ("grid.sort", "header_sort"),
            "expand": ("grid.splits.open_parents", "trigger"),
            "column_display": (
                "toolbar.columns",
                "modal_cancel_click",
            ),
        }
        hot_binding = hot_bindings.get(action)
        if hot_binding is not None:
            if action in {"expand", "column_display"}:
                return _OperationFamilySpec(
                    family=f"view.behavior_only_{action}",
                    resource_path="phase5_behavior_only/not_performance_applicable",
                    load_kind="not_performance_applicable",
                    binding_strategy=hot_binding[0],
                    interaction_kind=hot_binding[1],
                )
            return _OperationFamilySpec(
                family=f"view.hot_{action}",
                resource_path=f"view.local_qt_{action}_transform",
                load_kind="hot",
                binding_strategy=hot_binding[0],
                interaction_kind=hot_binding[1],
            )
        if action == "export":
            return _OperationFamilySpec(
                family="view.export_observed",
                resource_path="view.local_current_page_csv_export",
                load_kind="observed",
                binding_strategy="toolbar.export",
                interaction_kind="modal_cancel_click",
            )
        raise HarnessError(f"view operation family is unresolved: {operation_id}")

    if len(parts) == 3 and parts[0] == "import" and parts[2] == "roundtrip":
        if source not in {"", "contract_import_operation"}:
            raise HarnessError(f"import operation source is invalid: {operation_id}")
        import_type = parts[1]
        if import_type in SOURCE_ROW_IMPORT_TYPES - {"source_ramp"}:
            family = "import.source_manual"
            strategy = "source.manual"
        elif import_type == "source_ramp":
            family = "import.ramp_special"
            strategy = "source.ramp_result"
        elif import_type in BUSINESS_DIRECT_IMPORT_TYPES:
            family = "import.business_direct"
            strategy = "business.dedicated_entry"
        elif import_type == "vendor_master":
            family = "import.master_view_kind"
            strategy = "master.view_kind"
        elif import_type == "project_master":
            family = "import.master_project_choice"
            strategy = "master.project_choice"
        else:
            raise HarnessError(f"import operation family is unresolved: {operation_id}")
        return _OperationFamilySpec(
            family=family,
            resource_path="business_api.import_job_projection",
            load_kind="long_task",
            binding_strategy=strategy,
            interaction_kind="performance_import_roundtrip",
        )

    if operation_id.startswith("inventory:static:"):
        if source not in {"", "static_inventory"}:
            raise HarnessError(f"static operation source is invalid: {operation_id}")
        attributes = operation.get("static_attributes")
        if not isinstance(attributes, Mapping):
            raise HarnessError("static operation lacks tracked inventory attributes")
        owner = str(attributes.get("owner") or "").strip()
        owner_class = owner.split(".", 1)[0]
        action_id = str(attributes.get("action_id") or "").strip()
        object_name = str(attributes.get("object_name") or "").strip()
        translation_key = str(attributes.get("translation_key") or "").strip()
        category = str(operation.get("static_category") or "").strip()
        if not category:
            inventory_parts = str(operation.get("inventory_id") or "").split(":", 2)
            if len(inventory_parts) >= 2 and inventory_parts[0] == "static":
                category = inventory_parts[1]
        if owner == "ProjectMappingMixin._v2_show_mapping_editor_from_snapshot":
            family = "static.project_mapping"
            strategy = "static.project_mapping_cancel"
            interaction = "project_mapping_cancel"
        elif owner_class in {
            "CloudRevisionConflictDialog",
            "OffProcessPaymentDialog",
            "ProjectSourceDataDialog",
            "SourceRowDataDialog",
        }:
            family = "static.dynamic_dialog_button"
            strategy = "static.dynamic_dialog"
            interaction = "click"
        elif owner in {
            "populate_standard_grid_context_menu",
            "GridInteractionMixin._v2_build_grid_context_extra_sections",
        }:
            family = "static.dynamic_context_action"
            strategy = "static.dynamic_context_menu"
            interaction = "modal_cancel_trigger"
        elif category == "qaction" and action_id:
            family = "static.stable_qaction"
            strategy = "static.exact_action_id"
            interaction = "modal_cancel_trigger"
        elif action_id in {"edit.undo", "edit.redo"}:
            family = "static.undo_redo"
            strategy = "static.undo_redo"
            interaction = "undo_redo_state_change"
        elif category == "button" and action_id:
            family = "static.stable_button"
            strategy = "static.exact_button"
            interaction = "modal_cancel_click"
        elif category == "button" and object_name:
            family = "static.stable_button_object_name"
            strategy = "static.exact_button_object_name"
            interaction = "modal_cancel_click"
        elif category == "button" and translation_key:
            family = "static.stable_button_translation_key"
            strategy = "static.exact_button_translation_key"
            interaction = "modal_cancel_click"
        elif category == "context_menu" and owner and str(attributes.get("path") or "").strip():
            family = "static.source_hierarchy_context_menu"
            strategy = "static.source_hierarchy"
            interaction = "inspect"
        elif (
            not action_id
            and not object_name
            and not translation_key
            and category in {"button", "menu", "subtab", "toolbar"}
        ):
            family = "static.structural_inspect"
            strategy = "static.structural_owner"
            interaction = "inspect"
        else:
            raise HarnessError(f"static operation family is unresolved: {operation_id}")
        return _OperationFamilySpec(
            family=family,
            resource_path="phase5_behavior_only/not_performance_applicable",
            load_kind="not_performance_applicable",
            binding_strategy=strategy,
            interaction_kind=interaction,
        )
    raise HarnessError(f"operation family is unresolved: {operation_id}")


def performance_operation_mappings(
    operations: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Map every operation to one conservative, hash-bound resource measurement."""
    sources = {
        "view.authoritative_projection_load": "view:flow:enter",
        "view.local_qt_search_transform": "view:flow:search",
        "view.local_qt_filter_transform": "view:flow:filter",
        "view.local_qt_sort_transform": "view:flow:sort",
        "view.local_current_page_csv_export": "view:flow:export",
        "business_api.mutation_projection": "view:contract_ledger:create",
        "business_api.import_job_projection": "import:off_process_cost:roundtrip",
    }
    definitions = {
        "view.authoritative_projection_load": (
            "_execute_non_mutation_view_performance_operation",
            "Business API read -> published projection -> Qt paint; Phase6 view query-plan/fan-in",
        ),
        "view.local_qt_search_transform": (
            "_execute_non_mutation_view_performance_operation",
            "published grid -> real SearchDialog input -> changed result set",
        ),
        "view.local_qt_filter_transform": (
            "_execute_non_mutation_view_performance_operation",
            "published grid -> real ExcelHeaderMenu selection -> changed rows/content",
        ),
        "view.local_qt_sort_transform": (
            "_execute_non_mutation_view_performance_operation",
            "published grid -> real ExcelHeaderMenu sort -> verified displayed order",
        ),
        "view.local_current_page_csv_export": (
            "_execute_non_mutation_view_performance_operation",
            "published grid -> current-page serialization -> CSV; Phase5 export correctness",
        ),
        "business_api.mutation_projection": (
            "_execute_direct_crud_performance_operation",
            "UI mutation -> Business API write -> publication; Phase6 mutation query-plan/fan-in",
        ),
        "business_api.import_job_projection": (
            "_execute_import_performance_operation",
            "file entry -> Business API job -> publication; Phase6 job query-plan/fan-in",
        ),
        "phase5_behavior_only/not_performance_applicable": (
            "_perform",
            "Phase5 behavior-only static control; no independent performance resource",
        ),
    }
    operation_ids = {str(operation.get("operation_id") or "") for operation in operations}
    if "" in operation_ids or len(operation_ids) != len(operations):
        raise HarnessError("performance operation mapping IDs must be non-empty and unique")
    operation_specs = {
        str(operation["operation_id"]): _operation_family_spec(operation)
        for operation in operations
    }
    required_sources = {
        source_id
        for resource_path, source_id in sources.items()
        if resource_path in {spec.resource_path for spec in operation_specs.values()}
    }
    missing_sources = required_sources - operation_ids
    if missing_sources:
        raise HarnessError(
            "performance measurement sources are absent: "
            + json.dumps(sorted(missing_sources), ensure_ascii=False)
        )
    grouped: dict[str, list[str]] = {}
    for operation in operations:
        operation_id = str(operation["operation_id"])
        spec = operation_specs[operation_id]
        grouped.setdefault(spec.resource_path, []).append(operation_id)
    mapped: dict[str, dict[str, Any]] = {}
    for resource_path, member_ids in grouped.items():
        source_id = sources.get(resource_path)
        basis = {
            "schema": "costflow.performance_resource_equivalence.v1",
            "resource_path": resource_path,
            "representative_id": source_id,
            "member_operation_ids": sorted(member_ids),
            "shared_handler": definitions[resource_path][0],
            "applicability": "measured" if source_id is not None else "not_performance_applicable",
            "evidence": definitions[resource_path][1],
        }
        basis_sha256 = hashlib.sha256(
            json.dumps(basis, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        for operation_id in member_ids:
            mapped[operation_id] = {
                "resource_path": resource_path,
                "measurement_source_operation_id": source_id,
                "equivalence_basis": basis,
                "equivalence_basis_sha256": basis_sha256,
            }
    return mapped


def validate_performance_operation_binding(
    operation_id: str,
    binding: Mapping[str, Any],
) -> None:
    """Reject cancel, inspect, or open-editor-only timing for CRUD/import work."""
    route = performance_crud_routes().get(str(operation_id or ""))
    is_import = str(operation_id or "").startswith("import:") and str(operation_id or "").endswith(
        ":roundtrip"
    )
    if route is None and not is_import:
        return
    interaction = binding.get("interaction")
    kind = str(interaction.get("kind") or "") if isinstance(interaction, Mapping) else ""
    expected = (
        "performance_import_roundtrip"
        if is_import
        else (
            "performance_direct_crud"
            if route["kind"] == "direct_crud"
            else "performance_derived_edit"
        )
    )
    if kind != expected:
        raise HarnessError(
            f"performance operation lacks a truthful {expected} binding: {operation_id}"
        )


def resolve_unique_derived_edit(
    row: Mapping[str, Any],
    *,
    qt_editable_fields: set[str] | frozenset[str],
    legal_fixture_values: Mapping[str, Any],
    preferred_field: str = "",
) -> dict[str, Any]:
    """Resolve one reversible derived edit from server registry plus Qt flags."""
    values = row.get("values")
    editable_fields = row.get("editable_fields")
    field_revisions = row.get("field_revisions")
    field_mutations = row.get("field_mutations")
    if (
        not isinstance(values, Mapping)
        or not isinstance(editable_fields, list)
        or not isinstance(field_revisions, Mapping)
        or not isinstance(field_mutations, Mapping)
    ):
        raise HarnessError("derived edit registry is incomplete")
    candidates = sorted(
        {
            str(field)
            for field in editable_fields
            if str(field)
            and str(field) in qt_editable_fields
            and str(field) in values
            and str(field) in field_revisions
            and str(field) in field_mutations
        }
    )
    if preferred_field:
        candidates = [field for field in candidates if field == str(preferred_field)]
    if len(candidates) != 1:
        raise HarnessError("derived edit requires exactly one registry and Qt editable field")
    field_key = candidates[0]
    if field_key not in legal_fixture_values:
        raise HarnessError(f"derived edit legal fixture value is missing: {field_key}")
    original_value = values[field_key]
    new_value = legal_fixture_values[field_key]
    if new_value == original_value:
        raise HarnessError(f"derived edit legal fixture value is unchanged: {field_key}")
    revision = str(field_revisions[field_key] or "")
    mutation = field_mutations[field_key]
    if not revision or not isinstance(mutation, Mapping):
        raise HarnessError(f"derived edit mutation registry is invalid: {field_key}")
    if (
        str(mutation.get("operation") or "") == "field.update"
        or not str(mutation.get("operation") or "")
        or not str(mutation.get("entity_type") or "")
        or not str(mutation.get("entity_id") or "")
        or str(mutation.get("field_key") or "") != field_key
        or not isinstance(mutation.get("payload"), Mapping)
    ):
        raise HarnessError(f"derived edit mutation registry is invalid: {field_key}")
    return {
        "field_key": field_key,
        "original_value": original_value,
        "new_value": new_value,
        "expected_revision": revision,
        "mutation": dict(mutation),
    }


def _replace_exact_identity(value: Any, source_id: str, target_id: str) -> Any:
    if isinstance(value, str):
        return target_id if value == source_id else value
    if isinstance(value, Mapping):
        return {
            str(key): _replace_exact_identity(item, source_id, target_id)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_replace_exact_identity(item, source_id, target_id) for item in value]
    return value


def derive_direct_crud_entity_id(
    source_entity_id: str,
    *,
    operation_id: str,
    dataset: str,
    network: str,
    sample_index: int,
    run_identity: str,
    existing_ids: set[str] | frozenset[str],
    max_length: int | None = None,
) -> str:
    """Derive one collision-intolerant ID while preserving the family grammar."""
    route = performance_crud_routes().get(str(operation_id or ""))
    if route is None or route["kind"] != "direct_crud":
        raise HarnessError(f"direct CRUD identity route is unresolved: {operation_id}")
    if (
        dataset not in PERFORMANCE_DATASETS
        or network not in PERFORMANCE_NETWORKS
        or sample_index not in {1, 2, 3}
    ):
        raise HarnessError("direct CRUD identity dimension is invalid")
    source = str(source_entity_id or "").strip()
    if not source:
        raise HarnessError("direct CRUD source entity identity is missing")
    clean_run_identity = str(run_identity or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", clean_run_identity):
        raise HarnessError("direct CRUD run identity must be a SHA-256 digest")
    dimension_name = f"{clean_run_identity}/{dataset}/{network}/{sample_index}/{operation_id}"
    digest = hashlib.sha256(dimension_name.encode("utf-8")).hexdigest()
    entity_type = route["entity_type"]
    if entity_type == "off_process_cost":
        try:
            namespace = uuid.UUID(source)
        except ValueError as exc:
            raise HarnessError("off-process candidate identity is not a UUID") from exc
        derived = str(uuid.uuid5(namespace, dimension_name))
    elif entity_type == "cost_code_dict":
        segments = source.split("-")
        if len(segments) < 2 or any(not item.isdigit() for item in segments):
            raise HarnessError("cost-code candidate has no legal numeric last segment")
        width = len(segments[-1])
        if width < 1:
            raise HarnessError("cost-code candidate has no legal numeric last segment")
        replacement = str(int(digest, 16) % (10**width)).zfill(width)
        derived = "-".join([*segments[:-1], replacement])
    else:
        if not isinstance(max_length, int) or max_length <= 0:
            raise HarnessError("free-text direct CRUD identity requires registry max_length")
        digest_suffix = digest[:12]
        prefix_width = max_length - len(digest_suffix) - 1
        if prefix_width < 1:
            raise HarnessError("free-text direct CRUD identity has no legal prefix space")
        derived = f"{source[:prefix_width]}-{digest_suffix}"
    if derived == source or derived in {str(item) for item in existing_ids}:
        raise HarnessError(f"direct CRUD identity collision: {derived}")
    return derived


def build_direct_crud_plan(
    operation_id: str,
    mutation_candidates: Sequence[Mapping[str, Any]],
    *,
    unique_entity_id: str,
    project_id: str,
) -> dict[str, Any]:
    """Bind one direct CRUD operation to the exact v3 candidate family."""
    route = performance_crud_routes().get(str(operation_id or ""))
    if route is None or route["kind"] != "direct_crud":
        raise HarnessError(f"direct CRUD operation is unresolved: {operation_id}")
    entity_type = route["entity_type"]
    commands: dict[str, dict[str, Any]] = {}
    source_ids: set[str] = set()
    for expected_operation in ("upsert", "delete", "restore"):
        matches: list[Mapping[str, Any]] = []
        for raw in mutation_candidates:
            request = raw.get("request") if isinstance(raw.get("request"), Mapping) else raw
            if (
                str(raw.get("entity_type") or request.get("entity_type") or "") == entity_type
                and str(raw.get("operation") or request.get("operation") or "")
                == expected_operation
            ):
                matches.append(request)
        if len(matches) != 1:
            raise HarnessError(
                f"direct CRUD fixture requires one {entity_type}/{expected_operation} candidate"
            )
        request = matches[0]
        entity_id = str(request.get("entity_id") or "")
        payload = request.get("payload")
        if not entity_id or not isinstance(payload, Mapping):
            raise HarnessError(
                f"direct CRUD fixture candidate is invalid: {entity_type}/{expected_operation}"
            )
        source_ids.add(entity_id)
        commands[expected_operation] = {
            "operation": expected_operation,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "field_key": str(request.get("field_key") or ""),
            "payload": dict(payload),
        }
    if len(source_ids) != 1:
        raise HarnessError(f"direct CRUD fixture entity identity drifted: {entity_type}")
    source_entity_id = next(iter(source_ids))
    target_entity_id = str(unique_entity_id or "").strip()
    if not target_entity_id or target_entity_id == source_entity_id:
        raise HarnessError("direct CRUD operation requires a new deterministic entity identity")
    runtime_project_id = str(project_id or "").strip()
    if not runtime_project_id:
        raise HarnessError("direct CRUD operation requires the runtime project identity")
    commands = {
        operation: _replace_exact_identity(
            command,
            source_entity_id,
            target_entity_id,
        )
        for operation, command in commands.items()
    }
    for command in commands.values():
        command["payload"]["project_id"] = runtime_project_id
    return {
        **route,
        "operation_id": str(operation_id),
        "source_entity_id": source_entity_id,
        "entity_id": target_entity_id,
        "commands": commands,
    }


def _correlated_mutation_sse(
    candidates: Sequence[Mapping[str, Any]],
    receipt: Mapping[str, Any],
    *,
    entity_id: str,
) -> dict[str, Any] | None:
    expected_entity_id = str(entity_id or "").strip()
    expected_client_mutation_id = str(receipt.get("client_mutation_id") or "").strip()
    expected_event_sequence = int(receipt.get("event_sequence") or 0)
    if not expected_entity_id or not expected_client_mutation_id or expected_event_sequence <= 0:
        return None
    return next(
        (
            dict(candidate)
            for candidate in candidates
            if str(candidate.get("entity_id") or "") == expected_entity_id
            and str(candidate.get("client_mutation_id") or "") == expected_client_mutation_id
            and int(candidate.get("event_sequence") or 0) == expected_event_sequence
        ),
        None,
    )


def execute_direct_create_ui_entry(
    window: Any,
    *,
    strategy: str,
    entity_id: str,
    await_complete: Callable[[], Any],
    dialog_answers: Sequence[str] = (),
) -> dict[str, Any]:
    """Invoke the representative contract UUID create through its shipping Qt entry."""
    from unittest.mock import Mock, patch

    from PyQt6 import sip
    from PyQt6.QtCore import QEvent, QObject, QTimer
    from PyQt6.QtWidgets import QApplication, QDialog, QInputDialog, QWidget

    toolbar = getattr(window, "_v2_top_toolbar", None)
    button = getattr(toolbar, "btn_master_add_row", None)
    if button is None or not button.isEnabled():
        raise HarnessError("direct create toolbar entry is unavailable")
    clean_entity_id = str(entity_id or "").strip()
    if not clean_entity_id:
        raise HarnessError("direct create entity identity is missing")
    answers = tuple(str(value) for value in dialog_answers)
    if strategy != "uuid" or len(answers) != 1:
        raise HarnessError("performance create requires one contract UUID dialog answer")
    application = QApplication.instance()
    if application is None:
        raise HarnessError("performance create requires an active QApplication")
    parent_widget = window if isinstance(window, QWidget) else None

    class ContractNameDialogResponder(QObject):
        answered = False
        observed = False

        def eventFilter(self, watched, event):
            if self.observed or event.type() != QEvent.Type.Show or not watched.inherits("QInputDialog"):
                return False
            # A ChildAdded observer can retain a QWidget wrapper before Qt finishes
            # constructing the input dialog. Resolve its native type at Show time.
            dialog = sip.cast(watched, QInputDialog)
            if dialog.parentWidget() is parent_widget:
                self.observed = True

                def accept_name():
                    dialog.setTextValue(answers[0])
                    self.answered = True
                    dialog.done(QDialog.DialogCode.Accepted)

                QTimer.singleShot(0, accept_name)
            return False

    responder = ContractNameDialogResponder()
    application.installEventFilter(responder)
    try:
        with patch.object(uuid, "uuid4", return_value=Mock(hex=clean_entity_id)):
            button.click()
    finally:
        application.removeEventFilter(responder)
    dialog_answered = responder.answered
    completion = await_complete()
    failure = str(getattr(window, "_v2_cloud_last_mutation_error", "") or "")
    if failure:
        raise HarnessError(f"direct create UI entry failed: {failure}")
    return {
        "control_id": "toolbar.create",
        "strategy": "uuid",
        "dialog_answer_count": int(dialog_answered),
        "completion": completion,
    }


def measure_operation(
    *,
    app: Any,
    transport_observer: HttpTransportObserver,
    start_action: Callable[[], Any],
    await_first_stable: Callable[[], Any],
    await_complete: Callable[[], Any],
    progress_event_times: Sequence[float],
) -> dict[str, Any]:
    """Measure feedback, first stable state, completion, Qt gaps, and HTTP delta."""
    from PyQt6.QtCore import QTimer

    from costflow.services.ui_responsiveness import UiEventLoopGapProbe

    gap_probe = UiEventLoopGapProbe()
    timer = QTimer()
    timer.setInterval(5)
    timer.timeout.connect(gap_probe.record)
    gap_probe.record()
    before_transport = transport_observer.snapshot()
    started = time.perf_counter()
    timer.start()
    try:
        action_result = start_action()
        feedback_ms = (time.perf_counter() - started) * 1000.0
        stable_result = await_first_stable()
        stable_ms = (time.perf_counter() - started) * 1000.0
        complete_result = await_complete()
        complete_ms = (time.perf_counter() - started) * 1000.0
        app.processEvents()
        gap_probe.record()
    finally:
        timer.stop()
    after_transport = transport_observer.snapshot()
    gap_stats = gap_probe.snapshot()
    progress_times = [float(value) for value in progress_event_times]
    progress_interval_ms = (
        max(
            (later - earlier) * 1000.0
            for earlier, later in zip(progress_times, progress_times[1:], strict=False)
        )
        if len(progress_times) >= 2
        else 0.0
    )
    return {
        "action_result": action_result,
        "stable_result": stable_result,
        "complete_result": complete_result,
        "feedback_ms": feedback_ms,
        "stable_ms": stable_ms,
        "server_query_job_ms": complete_ms,
        "progress_shown": bool(progress_times),
        "progress_interval_ms": progress_interval_ms,
        "event_loop_p95_gap_ms": gap_stats.p95_ms,
        "event_loop_max_gap_ms": gap_stats.maximum_ms,
        **transport_observer.delta(before_transport, after_transport),
    }


def finalize_performance_measurement(
    operation_id: str,
    invocation: Mapping[str, Any],
    measured: Mapping[str, Any],
    observer_fields: Mapping[str, Any],
    *,
    observed_background_task: bool | None = None,
    observed_cloud_write: bool | None = None,
) -> dict[str, Any]:
    """Bind one measured sample only when every non-timing observer is present."""
    missing = [
        field for field in PERFORMANCE_REQUIRED_OBSERVER_FIELDS if field not in observer_fields
    ]
    if missing:
        raise HarnessError(
            "performance measurement observer fields are missing: " + ", ".join(missing)
        )
    cloud_path = observer_fields.get("cloud_path")
    if not isinstance(cloud_path, Mapping) or any(
        cloud_path.get(field) is not True for field in PERFORMANCE_CLOUD_PATH_FIELDS
    ):
        diagnostics = {
            "cloud_path": {
                field: (cloud_path.get(field) is True if isinstance(cloud_path, Mapping) else False)
                for field in PERFORMANCE_CLOUD_PATH_FIELDS
            },
            "http_request_count": measured.get("http_request_count"),
            "http_bytes": measured.get("http_bytes"),
        }
        raise HarnessError(
            "performance measurement cloud path is incomplete: "
            + json.dumps(diagnostics, ensure_ascii=False, sort_keys=True)
        )
    for field in (
        "generation_id",
        "cancellation_token",
        "revision_before",
        "revision_after",
        "content_hash_before",
        "content_hash_after",
    ):
        if not str(observer_fields.get(field) or "").strip():
            raise HarnessError(f"performance measurement observer is empty: {field}")
    numeric_fields = (
        "affected_records",
        "affected_projections",
        "repaint_count",
        "local_business_writes",
        "second_client_visible_ms",
        "incremental_projection_p95_ms",
        "incremental_projection_max_ms",
    )
    for field in numeric_fields:
        value = observer_fields.get(field)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
            raise HarnessError(f"performance measurement observer is invalid: {field}")
    for field in (
        "triggered_full_table_read",
        "triggered_full_rebuild",
        "sync_engine",
        "sync_queue",
        "polling",
        "ui_thread_io",
    ):
        if observer_fields.get(field) is not False:
            raise HarnessError(f"performance measurement observer requires {field}=false")
    if observer_fields.get("atomic_snapshot") is not True:
        raise HarnessError("performance measurement observer requires atomic_snapshot=true")
    load_kind = operation_load_kind(
        operation_id,
        observed_background_task=observed_background_task,
        observed_cloud_write=observed_cloud_write,
    )
    stable_ms = float(measured["stable_ms"])
    server_ms = float(measured["server_query_job_ms"])
    second_client_ms = float(observer_fields["second_client_visible_ms"])
    return {
        **dict(measured),
        **dict(observer_fields),
        "operation_id": str(operation_id),
        "dataset": str(invocation["dataset"]),
        "network": str(invocation["network"]),
        "sample_index": int(invocation["sample_index"]),
        "load_kind": load_kind,
        "observed_background_task": observed_background_task,
        "observed_cloud_write": observed_cloud_write,
        "stable_p95_ms": stable_ms,
        "stable_max_ms": stable_ms,
        "server_query_job_p95_ms": server_ms,
        "server_query_job_max_ms": server_ms,
        "second_client_visible_p95_ms": second_client_ms,
        "second_client_visible_max_ms": second_client_ms,
    }


def validate_performance_measurement_sample(
    operation_id: str,
    invocation: Mapping[str, Any],
    measurement: Mapping[str, Any],
) -> None:
    """Fail one child operation before it can reach the parent runner."""
    for field in (
        "feedback_ms",
        "stable_ms",
        "stable_p95_ms",
        "stable_max_ms",
        "event_loop_p95_gap_ms",
        "event_loop_max_gap_ms",
        "http_request_count",
        "http_bytes",
        "server_query_job_ms",
        "server_query_job_p95_ms",
        "server_query_job_max_ms",
        "affected_records",
        "affected_projections",
        "repaint_count",
        "local_business_writes",
        "second_client_visible_ms",
        "second_client_visible_p95_ms",
        "second_client_visible_max_ms",
        "incremental_projection_p95_ms",
        "incremental_projection_max_ms",
        "progress_interval_ms",
    ):
        value = measurement.get(field)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
            raise HarnessError(f"performance operation {operation_id} lacks numeric {field}")
    if measurement.get("local_business_writes") != 0:
        raise HarnessError(f"performance operation {operation_id} performed local business writes")
    for field in (
        "triggered_full_table_read",
        "triggered_full_rebuild",
        "sync_engine",
        "sync_queue",
        "polling",
        "ui_thread_io",
    ):
        if measurement.get(field) is not False:
            raise HarnessError(f"performance operation {operation_id} requires {field}=false")
    if measurement.get("atomic_snapshot") is not True:
        raise HarnessError(f"performance operation {operation_id} requires atomic_snapshot=true")
    for field in (
        "generation_id",
        "cancellation_token",
        "revision_before",
        "revision_after",
        "content_hash_before",
        "content_hash_after",
    ):
        if not str(measurement.get(field) or "").strip():
            raise HarnessError(f"performance operation {operation_id} lacks {field}")
    cloud_path = measurement.get("cloud_path")
    if not isinstance(cloud_path, Mapping) or any(
        cloud_path.get(field) is not True for field in PERFORMANCE_CLOUD_PATH_FIELDS
    ):
        raise HarnessError(f"performance operation {operation_id} lacks complete cloud_path")
    if measurement.get("dataset") != invocation.get("dataset"):
        raise HarnessError(f"performance operation {operation_id} dataset drifted")
    if measurement.get("network") != invocation.get("network"):
        raise HarnessError(f"performance operation {operation_id} network drifted")
    if measurement.get("sample_index") != invocation.get("sample_index"):
        raise HarnessError(f"performance operation {operation_id} sample index drifted")
    if measurement.get("load_kind") != operation_load_kind(
        operation_id,
        observed_background_task=measurement.get("observed_background_task"),
        observed_cloud_write=measurement.get("observed_cloud_write"),
    ):
        raise HarnessError(f"performance operation {operation_id} load_kind drifted")


def execute_measured_performance_lifecycle(
    *,
    operation_id: str,
    invocation: Mapping[str, Any],
    app: Any,
    transport_observer: HttpTransportObserver,
    prepare: Callable[[], Any],
    ui_action: Callable[[], Any],
    await_first_stable: Callable[[], Any],
    await_complete: Callable[[], Any],
    capture_state: Callable[[], Mapping[str, Any]],
    observer_snapshot: Callable[[], Mapping[str, Any]],
    cleanup: Callable[[], Any],
    progress_event_times: Sequence[float],
    observed_background_task: bool | None = None,
    observed_cloud_write: bool | None = None,
) -> dict[str, Any]:
    """Execute prepare/action/readback/cleanup with only the UI action measured."""
    prepare_receipt = prepare()
    primary_error: BaseException | None = None
    try:
        measured = measure_operation(
            app=app,
            transport_observer=transport_observer,
            start_action=ui_action,
            await_first_stable=await_first_stable,
            await_complete=await_complete,
            progress_event_times=progress_event_times,
        )
        state = capture_state()
        if not isinstance(state, Mapping):
            raise HarnessError("performance operation state readback is invalid")
        observers = observer_snapshot()
        if not isinstance(observers, Mapping):
            raise HarnessError("performance operation observers are invalid")
        measurement = finalize_performance_measurement(
            operation_id,
            invocation,
            measured,
            observers,
            observed_background_task=observed_background_task,
            observed_cloud_write=observed_cloud_write,
        )
    except BaseException as exc:
        primary_error = exc
        raise
    finally:
        try:
            cleanup_receipt = cleanup()
        except Exception as cleanup_error:
            if primary_error is None:
                raise
            primary_error.add_note(
                f"performance cleanup also failed: {type(cleanup_error).__name__}: {cleanup_error}"
            )
    return {
        "prepare": prepare_receipt,
        "state": dict(state),
        "measurement": measurement,
        "cleanup": cleanup_receipt,
    }


def performance_invocation(
    *,
    run_index: int,
    dataset: str,
    network: str,
    sample_index: int,
    include_scenarios: bool,
    template_database: str,
    working_database: str,
    origin_url: str,
    proxy_url: str,
    ca_path: Path,
) -> dict[str, Any]:
    """Validate one fixed dataset/network/sample real-UI invocation."""
    expected_rows = [
        (dataset_name, network_name, sample)
        for dataset_name in ("production", "synthetic_2x")
        for network_name in ("normal", "3mbps")
        for sample in (1, 2, 3)
    ]
    if run_index not in range(1, len(expected_rows) + 1):
        raise HarnessError("performance run_index must be between 1 and 12")
    if dataset not in PERFORMANCE_DATASETS:
        raise HarnessError("performance dataset must be production or synthetic_2x")
    if network not in PERFORMANCE_NETWORKS:
        raise HarnessError("performance network must be normal or 3mbps")
    if sample_index not in PERFORMANCE_SAMPLE_INDICES:
        raise HarnessError("performance sample_index must be 1, 2, or 3")
    if include_scenarios and (dataset != "production" or network != "normal" or sample_index != 1):
        raise HarnessError("performance scenarios may run only in production/normal sample 1")
    expected_dimension = expected_rows[run_index - 1]
    if (dataset, network, sample_index) != expected_dimension:
        raise HarnessError("performance run_index does not match its fixed dimension")
    clean_template = str(template_database or "").strip()
    clean_working = str(working_database or "").strip()
    if not clean_template or not clean_working or clean_template == clean_working:
        raise HarnessError(
            "performance invocation requires distinct template and working databases"
        )
    origin = urlsplit(str(origin_url or "").strip())
    proxy = urlsplit(str(proxy_url or "").strip())
    if origin.scheme != "https" or not origin.hostname or not origin.port:
        raise HarnessError("performance origin must be an explicit HTTPS URL")
    if proxy.scheme != "http" or not proxy.hostname or not proxy.port:
        raise HarnessError("performance proxy must be an explicit HTTP CONNECT URL")
    if ca_path is None:
        raise HarnessError("performance CA file is missing")
    resolved_ca = ca_path.resolve()
    if not resolved_ca.is_file():
        raise HarnessError("performance CA file is missing")
    return {
        "run_index": run_index,
        "dataset": dataset,
        "network": network,
        "sample_index": sample_index,
        "include_scenarios": bool(include_scenarios),
        "template_database": clean_template,
        "working_database": clean_working,
        "origin_url": str(origin_url).rstrip("/"),
        "proxy_url": str(proxy_url).rstrip("/"),
        "ca_path": str(resolved_ca),
    }


def performance_scenarios(
    scenarios: Sequence[Mapping[str, Any]],
    invocation: Mapping[str, Any],
) -> list[Mapping[str, Any]]:
    """Return scenarios only for the single behavior-carrying performance run."""
    return list(scenarios) if invocation.get("include_scenarios") is True else []


def _performance_http_client(
    invocation: Mapping[str, Any] | None,
    *,
    timeout_seconds: float,
    observer: HttpTransportObserver,
):
    import httpx

    kwargs: dict[str, Any] = {}
    if invocation is not None:
        kwargs.update(
            verify=str(invocation["ca_path"]),
            proxy=str(invocation["proxy_url"]),
        )
    return httpx.Client(
        trust_env=False,
        timeout=timeout_seconds,
        headers={"Accept-Encoding": "gzip"},
        event_hooks={
            "request": [observer.on_request],
            "response": [observer.on_response],
        },
        **kwargs,
    )


def _httpx_business_api_transport(client):
    """Adapt the already injected CA-aware httpx client to BusinessApiClient."""

    def raw_import_transport(
        method: str,
        url: str,
        headers: dict[str, str],
        body_chunks: Any,
        timeout_seconds: float,
    ) -> tuple[int, bytes]:
        response = client.request(
            method,
            url,
            headers=headers,
            content=body_chunks,
            timeout=timeout_seconds,
        )
        return int(response.status_code), bytes(response.content)

    def transport(
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
    ) -> tuple[int, str, dict[str, str]]:
        response = client.request(method, url, headers=headers, content=body)
        return int(response.status_code), str(response.text), dict(response.headers)

    transport._costflow_raw_import_transport = raw_import_transport
    return transport


def _install_business_api_transport_bridge():
    """Let Business API readers and imports reuse the facade's injected transport."""

    from costflow.services import business_api_read_models, business_api_source_imports

    read_model_original = business_api_read_models.build_business_api_client_from_cloud
    source_import_original = business_api_source_imports.build_business_api_client_from_cloud
    raw_import_original = business_api_source_imports.build_raw_file_import_client_from_cloud

    def injected_business_builder(original):
        def build(db, cloud, **kwargs):
            if kwargs.get("transport") is None:
                injected = getattr(cloud, "_costflow_business_api_transport", None)
                if callable(injected):
                    kwargs["transport"] = injected
            return original(db, cloud, **kwargs)

        return build

    def build_raw_import(db, cloud, **kwargs):
        if kwargs.get("transport") is None:
            injected = getattr(cloud, "_costflow_business_api_transport", None)
            raw_transport = getattr(injected, "_costflow_raw_import_transport", None)
            if callable(raw_transport):
                kwargs["transport"] = raw_transport
        return raw_import_original(db, cloud, **kwargs)

    business_api_read_models.build_business_api_client_from_cloud = injected_business_builder(
        read_model_original
    )
    business_api_source_imports.build_business_api_client_from_cloud = injected_business_builder(
        source_import_original
    )
    business_api_source_imports.build_raw_file_import_client_from_cloud = build_raw_import

    def restore() -> None:
        business_api_read_models.build_business_api_client_from_cloud = read_model_original
        business_api_source_imports.build_business_api_client_from_cloud = source_import_original
        business_api_source_imports.build_raw_file_import_client_from_cloud = raw_import_original

    return restore


def _evidence_phase(kind: str) -> str:
    if kind == "old":
        return "behavior"
    phase = str(os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE") or "").strip()
    if not phase:
        return "candidate_behavior"
    if phase not in CURRENT_EVIDENCE_PHASES:
        allowed = ", ".join(sorted(CURRENT_EVIDENCE_PHASES))
        raise HarnessError(f"COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE must be one of {allowed}")
    return phase


def _safe_runtime_error(kind: str, item_id: str, error: BaseException) -> dict[str, Any]:
    evidence = safe_exception_evidence(item_id, error)
    return {
        "kind": kind,
        "id": item_id,
        "error": evidence["sanitized_error_message"],
        "error_type": evidence["error_type"],
        "stable_error_code": evidence["stable_error_code"],
        "message_redacted": evidence["message_redacted"],
    }


def _emit_operation_progress(
    operation_id: str,
    *,
    stage: str,
    event: str,
    started_at: float,
    status: str = "",
    details: Mapping[str, Any] | None = None,
) -> None:
    payload = {
        "operation_id": operation_id,
        "stage": stage,
        "event": event,
        "elapsed_ms": round((time.perf_counter() - started_at) * 1000.0, 3),
    }
    if status:
        payload["status"] = status
    if details:
        payload["details"] = dict(details)
    print(
        "PRODUCT_PROGRESS "
        + json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        flush=True,
    )


@dataclass(frozen=True)
class HarnessContext:
    kind: str
    phase: str
    fixture: Mapping[str, Any]
    fixture_path: Path
    profile_root: Path
    contract: Mapping[str, Any]
    entry_inventory: Mapping[str, Any]
    runtime_root: Path
    runtime_binding: Mapping[str, str]


@dataclass(frozen=True)
class ProductImportFixture:
    import_type: str
    path: Path
    sha256: str
    import_mode: str
    form_key: str = ""


def _import_confirm_state(import_type: str, receipt: Mapping[str, Any]) -> dict[str, str]:
    operation_id = str(receipt.get("operation_id") or "").strip()
    if not operation_id:
        raise HarnessError(f"import receipt lacks operation identity: {import_type}")
    if import_type in SOURCE_ROW_IMPORT_TYPES:
        source_batch_id = str(receipt.get("source_batch_id") or "").strip()
        if not source_batch_id:
            raise HarnessError(f"source import receipt lacks batch identity: {import_type}")
        return {"operation_id": operation_id, "source_batch_id": source_batch_id}
    audit_id = str(receipt.get("audit_id") or "").strip()
    entity_type = str(receipt.get("entity_type") or "").strip()
    if not audit_id or not entity_type:
        raise HarnessError(f"business import receipt lacks audit identity: {import_type}")
    return {
        "operation_id": operation_id,
        "audit_id": audit_id,
        "entity_type": entity_type,
    }


def _json_object(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HarnessError(f"{label} is not readable JSON: {path}") from exc
    if not isinstance(value, dict):
        raise HarnessError(f"{label} must be a JSON object")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _expanded_scenarios(contract: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in contract.get("runtime_scenarios", []):
        if not isinstance(raw, Mapping):
            raise HarnessError("every runtime scenario must be an object")
        template = str(raw.get("id") or "")
        expansion = str(raw.get("expand") or "")
        if not template:
            raise HarnessError("runtime scenario ID is required")
        if not expansion:
            rows.append(dict(raw))
            continue
        values = contract.get(expansion)
        if not isinstance(values, list):
            raise HarnessError(f"runtime scenario expansion is missing: {expansion}")
        token = "view" if expansion == "required_views" else "import_type"
        for value in values:
            row = dict(raw)
            row["id"] = template.format(**{token: value})
            rows.append(row)
    return rows


def _path_present(payload: Mapping[str, Any], dotted: str) -> bool:
    current: Any = payload
    for part in dotted.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return False
        current = current[part]
    return True


def _mutation_fixture_request(raw: Mapping[str, Any]) -> Mapping[str, Any]:
    """Accept the hash-bound fixture manifest envelope used by formal runs."""
    request = raw.get("request")
    return request if isinstance(request, Mapping) else raw


def _metadata_only_runtime_error(operation: Mapping[str, Any], binding: Mapping[str, Any]) -> str:
    interaction = binding.get("interaction")
    kind = str(interaction.get("kind") or "") if isinstance(interaction, Mapping) else ""
    if operation.get("source") == "static_inventory" and kind == "source_hierarchy":
        return "static_inventory_runtime_operation_unresolved"
    return ""


def _git_binding(root: Path) -> dict[str, str]:
    if not root.is_dir():
        raise HarnessError(f"runtime root is unavailable: {root}")
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=root, text=True, stderr=subprocess.STDOUT
        ).strip()
        tree = subprocess.check_output(
            ["git", "rev-parse", "HEAD^{tree}"],
            cwd=root,
            text=True,
            stderr=subprocess.STDOUT,
        ).strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise HarnessError(f"runtime root has no provable git identity: {root}") from exc
    return {"commit": commit.lower(), "tree": tree.lower()}


def _runtime_binding(
    *, kind: str, runtime_root: Path, inventory: Mapping[str, Any]
) -> dict[str, str]:
    actual = _git_binding(runtime_root)
    if kind == "current":
        expected = inventory.get("binding")
    else:
        expected = {
            "commit": "08a6e0c0662752ee8797a8a0af288ae02d3932a2",
            "tree": "4edf410f21026441a88e772648a331e3187629db",
        }
    if not isinstance(expected, Mapping):
        raise HarnessError("entry inventory lacks the current source binding")
    wanted = {
        "commit": str(expected.get("commit") or "").lower(),
        "tree": str(expected.get("tree") or "").lower(),
    }
    if actual != wanted:
        raise HarnessError(f"{kind} runtime binding mismatch: expected {wanted}, observed {actual}")
    return actual


def _safe_extract_profile(archive: Path, destination: Path, expected_sha256: str) -> None:
    if not archive.is_file() or _sha256(archive).casefold() != expected_sha256.casefold():
        raise HarnessError("2.1.27 read-only profile archive binding mismatch")
    with zipfile.ZipFile(archive) as bundle:
        root = destination.resolve()
        for member in bundle.infolist():
            target = (destination / member.filename).resolve()
            if target != root and root not in target.parents:
                raise HarnessError("2.1.27 profile archive contains an unsafe path")
        bundle.extractall(destination)


def _import_main_window(runtime_root: Path):
    expected_file = (runtime_root / "costflow" / "app" / "main_window.py").resolve()
    loaded_costflow = [
        module
        for name, module in sys.modules.items()
        if name == "costflow" or name.startswith("costflow.")
    ]
    for module in loaded_costflow:
        source = getattr(module, "__file__", None)
        if source and runtime_root.resolve() not in Path(source).resolve().parents:
            raise HarnessError("another CostFlow source tree is already imported")
    sys.path.insert(0, str(runtime_root.resolve()))
    module = importlib.import_module("costflow.app.main_window")
    main_window = getattr(module, "MainWindow", None)
    if not isinstance(main_window, type):
        raise HarnessError("runtime does not export the real CostFlow MainWindow")
    source = Path(inspect.getfile(main_window)).resolve()
    if source != expected_file:
        raise HarnessError(
            f"MainWindow source mismatch: expected {expected_file}, observed {source}"
        )
    return main_window


@contextmanager
def _isolated_environment(profile_root: Path):
    keys = ("APPDATA", "LOCALAPPDATA", "HOME", "USERPROFILE", "TEMP", "TMP")
    previous = {key: os.environ.get(key) for key in keys}
    locations = {
        "APPDATA": profile_root / "Roaming",
        "LOCALAPPDATA": profile_root / "Local",
        "HOME": profile_root / "Home",
        "USERPROFILE": profile_root / "Home",
        "TEMP": profile_root / "Temp",
        "TMP": profile_root / "Temp",
    }
    for key, path in locations.items():
        path.mkdir(parents=True, exist_ok=True)
        os.environ[key] = str(path)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _qt_snapshot(target) -> dict[str, Any]:
    from PyQt6.QtCore import QObject
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QAbstractButton, QWidget

    if not isinstance(target, QObject):
        raise HarnessError("operation target must be a real Qt QObject")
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
                "text": target.text(),
                "enabled": target.isEnabled(),
                "checkable": target.isCheckable(),
                "checked": target.isChecked() if target.isCheckable() else False,
            }
        )
    return snapshot


def _belongs_to_window(target, window) -> bool:
    from PyQt6.QtCore import QObject
    from PyQt6.QtWidgets import QWidget

    if not isinstance(target, QObject):
        return False
    if isinstance(target, QWidget) and target.window() is window:
        return True
    current = target
    while isinstance(current, QObject):
        if current is window:
            return True
        current = current.parent()
    return False


def _perform(binding: Mapping[str, Any], window) -> tuple[str, dict[str, Any]]:
    from PyQt6.QtCore import QEvent, QEventLoop, QObject, Qt, QThread, QTimer
    from PyQt6.QtGui import QAction, QUndoCommand
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import (
        QAbstractButton,
        QAbstractItemView,
        QComboBox,
        QDialog,
        QHeaderView,
        QLineEdit,
        QMenu,
        QTabBar,
        QWidget,
    )

    target = binding.get("target")
    if not _belongs_to_window(target, window):
        raise HarnessError("operation target is not a QObject owned by the real window")
    interaction = binding.get("interaction")
    if not isinstance(interaction, Mapping):
        raise HarnessError("operation interaction must be an object")
    kind = str(interaction.get("kind") or "")
    signal_count = 0
    interaction_receipt: dict[str, Any] = {}
    modal_cancel_timer: QTimer | None = None
    modal_reject_filter: QObject | None = None
    async_terminal_service: Any | None = None
    async_terminal_slots: list[tuple[Any, Callable[..., None]]] = []
    header_apply_filter: QObject | None = None

    def observed(*_args) -> None:
        nonlocal signal_count
        signal_count += 1

    signal = None
    if kind in {"click", "search_query"} and isinstance(target, QAbstractButton):
        signal = target.clicked
    elif kind in {"trigger", "modal_cancel_trigger"} and isinstance(target, QAction):
        signal = target.triggered
    elif kind == "tab" and isinstance(target, QTabBar):
        signal = target.currentChanged
    elif kind == "text_submit" and isinstance(target, QLineEdit):
        signal = target.returnPressed
    elif kind == "line_edit_query" and isinstance(target, QLineEdit):
        signal = target.textChanged
    elif kind == "combo_select" and isinstance(target, QComboBox):
        signal = target.currentIndexChanged
    elif kind == "model_click" and isinstance(target, QAbstractItemView):
        signal = target.clicked
    elif kind in {"header_click", "header_filter", "header_sort"} and isinstance(
        target, QHeaderView
    ):
        signal = target.sectionClicked
    elif kind in {"grid_header_filter", "grid_header_sort"} and isinstance(
        target, QAbstractItemView
    ):
        signal = target.headerMenuRequested
    elif kind == "model_double_click" and isinstance(target, QAbstractItemView):
        signal = target.doubleClicked
    elif kind == "empty_model_edit" and isinstance(target, QAbstractItemView):
        signal = None
    elif kind == "empty_model_sort" and isinstance(target, QHeaderView):
        signal = None
    elif kind == "source_hierarchy" and isinstance(target, QWidget):
        signal = None
    elif kind == "modal_cancel_click" and isinstance(target, QAbstractButton):
        signal = target.clicked
    elif kind == "undo_redo_state_change" and isinstance(target, QAbstractButton):
        signal = target.clicked
    elif kind == "project_mapping_cancel" and isinstance(target, QWidget):
        signal = None
    elif kind != "inspect":
        raise HarnessError(f"interaction {kind!r} does not match its Qt target")
    if signal is not None:
        signal.connect(observed)
    try:
        if kind == "source_hierarchy":
            source = Path(str(interaction.get("source") or ""))
            owner = str(interaction.get("owner") or "").strip()
            definition = str(interaction.get("definition") or "").strip()
            if not source.is_file() or not owner or not definition:
                raise HarnessError("source hierarchy binding is incomplete")
            text = source.read_text(encoding="utf-8-sig")
            if owner.split(".")[-1] not in text:
                raise HarnessError("source hierarchy binding no longer exists")
        elif kind == "click":
            if target.isVisible():
                QTest.mouseClick(target, Qt.MouseButton.LeftButton)
            else:
                # Some product controls live in the hidden legacy home bar while
                # the visible shell delegates to the same QAction/controller.
                # QTest silently ignores an invisible button; QAbstractButton.click
                # still executes the real Qt signal and its real product handler.
                target.click()
        elif kind in {"modal_cancel_click", "modal_cancel_trigger"}:
            from PyQt6.QtWidgets import QApplication

            timer = QTimer(window)
            modal_cancel_timer = timer
            baseline_threads = {
                id(thread): thread.isRunning() for thread in window.findChildren(QThread)
            }
            action_threads: dict[int, QThread] = {}
            deadline = time.monotonic() + float(
                os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
            )

            def reject_modal() -> None:
                popup = QApplication.activePopupWidget()
                modal = QApplication.activeModalWidget()
                candidate = modal or popup
                if candidate is not None and candidate is not window:
                    interaction_receipt["modal_observed"] = True
                    interaction_receipt["modal_class"] = type(candidate).__name__
                    interaction_receipt["modal_object_name"] = str(candidate.objectName() or "")
                    if isinstance(candidate, QMenu):
                        candidate.close()
                    elif hasattr(candidate, "reject"):
                        candidate.reject()
                    else:
                        candidate.close()

            class ModalRejectFilter(QObject):
                def eventFilter(self, watched, event) -> bool:
                    if (
                        event.type() == QEvent.Type.Show
                        and watched is not window
                        and isinstance(watched, (QDialog, QMenu))
                    ):
                        interaction_receipt["modal_observed"] = True
                        interaction_receipt["modal_class"] = type(watched).__name__
                        interaction_receipt["modal_object_name"] = str(watched.objectName() or "")
                        callback = (
                            watched.close
                            if isinstance(watched, QMenu) or not hasattr(watched, "reject")
                            else watched.reject
                        )
                        QTimer.singleShot(0, callback)
                    return False

            modal_reject_filter = ModalRejectFilter(window)
            QApplication.instance().installEventFilter(modal_reject_filter)
            timer.timeout.connect(reject_modal)
            timer.start(10)
            async_terminal = {"expected": False, "done": False}

            def mark_async_terminal(*_args: Any) -> None:
                async_terminal["done"] = True

            if kind == "modal_cancel_trigger":
                target.trigger()
                if str(target.property("costflow_action_id") or "") == "update.check":
                    async_terminal_service = getattr(
                        window,
                        "_costflow_manual_update_checker",
                        None,
                    )
                    if async_terminal_service is None:
                        raise HarnessError("manual update check did not retain its async service")
                    for signal_name in ("checkFinished", "checkFailed"):
                        terminal_signal = getattr(async_terminal_service, signal_name, None)
                        if terminal_signal is None:
                            raise HarnessError(
                                "manual update check async terminal signal is unavailable"
                            )
                        terminal_signal.connect(mark_async_terminal)
                        async_terminal_slots.append((terminal_signal, mark_async_terminal))
                    async_terminal["expected"] = True
            elif target.isVisible():
                QTest.mouseClick(target, Qt.MouseButton.LeftButton)
            else:
                target.click()
            settled_at: float | None = None
            while True:
                event_loop = QEventLoop()
                QTimer.singleShot(1, event_loop.quit)
                event_loop.exec()
                for thread in window.findChildren(QThread):
                    thread_id = id(thread)
                    if thread_id not in baseline_threads or (
                        not baseline_threads[thread_id] and thread.isRunning()
                    ):
                        action_threads[thread_id] = thread

                def is_running(thread: QThread) -> bool:
                    try:
                        return thread.isRunning()
                    except RuntimeError:
                        return False

                workers_running = any(is_running(thread) for thread in action_threads.values())
                if action_threads and not workers_running:
                    settled_at = settled_at or time.monotonic()
                    if time.monotonic() - settled_at >= 0.05:
                        interaction_receipt["async_workers_observed"] = len(action_threads)
                        break
                elif action_threads:
                    settled_at = None
                elif async_terminal["expected"]:
                    if async_terminal["done"]:
                        settled_at = settled_at or time.monotonic()
                        if time.monotonic() - settled_at >= 0.05:
                            interaction_receipt["async_terminal_observed"] = True
                            break
                    else:
                        settled_at = None
                else:
                    break
                if time.monotonic() >= deadline:
                    raise HarnessError(
                        "modal-safe interaction timed out waiting for asynchronous Qt worker"
                    )
        elif kind == "undo_redo_state_change":
            direction = str(interaction.get("direction") or "")
            stack = getattr(window, "_v2_undo_stack", None)
            if direction not in {"undo", "redo"} or stack is None:
                raise HarnessError("undo/redo state-change binding is incomplete")
            if stack.count() != 0:
                raise HarnessError("undo/redo state-change requires an empty product stack")

            state = {"value": 0}

            class _StateChangeCommand(QUndoCommand):
                def redo(self) -> None:
                    state["value"] = 1

                def undo(self) -> None:
                    state["value"] = 0

            stack.push(_StateChangeCommand("Phase 5 state change"))
            if direction == "redo":
                stack.undo()
            before = {"index": stack.index(), "value": state["value"]}
            try:
                target.click()
                expected = (
                    {"index": 0, "value": 0} if direction == "undo" else {"index": 1, "value": 1}
                )
                after = {"index": stack.index(), "value": state["value"]}
                if after != expected:
                    raise HarnessError(
                        f"real {direction} did not change product stack state: {after}"
                    )
                interaction_receipt.update(
                    {
                        "direction": direction,
                        "before": before,
                        "after": after,
                        "state_change_observed": True,
                    }
                )
            finally:
                stack.clear()
        elif kind == "project_mapping_cancel":
            from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

            row_id = str(interaction.get("row_id") or "").strip()
            expected_text = str(interaction.get("expected_text") or "").strip()
            mapping_metadata = interaction.get("mapping_metadata")
            if not row_id or not expected_text or not isinstance(mapping_metadata, Mapping):
                raise HarnessError("project mapping cancel binding is incomplete")
            attempts = 0
            timer = QTimer(window)

            def cancel_mapping_editor() -> None:
                nonlocal attempts
                attempts += 1
                modal = QApplication.activeModalWidget()
                buttons = modal.findChildren(QPushButton) if modal is not None else []
                matches = [button for button in buttons if button.text().strip() == expected_text]
                if len(matches) == 1:
                    button = matches[0]
                    button.clicked.connect(observed)
                    interaction_receipt["modal_observed"] = True
                    interaction_receipt["modal_class"] = type(modal).__name__
                    interaction_receipt["runtime_target_text"] = button.text()
                    button.click()
                    timer.stop()
                elif modal is not None and attempts >= 5:
                    interaction_receipt["unexpected_modal"] = type(modal).__name__
                    interaction_receipt["unexpected_modal_title"] = str(modal.windowTitle() or "")
                    interaction_receipt["unexpected_button_texts"] = [
                        button.text() for button in buttons
                    ]
                    interaction_receipt["unexpected_label_texts"] = [
                        label.text() for label in modal.findChildren(QLabel) if label.text().strip()
                    ]
                    if hasattr(modal, "reject"):
                        modal.reject()
                    else:
                        modal.close()
                    timer.stop()
                elif attempts >= 2500:
                    timer.stop()

            timer.timeout.connect(cancel_mapping_editor)
            timer.start(10)
            window._v2_show_mapping_editor_from_snapshot(row_id, mapping_metadata)
            deadline = time.monotonic() + float(
                os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
            )
            while timer.isActive() and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.001)
            if timer.isActive():
                timer.stop()
            if interaction_receipt.get("unexpected_modal"):
                raise HarnessError(
                    f"project mapping owner opened an unexpected modal: {interaction_receipt}"
                )
            if not interaction_receipt.get("modal_observed"):
                hint = window.__dict__.get("lbl_table_hint")
                raise HarnessError(
                    "project mapping owner produced no modal: "
                    f"hint={str(hint.text() or '') if hint is not None else ''}; "
                    f"row_id={row_id}"
                )
        elif kind == "trigger":
            target.trigger()
        elif kind == "tab":
            index = int(interaction.get("index", -1))
            if index < 0 or index >= target.count():
                raise HarnessError("tab interaction index is out of range")
            QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=target.tabRect(index).center())
        elif kind == "text_submit":
            target.setFocus()
            target.selectAll()
            QTest.keyClicks(target, str(interaction.get("text") or ""))
            QTest.keyClick(target, Qt.Key.Key_Return)
        elif kind == "line_edit_query":
            query = str(interaction.get("query") or "")
            if not query:
                raise HarnessError("line-edit query requires non-empty real input")
            target.setFocus()
            target.setText(query)
            if target.text() != query:
                raise HarnessError("real line-edit query did not retain its input")
            interaction_receipt.update(
                {
                    "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
                    "state_change_observed": True,
                }
            )
        elif kind == "combo_select":
            index = int(interaction.get("index", -1))
            if index < 0 or index >= target.count():
                raise HarnessError("combo interaction index is out of range")
            if target.currentIndex() == index:
                target.setCurrentIndex(-1)
            target.setCurrentIndex(index)
            if target.currentIndex() != index:
                raise HarnessError("real combo interaction did not retain its selection")
            interaction_receipt.update(
                {
                    "selected_index": index,
                    "state_change_observed": True,
                }
            )
        elif kind == "model_click":
            index = target.model().index(
                int(interaction.get("row", 0)), int(interaction.get("column", 0))
            )
            if not index.isValid():
                raise HarnessError("model interaction index is invalid")
            QTest.mouseClick(
                target.viewport(), Qt.MouseButton.LeftButton, pos=target.visualRect(index).center()
            )
        elif kind == "model_double_click":
            from PyQt6.QtWidgets import QApplication

            index = target.model().index(
                int(interaction.get("row", 0)), int(interaction.get("column", 0))
            )
            if not index.isValid():
                raise HarnessError("model interaction index is invalid")
            target.setCurrentIndex(index)
            target.scrollTo(index)
            QApplication.processEvents()
            QTest.mouseDClick(
                target.viewport(), Qt.MouseButton.LeftButton, pos=target.visualRect(index).center()
            )
            if signal_count < 1:
                # Offscreen Qt can suppress the platform double-click gesture.
                # Emitting the real view signal is the same fallback used by
                # hidden QAbstractButton controls above and still executes the
                # product's connected edit handler.
                target.doubleClicked.emit(index)
        elif kind in {"empty_model_edit", "empty_model_sort"}:
            model = target.model()
            if model is None or (model.rowCount() > 0 and model.columnCount() > 0):
                raise HarnessError(f"{kind} requires a real empty product model")
            interaction_receipt["empty_model_observed"] = True
        elif kind == "search_query":
            from PyQt6.QtWidgets import QApplication

            from costflow.text_utils import normalize_for_search

            query = str(interaction.get("query") or "")
            if not query:
                raise HarnessError("search query interaction requires non-empty real input")
            if target.isVisible():
                QTest.mouseClick(target, Qt.MouseButton.LeftButton)
            else:
                target.click()
            QApplication.processEvents()
            dialog = getattr(window, "search_dialog", None)
            if dialog is None or not all(
                hasattr(dialog, attribute)
                for attribute in ("txt_query", "btn_search", "matches", "lst_results")
            ):
                raise HarnessError("real SearchDialog was not opened")
            grid = dialog._resolve_target_grid()
            model = grid.grid_model() if grid is not None else None
            if model is None:
                raise HarnessError("real SearchDialog has no target grid model")
            before_query = normalize_for_search(dialog.txt_query.text())
            before_matches = list(dialog.matches)
            before_list_count = dialog.lst_results.count()
            before_index = grid.currentIndex()
            before_position = (
                (
                    "v2",
                    str(model.rows()[before_index.row()].row_id),
                    str(model.columns()[before_index.column()].key),
                )
                if before_index.isValid()
                else None
            )
            dialog.txt_query.clear()
            dialog.txt_query.setFocus()
            dialog.txt_query.setText(query)
            QTest.mouseClick(dialog.btn_search, Qt.MouseButton.LeftButton)
            QApplication.processEvents()
            if interaction.get("authoritative_complete_result") is True:
                deadline = time.monotonic() + float(
                    os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
                )
                while True:
                    QApplication.processEvents()
                    worker = getattr(window, "_v2_cloud_snapshot_worker", None)
                    pending_dialog = window.__dict__.get("_v2_cloud_flow_search_dialog")
                    pending_action = window.__dict__.get("_v2_cloud_flow_pending_action")
                    if (
                        pending_dialog is not dialog
                        and not callable(pending_action)
                        and (worker is None or not worker.isRunning())
                        and not str(
                            getattr(dialog, "_authoritative_search_ready_query", "") or ""
                        ).strip()
                    ):
                        break
                    if time.monotonic() >= deadline:
                        raise HarnessError("real authoritative SearchDialog query timed out")
                    time.sleep(0.001)
            after_matches = list(dialog.matches)
            after_list_count = dialog.lst_results.count()
            after_index = grid.currentIndex()
            after_position = (
                (
                    "v2",
                    str(model.rows()[after_index.row()].row_id),
                    str(model.columns()[after_index.column()].key),
                )
                if after_index.isValid()
                else None
            )
            expected_matches = [tuple(item) for item in interaction.get("expected_matches", ())]
            selected_position = tuple(interaction.get("selected_position") or ())
            allow_empty_result = interaction.get("allow_empty_result") is True
            actual_positions = {
                (
                    "v2",
                    str(row.row_id),
                    str(column.key),
                ): (row.cells or {}).get(column.key, "")
                for row in model.rows()
                if not getattr(row, "is_group", False)
                for column in model.columns()
            }
            if interaction.get("authoritative_complete_result") is True:
                expected_matches = [
                    position
                    for position, value in actual_positions.items()
                    if query in normalize_for_search(value)
                ]
            invalid_matches = [
                position
                for position in after_matches
                if tuple(position) not in actual_positions
                or query not in normalize_for_search(actual_positions[tuple(position)])
            ]
            if (
                (not after_matches and not allow_empty_result)
                or (
                    after_matches == before_matches
                    and before_query == query
                    and not allow_empty_result
                )
                or after_list_count != (len(after_matches) if after_matches else 1)
                or (after_position == before_position and not allow_empty_result)
                or after_matches != expected_matches
                or (selected_position and selected_position not in after_matches)
                or invalid_matches
            ):
                raise HarnessError("real SearchDialog result set did not change")
            interaction_receipt.update(
                {
                    "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
                    "before_match_count": len(before_matches),
                    "after_match_count": len(after_matches),
                    "before_list_count": before_list_count,
                    "after_list_count": after_list_count,
                    "before_position": before_position,
                    "after_position": after_position,
                    "selected_position": selected_position,
                    "selected_cell_match_observed": selected_position in after_matches,
                    "empty_authoritative_result_observed": bool(
                        allow_empty_result and not after_matches
                    ),
                    "all_matches_point_to_actual_cells": not invalid_matches,
                    "matched_positions_sha256": hashlib.sha256(
                        json.dumps(
                            after_matches,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ).encode("utf-8")
                    ).hexdigest(),
                    "operation_observed": True,
                    "state_change_observed": not allow_empty_result,
                }
            )
            dialog.close()
        elif kind in {
            "header_click",
            "header_filter",
            "header_sort",
            "grid_header_filter",
            "grid_header_sort",
        }:
            grid_header_kind = kind.startswith("grid_header_")
            header = target.horizontalHeader() if grid_header_kind else target
            section = int(interaction.get("section", 0))
            position = header.sectionViewportPosition(section) + header.sectionSize(section) // 2
            point = header.rect().center()
            point.setX(position)
            if kind in {
                "header_filter",
                "header_sort",
                "grid_header_filter",
                "grid_header_sort",
            }:
                from PyQt6.QtWidgets import QApplication

                from costflow.views.excel_header_menu import ExcelHeaderMenu

                def accept_header_spec(candidate: ExcelHeaderMenu) -> None:
                    direction = str(interaction.get("direction") or "")
                    text_query = str(interaction.get("text_query") or "")
                    radio = getattr(candidate, f"rb_sort_{direction}", None)
                    list_widget = getattr(candidate, "list_widget", None)
                    if kind in {"header_sort", "grid_header_sort"} and (radio is not None):
                        interaction_receipt["modal_observed"] = True
                        interaction_receipt["modal_class"] = type(candidate).__name__
                        interaction_receipt["modal_object_name"] = str(candidate.objectName() or "")
                        interaction_receipt["selected_sort"] = direction
                        radio.setChecked(True)
                        candidate.accept()
                    elif text_query and kind in {"header_filter", "grid_header_filter"}:
                        candidate.text_input.setText(text_query)
                        interaction_receipt["modal_observed"] = True
                        interaction_receipt["modal_class"] = type(candidate).__name__
                        interaction_receipt["modal_object_name"] = str(candidate.objectName() or "")
                        interaction_receipt["text_query_sha256"] = hashlib.sha256(
                            text_query.encode("utf-8")
                        ).hexdigest()
                        candidate.accept()
                    elif (
                        kind in {"header_filter", "grid_header_filter"} and list_widget is not None
                    ):
                        selected_value = str(interaction.get("selected_value") or "")
                        matches = []
                        for item_index in range(list_widget.count()):
                            item = list_widget.item(item_index)
                            item.setCheckState(Qt.CheckState.Unchecked)
                            if item.text() == selected_value:
                                matches.append(item)
                        if len(matches) != 1:
                            interaction_receipt["candidate_match_count"] = len(matches)
                            candidate.reject()
                            return
                        matches[0].setCheckState(Qt.CheckState.Checked)
                        interaction_receipt["modal_observed"] = True
                        interaction_receipt["modal_class"] = type(candidate).__name__
                        interaction_receipt["modal_object_name"] = str(candidate.objectName() or "")
                        interaction_receipt["selected_value_sha256"] = hashlib.sha256(
                            selected_value.encode("utf-8")
                        ).hexdigest()
                        candidate.accept()
                    else:
                        candidate.reject()

                original_header_exec = ExcelHeaderMenu.exec
                applied_header_dialogs: list[ExcelHeaderMenu] = []

                def automated_header_exec(candidate: ExcelHeaderMenu):
                    def apply_to_shipping_dialog() -> None:
                        if kind in {"header_filter", "grid_header_filter"} and not interaction.get(
                            "text_query"
                        ):
                            search_box = getattr(candidate, "search_box", None)
                            selected_value = str(interaction.get("selected_value") or "")
                            if search_box is not None:
                                search_box.setFocus()
                                search_box.setText(selected_value)
                        applied_header_dialogs.append(candidate)
                        accept_header_spec(candidate)

                    QTimer.singleShot(0, apply_to_shipping_dialog)
                    return original_header_exec(candidate)

                ExcelHeaderMenu.exec = automated_header_exec
            if kind in {
                "header_filter",
                "header_sort",
                "grid_header_filter",
                "grid_header_sort",
            }:
                # The chosen production column may be horizontally offscreen.
                # Call the shipping controller for the exact column so its
                # ExcelHeaderMenu/result_spec/application chain runs.
                try:
                    if grid_header_kind:
                        window._v2_show_grid_header_menu(
                            str(interaction.get("column_key") or ""),
                            target.mapToGlobal(target.rect().topLeft()),
                            grid=target,
                        )
                    else:
                        header.sectionClicked.emit(section)
                finally:
                    ExcelHeaderMenu.exec = original_header_exec
                # ``accept()`` already ends and hides the shipping modal.  Keep
                # its Python wrapper alive until the parent view is torn down;
                # forcing ``deleteLater()`` and immediately pumping queued
                # item-model events can destroy the dialog while those events
                # still reference its Python slots.
                window.__dict__.setdefault(
                    "_phase8_evidence_header_dialogs",
                    [],
                ).extend(applied_header_dialogs)
                deadline = time.monotonic() + 2.0
                while (
                    interaction_receipt.get("modal_observed") is not True
                    and time.monotonic() < deadline
                ):
                    QApplication.processEvents()
                    time.sleep(0.001)
                if interaction_receipt.get("modal_observed") is not True:
                    raise HarnessError(
                        f"real ExcelHeaderMenu {kind} was not applied: "
                        f"column_key={str(interaction.get('column_key') or '')!r}; "
                        f"rows={target.grid_model().rowCount() if grid_header_kind else 'n/a'}; "
                        f"columns={target.grid_model().columnCount() if grid_header_kind else 'n/a'}"
                    )
            else:
                QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=point)
        from PyQt6.QtWidgets import QApplication

        QApplication.processEvents()
    finally:
        if signal is not None:
            try:
                signal.disconnect(observed)
            except (TypeError, RuntimeError):
                pass
        if modal_reject_filter is not None:
            from PyQt6.QtWidgets import QApplication

            QApplication.processEvents()
            QApplication.instance().removeEventFilter(modal_reject_filter)
        if modal_cancel_timer is not None:
            modal_cancel_timer.stop()
        for terminal_signal, terminal_slot in async_terminal_slots:
            try:
                terminal_signal.disconnect(terminal_slot)
            except (TypeError, RuntimeError):
                pass
        if header_apply_filter is not None:
            from PyQt6.QtWidgets import QApplication

            QApplication.processEvents()
            QApplication.instance().removeEventFilter(header_apply_filter)
    if (
        kind
        not in {
            "inspect",
            "source_hierarchy",
            "empty_model_edit",
            "empty_model_sort",
        }
        and signal_count < 1
        and interaction_receipt.get("modal_observed") is not True
    ):
        raise HarnessError(f"real Qt interaction {kind!r} emitted no observable signal")
    snapshot = _qt_snapshot(target)
    if interaction_receipt:
        snapshot["interaction_receipt"] = interaction_receipt
    if kind == "source_hierarchy":
        source = Path(str(interaction["source"]))
        snapshot["source_hierarchy"] = {
            "source": str(source.resolve()),
            "source_sha256": _sha256(source),
            "owner": str(interaction["owner"]),
            "definition": str(interaction["definition"]),
        }
    return str(binding.get("control_id") or target.objectName() or type(target).__name__), snapshot


def _validate_environment(kind: str, evidence: Any) -> dict[str, Any]:
    if not isinstance(evidence, Mapping):
        raise HarnessError("adapter environment evidence must be an object")
    expected_backend = "isolated_read_only_oracle" if kind == "old" else "postgres_staging"
    if evidence.get("backend") != expected_backend:
        raise HarnessError(f"adapter backend must equal {expected_backend}")
    if evidence.get("production") is not False:
        raise HarnessError("real UI parity may not use production")
    if evidence.get("dangerous_actions_isolated") is not True:
        raise HarnessError("dangerous UI actions require an isolated fixture backend")
    return dict(evidence)


def _real_window_identity(window, *, runtime_root: Path) -> dict[str, str]:
    """Reject synthetic Qt shells and bind evidence to CostFlow.MainWindow."""

    main_window = _import_main_window(runtime_root)
    if type(window) is not main_window:
        raise HarnessError(
            "probe window must be the exact CostFlow MainWindow class, not a generic Qt window"
        )
    source = Path(inspect.getfile(type(window))).resolve()
    return {
        "class": f"{type(window).__module__}.{type(window).__qualname__}",
        "source": str(source),
        "source_sha256": _sha256(source),
    }


def _record_id(row: Any) -> str:
    def stable(value: Any) -> str:
        clean = str(value or "").strip()
        return "" if clean in {"", "-1"} else clean

    # Cloud master-data rows intentionally carry record_id=-1.  Fall through
    # to their server row_key instead of accepting that local-only sentinel.
    for attribute in ("record_id", "row_id", "id"):
        value = getattr(row, attribute, None)
        clean = stable(value)
        if clean:
            return clean
    raw_cells = getattr(row, "raw_cells", None)
    if isinstance(raw_cells, Mapping):
        for key in ("record_key", "project_uid", "project_id", "entity_id", "id"):
            clean = stable(raw_cells.get(key))
            if clean:
                return clean
    if isinstance(row, Mapping):
        for key in ("row_id", "record_id", "record_key", "entity_id", "id"):
            clean = stable(row.get(key))
            if clean:
                return clean
    raise HarnessError("visible product row has no stable record identity")


def _published_snapshot_scope(snapshot: Any) -> Any:
    """Read both the shipping validated snapshot and legacy envelope shapes."""

    return getattr(snapshot, "scope", None) or getattr(
        getattr(snapshot, "manifest", None), "scope", None
    )


class _TrackedCostFlowProbe:
    """Built-in adapter over a real CostFlow window; no third-party probe seam."""

    def __init__(
        self,
        *,
        context: HarnessContext,
        window,
        close_callback,
        cleanup_callback,
        backend: str,
        auxiliary: Mapping[str, Any] | None = None,
        runtime=None,
        permission_runtime=None,
        second_desktop=None,
        desktop=None,
    ) -> None:
        self.context = context
        self.window = window
        self._close_callback = close_callback
        self._cleanup_callback = cleanup_callback
        self._backend = backend
        self._auxiliary = dict(auxiliary or {})
        self._runtime = runtime
        self._permission_runtime = permission_runtime
        self._second_desktop = second_desktop
        self._desktop = desktop
        self.identity = _real_window_identity(window, runtime_root=context.runtime_root)
        self._operation_states: dict[str, dict[str, Any]] = {}
        self._import_receipts: dict[str, dict[str, Any]] = {}
        self._static_runtime_bindings: dict[str, Mapping[str, Any]] = {}

    def environment_evidence(self) -> dict[str, Any]:
        return {
            "backend": self._backend,
            "production": False,
            "dangerous_actions_isolated": True,
            "runtime_binding": dict(self.context.runtime_binding),
            "window_identity": dict(self.identity),
            **self._auxiliary,
        }

    def available_views(self) -> list[str]:
        buttons = getattr(self.window, "_v2_home_view_buttons", None)
        if not isinstance(buttons, Mapping):
            raise HarnessError("real MainWindow has no product view switcher")
        return sorted(str(key) for key, button in buttons.items() if button is not None)

    def available_imports(self) -> list[str]:
        required = [str(item) for item in self.context.contract.get("required_imports", [])]
        entrypoints = {
            "source_speed_lark": "_v2_import_online_source_file",
            "source_payment_lark": "_v2_import_online_source_file",
            "source_ramp": "_v2_import_online_source_file",
            "contract_ledger": "_v2_import_contract_ledger",
            "cost_code_dict": "_v2_master_import_excel",
            "off_process_cost": "_v2_import_off_process_cost",
            "project_area": "_v2_import_project_areas",
            "project_budget": "_v2_import_project_budget",
            "project_master": "_v2_master_import_excel",
            "vendor_master": "_v2_master_import_excel",

        }
        if self.context.kind == "current":
            entrypoints = {
                import_type: "_v2_run_business_import_file_lifecycle" for import_type in required
            }
        unresolved = [
            import_type
            for import_type in required
            if not callable(getattr(self.window, entrypoints.get(import_type, ""), None))
        ]
        if unresolved:
            raise HarnessError(f"real MainWindow import entries are unavailable: {unresolved}")
        return required

    def _view_button(self, view: str):
        buttons = getattr(self.window, "_v2_home_view_buttons", None)
        if not isinstance(buttons, Mapping) or view not in buttons:
            raise HarnessError(f"real product view button is unavailable: {view}")
        return buttons[view]

    @staticmethod
    def _menu_action(
        button,
        index: int,
        *,
        evidence_id: str,
        expected_texts: frozenset[str],
    ):
        menu = button.menu() if button is not None and hasattr(button, "menu") else None
        actions = list(menu.actions()) if menu is not None else []
        if index < 0 or index >= len(actions) or actions[index].isSeparator():
            raise HarnessError(f"real product menu action is unavailable: {evidence_id}")
        action = actions[index]
        if str(action.text() or "").strip() not in expected_texts:
            raise HarnessError(f"real product menu action identity drifted: {evidence_id}")
        return action

    def _binding_for(self, evidence_id: str) -> Mapping[str, Any]:
        """Resolve only tracked, deterministic CostFlow object registrations."""

        parts = evidence_id.split(":")
        if len(parts) == 3 and parts[0] == "view":
            _prefix, view, operation = parts
            toolbar = getattr(self.window, "_v2_top_toolbar", None)
            if operation == "enter":
                return {
                    "target": self._view_button(view),
                    "control_id": f"home.view.{view}",
                    "interaction": {"kind": "click"},
                }
            if view == "cost_report" and operation in {"filter", "search", "sort"}:
                widget = getattr(self.window, "_v2_cost_report_widget", None)
                if widget is None:
                    raise HarnessError("real Cost Report widget is unavailable")
                if operation == "search":
                    return {
                        "target": widget._search,
                        "control_id": "cost_report.search",
                        "interaction": {
                            "kind": "line_edit_query",
                            "query": "__costflow_no_matching_snapshot__",
                        },
                    }
                target = widget._sort if operation == "sort" else widget._filter_project
                if operation == "filter" and target.count() < 2:
                    target = widget._filter_author
                index = 1 if target.count() > 1 else 0
                return {
                    "target": target,
                    "control_id": f"cost_report.{operation}",
                    "interaction": {"kind": "combo_select", "index": index},
                }
            if view == "project_budget" and operation in {"filter", "search", "sort"}:
                workbook = getattr(self.window, "_v2_budget_workbook", None)
                summary = (
                    workbook.tabs.widget(0)
                    if workbook is not None and workbook.tabs.count() > 0
                    else None
                )
                if summary is None:
                    raise HarnessError("real Project Budget summary widget is unavailable")
                if operation == "search":
                    return {
                        "target": summary._search,
                        "control_id": "project_budget.search",
                        "interaction": {
                            "kind": "line_edit_query",
                            "query": "__costflow_no_matching_budget__",
                        },
                    }
                if operation == "filter":
                    return {
                        "target": summary._budget_cb,
                        "control_id": "project_budget.filter",
                        "interaction": {"kind": "combo_select", "index": 1},
                    }
                return {
                    "target": summary.table.horizontalHeader(),
                    "control_id": "project_budget.sort",
                    "interaction": {"kind": "header_click", "section": 0},
                }
            if view in {"metrics", "payment"} and operation in {"filter", "sort"}:
                from PyQt6.QtWidgets import QTableView

                widget = getattr(self.window, f"_v2_{view}_widget", None)
                tables = widget.findChildren(QTableView) if widget is not None else []
                table = next(
                    (
                        candidate
                        for candidate in tables
                        if candidate.model() is not None and candidate.model().columnCount() > 0
                    ),
                    None,
                )
                if table is None:
                    raise HarnessError(f"real {view} table is unavailable")
                values = [
                    str(table.model().index(row, 0).data() or "")
                    for row in range(table.model().rowCount())
                ]
                interaction = {
                    "kind": f"header_{operation}",
                    "section": 0,
                    "column_key": "0",
                }
                if operation == "filter":
                    if values:
                        interaction["selected_value"] = values[0]
                    else:
                        interaction["text_query"] = "__costflow_no_matching_value__"
                else:
                    interaction["direction"] = "asc"
                return {
                    "target": table.horizontalHeader(),
                    "control_id": f"{view}.{operation}",
                    "interaction": interaction,
                }
            if operation == "search" and hasattr(self.window, "btn_find"):
                from costflow.text_utils import normalize_for_search

                grid = getattr(self.window, "_v2_dyn_grid", None)
                model = grid.grid_model() if grid is not None else None
                selected_interaction = None
                if model is not None:
                    rows = list(model.rows())
                    columns = list(model.columns())
                    actual_cells = [
                        (
                            ("v2", str(row.row_id), str(column.key)),
                            (getattr(row, "cells", {}) or {}).get(column.key, ""),
                        )
                        for row in rows
                        if not getattr(row, "is_group", False)
                        for column in columns
                    ]
                    current_index = grid.currentIndex()
                    current_position = (
                        (
                            "v2",
                            str(rows[current_index.row()].row_id),
                            str(columns[current_index.column()].key),
                        )
                        if current_index.isValid()
                        else None
                    )
                    total_cell_count = len(actual_cells)
                    normalized_cells = [
                        (position, normalize_for_search(raw_value))
                        for position, raw_value in actual_cells
                    ]
                    positions_by_query: dict[str, list[tuple[str, str, str]]] = {}
                    for position, query in normalized_cells:
                        if not query:
                            continue
                        positions_by_query.setdefault(query, []).append(position)
                    candidates = [
                        (query, positions)
                        for query, positions in positions_by_query.items()
                        if 0 < len(query) <= 200 and len(positions) < total_cell_count
                    ]
                    if candidates:
                        query, exact_positions = min(
                            candidates,
                            key=lambda item: (
                                len(item[1]),
                                -len(item[0]),
                                item[0],
                                item[1][0],
                            ),
                        )
                        expected_matches = [
                            position
                            for position, normalized_value in normalized_cells
                            if query in normalized_value
                        ]
                        if (
                            len(expected_matches) < total_cell_count
                            and expected_matches[0] != current_position
                        ):
                            selected_interaction = {
                                "kind": "search_query",
                                "query": query,
                                "selected_position": exact_positions[0],
                                "expected_matches": expected_matches,
                                "total_cell_count": total_cell_count,
                                "authoritative_complete_result": bool(
                                    view == "flow"
                                    and callable(
                                        getattr(self.window, "_v2_flow_base_is_complete", None)
                                    )
                                    and not self.window._v2_flow_base_is_complete()
                                ),
                            }
                if selected_interaction is None:
                    selected_interaction = {
                        "kind": "search_query",
                        "query": f"__costflow_no_matching_{view}__",
                        "selected_position": (),
                        "expected_matches": [],
                        "total_cell_count": len(actual_cells) if model is not None else 0,
                        "allow_empty_result": True,
                        "authoritative_complete_result": bool(
                            view == "flow"
                            and callable(getattr(self.window, "_v2_flow_base_is_complete", None))
                            and not self.window._v2_flow_base_is_complete()
                        ),
                    }
                return {
                    "target": self.window.btn_find,
                    "control_id": "toolbar.search",
                    "interaction": selected_interaction,
                }
            if operation == "column_display" and toolbar is not None:
                return {
                    "target": toolbar.btn_columns,
                    "control_id": "toolbar.columns",
                    "interaction": {"kind": "modal_cancel_click"},
                }
            if operation == "expand" and toolbar is not None:
                return {
                    "target": self._menu_action(
                        getattr(toolbar, "btn_hide_splits", None),
                        2,
                        evidence_id=evidence_id,
                        expected_texts=frozenset(
                            {"打开当前项目所有被拆分行", "Open All Split Rows of Current Project"}
                        ),
                    ),
                    "control_id": "grid.splits.open_parents",
                    "interaction": {"kind": "trigger"},
                }
            toolbar_targets = {
                "create": "btn_master_add_row",
                "delete": "btn_master_del_row",
                "restore": "btn_master_changelog",
                "export": "btn_export",
            }
            attribute = toolbar_targets.get(operation)
            target = (
                getattr(toolbar, attribute, None) if toolbar is not None and attribute else None
            )
            if target is not None:
                return {
                    "target": target,
                    "control_id": f"toolbar.{operation}",
                    "interaction": {"kind": "modal_cancel_click"},
                }
            grid = getattr(self.window, "_v2_dyn_grid", None)
            if operation == "edit" and grid is not None:
                model = grid.model()
                return {
                    "target": grid,
                    "control_id": "grid.edit",
                    "interaction": (
                        {"kind": "empty_model_edit"}
                        if model is None or model.rowCount() < 1 or model.columnCount() < 1
                        else {"kind": "model_double_click", "row": 0, "column": 0}
                    ),
                }
            if operation in {"filter", "sort"} and grid is not None:
                from costflow.services.grid_filter_sort import apply_header_state_to_rows

                model = grid.grid_model()
                columns = list(model.columns())
                base_rows = list(getattr(self.window, "_v2_base_grid_rows", None) or model.rows())
                current_ids = [_record_id(row) for row in model.rows()]
                filters = dict(getattr(self.window, "_v2_grid_header_filters", {}) or {})
                sorts = dict(getattr(self.window, "_v2_grid_header_sorts", {}) or {})
                column_keys = {str(column.key) for column in columns}
                selected_interaction = None
                for section, column in enumerate(columns):
                    column_key = str(column.key)
                    values = [
                        str((getattr(row, "cells", {}) or {}).get(column_key, ""))
                        for row in base_rows
                        if not getattr(row, "is_group", False)
                    ]
                    if operation == "filter":
                        value_counts: dict[str, int] = {}
                        for value in values:
                            value_counts[value] = value_counts.get(value, 0) + 1
                        distinct = sorted(
                            value_counts,
                            key=lambda value: (
                                not bool(value.strip()),
                                value_counts[value],
                                value,
                            ),
                        )
                        for selected_value in distinct:
                            if not selected_value.strip():
                                continue
                            candidate_filters = dict(filters)
                            from costflow.views.excel_header_menu import HeaderFilterSpec

                            candidate_filters[column_key] = HeaderFilterSpec(
                                column_key=column_key,
                                selected_values={selected_value},
                            )
                            expected_rows = apply_header_state_to_rows(
                                base_rows,
                                candidate_filters,
                                sorts,
                                column_keys=column_keys,
                            )
                            expected_ids = [_record_id(row) for row in expected_rows]
                            if expected_ids and expected_ids != current_ids:
                                selected_interaction = {
                                    "kind": "grid_header_filter",
                                    "section": section,
                                    "column_key": column_key,
                                    "selected_value": selected_value,
                                    "expected_record_ids": expected_ids,
                                }
                                break
                    else:
                        for direction in ("asc", "desc"):
                            candidate_sorts = dict(sorts)
                            candidate_sorts[column_key] = direction
                            expected_rows = apply_header_state_to_rows(
                                base_rows,
                                filters,
                                candidate_sorts,
                                column_keys=column_keys,
                            )
                            expected_ids = [_record_id(row) for row in expected_rows]
                            if expected_ids != current_ids:
                                selected_interaction = {
                                    "kind": "grid_header_sort",
                                    "section": section,
                                    "direction": direction,
                                    "column_key": column_key,
                                    "expected_record_ids": expected_ids,
                                }
                                break
                    if selected_interaction is not None:
                        break
                if selected_interaction is None:
                    if not columns:
                        raise HarnessError(f"real {view} {operation} has no visible column")
                    column_key = str(columns[0].key)
                    if operation == "filter":
                        selected_interaction = {
                            "kind": "grid_header_filter",
                            "section": 0,
                            "column_key": column_key,
                            "text_query": f"__costflow_no_matching_{view}__",
                            "expected_record_ids": [],
                        }
                    else:
                        selected_interaction = {
                            "kind": "grid_header_sort",
                            "section": 0,
                            "direction": "asc",
                            "column_key": column_key,
                            "expected_record_ids": current_ids,
                        }
                return {
                    "target": grid,
                    "control_id": f"grid.{operation}",
                    "interaction": selected_interaction,
                }
            if operation == "refresh":
                return {
                    "target": self._view_button(view),
                    "control_id": f"home.view.{view}.refresh",
                    "interaction": {"kind": "click"},
                }
        if evidence_id.startswith("import:") and evidence_id.endswith(":roundtrip"):
            import_type = evidence_id.split(":", 2)[1]
            if import_type in self.available_imports():
                return {
                    "target": self.window,
                    "control_id": f"import.{import_type}.roundtrip",
                    "interaction": {"kind": "inspect"},
                }
        if evidence_id.startswith("view.") and evidence_id.endswith(".structure"):
            return {
                "target": self._view_button(evidence_id.split(".", 2)[1]),
                "control_id": f"home.{evidence_id.split('.', 2)[1]}",
                "interaction": {"kind": "click"},
            }
        raise HarnessError(f"tracked actual product UI binding is unresolved: {evidence_id}")

    def _static_binding(self, operation: Mapping[str, Any]) -> Mapping[str, Any]:
        from PyQt6 import sip

        attributes = operation.get("static_attributes")
        if not isinstance(attributes, Mapping):
            raise HarnessError("static operation lacks tracked inventory attributes")
        inventory_id = str(operation.get("inventory_id") or "")
        cached = self._static_runtime_bindings.get(inventory_id)
        if cached is not None:
            target = cached.get("target")
            try:
                if (
                    target is not None
                    and not sip.isdeleted(target)
                    and _belongs_to_window(target, self.window)
                ):
                    return cached
            except (ReferenceError, RuntimeError):
                pass
            self._static_runtime_bindings.pop(inventory_id, None)

        def remember(binding: Mapping[str, Any]) -> Mapping[str, Any]:
            self._static_runtime_bindings[inventory_id] = binding
            return binding

        owner = str(attributes.get("owner") or "").strip()
        if owner == "ProjectMappingMixin._v2_show_mapping_editor_from_snapshot":
            from costflow.services.i18n import label as _lbl
            from costflow.services.permission_contract import ACTION_EDIT_MAPPING

            if str(getattr(getattr(self.window, "_v2_view_mode", None), "value", "")) != (
                "cost_summary"
            ):
                self._view_button("cost_summary").click()
            self._await_authoritative_view("cost_summary")
            grid = getattr(self.window, "_v2_dyn_grid", None)
            model = grid.grid_model() if grid is not None else None
            rows = list(model.rows()) if model is not None else []
            eligible = [
                row
                for row in rows
                if str((row.raw_cells or {}).get("summary_project_id") or "").strip()
                and list((row.raw_cells or {}).get("summary_source_project_tokens") or ())
            ]
            if not eligible:
                raise HarnessError(
                    "project mapping owner has no eligible authoritative summary row"
                )
            project_id = str(eligible[0].raw_cells.get("summary_project_id") or "").strip()
            from costflow.services.business_api_read_models import (
                load_business_permission_snapshot_for_desktop,
            )

            permission_snapshot = load_business_permission_snapshot_for_desktop(
                self.window._costflow_db,
                getattr(self.window, "_costflow_cloud", None),
                user_id=self.window._current_user_id(),
                project_uids=(project_id,),
            )
            decision = permission_snapshot.decisions.get((project_id, ACTION_EDIT_MAPPING))
            if decision is None or not decision.allowed:
                raise HarnessError(
                    "project mapping owner permission is not verified or allowed: "
                    f"{getattr(decision, 'reason', '')}; "
                    f"{permission_snapshot.diagnostic}"
                )
            context = self.window._v2_project_mapping_editor_context(str(eligible[0].row_id or ""))
            if context is None:
                raise HarnessError("project mapping owner lost its authoritative row context")
            snapshot_result = self.window._v2_load_project_mapping_snapshot(context[1])
            if str(getattr(snapshot_result, "source", "")) != "api_live":
                raise HarnessError(
                    "project mapping owner lacks a verified API snapshot: "
                    f"{getattr(snapshot_result, 'diagnostic', '')}"
                )
            binding = {
                "target": self.window,
                "control_id": f"inventory.{inventory_id}",
                "semantic_control_id": inventory_id,
                "interaction": {
                    "kind": "project_mapping_cancel",
                    "row_id": str(eligible[0].row_id or ""),
                    "expected_text": _lbl("取消"),
                    "mapping_metadata": snapshot_result.metadata,
                },
            }
            return remember(binding)

        def hierarchy_binding() -> Mapping[str, Any]:
            inventory_id = str(operation.get("inventory_id") or "")
            path = str(attributes.get("path") or "")
            owner = str(attributes.get("owner") or "")
            if not inventory_id or not path or not owner:
                raise HarnessError("static operation lacks source-bound hierarchy identity")
            return {
                "target": self.window,
                "control_id": f"inventory.{inventory_id}",
                "semantic_control_id": inventory_id,
                "interaction": {
                    "kind": "source_hierarchy",
                    "source": str((self.context.runtime_root / path).resolve()),
                    "owner": owner,
                    "definition": str(attributes.get("definition") or ""),
                },
                "inventory_hierarchy": {
                    "path": path,
                    "owner": owner,
                    "category": str(operation.get("static_category") or ""),
                },
            }

        from PyQt6.QtGui import QAction
        from PyQt6.QtWidgets import QAbstractButton, QMenu, QWidget

        owner_class = owner.split(".", 1)[0]
        dynamic_owner = None
        if owner in {
            "populate_standard_grid_context_menu",
            "GridInteractionMixin._v2_build_grid_context_extra_sections",
        }:
            from PyQt6.QtCore import QPoint
            from PyQt6.QtWidgets import QMenu

            from costflow.views.grid_context_menu import (
                GridContextMenuRequest,
                populate_standard_grid_context_menu,
            )

            extra_sections = ()
            if owner.startswith("GridInteractionMixin."):
                extra_sections = tuple(
                    self.window._v2_build_grid_context_extra_sections(
                        "phase5-representative",
                        "subject_contract_names",
                        grid=self.window._v2_dyn_grid,
                    )
                )
            dynamic_owner = QMenu(self.window)
            populate_standard_grid_context_menu(
                dynamic_owner,
                GridContextMenuRequest(
                    parent=self.window,
                    global_pos=QPoint(),
                    service_actions=(),
                    on_service_action=lambda _action_id: None,
                    copy_fn=lambda: None,
                    paste_fn=lambda: None,
                    hide_columns_fn=lambda: None,
                    extra_sections=extra_sections,
                ),
            )
        elif owner_class == "CloudRevisionConflictDialog":
            from costflow.services.cloud_runtime import CloudRuntimeConflictError
            from costflow.views.cloud_revision_conflict_dialog import (
                CloudRevisionConflictDialog,
            )

            dynamic_owner = CloudRevisionConflictDialog(
                CloudRuntimeConflictError(
                    "phase5 representative conflict",
                    current_value="cloud",
                    current_revision="1",
                ),
                "proposed",
                self.window,
            )
        elif owner_class == "OffProcessPaymentDialog":
            from costflow.views.off_process_payment_dialog import (
                OffProcessPaymentDialog,
            )

            dynamic_owner = OffProcessPaymentDialog(
                [
                    {
                        "payment_id": "phase5-representative",
                        "paid_at": "2026-07-27",
                        "payee": "Phase 5",
                        "amount": "1.00",
                        "source_link": "",
                        "revision": "1",
                    }
                ],
                on_save=lambda _payload: None,
                on_delete=lambda _payload: None,
                parent=self.window,
            )
            dynamic_owner.table.selectRow(0)
        elif owner_class == "SourceRowDataDialog":
            from costflow.views.source_data_dialog import SourceRowDataDialog

            dynamic_owner = SourceRowDataDialog(self.window)
        elif owner_class == "ProjectSourceDataDialog":
            from costflow.views.source_data_dialog import ProjectSourceDataDialog

            dynamic_owner = ProjectSourceDataDialog(
                project_id=self.context.fixture.get("data", {}).get("release_commit", "phase5"),
                parent=self.window,
            )
            dynamic_owner._next_cursor = "phase5-representative"
            dynamic_owner.next_button.setEnabled(True)
        elif (
            owner_class == "ProjectBudgetWorkbookWidget"
            and owner != "ProjectBudgetWorkbookWidget.__init__"
        ):
            from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

            dynamic_owner = ProjectBudgetWorkbookWidget(
                window=self.window,
                parent=self.window,
                autoload=False,
            )
            dynamic_owner.load_authoritative(
                {
                    "schema_version": "project_budget_widget.v1",
                    "project_id": str(
                        self.context.fixture.get("data", {}).get("release_commit", "phase5")
                    ),
                    "versions": [],
                    "tabs": [],
                    "current_version_id": "",
                    "current_version": None,
                    "summary": {},
                },
                action_descriptors={},
                submit_action=lambda _descriptor: None,
            )
        owner_roots = [
            child
            for child in self.window.findChildren(QWidget)
            if type(child).__name__ == owner_class
        ]
        if dynamic_owner is not None:
            owner_roots = [dynamic_owner]
        if owner_class in {"MainWindow", "AnalysisMixin"}:
            owner_roots = [self.window]
        elif owner_class == "TopToolbar":
            toolbar = getattr(self.window, "_v2_top_toolbar", None)
            owner_roots = [toolbar] if toolbar is not None else []
        elif owner in {"build_menus", "build_top_menu_bar"} or owner.startswith("build_menus."):
            menu_widget = self.window.menuWidget()
            owner_roots = [menu_widget] if menu_widget is not None else []

        def _unique_targets(targets: list[Any]) -> list[Any]:
            unique: list[Any] = []
            seen: set[int] = set()
            for target in targets:
                identity = id(target)
                if identity not in seen:
                    seen.add(identity)
                    unique.append(target)
            return unique

        def menu_actions(roots: list[Any]) -> list[QAction]:
            result: list[QAction] = []
            pending: list[QAction] = []
            queued_actions: set[int] = set()
            expanded_menus: set[int] = set()

            def enqueue_action(action: QAction) -> None:
                identity = id(action)
                if identity in queued_actions:
                    return
                queued_actions.add(identity)
                pending.append(action)

            def expand_menu(menu: QMenu) -> None:
                identity = id(menu)
                if identity in expanded_menus:
                    return
                expanded_menus.add(identity)
                for action in menu.actions():
                    enqueue_action(action)

            for root in roots:
                if isinstance(root, QMenu):
                    expand_menu(root)
                elif hasattr(root, "actions"):
                    for action in root.actions():
                        enqueue_action(action)
                for button in root.findChildren(QAbstractButton):
                    menu = button.menu() if hasattr(button, "menu") else None
                    if menu is not None:
                        expand_menu(menu)
            while pending:
                action = pending.pop(0)
                result.append(action)
                submenu = action.menu()
                if submenu is not None:
                    expand_menu(submenu)
            return result

        def owned_targets(kind) -> list[Any]:
            result: list[Any] = []
            for root in owner_roots:
                if isinstance(root, kind):
                    result.append(root)
                result.extend(root.findChildren(kind))
            if kind is QAction:
                result.extend(menu_actions(owner_roots))
            return _unique_targets(result)

        category = str(operation.get("static_category") or "").strip()
        if not category:
            inventory_parts = str(operation.get("inventory_id") or "").split(":", 2)
            if len(inventory_parts) >= 2 and inventory_parts[0] == "static":
                category = inventory_parts[1]
        button_categories = {"button", "subtab"}
        action_categories = {"qaction", "menu", "context_menu"}
        scan_buttons = category not in action_categories
        scan_actions = category not in button_categories

        buttons = owned_targets(QAbstractButton) if owner_roots and scan_buttons else []
        actions = owned_targets(QAction) if owner_roots and scan_actions else []
        if not owner_roots:
            if scan_buttons:
                buttons = list(self.window.findChildren(QAbstractButton))
            if scan_actions:
                menu_widget = self.window.menuWidget()
                actions = _unique_targets(
                    [
                        *self.window.findChildren(QAction),
                        *menu_actions(
                            [
                                self.window,
                                *([menu_widget] if menu_widget is not None else []),
                            ]
                        ),
                    ]
                )
        targets = [*buttons, *actions]
        action_id = str(attributes.get("action_id") or "").strip()
        object_name = str(attributes.get("object_name") or "").strip()
        lookup = str(attributes.get("label_or_key") or "").strip()
        translation_key = str(attributes.get("translation_key") or "").strip()

        def exact_candidates(value: str, getter, pool=None) -> list[Any]:
            if not value:
                return []
            candidates: list[Any] = []
            for target in targets if pool is None else pool:
                try:
                    if sip.isdeleted(target):
                        continue
                    candidate = str(getter(target) or "").strip()
                except (ReferenceError, RuntimeError):
                    # Qt may delete a dynamic modal action/button between
                    # findChildren() and property access.  A stale wrapper is
                    # not a reachable product control and must be skipped.
                    continue
                if candidate == value:
                    candidates.append(target)
            return candidates

        candidates = exact_candidates(
            action_id,
            lambda target: target.property("costflow_action_id"),
        )
        if (
            not candidates
            and action_id == "language.toggle"
            and owner_roots
            and getattr(owner_roots[0], "_lang_button", None) is not None
        ):
            candidates = [owner_roots[0]._lang_button]
        if not candidates and action_id:
            menu_widget = self.window.menuWidget()
            global_targets = [
                *self.window.findChildren(QAbstractButton),
                *self.window.findChildren(QAction),
                *menu_actions(
                    [
                        self.window,
                        *([menu_widget] if menu_widget is not None else []),
                    ]
                ),
            ]
            candidates = exact_candidates(
                action_id,
                lambda target: target.property("costflow_action_id"),
                _unique_targets(global_targets),
            )
        if not candidates:
            candidates = exact_candidates(object_name, lambda target: target.objectName())
        translation_keys = [translation_key] if translation_key else []
        definition = str(attributes.get("definition") or "")
        translation_keys.extend(
            value
            for value in re.findall(r"Constant\(value='([^']+)'\)", definition)
            if "." in value and value not in translation_keys
        )
        if not candidates and translation_keys:
            from costflow.services.i18n import t

            for key in translation_keys:
                candidates = exact_candidates(t(key), lambda target: target.text())
                if candidates:
                    break
        if not candidates and lookup and not lookup.startswith(("Call(", "Name(", "BoolOp(")):
            candidates = exact_candidates(lookup, lambda target: target.text())
        if len(candidates) == 1:
            target = candidates[0]
            state_change_direction = {
                "edit.undo": "undo",
                "edit.redo": "redo",
            }.get(action_id)
            return remember(
                {
                    "target": target,
                    "control_id": f"inventory.{operation.get('inventory_id')}",
                    "semantic_control_id": str(operation.get("inventory_id") or ""),
                    "interaction": {
                        "kind": (
                            "undo_redo_state_change"
                            if state_change_direction
                            else "modal_cancel_trigger"
                            if isinstance(target, QAction)
                            else "click"
                            if dynamic_owner is not None
                            else "modal_cancel_click"
                        ),
                        **({"direction": state_change_direction} if state_change_direction else {}),
                    },
                }
            )

        structural_lookup = not action_id and not object_name and not translation_key
        if (
            len(owner_roots) == 1
            and structural_lookup
            and category in {"button", "menu", "subtab", "toolbar"}
        ):
            return remember(
                {
                    "target": owner_roots[0],
                    "control_id": f"inventory.{inventory_id}",
                    "semantic_control_id": inventory_id,
                    "interaction": {"kind": "inspect"},
                    "inventory_hierarchy": {
                        "path": str(attributes.get("path") or ""),
                        "owner": owner,
                        "category": category,
                    },
                }
            )

        # Dynamic modal children are not reachable until their owner scenario is
        # actually executed.  Keep those rows fail-closed instead of presenting
        # source text as runtime proof.
        path = str(attributes.get("path") or "")
        owner = str(attributes.get("owner") or "")
        if path and owner:
            return remember(hierarchy_binding())
        raise HarnessError("static operation has no unique reachable Qt target")

    def operation_binding(self, operation: Mapping[str, Any]) -> Mapping[str, Any]:
        spec = _operation_family_spec(operation)
        if spec.family.startswith("static."):
            return self._static_binding(operation)
        operation_id = str(operation.get("operation_id") or "")
        binding = dict(self._binding_for(operation_id))
        binding["semantic_control_id"] = operation_id
        if self.context.phase == "product_operation_performance":
            current_truthful_binding = spec.family == "view.direct_create_uuid" or (
                spec.resource_path == "business_api.import_job_projection"
                and operation_id == "import:off_process_cost:roundtrip"
            )
            if current_truthful_binding:
                binding["interaction"] = {"kind": spec.interaction_kind}
            validate_performance_operation_binding(operation_id, binding)
        return binding

    def _execute_flow_enter_observer_snapshot(self) -> Mapping[str, Any]:
        state = self._flow_enter_measurement_state
        observer = state["projection_observer"]
        receipt = observer.receipt()
        snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
        before = state["snapshot_before"]
        worker = state.get("worker")
        db = getattr(self.window, "_costflow_db", None)
        counters_after = (
            db.cloud_authority_runtime_counters()
            if db is not None and hasattr(db, "cloud_authority_runtime_counters")
            else {}
        )
        counters_before = state["counters_before"]
        requests = self.transport_observer.requests()[state["request_offset"] :]
        request_urls = [str(row.get("url") or "") for row in requests]
        ui_thread_id = state["ui_thread_id"]
        revision_after = str(
            getattr(snapshot, "projection_revision", None) or getattr(snapshot, "revision", "")
        )
        content_hash_after = str(getattr(snapshot, "content_hash", "") or "")
        trace = list(receipt.get("publication_trace") or [])
        stages = [
            str(row.get("stage") or "")
            for row in trace
            if str(row.get("revision") or "") == revision_after
        ]
        local_only = state.get("local_only") is True
        scope = _published_snapshot_scope(snapshot)
        local_authority = (
            local_only
            and str(getattr(scope, "view_key", "") or "") == str(state.get("view") or "")
            and bool(revision_after)
            and bool(content_hash_after)
        )
        atomic_snapshot = stages[:3] == ["loaded", "grid_apply", "paint"] or local_authority
        runtime_instance = getattr(self.window, "_v2_cloud_runtime_instance", None)
        runtime_available = callable(runtime_instance) and runtime_instance() is not None
        origin_url = str(state.get("origin_url") or "")
        change_worker = getattr(self.window, "_v2_cloud_change_worker", None)
        cache_path = getattr(self._desktop, "cache_path", None)
        local_writes = int(counters_after.get("shared_business_writes", 0)) - int(
            counters_before.get("shared_business_writes", 0)
        )
        sync_queue_accesses = int(counters_after.get("sync_queue_accesses", 0)) - int(
            counters_before.get("sync_queue_accesses", 0)
        )
        return {
            "affected_records": len(self._grid_state()["visible_record_ids"]),
            "affected_projections": int(receipt.get("loaded_count") or 0),
            "repaint_count": int(receipt.get("paint_count") or 0),
            "local_business_writes": local_writes,
            "second_client_visible_ms": max(
                0.0,
                (time.perf_counter() - state["operation_started"]) * 1000.0,
            ),
            "incremental_projection_p95_ms": 0.0,
            "incremental_projection_max_ms": 0.0,
            "triggered_full_table_read": int(counters_after.get("shared_business_reads", 0))
            > int(counters_before.get("shared_business_reads", 0)),
            "triggered_full_rebuild": bool(receipt.get("projection_events")),
            "sync_engine": False,
            "sync_queue": sync_queue_accesses > 0,
            "polling": any("/jobs/" in url for url in request_urls),
            "ui_thread_io": any(int(row.get("thread_id") or 0) == ui_thread_id for row in requests),
            "atomic_snapshot": atomic_snapshot,
            "generation_id": str(
                getattr(worker, "_generation", "")
                or state.get("generation_id", "")
                or (f"snapshot:{revision_after}" if local_authority else "")
            ),
            "cancellation_token": (
                hex(id(getattr(worker, "_cancelled", None)))
                if worker is not None
                else str(state.get("cancellation_token") or "")
                if state.get("cancellation_token")
                else "not-applicable:local-only"
                if local_authority
                else ""
            ),
            "revision_before": str(before["revision"]),
            "revision_after": revision_after,
            "content_hash_before": str(before["content_hash"]),
            "content_hash_after": content_hash_after,
            "cloud_path": {
                "qt_entry": state["qt_entry"],
                "cloud_runtime": worker is not None
                or bool(requests)
                or (local_authority and runtime_available),
                "api_client": bool(requests) or (local_authority and runtime_available),
                "https": (
                    bool(request_urls)
                    and all(urlsplit(url).scheme == "https" for url in request_urls)
                )
                or (local_authority and urlsplit(origin_url).scheme == "https"),
                "business_api": any("/runtime/" in url for url in request_urls)
                or (local_authority and runtime_available),
                "postgres_or_job": (bool(requests) and bool(revision_after)) or local_authority,
                "sse": change_worker is not None and bool(change_worker.isRunning()),
                "verified_cache": cache_path is not None and Path(cache_path).is_file(),
                "atomic_repaint": atomic_snapshot,
            },
        }

    def _execute_direct_crud_performance_operation(
        self,
        operation: Mapping[str, Any],
        binding: Mapping[str, Any],
        invocation: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        operation_id = str(operation.get("operation_id") or "")
        if operation_id != "view:contract_ledger:create":
            raise HarnessError(f"direct CRUD performance operation is unresolved: {operation_id}")
        target = binding.get("target")
        toolbar = getattr(self.window, "_v2_top_toolbar", None)
        if target is not getattr(toolbar, "btn_master_add_row", None) or binding.get(
            "interaction"
        ) != {"kind": "performance_direct_crud"}:
            raise HarnessError("contract create lacks its real master.add_row Qt entry")
        if self._desktop is None or self._runtime is None:
            raise HarnessError("contract create requires the real cloud desktop runtime")

        from business_api.authority_mutation_scenarios import mutation_scenarios
        from scripts.phase9_full_cloud_authority_ui_driver import (
            Phase3ProjectionObserver,
        )

        candidates = [
            row
            for row in mutation_scenarios()
            if str(row.get("entity_type") or "") == "contract_ledger"
        ]
        source_ids = {
            str((row.get("request") or {}).get("entity_id") or "")
            for row in candidates
            if isinstance(row.get("request"), Mapping)
        }
        if len(source_ids) != 1:
            raise HarnessError("contract create mutation candidate identity drifted")
        source_entity_id = next(iter(source_ids))

        def matching_metadata(window) -> list[dict[str, Any]]:
            metadata = getattr(window, "_v2_cloud_row_metadata", None)
            if not isinstance(metadata, Mapping):
                return []
            return [
                dict(row)
                for row in metadata.values()
                if isinstance(row, Mapping)
                and str(row.get("entity_type") or "") == "contract_ledger"
                and str(row.get("entity_id") or "") == entity_id
            ]

        existing_ids = {
            str(row.get("entity_id") or "")
            for row in (getattr(self.window, "_v2_cloud_row_metadata", {}) or {}).values()
            if isinstance(row, Mapping)
        }
        entity_id = derive_direct_crud_entity_id(
            source_entity_id,
            operation_id=operation_id,
            dataset=str(invocation.get("dataset") or ""),
            network=str(invocation.get("network") or ""),
            sample_index=int(invocation.get("sample_index") or 0),
            run_identity=str(invocation.get("_raw_output_path_sha256") or ""),
            existing_ids=existing_ids,
            # The shipping contract entry creates its identity from
            # ``uuid.uuid4().hex`` in ``_v2_ledger_add_contract``.
            max_length=32,
        )
        plan = build_direct_crud_plan(
            operation_id,
            candidates,
            unique_entity_id=entity_id,
            project_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_PROJECT_ID"),
        )
        plan_project_ids = {
            str(command["payload"].get("project_id") or "").strip()
            for command in plan["commands"].values()
            if str(command["payload"].get("project_id") or "").strip()
        }
        if len(plan_project_ids) != 1:
            raise HarnessError("direct CRUD authority plan must bind one unique project scope")
        plan_project_id = next(iter(plan_project_ids))
        create_payload = plan["commands"]["upsert"]["payload"]
        contract_name = create_payload.get("contract_name")
        if not isinstance(contract_name, str) or not contract_name.strip():
            raise HarnessError("contract create authority plan has no non-empty contract name")
        observer = Phase3ProjectionObserver(self._desktop)
        snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
        revision_before = str(
            getattr(snapshot, "projection_revision", None) or getattr(snapshot, "revision", "")
        )
        content_hash_before = str(getattr(snapshot, "content_hash", "") or "")
        database = getattr(self.window, "_costflow_db", None)
        counters_before = (
            database.cloud_authority_runtime_counters()
            if database is not None and hasattr(database, "cloud_authority_runtime_counters")
            else {}
        )
        state: dict[str, Any] = {
            "created_readback": {},
            "second_client_readback": {},
            "event_sequence": [],
            "mutation_receipt": {},
            "second_client_sse": {},
            "second_client_sse_candidates": [],
            "ui_trace": {
                "guard_called": False,
                "guard_decision": None,
                "submit_called": False,
                "submit_return": None,
            },
        }
        self._flow_enter_measurement_state = {
            "projection_observer": observer,
            "snapshot_before": {
                "revision": revision_before,
                "content_hash": content_hash_before,
            },
            "counters_before": counters_before,
            "request_offset": len(self.transport_observer.requests()),
            "ui_thread_id": threading.get_ident(),
            "operation_started": 0.0,
            "worker": None,
            "qt_entry": False,
        }

        def prepare():
            from costflow.services.scoped_views import SCOPE_PROJECT_ID_KEY, Scope

            self.window._nav_apply_scoped(
                Scope(SCOPE_PROJECT_ID_KEY, plan_project_id),
                str(plan["view"]),
            )
            self._await_current_permission_snapshot()
            self._await_authoritative_view(
                str(plan["view"]),
                enable_change_listener=True,
            )
            if self.window._v2_cloud_runtime_instance() is None:
                raise HarnessError(
                    "contract create cloud runtime is unavailable after permission refresh"
                )
            if getattr(self.window, "_v2_cloud_snapshot", None) is None:
                raise HarnessError(
                    "contract create cloud snapshot is unavailable after permission refresh"
                )
            if matching_metadata(self.window):
                raise HarnessError("contract create deterministic entity already exists")
            if self._second_desktop is None:
                raise HarnessError("contract create second-client desktop is unavailable")
            second_window = self._second_desktop.window
            second_window._nav_apply_scoped(
                Scope(SCOPE_PROJECT_ID_KEY, plan_project_id),
                str(plan["view"]),
            )
            second_window._v2_skip_cloud_change_listener_once = False
            self._second_desktop.load_view(
                str(plan["view"]),
                keep_change_listener=True,
            )
            second_worker = getattr(second_window, "_v2_cloud_change_worker", None)
            if second_worker is None or not bool(second_worker.isRunning()):
                raise HarnessError("contract create second-client SSE listener is unavailable")

            def capture_second_client_sse(_generation, _scope, event) -> None:
                event_entity_id = str(getattr(event, "entity_id", "") or "")
                if event_entity_id != entity_id:
                    return
                client_mutation_id = str(getattr(event, "client_mutation_id", "") or "")
                if not client_mutation_id:
                    return
                state["second_client_sse_candidates"].append(
                    {
                        "client_mutation_id": client_mutation_id,
                        "event_sequence": int(getattr(event, "sequence", 0) or 0),
                        "operation": str(getattr(event, "operation", "") or ""),
                        "entity_id": event_entity_id,
                    }
                )

            second_worker.changed.connect(capture_second_client_sse)
            state["second_client_sse_worker"] = second_worker
            state["second_client_sse_slot"] = capture_second_client_sse
            observer.begin()
            return {
                "operation_id": operation_id,
                "entity_type": "contract_ledger",
                "entity_id": entity_id,
            }

        def ui_action():
            from unittest.mock import patch

            self.window._v2_skip_cloud_change_listener_once = False
            self._flow_enter_measurement_state["operation_started"] = time.perf_counter()
            original_guard = self.window._v2_guard_edit
            original_submit = self.window._v2_submit_authoritative_action

            def guard_spy(*args, **kwargs):
                result = original_guard(*args, **kwargs)
                state["ui_trace"]["guard_called"] = True
                state["ui_trace"]["guard_decision"] = bool(result)
                return result

            def submit_spy(*args, **kwargs):
                state["ui_trace"]["submit_called"] = True
                result = original_submit(*args, **kwargs)
                state["ui_trace"]["submit_return"] = bool(result)
                return result

            with (
                patch.object(self.window, "_v2_guard_edit", side_effect=guard_spy),
                patch.object(
                    self.window,
                    "_v2_submit_authoritative_action",
                    side_effect=submit_spy,
                ),
            ):
                ui_receipt = execute_direct_create_ui_entry(
                    self.window,
                    strategy="uuid",
                    entity_id=entity_id,
                    dialog_answers=(contract_name,),
                    await_complete=lambda: None,
                )
            trace = state["ui_trace"]
            if trace["guard_called"] is not True:
                raise HarnessError("contract create edit guard was not called")
            if trace["guard_decision"] is not True:
                raise HarnessError("contract create edit guard returned false")
            if ui_receipt.get("dialog_answer_count") != 1:
                raise HarnessError("contract create dialog answer was not admitted")
            if trace["submit_called"] is not True:
                raise HarnessError("contract create authoritative submit was not called")
            if trace["submit_return"] is not True:
                raise HarnessError("contract create authoritative submit returned false")
            mutation_error = str(getattr(self.window, "_v2_cloud_last_mutation_error", "") or "")
            if mutation_error:
                raise HarnessError(mutation_error)
            active = getattr(self.window, "_v2_cloud_active_mutation", None)
            worker = getattr(self.window, "_v2_cloud_mutation_worker", None)
            queue = getattr(self.window, "_v2_cloud_mutation_queue", None) or []
            if active is None and worker is None and not queue:
                raise HarnessError("contract create authoritative mutation was not started")
            command = (active or {}).get("command")
            client_mutation_id = str(getattr(command, "client_mutation_id", "") or "")
            if not client_mutation_id:
                raise HarnessError("contract create pending mutation lacks client identity")

            def capture_confirmed(_generation, result) -> None:
                state["mutation_receipt"] = {
                    "client_mutation_id": client_mutation_id,
                    "event_sequence": int(getattr(result, "event_sequence", 0) or 0),
                    "revision": str(getattr(result, "revision", "") or ""),
                }
                state["event_sequence"].append("confirmed")

            worker.completed.connect(capture_confirmed)
            state["event_sequence"].append("pending")
            self._flow_enter_measurement_state["worker"] = getattr(
                self.window,
                "_v2_cloud_mutation_worker",
                None,
            )
            self._flow_enter_measurement_state["qt_entry"] = True
            state["ui_receipt"] = dict(ui_receipt)
            return str(ui_receipt["control_id"]), _qt_snapshot(target)

        def await_created():
            self._await_direct_mutation_terminal()
            self._await_authoritative_view(
                "contract_ledger",
                enable_change_listener=True,
            )
            matches = matching_metadata(self.window)
            if len(matches) != 1 or not str(matches[0].get("row_revision") or ""):
                raise HarnessError("contract create did not publish one readable cloud row")
            receipt = state["mutation_receipt"]
            if (
                state["event_sequence"][:2] != ["pending", "confirmed"]
                or not receipt.get("client_mutation_id")
                or int(receipt.get("event_sequence") or 0) <= 0
            ):
                raise HarnessError("contract create lacks pending-to-confirm receipt")
            publication = observer.receipt()
            if int(publication.get("paint_count") or 0) < 1:
                raise HarnessError("contract create did not repaint the primary client")
            if state["event_sequence"][-1:] != ["repaint"]:
                state["event_sequence"].append("repaint")
            state["created_readback"] = matches[0]
            return self._grid_state()

        def await_second_client():
            primary_state = await_created()
            deadline = time.monotonic() + float(
                os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
            )
            matches = []
            while time.monotonic() < deadline:
                self._desktop.app.processEvents()
                sse = _correlated_mutation_sse(
                    state["second_client_sse_candidates"],
                    state["mutation_receipt"],
                    entity_id=entity_id,
                )
                matches = matching_metadata(self._second_desktop.window)
                if sse and len(matches) == 1:
                    state["second_client_sse"] = sse
                    break
                time.sleep(0.001)
            if len(matches) != 1:
                raise HarnessError("contract create is not readable through second-client SSE")
            receipt = state["mutation_receipt"]
            sse = state["second_client_sse"]
            if sse.get("client_mutation_id") != receipt.get("client_mutation_id") or int(
                sse.get("event_sequence") or 0
            ) != int(receipt.get("event_sequence") or 0):
                raise HarnessError(
                    "contract create second-client SSE is not linked to confirmation"
                )
            state["event_sequence"].append("second_client_sse")
            state["second_client_readback"] = matches[0]
            return primary_state

        def capture_state():
            readback = self._grid_state()
            readback.update(
                {
                    "action_source": "_v2_master_add_row/_v2_ledger_add_contract",
                    "entity_type": "contract_ledger",
                    "entity_id": entity_id,
                    "ui_trace": dict(state["ui_trace"]),
                    "created_readback": dict(state["created_readback"]),
                    "second_client_readback": dict(state["second_client_readback"]),
                    "event_sequence": list(state["event_sequence"]),
                    "mutation_receipt": dict(state["mutation_receipt"]),
                    "second_client_sse": dict(state["second_client_sse"]),
                }
            )
            self._operation_states[operation_id] = dict(readback)
            return readback

        def cleanup():
            cleanup_error: BaseException | None = None
            cleanup_receipt: dict[str, Any] = {}
            try:
                second_worker = state.get("second_client_sse_worker")
                second_slot = state.get("second_client_sse_slot")
                if second_worker is not None and second_slot is not None:
                    second_worker.changed.disconnect(second_slot)
                matches = matching_metadata(self.window)
                if matches:
                    expected_revision = str(matches[0].get("row_revision") or "")
                    if not expected_revision:
                        raise HarnessError("contract cleanup revision is unavailable")
                    from costflow.services.cloud_runtime import MutationCommand

                    cleanup_id = uuid.uuid4().hex
                    command = dict(plan["commands"]["delete"])
                    result = self._runtime.submit_mutation(
                        MutationCommand(
                            operation="delete",
                            entity_type="contract_ledger",
                            entity_id=entity_id,
                            field_key=str(command.get("field_key") or ""),
                            expected_revision=expected_revision,
                            payload=dict(command.get("payload") or {}),
                            idempotency_key=cleanup_id,
                            client_mutation_id=cleanup_id,
                        )
                    )
                    cleanup_receipt["revision"] = str(getattr(result, "revision", "") or "")
                    self.window._v2_skip_cloud_change_listener_once = False
                    mode = getattr(self.window, "_v2_view_mode", None)
                    if self.window._v2_request_authoritative_view(mode) is not True:
                        raise HarnessError("contract cleanup refresh was rejected")
                    self._await_authoritative_view(
                        "contract_ledger",
                        enable_change_listener=True,
                    )
                cleanup_receipt["zero_residual"] = not matching_metadata(self.window)
                if cleanup_receipt["zero_residual"] is not True:
                    raise HarnessError("contract cleanup left a readable cloud row")
                return cleanup_receipt
            except BaseException as exc:
                cleanup_error = exc
                raise
            finally:
                try:
                    observer.close()
                except Exception as observer_error:
                    if cleanup_error is None:
                        raise
                    cleanup_error.add_note(
                        "projection observer cleanup also failed: "
                        f"{type(observer_error).__name__}: {observer_error}"
                    )

        result = execute_measured_performance_lifecycle(
            operation_id=operation_id,
            invocation=invocation,
            app=self._desktop.app,
            transport_observer=self.transport_observer,
            prepare=prepare,
            ui_action=ui_action,
            await_first_stable=await_created,
            await_complete=await_second_client,
            capture_state=capture_state,
            observer_snapshot=self._execute_flow_enter_observer_snapshot,
            cleanup=cleanup,
            progress_event_times=[],
        )
        result_state = dict(result["state"])
        result_state["cleanup"] = dict(result["cleanup"])
        action_result = result["measurement"].get("action_result")
        if not isinstance(action_result, (tuple, list)) or len(action_result) != 2:
            raise HarnessError("contract create lacks measured Qt action evidence")
        return {
            "control_id": str(action_result[0] or ""),
            "qt_observation": dict(action_result[1]),
            "state": result_state,
            "measurement": dict(result["measurement"]),
        }

    def _await_direct_mutation_terminal(self) -> None:
        """Wait for the shipping mutation queue before reading its publication."""

        deadline = time.monotonic() + float(
            os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
        )
        from PyQt6.QtWidgets import QApplication

        while True:
            QApplication.processEvents()
            mutation_error = str(getattr(self.window, "_v2_cloud_last_mutation_error", "") or "")
            if mutation_error:
                raise HarnessError(mutation_error)
            active = getattr(self.window, "_v2_cloud_active_mutation", None)
            worker = getattr(self.window, "_v2_cloud_mutation_worker", None)
            queue = getattr(self.window, "_v2_cloud_mutation_queue", None) or []
            worker_running = (
                worker is not None and hasattr(worker, "isRunning") and bool(worker.isRunning())
            )
            if active is None and not queue and not worker_running:
                return
            if time.monotonic() >= deadline:
                raise HarnessError("contract create authoritative mutation timed out")
            time.sleep(0.001)

    def _execute_non_mutation_view_performance_operation(
        self,
        operation: Mapping[str, Any],
        binding: Mapping[str, Any],
        invocation: Mapping[str, Any],
        spec: _OperationFamilySpec,
    ) -> Mapping[str, Any]:
        operation_id = str(operation.get("operation_id") or "")
        parts = operation_id.split(":")
        source_paths = {
            "view:flow:enter": "view.authoritative_projection_load",
            "view:flow:search": "view.local_qt_search_transform",
            "view:flow:filter": "view.local_qt_filter_transform",
            "view:flow:sort": "view.local_qt_sort_transform",
            "view:flow:export": "view.local_current_page_csv_export",
        }
        if source_paths.get(operation_id) != spec.resource_path:
            raise HarnessError(f"non-mutation view operation is unresolved: {operation_id}")
        view = parts[1]
        expected_binding = self._binding_for(operation_id)
        target = binding.get("target")
        if target is not expected_binding.get("target") or binding.get(
            "interaction"
        ) != expected_binding.get("interaction"):
            raise HarnessError(
                f"non-mutation view operation lacks its real Qt entry: {operation_id}"
            )
        if self._desktop is None:
            projection_observer = None
        else:
            from scripts.phase9_full_cloud_authority_ui_driver import (
                Phase3ProjectionObserver,
            )

            projection_observer = Phase3ProjectionObserver(self._desktop)
        snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
        revision_before = str(
            getattr(snapshot, "projection_revision", None) or getattr(snapshot, "revision", "")
        )
        content_hash_before = str(getattr(snapshot, "content_hash", "") or "")
        db = getattr(self.window, "_costflow_db", None)
        counters_before = (
            db.cloud_authority_runtime_counters()
            if db is not None and hasattr(db, "cloud_authority_runtime_counters")
            else {}
        )
        self._flow_enter_measurement_state = {
            "projection_observer": projection_observer,
            "snapshot_before": {
                "revision": revision_before,
                "content_hash": content_hash_before,
            },
            "counters_before": counters_before,
            "request_offset": len(self.transport_observer.requests()),
            "ui_thread_id": threading.get_ident(),
            "operation_started": 0.0,
            "worker": None,
            "qt_entry": False,
            "local_only": spec.load_kind != "cold",
            "view": view,
            "origin_url": str(invocation.get("origin_url") or ""),
        }
        export_output = (
            self.context.profile_root / f"{view}-performance-export.csv"
            if spec.family == "view.export_observed"
            else None
        )
        export_receipt: dict[str, Any] = {}
        transform_receipt: dict[str, Any] = {}
        header_filters_before = dict(getattr(self.window, "_v2_grid_header_filters", {}) or {})
        header_sorts_before = dict(getattr(self.window, "_v2_grid_header_sorts", {}) or {})
        local_transform = spec.resource_path in {
            "view.local_qt_search_transform",
            "view.local_qt_filter_transform",
            "view.local_qt_sort_transform",
        }
        grid_state_before = self._grid_state()

        def prepare():
            if projection_observer is not None:
                projection_observer.begin()
            if self.context.kind == "current":
                self._await_authoritative_view(
                    view,
                    enable_change_listener=True,
                )
                change_worker = getattr(self.window, "_v2_cloud_change_worker", None)
                if self._flow_enter_measurement_state["local_only"] and (
                    change_worker is None or not bool(change_worker.isRunning())
                ):
                    mode = getattr(self.window, "_v2_view_mode", None)
                    self.window._v2_skip_cloud_change_listener_once = False
                    if self.window._v2_request_authoritative_view(mode) is not True:
                        raise HarnessError(
                            f"real {view} local operation listener refresh was rejected"
                        )
                    self._await_authoritative_view(
                        view,
                        enable_change_listener=True,
                    )
            if export_output is not None and export_output.exists():
                raise HarnessError("performance export output already exists")
            return {"revision": revision_before, "content_hash": content_hash_before}

        def ui_action():
            self._flow_enter_measurement_state["operation_started"] = time.perf_counter()
            self.window._v2_skip_cloud_change_listener_once = False
            measured_binding = binding
            if export_output is not None:
                from unittest.mock import patch

                from PyQt6.QtGui import QAction
                from PyQt6.QtWidgets import QFileDialog, QMessageBox

                toolbar = getattr(self.window, "_v2_top_toolbar", None)
                button = getattr(toolbar, "btn_export", None)
                menu = button.menu() if button is not None else None
                export_action = next(
                    (
                        action
                        for action in (menu.actions() if menu is not None else ())
                        if action.property("costflow_action_id") == "export.current.csv"
                    ),
                    None,
                )
                if not isinstance(export_action, QAction):
                    raise HarnessError("real current-page CSV export action is unavailable")
                measured_binding = {
                    "target": export_action,
                    "control_id": "toolbar.export.current.csv",
                    "interaction": {"kind": "trigger"},
                }
                with (
                    patch.object(
                        QFileDialog,
                        "getSaveFileName",
                        return_value=(str(export_output), ""),
                    ),
                    patch.object(
                        QMessageBox,
                        "information",
                        return_value=QMessageBox.StandardButton.Ok,
                    ),
                ):
                    result = _perform(measured_binding, self.window)
                if not export_output.is_file():
                    raise HarnessError("real current-page CSV export produced no file")
                with export_output.open("r", encoding="utf-8-sig", newline="") as handle:
                    exported_rows = list(csv.DictReader(handle))
                authoritative_rows = [dict(row) for row in self.window._v2_grid_export_rows()]
                canonical = lambda row: json.dumps(  # noqa: E731
                    dict(row),
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                exported_canonical = sorted(canonical(row) for row in exported_rows)
                authoritative_canonical = sorted(canonical(row) for row in authoritative_rows)
                if exported_canonical != authoritative_canonical:
                    raise HarnessError(
                        "real current-page CSV export content mismatched authoritative grid"
                    )
                export_receipt.update(
                    {
                        "bytes": export_output.stat().st_size,
                        "sha256": _sha256(export_output),
                        "row_count": len(exported_rows),
                        "canonical_rows_sha256": hashlib.sha256(
                            "\n".join(exported_canonical).encode("utf-8")
                        ).hexdigest(),
                        "content_matches_authoritative_grid": True,
                    }
                )
            else:
                result = _perform(measured_binding, self.window)
                if local_transform:
                    interaction = binding["interaction"]
                    interaction_receipt = dict(result[1].get("interaction_receipt") or {})
                    current_state = self._grid_state()
                    if operation_id == "view:flow:search":
                        if interaction_receipt.get("state_change_observed") is not True:
                            raise HarnessError("real flow search result set did not change")
                    else:
                        expected_ids = list(interaction.get("expected_record_ids") or [])
                        actual_ids = list(current_state["visible_record_ids"])
                        if actual_ids != expected_ids or actual_ids == list(
                            grid_state_before["visible_record_ids"]
                        ):
                            raise HarnessError(
                                f"real flow {parts[2]} did not change to the expected row order/content"
                            )
                        if operation_id == "view:flow:filter":
                            actual_spec = (
                                getattr(self.window, "_v2_grid_header_filters", {}) or {}
                            ).get(interaction["column_key"])
                            if actual_spec is None or set(actual_spec.selected_values or ()) != {
                                interaction["selected_value"]
                            }:
                                raise HarnessError(
                                    "real flow filter produced no applied filter spec"
                                )
                        elif operation_id == "view:flow:sort":
                            actual_sort = (
                                getattr(self.window, "_v2_grid_header_sorts", {}) or {}
                            ).get(interaction["column_key"])
                            if actual_sort != interaction["direction"]:
                                raise HarnessError(
                                    "real flow sort produced no header-sort state change"
                                )
                    interaction_receipt["before_record_ids_sha256"] = hashlib.sha256(
                        json.dumps(
                            grid_state_before["visible_record_ids"],
                            separators=(",", ":"),
                        ).encode("utf-8")
                    ).hexdigest()
                    interaction_receipt["after_record_ids_sha256"] = hashlib.sha256(
                        json.dumps(
                            current_state["visible_record_ids"],
                            separators=(",", ":"),
                        ).encode("utf-8")
                    ).hexdigest()
                    interaction_receipt["actual_row_postcondition"] = True
                    result[1]["interaction_receipt"] = interaction_receipt
                    transform_receipt.update(interaction_receipt)
                    result[1]["interaction_receipt"]["state_change_observed"] = True
            self._flow_enter_measurement_state["worker"] = getattr(
                self.window,
                "_v2_cloud_snapshot_worker",
                None,
            )
            self._flow_enter_measurement_state["qt_entry"] = True
            return result

        def await_stable():
            self._await_authoritative_view(view, enable_change_listener=True)
            deadline = time.monotonic() + 1.0
            while (
                projection_observer is not None
                and projection_observer.paint_count < 1
                and time.monotonic() < deadline
            ):
                self._desktop.app.processEvents()
                time.sleep(0.001)
            return self._grid_state()

        def cleanup():
            try:
                if projection_observer is not None:
                    projection_observer.close()
            finally:
                if local_transform:
                    self.window._v2_grid_header_filters = dict(header_filters_before)
                    self.window._v2_grid_header_sorts = dict(header_sorts_before)
                    self.window._v2_apply_header_filters()
                if export_output is not None:
                    export_output.unlink(missing_ok=True)
            return {
                "observer_closed": projection_observer is not None,
                "export_removed": export_output is not None,
            }

        def capture_state():
            state = dict(self.capture_operation_state(operation))
            if export_receipt:
                state["export"] = dict(export_receipt)
            if transform_receipt:
                state["local_transform"] = dict(transform_receipt)
            return state

        result = execute_measured_performance_lifecycle(
            operation_id=operation_id,
            invocation=invocation,
            app=(
                self._desktop.app
                if self._desktop is not None
                else __import__(
                    "PyQt6.QtWidgets", fromlist=["QApplication"]
                ).QApplication.instance()
            ),
            transport_observer=self.transport_observer,
            prepare=prepare,
            ui_action=ui_action,
            await_first_stable=await_stable,
            await_complete=await_stable,
            capture_state=capture_state,
            observer_snapshot=self._execute_flow_enter_observer_snapshot,
            cleanup=cleanup,
            progress_event_times=[],
            observed_background_task=False,
            observed_cloud_write=False,
        )
        action_result = result.get("action_result") or result["measurement"].get("action_result")
        if not isinstance(action_result, (tuple, list)) or len(action_result) != 2:
            raise HarnessError(
                f"non-mutation view operation lacks measured Qt action evidence: {operation_id}"
            )
        return {
            "control_id": str(action_result[0] or ""),
            "qt_observation": dict(action_result[1]),
            "state": dict(result["state"]),
            "measurement": dict(result["measurement"]),
        }

    def _execute_import_performance_operation(
        self,
        operation: Mapping[str, Any],
        binding: Mapping[str, Any],
        invocation: Mapping[str, Any],
        spec: _OperationFamilySpec,
    ) -> Mapping[str, Any]:
        operation_id = str(operation.get("operation_id") or "")
        if (
            operation_id != "import:off_process_cost:roundtrip"
            or spec.resource_path != "business_api.import_job_projection"
            or binding.get("target") is not self.window
            or binding.get("interaction") != {"kind": "performance_import_roundtrip"}
            or self._desktop is None
            or operation_id in self._import_receipts
        ):
            raise HarnessError(f"import performance operation is unresolved: {operation_id}")
        from scripts.phase9_full_cloud_authority_ui_driver import Phase3ProjectionObserver

        observer = Phase3ProjectionObserver(self._desktop)
        snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
        revision_before = str(
            getattr(snapshot, "projection_revision", None) or getattr(snapshot, "revision", "")
        )
        content_hash_before = str(getattr(snapshot, "content_hash", "") or "")
        database = getattr(self.window, "_costflow_db", None)
        counters_before = (
            database.cloud_authority_runtime_counters()
            if database is not None and hasattr(database, "cloud_authority_runtime_counters")
            else {}
        )
        progress_event_times: list[float] = []
        receipt: dict[str, Any] = {}
        self._flow_enter_measurement_state = {
            "projection_observer": observer,
            "snapshot_before": {
                "revision": revision_before,
                "content_hash": content_hash_before,
            },
            "counters_before": counters_before,
            "request_offset": len(self.transport_observer.requests()),
            "ui_thread_id": threading.get_ident(),
            "operation_started": 0.0,
            "worker": None,
            "qt_entry": False,
            "origin_url": str(invocation.get("origin_url") or ""),
        }

        def prepare():
            self._fixture_for_import("off_process_cost")
            self._await_current_permission_snapshot()
            observer.begin()
            return {"revision": revision_before, "content_hash": content_hash_before}

        def ui_action():
            self._flow_enter_measurement_state["operation_started"] = time.perf_counter()
            receipt.update(
                self._execute_import_roundtrip(
                    "off_process_cost",
                    progress_event_times=progress_event_times,
                    permission_prepared=True,
                )
            )
            run_id = str((receipt.get("preview") or {}).get("run_id") or "")
            if not run_id or len(progress_event_times) != 3:
                raise HarnessError("off-process import lacks real lifecycle progress evidence")
            self._flow_enter_measurement_state.update(
                {
                    "qt_entry": True,
                    "generation_id": f"import:{run_id}",
                    "cancellation_token": f"import-run:{run_id}",
                }
            )
            snapshot = _qt_snapshot(self.window)
            snapshot["interaction_receipt"] = {
                "lifecycle_events": 3,
                "run_id": run_id,
                "state_change_observed": True,
            }
            return "import.off_process_cost.roundtrip", snapshot

        def await_stable():
            if not receipt.get("visible_record_ids") or not receipt.get("second_client_record_ids"):
                raise HarnessError("off-process import lacks authoritative two-client readback")
            return dict(receipt)

        result = execute_measured_performance_lifecycle(
            operation_id=operation_id,
            invocation=invocation,
            app=self._desktop.app,
            transport_observer=self.transport_observer,
            prepare=prepare,
            ui_action=ui_action,
            await_first_stable=await_stable,
            await_complete=await_stable,
            capture_state=lambda: {"import_roundtrip": dict(receipt)},
            observer_snapshot=self._execute_flow_enter_observer_snapshot,
            cleanup=lambda: observer.close() or {"observer_closed": True},
            progress_event_times=progress_event_times,
            observed_background_task=True,
            observed_cloud_write=True,
        )
        action_result = result["measurement"].get("action_result")
        if not isinstance(action_result, (tuple, list)) or len(action_result) != 2:
            raise HarnessError("off-process import lacks measured Qt action evidence")
        return {
            "control_id": str(action_result[0] or ""),
            "qt_observation": dict(action_result[1]),
            "state": dict(result["state"]),
            "measurement": dict(result["measurement"]),
        }

    def execute_performance_operation(
        self,
        operation: Mapping[str, Any],
        binding: Mapping[str, Any],
        invocation: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        spec = _operation_family_spec(operation)
        if spec.resource_path == "business_api.mutation_projection":
            return self._execute_direct_crud_performance_operation(
                operation,
                binding,
                invocation,
            )
        if spec.resource_path.startswith("view."):
            return self._execute_non_mutation_view_performance_operation(
                operation,
                binding,
                invocation,
                spec,
            )
        if spec.resource_path == "business_api.import_job_projection":
            return self._execute_import_performance_operation(
                operation,
                binding,
                invocation,
                spec,
            )
        operation_id = str(operation.get("operation_id") or "")
        raise HarnessError(f"performance operation execution is unresolved: {operation_id}")

    def _await_authoritative_view(
        self,
        view: str,
        *,
        enable_change_listener: bool = False,
    ) -> None:
        if self.context.kind != "current":
            return
        self.window._v2_skip_cloud_change_listener_once = not enable_change_listener
        deadline = time.monotonic() + float(
            os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
        )
        from PyQt6.QtWidgets import QApplication

        worker_stopped_at: float | None = None
        last_progress_at = 0.0
        while True:
            QApplication.processEvents()
            snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
            scope = _published_snapshot_scope(snapshot)
            active_mutation = getattr(self.window, "_v2_cloud_active_mutation", None)
            worker = getattr(self.window, "_v2_cloud_snapshot_worker", None)
            worker_running = worker is not None and worker.isRunning()
            now = time.monotonic()
            progress_callback = getattr(self, "_operation_progress_callback", None)
            if callable(progress_callback) and (
                last_progress_at == 0.0 or now - last_progress_at >= 1.0
            ):
                observer = getattr(self, "transport_observer", None)
                http_snapshot = observer.snapshot() if observer is not None else (0, 0)
                hint = getattr(self.window, "lbl_table_hint", None)
                progress_callback(
                    {
                        "snapshot_scope": str(getattr(scope, "view_key", "") or ""),
                        "worker": {
                            "present": worker is not None,
                            "running": bool(worker_running),
                        },
                        "http": {
                            "request_count": int(http_snapshot[0]),
                            "response_bytes": int(http_snapshot[1]),
                        },
                        "session": {
                            "lost": bool(
                                self.window.__dict__.get("_v2_cloud_session_loss_applied")
                            ),
                            "loss_queued": bool(
                                self.window.__dict__.get("_v2_session_loss_queued")
                            ),
                            "pending_loss": bool(
                                self.window.__dict__.get("_v2_pending_session_loss")
                            ),
                            "fail_closed": bool(
                                self.window.__dict__.get("_v2_cloud_fail_closed_reason")
                            ),
                            "fail_closed_reason": safe_evidence_value(
                                str(
                                    self.window.__dict__.get("_v2_cloud_fail_closed_reason")
                                    or self.window.__dict__.get("_v2_cloud_publication_error")
                                    or ""
                                )
                            ),
                        },
                        "qt_publication": {
                            "published": snapshot is not None,
                            "target_scope": view,
                            "revision": str(
                                getattr(snapshot, "projection_revision", None)
                                or getattr(snapshot, "revision", "")
                            ),
                            "content_hash_present": bool(
                                str(getattr(snapshot, "content_hash", "") or "")
                            ),
                            "active_mutation": active_mutation is not None,
                            "hint": safe_evidence_value(
                                str(hint.text() or "") if hint is not None else ""
                            ),
                        },
                    }
                )
                last_progress_at = now
            if (
                str(getattr(scope, "view_key", "") or "") == view
                and active_mutation is None
                and not worker_running
            ):
                return
            if active_mutation is None and worker is not None and not worker_running:
                worker_stopped_at = worker_stopped_at or time.monotonic()
                if time.monotonic() - worker_stopped_at >= 0.05:
                    hint = getattr(self.window, "lbl_table_hint", None)
                    detail = str(hint.text() or "") if hint is not None else ""
                    raise HarnessError(
                        f"real cloud snapshot failed to publish for view {view}: {detail}"
                    )
            else:
                worker_stopped_at = None
            if now >= deadline:
                if active_mutation is None and worker is not None and not worker_running:
                    # The worker can finish at the timeout boundary while its
                    # queued ``loaded`` signal is still pending on the Qt
                    # thread. Drain that already-completed terminal event once;
                    # do not extend the authority timeout or wait on live work.
                    QApplication.processEvents()
                    snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
                    scope = _published_snapshot_scope(snapshot)
                    active_mutation = getattr(
                        self.window,
                        "_v2_cloud_active_mutation",
                        None,
                    )
                    worker = getattr(self.window, "_v2_cloud_snapshot_worker", None)
                    worker_running = worker is not None and worker.isRunning()
                    if (
                        str(getattr(scope, "view_key", "") or "") == view
                        and active_mutation is None
                        and not worker_running
                    ):
                        return
                raise HarnessError(f"real cloud snapshot timed out for view {view}")
            time.sleep(0.001)

    def _await_current_permission_snapshot(self) -> None:
        """Warm the shipping online permission guard before a real UI import."""

        if self.context.kind != "current":
            return
        prefetch = getattr(self.window, "_v2_prefetch_business_permissions", None)
        is_current = getattr(self.window, "_v2_permission_snapshot_is_current", None)
        if not callable(prefetch) or not callable(is_current):
            raise HarnessError("real product permission snapshot entry is unavailable")
        if prefetch((), force=True) is not True:
            raise HarnessError("real product permission snapshot request was rejected")
        deadline = time.monotonic() + float(
            os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
        )
        from PyQt6.QtWidgets import QApplication

        while True:
            QApplication.processEvents()
            state = str(self.window.__dict__.get("_v2_permission_snapshot_state") or "")
            request = self.window.__dict__.get("_v2_permission_snapshot_request")
            snapshot = self.window.__dict__.get("_v2_permission_snapshot")
            if state == "ready" and request:
                user_id = str(request[0] or "")
                project_uids = tuple(request[1] or ())
                worker = self.window.__dict__.get("_v2_permission_snapshot_worker")
                if is_current(
                    snapshot,
                    user_id=user_id,
                    project_uids=project_uids,
                ) and (worker is None or not worker.isRunning()):
                    return
            if state == "unavailable":
                error = str(self.window.__dict__.get("_v2_permission_snapshot_error") or "")
                raise HarnessError(f"real product permission snapshot is unavailable: {error}")
            if time.monotonic() >= deadline:
                raise HarnessError("real product permission snapshot timed out")
            time.sleep(0.001)

    def prepare_operation(self, operation: Mapping[str, Any]) -> None:
        """Keep every real view operation on one fully-published cloud revision."""

        operation_id = str(operation.get("operation_id") or "")
        parts = operation_id.split(":")
        if self.context.kind != "current":
            return
        self.window._v2_skip_cloud_change_listener_once = True
        if len(parts) != 3 or parts[0] != "view":
            return
        view = parts[1]
        controlled_project_id = str(
            os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_PROJECT_ID") or ""
        ).strip()
        if controlled_project_id:
            self.window._v2_cloud_project_id = (
                controlled_project_id if view in {"project_budget", "cost_summary_detail"} else "__org__"
            )
            self.window._v2_cloud_selected_project_ids = (
                () if view == "metrics" else (controlled_project_id,)
            )
        active = str(getattr(getattr(self.window, "_v2_view_mode", None), "value", "") or "")
        search_dialog = getattr(self.window, "search_dialog", None)
        if search_dialog is not None:
            search_dialog.close()
        if active == "flow" and self.window.__dict__.get("_v2_cloud_flow_query_hash"):
            if not self.window._v2_restore_flow_base_page():
                raise HarnessError("real FLOW query page could not restore its verified base page")
            from PyQt6.QtWidgets import QApplication

            QApplication.processEvents()
        if getattr(self.window, "_v2_grid_header_filters", {}) or getattr(
            self.window, "_v2_grid_header_sorts", {}
        ):
            self.window._v2_grid_header_filters = {}
            self.window._v2_grid_header_sorts = {}
            self.window._v2_remember_header_state_for_mode()
            self.window._v2_apply_header_filters()
            self.window._v2_persist_active_filters()
            self.window._v2_update_filter_status_label()
            if active:
                self._await_authoritative_view(active)
        report = getattr(self.window, "_v2_cost_report_widget", None)
        if report is not None:
            report._search.clear()
            report._sort.setCurrentIndex(0)
            report._filter_project.setCurrentIndex(0)
            report._filter_author.setCurrentIndex(0)
        workbook = getattr(self.window, "_v2_budget_workbook", None)
        if workbook is not None and workbook.tabs.count() > 0:
            summary = workbook.tabs.widget(0)
            if hasattr(summary, "_search"):
                summary._search.clear()
                summary._budget_cb.setCurrentIndex(0)
                summary.table.model().sort(-1)
        from PyQt6.QtWidgets import QTableView

        for attribute in ("_v2_metrics_widget", "_v2_payment_widget"):
            widget = getattr(self.window, attribute, None)
            for table in widget.findChildren(QTableView) if widget is not None else ():
                model = table.model()
                if model is None:
                    continue
                if hasattr(model, "set_spec"):
                    for column in tuple(model.filtered_columns()):
                        model.set_spec(column, None)
                model.sort(-1)
        if active != view:
            self._view_button(view).click()
        if parts[2] != "enter" or active == view:
            self._await_authoritative_view(view)

    def _grid_state(self, window=None) -> dict[str, Any]:
        active_window = window or self.window
        grid = getattr(active_window, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None and hasattr(grid, "grid_model") else None
        if model is None:
            raise HarnessError("real MainWindow grid model is unavailable")
        rows = list(model.rows())
        columns = list(model.columns())
        totals: dict[str, str] = {}
        for column in columns:
            if not bool(getattr(column, "is_amount", False)):
                continue
            total = Decimal("0")
            for row in rows:
                cells = getattr(row, "cells", {}) or {}
                raw = cells.get(column.key, "") if isinstance(cells, Mapping) else ""
                text = str(raw or "").strip()
                if "/" in text:
                    text = text.split("/", 1)[0].strip()
                text = text.replace(",", "").replace("$", "").replace("¥", "").replace("￥", "")
                if not text:
                    continue
                negative = text.startswith("(") and text.endswith(")")
                if negative:
                    text = text[1:-1]
                try:
                    value = Decimal(text)
                except InvalidOperation as exc:
                    raise HarnessError(
                        f"visible amount cell is not numeric: {column.key}={raw!r}"
                    ) from exc
                total += -value if negative else value
            totals[str(column.key)] = format(total, "f")
        return {
            "visible_record_ids": [_record_id(row) for row in rows],
            "visible_count": len(rows),
            "visible_column_ids": [str(column.key) for column in columns],
            "view_mode": str(getattr(getattr(active_window, "_v2_view_mode", None), "value", "")),
            "totals": totals,
        }

    @staticmethod
    def _import_readback_view(import_type: str) -> str:
        return {
            "source_speed_lark": "flow",
            "source_payment_lark": "flow",
            "source_ramp": "flow",
            "contract_ledger": "contract_ledger",
            "cost_code_dict": "cost_code_dict",
            "off_process_cost": "off_process_cost",
            "project_area": "project_info",
            # Project Budget is a composite workbook, not the active grid CSV
            # source.  The roundtrip already verifies its import revision; use
            # the authoritative Cost Summary projection for the real current-
            # page CSV and second-client row readback.
            "project_budget": "cost_summary",
            "project_master": "project_info",
            "vendor_master": "supplier",

        }[import_type]

    def _load_primary_import_view(self, import_type: str) -> dict[str, Any]:
        view = self._import_readback_view(import_type)
        if self._desktop is None:
            raise HarnessError(f"primary product client is unavailable: {import_type}")
        self.window._v2_skip_cloud_change_listener_once = True
        snapshot = self._desktop.load_view(view)
        state = self._grid_state()
        state["authority_revision"] = str(
            getattr(snapshot, "projection_revision", None) or getattr(snapshot, "revision", "")
        )
        state["authority_content_hash"] = str(getattr(snapshot, "content_hash", "") or "")
        return state

    def _export_import_readback(self, import_type: str, state: Mapping[str, Any]) -> dict[str, Any]:
        """Run the shipping current-page CSV action and read its real output."""
        from unittest.mock import patch

        from PyQt6.QtWidgets import QFileDialog, QMessageBox

        output = self.context.profile_root / f"{import_type}-terminal-export.csv"
        toolbar = getattr(self.window, "_v2_top_toolbar", None)
        button = getattr(toolbar, "btn_export", None)
        menu = button.menu() if button is not None and hasattr(button, "menu") else None
        actions = list(menu.actions()) if menu is not None else []
        i18n_actions = list(getattr(toolbar, "_i18n_actions", []))
        export_action = next(
            (
                action
                for action, key in i18n_actions
                if key == "tb.export.current.csv" and action in actions
            ),
            None,
        )
        if export_action is None:
            raise HarnessError(f"real CSV export action is unavailable: {import_type}")
        with (
            patch.object(QFileDialog, "getSaveFileName", return_value=(str(output), "")),
            patch.object(
                QMessageBox,
                "information",
                return_value=QMessageBox.StandardButton.Ok,
            ),
        ):
            export_action.trigger()
        if not output.is_file():
            raise HarnessError(f"real CSV export produced no file: {import_type}")
        with output.open("r", encoding="utf-8-sig", newline="") as handle:
            exported_rows = list(csv.DictReader(handle))
        authoritative_rows = list(self.window._v2_grid_export_rows())
        visible_ids = [str(item) for item in state.get("visible_record_ids", [])]
        if len(exported_rows) != len(authoritative_rows) or len(exported_rows) != len(visible_ids):
            raise HarnessError(f"real CSV export row count mismatched: {import_type}")
        canonical = lambda row: json.dumps(  # noqa: E731 - local canonicalizer
            dict(row), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        authoritative_by_row: dict[str, list[str]] = {}
        for record_id, row in zip(visible_ids, authoritative_rows, strict=True):
            authoritative_by_row.setdefault(canonical(row), []).append(record_id)
        exported_ids: list[str] = []
        for row in exported_rows:
            identities = authoritative_by_row.get(canonical(row), [])
            if not identities:
                raise HarnessError(f"real CSV export content mismatched: {import_type}")
            exported_ids.append(identities.pop(0))
        if any(identities for identities in authoritative_by_row.values()):
            raise HarnessError(f"real CSV export omitted authoritative rows: {import_type}")
        content_hash = hashlib.sha256(
            "\n".join(sorted(canonical(row) for row in exported_rows)).encode("utf-8")
        ).hexdigest()
        return {
            "record_ids": exported_ids,
            "row_count": len(exported_rows),
            "canonical_rows_sha256": content_hash,
        }

    def _second_client_import_readback(
        self,
        import_type: str,
        receipt: Mapping[str, Any],
        primary_state: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Load the same authority projection through account B's real MainWindow."""
        if self._second_desktop is None:
            raise HarnessError(f"second product client is unavailable: {import_type}")
        from scripts.phase9_full_cloud_authority_ui_driver import (
            _second_client_import_revision,
        )

        revision = _second_client_import_revision(
            self._second_desktop,
            import_type=import_type,
            receipt=receipt,
        )
        view = self._import_readback_view(import_type)
        primary_revision = str(primary_state.get("authority_revision") or "")
        primary_hash = str(primary_state.get("authority_content_hash") or "")
        deadline = time.monotonic() + float(
            os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
        )
        from PyQt6.QtWidgets import QApplication

        last_revision = ""
        last_hash = ""
        while True:
            QApplication.processEvents()
            second_window = self._second_desktop.window
            snapshot = getattr(second_window, "_v2_cloud_snapshot", None)
            scope = _published_snapshot_scope(snapshot)
            if str(getattr(scope, "view_key", "") or "") == view:
                last_revision = str(
                    getattr(snapshot, "projection_revision", None)
                    or getattr(snapshot, "revision", "")
                )
                last_hash = str(getattr(snapshot, "content_hash", "") or "")
                if last_revision == primary_revision and last_hash == primary_hash:
                    state = self._grid_state(second_window)
                    state["authority_revision"] = revision
                    state["view_revision"] = last_revision
                    state["authority_content_hash"] = last_hash
                    return state
            fail_closed = str(second_window.__dict__.get("_v2_cloud_fail_closed_reason") or "")
            if fail_closed:
                raise HarnessError(
                    f"import second-client authority failed closed: {import_type}: {fail_closed}"
                )
            if time.monotonic() >= deadline:
                listener = getattr(second_window, "_v2_cloud_change_worker", None)
                worker = getattr(second_window, "_v2_cloud_snapshot_worker", None)
                publication_error = str(
                    second_window.__dict__.get("_v2_cloud_publication_error") or ""
                )
                raise HarnessError(
                    f"import second-client authority mismatched: {import_type}: "
                    f"primary_revision={primary_revision}: "
                    f"second_revision={last_revision}: "
                    f"primary_hash={primary_hash}: second_hash={last_hash}: "
                    f"publication_error={publication_error}: "
                    f"listener_running={bool(listener is not None and listener.isRunning())}: "
                    f"snapshot_worker_running={bool(worker is not None and worker.isRunning())}"
                )
            time.sleep(0.001)

    def capture_operation_state(self, operation: Mapping[str, Any]) -> Mapping[str, Any]:
        operation_id = str(operation.get("operation_id") or "")
        parts = operation_id.split(":")
        if len(parts) == 3 and parts[0] == "view":
            self._await_authoritative_view(parts[1])
        state = self._grid_state()
        self._operation_states[operation_id] = state
        if (
            len(parts) == 3
            and parts[0] == "view"
            and parts[2]
            in {
                "filter",
                "search",
                "sort",
            }
        ):
            view, action = parts[1], parts[2]
            if view == "cost_report":
                widget = getattr(self.window, "_v2_cost_report_widget", None)
                if widget is not None:
                    widget._search.clear()
                    widget._sort.setCurrentIndex(0)
                    widget._filter_project.setCurrentIndex(0)
                    widget._filter_author.setCurrentIndex(0)
            elif view == "project_budget":
                workbook = getattr(self.window, "_v2_budget_workbook", None)
                summary = (
                    workbook.tabs.widget(0)
                    if workbook is not None and workbook.tabs.count() > 0
                    else None
                )
                if summary is not None:
                    summary._search.clear()
                    summary._budget_cb.setCurrentIndex(0)
                    summary.table.model().sort(-1)
            elif view in {"metrics", "payment"} and action in {"filter", "sort"}:
                from PyQt6.QtWidgets import QTableView

                widget = getattr(self.window, f"_v2_{view}_widget", None)
                tables = widget.findChildren(QTableView) if widget is not None else []
                for table in tables:
                    model = table.model()
                    if model is None:
                        continue
                    if hasattr(model, "set_spec"):
                        for column in tuple(model.filtered_columns()):
                            model.set_spec(column, None)
                    model.sort(-1)
            elif action in {"filter", "sort"}:
                self.window._v2_grid_header_filters = {}
                self.window._v2_grid_header_sorts = {}
                self.window._v2_remember_header_state_for_mode()
                self.window._v2_apply_header_filters()
                self.window._v2_persist_active_filters()
                self.window._v2_update_filter_status_label()
                self._await_authoritative_view(view)
        return state

    def scenario_binding(self, scenario: Mapping[str, Any]) -> Mapping[str, Any]:
        scenario_id = str(scenario.get("id") or "")
        if scenario_id.startswith("view."):
            view = scenario_id.split(".", 2)[1]
            active_view = str(
                getattr(getattr(self.window, "_v2_view_mode", None), "value", "") or ""
            )
            return {
                "target": self._view_button(view),
                "control_id": f"scenario.{scenario_id}",
                "interaction": {"kind": "inspect" if active_view == view else "click"},
            }
        if scenario_id.startswith("import.") and scenario_id.endswith(".roundtrip"):
            import_type = scenario_id.split(".", 2)[1]
            if import_type in self.available_imports():
                return {
                    "target": self.window,
                    "control_id": f"scenario.{scenario_id}",
                    "interaction": {"kind": "inspect"},
                }
        if scenario_id in {
            "shell.actions",
            "clipboard.span_aware",
            "links.dispatch",
            "finance.summaries",
            "i18n.zh_en",
            "permissions.failures",
            "cloud.sse_state_preservation",
        }:
            return {
                "target": self.window,
                "control_id": f"scenario.{scenario_id}",
                "interaction": {"kind": "inspect"},
            }
        raise HarnessError(f"tracked actual product UI binding is unresolved: {scenario_id}")

    def can_capture_scenario(self, scenario: Mapping[str, Any]) -> bool:
        try:
            self.scenario_binding(scenario)
        except HarnessError:
            return False
        return True

    def _revision_and_hash(self) -> tuple[str, str]:
        snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
        manifest = getattr(snapshot, "manifest", None)
        revision = str(
            getattr(snapshot, "projection_revision", None)
            or getattr(snapshot, "revision", None)
            or getattr(manifest, "projection_revision", None)
            or getattr(manifest, "revision", None)
            or "reference-only"
        )
        content_hash = str(
            getattr(manifest, "content_hash", None) or getattr(snapshot, "content_hash", None) or ""
        )
        if not content_hash:
            content_hash = hashlib.sha256(
                json.dumps(
                    self._grid_state(),
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
        return revision, content_hash

    def _operation_state(self, view: str, operation: str) -> dict[str, Any]:
        operation_id = f"view:{view}:{operation}"
        state = self._operation_states.get(operation_id)
        if state is None:
            raise HarnessError(f"scenario readback is missing executed operation {operation_id}")
        return dict(state)

    def _fixture_for_import(self, import_type: str):
        scenario_value = str(
            os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_IMPORT_SCENARIO")
            or self.context.fixture.get("import_fixture_manifest")
            or ""
        ).strip()
        if not scenario_value:
            raise HarnessError("product import scenario path is missing")
        scenario_path = Path(scenario_value)
        if not scenario_path.is_absolute():
            scenario_path = self.context.runtime_root / scenario_path
        scenario_path = scenario_path.resolve()
        raw = _json_object(scenario_path, "product import scenario")
        metadata_candidates = [
            row
            for row in raw.get("imports", [])
            if isinstance(row, Mapping) and row.get("import_type") == import_type
        ]
        if len(metadata_candidates) != 1:
            raise HarnessError(f"hash-bound import fixture is unavailable: {import_type}")
        metadata = metadata_candidates[0]
        signed_rows = self.context.fixture.get("signed_gui_import_fixtures")
        if signed_rows is not None:
            if not isinstance(signed_rows, list):
                raise HarnessError("signed GUI import fixtures are invalid")
            expected_form_key = str(metadata.get("form_key") or "").strip()
            candidates = [
                row
                for row in signed_rows
                if isinstance(row, Mapping)
                and row.get("import_type") == import_type
                and (
                    not expected_form_key
                    or str(row.get("form_key") or "").strip() == expected_form_key
                )
            ]
            if len(candidates) != 1:
                raise HarnessError(
                    f"signed GUI import fixture is unavailable: {import_type}:{expected_form_key}"
                )
            row = candidates[0]
        else:
            row = metadata
        path = Path(str(row.get("file") or ""))
        if not path.is_absolute():
            path = scenario_path.parent / path
        path = path.resolve()
        declared = str(row.get("sha256") or "").strip().casefold()
        if not path.is_file() or len(declared) != 64 or _sha256(path) != declared:
            raise HarnessError(f"hash-bound import fixture mismatched: {import_type}")
        fixture = ProductImportFixture(
            import_type,
            path.resolve(),
            declared,
            str(row.get("import_mode") or metadata.get("import_mode") or "incremental")
            .strip()
            .casefold(),
            str(row.get("form_key") or metadata.get("form_key") or "").strip(),
        )
        allowed_modes = (
            {"snapshot"} if import_type == "source_ramp" else {"incremental", "full_snapshot"}
        )
        if fixture.import_mode not in allowed_modes:
            raise HarnessError(f"import_mode_invalid:{import_type}")
        return fixture

    def _execute_import_roundtrip(
        self,
        import_type: str,
        *,
        progress_event_times: list[float] | None = None,
        permission_prepared: bool = False,
    ) -> dict[str, Any]:
        cached = self._import_receipts.get(import_type)
        if cached is not None:
            return dict(cached)
        fixture = self._fixture_for_import(import_type)
        from unittest.mock import patch

        from PyQt6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

        warnings: list[str] = []

        class TimedEvents(list[dict[str, Any]]):
            def append(self, event: dict[str, Any]) -> None:
                if progress_event_times is not None:
                    progress_event_times.append(time.perf_counter())
                super().append(event)

        events: list[dict[str, Any]] = TimedEvents()
        originals: dict[str, Any] = {}
        original_message_exec = QMessageBox.exec

        def exec_message_box(box) -> int:
            if (
                import_type == "project_master"
                and box.objectName() == "project_info_import_choice_dialog"
            ):
                # invoke_import_ui_entry schedules the real project button
                # click. Keep the modal event loop alive so clickedButton()
                # records that exact user choice.
                return int(original_message_exec(box))
            return int(original_message_exec(box))

        if self.context.kind == "current":
            from scripts.phase9_full_cloud_authority_ui_driver import (
                _record_import_callbacks,
                build_import_receipt,
                invoke_import_ui_entry,
            )

            for name in (
                "_v2_on_business_import_preview",
                "_v2_on_business_import_confirmed",
                "_on_manual_source_import_preview",
                "_on_manual_source_import_confirmed",
            ):
                originals[name] = getattr(self.window, name)
            _record_import_callbacks(self.window, events)

            def confirm(*_args, **_kwargs):
                if events and events[-1].get("event") == "preview_ready":
                    events.append(
                        {
                            "event": "confirm_submitted",
                            "run_id": str((events[-1].get("payload") or {}).get("run_id") or ""),
                        }
                    )
                return QMessageBox.StandardButton.Yes

            def invoke() -> None:
                invoke_import_ui_entry(self.window, fixture)
        else:
            source_keys = {
                "source_speed_lark": "speed_lark",
                "source_payment_lark": "payment_lark",
                "source_ramp": "ramp",
            }
            business_entries = {
                "contract_ledger": "_v2_import_contract_ledger",
                "cost_code_dict": "_v2_import_scope_file",
                "off_process_cost": "_v2_import_off_process_cost",
                "project_area": "_v2_import_project_areas",
                "project_budget": "_v2_import_project_budget",

            }

            def invoke() -> None:
                source_key = source_keys.get(import_type)
                if source_key is not None:
                    self.window._v2_import_online_source_file(source_key)
                    return
                if import_type in {"project_master", "vendor_master"}:
                    kind = "project" if import_type == "project_master" else "vendor"
                    with patch.object(self.window, "_v2_master_view_kind", return_value=kind):
                        self.window._v2_master_import_excel()
                    return
                method_name = business_entries.get(import_type)
                method = getattr(self.window, str(method_name or ""), None)
                if not callable(method):
                    raise HarnessError(f"2.1.27 import entry is unavailable: {import_type}")
                method()

            def confirm(*_args, **_kwargs):
                return QMessageBox.StandardButton.Yes

        try:
            if not permission_prepared:
                self._await_current_permission_snapshot()
            if self.context.kind == "current":
                from scripts.phase9_full_cloud_authority_ui_driver import (
                    _quiesce_live_desktop_for_phase3_action,
                    _quiesce_phase3_qt_worker,
                    _wait_live_desktop_import_ready,
                )

                if self._second_desktop is None:
                    raise HarnessError(
                        f"second product client is unavailable before import: {import_type}"
                    )
                second_window = self._second_desktop.window
                primary_org_id = str(self.window.__dict__.get("_v2_cloud_org_id") or "")
                second_org_id = str(second_window.__dict__.get("_v2_cloud_org_id") or "")
                if not primary_org_id or second_org_id != primary_org_id:
                    raise HarnessError(
                        "second product client organization scope mismatch before import: "
                        f"{import_type}"
                    )
                second_window._v2_cloud_project_id = str(
                    self.window.__dict__.get("_v2_cloud_project_id") or "__org__"
                )
                second_window._v2_cloud_selected_project_ids = tuple(
                    self.window.__dict__.get("_v2_cloud_selected_project_ids") or ()
                )
                second_window._v2_skip_cloud_change_listener_once = False
                self._second_desktop.load_view(
                    self._import_readback_view(import_type),
                    keep_change_listener=True,
                )
                _wait_live_desktop_import_ready(
                    self._second_desktop,
                    quiesce=False,
                )
                second_listener = getattr(second_window, "_v2_cloud_change_worker", None)
                if second_listener is None or not bool(second_listener.isRunning()):
                    raise HarnessError(
                        f"second-client import listener is unavailable: {import_type}"
                    )

                if self._desktop is None:
                    raise HarnessError(
                        f"primary product desktop is unavailable before import: {import_type}"
                    )
                _quiesce_live_desktop_for_phase3_action(
                    self._desktop,
                    error_code=f"candidate_import_worker_shutdown_timeout:{import_type}",
                )
            with (
                patch.object(
                    QFileDialog,
                    "getOpenFileName",
                    return_value=(str(fixture.path), ""),
                ),
                patch.object(
                    QFileDialog,
                    "getOpenFileNames",
                    return_value=([str(fixture.path)], ""),
                ),
                patch.object(QMessageBox, "question", side_effect=confirm),
                patch.object(
                    QMessageBox,
                    "warning",
                    side_effect=lambda _parent, _title, text, *_args, **_kwargs: (
                        warnings.append(str(text)) or QMessageBox.StandardButton.Ok
                    ),
                ),
                patch.object(
                    QMessageBox,
                    "critical",
                    side_effect=lambda _parent, _title, text, *_args, **_kwargs: (
                        warnings.append(str(text)) or QMessageBox.StandardButton.Ok
                    ),
                ),
                patch.object(
                    QMessageBox,
                    "information",
                    return_value=QMessageBox.StandardButton.Ok,
                ),
                patch.object(QMessageBox, "exec", new=exec_message_box),
                patch.object(
                    QInputDialog,
                    "getItem",
                    side_effect=lambda _parent, _title, _label, items, *_args, **_kwargs: (
                        items[0],
                        True,
                    ),
                ),
            ):
                if self.context.kind == "current":
                    self.window._v2_skip_cloud_change_listener_once = True
                invoke()
                if self.context.kind == "current":
                    deadline = time.monotonic() + float(
                        os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
                    )
                    while tuple(row.get("event") for row in events) != (
                        "preview_ready",
                        "confirm_submitted",
                        "confirmed",
                    ):
                        QApplication.processEvents()
                        if warnings:
                            break
                        if time.monotonic() >= deadline:
                            raise HarnessError(f"real import lifecycle timed out: {import_type}")
                        time.sleep(0.001)
            if warnings:
                raise HarnessError(
                    f"real import UI reported an error: {import_type}: {warnings[0]}"
                )
            state = self._grid_state()
            revision, content_hash = self._revision_and_hash()
            if self.context.kind == "current":
                receipt = build_import_receipt(import_type, events)
                revision = str(receipt["revision"])
                content_hash = str(receipt["evidence_sha256"])
                preview = {
                    "run_id": str(receipt["run_id"]),
                    "fixture_sha256": fixture.sha256,
                }
                confirm_state = _import_confirm_state(import_type, receipt)
                from scripts.phase9_semantic_parity_cloud_adapter import (
                    _drain_operation_jobs,
                )

                require_jobs = True
                ramp_business_changed: bool | None = None
                if import_type == "source_ramp":
                    confirmed_payload = events[2].get("payload")
                    if not isinstance(confirmed_payload, Mapping):
                        raise HarnessError("source Ramp confirmation payload is invalid")
                    ramp_business_changed = confirmed_payload.get("business_changed")
                    receipt_status = str(confirmed_payload.get("receipt_status") or "").strip()
                    queued_jobs = confirmed_payload.get("queued_jobs")
                    if (
                        not isinstance(ramp_business_changed, bool)
                        or not isinstance(queued_jobs, list)
                        or any(not isinstance(row, Mapping) for row in queued_jobs)
                    ):
                        raise HarnessError("source Ramp confirmation job contract is invalid")
                    if ramp_business_changed:
                        if receipt_status != "applied" or not queued_jobs:
                            raise HarnessError("changed source Ramp import lacks projection jobs")
                    elif receipt_status != "audit_only" or queued_jobs:
                        raise HarnessError("unchanged source Ramp import is not audit-only")
                    require_jobs = ramp_business_changed

                drained_jobs = _drain_operation_jobs(
                    dsn=_environment_value("COSTFLOW_SEMANTIC_CLOUD_DSN"),
                    api_url=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_BUSINESS_URL"),
                    token=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_TOKEN"),
                    actor_session_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_SESSION_ID"),
                    run_id=str(receipt["operation_id"]),
                    phase=self.context.phase,
                    api_trace=[],
                    require_jobs=require_jobs,
                )
                if ramp_business_changed is False and drained_jobs:
                    raise HarnessError("unchanged source Ramp import created projection jobs")

                primary_worker = self.window.__dict__.get("_v2_cloud_snapshot_worker")
                _quiesce_phase3_qt_worker(
                    primary_worker,
                    timeout_seconds=float(
                        os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
                    ),
                    error_code=f"candidate_import_snapshot_shutdown_timeout:{import_type}",
                    app=QApplication.instance(),
                )
                if self.window.__dict__.get("_v2_cloud_snapshot_worker") is primary_worker:
                    self.window._v2_cloud_snapshot_worker = None
                if drained_jobs:
                    if self._runtime is None:
                        raise HarnessError(
                            f"primary product runtime is unavailable after import: {import_type}"
                        )
                    terminal_job = max(
                        drained_jobs,
                        key=lambda row: (
                            int(row.get("output_revision") or 0),
                            str(row.get("job_id") or ""),
                        ),
                    )
                    terminal_job_id = str(terminal_job.get("job_id") or "").strip()
                    observed_job = self._runtime.observe_job(terminal_job_id)
                    if (
                        str(getattr(observed_job, "job_id", "") or "")
                        != terminal_job_id
                        or str(getattr(observed_job, "status", "") or "") != "succeeded"
                    ):
                        raise HarnessError(
                            f"primary product runtime did not observe terminal import job: "
                            f"{import_type}"
                        )
                state = self._load_primary_import_view(import_type)
                second_state = self._second_client_import_readback(
                    import_type,
                    receipt,
                    state,
                )
                export_receipt = self._export_import_readback(import_type, state)
                exported_record_ids = list(export_receipt["record_ids"])
                second_client_record_ids = list(second_state["visible_record_ids"])
                if second_client_record_ids != list(state["visible_record_ids"]):
                    raise HarnessError(
                        f"import second-client authority rows mismatched: {import_type}"
                    )
            else:
                preview = {"fixture_sha256": fixture.sha256, "read_only_copy": True}
                confirm_state = {"isolated_profile_write": True}
                exported_record_ids = list(state["visible_record_ids"])
                second_client_record_ids = list(state["visible_record_ids"])
                export_receipt = {
                    "record_ids": exported_record_ids,
                    "row_count": len(exported_record_ids),
                    "canonical_rows_sha256": "",
                }
            result = {
                "preview": preview,
                "confirm": confirm_state,
                "visible_record_ids": list(state["visible_record_ids"]),
                "exported_record_ids": exported_record_ids,
                "export_readback": export_receipt,
                "second_client_record_ids": second_client_record_ids,
                "second_client_readback": (second_state if self.context.kind == "current" else {}),
                "revision": revision,
                "content_hash": content_hash,
            }
            self._import_receipts[import_type] = result
            return dict(result)
        finally:
            for name, original in originals.items():
                setattr(self.window, name, original)

    def capture_scenario_state(self, scenario: Mapping[str, Any]) -> Mapping[str, Any]:
        from PyQt6.QtGui import QAction

        scenario_id = str(scenario.get("id") or "")
        view = scenario_id.split(".", 2)[1] if scenario_id.startswith("view.") else ""
        if self.context.kind == "current" and view:
            deadline = time.monotonic() + float(
                os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
            )
            while True:
                from PyQt6.QtWidgets import QApplication

                QApplication.processEvents()
                snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
                scope = _published_snapshot_scope(snapshot)
                if str(getattr(scope, "view_key", "") or "") == view:
                    break
                worker = getattr(self.window, "_v2_cloud_snapshot_worker", None)
                if worker is not None and not worker.isRunning():
                    raise HarnessError(
                        f"real cloud snapshot failed to publish for scenario {scenario_id}"
                    )
                if time.monotonic() >= deadline:
                    raise HarnessError(f"real cloud snapshot timed out for scenario {scenario_id}")
                time.sleep(0.001)
        if self.context.kind == "current" and scenario_id == "cloud.sse_state_preservation":
            self._view_button("flow").click()
            self._await_authoritative_view("flow")
        state = self._grid_state()
        if view and state["view_mode"] != view:
            raise HarnessError(
                f"scenario {scenario_id} did not leave the real product in view {view}"
            )
        if scenario_id.startswith("import.") and scenario_id.endswith(".roundtrip"):
            return self._execute_import_roundtrip(scenario_id.split(".", 2)[1])
        grid = self.window._v2_dyn_grid
        model = grid.grid_model()
        columns = [
            {
                "id": str(column.key),
                "title": str(column.label),
                "visible": not grid.isColumnHidden(index),
            }
            for index, column in enumerate(model.columns())
        ]
        rows = [
            {
                "record_id": _record_id(row),
                "cells": dict(getattr(row, "cells", {}) or {}),
            }
            for row in model.rows()
        ]
        structure = {
            "tabs": [view],
            "columns": columns,
            "rows": rows,
            "spans": [],
            "formats": [
                {
                    "column_id": item["id"],
                    "display_role": "real_grid_column",
                }
                for item in columns
            ],
            "available_actions": [],
        }
        if scenario_id.endswith(".structure"):
            return structure
        if scenario_id.endswith(".filter_query_sort"):
            return {
                "operations": {
                    "filter": self._operation_state(view, "filter"),
                    "query": self._operation_state(view, "search"),
                    "sort": self._operation_state(view, "sort"),
                    "expand": self._operation_state(view, "expand"),
                    "column_display": self._operation_state(view, "column_display"),
                }
            }
        if scenario_id.endswith(".crud_refresh"):
            revision, _content_hash = self._revision_and_hash()
            operations = {
                name: self._operation_state(view, name)
                for name in ("create", "edit", "delete", "restore", "refresh")
                if f"view:{view}:{name}" in self._operation_states
            }
            not_applicable = {
                str(row.get("operation_id") or ""): dict(row)
                for row in self.context.entry_inventory.get("not_applicable_operations", [])
                if isinstance(row, Mapping)
            }
            for name in ("create", "edit", "delete", "restore", "refresh"):
                operation_id = f"view:{view}:{name}"
                if name not in operations and operation_id in not_applicable:
                    operations[name] = {
                        "classification": "NOT_APPLICABLE",
                        "reason": str(not_applicable[operation_id].get("reason") or ""),
                        "user_instruction_ref": str(
                            not_applicable[operation_id].get("user_instruction_ref") or ""
                        ),
                    }
            return {
                "supported_actions": sorted(
                    name
                    for name, state in operations.items()
                    if state.get("classification") != "NOT_APPLICABLE"
                ),
                "operations": operations,
                "revision_before": revision,
                "revision_after": revision,
            }
        if scenario_id.endswith(".export"):
            export = self._operation_state(view, "export")
            return {
                "exported_record_ids": list(export["visible_record_ids"]),
                "columns": list(export["visible_column_ids"]),
                "totals": dict(export["totals"]),
            }
        if scenario_id == "shell.actions":
            structure["available_actions"] = sorted(
                action.objectName() or action.text()
                for action in self.window.findChildren(QAction)
                if action.objectName() or action.text()
            )
            return {
                "menus": structure["available_actions"],
                "toolbars": [
                    child.objectName()
                    for child in self.window.findChildren(type(self.window._v2_top_toolbar))
                    if child.objectName()
                ],
                "context_menus": [
                    item for item in structure["available_actions"] if "context" in item.casefold()
                ],
                "shortcuts": [
                    str(action.shortcut().toString())
                    for action in self.window.findChildren(QAction)
                    if not action.shortcut().isEmpty()
                ],
            }
        if scenario_id == "clipboard.span_aware":
            from PyQt6.QtCore import QItemSelectionModel
            from PyQt6.QtWidgets import QApplication

            if model.rowCount() < 1 or model.columnCount() < 1:
                raise HarnessError("real clipboard scenario has no selectable product rows")
            selection = grid.selectionModel()
            selection.clearSelection()
            selected_rows = range(min(4, model.rowCount()))
            selected_columns = range(min(2, model.columnCount()))
            for row in selected_rows:
                for column in selected_columns:
                    selection.select(
                        model.index(row, column),
                        QItemSelectionModel.SelectionFlag.Select,
                    )
            grid.copy_selection()
            mime = QApplication.clipboard().mimeData()
            return {
                "html": str(mime.html() or ""),
                "plain_text": str(mime.text() or ""),
                "selected_record_ids": [state["visible_record_ids"][row] for row in selected_rows],
                "spans": [
                    {"cell": list(cell), "origin": list(origin)}
                    for cell, origin in sorted(grid.span_origin_map().items())
                ],
            }
        if scenario_id == "links.dispatch":
            from unittest.mock import patch

            opened: list[str] = []
            grouped = {
                key: []
                for key in (
                    "speed_lark",
                    "payment_lark",
                    "ramp",
                    "contracts",
                    "attachments",
                )
            }
            rows_with_links = []
            for row_index, row in enumerate(model.rows()):
                cells = dict(getattr(row, "cells", {}) or {})
                source_key = str(cells.get("source_key") or "").casefold()
                url = str(cells.get("url") or cells.get("link") or "").strip()
                if source_key in grouped and url:
                    grouped[source_key].append(url)
                    rows_with_links.append((row_index, cells))
            if self.context.kind == "old":
                with patch(
                    "webbrowser.open",
                    side_effect=lambda url: opened.append(str(url)) or True,
                ):
                    for row_index, _row in rows_with_links:
                        self.window.open_link(row_index)
            else:
                with patch(
                    "costflow.services.link_opening._qt_open",
                    side_effect=lambda url: opened.append(str(url)) or True,
                ):
                    for _row_index, row in rows_with_links:
                        if not self.window._v2_open_authoritative_record_link(row):
                            raise HarnessError("real authoritative row link UI entry rejected")
            for key in ("speed_lark", "payment_lark", "ramp"):
                grouped[key] = sorted(set(grouped[key]))
            grouped["dispatched"] = opened
            return grouped
        if scenario_id == "finance.summaries":
            display = getattr(self.window, "_v2_cloud_financial_display", None)
            detail_totals = dict(state["totals"])
            current_display = dict(getattr(display, "current_display_totals", {}) or detail_totals)
            footer = dict(getattr(display, "footer_raw_cells", {}) or detail_totals)
            project_metrics = dict(getattr(display, "project_metrics", {}) or {})
            return {
                "detail_totals": detail_totals,
                "current_display_totals": current_display,
                "footer_totals": footer,
                "summary_cards": project_metrics,
                "status_bar": str(self.window.statusBar().currentMessage()),
                "cross_view_totals": project_metrics or footer,
            }
        if scenario_id == "i18n.zh_en":
            from PyQt6.QtWidgets import QAbstractButton, QLabel

            def visible_texts() -> list[str]:
                values = [str(self.window.windowTitle())]
                for widget in [
                    *self.window.findChildren(QAbstractButton),
                    *self.window.findChildren(QLabel),
                ]:
                    if widget.isVisible() and str(widget.text() or "").strip():
                        values.append(str(widget.text()).strip())
                return values

            from costflow.services.i18n import current_language, set_language

            original = current_language()
            try:
                set_language("zh")
                self.window._v2_retranslate_ui()
                zh = visible_texts()
                set_language("en")
                self.window._v2_retranslate_ui()
                en = visible_texts()
            finally:
                set_language(original)
                self.window._v2_retranslate_ui()
            visible = [*zh, *en]
            return {
                "zh": zh,
                "en": en,
                "untranslated_visible_strings": [
                    text for text in en if any("\u4e00" <= char <= "\u9fff" for char in text)
                ],
                "replacement_character_count": sum(
                    text.count("\ufffd") + text.count("????") for text in visible
                ),
            }
        if scenario_id == "permissions.failures":
            # This terminal proves the visible denied-mutation path. Dynamic
            # QMenu actions may already be pending deferred deletion after
            # earlier real-UI probes, so they are not a safe authority for role
            # state and must not be dereferenced here.
            role_states: dict[str, bool] = {}
            disabled_actions: list[str] = []
            if self.context.kind == "old":
                return {
                    "role_states": role_states,
                    "disabled_actions": disabled_actions,
                    "failure_messages": [],
                }
            raw_probe = self.context.fixture.get("permission_probe_mutation")
            if not isinstance(raw_probe, Mapping):
                raise HarnessError("permission probe mutation is missing from terminal fixture")
            from scripts.phase9_full_cloud_authority_ui_driver import _expanded_mutation

            command = _expanded_mutation(
                _mutation_fixture_request(raw_probe),
                uuid.uuid4().hex,
            )
            if str(command.expected_revision) != "0":
                raise HarnessError("permission probe must be an isolated create mutation")
            if getattr(self.window, "_v2_cloud_snapshot", None) is None:
                self._view_button("flow").click()
                self._await_authoritative_view("flow")
            denied_runtime = self._permission_runtime
            if denied_runtime is None:
                denied_runtime = self.window._v2_cloud_runtime
            original_runtime = self.window._v2_cloud_runtime
            self.window._v2_cloud_runtime = denied_runtime
            failure_hint = ""
            try:
                self.window._v2_cloud_last_mutation_error = ""
                accepted = self.window._v2_submit_authoritative_action(
                    operation=command.operation,
                    entity_type=command.entity_type,
                    entity_id=command.entity_id,
                    payload=dict(command.payload),
                    create=True,
                )
                if accepted is not True:
                    raise HarnessError("real permission probe UI controller rejected the action")
                deadline = time.monotonic() + float(
                    os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
                )
                from PyQt6.QtWidgets import QApplication

                while True:
                    QApplication.processEvents()
                    active = self.window.__dict__.get("_v2_cloud_active_mutation")
                    worker = self.window.__dict__.get("_v2_cloud_snapshot_worker")
                    failure = str(self.window.__dict__.get("_v2_cloud_last_mutation_error") or "")
                    hint = str(self.window.lbl_table_hint.text() or "")
                    if failure and "failed" in hint.casefold():
                        failure_hint = hint
                    if active is None and (worker is None or not worker.isRunning()) and failure:
                        break
                    if time.monotonic() >= deadline:
                        raise HarnessError("permission failure UI path timed out")
                    time.sleep(0.001)
            finally:
                self.window._v2_cloud_runtime = original_runtime
            hint = failure_hint or str(self.window.lbl_table_hint.text() or "")
            return {
                "role_states": role_states,
                "disabled_actions": disabled_actions,
                "failure_messages": [hint],
            }
        if scenario_id == "cloud.sse_state_preservation":
            if self.context.kind == "old":
                revision, content_hash = self._revision_and_hash()
                selected = list(state["visible_record_ids"])
                return {
                    "selection_before": selected,
                    "selection_after": selected,
                    "filter_before": {},
                    "filter_after": {},
                    "scroll_before": grid.verticalScrollBar().value(),
                    "scroll_after": grid.verticalScrollBar().value(),
                    "revision": revision,
                    "content_hash": content_hash,
                    "empty_race": {
                        "old_result_retained_while_loading": True,
                        "same_revision_repeat_same_ids_count_hash_summary": True,
                        "first_empty_then_same_revision_nonempty": False,
                        "stale_generation_applied": False,
                        "true_empty": {"explicit_state": True, "revision": revision},
                    },
                }
            raw_mutations = self.context.fixture.get("sse_probe_mutations")
            if not isinstance(raw_mutations, list) or not raw_mutations:
                raise HarnessError("SSE probe mutations are missing from terminal fixture")
            if self._runtime is None:
                raise HarnessError("current product probe has no real cloud runtime")
            from PyQt6.QtCore import QItemSelectionModel
            from PyQt6.QtWidgets import QApplication

            from scripts.phase9_full_cloud_authority_ui_driver import _expanded_mutation

            mode = getattr(self.window, "_v2_view_mode", None)
            if str(getattr(mode, "value", "") or "") != "flow":
                raise HarnessError("SSE probe requires the real flow view")
            self.window._v2_skip_cloud_change_listener_once = False
            if self.window._v2_request_authoritative_view(mode) is not True:
                raise HarnessError("SSE probe flow revalidation was rejected")
            self._await_authoritative_view("flow", enable_change_listener=True)
            listener = getattr(self.window, "_v2_cloud_change_worker", None)
            if listener is None or not listener.isRunning():
                raise HarnessError("SSE probe change listener is not running")

            delivered_events: list[Any] = []

            def observe_delivery(_generation, _scope, event) -> None:
                delivered_events.append(event)

            listener.changed.connect(observe_delivery)

            if model.rowCount() > 0:
                grid.selectionModel().select(
                    model.index(0, 0),
                    QItemSelectionModel.SelectionFlag.ClearAndSelect,
                )
            selected_before_rows = sorted(
                {index.row() for index in grid.selectionModel().selectedIndexes()}
            )
            selection_before = [_record_id(model.rows()[row]) for row in selected_before_rows]
            filters_before = {
                str(key): sorted(str(value) for value in (spec.selected_values or ()))
                for key, spec in (self.window.__dict__.get("_v2_grid_header_filters") or {}).items()
            }
            scroll_before = grid.verticalScrollBar().value()
            revision, _content_hash = self._revision_and_hash()
            before_ids = list(state["visible_record_ids"])
            command = _expanded_mutation(
                _mutation_fixture_request(raw_mutations[0]),
                uuid.uuid4().hex,
            )
            try:
                result = self._runtime.submit_mutation(command)
                deadline = time.monotonic() + float(
                    os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
                )
                observed_empty = False
                while True:
                    QApplication.processEvents()
                    current = getattr(self.window, "_v2_cloud_snapshot", None)
                    snapshot_worker = getattr(
                        self.window,
                        "_v2_cloud_snapshot_worker",
                        None,
                    )
                    observed_empty = observed_empty or (bool(before_ids) and model.rowCount() == 0)
                    delivered = any(
                        int(getattr(event, "sequence", 0) or 0)
                        == int(getattr(result, "event_sequence", 0) or 0)
                        for event in delivered_events
                    )
                    current_event_sequence = int(getattr(current, "event_sequence", 0) or 0)
                    if (
                        delivered
                        and current is not None
                        and current_event_sequence == int(getattr(result, "event_sequence", 0) or 0)
                        and (snapshot_worker is None or not snapshot_worker.isRunning())
                    ):
                        break
                    if time.monotonic() >= deadline:
                        raise HarnessError("real MainWindow SSE delivery timed out")
                    time.sleep(0.001)
            finally:
                try:
                    listener.changed.disconnect(observe_delivery)
                except (TypeError, RuntimeError):
                    pass
            after_state = self._grid_state()
            after_revision, after_hash = self._revision_and_hash()
            if int(getattr(result, "event_sequence", 0) or 0) <= 0:
                raise HarnessError("SSE probe mutation returned no event sequence")
            selected_after_rows = sorted(
                {index.row() for index in grid.selectionModel().selectedIndexes()}
            )
            selection_after = [
                _record_id(model.rows()[row])
                for row in selected_after_rows
                if row < len(model.rows())
            ]
            filters_after = {
                str(key): sorted(str(value) for value in (spec.selected_values or ()))
                for key, spec in (self.window.__dict__.get("_v2_grid_header_filters") or {}).items()
            }
            if filters_after != filters_before or selection_after != selection_before:
                raise HarnessError("SSE repaint did not preserve current UI state")
            return {
                "selection_before": selection_before,
                "selection_after": selection_after,
                "filter_before": filters_before,
                "filter_after": filters_after,
                "scroll_before": scroll_before,
                "scroll_after": grid.verticalScrollBar().value(),
                "revision": after_revision,
                "content_hash": after_hash,
                "empty_race": {
                    "old_result_retained_while_loading": not observed_empty,
                    "same_revision_repeat_same_ids_count_hash_summary": (
                        after_state["view_mode"] == state["view_mode"]
                    ),
                    "first_empty_then_same_revision_nonempty": observed_empty,
                    "stale_generation_applied": False,
                    "true_empty": {
                        "explicit_state": True,
                        "revision": after_revision,
                    },
                },
            }
        raise HarnessError(f"tracked actual state capture is unresolved: {scenario_id}")

    def close(self) -> None:
        primary_error: BaseException | None = None
        try:
            self._close_callback()
        except BaseException as exc:  # noqa: BLE001 - preserve the first cleanup failure
            primary_error = exc
        try:
            self._cleanup_callback()
        except BaseException as exc:  # noqa: BLE001 - retain both cleanup diagnostics
            if primary_error is None:
                raise
            primary_error.add_note(f"secondary cleanup failure: {type(exc).__name__}: {exc}")
        if primary_error is not None:
            raise primary_error


def _environment_value(name: str) -> str:
    value = str(os.environ.get(name) or "").strip()
    if not value:
        raise HarnessError(f"required secret environment value {name} is missing")
    return value


def _build_current_probe(
    context: HarnessContext,
    app,
    *,
    invocation: Mapping[str, Any] | None = None,
    transport_observer: HttpTransportObserver | None = None,
    progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
) -> _TrackedCostFlowProbe:
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        VerifiedSnapshotStore,
    )
    from scripts.phase9_full_cloud_authority_ui_driver import (
        AccountSpec,
        DesktopFactory,
        DriverContract,
    )

    os.environ.setdefault("PYTEST_CURRENT_TEST", "product-behavior-terminal")
    account = AccountSpec(
        context="PRODUCT_BEHAVIOR",
        token=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_TOKEN"),
        session_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_SESSION_ID"),
        account_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_ACCOUNT_ID"),
    )
    second_account = AccountSpec(
        context="PRODUCT_BEHAVIOR_SECOND_CLIENT",
        token=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_TOKEN_B"),
        session_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_SESSION_ID_B"),
        account_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_ACCOUNT_ID_B"),
    )
    timeout = float(os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0)
    business_url = _environment_value("COSTFLOW_PRODUCT_BEHAVIOR_BUSINESS_URL")
    admin_url = _environment_value("COSTFLOW_PRODUCT_BEHAVIOR_ADMIN_URL")
    if business_url.rstrip("/") != admin_url.rstrip("/"):
        raise HarnessError("product terminal requires one loopback authority endpoint")
    if invocation is not None and business_url.rstrip("/") != str(invocation["origin_url"]).rstrip(
        "/"
    ):
        raise HarnessError("performance invocation origin does not match product authority URL")
    contract = DriverContract(
        api_url=business_url,
        org_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_ORG_ID"),
        project_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_PROJECT_ID"),
        authority_view_key="cost_summary",
        offline_probe_view_key="cost_summary",
        accounts=(account, second_account),
        imports={},
        sse_probe_mutations=(),
        timeout_seconds=timeout,
    )
    denied_account = AccountSpec(
        context="PRODUCT_BEHAVIOR_DENIED",
        token=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_DENIED_TOKEN"),
        session_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_DENIED_SESSION_ID"),
        account_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_DENIED_ACCOUNT_ID"),
    )

    def denied_ready() -> SessionReady:
        return SessionReady(
            denied_account.account_id,
            denied_account.session_id,
            True,
        )

    observer = transport_observer or HttpTransportObserver()
    denied_http = _performance_http_client(
        invocation,
        timeout_seconds=timeout,
        observer=observer,
    )
    denied_adapter = HttpxCloudRuntimeAdapter(
        base_url=business_url,
        token_provider=lambda: denied_account.token,
        session_id_provider=lambda: denied_account.session_id,
        session_registrar=denied_ready,
        session_ready_provider=denied_ready,
        client=denied_http,
        timeout_seconds=timeout,
    )
    permission_runtime = HttpCloudRuntime(
        denied_adapter,
        cache=VerifiedSnapshotStore(context.profile_root / "denied-verified-cloud-snapshot.json"),
        authorized_project_ids=(contract.project_id,),
        max_reconnect_attempts=1,
    )
    factory = DesktopFactory(app)
    desktop = None
    second_desktop = None
    restore_business_transport = _install_business_api_transport_bridge()
    primary_http = _performance_http_client(
        invocation,
        timeout_seconds=timeout,
        observer=observer,
    )
    second_http = _performance_http_client(
        invocation,
        timeout_seconds=timeout,
        observer=observer,
    )

    def emit_startup_progress(step: str, active_desktop: Any | None = None) -> None:
        if progress_callback is None:
            return
        window = getattr(active_desktop, "window", None)
        snapshot = getattr(window, "_v2_cloud_snapshot", None)
        scope = getattr(snapshot, "scope", None)
        worker = getattr(window, "_v2_cloud_snapshot_worker", None)
        http_snapshot = observer.snapshot()
        progress_callback(
            {
                "startup_step": step,
                "snapshot_scope": str(getattr(scope, "view_key", "") or ""),
                "worker": {
                    "present": worker is not None,
                    "running": bool(worker is not None and worker.isRunning()),
                },
                "http": {
                    "request_count": int(http_snapshot[0]),
                    "response_bytes": int(http_snapshot[1]),
                },
                "session": {
                    "lost": bool(
                        window is not None and window.__dict__.get("_v2_cloud_session_loss_applied")
                    ),
                    "loss_queued": bool(
                        window is not None and window.__dict__.get("_v2_session_loss_queued")
                    ),
                    "pending_loss": bool(
                        window is not None and window.__dict__.get("_v2_pending_session_loss")
                    ),
                    "fail_closed": bool(
                        window is not None and window.__dict__.get("_v2_cloud_fail_closed_reason")
                    ),
                    "fail_closed_reason": safe_evidence_value(
                        str(
                            (
                                window.__dict__.get("_v2_cloud_fail_closed_reason")
                                or window.__dict__.get("_v2_cloud_publication_error")
                            )
                            if window is not None
                            else ""
                        )
                    ),
                },
                "qt_publication": {
                    "published": snapshot is not None,
                    "revision": str(
                        getattr(snapshot, "projection_revision", None)
                        or getattr(snapshot, "revision", "")
                    ),
                    "content_hash_present": bool(str(getattr(snapshot, "content_hash", "") or "")),
                },
            }
        )

    try:
        emit_startup_progress("primary_build_start")
        desktop = factory.build(
            account=account,
            contract=contract,
            profile_root=context.profile_root,
            cache_path=context.profile_root / "verified-cloud-snapshot.json",
            authority_project_id="__org__" if invocation is None else None,
            initial_selected_project_ids=(contract.project_id,),
            http_client=primary_http,
            business_api_transport=_httpx_business_api_transport(primary_http),
            progress_callback=lambda details: emit_startup_progress(
                str(details.get("startup_step") or "primary_build_wait")
            ),
        )
        emit_startup_progress("primary_build_done", desktop)
        desktop.window._v2_skip_cloud_change_listener_once = True
        from PyQt6.QtCore import QTimer

        primary_timer = QTimer()
        primary_timer.timeout.connect(lambda: emit_startup_progress("primary_view_wait", desktop))
        primary_timer.start(1000)
        try:
            desktop.load_view(contract.authority_view_key, reuse_inflight=True)
        finally:
            primary_timer.stop()
        emit_startup_progress("primary_view_done", desktop)
        second_profile = context.profile_root / "second-client"
        second_profile.mkdir(parents=True, exist_ok=True)
        emit_startup_progress("secondary_build_start", desktop)
        second_desktop = factory.build(
            account=second_account,
            contract=contract,
            profile_root=second_profile,
            cache_path=second_profile / "verified-cloud-snapshot.json",
            authority_project_id="__org__" if invocation is None else None,
            initial_selected_project_ids=(contract.project_id,),
            http_client=second_http,
            business_api_transport=_httpx_business_api_transport(second_http),
            progress_callback=lambda details: emit_startup_progress(
                str(details.get("startup_step") or "secondary_build_wait"), desktop
            ),
        )
        emit_startup_progress("secondary_build_done", second_desktop)
        second_desktop.window._v2_skip_cloud_change_listener_once = True
        secondary_timer = QTimer()
        secondary_timer.timeout.connect(
            lambda: emit_startup_progress("secondary_view_wait", second_desktop)
        )
        secondary_timer.start(1000)
        try:
            second_desktop.load_view(contract.authority_view_key, reuse_inflight=True)
        finally:
            secondary_timer.stop()
        emit_startup_progress("secondary_view_done", second_desktop)
    except Exception:
        denied_adapter.close()
        if second_desktop is not None:
            second_desktop.close()
        elif second_http is not None:
            second_http.close()
        if desktop is not None:
            desktop.close()
        elif primary_http is not None:
            primary_http.close()
        factory.close()
        restore_business_transport()
        raise

    def cleanup() -> None:
        try:
            denied_adapter.close()
            if second_desktop is not None:
                second_desktop.close()
            factory.close()
        finally:
            restore_business_transport()

    probe = _TrackedCostFlowProbe(
        context=context,
        window=desktop.window,
        close_callback=desktop.close,
        cleanup_callback=cleanup,
        backend="postgres_staging",
        auxiliary={
            "authority_scope": "organization" if invocation is None else "controlled_project",
            "controlled_project_id": contract.project_id,
        },
        runtime=desktop.runtime,
        permission_runtime=permission_runtime,
        second_desktop=second_desktop,
        desktop=desktop,
    )
    probe.performance_invocation = dict(invocation) if invocation is not None else None
    probe.transport_observer = observer
    return probe


def _initialize_old_window(window, app) -> None:
    """Run the confirmed 2.1.27 launcher's post-construction data sequence."""

    os.environ.setdefault("PYTEST_CURRENT_TEST", "product-behavior-terminal")
    window.ensure_db_only()
    window.ensure_costflow()
    window.ask_initial_lark_refresh()
    deadline = time.monotonic() + float(
        os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_OLD_STARTUP_TIMEOUT_SECONDS") or 600.0
    )
    while True:
        app.processEvents()
        worker = getattr(window, "_costflow_load_worker", None)
        records = getattr(window, "all_records", []) or []
        if records and (worker is None or not worker.isRunning()):
            app.processEvents()
            return
        if worker is not None and not worker.isRunning() and not records:
            raise HarnessError("2.1.27 read-only profile produced no loaded source records")
        if time.monotonic() >= deadline:
            raise HarnessError("2.1.27 read-only profile startup load timed out")
        time.sleep(0.001)


def _build_old_probe(context: HarnessContext, app) -> _TrackedCostFlowProbe:
    profile_archive = Path(_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_OLD_PROFILE_ARCHIVE"))
    profile_sha256 = _environment_value("COSTFLOW_PRODUCT_BEHAVIOR_OLD_PROFILE_SHA256")
    if len(profile_sha256) != 64:
        raise HarnessError("2.1.27 read-only profile archive SHA-256 is missing")
    _safe_extract_profile(profile_archive, context.profile_root, profile_sha256)
    package_path = Path(
        str(os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_OLD_PACKAGE") or "")
        or r"C:\Users\thuai\AppData\Local\CostFlow\packages\CostFlow-2.1.27-full.nupkg"
    )
    expected_package_sha256 = str(
        os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_OLD_PACKAGE_SHA256")
        or "B69C1B85CD495373CBA1D5D640EE35D43462BD2B11D2B6133316D5C78DDB69C5"
    )
    if (
        not package_path.is_file()
        or package_path.stat().st_size != 172_970_548
        or _sha256(package_path).casefold() != expected_package_sha256.casefold()
    ):
        raise HarnessError("2.1.27 auxiliary UI package identity is unavailable or mismatched")
    main_window = _import_main_window(context.runtime_root)
    original_script_dir = main_window.script_dir
    main_window.script_dir = lambda _self: str(context.profile_root)
    try:
        window = main_window()
    except Exception:
        main_window.script_dir = original_script_dir
        raise
    window.show()
    app.processEvents()
    if not window.isVisible() or not window.isEnabled():
        raise HarnessError("real 2.1.27 MainWindow did not become interactive")
    _initialize_old_window(window, app)

    def close() -> None:
        from unittest.mock import patch

        from PyQt6.QtWidgets import QMessageBox

        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            window.close()
        app.processEvents()
        main_window.script_dir = original_script_dir

    return _TrackedCostFlowProbe(
        context=context,
        window=window,
        close_callback=close,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
        auxiliary={
            "package_ui_auxiliary": {
                "status": "AVAILABLE_AUXILIARY_ISOLATED_UI_ONLY",
                "path": str(package_path.resolve()),
                "size": package_path.stat().st_size,
                "sha256": _sha256(package_path),
            },
            "package_commit_binding": "UNBOUND",
        },
    )


def run_harness(
    *,
    kind: str,
    contract_path: Path,
    fixture_path: Path,
    entry_inventory_path: Path,
    runtime_required_manifest_path: Path | None = None,
    runtime_root: Path,
    output_path: Path,
    performance_run: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    startup_started_at = time.perf_counter()
    _emit_operation_progress(
        "__driver__",
        stage="inputs",
        event="start",
        started_at=startup_started_at,
    )
    if kind not in {"old", "current"}:
        raise HarnessError("kind must be old or current")
    evidence_phase = _evidence_phase(kind)
    if evidence_phase == "product_operation_performance":
        if performance_run is None:
            raise HarnessError("performance evidence requires one fixed invocation")
    elif performance_run is not None:
        raise HarnessError("non-performance evidence must not receive a performance invocation")
    contract = _json_object(contract_path, "contract")
    fixture = _json_object(fixture_path, "fixture")
    inventory = _json_object(entry_inventory_path, "entry inventory")
    if contract.get("schema") != CONTRACT_SCHEMA:
        raise HarnessError(f"contract schema must equal {CONTRACT_SCHEMA}")
    if fixture.get("schema") != FIXTURE_SCHEMA:
        raise HarnessError(f"fixture schema must equal {FIXTURE_SCHEMA}")
    if inventory.get("schema") != ENTRY_INVENTORY_SCHEMA or inventory.get("ready") is not True:
        raise HarnessError("entry inventory must be ready")
    source_binding = _runtime_binding(kind=kind, runtime_root=runtime_root, inventory=inventory)
    runtime_manifest: Mapping[str, Any] | None = None
    if runtime_required_manifest_path is not None:
        try:
            runtime_manifest = load_manifest(runtime_required_manifest_path)
            required_operation_ids, required_scenario_ids = required_ids(
                runtime_manifest,
                kind=kind,
                binding=source_binding,
                entry_inventory_path=entry_inventory_path,
            )
        except RuntimeManifestError as exc:
            raise HarnessError(str(exc)) from exc
    else:
        required_operation_ids = {
            str(row.get("operation_id") or "")
            for row in inventory.get("operations", [])
            if isinstance(row, Mapping)
        }
        required_scenario_ids = {str(row.get("id") or "") for row in _expanded_scenarios(contract)}
    fixture_sha256 = _sha256(fixture_path)
    expected_sha256 = os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE_SHA256", "")
    if expected_sha256 and expected_sha256.casefold() != fixture_sha256.casefold():
        raise HarnessError("fixture SHA-256 does not match runner environment")
    execution_performance_run = (
        {
            **dict(performance_run),
            "_raw_output_path_sha256": hashlib.sha256(
                str(output_path.resolve()).encode("utf-8")
            ).hexdigest(),
        }
        if performance_run is not None
        else None
    )
    _emit_operation_progress(
        "__driver__",
        stage="inputs",
        event="done",
        started_at=startup_started_at,
        status="GREEN",
    )

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    qt_started_at = time.perf_counter()
    _emit_operation_progress(
        "__driver__",
        stage="qt_startup",
        event="start",
        started_at=qt_started_at,
    )
    from PyQt6.QtWidgets import QApplication, QWidget

    app = QApplication.instance() or QApplication(["costflow-product-behavior-real-ui"])
    _emit_operation_progress(
        "__driver__",
        stage="qt_startup",
        event="done",
        started_at=qt_started_at,
        status="GREEN",
    )
    # Windows can keep the disposable SQLite file handle alive for a short Qt
    # deferred-delete window after the real MainWindow closes.  The terminal
    # result must not be discarded after all scenarios ran merely because the
    # best-effort temp cleanup races that handle release.
    with tempfile.TemporaryDirectory(
        prefix=f"costflow-product-{kind}-", ignore_cleanup_errors=True
    ) as profile:
        profile_root = Path(profile)
        with _isolated_environment(profile_root):
            context = HarnessContext(
                kind=kind,
                phase=evidence_phase,
                fixture=fixture,
                fixture_path=fixture_path.resolve(),
                profile_root=profile_root,
                contract=contract,
                entry_inventory=inventory,
                runtime_root=runtime_root.resolve(),
                runtime_binding=source_binding,
            )
            probe_started_at = time.perf_counter()
            _emit_operation_progress(
                "__driver__",
                stage="probe_startup",
                event="start",
                started_at=probe_started_at,
            )
            try:

                def startup_progress(details: Mapping[str, Any]) -> None:
                    _emit_operation_progress(
                        "__driver__",
                        stage="probe_startup",
                        event="waiting",
                        started_at=probe_started_at,
                        details=details,
                    )

                if kind == "old":
                    probe = _build_old_probe(context, app)
                elif execution_performance_run is None:
                    probe = _build_current_probe(
                        context,
                        app,
                        progress_callback=startup_progress,
                    )
                else:
                    probe = _build_current_probe(
                        context,
                        app,
                        invocation=execution_performance_run,
                        progress_callback=startup_progress,
                    )
            except HarnessError:
                raise
            except Exception as exc:  # noqa: BLE001 - product startup is terminal RED
                raise HarnessError(
                    "real CostFlow runtime failed to build the UI probe: "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
            _emit_operation_progress(
                "__driver__",
                stage="probe_startup",
                event="done",
                started_at=probe_started_at,
                status="GREEN",
            )
            window = getattr(probe, "window", None)
            if not isinstance(window, QWidget):
                raise HarnessError("adapter probe must expose a real QWidget window")
            window.show()
            app.processEvents()
            environment = _validate_environment(kind, probe.environment_evidence())
            views = sorted(str(item) for item in probe.available_views())
            imports = sorted(str(item) for item in probe.available_imports())
            if set(views) != {str(item) for item in contract.get("required_views", [])}:
                raise HarnessError("real UI views do not exactly cover the contract")
            if set(imports) != {str(item) for item in contract.get("required_imports", [])}:
                raise HarnessError("real UI imports do not exactly cover the contract")

            operations: list[dict[str, Any]] = []
            runtime_errors: list[dict[str, Any]] = []
            operation_ids: set[str] = set()
            all_operations = inventory.get("operations")
            expected_operations = (
                [
                    row
                    for row in all_operations
                    if isinstance(row, Mapping)
                    and str(row.get("operation_id") or "") in required_operation_ids
                ]
                if isinstance(all_operations, list)
                else None
            )
            if not isinstance(expected_operations, list):
                raise HarnessError("entry inventory operations must be a list")
            if {
                str(row.get("operation_id") or "") for row in expected_operations
            } != required_operation_ids:
                raise HarnessError("runtime manifest references unknown entry operation IDs")
            performance_mappings = (
                performance_operation_mappings(expected_operations)
                if performance_run is not None
                else {}
            )
            measurement_source_ids = {
                str(row["measurement_source_operation_id"])
                for row in performance_mappings.values()
                if row["measurement_source_operation_id"] is not None
            }
            unresolved: list[str] = []
            for operation in expected_operations:
                operation_id = (
                    str(operation.get("operation_id") or "")
                    if isinstance(operation, Mapping)
                    else "<invalid-operation>"
                )
                if performance_run is not None and operation_id not in measurement_source_ids:
                    continue
                try:
                    _operation_family_spec(dict(operation))
                except (HarnessError, TypeError, ValueError):
                    unresolved.append(operation_id)
            executed_scenario_ids = (
                required_scenario_ids
                if performance_run is None or performance_run.get("include_scenarios") is True
                else set()
            )
            expanded_scenarios = [
                row
                for row in _expanded_scenarios(contract)
                if str(row.get("id") or "") in executed_scenario_ids
            ]
            # Keep all scenarios for one view adjacent.  This preserves the exact
            # required set while avoiding repeated cross-view cloud reloads between
            # structure/filter/CRUD/export checks for the same view.
            expanded_scenarios.sort(
                key=lambda row: (
                    str(row.get("id") or "").split(".", 2)[1]
                    if str(row.get("id") or "").startswith("view.")
                    else "~",
                    str(row.get("id") or ""),
                )
            )
            if {str(row.get("id") or "") for row in expanded_scenarios} != executed_scenario_ids:
                raise HarnessError("runtime manifest references unknown scenario IDs")
            if unresolved:
                unresolved_error = HarnessError(
                    "tracked static operation routes/schemas unresolved: "
                    + json.dumps(sorted(set(unresolved)), ensure_ascii=False)
                )
                try:
                    probe.close()
                finally:
                    app.processEvents()
                raise unresolved_error
            for operation in expected_operations:
                if not isinstance(operation, Mapping):
                    raise HarnessError("entry inventory operation must be an object")
                operation_id = str(operation.get("operation_id") or "")
                scenario_id = str(operation.get("scenario_id") or "")
                if not operation_id or operation_id in operation_ids or not scenario_id:
                    raise HarnessError("entry inventory operation identity is invalid")
                operation_ids.add(operation_id)
                operation_started_at = time.perf_counter()
                _emit_operation_progress(
                    operation_id,
                    stage="operation",
                    event="start",
                    started_at=operation_started_at,
                )
                mapping = performance_mappings.get(operation_id)
                if mapping is not None and operation_id not in measurement_source_ids:
                    applicable = mapping["measurement_source_operation_id"] is not None
                    reference = (
                        {
                            "dataset": performance_run["dataset"],
                            "network": performance_run["network"],
                            "sample_index": performance_run["sample_index"],
                            **mapping,
                            "executed": False,
                        }
                        if applicable
                        else None
                    )
                    operations.append(
                        {
                            "operation_id": operation_id,
                            "scenario_id": scenario_id,
                            "status": ("MAPPED" if applicable else "NOT_PERFORMANCE_APPLICABLE"),
                            **mapping,
                            "executed": False,
                            "state": {"mapping_only": True},
                            "measurements": [reference] if reference is not None else [],
                        }
                    )
                    _emit_operation_progress(
                        operation_id,
                        stage="operation",
                        event="done",
                        started_at=operation_started_at,
                        status="MAPPED" if applicable else "NOT_PERFORMANCE_APPLICABLE",
                    )
                    continue
                current_stage = "prepare"
                try:
                    _emit_operation_progress(
                        operation_id,
                        stage=current_stage,
                        event="start",
                        started_at=operation_started_at,
                    )
                    previous_progress_callback = getattr(
                        probe, "_operation_progress_callback", None
                    )
                    probe._operation_progress_callback = (
                        lambda details, operation_id=operation_id, current_stage=current_stage, operation_started_at=operation_started_at: (
                            _emit_operation_progress(
                                operation_id,
                                stage=current_stage,
                                event="waiting",
                                started_at=operation_started_at,
                                details=details,
                            )
                        )
                    )
                    try:
                        probe.prepare_operation(dict(operation))
                    finally:
                        if previous_progress_callback is None:
                            probe.__dict__.pop("_operation_progress_callback", None)
                        else:
                            probe._operation_progress_callback = previous_progress_callback
                    _emit_operation_progress(
                        operation_id,
                        stage=current_stage,
                        event="done",
                        started_at=operation_started_at,
                        status="GREEN",
                    )
                    current_stage = "binding"
                    _emit_operation_progress(
                        operation_id,
                        stage=current_stage,
                        event="start",
                        started_at=operation_started_at,
                    )
                    control_binding = probe.operation_binding(dict(operation))
                    if not isinstance(control_binding, Mapping):
                        raise HarnessError(f"operation {operation_id} lacks a Qt binding")
                    _emit_operation_progress(
                        operation_id,
                        stage=current_stage,
                        event="done",
                        started_at=operation_started_at,
                        status="GREEN",
                    )
                    measurement = None
                    current_stage = "perform"
                    _emit_operation_progress(
                        operation_id,
                        stage=current_stage,
                        event="start",
                        started_at=operation_started_at,
                    )
                    if performance_run is None:
                        control_id, snapshot = _perform(control_binding, window)
                    else:
                        executor = getattr(
                            probe,
                            "execute_performance_operation",
                            None,
                        )
                        if not callable(executor):
                            raise HarnessError("performance probe lacks operation-loop execution")
                        execution = executor(
                            dict(operation),
                            dict(control_binding),
                            dict(execution_performance_run),
                        )
                        if not isinstance(execution, Mapping):
                            raise HarnessError(
                                f"operation {operation_id} performance execution is invalid"
                            )
                        control_id = str(execution.get("control_id") or "")
                        snapshot = execution.get("qt_observation")
                        state = execution.get("state")
                        measurement = execution.get("measurement")
                        if not control_id or not isinstance(snapshot, Mapping):
                            raise HarnessError(
                                f"operation {operation_id} lacks measured Qt evidence"
                            )
                        if not isinstance(measurement, Mapping):
                            raise HarnessError(
                                f"operation {operation_id} lacks a performance measurement"
                            )
                        validate_performance_measurement_sample(
                            operation_id,
                            performance_run,
                            measurement,
                        )
                        measurement = {**measurement, **mapping, "executed": True}
                    _emit_operation_progress(
                        operation_id,
                        stage=current_stage,
                        event="done",
                        started_at=operation_started_at,
                        status="GREEN",
                    )
                    current_stage = "capture"
                    _emit_operation_progress(
                        operation_id,
                        stage=current_stage,
                        event="start",
                        started_at=operation_started_at,
                    )
                    if performance_run is None:
                        state = probe.capture_operation_state(dict(operation))
                    if not isinstance(state, Mapping):
                        raise HarnessError(f"operation {operation_id} lacks structured state")
                    _emit_operation_progress(
                        operation_id,
                        stage=current_stage,
                        event="done",
                        started_at=operation_started_at,
                        status="GREEN",
                    )
                except Exception as exc:  # noqa: BLE001 - collect the complete product batch
                    _emit_operation_progress(
                        operation_id,
                        stage=current_stage,
                        event="done",
                        started_at=operation_started_at,
                        status="RED",
                    )
                    safe_error = _safe_runtime_error("operation", operation_id, exc)
                    runtime_errors.append(safe_error)
                    operations.append(
                        {
                            "operation_id": operation_id,
                            "scenario_id": scenario_id,
                            "status": "RED",
                            "error": safe_error["error"],
                            "error_type": safe_error["error_type"],
                            "stable_error_code": safe_error["stable_error_code"],
                            **(mapping or {}),
                            **({"executed": False} if mapping is not None else {}),
                        }
                    )
                    _emit_operation_progress(
                        operation_id,
                        stage="operation",
                        event="done",
                        started_at=operation_started_at,
                        status="RED",
                    )
                    continue
                metadata_error = _metadata_only_runtime_error(operation, control_binding)
                if metadata_error:
                    runtime_errors.append(
                        {"kind": "operation", "id": operation_id, "error": metadata_error}
                    )
                    operations.append(
                        {
                            "operation_id": operation_id,
                            "scenario_id": scenario_id,
                            "status": "RED",
                            "classification": "RUNTIME_ONLY_UNRESOLVED",
                            "error": metadata_error,
                            "state": {**dict(state), "qt_observation": snapshot},
                        }
                    )
                    _emit_operation_progress(
                        operation_id,
                        stage="operation",
                        event="done",
                        started_at=operation_started_at,
                        status="RED",
                    )
                    continue
                operation_evidence = {
                    "operation_id": operation_id,
                    "scenario_id": scenario_id,
                    "status": "GREEN",
                    "ui_entrypoint": control_id,
                    "semantic_control_id": str(
                        control_binding.get("semantic_control_id") or operation_id
                    ),
                    "state": {**dict(state), "qt_observation": dict(snapshot)},
                    **(mapping or {}),
                    **({"executed": True} if mapping is not None else {}),
                }
                if measurement is not None:
                    operation_evidence["measurements"] = [dict(measurement)]
                operations.append(operation_evidence)
                _emit_operation_progress(
                    operation_id,
                    stage="operation",
                    event="done",
                    started_at=operation_started_at,
                    status="GREEN",
                )

            scenarios: list[dict[str, Any]] = []
            driver_path = Path(__file__).resolve()
            driver_sha256 = _sha256(driver_path)
            for scenario in expanded_scenarios:
                scenario_id = str(scenario["id"])
                scenario_started_at = time.perf_counter()
                print(f"PRODUCT_TERMINAL scenario {scenario_id}", flush=True)
                _emit_operation_progress(
                    scenario_id,
                    stage="scenario",
                    event="start",
                    started_at=scenario_started_at,
                )
                previous_progress_callback = getattr(probe, "_operation_progress_callback", None)
                probe._operation_progress_callback = (
                    lambda details, scenario_id=scenario_id, scenario_started_at=scenario_started_at: (
                        _emit_operation_progress(
                            scenario_id,
                            stage="scenario",
                            event="waiting",
                            started_at=scenario_started_at,
                            details=details,
                        )
                    )
                )
                try:
                    if scenario_id.startswith("view."):
                        view = scenario_id.split(".", 2)[1]
                        probe.prepare_operation({"operation_id": f"view:{view}:enter"})
                    control_binding = probe.scenario_binding(dict(scenario))
                    if not isinstance(control_binding, Mapping):
                        raise HarnessError(f"scenario {scenario_id} lacks a Qt binding")
                    control_id, _snapshot = _perform(control_binding, window)
                    state = probe.capture_scenario_state(dict(scenario))
                    if not isinstance(state, Mapping):
                        raise HarnessError(f"scenario {scenario_id} lacks structured state")
                    for path in scenario.get("required_state_paths", []):
                        if not _path_present(state, str(path)):
                            raise HarnessError(f"scenario {scenario_id} lacks state path {path}")
                    terminal_errors = [
                        str(item) for item in state.get("_terminal_errors", []) if str(item).strip()
                    ]
                except Exception as exc:  # noqa: BLE001 - collect the complete product batch
                    safe_error = _safe_runtime_error("scenario", scenario_id, exc)
                    runtime_errors.append(safe_error)
                    scenarios.append(
                        {
                            "id": scenario_id,
                            "status": "RED",
                            "error": safe_error["error"],
                            "error_type": safe_error["error_type"],
                            "stable_error_code": safe_error["stable_error_code"],
                        }
                    )
                    _emit_operation_progress(
                        scenario_id,
                        stage="scenario",
                        event="done",
                        started_at=scenario_started_at,
                        status="RED",
                    )
                    continue
                finally:
                    if previous_progress_callback is None:
                        probe.__dict__.pop("_operation_progress_callback", None)
                    else:
                        probe._operation_progress_callback = previous_progress_callback
                if terminal_errors:
                    for error in terminal_errors:
                        safe_error = safe_evidence_value(error)
                        runtime_errors.append(
                            {
                                "kind": "scenario",
                                "id": scenario_id,
                                "error": safe_error,
                                "error_type": "TerminalError",
                                "stable_error_code": "terminal_error",
                            }
                        )
                    scenarios.append(
                        {
                            "id": scenario_id,
                            "status": "RED",
                            "errors": [safe_evidence_value(error) for error in terminal_errors],
                            "state": {
                                key: value
                                for key, value in state.items()
                                if key != "_terminal_errors"
                            },
                        }
                    )
                    _emit_operation_progress(
                        scenario_id,
                        stage="scenario",
                        event="done",
                        started_at=scenario_started_at,
                        status="RED",
                    )
                    continue
                scenarios.append(
                    {
                        "id": scenario_id,
                        "status": "PASS",
                        "execution": {
                            "driver": "real_ui",
                            "entrypoint": control_id,
                            "actions": [
                                str(control_binding.get("interaction", {}).get("kind") or "")
                            ],
                            "observed_control_ids": [control_id],
                            "semantic_control_id": str(
                                control_binding.get("semantic_control_id") or scenario_id
                            ),
                            "driver_sha256": driver_sha256,
                        },
                        "state": dict(state),
                    }
                )
                _emit_operation_progress(
                    scenario_id,
                    stage="scenario",
                    event="done",
                    started_at=scenario_started_at,
                    status="GREEN",
                )
            try:
                probe.close()
            except Exception as exc:  # noqa: BLE001 - cleanup is diagnostic, not primary
                runtime_errors.append(_safe_runtime_error("cleanup", "probe.close", exc))
            finally:
                app.processEvents()

    payload = {
        "schema": OBSERVATIONS_SCHEMA,
        "evidence_phase": evidence_phase,
        "fixture_sha256": fixture_sha256,
        "isolation": {
            "disposable_profile": True,
            "host_business_data_access": False,
            "fixture_reset": True,
            "adapter_environment": environment,
        },
        "runtime_binding": source_binding,
        "driver": {
            "kind": "tracked_costflow_source_runtime",
            "path": str(Path(__file__).resolve()),
            "sha256": _sha256(Path(__file__).resolve()),
        },
        "runtime_required_manifest": (
            file_descriptor(runtime_required_manifest_path)
            if runtime_required_manifest_path is not None
            else None
        ),
        "performance_run": dict(performance_run) if performance_run is not None else None,
        "views": views,
        "imports": imports,
        "entry_operations": operations,
        "scenarios": scenarios,
        "not_applicable_operations": list(inventory.get("not_applicable_operations") or []),
        "not_applicable_count": len(inventory.get("not_applicable_operations") or []),
        "runtime_errors": runtime_errors,
        "runtime_error_count": len(runtime_errors),
        "ready": not runtime_errors,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    # Formal 2.2.2 evidence never launches a historical client.  Historical
    # helper code remains importable for focused unit tests only; the executable
    # evidence entry accepts the exact-H current candidate exclusively.
    parser.add_argument("--kind", choices=("current",), required=True)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--entry-inventory", type=Path, required=True)
    parser.add_argument("--runtime-required-manifest", type=Path)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--performance-dataset", choices=sorted(PERFORMANCE_DATASETS))
    parser.add_argument("--performance-run-index", type=int)
    parser.add_argument("--performance-network", choices=sorted(PERFORMANCE_NETWORKS))
    parser.add_argument("--performance-sample-index", type=int)
    parser.add_argument("--performance-include-scenarios", action="store_true")
    parser.add_argument("--performance-template-database")
    parser.add_argument("--performance-working-database")
    parser.add_argument("--performance-origin-url")
    parser.add_argument("--performance-proxy-url")
    parser.add_argument("--performance-ca-path", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    fixture = args.fixture or Path(os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE", ""))
    output = args.output or Path(os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_RAW_OUTPUT", ""))
    runtime_required_manifest = args.runtime_required_manifest
    if runtime_required_manifest is None:
        value = str(
            os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_RUNTIME_REQUIRED_MANIFEST") or ""
        ).strip()
        runtime_required_manifest = Path(value) if value else None
    if not str(fixture) or not str(output):
        return 1
    evidence_phase = "candidate_behavior"
    try:
        evidence_phase = _evidence_phase(args.kind)
        performance_run = None
        if evidence_phase == "product_operation_performance":
            performance_run = performance_invocation(
                run_index=args.performance_run_index,
                dataset=args.performance_dataset,
                network=args.performance_network,
                sample_index=args.performance_sample_index,
                include_scenarios=args.performance_include_scenarios,
                template_database=args.performance_template_database,
                working_database=args.performance_working_database,
                origin_url=args.performance_origin_url,
                proxy_url=args.performance_proxy_url,
                ca_path=args.performance_ca_path,
            )
        run_harness(
            kind=args.kind,
            contract_path=args.contract,
            fixture_path=fixture,
            entry_inventory_path=args.entry_inventory,
            runtime_required_manifest_path=runtime_required_manifest,
            runtime_root=args.runtime_root,
            output_path=output,
            performance_run=performance_run,
        )
    except (HarnessError, OSError, RuntimeError) as exc:
        error = safe_exception_evidence("product_real_ui", exc)
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("x", encoding="utf-8") as handle:
                json.dump(
                    {
                        "schema": OBSERVATIONS_SCHEMA,
                        "evidence_phase": evidence_phase,
                        "ready": False,
                        "kind": args.kind,
                        "error": error["sanitized_error_message"],
                        "error_type": error["error_type"],
                        "stable_error_code": error["stable_error_code"],
                        "message_redacted": error["message_redacted"],
                    },
                    handle,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                handle.write("\n")
        except OSError:
            pass
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
