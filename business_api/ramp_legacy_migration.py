"""Fail-closed transition from legacy Ramp keys to ``ramp.identity.v2``.

The legacy transformer did not persist the nine-field Ramp identity payload.
The first complete ``other_ramp`` upload therefore has to bind old rows to the
new canonical rows before normal v2 reconciliation can take over.  This module
is deliberately conservative: Link and amount establish a candidate group,
exact legacy fields may disambiguate it, and a row with manual state is never
assigned by positional guessing.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from .change_events import (
    canonical_content_hash,
    projection_completion_event_id,
    projection_completion_payload,
)
from .source_identity import RAMP_IDENTITY_VERSION

PHASE3_RAMP_STAGING_CONTRACT_ID = "costflow.2.2.2.ramp.phase3.v1"
PHASE3_RAMP_FOCUSED_RECEIPT_SCHEMA = (
    "costflow.ramp_focused_staging.receipt.v1"
)
PHASE3_RAMP_OTHER_SHA256 = (
    "05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6"
)
PHASE3_RAMP_CONSTRUCTION_SHA256 = (
    "e0c16e200573ae6eaa5e371607c3b90e5184de5ee90c68bb3738ed58c4e095aa"
)


class RampLegacyMigrationError(ValueError):
    """Raised when legacy or incoming migration material is malformed."""


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _sha256_text(value: Any, *, error: str) -> str:
    clean = _text(value).lower()
    if (
        len(clean) != 64
        or any(character not in "0123456789abcdef" for character in clean)
    ):
        raise RampLegacyMigrationError(error)
    return clean


def _canonical_hash(namespace: str, value: Any) -> str:
    payload = json.dumps(
        [namespace, value],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def phase3_legacy_snapshot_sha256(
    legacy_rows: Sequence[Mapping[str, Any]],
) -> str:
    """Hash the exact ordered legacy authority used by formal Ramp staging."""

    rows = sorted(
        (dict(row) for row in legacy_rows),
        key=lambda row: _text(row.get("record_key")),
    )
    return _canonical_hash("ramp.phase3.legacy-snapshot.v1", rows)


def verify_phase3_ramp_staging_binding(
    *,
    contract: Mapping[str, Any],
    form_key: str,
    file_sha256: str,
    existing_rows: Sequence[Mapping[str, Any]],
    incoming_rows: Sequence[Mapping[str, Any]],
    plan: Mapping[str, Any],
) -> dict[str, Any]:
    """Fail closed on the one approved 2.2.2 formal Ramp staging snapshot."""

    contract_id = _text(contract.get("contract_id"))
    if contract_id != PHASE3_RAMP_STAGING_CONTRACT_ID:
        raise RampLegacyMigrationError(
            "phase3_ramp_staging_contract_identity_mismatch"
        )
    expected_legacy_hash = _sha256_text(
        contract.get("legacy_snapshot_sha256"),
        error="phase3_ramp_legacy_snapshot_hash_invalid",
    )
    selected_form = _text(form_key)
    expected_file_hashes = {
        "other_ramp": PHASE3_RAMP_OTHER_SHA256,
        "construction_ramp": PHASE3_RAMP_CONSTRUCTION_SHA256,
    }
    if selected_form not in expected_file_hashes:
        raise RampLegacyMigrationError("phase3_ramp_form_key_invalid")
    actual_file_hash = _sha256_text(
        file_sha256,
        error="phase3_ramp_file_hash_invalid",
    )
    if actual_file_hash != expected_file_hashes[selected_form]:
        raise RampLegacyMigrationError(
            "phase3_ramp_file_binding_mismatch"
        )

    existing = [dict(row) for row in existing_rows]
    incoming = [dict(row) for row in incoming_rows]
    active = [row for row in existing if not bool(row.get("is_deleted"))]
    active_legacy = [
        row
        for row in active
        if _text(row.get("identity_version")) != RAMP_IDENTITY_VERSION
    ]
    active_v2 = [
        row
        for row in active
        if _text(row.get("identity_version")) == RAMP_IDENTITY_VERSION
    ]
    counts = {
        str(key): int(value or 0)
        for key, value in dict(plan.get("counts") or {}).items()
    }
    binding: dict[str, Any] = {
        "contract_id": contract_id,
        "contract_sha256": _canonical_hash(
            "ramp.phase3.staging-contract.v1",
            {
                "contract_id": contract_id,
                "legacy_snapshot_sha256": expected_legacy_hash,
                "other_file_sha256": PHASE3_RAMP_OTHER_SHA256,
                "construction_file_sha256": (
                    PHASE3_RAMP_CONSTRUCTION_SHA256
                ),
                "other_input_row_count": 3_100,
                "construction_input_row_count": 520,
            },
        ),
        "form_key": selected_form,
        "file_sha256": actual_file_hash,
        "input_row_count": len(incoming),
        "expected_legacy_snapshot_sha256": expected_legacy_hash,
    }

    if selected_form == "other_ramp":
        if len(incoming) != 3_100:
            raise RampLegacyMigrationError(
                "phase3_ramp_other_row_count_mismatch"
            )
        if active_legacy:
            actual_legacy_hash = phase3_legacy_snapshot_sha256(
                active_legacy
            )
            if (
                len(active_legacy) != 3_076
                or actual_legacy_hash != expected_legacy_hash
            ):
                raise RampLegacyMigrationError(
                    "phase3_ramp_legacy_snapshot_mismatch"
                )
            expected_counts = {
                "exact_existing": 3_075,
                "new": 25,
                "retire": 1,
                "ambiguous": 0,
            }
            if any(
                counts.get(key, 0) != value
                for key, value in expected_counts.items()
            ):
                raise RampLegacyMigrationError(
                    "phase3_ramp_legacy_count_binding_mismatch"
                )
            retired = [
                dict(action)
                for action in plan.get("actions", ())
                if _text(action.get("kind")) == "retire_legacy"
            ]
            retired_manual_count = sum(
                1
                for action in retired
                if bool(action.get("manual_overlay_becomes_inactive"))
                or _text(action.get("manual_overlay_hash"))
            )
            if len(retired) != 1 or retired_manual_count:
                raise RampLegacyMigrationError(
                    "phase3_ramp_retired_manual_state_mismatch"
                )
            binding.update(
                {
                    "stage": "initial_legacy_migration",
                    "legacy_snapshot_sha256": actual_legacy_hash,
                    "legacy_active_count": len(active_legacy),
                    "legacy_matched_count": counts["exact_existing"],
                    "new_count": counts["new"],
                    "retire_count": counts["retire"],
                    "ambiguous_count": counts["ambiguous"],
                    "retired_manual_count": retired_manual_count,
                }
            )
        else:
            active_other = [
                row
                for row in active_v2
                if _text(row.get("source_form_key")) == "other_ramp"
            ]
            if len(active_other) != 3_100:
                raise RampLegacyMigrationError(
                    "phase3_ramp_other_authority_count_mismatch"
                )
            if any(
                counts.get(key, 0) != value
                for key, value in {
                    "exact_existing": 3_100,
                    "new": 0,
                    "amount_only_change": 0,
                    "content_change": 0,
                    "retire": 0,
                    "reactivate": 0,
                    "ambiguous": 0,
                }.items()
            ):
                raise RampLegacyMigrationError(
                    "phase3_ramp_other_replay_mismatch"
                )
            binding.update(
                {
                    "stage": "other_ramp_replay",
                    "other_active_count": len(active_other),
                }
            )
    else:
        if len(incoming) != 520:
            raise RampLegacyMigrationError(
                "phase3_ramp_construction_row_count_mismatch"
            )
        if active_legacy:
            raise RampLegacyMigrationError(
                "phase3_ramp_construction_before_legacy_migration"
            )
        active_other = [
            row
            for row in active_v2
            if _text(row.get("source_form_key")) == "other_ramp"
        ]
        active_construction = [
            row
            for row in active_v2
            if _text(row.get("source_form_key")) == "construction_ramp"
        ]
        if len(active_other) != 3_100 or len(active_construction) not in {
            0,
            520,
        }:
            raise RampLegacyMigrationError(
                "phase3_ramp_construction_authority_count_mismatch"
            )
        other_parents = {
            _text(row.get("transaction_parent_hash")) for row in active_other
        }
        other_identities = {
            (
                _text(row.get("transaction_parent_hash")),
                _text(row.get("canonical_fingerprint")),
            )
            for row in active_other
        }
        other_contents = {
            _text(row.get("canonical_content_hash")) for row in active_other
        }
        incoming_parents = {
            _text(row.get("transaction_parent_hash")) for row in incoming
        }
        incoming_identities = {
            (
                _text(row.get("transaction_parent_hash")),
                _text(row.get("canonical_fingerprint")),
            )
            for row in incoming
        }
        incoming_contents = {
            _text(row.get("canonical_content_hash")) for row in incoming
        }
        overlap_counts = {
            "cross_parent_count": len(other_parents & incoming_parents),
            "cross_identity_count": len(
                other_identities & incoming_identities
            ),
            "cross_content_count": len(
                other_contents & incoming_contents
            ),
        }
        if any(overlap_counts.values()):
            raise RampLegacyMigrationError(
                "phase3_ramp_construction_overlap"
            )
        expected_exact = len(active_construction)
        expected_new = 520 - expected_exact
        if any(
            counts.get(key, 0) != value
            for key, value in {
                "exact_existing": expected_exact,
                "new": expected_new,
                "amount_only_change": 0,
                "content_change": 0,
                "retire": 0,
                "reactivate": 0,
                "ambiguous": 0,
            }.items()
        ):
            raise RampLegacyMigrationError(
                "phase3_ramp_construction_reconciliation_mismatch"
            )
        binding.update(
            {
                "stage": (
                    "construction_ramp_initial"
                    if not active_construction
                    else "construction_ramp_replay"
                ),
                "other_active_count": len(active_other),
                "construction_active_count": len(active_construction),
                **overlap_counts,
            }
        )

    binding["binding_sha256"] = _canonical_hash(
        "ramp.phase3.staging-binding.v1",
        binding,
    )
    return binding


def validate_phase3_ramp_staging_binding(
    *,
    contract: Mapping[str, Any],
    binding: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate a persisted formal-staging receipt without source-row access."""

    result = dict(binding)
    actual_binding_hash = _sha256_text(
        result.pop("binding_sha256", ""),
        error="phase3_ramp_staging_binding_hash_invalid",
    )
    expected_binding_hash = _canonical_hash(
        "ramp.phase3.staging-binding.v1",
        result,
    )
    if actual_binding_hash != expected_binding_hash:
        raise RampLegacyMigrationError(
            "phase3_ramp_staging_binding_hash_mismatch"
        )
    contract_id = _text(contract.get("contract_id"))
    expected_legacy_hash = _sha256_text(
        contract.get("legacy_snapshot_sha256"),
        error="phase3_ramp_legacy_snapshot_hash_invalid",
    )
    expected_contract_hash = _canonical_hash(
        "ramp.phase3.staging-contract.v1",
        {
            "contract_id": PHASE3_RAMP_STAGING_CONTRACT_ID,
            "legacy_snapshot_sha256": expected_legacy_hash,
            "other_file_sha256": PHASE3_RAMP_OTHER_SHA256,
            "construction_file_sha256": (
                PHASE3_RAMP_CONSTRUCTION_SHA256
            ),
            "other_input_row_count": 3_100,
            "construction_input_row_count": 520,
        },
    )
    form_key = _text(result.get("form_key"))
    expected_file_hashes = {
        "other_ramp": PHASE3_RAMP_OTHER_SHA256,
        "construction_ramp": PHASE3_RAMP_CONSTRUCTION_SHA256,
    }
    expected_row_counts = {
        "other_ramp": 3_100,
        "construction_ramp": 520,
    }
    if (
        contract_id != PHASE3_RAMP_STAGING_CONTRACT_ID
        or _text(result.get("contract_id")) != contract_id
        or _text(result.get("contract_sha256")).lower()
        != expected_contract_hash
        or _text(result.get("expected_legacy_snapshot_sha256")).lower()
        != expected_legacy_hash
        or form_key not in expected_file_hashes
        or _text(result.get("file_sha256")).lower()
        != expected_file_hashes.get(form_key)
        or int(result.get("input_row_count") or 0)
        != expected_row_counts.get(form_key)
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_staging_binding_mismatch"
        )
    result["binding_sha256"] = actual_binding_hash
    return result


