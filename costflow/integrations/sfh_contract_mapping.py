"""Read-only SFH contract candidates bound to the captured source schema.

No writes or implicit coverage inference. Callers must supply shared resolvers,
a code dictionary before candidates can become cost facts.
"""

import re
from copy import deepcopy
from datetime import UTC, datetime

from costflow.integrations.lark_business_mapping import (
    FieldBinding,
    bind_fields,
    lark_text_value,
)
from costflow.project_map import (
    _ADDRESS_DOOR_RE,
    _STREET_SUFFIX_MAP,
    _name_key,
    expanded_address_cores,
    normalize_address_core,
    project_label_positions,
)
from costflow.services.cost_code_utils import (
    exact_cost_code_entry,
    source_cost_code_items,
)
from costflow.services.source_values import money_cell

SFH_BINDINGS = tuple(
    FieldBinding(*item)
    for item in (
        ("scope", "fldDA2Q3Yf", 4),
        ("method", "fld3yAEYwI", 3),
        ("codes", "fldT97crOi", 1),
        ("final", "fld73ZYkks", 2),
        ("bid", "flddMhMiHK", 2),
        ("vendor", "fldRo8I4Ij", 3),
        ("fallback_vendor", "fldFluh976", 3),
        ("date", "fldG7Xes8T", 5),
        ("project", "fldOyLzb8C", 3),
        ("awarded", "fldSN50VG8", 7),
        ("change_order", "fldMiMDp5C", 7),
        ("proposals", "fldMTAt1D7", 17),
        ("contract_attachments", "flddxOnNyv", 17),
    )
)


def empty(value):
    return value is None or value == "" or value == []


class SFHContractMapper:
    """Bind schema once; quarantine individual malformed values without batch loss."""

    def __init__(
        self,
        target,
        schema,
        *,
        project_resolver=None,
        vendor_resolver=None,
        code_index=None,
        currency="USD",
    ):
        self.target = target
        self.fields = bind_fields(schema, SFH_BINDINGS)
        self.project_resolver = project_resolver
        self.vendor_resolver = vendor_resolver
        self.code_index = code_index
        self.currency = currency

    def map_record(self, record):
        issues = []
        raw = deepcopy(record.get("fields", {}))
        if not isinstance(raw, dict):
            issues.append("fields:invalid")
            raw = {}
        out = {
            "raw_record": deepcopy(record),
            "raw_fields": raw,
            "issues": issues,
            "source_identity": None,
            "details": [],
            "eligible": False,
        }
        try:
            out["source_identity"] = self.target.record_identity(
                record.get("record_id")
            )
        except (ValueError, TypeError):
            issues.append("source_identity:invalid")

        def val(role):
            return raw.get(self.fields[role])

        def text(role):
            value = val(role)
            if empty(value):
                return ""
            if not isinstance(value, str):
                issues.append(role + ":invalid_single_select")
                return ""
            return value.strip()

        scope = val("scope")
        if empty(scope):
            out["scope"] = []
        elif isinstance(scope, list) and all(isinstance(x, str) for x in scope):
            out["scope"] = list(scope)
        else:
            issues.append("scope:invalid_multi_select")
            out["scope"] = []
        out["method"] = text("method")
        out["project_raw"] = text("project")
        # A malformed nonempty primary supplier must not silently use fallback.
        vendor_role = "fallback_vendor" if empty(val("vendor")) else "vendor"
        out["vendor_raw"] = text(vendor_role)
        out["vendor_source"] = vendor_role
        out["project_id"] = out["project_name"] = ""
        out["vendor_id"] = out["vendor_name"] = ""
        for role, resolver, method in (
            ("project", self.project_resolver, "resolve_token"),
            ("vendor", self.vendor_resolver, "resolve"),
        ):
            if not out[role + "_raw"]:
                issues.append(role + ":missing")
            elif resolver is None:
                issues.append(role + ":master_resolution_pending")
            else:
                try:
                    result = getattr(resolver, method)(out[role + "_raw"])
                    accepted_states = {"confirmed"} if role == "vendor" else {"confirmed", "suggested"}
                    original_group = (role == "project" and result.project_id.startswith("raw:")
                                      and result.state != "ignored")
                    if (result.state not in accepted_states and not original_group) or not getattr(
                        result, role + "_id"
                    ):
                        issues.append(role + ":unresolved")
                    else:
                        out[role + "_id"] = getattr(result, role + "_id")
                        out[role + "_name"] = getattr(result, role + "_name")
                        out[role + "_resolution_state"] = result.state
                except (ValueError, TypeError, AttributeError):
                    issues.append(role + ":resolver_error")
        # A SingleSelect label can contain several independently owned doors.
        # Reuse the existing address expansion and resolver, not a new fuzzy rule.
        out["projects"] = []
        if out["project_raw"] and self.project_resolver is not None:
            source_tokens = [
                token.strip()
                for token in project_label_positions(out["project_raw"], self.project_resolver)
                if token.strip()
            ]
            resolved_projects = {}
            unresolved = []
            for token in source_tokens:
                for probe, result in source_project_resolutions(token, self.project_resolver):
                    if result is None:
                        unresolved.append(probe)
                        continue
                    if (
                        (result.state not in {"confirmed", "suggested"}
                         and not (result.project_id.startswith("raw:") and result.state != "ignored"))
                        or not result.project_id
                    ):
                        unresolved.append(probe)
                    else:
                        resolved_projects[result.project_id] = {
                            "project_id": result.project_id,
                            "project_name": result.project_name,
                        }
            out["projects"] = list(resolved_projects.values())
            if unresolved:
                issues.append("project:source_components_unresolved")
                out["project_id"] = out["project_name"] = ""
            elif len(resolved_projects) == 1:
                project = next(iter(resolved_projects.values()))
                out["project_id"] = project["project_id"]
                out["project_name"] = project["project_name"]
            else:
                out["project_id"] = out["project_name"] = ""
            if len(resolved_projects) > 1:
                issues.append("details:real_project_amounts_missing")
        amount_role = "bid" if empty(val("final")) else "final"
        cell = money_cell(raw, self.fields[amount_role], currency=self.currency)
        out["amount_source"] = amount_role
        out["amount"] = str(cell.amount) if cell.amount is not None else None
        out["currency"] = self.currency
        if cell.presence != "value":
            issues.append("amount:" + cell.presence)
        for role in ("awarded", "change_order"):
            value = val(role)
            out[role] = (
                value if type(value) is bool else (False if value is None else None)
            )
            if value is not None and type(value) is not bool:
                issues.append(role + ":invalid_boolean")
        out["date_ms"] = val("date")
        out["date_utc"] = None
        if not empty(val("date")):
            try:
                if type(val("date")) not in (int, float):
                    raise ValueError
                out["date_utc"] = datetime.fromtimestamp(
                    val("date") / 1000, UTC
                ).isoformat()
            except (ValueError, OverflowError, OSError):
                issues.append("date:invalid_milliseconds")
        else:
            issues.append("date:missing")
        try:
            code_text = "" if empty(val("codes")) else lark_text_value(val("codes"))
            out["codes"] = list(dict.fromkeys(source_cost_code_items(code_text)))
        except (ValueError, TypeError):
            out["codes"] = []
            issues.append("codes:invalid_richtext")
        if not out["codes"]:
            issues.append("codes:missing")
        elif self.code_index is None:
            issues.append("codes:dictionary_resolution_pending")
        elif any(
            exact_cost_code_entry(code, self.code_index) is None
            for code in out["codes"]
        ):
            issues.append("codes:unknown")
        # Proposals and signed Contract files are separate source evidence.
        # Neither an attachment filename nor its presence proves a cost split.
        for role in ("proposals", "contract_attachments"):
            attachments = val(role)
            out[role] = []
            if empty(attachments):
                continue
            if not isinstance(attachments, list):
                issues.append(role + ":invalid_attachment_array")
                continue
            field_id = next(binding.field_id for binding in SFH_BINDINGS if binding.role == role)
            for attachment in attachments:
                if (not isinstance(attachment, dict)
                        or not isinstance(attachment.get("file_token"), str)
                        or not attachment["file_token"].strip()):
                    issues.append(role + ":invalid_attachment")
                    continue
                out[role].append({
                    "raw": deepcopy(attachment),
                    "file_token": attachment["file_token"],
                    "source_field_id": field_id,
                    "source_record_id": record.get("record_id"),
                    "url": attachment.get("url"),
                    "tmp_url": attachment.get("tmp_url"),
                    "requires_authenticated_resolution": True,
                    "permanent_public_link_verified": False,
                })
        out["single_detail_shape"] = bool(
            out["project_raw"]
            and len(out["projects"]) == 1
            and len(out["codes"]) == 1
            and out["amount"] is not None
        )
        if len(out["codes"]) > 1:
            issues.append("details:real_line_amounts_missing")
        if out["awarded"] is not True:
            issues.append("contract:not_awarded")
        # A single source project and code explicitly cover the contract total.
        detail_ready = (
            out["single_detail_shape"]
            and bool(out["project_id"])
            and self.code_index is not None
            and exact_cost_code_entry(out["codes"][0], self.code_index) is not None
        )
        if detail_ready:
            out["details"] = [
                {
                    "project_id": out["project_id"],
                    "code": out["codes"][0],
                    "amount": out["amount"],
                    "basis": "source_single_project_single_code",
                }
            ]
        blocking = [
            issue for issue in issues if not issue.startswith(("date:", "proposals:", "contract_attachments:"))
        ]
        out["eligible"] = bool(
            detail_ready
            and out["vendor_id"]
            and out["awarded"] is True
            and not blocking
        )
        return out


