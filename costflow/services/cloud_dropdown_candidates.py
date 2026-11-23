"""Typed cloud dropdown candidates shared by snapshot assembly and the Qt client.

Candidate lists are business read-model data, not device-local presentation
state.  The wire contract keeps each list once per snapshot and lets mutation
descriptors refer to it by source key, avoiding an O(rows * candidates) payload.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from typing import Any

from costflow.cost_code_display import format_cost_code_display
from costflow.cost_rollup import code_ancestors
from costflow.services.cost_code_utils import normalise_cost_code

PROJECT_SOURCE = "project_info"
VENDOR_SOURCE = "vendor_master"
COST_CODE_SOURCE = "cost_code_dict"
CONTRACT_SOURCE = "contract_ledger"

READY = "ready"
READY_EMPTY = "ready_empty"
UNAVAILABLE = "unavailable"
SOURCE_STATES = frozenset({READY, READY_EMPTY, UNAVAILABLE})

FIELD_SOURCE_KEYS = {
    "attributed_contract": CONTRACT_SOURCE,
    "op_attributed_contract": CONTRACT_SOURCE,
    "recognized_project_name": PROJECT_SOURCE,
    "recognized_vendor_name": VENDOR_SOURCE,
    "recognized_cost_code": COST_CODE_SOURCE,
    "led_projects": PROJECT_SOURCE,
    "led_vendor_name": VENDOR_SOURCE,
    "led_recognized_vendor": VENDOR_SOURCE,
    "led_split_project": PROJECT_SOURCE,
    "led_scope_code": COST_CODE_SOURCE,
    "op_project": PROJECT_SOURCE,
    "op_cost_code": COST_CODE_SOURCE,
    "op_payee": VENDOR_SOURCE,
}

VIEW_SOURCE_KEYS = {
    "flow": (PROJECT_SOURCE, VENDOR_SOURCE, COST_CODE_SOURCE, CONTRACT_SOURCE),
    "flow_projection": (PROJECT_SOURCE, VENDOR_SOURCE, COST_CODE_SOURCE, CONTRACT_SOURCE),
    "cost_code": (PROJECT_SOURCE, VENDOR_SOURCE, COST_CODE_SOURCE, CONTRACT_SOURCE),
    "contract_ledger": (PROJECT_SOURCE, VENDOR_SOURCE, COST_CODE_SOURCE),
    "off_process_cost": (PROJECT_SOURCE, VENDOR_SOURCE, COST_CODE_SOURCE, CONTRACT_SOURCE),
}

_UNAVAILABLE_MESSAGE_KEYS = {
    PROJECT_SOURCE: "grid.dropdown.candidates.project.unavailable",
    VENDOR_SOURCE: "grid.dropdown.candidates.supplier.unavailable",
    COST_CODE_SOURCE: "grid.dropdown.candidates.cost_code.unavailable",
}
_EMPTY_MESSAGE_KEYS = {
    PROJECT_SOURCE: "grid.dropdown.candidates.project.empty",
    VENDOR_SOURCE: "grid.dropdown.candidates.supplier.empty",
    COST_CODE_SOURCE: "grid.dropdown.candidates.cost_code.empty",
}
_LEGACY_MESSAGE_KEYS = {
    "Project candidate source unavailable": _UNAVAILABLE_MESSAGE_KEYS[PROJECT_SOURCE],
    "Supplier candidate source unavailable": _UNAVAILABLE_MESSAGE_KEYS[VENDOR_SOURCE],
    "Cost Code candidate source unavailable": _UNAVAILABLE_MESSAGE_KEYS[COST_CODE_SOURCE],
    "Candidate source unavailable": "grid.dropdown.candidates.unavailable",
    "No project candidates are configured": _EMPTY_MESSAGE_KEYS[PROJECT_SOURCE],
    "No supplier candidates are configured": _EMPTY_MESSAGE_KEYS[VENDOR_SOURCE],
    "No Cost Code candidates are configured": _EMPTY_MESSAGE_KEYS[COST_CODE_SOURCE],
    "No candidates are configured": "grid.dropdown.candidates.empty",
}


@dataclass(frozen=True)
class DropdownCandidate:
    label: str
    value: str
    revision: int | None = None


@dataclass(frozen=True)
class DropdownCandidateSource:
    source_key: str
    state: str
    options: tuple[DropdownCandidate, ...]
    message_key: str = ""
    revision: str = ""


def source_key_for_field(field_key: object) -> str:
    return FIELD_SOURCE_KEYS.get(str(field_key or "").strip(), "")


def source_keys_for_view(view_key: object) -> tuple[str, ...]:
    return VIEW_SOURCE_KEYS.get(str(view_key or "").strip(), ())


def unavailable_source_payload(
    source_key: str,
    *,
    message_key: str = "",
) -> dict[str, Any]:
    return {
        "state": UNAVAILABLE,
        "options": [],
        "revision": "",
        "message_key": str(
            message_key
            or _UNAVAILABLE_MESSAGE_KEYS.get(
                source_key,
                "grid.dropdown.candidates.unavailable",
            )
        ),
    }


def build_candidate_source_payload(
    source_key: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    source_complete: bool,
    empty_authority_verified: bool,
    revision: object = "",
) -> dict[str, Any]:
    """Build one strict, direct-value source payload from authoritative rows."""

    if not source_complete:
        return unavailable_source_payload(source_key)
    raw_rows = list(rows)
    if not raw_rows:
        if not empty_authority_verified:
            return unavailable_source_payload(source_key)
        return {
            "state": READY_EMPTY,
            "options": [],
            "revision": str(revision or ""),
            "message_key": _EMPTY_MESSAGE_KEYS.get(
                source_key,
                "grid.dropdown.candidates.empty",
            ),
        }

    options: list[dict[str, str]] = []
    seen_values: set[str] = set()
    for raw in raw_rows:
        values = raw.get("values")
        values = values if isinstance(values, Mapping) else raw
        if source_key == PROJECT_SOURCE and _truthy(
            values.get("is_sub_row") or values.get("project_info_is_sub_row")
        ):
            # Project-info subrows are valid source records but are not
            # assignable projects.  Ignore them without degrading the
            # authority state of the parent-project candidate list.
            continue
        option = _candidate_from_row(source_key, raw)
        if option is None:
            return unavailable_source_payload(source_key)
        folded = option.value.casefold()
        if folded in seen_values:
            continue
        seen_values.add(folded)
        options.append({"label": option.label, "value": option.value})
    if not options:
        return {
            "state": READY_EMPTY,
            "options": [],
            "revision": str(revision or ""),
            "message_key": _EMPTY_MESSAGE_KEYS.get(
                source_key,
                "grid.dropdown.candidates.empty",
            ),
        }
    return {
        "state": READY,
        "options": options,
        "revision": str(revision or ""),
        "message_key": "",
    }


def parse_candidate_source(
    sources: object,
    source_key: object,
) -> DropdownCandidateSource:
    """Parse one source fail-closed while retaining a user-visible reason."""

    key = str(source_key or "").strip()
    raw_sources = sources if isinstance(sources, Mapping) else {}
    raw = raw_sources.get(key)
    if not isinstance(raw, Mapping):
        return _unavailable_source(key)
    state = str(raw.get("state") or "").strip()
    raw_options = raw.get("options")
    if state not in SOURCE_STATES or not isinstance(raw_options, list):
        return _unavailable_source(key)
    if state == READY:
        message_key = ""
    else:
        default_message_key = (
            _EMPTY_MESSAGE_KEYS.get(key, "grid.dropdown.candidates.empty")
            if state == READY_EMPTY
            else _UNAVAILABLE_MESSAGE_KEYS.get(
                key,
                "grid.dropdown.candidates.unavailable",
            )
        )
        supplied_message_key = str(raw.get("message_key") or "").strip()
        legacy_message = str(raw.get("message") or "").strip()
        message_key = (
            supplied_message_key
            if supplied_message_key == default_message_key
            else _LEGACY_MESSAGE_KEYS.get(legacy_message, default_message_key)
        )
    revision = str(raw.get("revision") or "").strip()
    options: list[DropdownCandidate] = []
    seen_labels: set[str] = set()
    seen_values: set[str] = set()
    for raw_option in raw_options:
        if not isinstance(raw_option, Mapping):
            return _unavailable_source(key)
        label = str(raw_option.get("label") or "").strip()
        value = str(raw_option.get("value") or "").strip()
        if not label or not value:
            return _unavailable_source(key)
        folded_label = label.casefold()
        folded_value = value.casefold()
        if folded_label in seen_labels or folded_value in seen_values:
            return _unavailable_source(key)
        seen_labels.add(folded_label)
        seen_values.add(folded_value)
        option_revision = raw_option.get("revision")
        if option_revision is not None and (type(option_revision) is not int or option_revision < 0):
            return _unavailable_source(key)
        options.append(DropdownCandidate(label=label, value=value, revision=option_revision))
    if state == READY and not options:
        return _unavailable_source(key)
    if state in {READY_EMPTY, UNAVAILABLE} and options:
        return _unavailable_source(key)
    return DropdownCandidateSource(
        source_key=key,
        state=state,
        options=tuple(options),
        message_key=message_key,
        revision=revision,
    )


def _candidate_from_row(
    source_key: str,
    raw: Mapping[str, Any],
) -> DropdownCandidate | None:
    values = raw.get("values")
    values = values if isinstance(values, Mapping) else raw
    if source_key == PROJECT_SOURCE:
        name = str(
            values.get("project_name")
            or values.get("project_info_project_name")
            or ""
        ).strip()
        return DropdownCandidate(name, name) if name else None
    if source_key == VENDOR_SOURCE:
        name = str(values.get("vendor_name") or values.get("supplier_name") or "").strip()
        return DropdownCandidate(name, name) if name else None
    if source_key == COST_CODE_SOURCE:
        code = str(values.get("code") or values.get("ccd_code") or "").strip()
        description = str(
            values.get("description") or values.get("ccd_desc") or ""
        ).strip()
        display = format_cost_code_display(code, description)
        if not code or not description or display.unmatched:
            return None
        return DropdownCandidate(display.text, code)
    return None


def _unavailable_source(source_key: str) -> DropdownCandidateSource:
    return DropdownCandidateSource(
        source_key=source_key,
        state=UNAVAILABLE,
        options=(),
        message_key=_UNAVAILABLE_MESSAGE_KEYS.get(
            source_key,
            "grid.dropdown.candidates.unavailable",
        ),
    )


def _truthy(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().casefold() in {"1", "true", "yes", "y"}


__all__ = [
    "COST_CODE_SOURCE",
    "DropdownCandidate",
    "DropdownCandidateSource",
    "PROJECT_SOURCE",
    "READY",
    "READY_EMPTY",
    "SOURCE_STATES",
    "UNAVAILABLE",
    "VENDOR_SOURCE",
    "build_candidate_source_payload",
    "parse_candidate_source",
    "source_key_for_field",
    "source_keys_for_view",
    "unavailable_source_payload",
]


def _contract_cost_code(value):
    parts = str(value or "").split()
    return normalise_cost_code(parts[0]) if parts else ""


def applicable_contract(entry, project_id, cost_code):
    """Contract split lines, when present, define project and child-code scope."""
    if not project_id:
        return False
    lines = entry.get("lines") or ()
    if not lines:
        return entry.get("project_id") == project_id
    cost_code = _contract_cost_code(cost_code)
    ancestors = {*code_ancestors(cost_code), cost_code} if cost_code else set()
    return any(
        line.get("project_id") == project_id
        and (
            not _contract_cost_code(line.get("scope_cost_code"))
            or _contract_cost_code(line.get("scope_cost_code")) in ancestors
        )
        for line in lines
    )


def bind_contract_candidates(rows, sources, *, allocation_lines=False):
    return list(iter_bound_contract_candidates(rows, sources, allocation_lines=allocation_lines))


def iter_bound_contract_candidates(rows, sources, *, allocation_lines=False, retain_flow_values=False):
    bind = contract_candidate_binder(sources, allocation_lines=allocation_lines, retain_flow_values=retain_flow_values)
    yield from map(bind, rows)


def contract_candidate_binder(sources, *, allocation_lines=False, retain_flow_values=False):
    """Store one typed list per project/code scope, reused by every split row."""
    # These bounded caches live only for this binding pass. They retain no
    # catalog or permission state across snapshots, and preserve wire keys.
    normalize_code = lru_cache(maxsize=4096)(_contract_cost_code)

    @lru_cache(maxsize=4096)
    def source_key(project_id, scope):
        return "contract_ledger:" + sha256(json.dumps([project_id, scope]).encode()).hexdigest()[:20]

    catalog = sources.get("contract_ledger") or unavailable_source_payload("contract_ledger")
    entries = {entry["id"]: entry for entry in catalog.get("entries") or ()}
    entries_by_project = {}
    for entry in entries.values():
        projects = {line.get("project_id") for line in entry.get("lines") or ()} or {
            entry.get("project_id")
        }
        for project_id in projects:
            entries_by_project.setdefault(project_id, []).append(entry)
    def bind(raw):
        row = dict(raw)
        original_values = row.get("values") or row
        if retain_flow_values:
            from .flow_column_values import FlowCellOverlay, FlowColumnValues

            values = (FlowCellOverlay(original_values) if isinstance(original_values, FlowColumnValues)
                      else dict(original_values))
        else:
            values = dict(original_values)
        use_allocations = allocation_lines and not values.get("is_off_process")
        values["_contract_allocation_selection"] = use_allocations
        project_id = str(values.get("recognized_project_id") or values.get("project_id") or "")
        code = "allocation_lines" if use_allocations else normalize_code(str(
            values.get("recognized_cost_code_key")
            or values.get("_source_recognized_cost_code")
            or values.get("recognized_cost_code")
            or values.get("scope_cost_code")
            or values.get("cost_code") or ""
        ))
        key = source_key(project_id, code)
        if CONTRACT_SOURCE in sources and key not in sources:
            if catalog.get("state") not in {"ready", "ready_empty"}:
                sources[key] = unavailable_source_payload("contract_ledger")
            else:
                if use_allocations:
                    from .contract_display import contract_allocation_text

                    options = [{"label": contract_allocation_text(entry, line), "value": line["id"], "revision": line.get("revision", 0)}
                               for entry in entries_by_project.get(project_id, ())
                               for line in entry.get("lines") or ()
                               if line.get("id") and line.get("project_id") == project_id
                               and (str(line.get("scope_cost_code") or "").strip()
                                    or line.get("split_amount") not in (None, ""))]
                    # Equal labels still represent distinct allocation identities.
                    counts = {}
                    for option in options:
                        counts[option["label"]] = counts.get(option["label"], 0) + 1
                    for index, option in enumerate(options, 1):
                        if counts[option["label"]] > 1:
                            option["label"] += f" [{index}]"
                else:
                    options = [{"label": entry["label"], "value": entry["id"]}
                               for entry in entries_by_project.get(project_id, ())
                               if applicable_contract(entry, project_id, code)]
                sources[key] = {
                    "state": "ready" if options else "ready_empty",
                    "revision": catalog.get("revision", ""),
                    "message_key": "",
                    "options": options,
                }
        values["_contract_options_source"] = key
        # Rehydrate legacy snapshot IDs from the same current contract authority.
        ids = values.get("contract_ids")
        if isinstance(ids, list) and entries:
            values["attributed_contract_entries"] = [
                {
                    key: value
                    for key, value in entries.get(
                        str(cid), {"id": str(cid), "resolved": False}
                    ).items()
                    if key
                    in {"id", "resolved", "name", "vendor", "total_amount", "contract_method"}
                }
                for cid in ids
            ]
        row["values"] = values
        return row

    return bind
