#!/usr/bin/env python3
"""Produce fixed semantic reference evidence from the approved 2.1.27 oracle.

The 2.1.27 database is copied by its established ``correctness_oracle`` and is
never connected to the current runtime.  User-approved post-2.1.27 semantics
use code-owned independent invariants/shared pure modules and are labelled as
such; they are never presented as legacy equivalence.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.semantic_parity import (  # noqa: E402
    REQUIRED_RULE_IDS,
    complex_financial_golden_fixture,
    golden_split_fixture,
)
from business_api.semantic_parity_producers import (  # noqa: E402
    CLOUD_FIXTURE_EVIDENCE,
    CLOUD_RULE_EVIDENCE,
    PROJECT_AREA_PARITY_FIELDS,
    PROJECT_BUDGET_PARITY_PROJECT_ID,
    ProducerInputError,
    apply_reference_operations,
    build_reference_views,
    canonical_hash,
    is_effective_in_dynamic_cost,
    normalize_fixture_semantic_records,
    normalize_project_budget_view,
    reject_caller_control,
    semantic_record_from_input,
    tracked_execution_contract,
    verify_legacy_root,
)

SCHEMA_VERSION = "costflow.semantic_parity_legacy_actual.v2"
SOURCE_COUNTS = {"speed_lark": 24_295, "payment_lark": 2_770, "ramp": 3_076}
_SQLITE_COMPONENT_SUFFIXES = {"database": "", "wal": "-wal", "shm": "-shm"}

_USER_APPROVED_RULES = frozenset(
    {
        "finance.six_metrics",
        "finance.off_process",
        "finance.summary_views",
        "lifecycle.delete_restore",
        "mutation.revision_idempotency",
    }
)
_SHARED_CANONICAL_RULES = frozenset({"ai.result_writeback"})


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _validated_sqlite_components(binding: Mapping[str, Any]) -> dict[str, Path]:
    if binding.get("schema_version") != "costflow.sqlite_wal_triplet.v1":
        raise ProducerInputError("legacy_oracle_database_binding_schema_invalid")
    components = binding.get("components")
    if not isinstance(components, Mapping) or set(components) != set(_SQLITE_COMPONENT_SUFFIXES):
        raise ProducerInputError("legacy_oracle_database_components_incomplete")
    database = components.get("database")
    if not isinstance(database, Mapping):
        raise ProducerInputError("legacy_oracle_database_component_invalid")
    database_path = Path(str(database.get("path") or "")).resolve(strict=False)
    paths: dict[str, Path] = {}
    normalized: dict[str, dict[str, Any]] = {}
    for name, suffix in _SQLITE_COMPONENT_SUFFIXES.items():
        component = components.get(name)
        if not isinstance(component, Mapping):
            raise ProducerInputError(f"legacy_oracle_{name}_component_invalid")
        path = Path(str(component.get("path") or "")).resolve(strict=False)
        if path != Path(f"{database_path}{suffix}"):
            raise ProducerInputError(f"legacy_oracle_{name}_path_invalid")
        expected_sha = str(component.get("sha256") or "").lower()
        expected_bytes = component.get("bytes")
        if (
            not path.is_file()
            or len(expected_sha) != 64
            or expected_bytes != path.stat().st_size
            or _sha256(path) != expected_sha
        ):
            raise ProducerInputError(f"legacy_oracle_{name}_binding_mismatch")
        paths[name] = path
        normalized[name] = {
            "path": str(path),
            "bytes": expected_bytes,
            "sha256": expected_sha,
        }
    expected_binding_sha = canonical_hash(normalized)
    if binding.get("binding_sha256") != expected_binding_sha:
        raise ProducerInputError("legacy_oracle_database_binding_hash_mismatch")
    return paths


def copy_bound_sqlite_triplet(binding: Mapping[str, Any], destination: Path) -> Path:
    """Copy one fully bound DB/WAL/SHM set and reject any concurrent drift."""
    source_paths = _validated_sqlite_components(binding)
    destination.mkdir(parents=True, exist_ok=False)
    target_db = destination / source_paths["database"].name
    target_paths = {
        name: Path(f"{target_db}{suffix}") for name, suffix in _SQLITE_COMPONENT_SUFFIXES.items()
    }
    for name in _SQLITE_COMPONENT_SUFFIXES:
        shutil.copy2(source_paths[name], target_paths[name])
    # Re-read the live source only after the complete triplet has been copied.
    # A writer touching any component during this short window invalidates the
    # snapshot rather than letting SQLite consume an unbound WAL generation.
    _validated_sqlite_components(binding)
    components = binding["components"]
    for name, target in target_paths.items():
        expected = components[name]
        if target.stat().st_size != expected["bytes"] or _sha256(target) != expected["sha256"]:
            raise ProducerInputError(f"legacy_oracle_{name}_snapshot_mismatch")
    return target_db


def load_canonical_input(path: Path, expected_sha256: str) -> dict[str, Any]:
    if _sha256(path) != str(expected_sha256 or "").lower():
        raise ProducerInputError("canonical_raw_sha256_mismatch")
    payload = _load_json(path)
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != "costflow.canonical_raw.v1"
    ):
        raise ProducerInputError("canonical_raw_schema_invalid")
    records = payload.get("records")
    if not isinstance(records, list) or len(records) != 30_141:
        raise ProducerInputError("canonical_raw_record_count_mismatch")
    identities: set[tuple[str, str]] = set()
    counts: Counter[str] = Counter()
    for row in records:
        if not isinstance(row, dict):
            raise ProducerInputError("canonical_raw_record_invalid")
        source_key = str(row.get("source_key") or "")
        record_key = str(row.get("record_key") or "")
        if (
            source_key not in SOURCE_COUNTS
            or not record_key
            or row.get("is_deleted") not in (0, False)
        ):
            raise ProducerInputError("canonical_raw_identity_invalid")
        fields = row.get("canonical_fields")
        if not isinstance(fields, dict):
            raise ProducerInputError("canonical_raw_fields_missing")
        revision = row.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise ProducerInputError("canonical_raw_revision_invalid")
        identity = (source_key, record_key)
        if identity in identities:
            raise ProducerInputError("canonical_raw_identity_duplicate")
        identities.add(identity)
        counts[source_key] += 1
    if dict(counts) != SOURCE_COUNTS:
        raise ProducerInputError("canonical_raw_source_counts_mismatch")
    return payload


def _load_legacy_correctness_oracle(legacy_root: Path) -> Any:
    """Load the approved oracle without reusing current-H ``costflow`` modules."""
    resolved_root = legacy_root.resolve()
    for name in tuple(sys.modules):
        if name == "costflow" or name.startswith("costflow."):
            sys.modules.pop(name, None)
    sys.path.insert(0, str(resolved_root))
    importlib.invalidate_caches()
    module = importlib.import_module("costflow.services.correctness_oracle")
    module_path = Path(str(module.__file__ or "")).resolve()
    if not module_path.is_relative_to(resolved_root):
        raise ProducerInputError("legacy_oracle_module_path_mismatch")
    return module


def _worker(
    *,
    artifact_path: Path,
    db_path: Path,
    output: Path,
    legacy_root: Path,
    project_id: str,
) -> int:
    oracle = _load_legacy_correctness_oracle(legacy_root)
    legacy_project_map = importlib.import_module("costflow.project_map")
    if not Path(str(legacy_project_map.__file__ or "")).resolve().is_relative_to(
        legacy_root.resolve()
    ):
        raise ProducerInputError("legacy_name_adapter_module_path_mismatch")

    artifact = _load_json(artifact_path)
    context = oracle.load_headless(str(db_path), copy_first=True)
    if context is None:
        raise ProducerInputError("legacy_oracle_database_unreadable")
    try:
        _hydrate_records_from_canonical(context, artifact)
        _rebuild_automatic_legacy_splits(context, oracle=oracle)
        _apply_approved_name_authority(context, legacy_project_map)
        leaves, source_records = _legacy_actual_rows(context, artifact)
        snapshot = oracle.view_snapshot(
            context,
            records=_records_for_project(context, project_id=project_id),
        )
        project_budget_view = _legacy_project_budget_view(context)
        fixture_records = _legacy_fixture_records(context)
        view_amount_cells = {
            view: [
                {"row_id": row_id, "metric": metric, "value": value}
                for (row_id, metric), value in sorted(cells.items())
            ]
            for view, cells in snapshot.cells.items()
        }
        output.write_text(
            json.dumps(
                {
                    "leaf_rows": leaves,
                    "source_records": source_records,
                    "view_amount_cells": view_amount_cells,
                    "project_budget_view": project_budget_view,
                    "fixture_records": fixture_records,
                    "invocation": {
                        "target": "costflow.services.correctness_oracle.load_headless",
                        "result_hash": canonical_hash(
                            {"leaf_rows": leaves, "source_records": source_records}
                        ),
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    finally:
        context.db.close()
    return 0


def _cloud_view_worker(
    *,
    artifact_path: Path,
    db_path: Path,
    projection_path: Path,
    output: Path,
    legacy_root: Path,
    project_id: str,
) -> int:
    """Run only the approved 2.1.27 view oracle over exact Cloud PG rows."""
    oracle = _load_legacy_correctness_oracle(legacy_root)
    artifact = _load_json(artifact_path)
    projection = _load_json(projection_path)
    rows = projection.get("rows") if isinstance(projection, Mapping) else None
    if not isinstance(rows, list) or not rows:
        raise ProducerInputError("cloud_view_projection_rows_missing")
    context = oracle.load_headless(str(db_path), copy_first=True)
    if context is None:
        raise ProducerInputError("legacy_oracle_database_unreadable")
    try:
        _hydrate_records_from_canonical(context, artifact)
        _install_cloud_projection_rows(context, rows, oracle=oracle)
        snapshot = oracle.view_snapshot(
            context,
            records=_records_for_project(context, project_id=project_id),
        )
        view_amount_cells = {
            view: [
                {"row_id": row_id, "metric": metric, "value": value}
                for (row_id, metric), value in sorted(cells.items())
            ]
            for view, cells in snapshot.cells.items()
        }
        output.write_text(
            json.dumps({"view_amount_cells": view_amount_cells}, ensure_ascii=False),
            encoding="utf-8",
        )
    finally:
        context.db.close()
    return 0


def _install_cloud_projection_rows(
    context: Any,
    rows: list[Mapping[str, Any]],
    *,
    oracle: Any,
) -> None:
    """Replace only the in-memory split tree with exact PostgreSQL readback."""
    split_engine = importlib.import_module("costflow.split_engine")
    record_by_key = {str(record.record_key or ""): record for record in context.records}
    record_by_id = {int(record.record_id): record for record in context.records}
    rows_by_record: dict[int, list[Any]] = {}
    all_rows: dict[str, Any] = {}
    vendor_by_record: dict[int, tuple[str, str]] = {}
    for raw in rows:
        source_key = str(raw.get("source_key") or "")
        record_key = str(raw.get("record_key") or "")
        record = record_by_key.get(record_key)
        if record is None or not source_key:
            raise ProducerInputError("cloud_view_projection_record_missing")
        record_id = int(record.record_id)
        row = split_engine.SplitRow(
            row_id=str(raw.get("row_id") or ""),
            record_id=record_id,
            parent_row_id=str(raw.get("parent_row_id") or "") or None,
            level=int(raw.get("level") or 0),
            sort_order=int(raw.get("sort_order") or 0),
            project_name=str(raw.get("project_name") or ""),
            cost_code=str(raw.get("cost_code") or ""),
            split_amount=float(Decimal(str(raw.get("split_amount") or 0))),
            split_basis=str(raw.get("split_basis") or ""),
            warning_flags=list(raw.get("warning_flags") or ()),
            is_user_modified=bool(raw.get("is_user_modified")),
            recognized_project_id=str(raw.get("recognized_project_id") or ""),
            recognized_project_state=str(raw.get("recognized_project_state") or ""),
            recognized_project_name=str(raw.get("recognized_project_name") or ""),
            recognized_cost_code=str(raw.get("recognized_cost_code") or ""),
            recognized_cost_code_state=str(raw.get("recognized_cost_code_state") or ""),
            recognized_cost_code_desc=str(raw.get("recognized_cost_code_desc") or ""),
        )
        if not row.row_id or row.row_id in all_rows:
            raise ProducerInputError("cloud_view_projection_row_identity_invalid")
        rows_by_record.setdefault(record_id, []).append(row)
        all_rows[row.row_id] = row
        if bool(raw.get("is_leaf")):
            vendor_by_record[record_id] = (
                str(raw.get("vendor_id") or ""),
                str(raw.get("vendor_name") or ""),
            )
    if set(rows_by_record) != {int(record.record_id) for record in context.records}:
        raise ProducerInputError("cloud_view_projection_parent_set_mismatch")
    for record_id, record_rows in rows_by_record.items():
        record_rows.sort(key=lambda item: (item.sort_order, item.row_id))
        record = record_by_id[record_id]
        vendor_id, vendor_name = vendor_by_record.get(record_id, ("", ""))
        derived = dict(record.derived or {})
        derived["recognized_vendor_id"] = vendor_id
        derived["recognized_vendor_name"] = vendor_name
        record.derived = derived
    context.engine.rows_by_record.clear()
    context.engine.rows_by_record.update(rows_by_record)
    context.engine.all_rows.clear()
    context.engine.all_rows.update(all_rows)
    context.contracts_by_row = oracle._build_contracts_by_row(
        context.db,
        context.records,
        context.engine,
        context.project_resolver,
    )


def _hydrate_records_from_canonical(context: Any, artifact: Mapping[str, Any]) -> None:
    """Run the mature oracle against the exact canonical source snapshot."""

    canonical_by_key = {
        str(row["record_key"]): row
        for row in artifact.get("records", ())
        if isinstance(row, Mapping)
    }
    if len(canonical_by_key) != sum(SOURCE_COUNTS.values()):
        raise ProducerInputError("legacy_canonical_record_key_set_mismatch")
    record_by_id = {int(record.record_id): record for record in context.records}
    if {str(record.record_key or "") for record in context.records} != set(canonical_by_key):
        raise ProducerInputError("legacy_canonical_record_key_set_mismatch")

    overrides_by_record: dict[int, dict[str, str]] = {}
    record_ids = sorted(record_by_id)
    if record_ids:
        placeholders = ",".join("?" for _value in record_ids)
        for raw in context.db.fetchall(
            f"""select record_id,"column",value from cell_state
            where org_id=? and coalesce(is_deleted,0)=0
              and record_id in ({placeholders})""",
            ("local", *record_ids),
        ):
            row = _mapping(raw)
            overrides_by_record.setdefault(int(row["record_id"]), {})[
                str(row["column"])
            ] = "" if row.get("value") is None else str(row["value"])

    for record_id, record in record_by_id.items():
        canonical = canonical_by_key[str(record.record_key)]
        fields = canonical.get("canonical_fields")
        if not isinstance(fields, Mapping):
            raise ProducerInputError("canonical_raw_fields_missing")
        normalized = {
            str(key): "" if value is None else str(value) for key, value in fields.items()
        }
        record.raw = dict(normalized)
        record.effective = dict(normalized)
        record.effective.update(overrides_by_record.get(record_id, {}))


def _apply_approved_name_authority(context: Any, legacy_project_map: Any) -> None:
    """Apply the approved name-only identity adapter atop the 2.1.27 resolver.

    Blank adapter IDs mechanically prevent display numbers from entering exact
    or fuzzy matching.  Object identity maps the mature resolver's result back
    to the original stable business identity after the name/address decision.
    """

    project_identity_by_object: dict[int, str] = {}
    project_ids_by_name: dict[str, list[str]] = {}
    adapter_projects = []
    for project in context.projects.all:
        adapter = legacy_project_map.Project(
            project_id="",
            name=str(getattr(project, "name", "") or ""),
            door_number=str(getattr(project, "door_number", "") or ""),
            street_tokens=list(getattr(project, "street_tokens", ()) or ()),
            is_parent=bool(getattr(project, "is_parent", True)),
            parent_id=None,
        )
        stable_id = str(getattr(project, "project_id", "") or "")
        project_identity_by_object[id(adapter)] = stable_id
        project_ids_by_name.setdefault(adapter.name.casefold(), []).append(stable_id)
        adapter_projects.append(adapter)
    project_resolver = legacy_project_map.ProjectResolver(
        legacy_project_map.ProjectIndex(adapter_projects)
    )

    vendor_ids_by_name: dict[str, list[str]] = {}
    adapter_vendors = []
    for vendor in context.vendors.all:
        adapter = legacy_project_map.Vendor(
            vendor_id="",
            name=str(getattr(vendor, "name", "") or ""),
        )
        vendor_ids_by_name.setdefault(adapter.name.casefold(), []).append(
            str(getattr(vendor, "vendor_id", "") or "")
        )
        adapter_vendors.append(adapter)
    vendor_resolver = legacy_project_map.VendorResolver(
        legacy_project_map.VendorIndex(adapter_vendors)
    )

    for row in _legacy_leaf_rows(context.engine):
        if str(getattr(row, "recognized_project_state", "") or "") in {
            "user",
            "manual_override",
        }:
            continue
        raw_name = str(getattr(row, "project_name", "") or "")
        match = project_resolver.index.resolve_one(raw_name)
        matched = match.matched
        duplicate_exact_name = len(project_ids_by_name.get(raw_name.casefold(), ())) > 1
        if duplicate_exact_name or match.ambiguous:
            row.recognized_project_id = ""
            row.recognized_project_name = raw_name
            row.recognized_project_state = "ambiguous"
        elif matched is not None:
            row.recognized_project_id = project_identity_by_object.get(id(matched), "")
            row.recognized_project_name = str(matched.name or raw_name)
            row.recognized_project_state = str(
                project_resolver._state_for_match(raw_name, match) or "unmatched"
            )
        else:
            row.recognized_project_id = ""
            row.recognized_project_name = raw_name
            row.recognized_project_state = "unmatched"

    for record in context.records:
        derived = dict(record.derived or {})
        if str(derived.get("recognized_vendor_state") or "") in {
            "user",
            "manual_override",
        }:
            continue
        resolution = vendor_resolver.resolve(str(record.get("payee") or ""))
        identities = vendor_ids_by_name.get(str(resolution.vendor_name or "").casefold(), ())
        duplicate_name = len(identities) > 1
        derived["recognized_vendor_id"] = (
            identities[0] if len(identities) == 1 and not duplicate_name else ""
        )
        derived["recognized_vendor_name"] = str(resolution.vendor_name or "")
        derived["recognized_vendor_state"] = (
            "ambiguous" if duplicate_name else str(resolution.state or "unmatched")
        )
        derived["recognized_vendor_method"] = str(resolution.method or "")
        record.derived = derived


def _records_for_project(context: Any, *, project_id: str) -> list[Any]:
    clean_project_id = str(project_id or "").strip()
    if not clean_project_id:
        raise ProducerInputError("legacy_runtime_project_id_missing")
    record_ids = {
        int(split.record_id)
        for split in _legacy_leaf_rows(context.engine)
        if not bool(getattr(split, "is_off_process", False))
        and str(getattr(split, "recognized_project_id", "") or "") == clean_project_id
    }
    return [record for record in context.records if int(record.record_id) in record_ids]


def _mapping(row: Any) -> dict[str, Any]:
    if isinstance(row, Mapping):
        return dict(row)
    return {key: row[key] for key in row.keys()}


def _selected(row: Mapping[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {field: row.get(field) for field in fields}


def _legacy_project_identity_by_token(context: Any) -> dict[str, str]:
    candidates: dict[str, set[str]] = {}
    rows = context.db.fetchall(
        "SELECT project_id,project_number,project_name FROM cloud_project_master "
        "WHERE org_id=? AND COALESCE(is_deleted,0)=0",
        ("local",),
    )
    for raw in rows:
        row = _mapping(raw)
        project_id = str(row.get("project_id") or "").strip()
        if not project_id:
            continue
        for value in (
            row.get("project_id"),
            row.get("project_number"),
            row.get("project_name"),
        ):
            token = str(value or "").strip().casefold()
            if token:
                candidates.setdefault(token, set()).add(project_id)
    return {
        token: next(iter(project_ids))
        for token, project_ids in candidates.items()
        if len(project_ids) == 1
    }


def _legacy_fixture_records(context: Any) -> dict[str, list[dict[str, Any]]]:
    """Read each fixed master/view fixture from its 2.1.27 DAO/presenter."""
    legacy_db = importlib.import_module("costflow.db")
    project_views = importlib.import_module("costflow.services.project_views")
    analysis_views = importlib.import_module("costflow.services.analysis_views")

    project_presented = project_views.ProjectInfoPresenter(context.db).build_view()
    project_rows = [
        {"row_key": str(row.row_key), "values": dict(row.values)} for row in project_presented.rows
    ]
    project_revisions = {
        str(row["project_id"]): row["revision"]
        for row in context.db.fetchall(
            "SELECT project_id,revision FROM cloud_project_master "
            "WHERE org_id=? AND COALESCE(is_deleted,0)=0",
            ("local",),
        )
    }
    profile_revisions = {
        str(row["project_id"]): row["revision"]
        for row in context.db.fetchall(
            "SELECT project_id,revision FROM cloud_project_profile "
            "WHERE org_id=? AND COALESCE(is_deleted,0)=0",
            ("local",),
        )
    }
    project_master_inputs = []
    project_area_inputs = []
    for row in project_rows:
        project_id = row["row_key"]
        values = row["values"]
        project_master_inputs.append(
            {
                "record_identity": project_id,
                "project": project_id,
                "split_result": {
                    "project_id": project_id,
                    "project_name": values.get("project_name") or "",
                    "is_sub_row": values.get("is_sub_row") or "",
                },
                "revision": project_revisions.get(project_id),
                "deleted": False,
            }
        )
        project_area_inputs.append(
            {
                "record_identity": project_id,
                "project": project_id,
                "split_result": {
                    "project_id": project_id,
                    **_selected(values, PROJECT_AREA_PARITY_FIELDS),
                },
                "revision": profile_revisions.get(project_id, 0),
                "deleted": False,
            }
        )

    code_inputs = []
    for raw in legacy_db.CostCodeDictDAO(context.db).list("local"):
        row = _mapping(raw)
        code = str(row.get("code") or "")
        code_inputs.append(
            {
                "record_identity": code,
                "cost_code": code,
                "split_result": _selected(
                    row,
                    (
                        "code",
                        "description",
                        "desc_zh",
                        "scope_en",
                        "scope_zh",
                        "level",
                        "sort_index",
                        "source",
                    ),
                ),
                "revision": row.get("revision"),
                "deleted": bool(row.get("is_deleted")),
            }
        )

    worker_inputs = []
    worker_dao = legacy_db.WorkerRosterDAO(context.db)
    for raw in worker_dao.list("local"):
        row = _mapping(raw)
        worker_id = str(row.get("id") or "")
        worker_inputs.append(
            {
                "record_identity": worker_id,
                "cost_code": str(row.get("scope_cost_code") or ""),
                "split_result": {
                    **_selected(
                        row,
                        (
                            "id",
                            "worker_name",
                            "labor_trade",
                            "day_rate",
                            "hour_rate",
                            "scope_cost_code",
                        ),
                    ),
                    "recognized_name": worker_dao.recognized_name_of(row),
                },
                "revision": row.get("revision"),
                "deleted": bool(row.get("is_deleted")),
            }
        )

    vendor_rows = {
        str(row["vendor_id"]): _mapping(row)
        for row in context.db.fetchall(
            "SELECT vendor_id,vendor_name,scope_of_work,revision,is_deleted "
            "FROM cloud_vendor_master WHERE org_id=? AND COALESCE(is_deleted,0)=0",
            ("local",),
        )
    }
    vendor_inputs = [
        {
            "record_identity": vendor_id,
            "split_result": {
                "vendor_id": vendor_id,
                "vendor_name": row.get("vendor_name") or "",
                "scope_of_work": row.get("scope_of_work") or "",
            },
            "revision": row.get("revision"),
            "deleted": bool(row.get("is_deleted")),
        }
        for vendor_id, row in sorted(vendor_rows.items())
    ]

    supplier_view = analysis_views.UnifiedAnalysisPresenter(
        context.db, context.cost_codes
    )._build_supplier_view_uncached()
    recognition_inputs = []
    for raw in supplier_view.rows:
        values = dict(raw.values)
        vendor_id = str(values.get("vendor_id") or "")
        if not vendor_id:
            continue
        if vendor_id not in vendor_rows:
            raise ProducerInputError("legacy_vendor_recognition_master_missing")
        recognition_inputs.append(
            {
                "record_identity": vendor_id,
                "amount": values.get("split_amount", 0),
                "split_result": {
                    "vendor_id": vendor_id,
                    "vendor_name": values.get("vendor_name") or "",
                    "flow_count": values.get("flow_count") or 0,
                    "split_amount": values.get("split_amount") or 0,
                },
                "revision": vendor_rows[vendor_id].get("revision"),
                "deleted": False,
            }
        )

    project_identity_by_token = _legacy_project_identity_by_token(context)
    contract_inputs = []
    contract_dao = legacy_db.ContractLedgerDAO(context.db)
    for raw_contract, raw_lines in contract_dao.list_with_lines("local"):
        contract = _mapping(raw_contract)
        contract_id = str(contract.get("id") or "")
        stable_project_id = project_identity_by_token.get(
            str(contract.get("project_id") or "").strip().casefold(),
            str(contract.get("project_id") or "").strip(),
        )
        lines = sorted(
            [
                {
                    **_selected(
                        _mapping(line),
                        (
                            "id",
                            "contract_id",
                            "project_id",
                            "scope_cost_code",
                            "split_amount",
                            "revision",
                        ),
                    ),
                    "project_id": stable_project_id,
                }
                for line in raw_lines
            ],
            key=lambda row: str(row.get("id") or ""),
        )
        contract_inputs.append(
            {
                "record_identity": contract_id,
                "project": stable_project_id,
                "cost_code": sorted(str(line.get("scope_cost_code") or "") for line in lines),
                "amount": contract.get("contract_amount") or 0,
                "contract_attribution": [contract_id],
                "split_result": {
                    "contract": {
                        **_selected(
                            contract,
                            (
                                "id",
                                "project_id",
                                "contract_no",
                                "contract_name",
                                "vendor_id",
                                "vendor_name",
                                "contract_amount",
                                "signed_date",
                                "remark",
                                "contract_kind",
                                "contracting_method",
                                "award_status",
                                "attachment_url",
                                "preview_url",
                                "download_url",
                            ),
                        ),
                        "project_id": stable_project_id,
                    },
                    "lines": lines,
                },
                "revision": contract.get("revision"),
                "deleted": bool(contract.get("is_deleted")),
            }
        )

    off_process_inputs = []
    for raw in legacy_db.OffProcessCostDAO(context.db).list("local"):
        row = _mapping(raw)
        identity = str(row.get("off_process_cost_id") or row.get("id") or "")
        off_process_inputs.append(
            {
                "record_identity": identity,
                "project": str(row.get("project_id") or row.get("project_name") or ""),
                "cost_code": str(row.get("cost_code") or ""),
                "amount": row.get("amount") or 0,
                "split_result": _selected(
                    row,
                    (
                        "project_name",
                        "cost_code",
                        "amount",
                        "cost_item",
                        "cost_desc",
                        "vendor_id",
                        "payee",
                        "pay_date",
                        "include_in_dynamic",
                        "project_id",
                    ),
                ),
                "revision": row.get("revision"),
                "deleted": bool(row.get("is_deleted")),
            }
        )

    return {
        "import.contract_ledger.v1": normalize_fixture_semantic_records(
            "import.contract_ledger.v1", contract_inputs
        ),
        "import.cost_code_dict.v1": normalize_fixture_semantic_records(
            "import.cost_code_dict.v1", code_inputs
        ),
        "import.off_process_cost.v1": normalize_fixture_semantic_records(
            "import.off_process_cost.v1", off_process_inputs, allow_empty=True
        ),
        "import.project_area.v1": normalize_fixture_semantic_records(
            "import.project_area.v1", project_area_inputs
        ),
        "import.project_master.v1": normalize_fixture_semantic_records(
            "import.project_master.v1", project_master_inputs
        ),
        "import.vendor_master.v1": normalize_fixture_semantic_records(
            "import.vendor_master.v1", vendor_inputs
        ),
        "import.worker_roster.v1": normalize_fixture_semantic_records(
            "import.worker_roster.v1", worker_inputs
        ),
        "recognition.vendor.v1": normalize_fixture_semantic_records(
            "recognition.vendor.v1", recognition_inputs
        ),
    }


def _legacy_project_budget_view(context: Any) -> dict[str, Any]:
    """Read the tracked real budget through the approved 2.1.27 DAO."""
    legacy_db = importlib.import_module("costflow.db")
    dao = legacy_db.ProjectBudgetVersionDAO(context.db)
    project_id = PROJECT_BUDGET_PARITY_PROJECT_ID
    versions = [dict(row) for row in dao.history_for_project("local", project_id)]
    tabs = []
    for row in dao.list_tabs("local"):
        if str(row["project_id"] or "") != project_id:
            continue
        tab = dict(row)
        revision_row = context.db.fetchone(
            "SELECT revision FROM cloud_project_budget_tabs "
            "WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0",
            ("local", project_id),
        )
        if revision_row is None:
            raise ProducerInputError("project_budget_parity_tab_revision_missing")
        tab["revision"] = revision_row["revision"]
        tabs.append(tab)
    return normalize_project_budget_view(
        project_id=project_id,
        versions=versions,
        tabs=tabs,
    )


def _record_source(record: Any, canonical_by_key: Mapping[str, Mapping[str, Any]]) -> str:
    key = str(record.record_key or "")
    row = canonical_by_key.get(key)
    if row is None:
        raise ProducerInputError("legacy_record_not_in_canonical_manifest")
    return str(row["source_key"])


def _include_in_dynamic_is_effective(record: Any) -> bool:
    return is_effective_in_dynamic_cost(record.get("include_in_dynamic"))


def _include_in_dynamic_overrides(context: Any) -> dict[int, Any]:
    rows = context.db.fetchall(
        """select record_id,value from cell_state
        where column='include_in_dynamic' and coalesce(is_deleted,0)=0"""
    )
    return {int(row["record_id"]): row["value"] for row in rows}


def _contract_ids(contracts: Any) -> list[str]:
    values: list[str] = []
    items = (contracts,) if isinstance(contracts, Mapping) else contracts or ()
    for item in items:
        contract_id = item.get("contract_id") if isinstance(item, Mapping) else getattr(
            item, "contract_id", item
        )
        clean = str(contract_id or "").strip()
        if clean:
            values.append(clean)
    return sorted(values)


def _legacy_leaf_rows(engine: Any) -> list[Any]:
    rows = [
        row
        for row in engine.all_rows.values()
        if not bool(getattr(row, "is_off_process", False))
    ]
    parent_ids = {
        str(parent_id)
        for row in rows
        if (parent_id := getattr(row, "parent_row_id", None))
    }
    return [row for row in rows if str(row.row_id) not in parent_ids]


def _rebuild_automatic_legacy_splits(context: Any, *, oracle: Any) -> None:
    """Run the 2.1.27 pure splitter for automatic records without losing manual trees."""
    manual_record_ids = {
        int(row["record_id"])
        for row in context.db.fetchall(
            """select distinct record_id from split_rows
            where coalesce(is_deleted,0)=0 and coalesce(is_user_modified,0)=1"""
        )
    }
    preserved = {
        str(row_id): row
        for row_id, row in context.engine.all_rows.items()
        if int(row.record_id) in manual_record_ids
    }
    context.engine.all_rows.clear()
    context.engine.all_rows.update(preserved)
    for record in context.records:
        if int(record.record_id) not in manual_record_ids:
            context.engine.auto_split(record)
    context.contracts_by_row = oracle._build_contracts_by_row(
        context.db,
        context.records,
        context.engine,
        context.project_resolver,
    )


def _legacy_actual_rows(context: Any, artifact: Mapping[str, Any]) -> tuple[list[dict], list[dict]]:
    canonical_rows = artifact.get("records")
    if not isinstance(canonical_rows, list):
        raise ProducerInputError("canonical_raw_records_missing")
    canonical_by_key = {str(row["record_key"]): row for row in canonical_rows}
    actual_keys = {str(record.record_key or "") for record in context.records}
    if actual_keys != set(canonical_by_key):
        raise ProducerInputError("legacy_canonical_record_key_set_mismatch")
    record_by_id = {int(record.record_id): record for record in context.records}
    children_by_record: dict[int, list[Any]] = {}
    for split in _legacy_leaf_rows(context.engine):
        children_by_record.setdefault(int(split.record_id), []).append(split)
    leaves: list[dict[str, Any]] = []
    source_records: list[dict[str, Any]] = []
    include_in_dynamic = _include_in_dynamic_overrides(context)
    for record_id, record in sorted(record_by_id.items()):
        source_key = _record_source(record, canonical_by_key)
        canonical = canonical_by_key[str(record.record_key)]
        revision = int(canonical.get("revision") or 0)
        splits = sorted(
            children_by_record.get(record_id, []), key=lambda item: (item.sort_order, item.row_id)
        )
        if not splits:
            raise ProducerInputError("legacy_active_record_has_no_leaf")
        parent_amount = Decimal(str(record.get("amount") or 0))
        split_total = sum((Decimal(str(item.split_amount or 0)) for item in splits), Decimal())
        source_leaf_rows = []
        for split in splits:
            fields = canonical["canonical_fields"]
            currency = fields.get("currency") or fields.get("currency_code")
            if currency is None:
                raise ProducerInputError("legacy_leaf_currency_missing")
            contracts = context.contracts_by_row.get(str(split.row_id), ())
            contract_ids = _contract_ids(contracts)
            derived = dict(record.derived or {})
            leaf = {
                "leaf_identity": f"{source_key}:{record.record_key}:{split.row_id}",
                "parent_stable_identity": f"{source_key}:{record.record_key}",
                "record_key": str(split.row_id),
                "occurrence": int(split.sort_order),
                "project_id": str(split.recognized_project_id or ""),
                "project_name": str(split.recognized_project_name or split.project_name or ""),
                "cost_code": str(split.recognized_cost_code or split.cost_code or ""),
                "cost_code_description": str(split.recognized_cost_code_desc or ""),
                "amount": str(split.split_amount),
                "currency": str(currency),
                "recognition_source": (
                    "user"
                    if str(split.recognized_project_state or "")
                    in {"user", "manual_override"}
                    or str(split.recognized_cost_code_state or "") == "user"
                    else "automatic"
                ),
                "recognition_rule": {
                    "project": str(split.recognized_project_state or ""),
                    "cost_code": str(split.recognized_cost_code_state or ""),
                },
                "manual_override_state": {
                    "is_user_modified": bool(split.is_user_modified),
                    "split_basis": str(split.split_basis or ""),
                    "warning_flags": list(split.warning_flags or ()),
                },
                "contract_attribution": contract_ids,
                "vendor_attribution": {
                    "vendor_id": str(derived.get("recognized_vendor_id") or ""),
                    "vendor_name": str(derived.get("recognized_vendor_name") or ""),
                },
                "other_attribution": {"record_id": record_id, "source_key": source_key},
                "deleted": bool(canonical.get("is_deleted")),
                "effective": is_effective_in_dynamic_cost(
                    include_in_dynamic.get(record_id, record.get("include_in_dynamic"))
                ),
                "is_leaf": True,
                "rounding_delta": format(parent_amount - split_total, "f"),
            }
            leaves.append(leaf)
            source_leaf_rows.append(leaf)
        semantic_input = {
            "record_identity": f"{source_key}:{record.record_key}",
            "amount": record.get("amount"),
            "project": sorted({row["project_id"] for row in source_leaf_rows}),
            "cost_code": sorted({row["cost_code"] for row in source_leaf_rows}),
            "contract_attribution": sorted(
                {
                    contract_id
                    for row in source_leaf_rows
                    for contract_id in row["contract_attribution"]
                }
            ),
            "split_result": source_leaf_rows,
        }
        source_records.append(semantic_record_from_input(semantic_input, revision=revision))
    if len(source_records) != 30_141:
        raise ProducerInputError("legacy_source_record_count_mismatch")
    return leaves, source_records


def _resolve_reference(selector: tuple[str, ...], runtime: Mapping[str, Any]) -> Any:
    kind = selector[0]
    if kind == "view_details":
        value = runtime["view"][selector[1]]["details"]
    elif kind == "view":
        value = runtime["view"][selector[1]]
    elif kind == "operation":
        value = runtime["operation"][selector[1]]
    elif kind == "operation_pair":
        value = [runtime["operation"][selector[1]], runtime["operation"][selector[2]]]
    elif kind == "postgres":
        # Reference producer has no PostgreSQL.  These fixed selectors bind to
        # the corresponding actual 2.1.27 source/leaf/mutation oracle output.
        value = runtime["legacy"][selector[1]]
        if len(selector) == 3:
            value = value[selector[2]]
    else:
        raise ProducerInputError("tracked_reference_selector_invalid")
    if value in (None, "", [], {}):
        raise ProducerInputError("tracked_reference_evidence_empty")
    return value


def _oracle_source(rule_id: str) -> str:
    if rule_id in _USER_APPROVED_RULES:
        return "INDEPENDENT_USER_APPROVED"
    if rule_id in _SHARED_CANONICAL_RULES:
        return "SHARED_CANONICAL"
    return "ORACLE_2_1_27"


def _fixture_oracle_source(selector: tuple[str, ...], view_sources: Mapping[str, str]) -> str:
    if selector[0] in {"operation", "operation_pair"}:
        return "INDEPENDENT_USER_APPROVED"
    if selector[0] == "view_details":
        return view_sources[selector[1]]
    if selector[0] == "postgres":
        return "SHARED_CANONICAL"
    raise ProducerInputError("tracked_reference_selector_invalid")


def _legacy_view_records(cells: list[Mapping[str, Any]], *, revision: int) -> list[dict[str, Any]]:
    records = []
    for cell in cells:
        metric = str(cell.get("metric") or "")
        value = cell.get("value")
        semantic: dict[str, Any] = {
            "record_identity": f"{cell.get('row_id')}:{metric}",
            "amount": value,
        }
        if "incurred" in metric and "unincurred" not in metric:
            semantic["incurred_cost"] = value
        elif "paid" in metric:
            semantic["paid_amount"] = value
        elif "pending" in metric or "unincurred" in metric:
            semantic["pending_cost"] = value
        elif "dynamic" in metric:
            semantic["dynamic_cost"] = value
        elif "remaining" in metric:
            semantic["remaining_unpaid"] = value
        elif "overrun" in metric:
            semantic["budget_overrun"] = value
        records.append(semantic_record_from_input(semantic, revision=revision))
    if not records:
        raise ProducerInputError("legacy_view_snapshot_empty")
    return records


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--artifact", type=Path)
    parser.add_argument("--legacy-db", type=Path)
    parser.add_argument("--legacy-root", type=Path)
    parser.add_argument("--project-id")
    parser.add_argument("--cloud-view-worker", action="store_true")
    parser.add_argument("--projection", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.worker or args.cloud_view_worker:
            if not args.artifact or not args.legacy_db or not args.legacy_root or not args.project_id:
                raise ProducerInputError("legacy_worker_inputs_missing")
            if args.cloud_view_worker:
                if not args.projection:
                    raise ProducerInputError("cloud_view_projection_missing")
                return _cloud_view_worker(
                    artifact_path=args.artifact,
                    db_path=args.legacy_db,
                    projection_path=args.projection,
                    output=args.output,
                    legacy_root=args.legacy_root,
                    project_id=args.project_id,
                )
            return _worker(
                artifact_path=args.artifact,
                db_path=args.legacy_db,
                output=args.output,
                legacy_root=args.legacy_root,
                project_id=args.project_id,
            )
        if args.scenario is None:
            raise ProducerInputError("scenario_input_missing")
        scenario = _load_json(args.scenario)
        producer = scenario.get("producer_inputs") if isinstance(scenario, dict) else None
        if not isinstance(producer, dict):
            raise ProducerInputError("producer_inputs_missing")
        reject_caller_control(producer)
        tracked_execution_contract()
        legacy_root = Path(str(producer.get("legacy_root") or ""))
        legacy_identity = verify_legacy_root(legacy_root)
        canonical = producer.get("canonical_raw")
        if not isinstance(canonical, dict):
            raise ProducerInputError("canonical_raw_binding_missing")
        artifact_path = Path(str(canonical.get("path") or ""))
        artifact = load_canonical_input(artifact_path, str(canonical.get("sha256") or ""))
        db_binding = producer.get("legacy_oracle_db")
        if not isinstance(db_binding, Mapping):
            raise ProducerInputError("legacy_oracle_database_binding_missing")
        runtime_scope = producer.get("runtime_scope")
        if not isinstance(runtime_scope, Mapping):
            raise ProducerInputError("legacy_runtime_scope_missing")
        project_id = str(runtime_scope.get("project_id") or "").strip()
        if not project_id:
            raise ProducerInputError("legacy_runtime_project_id_missing")
        with tempfile.TemporaryDirectory(prefix="costflow-legacy-semantic-") as temp_dir:
            db_path = copy_bound_sqlite_triplet(
                db_binding,
                Path(temp_dir) / "bound-oracle",
            )
            worker_out = Path(temp_dir) / "worker.json"
            completed = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--worker",
                    "--artifact",
                    str(artifact_path),
                    "--legacy-db",
                    str(db_path),
                    "--legacy-root",
                    str(legacy_root),
                    "--project-id",
                    project_id,
                    "--output",
                    str(worker_out),
                ],
                cwd=legacy_root,
                check=False,
                capture_output=True,
                timeout=7200,
            )
            if completed.returncode != 0 or not worker_out.is_file():
                raise ProducerInputError("legacy_isolated_execution_failed")
            worker = _load_json(worker_out)
        operations = apply_reference_operations(producer.get("operation_inputs"))
        views = build_reference_views(
            worker["source_records"],
            revision=max(int(row.get("revision") or 0) for row in artifact["records"]),
        )
        view_revision = max(int(row.get("revision") or 0) for row in artifact["records"])
        legacy_view_map = {
            "flow": "flow",
            "cost_code": "cost_code",
            "supplier": "supplier",
            "fee_category": "fee_category",
        }
        for target_view, oracle_view in legacy_view_map.items():
            details = _legacy_view_records(
                worker["view_amount_cells"].get(oracle_view, []),
                revision=view_revision,
            )
            summary = {"record_count": len(details)}
            views[target_view] = {
                "details": details,
                "summary": summary,
                "revision": str(view_revision),
                "content_hash": canonical_hash({"details": details, "summary": summary}),
            }
        views["project_budget"] = worker["project_budget_view"]
        runtime = {
            "operation": operations,
            "view": views,
            "legacy": {
                "leaf_rows": worker["leaf_rows"],
                "mutations": operations,
                "ai_writeback": operations["edit"],
                "source": {
                    source: {
                        "row_count": count,
                        "content_hash": canonical_hash(
                            [row for row in artifact["records"] if row["source_key"] == source]
                        ),
                    }
                    for source, count in SOURCE_COUNTS.items()
                },
            },
        }
        fixture_records = worker["fixture_records"]
        fixtures = {
            fixture_id: (
                fixture_records[fixture_id]
                if fixture_id in fixture_records
                else _resolve_reference(selector, runtime)
            )
            for fixture_id, selector in CLOUD_FIXTURE_EVIDENCE.items()
            if fixture_id != "finance.off_process_parent_child.v1"
        }
        # User-approved finance/split Golden remain independent immutable oracles.
        finance = complex_financial_golden_fixture()
        split = golden_split_fixture()
        finance_identity = operations["offprocess_payments"][0]["record_identity"]
        finance_reference = semantic_record_from_input(
            {
                "record_identity": finance_identity,
                "project": "golden-project",
                "cost_code": "golden-cost-code",
                "amount": finance["expected"]["incurred_cost"],
                "contract_attribution": ["contract-a", "contract-b"],
                "split_result": finance["input"],
                "incurred_cost": finance["expected"]["incurred_cost"],
                "paid_amount": finance["expected"]["paid_amount"],
                "pending_cost": finance["expected"]["pending_cost"],
                "dynamic_cost": finance["expected"]["dynamic_cost"],
                "remaining_unpaid": finance["expected"]["remaining_unpaid"],
                "budget_overrun": finance["expected"]["budget_overrun"],
            },
            revision=operations["offprocess_payments"][0]["revision"],
        )
        fixtures["finance.complex_contract_off_process.v1"] = [finance_reference]
        fixtures["finance.off_process_parent_child.v1"] = operations["offprocess_payments"]
        view_oracle_sources = {
            view: (
                "ORACLE_2_1_27"
                if view in {"flow", "cost_code", "supplier", "fee_category"}
                else "INDEPENDENT_USER_APPROVED"
                if view in {"cost_summary", "metrics", "payment", "cost_report", "off_process_cost"}
                else "SHARED_CANONICAL"
            )
            for view in views
        }
        for view, source in view_oracle_sources.items():
            if source != "INDEPENDENT_USER_APPROVED":
                continue
            details = [finance_reference]
            summary = dict(finance["expected"])
            views[view] = {
                "details": details,
                "summary": summary,
                "revision": str(finance_reference["revision"]),
                "content_hash": canonical_hash({"details": details, "summary": summary}),
            }
        rule_invocations = []
        for rule_id in sorted(REQUIRED_RULE_IDS):
            selected = _resolve_reference(CLOUD_RULE_EVIDENCE[rule_id], runtime)
            rule_invocations.append(
                {
                    "rule_id": rule_id,
                    "status": "passed",
                    "oracle_source": _oracle_source(rule_id),
                    "target": (
                        worker["invocation"]["target"]
                        if _oracle_source(rule_id) == "ORACLE_2_1_27"
                        else "business_api.semantic_parity_producers"
                    ),
                    "result_hash": canonical_hash(selected),
                }
            )
        binding = {
            "source_content_hash": scenario["active_source_manifest"]["content_hash"],
            "project_master_revision": scenario["project_master_revision"],
            "project_master_manifest": scenario["project_master_manifest"],
            "cost_code_dict_revision": scenario["cost_code_dict_revision"],
            **scenario["release_identity"],
        }
        evidence = {
            "schema_version": SCHEMA_VERSION,
            "execution_path": "legacy_canonical_pure",
            "input_binding": binding,
            "legacy_oracle": {
                **legacy_identity,
                "database_binding_sha256": db_binding["binding_sha256"],
                "database_components": {
                    name: {
                        "bytes": component["bytes"],
                        "sha256": component["sha256"],
                    }
                    for name, component in db_binding["components"].items()
                },
            },
            "canonical_raw_sha256": _sha256(artifact_path),
            "rule_invocations": rule_invocations,
            "differential_fixtures": fixtures,
            "leaf_rows": worker["leaf_rows"],
            "operations": operations,
            "operation_oracle_sources": {
                operation: "INDEPENDENT_USER_APPROVED" for operation in operations
            },
            "views": views,
            "view_oracle_sources": view_oracle_sources,
            "fixture_oracle_sources": {
                fixture_id: _fixture_oracle_source(
                    CLOUD_FIXTURE_EVIDENCE[fixture_id], view_oracle_sources
                )
                for fixture_id in fixtures
            },
            "independent_oracles": {
                "financial": finance,
                "split": split,
            },
        }
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(evidence, stream, ensure_ascii=False, separators=(",", ":"))
            stream.write("\n")
        return 0
    except (OSError, ValueError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"ready": False, "error_code": str(exc).split(":", 1)[0]}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
