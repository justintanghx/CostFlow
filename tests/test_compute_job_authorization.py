"""Extra exact-run authorization preserves the original compute transaction fences."""

import asyncio
import copy
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from business_api import compute_projection_jobs as engine
from business_api.authority_jobs import SourceFingerprintResult


class TransactionConnection:
    def __init__(self):
        self.saved = {"status": "queued", "attempts": 0, "output": None, "event": None,
                      "finalization": None}
        self.pending = copy.deepcopy(self.saved)
        self.events = []
        self.connection = self

    @asynccontextmanager
    async def cursor(self):
        yield self

    @asynccontextmanager
    async def transaction(self):
        try:
            yield
            await self.commit()
        except BaseException:
            await self.rollback()
            raise

    async def execute(self, sql, _params=()):
        if "set status='running'" in sql:
            self.pending["status"] = "running"

    async def fetchone(self):
        return {"job_id": "owned-job"}

    async def commit(self):
        self.saved = copy.deepcopy(self.pending)
        self.events.append("commit")

    async def rollback(self):
        self.pending = copy.deepcopy(self.saved)
        self.events.append("rollback")


def install_engine(monkeypatch, connection):
    job = {"job_id": "owned-job", "job_type": "fingerprint_source_rows", "lease_token": "lease",
           "attempts": 1, "max_attempts": 3}

    async def targets(_cur, *, target_job_ids, **_kwargs):
        return target_job_ids

    async def dead_letter(_cur, *, target_job_ids):
        assert target_job_ids == ("owned-job",)

    async def claim(cur, *, target_job_id, **_kwargs):
        assert target_job_id == "owned-job"
        cur.pending.update(status="leased", attempts=1)
        cur.events.append("claim")
        return dict(job)

    async def replay(_cur, **_kwargs):
        return None

    async def lock_scope(cur, job):
        job["_dependency_guard"] = "original-scope"
        cur.events.append("scope_fence")

    async def lock_job(cur, _job):
        cur.events.append("job_fence")

    async def validate_scope(cur, guard):
        assert guard == "original-scope"
        cur.events.append("validate_scope")

    async def handler(cur, _job):
        assert cur.events[-1] == "authorized:fenced"
        cur.pending["output"] = {"revision": 7}
        cur.events.append("handler")
        return SourceFingerprintResult(output_revision=7, row_count=1)

    async def complete(cur, _job, result):
        assert result.output_revision == 7
        cur.pending.update(status="succeeded", event="output-event")
        cur.events.append("complete")

    async def fail(cur, _job, _exc, **_kwargs):
        assert cur.pending["output"] is None and cur.pending["event"] is None
        cur.pending["status"] = "failed"
        return "failed"

    async def finalize(conn, *, target_job_ids):
        assert target_job_ids == ("owned-job",)
        conn.pending["finalization"] = "published"
        conn.events.append("finalize")

    monkeypatch.setattr(engine, "_validated_compute_job_target_order", targets)
    monkeypatch.setattr(engine, "_dead_letter_expired_compute_jobs", dead_letter)
    monkeypatch.setattr(engine, "claim_compute_job", claim)
    monkeypatch.setattr(engine, "vendor_supplier_replay", replay)
    monkeypatch.setattr(engine, "lock_running_flow_job", lock_job)
    monkeypatch.setattr(engine, "complete_compute_job", complete)
    monkeypatch.setattr(engine, "fail_flow_job", fail)
    monkeypatch.setattr("business_api.dependency_scopes.lock_projection_scope", lock_scope)
    monkeypatch.setattr("business_api.dependency_scopes.validate_projection_scope", validate_scope)
    monkeypatch.setattr("business_api.source_flow_publication.finish_ready_source_flows", finalize)
    return {job["job_type"]: handler}


