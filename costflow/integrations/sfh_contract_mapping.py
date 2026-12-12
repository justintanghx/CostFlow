"""Read-only SFH contract candidates bound to the captured source schema.

No writes or implicit coverage inference. Callers must supply shared resolvers,
a code dictionary before candidates can become cost facts.
"""

import json
import re
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal

from costflow.integrations.lark_business_mapping import (
    FieldBinding,
    bind_fields,
    lark_text_value,
)
from costflow.project_addresses import site_mentions, site_part
from costflow.project_map import (
    _ADDRESS_DOOR_RE,
    _STREET_SUFFIX_MAP,
    _name_key,
    expanded_address_cores,
    normalize_address_core,
    project_label_positions,
)
from costflow.services.contract_source_allocation import (
    cent_shares,
    money_minor,
    source_supplier_name_key,
)
from costflow.services.cost_code_utils import (
    exact_cost_code_entry,
    source_cost_code_items,
)
from costflow.services.link_opening import normalize_authoritative_url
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


# Verified optional rich-text SOW from the SFH schema. Older captures lacking
# this field keep their original mapping behavior.
SFH_SOW_BINDING = FieldBinding("sow", "fldHQcGdmO", 1)
SFH_PROPOSAL_LINK = FieldBinding("proposal_link", "fldPSIdrN1", 15)
# Optional current SFH fields carrying separate per-house/linked detail
# evidence. Bind stable field IDs; display names are never lookup guesses.
_TRADE_DETAIL_FIELD_TYPES = {
    "fldPX6mKee": 18, "fldbD0DGOv": 18, "fldntW2qbO": 18,
    "fldqY8jJxJ": 18, "fldfvFbyic": 18, "fldxXRVxTt": 18,
    "fldG5XMxzk": 18, "fldrDSMdr4": 18, "fldIzIAgF1": 18,
    "fldwIWgxnn": 18, "fld6vVUHjW": 2, "fldy8IjROk": 2, "fldlR6Co0D": 2,
}
_EXACT_CODE = re.compile(r"[0-9]{2}-[0-9]{2}-[0-9]{4}\Z")
_TRADE_CODE_BASIS = "source_unique_subcontract_trade_dictionary_label"
# An absent catalog entry does not make these scopes synonyms. The broad
# Demolition caption cannot distinguish general from Selective Demolition.
_DISTINCT_TRADE_CODE_SCOPES = frozenset({("02-41-0000", "02-40-0000")})
_LOT_TOKEN = re.compile(r"\blots?\b", re.IGNORECASE)
_LOT_START = re.compile(r"^\s*lot\s+([0-9]{1,3})(?=\s|$|[.:-])", re.IGNORECASE)
_LOT_RANGE_SUFFIX = re.compile(r"^\s*(?:[,/&+]|(?:and|or|to|through|thru)\b|[-–—]\s*\d|\d)", re.IGNORECASE)
_REGISTERED_LOT = re.compile(r"(.+?)\s+(?:-\s*)?lot\s+([0-9]{1,3})(?:,\s*[^,]+(?:,\s*[^,]+)*)?$", re.IGNORECASE)


def empty(value):
    return value is None or value == "" or value == []


