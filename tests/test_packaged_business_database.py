"""A fresh, offline profile reads the packaged business edition after login."""
import gzip
import json
import sqlite3
from dataclasses import replace

import pytest

from costflow.services import packaged_business_database
from costflow.services.cloud_runtime import CLOUD_UI_VIEW_KEYS, PROJECT_FACT_VIEW_KEYS
from scripts.export_business_database import (
    BUSINESS_TABLES,
    import_stream,
    index_project_facts,
    initialize_views,
    seal_database,
)
from tests.test_project_facts_runtime import _runtime


def test_fresh_profile_opens_all_project_fact_views_from_packaged_database(tmp_path, monkeypatch):
    runtime, adapter, _, scope = _runtime(tmp_path)
    facts = adapter.bundle
    manifest = adapter.fetch_snapshot_manifest(replace(scope, view_key="project_facts"))
    data = json.dumps(facts, ensure_ascii=False).encode()
    project = scope.project_id
    edition_rows = {
        "cloud_project_master": [{"project_id": project, "is_deleted": 0}],
        "business_project_analysis_heads": [{"project_id": project, "revision": facts["revision"],
                                             "manifest": {"facts": {"content_hash": manifest.content_hash}}}],
        "business_project_runtime_snapshots": [{
            "project_id": project, "view_key": "project_facts", "revision": facts["revision"],
            "content_hash": manifest.content_hash, "payload_gzip": chr(92) + "x" + gzip.compress(data).hex(),
            "manifest": {"state": "ready", "total_count": manifest.total_count,
                         "presentation_contract_version": manifest.presentation_contract_version},
        }],
    }
    db_path = tmp_path / "business.sqlite"
    records = [("edition", scope.org_id, "2026-11-25T00:00:00Z", 1, 1)]
    for table in BUSINESS_TABLES:
        rows = edition_rows.get(table, ())
        records.append(("table", table, len(rows)))
        records.extend(("row", table, str(i), json.dumps(row)) for i, row in enumerate(rows))
    with sqlite3.connect(db_path) as conn:
        import_stream([*records, ("end",)], conn, scope.org_id)
        index_project_facts(conn)
        initialize_views(conn)
        from scripts.export_business_database import store_view
        from tests.test_cloud_view_authority import _envelope, _Scope

        for location, modes in (("__org__", CLOUD_UI_VIEW_KEYS - {"cost_summary_detail"}),
                                (project, CLOUD_UI_VIEW_KEYS - PROJECT_FACT_VIEW_KEYS)):
            for mode in modes:
                data = _envelope(_Scope("release", scope.org_id, location, mode)).payload
                store_view(conn, scope.org_id, location, mode, 1, data)
    import base64

    from costflow.services.business_edition_crypto import org_key
    from tests.test_cloud_runtime import _Protector

    key = org_key(b"x" * 32, scope.org_id)
    package = tmp_path / "sealed.sqlite"
    seal_database(db_path, package, key)
    fetches = []
    def unlock(account, expected):
        fetches.append(account)
        return {"org_id": scope.org_id, "key": base64.b64encode(key).decode()}
    runtime._edition_keys = packaged_business_database.EditionKeyCache(unlock, _Protector(), tmp_path)
    monkeypatch.setattr(packaged_business_database, "activated_database_path", lambda: package)
    runtime._packaged_org_provider = lambda: scope.org_id
    adapter.offline = True
    initial_calls = adapter.manifest_calls, adapter.snapshot_calls
    for view in sorted(PROJECT_FACT_VIEW_KEYS):
        target = replace(scope, view_key=view)
        local = runtime.load_validated_view_snapshot(target, last_known=True)
        assert local.scope == target
        assert local.source_manifest.content_hash == manifest.content_hash
        assert runtime.peek_verified_snapshot(target) is None
    assert (adapter.manifest_calls, adapter.snapshot_calls) == initial_calls
    assert fetches == [scope.account_id]
    # Relaunch without connectivity under the same desktop account.
    def offline_key(*args):
        pytest.fail("offline reads must reuse the previously unlocked organization key")
    runtime._edition_keys = packaged_business_database.EditionKeyCache(offline_key, _Protector(), tmp_path)
    from costflow.services.cloud_runtime import CloudRuntimeAuthError, CloudRuntimeError

    runtime.offline_read_identity = (scope.account_id, scope.org_id)
    for mode in PROJECT_FACT_VIEW_KEYS:
        local = runtime.load_validated_view_snapshot(replace(scope, view_key=mode), last_known=True)
        assert local.source_manifest.content_hash == manifest.content_hash
    with pytest.raises(CloudRuntimeError, match="no online session"):
        runtime.ensure_session_ready()
    with pytest.raises(CloudRuntimeAuthError):
        runtime.load_last_known_snapshot(replace(scope, org_id="other-org"))
    runtime._packaged_org_provider = lambda: "other-org"
    assert runtime.load_last_known_snapshot(scope) is None


