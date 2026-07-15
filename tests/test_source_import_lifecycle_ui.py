from __future__ import annotations

import threading

from costflow.services.raw_file_import_client import RawImportFailed


class _Lifecycle:
    def __init__(self, *, failure: Exception | None = None, failure_stage: str = "") -> None:
        self.failure = failure
        self.failure_stage = failure_stage
        self.calls: list[tuple[str, int]] = []

    def preview(self, *, progress=None):
        self.calls.append(("preview", threading.get_ident()))
        if progress is not None:
            progress(4, 4)
        if self.failure_stage == "preview" and self.failure is not None:
            raise self.failure
        return {
            "run_id": "run-1",
            "preview_token": "preview-1",
            "status": "awaiting_confirmation",
            "report": {"rows": 4, "rows_skipped": 1},
        }

    def confirm(self):
        self.calls.append(("confirm", threading.get_ident()))
        if self.failure_stage == "confirm" and self.failure is not None:
            raise self.failure
        return {"ok": True, "revision": 8}

    def cancel_preview(self):
        self.calls.append(("cancel", threading.get_ident()))
        return {"run_id": "run-1", "status": "cancelled"}

    def cancel(self) -> None:
        self.calls.append(("cancel_upload", threading.get_ident()))


class _Adapter:
    def __init__(self, lifecycle: _Lifecycle) -> None:
        self.lifecycle = lifecycle
        self.calls: list[tuple[str, str, str]] = []

    def begin_import(
        self,
        *,
        source_key: str,
        file_path: str,
        source_detail: str = "",
        import_mode: str = "incremental",
    ):
        self.calls.append((source_key, file_path, import_mode))
        return self.lifecycle


def _forbid_local_authority(monkeypatch) -> None:
    def explode(*_args, **_kwargs):
        raise AssertionError("manual raw import must not invoke local authority writes")

    monkeypatch.setattr("costflow.integrations.source_ingestion.ingest_source_artifact", explode)
    monkeypatch.setattr("costflow.db.FlowTransactionDAO", explode)
    monkeypatch.setattr("costflow.services.sync_engine.SyncEngine", explode)


def _select_file(monkeypatch, path) -> None:
    from PyQt6.QtWidgets import QFileDialog

    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        staticmethod(lambda *_args, **_kwargs: (str(path), "")),
    )


def _install_adapter(window, monkeypatch, adapter: _Adapter) -> None:
    monkeypatch.setattr(
        window,
        "_build_flow_source_import_adapter",
        lambda: (True, adapter, None),
    )


