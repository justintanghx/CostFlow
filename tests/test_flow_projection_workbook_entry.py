from __future__ import annotations

import hashlib
import json
import sqlite3
import time

from costflow.db import SettingsDAO
from costflow.services import business_api_read_models as read_models
from costflow.services.business_api_client import (
    BusinessApiUnavailable,
    ConditionalReadResult,
)
from costflow.services.i18n import t
from costflow.views.grid_columns import ViewMode


def _wait_until(qapp, predicate, timeout: float = 3) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    qapp.processEvents()
    return bool(predicate())


def _assert_explicit_unavailable_copy(window, *, diagnostics_id: str) -> None:
    actual = (window.lbl_excel_status.text(), window.lbl_excel_status.toolTip())
    source_read_diagnostics = t("error.message.with_diagnostics").format(
        message=t("workbook.source_read.unavailable"),
        diagnostics=t("error.detail.diagnostics_reference").format(diagnostics_id=diagnostics_id),
    )
    expected = {
        (
            t("ui.workbook.source_unavailable.status"),
            t("ui.workbook.source_unavailable.tooltip"),
        ),
        (t("ui.workbook.source_unavailable.status"), source_read_diagnostics),
        (
            t("ui.workbook.projection_unavailable.status"),
            t("ui.workbook.projection_unavailable.tooltip"),
        ),
    }
    assert actual in expected
    assert "offline" not in "\n".join(actual).casefold()


def _source_envelope(record_key: str = "source-r-1") -> dict:
    payload = {
        "schema_version": "source_transactions.v2",
        "rows": [
            {
                "source_key": "speed_lark",
                "record_key": record_key,
                "flow_type": "Speed Request",
                "request_no": "REQ-1",
                "source_row": 1,
            }
        ],
        "limit": 500,
        "has_more": False,
        "next_cursor": "",
        "source_keys": [],
        "projection_revision": "source:7",
        "aggregate_hash": "aggregate-hash-7",
    }
    payload["canonical_hash"] = hashlib.sha256(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return {
        "read_model": "source_transactions",
        "snapshot_version": "source:7",
        "content_hash": "aggregate-hash-7",
        "payload": payload,
    }


def _projection_envelope(record_key: str = "source-r-1") -> dict:
    return {
        "read_model": "flow_projection",
        "snapshot_version": "flow_projection:7",
        "generated_at": "2026-07-11T12:00:00+00:00",
        "scope": {"project_ids": ["P-1"], "limit": 200, "cursor": ""},
        "payload": {
            "schema_version": "flow_projection.v1",
            "output_revision": 7,
            "generated_at": "2026-07-11T12:00:00+00:00",
            "project_ids": ["P-1"],
            "details": [
                {
                    "recognized_project_id": "P-1",
                    "source_key": "speed_lark",
                    "record_key": record_key,
                    "row_id": "split-r-1",
                    "recognized_cost_code": "03-01",
                    "split_amount": "12.50",
                    "source_batch_id": "batch-7",
                    "output_revision": 7,
                }
            ],
            "rollups": [
                {
                    "recognized_project_id": "P-1",
                    "split_amount": "12.50",
                    "row_count": 1,
                    "output_revision": 7,
                }
            ],
            "total_count": 1,
            "has_more": False,
            "next_cursor": "",
            "canonical_hash": "page-hash-7",
        },
    }


class _LiveClient:
    def __init__(self) -> None:
        self.source_calls = 0
        self.projection_calls = 0

    def is_available(self) -> bool:
        return True

    def read_source_transactions(self, *, source_keys=(), limit=500, cursor=""):
        assert source_keys == ()
        assert limit == 500
        assert cursor == ""
        self.source_calls += 1
        return _source_envelope()

    def read_flow_projection_page(self, *, project_ids=(), limit=200, cursor="", etag=""):
        self.projection_calls += 1
        return ConditionalReadResult(_projection_envelope(), 200, '"projection-etag"', False)


class _OfflineClient:
    def is_available(self) -> bool:
        return False

    def read_model_conditional(self, *_args, **_kwargs):
        raise BusinessApiUnavailable("offline")


def _forbid_local_flow_runtime(monkeypatch) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("normal cloud refresh reached local flow runtime")

    monkeypatch.setattr("costflow.db.FlowTransactionDAO.all_rows", forbidden)
    monkeypatch.setattr("costflow.split_engine.SplitEngine", forbidden)
    monkeypatch.setattr("costflow.services.split_cache.SplitCacheService.try_hydrate", forbidden)
    monkeypatch.setattr("costflow.services.split_cache.SplitCacheService.store_all", forbidden)
    monkeypatch.setattr(
        "costflow.services.split_cache.SplitCacheService.update_for_records", forbidden
    )
    monkeypatch.setattr("costflow.services.sync_engine.SyncEngine.__init__", forbidden)


def test_workbook_cloud_entry_loads_projection_off_thread_and_repaints_authoritatively(
    main_window, monkeypatch, qapp
) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window._v2_view_mode = ViewMode.FLOW
    window._v2_filtered_ids = None
    client = _LiveClient()
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: client,
    )
    _forbid_local_flow_runtime(monkeypatch)
    heartbeat = []
    from PyQt6.QtCore import QTimer

    QTimer.singleShot(5, lambda: heartbeat.append(True))

    window.load_default_excel(startup=True)

    assert _wait_until(qapp, lambda: bool(heartbeat))
    assert _wait_until(
        qapp,
        lambda: getattr(window, "_business_api_flow_projection_state", "") == "api_live",
    )
    rows = window._v2_dyn_grid.grid_model().rows()
    assert [row.raw_cells["record_key"] for row in rows] == ["source-r-1"]
    assert rows[0].cells["recognized_cost_code"] == "03-01"
    assert rows[0].cells["split_amount"] == "12.50"
    assert rows[0].readonly_override
    assert window._costflow_split_engine is None
    assert window._costflow_split_cache is None
    assert window.lbl_excel_status.text() == t("workbook.projection.live").format(count=1)
    assert window.lbl_excel_status.toolTip() == t("workbook.projection.live_tooltip")
    assert client.projection_calls >= 1


