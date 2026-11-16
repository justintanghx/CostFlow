import json
import os
import shutil
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt

from costflow.app.controllers.edit_history import PersonalEditHistory
from costflow.services.cloud_runtime import CloudRuntimeError
from costflow.services.edit_history_pending import PendingHistoryStore
from tests.test_cloud_view_authority import (
    _editable_recognized_project_envelope,
    _pending_leaf_edit_window,
    _wait_until,
)

ROOT = Path(os.environ.get("CF_RESTART_ROOT", "."))
CHILD = bool(os.environ.get("CF_PHASE"))


def setup_window(w, qapp, store_root, *, account="acct", permission=True):
    r, scope, model, cell, _ = _pending_leaf_edit_window(w, qapp)
    details = deepcopy(r.details)
    for row in details:
        row["is_user_modified"] = True
    r.ensure_session_ready = lambda: SimpleNamespace(active=True)
    r.get_edit_history = lambda **kw: {"revision": 1, "undo": [], "redo": []}
    r.get_mutation_receipt = lambda *a, **kw: {"state": "unknown", "results": ()}
    submit = r.submit_mutation
    r.submit_mutation = lambda command, **kw: submit(command)
    store = PendingHistoryStore(store_root)
    h = PersonalEditHistory(w, store=store)
    w._v2_undo_stack = h
    h.refresh()
    assert _wait_until(qapp, lambda: h.worker is None)
    if not permission:
        original = w._v2_leaf_edit_contract
        w._v2_leaf_edit_contract = lambda row, field: None if row.row_id == "leaf-a" else original(row, field)
    if account != "acct":
        w._v2_cloud_account_id = account
    return r, scope, model, cell, h, store, details


def install(w, r, scope, details, qapp, revision="restart-r3"):
    r.fresh = _editable_recognized_project_envelope(scope, details=details, revision=revision, sequence=9)
    assert w._v2_request_authoritative_view(preserve_verified_surface=True, restore_cached_surface=False)
    assert _wait_until(qapp, lambda: w._v2_cloud_loading_scope is None)


@pytest.mark.skipif(not CHILD, reason="child-process phase")
def test_producer(loaded_window, qapp):
    w = loaded_window
    root = ROOT / "producer-store"
    assert not root.exists()
    r, scope, model, cell, h, store, details = setup_window(w, qapp, root)
    install(w, r, scope, details, qapp, "restart-r1")
    error = CloudRuntimeError("Synthetic confirmed rejection")
    error.code, error.status_code = "revision_conflict", 409
    r.failure = error
    w._v2_cloud_conflict_resolver = lambda *args: "cancel"
    assert model.setData(cell("leaf-a", "remark"), "restart retained text")
    assert _wait_until(qapp, lambda: len(r.mutations) == 1 and w._v2_cloud_active_mutation is None and w._v2_cloud_loading_scope is None)
    records = store.drafts(("org", "acct"))
    assert len(records) == 1 and records[0]["status"] == "failed"
    assert store.read_all(("org", "acct")) == ()
    (ROOT / "producer-proof.json").write_text(json.dumps({"pid": os.getpid(), "id": records[0]["id"]}), encoding="utf-8")