def test_manual_source_button_runs_preview_confirm_off_ui_thread_then_refreshes(
    loaded_window, qapp, tmp_path, monkeypatch
) -> None:
    from PyQt6.QtWidgets import QDialogButtonBox, QMessageBox, QPushButton

    from costflow.constants import (
        SOURCE_PAYMENT_LARK,
        SOURCE_RAMP,
        SOURCE_SPEED_LARK,
    )
    from costflow.views.startup_dialog import StartupDialog

    path = tmp_path / "speed.xlsx"
    path.write_bytes(b"xlsx")
    window = loaded_window
    lifecycle = _Lifecycle()
    adapter = _Adapter(lifecycle)
    ui_thread = threading.get_ident()
    prompts: list[tuple[int, str]] = []
    refreshes: list[tuple[str, int]] = []
    _select_file(monkeypatch, path)
    _install_adapter(window, monkeypatch, adapter)
    _forbid_local_authority(monkeypatch)

    def confirm_prompt(_parent, _title, text, *_args, **_kwargs):
        prompts.append((threading.get_ident(), text))
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", staticmethod(confirm_prompt))
    monkeypatch.setattr(
        window,
        "_v2_refresh_all_views",
        lambda: refreshes.append(("repaint", threading.get_ident())),
    )

    def authoritative_refresh(*, startup=False, **_kwargs):
        refreshes.append((f"load:{startup}", threading.get_ident()))
        window._v2_refresh_all_views()

    monkeypatch.setattr(window, "load_default_excel", authoritative_refresh)
    window._manual_import_done = False
    window._manual_import_refreshed = False

    dialog = StartupDialog(
        parent=window,
        cloud_enabled=False,
        on_import=window._import_source_artifact_manual,
    )
    button_box = dialog.findChild(QDialogButtonBox)
    dialog_buttons = set(button_box.buttons()) if button_box is not None else set()
    import_buttons = [
        button for button in dialog.findChildren(QPushButton) if button not in dialog_buttons
    ]
    assert len(import_buttons) == 3
    import_buttons[0].click()
    qapp.processEvents()

    assert adapter.calls == [(SOURCE_SPEED_LARK, str(path), "incremental")]
    assert [name for name, _thread in lifecycle.calls] == ["preview", "confirm"]
    assert all(thread_id != ui_thread for _name, thread_id in lifecycle.calls)
    assert prompts and prompts[0][0] == ui_thread
    assert "4" in prompts[0][1]
    assert "1" in prompts[0][1]
    assert refreshes == [("load:True", ui_thread), ("repaint", ui_thread)]
    assert window._manual_import_done is True
    assert window._manual_import_refreshed is True
    assert dialog.checks[SOURCE_SPEED_LARK].isChecked() is False

    lifecycle = _Lifecycle()
    ramp_adapter = _Adapter(lifecycle)
    _install_adapter(window, monkeypatch, ramp_adapter)
    monkeypatch.setattr(window, "_choose_ramp_import_mode", lambda: "snapshot")
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_args, **_kwargs: QMessageBox.StandardButton.Cancel),
    )
    monkeypatch.setattr(
        window,
        "load_default_excel",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("cancel must not refresh")),
    )
    window._manual_import_done = False
    window._manual_import_refreshed = False

    assert window._import_source_artifact_manual(SOURCE_RAMP) is False

    assert ramp_adapter.calls == [(SOURCE_RAMP, str(path), "snapshot")]
    assert [name for name, _thread in lifecycle.calls] == ["preview", "cancel"]
    assert all(thread_id != ui_thread for _name, thread_id in lifecycle.calls)
    assert window._manual_import_done is False
    assert window._manual_import_refreshed is False

    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _parent, _title, text, *_args, **_kwargs: warnings.append(text)),
    )
    monkeypatch.setattr(
        window,
        "load_default_excel",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("failed lifecycle must not refresh")
        ),
    )
    cases = [
        ("preview", "permission_denied", "diag-permission"),
        ("confirm", "import_conflict", "diag-stale"),
        ("preview", "network_error", "diag-network"),
    ]
    for stage, code, diagnostics_id in cases:
        error = RawImportFailed(
            "safe lifecycle failure",
            status=409 if stage == "confirm" else 403,
            code=code,
            operation_id=f"op-{code}",
            diagnostics_id=diagnostics_id,
        )
        lifecycle = _Lifecycle(failure=error, failure_stage=stage)
        _install_adapter(window, monkeypatch, _Adapter(lifecycle))
        window._manual_import_done = False
        window._manual_import_refreshed = False
        warnings.clear()

        assert window._import_source_artifact_manual(SOURCE_PAYMENT_LARK) is False

        assert warnings
        assert code in warnings[-1]
        assert diagnostics_id in warnings[-1]
        assert window._manual_import_done is False
        assert window._manual_import_refreshed is False


