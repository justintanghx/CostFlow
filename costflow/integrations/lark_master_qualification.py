"""Use the shared name policies to bind a captured source name to a master row.

This is a pure, prepublication lookup. The returned identity is a provider
candidate identity, not a business project number or a new master row. Unknown
project names remain provisional for the shared migration-104 writer; a
supplier name with more than one source owner remains ambiguous.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from costflow.project_identity import resolve_project_identity
from costflow.services.supplier_identity import supplier_resolver


def _source_key(identity: list[str]) -> str:
    if not isinstance(identity, list) or not identity or any(
        not isinstance(part, str) or not part for part in identity
    ):
        raise ValueError("lark_master_identity_invalid")
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class NameQualification:
    state: str
    source_identity: tuple[str, ...] | None
    provisional_key: str = ""


class LarkMasterQualification:
    """One consistent directory snapshot for all downstream source roles."""

    def __init__(self):
        self._projects = None
        self._vendors = None
        self._project_sources = {}
        self._vendor_sources = {}
        self._supplier_resolver = None

    def observe_master_candidates(self, source: str, candidates) -> None:
        if source not in {"project_master", "vendor_master"}:
            raise ValueError("lark_master_source_invalid")
        if (source == "project_master" and self._projects is not None) or (
            source == "vendor_master" and self._vendors is not None
        ):
            raise ValueError("lark_master_capture_repeated")
        rows = []
        sources = {}
        for candidate in candidates:
            if not isinstance(candidate, dict) or not isinstance(candidate.get("values"), dict):
                raise ValueError("lark_master_candidate_invalid")
            identity = candidate.get("identity")
            key = _source_key(identity)
            if key in sources:
                raise ValueError("lark_master_identity_duplicate")
            values = candidate["values"]
            name_field = "project_name" if source == "project_master" else "vendor_name"
            name = values.get(name_field)
            if not isinstance(name, str) or not name.strip():
                raise ValueError("lark_master_name_invalid")
            if source == "project_master":
                if values.get("project_number") != "":
                    raise ValueError("lark_project_number_not_identity")
                rows.append({"project_id": key, "project_name": name, "is_deleted": False})
            else:
                rows.append({"vendor_id": key, "vendor_name": name,
                             "vendor_number": "", "recognition_aliases": ()})
            sources[key] = tuple(identity)
        if not rows:
            raise ValueError("lark_master_empty")
        if source == "project_master":
            self._projects, self._project_sources = rows, sources
        else:
            self._vendors, self._vendor_sources = rows, sources
            self._supplier_resolver = supplier_resolver(rows)

    def project(self, name: str) -> NameQualification:
        if self._projects is None:
            raise ValueError("lark_project_master_unobserved")
        result = resolve_project_identity(name, self._projects)
        if result.state != "confirmed":
            return NameQualification(result.state, None, result.project_id)
        return NameQualification("confirmed", self._project_sources[result.project_id])

    def vendor(self, name: str) -> NameQualification:
        if self._supplier_resolver is None:
            raise ValueError("lark_vendor_master_unobserved")
        result = self._supplier_resolver.resolve(name)
        # The source directory has no vetted alias list. A fuzzy/substring
        # suggestion may aid review but cannot own a new financial record.
        if result.state == "confirmed" and result.method == "exact_name":
            return NameQualification("confirmed", self._vendor_sources[result.vendor_id])
        state = "ambiguous" if result.state == "ambiguous" else "unmatched"
        return NameQualification(state, None)
