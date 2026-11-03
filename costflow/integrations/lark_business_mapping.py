"""Explicit offline business mappings; no grants, inferred schema or database writes.

These candidates are deliberately separate from the legacy file import writers:
those writers still need identity migration and manual-ownership qualification.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, localcontext

from costflow.integrations.lark_api_registry import BitableTarget
from costflow.integrations.payment_details import PaymentDetails, select_payment_details
from costflow.services.source_values import MoneyCell, money_cell


def lark_text_value(value) -> str:
    """Decode a verified text field, preserving text and rejecting mentions/links/objects.

    Base v1 text cells are rich-text segment arrays, unlike exported Sheet text.
    Caller still owns field-ID/type binding, byte limits and name/key validation.
    """
    if isinstance(value, str):
        return value
    if not isinstance(value, list) or any(
        not isinstance(part, dict)
        or set(part) != {"type", "text"}
        or part["type"] != "text"
        or not isinstance(part["text"], str)
        for part in value
    ):
        raise ValueError("lark_plain_text_unreadable")
    return "".join(part["text"] for part in value)


def name_key(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("name_required")
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def semantic_hash(value) -> str:
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def _number(value: Decimal) -> str:
    if len(value.as_tuple().digits) > 128 or abs(value.as_tuple().exponent) > 128:
        raise ValueError("numeric_evidence_out_of_bounds")
    # normalize() is context-sensitive for >28 digits. Do not round financial evidence.
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if value == 0 else text


@dataclass(frozen=True)
class FieldBinding:
    role: str
    field_id: str
    field_type: int


def bind_fields(schema: list[dict], bindings: tuple[FieldBinding, ...]) -> dict[str, str]:
    """Resolve stable field IDs against a complete, separately captured Base schema.

    Field renames are allowed. Removed/recreated IDs, duplicate names/roles and
    type changes are held. No alias or LLM guess replaces a reviewed mapping.
    """
    by_id, names, result = {}, set(), {}
    for field in schema:
        identifier, name = field["field_id"], field["field_name"]
        if identifier in by_id or name in names:
            raise ValueError("ambiguous_source_schema")
        by_id[identifier] = field
        names.add(name)
    for binding in bindings:
        field = by_id.get(binding.field_id)
        if field is None or field["type"] != binding.field_type:
            raise ValueError("mapped_field_missing_or_type_changed")
        if binding.role in result:
            raise ValueError("duplicate_mapping_role")
        result[binding.role] = field["field_name"]
    return result


def payment_record_details(
    record: dict, *, schema: list[dict], bindings: tuple[FieldBinding, ...]
) -> PaymentDetails:
    """Apply the shared file/API bundle rule after reviewed stable-ID bindings.

    Binding roles are ``level`` or the canonical exported detail header. Field
    renames therefore do not change group semantics. This is a read-only mapping,
    not an API capture, financial publication or permission receipt.
    """
    names = bind_fields(schema, bindings)
    if "level" not in names:
        raise ValueError("payment_level_binding_required")
    decoded = {}
    for binding in bindings:
        raw = record["fields"].get(names[binding.role])
        if raw is None:
            continue
        if binding.field_type == 1:
            decoded[binding.role] = lark_text_value(raw)
        elif binding.role == "level" and binding.field_type == 3 and isinstance(raw, str):
            decoded[binding.role] = raw
        else:
            raise ValueError("payment_field_type_unreadable")
    return select_payment_details(decoded.pop("level", ""), decoded)


@dataclass(frozen=True)
class DirectoryEntry:
    source_identity: tuple[str, ...]
    name: str
    aliases: tuple[str, ...]


def directory_entries(
    rows: list[dict],
    *,
    source_identity: tuple[str, ...],
    name_column: str,
    identity_column: str | None = None,
    aliases_column: str | None = None,
) -> tuple[DirectoryEntry, ...]:
    """Sheet directories never use row numbers or project numbers as identity.

    Without a reviewed stable key column a name is the only observed identity;
    a rename becomes an unresolved new candidate, never an inferred rename/delete.
    Aliases must be an explicitly parsed list, not comma-split guesses.
    """
    identities, alias_owners, entries = set(), {}, []
    for row in rows:
        name = row[name_column]
        key = name_key(name)
        if identity_column:
            identity = row.get(identity_column)
            if not isinstance(identity, str) or not identity.strip():
                raise ValueError("directory_stable_key_required")
        else:
            identity = "name:" + key
        identity = (*source_identity, identity)
        if identity in identities:
            raise ValueError("duplicate_directory_identity")
        identities.add(identity)
        aliases = row.get(aliases_column, []) if aliases_column else []
        if not isinstance(aliases, list):
            raise ValueError("directory_alias_list_required")
        aliases = tuple(sorted({key, *(name_key(alias) for alias in aliases)}))
        for alias in aliases:
            if alias in alias_owners and alias_owners[alias] != identity:
                raise ValueError("ambiguous_directory_alias")
            alias_owners[alias] = identity
        entries.append(DirectoryEntry(identity, name.strip(), aliases))
    return tuple(entries)


@dataclass(frozen=True)
class ContractCandidate:
    source_identity: tuple[str, ...]
    project_name: str
    vendor_name: str
    amounts: tuple[tuple[str, MoneyCell], ...]
    signed: bool


def contract_candidate(
    target: BitableTarget,
    record: dict,
    *,
    fields: dict[str, str],
    currency: str,
    signed_statuses: frozenset[str],
) -> ContractCandidate:
    """Use a reviewed schema binding. Selected/attachments do not imply signed.

    Bid, negotiated and signed amounts remain separate observations. No amount
    chooses identity, no unknown dropdown becomes a date, and no amount is summed.
    """
    values = record["fields"]
    project, vendor = (lark_text_value(values[fields[role]]) for role in ("project", "vendor"))
    name_key(project)
    name_key(vendor)
    amounts = tuple(
        (role, money_cell(values, fields[role], currency=currency))
        for role in ("bid_amount", "negotiated_amount", "signed_amount")
        if role in fields
    )
    if not amounts or any(cell.presence == "unreadable" for _, cell in amounts):
        raise ValueError("contract_amount_mapping_unreadable")
    status = values.get(fields.get("signature_status", ""))
    if status is not None and not isinstance(status, str):
        raise ValueError("signature_status_unreadable")
    return ContractCandidate(
        target.record_identity(record["record_id"]),
        project,
        vendor,
        amounts,
        status in signed_statuses if status is not None else False,
    )


@dataclass(frozen=True)
class BudgetLayout:
    formal_sheet_ids: frozenset[str]
    code_headers: frozenset[str]
    amount_headers: frozenset[str]
    end_labels: frozenset[str]
    code_pattern: str
    currency: str
    tax_basis: str
    max_header_rows: int = 64


@dataclass(frozen=True)
class BudgetSnapshot:
    sheet_id: str
    header_row: int
    detail_rows: tuple[tuple[str, Decimal], ...]
    total: Decimal
    semantic_hash: str
    currency: str
    tax_basis: str
    detail_evidence: tuple[tuple, ...]
    summary_row_index: int
    approval: str = "observed_only"


def budget_snapshot(rows: list[list], *, sheet_id: str, layout: BudgetLayout) -> BudgetSnapshot:
    """Read one approved formal sheet, stopping at its explicit grand total.

    Headers may occur beyond row ten. A confirmed amount header (including a
    reviewed Current Budget alias) is one amount, never baseline plus current.
    The reader must first expand actual merged-header cells; this function does
    not forward-fill arbitrary blanks. Unknown nonempty rows are quarantined.
    Detail identity is the whole multiset snapshot, not worksheet row positions.
    """
    if sheet_id not in layout.formal_sheet_ids or layout.tax_basis not in {
        "inclusive",
        "exclusive",
    }:
        raise ValueError("budget_sheet_or_tax_basis_unapproved")
    if not 1 <= layout.max_header_rows <= 256:
        raise ValueError("budget_header_scan_bound")
    code_headers = {name_key(value) for value in layout.code_headers}
    amount_headers = {name_key(value) for value in layout.amount_headers}
    ends = {name_key(value) for value in layout.end_labels}
    candidates = []
    for index, row in enumerate(rows[: layout.max_header_rows]):
        labels = [
            name_key(value) if isinstance(value, str) and value.strip() else "" for value in row
        ]
        codes = [i for i, label in enumerate(labels) if label in code_headers]
        amounts = [i for i, label in enumerate(labels) if label in amount_headers]
        if codes and amounts:
            if len(codes) != 1 or len(amounts) != 1 or codes[0] == amounts[0]:
                raise ValueError("budget_header_ambiguous")
            candidates.append((index, codes[0], amounts[0]))
    if not candidates:
        raise ValueError("budget_header_not_found")
    header, code_col, amount_col = candidates[0]
    if len(rows) > 100_000 or sum(len(row) for row in rows) > 1_000_000:
        raise ValueError("budget_grid_out_of_bounds")
    details, evidence, total = [], [], None
    for row_index, row in enumerate(rows[header + 1 :], start=header + 1):
        if all(value is None or value == "" for value in row):
            continue
        if len(row) <= max(code_col, amount_col):
            raise ValueError("budget_incomplete_row")
        code = row[code_col]
        label = name_key(code) if isinstance(code, str) and code.strip() else ""
        cell = money_cell({"amount": row[amount_col]}, "amount", currency=layout.currency)
        if cell.presence != "value":
            raise ValueError("budget_amount_unreadable")
        amount_text = _number(cell.amount)
        if label in ends:
            total = cell.amount
            summary_row_index = row_index
            break
        if not isinstance(code, str) or re.fullmatch(layout.code_pattern, code.strip()) is None:
            raise ValueError("budget_unclassified_row")
        details.append((code.strip(), cell.amount))
        evidence_row = list(row)
        evidence_row[code_col], evidence_row[amount_col] = code.strip(), amount_text
        # Include descriptions, quantities, units and other cells in evidence;
        # equal money alone must not hide a changed budget detail.
        evidence.append(tuple(evidence_row))
    if total is None or not details:
        raise ValueError("budget_total_or_details_missing")
    # Decimal sums use a local precision sufficient for the complete supplied set.
    with localcontext() as context:
        context.prec = max(
            28,
            max(value.adjusted() for _, value in details)
            - min(value.as_tuple().exponent for _, value in details)
            + len(str(len(details)))
            + 3,
        )
        if sum((value for _, value in details), Decimal(0)) != total:
            raise ValueError("budget_total_mismatch")
    ordered = tuple(sorted(details))
    digest = semantic_hash(
        {
            "sheet": sheet_id,
            "currency": layout.currency,
            "tax": layout.tax_basis,
            "header": rows[header],
            "mapped_columns": {"code": code_col, "amount": amount_col},
            "details": sorted(evidence, key=semantic_hash),
            "total": _number(total),
        }
    )
    return BudgetSnapshot(
        sheet_id,
        header + 1,
        ordered,
        total,
        digest,
        layout.currency,
        layout.tax_basis,
        tuple(evidence),
        summary_row_index,
    )


def require_dependency_closure(
    *,
    expected_sources: frozenset[str],
    required_dependencies: dict[str, frozenset[str]],
    snapshots: dict[str, str],
    consumed_dependencies: dict[str, dict[str, str]],
) -> str:
    """Check a prepared batch before any future writer; not a publication receipt.

    The caller supplies the complete project dependency closure. Every source
    records exactly which snapshots it consumed. Missing, stale or cyclic
    dependencies reject the complete candidate; no partial financial publish.
    """
    if (
        not expected_sources
        or set(snapshots) != expected_sources
        or set(consumed_dependencies) != expected_sources
        or set(required_dependencies) != expected_sources
    ):
        raise ValueError("dependency_source_set_incomplete")
    if any(
        set(consumed_dependencies[source]) != required_dependencies[source]
        for source in expected_sources
    ):
        raise ValueError("dependency_edges_incomplete")
    if any(not re.fullmatch(r"[0-9a-f]{64}", value) for value in snapshots.values()):
        raise ValueError("dependency_snapshot_hash_invalid")
    visiting, visited = set(), set()

    def visit(source):
        if source in visiting:
            raise ValueError("dependency_cycle")
        if source in visited:
            return
        visiting.add(source)
        for dependency, version in consumed_dependencies[source].items():
            if dependency not in snapshots or snapshots[dependency] != version:
                raise ValueError("dependency_snapshot_changed")
            visit(dependency)
        visiting.remove(source)
        visited.add(source)

    for source in sorted(expected_sources):
        visit(source)
    return semantic_hash({"snapshots": snapshots, "dependencies": consumed_dependencies})
