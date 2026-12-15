"""Pure Ramp complete-form reconciliation and manual amount rebasing.

The parser owns canonicalization and hashes.  This module owns no I/O and
never trusts a client-supplied record key: it plans how one selected form
relates to the persisted, unioned Ramp collection.  PostgreSQL confirm code
must recompute this plan while holding the Ramp collection revision lock.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Any

from .source_identity import RAMP_FORM_KEYS, RAMP_IDENTITY_VERSION

_CENT = Decimal("0.01")
_SUMMARY_FIELDS = (
    "transaction_date",
    "project",
    "merchant_name",
    "user",
    "card_last_4",
    "memo",
    "category",
    "cost_code_id",
    "cost_code",
)


class RampReconciliationError(ValueError):
    """Raised when persisted or incoming Ramp identity material is invalid."""


def _text(value: Any) -> str:
    return str(value or "").strip()


def _decimal(value: Any, *, field: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RampReconciliationError(f"{field}_invalid") from exc
    if not parsed.is_finite():
        raise RampReconciliationError(f"{field}_invalid")
    return parsed


def _ordinal(value: Any) -> int:
    if isinstance(value, bool):
        raise RampReconciliationError("occurrence_ordinal_invalid")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise RampReconciliationError("occurrence_ordinal_invalid") from exc
    if parsed < 1:
        raise RampReconciliationError("occurrence_ordinal_invalid")
    return parsed


def _incoming_index(value: Any) -> int:
    if isinstance(value, bool):
        raise RampReconciliationError("ramp_resolution_index_invalid")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise RampReconciliationError("ramp_resolution_index_invalid") from exc
    if parsed < 0:
        raise RampReconciliationError("ramp_resolution_index_invalid")
    return parsed


def _identity_group(row: Mapping[str, Any]) -> tuple[str, str]:
    parent = _text(row.get("transaction_parent_hash"))
    fingerprint = _text(row.get("canonical_fingerprint"))
    if not parent or not fingerprint:
        raise RampReconciliationError("ramp_identity_hash_missing")
    return parent, fingerprint


def _content_group(row: Mapping[str, Any]) -> tuple[str, str, str]:
    parent, fingerprint = _identity_group(row)
    content_hash = _text(row.get("canonical_content_hash"))
    if not content_hash:
        raise RampReconciliationError("canonical_content_hash_missing")
    return parent, fingerprint, content_hash


def _record_key(parent: str, fingerprint: str, ordinal: int) -> str:
    return f"ramp:txn:{parent}:line:{fingerprint}:occ:{ordinal}"


def _multiset_hash(*, namespace: str, values: Sequence[str]) -> str:
    payload = json.dumps(
        [namespace, sorted(values)],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _canonical_hash(*, namespace: str, value: Any) -> str:
    payload = json.dumps(
        [namespace, value],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _ambiguity_id(payload: Mapping[str, Any]) -> str:
    bound = {
        "transaction_parent_hash": _text(payload.get("transaction_parent_hash")),
        "canonical_fingerprint": _text(payload.get("canonical_fingerprint")),
        "reason": _text(payload.get("reason")),
        "existing_record_keys": sorted(
            _text(value) for value in payload.get("existing_record_keys", ())
        ),
        "incoming_indexes": sorted(
            _incoming_index(value) for value in payload.get("incoming_indexes", ())
        ),
        "existing_state_hashes": sorted(
            _text(value) for value in payload.get("existing_state_hashes", ())
        ),
        "incoming_state_hashes": sorted(
            _text(value) for value in payload.get("incoming_state_hashes", ())
        ),
        "forbidden_pairs": sorted(
            (
                _text(item.get("existing_record_key")),
                _incoming_index(item.get("incoming_index")),
                _text(item.get("reason")),
            )
            for item in payload.get("forbidden_pairs", ())
            if isinstance(item, Mapping)
        ),
    }
    raw = json.dumps(
        ["ramp.ambiguity.v1", bound],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _preservation_rank(row: Mapping[str, Any]) -> tuple[int, int, str]:
    return (
        0 if bool(row.get("has_manual_overlay")) else 1,
        _ordinal(row.get("occurrence_ordinal")),
        _text(row.get("record_key")),
    )


def _canonical_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    value = row.get("canonical_fields")
    if not isinstance(value, Mapping):
        raise RampReconciliationError("canonical_fields_invalid")
    return {str(key): child for key, child in value.items()}


def _changed_fields(
    existing: Mapping[str, Any],
    incoming: Mapping[str, Any],
) -> tuple[str, ...]:
    before = _canonical_fields(existing)
    after = _canonical_fields(incoming)
    return tuple(
        key
        for key in sorted(set(before) | set(after))
        if before.get(key) != after.get(key)
    ) + (("ramp_evidence",) if _extra_inputs(existing) != _extra_inputs(incoming) else ())


def _extra_inputs(row):
    from costflow.integrations.ramp_line_evidence import ramp_inputs

    return ramp_inputs(row)


def _economic_line(row):
    """Compare occurrences inside one receipt and fingerprint, never across them."""
    fields = _canonical_fields(row)
    fields.pop("assignee", None)
    return (*_identity_group(row), _decimal(row.get("amount"), field="amount"),
            json.dumps(fields, sort_keys=True, default=str), _extra_inputs(row))


def _expanded_receipts(existing, incoming):
    """Identify replacement by an itemized statement, not a correction to one amount."""
    prior, current = defaultdict(list), defaultdict(list)
    for old in existing:
        if not old.get("is_deleted"):
            prior[_identity_group(old)[0]].append(old)
    for new in incoming:
        current[_identity_group(new)[0]].append(new)
    for parent, rows in current.items():
        if len(prior[parent]) != 1 or len(rows) < 2:
            continue
        old = prior[parent][0]
        if not _has_manual_amount_tree(old):
            continue
        amount = _decimal(old.get("amount"), field="amount")
        parts = [_decimal(r.get("amount"), field="amount") for r in rows]
        if (all(amount * part > 0 for part in parts) and sum(parts) == amount
                and len({_identity_group(r) for r in rows}) > 1):
            yield _text(old["record_key"])


def _manual_leaves(row: Mapping[str, Any]) -> list[dict[str, Any]]:
    direct = row.get("manual_leaves")
    if isinstance(direct, Sequence) and not isinstance(
        direct, (str, bytes, bytearray)
    ):
        return [dict(item) for item in direct if isinstance(item, Mapping)]
    manual_rows = row.get("manual_rows")
    if not isinstance(manual_rows, Sequence) or isinstance(
        manual_rows, (str, bytes, bytearray)
    ):
        return []
    rows = [dict(item) for item in manual_rows if isinstance(item, Mapping)]
    parent_ids = {
        _text(item.get("parent_row_id"))
        for item in rows
        if _text(item.get("parent_row_id"))
    }
    return [
        {
            "row_id": _text(item.get("row_id")),
            "sort_order": int(item.get("sort_order") or 0),
            "amount": item.get("split_amount"),
        }
        for item in rows
        if _text(item.get("row_id")) not in parent_ids
    ]


def _has_manual_amount_tree(row: Mapping[str, Any]) -> bool:
    if "has_manual_amount_tree" in row:
        return bool(row.get("has_manual_amount_tree"))
    return bool(_manual_leaves(row))


def _row_state_hash(row: Mapping[str, Any], *, incoming_index: int | None) -> str:
    return _canonical_hash(
        namespace="ramp.row-state.v1",
        value={
            "incoming_index": incoming_index,
            "record_key": _text(row.get("record_key")),
            "source_form_key": _text(row.get("source_form_key")),
            "transaction_parent_hash": _text(
                row.get("transaction_parent_hash")
            ),
            "canonical_fingerprint": _text(row.get("canonical_fingerprint")),
            "occurrence_ordinal": row.get("occurrence_ordinal"),
            "canonical_content_hash": _text(
                row.get("canonical_content_hash")
            ),
            "raw_row_hash": _text(row.get("raw_row_hash")),
            "amount": format(_decimal(row.get("amount"), field="amount"), "f"),
            "canonical_fields": _canonical_fields(row),
            "is_deleted": bool(row.get("is_deleted")),
            "has_manual_amount_tree": _has_manual_amount_tree(row),
            "manual_overlay_hash": _text(row.get("manual_overlay_hash")),
        },
    )


def _row_summary(
    row: Mapping[str, Any],
    *,
    incoming_index: int | None,
) -> dict[str, Any]:
    fields = _canonical_fields(row)
    result: dict[str, Any] = {
        "amount": format(_decimal(row.get("amount"), field="amount"), "f"),
    }
    if incoming_index is None:
        result["record_key"] = _text(row.get("record_key"))
    else:
        result["incoming_index"] = incoming_index
    for field in _SUMMARY_FIELDS:
        value = fields.get(field)
        if value not in (None, ""):
            result[field] = value
    return result


def _manual_pair_forbidden_reason(
    old: Mapping[str, Any],
    new: Mapping[str, Any],
) -> str:
    if not _has_manual_amount_tree(old):
        return ""
    fields = _changed_fields(old, new)
    amount_changed = "amount" in fields or _decimal(
        old.get("amount"), field="old_amount"
    ) != _decimal(new.get("amount"), field="new_amount")
    if not amount_changed:
        return ""
    if any(field != "amount" for field in fields):
        return "manual_amount_tree_non_amount_change"
    try:
        scale_manual_leaf_amounts(
            old_amount=old.get("amount"),
            new_amount=new.get("amount"),
            leaves=_manual_leaves(old),
        )
    except RampReconciliationError as exc:
        return str(exc)
    return ""


def _manual_pair_forbidden(
    old: Mapping[str, Any],
    new: Mapping[str, Any],
) -> bool:
    return bool(_manual_pair_forbidden_reason(old, new))


def _build_ambiguity(
    *,
    group: tuple[str, str],
    reason: str,
    old_rows: Sequence[Mapping[str, Any]],
    new_rows: Sequence[tuple[int, Mapping[str, Any]]],
    changed_fields: Sequence[str] = (),
) -> dict[str, Any]:
    forbidden_pairs: list[dict[str, Any]] = []
    for old in old_rows:
        for input_index, new in new_rows:
            forbidden_reason = _manual_pair_forbidden_reason(old, new)
            if forbidden_reason:
                forbidden_pairs.append(
                    {
                        "existing_record_key": _text(
                            old.get("record_key")
                        ),
                        "incoming_index": input_index,
                        "reason": forbidden_reason,
                    }
                )
    pair_count = len(old_rows) * len(new_rows)
    ambiguity: dict[str, Any] = {
        "transaction_parent_hash": group[0],
        "canonical_fingerprint": group[1],
        "reason": reason,
        "existing_record_keys": [
            _text(row.get("record_key")) for row in old_rows
        ],
        "incoming_indexes": [index for index, _row in new_rows],
        "existing_state_hashes": [
            _row_state_hash(row, incoming_index=None) for row in old_rows
        ],
        "incoming_state_hashes": [
            _row_state_hash(row, incoming_index=index)
            for index, row in new_rows
        ],
        "existing_summaries": [
            _row_summary(row, incoming_index=None) for row in old_rows
        ],
        "incoming_summaries": [
            _row_summary(row, incoming_index=index)
            for index, row in new_rows
        ],
        "forbidden_pairs": forbidden_pairs,
        "pair_allowed": len(forbidden_pairs) < pair_count,
    }
    if changed_fields:
        ambiguity["changed_fields"] = list(changed_fields)
    ambiguity["ambiguity_id"] = _ambiguity_id(ambiguity)
    return ambiguity


def bind_ramp_reconciliation_plan(
    *,
    plan: Mapping[str, Any],
    source_revision: int,
) -> dict[str, Any]:
    """Bind a deterministic plan to the locked source/manual authority state."""

    revision = int(source_revision)
    if revision < 0:
        raise RampReconciliationError("source_revision_invalid")
    result = dict(plan)
    actions = [
        dict(item)
        for item in result.get("actions", ())
        if isinstance(item, Mapping)
    ]
    ambiguities = [
        dict(item)
        for item in result.get("ambiguous_matches", ())
        if isinstance(item, Mapping)
    ]
    affected_record_keys = sorted(
        {
            _text(
                action.get("record_key")
                or action.get("legacy_record_key")
            )
            for action in actions
            if _text(
                action.get("record_key")
                or action.get("legacy_record_key")
            )
        }
        | {
            _text(record_key)
            for ambiguity in ambiguities
            for record_key in (
                list(ambiguity.get("existing_record_keys") or ())
                + list(ambiguity.get("legacy_record_keys") or ())
            )
            if _text(record_key)
        }
    )
    manual_overlay_hashes = sorted(
        {
            _text(item.get("manual_overlay_hash"))
            for item in (
                actions
                + [
                    dict(impact)
                    for impact in result.get("manual_overlay_impacts", ())
                    if isinstance(impact, Mapping)
                ]
            )
            if _text(item.get("manual_overlay_hash"))
        }
    )
    binding = {
        "identity_version": _text(result.get("identity_version")),
        "form_key": _text(result.get("form_key")),
        "source_revision": revision,
        "input_row_count": int(result.get("input_row_count") or 0),
        "confirm_allowed": bool(result.get("confirm_allowed")),
        "business_changed": bool(result.get("business_changed")),
        "counts": dict(result.get("counts") or {}),
        "raw_multiset_hash": _text(result.get("raw_multiset_hash")),
        "canonical_multiset_hash": _text(
            result.get("canonical_multiset_hash")
        ),
        "existing_state_hashes": sorted(
            _text(value)
            for value in result.get("existing_state_hashes", ())
        ),
        "incoming_state_hashes": sorted(
            _text(value)
            for value in result.get("incoming_state_hashes", ())
        ),
        "affected_record_keys": affected_record_keys,
        "manual_overlay_hashes": manual_overlay_hashes,
        "actions": actions,
        "ambiguous_matches": ambiguities,
        "resolved_ambiguities": list(
            result.get("resolved_ambiguities") or ()
        ),
    }
    result.update(
        {
            "source_revision": revision,
            "affected_record_keys": affected_record_keys,
            "manual_overlay_hashes": manual_overlay_hashes,
            "reconciliation_plan_hash": _canonical_hash(
                namespace="ramp.reconciliation-plan.v1",
                value=binding,
            ),
        }
    )
    return result


def verify_ramp_reconciliation_plan(
    *,
    expected_plan_hash: str,
    plan: Mapping[str, Any],
    source_revision: int,
) -> dict[str, Any]:
    """Return the bound plan only when it is the exact durable preview plan."""

    expected = _text(expected_plan_hash).lower()
    bound = bind_ramp_reconciliation_plan(
        plan=plan,
        source_revision=source_revision,
    )
    actual = _text(bound.get("reconciliation_plan_hash")).lower()
    if (
        len(expected) != 64
        or any(character not in "0123456789abcdef" for character in expected)
        or not secrets.compare_digest(expected, actual)
    ):
        raise RampReconciliationError("ramp_reconciliation_stale_preview")
    return bound


def build_ramp_authoritative_readback(
    *,
    before_rows: Sequence[Mapping[str, Any]],
    after_rows: Sequence[Mapping[str, Any]],
    actions: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Build and validate the post-confirm Ramp authority receipt."""

    before_by_key = {
        _text(row.get("record_key")): dict(row)
        for row in before_rows
        if _text(row.get("record_key"))
    }
    after_by_key = {
        _text(row.get("record_key")): dict(row)
        for row in after_rows
        if _text(row.get("record_key"))
    }
    action_by_key: dict[str, dict[str, Any]] = {}
    for raw in actions:
        action = dict(raw)
        record_key = _text(
            action.get("record_key") or action.get("legacy_record_key")
        )
        if record_key:
            action_by_key[record_key] = action

    active_rows = [
        row for row in after_by_key.values() if not bool(row.get("is_deleted"))
    ]
    retired_rows = [
        row for row in after_by_key.values() if bool(row.get("is_deleted"))
    ]
    form_active_counts = Counter(
        _text(row.get("source_form_key"))
        for row in active_rows
        if _text(row.get("source_form_key"))
    )
    active_identity = sorted(
        (
            _text(row.get("record_key")),
            _text(row.get("canonical_content_hash")),
        )
        for row in active_rows
    )

    affected_rows: list[dict[str, Any]] = []
    for record_key in sorted(action_by_key):
        action = action_by_key[record_key]
        kind = _text(action.get("kind"))
        after = after_by_key.get(record_key)
        if after is None:
            if kind == "migrate_legacy":
                continue
            raise RampReconciliationError(
                "ramp_authoritative_readback_missing"
            )
        before = before_by_key.get(record_key, {})
        before_overlay_hash = _text(before.get("manual_overlay_hash"))
        after_overlay_hash = _text(after.get("manual_overlay_hash"))
        retired = bool(after.get("is_deleted"))
        manual_overlay_state = (
            "inactive_due_to_source_retirement"
            if retired and after_overlay_hash
            else ("active" if after_overlay_hash else "none")
        )
        overlay_preserved: bool | None = None
        if kind in {"retire", "retire_legacy"} and before_overlay_hash:
            overlay_preserved = (
                after_overlay_hash == before_overlay_hash
                and bool(after.get("has_manual_overlay"))
            )
            if not overlay_preserved:
                raise RampReconciliationError(
                    "ramp_retirement_overlay_drift"
                )
        affected_rows.append(
            {
                "record_key": record_key,
                "source_form_key": _text(after.get("source_form_key")),
                "identity_version": _text(after.get("identity_version")),
                "occurrence_ordinal": int(
                    after.get("occurrence_ordinal") or 0
                ),
                "canonical_content_hash": _text(
                    after.get("canonical_content_hash")
                ),
                "raw_row_hash": _text(after.get("raw_row_hash")),
                "is_deleted": retired,
                "retirement_reason": _text(
                    after.get("retirement_reason")
                ),
                "manual_overlay_hash": after_overlay_hash,
                "manual_overlay_state": manual_overlay_state,
                "manual_leaf_count": len(_manual_leaves(after)),
                "overlay_preserved": overlay_preserved,
            }
        )
    return {
        "collection_active_count": len(active_rows),
        "collection_retired_count": len(retired_rows),
        "form_active_counts": dict(sorted(form_active_counts.items())),
        "collection_snapshot_hash": _canonical_hash(
            namespace="ramp.authoritative-snapshot.v1",
            value=active_identity,
        ),
        "affected_rows": affected_rows,
    }


