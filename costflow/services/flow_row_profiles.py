"""Bounded, data-only shared descriptions for optional FLOW row encoding v4."""

import json
from array import array

from .bounded_json import small_json_subtree

FIELDS = frozenset({"editable_fields", "field_revisions", "readonly_override", "editable_override",
                    "cell_backgrounds", "cell_fg", "cell_bold", "tooltips", "shared_columns",
                    "span_overrides", "background", "cost_code_level", "level", "is_group",
                    "default_collapsed", "entity_type"})
# v6 bit positions follow these fields in the header's value-field order.
# Keep this wire allowlist fixed when presentation contracts gain new fields.
MIRRORED_STRUCTURE_FIELDS = frozenset({
    "row_kind", "source_key", "record_key", "row_id", "record_id", "level",
    "is_group", "cost_code_level", "parent_row_key", "merge_group",
    "shared_columns", "span_overrides", "default_collapsed", "footer_own",
})
MAX_PROFILES = 256
MAX_PROFILE_BYTES = 8192
MAX_CATALOG_BYTES = 256 * 1024


def profile_key(value):
    if not value or not small_json_subtree(value, canonical=True, chunk_bytes=MAX_PROFILE_BYTES, max_nodes=4096):
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def row_profile(row):
    return {key: value for key, value in row.items() if key in FIELDS}


def _same_json_profile(left, right):
    """Reuse a bounded prior profile without merging JSON-distinct scalars."""
    if type(left) is not type(right):
        return False
    if left is right:
        return True
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            value is right[key] or _same_json_profile(value, right[key]) for key, value in left.items())
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(a is b or _same_json_profile(a, b) for a, b in zip(left, right, strict=True))
    if isinstance(left, float):
        return repr(left) == repr(right)  # In particular, 0.0 and -0.0 differ on the wire.
    return left == right


class FlowProfileInterner:
    """Share bounded immutable presentation profiles while producing owned rows."""

    def __init__(self):
        self.profiles = {}
        self.size = 0
        self.previous = None
        self.shared = None

    def apply(self, row):
        from .flow_row_store import freeze_flow_value

        profile = row_profile(row)
        if (self.previous is not None and profile == self.previous
                and _same_json_profile(profile, self.previous)):
            self._replace(row, profile, self.shared)
            return
        key = profile_key(profile)
        if key is None:
            return
        shared = self.profiles.get(key)
        if shared is None:
            if len(self.profiles) >= MAX_PROFILES or self.size + len(key) > MAX_CATALOG_BYTES:
                return
            shared = freeze_flow_value(profile)
            self.profiles[key] = shared
            self.size += len(key)
        self.previous, self.shared = profile, shared
        self._replace(row, profile, shared)

    @staticmethod
    def _replace(row, profile, shared):
        # Normalization mirrors structure inside values. Replace only aliases
        # to the exact same object, preserving divergent values for validation.
        values = row.get("values")
        if isinstance(values, dict):
            for key, value in profile.items():
                if key in values and values[key] is value:
                    values[key] = shared[key]
        row.update(shared)


def build_profiles(rows):
    candidates = {}
    references = array("h")
    size = 0
    previous_profile, previous_key = None, None
    for row in rows:
        profile = row_profile(row)
        key = previous_key if (previous_key is not None and profile == previous_profile
            and _same_json_profile(profile, previous_profile)) else profile_key(profile)
        if key is None:
            references.append(-1)
            continue
        if key in candidates:
            candidates[key][1] += 1
        elif len(candidates) < MAX_PROFILES and size + len(key) <= MAX_CATALOG_BYTES:
            candidates[key] = [profile, 1, len(candidates)]
            size += len(key)
        else:
            references.append(-1)
            continue
        previous_profile, previous_key = candidates[key][0], key
        references.append(candidates[key][2])
    profiles, remap = [], []
    for profile, count, _ in candidates.values():
        remap.append(len(profiles) if count > 1 else -1)
        if count > 1:
            profiles.append(profile)
    for position, reference in enumerate(references):
        if reference >= 0:
            references[position] = remap[reference]
    return profiles, references


def read_profiles(raw):
    from .flow_row_store import freeze_flow_value

    if not isinstance(raw, list) or len(raw) > MAX_PROFILES:
        raise ValueError("invalid FLOW row profile catalog")
    profiles, seen, size = [], set(), 0
    for profile in raw:
        if not isinstance(profile, dict) or not set(profile) <= FIELDS:
            raise ValueError("invalid FLOW row profile fields")
        key = profile_key(profile)
        if key is None or key in seen:
            raise ValueError("invalid or duplicate FLOW row profile")
        size += len(key)
        if size > MAX_CATALOG_BYTES:
            raise ValueError("FLOW row profile catalog exceeds capacity")
        seen.add(key)
        profiles.append(freeze_flow_value(profile))
    return profiles


def restore_profile(row, reference, profiles):
    if reference is None:
        return
    if type(reference) is not int or not 0 <= reference < len(profiles):
        raise ValueError("invalid FLOW row profile reference")
    profile = profiles[reference]
    if any(key not in row or row[key] is not None for key in profile):
        raise ValueError("invalid FLOW row profile target")
    row.update(profile)