def _allocated_details(projects, codes, code_text, amount):
    """Allocate a stated code amount first, and share only the remaining cents."""
    known = {}
    # A currency amount belongs to its code only when both occur in one
    # unambiguous entry. Unbound amounts must not be silently averaged away.
    for entry in re.split(r"[;\n；]", code_text):
        if "$" not in entry:
            continue
        keys = source_cost_code_items(entry)
        amounts = re.findall(r"(?<![\w.-])(-?\$\s*-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)(?![\d.,])", entry)
        if len(keys) != 1 or len(amounts) != 1 or keys[0] in known or entry.count("$") != 1:
            raise ValueError("details:ambiguous_code_amount")
        known[keys[0]] = money_minor(amounts[0].replace("$", "").replace(",", "").strip())
    total = money_minor(amount)
    missing = sorted(set(codes) - known.keys())
    remainder = total - sum(known.values())
    if (not missing and remainder) or (total >= 0 and remainder < 0) or (total < 0 and remainder > 0):
        raise ValueError("details:source_total_mismatch")
    if missing:
        allocated = dict(zip(missing, cent_shares(remainder, len(missing)), strict=True))
    else:
        allocated = {}
    project_ids = sorted(p["project_id"] for p in projects)
    lines = []
    for code in sorted(codes):
        cents = known[code] if code in known else allocated[code]
        basis = "residual_equal_share" if known else "equal_share"
        if code in known:
            basis = "source_code_amount"
        for project_id, share in zip(project_ids, cent_shares(cents, len(project_ids)), strict=True):
            lines.append({"project_id": project_id, "code": code, "amount": str(Decimal(share).scaleb(-2)),
                          "source_item_id": json.dumps([project_id, code], separators=(",", ":")),
                          "basis": basis})
    return lines


