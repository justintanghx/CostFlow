"""Read-only schema-bound original Speed forms, outside the frozen transformer."""

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass
from uuid import UUID

from costflow.integrations.lark_business_mapping import (
    FieldBinding,
    bind_fields,
    lark_text_value,
)
from costflow.project_addresses import form_project_text
from costflow.services.contract_source_allocation import money_minor
from costflow.services.source_values import money_cell


@dataclass(frozen=True)
class SpeedOriginalResult:
    source_table: str
    api_record_id: str
    request_no: str
    normalized_fields: dict
    original_fields: dict
    reasons: tuple[str, ...]
    structured_details: tuple[dict, ...] | None


class SpeedOriginalAdapter:
    def __init__(self, schema, spec, source_id):
        if source_id not in {"speed_1", "speed_2", "speed_3"}:
            raise ValueError("speed_source_unregistered")
        self.source_id = source_id
        self.table_id = spec["table_id"]
        self.names = bind_fields(
            schema,
            tuple(
                FieldBinding(f["field_name"], f["field_id"], f["type"])
                for f in spec["fields"]
            ),
        )

    def decode(self, record, *, approval_evidence=None):
        raw = deepcopy(record.get("fields", {}))
        if not isinstance(raw, dict) or set(raw) - set(self.names.values()):
            raise ValueError("unapproved_original_speed_fields")
        reasons = []

        def value(role):
            return raw.get(self.names.get(role, ""))

        def text(role):
            item = value(role)
            if item is None or item == "":
                return ""
            try:
                return lark_text_value(item).strip()
            except ValueError:
                reasons.append(role + ":unreadable_text")
                return ""

        def first(roles):
            for role in roles:
                item = text(role)
                if item.upper() not in {"", "N/A", "NA"}:
                    return item
            return ""

        def unique(roles, reason):
            items = list(dict.fromkeys(text(role) for role in roles if text(role)))
            if len(items) > 1:
                reasons.append(reason)
                return ""
            return items[0] if items else ""

        def amount(roles):
            values = []
            for role in roles:
                if role not in self.names:
                    continue
                cell = money_cell(raw, self.names[role], currency="USD")
                if cell.presence == "value":
                    values.append(cell.amount)
                elif cell.presence == "unreadable":
                    reasons.append(role + ":unreadable_amount")
            if len(set(values)) > 1:
                reasons.append("source_total_conflict")
                return ""
            if not values:
                reasons.append("source_total_missing")
                return ""
            return str(values[0])

        # Only explicit USD is safe; absent legacy/modern currency is not invented.
        currency = value("Currency")
        if currency not in (None, "", []) and currency != ["USD"]:
            reasons.append("source_currency_unsupported_or_ambiguous")

        request = text("Request No.")
        if not request:
            reasons.append("request_number_missing")
        modern = self.source_id == "speed_3" and (
            value("Confirm Total Amount") is not None or bool(text("Payment Details"))
        )
        fields = {
            "request_no": request,
            "status": value("Status") or "",
            "desc_details": "",
            "flow_split_amount": "",
        }
        structured = None
        if modern:
            fields.update(
                amount=amount(("Confirm Total Amount",)),
                payee=text("Vendor Name"),
                sw_project_addr=text("Project Name"),
                sw_cost_code=first(
                    (
                        "Payment Details-Hard Cost Cost Code",
                        "Payment Details-Cost Code Level 3",
                        "Payment Details-Cost Code Level 2",
                        "Payment Details-Cost Code Level 1",
                    )
                ),
                flow_split_amount=text("Payment Details-Amount"),
                desc_reason=text("Payment Details-Reason for payment"),
            )
            # The root labels are source item identities, not additional amounts.
            labels = (
                text("Payment Details").split("|") if text("Payment Details") else []
            )
            amounts = (
                fields["flow_split_amount"].split("|")
                if fields["flow_split_amount"]
                else []
            )
            if not any(item.strip() for item in amounts):
                # No item money was observed. Keep the original total as one
                # amount; the shared adapter still requires a single project.
                # Never fill partially missing amounts or invent contract lines.
                fields["flow_split_amount"] = ""
            elif len(labels) != len(amounts):
                reasons.append("source_detail_root_amount_conflict")
        else:
            project = unique(
                (
                    "Project (Street #+Street Name Only)",
                    "Project",
                    "Project (Street #+Street Name Only) If it's for ADU, need to specific ADU",
                ),
                "source_project_fields_conflict",
            )
            payee = unique(
                (
                    "Payee's full name (who will receive the payment)",
                    "Payee's full name",
                ),
                "source_payee_fields_conflict",
            )
            code = first(
                (
                    "Cost Code Detail",
                    "Cost Code Level 3",
                    "Cost Code Level 2",
                    "Cost Code Level 1",
                    "Cost Code",
                )
            )
            descriptions = list(
                dict.fromkeys(
                    text(role)
                    for role in (
                        "Reason for payment",
                        "Details-Work Schedule",
                        "Details-Breakdown/Detail",
                        "Details-Memo",
                    )
                    if text(role).upper() not in {"", "N/A", "NA"}
                )
            )
            total = amount(("Amount(Please enter)", "Amount"))
            fields.update(
                amount=total,
                payee=payee,
                sw_project_addr=project,
                sw_cost_code=code,
                desc_reason="\n".join(descriptions),
            )
            # Legacy work/schedule subrows do not contain monetary amount columns.
            # Preserve their work text in one observed total, never average by work-row count.
            structured = (
                {
                    "source_item_id": "original-total",
                    "project": project,
                    "supplier": payee,
                    "code": code,
                    "amount": total,
                    "work_description": fields["desc_reason"],
                },
            )
        if approval_evidence is not None:
            verified_speed_currency(approval_evidence, record=record, table_id=self.table_id,
                                    request_no=request, amount=fields.get("amount"))
            reasons = [reason for reason in reasons if reason != "source_currency_unsupported_or_ambiguous"]
        return SpeedOriginalResult(
            self.table_id,
            str(record.get("record_id") or ""),
            request,
            fields,
            raw,
            tuple(dict.fromkeys(reasons)),
            structured,
        )