def source_project_resolutions(token, resolver):
    """Group match aliases for one complete source address, not extra projects."""
    variants = expanded_address_cores(token)
    if len(variants) <= 1:
        # This was already one original probe: preserve its exact raw identity.
        return [(token, resolver.resolve_token(token))]
    if not _single_source_address(token):
        probes = variants if len(variants) > 1 else [token]
        return [(probe, resolver.resolve_token(probe)) for probe in probes]
    core = normalize_address_core(token)
    probes = list(dict.fromkeys([core, token, *variants]))
    results = [(probe, resolver.resolve_token(probe)) for probe in probes]
    # An explicit ignored probe cannot be overcome by another spelling.
    if any(result.state == 'ignored' for _, result in results):
        return [(token, None)]
    masters = {}
    for _, result in results:
        if (result.project_id and not result.project_id.startswith('raw:')
                and result.state in {'confirmed', 'suggested'}):
            masters.setdefault(result.project_id, result)
    if len(masters) > 1:
        return [(token, None)]
    if masters:
        return [(token, next(iter(masters.values())))]
    # Preserve the old complete-core fallback identity, not an arbitrary alias
    # or a differently cased display token.
    return [(core, results[0][1])]


def _single_source_address(token):
    text = _name_key(token)
    if not _ADDRESS_DOOR_RE.fullmatch(text):
        return False
    # The shared matching regex deliberately accepts arbitrary street words;
    # it is not proof that omitted-door conjunctions describe one address.
    if re.search(r"\b(?:and|or)\b|[&/;,|]", text):
        return False
    suffixes = sum(word.rstrip('.') in _STREET_SUFFIX_MAP for word in text.split())
    return suffixes == 1
