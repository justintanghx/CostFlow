from __future__ import annotations

import pytest


class _Client:
    def __init__(self, response: dict) -> None:
        self.response = response
        self.calls = []

    def is_available(self) -> bool:
        return True

    def import_file(self, **kwargs):
        self.calls.append(kwargs)
        return dict(self.response)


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
        lambda: (_ for _ in ()).throw(
            AssertionError("preview must not invalidate any cache")
        ),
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
        lambda: (_ for _ in ()).throw(
            AssertionError("preview must not invalidate adapter caches")
        ),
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
