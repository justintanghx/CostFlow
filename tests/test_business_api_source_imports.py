from __future__ import annotations

import pytest


def test_retained_file_import_contract_is_exactly_ten_cloud_lifecycles() -> None:
    """The retained 3 source + 7 business entries must stay one cloud-only set."""
    from costflow.services import business_api_source_imports as module

    assert module.SOURCE_FILE_IMPORT_TYPES == {
        "speed_lark": "source_speed_lark",
        "payment_lark": "source_payment_lark",
        "ramp": "source_ramp",
    }
    assert module.BUSINESS_FILE_IMPORT_TYPES == {
        "contract_ledger",
        "cost_code_dict",
        "off_process_cost",
        "project_area",
        "project_budget",
        "project_master",
        "vendor_master",
    }
    assert (
        len(set(module.SOURCE_FILE_IMPORT_TYPES.values()) | module.BUSINESS_FILE_IMPORT_TYPES) == 10
    )


class _Client:
    def __init__(self, response: dict, *, revision: int = 0) -> None:
        self.response = response
        self.revision = revision
        self.calls = []

    def is_available(self) -> bool:
        return True

    def import_file(self, **kwargs):
        self.calls.append(kwargs)
        return dict(self.response)

    def source_revision(self, **kwargs):
        self.calls.append(kwargs)
        return self.revision


def _install_client(monkeypatch, module, response: dict) -> _Client:
    client = _Client(response)
    monkeypatch.setattr(
        module,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: client,
    )
    return client


@pytest.mark.parametrize(
    "adapter_name,kwargs",
    [
        (
            "BusinessApiFlowSourceImportAdapter",
            {"source_key": "speed_lark", "file_path": "speed.xlsx"},
        ),
        (
            "BusinessApiFileImportAdapter",
            {"import_type": "project_master", "file_path": "projects.xlsx"},
        ),
    ],
)
def test_legacy_import_preview_requires_explicit_confirmation_without_invalidation(
    monkeypatch, adapter_name: str, kwargs: dict
) -> None:
    from costflow.services import business_api_source_imports as module

    preview = {
        "run_id": "run-1",
        "preview_token": "preview-token",
        "status": "awaiting_confirmation",
        "rows_imported": 99,
    }
    _install_client(monkeypatch, module, preview)
    adapter = getattr(module, adapter_name)(object(), object())
    monkeypatch.setattr(
        adapter,
        "_invalidate_caches",
        lambda: (_ for _ in ()).throw(AssertionError("preview must not invalidate any cache")),
    )

    with pytest.raises(
        module.BusinessApiImportConfirmationRequired,
        match="explicit preview confirmation required",
    ):
        adapter.import_file(**kwargs)


def test_legacy_source_preview_never_becomes_successful_ingestion_report(monkeypatch) -> None:
    from costflow.integrations.source_ingestion import ingest_source_artifact
    from costflow.services import business_api_source_imports as module

    _install_client(
        monkeypatch,
        module,
        {
            "run_id": "run-2",
            "preview_token": "preview-token",
            "status": "awaiting_confirmation",
            "rows_imported": 42,
        },
    )
    adapter = module.BusinessApiFlowSourceImportAdapter(object(), object())
    monkeypatch.setattr(
        adapter,
        "_invalidate_caches",
        lambda: (_ for _ in ()).throw(AssertionError("preview must not invalidate adapter caches")),
    )
    monkeypatch.setattr(
        "costflow.services.split_cache.invalidate_source_split_cache",
        lambda _db: (_ for _ in ()).throw(
            AssertionError("preview must not invalidate split cache")
        ),
    )

    report = ingest_source_artifact(
        "speed_lark",
        "speed.xlsx",
        object(),
        import_adapter=adapter,
    )

    assert report.ok is False
    assert report.rows_imported == 0
    assert "explicit preview confirmation required" in report.errors[0]