def _single_trade_cost_code(trade, unknown_code, index):
    """Resolve only an exact active terminal description in the stated division."""
    from costflow.cost_rollup import code_ancestors

    if not (_EXACT_CODE.fullmatch(unknown_code) and isinstance(trade, str)):
        return ""
    label = " ".join(trade.split()).casefold()
    if not label:
        return ""
    entries = getattr(index, "ordered", ())
    matches = [
        entry.code for entry in entries
        if entry.code and " ".join(entry.description.split()).casefold() == label
    ]
    if len(matches) != 1:
        return ""
    code = matches[0]
    if ((unknown_code, code) in _DISTINCT_TRADE_CODE_SCOPES
            or not _EXACT_CODE.fullmatch(code) or code[:2] != unknown_code[:2]
            or code.endswith("-00-0000")
            or exact_cost_code_entry(code, index) is None
            or sum(entry.code == code for entry in entries) != 1
            or any(code in code_ancestors(entry.code) for entry in entries)):
        return ""
    return code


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
        if any(field.get("field_id") == SFH_PROPOSAL_LINK.field_id for field in schema):
            self.fields.update(bind_fields(schema, (SFH_PROPOSAL_LINK,)))
        if any(field.get("field_id") == SFH_SOW_BINDING.field_id and
               field.get("type") == SFH_SOW_BINDING.field_type for field in schema):
            self.fields.update(bind_fields(schema, (SFH_SOW_BINDING,)))
        self.project_resolver = project_resolver
        self.vendor_resolver = vendor_resolver
        self.code_index = code_index
        trade_detail = [field for field in schema if field.get("field_id") in _TRADE_DETAIL_FIELD_TYPES]
        self.trade_detail_fields = tuple(field.get("field_name") for field in trade_detail)
        self.trade_detail_schema_valid = (
            all(field.get("type") == _TRADE_DETAIL_FIELD_TYPES[field["field_id"]]
                and isinstance(field.get("field_name"), str) and field["field_name"]
                for field in trade_detail)
            and len({field["field_id"] for field in trade_detail}) == len(trade_detail)
            and len(set(self.trade_detail_fields)) == len(trade_detail)
        )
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
                        if role == "vendor":
                            out["vendor_unmatched_state"] = result.state
                            out["vendor_name"] = getattr(result, "unlisted_name", "") or ""
                    else:
                        out[role + "_id"] = getattr(result, role + "_id")
                        out[role + "_name"] = getattr(result, role + "_name")
                        out[role + "_resolution_state"] = result.state
                except (ValueError, TypeError, AttributeError):
                    issues.append(role + ":resolver_error")
        # A source-observed supplier is distinct from an adopted master ID.
        # Keep the original, typed label for commitments; never promote a
        # suggested/ambiguous supplier ID or suppress its review state.
        unresolved_vendor_issues = {"vendor:master_resolution_pending", "vendor:unresolved"}
        if (not out["vendor_id"] and source_supplier_name_key(out["vendor_raw"])
                and any(issue in unresolved_vendor_issues for issue in issues)):
            out["source_supplier"] = {
                "name": out["vendor_raw"],
                "field": self.fields[vendor_role],
                "match_review": out.get("vendor_unmatched_state") not in {"unmatched"},
            }
            out["vendor_review_issues"] = [issue for issue in issues if issue in unresolved_vendor_issues]
            issues[:] = [issue for issue in issues if issue not in unresolved_vendor_issues]
        elif (out["vendor_id"] and source_supplier_name_key(out["vendor_raw"])
                and source_supplier_name_key(out["vendor_raw"]) != source_supplier_name_key(out["vendor_name"])):
            # Preserve the exact original alias for ambiguity checks only.
            out["source_supplier"] = {"name": out["vendor_raw"],
                "field": self.fields[vendor_role], "match_review": False}
        # A SingleSelect label can contain several independently owned doors.
        # Reuse the existing address expansion and resolver, not a new fuzzy rule.
        out["projects"] = []
        source_tokens = []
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
            if len(source_tokens) == 1 and "sow" in self.fields:
                explicit_lot, lot_project = _source_single_lot(val("sow"), out["project_raw"], self.project_resolver)
                if explicit_lot == "multiple":
                    issues.append("details:real_project_amounts_missing")
                elif explicit_lot and len(resolved_projects) == 1 and not unresolved:
                    out["source_project_lot"] = explicit_lot
                    # Retain the full proven Lot identity without inventing a
                    # master ID or letting a bare parent flow cover this Lot.
                    # The original provider PROJECT/SOW fields stay unchanged.
                    if lot_project is None:
                        qualified = f'{out["project_raw"]} - Lot {explicit_lot}'
                        raw_key = "raw:" + qualified
                        resolved_projects = {raw_key:
                            {"project_id": raw_key, "project_name": qualified}}
                    else:
                        resolved_projects = {lot_project.project_id: {
                            "project_id": lot_project.project_id,
                            "project_name": lot_project.project_name,
                        }}
            out["projects"] = list(resolved_projects.values())
            if len(out["projects"]) == 1:
                parts = {site.part for token in source_tokens
                         for site in site_mentions(token, project_field=True) if site.part}
                if out.get("source_project_lot"):
                    parts.add("lot " + out["source_project_lot"].lower())
                if parts:
                    out["source_site_parts"] = sorted(part.casefold() for part in parts)
            if unresolved:
                issues.append("project:source_components_unresolved")
                out["project_id"] = out["project_name"] = ""
            elif len(resolved_projects) == 1:
                project = next(iter(resolved_projects.values()))
                out["project_id"] = project["project_id"]
                out["project_name"] = project["project_name"]
            else:
                out["project_id"] = out["project_name"] = ""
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
        code_text = ""
        detail_basis = "source_single_project_single_code"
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
            sow_unresolved = False
            if "sow" in self.fields and not empty(val("sow")):
                try:
                    sow_unresolved = (_LOT_TOKEN.search(lark_text_value(val("sow"))) is not None
                                      and not out.get("source_project_lot"))
                except (ValueError, TypeError):
                    sow_unresolved = True
            # The source multiselect can also contain materials. Restrict
            # fallback to explicit subcontract trade evidence, never a guess
            # from attachments, vendor, project, or a mixed source allocation.
            fallback = (
                _single_trade_cost_code(out["scope"][0], out["codes"][0], self.code_index)
                if (len(out["codes"]) == 1 and out["codes"][0] == code_text.strip()
                    and len(out["scope"]) == 1 and out["method"].casefold() == "subcontractor"
                    and len(source_tokens) == len(out["projects"]) == 1 and out["project_id"]
                    and not sow_unresolved and self.trade_detail_schema_valid
                    and all(empty(raw.get(key)) or raw.get(key) == {}
                            for key in self.trade_detail_fields)
                    and out["awarded"] is True and cell.presence == "value"
                    and cell.amount is not None and cell.amount > 0
                    and not any(not issue.startswith("date:") for issue in issues))
                else ""
            )
            if fallback:
                out["codes"] = [fallback]
                detail_basis = _TRADE_CODE_BASIS
            else:
                issues.append("codes:unknown")
        # Proposals and signed Contract files are separate source evidence.
        # Neither an attachment filename nor its presence proves a cost split.
        if "proposal_link" in self.fields:
            link_cell = val("proposal_link")
            if not empty(link_cell):
                out["preview_url"] = normalize_authoritative_url(link_cell.get("link") if isinstance(link_cell, dict) else "")
                if not out["preview_url"]:
                    issues.append("proposals:invalid_source_link")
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
                    "basis": detail_basis,
                }
            ]
        elif (out["projects"] and out["codes"] and out["amount"] is not None
              and self.code_index is not None
              and all(exact_cost_code_entry(c, self.code_index) for c in out["codes"])
              and "project:source_components_unresolved" not in issues
              and "details:real_project_amounts_missing" not in issues):
            try:
                out["details"] = _allocated_details(out["projects"], out["codes"], code_text, out["amount"])
            except ValueError as exc:
                issues.append(str(exc))
            detail_ready = bool(out["details"])
        blocking = [
            issue for issue in issues if not issue.startswith(("date:", "proposals:", "contract_attachments:"))
        ]
        out["eligible"] = bool(
            detail_ready
            and (out["vendor_id"] or out.get("source_supplier"))
            and out["awarded"] is True
            and not blocking
        )
        return out


