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


@pytest.mark.parametrize("raw", [
    b'{"amount":-0.0,"name":"frame","ids":[1,2,3]}',
    b'{"amount":1208925819614629174706177,"small":1e-08}',
    b'{ "first": 1, "first": 3, "label": "\\u96ea" }',
])
def test_compact_view_decoder_keeps_exact_json_types_and_values(raw):
    actual = packaged_business_database._load_view_payload(raw)
    assert json.dumps(actual, ensure_ascii=True) == json.dumps(json.loads(raw), ensure_ascii=True)


def test_shared_view_keeps_independent_offline_reads_and_original_content(tmp_path):
    import hashlib
    from contextlib import closing

    pytest.importorskip("compression.zstd")
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESSIV

    from costflow.services.business_edition_crypto import (
        FORMAT,
        VIEW_DICTIONARY,
        VIEW_PREFIX,
        content_digest,
        create_view_dictionary_table,
        edition_root,
        frame,
        lookup,
        read_entry,
        sealed_entry,
        write_entry,
    )
    from scripts.export_business_database import _ViewEncoder

    key = AESSIV.generate_key(bit_length=512)
    cipher = AESSIV(key)
    values = [hashlib.sha256(str(i).encode()).hexdigest() for i in range(2200)]
    projects = ("P1", "P2", "P3")
    originals = {}
    with (closing(sqlite3.connect(":memory:")) as source, closing(sqlite3.connect(":memory:")) as db,
          closing(sqlite3.connect(":memory:")) as previous):
        initialize_views(source)
        db.execute("CREATE TABLE entries(name BLOB PRIMARY KEY,body BLOB,digest BLOB)")
        previous.execute("CREATE TABLE entries(name BLOB PRIMARY KEY,body BLOB,digest BLOB)")
        create_view_dictionary_table(db)

        def put(parts, raw, encoded):
            entry = sealed_entry(cipher, key, parts, raw, encoded)
            table = "view_dictionaries" if parts[0] == VIEW_DICTIONARY else "entries"
            db.execute(f"INSERT INTO {table} VALUES (?,?,?)", entry)
            return entry[2]

        for project in projects:
            header = {"project": project}
            data = json.dumps({"codes": values, "project": project}).encode()
            source.execute("INSERT INTO desktop_views VALUES (?,?,?,?,?)",
                           (project, "cost_code_dict", "[]", json.dumps(header), gzip.compress(data)))
            originals[project] = frame(header, data)
        encoder = _ViewEncoder(source, put)
        keys = packaged_business_database.EditionKeyCache(None, None, tmp_path)
        for project, raw in originals.items():
            parts = ("view", project, "cost_code_dict", "[]")
            identity = lookup(key, *parts)
            assert encoder.write(parts, raw) == content_digest(key, identity, raw)
            write_entry(previous, cipher, key, raw, *parts)
            assert read_entry(db, key, *parts, cached_dictionary=keys.view_dictionary) == raw
            assert read_entry(db, bytes(64), *parts) is None
        assert len(encoder.stored) == 1 and len(keys.view_dictionaries) == 1
        assert db.execute("SELECT count(*) FROM entries").fetchone() == (3,)
        assert edition_root(db) == edition_root(previous)
        parts = ("view", "P2", "cost_code_dict", "[]")
        name = lookup(key, *parts)
        encrypted, = db.execute("SELECT body FROM entries WHERE name=?", (name,)).fetchone()
        assert cipher.decrypt(encrypted, [FORMAT.encode(), name]).startswith(VIEW_PREFIX)
        reference = lookup(key, VIEW_DICTIONARY, next(iter(encoder.stored)).hex())
        db.execute("UPDATE view_dictionaries SET body=zeroblob(length(body)) WHERE name=?", (reference,))
        with pytest.raises(InvalidTag):
            read_entry(db, key, *parts)
        db.execute("DELETE FROM view_dictionaries WHERE name=?", (reference,))
        with pytest.raises(ValueError, match="dictionary is missing"):
            read_entry(db, key, *parts)
        # An ordinary synchronized replacement is readable without the release dictionary.
        write_entry(db, cipher, key, b"later edit", *parts)
        assert read_entry(db, key, *parts, cached_dictionary=keys.view_dictionary) == b"later edit"


