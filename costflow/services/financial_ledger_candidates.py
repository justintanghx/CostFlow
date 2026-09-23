"""Content binding for the existing ledger dialog's read-only candidates."""

import hashlib
import json

from costflow.services.financial_ledger import RULE_VERSION


def candidate_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


def candidate_request(draft):
    # Include all parsed payment identities, not decisions or cloud commands.
    request = {"project_id": draft["project_id"], "lines": draft["lines"],
               "previous_lines": draft.get("previous_lines") or []}
    if "adjusted_lines" in draft:
        request["adjusted_lines"] = draft["adjusted_lines"]
    elif draft.get("payment_changes") or draft.get("published_adjustments"):
        from dataclasses import asdict

        from .financial_ledger_adjustments import review_payments

        request["adjusted_lines"] = [asdict(line) for line in review_payments(draft).merged.effective]
    return request


def verify_candidates(value, request, *, org_id, user_id, project_id):
    scope = value.get("scope") or {}
    rows, groups = value.get("rows", []), value.get("groups", [])
    allowed = set(scope.get("visible_project_ids") or [])
    if scope.get("allow_unassigned") is True:
        allowed.add("")
    identities = [row.get("row_id") for row in rows]
    body = {key: item for key, item in value.items() if key != "candidate_revision"}
    if (value.get("complete") is not True or value.get("schema") != "ledger_candidates.v1"
            or value.get("rule_version") != RULE_VERSION
            or scope.get("org_id") != org_id or scope.get("user_id") != user_id
            or scope.get("project_id") != project_id
            or project_id not in scope.get("visible_project_ids", [])
            or value.get("request_hash") != candidate_hash(candidate_request(request))
            or value.get("candidate_revision") != candidate_hash(body)
            or value.get("content_hash") != candidate_hash(value.get("rows"))
            or value.get("read_scope", {}).get("returned_leaf_count") != len(rows)
            or len(set(identities)) != len(identities) or any(not identity for identity in identities)
            or any(row.get("recognized_project_id") not in allowed for row in rows)
            or any(group.get("project_id") not in allowed for group in groups)
            or {leaf for group in groups for leaf in group.get("leaf_ids", [])} != set(identities)):
        raise ValueError("ledger candidate identity, completeness or content changed")
    return value