def test_offline_admission_is_bound_to_a_previous_online_login(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import patch

    from tests.test_cloud_runtime import _Protector

    settings = {}
    cloud = SimpleNamespace(_setting=settings.get, _save_setting=settings.__setitem__, is_session_ready=True,
                            current_user_id=lambda: "user", current_org_id=lambda: "org")
    assert packaged_business_database.remembered_offline_reader(cloud) is None
    with patch("costflow.services.business_api_read_cache.DpapiPayloadProtector", return_value=_Protector()):
        with pytest.raises(ValueError):
            packaged_business_database.remember_offline_reader(cloud, "someone-else", "org")
        packaged_business_database.remember_offline_reader(cloud, "user", "org")
        assert packaged_business_database.remembered_offline_reader(cloud) == ("user", "org")
        settings[packaged_business_database.OFFLINE_READER_SETTING] = "damaged"
        assert packaged_business_database.remembered_offline_reader(cloud) is None


def test_partial_business_export_cannot_be_used(tmp_path):
    with sqlite3.connect(tmp_path / "incomplete.sqlite") as db, pytest.raises(ValueError, match="incomplete"):
        import_stream([("edition", "org", "2026-11-25", 1, 1),
                       ("table", "cloud_project_master", 2),
                       ("row", "cloud_project_master", "1", '{"project_id":"1"}'), ("end",)], db, "org")

@pytest.mark.parametrize("mode", sorted(CLOUD_UI_VIEW_KEYS))
def test_fresh_account_reads_complete_packaged_view_without_network(tmp_path, mode):
    from costflow.services.cloud_runtime import CloudScope
    from costflow.services.cloud_view_authority import validate_view_snapshot
    from scripts.export_business_database import initialize_views, store_view
    from tests.test_cloud_view_authority import _envelope, _Scope

    data = _envelope(_Scope("release", "org", "project", mode)).payload
    path = tmp_path / "business.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE edition(org_id,event_sequence)")
        db.execute("INSERT INTO edition VALUES ('org', 1)")
        initialize_views(db)
        store_view(db, "org", "project", mode, 1, data)
    scope = CloudScope("new-account", "org", "project", mode)
    loaded = packaged_business_database.read_packaged_snapshot(path, scope)
    result = validate_view_snapshot(loaded, expected_scope=scope)
    assert result.total_count == data["total_count"]
    assert list(result.payload["rows"]) == data["rows"]
    assert result.payload["presentation"] == data["presentation"]
    assert packaged_business_database.read_packaged_snapshot(path, replace(scope, org_id="other")) is None