@pytest.mark.parametrize(
    "adapter_name,kwargs",
    [
        (
            "BusinessApiFlowSourceImportAdapter",
            {"source_key": "ramp", "file_path": "ramp.zip"},
        ),
        (
            "BusinessApiFileImportAdapter",
            {"import_type": "vendor_master", "file_path": "vendors.xlsx"},
        ),
    ],
)
def test_legacy_import_invalidates_only_explicit_terminal_success(
    monkeypatch, adapter_name: str, kwargs: dict
) -> None:
    from costflow.services import business_api_source_imports as module

    response = {"status": "succeeded", "rows_imported": 3}
    _install_client(monkeypatch, module, response)
    adapter = getattr(module, adapter_name)(object(), object())
    invalidations = []
    monkeypatch.setattr(adapter, "_invalidate_caches", lambda: invalidations.append(True))

    assert adapter.import_file(**kwargs) == response
    assert invalidations == [True]


def test_business_adapter_explicit_lifecycle_invalidates_only_after_confirm(
    tmp_path, monkeypatch
) -> None:
    from costflow.services import business_api_source_imports as module

    path = tmp_path / "workers.xlsx"
    path.write_bytes(b"xlsx")
    events: list[str] = []
    requests = []

    class _RawClient:
        def upload(self, request, **_kwargs):
            requests.append(request)
            events.append("preview")
            return {
                "run_id": "run-business",
                "preview_token": "token-business",
                "status": "awaiting_confirmation",
                "report": {"rows": 2},
            }

        def confirm(self, request, *, run_id, preview_token):
            assert request is requests[-1]
            assert (run_id, preview_token) == ("run-business", "token-business")
            events.append("confirm")
            return {"ok": True, "rows_imported": 2}

        def cancel(self, request, *, run_id):
            assert request is requests[-1]
            events.append("cancel")
            return {"run_id": run_id, "status": "cancelled"}

    monkeypatch.setattr(
        module,
        "build_raw_file_import_client_from_cloud",
        lambda _db, _cloud, **_kwargs: _RawClient(),
    )
    revision_client = _Client({}, revision=7)
    monkeypatch.setattr(
        module,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: revision_client,
    )
    cloud = type("Cloud", (), {"session_id": lambda self: "session-business"})()
    adapter = module.BusinessApiFileImportAdapter(
        object(),
        cloud,
        org_id="org-cloud",
    )
    monkeypatch.setattr(adapter, "_invalidate_caches", lambda: events.append("invalidate"))

    lifecycle = adapter.begin_import(
        import_type="off_process_cost",
        file_path=str(path),
    )
    assert lifecycle.preview()["status"] == "awaiting_confirmation"
    assert events == ["preview"]
    assert lifecycle.confirm() == {
        "ok": True,
        "rows_imported": 2,
        "status": "succeeded",
    }
    assert events == ["preview", "confirm", "invalidate"]
    request = requests[-1]
    assert request.import_type == "off_process_cost"
    assert request.org_id == "org-cloud"
    assert request.actor_session_id == "session-business"
    assert request.base_revision == 7
    assert revision_client.calls == [{"source_kind": "file_import", "source_key": "off_process_cost"}]

    cancel_lifecycle = adapter.begin_import(
        import_type="off_process_cost",
        file_path=str(path),
    )
    cancel_lifecycle.preview()
    cancel_lifecycle.cancel_preview()
    assert events[-2:] == ["preview", "cancel"]


def test_resumed_terminal_success_invalidates_and_clears_pending_identity() -> None:
    from costflow.services.business_api_source_imports import (
        BusinessApiSourceImportLifecycle,
    )

    events = []
    worker = type(
        "Worker",
        (),
        {"preview": lambda self, **_kwargs: {"status": "succeeded", "revision": 9}},
    )()
    lifecycle = BusinessApiSourceImportLifecycle(
        worker,
        invalidate_caches=lambda: events.append("invalidate"),
        clear_pending_identity=lambda: events.append("clear"),
    )

    assert lifecycle.preview() == {"status": "succeeded", "revision": 9}
    assert events == ["invalidate", "clear"]


@pytest.mark.parametrize("entry", ["preview", "confirm"])
def test_unchanged_success_clears_pending_without_invalidating_shared_cache(entry):
    from costflow.services.business_api_source_imports import BusinessApiSourceImportLifecycle

    response = {"status": "succeeded", "business_changed": False, "revision": 7}
    worker = type("Worker", (), {entry: lambda self, **kwargs: dict(response)})()
    events = []
    lifecycle = BusinessApiSourceImportLifecycle(worker,
        invalidate_caches=lambda: events.append("invalidate"), clear_pending_identity=lambda: events.append("clear"))
    assert getattr(lifecycle, entry)() == response
    assert events == ["clear"]


