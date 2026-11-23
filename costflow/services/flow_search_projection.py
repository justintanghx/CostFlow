"""Normalized display cells for the complete local FLOW search surface."""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache

from costflow.services.cloud_view_authority import snapshot_presentation_identity
from costflow.services.runtime_presentation import DISPLAY_DERIVATION_VERSION
from costflow.text_utils import normalize_for_search


def prepare_search_rows(store, snapshot, context, rows, cancelled):
    """Bind protected, display-specific search strings to freshly prepared rows."""
    from .flow_column_values import FlowDisplayCells

    if not rows or not all(type(row.cells) is FlowDisplayCells for row in rows):
        return
    keys = tuple(column.key for column in context.columns)
    # The snapshot binds the authority-supplied catalog. The fallback catalog
    # and the local presentation options can change independently of that hash.
    identity = (
        "flow.display.search.v1", DISPLAY_DERIVATION_VERSION, snapshot_presentation_identity(snapshot),
        context.language, context.is_admin, sorted(context.hidden_keys),
        [(c.key, c.is_amount, c.is_percent) for c in context.columns], context.candidate_sources,
    )
    binding = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()
    saved = store.read_flow_search(snapshot.scope, binding)
    if (isinstance(saved, list) and len(saved) == len(rows)
            and all(type(pair) is list and len(pair) == 2 and pair[0] == row.row_id
                and type(pair[1]) is str and pair[1].count("\0") == len(keys) - 1
                for row, pair in zip(rows, saved, strict=True))):
        for row, (_, text) in zip(rows, saved, strict=True):
            row.cells.bind_search(keys, text)
        return

    normalize = lru_cache(maxsize=8192)(normalize_for_search)
    packed = []
    for row in rows:
        if cancelled is not None and cancelled.is_set():
            return
        text = "\0".join(normalize(row.cells.get(key, "")) for key in keys)
        row.cells.bind_search(keys, text)
        packed.append((row.row_id, text))
    store.write_flow_search(snapshot.scope, binding, packed)
