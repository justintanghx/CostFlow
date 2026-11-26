"""Prepare the standard desktop FLOW display and search columns during release export."""
import hashlib
import json
from dataclasses import fields
from itertools import islice

from costflow.app.controllers.cloud_authority import (
    CloudAuthorityMixin,
    _cloud_grid_row_identity_candidates,
    _CloudGridContext,
    _prepare_flow_display,
)
from costflow.services.flow_bucket_hash import bucket_id, bundle_root_context
from costflow.services.flow_ready_grid import columns_for_storage
from costflow.services.flow_row_store import FlowRowStore
from costflow.services.flow_selection_index import FlowSelectionIndex
from costflow.services.packaged_flow import _CONTAINERS, FORMAT, _json, display_key
from costflow.views.grid_columns import ViewMode, visible_columns


def prepare_displays(put, prefix, snapshot):
    hidden = frozenset({"adjustment_log"})
    columns = tuple(visible_columns(ViewMode.FLOW, hidden))
    written = set()
    for language in ("zh", "en"):
        for admin in (False, True):
            context = _CloudGridContext(ViewMode.FLOW, hidden, columns, language, admin, {}, True, True)
            rows, flat, metadata = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
                None, snapshot, ViewMode.FLOW, prepared_context=context)
            groups = []
            display = _prepare_flow_display(rows, ViewMode.FLOW, flat, complete=True, metadata=metadata,
                                            group_by_cost_code=True, hide_split_rows=True,
                                            language=language, record_layout=groups)
            overlaps = FlowSelectionIndex.overlaps(display.rows, _cloud_grid_row_identity_candidates)
            first = list(islice((p for _, positions, _ in groups for p in positions), 128))
            directory = {}
            for name, value in columns_for_storage(rows, columns, None, first_positions=first):
                raw = value if name == "search" else _json(value)
                if name in {"search", "head"}:
                    try:
                        from compression import zstd
                    except ImportError:
                        pass
                    else:
                        raw = zstd.compress(raw, level=3)
                        name += ".zst"
                digest = hashlib.sha256(raw).hexdigest()
                if digest not in written:
                    put((*prefix, "column", digest), raw)
                    written.add(digest)
                directory[name] = digest
            put((*prefix, "display", display_key(context)), _json([[groups, overlaps], directory]))
            del rows, display, metadata


def prepare(put, scope, selection, header, data, source_digest):
    """Compile the exact published rows and validate the complete UI contract at build time."""
    from costflow.services.cloud_runtime import (
        SnapshotEnvelope,
        _manifest_from_payload,
        _validate_authoritative_snapshot_payload,
        _verify_snapshot,
    )
    from costflow.services.cloud_view_authority import validate_view_snapshot

    manifest = _manifest_from_payload(scope, header)
    payload = json.loads(data)
    context = bundle_root_context(dict(revision=manifest.revision, scope_key=scope.project_id,
                                       view_key=scope.view_key), payload)
    original = payload.pop("rows")
    store = FlowRowStore(context, original)
    payload["rows"] = store
    envelope = SnapshotEnvelope(manifest, payload)
    _verify_snapshot(envelope, expected=manifest)
    _validate_authoritative_snapshot_payload(envelope, expected_scope=scope, authorized_project_ids=None)
    view = validate_view_snapshot(envelope, expected_scope=scope)
    scalars = {f.name: getattr(view, f.name) for f in fields(view) if f.name not in _CONTAINERS}
    prefix = (FORMAT, scope.org_id, scope.project_id, selection, manifest.content_hash)
    buckets = [[] for _ in range(256)]
    for row in original:
        buckets[bucket_id(row["row_key"])].append(row)
    pages = []
    for number, rows in enumerate(buckets):
        body = _json(rows)
        put((*prefix, "page", str(number)), body)
        pages.append(hashlib.sha256(body).hexdigest())
    hashes = [dict(store.bucket_index.row_hashes(i)) for i in range(256)]
    put((*prefix, "hashes"), _json(hashes))
    metadata = {k: v for k, v in payload.items() if k != "rows"}
    # Editors and budget drill-downs use these dictionaries. Their ordered
    # keys belong in the small header, while the values have their own record.
    from costflow.services.flow_prepared_metadata import _with_diagnostics

    sections = {}
    candidates = metadata.get("candidate_sources")
    diagnostics = ((metadata["presentation"]["metadata"].get("financial_contract") or {})
                   .get("budget_diagnostics"))
    for name, value in (("candidate_sources", candidates), ("budget_diagnostics", diagnostics)):
        if isinstance(value, dict) and value:
            raw = _json(value)
            checksum = hashlib.sha256(raw).hexdigest()
            put((*prefix, "metadata", checksum), raw)
            sections[name] = [list(value), checksum]
    if "candidate_sources" in sections:
        metadata["candidate_sources"] = {}
    if "budget_diagnostics" in sections:
        metadata = _with_diagnostics(metadata, {})
    put((*prefix, "context"), _json(store.context))
    put((FORMAT, scope.org_id, scope.project_id, selection, "head"),
        _json([header, metadata, store.identity_order, store.order_hash, store.bucket_index.manifest(),
               pages, scalars, source_digest.hex(), sections]))
    del original, buckets, rows, hashes
    prepare_displays(put, prefix, view)
    return view
