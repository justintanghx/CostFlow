"""Read recoverable manual-contract state without changing stored choices."""

import json
from collections.abc import Mapping

PENDING_RESTORE_WARNING = "manual_contract_pending_restore:"

_REASON_GROUPS = {
    "manual_allocation_amount_changed": "manual_conflict",
    "manual_allocation_code_changed": "manual_conflict",
    "manual_allocation_project_changed": "manual_conflict",
    "old_contract_identity_unavailable": "identity_missing",
    "business_identity_incomplete": "identity_missing",
    "replacement_contract_identity_missing": "identity_missing",
    "source_identity_missing_or_ambiguous": "identity_ambiguous",
    "business_identity_missing_or_ambiguous": "identity_ambiguous",
    "source_identity_project_or_supplier_changed": "identity_changed",
    "old_line_identity_unavailable": "line_missing",
    "allocation_line_missing_or_ambiguous": "line_missing",
    "replacement_line_identity_missing": "line_missing",
    "replacement_line_identity_duplicated": "line_missing",
    "allocation_line_identity_changed": "line_changed",
    "manual_multi_contract_choice_requires_batch": "multiple_choices",
    "manual_contract_metadata_invalid": "manual_conflict",
    "manual_contract_metadata_conflicts": "manual_conflict",
    "manual_code_metadata_conflicts": "manual_conflict",
    "manual_line_metadata_conflicts": "manual_conflict",
    "manual_clear_metadata_conflicts": "manual_conflict",
    "manual_code_conflicts_with_replacement_line": "manual_conflict",
    "manual_code_conflicts_with_replacement_contract": "manual_conflict",
}


def contract_override_metadata(raw_json):
    """Accept the existing JSON text and already-decoded read-model shapes."""
    if isinstance(raw_json, str):
        try:
            raw_json = json.loads(raw_json or "{}")
        except (ValueError, TypeError):
            return {}
    return dict(raw_json) if isinstance(raw_json, Mapping) else {}


def pending_contract_restore(raw_json):
    diagnostic = contract_override_metadata(raw_json).get("contract_rebuild")
    if isinstance(diagnostic, Mapping) and diagnostic.get("status") == "pending_restore":
        return dict(diagnostic)
    return None


def contract_restore_warning_flags(warning_flags, raw_json):
    """Replace derived diagnostics from current assignment authority on repaint."""
    flags = tuple(str(flag) for flag in warning_flags
                  if not str(flag).startswith(PENDING_RESTORE_WARNING))
    pending = pending_contract_restore(raw_json)
    if pending is None:
        return flags
    basis = str(pending.get("basis") or "")
    # Never echo arbitrary source text through the diagnostic transport.
    if basis not in _REASON_GROUPS:
        basis = "mapping_unverified"
    return (*flags, PENDING_RESTORE_WARNING + basis)


def contract_restore_reason(warning_flags):
    """Return one localization key for the pending marker, or no diagnostic."""
    if isinstance(warning_flags, str):
        try:
            warning_flags = json.loads(warning_flags)
        except (ValueError, TypeError):
            warning_flags = [warning_flags]
    if not isinstance(warning_flags, (list, tuple)):
        return None
    for flag in warning_flags:
        if isinstance(flag, str) and flag.startswith(PENDING_RESTORE_WARNING):
            basis = flag[len(PENDING_RESTORE_WARNING):]
            return "contract.restore.reason." + _REASON_GROUPS.get(basis, "unverified")
    return None
