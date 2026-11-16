import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from costflow.services.cloud_runtime import CloudRuntimeError
from costflow.services.edit_history_pending import PendingHistoryStore
from tests.test_cloud_view_authority import _wait_until
from tests.test_failed_leaf_restart_process import install, setup_window

ROOT = Path(os.environ.get("CF_CRASH_ROOT", "."))
CHILD = bool(os.environ.get("CF_CRASH_PHASE"))


@pytest.mark.skipif(not CHILD, reason="child process phase")
def test_producer(loaded_window, qapp):
    w = loaded_window
    r, scope, model, cell, h, store, details = setup_window(
        w, qapp, ROOT / "crash-store"
    )
    install(w, r, scope, details, qapp, "crash-first")
    error = CloudRuntimeError("confirmed synthetic rejection")
    error.code = "revision_conflict"
    error.status_code = 409
    r.failure = error
    w._v2_cloud_conflict_resolver = lambda *a: "cancel"
    assert model.setData(cell("leaf-a", "remark"), "failed first")
    assert _wait_until(
        qapp,
        lambda: (
            len(r.mutations) == 1
            and w._v2_cloud_active_mutation is None
            and w._v2_cloud_loading_scope is None
        ),
    )
    old = store.drafts(("org", "acct"))[0]["id"]
    details[0].update(row_revision=3, remark="cloud text")
    install(w, r, scope, details, qapp, "crash-fresh")
    # Exact fault boundary: queued transaction committed; no inflight transition.
    w._v2_start_next_authoritative_mutation = lambda: None
    assert model.setData(cell("leaf-a", "remark"), "durable new retry")
    records = store.drafts(("org", "acct"))
    assert len(records) == 1
    new = records[0]
    assert new["id"] != old and new["status"] == "queued"
    assert new["context"]["never_submitted"] is True
    assert new["context"]["recoverable_failed_retry"] is True
    assert len(r.mutations) == 1 and store.read_all(("org", "acct")) == ()
    (ROOT / "crash-proof.json").write_text(
        json.dumps({"pid": os.getpid(), "old": old, "new": new["id"]})
    )
    os._exit(73)


@pytest.mark.skipif(not CHILD, reason="child process phase")
@pytest.mark.parametrize(
    "case",
    [
        "send",
        "permission",
        "account",
        "pending",
        "inflight",
        "unmarked",
        "source",
        "binding",
        "automatic",
        "pending_top",
    ],
)
def test_consumer(loaded_window, qapp, case):
    proof = json.loads((ROOT / "crash-proof.json").read_text())
    assert proof["pid"] != os.getpid()
    target = ROOT / ("case-" + os.environ.get("CF_TAG", "") + case)
    shutil.copytree(ROOT / "crash-store", target)
    store = PendingHistoryStore(target)
    record = store.drafts(("org", "acct"))[0]
    if case == "pending":
        store.claim(
            ("org", "acct"),
            {
                "kind": "mutation_single",
                "idempotency_key": record["id"],
                "commands": record["commands"],
            },
        )
    if case == "pending_top":
        command = dict(record["commands"][0])
        command["idempotency_key"] = "different-command"
        command["client_mutation_id"] = "different-command"
        store.claim(
            ("org", "acct"),
            {
                "kind": "mutation_single",
                "idempotency_key": record["id"],
                "commands": [command],
            },
        )
    if case == "binding":
        record["context"].pop("manual_remark_binding")
        store.save_draft(("org", "acct"), record)
    if case == "inflight":
        record["status"] = "inflight"
        store.save_draft(("org", "acct"), record)
    if case == "unmarked":
        record["context"].pop("never_submitted")
        store.save_draft(("org", "acct"), record)
    w = loaded_window
    r, scope, model, cell, h, store, details = setup_window(
        w, qapp, target, permission=case != "permission"
    )
    details[0].update(row_revision=3, remark="cloud text")
    if case == "automatic":
        details[0]["is_user_modified"] = False
    if case == "account":
        w._v2_cloud_account_id = "other"
    if case == "source":
        details[0].update(record_id=99, record_key="record-99")
    install(w, r, scope, details, qapp, "post-crash")
    if case == "send":
        assert _wait_until(
            qapp, lambda: len(r.mutations) == 1 and w._v2_cloud_active_mutation is None
        )
        assert r.mutations[0].idempotency_key == proof["new"]
        assert r.mutations[0].expected_revision == "3"
        assert r.mutations[0].payload["new_value"] == "durable new retry"
        install(w, r, scope, details, qapp, "post-ack")
        assert len(r.mutations) == 1
        assert store.drafts(("org", "acct")) == []
        assert store.read_all(("org", "acct")) == ()
    else:
        assert r.mutations == []
        assert any(x["id"] == proof["new"] for x in store.drafts(("org", "acct")))
    assert not any(x.idempotency_key == proof["old"] for x in r.mutations)


@pytest.mark.skipif(CHILD, reason="parent process orchestrator")
def test_queued_retry_crash_recovery(tmp_path):
    root = tmp_path / "crash-data"
    root.mkdir()
    for phase, expected in (("producer", 73), ("consumer", 0)):
        env = dict(
            os.environ,
            CF_CRASH_ROOT=str(root),
            CF_CRASH_PHASE=phase,
            QT_QPA_PLATFORM="offscreen",
        )
        env.pop("CF_TAG", None)
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "pytest",
                str(Path(__file__).resolve()),
                "-k",
                phase,
                "-q",
                "-p",
                "no:cacheprovider",
                "--basetemp",
                str(tmp_path / ("pytest-" + phase)),
            ],
            cwd=str(Path(__file__).resolve().parents[1]),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        assert result.returncode == expected, result.stdout + result.stderr
