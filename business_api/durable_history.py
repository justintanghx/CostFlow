"""Delta-only durable-history reconciliation contract for the cloud cutover."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

RETIRED_LOCAL_TABLES = frozenset({"cache", "sync_queue", "sync_runtime", "sync_state", "schema_meta"})
MERGED_AUTHORITY_TABLES = {"cloud_profiles": "business_users", "cloud_user_roles": "business_user_roles", "data_source_meta": "business_source_metadata"}
DURABLE_TARGETS = {
    "audit_log": "business_audit_history",
    "adjustments": "business_adjustment_history",
    "conflict_log": "business_conflict_history",
    **MERGED_AUTHORITY_TABLES,
}
CANONICAL_VIEWS = (
    "source", "project_master", "project_profile", "vendor_master", "cost_code", "flow", "cell", "cost_summary", "budget", "contract", "worker", "off_process", "report", "permissions",
)


@dataclass(frozen=True)
class Reconciliation:
    target: str
    source_count: int
    target_count: int
    source_hash: str
    target_hash: str
    missing: tuple[dict[str, Any], ...]
    unexplained: int


def canonical_hash(rows: list[dict[str, Any]], *, key_fields: tuple[str, ...]) -> str:
    normalized = [{key: row.get(key) for key in sorted(row)} for row in rows]
    normalized.sort(key=lambda row: tuple(str(row.get(key) or "") for key in key_fields))
    payload = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def reconcile_delta(source: list[dict[str, Any]], target: list[dict[str, Any]], *, target_name: str, key_fields: tuple[str, ...], amount_field: str = "") -> Reconciliation:
    if target_name in RETIRED_LOCAL_TABLES:
        raise ValueError(f"retired runtime table must not be migrated: {target_name}")
    target_keys = {tuple(row.get(key) for key in key_fields) for row in target}
    missing = tuple(row for row in source if tuple(row.get(key) for key in key_fields) not in target_keys)
    source_hash = canonical_hash(source, key_fields=key_fields)
    target_hash = canonical_hash(target, key_fields=key_fields)
    unexplained = 0 if not missing else len(missing)
    if amount_field:
        source_amount = sum(float(row.get(amount_field) or 0) for row in source)
        target_amount = sum(float(row.get(amount_field) or 0) for row in target)
        if target_amount > source_amount:
            unexplained += 1
    return Reconciliation(target_name, len(source), len(target), source_hash, target_hash, missing, unexplained)


def fourteen_view_hashes(rows_by_view: dict[str, list[dict[str, Any]]], *, key_fields: dict[str, tuple[str, ...]]) -> dict[str, str]:
    return {view: canonical_hash(rows_by_view.get(view, []), key_fields=key_fields.get(view, ("id",))) for view in CANONICAL_VIEWS}
