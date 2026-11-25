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


@pytest.mark.parametrize("installed_parts", [False, True])
def test_fresh_profile_opens_all_project_fact_views_from_packaged_database(tmp_path, monkeypatch, installed_parts):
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
    from costflow.services.business_api_reports import (
        load_report_snapshot_from_business_api,
        load_report_snapshot_history_from_business_api,
    )

    history = load_report_snapshot_history_from_business_api(None, None, runtime=runtime, project_ids=[project])
    assert [entry.report_id for entry in history.items] == ["snapshot-1"]
    assert not load_report_snapshot_history_from_business_api(None, None, runtime=runtime, project_ids=["absent"]).items
    detail = load_report_snapshot_from_business_api(None, None, runtime=runtime, report_id="snapshot-1")
    assert detail.payload["saved_value"] == 125
    assert load_report_snapshot_from_business_api(None, None, runtime=runtime, report_id="absent") is None
    for mode in PROJECT_FACT_VIEW_KEYS:
        local = runtime.load_validated_view_snapshot(replace(scope, view_key=mode), last_known=True)
        assert local.source_manifest.content_hash == manifest.content_hash
    with pytest.raises(CloudRuntimeError, match="no online session"):
        runtime.ensure_session_ready()
    with pytest.raises(CloudRuntimeAuthError):
        runtime.load_last_known_snapshot(replace(scope, org_id="other-org"))
    runtime._packaged_org_provider = lambda: "other-org"
    assert runtime.load_last_known_snapshot(scope) is None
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
def test_offline_button_opens_prior_identity_without_write_authority(qapp, tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace

    from PyQt6.QtCore import QTimer

    from costflow.services import cloud_runtime
    from costflow.services.session import SessionContext
    from costflow.views.cloud_login_dialog import run_login_gate
    from costflow.views.shell.login_window import LoginWindow
    from tests.test_cloud_runtime import _Protector

    if os.name != "nt":
        monkeypatch.setattr("costflow.services.business_api_read_cache.DpapiPayloadProtector", _Protector)
    settings = {}
    cloud = SimpleNamespace(_setting=settings.get, _save_setting=settings.__setitem__, is_session_ready=True,
                            current_user_id=lambda: "viewer", current_org_id=lambda: "org", is_configured=True)
    packaged_business_database.remember_offline_reader(cloud, "viewer", "org")
    cloud.is_session_ready = False
    runtime_factory = cloud_runtime.build_cloud_runtime
    cache = cloud_runtime.VerifiedSnapshotStore(tmp_path / "cache.sqlite", protector=_Protector())
    def make_runtime(db, client, **kwargs):
        return runtime_factory(db, client, cache=cache, base_url="https://offline.invalid", **kwargs)
    monkeypatch.setattr(cloud_runtime, "build_cloud_runtime", make_runtime)
    window = SimpleNamespace(session=SessionContext(), _costflow_cloud=cloud, _costflow_db=None,
                             _v2_prepare_login_update=lambda *args: None)
    def bind(runtime, **scope):
        window.runtime, window.scope = runtime, scope
    window._v2_configure_cloud_runtime = bind
    visible = []
    def select_previous():
        dialog = qapp.activeModalWidget()
        if isinstance(dialog, LoginWindow):
            visible.append(dialog.form.btn_offline.isVisible())
            dialog.form.btn_offline.click()
            if not dialog.offline_login:
                dialog.reject()
    QTimer.singleShot(0, select_previous)
    assert run_login_gate(window, login_parent=None)
    try:
        assert visible == [True]
        assert window.session.is_offline and window.session.roles == ("guest",)
        assert (window.scope["account_id"], window.scope["org_id"]) == ("viewer", "org")
        with pytest.raises(cloud_runtime.CloudRuntimeError, match="no online session"):
            window.runtime.ensure_session_ready()
    finally:
        window.runtime.close()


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
    offline = HttpCloudRuntime(SimpleNamespace(supports_project_facts=True), cache=cache,
                               packaged_org_provider=lambda: scope.org_id,
                               offline_read_identity=(scope.account_id, scope.org_id))
    try:
        stored = offline.load_last_known_snapshot(scope)
        assert stored.manifest.content_hash == actual.manifest.content_hash
        assert stored.manifest.event_sequence == 2 and stored.payload == actual.payload
    finally:
        offline.close()
