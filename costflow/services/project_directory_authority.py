"""Directory identity and hierarchy shared by desktop and server recognition."""
from __future__ import annotations

import json
import re
from typing import Any

from costflow.cost_logic import participates_in_cost_summary
from costflow.project_map import Project, make_project


def project_from_master_row(row: dict[str, Any]) -> Project:
    project_id = _text(row.get("project_id"))
    project_number = _text(row.get("project_number"))
    raw = _json_dict(row.get("raw_json"))
    parent_override = raw.get("_api_parent_id", raw.get("parent_id"))
    project = make_project(
        project_id,
        _text(row.get("project_name")),
        parent_override,
        project_number=project_number or project_id,
        participates_in_cost=participates_in_cost_summary(row.get("show_in_cost_summary"), row.get("cost_owner")),
    )
    project.default_project_id = _text(raw.get("_api_default_project_id"))
    return project


def project_source_alias_owners(rows: list[dict[str, Any]], *, ambiguous_aliases: set[str] | None = None) -> dict[str, str]:
    """Validate source aliases against current internal UIDs, without matching IDs or numbers."""
    canonical_owners: dict[str, set[str]] = {}
    for row in rows:
        key = _text(row.get("project_name")).casefold()
        uid = _text(row.get("project_id"))
        if key and uid:
            canonical_owners.setdefault(key, set()).add(uid)
    aliases: dict[str, str] = {}
    for row in rows:
        raw = _json_dict(row.get("raw_json"))
        if "_api_name_aliases" not in raw:
            continue
        values = raw["_api_name_aliases"]
        uid = _text(row.get("project_id"))
        canonical = _text(row.get("project_name")).casefold()
        if not isinstance(values, list) or not uid:
            raise ValueError("project_source_aliases_invalid")
        for value in values:
            if not isinstance(value, str) or not value.strip():
                raise ValueError("project_source_aliases_invalid")
            alias = value.strip().casefold()
            # Current names keep the original name index's ambiguity semantics.
            if alias == canonical:
                continue
            # These old child captions have no address authority on their own.
            # Keep their historical alias metadata, but do not assign an
            # unqualified LOT/HORIZONTAL token to either parent's child.
            if re.fullmatch(r"(?:horizontal|lot\s*[0-9]+)", alias):
                if ambiguous_aliases is not None:
                    ambiguous_aliases.add(alias)
                continue
            if canonical_owners.get(alias, set()) - {uid}:
                raise ValueError("project_source_alias_conflict")
            if alias in aliases and aliases[alias] != uid:
                raise ValueError("project_source_alias_conflict")
            aliases[alias] = uid
    return aliases


def _json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _text(value: Any) -> str:
    return str(value or "").strip()