def plan_ramp_reconciliation(
    *,
    existing_rows: Sequence[Mapping[str, Any]],
    incoming_rows: Sequence[Mapping[str, Any]],
    form_key: str,
    resolutions: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Plan one complete-form upload against the global persisted Ramp history.

    Exact matching is restricted to the selected form's provenance.  New
    occurrence ordinals are allocated above the historical maximum across both
    forms, including tombstones.  Exact duplicate reduction keeps rows with
    manual overlays first, then the lowest persistent ordinal.
    """

    selected_form = _text(form_key)
    if selected_form not in RAMP_FORM_KEYS:
        raise RampReconciliationError("ramp_form_key_invalid")
    existing = [dict(row) for row in existing_rows]
    incoming = [dict(row) for row in incoming_rows]
    for row in existing:
        row_form = _text(row.get("source_form_key"))
        if row_form not in RAMP_FORM_KEYS:
            raise RampReconciliationError("persisted_ramp_form_key_invalid")
        _content_group(row)
        _ordinal(row.get("occurrence_ordinal"))
        if not _text(row.get("record_key")):
            raise RampReconciliationError("persisted_record_key_missing")
    for row in incoming:
        _content_group(row)
        _canonical_fields(row)

    historical_max: dict[tuple[str, str], int] = defaultdict(int)
    for row in existing:
        group = _identity_group(row)
        historical_max[group] = max(
            historical_max[group],
            _ordinal(row.get("occurrence_ordinal")),
        )

    scoped_existing = [
        row for row in existing if _text(row.get("source_form_key")) == selected_form
    ]
    existing_exact = defaultdict(list)
    incoming_exact = defaultdict(list)
    expanded = set(_expanded_receipts(scoped_existing, incoming))
    for row in scoped_existing:
        existing_exact[(_content_group(row), _extra_inputs(row))].append(row)
    for index, row in enumerate(incoming):
        incoming_exact[(_content_group(row), _extra_inputs(row))].append((index, row))

    matched_existing: set[str] = set()
    matched_incoming: set[int] = set()
    actions: list[dict[str, Any]] = []
    counts = {
        "exact_existing": 0,
        "new": 0,
        "amount_only_change": 0,
        "content_change": 0,
        "retire": 0,
        "reactivate": 0,
        "ambiguous": 0,
    }

    exact_keys = sorted(
        set(existing_exact) & set(incoming_exact),
        key=lambda key: min(index for index, _row in incoming_exact[key]),
    )
    for key in exact_keys:
        persisted = sorted(existing_exact[key], key=_preservation_rank)
        candidates = sorted(incoming_exact[key], key=lambda item: item[0])
        for old, (input_index, new) in zip(persisted, candidates, strict=False):
            record_key = _text(old.get("record_key"))
            matched_existing.add(record_key)
            matched_incoming.add(input_index)
            deleted = bool(old.get("is_deleted"))
            kind = "reactivate" if deleted else "exact_existing"
            counts[kind] += 1
            actions.append(
                {
                    "kind": kind,
                    "input_index": input_index,
                    "record_key": record_key,
                    "occurrence_ordinal": _ordinal(old.get("occurrence_ordinal")),
                    "raw_audit_changed": _text(old.get("raw_row_hash"))
                    != _text(new.get("raw_row_hash")),
                    "manual_overlay_hash": _text(old.get("manual_overlay_hash")),
                }
            )

    # Full-content matches win. Pair the remaining equal economic occurrences
    # one-to-one before deciding if a duplicate has an ambiguous amount change.
    same = defaultdict(list)
    for row in sorted(scoped_existing, key=_preservation_rank):
        if not row.get("is_deleted") and row["record_key"] not in matched_existing:
            same[_economic_line(row)].append(row)
    for index, row in enumerate(incoming):
        if index in matched_incoming:
            continue
        candidates = same.get(_economic_line(row))
        if not candidates or _changed_fields(candidates[0], row) != ("assignee",):
            continue
        old = candidates.pop(0)
        matched_existing.add(old["record_key"])
        matched_incoming.add(index)
        counts["exact_existing"] += 1
        actions.append(dict(kind="exact_existing", input_index=index, record_key=old["record_key"],
                            occurrence_ordinal=_ordinal(old["occurrence_ordinal"]), raw_audit_changed=True,
                            manual_overlay_hash=_text(old.get("manual_overlay_hash"))))

    remaining_existing: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    remaining_incoming: dict[tuple[str, str], list[tuple[int, dict[str, Any]]]] = defaultdict(
        list
    )
    for row in scoped_existing:
        if row["record_key"] in expanded:
            # The old tree remains attached to its historical source. No new
            # child can inherit the entire old amount or all of its overrides.
            counts["retire"] += 1
            actions.append(dict(kind="retire", record_key=row["record_key"],
                                occurrence_ordinal=_ordinal(row["occurrence_ordinal"]),
                                manual_overlay_becomes_inactive=True,
                                manual_overlay_hash=_text(row.get("manual_overlay_hash"))))
            continue
        if _text(row.get("record_key")) not in matched_existing:
            remaining_existing[_identity_group(row)].append(row)
    for index, row in enumerate(incoming):
        if index not in matched_incoming:
            remaining_incoming[_identity_group(row)].append((index, row))

    ambiguous: list[dict[str, Any]] = []
    for group in sorted(set(remaining_existing) | set(remaining_incoming)):
        old_rows = sorted(remaining_existing.get(group, ()), key=_preservation_rank)
        new_rows = sorted(
            remaining_incoming.get(group, ()),
            key=lambda item: (
                _text(item[1].get("canonical_content_hash")),
                _text(item[1].get("raw_row_hash")),
                item[0],
            ),
        )
        if old_rows and new_rows:
            if len(old_rows) != 1 or len(new_rows) != 1:
                counts["ambiguous"] += 1
                ambiguous.append(
                    _build_ambiguity(
                        group=group,
                        reason="duplicate_content_change",
                        old_rows=old_rows,
                        new_rows=new_rows,
                    )
                )
                continue
            old = old_rows[0]
            input_index, new = new_rows[0]
            fields = _changed_fields(old, new)
            amount_changed = "amount" in fields or _decimal(
                old.get("amount"), field="old_amount"
            ) != _decimal(new.get("amount"), field="new_amount")
            non_amount_fields = tuple(field for field in fields if field not in {"amount", "assignee"})
            if (
                _has_manual_amount_tree(old)
                and amount_changed
                and non_amount_fields
            ):
                counts["ambiguous"] += 1
                ambiguous.append(
                    _build_ambiguity(
                        group=group,
                        reason="manual_overlay_non_amount_change",
                        old_rows=[old],
                        new_rows=[(input_index, new)],
                        changed_fields=fields,
                    )
                )
                continue
            amount_only = amount_changed and not non_amount_fields
            kind = "amount_only_change" if amount_only else "content_change"
            manual_rebase_required = _has_manual_amount_tree(old) and amount_only
            manual_rebase_plan: dict[str, Any] | None = None
            if manual_rebase_required:
                try:
                    manual_rebase_plan = scale_manual_leaf_amounts(
                        old_amount=old.get("amount"),
                        new_amount=new.get("amount"),
                        leaves=_manual_leaves(old),
                    )
                except RampReconciliationError as exc:
                    counts["ambiguous"] += 1
                    ambiguous.append(
                        _build_ambiguity(
                            group=group,
                            reason=str(exc),
                            old_rows=[old],
                            new_rows=[(input_index, new)],
                            changed_fields=fields,
                        )
                    )
                    continue
            counts[kind] += 1
            if bool(old.get("is_deleted")):
                counts["reactivate"] += 1
            action = {
                "kind": kind,
                "input_index": input_index,
                "record_key": _text(old.get("record_key")),
                "occurrence_ordinal": _ordinal(old.get("occurrence_ordinal")),
                "changed_fields": list(fields),
                "reactivate": bool(old.get("is_deleted")),
                "manual_rebase_required": manual_rebase_required,
                "manual_overlay_hash": _text(old.get("manual_overlay_hash")),
            }
            if manual_rebase_plan is not None:
                action["manual_rebase_plan"] = manual_rebase_plan
            actions.append(action)
            continue
        if new_rows:
            for input_index, _row in new_rows:
                historical_max[group] += 1
                ordinal = historical_max[group]
                actions.append(
                    {
                        "kind": "new",
                        "input_index": input_index,
                        "record_key": _record_key(group[0], group[1], ordinal),
                        "occurrence_ordinal": ordinal,
                    }
                )
                counts["new"] += 1
            continue
        for row in old_rows:
            if bool(row.get("is_deleted")):
                continue
            actions.append(
                {
                    "kind": "retire",
                    "record_key": _text(row.get("record_key")),
                    "occurrence_ordinal": _ordinal(row.get("occurrence_ordinal")),
                    "manual_overlay_becomes_inactive": bool(row.get("has_manual_overlay")),
                    "manual_overlay_hash": _text(row.get("manual_overlay_hash")),
                }
            )
            counts["retire"] += 1

    resolved_ambiguities: list[dict[str, Any]] = []
    if resolutions:
        (
            resolution_actions,
            unresolved,
            resolved_ambiguities,
        ) = _apply_resolutions(
            ambiguities=ambiguous,
            resolutions=resolutions,
            existing_rows=scoped_existing,
            incoming_rows=incoming,
            historical_max=historical_max,
        )
        counts["ambiguous"] = len(unresolved)
        ambiguous = unresolved
        for action in resolution_actions:
            actions.append(action)
            kind = str(action["kind"])
            if kind in counts:
                counts[kind] += 1
            if bool(action.get("reactivate")):
                counts["reactivate"] += 1

    business_kinds = {
        "new",
        "amount_only_change",
        "content_change",
        "retire",
        "reactivate",
    }
    content_counts = Counter(
        _text(row.get("canonical_content_hash")) for row in incoming
    )
    manual_impacts = [
        {
            key: action[key]
            for key in (
                "kind",
                "record_key",
                "manual_overlay_hash",
                "manual_overlay_becomes_inactive",
                "manual_rebase_required",
                "manual_rebase_plan",
            )
            if key in action
        }
        for action in actions
        if action.get("manual_overlay_hash")
        or action.get("manual_overlay_becomes_inactive")
        or action.get("manual_rebase_required")
    ]
    return {
        "identity_version": RAMP_IDENTITY_VERSION,
        "form_key": selected_form,
        "input_row_count": len(incoming),
        "confirm_allowed": not ambiguous,
        "business_changed": any(action["kind"] in business_kinds for action in actions),
        "counts": counts,
        "actions": actions,
        "ambiguous_matches": ambiguous,
        "resolved_ambiguities": resolved_ambiguities,
        "duplicate_multiset": [
            {"canonical_content_hash": content_hash, "count": count}
            for content_hash, count in sorted(content_counts.items())
            if count > 1
        ],
        "manual_overlay_impacts": manual_impacts,
        "existing_state_hashes": sorted(
            _row_state_hash(row, incoming_index=None)
            for row in scoped_existing
        ),
        "incoming_state_hashes": sorted(
            _row_state_hash(row, incoming_index=index)
            for index, row in enumerate(incoming)
        ),
        "raw_multiset_hash": _multiset_hash(
            namespace="ramp.raw-multiset.v1",
            values=[_text(row.get("raw_row_hash")) for row in incoming],
        ),
        "canonical_multiset_hash": _multiset_hash(
            namespace="ramp.canonical-multiset.v1",
            values=[_text(row.get("canonical_content_hash")) for row in incoming],
        ),
    }


def _apply_resolutions(
    *,
    ambiguities: Sequence[Mapping[str, Any]],
    resolutions: Sequence[Mapping[str, Any]],
    existing_rows: Sequence[Mapping[str, Any]],
    incoming_rows: Sequence[Mapping[str, Any]],
    historical_max: dict[tuple[str, str], int],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    by_id: dict[str, Mapping[str, Any]] = {}
    for raw in resolutions:
        resolution = dict(raw)
        ambiguity_id = _text(resolution.get("ambiguity_id"))
        if not ambiguity_id or ambiguity_id in by_id:
            raise RampReconciliationError("ramp_resolution_identity_invalid")
        by_id[ambiguity_id] = resolution
    known_ids = {_text(item.get("ambiguity_id")) for item in ambiguities}
    if set(by_id) - known_ids:
        raise RampReconciliationError("ramp_resolution_stale")

    existing_by_key = {
        _text(row.get("record_key")): dict(row) for row in existing_rows
    }
    incoming_by_index = {
        index: dict(row) for index, row in enumerate(incoming_rows)
    }
    actions: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    resolved: list[dict[str, Any]] = []
    for raw_ambiguity in ambiguities:
        ambiguity = dict(raw_ambiguity)
        ambiguity_id = _text(ambiguity.get("ambiguity_id"))
        resolution = by_id.get(ambiguity_id)
        if resolution is None:
            unresolved.append(ambiguity)
            continue
        old_keys = set(str(value) for value in ambiguity["existing_record_keys"])
        incoming_indexes = {
            _incoming_index(value) for value in ambiguity["incoming_indexes"]
        }
        pairs_raw = resolution.get("pairs")
        pairs_raw = pairs_raw if isinstance(pairs_raw, Sequence) else ()
        pairs: list[tuple[str, int]] = []
        for raw_pair in pairs_raw:
            if not isinstance(raw_pair, Mapping):
                raise RampReconciliationError("ramp_resolution_pair_invalid")
            pairs.append(
                (
                    _text(raw_pair.get("existing_record_key")),
                    _incoming_index(raw_pair.get("incoming_index")),
                )
            )
        as_new = {
            _incoming_index(value)
            for value in resolution.get("as_new_incoming_indexes", ())
        }
        retire = {
            _text(value) for value in resolution.get("retire_existing_record_keys", ())
        }
        paired_old = [old_key for old_key, _index in pairs]
        paired_new = [index for _old_key, index in pairs]
        if (
            len(set(paired_old)) != len(paired_old)
            or len(set(paired_new)) != len(paired_new)
            or set(paired_old) | retire != old_keys
            or set(paired_new) | as_new != incoming_indexes
            or set(paired_old) & retire
            or set(paired_new) & as_new
        ):
            raise RampReconciliationError("ramp_resolution_incomplete")

        forbidden_pairs = {
            (
                _text(item.get("existing_record_key")),
                _incoming_index(item.get("incoming_index")),
            )
            for item in ambiguity.get("forbidden_pairs", ())
            if isinstance(item, Mapping)
        }
        for old_key, input_index in pairs:
            if (old_key, input_index) in forbidden_pairs:
                raise RampReconciliationError(
                    "ramp_resolution_pair_forbidden"
                )
            old = existing_by_key.get(old_key)
            new = incoming_by_index.get(input_index)
            if old is None or new is None:
                raise RampReconciliationError("ramp_resolution_stale")
            if _identity_group(old) != _identity_group(new):
                raise RampReconciliationError("ramp_resolution_cross_identity")
            actions.append(
                _resolved_pair_action(
                    old,
                    new,
                    input_index=input_index,
                    ambiguity_id=ambiguity_id,
                )
            )
        for input_index in sorted(as_new):
            new = incoming_by_index.get(input_index)
            if new is None:
                raise RampReconciliationError("ramp_resolution_stale")
            group = _identity_group(new)
            historical_max[group] += 1
            ordinal = historical_max[group]
            actions.append(
                {
                    "kind": "new",
                    "input_index": input_index,
                    "record_key": _record_key(group[0], group[1], ordinal),
                    "occurrence_ordinal": ordinal,
                    "resolved_ambiguity_id": ambiguity_id,
                }
            )
        for old_key in sorted(retire):
            old = existing_by_key.get(old_key)
            if old is None:
                raise RampReconciliationError("ramp_resolution_stale")
            actions.append(
                {
                    "kind": "retire",
                    "record_key": old_key,
                    "occurrence_ordinal": _ordinal(
                        old.get("occurrence_ordinal")
                    ),
                    "manual_overlay_becomes_inactive": bool(
                        old.get("has_manual_overlay")
                    ),
                    "manual_overlay_hash": _text(
                        old.get("manual_overlay_hash")
                    ),
                    "resolved_ambiguity_id": ambiguity_id,
                }
            )
        resolved.append(
            {
                "ambiguity_id": ambiguity_id,
                "pairs": [
                    {
                        "existing_record_key": old_key,
                        "incoming_index": input_index,
                    }
                    for old_key, input_index in pairs
                ],
                "as_new_incoming_indexes": sorted(as_new),
                "retire_existing_record_keys": sorted(retire),
            }
        )
    return actions, unresolved, resolved


def _resolved_pair_action(
    old: Mapping[str, Any],
    new: Mapping[str, Any],
    *,
    input_index: int,
    ambiguity_id: str,
) -> dict[str, Any]:
    if _manual_pair_forbidden(old, new):
        raise RampReconciliationError("ramp_resolution_pair_forbidden")
    fields = _changed_fields(old, new)
    amount_changed = "amount" in fields or _decimal(
        old.get("amount"), field="old_amount"
    ) != _decimal(new.get("amount"), field="new_amount")
    non_amount_fields = tuple(field for field in fields if field != "amount")
    amount_only = amount_changed and not non_amount_fields
    kind = "amount_only_change" if amount_only else "content_change"
    manual_rebase_required = _has_manual_amount_tree(old) and amount_only
    action = {
        "kind": kind,
        "input_index": input_index,
        "record_key": _text(old.get("record_key")),
        "occurrence_ordinal": _ordinal(old.get("occurrence_ordinal")),
        "changed_fields": list(fields),
        "reactivate": bool(old.get("is_deleted")),
        "manual_rebase_required": manual_rebase_required,
        "manual_overlay_hash": _text(old.get("manual_overlay_hash")),
        "resolved_ambiguity_id": ambiguity_id,
    }
    if manual_rebase_required:
        try:
            action["manual_rebase_plan"] = scale_manual_leaf_amounts(
                old_amount=old.get("amount"),
                new_amount=new.get("amount"),
                leaves=_manual_leaves(old),
            )
        except RampReconciliationError as exc:
            raise RampReconciliationError(
                "ramp_resolution_pair_forbidden"
            ) from exc
    return action


def scale_manual_leaf_amounts(
    *,
    old_amount: Any,
    new_amount: Any,
    leaves: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Scale active manual leaves and give the cent residual to the stable last leaf."""

    old = _decimal(old_amount, field="old_amount")
    new = _decimal(new_amount, field="new_amount")
    if old == 0:
        raise RampReconciliationError("old_amount_zero")
    ordered = sorted(
        (dict(row) for row in leaves),
        key=lambda row: (int(row.get("sort_order") or 0), _text(row.get("row_id"))),
    )
    if not ordered or any(not _text(row.get("row_id")) for row in ordered):
        raise RampReconciliationError("manual_leaves_invalid")
    old_leaf_total = sum(
        (_decimal(row.get("amount"), field="manual_leaf_amount") for row in ordered),
        Decimal(),
    )
    if old_leaf_total != old:
        raise RampReconciliationError("manual_leaf_amount_nonconservation")
    ratio = new / old
    scaled: list[dict[str, Any]] = []
    for row in ordered:
        before = _decimal(row.get("amount"), field="manual_leaf_amount")
        after = (before * ratio).quantize(_CENT, rounding=ROUND_HALF_EVEN)
        scaled.append(
            {
                "row_id": _text(row.get("row_id")),
                "sort_order": int(row.get("sort_order") or 0),
                "old_amount": format(before, "f"),
                "new_amount": format(after, "f"),
            }
        )
    rounded_total = sum(
        (_decimal(row["new_amount"], field="scaled_leaf_amount") for row in scaled),
        Decimal(),
    )
    residual = new - rounded_total
    last = scaled[-1]
    last["new_amount"] = format(
        (_decimal(last["new_amount"], field="scaled_leaf_amount") + residual).quantize(
            _CENT,
            rounding=ROUND_HALF_EVEN,
        ),
        "f",
    )
    return {
        "old_amount": format(old, "f"),
        "new_amount": format(new, "f"),
        "ratio": format(ratio, "f"),
        "residual": format(residual, "f"),
        "residual_row_id": last["row_id"],
        "leaves": scaled,
    }