def test_release_key_requires_login_and_the_authenticated_organization(tmp_path, monkeypatch):
    import base64

    from costflow.services.business_edition_crypto import key_id, org_key
    from tests.test_business_api_read_models import _client, _headers

    master = b"test-edition-key-material" * 2
    path = tmp_path / "master"
    path.write_bytes(master)
    monkeypatch.setenv("COSTFLOW_BUSINESS_EDITION_MASTER_FILE", str(path))
    key = org_key(master, "local")
    client = _client()
    url = "/runtime/business-edition/key"
    assert client.get(url, params={"key_id": key_id(key)}, headers={"X-CostFlow-Client-Version": "2.4.29"}).status_code == 401
    response = client.get(url, params={"key_id": key_id(key)}, headers=_headers())
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    assert base64.b64decode(response.json()["key"]) == key
    assert client.get(url, params={"key_id": key_id(org_key(master, "other")), "org_id": "other"},
                      headers=_headers()).status_code == 404

def test_authenticated_byte_patch_updates_one_field_without_blocking_existing_reader(tmp_path, monkeypatch):
    import base64
    import hashlib
    import os
    import zlib

    from cryptography.hazmat.primitives.ciphers.aead import AESSIV

    from costflow.services.business_edition_crypto import (
        FORMAT,
        key_id,
        lookup,
        org_key,
        read_entry,
    )
    from costflow.services.business_edition_delta import edition_root
    from costflow.services.business_edition_sync import EditionSync
    from costflow.services.cloud_runtime import CloudScope
    from scripts.publish_business_edition_patch import publish_patch
    from tests.test_business_api_read_models import _client, _headers
    from tests.test_cloud_runtime import _Protector

    master = tmp_path / "master"
    master.write_bytes(os.urandom(32))
    key = org_key(master.read_bytes(), "local")
    old = tmp_path / "old.sqlite"
    new = tmp_path / "new.sqlite"
    original = os.urandom(512 * 1024)
    revised = original[:2000] + bytes([original[2000] ^ 1]) + original[2001:]
    for path, body, sequence in [(old, original, 1), (new, revised, 2)]:
        with sqlite3.connect(path) as db:
            name = lookup(key, "row", "flow", "test")
            encoded = AESSIV(key).encrypt(zlib.compress(body, 1), [FORMAT.encode(), name])
            db.execute("CREATE TABLE entries(name BLOB PRIMARY KEY,body BLOB,digest BLOB) WITHOUT ROWID")
            db.execute("INSERT INTO entries VALUES (?,?,?)", (name, encoded, hashlib.sha256(encoded).digest()))
            db.execute("CREATE TABLE edition_format(format,key_id,root,sequence)")
            db.execute("INSERT INTO edition_format VALUES (?,?,?,?)", (FORMAT,key_id(key),edition_root(db),sequence))
    directory = tmp_path / "publication"
    receipt = publish_patch(old, new, directory, key)
    assert receipt["size"] < 1024
    monkeypatch.setenv("COSTFLOW_BUSINESS_EDITION_PUBLICATION", str(directory))
    monkeypatch.setenv("COSTFLOW_BUSINESS_EDITION_MASTER_FILE", str(master))
    http = _client()
    transferred = []
    scope = CloudScope("user-1", "local", "__org__", "flow")
    sync = None
    def fetch(account, base, offset):
        with sqlite3.connect(sync.readable_path(old)) as db:
            assert read_entry(db, key, "row", "flow", "test") == original
        response = http.get("/runtime/business-edition/patch", params={"base":base,"offset":offset}, headers=_headers())
        assert response.status_code == 200
        result = response.json()
        transferred.append(len(base64.b64decode(result["bytes"])))
        return result
    keys = packaged_business_database.EditionKeyCache(
        lambda account, expected: http.get("/runtime/business-edition/key", params={"key_id":expected}, headers=_headers()).json(),
        _Protector(),tmp_path)
    sync = EditionSync(fetch, keys, tmp_path)
    assert sync.refresh(old, scope)
    assert sum(transferred) == receipt["size"]
    with sqlite3.connect(sync.readable_path(old)) as db:
        assert read_entry(db, key, "row", "flow", "test") == revised
        assert edition_root(db) == receipt["head"]
    with sqlite3.connect(old) as db:
        assert read_entry(db, key, "row", "flow", "test") == original
