"""Local views over published project facts; no database or source recognition.

The retained display builders are shared with legacy API consumers during the
facts transport migration. Financial values always come from published facts.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID
from costflow.cost_rollup import code_ancestors, code_level
from costflow.schema import split_multi_token
from costflow.services.cost_code_utils import dictionary_cost_code
from costflow.services.project_facts import ReadModelUnavailable
from costflow.services.runtime_presentation import (
    COST_CODE_BUDGET_SPAN_FIELDS,
    COST_CODE_DISPLAY_FIELDS,
    COST_CODE_SHARED_COLUMNS,
    COST_CODE_SOURCE_SHARED_COLUMNS,
    FEE_CATEGORY_DISPLAY_FIELDS,
)

_ANALYSIS_INPUT_ROW_LIMIT = 100_000
_LEGACY_UNCATEGORIZED_COST_CODE = "(未分类)"


def project_contract_entries(contract_rows):
    """Display labels from the authorized project contract inputs."""
    return {
        _text(row.get("contract_id")): {
            "id": _text(row.get("contract_id")), "resolved": True,
            "name": _text(row.get("contract_name")), "vendor": _text(row.get("vendor_name")),
            "total_amount": row.get("contract_amount"),
            "contract_method": _text(row.get("contracting_method")),
        }
        for row in contract_rows if _text(row.get("contract_id"))
    }


def normalize_project_flow_input(raw_row: Mapping[str, Any], *, entries: Mapping,
                                 contract_entries: Mapping, ledger_annotations: Mapping) -> dict[str, Any]:
    """Normalize one authoritative leaf for display using explicit shared inputs.

    Does not recognize source fields, compute costs or declare edit permission.
    The caller supplies current contract and comparison data; omitted candidates
    are not inferred from names or copied from a previous financial generation.
    """
    row = dict(raw_row)
    recognized_code = _text(row.get("recognized_cost_code") or row.get("cost_code"))
    # Visible process fields are immutable source facts.  The leaf
    # ``cost_code`` is a split/recognition token and must never replace the
    # source flow cost-code cell in downstream Cost Code views.
    # An explicit empty source cell is still authoritative. Only legacy inputs
    # that omit the source field altogether may use the compatibility fallback.
    flow_code = "" if row.get("is_off_process") else _text(row.get("flow_cost_code", row.get("cost_code")))
    flow_code_tokens = split_multi_token(flow_code) or ([flow_code] if flow_code else [])
    flow_code_descriptions = [
        _text((entries.get(token) or {}).get("description"))
        for token in flow_code_tokens
    ]
    row["scope_cost_code"] = _scope_cost_code(recognized_code, entries)
    row["flow_cost_code"] = flow_code
    row["flow_cost_code_description"] = " | ".join(flow_code_descriptions)
    row["flow_cost_code_all_matched"] = bool(flow_code_tokens) and all(
        flow_code_descriptions
    )
    row["recognized_cost_code_description"] = _text(
        (entries.get(recognized_code) or {}).get("description")
    )
    row["contract_ids"] = _contract_ids(row.get("contract_ids_json"))
    source_contract_entries = {str(entry.get("id")): entry
                               for entry in row.get("attributed_contract_entries") or ()
                               if isinstance(entry, Mapping)}
    row["attributed_contract_entries"] = [
        contract_entries.get(contract_id, source_contract_entries.get(contract_id, {"id": contract_id, "resolved": False}))
        for contract_id in row["contract_ids"]
    ]
    if not row.get("is_off_process"):
        row["ledger_comparison"] = ledger_annotations.get(("flow", row.get("row_id")), {})
    return row


def _contract_ids(value: Any) -> list[str]:
    raw = value
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except json.JSONDecodeError as exc:
            raise ReadModelUnavailable("contract attribution JSON is malformed") from exc
    if not isinstance(raw, list):
        raise ReadModelUnavailable("contract attribution is malformed")
    return list(dict.fromkeys(_text(item) for item in raw if _text(item)))



def build_project_view_native(payload, view_key, *, expected_hash, expected_org_id, expected_project_id,
                              content_hash_schema="snapshot_canonical.v1"):
    """Verify one project generation before constructing any requested display."""
    from copy import deepcopy

    from costflow.services.cost_summary_detail import build_cost_summary_detail
    from costflow.services.project_fact_payment import (
        payment_widget_from_facts,
        project_payment_facts,
    )
    from costflow.services.project_facts import (
        VIEW_KEYS,
        project_native_metadata,
        unpack_project_facts,
    )

    if view_key not in VIEW_KEYS:
        raise ReadModelUnavailable("project facts view is unsupported")
    scope = unpack_project_facts(payload, expected_hash=expected_hash, content_hash_schema=content_hash_schema, expected_org_id=expected_org_id,
                                 expected_project_id=expected_project_id)
    # Derive display only after the published facts passed their original hash.
    from costflow.services.contract_display import published_allocation_basis

    scope = {**scope, "flows": [{**flow, "projection_split_basis": published_allocation_basis(flow)}
                              for flow in scope.get("flows") or ()]}
    context = payload.get("presentation_context") or {}
    native = {
        **deepcopy(project_native_metadata(payload)),
        **deepcopy(dict((context.get("by_view") or {}).get(view_key) or {})),
        "view_key": view_key, "schema_version": payload["schema_version"],
        "project_id": payload["project_id"], "project_ids": [payload["project_id"]],
        "projection_revision": payload["revision"], "component_revisions": dict(payload["component_revisions"]),
        "source_complete": True, "complete": True, "has_more": False,
    }
    if view_key == "cost_code":
        rows = _build_cost_code_rows(scope)
    elif view_key == "fee_category":
        rows = _build_fee_category_rows(scope)
    elif view_key == "supplier":
        rows = build_subject_supplier_rows(scope, payload.get("supplier_masters") or [])
    elif view_key == "cost_summary_detail":
        rows = build_cost_summary_detail(scope, payload.get("profile") or {})
    elif view_key == "cost_summary":
        rows = [{"row_key": str(row["project_id"]), "values": dict(row.get("values") or {})}
                for row in scope.get("project_financial_rows") or ()]
    else:
        rows = []
        payment = project_payment_facts(payload)
        widget = payment_widget_from_facts(payment)
        project = payload["project_id"]
        names = widget.get("project_names")
        # Older verified facts omitted original-name groups from the master-only
        # payment directory. Derive only this scope's label on a display copy;
        # keep the published facts, existing labels and coverage checks intact.
        if (project.startswith("raw:") and project[4:] and project[4:] == project[4:].strip()
                and tuple(payment.get("project_ids") or ()) == (project,)
                and isinstance(names, Mapping) and project not in names):
            widget = {**widget, "project_names": {**names, project: project[4:]}}
        native["widget_payload"] = widget
    native["rows"] = [{key: value for key, value in row.items() if key != "_sort_key"} for row in rows]
    native["total_count"] = len(rows)
    native["empty_authority_verified"] = not rows
    native["contract_links"] = deepcopy(dict(payload.get("contract_links") or {}))
    return native


def _p1_presenter_rows(
    scope: Mapping[str, Any],
    *,
    view_key: str,
) -> tuple[list[Any], dict[str, dict[str, Any]]]:
    """Run the shipping P1 presenter over the exact Cloud projection inputs."""

    from types import SimpleNamespace

    from costflow.cost_code import CostCodeEntry, CostCodeIndex
    from costflow.project_map import ProjectIndex, ProjectResolver, make_project
    from costflow.schema import Record
    from costflow.split_engine import SplitRow
    from costflow.views import presenter
    from costflow.views.grid_columns import ViewMode

    cost_codes = CostCodeIndex(
        [
            CostCodeEntry(
                code=_text(row.get("code")),
                description=_text(row.get("description")),
                desc_zh=_text(row.get("desc_zh")),
                scope_en=_text(row.get("scope_en")),
                scope_zh=_text(row.get("scope_zh")),
                level=_int(row.get("level")) or 3,
                sort_index=_int(row.get("sort_index")),
            )
            for row in sorted(
                scope.get("cost_code_rows") or (),
                key=lambda item: (
                    _text(item.get("code")),
                    _text(item.get("description")).casefold(),
                    _text(item.get("desc_zh")).casefold(),
                    _int(item.get("sort_index")),
                ),
            )
            if _text(row.get("code"))
        ]
    )

    flows = [dict(row) for row in scope.get("flows") or ()]
    records: list[Record] = []
    record_by_identity: dict[tuple[str, str], Record] = {}
    rows_by_record: dict[int, list[SplitRow]] = defaultdict(list)
    flow_by_row_id: dict[str, dict[str, Any]] = {}
    for flow in flows:
        # The legacy presenter gates an entire Record. Apply the authoritative
        # leaf decision first so one excluded sibling cannot hide its source.
        if _text(flow.get("include_in_dynamic")).lower() in {"no", "false", "0", "否"}:
            continue
        source_key = _text(flow.get("source_key"))
        record_key = _text(flow.get("record_key"))
        row_id = _text(flow.get("row_id"))
        record_id = _int(flow.get("record_id"))
        identity = (source_key, record_key)
        if not all((*identity, row_id)) or record_id <= 0:
            raise ReadModelUnavailable("P1 presenter source identity is incomplete")
        record = record_by_identity.get(identity)
        effective = {
            "amount": flow.get("flow_amount"),
            "flow_type": flow.get("flow_type"),
            "status": flow.get("flow_status"),
            "request_no": flow.get("request_no"),
            "desc_reason": flow.get("flow_reason"),
            "desc_details": flow.get("flow_details"),
            "desc_project": flow.get("flow_project"),
            "payer": flow.get("payer"),
            "payee": flow.get("payee"),
            "has_attachment": flow.get("has_attachment"),
            "attachment_count": flow.get("attachment_count"),
            "url": flow.get("attachment"),
            "remark": flow.get("remark"),
        }
        if record is None:
            record = Record(
                record_id=record_id,
                excel_row=_int(flow.get("source_row")),
                raw=dict(effective),
                effective=dict(effective),
                record_key=record_key,
                derived={
                    "include_in_dynamic": _text(flow.get("include_in_dynamic")),
                    "recognized_vendor_id": _text(flow.get("vendor_id")),
                    "recognized_vendor_name": _text(flow.get("vendor_name")),
                    "recognized_vendor_state": _text(flow.get("vendor_state")),
                    **({"vendor_recognition_schema_version": flow["vendor_recognition_schema_version"]}
                       if flow.get("vendor_recognition_schema_version") else {}),
                    "is_off_process": bool(flow.get("is_off_process")),
                    "off_process_id": _text(flow.get("off_process_id")),
                },
            )
            records.append(record)
            record_by_identity[identity] = record
        elif record.record_id != record_id:
            raise ReadModelUnavailable("P1 presenter record scope is ambiguous")
        if row_id in flow_by_row_id:
            raise ReadModelUnavailable("P1 presenter split identity is duplicated")
        split = SplitRow(
            row_id=row_id,
            record_id=record_id,
            parent_row_id=_text(flow.get("parent_row_id")) or None,
            level=_int(flow.get("level")),
            sort_order=_int(flow.get("sort_order")),
            project_name=_text(flow.get("project_name")),
            cost_code=_text(flow.get("cost_code")),
            split_amount=_to_float(flow.get("split_amount")),
            split_basis=_text(flow.get("projection_split_basis") or flow.get("split_basis")),
            warning_flags=_string_values(flow.get("warning_flags")),
            is_user_modified=bool(flow.get("is_user_modified")),
            recognized_project_id=_text(
                flow.get("recognized_project_id") or flow.get("project_id")
            ),
            recognized_project_state=_text(flow.get("recognized_project_state")),
            recognized_project_name=_text(flow.get("recognized_project_name")),
            recognized_cost_code=(
                dictionary_cost_code(_text(flow.get("recognized_cost_code")), cost_codes)
                or UNCATEGORIZED_COST_CODE_BUCKET_ID
            ),
            recognized_cost_code_state=_text(flow.get("recognized_cost_code_state")),
            recognized_cost_code_desc=_text(flow.get("recognized_cost_code_desc")),
            contract_allocation=dict(flow.get("contract_allocation") or {}),
            is_off_process=bool(flow.get("is_off_process")),
        )
        rows_by_record[record_id].append(split)
        flow_by_row_id[row_id] = flow
    if set(rows_by_record) != {record.record_id for record in records}:
        raise ReadModelUnavailable("P1 presenter record projection is incomplete")
    for record_rows in rows_by_record.values():
        record_rows.sort(key=lambda item: (item.sort_order, item.row_id))

    project_resolver = ProjectResolver(
        ProjectIndex(
            [
                make_project(
                    _text(row.get("project_id")),
                    _text(row.get("project_name")),
                    project_number=_text(row.get("project_number"))
                    or _text(row.get("project_id")),
                )
                for row in scope.get("project_master_rows") or ()
                if _text(row.get("project_id")) and _text(row.get("project_name"))
            ]
        )
    )
    # Contract attribution is already authoritative on each Total Flow leaf.
    # The Cost Code presenter receives no matcher input: downstream views may
    # format and aggregate those leaves, but must never recognize them again.
    contracts_by_row: dict[str, dict[str, Any]] = {}
    presenter.set_contract_match_context()
    engine = SimpleNamespace(
        rows_by_record=rows_by_record,
        all_rows={
            split.row_id: split for record_rows in rows_by_record.values() for split in record_rows
        },
    )
    mode = ViewMode.COST_CODE if view_key == "cost_code" else ViewMode.FEE_CATEGORY
    return (
        presenter.build_rows(
            records,
            engine,
            cost_codes,
            view_mode=mode,
            contracts_by_row=contracts_by_row,
            project_resolver=project_resolver,
            project_budgets_by_code=dict(scope.get("project_budgets_by_code") or {}),
        ),
        flow_by_row_id,
    )

def _string_values(value: Any) -> list[str]:
    raw = value
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = [raw]
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)):
        return []
    return [_text(item) for item in raw if _text(item)]

def _attributed_contract_display(values: Mapping[str, Any]) -> str:
    from costflow.services.contract_display import attributed_contract_text

    return attributed_contract_text(values)

def _empty_cost_code_source_values() -> dict[str, Any]:
    return {
        "source_key": "",
        "record_key": "",
        "record_id": -1,
        "project_id": "",
        "project_name": "",
        "recognized_project_name": "",
        "request_no": "",
        "flow_url": "",
        "flow_type": "",
        "flow_status": "",
        "vendor_name": "",
        "recognized_vendor_name": "",
        "flow_reason": "",
        "flow_details": "",
        "flow_project": "",
        "flow_detail_semantic": False,
        "flow_cost_code": "",
        "flow_cost_code_description": "",
        "recognized_cost_code": "",
        "recognized_cost_code_desc": "",
        "recognized_cost_code_description": "",
        "include_in_dynamic": "",
        "_source_include_in_dynamic": "",
        "payer": "",
        "payee": "",
        "has_attachment": False,
        "attachment_count": 0,
        "attachment": "",
        "_source_attachment": "",
        "split_row_type": "",
        "split_basis": "",
        "remark": "",
        "contract_ids": [],
    }

def _cost_code_source_values(flow: Mapping[str, Any]) -> dict[str, Any]:
    source_project_name = _text(flow.get("project_name"))
    source_flow_project = _text(flow.get("flow_project"))
    process_project_name = source_flow_project or source_project_name
    recognized_project_name = _text(flow.get("recognized_project_name"))
    return {
        "source_key": _text(flow.get("source_key")),
        "record_key": _text(flow.get("record_key")),
        "record_id": _int(flow.get("record_id")),
        "project_ids": [
            _text(value)
            for value in (
                flow.get("record_project_ids")
                or flow.get("project_ids")
                or ()
            )
            if _text(value)
        ],
        "project_id": _text(flow.get("project_id")),
        "recognized_project_id": _text(
            flow.get("recognized_project_id") or flow.get("project_id")
        ),
        "row_revision": _int(flow.get("row_revision") or flow.get("output_revision")),
        "cell_state_revision": _int(flow.get("cell_state_revision")),
        "remark_state_revision": _int(flow.get("remark_state_revision")),
        "contract_override_revision": _int(flow.get("contract_override_revision")),
        "allocation_line_id": _text(flow.get("allocation_line_id")),
        "allocation_assignment_revision": _int(flow.get("allocation_assignment_revision")),
        "vendor_override_revision": _int(flow.get("vendor_override_revision")),
        "flow_amount_override_revision": _int(
            flow.get("flow_amount_override_revision")
        ),
        # These source fields are immutable lineage evidence.  Project scoping
        # is carried by project_id; it must never replace the visible source
        # project name in a downstream analysis view.
        "_source_project_name": source_project_name,
        "_source_flow_project": source_flow_project,
        "project_name": process_project_name,
        "recognized_project_name": recognized_project_name,
        "request_no": _text(flow.get("request_no")),
        "flow_url": _text(flow.get("flow_url") or flow.get("url") or flow.get("attachment")),
        "flow_type": _text(flow.get("flow_type")),
        "flow_status": _text(flow.get("flow_status")),
        "vendor_name": _text(flow.get("vendor_name")),
        "recognized_vendor_name": _text(flow.get("vendor_name")),
        **({"vendor_recognition_schema_version": flow["vendor_recognition_schema_version"],
            "vendor_state": _text(flow.get("vendor_state"))} if flow.get("vendor_recognition_schema_version") else {}),
        "vendor_id": _text(flow.get("vendor_id")),
        "flow_reason": _text(flow.get("flow_reason")),
        "flow_details": _text(flow.get("flow_details")),
        "flow_project": source_flow_project,
        "flow_detail_semantic": not bool(flow.get("is_off_process")),
        "is_off_process": bool(flow.get("is_off_process")),
        "off_process_id": _text(flow.get("off_process_id")),
        "ledger_comparison": dict(flow.get("ledger_comparison") or {}),
        "flow_cost_code": _text(flow.get("flow_cost_code")),
        "flow_cost_code_description": _text(flow.get("flow_cost_code_description")),
        "flow_cost_code_all_matched": bool(flow.get("flow_cost_code_all_matched")),
        "recognized_cost_code": _text(flow.get("recognized_cost_code")),
        "recognized_cost_code_desc": _text(flow.get("recognized_cost_code_desc")),
        "recognized_cost_code_description": _text(
            flow.get("recognized_cost_code_description")
        ),
        "include_in_dynamic": _text(flow.get("include_in_dynamic")),
        "_source_include_in_dynamic": _text(flow.get("include_in_dynamic")),
        "payer": _text(flow.get("payer")),
        "payee": _text(flow.get("payee")),
        "has_attachment": flow.get("has_attachment"),
        "attachment_count": _int(flow.get("attachment_count")),
        "attachment": _text(flow.get("attachment")),
        "_source_attachment": _text(flow.get("attachment")),
        "split_row_type": _text(flow.get("split_row_type")),
        "split_basis": _text(flow.get("projection_split_basis") or flow.get("split_basis")),
        "remark": _text(flow.get("remark")),
        "contract_ids": list(flow.get("contract_ids") or ()),
        "attributed_contract_entries": list(flow.get("attributed_contract_entries") or ()),
    }

def _grid_row_presentation_values(row: Any) -> dict[str, Any]:
    """Preserve the released presenter styling across the runtime wire seam.

    The presenter is the authority for hierarchy, recognition, edited/error
    cells and their explanatory tooltips.  Reconstructing only its text cells
    makes distinct business states look identical in the cloud runtime.
    """

    return {
        "background": _text(getattr(row, "background", "")),
        "cell_backgrounds": dict(getattr(row, "cell_backgrounds", {}) or {}),
        "cell_fg": dict(getattr(row, "cell_fg", {}) or {}),
        "cell_bold": sorted(str(value) for value in (getattr(row, "cell_bold", set()) or set())),
        "tooltips": dict(getattr(row, "tooltips", {}) or {}),
    }

def _build_cost_code_rows(scope: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not scope.get("flows"):
        return _build_empty_flow_cost_code_rows(scope)
    presenter_rows, flow_by_row_id = _p1_presenter_rows(scope, view_key="cost_code")
    entries = dict(scope.get("entries") or {})
    facts = dict(scope.get("facts") or {})
    contracts = dict(scope.get("contract_displays") or {})
    override_revisions = dict(scope.get("cost_code_override_revisions") or {})
    rows: list[dict[str, Any]] = []
    group_stack: dict[int, str] = {}
    header_values: dict[str, dict[str, Any]] = {}
    for index, row in enumerate(presenter_rows):
        source_row_id = _text(row.row_id)
        is_group = bool(row.is_group)
        if is_group:
            code = _text(row.raw_cells.get("cc_code"))
            if not code and source_row_id.startswith("cc-"):
                code = source_row_id[3:]
            if code != UNCATEGORIZED_COST_CODE_BUCKET_ID:
                code = _scope_cost_code(code, entries)
                if code == "(unrecognized)":
                    code = UNCATEGORIZED_COST_CODE_BUCKET_ID
            level = _int(row.cost_code_level) or 3
            ancestors = code_ancestors(code)
            if ancestors:
                parent_key = ""
                for ancestor in ancestors:
                    candidate_key = f"scope:{ancestor}"
                    candidate = header_values.get(candidate_key)
                    if candidate is not None and (
                        _int(candidate.get("cost_code_level")) == level - 1
                    ):
                        parent_key = candidate_key
                        break
            else:
                lower_levels = [known for known in group_stack if known < level]
                parent_key = f"scope:{group_stack[max(lower_levels)]}" if lower_levels else ""
            group_stack = {
                known: known_code for known, known_code in group_stack.items() if known < level
            }
            group_stack[level] = code
            header_key = f"scope:{code}"
            if header_key in header_values:
                # The frozen presenter can emit a legacy display alias as a
                # second group header (for example ``001-2100 Allowances``)
                # after the canonical company-dictionary row.  Both represent
                # the same Cost Code authority.  Keep one canonical header and
                # let following detail rows resolve to it instead of publishing
                # duplicate runtime row identities.
                continue
            entry = entries.get(code, {})
            fact_key = (
                "(unrecognized)"
                if code == UNCATEGORIZED_COST_CODE_BUCKET_ID
                else code
            )
            fact = dict(facts.get(fact_key) or {})
            if not fact:
                raise ReadModelUnavailable(
                    f"project rollup cost-code fact is missing for {code or '(empty)'}"
                )
            contract = dict(contracts.get(code) or {})
            footer_own = {
                "bg_amount": _to_float(fact.get("own_budget_amount")),
                "subject_incurred_dynamic_cost": _to_float(
                    fact.get("footer_incurred_amount")
                ),
                "subject_unincurred_dynamic_cost": _to_float(
                    fact.get("footer_pending_amount")
                ),
                "subject_dynamic_cost": _to_float(fact.get("footer_dynamic_amount")),
                "subject_budget_overrun": _to_float(fact.get("footer_budget_overrun")),
                "subject_budget_surplus": _to_float(fact.get("footer_budget_surplus")),
                "subject_contract_amount": _to_float(
                    fact.get("own_contract_amount")
                ),
            }
            values = {
                "row_kind": "header",
                "parent_row_key": parent_key,
                "row_id": source_row_id,
                "level": int(row.level),
                "cost_code_level": level,
                "is_group": True,
                "merge_group": _text(row.merge_group),
                "shared_columns": sorted(COST_CODE_SHARED_COLUMNS),
                "span_overrides": dict(row.span_overrides),
                "default_collapsed": bool(row.default_collapsed),
                "scope_cost_code": code,
                "scope_cost_code_key": code,
                "cost_code_key": code,
                "cost_code_description": _text(entry.get("description")),
                "cost_code_description_zh": _text(entry.get("desc_zh")),
                "bg_amount": _fmt_amount(fact.get("budget_amount")),
                "subject_dynamic_cost": _fmt_amount(fact.get("dynamic_amount")),
                "subject_incurred_dynamic_cost": _fmt_amount(fact.get("incurred_amount")),
                "incurred_manual_active": bool(fact.get("incurred_manual_active")),
                "automatic_incurred_amount": fact.get("automatic_incurred_amount"),
                "subject_unincurred_dynamic_cost": _fmt_optional_amount(
                    fact.get("pending_amount")
                ),
                "subject_unincurred_remark": _text(fact.get("pending_remark")),
                "pending_children_mismatch": bool(
                    fact.get("pending_children_mismatch")
                ),
                "cost_code_override_revisions": {
                    field_key: _int(override_revisions.get((code, field_key)))
                    for field_key in (
                        "incurred",
                        "incurred_manual",
                        "unincurred",
                        "unincurred_remark",
                    )
                },
                "subject_budget_overrun": _fmt_optional_amount(
                    fact.get("budget_overrun")
                ),
                "subject_budget_surplus": _fmt_optional_amount(
                    fact.get("budget_surplus")
                ),
                "subject_contract_names": _text(contract.get("names")),
                "subject_contract_amount": _text(contract.get("amount")),
                "subject_contract_commitment": _to_float(footer_own.get("subject_contract_amount")),
                "footer_own": footer_own,
                "flow_count": 0,
                "flow_amount": _text(row.cells.get("flow_amount")),
                "split_amount": _text(row.cells.get("split_amount")),
                **_empty_cost_code_source_values(),
                **{
                    field: _display_text(row.cells.get(field)) for field in COST_CODE_DISPLAY_FIELDS
                },
                **_grid_row_presentation_values(row),
                "subject_contract_entries": list(contract.get("entries") or ()),
                "subject_contract_summary_mode": _text(contract.get("summary_mode")),
                "subject_contract_count": _int(contract.get("count")),
                "_exact_p1_display": True,
                "__budget_detail": list(row.raw_cells.get("__budget_detail") or ()),
            }
            # The display-field expansion above intentionally preserves every
            # released non-financial presenter cell.  Re-apply the persisted
            # rollup authority last so that a populated Flow scope cannot
            # overwrite budget/dynamic facts with the legacy local presenter.
            values.update(
                {
                    "bg_amount": _fmt_amount(fact.get("budget_amount")),
                    "subject_dynamic_cost": _fmt_amount(fact.get("dynamic_amount")),
                    "subject_incurred_dynamic_cost": _fmt_amount(
                        fact.get("incurred_amount")
                    ),
                    "subject_unincurred_dynamic_cost": _fmt_optional_amount(
                        fact.get("pending_amount")
                    ),
                    "subject_unincurred_remark": _text(fact.get("pending_remark")),
                    "subject_budget_overrun": _fmt_optional_amount(
                        fact.get("budget_overrun")
                    ),
                    "subject_budget_surplus": _fmt_optional_amount(
                        fact.get("budget_surplus")
                    ),
                    "subject_contract_names": _text(contract.get("names")),
                    "subject_contract_amount": _text(contract.get("amount")),
                }
            )
            if code == UNCATEGORIZED_COST_CODE_BUCKET_ID:
                # Keep the released display field intact for 2.2.3 clients;
                # new clients consume the additive semantic key above.
                values["cc_code"] = _LEGACY_UNCATEGORIZED_COST_CODE
            header_values[header_key] = values
            rows.append(
                {
                    "_sort_key": f"{index:08d}",
                    "row_key": header_key,
                    "section": (
                        "unmatched_scope"
                        if code == UNCATEGORIZED_COST_CODE_BUCKET_ID
                        else "confirmed"
                    ),
                    "group_key": code,
                    "values": values,
                }
            )
            continue

        flow = flow_by_row_id.get(source_row_id)
        if flow is None:
            raise ReadModelUnavailable("P1 presenter emitted an unbound Cost Code detail row")
        parent_key = _cost_code_parent_key(row.merge_group, entries)
        parent = header_values.get(parent_key)
        if parent is None:
            raise ReadModelUnavailable("P1 presenter Cost Code hierarchy is incomplete")
        values = {
            **parent,
            "row_kind": "detail",
            "parent_row_key": parent_key,
            "row_id": source_row_id,
            "level": int(row.level),
            "cost_code_level": int(row.cost_code_level),
            "is_group": False,
            # A legacy presenter alias may be the source row's merge label,
            # while the runtime hierarchy is keyed by the canonical company
            # dictionary code.  Geometry and identity must follow the same
            # canonical parent, not the historical display alias.
            "merge_group": _text(parent.get("merge_group")),
            "shared_columns": sorted(
                COST_CODE_SHARED_COLUMNS
                | (COST_CODE_SOURCE_SHARED_COLUMNS if int(row.level) == 3 else frozenset())
            ),
            "span_overrides": dict(parent.get("span_overrides") or {}),
            "default_collapsed": bool(row.default_collapsed),
            "bg_amount": parent["bg_amount"],
            "subject_dynamic_cost": parent["subject_dynamic_cost"],
            "subject_incurred_dynamic_cost": parent["subject_incurred_dynamic_cost"],
            "subject_unincurred_dynamic_cost": "",
            "subject_unincurred_remark": _text(row.cells.get("subject_unincurred_remark")),
            "subject_budget_overrun": "",
            "subject_budget_surplus": "",
            "subject_contract_names": parent["subject_contract_names"],
            "subject_contract_amount": parent["subject_contract_amount"],
            "subject_contract_commitment": 0.0,
            "footer_own": {},
            "flow_count": 0 if flow.get("is_off_process") else 1,
            "flow_amount": _text(row.cells.get("flow_amount")),
            "split_amount": _text(row.cells.get("split_amount")),
            **_cost_code_source_values(flow),
            **{field: _display_text(row.cells.get(field)) for field in COST_CODE_DISPLAY_FIELDS},
            **_grid_row_presentation_values(row),
            "_exact_p1_display": True,
        }
        scoped_source = _cost_code_source_values(flow)
        # The merged budget cells open their header's detail list.  Keep that
        # list once per code instead of repeating it on every flow split.
        values.pop("__budget_detail", None)
        scoped_flow_project = _text(scoped_source.get("flow_project"))
        # Presenter output owns formatting only.  Rebind all project-facing
        # business values to the exact total-flow DTO so this view cannot
        # re-recognize or rewrite source/recognized project fields.
        values.update(
            {
                key: scoped_source[key]
                for key in (
                    "_source_project_name",
                    "_source_flow_project",
                    "project_name",
                    "recognized_project_name",
                    "flow_project",
                    "flow_url",
                    "remark",
                    "include_in_dynamic",
                    "_source_include_in_dynamic",
                    "vendor_id",
                    "vendor_name",
                    "recognized_vendor_name",
                )
            }
        )
        if scoped_source.get("vendor_recognition_schema_version"):
            values["vendor_recognition_schema_version"] = scoped_source["vendor_recognition_schema_version"]
            values["vendor_state"] = scoped_source["vendor_state"]
        flow_code = _text(scoped_source.get("flow_cost_code"))
        flow_code_description = _text(
            scoped_source.get("flow_cost_code_description")
        )
        recognized_code = _text(scoped_source.get("recognized_cost_code"))
        recognized_code_description = _text(
            scoped_source.get("recognized_cost_code_description")
        )
        values.update(
            {
                # These visible cells are formatting-only aliases of the same
                # canonical leaf used by Total Flow. The downstream Cost Code
                # presenter must never substitute its own recognition result.
                "sw_cost_code": (
                    f"{flow_code} {flow_code_description}"
                    if flow_code and flow_code_description
                    else flow_code
                ),
                "recognized_cost_code": (
                    f"{recognized_code} {recognized_code_description}"
                    if recognized_code and recognized_code_description
                    else recognized_code
                ),
                "flow_cost_code": flow_code,
                "flow_cost_code_description": flow_code_description,
                "recognized_cost_code_key": recognized_code,
                "recognized_cost_code_description": recognized_code_description,
                "attributed_contract": _attributed_contract_display(scoped_source),
            }
        )
        values["flow_detail"] = "\n".join(
            item
            for item in (
                _text(flow.get("flow_reason")),
                _text(flow.get("flow_details")),
                scoped_flow_project,
            )
            if item
        )
        values.update(
            {
                field: parent[field]
                for field in (
                    "bg_amount",
                    "subject_dynamic_cost",
                    "subject_incurred_dynamic_cost",
                    "subject_contract_names",
                    "subject_contract_amount",
                )
            }
        )
        # Summary-only cells belong to Cost Code headers.  Presenter aliases
        # and the authoritative parent rebind above must never copy them onto
        # a Flow or split detail row.
        values.update(
            {
                "subject_unincurred_dynamic_cost": "",
                "subject_budget_overrun": "",
                "subject_budget_surplus": "",
            }
        )
        # The frozen presenter can still carry a historical display alias
        # (for example ``001-2100 Allowances``) after the row has resolved to
        # the canonical ``01-21-0000`` authority bucket.  A detail row must
        # display the same Cost Code identity as its canonical parent.  The
        # source-specific fields below continue to preserve the original
        # imported text for diagnostics.
        values.update(
            {
                "cc_code": parent.get("cc_code", ""),
                "cc_desc_zh": parent.get("cc_desc_zh", ""),
                "cost_code_description": parent.get("cost_code_description", ""),
                "cost_code_description_zh": parent.get(
                    "cost_code_description_zh", ""
                ),
            }
        )
        stable = ":".join(
            (
                values["source_key"],
                values["record_key"],
                source_row_id,
            )
        )
        authority_code = str(flow["scope_cost_code"])
        if authority_code == "(unrecognized)":
            authority_code = UNCATEGORIZED_COST_CODE_BUCKET_ID
        rows.append(
            {
                "_sort_key": f"{index:08d}:{stable}",
                "row_key": f"detail:{parent['scope_cost_code']}:{stable}",
                "authority_row_key": f"detail:{authority_code}:{stable}",
                "section": (
                    "unmatched_scope"
                    if parent["scope_cost_code"] == UNCATEGORIZED_COST_CODE_BUCKET_ID
                    else "confirmed"
                ),
                "group_key": parent["scope_cost_code"],
                "values": values,
            }
        )
    return _ordered_cost_code_rows(rows)


def _ordered_cost_code_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep each subject below its parent, even when dictionary editions have different sort indices."""
    # A legacy alias can make P1 emit a second, late group header.  The
    # duplicate header is suppressed above, but its detail rows previously
    # retained the late presenter position.  That split one canonical group
    # into distant blocks, so merged values appeared beneath unrelated Cost
    # Codes while scrolling.  Rebuild the finite hierarchy from the already
    # authoritative parent_row_key and keep every detail adjacent to its one
    # canonical header.
    headers_by_parent: dict[str, list[dict[str, Any]]] = {}
    details_by_parent: dict[str, list[dict[str, Any]]] = {}
    for item in rows:
        item_values = item.get("values") or {}
        parent_key = _text(item_values.get("parent_row_key"))
        target = (
            headers_by_parent
            if _text(item_values.get("row_kind")) == "header"
            else details_by_parent
        )
        target.setdefault(parent_key, []).append(item)

    ordered: list[dict[str, Any]] = []
    emitted: set[str] = set()

    def append_header(item: dict[str, Any]) -> None:
        row_key = _text(item.get("row_key"))
        if not row_key or row_key in emitted:
            return
        emitted.add(row_key)
        ordered.append(item)
        for detail in details_by_parent.get(row_key, ()):
            detail_key = _text(detail.get("row_key"))
            if detail_key and detail_key not in emitted:
                emitted.add(detail_key)
                ordered.append(detail)
        for child in headers_by_parent.get(row_key, ()):
            append_header(child)

    for root in headers_by_parent.get("", ()):
        append_header(root)
    # Preserve observability if malformed historical data contains an orphan;
    # normal verified snapshots do not enter this fail-safe branch.
    for item in rows:
        item_key = _text(item.get("row_key"))
        if item_key in emitted:
            continue
        if _text((item.get("values") or {}).get("row_kind")) == "header":
            append_header(item)
        else:
            emitted.add(item_key)
            ordered.append(item)
    for position, item in enumerate(ordered):
        item["_sort_key"] = f"{position:08d}"
    return ordered

