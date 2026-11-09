"""Reviewed workbook sheet scope used by discovery and publication qualification.

These are source locations, never project identities. A selected sheet still
needs normal schema, formula, project-name and financial qualification.
"""

from __future__ import annotations

import json
from pathlib import Path

from costflow.paths import project_root

from .lark_api_registry import registered_sources

_DECISIONS = Path(project_root()) / "config" / "lark_budget_source_decisions.json"


def _source_decisions() -> dict:
    try:
        data = json.loads(_DECISIONS.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("budget_source_decisions_unavailable") from exc
    if type(data.get("production_enabled")) is not bool or data.get("project_number_fallback_allowed") is not False:
        raise ValueError("budget_source_decisions_invalid")
    return data


def require_production_source_qualification() -> None:
    """A source-choice record is not approval to publish every financial page."""
    decisions = _source_decisions()
    if (decisions.get("production_enabled") is not True
            or decisions.get("qualification_complete") is not True):
        raise ValueError("api_business_source_qualification_incomplete")


def sfh_sheet_selection() -> dict[str, dict]:
    """Give a collector explicit choices without treating all 97 tabs as one budget."""
    selections = {}
    excluded = set()
    for item in _source_decisions()["sfh_source_selections"]:
        sheet_id = item["selected_sheet_id"]
        if sheet_id in selections or sheet_id in excluded:
            raise ValueError("budget_source_decisions_conflict")
        selections[sheet_id] = item
        excluded.update(item.get("excluded_alternate_sheet_ids", ()))
    for binding in _source_decisions()["confirmed_name_bindings"]:
        sheet_id = binding["source_sheet_id"]
        if sheet_id in selections or sheet_id in excluded:
            raise ValueError("budget_source_decisions_conflict")
        selections[sheet_id] = {"selected_sheet_id": sheet_id, **binding}
    if set(selections) & excluded:
        raise ValueError("budget_source_decisions_conflict")
    return selections


def paused_sfh_sheet_ids() -> frozenset[str]:
    """User-paused source tabs cannot become eligible through a workbook link."""
    token = next(item.document_token for item in registered_sources()
                 if item.source_id == "sfh_budget")
    return frozenset(item["source_sheet_id"] for item in _source_decisions()["disabled_sources"]
                     if item["source_document_token"] == token and item["collect"] is False)


def budget_version_choice(document_token: str) -> dict | None:
    """Return the user-confirmed formal sheet for a linked budget document."""
    return next((item for item in _source_decisions()["budget_versions"]
                 if item["document_token"] == document_token), None)


def qualify_budget_sheet(source: str, candidate: dict) -> tuple[str, ...]:
    """Check collector output against user choices before staging or writing.

    No title, project number, row order or stale workbook hyperlink can turn an
    excluded sheet into the selected one. Unreviewed SFH tabs need a separate
    source qualification; this helper does not invent one.
    """
    scan = candidate["scan"]
    sheet_id = scan["sheet_name"]
    token = candidate.get("source_document_token")
    decisions = _source_decisions()
    if source == "sfh_budget":
        sfh_token = next(item.document_token for item in registered_sources() if item.source_id == source)
        if token != sfh_token:
            raise ValueError("api_sfh_budget_document_unqualified")
        selected = sfh_sheet_selection()
        if sheet_id not in selected:
            excluded = set(paused_sfh_sheet_ids()) | {
                alternative
                for choice in selected.values()
                for alternative in choice.get("excluded_alternate_sheet_ids", ())
            }
            proof = candidate.get("source_selection")
            if (sheet_id in excluded or not isinstance(proof, dict)
                    or proof.get("kind") != "sfh_summary_link"
                    or proof.get("summary_sheet_id") != "8MC0X5"
                    or proof.get("target_sheet_id") != sheet_id
                    or type(proof.get("summary_row")) is not int
                    or not 1 <= proof["summary_row"] <= 10_000
                    or not isinstance(proof.get("summary_hash"), str)
                    or len(proof["summary_hash"]) != 64
                    or any(char not in "0123456789abcdef" for char in proof["summary_hash"])):
                raise ValueError("api_sfh_budget_sheet_unqualified")
            return ()
        choice = selected[sheet_id]
        issues = []
        proof = candidate.get("source_selection")
        observed_disagreement = (proof.get("summary_link_disagreement")
                                 if isinstance(proof, dict) else None)
        if observed_disagreement is not None:
            observed_targets = proof.get("observed_summary_target_sheet_ids")
            if (
                proof.get("kind") != "user_selection"
                or type(observed_disagreement) is not bool
                or proof.get("summary_row") != choice.get("summary_row")
                or not isinstance(proof.get("summary_hash"), str)
                or len(proof["summary_hash"]) != 64
                or not isinstance(observed_targets, list)
                or any(not isinstance(target, str) or not target for target in observed_targets)
                or observed_targets != sorted(set(observed_targets))
                or observed_disagreement != (observed_targets != [sheet_id])
            ):
                raise ValueError("api_sfh_summary_observation_unqualified")
        if (observed_disagreement if observed_disagreement is not None
                else choice.get("link_disagreement_requires_visible_issue")):
            issues.append("sfh_summary_link_disagrees_with_user_choice")
        if choice.get("source_formula_issue_requires_visible_warning"):
            issues.append("sfh_source_formula_issue")
        return tuple(issues)
    if any(token == item["source_document_token"] and sheet_id == item["source_sheet_id"]
           for item in decisions["disabled_sources"]):
        raise ValueError("api_budget_source_paused")
    if source == "budget_directory":
        for choice in decisions["budget_versions"]:
            if token == choice["document_token"]:
                if sheet_id != choice["selected_sheet_id"]:
                    raise ValueError("api_budget_directory_sheet_unqualified")
                proof = candidate.get("source_selection")
                if isinstance(proof, dict) and "observed_link_sheet_ids" in proof:
                    observed = proof["observed_link_sheet_ids"]
                    if (not isinstance(observed, list)
                            or any(not isinstance(target, str) or not target for target in observed)
                            or observed != sorted(set(observed))
                            or type(proof.get("link_disagreement")) is not bool
                            or proof["link_disagreement"] != bool(observed and observed != [sheet_id])):
                        raise ValueError("api_budget_directory_link_observation_unqualified")
                if isinstance(proof, dict) and proof.get("link_disagreement") is True:
                    return ("budget_directory_link_disagrees_with_user_choice",)
                return ()
    return ()
