"""Exact-hash, display-only row patches for published project grids."""

from copy import deepcopy

PROFILE_DELTA_VIEWS = frozenset({"project_info", "cost_summary"})
_DISPLAY_FIELDS = frozenset({"project_type", "project_info_project_type", "project_cost_owner", "cost_owner", "project_info_cost_owner", "summary_project_type", "summary_cost_owner", "show_in_cost_summary", "summary_show_in_cost_summary"})


def _rows(payload):
    if (not isinstance(payload, dict) or payload.get("state") not in {"ready", "verified_empty"}
            or payload.get("complete") is not True or not isinstance(payload.get("rows"), list)):
        raise ValueError("profile delta requires a complete ready grid")
    rows = payload["rows"]
    keys = [row.get("row_key") for row in rows if isinstance(row, dict)]
    if len(keys) != len(rows) or any(not isinstance(key, str) or not key for key in keys) or len(set(keys)) != len(keys):
        raise ValueError("profile delta row identities are invalid")
    return rows, keys


def build_profile_delta(base, target, *, base_hash, target_hash):
    """Return a small patch only when row membership and non-label values agree.

    Both bodies come from the authenticated server publication, never client
    supplied values. The client independently verifies the full resulting hash.
    """
    from .cloud_runtime import canonical_snapshot_content_hash

    before, keys = _rows(base)
    after, target_keys = _rows(target)
    if keys != target_keys or len(keys) > 10000:
        return None
    if canonical_snapshot_content_hash(base) != base_hash or canonical_snapshot_content_hash(target) != target_hash:
        raise ValueError("profile delta publication hash mismatch")
    changed = []
    for old, new in zip(before, after, strict=True):
        if old == new:
            continue
        old_values, new_values = old.get("values"), new.get("values")
        if not isinstance(old_values, dict) or not isinstance(new_values, dict):
            return None
        if ({key: value for key, value in old_values.items() if key not in _DISPLAY_FIELDS}
                != {key: value for key, value in new_values.items() if key not in _DISPLAY_FIELDS}):
            return None
        # The publication may advance edit revisions, but never identity/type.
        if any(old.get(key) != new.get(key) for key in ("row_key", "entity_type", "entity_id")):
            return None
        changed.append(new)
    return {"schema_version": "profile_grid_delta.v1", "base_hash": base_hash,
            "target_hash": target_hash, "row_count": len(before), "upserts": changed,
            "metadata": {key: value for key, value in target.items() if key != "rows"}}


def apply_profile_delta(base, delta, *, base_hash, target_hash):
    """Verify and assemble without changing the old snapshot or trusting a partial ACK."""
    from .cloud_runtime import canonical_snapshot_content_hash

    rows, keys = _rows(base)
    if (not isinstance(delta, dict) or set(delta) != {"schema_version", "base_hash", "target_hash", "row_count", "upserts", "metadata"}
            or delta.get("schema_version") != "profile_grid_delta.v1"
            or delta.get("base_hash") != base_hash or delta.get("target_hash") != target_hash
            or type(delta.get("row_count")) is not int or delta["row_count"] != len(rows)
            or not isinstance(delta.get("metadata"), dict) or "rows" in delta["metadata"]
            or not isinstance(delta.get("upserts"), list)
            or canonical_snapshot_content_hash(base) != base_hash):
        raise ValueError("profile delta baseline or binding is invalid")
    updates = {}
    for row in delta["upserts"]:
        if not isinstance(row, dict) or row.get("row_key") not in keys or row["row_key"] in updates:
            raise ValueError("profile delta upsert identity is invalid")
        updates[row["row_key"]] = row
    target = {**deepcopy(delta["metadata"]),
              "rows": [deepcopy(updates.get(row["row_key"], row)) for row in rows]}
    checked = build_profile_delta(base, target, base_hash=base_hash, target_hash=target_hash)
    if checked is None or canonical_snapshot_content_hash(target) != target_hash:
        raise ValueError("profile delta target content is invalid")
    return target