def test_flow_source_lifecycle_invalidates_caches_only_after_confirm(tmp_path, monkeypatch) -> None:
    from costflow.services.business_api_source_imports import (
        BusinessApiFlowSourceImportAdapter,
    )

    path = tmp_path / "speed.xlsx"
    path.write_bytes(b"xlsx")
    events: list[str] = []
    requests = []

    class FakeRawClient:
        def upload(self, request, **_kwargs):
            requests.append(request)
            events.append("preview")
            return {
                "run_id": "run-1",
                "preview_token": "token-1",
                "status": "awaiting_confirmation",
                "report": {"rows": 1},
            }

        def confirm(self, request, *, run_id, preview_token):
            assert request is requests[-1]
            assert (run_id, preview_token) == ("run-1", "token-1")
            events.append("confirm")
            return {"ok": True, "revision": 4}

        def cancel(self, request, *, run_id):
            assert request is requests[-1]
            events.append("cancel")
            return {"run_id": run_id, "status": "cancelled"}

    monkeypatch.setattr(
        "costflow.services.business_api_source_imports.build_raw_file_import_client_from_cloud",
        lambda _db, _cloud: FakeRawClient(),
    )
    monkeypatch.setattr(
        "costflow.services.business_api_source_imports.build_business_api_client_from_cloud",
        lambda _db, _cloud: type(
            "RevisionClient",
            (),
            {
                "is_available": lambda self: True,
                "source_revision": lambda self, **kwargs: 3,
            },
        )(),
    )
    monkeypatch.setattr(
        "costflow.services.business_api_read_models.invalidate_all_read_model_caches",
        lambda _db: events.append("invalidate_read_models"),
    )
    monkeypatch.setattr(
        "costflow.services.split_cache.invalidate_source_split_cache",
        lambda _db: events.append("invalidate_split"),
    )

    cloud = type("Cloud", (), {"session_id": lambda self: "session-1"})()
    adapter = BusinessApiFlowSourceImportAdapter(
        object(),
        cloud,
        org_id="org-cloud",
    )
    lifecycle = adapter.begin_import(
        source_key="speed_lark",
        file_path=str(path),
    )

    assert events == []
    assert lifecycle.preview()["status"] == "awaiting_confirmation"
    assert events == ["preview"]
    assert lifecycle.confirm() == {"ok": True, "revision": 4}
    assert events == [
        "preview",
        "confirm",
        "invalidate_read_models",
        "invalidate_split",
    ]
    request = requests[0]
    assert request.import_type == "source_speed_lark"
    assert request.org_id == "org-cloud"
    assert request.actor_session_id == "session-1"
    assert request.idempotency_key.startswith("source_speed_lark-")
    assert request.base_revision == 3


def test_flow_source_lifecycle_cancel_never_invalidates(tmp_path, monkeypatch) -> None:
    from costflow.services.business_api_source_imports import (
        BusinessApiFlowSourceImportAdapter,
    )

    path = tmp_path / "ramp.zip"
    path.write_bytes(b"zip")
    events: list[str] = []

    class FakeRawClient:
        def upload(self, _request, **_kwargs):
            events.append("preview")
            return {
                "run_id": "run-2",
                "preview_token": "token-2",
                "status": "awaiting_confirmation",
            }

        def cancel(self, _request, *, run_id):
            events.append("cancel")
            return {"run_id": run_id, "status": "cancelled"}

    monkeypatch.setattr(
        "costflow.services.business_api_source_imports.build_raw_file_import_client_from_cloud",
        lambda _db, _cloud: FakeRawClient(),
    )
    monkeypatch.setattr(
        "costflow.services.business_api_source_imports.build_business_api_client_from_cloud",
        lambda _db, _cloud: type(
            "RevisionClient",
            (),
            {
                "is_available": lambda self: True,
                "source_revision": lambda self, **kwargs: 2,
            },
        )(),
    )
    monkeypatch.setattr(
        "costflow.services.business_api_read_models.invalidate_all_read_model_caches",
        lambda _db: events.append("invalidated"),
    )
    monkeypatch.setattr(
        "costflow.services.split_cache.invalidate_source_split_cache",
        lambda _db: events.append("invalidated"),
    )

    cloud = type("Cloud", (), {"session_id": lambda self: "session-2"})()
    lifecycle = BusinessApiFlowSourceImportAdapter(object(), cloud).begin_import(
        source_key="ramp",
        file_path=str(path),
    )

    lifecycle.preview()
    assert lifecycle.cancel_preview() == {"run_id": "run-2", "status": "cancelled"}
    assert events == ["preview", "cancel"]


def test_httpx_raw_transport_streams_the_original_iterable(monkeypatch) -> None:
    from costflow.services.raw_file_import_client import HttpxRawImportTransport

    chunks = iter((b"ab", b"cd"))
    seen = {}

    class Response:
        status_code = 202
        content = b'{"ok":true}'

    class Client:
        def __init__(self, **kwargs):
            seen["client_kwargs"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def request(self, method, url, *, headers, content):
            seen.update(method=method, url=url, headers=headers, content=content)
            seen["body"] = list(content)
            return Response()

    fake_httpx = type("Httpx", (), {"Client": Client})
    monkeypatch.setitem(__import__("sys").modules, "httpx", fake_httpx)
    transport = HttpxRawImportTransport(verify="pinned-ca")

    assert transport("POST", "https://api/imports/files", {"X": "1"}, chunks, 7.5) == (
        202,
        b'{"ok":true}',
    )
    assert seen["content"] is chunks
    assert seen["body"] == [b"ab", b"cd"]
    assert seen["client_kwargs"] == {"verify": "pinned-ca", "timeout": 7.5}