def bind_existing_speed_source(decoded, existing):
    """Caller proves uniqueness over all three tables and active source requests."""
    if existing.get("source_key") != "speed_lark" or existing.get("is_deleted", 0) != 0:
        raise ValueError("existing_speed_source_not_active")
    if (
        not decoded.request_no
        or decoded.request_no != str(existing.get("request_no") or "").strip()
    ):
        raise ValueError("speed_request_identity_mismatch")
    if decoded.reasons:
        if "source_currency_unsupported_or_ambiguous" in decoded.reasons:
            raise ValueError("source_currency_unsupported_or_ambiguous")
        raise ValueError("original_speed_requires_review")
    try:
        old_total = money_minor(existing.get("amount"))
        api_total = money_minor(decoded.normalized_fields.get("amount"))
    except ValueError as exc:
        raise ValueError("speed_source_total_invalid") from exc
    if old_total != api_total:
        raise ValueError("speed_source_total_changed")
    source = deepcopy(existing)
    source.update(
        {
            key: value
            for key, value in decoded.normalized_fields.items()
            if key != "amount"
        }
    )
    source["original_api_total"] = decoded.normalized_fields["amount"]
    source["original_api_record_id"] = decoded.api_record_id
    source["original_api_table_id"] = decoded.source_table
    source["original_api_fields"] = deepcopy(decoded.original_fields)
    return source


def speed_record_digest(record):
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False).encode()).hexdigest()

