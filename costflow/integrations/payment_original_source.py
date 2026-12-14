"""Offline minimal original Payment form decoding; no identity rekeying or writes."""

from copy import deepcopy
from dataclasses import dataclass
from uuid import UUID

from costflow.integrations.lark_business_mapping import (
    FieldBinding,
    bind_fields,
    lark_text_value,
    payment_record_details,
)
from costflow.project_addresses import form_project_text
from costflow.services.contract_source_allocation import money_minor
from costflow.services.source_values import money_cell


@dataclass(frozen=True)
class PaymentOriginalResult:
    source_table: str
    api_record_id: str
    request_no: str
    normalized_fields: dict
    reasons: tuple[str, ...]
    original_fields: dict
    selected_group: str | None = None


class PaymentOriginalAdapter:
    def __init__(self, schema, spec):
        self.table_id = spec["table_id"]
        self.bindings = tuple(
            FieldBinding(item["field_name"], item["field_id"], item["type"])
            for item in spec["fields"]
        )
        self.names = bind_fields(schema, self.bindings)
        self.detail_bindings = tuple(
            FieldBinding(
                "level" if binding.role == "Level" else binding.role,
                binding.field_id,
                binding.field_type,
            )
            for binding in self.bindings
            if binding.role == "Level"
            or (
                binding.role.startswith("Payment Details")
                and any(
                    binding.role.endswith("-" + role)
                    for role in (
                        "Project",
                        "Reason for payment",
                        "Amount",
                        "Cost Code",
                        "A&E Cost Code",
                        "Muni Fee Cost Code",
                    )
                )
            )
        )
        self.schema = schema

    def decode(self, record):
        reasons = []
        original = deepcopy(record.get("fields", {}))
        # The caller must provide the already projected minimal record.
        if not isinstance(original, dict) or set(original) - set(self.names.values()):
            raise ValueError("unapproved_original_payment_fields")

        def text(role):
            value = original.get(self.names[role])
            if value is None or value == "":
                return ""
            try:
                return lark_text_value(value).strip()
            except ValueError:
                reasons.append(role + ":unreadable_text")
                return ""

        request_no = text("Request No.")
        if not request_no:
            reasons.append("request_number_missing")
        fields = {
            "request_no": request_no,
            "payee": text("Payee Name"),
            "sw_project_addr": "",
            "sw_cost_code": "",
            "flow_split_amount": "",
            "desc_reason": "",
            "desc_details": "",
        }
        amount = money_cell(original, self.names["Confirm Total Amount"], currency="USD")
        fields["amount"] = str(amount.amount) if amount.amount is not None else ""
        if amount.presence != "value":
            reasons.append("source_total:" + amount.presence)
        status = original.get(self.names["Status"])
        if status is not None and not isinstance(status, str):
            reasons.append("status:unreadable")
        fields["status"] = status if isinstance(status, str) else ""
        group = None
        try:
            bundle = payment_record_details(
                record, schema=self.schema, bindings=self.detail_bindings
            )
            group = bundle.group
            fields.update(
                sw_project_addr=bundle.fields.get("project", ""),
                sw_cost_code=bundle.cost_code,
                flow_split_amount=bundle.fields.get("amount", ""),
                desc_reason=bundle.fields.get("reason for payment", ""),
            )
        except (ValueError, KeyError, TypeError) as exc:
            reasons.append("payment_bundle:" + str(exc))
        return PaymentOriginalResult(
            self.table_id,
            str(record.get("record_id") or ""),
            request_no,
            fields,
            tuple(reasons),
            original,
            group,
        )


REFUND_GROUP = "widget17849130294380001"


