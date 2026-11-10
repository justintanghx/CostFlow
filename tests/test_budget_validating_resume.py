"""Budget validation waits keep the original identity and only look up results."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from costflow.services import business_api_source_imports as imports
from costflow.services import raw_file_import_client as raw

READY = {"status": "awaiting_confirmation", "run_id": "budget-run", "preview_token": "synthetic-proof"}
VALIDATING = {"status": "validating", "run_id": "budget-run"}


@pytest.fixture
def harness(tmp_path, monkeypatch):
    stored, calls, replies, events = {}, [], [], []
    clock = SimpleNamespace(now=0.0)
    revision = SimpleNamespace(value=11)
    path = tmp_path / "synthetic-budget.xlsx"
    path.write_bytes(b"synthetic-only")

    class Settings:
        def __init__(self, _db):
            pass

        def get(self, key, default=""):
            return stored.get(key, default)

        def set(self, key, value):
            stored[key] = value

    class Transport:
        def __call__(self, method, url, headers, body, timeout):
            calls.append({"path": url.removeprefix("https://synthetic.invalid"),
                          "key": headers["Idempotency-Key"],
                          "revision": headers["X-CostFlow-Base-Revision"],
                          "timeout": timeout, "body": b"".join(body)})
            reply = replies.pop(0) if replies else VALIDATING
            if callable(reply):
                reply = reply()
            if isinstance(reply, Exception):
                raise reply
            status, value = reply if isinstance(reply, tuple) else (200, reply)
            return status, json.dumps(value).encode()

        def cancel_active(self):
            events.append("cancel_active")

    client = raw.RawFileImportClient(base_url="https://synthetic.invalid",
                                    token_provider=lambda: "synthetic-token", transport=Transport())
    monkeypatch.setattr(imports, "SettingsDAO", Settings)
    monkeypatch.setattr(imports, "build_raw_file_import_client_from_cloud", lambda *_a, **_k: client)
    monkeypatch.setattr(raw, "time", SimpleNamespace(monotonic=lambda: clock.now), raising=False)
    monkeypatch.setattr(raw, "_BUDGET_PREVIEW_WAIT_SECONDS", 3.0, raising=False)
    monkeypatch.setattr(raw, "_BUDGET_PREVIEW_POLL_SECONDS", 1.0, raising=False)

    def begin(import_type="project_budget"):
        adapter = imports.BusinessApiFileImportAdapter(
            object(), SimpleNamespace(session_id=lambda: "synthetic-session"), org_id="synthetic-org")
        monkeypatch.setattr(adapter, "_import_base_revision", lambda _kind: revision.value)
        monkeypatch.setattr(adapter, "_invalidate_caches", lambda: events.append("invalidate"))
        lifecycle = adapter.begin_import(import_type=import_type, file_path=str(path))

        def wait(seconds):
            clock.now += seconds
            return lifecycle._worker._cancelled.is_set()

        monkeypatch.setattr(lifecycle._worker._cancelled, "wait", wait)
        return lifecycle

    return SimpleNamespace(begin=begin, replies=replies, stored=stored, calls=calls, client=client,
                           events=events, clock=clock, revision=revision)


def test_upload_validating_only_resumes_until_explicit_confirmation(harness):
    h = harness
    h.replies.extend([VALIDATING, VALIDATING, READY])
    lifecycle = h.begin()
    original = dict(h.stored)
    assert lifecycle.preview() == READY
    assert [call["path"] for call in h.calls] == [
        "/imports/files", "/imports/files/resume", "/imports/files/resume"]
    assert len({(call["key"], call["revision"]) for call in h.calls}) == 1
    assert all(call["body"] == b"{}" and call["timeout"] <= 2 for call in h.calls[1:])
    assert h.stored == original
    assert h.events == []


@pytest.mark.parametrize("transport_error", [
    TimeoutError("synthetic response loss"),
    OSError("synthetic reply loss after body transfer"),
    ValueError("synthetic transport failure after body transfer"),
])
def test_saved_identity_resumes_with_original_revision_after_response_loss(harness, transport_error):
    h = harness
    h.replies.append(transport_error)
    first = h.begin()
    with pytest.raises(raw.RawImportFailed) as caught:
        first.preview()
    assert caught.value.code == "preview_validating" and caught.value.retryable
    assert first._worker.preview_outcome_unknown
    assert h.calls[0]["body"] == b"synthetic-only"
    original = dict(h.stored)
    h.revision.value = 99
    h.replies.extend([VALIDATING, READY])
    assert h.begin().preview() == READY
    assert h.stored == original
    assert [call["path"] for call in h.calls] == [
        "/imports/files", "/imports/files/resume", "/imports/files/resume",
        "/imports/files/resume", "/imports/files/resume"]
    assert len({(call["key"], call["revision"]) for call in h.calls}) == 1
    assert {call["revision"] for call in h.calls} == {"11"}


def test_validation_deadline_retains_identity_for_later_resume(harness):
    h = harness
    lifecycle = h.begin()
    original = dict(h.stored)
    with pytest.raises(raw.RawImportFailed) as caught:
        lifecycle.preview()
    assert caught.value.code == "preview_validating" and caught.value.retryable
    assert h.clock.now == 3
    assert 1 < len(h.calls) <= 4
    assert h.stored == original and h.events == []
    h.replies.append(READY)
    assert lifecycle.preview() == READY
    assert sum(call["path"] == "/imports/files" for call in h.calls) == 1


@pytest.mark.parametrize("where", ["between_polls", "in_resume"])
def test_cancel_validation_wait_keeps_identity_without_server_cancel(harness, monkeypatch, where):
    h = harness
    lifecycle = h.begin()
    original = dict(h.stored)
    h.replies.append(VALIDATING)
    if where == "between_polls":
        def cancelled_wait(_seconds):
            lifecycle.request_cancel()
            return True

        monkeypatch.setattr(lifecycle._worker._cancelled, "wait", cancelled_wait)
    else:
        def interrupted_resume():
            lifecycle.request_cancel()
            raise TimeoutError("synthetic interrupted read")

        h.replies.append(interrupted_resume)
    with pytest.raises(raw.ImportCancelled) as caught:
        lifecycle.preview()
    assert caught.value.retryable
    assert h.stored == original
    assert h.events == ["cancel_active"]
    assert all(call["path"] in {"/imports/files", "/imports/files/resume"} for call in h.calls)


def test_cancel_upload_before_validating_is_observed_retains_unknown_identity(harness):
    h = harness
    lifecycle = h.begin()
    original = dict(h.stored)

    def interrupted_upload():
        lifecycle.request_cancel()
        raise TimeoutError("synthetic upload response lost during cancellation")

    h.replies.append(interrupted_upload)
    with pytest.raises(raw.ImportCancelled) as caught:
        lifecycle.preview()
    assert caught.value.retryable
    assert h.stored == original
    assert h.events == ["cancel_active"]
    assert [call["path"] for call in h.calls] == ["/imports/files"]


@pytest.mark.parametrize("where", ["upload", "resume"])
def test_cancel_racing_with_ready_reply_does_not_confirm_or_cancel_run(harness, where):
    h = harness
    lifecycle = h.begin()
    original = dict(h.stored)

    def ready_after_cancel():
        lifecycle.request_cancel()
        return READY

    if where == "resume":
        h.replies.append(VALIDATING)
    h.replies.append(ready_after_cancel)
    with pytest.raises(raw.ImportCancelled):
        lifecycle.preview()
    assert h.stored == original
    assert h.events == ["cancel_active"]
    assert all(call["path"] in {"/imports/files", "/imports/files/resume"} for call in h.calls)


def test_lost_upload_response_automatically_only_resumes(harness):
    h = harness
    lifecycle = h.begin()
    original = dict(h.stored)
    h.replies.extend([TimeoutError("synthetic lost upload reply"), READY])
    assert lifecycle.preview() == READY
    assert h.stored == original
    assert [call["path"] for call in h.calls] == ["/imports/files", "/imports/files/resume"]


def test_explicit_cancel_after_ready_preview_uses_known_run_and_clears_pending(harness):
    h = harness
    h.replies.extend([READY, {"status": "cancelled", "run_id": "budget-run"}])
    lifecycle = h.begin()
    assert lifecycle.preview() == READY
    assert lifecycle.cancel_preview()["status"] == "cancelled"
    assert [call["path"] for call in h.calls] == [
        "/imports/files", "/imports/files/budget-run/cancel"]
    assert set(h.stored.values()) == {""}


@pytest.mark.parametrize("failure", [
    TimeoutError("synthetic resume timeout"),
    (503, {"detail": {"code": "service_busy"}}),
    {"status": "awaiting_confirmation", "run_id": "missing-proof"},
    (404, {"detail": {"code": "import_not_found"}}),
])
def test_uncertain_resume_failure_keeps_pending_without_upload_retry(harness, failure):
    h = harness
    h.replies.extend([VALIDATING, failure])
    lifecycle = h.begin()
    original = dict(h.stored)
    with pytest.raises(raw.RawImportFailed):
        lifecycle.preview()
    assert h.stored == original and h.events == []
    expected_lookups = 2 if isinstance(failure, Exception) else 1
    assert [call["path"] for call in h.calls] == ["/imports/files"] + [
        "/imports/files/resume"] * expected_lookups


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_confirmed_terminal_preview_failure_still_retires_pending(harness, status):
    h = harness
    h.replies.extend([VALIDATING, {"status": status, "run_id": "budget-run"}])
    with pytest.raises(raw.RawImportFailed) as caught:
        h.begin().preview()
    assert caught.value.code == "preview_" + status
    assert set(h.stored.values()) == {""}
    assert h.events == []


def test_other_imports_do_not_enter_budget_validation_polling(harness):
    h = harness
    h.replies.append(VALIDATING)
    with pytest.raises(raw.RawImportFailed) as caught:
        h.begin("off_process_cost").preview()
    assert caught.value.code == "invalid_preview" and not caught.value.retryable
    assert len(h.calls) == 1


def _file_required(body):
    return {**VALIDATING, "recovery": "file_required",
            "file_hash": hashlib.sha256(body).hexdigest(), "file_bytes": len(body)}


@pytest.mark.parametrize("validating_after_recovery", [False, True])
def test_explicit_file_required_recovers_only_exact_original_file(harness, validating_after_recovery):
    h = harness
    h.replies.append(TimeoutError("synthetic response lost before recovery"))
    with pytest.raises(raw.RawImportFailed):
        h.begin().preview()
    original = dict(h.stored)
    body = h.calls[0]["body"]
    h.replies.append(_file_required(body))
    if validating_after_recovery:
        h.replies.append(VALIDATING)
    h.replies.append(READY)
    assert h.begin().preview() == READY
    expected = ["/imports/files"] + ["/imports/files/resume"] * 3 + ["/imports/files"]
    if validating_after_recovery:
        expected.append("/imports/files/resume")
    assert [call["path"] for call in h.calls] == expected
    assert h.calls[4]["body"] == body
    assert len({(call["key"], call["revision"]) for call in h.calls}) == 1
    assert h.stored == original and h.events == []


@pytest.mark.parametrize("mismatch", ["file_hash", "file_bytes"])
def test_explicit_file_required_mismatch_retains_pending_without_upload(harness, mismatch):
    h = harness
    h.replies.append(TimeoutError("synthetic response lost before recovery"))
    with pytest.raises(raw.RawImportFailed):
        h.begin().preview()
    original = dict(h.stored)
    recovery = _file_required(h.calls[0]["body"])
    recovery[mismatch] = "0" * 64 if mismatch == "file_hash" else recovery["file_bytes"] + 1
    h.replies.append(recovery)
    with pytest.raises(raw.RawImportFailed) as caught:
        h.begin().preview()
    assert caught.value.code == "preview_file_mismatch" and caught.value.retryable
    assert h.stored == original and h.events == []
    assert [call["path"] for call in h.calls] == ["/imports/files"] + ["/imports/files/resume"] * 3


def test_file_required_during_active_validation_wait_never_uploads_automatically(harness):
    h = harness
    body = b"synthetic-only"
    h.replies.extend([VALIDATING, _file_required(body)])
    lifecycle = h.begin()
    original = dict(h.stored)
    with pytest.raises(raw.RawImportFailed) as caught:
        lifecycle.preview()
    assert caught.value.code == "preview_file_required" and caught.value.retryable
    assert h.stored == original and h.events == []
    assert [call["path"] for call in h.calls] == ["/imports/files", "/imports/files/resume"]


@pytest.mark.parametrize("failure", ["missing_file", "missing_auth"])
def test_new_budget_local_presend_failure_retires_identity(harness, failure):
    h = harness
    lifecycle = h.begin()
    if failure == "missing_file":
        Path(lifecycle._worker._request.file_path).unlink()
        expected = FileNotFoundError
    else:
        h.client._token_provider = lambda: ""
        expected = raw.RawImportFailed
    with pytest.raises(expected):
        lifecycle.preview()
    assert not lifecycle._worker.preview_outcome_unknown
    assert not lifecycle._worker._resume_existing
    assert set(h.stored.values()) == {""}
    assert h.calls == []


@pytest.mark.parametrize("status,detail", [
    (400, {"code": "invalid_import_file"}),
    (403, {"code": "business_permission_denied"}),
    (413, "Payload Too Large"),
    (422, [{"type": "missing", "loc": ["header", "required-import-header"]}]),
])
def test_new_budget_explicit_upload_rejection_allows_new_identity_and_revision(harness, status, detail):
    h = harness
    lifecycle = h.begin()
    h.replies.append((status, {"detail": detail}))
    with pytest.raises(raw.RawImportFailed) as caught:
        lifecycle.preview()
    assert caught.value.status == status and not caught.value.retryable
    assert not lifecycle._worker.preview_outcome_unknown
    assert not lifecycle._worker._resume_existing
    assert set(h.stored.values()) == {""}
    h.revision.value = 99
    h.replies.append(READY)
    assert h.begin().preview() == READY
    assert [call["path"] for call in h.calls] == ["/imports/files", "/imports/files"]
    assert h.calls[0]["key"] != h.calls[1]["key"]
    assert h.calls[0]["revision"] == "11" and h.calls[1]["revision"] == "99"


def test_existing_unknown_budget_permission_denial_keeps_original_identity(harness):
    h = harness
    h.replies.append(TimeoutError("synthetic original upload reply lost"))
    with pytest.raises(raw.RawImportFailed):
        h.begin().preview()
    original = dict(h.stored)
    h.revision.value = 99
    h.replies.append((403, {"detail": {"code": "business_permission_denied"}}))
    lifecycle = h.begin()
    with pytest.raises(raw.RawImportFailed) as caught:
        lifecycle.preview()
    assert caught.value.status == 403 and not caught.value.retryable
    assert lifecycle._worker.preview_outcome_unknown
    assert h.stored == original and h.events == []
    assert [call["path"] for call in h.calls] == ["/imports/files"] + ["/imports/files/resume"] * 3
    assert len({(call["key"], call["revision"]) for call in h.calls}) == 1


def test_new_budget_retryable_rejection_keeps_identity(harness):
    h = harness
    h.replies.append((403, {"detail": {"code": "business_permission_denied", "retryable": True}}))
    lifecycle = h.begin()
    original = dict(h.stored)
    with pytest.raises(raw.RawImportFailed):
        lifecycle.preview()
    assert lifecycle._worker.preview_outcome_unknown
    assert h.stored == original