def verified_speed_currency(proof, *, record, table_id, request_no, amount):
    """Accept only source-bound official USD observation; never convert money.

    Installation authority is the private server receipt. These structural
    checks also protect offline/client consumers from stale or mixed proofs.
    """
    try:
        valid = (isinstance(proof, dict) and proof.get("schema") == "costflow.speed-approval-currency.v1"
            and proof.get("table_id") == table_id
            and proof.get("record_id") == record.get("record_id")
            and proof.get("record_sha256") == speed_record_digest(record)
            and proof.get("serial_number") == request_no
            and proof.get("serial_verified") is True and proof.get("instance_verified") is True
            and str(UUID(proof.get("instance_code")))
            and str(UUID(proof.get("approval_code"))) == "ea761c59-6afc-4c28-80e0-ebbbcc799443")
        controls = proof.get("controls", []) if valid else []
        currencies = [c for c in controls if c.get("id") == "widget16413479133780001"]
        amounts = [c for c in controls if c.get("id") == "widget16413479611470001"]
        valid = (valid and len(currencies) == len(amounts) == 1
            and currencies[0].get("name") == "Currency" and currencies[0].get("type") == "checkboxV2"
            and currencies[0].get("value") == ["USD"]
            and amounts[0].get("name") in {"Amount", "Amount(Please enter)"}
            and amounts[0].get("type") == "number"
            and money_minor(amounts[0].get("value")) == money_minor(amount))
    except (TypeError, ValueError, AttributeError):
        valid = False
    if not valid:
        raise ValueError("speed_approval_currency_unverified")
    return "USD"


def missing_expense_code(value):
    return str(value or "").strip().casefold() in {"", "-", "n/a", "na", "none", "not applicable"}


def selected_expense_code(cells):
    """Use the most specific non-placeholder selection of a single form or item."""
    for label in ("Cost Code Detail", "Cost Code Level 3", "Hard Cost Cost Code",
                  "Cost Code", "Cost Code Level 2", "Cost Code Level 1"):
        choices = {c["value"].strip() for c in cells if isinstance(c, dict) and c.get("name") == label
                   and isinstance(c.get("value"), str) and not missing_expense_code(c["value"])}
        if choices:
            return choices.pop() if len(choices) == 1 else ""
    return ""


def native_speed_details(form):
    """Read each Payment Details fieldList row without flattening sibling controls."""
    roles = {"Project ID and Name": "project", "Project Name": "project", "Project": "project",
             "Hard Cost Cost Code": "code", "Cost Code": "code", "Amount": "amount",
             "Reason for payment": "work_description", "Vendor Name": "supplier",
             "Allocation Percentage": "allocation_percent"}
    groups = [c for c in form if isinstance(c, dict) and c.get("type") == "fieldList"
              and c.get("name") == "Payment Details" and c.get("value")]
    if not groups:
        return None
    if len(groups) != 1 or not groups[0].get("id") or not isinstance(groups[0]["value"], list):
        raise ValueError("native_speed_detail_group_invalid")
    group = groups[0]
    rows = []
    for ordinal, cells in enumerate(group["value"]):
        if not isinstance(cells, list):
            raise ValueError("native_speed_detail_row_invalid")
        row = {"source_item_id": f"{group['id']}:{ordinal}"}
        for cell in cells:
            if not isinstance(cell, dict) or cell.get("name") not in roles:
                continue
            key = roles[cell["name"]]
            value = cell.get("value")
            if value in ("", None):
                continue
            if key == "code" and missing_expense_code(value):
                row.setdefault(key, value)
                continue
            if key == "code" and missing_expense_code(row.get(key)):
                row.pop(key, None)
            if key in row or not isinstance(value, (str, int, float)) or isinstance(value, bool):
                raise ValueError("native_speed_detail_control_invalid")
            row[key] = value
        if missing_expense_code(row.get("code")) and (selected := selected_expense_code(cells)):
            row["code"] = selected
        if not set(roles.values()).intersection(row):
            raise ValueError("native_speed_no_recognized_detail")
        if evidence := form_project_text(cells, observed_work=row.get("work_description")):
            row["project_evidence"] = evidence
        rows.append(row)
    return rows