def native_payment_details(instance, *, amount_controls=None):
    """Project registered Payment line items and optionally return their source amount controls."""
    if str(instance.get("approval_code") or "").lower() != "bd3715b7-879f-4014-b3cb-43d3eff9fdb5":
        return None
    form = instance.get("form")
    if isinstance(form, str):
        import json
        form = json.loads(form)
    if not isinstance(form, list):
        raise ValueError("native_payment_form_invalid")
    # Group and control identities come from the registered Payment definition.
    layouts = {
        "widget17685074295810001": ("widget17891538221160001", ("widget17703206585190001",),
                                    "widget17685074300760001", "widget17685074301300001"),
        "widget17674121858430001": ("widget17891537419350001", ("widget17896708291930001",),
                                    "widget17674121858460001", "widget17674122606190001"),
        "widget17677488583790001": ("widget17891537855200001", ("widget17677489238850001","widget17677489410120001"),
                                    "widget17677488584280001", "widget17677488584760001"),
        "widget16794530484870001": (None, (), "widget0", "widget17674123004970001"),
        REFUND_GROUP: ("widget17849130829200001", (), "widget17849131739050001", "widget17849131551240001"),
    }
    rows = []
    seen = set()
    for group in form:
        if not isinstance(group,dict) or not group.get("value"):
            continue
        gid = group.get("id")
        if gid not in layouts:
            if group.get("type") == "fieldList" and str(group.get("name") or "").startswith("Payment Details"):
                raise ValueError("native_payment_detail_group_invalid")
            continue
        if gid in seen or group.get("type") != "fieldList" or not isinstance(group["value"],list):
            raise ValueError("native_payment_detail_group_invalid")
        seen.add(gid)
        project, codes, reason, amount = layouts[gid]
        fields = {code:("code","radioV2") for code in codes}
        fields.update({reason:("work_description","textarea"),amount:("amount","amount")})
        if project:
            fields[project] = ("project", "input" if gid == REFUND_GROUP else "radioV2")
            if gid == REFUND_GROUP:
                fields["widget17891538470280001"] = ("project", "radioV2")
        for ordinal, controls in enumerate(group["value"]):
            if not isinstance(controls,list):
                raise ValueError("native_payment_detail_row_invalid")
            row = {"source_item_id": f"{gid}:{ordinal}"}
            for control in controls:
                if not isinstance(control, dict):
                    continue
                value = control.get("value")
                if value in ("", None):
                    continue
                field = fields.get(control.get("id"))
                if field is None:
                    name, kind = control.get("name"), control.get("type")
                    # Earlier versions of the same project-expense groups used a
                    # text input for the project before the directory picker.
                    if project and name == "Project" and kind in {"input", "radioV2"}:
                        field = ("project", kind)
                    elif codes and name in {"Cost Code", "A&E Cost Code", "Muni Fee Cost Code"} and kind == "radioV2":
                        field = ("code", kind)
                    elif (gid == "widget16794530484870001" and group.get("name") == "Payment Details"
                          and control.get("id") == "widget16413479611470001" and name in {"Amount", "Amount(USD)"}):
                        field = ("amount", "number")
                    else:
                        continue
                key, kind = field
                if key in row or control.get("type") != kind or isinstance(value, (dict, list, bool)):
                    raise ValueError("native_payment_control_invalid")
                if key == "amount" and amount_controls is not None:
                    amount_controls.append(control)
                row[key] = value
            if len(row) == 1:
                # This historical expense layout also emitted an accounting-only
                # continuation row. Keep it in the archive. It has no payment
                # identity or amount to distribute alongside the actual detail.
                accounting_fields = {
                    ("widget17677591611150001", "COA DR"), ("widget17704158839770001", "COA CR"),
                    ("widget17779151509310001", "Class"), ("widget17694925417050001", "1099 Type"),
                }
                if (gid == "widget17674121858430001" and controls
                        and all(isinstance(c, dict) and c.get("type") == "radioV2"
                                and (c.get("id"), c.get("name")) in accounting_fields for c in controls)):
                    continue
                raise ValueError("native_payment_no_recognized_detail")
            if evidence := form_project_text(controls, observed_work=row.get("work_description")):
                row["project_evidence"] = evidence
            rows.append(row)
    return rows or None


def missing_refund_projects(packet, groups):
    """Replay the registered refund picker against the exact saved rows only."""
    try:
        observed = native_payment_details({"approval_code": packet["approval_code"], "form": groups})
        saved = [item for item in packet["native_details"]
                 if str(item.get("source_item_id")).startswith(REFUND_GROUP + ":")]
        result = {}
        for old, new in zip(saved, observed or (), strict=True):
            if (old["source_item_id"] != new["source_item_id"]
                    or money_minor(old["amount"]) != money_minor(new["amount"])
                    or old.get("work_description") != new.get("work_description")):
                return {}
            if not old.get("project") and isinstance(new.get("project"), str):
                result[old["source_item_id"]] = new["project"]
        return result
    except (KeyError, ValueError, TypeError):
        return {}