_PHASE3_QT_IMPORT_ENTRYPOINT = (
    "costflow.workers.business_api_source_import_worker."
    "BusinessApiSourceImportWorker"
)
_PHASE3_QT_IMPORT_EVENTS = (
    "preview_ready",
    "confirm_submitted",
    "confirmed",
)
_PHASE3_RAMP_PROJECTION_JOB_TYPES = (
    "fingerprint_source_rows",
    "rebuild_split_rows",
    "rebuild_vendor_resolution",
    "recalculate_supplier_rollups",
    "recalculate_project_rollups",
)


def _required_mapping(value: Any, *, error: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise RampLegacyMigrationError(error)
    return dict(value)


def _phase3_preview_reconciliation_counts(
    reconciliation: Mapping[str, Any],
) -> dict[str, int]:
    expanded_fields = {
        "exact_existing": "exact_existing_count",
        "new": "new_count",
        "amount_only_change": "amount_only_change_count",
        "content_change": "content_change_count",
        "retire": "retire_count",
        "reactivate": "reactivate_count",
    }
    expanded_keys = {*expanded_fields.values(), "ambiguous_matches"}
    has_expanded_shape = any(key in reconciliation for key in expanded_keys)
    nested = reconciliation.get("counts")
    nested_counts = (
        {
            str(key): int(value or 0)
            for key, value in dict(nested).items()
        }
        if isinstance(nested, Mapping)
        else None
    )
    if not has_expanded_shape:
        if nested_counts is None:
            raise RampLegacyMigrationError(
                "phase3_ramp_focused_reconciliation_count_mismatch"
            )
        return nested_counts
    if not expanded_keys.issubset(reconciliation):
        raise RampLegacyMigrationError(
            "phase3_ramp_focused_reconciliation_count_mismatch"
        )
    ambiguous_matches = reconciliation.get("ambiguous_matches")
    if not isinstance(ambiguous_matches, list):
        raise RampLegacyMigrationError(
            "phase3_ramp_focused_reconciliation_count_mismatch"
        )
    expanded_counts = {
        key: int(reconciliation.get(field) or 0)
        for key, field in expanded_fields.items()
    }
    expanded_counts["ambiguous"] = len(ambiguous_matches)
    if nested_counts is not None and nested_counts != expanded_counts:
        raise RampLegacyMigrationError(
            "phase3_ramp_focused_reconciliation_count_mismatch"
        )
    return expanded_counts


def _hex_text(value: Any, *, length: int, error: str) -> str:
    clean = _text(value).lower()
    if len(clean) != length or any(
        character not in "0123456789abcdef" for character in clean
    ):
        raise RampLegacyMigrationError(error)
    return clean


def validate_phase3_ramp_projection_delivery(
    *,
    delivery: Mapping[str, Any],
    source_batch_id: str,
) -> dict[str, Any]:
    """Validate raw job→projection→SSE→Qt facts without trusting a PASS flag."""

    result = _required_mapping(
        delivery,
        error="phase3_ramp_projection_delivery_invalid",
    )
    expected_delivery_fields = {
        "derived_target",
        "queued_jobs",
        "baseline",
        "run_once",
        "job_readbacks",
        "sse",
        "publication",
        "final",
    }
    if set(result) not in (
        expected_delivery_fields,
        expected_delivery_fields | {"execution_mode"},
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_projection_delivery_schema_invalid"
        )
    execution_mode = _text(result.get("execution_mode")) or "fresh"
    if execution_mode not in {"fresh", "persisted_recovery"}:
        raise RampLegacyMigrationError(
            "phase3_ramp_projection_delivery_schema_invalid"
        )

    target = _required_mapping(
        result.get("derived_target"),
        error="phase3_ramp_projection_target_invalid",
    )
    observer_scope = _text(target.get("observer_scope_key"))
    if (
        set(target)
        != {
            "view_key",
            "event_scope",
            "observer_scope_key",
            "target_basis",
        }
        or _text(target.get("view_key")) != "cost_summary"
        or _text(target.get("event_scope")) != "__org__"
        or observer_scope != "__org__"
        or _text(target.get("target_basis"))
        != "queued_jobs_global_scope"
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_projection_target_invalid"
        )

    expected_batch = _text(source_batch_id)
    queued_rows = [
        _required_mapping(
            row,
            error="phase3_ramp_projection_queued_job_invalid",
        )
        for row in result.get("queued_jobs", ())
    ]
    expected_types = set(_PHASE3_RAMP_PROJECTION_JOB_TYPES)
    queued_by_id: dict[str, dict[str, Any]] = {}
    for row in queued_rows:
        job_id = _text(row.get("job_id"))
        job_type = _text(row.get("job_type"))
        if (
            not job_id
            or job_id in queued_by_id
            or job_type not in expected_types
            or _text(row.get("status")) != "queued"
            or not _text(row.get("audit_id"))
            or not _text(row.get("operation_id"))
            or not _text(row.get("diagnostics_id"))
            or _text(row.get("source_key")) != "ramp"
            or _text(row.get("source_batch_id")) != expected_batch
            or {
                _text(scope)
                for scope in row.get("cache_scopes", ())
                if _text(scope)
            }
            != {"source", "project", "global"}
            or [
                _text(project_id)
                for project_id in row.get("project_ids", ())
                if _text(project_id)
            ]
        ):
            raise RampLegacyMigrationError(
                "phase3_ramp_projection_queued_job_invalid"
            )
        queued_by_id[job_id] = row
    if (
        len(queued_by_id) != len(expected_types)
        or {row["job_type"] for row in queued_by_id.values()}
        != expected_types
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_projection_job_set_mismatch"
        )

    run_once = _required_mapping(
        result.get("run_once"),
        error="phase3_ramp_projection_run_once_invalid",
    )
    run_items = [
        _required_mapping(
            row,
            error="phase3_ramp_projection_run_item_invalid",
        )
        for row in run_once.get("items", ())
    ]
    run_by_id = {_text(row.get("job_id")): row for row in run_items}
    if execution_mode == "fresh":
        if (
            len(run_by_id) != len(run_items)
            or set(run_by_id) != set(queued_by_id)
            or int(run_once.get("attempted") or 0) != len(queued_by_id)
            or int(run_once.get("completed") or 0) != len(queued_by_id)
            or int(run_once.get("failed") or 0) != 0
        ):
            raise RampLegacyMigrationError(
                "phase3_ramp_projection_run_once_mismatch"
            )
        replay_after_event_id = baseline_sequence = int(
            _required_mapping(
                result.get("baseline"),
                error="phase3_ramp_projection_baseline_invalid",
            ).get("event_sequence")
            or 0
        )
    else:
        skipped_ids = [
            _text(job_id)
            for job_id in run_once.get("skipped_succeeded_job_ids", ())
        ]
        continuation_hash = _text(
            run_once.get("continuation_payload_sha256")
        ).lower()
        replay_after_event_id = int(
            run_once.get("replay_after_event_id") or 0
        )
        if (
            run_once.get("execution_mode") != "persisted_recovery"
            or run_once.get("no_second_upload") is not True
            or len(continuation_hash) != 64
            or any(
                character not in "0123456789abcdef"
                for character in continuation_hash
            )
            or replay_after_event_id < 0
            or len(run_by_id) != len(run_items)
            or not set(run_by_id).issubset(queued_by_id)
            or set(run_by_id).intersection(skipped_ids)
            or set(run_by_id).union(skipped_ids) != set(queued_by_id)
            or len(skipped_ids) != len(set(skipped_ids))
            or int(run_once.get("attempted") or 0) != len(run_by_id)
            or int(run_once.get("completed") or 0) != len(run_by_id)
            or int(run_once.get("failed") or 0) != 0
        ):
            raise RampLegacyMigrationError(
                "phase3_ramp_projection_recovery_execution_invalid"
            )

    readback_rows = [
        _required_mapping(
            row,
            error="phase3_ramp_projection_job_readback_invalid",
        )
        for row in result.get("job_readbacks", ())
    ]
    readback_by_id = {
        _text(row.get("job_id")): row for row in readback_rows
    }
    if (
        len(readback_by_id) != len(readback_rows)
        or set(readback_by_id) != set(queued_by_id)
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_projection_job_readback_mismatch"
        )

    output_revisions: dict[str, int] = {}
    for job_id, queued in queued_by_id.items():
        readback = readback_by_id[job_id]
        run_item = run_by_id.get(job_id)
        output_revision = int(readback.get("output_revision") or 0)
        if (
            output_revision <= 0
            or _text(readback.get("job_type"))
            != _text(queued.get("job_type"))
            or _text(readback.get("status")) != "succeeded"
            or _text(readback.get("source_key")) != "ramp"
            or _text(readback.get("source_batch_id")) != expected_batch
        ):
            raise RampLegacyMigrationError(
                "phase3_ramp_projection_job_readback_mismatch"
            )
        if execution_mode == "fresh" and (
            run_item is None
            or _text(run_item.get("job_type"))
            != _text(queued.get("job_type"))
            or _text(run_item.get("status")) != "succeeded"
            or int(run_item.get("output_revision") or 0)
            != output_revision
        ):
            raise RampLegacyMigrationError(
                "phase3_ramp_projection_job_readback_mismatch"
            )
        if execution_mode == "persisted_recovery" and run_item is not None and (
            _text(run_item.get("job_type"))
            != _text(queued.get("job_type"))
            or _text(run_item.get("status")) != "succeeded"
            or int(run_item.get("output_revision") or 0)
            != output_revision
        ):
            raise RampLegacyMigrationError(
                "phase3_ramp_projection_job_readback_mismatch"
            )
        output_revisions[_text(queued.get("job_type"))] = output_revision

    baseline = _required_mapping(
        result.get("baseline"),
        error="phase3_ramp_projection_baseline_invalid",
    )
    baseline_hash = _hex_text(
        baseline.get("content_hash"),
        length=64,
        error="phase3_ramp_projection_baseline_invalid",
    )
    baseline_revision = _text(baseline.get("revision"))
    baseline_revision_parts = baseline_revision.split(":", 1)
    baseline_sequence = int(baseline.get("event_sequence") or 0)
    if (
        _text(baseline.get("view_key")) != "cost_summary"
        or _text(baseline.get("scope_key")) != observer_scope
        or len(baseline_revision_parts) != 2
        or baseline_revision_parts[0] != "cost_summary"
        or not baseline_revision_parts[1].isdigit()
        or baseline_sequence < 0
        or int(baseline.get("row_count") or 0) < 0
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_projection_baseline_invalid"
        )

    sse = _required_mapping(
        result.get("sse"),
        error="phase3_ramp_projection_sse_invalid",
    )
    event_rows = [
        _required_mapping(
            row,
            error="phase3_ramp_projection_sse_event_invalid",
        )
        for row in sse.get("events", ())
    ]
    event_by_job: dict[str, dict[str, Any]] = {}
    event_sequences: list[int] = []
    for event in event_rows:
        payload = _required_mapping(
            event.get("payload"),
            error="phase3_ramp_projection_sse_event_invalid",
        )
        job_id = _text(payload.get("job_id"))
        sequence = int(event.get("sequence") or 0)
        output_revision = int(payload.get("output_revision") or 0)
        queued = queued_by_id.get(job_id, {})
        expected_payload = projection_completion_payload(
            queued,
            output_revision=output_revision,
        )
        actual_scope_key = _text(event.get("scope_key"))
        expected_event_id = projection_completion_event_id(
            job_id=job_id,
            output_revision=output_revision,
            scope_key=actual_scope_key,
        )
        actor_id = _text(event.get("actor_id"))
        if (
            job_id not in queued_by_id
            or job_id in event_by_job
            or sequence
            <= (
                baseline_sequence
                if execution_mode == "fresh"
                else replay_after_event_id
            )
            or actual_scope_key != "__org__"
            or _text(event.get("event_id")) != expected_event_id
            or _text(event.get("event_type")) != "business-change"
            or dict(payload) != expected_payload
            or output_revision
            != output_revisions[_text(queued.get("job_type"))]
            or _text(event.get("revision"))
            != str(output_revision)
            or _text(event.get("audit_id"))
            != f"job:{job_id}:{actual_scope_key}"
            or _text(event.get("operation_id"))
            != _text(queued.get("operation_id"))
            or _text(event.get("diagnostics_id"))
            != _text(queued.get("diagnostics_id"))
            or _text(event.get("client_mutation_id"))
            or _text(event.get("operation"))
            != "projection_job_completed"
            or _text(event.get("entity_type")) != "compute_job"
            or _text(event.get("entity_id")) != job_id
            or _text(event.get("field_key"))
            != _text(queued.get("job_type"))
            or _text(event.get("revision_scope")) != "collection"
            or not actor_id
            or _text(event.get("actor_display_name")) != actor_id
            or event.get("is_deleted") is not False
            or _text(event.get("content_hash"))
            != canonical_content_hash(expected_payload)
        ):
            raise RampLegacyMigrationError(
                "phase3_ramp_projection_sse_event_invalid"
            )
        _hex_text(
            event.get("content_hash"),
            length=64,
            error="phase3_ramp_projection_sse_event_invalid",
        )
        event_by_job[job_id] = event
        event_sequences.append(sequence)
    if (
        set(event_by_job) != set(queued_by_id)
        or len(set(event_sequences)) != len(event_sequences)
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_projection_sse_job_set_mismatch"
        )

    publication = _required_mapping(
        result.get("publication"),
        error="phase3_ramp_projection_publication_invalid",
    )
    if (
        publication.get("ui_thread_only") is not True
        or int(publication.get("scope_changed_count") or 0) < 1
        or int(publication.get("request_count") or 0) < 1
        or int(publication.get("loaded_count") or 0) < 1
        or int(publication.get("grid_apply_count") or 0) < 1
        or int(publication.get("paint_count") or 0) < 1
        or int(publication.get("listener_failure_count") or 0) != 0
        or list(publication.get("errors") or ())
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_projection_publication_invalid"
        )

    final = _required_mapping(
        result.get("final"),
        error="phase3_ramp_projection_final_invalid",
    )
    final_hash = _hex_text(
        final.get("content_hash"),
        length=64,
        error="phase3_ramp_projection_final_invalid",
    )
    final_revision = _text(final.get("revision"))
    final_revision_parts = final_revision.split(":", 1)
    final_sequence = int(final.get("event_sequence") or 0)
    expected_rollup_revision = output_revisions[
        "recalculate_project_rollups"
    ]
    if (
        _text(final.get("view_key")) != "cost_summary"
        or _text(final.get("scope_key")) != observer_scope
        or len(final_revision_parts) != 2
        or final_revision_parts[0] != "cost_summary"
        or not final_revision_parts[1].isdigit()
        or final_revision != f"cost_summary:{expected_rollup_revision}"
        or (execution_mode == "fresh" and final_hash == baseline_hash)
        or final_sequence < max(event_sequences, default=0)
        or int(final.get("row_count") or 0) < 0
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_projection_final_invalid"
        )

    loaded_revisions = [
        _text(revision)
        for revision in publication.get("loaded_revisions", ())
    ]
    grid_revisions = [
        _text(revision)
        for revision in publication.get("grid_apply_revisions", ())
    ]
    paint_revisions = [
        _text(revision)
        for revision in publication.get("paint_revisions", ())
    ]
    trace = [
        _required_mapping(
            row,
            error="phase3_ramp_projection_publication_invalid",
        )
        for row in publication.get("publication_trace", ())
    ]
    if not trace:
        raise RampLegacyMigrationError(
            "phase3_ramp_projection_publication_invalid"
        )
    trace_ordinals = [int(row.get("ordinal") or 0) for row in trace]
    trace_stages = [_text(row.get("stage")) for row in trace]
    trace_revisions = [_text(row.get("revision")) for row in trace]
    if (
        trace_ordinals != list(range(1, len(trace) + 1))
        or any(
            stage not in {"grid_apply", "loaded", "paint"}
            for stage in trace_stages
        )
        or any(not revision for revision in trace_revisions)
        or loaded_revisions
        != [
            revision
            for stage, revision in zip(
                trace_stages,
                trace_revisions,
                strict=True,
            )
            if stage == "loaded"
        ]
        or grid_revisions
        != [
            revision
            for stage, revision in zip(
                trace_stages,
                trace_revisions,
                strict=True,
            )
            if stage == "grid_apply"
        ]
        or paint_revisions
        != [
            revision
            for stage, revision in zip(
                trace_stages,
                trace_revisions,
                strict=True,
            )
            if stage == "paint"
        ]
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_projection_publication_invalid"
        )
    final_grid_ordinals = [
        ordinal
        for ordinal, stage, revision in zip(
            trace_ordinals,
            trace_stages,
            trace_revisions,
            strict=True,
        )
        if stage == "grid_apply" and revision == final_revision
    ]
    final_loaded_ordinals = [
        ordinal
        for ordinal, stage, revision in zip(
            trace_ordinals,
            trace_stages,
            trace_revisions,
            strict=True,
        )
        if stage == "loaded" and revision == final_revision
    ]
    final_paint_ordinals = [
        ordinal
        for ordinal, stage, revision in zip(
            trace_ordinals,
            trace_stages,
            trace_revisions,
            strict=True,
        )
        if stage == "paint" and revision == final_revision
    ]
    final_publication_bound = any(
        grid_ordinal < loaded_ordinal < paint_ordinal
        for grid_ordinal in final_grid_ordinals
        for loaded_ordinal in final_loaded_ordinals
        for paint_ordinal in final_paint_ordinals
    )
    if (
        final_revision not in loaded_revisions
        or final_revision not in grid_revisions
        or final_revision not in paint_revisions
        or not final_publication_bound
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_projection_publication_invalid"
        )
    return result


def build_phase3_ramp_focused_staging_receipt(
    *,
    contract: Mapping[str, Any],
    release_binding: Mapping[str, Any],
    qt_preview: Mapping[str, Any],
    confirm_result: Mapping[str, Any],
    qt_entry_receipt: Mapping[str, Any],
    second_client_readback: Mapping[str, Any],
    projection_delivery: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the formal Ramp focused receipt from real cross-layer receipts.

    The caller supplies observations, never a ``ready`` conclusion.  This
    function preserves only the evidence needed by FULL-CLOUD and derives the
    schema, readiness and Qt-to-PostgreSQL conclusion after cross-checking them.
    """

    preview = _required_mapping(
        qt_preview,
        error="phase3_ramp_qt_preview_invalid",
    )
    report = _required_mapping(
        preview.get("report"),
        error="phase3_ramp_preview_report_invalid",
    )
    reconciliation = _required_mapping(
        report.get("identity_reconciliation"),
        error="phase3_ramp_preview_reconciliation_invalid",
    )
    confirmation = _required_mapping(
        confirm_result,
        error="phase3_ramp_confirm_result_invalid",
    )
    confirm_reconciliation = _required_mapping(
        confirmation.get("ramp_reconciliation"),
        error="phase3_ramp_confirm_reconciliation_invalid",
    )
    nested_authoritative_readback = _required_mapping(
        confirm_reconciliation.get("authoritative_readback"),
        error="phase3_ramp_authoritative_readback_invalid",
    )
    top_authoritative_readback = _required_mapping(
        confirmation.get("authoritative_readback"),
        error="phase3_ramp_authoritative_readback_invalid",
    )
    if top_authoritative_readback != nested_authoritative_readback:
        raise RampLegacyMigrationError(
            "phase3_ramp_authoritative_readback_binding_mismatch"
        )
    authoritative_readback = top_authoritative_readback
    top_staging_binding = _required_mapping(
        report.get("phase3_staging_binding"),
        error="phase3_ramp_staging_binding_missing",
    )
    nested_preview_staging_binding = _required_mapping(
        reconciliation.get("phase3_staging_binding"),
        error="phase3_ramp_staging_binding_missing",
    )
    top_confirm_staging_binding = _required_mapping(
        confirmation.get("phase3_staging_binding"),
        error="phase3_ramp_staging_binding_missing",
    )
    nested_confirm_staging_binding = _required_mapping(
        confirm_reconciliation.get("phase3_staging_binding"),
        error="phase3_ramp_staging_binding_missing",
    )
    if not (
        top_staging_binding
        == nested_preview_staging_binding
        == top_confirm_staging_binding
        == nested_confirm_staging_binding
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_staging_binding_mismatch"
        )
    staging_binding = top_staging_binding
    form_key = _text(staging_binding.get("form_key"))
    file_sha256 = _text(staging_binding.get("file_sha256")).lower()
    input_row_count = int(staging_binding.get("input_row_count") or 0)
    if (
        _text(report.get("form_key")) != form_key
        or _text(report.get("file_sha256")).lower() != file_sha256
        or int(report.get("input_row_count") or 0) != input_row_count
        or _text(reconciliation.get("form_key")) != form_key
        or int(reconciliation.get("input_row_count") or 0)
        != input_row_count
        or reconciliation.get("confirm_allowed") is not True
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_preview_binding_mismatch"
        )
    if (
        _text(confirmation.get("source_batch_id"))
        != _text(confirm_reconciliation.get("source_batch_id"))
        or _text(confirmation.get("receipt_status"))
        != _text(confirm_reconciliation.get("receipt_status"))
        or int(confirmation.get("revision") or 0)
        != int(confirm_reconciliation.get("result_revision") or 0)
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_confirm_binding_mismatch"
        )
    source_batch_id = _text(confirm_reconciliation.get("source_batch_id"))
    validated_projection_delivery = (
        validate_phase3_ramp_projection_delivery(
            delivery=projection_delivery,
            source_batch_id=source_batch_id,
        )
    )
    qt_receipt = _required_mapping(
        qt_entry_receipt,
        error="phase3_ramp_qt_entry_receipt_invalid",
    )
    second_readback = _required_mapping(
        second_client_readback,
        error="phase3_ramp_second_client_readback_invalid",
    )
    preview_counts = _phase3_preview_reconciliation_counts(reconciliation)
    binding = _required_mapping(
        release_binding,
        error="phase3_ramp_release_binding_invalid",
    )
    events = [
        _required_mapping(
            event,
            error="phase3_ramp_qt_event_invalid",
        )
        for event in qt_receipt.get("events", ())
    ]
    receipt = {
        "schema": PHASE3_RAMP_FOCUSED_RECEIPT_SCHEMA,
        "ready": True,
        "qt_api_postgres": True,
        "form_key": form_key,
        "import_type": "source_ramp",
        "source_key": "ramp",
        "snapshot_mode": "complete_form",
        "identity_version": RAMP_IDENTITY_VERSION,
        "receipt_status": _text(
            confirm_reconciliation.get("receipt_status")
            or confirmation.get("receipt_status")
        ),
        "input_row_count": input_row_count,
        "input_file_sha256": file_sha256,
        "canonical_snapshot_sha256": _text(
            binding.get("canonical_snapshot_sha256")
        ).lower(),
        "binding": binding,
        "phase3_staging_binding": staging_binding,
        "preview": {
            "run_id": _text(preview.get("run_id")),
            "status": _text(preview.get("status")),
            "confirm_allowed": (
                reconciliation.get("confirm_allowed") is True
            ),
            "source_revision": int(
                reconciliation.get("source_revision") or 0
            ),
            "current_collection_revision": int(
                reconciliation.get("current_collection_revision") or 0
            ),
            "reconciliation_plan_hash": _text(
                reconciliation.get("reconciliation_plan_hash")
            ).lower(),
            "counts": preview_counts,
            "raw_multiset_hash": _text(
                reconciliation.get("raw_multiset_hash")
            ).lower(),
            "canonical_multiset_hash": _text(
                reconciliation.get("canonical_multiset_hash")
            ).lower(),
            "manual_overlay_impacts": list(
                reconciliation.get("manual_overlay_impacts") or ()
            ),
            "phase3_staging_binding": _required_mapping(
                nested_preview_staging_binding,
                error="phase3_ramp_staging_binding_missing",
            ),
        },
        "confirm": {
            "status": _text(confirmation.get("status")),
            "source_batch_id": _text(
                confirm_reconciliation.get("source_batch_id")
                or confirmation.get("source_batch_id")
            ),
            "receipt_version": _text(
                confirm_reconciliation.get("receipt_version")
            ),
            "receipt_status": _text(
                confirm_reconciliation.get("receipt_status")
                or confirmation.get("receipt_status")
            ),
            "form_key": _text(confirm_reconciliation.get("form_key")),
            "input_row_count": int(
                confirm_reconciliation.get("input_row_count") or 0
            ),
            "base_revision": int(
                confirm_reconciliation.get("base_revision") or 0
            ),
            "result_revision": int(
                confirm_reconciliation.get("result_revision")
                or confirmation.get("revision")
                or 0
            ),
            "counts": dict(confirm_reconciliation.get("counts") or {}),
            "raw_multiset_hash": _text(
                confirm_reconciliation.get("raw_multiset_hash")
            ).lower(),
            "canonical_multiset_hash": _text(
                confirm_reconciliation.get("canonical_multiset_hash")
            ).lower(),
            "reconciliation_plan_hash": _text(
                confirm_reconciliation.get("reconciliation_plan_hash")
            ).lower(),
            "preview_reconciliation_plan_hash": _text(
                confirm_reconciliation.get(
                    "preview_reconciliation_plan_hash"
                )
            ).lower(),
            "authoritative_readback": authoritative_readback,
            "phase3_staging_binding": _required_mapping(
                nested_confirm_staging_binding,
                error="phase3_ramp_staging_binding_missing",
            ),
        },
        "projection_delivery": validated_projection_delivery,
        "qt_entry_receipt": {
            "entrypoint": _text(qt_receipt.get("entrypoint")),
            "form_key": _text(qt_receipt.get("form_key")),
            "run_id": _text(qt_receipt.get("run_id")),
            "events": events,
        },
        "second_client_readback": {
            "revision": int(second_readback.get("revision") or 0),
            "collection_snapshot_hash": _text(
                second_readback.get("collection_snapshot_hash")
            ).lower(),
            "form_active_counts": dict(
                second_readback.get("form_active_counts") or {}
            ),
        },
    }
    receipt["receipt_sha256"] = _canonical_hash(
        "ramp.phase3.focused-receipt.v1",
        receipt,
    )
    return validate_phase3_ramp_focused_staging_receipt(
        contract=contract,
        receipt=receipt,
        expected_binding=binding,
    )


def validate_phase3_ramp_focused_staging_receipt(
    *,
    contract: Mapping[str, Any],
    receipt: Mapping[str, Any],
    expected_binding: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate the persisted Phase 3 Qt→API→PG→second-client receipt."""

    result = _required_mapping(
        receipt,
        error="phase3_ramp_focused_receipt_invalid",
    )
    actual_receipt_hash = _sha256_text(
        result.pop("receipt_sha256", ""),
        error="phase3_ramp_focused_receipt_hash_invalid",
    )
    expected_receipt_hash = _canonical_hash(
        "ramp.phase3.focused-receipt.v1",
        result,
    )
    if actual_receipt_hash != expected_receipt_hash:
        raise RampLegacyMigrationError(
            "phase3_ramp_focused_receipt_hash_mismatch"
        )
    if (
        result.get("schema") != PHASE3_RAMP_FOCUSED_RECEIPT_SCHEMA
        or result.get("ready") is not True
        or result.get("qt_api_postgres") is not True
        or result.get("import_type") != "source_ramp"
        or result.get("source_key") != "ramp"
        or result.get("snapshot_mode") != "complete_form"
        or result.get("identity_version") != RAMP_IDENTITY_VERSION
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_focused_receipt_contract_mismatch"
        )

    binding = _required_mapping(
        result.get("binding"),
        error="phase3_ramp_release_binding_invalid",
    )
    if expected_binding is not None and binding != dict(expected_binding):
        raise RampLegacyMigrationError(
            "phase3_ramp_release_binding_mismatch"
        )
    if _text(binding.get("release_version")) != "2.2.2":
        raise RampLegacyMigrationError(
            "phase3_ramp_release_version_mismatch"
        )
    _hex_text(
        binding.get("commit"),
        length=40,
        error="phase3_ramp_release_commit_invalid",
    )
    _hex_text(
        binding.get("tree"),
        length=40,
        error="phase3_ramp_release_tree_invalid",
    )
    canonical_snapshot_sha256 = _sha256_text(
        binding.get("canonical_snapshot_sha256"),
        error="phase3_ramp_canonical_snapshot_hash_invalid",
    )
    if (
        _text(result.get("canonical_snapshot_sha256")).lower()
        != canonical_snapshot_sha256
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_canonical_snapshot_binding_mismatch"
        )

    staging_binding = validate_phase3_ramp_staging_binding(
        contract=contract,
        binding=_required_mapping(
            result.get("phase3_staging_binding"),
            error="phase3_ramp_staging_binding_missing",
        ),
    )
    form_key = _text(staging_binding.get("form_key"))
    expected_stage = {
        "other_ramp": "initial_legacy_migration",
        "construction_ramp": "construction_ramp_initial",
    }.get(form_key)
    if _text(staging_binding.get("stage")) != expected_stage:
        raise RampLegacyMigrationError(
            "phase3_ramp_focused_stage_mismatch"
        )
    if (
        _text(result.get("form_key")) != form_key
        or int(result.get("input_row_count") or 0)
        != int(staging_binding.get("input_row_count") or 0)
        or _text(result.get("input_file_sha256")).lower()
        != _text(staging_binding.get("file_sha256")).lower()
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_focused_input_binding_mismatch"
        )
    if form_key == "other_ramp":
        expected_staging_values = {
            "legacy_active_count": 3_076,
            "legacy_matched_count": 3_075,
            "new_count": 25,
            "retire_count": 1,
            "ambiguous_count": 0,
            "retired_manual_count": 0,
        }
    else:
        expected_staging_values = {
            "other_active_count": 3_100,
            "construction_active_count": 0,
            "cross_parent_count": 0,
            "cross_identity_count": 0,
            "cross_content_count": 0,
        }
    if any(
        int(staging_binding.get(key) or 0) != value
        for key, value in expected_staging_values.items()
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_focused_stage_count_mismatch"
        )

    preview = _required_mapping(
        result.get("preview"),
        error="phase3_ramp_preview_receipt_invalid",
    )
    confirm = _required_mapping(
        result.get("confirm"),
        error="phase3_ramp_confirm_receipt_invalid",
    )
    if (
        _required_mapping(
            preview.get("phase3_staging_binding"),
            error="phase3_ramp_staging_binding_missing",
        )
        != staging_binding
        or _required_mapping(
            confirm.get("phase3_staging_binding"),
            error="phase3_ramp_staging_binding_missing",
        )
        != staging_binding
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_staging_binding_mismatch"
        )
    preview_plan_hash = _sha256_text(
        preview.get("reconciliation_plan_hash"),
        error="phase3_ramp_reconciliation_plan_hash_invalid",
    )
    if (
        _text(preview.get("status")) != "awaiting_confirmation"
        or preview.get("confirm_allowed") is not True
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_preview_binding_mismatch"
        )
    if (
        _text(confirm.get("reconciliation_plan_hash")).lower()
        != preview_plan_hash
        or _text(
            confirm.get("preview_reconciliation_plan_hash")
        ).lower()
        != preview_plan_hash
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_reconciliation_plan_mismatch"
        )
    preview_counts = {
        str(key): int(value or 0)
        for key, value in dict(preview.get("counts") or {}).items()
    }
    confirm_counts = {
        str(key): int(value or 0)
        for key, value in dict(confirm.get("counts") or {}).items()
    }
    expected_counts = (
        {
            "exact_existing": 3_075,
            "new": 25,
            "amount_only_change": 0,
            "content_change": 0,
            "retire": 1,
            "reactivate": 0,
            "ambiguous": 0,
        }
        if form_key == "other_ramp"
        else {
            "exact_existing": 0,
            "new": 520,
            "amount_only_change": 0,
            "content_change": 0,
            "retire": 0,
            "reactivate": 0,
            "ambiguous": 0,
        }
    )
    if any(
        preview_counts.get(key, 0) != value
        or confirm_counts.get(key, 0) != value
        for key, value in expected_counts.items()
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_focused_reconciliation_count_mismatch"
        )
    raw_multiset_hash = _sha256_text(
        preview.get("raw_multiset_hash"),
        error="phase3_ramp_raw_multiset_hash_invalid",
    )
    canonical_multiset_hash = _sha256_text(
        preview.get("canonical_multiset_hash"),
        error="phase3_ramp_canonical_multiset_hash_invalid",
    )
    if (
        _text(confirm.get("raw_multiset_hash")).lower()
        != raw_multiset_hash
        or _text(confirm.get("canonical_multiset_hash")).lower()
        != canonical_multiset_hash
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_multiset_hash_mismatch"
        )
    source_revision = int(preview.get("source_revision") or 0)
    if (
        int(preview.get("current_collection_revision") or 0)
        != source_revision
        or int(confirm.get("base_revision") or 0) != source_revision
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_revision_binding_mismatch"
        )
    result_revision = int(confirm.get("result_revision") or 0)
    if (
        result_revision <= source_revision
        or _text(confirm.get("status")) != "succeeded"
        or _text(confirm.get("receipt_version"))
        != "ramp.import-receipt.v2"
        or _text(confirm.get("receipt_status")) != "applied"
        or _text(result.get("receipt_status")) != "applied"
        or _text(confirm.get("form_key")) != form_key
        or int(confirm.get("input_row_count") or 0)
        != int(staging_binding.get("input_row_count") or 0)
        or not _text(confirm.get("source_batch_id"))
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_confirm_binding_mismatch"
        )
    result["projection_delivery"] = (
        validate_phase3_ramp_projection_delivery(
            delivery=_required_mapping(
                result.get("projection_delivery"),
                error="phase3_ramp_projection_delivery_invalid",
            ),
            source_batch_id=_text(confirm.get("source_batch_id")),
        )
    )

    authoritative = _required_mapping(
        confirm.get("authoritative_readback"),
        error="phase3_ramp_authoritative_readback_invalid",
    )
    collection_snapshot_hash = _sha256_text(
        authoritative.get("collection_snapshot_hash"),
        error="phase3_ramp_collection_snapshot_hash_invalid",
    )
    expected_form_counts = (
        {"other_ramp": 3_100}
        if form_key == "other_ramp"
        else {"construction_ramp": 520, "other_ramp": 3_100}
    )
    expected_active_count = 3_100 if form_key == "other_ramp" else 3_620
    if (
        int(authoritative.get("collection_active_count") or 0)
        != expected_active_count
        or int(authoritative.get("collection_retired_count") or 0) != 1
        or {
            str(key): int(value or 0)
            for key, value in dict(
                authoritative.get("form_active_counts") or {}
            ).items()
        }
        != expected_form_counts
        or not isinstance(authoritative.get("affected_rows"), list)
        or not authoritative.get("affected_rows")
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_authoritative_readback_mismatch"
        )
    if form_key == "other_ramp":
        retired_rows = [
            row
            for row in authoritative["affected_rows"]
            if isinstance(row, Mapping) and bool(row.get("is_deleted"))
        ]
        if (
            len(retired_rows) != 1
            or _text(retired_rows[0].get("manual_overlay_state"))
            != "none"
        ):
            raise RampLegacyMigrationError(
                "phase3_ramp_retirement_readback_mismatch"
            )

    qt_receipt = _required_mapping(
        result.get("qt_entry_receipt"),
        error="phase3_ramp_qt_entry_receipt_invalid",
    )
    events = [
        _required_mapping(
            event,
            error="phase3_ramp_qt_event_invalid",
        )
        for event in qt_receipt.get("events", ())
    ]
    if [event.get("event") for event in events] != list(
        _PHASE3_QT_IMPORT_EVENTS
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_qt_event_sequence_mismatch"
        )
    run_id = _text(preview.get("run_id"))
    if (
        _text(qt_receipt.get("entrypoint"))
        != _PHASE3_QT_IMPORT_ENTRYPOINT
        or not run_id
        or _text(qt_receipt.get("run_id")) != run_id
        or _text(qt_receipt.get("form_key")) != form_key
        or any(
            _text(event.get("run_id")) != run_id
            or _text(event.get("form_key")) != form_key
            for event in events
        )
        or _text(events[0].get("reconciliation_plan_hash")).lower()
        != preview_plan_hash
        or _text(events[1].get("reconciliation_plan_hash")).lower()
        != preview_plan_hash
        or int(events[2].get("revision") or 0) != result_revision
        or _text(events[2].get("source_batch_id"))
        != _text(confirm.get("source_batch_id"))
        or _text(
            events[2].get("collection_snapshot_hash")
        ).lower()
        != collection_snapshot_hash
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_qt_event_binding_mismatch"
        )

    second_client = _required_mapping(
        result.get("second_client_readback"),
        error="phase3_ramp_second_client_readback_invalid",
    )
    if int(second_client.get("revision") or 0) != result_revision:
        raise RampLegacyMigrationError(
            "phase3_ramp_second_client_revision_mismatch"
        )
    if (
        _text(second_client.get("collection_snapshot_hash")).lower()
        != collection_snapshot_hash
        or {
            str(key): int(value or 0)
            for key, value in dict(
                second_client.get("form_active_counts") or {}
            ).items()
        }
        != expected_form_counts
    ):
        raise RampLegacyMigrationError(
            "phase3_ramp_second_client_hash_mismatch"
        )

    result["receipt_sha256"] = actual_receipt_hash
    return result


def _comparison_text(value: Any) -> str:
    return " ".join(_text(value).split()).casefold()


def _decimal_text(value: Any) -> str:
    try:
        parsed = Decimal(_text(value).replace(",", "").replace("$", ""))
    except (InvalidOperation, ValueError) as exc:
        raise RampLegacyMigrationError("ramp_legacy_amount_invalid") from exc
    if not parsed.is_finite():
        raise RampLegacyMigrationError("ramp_legacy_amount_invalid")
    return format(parsed.normalize(), "f")


def _parent_hash_from_legacy(row: Mapping[str, Any]) -> str:
    fields = _canonical_fields(row)
    link = _text(fields.get("receipts_link") or fields.get("url") or row.get("url"))
    if not link:
        raise RampLegacyMigrationError("ramp_legacy_receipts_link_missing")
    return hashlib.sha256(link.encode("utf-8")).hexdigest()


def _canonical_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    fields = row.get("canonical_fields")
    if isinstance(fields, Mapping):
        return {str(key): value for key, value in fields.items()}
    return {str(key): value for key, value in row.items()}


def _incoming_group(row: Mapping[str, Any]) -> tuple[str, str]:
    parent = _text(row.get("transaction_parent_hash"))
    fields = _canonical_fields(row)
    amount = _decimal_text(row.get("amount") or fields.get("amount"))
    if not parent:
        raise RampLegacyMigrationError("ramp_identity_hash_missing")
    return parent, amount


def _legacy_group(row: Mapping[str, Any]) -> tuple[str, str]:
    fields = _canonical_fields(row)
    return (
        _parent_hash_from_legacy(row),
        _decimal_text(row.get("amount") or fields.get("amount")),
    )


def _record_key(parent: str, fingerprint: str, ordinal: int) -> str:
    return f"ramp:txn:{parent}:line:{fingerprint}:occ:{ordinal}"


def _incoming_index(value: Any) -> int:
    if isinstance(value, bool):
        raise RampLegacyMigrationError("ramp_legacy_resolution_index_invalid")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise RampLegacyMigrationError(
            "ramp_legacy_resolution_index_invalid"
        ) from exc
    if parsed < 0:
        raise RampLegacyMigrationError(
            "ramp_legacy_resolution_index_invalid"
        )
    return parsed


def _legacy_evidence(row: Mapping[str, Any]) -> dict[str, str]:
    fields = _canonical_fields(row)
    payer = _text(fields.get("payer") or row.get("payer"))
    card_match = re.search(r"(?:^|\D)(\d{4})\s*$", payer)
    user = re.sub(r"\s*-\s*\d{4}\s*$", "", payer).strip()
    return {
        "project": _comparison_text(
            fields.get("desc_project")
            or fields.get("project")
            or row.get("desc_project")
        ),
        "merchant_name": _comparison_text(
            fields.get("payee")
            or fields.get("merchant_name")
            or row.get("payee")
        ),
        "user": _comparison_text(user),
        "card_last_4": card_match.group(1) if card_match else "",
        "memo": _comparison_text(
            fields.get("memo")
            or fields.get("desc_reason")
            or fields.get("desc_details")
        ),
        "cost_code": _comparison_text(
            fields.get("desc_cost_code")
            or fields.get("sw_cost_code")
            or fields.get("cost_code")
        ),
    }


def _incoming_evidence(row: Mapping[str, Any]) -> dict[str, str]:
    fields = _canonical_fields(row)
    return {
        key: _comparison_text(fields.get(key))
        for key in (
            "project",
            "merchant_name",
            "user",
            "card_last_4",
            "memo",
            "cost_code",
        )
    }


def _evidence_score(
    legacy: Mapping[str, Any],
    incoming: Mapping[str, Any],
) -> tuple[int, int]:
    before = _legacy_evidence(legacy)
    after = _incoming_evidence(incoming)
    compared = 0
    matched = 0
    for field in before:
        if not before[field] or not after[field]:
            continue
        compared += 1
        if before[field] == after[field]:
            matched += 1
        elif field in {"project", "merchant_name", "card_last_4"}:
            return (-1, compared)
    return matched, compared


def _manual(row: Mapping[str, Any]) -> bool:
    return bool(row.get("has_manual_overlay")) or bool(
        _text(row.get("manual_overlay_hash"))
    )


def _legacy_ambiguity_id(
    ambiguity: Mapping[str, Any],
    *,
    legacy_by_key: Mapping[str, Mapping[str, Any]],
    incoming_rows: Sequence[Mapping[str, Any]],
) -> str:
    old_keys = sorted(
        _text(value)
        for value in ambiguity.get("existing_record_keys", ())
    )
    incoming_indexes = sorted(
        _incoming_index(value)
        for value in ambiguity.get("incoming_indexes", ())
    )
    bound = {
        "transaction_parent_hash": _text(
            ambiguity.get("transaction_parent_hash")
        ),
        "amount": _text(ambiguity.get("amount")),
        "reason": _text(ambiguity.get("reason")),
        "existing": [
            {
                "record_key": record_key,
                "group": list(_legacy_group(legacy_by_key[record_key])),
                "evidence": _legacy_evidence(legacy_by_key[record_key]),
                "manual_overlay_hash": _text(
                    legacy_by_key[record_key].get("manual_overlay_hash")
                ),
            }
            for record_key in old_keys
        ],
        "incoming": [
            {
                "incoming_index": index,
                "transaction_parent_hash": _text(
                    incoming_rows[index].get("transaction_parent_hash")
                ),
                "canonical_fingerprint": _text(
                    incoming_rows[index].get("canonical_fingerprint")
                ),
                "canonical_content_hash": _text(
                    incoming_rows[index].get("canonical_content_hash")
                ),
            }
            for index in incoming_indexes
        ],
    }
    raw = json.dumps(
        ["ramp.legacy-ambiguity.v1", bound],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def plan_initial_ramp_v2_migration(
    *,
    legacy_rows: Sequence[Mapping[str, Any]],
    incoming_rows: Sequence[Mapping[str, Any]],
    resolutions: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Bind legacy Ramp rows to the first canonical ``other_ramp`` snapshot.

    Incoming order establishes the initial persistent occurrence ordinals.
    A non-manual residual duplicate may be paired deterministically because it
    carries no user state.  A manual row only blocks confirmation when it is
    part of a genuine old/new pairing ambiguity.  A row omitted from the
    complete form is an explicit retirement whose overlay becomes inactive.
    """

    legacy = [dict(row) for row in legacy_rows]
    incoming = [dict(row) for row in incoming_rows]
    for row in legacy:
        if _text(row.get("identity_version")) == RAMP_IDENTITY_VERSION:
            raise RampLegacyMigrationError("ramp_v2_row_in_legacy_migration")
        if not _text(row.get("record_key")):
            raise RampLegacyMigrationError("ramp_legacy_record_key_missing")

    ordinal_by_group: dict[tuple[str, str], int] = defaultdict(int)
    incoming_identity: dict[int, tuple[str, str, int, str]] = {}
    for index, row in enumerate(incoming):
        parent = _text(row.get("transaction_parent_hash"))
        fingerprint = _text(row.get("canonical_fingerprint"))
        if not parent or not fingerprint:
            raise RampLegacyMigrationError("ramp_identity_hash_missing")
        group = (parent, fingerprint)
        ordinal_by_group[group] += 1
        ordinal = ordinal_by_group[group]
        incoming_identity[index] = (
            parent,
            fingerprint,
            ordinal,
            _record_key(parent, fingerprint, ordinal),
        )

    legacy_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    incoming_groups: dict[tuple[str, str], list[tuple[int, dict[str, Any]]]] = defaultdict(
        list
    )
    for row in legacy:
        legacy_groups[_legacy_group(row)].append(row)
    for index, row in enumerate(incoming):
        incoming_groups[_incoming_group(row)].append((index, row))

    mappings: list[dict[str, Any]] = []
    ambiguities: list[dict[str, Any]] = []
    matched_legacy: set[str] = set()
    matched_incoming: set[int] = set()

    for group in sorted(set(legacy_groups) & set(incoming_groups)):
        old_rows = sorted(
            legacy_groups[group],
            key=lambda row: (0 if _manual(row) else 1, _text(row.get("record_key"))),
        )
        new_rows = sorted(incoming_groups[group], key=lambda item: item[0])

        if len(old_rows) == 1 and len(new_rows) == 1:
            old = old_rows[0]
            input_index, new = new_rows[0]
            if _manual(old) and _evidence_score(old, new)[0] < 0:
                ambiguities.append(
                    {
                        "transaction_parent_hash": group[0],
                        "amount": group[1],
                        "reason": (
                            "legacy_manual_singleton_strong_field_conflict"
                        ),
                        "existing_record_keys": [
                            _text(old.get("record_key"))
                        ],
                        "incoming_indexes": [input_index],
                    }
                )
                continue
            old_key = _text(old.get("record_key"))
            matched_legacy.add(old_key)
            matched_incoming.add(input_index)
            mappings.append(
                _migration_mapping(
                    old,
                    input_index=input_index,
                    identity=incoming_identity[input_index],
                    evidence="legacy_link_amount_one_to_one",
                )
            )
            continue

        # Exact, non-conflicting legacy evidence is stronger than list position.
        progress = True
        while progress:
            progress = False
            for old in old_rows:
                old_key = _text(old.get("record_key"))
                if old_key in matched_legacy:
                    continue
                scored = [
                    (_evidence_score(old, new), index)
                    for index, new in new_rows
                    if index not in matched_incoming
                ]
                viable = [
                    (score, index)
                    for score, index in scored
                    if score[0] > 0 and score[0] == score[1]
                ]
                if not viable:
                    continue
                best_score = max(score for score, _index in viable)
                best = [index for score, index in viable if score == best_score]
                if len(best) != 1:
                    continue
                input_index = best[0]
                matched_legacy.add(old_key)
                matched_incoming.add(input_index)
                mappings.append(
                    _migration_mapping(
                        old,
                        input_index=input_index,
                        identity=incoming_identity[input_index],
                        evidence="exact_legacy_fields",
                    )
                )
                progress = True

        residual_old = [
            row
            for row in old_rows
            if _text(row.get("record_key")) not in matched_legacy
        ]
        residual_new = [
            item for item in new_rows if item[0] not in matched_incoming
        ]
        if residual_old and residual_new:
            if any(_manual(row) for row in residual_old):
                ambiguities.append(
                    {
                        "transaction_parent_hash": group[0],
                        "amount": group[1],
                        "reason": "legacy_manual_duplicate_ambiguous",
                        "existing_record_keys": [
                            _text(row.get("record_key")) for row in residual_old
                        ],
                        "incoming_indexes": [index for index, _row in residual_new],
                    }
                )
                continue
            for old, (input_index, _new) in zip(
                residual_old,
                residual_new,
                strict=False,
            ):
                old_key = _text(old.get("record_key"))
                matched_legacy.add(old_key)
                matched_incoming.add(input_index)
                mappings.append(
                    _migration_mapping(
                        old,
                        input_index=input_index,
                        identity=incoming_identity[input_index],
                        evidence="non_manual_multiset_ordinal",
                    )
                )

    legacy_by_key = {
        _text(row.get("record_key")): row for row in legacy
    }
    for ambiguity in ambiguities:
        ambiguity["legacy_record_keys"] = list(
            ambiguity["existing_record_keys"]
        )
        ambiguity["ambiguity_id"] = _legacy_ambiguity_id(
            ambiguity,
            legacy_by_key=legacy_by_key,
            incoming_rows=incoming,
        )

    (
        resolved_mappings,
        resolved_new_rows,
        resolved_retired,
        ambiguities,
        resolved_ambiguities,
        consumed_legacy,
        consumed_incoming,
    ) = _apply_legacy_resolutions(
        ambiguities=ambiguities,
        resolutions=resolutions,
        legacy_by_key=legacy_by_key,
        incoming_rows=incoming,
        incoming_identity=incoming_identity,
    )
    mappings.extend(resolved_mappings)
    matched_legacy.update(consumed_legacy)
    matched_incoming.update(consumed_incoming)

    unmatched_legacy = [
        row
        for row in legacy
        if _text(row.get("record_key")) not in matched_legacy
    ]
    blocked_legacy_keys = {
        _text(record_key)
        for ambiguity in ambiguities
        for record_key in ambiguity.get("existing_record_keys", ())
    }
    retired = resolved_retired + [
        {
            "kind": "retire_legacy",
            "legacy_record_key": _text(row.get("record_key")),
            "manual_overlay_hash": _text(row.get("manual_overlay_hash")),
            "manual_overlay_becomes_inactive": _manual(row),
        }
        for row in unmatched_legacy
        if _text(row.get("record_key")) not in blocked_legacy_keys
    ]
    new_rows = resolved_new_rows + [
        {
            "kind": "new",
            "input_index": index,
            "record_key": incoming_identity[index][3],
            "occurrence_ordinal": incoming_identity[index][2],
        }
        for index in range(len(incoming))
        if index not in matched_incoming
    ]
    return {
        "identity_version": RAMP_IDENTITY_VERSION,
        "confirm_allowed": not ambiguities,
        "migrated_count": len(mappings),
        "new_count": len(new_rows),
        "retire_count": len(retired),
        "ambiguous_count": len(ambiguities),
        "mappings": sorted(mappings, key=lambda item: item["input_index"]),
        "new_rows": new_rows,
        "retired_legacy_rows": retired,
        "ambiguous_matches": ambiguities,
        "resolved_ambiguities": resolved_ambiguities,
    }


def _apply_legacy_resolutions(
    *,
    ambiguities: Sequence[Mapping[str, Any]],
    resolutions: Sequence[Mapping[str, Any]],
    legacy_by_key: Mapping[str, Mapping[str, Any]],
    incoming_rows: Sequence[Mapping[str, Any]],
    incoming_identity: Mapping[int, tuple[str, str, int, str]],
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    set[str],
    set[int],
]:
    by_id: dict[str, Mapping[str, Any]] = {}
    for raw in resolutions:
        resolution = dict(raw)
        ambiguity_id = _text(resolution.get("ambiguity_id"))
        if not ambiguity_id or ambiguity_id in by_id:
            raise RampLegacyMigrationError(
                "ramp_legacy_resolution_identity_invalid"
            )
        by_id[ambiguity_id] = resolution
    known_ids = {
        _text(ambiguity.get("ambiguity_id"))
        for ambiguity in ambiguities
    }
    if set(by_id) - known_ids:
        raise RampLegacyMigrationError("ramp_legacy_resolution_stale")

    mappings: list[dict[str, Any]] = []
    new_rows: list[dict[str, Any]] = []
    retired: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    resolved: list[dict[str, Any]] = []
    consumed_legacy: set[str] = set()
    consumed_incoming: set[int] = set()
    for raw_ambiguity in ambiguities:
        ambiguity = dict(raw_ambiguity)
        ambiguity_id = _text(ambiguity.get("ambiguity_id"))
        resolution = by_id.get(ambiguity_id)
        if resolution is None:
            unresolved.append(ambiguity)
            continue

        allowed_legacy = {
            _text(value)
            for value in ambiguity.get("existing_record_keys", ())
        }
        allowed_incoming = {
            _incoming_index(value)
            for value in ambiguity.get("incoming_indexes", ())
        }
        raw_pairs = resolution.get("pairs")
        raw_pairs = (
            raw_pairs
            if isinstance(raw_pairs, Sequence)
            and not isinstance(raw_pairs, (str, bytes))
            else ()
        )
        pairs: list[tuple[str, int]] = []
        for raw_pair in raw_pairs:
            if not isinstance(raw_pair, Mapping):
                raise RampLegacyMigrationError(
                    "ramp_legacy_resolution_pair_invalid"
                )
            pairs.append(
                (
                    _text(raw_pair.get("existing_record_key")),
                    _incoming_index(raw_pair.get("incoming_index")),
                )
            )
        raw_as_new = resolution.get("as_new_incoming_indexes", ())
        raw_as_new = (
            raw_as_new
            if isinstance(raw_as_new, Sequence)
            and not isinstance(raw_as_new, (str, bytes))
            else ()
        )
        as_new_values = [_incoming_index(value) for value in raw_as_new]
        raw_retire = resolution.get("retire_existing_record_keys", ())
        raw_retire = (
            raw_retire
            if isinstance(raw_retire, Sequence)
            and not isinstance(raw_retire, (str, bytes))
            else ()
        )
        retire_values = [_text(value) for value in raw_retire]
        paired_legacy = [record_key for record_key, _index in pairs]
        paired_incoming = [index for _record_key, index in pairs]
        if (
            any(record_key not in allowed_legacy for record_key in paired_legacy)
            or any(index not in allowed_incoming for index in paired_incoming)
            or any(index not in allowed_incoming for index in as_new_values)
            or any(record_key not in allowed_legacy for record_key in retire_values)
        ):
            raise RampLegacyMigrationError(
                "ramp_legacy_resolution_cross_group"
            )
        if (
            len(set(paired_legacy)) != len(paired_legacy)
            or len(set(paired_incoming)) != len(paired_incoming)
            or len(set(as_new_values)) != len(as_new_values)
            or len(set(retire_values)) != len(retire_values)
            or set(paired_legacy) & set(retire_values)
            or set(paired_incoming) & set(as_new_values)
            or set(paired_legacy) & consumed_legacy
            or set(retire_values) & consumed_legacy
            or set(paired_incoming) & consumed_incoming
            or set(as_new_values) & consumed_incoming
        ):
            raise RampLegacyMigrationError(
                "ramp_legacy_resolution_duplicate_use"
            )
        if (
            set(paired_legacy) | set(retire_values) != allowed_legacy
            or set(paired_incoming) | set(as_new_values)
            != allowed_incoming
        ):
            raise RampLegacyMigrationError(
                "ramp_legacy_resolution_incomplete"
            )

        for legacy_record_key, input_index in pairs:
            legacy_row = legacy_by_key.get(legacy_record_key)
            if (
                legacy_row is None
                or input_index not in incoming_identity
            ):
                raise RampLegacyMigrationError(
                    "ramp_legacy_resolution_stale"
                )
            if (
                _legacy_group(legacy_row)[0]
                != _incoming_group(incoming_rows[input_index])[0]
            ):
                raise RampLegacyMigrationError(
                    "ramp_legacy_resolution_cross_parent"
                )
            mapping = _migration_mapping(
                legacy_row,
                input_index=input_index,
                identity=incoming_identity[input_index],
                evidence="explicit_legacy_resolution",
            )
            mapping["resolved_ambiguity_id"] = ambiguity_id
            mappings.append(mapping)
        for input_index in sorted(as_new_values):
            identity = incoming_identity.get(input_index)
            if identity is None:
                raise RampLegacyMigrationError(
                    "ramp_legacy_resolution_stale"
                )
            new_rows.append(
                {
                    "kind": "new",
                    "input_index": input_index,
                    "record_key": identity[3],
                    "occurrence_ordinal": identity[2],
                    "resolved_ambiguity_id": ambiguity_id,
                }
            )
        for legacy_record_key in sorted(retire_values):
            legacy_row = legacy_by_key.get(legacy_record_key)
            if legacy_row is None:
                raise RampLegacyMigrationError(
                    "ramp_legacy_resolution_stale"
                )
            retired.append(
                {
                    "kind": "retire_legacy",
                    "legacy_record_key": legacy_record_key,
                    "manual_overlay_hash": _text(
                        legacy_row.get("manual_overlay_hash")
                    ),
                    "manual_overlay_becomes_inactive": _manual(
                        legacy_row
                    ),
                    "resolved_ambiguity_id": ambiguity_id,
                }
            )
        consumed_legacy.update(paired_legacy)
        consumed_legacy.update(retire_values)
        consumed_incoming.update(paired_incoming)
        consumed_incoming.update(as_new_values)
        resolved.append(
            {
                "ambiguity_id": ambiguity_id,
                "pairs": [
                    {
                        "existing_record_key": record_key,
                        "incoming_index": input_index,
                    }
                    for record_key, input_index in pairs
                ],
                "as_new_incoming_indexes": sorted(as_new_values),
                "retire_existing_record_keys": sorted(retire_values),
            }
        )
    return (
        mappings,
        new_rows,
        retired,
        unresolved,
        resolved,
        consumed_legacy,
        consumed_incoming,
    )


def _migration_mapping(
    legacy: Mapping[str, Any],
    *,
    input_index: int,
    identity: tuple[str, str, int, str],
    evidence: str,
) -> dict[str, Any]:
    parent, fingerprint, ordinal, record_key = identity
    return {
        "kind": "migrate_legacy",
        "legacy_record_key": _text(legacy.get("record_key")),
        "input_index": input_index,
        "record_key": record_key,
        "transaction_parent_hash": parent,
        "canonical_fingerprint": fingerprint,
        "occurrence_ordinal": ordinal,
        "manual_overlay_hash": _text(legacy.get("manual_overlay_hash")),
        "has_manual_overlay": _manual(legacy),
        "evidence": evidence,
    }
