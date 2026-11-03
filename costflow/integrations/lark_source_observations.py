"""Nonfinancial shape evidence for raw Lark rows, never ledger candidates."""

from __future__ import annotations

import hashlib
import json
import re

_REASON = re.compile(r"[a-z][a-z0-9_]{0,79}\Z")


def _digest(value) -> str:
    body = json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


def _presence(fields: dict, name: str) -> str:
    if name not in fields:
        return "absent"
    value = fields[name]
    if value is None or value == "" or value == [] or value == {}:
        return "empty"
    return "present"


def _currency_shape(fields: dict) -> str:
    if "Currency" not in fields:
        return "absent"
    value = fields["Currency"]
    if value in (None, "", []):
        return "empty"
    if isinstance(value, list):
        if len(value) != 1:
            return "multiple"
        value = value[0]
    if isinstance(value, str):
        return "usd" if value.strip().upper() == "USD" else "other_text"
    return "other_type"


def _project_presence(source_id: str, fields: dict) -> str:
    names = {
        "speed_1": ("Project", "Project (Street #+Street Name Only)"),
        "speed_2": ("Project (Street #+Street Name Only)", "Project"),
        "speed_3": (
            "Project (Street #+Street Name Only) If it's for ADU, need to specific ADU",
            "Project Name", "Project (Street #+Street Name Only)", "Project",
        ),
        "payment": ("Project", "Project Name"),
    }[source_id]
    observed = [_presence(fields, name) for name in names]
    return "present" if "present" in observed else "empty" if "empty" in observed else "absent"


def flow_source_observation(source_id: str, record: dict) -> dict:
    """A provider row may be retained even when it cannot become a FLOW row."""
    if source_id not in {"speed_1", "speed_2", "speed_3", "payment"}:
        raise ValueError("api_observation_source_invalid")
    fields = record["fields"]
    if not isinstance(fields, dict):
        raise ValueError("api_observation_fields_invalid")
    result = {
        "kind": "source_row",
        "request": _presence(fields, "Request No."),
        "status": _presence(fields, "Status"),
        "project": _project_presence(source_id, fields),
        "currency_shape": _currency_shape(fields),
        "field_hash": _digest(fields),
    }
    if source_id == "speed_1" and "__api_source_evidence" in fields:
        result["parent_items"] = fields["__api_source_evidence"]["parent_items"]
    if result["request"] != "present":
        parent = result.get("parent_items", {})
        if parent.get("reference_count", 0) > 0:
            result["diagnostic"] = "missing_request_with_parent_reference"
        elif parent.get("kind") not in (None, "null", "empty_object", "empty_list"):
            result["diagnostic"] = "missing_request_with_nonempty_parent_unresolved"
        else:
            result["diagnostic"] = "missing_request_template_candidate"
    elif source_id != "payment" and result["currency_shape"] in {
        "other_text", "other_type", "multiple",
    }:
        result["diagnostic"] = "currency_" + result["currency_shape"]
    return result


def contract_source_observation(source_id: str, record: dict, *,
                                outcome: str, reason: str | None = None,
                                unselected_present_count: int = 0) -> dict:
    """Partial ADU/SFH rows remain observations, not invented contracts."""
    if source_id not in {"sfh_contracts", "adu_contracts"} or outcome not in {
        "parsed", "known_fields_empty", "issue",
    } or (reason is not None and not _REASON.fullmatch(reason)):
        raise ValueError("api_observation_contract_invalid")
    if type(unselected_present_count) is not int or not 0 <= unselected_present_count <= 1000:
        raise ValueError("api_observation_contract_invalid")
    fields = record["fields"]
    if not isinstance(fields, dict):
        raise ValueError("api_observation_fields_invalid")
    sfh = source_id == "sfh_contracts"
    awarded = fields.get("Awarded")
    result = {
        "kind": "source_row", "outcome": outcome,
        "project": _presence(fields, "PROJECT" if sfh else "Project"),
        "scope": _presence(fields, "Description" if sfh else "Trade/Materials Needed"),
        "vendor": _presence(fields, "Bidders Request" if sfh else "Awarded Bidder"),
        "bid": _presence(fields, "Bid Amount" if sfh else "Bid Price"),
        "awarded": ("absent" if "Awarded" not in fields else
                    "true" if awarded is True else "false" if awarded is False else
                    "empty" if awarded in (None, "", []) else "unreadable"),
        "field_hash": _digest(fields),
        "unselected_present_count": unselected_present_count,
    }
    if reason:
        result["reason"] = reason
    return result