def verified_payment_contract_supplier(evidence, index, request_no):
    """Read a minimal, serial-checked original approval projection.

    The index comes from the complete approval query, with one instance for this
    existing source request. Neither a display title nor Associated IDs is an
    alternate supplier/instance identity. A recipient is not overwritten.
    """

    def uuid(value):
        try:
            return str(UUID(value))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("payment_supplier_invalid_instance") from exc

    if (
        not isinstance(evidence, dict)
        or not isinstance(index, dict)
        or index.get("kind") != "index"
        or index.get("request_no") != request_no
        or evidence.get("request_no") != request_no
        or evidence.get("kind") != "supplier_evidence"
        or evidence.get("provider") != "lark_approval"
        or evidence.get("status") not in {"verified", "missing", "conflict", "schema_review"}
        or evidence.get("serial_verified") is not True
    ):
        raise ValueError("payment_supplier_evidence_unverified")
    codes = index.get("instance_codes")
    if not isinstance(codes, list) or len(codes) != 1:
        raise ValueError("payment_supplier_instance_ambiguous")
    if uuid(codes[0]) != uuid(evidence.get("payment_instance_code")):
        raise ValueError("payment_supplier_instance_mismatch")
    if evidence.get("serial_number", request_no) != request_no:
        raise ValueError("payment_supplier_serial_mismatch")

    def names(controls, control_id):
        if not isinstance(controls, list) or len(controls) > 1:
            raise ValueError("payment_supplier_control_ambiguous")
        result = []
        for control in controls:
            if (
                not isinstance(control, dict)
                or control.get("control_id") != control_id
                or control.get("type") != "input"
                or control.get("name") != "Vendor Name"
            ):
                raise ValueError("payment_supplier_control_schema_changed")
            value = control.get("value")
            if not isinstance(value, str) or len(value) > 500:
                raise ValueError("payment_supplier_name_invalid")
            if value.strip():
                result.append(value.strip())
        return result

    found = names(evidence.get("direct_controls"), "widget17700109661140001")
    # The Payment form's own explicit field is authoritative for this payment.
    # A linked onboarding may name a different entity. Keep that discrepancy in
    # evidence, but do not substitute it for or merge it with the Payment field.
    if found:
        return found[0]
    links = evidence.get("connect_controls")
    associated = evidence.get("associated")
    if not isinstance(links, list) or not isinstance(associated, list) or len(links) > 1:
        raise ValueError("payment_supplier_association_ambiguous")
    linked = set()
    for link in links:
        if (
            not isinstance(link, dict)
            or link.get("control_id") != "widget17678306027200001"
            or link.get("name") != "Approved Vendor Info"
            or link.get("type") != "connect"
        ):
            raise ValueError("payment_supplier_connect_schema_changed")
        values = link.get("instance_codes")
        if not isinstance(values, list) or len(values) > 1:
            raise ValueError("payment_supplier_association_ambiguous")
        linked.update(uuid(value) for value in values)
    seen = set()
    for item in associated:
        if not isinstance(item, dict):
            raise ValueError("payment_supplier_association_invalid")
        code = uuid(item.get("instance_code"))
        if code not in linked or code in seen or item.get("instance_verified") is not True:
            raise ValueError("payment_supplier_association_mismatch")
        seen.add(code)
        if (
            item.get("approval_name") != "Vendor Onboarding"
            or uuid(item.get("approval_code")) != "c9a9dd5d-4258-4553-aeda-4ebbab004d88"
        ):
            raise ValueError("payment_supplier_association_schema_changed")
        found.extend(names(item.get("vendor_controls"), "widget17554183069430001"))
    if seen != linked:
        raise ValueError("payment_supplier_association_incomplete")
    normalized = {" ".join(name.split()).casefold() for name in found}
    if not normalized:
        raise ValueError("payment_supplier_name_missing")
    if len(normalized) != 1:
        raise ValueError("payment_supplier_name_conflict")
    return found[0]


def bind_existing_payment_source(decoded, existing, *, supplier_evidence=None, supplier_index=None):
    """Caller first proves a unique Request No match on both complete datasets."""
    if existing.get("source_key") != "payment_lark" or existing.get("is_deleted", 0) != 0:
        raise ValueError("existing_payment_source_not_active")
    if (
        not decoded.request_no
        or str(existing.get("request_no") or "").strip() != decoded.request_no
    ):
        raise ValueError("payment_request_identity_mismatch")
    if decoded.reasons:
        raise ValueError("original_payment_requires_review")
    try:
        old_total = money_minor(existing.get("amount"))
        api_total = money_minor(decoded.normalized_fields.get("amount"))
    except ValueError as exc:
        raise ValueError("payment_source_total_invalid") from exc
    if old_total != api_total:
        raise ValueError("payment_source_total_changed")
    source = deepcopy(existing)
    source.update(
        {key: value for key, value in decoded.normalized_fields.items() if key != "amount"}
    )
    source["original_api_total"] = decoded.normalized_fields["amount"]
    source["original_api_record_id"] = decoded.api_record_id
    source["original_api_table_id"] = decoded.source_table
    source["original_api_fields"] = deepcopy(decoded.original_fields)
    if supplier_evidence is not None:
        source["contract_supplier_name"] = verified_payment_contract_supplier(
            supplier_evidence, supplier_index, decoded.request_no
        )
        source["contract_supplier_evidence"] = deepcopy(supplier_evidence)
        source["contract_supplier_index"] = deepcopy(supplier_index)
        source["contract_supplier_basis"] = (
            "payment_vendor_name"
            if any(
                control.get("value", "").strip() for control in supplier_evidence["direct_controls"]
            )
            else "linked_vendor_onboarding"
        )
    # Never substitute API rec ID, a date, or a physical row for the persisted identity.
    return source