def test_workbook_projection_stale_cache_is_hidden_and_never_local(
    main_window, monkeypatch, qapp
) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window._v2_view_mode = ViewMode.FLOW
    window._v2_filtered_ids = None
    cache = read_models.read_model_cache_for_desktop(window._costflow_db)
    source_key = read_models.source_transactions_cache_key_for_desktop(window._costflow_cloud)
    cache.put(source_key, _source_envelope(), etag='"source-old"')
    projection_key = read_models.flow_projection_cache_key_for_desktop(window._costflow_cloud)
    aggregate = read_models.combine_flow_projection_pages(
        [_projection_envelope("stale-r-1")], project_ids=(), page_size=200
    )
    cache.put(projection_key, aggregate, etag='"projection-old"')
    with sqlite3.connect(cache.path) as conn:
        conn.execute(
            "UPDATE read_cache SET validated_at=0 WHERE cache_key=?",
            (projection_key.digest,),
        )
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _OfflineClient(),
    )
    monkeypatch.setattr(
        "costflow.services.error_guard.record_error_diagnostic",
        lambda *_args, **_kwargs: "diag-source-stale",
    )
    _forbid_local_flow_runtime(monkeypatch)

    window.load_default_excel(startup=True)

    assert _wait_until(
        qapp,
        lambda: (
            getattr(window, "_business_api_flow_projection_state", "")
            == read_models.API_UNAVAILABLE_SOURCE
        ),
    )
    assert _wait_until(
        qapp,
        lambda: getattr(window, "_business_api_source_runtime_state", "") == "unavailable",
    )
    rows = window._v2_dyn_grid.grid_model().rows()
    assert rows == []
    assert window._business_api_source_read_only is True
    assert window._business_api_flow_projection_read_only is True
    _assert_explicit_unavailable_copy(
        window,
        diagnostics_id="diag-source-stale",
    )


def test_workbook_projection_unavailable_is_visible_and_grid_is_empty(
    main_window, monkeypatch, qapp
) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window._v2_view_mode = ViewMode.FLOW
    window._v2_filtered_ids = None
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _OfflineClient(),
    )
    monkeypatch.setattr(
        "costflow.services.error_guard.record_error_diagnostic",
        lambda *_args, **_kwargs: "diag-source-empty",
    )
    _forbid_local_flow_runtime(monkeypatch)

    window.load_default_excel(startup=True)

    assert _wait_until(
        qapp,
        lambda: (
            getattr(window, "_business_api_flow_projection_state", "")
            == read_models.API_UNAVAILABLE_SOURCE
        ),
    )
    assert _wait_until(
        qapp,
        lambda: getattr(window, "_business_api_source_runtime_state", "") == "unavailable",
    )
    assert window._v2_dyn_grid.grid_model().rows() == []
    assert window._business_api_source_read_only is True
    assert window._business_api_flow_projection_read_only is True
    _assert_explicit_unavailable_copy(
        window,
        diagnostics_id="diag-source-empty",
    )