def _build_empty_flow_cost_code_rows(scope: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Render authoritative budget facts when a project legitimately has no Flow rows."""

    entries = dict(scope.get("entries") or {})
    facts = dict(scope.get("facts") or {})
    contracts = dict(scope.get("contract_displays") or {})
    override_revisions = dict(scope.get("cost_code_override_revisions") or {})
    codes = sorted(facts, key=lambda code: _cost_code_sort_key(code, entries))
    budget_presenter_rows = {}
    if scope.get("project_budgets_by_code"):
        budget_presenter_rows = {
            _text(row.raw_cells.get("cc_code")): row
            for row in _p1_presenter_rows(scope, view_key="cost_code")[0]
            if row.is_group
        }
    rows: list[dict[str, Any]] = []
    for index, code in enumerate(codes):
        fact = dict(facts[code])
        entry = entries.get(code, {})
        unmatched = code == "(unrecognized)"
        display_code = "" if unmatched else code
        level = 1 if unmatched else (_int(fact.get("level")) or 3)
        parent_code = ""
        for ancestor in code_ancestors(code):
            ancestor_fact = dict(facts.get(ancestor) or {})
            ancestor_level = _int(ancestor_fact.get("level")) or 3
            if ancestor_fact and ancestor_level == level - 1:
                parent_code = ancestor
                break
        pending = _to_float(fact.get("footer_pending_amount"))
        overrun = _to_float(fact.get("footer_budget_overrun"))
        surplus = _to_float(fact.get("footer_budget_surplus"))
        own_incurred = _to_float(fact.get("footer_incurred_amount", fact.get("own_incurred_amount")))
        contract = contracts.get(
            code,
            {"names": "", "amount": "", "commitment": 0.0},
        )
        values = {
            "row_kind": "header",
            "parent_row_key": f"scope:{parent_code}" if parent_code else "",
            "row_id": f"cc-{display_code or '__unmatched__'}",
            "level": 0,
            "cost_code_level": level,
            "is_group": True,
            "merge_group": f"cc-{display_code or '__unmatched__'}",
            "shared_columns": sorted(COST_CODE_SHARED_COLUMNS),
            "span_overrides": {
                field: f"bgcc-{display_code or '__unmatched__'}"
                for field in sorted(COST_CODE_BUDGET_SPAN_FIELDS)
            },
            "default_collapsed": False,
            "scope_cost_code": display_code,
            "scope_cost_code_key": (
                UNCATEGORIZED_COST_CODE_BUCKET_ID if unmatched else display_code
            ),
            "cost_code_key": (
                UNCATEGORIZED_COST_CODE_BUCKET_ID if unmatched else display_code
            ),
            "cost_code_description": _text(entry.get("description")),
            "cost_code_description_zh": _text(entry.get("desc_zh")),
            "bg_amount": _fmt_amount(fact.get("budget_amount")),
            "subject_dynamic_cost": _fmt_amount(fact.get("dynamic_amount")),
            "subject_incurred_dynamic_cost": _fmt_amount(fact.get("incurred_amount")),
            "incurred_manual_active": bool(fact.get("incurred_manual_active")),
            "automatic_incurred_amount": fact.get("automatic_incurred_amount"),
            "subject_unincurred_dynamic_cost": _fmt_optional_amount(
                fact.get("pending_amount")
            ),
            "subject_unincurred_remark": _text(fact.get("pending_remark")),
            "pending_children_mismatch": bool(
                fact.get("pending_children_mismatch")
            ),
            "cost_code_override_revisions": {
                field_key: _int(override_revisions.get((code, field_key)))
                for field_key in (
                    "incurred",
                    "incurred_manual",
                    "unincurred",
                    "unincurred_remark",
                )
            },
            "subject_budget_overrun": _fmt_optional_amount(
                fact.get("budget_overrun")
            ),
            "subject_budget_surplus": _fmt_optional_amount(
                fact.get("budget_surplus")
            ),
            "subject_contract_names": _text(contract.get("names")),
            "subject_contract_amount": _text(contract.get("amount")),
            "subject_contract_entries": list(contract.get("entries") or ()),
            "subject_contract_summary_mode": _text(contract.get("summary_mode")),
            "subject_contract_count": _int(contract.get("count")),
            "subject_contract_commitment": _to_float(fact.get("own_contract_amount")),
            "footer_own": {
                "bg_amount": _to_float(fact.get("own_budget_amount")),
                "subject_incurred_dynamic_cost": own_incurred,
                "subject_unincurred_dynamic_cost": pending,
                "subject_dynamic_cost": _to_float(fact.get("footer_dynamic_amount")),
                "subject_budget_overrun": overrun,
                "subject_budget_surplus": surplus,
                "subject_contract_amount": _to_float(fact.get("own_contract_amount")),
            },
            "flow_count": 0,
            "flow_amount": "",
            "split_amount": "",
            **_empty_cost_code_source_values(),
            **{field: "" for field in COST_CODE_DISPLAY_FIELDS},
            "_exact_p1_display": True,
        }
        # Explicit authority values win over the empty display-field defaults.
        values.update(
            {
                "cc_code": display_code or _LEGACY_UNCATEGORIZED_COST_CODE,
                "cc_desc_zh": _text(entry.get("desc_zh")),
                "scope_cost_code": display_code,
                "cost_code_description": _text(entry.get("description")),
                "cost_code_description_zh": _text(entry.get("desc_zh")),
                "bg_amount": _fmt_amount(fact.get("budget_amount")),
                "subject_dynamic_cost": _fmt_amount(fact.get("dynamic_amount")),
                "subject_incurred_dynamic_cost": _fmt_amount(fact.get("incurred_amount")),
                "incurred_manual_active": bool(fact.get("incurred_manual_active")),
                "automatic_incurred_amount": fact.get("automatic_incurred_amount"),
                "subject_unincurred_dynamic_cost": _fmt_optional_amount(
                    fact.get("pending_amount")
                ),
                "subject_unincurred_remark": _text(fact.get("pending_remark")),
                "subject_budget_overrun": _fmt_optional_amount(
                    fact.get("budget_overrun")
                ),
                "subject_budget_surplus": _fmt_optional_amount(
                    fact.get("budget_surplus")
                ),
                "subject_contract_names": _text(contract.get("names")),
                "subject_contract_amount": _text(contract.get("amount")),
            }
        )
        budget_row = budget_presenter_rows.get(code)
        if budget_row is not None:
            for field in ("bg_item", "bg_desc", "bg_qty", "bg_unit", "bg_price", "bg_remark"):
                values[field] = _display_text(budget_row.cells.get(field))
            values["__budget_detail"] = list(budget_row.raw_cells.get("__budget_detail") or ())
        rows.append(
            {
                "_sort_key": f"{index:08d}",
                "row_key": f"scope:{display_code or '__unmatched__'}",
                "section": "unmatched_scope" if unmatched else "confirmed",
                "group_key": display_code or "__unmatched__",
                "values": values,
            }
        )
    return _ordered_cost_code_rows(rows)

def _build_fee_category_rows(scope: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not scope.get("flows"):
        return _build_empty_flow_fee_category_rows(scope)
    presenter_rows, _flow_by_row_id = _p1_presenter_rows(
        scope,
        view_key="fee_category",
    )
    entries = dict(scope.get("entries") or {})
    rows: list[dict[str, Any]] = []
    header_values: dict[str, dict[str, Any]] = {}
    from costflow.cost_logic import fee_category_key, fee_category_legacy_value

    for index, row in enumerate(presenter_rows):
        category = fee_category_key(row.raw_cells.get("fee_category"))
        legacy_category = fee_category_legacy_value(category)
        if row.is_group:
            header_key = f"fee:{category}"
            values = {
                "row_kind": "header",
                "parent_row_key": "",
                "row_id": _text(row.row_id),
                "record_id": -1,
                "level": int(row.level),
                "cost_code_level": int(row.cost_code_level),
                "is_group": True,
                "merge_group": header_key,
                "shared_columns": ["fee_category"],
                "span_overrides": {},
                "default_collapsed": bool(row.default_collapsed),
                "footer_own": {},
                "source_key": "",
                "record_key": "",
                "fee_category": legacy_category,
                "fee_category_key": category,
                "fee_leaf_code_count": _int(row.raw_cells.get("fee_leaf_code_count")),
                "scope_cost_code": "",
                "cost_code_description": "",
                "cost_code_description_zh": "",
                "fee_budget_amount": _text(row.cells.get("fee_budget_amount")),
                "fee_incurred_dynamic_cost": _text(row.cells.get("fee_incurred_dynamic_cost")),
                "fee_unincurred_dynamic_cost": _text(row.cells.get("fee_unincurred_dynamic_cost")),
                "fee_dynamic_cost": _text(row.cells.get("fee_dynamic_cost")),
                "fee_budget_overrun": _text(row.cells.get("fee_budget_overrun")),
                "fee_budget_surplus": _text(row.cells.get("fee_budget_surplus")),
                **{field: _text(row.cells.get(field)) for field in FEE_CATEGORY_DISPLAY_FIELDS},
                **_grid_row_presentation_values(row),
                "_exact_p1_display": True,
            }
            values["fee_category"] = legacy_category
            if values["fee_leaf_code_count"]:
                values["fee_notes"] = _legacy_fee_leaf_note(
                    values["fee_leaf_code_count"]
                )
            header_values[header_key] = values
            rows.append(
                {
                    "_sort_key": f"{index:08d}",
                    "row_key": header_key,
                    "section": "confirmed",
                    "group_key": category,
                    "values": values,
                }
            )
            continue
        source_row_id = _text(row.row_id)
        prefix = f"fee-{category}-"
        code = source_row_id[len(prefix) :] if source_row_id.startswith(prefix) else ""
        if not code:
            raise ReadModelUnavailable(
                "P1 presenter emitted an unidentified Fee Category detail row"
            )
        header_key = f"fee:{category}"
        header = header_values.get(header_key)
        if header is None:
            raise ReadModelUnavailable("P1 presenter Fee Category hierarchy is incomplete")
        entry = entries.get(code, {})
        values = {
            **header,
            "row_kind": "detail",
            "parent_row_key": header_key,
            "row_id": source_row_id,
            "cost_code_level": int(row.cost_code_level),
            "is_group": False,
            "merge_group": header_key,
            "scope_cost_code": code,
            "scope_cost_code_key": code,
            "cost_code_description": _text(entry.get("description")),
            "cost_code_description_zh": _text(entry.get("desc_zh")),
            "fee_budget_amount": _text(row.cells.get("fee_budget_amount")),
            "fee_incurred_dynamic_cost": _text(row.cells.get("fee_incurred_dynamic_cost")),
            "fee_unincurred_dynamic_cost": _text(row.cells.get("fee_unincurred_dynamic_cost")),
            "fee_dynamic_cost": _text(row.cells.get("fee_dynamic_cost")),
            "fee_budget_overrun": _text(row.cells.get("fee_budget_overrun")),
            "fee_budget_surplus": _text(row.cells.get("fee_budget_surplus")),
            **{field: _text(row.cells.get(field)) for field in FEE_CATEGORY_DISPLAY_FIELDS},
            **_grid_row_presentation_values(row),
            "_exact_p1_display": True,
        }
        values["fee_category"] = legacy_category
        rows.append(
            {
                "_sort_key": f"{index:08d}:{code}",
                "row_key": f"fee:{category}:scope:{code}",
                "section": (
                    "unmatched_scope"
                    if code == UNCATEGORIZED_COST_CODE_BUCKET_ID
                    else "confirmed"
                ),
                "group_key": category,
                "values": values,
            }
        )
    # The presenter remains the authority for released hierarchy styling, but
    # its financial inputs are Flow-only in the Business API process.  Use the
    # persisted project-rollup facts for every amount and include budget-only
    # codes that have no Flow row, then carry over styling where identities
    # coincide.
    presented_by_key = {row["row_key"]: row for row in rows}
    authoritative_rows = _build_empty_flow_fee_category_rows(scope)
    presentation_fields = (
        "background",
        "cell_backgrounds",
        "cell_fg",
        "cell_bold",
        "tooltips",
    )
    for authority_row in authoritative_rows:
        presented = presented_by_key.get(authority_row["row_key"])
        if presented is None:
            continue
        presented_values = dict(presented.get("values") or {})
        authority_values = authority_row["values"]
        for field in presentation_fields:
            if field in presented_values:
                authority_values[field] = presented_values[field]
    return authoritative_rows

def _build_empty_flow_fee_category_rows(scope: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Aggregate the same project-rollup facts used by the empty-flow Cost Code view."""

    from costflow.cost_logic import (
        FEE_CATEGORIES,
        classify_fee_category,
        fee_category_key,
        fee_category_legacy_value,
    )
    entries = dict(scope.get("entries") or {})
    dictionary_codes = {
        _text(row.get("code"))
        for row in scope.get("cost_code_rows") or ()
        if _text(row.get("code"))
    }
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for code, raw_fact in dict(scope.get("facts") or {}).items():
        fact = dict(raw_fact)
        # Recognition snapshots can carry a descriptive hint for a raw code,
        # but only the company dictionary may classify business Cost Codes.
        entry = entries.get(code, {}) if code in dictionary_codes else {}
        category = fee_category_key(
            classify_fee_category(
                "" if code == "(unrecognized)" else code,
                _text(entry.get("description")),
                fact.get("own_contract_amount"),
            )
        )
        if not bool(fact.get("has_own_budget")) and not any(
            _to_float(fact.get(field))
            for field in (
                "own_budget_amount",
                "own_incurred_amount",
                "own_paid_amount",
                "own_contract_amount",
                "row_count",
            )
        ):
            continue
        buckets[category].append(fact)

    rows: list[dict[str, Any]] = []
    for category_index, legacy_category in enumerate(FEE_CATEGORIES):
        category = fee_category_key(legacy_category)
        code_facts = sorted(
            buckets.get(category, ()),
            key=lambda fact: _cost_code_sort_key(_text(fact.get("cost_code")), entries),
        )
        if not code_facts:
            continue
        budget = round(sum(_to_float(f.get("own_budget_amount")) for f in code_facts), 2)
        incurred = round(
            sum(_to_float(f.get("own_incurred_amount")) for f in code_facts), 2
        )
        header_key = f"fee:{category}"
        header_values = {
            "row_kind": "header",
            "parent_row_key": "",
            "row_id": f"fee-{category}",
            "record_id": -1,
            "level": 0,
            "cost_code_level": 1,
            "is_group": True,
            "merge_group": header_key,
            "shared_columns": ["fee_category"],
            "span_overrides": {},
            "default_collapsed": False,
            "footer_own": {},
            "source_key": "",
            "record_key": "",
            "fee_category": category,
            "fee_category_key": category,
            "fee_leaf_code_count": len(code_facts),
            "scope_cost_code": "",
            "cost_code_description": "",
            "cost_code_description_zh": "",
            "fee_budget_amount": _fmt_amount(budget),
            "fee_incurred_dynamic_cost": _fmt_amount(incurred),
            "fee_unincurred_dynamic_cost": "",
            "fee_dynamic_cost": "",
            "fee_budget_overrun": "",
            "fee_budget_surplus": "",
            **{field: "" for field in FEE_CATEGORY_DISPLAY_FIELDS},
            "_exact_p1_display": True,
        }
        header_values.update(
            {
                "fee_category": fee_category_legacy_value(category),
                "fee_category_key": category,
                "fee_leaf_code_count": len(code_facts),
                "fee_budget_amount": _fmt_amount(budget),
                "fee_incurred_dynamic_cost": _fmt_amount(incurred),
                "fee_unincurred_dynamic_cost": "",
                "fee_dynamic_cost": "",
                "fee_budget_overrun": "",
                "fee_budget_surplus": "",
                "fee_notes": _legacy_fee_leaf_note(len(code_facts)),
            }
        )
        rows.append(
            {
                "_sort_key": f"{category_index:02d}:0",
                "row_key": header_key,
                "section": "confirmed",
                "group_key": category,
                "values": header_values,
            }
        )
        for detail_index, fact in enumerate(code_facts):
            code = _text(fact.get("cost_code"))
            display_code = "" if code == "(unrecognized)" else code
            entry = entries.get(code, {}) if code in dictionary_codes else {}
            values = {
                **header_values,
                "row_kind": "detail",
                "parent_row_key": header_key,
                "row_id": f"fee-{category}-{display_code or '__unmatched__'}",
                "cost_code_level": 2,
                "is_group": False,
                "scope_cost_code": display_code,
                "scope_cost_code_key": (
                    UNCATEGORIZED_COST_CODE_BUCKET_ID
                    if code == "(unrecognized)"
                    else display_code
                ),
                "cost_code_description": _text(entry.get("description")),
                "cost_code_description_zh": _text(entry.get("desc_zh")),
                "fee_budget_amount": _fmt_amount(fact.get("own_budget_amount")),
                "fee_incurred_dynamic_cost": _fmt_amount(
                    fact.get("own_incurred_amount")
                ),
                "fee_unincurred_dynamic_cost": "",
                "fee_dynamic_cost": "",
                "fee_budget_overrun": "",
                "fee_budget_surplus": "",
            }
            values["fee_category"] = fee_category_legacy_value(category)
            rows.append(
                {
                    "_sort_key": f"{category_index:02d}:1:{detail_index:08d}:{display_code}",
                    "row_key": f"fee:{category}:scope:{display_code or '__unmatched__'}",
                    "section": "unmatched_scope" if not display_code else "confirmed",
                    "group_key": category,
                    "values": values,
                }
            )
    return rows

def _scope_cost_code(
    raw_code: str,
    entries: Mapping[str, Mapping[str, Any]],
) -> str:
    """Resolve only complete dictionary identities; never guess an ancestor."""
    return dictionary_cost_code(raw_code, entries) or "(unrecognized)"


def _cost_code_parent_key(
    merge_group: Any,
    entries: Mapping[str, Mapping[str, Any]],
) -> str:
    """Bind a presenter detail to the same canonical dictionary header.

    Released source rows can carry a human description in the presenter merge
    group (for example ``cc-001-2100 Allowances``).  Header construction already
    resolves that alias through the company dictionary; detail lookup must use
    the identical resolution instead of treating the display token as a second
    hierarchy identity.
    """

    raw_group = _text(merge_group)
    raw_code = raw_group[3:] if raw_group.startswith("cc-") else raw_group
    canonical = _scope_cost_code(raw_code, entries)
    if canonical == "(unrecognized)":
        canonical = UNCATEGORIZED_COST_CODE_BUCKET_ID
    return f"scope:{canonical}"

def _cost_code_sort_key(
    code: str,
    entries: Mapping[str, Mapping[str, Any]],
) -> tuple[int, int, str]:
    if code == "(unrecognized)":
        return (1, _ANALYSIS_INPUT_ROW_LIMIT, code)
    entry = entries.get(code, {})
    return (0, _int(entry.get("sort_index")), code)

def _fmt_amount(value: Any) -> str:
    number = _to_float(value)
    return "" if not number else f"{number:,.2f}"

def _fmt_optional_amount(value: Any) -> str:
    return "" if value is None else _fmt_amount(value)

def _supplier_row(row: Mapping[str, Any]) -> dict[str, Any]:
    group_key = _text(row.get("group_key"))
    try:
        split_amount = Decimal(str(row.get("split_amount") or 0)).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ReadModelUnavailable("supplier split amount is invalid") from exc
    return {
        "_sort_key": f"{_text(row.get('sort_key'))}\x00{group_key}",
        "row_key": f"supplier:{group_key}",
        "section": _text(row.get("section")),
        "group_key": group_key,
        "values": {
            "vendor_id": _text(row.get("vendor_id")),
            "vendor_number": _text(row.get("vendor_number")),
            "vendor_name": _text(row.get("vendor_name")),
            "vendor_scope_of_work": _text(row.get("vendor_scope_of_work")),
            "vendor_scope_cost_codes": _text(row.get("vendor_scope_cost_codes")),
            "retirement_notes": row.get("retirement_notes") or [],
            "flow_count": _int(row.get("flow_count")),
            "split_amount": float(split_amount),
        },
    }

def _legacy_fee_leaf_note(count: int) -> str:
    return f"叶子 Cost Code {int(count)} 项(已去重一级/有子二级)。"

def _text(value: Any) -> str:
    return str(value or "").strip()

def _display_text(value: Any) -> str:
    return str(value or "")

def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0

def _to_float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def build_subject_supplier_rows(scope: Mapping, masters: list[dict]) -> list[dict]:
    """Group the exact subject details, including manual and ledger costs."""
    by_id = {str(row["vendor_id"]): row for row in masters}
    groups = {}
    identities = defaultdict(set)
    for flow in scope.get("flows", ()):
        if str(flow.get("include_in_dynamic") or "").strip().lower() in {"no", "false", "0", "否"}:
            continue
        vendor_id = str(flow.get("vendor_id") or "")
        master = by_id.get(vendor_id)
        name = str((master or {}).get("vendor_name") or (
            flow.get("vendor_name", "") if flow.get("vendor_state") == "user" or flow.get("vendor_recognition_schema_version") in ("vendor_names.v8", "vendor_names.v9", "vendor_names.v10", "vendor_names.v11", "vendor_names.v12", "vendor_names.v13", "vendor_names.v14", "vendor_names.v15", "vendor_names.v16")
            else flow.get("vendor_name") or flow.get("payee") or ""
        )).strip()
        group_key = f"master:{vendor_id}" if master else f"unmatched:{name}" if name else "empty:"
        if group_key not in groups:
            groups[group_key] = {
                "group_key": group_key, "section": "confirmed" if master else "unconfirmed",
                "vendor_id": vendor_id if master else "", "vendor_name": name,
                "vendor_number": str((master or {}).get("vendor_number") or ""),
                "vendor_scope_of_work": str((master or {}).get("scope_of_work") or ""),
                "vendor_scope_cost_codes": str((master or {}).get("scope_cost_codes") or ""),
                "retirement_notes": (master or {}).get("retirement_notes") or [],
                "sort_key": ("2:" if not master else "1:" if master.get("is_supplemental") else "0:") + name.casefold() + ":" + group_key,
                "split_amount": Decimal(0), "flow_count": 0,
            }
        identity = (str(flow.get("source_key") or ""), str(flow.get("record_key") or flow.get("row_id") or ""))
        if not flow.get("is_off_process"):
            identities[group_key].add(identity)
        groups[group_key]["split_amount"] += Decimal(str(flow.get("split_amount") or 0))
    for key, group in groups.items():
        group["flow_count"] = len(identities[key])
    return sorted((_supplier_row(group) for group in groups.values()), key=lambda row: row["_sort_key"])


def _financial_facts_by_code(
    project_rows: Sequence[Mapping[str, Any]],
    *,
    project_ids: tuple[str, ...],
    entries: Mapping[str, Mapping[str, Any]],
    expected_revision: int,
    presented_codes: Sequence[str] = (),
) -> dict[str, dict[str, Any]]:
    numeric_fields = (
        "own_budget_amount",
        "own_incurred_amount",
        "own_paid_amount",
        "own_contract_amount",
        "budget_amount",
        "incurred_amount",
        "paid_amount",
        "contract_amount",
        "dynamic_amount",
        "row_count",
        "footer_incurred_amount",
        "footer_pending_amount",
        "footer_budget_overrun",
        "footer_budget_surplus",
        "footer_dynamic_amount",
    )
    optional_fields = ("pending_amount", "budget_overrun", "budget_surplus")
    boolean_fields = ("has_own_budget", "has_budget")
    required = {
        "cost_code",
        "level",
        *numeric_fields,
        *optional_fields,
        *boolean_fields,
        "pending_children_mismatch",
    }
    out: dict[str, dict[str, Any]] = {}
    single_project = len(project_ids) == 1
    seen_projects: set[str] = set()
    for project_row in project_rows:
        project_id = _text(project_row.get("project_id"))
        if project_id not in project_ids or project_id in seen_projects:
            raise ReadModelUnavailable("project rollup scope is ambiguous")
        seen_projects.add(project_id)
        if _int(project_row.get("output_revision")) != expected_revision:
            raise ReadModelUnavailable("project rollup row revision is stale")
        values = _financial_values_object(project_row.get("values"))
        if values.get("financial_authority_profile") != "calculation_2_2_0_p1":
            raise ReadModelUnavailable("project rollup P1 financial profile is missing")
        from .project_facts import COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION

        if (
            values.get("financial_by_cost_code_schema_version")
            != COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
        ):
            raise ReadModelUnavailable("project rollup cost-code financial schema is stale")
        if values.get("budget_cost_code_allocation_state") == "incomplete":
            raise ReadModelUnavailable(
                "project budget cost-code allocation does not reconcile to its total"
            )
        by_code = values.get("financial_by_cost_code")
        if not isinstance(by_code, list):
            raise ReadModelUnavailable("project rollup cost-code financial facts are missing")
        for raw_fact in by_code:
            if not isinstance(raw_fact, Mapping) or not required.issubset(raw_fact):
                raise ReadModelUnavailable("project rollup cost-code fact is incomplete")
            raw_code = _text(raw_fact.get("cost_code"))
            code = _scope_cost_code(raw_code, entries)
            fact = out.setdefault(
                code,
                {
                    "cost_code": code,
                    "level": (
                        1
                        if code == "(unrecognized)"
                        else (_int(entries.get(code, {}).get("level")) or code_level(code))
                    ),
                    **{field: 0.0 for field in numeric_fields},
                    **{field: None for field in optional_fields},
                    **{field: False for field in boolean_fields},
                    "pending_children_mismatch": False,
                },
            )
            for field in numeric_fields:
                fact[field] = round(
                    _to_float(fact.get(field)) + _to_float(raw_fact.get(field)),
                    2,
                )
            for field in optional_fields:
                value = raw_fact.get(field)
                if value is not None:
                    fact[field] = round(
                        _to_float(fact.get(field)) + _to_float(value),
                        2,
                    )
            for field in boolean_fields:
                fact[field] = bool(fact.get(field)) or bool(raw_fact.get(field))
            if single_project:
                # These values are not additive across projects.  They are
                # carried only for the one-project Cost Code editing surface;
                # multi-project views intentionally remain read-only.
                fact["pending_remark"] = _text(raw_fact.get("pending_remark"))
                fact["pending_children_mismatch"] = bool(
                    raw_fact.get("pending_children_mismatch")
                )
    if seen_projects != set(project_ids):
        raise ReadModelUnavailable("project rollup scope is incomplete")
    # A project may legitimately have neither a current budget nor Flow rows.
    # The Cost Code and Fee Category views still have an authoritative company
    # dictionary to present; publish its complete zero-valued hierarchy instead
    # of turning a valid project into an indistinguishable blank/error page.
    for code in tuple(entries) + tuple(presented_codes):
        if not code:
            continue
        entry = entries.get(code, {})
        out.setdefault(
            code,
            {
                "cost_code": code,
                "level": _int(entry.get("level")) or code_level(code),
                **{field: 0.0 for field in numeric_fields},
                **{field: None for field in optional_fields},
                **{field: False for field in boolean_fields},
                "pending_children_mismatch": False,
            },
        )
    return out


def _financial_values_object(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ReadModelUnavailable("authoritative JSON object is malformed") from exc
        if isinstance(parsed, dict):
            return parsed
    raise ReadModelUnavailable("authoritative JSON object is missing")


def build_contract_displays(allocations, *, flow_rows, contract_rows=(), paused_payment_lines=()):
    """Format server-recognized contract allocations against canonical leaves."""
    from .contract_cost_shares import ContractAllocationError, flow_contract_cost_shares

    contract_lines = None
    paid_by_contract_code: dict[tuple[str, str], float] = {}
    for flow in flow_rows:
        contract_ids = tuple(flow.get("contract_ids") or ())
        code = _text(flow.get("scope_cost_code"))
        if len(contract_ids) > 1:
            if contract_lines is None:
                contract_lines = {}
                display_scopes = {(item["contract_id"], item["leaf_code"]) for item in allocations}
                payment_lines = [
                    row for row in contract_rows
                    if (_text(row.get("contract_id")), _text(row.get("scope_cost_code"))) in display_scopes
                ]
                for row in (*payment_lines, *paused_payment_lines):
                    cid, line_id = _text(row.get("contract_id")), _text(row.get("line_id"))
                    line_code = _text(row.get("scope_cost_code"))
                    if not line_id:
                        continue
                    if line_id in contract_lines:
                        raise ReadModelUnavailable("contract display contains duplicate physical lines")
                    contract_lines[line_id] = (cid,
                        _text(row.get("line_project_id") or row.get("contract_project_id")), line_code)
            scope = (_text(flow.get("project_id") or flow.get("recognized_project_id")), code)
            try:
                shares = flow_contract_cost_shares({"contract_ids_json": list(contract_ids),
                    "paid_amount": flow.get("split_amount"), "row_count": 1,
                    "contract_allocation_leaves": [{"row_id": flow.get("row_id"),
                        "split_amount": flow.get("split_amount"), "allocations": flow.get("contract_allocations_json")}]},
                    scope, contract_lines)
            except ContractAllocationError as exc:
                raise ReadModelUnavailable(str(exc)) from exc
        else:
            # Pending/cleared choices and a new single manual selection never
            # consult stale automatic multi-contract evidence.
            shares = [(contract_ids, flow.get("split_amount"))]
        for ids, amount in shares:
            if not ids:
                continue
            key = (ids[0], code)
            paid_by_contract_code[key] = round(paid_by_contract_code.get(key, 0.0) + _to_float(amount), 2)

    codes = {fact["leaf_code"] for fact in allocations}
    for code in list(codes):
        codes.update(code_ancestors(code))
    out: dict[str, dict[str, Any]] = {}
    for code in codes:
        selected: dict[str, dict[str, Any]] = {}
        for fact in allocations:
            leaf_code = _text(fact.get("leaf_code"))
            if code != leaf_code and code not in code_ancestors(leaf_code):
                continue
            item = selected.setdefault(
                _text(fact.get("contract_id")),
                {
                    **fact,
                    "commitment": 0.0,
                    "paid": 0.0,
                },
            )
            item["commitment"] = round(
                _to_float(item.get("commitment")) + _to_float(fact.get("commitment")),
                2,
            )
        for contract_id, item in selected.items():
            item["paid"] = round(
                sum(
                    amount
                    for (paid_contract_id, paid_code), amount in paid_by_contract_code.items()
                    if paid_contract_id == contract_id
                    and (paid_code == code or code in code_ancestors(paid_code))
                ),
                2,
            )
        deduped = list(selected.values())
        commitment = round(
            sum(_to_float(item.get("commitment")) for item in deduped),
            2,
        )
        paid = round(sum(_to_float(item.get("paid")) for item in deduped), 2)
        names = "\n".join(_format_contract_scope_line(item) for item in deduped)
        if code_level(code) == 1 and deduped:
            amount = f"{_fmt_amount(commitment)} / {_format_amount_or_dash(paid)}"
        else:
            amount = "\n".join(
                f"{_fmt_amount(item.get('commitment'))} / "
                f"{_format_amount_or_dash(_to_float(item.get('paid')))}"
                for item in deduped
            )
        out[code] = {
            "names": names,
            "amount": amount,
            "commitment": commitment,
            "entries": [
                {
                    "name": _text(item.get("name")),
                    "vendor": _text(item.get("vendor")),
                    "contract_method": _text(item.get("contract_method")),
                    "total_amount": _to_float(item.get("total_amount")),
                    "commitment": _to_float(item.get("commitment")),
                    "paid": _to_float(item.get("paid")),
                }
                for item in deduped
            ],
            "summary_mode": "details",
            "count": len(deduped),
        }
    return out


def _format_amount_or_dash(value: float) -> str:
    return _fmt_amount(value) if value else "—"


def _format_contract_scope_line(contract: Mapping[str, Any]) -> str:
    line = _text(contract.get("name")) or "(未命名合同)"
    if _to_float(contract.get("total_amount")):
        line += f"　　合同金额 {_fmt_amount(contract.get('total_amount'))}"
    details: list[str] = []
    if _text(contract.get("vendor")):
        details.append(f"供应商 {_text(contract.get('vendor'))}")
    if _text(contract.get("contract_method")):
        details.append(f"承包方式 {_text(contract.get('contract_method'))}")
    return line + ("\n" + "　".join(details) if details else "")