def test_paged_publications_keep_individual_bytes_and_overlay_precedence():
    import hashlib
    from contextlib import closing

    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESSIV

    from costflow.services.business_collections import bucket_for
    from costflow.services.business_edition_crypto import (
        FINANCIAL_HISTORY,
        HISTORY_PAGE,
        financial_history_page,
        lookup,
        read_entry,
        write_entry,
    )
    from scripts.export_business_database import _seal_rows

    keys = [json.dumps([org, revision, project]) for org, revision, project in (
        ("org", 254, "project"), ("org", 255, "project"), ("org", 256, "project"),
        ("other", 255, "project"), ("org", 255, "other"),
    )] + ["legacy-key"]
    records = {identity: json.dumps({"identity": identity, "value": i}, indent=2) for i, identity in enumerate(keys)}
    key = bytes(range(64))
    cipher = AESSIV(key)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(f'CREATE TABLE "{FINANCIAL_HISTORY}" (identity TEXT PRIMARY KEY,record TEXT)')
        db.executemany(f'INSERT INTO "{FINANCIAL_HISTORY}" VALUES (?,?)', records.items())
        db.execute("CREATE TABLE entries(name BLOB PRIMARY KEY,body BLOB,digest BLOB)")
        buckets = [{} for _ in range(256)]

        def put(parts, raw):
            write_entry(db, cipher, key, raw, *parts)

        assert _seal_rows(db, FINANCIAL_HISTORY, put, buckets) == len(records)
        assert db.execute("SELECT count(*) FROM entries").fetchone() == (5,)
        for identity, record in records.items():
            assert read_entry(db, key, "row", FINANCIAL_HISTORY, identity) == record.encode()
            assert buckets[bucket_for(identity)][identity] == hashlib.sha256(record.encode()).hexdigest()
        assert read_entry(db, key, "row", FINANCIAL_HISTORY, json.dumps(["org", 253, "project"])) is None
        put(("row", FINANCIAL_HISTORY, keys[0]), b"")
        put(("row", FINANCIAL_HISTORY, keys[2]), b"updated")
        assert read_entry(db, key, "row", FINANCIAL_HISTORY, keys[0]) == b""
        assert read_entry(db, key, "row", FINANCIAL_HISTORY, keys[2]) == b"updated"
        page_name = lookup(key, HISTORY_PAGE, financial_history_page(keys[1]))
        db.execute("UPDATE entries SET body=zeroblob(length(body)) WHERE name=?", (page_name,))
        with pytest.raises(InvalidTag):
            read_entry(db, key, "row", FINANCIAL_HISTORY, keys[1])