@pytest.mark.parametrize("form", ["other_ramp", "construction_ramp"])
@pytest.mark.parametrize("automatic", [False, True])
def test_ramp_adapter_builds_fixed_complete_form_request(tmp_path, monkeypatch, form, automatic) -> None:
    from costflow.services import business_api_source_imports as module

    path = tmp_path / "ramp.csv"
    from tests.test_ramp_identity_v2 import OTHER_HEADERS, OTHER_ROW, _write_csv
    def rename(header):
        return "Sage Intacct " + header if form == "construction_ramp" and header in {"Cost Code ID", "Cost Code"} else header
    _write_csv(path, [rename(header) for header in OTHER_HEADERS], [{rename(key): value for key, value in OTHER_ROW.items()}])
    requests = []
    builder_kwargs = []

    class _RawClient:
        def upload(self, request, **_kwargs):
            requests.append(request)
            return {
                "run_id": "run-ramp",
                "preview_token": "token-ramp",
                "status": "awaiting_confirmation",
                "report": {"rows": 1},
            }

    monkeypatch.setattr(
        module,
        "build_raw_file_import_client_from_cloud",
        lambda _db, _cloud, **kwargs: (
            builder_kwargs.append(dict(kwargs)),
            _RawClient(),
        )[1],
    )
    revision_client = _Client({}, revision=19)
    monkeypatch.setattr(
        module,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: revision_client,
    )
    cloud = type("Cloud", (), {"session_id": lambda self: "session-ramp"})()
    adapter = module.BusinessApiFlowSourceImportAdapter(
        object(),
        cloud,
        org_id="org-cloud",
    )

    lifecycle = adapter.begin_import(
        source_key="ramp",
        file_path=str(path),
        form_key="" if automatic else form,
        import_mode="incremental",
    )
    assert lifecycle.preview()["status"] == "awaiting_confirmation"

    request = requests[-1]
    assert request.import_type == "source_ramp"
    assert request.form_key == form
    assert request.snapshot_mode == "complete_form"
    assert request.identity_version == "ramp.identity.v2"
    assert request.import_mode == "snapshot"
    assert request.base_revision == 19
    assert request.idempotency_key.startswith("source_ramp-")
    assert builder_kwargs == [
        {
            "timeout_seconds": module.SOURCE_IMPORT_CONFIRM_TIMEOUT_SECONDS,
            "confirm_timeout_seconds": module.SOURCE_IMPORT_CONFIRM_TIMEOUT_SECONDS,
        }
    ]
    assert revision_client.calls == [{"source_kind": "source_rows", "source_key": "ramp"}]

    path.write_bytes(b"invalid headers")
    with pytest.raises(ValueError, match="identifying headers"):
        adapter.begin_import(source_key="ramp", file_path=str(path))
    assert len(requests) == 1 and len(revision_client.calls) == 1


@pytest.mark.parametrize("source_key", ["speed_lark", "payment_lark"])
def test_lark_adapter_uses_complete_source_import_budget(
    tmp_path, monkeypatch, source_key
) -> None:
    from costflow.services import business_api_source_imports as module

    path = tmp_path / f"{source_key}.xlsx"
    path.write_bytes(b"source")
    builder_kwargs = []

    monkeypatch.setattr(
        module,
        "build_raw_file_import_client_from_cloud",
        lambda _db, _cloud, **kwargs: (
            builder_kwargs.append(dict(kwargs)),
            object(),
        )[1],
    )
    monkeypatch.setattr(
        module,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _Client({}, revision=11),
    )
    cloud = type("Cloud", (), {"session_id": lambda self: "session-lark"})()

    module.BusinessApiFlowSourceImportAdapter(
        object(), cloud, org_id="org-cloud"
    ).begin_import(source_key=source_key, file_path=str(path))

    assert builder_kwargs == [
        {
            "timeout_seconds": module.LARK_SOURCE_IMPORT_TIMEOUT_SECONDS,
            "confirm_timeout_seconds": module.LARK_SOURCE_IMPORT_TIMEOUT_SECONDS,
        }
    ]


