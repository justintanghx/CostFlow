"""Conservative project identity for source rows without a master record.

An exact name/alias or one unique complete street address can select a master.
Display numbers, partial streets and fuzzy suggestions never select financial ownership.
The provisional key is a relation key, not a row in the project master.
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .project_map import complete_address_core, explicit_alternate_door_cores

PROVISIONAL_PREFIX = "raw-project:"


def project_name_key(value: Any) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def _address_location_key(value: str) -> str:
    return " ".join(project_name_key(value).partition(",")[2].replace(",", " ").split())


def provisional_project_id(source_name: Any) -> str:
    key = project_name_key(source_name)
    if not key:
        raise ValueError("project_name_required")
    return PROVISIONAL_PREFIX + hashlib.sha256(key.encode("utf-8")).hexdigest()


def confirmed_project_aliases(row: Mapping[str, Any]) -> frozenset[str]:
    """Only published names and explicitly accepted API aliases can own source data."""
    raw = row.get("raw_json") or {}
    if isinstance(raw, str):
        import json

        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = {}
    aliases = raw.get("_api_name_aliases", ()) if isinstance(raw, dict) else ()
    if not isinstance(aliases, (list, tuple)):
        aliases = ()
    names = [value for value in (row.get("project_name"), *aliases)
             if isinstance(value, str)]
    keys = {key for value in names if (key := project_name_key(value))}
    # A published combined-door address explicitly names both complete streets.
    # Expand only the published name, never a suggestion or a partial door number.
    published = row.get("project_name")
    if isinstance(published, str):
        keys.update(project_name_key(core)
                    for core in explicit_alternate_door_cores(published))
    return frozenset(keys)


@dataclass(frozen=True)
class ProjectIdentity:
    source_name: str
    project_id: str
    project_name: str
    state: str


def resolve_project_identity(
    source_name: Any, master_rows: Iterable[Mapping[str, Any]]
) -> ProjectIdentity:
    """Use a unique confirmed name/address, otherwise preserve the source name.

    Callers must supply active master rows for their organization. Duplicate
    full names are intentionally left provisional until a person disambiguates.
    """
    raw = str(source_name or "").strip()
    key = project_name_key(raw)
    if not key:
        raise ValueError("project_name_required")
    rows = [dict(row) for row in master_rows]
    matches = []
    for row in rows:
        if (key in confirmed_project_aliases(row)
                and str(row.get("project_id") or "").strip()
                and not row.get("is_deleted")):
            matches.append(row)
    matches = list({str(row["project_id"]): row for row in matches}.values())
    # A shorter street label may omit the city/ZIP; a supplied but different
    # city/ZIP is not evidence that the two names refer to the same project.
    if "\n" not in raw:
        core = complete_address_core(raw)
        if core:
            location = _address_location_key(raw)
            core_matches = [dict(row) for row in rows
                            if str(row.get("project_id") or "").strip()
                            and not row.get("is_deleted")
                            and any((complete_address_core(alias) == core
                                     or core in explicit_alternate_door_cores(alias))
                                    and (not location or location == _address_location_key(alias))
                                    for alias in confirmed_project_aliases(row))]
            matches = list({str(row["project_id"]): row
                            for row in (*matches, *core_matches)}.values())
    if not matches and "\n" in raw:
        # Some source forms put an exact, complete project name on the first
        # line and free-form work notes below it. Never turn a substring,
        # address number or first-line fragment into an owner. The note must
        # not name a second active master/accepted alias either.
        first = project_name_key(raw.splitlines()[0])
        first_matches = [dict(row) for row in rows
                         if first in confirmed_project_aliases(row)
                         and str(row.get("project_id") or "").strip()
                         and not row.get("is_deleted")]
        first_matches = list({str(row["project_id"]): row for row in first_matches}.values())
        if len(first_matches) == 1:
            chosen = first_matches[0]
            tail = project_name_key(" ".join(raw.splitlines()[1:]))
            competing = any(
                str(row.get("project_id")) != str(chosen["project_id"])
                and not row.get("is_deleted")
                and any(alias and alias in tail for alias in confirmed_project_aliases(row))
                for row in rows
            )
            if not competing:
                matches = first_matches
            else:
                return ProjectIdentity(raw, provisional_project_id(raw), raw, "ambiguous")
        elif len(first_matches) > 1:
            return ProjectIdentity(raw, provisional_project_id(raw), raw, "ambiguous")
    if len(matches) == 1:
        match = matches[0]
        return ProjectIdentity(raw, str(match["project_id"]), str(match["project_name"]), "confirmed")
    state = "ambiguous" if matches else "provisional"
    return ProjectIdentity(raw, provisional_project_id(raw), raw, state)