@pytest.mark.parametrize("denied_at", [None, "preflight", "claimed", "running", "fenced", "completed", "finalized"])
def test_exact_run_authorization_rechecks_and_rolls_back(monkeypatch, denied_at):
    connection = TransactionConnection()
    handlers = install_engine(monkeypatch, connection)

    async def authorize(cur, job):
        assert cur is connection
        if cur.pending["finalization"]:
            phase = "finalized"
        elif job is None:
            phase = "preflight"
        elif cur.pending["status"] == "succeeded":
            phase = "completed"
        elif "job_fence" in cur.events:
            phase = "fenced"
        else:
            phase = "claimed" if cur.pending["status"] == "leased" else "running"
        if phase == denied_at:
            raise PermissionError("current authority revoked")
        cur.events.append("authorized:" + phase)

    async def run():
        return await engine.run_compute_projection_jobs(connection, max_jobs=1,
            target_job_ids=("owned-job",), handlers=handlers, authorize_job=authorize)

    if denied_at in {"preflight", "claimed", "finalized"}:
        with pytest.raises(PermissionError, match="authority revoked"):
            asyncio.run(run())
    else:
        result = asyncio.run(run())
        assert result.completed == (1 if denied_at is None else 0)
        assert result.failed == (0 if denied_at is None else 1)
    if denied_at in {"preflight", "claimed"}:
        assert connection.saved["status"] == "queued" and connection.saved["attempts"] == 0
    elif denied_at in {"running", "fenced", "completed"}:
        assert connection.saved["status"] == "failed"
        assert connection.saved["output"] is None and connection.saved["event"] is None
        assert connection.saved["finalization"] is None
    else:
        assert connection.saved["status"] == "succeeded"
        assert connection.saved["output"] == {"revision": 7}
        assert connection.saved["finalization"] == ("published" if denied_at is None else None)
    if denied_at is None:
        events = connection.events
        assert events.index("scope_fence") < events.index("authorized:fenced") < events.index("handler")
        assert events.index("validate_scope") < events.index("complete") < events.index("authorized:completed")


@pytest.mark.parametrize("callback,targets", [(True, ("owned-job",)), (lambda *_args: None, ())])
def test_additional_authorization_cannot_drain_queue(callback, targets):
    connection = TransactionConnection()
    with pytest.raises(ValueError, match="exact target_job_ids"):
        asyncio.run(engine.run_compute_projection_jobs(connection, authorize_job=callback, target_job_ids=targets))
    assert connection.events == []


def test_false_authorization_result_is_not_approval():
    async def denied(_cur, _job):
        return False
    connection = TransactionConnection()
    with pytest.raises(PermissionError, match="must raise on denial"):
        asyncio.run(engine.run_compute_projection_jobs(connection, authorize_job=denied, target_job_ids=("owned-job",)))
    assert connection.events == ["rollback"]


def test_deferred_preparation_rechecks_after_rollback_and_fences(monkeypatch):
    connection = TransactionConnection()

    async def prepare(cur, _job):
        cur.events.append("prepare")
        return SimpleNamespace(snapshot="snapshot")

    async def lock_snapshot(cur, _job, *, snapshot):
        assert snapshot == "snapshot" and cur.events[-1] == "rollback"
        cur.events.append("snapshot_fence")

    async def ready(_cur, _job):
        return True

    async def lock_job(cur, _job):
        cur.events.append("job_fence")

    async def denied(cur, _job):
        assert cur.events[-2:] == ["snapshot_fence", "job_fence"]
        raise PermissionError("authority revoked during preparation")

    async def never_handler(_cur, _job):
        pytest.fail("revoked deferred publication reached its writer")

    monkeypatch.setattr("business_api.project_analysis_outputs.prepare_deferred_publication", prepare)
    monkeypatch.setattr("business_api.project_publication_inputs.lock_project_publication_snapshot", lock_snapshot)
    monkeypatch.setattr(engine, "_project_publication_inputs_ready", ready)
    monkeypatch.setattr(engine, "lock_running_flow_job", lock_job)
    with pytest.raises(PermissionError, match="during preparation"):
        asyncio.run(engine._run_deferred_publication_handler(connection, {}, never_handler, require_authorized=denied))
    assert connection.events == ["rollback", "prepare", "rollback", "snapshot_fence", "job_fence"]
