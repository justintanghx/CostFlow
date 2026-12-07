"""Verified, independently readable FLOW pages stored with the business edition."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from types import MappingProxyType

from .business_edition_crypto import lookup, read_entry
from .flow_bucket_hash import FlowBucketIndex
from .flow_row_store import FlowFactPages, FlowRowStore, freeze_flow_row

FORMAT = "costflow.edition.flow-pages.v1"
_CONTAINERS = {"scope", "rows", "payload", "presentation", "preferences", "source_manifest"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def read(path, db, key, scope, selection, *, load_json=json.loads):
    from .cloud_runtime import SnapshotEnvelope, _manifest_from_payload
    from .cloud_view_authority import ValidatedViewSnapshot

    identity = (FORMAT, scope.org_id, scope.project_id, selection)
    raw = read_entry(db, key, *identity, "head")
    if raw is None:
        return None
    header, payload, order, order_hash, index_header, pages, scalars, source_digest, sections = load_json(raw)
    source_name = lookup(key, "view", scope.project_id, scope.view_key, selection)
    source = db.execute("SELECT digest FROM entries WHERE name=?", (source_name,)).fetchone()
    if source is None or source[0].hex() != source_digest:
        return None
    manifest = _manifest_from_payload(scope, header)
    if (index_header["root"] != manifest.content_hash or len(order) != manifest.total_count
            or index_header["row_count"] != len(order) or len(pages) != 256):
        raise ValueError("packaged FLOW manifest and pages disagree")
    prefix = (*identity, manifest.content_hash)
    uri = path.resolve().as_uri() + "?mode=ro"

    def part(*parts):
        with closing(sqlite3.connect(uri, uri=True)) as source:
            value = read_entry(source, key, *prefix, *parts)
        if value is None:
            raise ValueError("missing packaged FLOW record")
        return value

    def load_dict(checksum):
        raw = part("metadata", checksum)
        if hashlib.sha256(raw).hexdigest() != checksum:
            raise ValueError("packaged FLOW metadata generation mismatch")
        return load_json(raw)

    from .flow_prepared_metadata import _DeferredFlowMap

    for name, (keys, checksum) in sections.items():
        values = _DeferredFlowMap(keys, lambda digest=checksum: load_dict(digest))
        if name == "candidate_sources":
            payload[name] = values
        elif name == "budget_diagnostics":
            payload["presentation"]["metadata"]["financial_contract"][name] = values
        else:
            raise ValueError("unknown packaged FLOW metadata section")

    def open_bucket(number, layouts):
        data = part("page", str(number))
        if hashlib.sha256(data).hexdigest() != pages[number]:
            raise ValueError("packaged FLOW page generation mismatch")
        return {row["row_key"]: freeze_flow_row(row, layouts) for row in load_json(data)}

    def load_hashes():
        return tuple(MappingProxyType(item) for item in load_json(part("hashes")))

    def load_context():
        context = load_json(part("context"))
        if context["scope_key"] != scope.project_id or context["revision"] != manifest.revision:
            raise ValueError("packaged FLOW context generation mismatch")
        return context

    index = FlowBucketIndex.from_checked_page_manifest(index_header, load_hashes)
    rows = FlowRowStore.from_verified_pages(None, index, order, order_hash, None, FlowFactPages(open_bucket),
                                            load_context=load_context)

    def display(context):
        if context.candidate_sources or context.hidden_keys != {"adjustment_log"} or not context.group_by_cost_code:
            return None
        config = display_key(context)
        with closing(sqlite3.connect(uri, uri=True)) as source:
            directory = read_entry(source, key, *prefix, "display", config)
        if directory is None:
            return None
        layout, columns = load_json(directory)

        def read_column(name):
            packed = name + ".zst" in columns
            digest = columns[name + ".zst" if packed else name]
            raw = part("column", digest)
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("packaged FLOW display column differs")
            if packed:
                from compression import zstd

                raw = zstd.decompress(raw)
            return raw if name == "search" else load_json(raw)

        from .flow_search_projection import PreparedFlowLayout

        return PreparedFlowLayout(layout, len(order)), (read_column, frozenset(k.removesuffix(".zst") for k in columns))

    rows.packaged_display = display
    payload["rows"] = rows
    envelope = SnapshotEnvelope(manifest, payload)
    scalars["missing_requirements"] = tuple(scalars["missing_requirements"])
    view = ValidatedViewSnapshot(scope=scope, rows=rows, payload=payload, presentation=payload["presentation"],
                                 preferences=payload["preferences"]["preferences"], **scalars)
    return envelope, view


def display_key(context):
    from .runtime_presentation import DISPLAY_DERIVATION_VERSION

    return hashlib.sha256(_json([DISPLAY_DERIVATION_VERSION, context.language, context.is_admin,
                                 sorted(context.hidden_keys), context.group_by_cost_code, context.hide_split_rows,
                                 [(c.key, c.is_amount, c.is_percent) for c in context.columns]])).hexdigest()