def _source_single_lot(value, raw_project, resolver):
    # Only an unqualified explicit street plus one leading, unambiguous SOW
    # Lot. Never use filenames, numeric suffixes of master IDs, or prices.
    if _LOT_TOKEN.search(raw_project) or not _single_source_address(raw_project):
        return None, None
    try:
        sow = lark_text_value(value)
    except (ValueError, TypeError):
        return None, None
    match = _LOT_START.match(sow)
    if not match:
        explicit_range = re.search(
            r"\blots\s+[0-9]{1,3}\s*(?:[,/&+–—-]|and\b|or\b|to\b|through\b|thru\b)\s*[0-9]",
            sow, re.IGNORECASE)
        return ("multiple", None) if explicit_range or re.match(r"^\s*all\s+lots\b", sow, re.IGNORECASE) else (None, None)
    if len(_LOT_TOKEN.findall(sow)) != 1 or _LOT_RANGE_SUFFIX.match(sow[match.end():]):
        return "multiple", None
    part, _ = site_part(sow.strip())
    lot = part.removeprefix("lot ").title()
    qualified_name = f"{raw_project} - Lot {lot}"
    if hasattr(resolver, "field_projects"):
        resolutions = resolver.field_projects(qualified_name, project_field=True)
        if len(resolutions) == 1:
            result = resolutions[0]
            if result.project_id and result.state in {"confirmed", "suggested"}:
                return lot, result
            if result.original_name and result.state == "unmatched":
                return lot, type(result)(raw_token=qualified_name, project_id=result.key,
                                         project_name=result.original_name, state=result.state)
        return lot, None
    core = normalize_address_core(raw_project)
    index = getattr(resolver, "index", None)
    matches = []
    for project in getattr(index, "by_door", {}).get(core.split(" ", 1)[0], ()):
        qualified = _REGISTERED_LOT.fullmatch(_name_key(project.name))
        if (qualified and str(int(qualified[2])) == lot and _single_source_address(qualified[1])
                and normalize_address_core(qualified[1]) == core):
            matches.append(project)
    if len(matches) == 1:
        result = resolver.resolve_token(matches[0].name)
        identities = getattr(resolver, "authority_identities", {})
        expected_id = identities.get(matches[0].project_id, {}).get("project_id", matches[0].project_id)
        if result.state == "confirmed" and result.project_id == expected_id:
            return lot, result
    return lot, None


def source_project_resolutions(token, resolver):
    """Group match aliases for one complete source address, not extra projects."""
    if hasattr(resolver, "field_projects"):
        results = resolver.field_projects(token, project_field=True)
        return [(result.raw_token, result) for result in results] or [(token, None)]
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
