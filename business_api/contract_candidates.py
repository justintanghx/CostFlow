"""Project and contract-line scoped choices for a single flow leaf assignment."""

from __future__ import annotations

from decimal import Decimal

from costflow.services.cloud_dropdown_candidates import (
    applicable_contract as applicable_contract,
)
from costflow.services.cloud_dropdown_candidates import (
    bind_contract_candidates as bind_contract_candidates,
)
from costflow.services.cloud_dropdown_candidates import (
    iter_bound_contract_candidates as iter_bound_contract_candidates,
)
from costflow.services.cloud_dropdown_candidates import (
    unavailable_source_payload,
)
from costflow.services.contract_display import contract_scope_text


def contract_candidate_catalog(payload, *, project_ids=None):
    if payload.get("source_complete") is not True:
        return unavailable_source_payload("contract_ledger")
    entries = []
    lines_by_contract = {}
    for line in payload.get("lines") or ():
        lines_by_contract.setdefault(str(line.get("contract_id") or ""), []).append(line)
    for contract in payload.get("contracts") or ():
        cid = str(contract.get("id") or "")
        if not cid:
            return unavailable_source_payload("contract_ledger")
        contract_lines = lines_by_contract.get(cid, ())
        if project_ids is not None:
            # The scoped provider removes foreign lines, but its project_ids
            # still tells us a header has a split in another project. An empty
            # visible line list must not turn that split contract into a
            # project-wide header fallback.
            has_split_lines = bool(contract_lines) or any(
                str(pid or "") != str(contract.get("project_id") or "")
                for pid in contract.get("project_ids") or ()
            )
            contract_lines = [line for line in contract_lines
                              if str(line.get("project_id") or contract.get("project_id") or "") in project_ids]
            if has_split_lines and not contract_lines:
                continue
            if not contract_lines and str(contract.get("project_id") or "") not in project_ids:
                continue
        entry = {
            "id": cid,
            "resolved": True,
            "name": str(contract.get("contract_name") or ""),
            "vendor": str(
                contract.get("recognized_vendor_name") or contract.get("vendor_name") or ""
            ),
            "total_amount": contract.get("contract_amount"),
            "allocation_total": contract.get("allocation_total", str(sum(
                (Decimal(str(line.get("split_amount") or 0)) for line in lines_by_contract.get(cid, ())), Decimal(0)))),
            "allocation_difference": contract.get("allocation_difference"),
            "contract_method": str(contract.get("contracting_method") or ""),
            "project_id": str(contract.get("project_id") or ""),
            "lines": [
                {
                    "id": str(line.get("id") or line.get("line_id") or ""),
                    "project_id": str(line.get("project_id") or contract.get("project_id") or ""),
                    "scope_cost_code": str(line.get("scope_cost_code") or ""),
                    "split_amount": line.get("split_amount"),
                    "revision": int(line.get("allocation_revision", line.get("revision", 0)) or 0),
                }
                for line in contract_lines
            ],
        }
        if entry["allocation_difference"] is None:
            entry["allocation_difference"] = str(Decimal(str(entry["total_amount"] or 0))
                                                  - Decimal(str(entry["allocation_total"])))
        entries.append(entry)
    labels = {}
    for entry in entries:
        label = contract_scope_text([entry])
        labels.setdefault(label.casefold(), []).append(entry)
    for matches in labels.values():
        for index, entry in enumerate(matches, start=1):
            entry["label"] = contract_scope_text([entry]) + (
                f" [{index}]" if len(matches) > 1 else ""
            )
    return {
        "allocation_selection_version": 1,
        "state": "ready" if entries else "ready_empty",
        "revision": str(payload.get("projection_revision") or ""),
        "message_key": "",
        "options": [{"label": entry["label"], "value": entry["id"]} for entry in entries],
        "entries": entries,
    }
