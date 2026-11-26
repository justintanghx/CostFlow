"""Verify a release-prepared FLOW independently of any previously populated user cache."""
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESSIV

from costflow.app.controllers.cloud_authority import _CloudGridContext
from costflow.services.business_edition_crypto import frame, lookup, write_entry
from costflow.services.cloud_runtime import _canonical_json_bytes
from costflow.services.flow_bucket_hash import bucket_id, bundle_root_context
from costflow.services.flow_row_store import FlowRowStore
from costflow.services.flow_search_projection import PackedFlowSearch
from costflow.services.packaged_flow import FORMAT, read
from costflow.views.grid_columns import ViewMode, visible_columns
from scripts.prepare_edition_flow_display import prepare
from tests.test_cloud_runtime import _manifest, _scope
from tests.test_cloud_view_authority import _envelope


def test_edition_flow_first_read_binds_display_search_and_row_pages_to_source(tmp_path):
    scope = _scope(project_id="__org__")
    payload = _envelope(scope, marker="flow-cell", flow_row_count=12).payload
    payload["presentation"]["metadata"]["project_ids"] = ["p1", "p2"]
    payload.update(projection_revision="flow:r1", complete=True)
    binding = {"scope_key": scope.project_id, "view_key": "flow", "revision": "flow:r1"}
    rows = FlowRowStore(bundle_root_context(binding, payload), payload["rows"])
    payload["rows"] = rows
    manifest = replace(_manifest("flow:r1", payload, 7, scope=scope),
                       content_hash_schema="flow_bucket_root.v1", content_hash=rows.bucket_index.root)
    header = asdict(manifest)
    del header["scope"]
    data = b"".join(_canonical_json_bytes(payload))
    key = b"K" * 64
    cipher = AESSIV(key)
    file = tmp_path / "edition.sqlite"
    with closing(sqlite3.connect(file)) as db:
        db.execute("CREATE TABLE entries(name BLOB PRIMARY KEY,body BLOB,digest BLOB)")
        def put(parts, raw):
            write_entry(db, cipher, key, raw, *parts)
        source = ("view", scope.project_id, scope.view_key, "[]")
        put(source, frame(header, data))
        identity = lookup(key, *source)
        digest, = db.execute("SELECT digest FROM entries WHERE name=?", (identity,)).fetchone()
        prepare(put, scope, "[]", header, data, digest)
        db.commit()
        other_reader = replace(scope, account_id="another-reader")
        _, view = read(file, db, key, other_reader, "[]")
        assert view.scope == other_reader
        assert list(view.rows.identity_order) == list(rows.identity_order)
        assert view.rows[-1]["values"]["flow_detail"] == "flow-cell"
        hidden = frozenset({"adjustment_log"})
        columns = tuple(visible_columns(ViewMode.FLOW, hidden))
        context = _CloudGridContext(ViewMode.FLOW, hidden, columns, "zh", False, {}, True, True)
        layout, (read_column, names) = view.rows.packaged_display(context)
        assert layout.count == view.total_count == 12 and "search" in names
        query = PackedFlowSearch(read_column("search"), view.rows.row_id_to_position)
        assert "flowcell" in query[view.rows.identity_order[-1]]
        assert view.rows.packaged_display(replace(context, hide_split_rows=False)) is None
        assert read(file, db, key, replace(scope, org_id="another-org"), "[]") is None
        last = view.rows.identity_order[-1]
        page = lookup(key, FORMAT, scope.org_id, scope.project_id, "[]", header["content_hash"], "page", str(bucket_id(last)))
        db.execute("UPDATE entries SET body=? WHERE name=?", (b"damaged row page", page))
        db.commit()
        _, reopened = read(file, db, key, other_reader, "[]")
        with pytest.raises(InvalidTag):
            reopened.rows.row(last)["values"]
        put(source, frame(header, json.dumps({"different": True}).encode()))
        db.commit()
        assert read(file, db, key, other_reader, "[]") is None