@pytest.mark.skipif(not CHILD, reason="child-process phase")
@pytest.mark.parametrize("case", ["display", "permission", "wrong_account", "pending", "moved_source", "legacy", "duplicate", "discard", "retry"])
def test_consumer(loaded_window, qapp, case):
    producer = json.loads((ROOT / "producer-proof.json").read_text(encoding="utf-8"))
    assert producer["pid"] != os.getpid(), "must be a genuinely new OS process"
    target = ROOT / ("consumer-" + os.environ.get("CF_CASE_TAG", "") + case)
    assert not target.exists()
    shutil.copytree(ROOT / "producer-store", target)
    store = PendingHistoryStore(target)
    record = store.drafts(("org", "acct"))[0]
    if case == "duplicate":
        duplicate = deepcopy(record)
        duplicate["id"] += "-duplicate"
        duplicate["commands"][0]["idempotency_key"] = duplicate["id"]
        duplicate["commands"][0]["client_mutation_id"] = duplicate["id"]
        duplicate["commands"][0]["payload"]["new_value"] = "another failed proposal"
        duplicate["context"]["proposed_value"] = "another failed proposal"
        duplicate["context"]["failed_leaf_marker"]["request_id"] = duplicate["id"]
        duplicate.pop("pending_request", None)
        duplicate.pop("rejection", None)
        store.save_draft(("org", "acct"), duplicate)
    if case == "legacy":
        record["context"].pop("failed_leaf_marker", None)
        store.save_draft(("org", "acct"), record)
    if case == "pending":
        request = {"kind": "mutation_single", "idempotency_key": record["id"], "commands": record["commands"]}
        store.claim(("org", "acct"), request)
    w = loaded_window
    r, scope, model, cell, h, store, details = setup_window(w, qapp, target, permission=case != "permission")
    details[0].update(row_revision=3, remark="current cloud text")
    if case == "moved_source":
        details[0].update(record_id=99, record_key="record-99")
    if case == "wrong_account":
        w._v2_cloud_account_id = "another-account"
    install(w, r, scope, details, qapp)
    assert r.mutations == []
    if case in {"permission", "wrong_account", "pending", "moved_source", "legacy", "duplicate"}:
        assert model.row_for_id("leaf-a") is None or model.data(cell("leaf-a", "remark")) != "restart retained text"
        assert any(x["id"] == producer["id"] for x in store.drafts(("org", "acct")))
        if case == "pending":
            assert store.read_all(("org", "acct")) == (request,)
        return
    assert str(w._v2_cloud_row_metadata["leaf-a"]["row_revision"]) == "3"
    assert model.data(cell("leaf-a", "remark")) == "restart retained text"
    assert model.flags(cell("leaf-a", "remark")) & Qt.ItemFlag.ItemIsEditable
    assert model.flags(cell("leaf-b", "remark")) & Qt.ItemFlag.ItemIsEditable
    assert not model.flags(cell("leaf-a-sibling", "remark")) & Qt.ItemFlag.ItemIsEditable
    if case == "discard":
        assert w._v2_isolated_failed_leaf_contexts()[0]["verified_retry_value"] == "current cloud text"
        calls = []
        resolve = store.resolve_failed_leaf
        def observed_resolve(*args, **kwargs):
            calls.append((args, kwargs))
            return resolve(*args, **kwargs)
        store.resolve_failed_leaf = observed_resolve
        assert model.setData(cell("leaf-a", "remark"), "current cloud text")
        assert r.mutations == []
        assert len(calls) == 1
        assert not any(x["id"] == producer["id"] for x in store.drafts(("org", "acct")))
    if case == "retry":
        assert model.setData(cell("leaf-a", "remark"), "explicit restart retry")
        assert _wait_until(qapp, lambda: len(r.mutations) == 1 and w._v2_cloud_active_mutation is None)
        assert r.mutations[0].idempotency_key != producer["id"]
        assert r.mutations[0].expected_revision == "3"
        assert not any(x["id"] == producer["id"] for x in store.drafts(("org", "acct")))

    if case in {"discard", "retry"}:
        (ROOT / (case + "-resolution-proof.json")).write_text(json.dumps({"pid": os.getpid(), "store_root": str(target)}), encoding="utf-8")


@pytest.mark.skipif(not CHILD, reason="child-process phase")
@pytest.mark.parametrize("case", ["discard", "retry"])
def test_after_resolution_restart(loaded_window, qapp, case):
    previous = json.loads((ROOT / (case + "-resolution-proof.json")).read_text(encoding="utf-8"))
    assert previous["pid"] != os.getpid()
    producer = json.loads((ROOT / "producer-proof.json").read_text(encoding="utf-8"))
    w = loaded_window
    r, scope, model, cell, h, store, details = setup_window(w, qapp, Path(previous.get("store_root", str(ROOT / ("consumer-" + case)))))
    details[0].update(row_revision=4, remark="latest cloud text")
    install(w, r, scope, details, qapp, "restart-after-resolve")
    assert r.mutations == []
    assert model.data(cell("leaf-a", "remark")) == "latest cloud text"
    assert not any(x["id"] == producer["id"] for x in store.drafts(("org", "acct")))


@pytest.mark.skipif(CHILD, reason="parent orchestrator")
def test_failed_leaf_restart_across_processes(tmp_path):
    root = tmp_path / "durable-restart"
    root.mkdir()
    for phase in ("producer", "consumer", "after_resolution"):
        env = dict(os.environ, CF_RESTART_ROOT=str(root), CF_PHASE=phase, QT_QPA_PLATFORM="offscreen")
        env.pop("CF_CASE_TAG", None)
        result = subprocess.run([sys.executable, "-B", "-m", "pytest", str(Path(__file__).resolve()),
            "-k", phase, "-q", "-p", "no:cacheprovider", "--basetemp", str(tmp_path / ("pytest-" + phase))],
            cwd=str(Path(__file__).resolve().parents[1]), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180)
        assert result.returncode == 0, result.stdout + result.stderr
