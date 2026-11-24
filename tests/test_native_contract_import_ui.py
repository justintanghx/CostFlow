import hashlib
import json

import pytest

from costflow.services.raw_file_import_client import (
    RawFileImportClient,
    RawFileImportWorker,
    RawImportFailed,
    RawImportRequest,
)


def fixture(tmp_path, mode="replace_all_recoverable"):
    path = tmp_path / "contracts.json"
    manifest = {"schema": "costflow.source-contract-import.v1", "mode": mode}
    ack = None
    if mode == "replace_all_recoverable":
        manifest.update(operation_scope="organization", expected_ledger_hash="a"*64)
        ack = dict(mode=mode, operation_scope="organization", source_kind="verified_lark_contract_capture",
                   source_key="sfh_contracts", expected_ledger_hash="a"*64,
                   source_hash="b"*64, base_revision=4)
    file_bytes = json.dumps(manifest).encode()
    path.write_bytes(file_bytes)
    report = {"import_mode": mode if ack else "incremental",
              "sha256": hashlib.sha256(file_bytes).hexdigest(), "rows": 1}
    if ack:
        report["source_contract_replacement"] = ack
    preview = dict(run_id="fixture-run", status="awaiting_confirmation",
                   preview_token="synthetic-preview", report=report)
    request = RawImportRequest("contract_ledger", str(path), "local", "fixture-session",
                               "fixture-original-import", base_revision=4)
    return request, preview, ack


def client(transport):
    return RawFileImportClient(base_url="https://fixture.invalid",
                               token_provider=lambda: "synthetic-user", transport=transport)


@pytest.mark.parametrize("mode", ["replace_all_recoverable", "upsert"])
def test_preview_and_confirmation_use_the_same_mode(tmp_path, mode):
    request, preview, ack = fixture(tmp_path, mode)
    posts = []

    def transport(_method, url, _headers, _chunks, _timeout):
        posts.append((url, b"".join(_chunks)))
        if url.endswith("/confirm"):
            return 200, b'{"status":"succeeded"}'
        return 200, json.dumps(preview).encode()

    worker = RawFileImportWorker(client(transport), request)
    verified = worker.preview()
    assert len(posts) == 1
    assert verified["report"]["import_mode"] == (mode if ack else "contract_capture_upsert")
    worker.confirm()
    body = json.loads(posts[1][1])
    assert body == {"preview_token": "synthetic-preview", "base_revision": 4,
                    **({"source_contract_replacement": ack} if ack else {})}


def test_old_untyped_preview_fails_closed(tmp_path):
    request, preview, _ = fixture(tmp_path)
    preview["report"].pop("source_contract_replacement")
    worker = RawFileImportWorker(client(lambda *_: (200, json.dumps(preview).encode())), request)
    with pytest.raises(RawImportFailed, match="did not match"):
        worker.preview()


def test_changed_file_cannot_confirm(tmp_path):
    from pathlib import Path
    request, preview, _ = fixture(tmp_path)
    called = []

    def transport(*args):
        called.append(args)
        return 200, json.dumps(preview).encode()

    worker = RawFileImportWorker(client(transport), request)
    worker.preview()
    Path(request.file_path).write_text("{}")
    with pytest.raises(RawImportFailed, match="did not match"):
        worker.confirm()
    assert len(called) == 1


def test_timeout_uses_original_key_and_never_reuploads(tmp_path):
    request, preview, _ = fixture(tmp_path)
    calls = []

    def transport(_method, url, headers, _chunks, _timeout):
        assert headers["Idempotency-Key"] == request.idempotency_key
        calls.append(url)
        if url.endswith("/confirm"):
            raise TimeoutError("synthetic")
        if "resume" in url:
            return 200, b'{"status":"succeeded","run_id":"fixture-run"}'
        return 200, json.dumps(preview).encode()

    raw = client(transport)
    first = RawFileImportWorker(raw, request)
    first.preview()
    with pytest.raises(RawImportFailed):
        first.confirm()
    assert len(calls) == 2
    recovered = RawFileImportWorker(raw, request, resume_existing=True).preview()
    assert recovered["status"] == "succeeded"
    assert len(calls) == 3
    assert "resume" in calls[2]


def test_qt_worker_waits_for_explicit_decision(tmp_path):
    from PyQt6.QtCore import QCoreApplication, QEventLoop, QTimer

    from costflow.app.controllers.refresh import format_source_import_preview
    from costflow.workers.business_api_source_import_worker import BusinessApiSourceImportWorker

    request, preview, _ = fixture(tmp_path)
    posts, verified = [], []
    app = QCoreApplication.instance() or QCoreApplication([])
    loop = QEventLoop(app)

    def transport(_method, url, _headers, _chunks, _timeout):
        posts.append(url)
        return 200, (b'{"status":"succeeded"}' if url.endswith("/confirm")
                     else json.dumps(preview).encode())

    raw_worker = RawFileImportWorker(client(transport), request)
    worker = BusinessApiSourceImportWorker(lambda: raw_worker)

    def on_preview(typed):
        verified.append((format_source_import_preview("Fixture contract", typed), len(posts)))
        worker.confirm_preview()

    worker.preview_ready.connect(on_preview)
    worker.finished.connect(loop.quit)
    QTimer.singleShot(5000, loop.quit)
    worker.start()
    loop.exec()
    if worker.isRunning():
        worker.cancel()
    assert worker.wait(5000)
    assert verified[0][1] == 1
    assert ("替换" in verified[0][0] or "replac" in verified[0][0].lower())
    assert len(posts) == 2 and posts[1].endswith("/confirm")


def test_unknown_prior_result_only_looks_up_original(tmp_path):
    request, _preview, _ = fixture(tmp_path)
    calls = []

    def transport(_method, url, _headers, _chunks, _timeout):
        calls.append(url)
        return 404, b'{"detail":{"code":"import_not_found","message":"missing"}}'

    with pytest.raises(RawImportFailed) as failure:
        RawFileImportWorker(client(transport), request, resume_existing=True).preview()
    assert failure.value.retryable and failure.value.code == "contract_import_result_pending"
    assert len(calls) == 1 and calls[0].endswith("/resume")


def test_expired_apply_requires_fresh_explicit_decision(tmp_path):
    request, preview, ack = fixture(tmp_path)
    preview.update(status="recovery_confirmation_required", preview_token="rotated-preview",
                   recovery=dict(kind="expired_contract_apply", persisted_status="applying",
                                 requires_confirmation=True))
    calls = []

    def transport(_method, url, _headers, chunks, _timeout):
        calls.append((url, json.loads(b"".join(chunks))))
        return 200, (json.dumps(preview).encode() if url.endswith("/resume")
                     else b'{"status":"succeeded"}')

    worker = RawFileImportWorker(client(transport), request, resume_existing=True)
    assert worker.preview()["status"] == "recovery_confirmation_required"
    with pytest.raises(RawImportFailed, match="not reconfirmed"):
        worker.cancel_preview()
    assert len(calls) == 1
    worker.confirm()
    assert len(calls) == 2
    assert calls[1][1] == {"preview_token": "rotated-preview", "base_revision": 4,
                           "source_contract_replacement": ack}
