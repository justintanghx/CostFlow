"""Verified organization record updates stay atomic across disconnects and restarts."""

import base64
import hashlib
import json
import sqlite3
from dataclasses import replace

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESSIV

from costflow.services.business_collections import (
    BUSINESS_TABLES,
    bucket_for,
    directory_bytes,
    directory_hash,
)
from costflow.services.business_edition_crypto import key_id, write_entry
from costflow.services.business_record_sync import BusinessRecordSync
from costflow.services.cloud_runtime import CloudScope
from costflow.services.snapshot_parts import index_payload


@pytest.mark.parametrize("inline", [False, True])
def test_changed_record_requires_verified_commit_and_survives_restart(tmp_path, inline):
    key = bytes(range(64))
    table = "cloud_project_profile"
    scope = CloudScope("reader", "local", "P", "project_info")
    identity = '["local", "P"]'
    old, new = '{"project_id":"P","title":"old"}', '{"project_id":"P","title":"new"}'
    number = bucket_for(identity)
    empty = directory_hash({})
    roots = [empty] * 256
    directory = {identity: hashlib.sha256(old.encode()).hexdigest()}
    roots[number] = directory_hash(directory)
    path = tmp_path / "edition.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE entries(name BLOB PRIMARY KEY,body BLOB,digest BLOB)")
        db.execute("CREATE TABLE edition_format(key_id TEXT,root TEXT)")
        db.execute("INSERT INTO edition_format VALUES(?,?)", (key_id(key), "test"))
        cipher = AESSIV(key)
        write_entry(db, cipher, key, b"active", "edition", scope.org_id)
        write_entry(db, cipher, key, old.encode(), "row", table, identity)
        write_entry(
            db, cipher, key, directory_bytes(directory), "record_directory", table, str(number)
        )
        for name in BUSINESS_TABLES:
            write_entry(
                db,
                cipher,
                key,
                directory_bytes(roots if name == table else [empty] * 256),
                "record_roots",
                name,
            )

    target = {identity: hashlib.sha256(new.encode()).hexdigest()}
    target_roots = roots.copy()
    target_roots[number] = directory_hash(target)
    target_hash = hashlib.sha256(directory_bytes(target_roots)).hexdigest()
    published = {"history": [{"report_id": "summary-1"}], "reports": {"summary-1": {"amount": 125}}}
    report_root = index_payload(published)[0]
    requests = []
    allow_commit = False

    def fetch(reader, body):
        assert reader == scope
        op = body["operation"]
        requests.append(op)
        if op in {"state", "verify"}:
            if op == "verify":
                assert body["verify"] == {table: target_hash, "report_history": report_root}
                if not allow_commit:
                    raise ConnectionError("disconnected before content verification")
            return {"tables": dict.fromkeys([*BUSINESS_TABLES, "report_history"], "a" * 64)}
        if op == "roots":
            if body["table"] == table:
                return {"digest": target_hash, "roots": target_roots}
            return {"digest": body["base"]}
        if op == "reports":
            obj = published
        else:
            assert body["table"] == table
            obj = target if op == "directory" else {identity: new}
        blocks = inline and op in {"directory", "rows"}
        root, nodes = index_payload(obj, blocks=blocks)
        if blocks:
            assert body["row_blocks"] and "root" not in body
            known = set(body["known_parts"])
            return {"root": root, "part_encoding": "row_blocks.v2",
                    "parts": {h.hex(): base64.b64encode(raw).decode() for h, raw in nodes.items()
                              if h.hex() not in known}}
        return {
            "root": root,
            "parts": {
                h: base64.b64encode(nodes[bytes.fromhex(h)]).decode() for h in body.get("parts", [])
            },
        }

    class Keys:
        def get(self, org, user, expected, *, cached_only):
            assert cached_only
            return (
                key
                if (org, user, expected) == (scope.org_id, scope.account_id, key_id(key))
                else None
            )

    sync = BusinessRecordSync(fetch, Keys(), tmp_path)
    sync.refresh_view = lambda target: pytest.fail('display read before atomic commit')
    with pytest.raises(ConnectionError):
        sync.sync(path, scope)
    assert sync.read_row(path, scope, table, identity) == old.encode()
    allow_commit = True
    assert sync.sync(path, scope) == {"tables": len(BUSINESS_TABLES), "updated": 1, "removed": 0}
    requests.clear()
    assert sync.sync(path, scope) is None
    assert requests == ["state"]
    sync.close()
    offline = BusinessRecordSync(None, Keys(), tmp_path)
    assert json.loads(offline.read_row(path, scope, table, identity)) == {"project_id": "P", "title": "new"}
    assert offline.read_row(path, replace(scope, account_id="different"), table, identity) is None
    assert offline.read_row(path, replace(scope, org_id="other"), table, identity) is None

    checked = []
    def refresh(target):
        assert target.account_id == scope.account_id and target.org_id == scope.org_id
        if target.view_key == "metrics":
            raise ConnectionError("offline before the metrics publication")
        checked.append((target.project_id, target.view_key))

    offline.refresh_view = refresh
    with pytest.raises(ConnectionError):
        offline._refresh_pending_views(path, scope)
    assert set(checked) == {(project, view) for project in ("P", "__org__") for view in ("project_info", "cost_summary")}
    resumed = BusinessRecordSync(fetch, Keys(), tmp_path)
    remaining = []
    resumed.refresh_view = lambda target: remaining.append((target.project_id, target.view_key))
    resumed._refresh_pending_views(path, scope)
    assert set(remaining) == {("P", "metrics"), ("__org__", "metrics")}
    remaining.clear()
    resumed._refresh_pending_views(path, scope)
    assert remaining == []

    from costflow.services.packaged_business_database import read_packaged_report

    assert (
        read_packaged_report(path, scope.org_id, scope.account_id, Keys(), None, records=offline)
        == published["history"]
    )
    report = read_packaged_report(
        path, scope.org_id, scope.account_id, Keys(), "summary-1", records=offline
    )
    assert report["payload"] == {"amount": 125}
