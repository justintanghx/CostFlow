"""Desktop batch entry sends one authenticated request and never falls back to partial edits."""

import json
from types import SimpleNamespace

import httpx

from costflow.services.cloud_runtime import (
    HttpCloudRuntime,
    HttpxCloudRuntimeAdapter,
    MutationCommand,
    SessionReady,
    VerifiedSnapshotStore,
    canonical_content_hash,
)
from costflow.workers.cloud_runtime_worker import CloudMutationWorker


def _commands():
    return tuple(MutationCommand(
        operation="upsert", entity_type="off_process_cost", entity_id=f"row-{index}", field_key="amount",
        expected_revision="1", payload={"project_id": "project-1", "new_value": "150"},
        idempotency_key=f"edit-{index}", client_mutation_id=f"edit-{index}",
    ) for index in range(2))


def test_worker_posts_one_batch_and_reuses_its_identity(qtbot, tmp_path):
    requests = []

    def handle(request):
        requests.append(request)
        body = json.loads(request.content)
        assert request.url.path == "/mutations/batch"
        assert request.headers["X-CostFlow-Actor-Session-Id"] == "session"
        assert request.headers["Idempotency-Key"] == body["idempotency_key"]
        assert len(body["commands"]) == 2
        return httpx.Response(200, json={"batch_id": body["idempotency_key"], "mutations": [
            {"revision": 2, "event_sequence": index + 1, "authoritative": command["payload"],
             "content_hash": canonical_content_hash(command["payload"])}
            for index, command in enumerate(body["commands"])
        ]})

    client = httpx.Client(transport=httpx.MockTransport(handle))
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://atomic.invalid", token_provider=lambda: "test-token",
        session_id_provider=lambda: "session",
        session_registrar=lambda: SessionReady(user_id="alice", session_id="session", active=True), client=client,
    )
    runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "batch-cache.sqlite"))
    results, errors = [], []
    worker = CloudMutationWorker(runtime=runtime, command=_commands(), generation=7)
    worker.completed.connect(lambda generation, result: results.append((generation, result)))
    worker.failed.connect(lambda generation, error: errors.append(error))
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    assert not errors and len(results) == 1 and len(results[0][1]) == 2
    assert results[0][0] == 7 and len(requests) == 1
    runtime.submit_mutations(_commands())
    assert requests[0].content == requests[1].content
    client.close()


def test_worker_refuses_nonatomic_fallback_before_any_child_is_sent(qtbot):
    calls, errors, completed = [], [], []
    runtime = SimpleNamespace(ensure_session_ready=lambda: SimpleNamespace(active=True),
                              submit_mutation=lambda command: calls.append(command))
    worker = CloudMutationWorker(runtime=runtime, command=_commands(), generation=1)
    worker.failed.connect(lambda generation, error: errors.append(error))
    worker.completed.connect(lambda generation, result: completed.append(result))
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    assert len(errors) == 1 and "atomic" in str(errors[0])
    assert not calls and not completed