def test_source_adapter_reuses_unknown_preview_identity_until_terminal(
    tmp_path, monkeypatch
) -> None:
    from costflow.integrations import source_ingestion
    from costflow.services import business_api_source_imports as module
    from costflow.services import source_delta
    from costflow.services.raw_file_import_client import RawImportFailed

    path = tmp_path / "speed.xlsx"
    path.write_bytes(b"same-source-file")
    requests = []
    resume_flags = []

    class _RawClient:
        def _send_json(self, request, **_kwargs):
            requests.append(request)
            raise RawImportFailed("response lost", code="network_error", retryable=True)

    class _Worker(source_delta.SourceDeltaWorker):
        def __init__(self, client, request, *, source_key, resume_existing=False):
            super().__init__(client, request, source_key=source_key, resume_existing=resume_existing)
            resume_flags.append(resume_existing)

    monkeypatch.setattr(source_delta, "SourceDeltaWorker", _Worker)
    monkeypatch.setattr(source_ingestion, "transform_artifact_to_flow_rows",
                        lambda *_args: [{"record_key": "row-1", "amount": "10"}])
    monkeypatch.setattr(
        module,
        "build_raw_file_import_client_from_cloud",
        lambda _db, _cloud, **_kwargs: _RawClient(),
    )
    monkeypatch.setattr(
        module,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _Client({}, revision=7),
    )
    cloud = type("Cloud", (), {"session_id": lambda self: "session-1"})()
    adapter = module.BusinessApiFlowSourceImportAdapter(object(), cloud, org_id="org-1")

    first = adapter.begin_import(source_key="speed_lark", file_path=str(path))
    with pytest.raises(RawImportFailed, match="response lost"):
        first.preview()
    second = adapter.begin_import(source_key="speed_lark", file_path=str(path))

    assert resume_flags == [False, True]
    assert first._worker.request.idempotency_key == second._worker.request.idempotency_key


@pytest.mark.parametrize(
    "import_type",
    [
        "contract_ledger",
        "cost_code_dict",
        "off_process_cost",
        "project_area",
        "project_budget",
        "project_master",
        "vendor_master",
    ],
)
def test_business_adapter_reuses_unknown_preview_identity_until_terminal(
    tmp_path, monkeypatch, import_type: str
) -> None:
    from costflow.services import business_api_source_imports as module
    from costflow.services.raw_file_import_client import RawImportFailed

    path = tmp_path / f"{import_type}.xlsx"
    path.write_bytes(b"same-business-import")
    resume_flags = []
    transport_calls = []

    class _RawClient:
        def upload(self, _request, **_kwargs):
            transport_calls.append(("upload", _request.idempotency_key))
            raise RawImportFailed("response lost", code="network_error", retryable=True)

        def resume(self, _request, **_kwargs):
            transport_calls.append(("resume", _request.idempotency_key))
            raise RawImportFailed("response lost; result lookup unavailable",
                                  status=503, code="service_unavailable", retryable=True)

    class _Worker(module.RawFileImportWorker):
        def __init__(self, client, request, *, resume_existing=False):
            super().__init__(client, request, resume_existing=resume_existing)
            resume_flags.append(resume_existing)

    monkeypatch.setattr(module, "RawFileImportWorker", _Worker)
    monkeypatch.setattr(
        module,
        "build_raw_file_import_client_from_cloud",
        lambda _db, _cloud, **_kwargs: _RawClient(),
    )
    monkeypatch.setattr(
        module,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _Client({}, revision=11),
    )
    cloud = type("Cloud", (), {"session_id": lambda self: "session-business"})()
    adapter = module.BusinessApiFileImportAdapter(object(), cloud, org_id="org-1")

    first = adapter.begin_import(import_type=import_type, file_path=str(path))
    with pytest.raises(RawImportFailed, match="response lost"):
        first.preview()
    second = adapter.begin_import(import_type=import_type, file_path=str(path))

    assert resume_flags == [False, True]
    assert first._worker._request.idempotency_key == second._worker._request.idempotency_key
    assert first._worker._request.base_revision == second._worker._request.base_revision == 11
    expected = ["upload", "resume"] if import_type == "project_budget" else ["upload"]
    assert [kind for kind, _key in transport_calls] == expected
    assert {key for _kind, key in transport_calls} == {first._worker._request.idempotency_key}