@pytest.mark.parametrize("installed_parts", [False, True])
def test_fresh_profile_opens_all_project_fact_views_from_packaged_database(tmp_path, monkeypatch, installed_parts):
    from costflow.services.business_edition_crypto import FINANCIAL_HISTORY, read_entry

    runtime, adapter, _, scope = _runtime(tmp_path)
    facts = adapter.bundle
    manifest = adapter.fetch_snapshot_manifest(replace(scope, view_key="project_facts"))
    data = json.dumps(facts, ensure_ascii=False).encode()
    project = scope.project_id
    edition_rows = {
        FINANCIAL_HISTORY: [{"project_id": project, "output_revision": 257, "financial_revision": 11}],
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
        for i, row in enumerate(rows):
            identity = json.dumps([scope.org_id, 257, project]) if table == FINANCIAL_HISTORY else str(i)
            records.append(("row", table, identity, json.dumps(row)))
    with sqlite3.connect(db_path) as conn:
        import_stream([*records, ("end",)], conn, scope.org_id)
        index_project_facts(conn)
        initialize_views(conn)
        report = {"report_id": "snapshot-1", "title": "Saved report", "project_ids": [project],
                  "report_type": "dynamic", "scope_type": "project", "scope_key": project}
        conn.execute("INSERT INTO desktop_reports VALUES (?,?,?,?)",
                     ("snapshot-1", 100, json.dumps(report), json.dumps({"saved_value": 125})))
        conn.execute("INSERT INTO desktop_scopes VALUES (?)", (project,))
        from scripts.export_business_database import store_view
        from tests.test_cloud_view_authority import _envelope, _Scope

        for location, modes in (("__org__", (CLOUD_UI_VIEW_KEYS | {"source_metadata", "ai_cost_analysis"}) - {"cost_summary_detail"}),
                                (project, CLOUD_UI_VIEW_KEYS - PROJECT_FACT_VIEW_KEYS)):
            for mode in modes:
                if mode in {"source_metadata", "ai_cost_analysis"}:
                    from business_api.runtime_snapshots import normalize_runtime_snapshot

                    data = normalize_runtime_snapshot(mode, {
                        "rows": [], "source_complete": True, "empty_authority_verified": True,
                        "project_ids": [project], "revision": "1", "total_count": 0,
                    })
                else:
                    data = _envelope(_Scope("release", scope.org_id, location, mode)).payload
                store_view(conn, scope.org_id, location, mode, 1, data)
    import base64

    from costflow.services.business_edition_crypto import org_key
    from tests.test_cloud_runtime import _Protector

    key = org_key(b"x" * 32, scope.org_id)
    package = tmp_path / "sealed.sqlite"
    seal_database(db_path, package, key)
    with sqlite3.connect(package) as sealed:
        plan = sealed.execute("EXPLAIN QUERY PLAN SELECT name,digest FROM entries ORDER BY name").fetchall()
        assert any("COVERING INDEX entries_content_directory" in step[-1] for step in plan)
    if installed_parts:
        from scripts.package_business_edition import split_edition, verify_edition

        package = split_edition(package, tmp_path / "installed")
        verify_edition(package, package.parent)
    with sqlite3.connect(package) as sealed:
        raw = read_entry(sealed, key, "row", FINANCIAL_HISTORY, json.dumps([scope.org_id, 257, project]))
        assert json.loads(raw) == edition_rows[FINANCIAL_HISTORY][0]
    fetches = []
    def unlock(account, expected):
        fetches.append(account)
        return {"org_id": scope.org_id, "key": base64.b64encode(key).decode()}
    runtime._edition_keys = packaged_business_database.EditionKeyCache(unlock, _Protector(), tmp_path)
    monkeypatch.setattr(packaged_business_database, "activated_database_path", lambda: package)
    runtime._packaged_org_provider = lambda: scope.org_id
    adapter.offline = True
    initial_calls = adapter.manifest_calls, adapter.snapshot_calls
    assert runtime.load_validated_view_snapshot(scope, last_known=True, cached_key_only=True) is None
    assert fetches == []
    for view in sorted(PROJECT_FACT_VIEW_KEYS):
        target = replace(scope, view_key=view)
        local = runtime.load_validated_view_snapshot(target, last_known=True)
        assert local.scope == target
        assert local.source_manifest.content_hash == manifest.content_hash
        assert runtime.peek_verified_snapshot(target) is None
    assert (adapter.manifest_calls, adapter.snapshot_calls) == initial_calls
    assert fetches == [scope.account_id]
    # The already authenticated session continues reading after a disconnect.
    def offline_key(*args):
        pytest.fail("offline reads must reuse the previously unlocked organization key")
    runtime._edition_keys = packaged_business_database.EditionKeyCache(offline_key, _Protector(), tmp_path)
    from costflow.services.business_api_reports import (
        load_report_snapshot_from_business_api,
        load_report_snapshot_history_from_business_api,
    )
    from costflow.services.cloud_runtime import CloudRuntimeAuthError

    history = load_report_snapshot_history_from_business_api(None, None, runtime=runtime, project_ids=[project])
    assert [entry.report_id for entry in history.items] == ["snapshot-1"]
    assert not load_report_snapshot_history_from_business_api(None, None, runtime=runtime, project_ids=["absent"]).items
    detail = load_report_snapshot_from_business_api(None, None, runtime=runtime, report_id="snapshot-1")
    assert detail.payload["saved_value"] == 125
    assert load_report_snapshot_from_business_api(None, None, runtime=runtime, report_id="absent") is None
    for mode in PROJECT_FACT_VIEW_KEYS:
        local = runtime.load_validated_view_snapshot(replace(scope, view_key=mode), last_known=True)
        assert local.source_manifest.content_hash == manifest.content_hash
    assert runtime.ensure_session_ready().user_id == scope.account_id
    assert (adapter.manifest_calls, adapter.snapshot_calls) == initial_calls
    with pytest.raises(CloudRuntimeAuthError):
        runtime.load_last_known_snapshot(replace(scope, org_id="other-org"))
    runtime._packaged_org_provider = lambda: "other-org"
    with pytest.raises(CloudRuntimeAuthError):
        runtime.load_last_known_snapshot(scope)
    runtime.close()
    with pytest.raises(CloudRuntimeAuthError, match="closed"):
        runtime.load_last_known_snapshot(scope)
    if installed_parts:
        from contextlib import closing

        from costflow.services.business_edition_crypto import edition_part_name, lookup, read_entry

        identity = lookup(key, "edition", scope.org_id)
        file = package.with_name(edition_part_name(identity[0]))
        with closing(sqlite3.connect(file)) as part, part:
            assert part.execute("DELETE FROM entries WHERE name=?", (identity,)).rowcount == 1
        with closing(sqlite3.connect(package)) as index, pytest.raises(ValueError, match="missing"):
            read_entry(index, key, "edition", scope.org_id)
        with pytest.raises(ValueError, match="packaged business data differs"):
            verify_edition(package, package.parent)


def test_cached_reader_remains_available_while_an_online_unlock_is_waiting(tmp_path):
    import base64
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from costflow.services.business_edition_crypto import key_id, org_key
    from tests.test_cloud_runtime import _Protector

    key = org_key(b"k" * 32, "local")
    expected = key_id(key)
    waiting, release = Event(), Event()

    def fetch(account, _expected):
        if account == "new":
            waiting.set()
            assert release.wait(10)
        return {"org_id": "local", "key": base64.b64encode(key).decode()}

    cache = packaged_business_database.EditionKeyCache(fetch, _Protector(), tmp_path)
    assert cache.get("local", "returning", expected) == key
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(cache.get, "local", "new", expected)
        try:
            assert waiting.wait(5)
            local = pool.submit(cache.get, "local", "returning", expected, cached_only=True)
            assert local.result(2) == key
            assert cache.get("local", "new", expected, cached_only=True) is None
        finally:
            release.set()
        assert pending.result(5) == key


def test_first_login_unlocks_installed_data_for_immediate_disconnect(tmp_path, monkeypatch):
    import base64
    from types import SimpleNamespace

    from costflow.services import business_api_client
    from costflow.services.business_edition_crypto import FORMAT, key_id, org_key
    from tests.test_cloud_runtime import _Protector

    seed = tmp_path / "business.sqlite"
    org = "local"
    key = org_key(b"k" * 32, org)
    with sqlite3.connect(seed) as db:
        db.execute("CREATE TABLE edition_format(format,key_id)")
        db.execute("INSERT INTO edition_format VALUES (?,?)", (FORMAT, key_id(key)))
    cloud = SimpleNamespace(db=None)
    receipt = {"user_id": "alice", "org_id": org, "key": base64.b64encode(key).decode()}
    monkeypatch.setattr(packaged_business_database, "activated_database_path", lambda: seed)
    monkeypatch.setattr(packaged_business_database, "state_dir", lambda: tmp_path)
    monkeypatch.setattr("costflow.services.business_api_read_cache.DpapiPayloadProtector", _Protector)
    monkeypatch.setattr(business_api_client, "build_business_api_client_from_cloud",
                        lambda db, session: SimpleNamespace(business_edition_key=lambda expected: receipt))
    with pytest.raises(ValueError, match="identity changed"):
        packaged_business_database.unlock_installed_edition(cloud, "bob", org)
    packaged_business_database.unlock_installed_edition(cloud, "alice", org)
    offline = packaged_business_database.EditionKeyCache(None, _Protector(), tmp_path)
    assert offline.get(org, "alice", key_id(key), cached_only=True) == key
    assert offline.get(org, "bob", key_id(key), cached_only=True) is None


@pytest.mark.real_qt_input_dialog
def test_previously_unlocked_profile_requires_new_login(qapp, monkeypatch):
    import base64
    import os
    from types import SimpleNamespace

    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QPushButton

    from costflow.services.business_api_read_cache import DpapiPayloadProtector
    from costflow.services.business_edition_crypto import FORMAT
    from costflow.services.session import SessionContext
    from costflow.views.cloud_login_dialog import run_login_gate
    from costflow.views.shell.login_window import LoginWindow
    from tests.test_cloud_runtime import _Protector

    protector = DpapiPayloadProtector() if os.name == "nt" else _Protector()
    identity = json.dumps([FORMAT, "viewer", "org"]).encode()
    settings = {packaged_business_database.OFFLINE_READER_SETTING:
                base64.b64encode(protector.protect(identity)).decode()}
    cleared = []
    cloud = SimpleNamespace(_setting=settings.get, is_session_ready=False, is_configured=True,
                            remembered_user=lambda: {"user_id": "viewer", "username": "viewer"},
                            clear_live_session=lambda **kw: cleared.append(kw))
    window = SimpleNamespace(session=SessionContext(), _costflow_cloud=cloud, _costflow_db=None,
                             _v2_prepare_login_update=lambda *args: None)
    observed = []
    def inspect_login():
        dialog = qapp.activeModalWidget()
        if isinstance(dialog, LoginWindow):
            observed.append(([button.text() for button in dialog.findChildren(QPushButton)],
                             hasattr(dialog.form, "_on_offline")))
            dialog.accept()  # Closing as accepted still supplies no successful login.

    QTimer.singleShot(0, inspect_login)
    assert run_login_gate(window, login_parent=None) is False
    (buttons, has_offline_action), = observed
    assert not has_offline_action
    assert "打开上次登录的本地数据" not in buttons and "Open local data from my last sign-in" not in buttons
    assert window.session.is_local
    assert cleared == [{"revoke_remote": False}]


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
    assert "business_edition" not in client.get("/auth/me", headers=_headers()).json()
    proof = client.get("/auth/me", params={"edition_key_id": key_id(key)}, headers=_headers())
    assert proof.status_code == 200 and "no-store" in proof.headers["cache-control"]
    assert proof.json()["business_edition"] == response.json()
    other = client.get("/auth/me", params={"edition_key_id": key_id(org_key(master, "other"))}, headers=_headers())
    assert other.status_code == 200 and "business_edition" not in other.json()
    assert client.get(url, params={"key_id": key_id(org_key(master, "other")), "org_id": "other"},
                      headers=_headers()).status_code == 404

def test_packaged_picker_selections_use_each_dimension_and_deduplicate_shared_groups():
    from scripts.export_business_database import catalog_selections

    records = [
        {"project_id": "a", "project_info_project_type": "same", "project_info_cost_owner": "owner"},
        {"project_id": "b", "project_info_project_type": "same", "project_info_cost_owner": "owner"},
        {"project_id": "c", "project_info_project_type": "other", "project_info_cost_owner": "same"},
        {"project_id": "d", "project_info_project_type": "", "project_info_cost_owner": "same"},
    ]
    with sqlite3.connect(":memory:") as db:
        initialize_views(db)
        body = gzip.compress(json.dumps({"rows": [{"values": item} for item in records]}).encode())
        db.execute("INSERT INTO desktop_views VALUES ('__org__','project_info','[]','{}',?)", (body,))
        assert catalog_selections(db) == [("a", "b"), ("c", "d")]


def test_original_name_project_reads_changes_in_its_own_scope_and_reopens_offline(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from costflow.services.cloud_runtime import (
        CloudScope,
        HttpCloudRuntime,
        SessionReady,
        VerifiedSnapshotStore,
    )
    from scripts.export_business_database import store_view
    from tests.test_cloud_runtime import _Protector
    from tests.test_cloud_view_authority import _envelope

    scope = CloudScope("reader", "local", "raw:Original project", "cost_code")
    seed = tmp_path / "business.sqlite"
    latest = tmp_path / "published.sqlite"
    for path, marker, sequence in ((seed, "installed", 1), (latest, "updated", 2)):
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE edition(org_id,event_sequence)")
            db.execute("INSERT INTO edition VALUES (?,?)", (scope.org_id, sequence))
            initialize_views(db)
            payload = _envelope(scope, marker=marker).payload
            presentation = payload["presentation"]
            presentation["authority_evidence"]["project_row_counts"] = {scope.project_id: len(payload["rows"])}
            presentation["metadata"]["project_id"] = scope.project_id
            store_view(db, scope.org_id, scope.project_id, scope.view_key, sequence, payload)

    calls = []
    def changed(requested, base):
        assert requested == scope and base.manifest.event_sequence == 1
        calls.append(requested)
        return packaged_business_database.read_packaged_snapshot(latest, requested)

    cache = VerifiedSnapshotStore(tmp_path / "runtime.sqlite", protector=_Protector())
    adapter = SimpleNamespace(supports_project_facts=True, fetch_changed_snapshot=changed,
                              ensure_session_ready=lambda: SessionReady("reader", "session", True))
    monkeypatch.setattr(packaged_business_database, "activated_database_path", lambda: seed)
    runtime = HttpCloudRuntime(adapter, cache=cache, packaged_org_provider=lambda: scope.org_id)
    monkeypatch.setattr(runtime, "_uses_packaged_database", lambda target: target == scope)
    actual = runtime.load_authoritative_snapshot(scope)
    assert calls == [scope] and actual.manifest.event_sequence == 2
    runtime.close()
    offline = HttpCloudRuntime(SimpleNamespace(supports_project_facts=True,
                                               ensure_session_ready=lambda: SessionReady("reader", "new-login", True)),
                               cache=cache, packaged_org_provider=lambda: scope.org_id)
    try:
        stored = offline.load_last_known_snapshot(scope)
        assert stored.manifest.content_hash == actual.manifest.content_hash
        assert stored.manifest.event_sequence == 2 and stored.payload == actual.payload
    finally:
        offline.close()
