"""Normalize local project displays without inventing server mutation authority."""

from copy import deepcopy

from costflow.services.project_fact_views import build_project_view_native
from costflow.services.project_facts import ASSEMBLER_VERSION, ReadModelUnavailable
from costflow.services.runtime_presentation import (
    PRESENTATION_CONTRACT_VERSION,
    missing_presentation_requirements,
    normalize_runtime_presentation_row,
    presentation_contract_payload,
    presentation_state,
    presentation_widget_fields,
    semantic_presentation_total_count,
    validate_runtime_presentation_rows,
)

_AUTHORITY_FIELDS = (
    "entity_type", "entity_id", "row_revision", "field_revisions", "editable_fields", "field_mutations", "row_actions",
)


def _row_authority(payload, view_key, row):
    values = row.get("values") or {}
    authority = payload.get("authority") or {}
    candidates = [(view_key, str(row["row_key"]))]
    required = False
    if view_key == "cost_code":
        kind = str(values.get("row_kind") or "")
        if kind == "detail":
            # Display grouping can canonicalize a historical code plus label.
            # Keep the server descriptor bound to the original verified leaf.
            if row.get("authority_row_key"):
                candidates.append(("cost_code", str(row["authority_row_key"])))
            candidates.append(("flow", str(values.get("row_id") or "")))
            required = True
        elif kind == "header":
            candidates.extend(("cost_code", str(values.get(field) or ""))
                              for field in ("scope_cost_code_key", "scope_cost_code", "cost_code_key"))
            required = True
    elif view_key == "supplier" and values.get("vendor_id"):
        candidates.append(("supplier", str(values["vendor_id"])))
        required = True
    elif view_key == "cost_summary":
        candidates.append(("cost_summary", payload["project_id"]))
        required = True
    for section, key in candidates:
        value = (authority.get(section) or {}).get(key)
        if value is not None:
            if not isinstance(value, dict) or any(field not in value for field in _AUTHORITY_FIELDS):
                raise ReadModelUnavailable("project facts edit authority is incomplete")
            return deepcopy(value)
    if required:
        raise ReadModelUnavailable("project facts do not contain the row edit authority")
    return {"entity_type": "read_model", "entity_id": str(row["row_key"]), "row_revision": int(payload["revision"]),
            "field_revisions": {}, "editable_fields": [], "field_mutations": {}, "row_actions": {}}


def materialize_project_view(payload, view_key, *, expected_hash, expected_org_id, expected_project_id,
                             preferences=None, content_hash_schema="snapshot_canonical.v1"):
    """Produce existing UI rows while retaining the independently verified facts hash."""
    from costflow.services.cloud_runtime import canonical_preferences_hash

    native = build_project_view_native(payload, view_key, expected_hash=expected_hash, content_hash_schema=content_hash_schema,
                                       expected_org_id=expected_org_id, expected_project_id=expected_project_id)
    rows = []
    for raw in native["rows"]:
        authority = _row_authority(payload, view_key, raw)
        values = {**dict(raw.get("values") or {}), **dict(authority.get("binding_values") or {})}
        presentation, values = normalize_runtime_presentation_row(
            view_key, row_key=raw["row_key"], raw=raw, values=values,
            presentation_contract_version=PRESENTATION_CONTRACT_VERSION)
        rows.append({**presentation, "row_key": raw["row_key"], "values": values,
                     **{field: authority[field] for field in _AUTHORITY_FIELDS}})
    rows = list(validate_runtime_presentation_rows(view_key, rows))
    excluded = {"rows", "view_key", "schema_version", "projection_revision", "generated_at", "complete",
                "source_complete", "empty_authority_verified", "has_more", "total_count", "widget_payload"}
    presentation = {
        "kind": view_key, "source_schema_version": payload["schema_version"],
        "contract": presentation_contract_payload(view_key, PRESENTATION_CONTRACT_VERSION),
        "metadata": {key: value for key, value in native.items() if key not in excluded},
        "authority_evidence": {"source_complete": True, "empty_query_complete": native["empty_authority_verified"],
                               "project_row_counts": {payload["project_id"]: len(rows) if view_key == "cost_summary" else 0}},
    }
    if "widget_payload" in native:
        presentation["widget_payload"] = {key: value for key, value in native["widget_payload"].items()
                                           if key in presentation_widget_fields(view_key, PRESENTATION_CONTRACT_VERSION)}
    total_count = semantic_presentation_total_count(view_key, rows, presentation)
    missing = missing_presentation_requirements(view_key, rows, presentation, native, PRESENTATION_CONTRACT_VERSION)
    state, missing = presentation_state(native, total_count=total_count, missing_requirements=missing)
    pref = dict(preferences if preferences is not None else (payload.get("preferences") or {}).get(view_key) or {})
    if pref and (str(pref.get("view_key") or "") != view_key or
                 pref.get("content_hash") != canonical_preferences_hash(pref)):
        raise ReadModelUnavailable("project facts view preferences do not match their independent hash")
    pref = {"view_key": view_key, "preferences": deepcopy(pref.get("preferences") or pref.get("preferences_json") or {}),
            "revision": int(pref.get("revision") or 0)}
    pref["content_hash"] = canonical_preferences_hash(pref)
    return {
        "schema_version": "cloud_ui_snapshot.v1", "view_key": view_key,
        "presentation_contract_version": PRESENTATION_CONTRACT_VERSION,
        "state": state, "missing_requirements": list(missing), "total_count": total_count, "complete": True,
        "projection_revision": payload["revision"], "generated_at": str(native.get("generated_at") or ""),
        "rows": rows, "presentation": presentation, "preferences": pref,
        "candidate_sources": deepcopy((payload.get("presentation_context") or {}).get("candidate_sources") or {}),
        "source_authority": {"schema_version": payload["schema_version"], "content_hash": expected_hash,
                             **({"content_hash_schema": content_hash_schema} if content_hash_schema != "snapshot_canonical.v1" else {}),
                             "org_id": payload["org_id"], "project_id": payload["project_id"],
                             "revision": payload["revision"], "assembler_version": ASSEMBLER_VERSION},
    }
