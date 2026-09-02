from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from types import MappingProxyType

import pytest

from costflow.db import SettingsDAO, open_db
from costflow.project_map import ProjectIndex, VendorIndex
from costflow.services import business_api_read_models as read_models
from costflow.services.business_api_client import BusinessApiUnavailable, ConditionalReadResult
from costflow.services.i18n import t
from costflow.services.project_views import CostSummaryFilter, PresentedRow, PresentedView
from costflow.views.grid_columns import ViewMode


def _canonical_hash(value) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _denied_permission_snapshot(*_args, user_id, project_uids, **_kwargs):
    from costflow.services.permission_contract import RULE_OVERRIDABLE_ACTIONS

    decisions = {
        (project_uid, action): read_models.EditBusinessPermissionResult(
            allowed=False,
            reason="api denied",
            source="api_live",
            snapshot_version="permission_self:test",
        )
        for project_uid in ("", *project_uids)
        for action in RULE_OVERRIDABLE_ACTIONS
    }
    return read_models.BusinessPermissionSnapshotReadResult(
        user_id=user_id,
        project_uids=project_uids,
        decisions=MappingProxyType(decisions),
        source="api_live",
        snapshot_versions=MappingProxyType(
            {project_uid: "permission_self:test" for project_uid in ("", *project_uids)}
        ),
    )


def _source_page(
    *,
    rows,
    cursor: str,
    has_more: bool,
    snapshot: str = "source:snap-1",
    source_keys=("speed_lark",),
    limit: int = 1,
):
    clean_source_keys = [str(key) for key in source_keys]
    payload = {
        "schema_version": "source_transactions.v2",
        "rows": list(rows),
        "limit": int(limit),
        "has_more": bool(has_more),
        "next_cursor": str(cursor),
        "source_keys": clean_source_keys,
        "projection_revision": snapshot,
        "aggregate_hash": _canonical_hash({"snapshot": snapshot, "source_keys": clean_source_keys}),
        "generated_at": "2026-07-13T00:00:00+00:00",
    }
    payload["canonical_hash"] = _canonical_hash(payload)
    return {
        "read_model": "source_transactions",
        "snapshot_version": snapshot,
        "generated_at": "2026-07-13T00:00:00+00:00",
        "payload": payload,
    }


def test_cloud_source_rows_keep_nonempty_flows_without_request_numbers() -> None:
    records = read_models._records_from_source_transaction_rows(
        [
            {
                "source_key": "payment_lark",
                "record_key": "payment_lark:fingerprint:blank-request",
                "flow_type": "Payment - Project Expense (Soft Cost)",
                "request_no": "",
                "status": "Recalled",
                "desc_project": "Unknown Project",
                "payee": "Unknown Vendor",
                "amount": "25.00",
                "source_row": 9,
            }
        ]
    )

    assert len(records) == 1
    assert records[0].record_key == "payment_lark:fingerprint:blank-request"
    assert records[0].get("request_no") == ""
    assert records[0].get("status") == "Recalled"


def _source_page_with_aggregate(page: dict, aggregate_hash: str) -> dict:
    payload = dict(page["payload"])
    payload.pop("canonical_hash", None)
    payload["aggregate_hash"] = aggregate_hash
    payload["canonical_hash"] = _canonical_hash(payload)
    return {**page, "payload": payload}


def _complete_source_envelope(
    rows,
    *,
    snapshot: str,
    source_keys=(),
    limit: int = 500,
) -> dict:
    scope = {
        "source_keys": tuple(source_keys),
        "page_size": int(limit),
        "cursor": "",
    }
    page = _source_page(
        rows=rows,
        cursor="",
        has_more=False,
        snapshot=snapshot,
        source_keys=source_keys,
        limit=limit,
    )
    return read_models._source_transactions_envelope_from_pages(
        [page],
        rows=list(rows),
        scope=scope,
        aggregate_hash=str(page["payload"]["aggregate_hash"]),
    )


class _FakeClient:
    def __init__(
        self,
        *,
        projects=None,
        vendors=None,
        project_info=None,
        cost_summary=None,
        off_process_costs=None,
        source_transactions_pages=None,
        available: bool = True,
    ) -> None:
        self._projects = projects or {}
        self._vendors = vendors or {}
        self._project_info = project_info or {}
        self._cost_summary = cost_summary or {}
        self._off_process_costs = off_process_costs or {}
        self._source_transactions_pages = list(source_transactions_pages or [])
        self.source_transaction_calls: list[dict[str, object]] = []
        self._available = available

    def is_available(self) -> bool:
        return self._available

    def read_projects(self):
        return self._projects

    def read_vendors(self):
        return self._vendors

    def read_project_info(self):
        return self._project_info

    def read_cost_summary(self, **_kwargs):
        return self._cost_summary

    def read_off_process_costs(self):
        return self._off_process_costs

    def read_source_transactions(self, **kwargs):
        self.source_transaction_calls.append(dict(kwargs))
        if self._source_transactions_pages:
            envelope = self._source_transactions_pages.pop(0)
            payload = dict(envelope.get("payload") or {})
            if payload.get("has_more") is True and not payload.get("next_cursor"):
                payload["next_cursor"] = f"test-cursor-{len(self.source_transaction_calls)}"
            if not payload.get("canonical_hash"):
                payload["canonical_hash"] = _canonical_hash(payload)
            return {**envelope, "payload": payload}
        payload = {
            "schema_version": "source_transactions.v2",
            "rows": [],
            "limit": kwargs.get("limit", 500),
            "has_more": False,
            "next_cursor": "",
            "source_keys": list(kwargs.get("source_keys", ())),
            "projection_revision": "source_transactions:empty",
            "aggregate_hash": _canonical_hash(
                {
                    "snapshot": "source_transactions:empty",
                    "source_keys": list(kwargs.get("source_keys", ())),
                }
            ),
            "generated_at": "2026-07-13T00:00:00+00:00",
        }
        payload["canonical_hash"] = _canonical_hash(payload)
        return {
            "read_model": "source_transactions",
            "snapshot_version": "source_transactions:empty",
            "payload": payload,
        }

    def read_model_conditional(self, path, *, params=None, etag=""):
        assert path == "/read-models/source-transactions"
        if not self._available:
            raise BusinessApiUnavailable("test API unavailable")
        envelope = self.read_source_transactions(
            **{key: value for key, value in (params or []) if key in {"limit", "offset"}}
        )
        return ConditionalReadResult(
            envelope,
            200,
            str(envelope.get("etag") or "test-etag"),
            False,
        )


def _open_test_db(tmp_path: Path):
    return open_db(str(tmp_path / "costflow-test.db"))


def _wait_until(qapp, predicate, timeout: float = 2) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    qapp.processEvents()
    return bool(predicate())


def test_invalidate_all_read_model_caches_clears_scoped_envelopes(tmp_path) -> None:
    db = _open_test_db(tmp_path)
    cost_summary_scope = {
        "user_id": "tester",
        "project_ids": ["P-1"],
        "project_types": [],
        "cost_owners": [],
        "include_unconfirmed": False,
        "cached_only": False,
    }
    permission_scope = {
        "user_id": "tester",
        "project_uid": "P-1",
    }
    read_models.cache_read_model_envelope(
        db,
        "projects",
        {"read_model": "projects", "payload": []},
    )
    read_models.cache_read_model_envelope(
        db,
        "cost_summary",
        {
            "read_model": "cost_summary",
            "scope": cost_summary_scope,
            "payload": {"view_key": "cost_summary", "rows": []},
        },
        scope=cost_summary_scope,
    )
    read_models.cache_read_model_envelope(
        db,
        "permissions_self",
        {
            "read_model": "permissions_self",
            "scope": permission_scope,
            "payload": {"actions": {}},
        },
        scope=permission_scope,
    )

    read_models.invalidate_all_read_model_caches(db)

    assert read_models.load_cached_read_model_envelope(db, "projects") is None
    assert (
        read_models.load_cached_read_model_envelope(
            db,
            "cost_summary",
            scope=cost_summary_scope,
        )
        is None
    )
    assert (
        read_models.load_cached_read_model_envelope(
            db,
            "permissions_self",
            scope=permission_scope,
        )
        is None
    )


def test_load_master_indexes_for_desktop_prefers_live_api_and_caches(tmp_path, monkeypatch) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    client = _FakeClient(
        projects={
            "read_model": "projects",
            "snapshot_version": "projects:snap-live",
            "payload": [
                {
                    "project_uid": "P-API-1",
                    "project_number": "P-001",
                    "project_name": "Project Via API",
                    "explicit_parent_uid": "",
                }
            ],
        },
        vendors={
            "read_model": "vendors",
            "snapshot_version": "vendors:snap-live",
            "payload": [
                {
                    "vendor_uid": "V-API-1",
                    "vendor_number": "V-001",
                    "vendor_name": "Vendor Via API",
                }
            ],
        },
    )
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: client,
    )

    result = read_models.load_master_indexes_for_desktop(db, object())

    assert result.source == "api_live"
    assert result.snapshot_versions == {
        "projects": "projects:snap-live",
        "vendors": "vendors:snap-live",
    }
    assert [project.display for project in result.projects.all] == ["P-001  Project Via API"]
    assert [vendor.display for vendor in result.vendors.all] == ["V-001  Vendor Via API"]
    assert read_models.load_cached_read_model_envelope(db, "projects") is not None
    assert read_models.load_cached_read_model_envelope(db, "vendors") is not None
    assert SettingsDAO(db).get("business_api.read_model_cache.projects") is None


def test_load_master_indexes_for_desktop_hides_unvalidated_cached_api_envelopes(
    tmp_path, monkeypatch
) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    read_models.cache_read_model_envelope(
        db,
        "projects",
        {
            "read_model": "projects",
            "snapshot_version": "projects:snap-cache",
            "payload": [
                {
                    "project_uid": "P-CACHE-1",
                    "project_number": "P-CACHED",
                    "project_name": "Cached Project",
                    "explicit_parent_uid": "",
                }
            ],
        },
    )
    read_models.cache_read_model_envelope(
        db,
        "vendors",
        {
            "read_model": "vendors",
            "snapshot_version": "vendors:snap-cache",
            "payload": [
                {
                    "vendor_uid": "V-CACHE-1",
                    "vendor_number": "V-CACHED",
                    "vendor_name": "Cached Vendor",
                }
            ],
        },
    )
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _FakeClient(available=False),
    )

    result = read_models.load_master_indexes_for_desktop(
        db,
        object(),
        fallback_projects=ProjectIndex([]),
        fallback_vendors=VendorIndex([]),
    )

    assert result.source == read_models.API_UNAVAILABLE_SOURCE
    assert result.snapshot_versions == {}
    assert result.projects.all == []
    assert result.vendors.all == []


def test_business_api_read_models_fail_closed_without_local_master_fallback(
    tmp_path, monkeypatch
) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK, "0")
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _FakeClient(available=False),
    )

    result = read_models.load_master_indexes_for_desktop(
        db,
        object(),
        fallback_projects=ProjectIndex([]),
        fallback_vendors=VendorIndex([]),
    )

    assert result.source == read_models.API_UNAVAILABLE_SOURCE
    assert list(result.projects.all) == []
    assert list(result.vendors.all) == []


def test_business_api_presented_views_fail_closed_without_local_fallback(
    tmp_path, monkeypatch
) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK, "0")
    local_view = PresentedView(
        view_key="project_info",
        rows=(
            PresentedRow(
                row_key="LOCAL-1",
                section="confirmed",
                values={"project_name": "Local Project Must Not Render"},
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _FakeClient(available=False),
    )

    project_info = read_models.load_project_info_view_for_desktop(
        db,
        object(),
        fallback_view=local_view,
    )
    cost_summary = read_models.load_cost_summary_view_for_desktop(
        db,
        object(),
        fallback_view=local_view,
    )

    assert project_info.source == read_models.API_UNAVAILABLE_SOURCE
    assert project_info.view is not None
    assert project_info.view.rows == ()
    assert cost_summary.source == read_models.API_UNAVAILABLE_SOURCE
    assert cost_summary.view is not None
    assert cost_summary.view.rows == ()


def test_business_api_permission_and_auxiliary_reads_fail_closed_without_local_fallback(
    tmp_path, monkeypatch
) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK, "0")
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _FakeClient(available=False),
    )

    permission = read_models.load_edit_business_permission_for_desktop(
        db,
        object(),
        user_id="test",
        project_uid="P-1",
    )
    off_process = read_models.load_off_process_costs_for_desktop(db, object())

    assert permission.source == read_models.API_UNAVAILABLE_SOURCE
    assert permission.allowed is False
    assert off_process.source == read_models.API_UNAVAILABLE_SOURCE
    assert off_process.rows == []


def test_load_project_info_view_for_desktop_uses_live_then_cached_api(
    tmp_path, monkeypatch
) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    client = _FakeClient(
        project_info={
            "read_model": "project_info",
            "snapshot_version": "project_info:snap-live",
            "payload": {
                "view_key": "project_info",
                "rows": [
                    {
                        "row_key": "PINFO-1",
                        "section": "confirmed",
                        "values": {
                            "project_id": "PINFO-1",
                            "project_number": "API-PINFO",
                            "project_name": "Project Info From API",
                            "project_type": "Spec Home",
                        },
                        "lineage": {},
                    }
                ],
                "hidden_columns": [],
                "custom_columns": [],
            },
        }
    )
    monkeypatch.setattr(
        read_models, "build_business_api_client_from_cloud", lambda db, cloud: client
    )

    live = read_models.load_project_info_view_for_desktop(db, object())

    assert live.source == "api_live"
    assert live.snapshot_version == "project_info:snap-live"
    assert live.view is not None
    assert live.view.rows[0].values["project_name"] == "Project Info From API"

    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _FakeClient(available=False),
    )
    unavailable = read_models.load_project_info_view_for_desktop(db, object())
    assert unavailable.source == read_models.API_UNAVAILABLE_SOURCE
    assert unavailable.view is not None
    assert unavailable.view.rows == ()


def test_load_cost_summary_view_for_desktop_hides_unvalidated_scoped_cache(
    tmp_path, monkeypatch
) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    filters = CostSummaryFilter(project_ids=frozenset({"CS-1"}))
    client = _FakeClient(
        cost_summary={
            "read_model": "cost_summary",
            "snapshot_version": "cost_summary:snap-live",
            "scope": {
                "user_id": "tester",
                "project_ids": ["CS-1"],
                "project_types": [],
                "cost_owners": [],
                "include_unconfirmed": False,
                "cached_only": False,
            },
            "payload": {
                "view_key": "cost_summary",
                "rows": [
                    {
                        "row_key": "CS-1",
                        "section": "confirmed",
                        "values": {
                            "summary_project_id": "CS-1",
                            "summary_project_name": "Cost Summary From API",
                            "summary_incurred_cost": 321.0,
                        },
                        "lineage": {},
                    }
                ],
                "hidden_columns": [],
                "custom_columns": [],
            },
        }
    )
    monkeypatch.setattr(
        read_models, "build_business_api_client_from_cloud", lambda db, cloud: client
    )

    live = read_models.load_cost_summary_view_for_desktop(
        db,
        object(),
        filters=filters,
        user_id="tester",
        include_unconfirmed=False,
    )

    assert live.source == "api_live"
    assert live.view is not None
    assert live.view.rows[0].values["summary_project_name"] == "Cost Summary From API"

    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _FakeClient(available=False),
    )
    unavailable = read_models.load_cost_summary_view_for_desktop(
        db,
        object(),
        filters=filters,
        user_id="tester",
        include_unconfirmed=False,
    )
    assert unavailable.source == read_models.API_UNAVAILABLE_SOURCE
    assert unavailable.view is not None
    assert unavailable.view.rows == ()


def test_load_edit_business_permission_for_desktop_fails_closed_when_offline(
    tmp_path, monkeypatch
) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    client = _FakeClient(
        available=True,
    )
    client.read_self_permissions = lambda project_uid="": {
        "read_model": "permissions_self",
        "snapshot_version": "permissions:snap-live",
        "scope": {
            "user_id": "tester",
            "project_uid": project_uid,
        },
        "payload": {
            "user_id": "tester",
            "actions": {
                "edit_business": {
                    "allowed": False,
                    "reason": "api denied",
                }
            },
        },
    }
    monkeypatch.setattr(
        read_models, "build_business_api_client_from_cloud", lambda db, cloud: client
    )

    live = read_models.load_edit_business_permission_for_desktop(
        db,
        object(),
        user_id="tester",
        project_uid="P-1",
    )

    assert live.source == "api_live"
    assert not live.allowed
    assert live.reason == "api denied"

    offline = _FakeClient(available=False)
    offline.read_self_permissions = client.read_self_permissions
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: offline,
    )
    unavailable = read_models.load_edit_business_permission_for_desktop(
        db,
        object(),
        user_id="tester",
        project_uid="P-1",
    )
    assert unavailable.source == read_models.API_UNAVAILABLE_SOURCE
    assert not unavailable.allowed
    assert unavailable.reason == "business API permission read is unavailable"


def test_permission_snapshot_loader_validates_complete_user_scope_and_revision(
    tmp_path,
    monkeypatch,
) -> None:
    from costflow.services.permission_contract import RULE_OVERRIDABLE_ACTIONS

    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "0")
    calls = []

    class _PermissionClient:
        def is_available(self):
            return True

        def read_self_permissions(self, *, project_uid=""):
            calls.append(project_uid)
            scope = {"project_uid": project_uid}
            payload = {
                "user_id": "permission-user",
                "project_uid": project_uid,
                "actions": {
                    action: {"allowed": action != "edit_mapping", "reason": "server"}
                    for action in RULE_OVERRIDABLE_ACTIONS
                },
            }
            canonical = {
                "read_model": "permission_self",
                "scope": scope,
                "payload": payload,
            }
            version = (
                "permission_self:"
                + hashlib.sha256(
                    json.dumps(
                        canonical,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()[:16]
            )
            return {
                **canonical,
                "snapshot_version": version,
            }

    client = _PermissionClient()
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: client,
    )

    result = read_models.load_business_permission_snapshot_for_desktop(
        db,
        object(),
        user_id="permission-user",
        project_uids=("P-2", "P-1", "P-1"),
    )

    assert result.source == "api_live"
    assert result.project_uids == ("P-1", "P-2")
    assert calls == ["", "P-1", "P-2"]
    assert result.decisions[("P-1", "edit_mapping")].allowed is False
    assert result.decisions[("P-2", "edit_business_data")].allowed is True

    original = client.read_self_permissions

    def _tampered(*, project_uid=""):
        envelope = original(project_uid=project_uid)
        envelope["snapshot_version"] = "permission_self:tampered"
        return envelope

    client.read_self_permissions = _tampered
    tampered = read_models.load_business_permission_snapshot_for_desktop(
        db,
        object(),
        user_id="permission-user",
        project_uids=("P-1",),
    )
    assert tampered.source == read_models.API_UNAVAILABLE_SOURCE
    assert dict(tampered.decisions) == {}
    assert "revision hash" in tampered.diagnostic


def test_load_off_process_costs_for_desktop_hides_unvalidated_cached_api(
    tmp_path, monkeypatch
) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    client = _FakeClient(
        off_process_costs={
            "read_model": "off_process_costs",
            "snapshot_version": "off_process_costs:snap-live",
            "payload": {
                "rows": [
                    {
                        "id": "opc-1",
                        "project_id": "project-1",
                        "project_name": "Alpha",
                        "cost_code": "06-11-0010",
                        "include_in_dynamic": "是",
                    }
                ]
            },
        }
    )
    monkeypatch.setattr(
        read_models, "build_business_api_client_from_cloud", lambda db, cloud: client
    )

    live = read_models.load_off_process_costs_for_desktop(db, object())

    assert live.source == "api_live"
    assert live.snapshot_version == "off_process_costs:snap-live"
    assert live.rows[0]["id"] == "opc-1"

    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _FakeClient(available=False),
    )
    unavailable = read_models.load_off_process_costs_for_desktop(db, object())

    assert unavailable.source == read_models.API_UNAVAILABLE_SOURCE
    assert unavailable.rows == []


def test_load_source_transactions_for_desktop_reads_paginated_api_without_flow_dao(
    tmp_path, monkeypatch
) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    client = _FakeClient(
        source_transactions_pages=[
            _source_page(
                rows=[
                    {
                        "source_key": "speed_lark",
                        "record_key": "speed-1",
                        "flow_type": "Speed Request",
                        "request_no": "REQ-1",
                        "desc_project": "Alpha",
                        "desc_reason": "Frame",
                        "desc_details": "Wall",
                        "desc_cost_code": "06-11-0010",
                        "payer": "Owner",
                        "payee": "Vendor A",
                        "amount": "10.0",
                        "source_row": 1,
                    }
                ],
                cursor="cursor-1",
                has_more=True,
                snapshot="source_transactions:snap-live",
            ),
            _source_page(
                rows=[
                    {
                        "source_key": "speed_lark",
                        "record_key": "speed-2",
                        "flow_type": "Payment Lark",
                        "request_no": "REQ-2",
                        "desc_project": "Alpha",
                        "desc_reason": "Paint",
                        "desc_details": "Interior",
                        "desc_cost_code": "09-91-0010",
                        "payer": "Owner",
                        "payee": "Vendor B",
                        "amount": "20.0",
                        "source_row": 2,
                    }
                ],
                cursor="",
                has_more=False,
                snapshot="source_transactions:snap-live",
            ),
        ]
    )
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: client,
    )

    def fail_all_rows(self):
        raise AssertionError("cloud source loader must not read FlowTransactionDAO")

    monkeypatch.setattr("costflow.db.FlowTransactionDAO.all_rows", fail_all_rows)

    result = read_models.load_source_transactions_for_desktop(
        db,
        object(),
        source_keys=("speed_lark",),
        page_size=1,
    )

    assert result.source == "api_live"
    assert result.snapshot_version == "source_transactions:snap-live"
    assert result.content_hash == _canonical_hash(
        {
            "snapshot": "source_transactions:snap-live",
            "source_keys": ["speed_lark"],
        }
    )
    assert [record.record_key for record in result.records] == ["speed-1", "speed-2"]
    assert result.records[0].get("sw_cost_code") == "06-11-0010"
    assert client.source_transaction_calls == [
        {"source_keys": ("speed_lark",), "limit": 1},
        {"source_keys": ("speed_lark",), "limit": 1, "cursor": "cursor-1"},
    ]


def test_source_transaction_cursor_loader_publishes_all_rows_beyond_first_500(
    tmp_path, monkeypatch
) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    rows = [
        {
            "source_key": "speed_lark",
            "record_key": f"speed-{index:03d}",
            "request_no": f"REQ-{index:03d}",
            "source_row": index + 1,
        }
        for index in range(501)
    ]
    client = _FakeClient(
        source_transactions_pages=[
            _source_page(
                rows=rows[:500],
                cursor="cursor-after-500",
                has_more=True,
                snapshot="source_transactions:snap-501",
                limit=500,
            ),
            _source_page(
                rows=rows[500:],
                cursor="",
                has_more=False,
                snapshot="source_transactions:snap-501",
                limit=500,
            ),
        ]
    )
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: client,
    )

    result = read_models.load_source_transactions_for_desktop(
        db,
        object(),
        source_keys=("speed_lark",),
        page_size=500,
    )

    assert result.source == "api_live"
    assert len(result.records) == 501
    assert result.records[-1].record_key == "speed-500"
    assert client.source_transaction_calls == [
        {"source_keys": ("speed_lark",), "limit": 500},
        {
            "source_keys": ("speed_lark",),
            "limit": 500,
            "cursor": "cursor-after-500",
        },
    ]


@pytest.mark.parametrize(
    ("second_page", "message"),
    [
        (
            _source_page(
                rows=[{"record_key": "second", "request_no": "REQ-2"}],
                cursor="",
                has_more=False,
                snapshot="source:snap-2",
            ),
            "revision changed",
        ),
        (
            {
                **_source_page(
                    rows=[{"record_key": "second", "request_no": "REQ-2"}],
                    cursor="",
                    has_more=False,
                ),
                "payload": {
                    **_source_page(
                        rows=[{"record_key": "second", "request_no": "REQ-2"}],
                        cursor="",
                        has_more=False,
                    )["payload"],
                    "canonical_hash": "0" * 64,
                },
            },
            "canonical hash",
        ),
        (
            _source_page_with_aggregate(
                _source_page(
                    rows=[{"record_key": "second", "request_no": "REQ-2"}],
                    cursor="",
                    has_more=False,
                ),
                "f" * 64,
            ),
            "aggregate hash changed",
        ),
    ],
)
def test_source_transactions_rejects_mixed_revision_or_hash_without_partial_publish(
    tmp_path, monkeypatch, second_page, message
) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    client = _FakeClient(
        source_transactions_pages=[
            _source_page(
                rows=[{"record_key": "first", "request_no": "REQ-1"}],
                cursor="cursor-1",
                has_more=True,
            ),
            second_page,
        ]
    )
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: client,
    )

    result = read_models.load_source_transactions_for_desktop(
        db,
        object(),
        source_keys=("speed_lark",),
        page_size=1,
    )

    assert result.source == read_models.API_UNAVAILABLE_SOURCE
    assert result.records == []
    assert message in result.diagnostic


@pytest.mark.parametrize(
    ("has_more", "next_cursor", "message"),
    [
        (False, "unexpected-terminal-cursor", "terminal cursor"),
        ("false", "", "has_more flag"),
    ],
)
def test_source_transactions_rejects_invalid_keyset_terminal_contract(
    tmp_path,
    monkeypatch,
    has_more,
    next_cursor,
    message,
) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    page = _source_page(
        rows=[{"record_key": "first", "request_no": "REQ-1"}],
        cursor="",
        has_more=False,
        limit=500,
    )
    payload = dict(page["payload"])
    payload["has_more"] = has_more
    payload["next_cursor"] = next_cursor
    payload.pop("canonical_hash", None)
    payload["canonical_hash"] = _canonical_hash(payload)
    client = _FakeClient(source_transactions_pages=[{**page, "payload": payload}])
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: client,
    )

    result = read_models.load_source_transactions_for_desktop(
        db,
        object(),
        source_keys=("speed_lark",),
        page_size=500,
    )

    assert result.source == read_models.API_UNAVAILABLE_SOURCE
    assert result.records == []
    assert message in result.diagnostic


def test_load_source_transactions_for_desktop_hides_unverified_cache_without_local_fallback(
    tmp_path, monkeypatch
) -> None:
    db = _open_test_db(tmp_path)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    scope = {"source_keys": ("speed_lark",), "page_size": 1, "cursor": ""}
    cached_rows = [
        {
            "source_key": "speed_lark",
            "record_key": "speed-cache-1",
            "flow_type": "Speed Request",
            "request_no": "REQ-CACHE",
            "desc_cost_code": "01-01-0001",
            "source_row": 1,
        }
    ]
    cached_page = _source_page(
        rows=cached_rows,
        cursor="",
        has_more=False,
        snapshot="source_transactions:snap-cache",
    )
    cached_envelope = read_models._source_transactions_envelope_from_pages(
        [cached_page],
        rows=cached_rows,
        scope=scope,
        aggregate_hash=str(cached_page["payload"]["aggregate_hash"]),
    )
    read_models.cache_read_model_envelope(
        db,
        "source_transactions",
        cached_envelope,
        scope=scope,
    )
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _FakeClient(available=False),
    )
    monkeypatch.setattr(
        "costflow.db.FlowTransactionDAO.all_rows",
        lambda self: (_ for _ in ()).throw(
            AssertionError("cached cloud source loader must not read FlowTransactionDAO")
        ),
    )

    result = read_models.load_source_transactions_for_desktop(
        db,
        object(),
        source_keys=("speed_lark",),
        page_size=1,
    )

    assert result.source == read_models.API_UNAVAILABLE_SOURCE
    assert result.snapshot_version == ""
    assert result.records == []


def test_flow_view_hides_previous_projection_until_online_validation(
    main_window, monkeypatch
) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window._v2_view_mode = ViewMode.FLOW
    window._business_api_flow_projection_state = "api_cache"
    window._business_api_flow_projection_result = object()
    window._business_api_flow_projection_read_only = False
    calls: list[str] = []
    monkeypatch.setattr(window, "_v2_refresh_grid", lambda: calls.append("hide"))
    monkeypatch.setattr(
        window,
        "_start_business_api_flow_projection_refresh",
        lambda: calls.append("validate"),
    )

    assert window._load_business_api_flow_projection_snapshot() is True

    assert window._business_api_flow_projection_state == "loading"
    assert window._business_api_flow_projection_result is None
    assert window._business_api_flow_projection_read_only is True
    assert calls == ["hide", "validate"]


def test_load_default_excel_uses_cloud_source_transactions_without_flow_dao(
    main_window, monkeypatch, qapp
) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window._costflow_split_cache = None
    client = _FakeClient(
        projects={
            "read_model": "projects",
            "snapshot_version": "projects:snap-live",
            "payload": [
                {
                    "project_uid": "P-API-1",
                    "project_number": "P-001",
                    "project_name": "Project Via API",
                }
            ],
        },
        vendors={
            "read_model": "vendors",
            "snapshot_version": "vendors:snap-live",
            "payload": [
                {
                    "vendor_uid": "V-API-1",
                    "vendor_number": "V-001",
                    "vendor_name": "Vendor Via API",
                }
            ],
        },
        source_transactions_pages=[
            _source_page(
                rows=[
                    {
                        "source_key": "speed_lark",
                        "record_key": "speed-live-1",
                        "flow_type": "Speed Request",
                        "request_no": "REQ-LIVE",
                        "desc_project": "Project Via API",
                        "desc_reason": "Frame",
                        "desc_details": "Wall",
                        "desc_cost_code": "06-11-0010",
                        "payer": "Owner",
                        "payee": "Vendor Via API",
                        "amount": "10.0",
                        "source_row": 1,
                    }
                ],
                cursor="",
                has_more=False,
                snapshot="source_transactions:snap-live",
                source_keys=(),
                limit=500,
            )
        ],
    )
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: client,
    )
    monkeypatch.setattr(
        "costflow.db.FlowTransactionDAO.all_rows",
        lambda self: (_ for _ in ()).throw(
            AssertionError("load_default_excel must not read local flow_transactions")
        ),
    )

    window.load_default_excel(startup=True)

    assert _wait_until(qapp, lambda: bool(window._costflow_records), timeout=20.0)

    assert [record.record_key for record in window._costflow_records] == ["speed-live-1"]
    assert window.excel_path == "business-api://source-transactions"
    assert window.all_records[0]["record_key"] == "speed-live-1"
    assert client.source_transaction_calls == [{"source_keys": (), "limit": 500}]


def test_load_default_excel_hides_persisted_cache_when_online_validation_fails(
    main_window, monkeypatch, qapp
) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window._costflow_split_cache = None
    scope = {"source_keys": (), "page_size": 500, "cursor": ""}
    read_models.cache_read_model_envelope(
        window._costflow_db,
        "source_transactions",
        _complete_source_envelope(
            [
                {
                    "source_key": "speed_lark",
                    "record_key": "speed-cache-window-1",
                    "flow_type": "Speed Request",
                    "request_no": "REQ-CACHE",
                    "desc_cost_code": "01-01-0001",
                    "source_row": 1,
                }
            ],
            snapshot="source_transactions:snap-cache",
        ),
        scope=scope,
    )
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _FakeClient(available=False),
    )
    monkeypatch.setattr(
        "costflow.db.FlowTransactionDAO.all_rows",
        lambda self: (_ for _ in ()).throw(
            AssertionError("cached startup must not read local flow authority")
        ),
    )
    monkeypatch.setattr(
        "costflow.loader.load_flow_transactions",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("cached startup must not call load_flow_transactions")
        ),
    )

    window.load_default_excel(startup=True)

    assert _wait_until(
        qapp,
        lambda: window._business_api_source_runtime_state == "unavailable",
    )

    assert window._costflow_records == []
    assert window.all_records == []
    assert window._business_api_source_read_only is True
    assert window.lbl_excel_status.text() == t("ui.workbook.source_unavailable.status")


def test_workbook_hides_unvalidated_cache_then_atomically_publishes_background_recovery(
    main_window, monkeypatch, qapp
) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window._costflow_split_cache = None
    old_envelope = _complete_source_envelope(
        [
            {
                "source_key": "speed_lark",
                "record_key": "stale-record",
                "flow_type": "Speed Request",
                "request_no": "STALE-1",
                "source_row": 1,
            }
        ],
        snapshot="source:old",
    )
    cache = read_models.read_model_cache_for_desktop(window._costflow_db)
    key = read_models.source_transactions_cache_key_for_desktop(window._costflow_cloud)
    cache.put(key, old_envelope)
    with sqlite3.connect(cache.path) as conn:
        conn.execute("UPDATE read_cache SET validated_at=0")
    started = threading.Event()
    release = threading.Event()

    class _SlowClient(_FakeClient):
        def read_source_transactions(self, **kwargs):
            started.set()
            release.wait(1)
            return _source_page(
                rows=[
                    {
                        "source_key": "speed_lark",
                        "record_key": "fresh-record",
                        "flow_type": "Speed Request",
                        "request_no": "FRESH-1",
                        "source_row": 1,
                    }
                ],
                cursor="",
                has_more=False,
                snapshot="source:new",
                source_keys=tuple(kwargs.get("source_keys") or ()),
                limit=int(kwargs.get("limit") or 500),
            )

    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _SlowClient(),
    )
    monkeypatch.setattr(
        "costflow.db.FlowTransactionDAO.all_rows",
        lambda self: (_ for _ in ()).throw(AssertionError("controller must not read local flow")),
    )
    heartbeat = []
    from PyQt6.QtCore import QTimer

    QTimer.singleShot(10, lambda: heartbeat.append(True))
    window.load_default_excel(startup=True)

    assert list(window._costflow_records) == []
    assert window._business_api_source_runtime_state == "validation_pending"
    assert window._business_api_source_read_only is True
    assert list(window._v2_dyn_grid.grid_model().rows()) == []
    assert window.lbl_excel_status.text() == t("status.cloud.validating_cache")
    assert _wait_until(qapp, started.is_set)
    assert _wait_until(qapp, lambda: bool(heartbeat))
    release.set()
    assert _wait_until(
        qapp,
        lambda: [record.record_key for record in window._costflow_records] == ["fresh-record"],
    )
    assert window._business_api_source_runtime_state == "api_live"
    assert window._business_api_source_read_only is False


def test_workbook_discards_old_background_source_generation(main_window, monkeypatch, qapp) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window._costflow_split_cache = None
    old_started = threading.Event()
    release_old = threading.Event()

    class _OldClient(_FakeClient):
        def read_source_transactions(self, **kwargs):
            old_started.set()
            release_old.wait(1)
            return _source_page(
                rows=[{"record_key": "old-record", "request_no": "OLD-1", "source_row": 1}],
                cursor="",
                has_more=False,
                snapshot="source:old",
                source_keys=tuple(kwargs.get("source_keys") or ()),
                limit=int(kwargs.get("limit") or 500),
            )

    class _NewClient(_FakeClient):
        def read_source_transactions(self, **kwargs):
            return _source_page(
                rows=[{"record_key": "new-record", "request_no": "NEW-1", "source_row": 1}],
                cursor="",
                has_more=False,
                snapshot="source:new",
                source_keys=tuple(kwargs.get("source_keys") or ()),
                limit=int(kwargs.get("limit") or 500),
            )

    clients = [_OldClient(), _NewClient()]
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: clients.pop(0) if clients else _FakeClient(),
    )
    old_key = read_models.source_transactions_cache_key_for_desktop(
        window._costflow_cloud, source_keys=("old",)
    )
    new_key = read_models.source_transactions_cache_key_for_desktop(
        window._costflow_cloud, source_keys=("new",)
    )
    window._start_business_api_source_refresh(old_key)
    assert _wait_until(qapp, old_started.is_set)
    window._start_business_api_source_refresh(new_key)
    assert _wait_until(
        qapp,
        lambda: [record.record_key for record in window._costflow_records] == ["new-record"],
    )
    release_old.set()
    assert _wait_until(qapp, lambda: not window._business_api_source_read_worker.isRunning())

    assert [record.record_key for record in window._costflow_records] == ["new-record"]


def test_load_default_excel_unavailable_is_observable_and_never_refreshes_local_source(
    main_window, monkeypatch, qapp
) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window._costflow_split_cache = None
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _FakeClient(available=False),
    )
    monkeypatch.setattr(
        "costflow.db.FlowTransactionDAO.all_rows",
        lambda self: (_ for _ in ()).throw(
            AssertionError("unavailable startup must not read local flow authority")
        ),
    )
    monkeypatch.setattr(
        "costflow.loader.load_flow_transactions",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("unavailable startup must not call load_flow_transactions")
        ),
    )
    monkeypatch.setattr(
        window,
        "_v2_refresh_all_views",
        lambda: (_ for _ in ()).throw(
            AssertionError("unavailable startup must not refresh local views")
        ),
    )
    window.load_default_excel(startup=False)

    # The first frame is deliberately blank/read-only while the live cloud
    # validation runs.  Only the worker's terminal network result may change
    # this to ``unavailable``; a stale cache never drives the interim frame.
    assert window._business_api_source_runtime_state == "validation_pending"
    assert window._business_api_source_read_only is True
    assert not window._costflow_records
    assert _wait_until(
        qapp,
        lambda: window._business_api_source_runtime_state == "unavailable",
    )

    assert window._business_api_source_runtime_state == "unavailable"
    assert window._business_api_source_read_only is True
    assert window.lbl_excel_status.text() == t("ui.workbook.source_unavailable.status")
    assert window.lbl_excel_status.toolTip().startswith(
        t("workbook.source_read.unavailable")
    )


def test_refresh_worker_uses_business_api_adapter_without_local_source_authority(
    main_window, monkeypatch
) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    adapter_calls = []

    class _ApiImportAdapter:
        def __init__(self, db, cloud, *, org_id) -> None:
            adapter_calls.append((db, cloud, org_id))

    from costflow.services import business_api_source_imports

    monkeypatch.setattr(
        business_api_source_imports,
        "BusinessApiFlowSourceImportAdapter",
        _ApiImportAdapter,
    )
    monkeypatch.setattr(
        "costflow.db.FlowTransactionDAO.all_rows",
        lambda self: (_ for _ in ()).throw(
            AssertionError("refresh setup must not read local flow authority")
        ),
    )

    worker = window._create_source_refresh_worker("speed_lark")

    assert adapter_calls == [(window._costflow_db, window._costflow_cloud, "local")]
    assert worker.import_adapter is None
    assert worker.defer_import is True


def test_refresh_adapter_failure_marks_source_unavailable_without_local_fallback(
    main_window, monkeypatch
) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    class _BrokenApiImportAdapter:
        def __init__(self, db, cloud) -> None:
            raise RuntimeError("API import unavailable")

    from costflow.services import business_api_source_imports

    monkeypatch.setattr(
        business_api_source_imports,
        "BusinessApiFlowSourceImportAdapter",
        _BrokenApiImportAdapter,
    )
    monkeypatch.setattr(
        "costflow.db.FlowTransactionDAO.all_rows",
        lambda self: (_ for _ in ()).throw(
            AssertionError("failed refresh setup must not read local flow authority")
        ),
    )

    with pytest.raises(RuntimeError, match="cloud source refresh setup failed"):
        window._create_source_refresh_worker("speed_lark")

    assert window._business_api_source_runtime_state == "unavailable"
    assert window._business_api_source_read_only is True
    assert window.lbl_excel_status.text() == t("ui.workbook.source_unavailable.status")


def test_on_v2_loaded_uses_business_api_master_indexes_when_flag_enabled(
    main_window, sample_source_bundle, monkeypatch
) -> None:
    window = main_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    bundle = sample_source_bundle
    project_payload = [
        {
            "project_uid": project.project_id,
            "project_number": f"API-{idx + 1:03d}",
            "project_name": project.name,
            "explicit_parent_uid": project.parent_id or "",
        }
        for idx, project in enumerate(bundle.projects.all)
    ]
    vendor_payload = [
        {
            "vendor_uid": vendor.vendor_id,
            "vendor_number": f"API-V-{idx + 1:03d}",
            "vendor_name": vendor.name,
        }
        for idx, vendor in enumerate(bundle.vendors.all)
    ]
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _FakeClient(
            projects={
                "read_model": "projects",
                "snapshot_version": "projects:snap-window",
                "payload": project_payload,
            },
            vendors={
                "read_model": "vendors",
                "snapshot_version": "vendors:snap-window",
                "payload": vendor_payload,
            },
        ),
    )
    read_models.cache_read_model_envelope(
        window._costflow_db,
        "project_info",
        {
            "read_model": "project_info",
            "payload": {"view_key": "project_info", "rows": []},
        },
    )
    summary_scope = {
        "user_id": "local",
        "project_ids": [],
        "project_types": [],
        "cost_owners": [],
        "include_unconfirmed": False,
        "cached_only": False,
    }
    read_models.cache_read_model_envelope(
        window._costflow_db,
        "cost_summary",
        {
            "read_model": "cost_summary",
            "scope": summary_scope,
            "payload": {"view_key": "cost_summary", "rows": []},
        },
        scope=summary_scope,
    )

    window.silent_excel_load = True
    window._costflow_split_cache = None
    window._on_v2_loaded(
        bundle.path,
        bundle.records,
        bundle.cost_codes,
        bundle.projects,
        bundle.vendors,
        bundle.warnings,
        bundle.split_engine,
    )

    assert window._business_api_master_index_source == "api_live"
    assert window._business_api_master_index_snapshot_versions == {
        "projects": "projects:snap-window",
        "vendors": "vendors:snap-window",
    }
    assert all(
        project.project_number.startswith("API-") for project in window._costflow_projects.all
    )
    assert all(vendor.vendor_number.startswith("API-V-") for vendor in window._costflow_vendors.all)
    assert read_models.load_cached_read_model_envelope(window._costflow_db, "project_info") is None
    assert (
        read_models.load_cached_read_model_envelope(
            window._costflow_db,
            "cost_summary",
            scope=summary_scope,
        )
        is None
    )


def test_on_v2_loaded_explicit_silent_flag_controls_completion_popup(
    main_window, sample_source_bundle, monkeypatch
) -> None:
    from costflow.app.controllers import workbook

    window = main_window
    window._costflow_split_cache = None
    bundle = sample_source_bundle
    popups = []
    monkeypatch.setattr(
        workbook.QMessageBox,
        "information",
        staticmethod(lambda *args, **kwargs: popups.append((args, kwargs))),
    )

    window.silent_excel_load = False
    window._on_v2_loaded(
        bundle.path,
        bundle.records,
        bundle.cost_codes,
        bundle.projects,
        bundle.vendors,
        bundle.warnings,
        bundle.split_engine,
        silent=True,
        start_split_precompute=False,
    )
    assert popups == []

    window.silent_excel_load = True
    window._on_v2_loaded(
        bundle.path,
        bundle.records,
        bundle.cost_codes,
        bundle.projects,
        bundle.vendors,
        bundle.warnings,
        bundle.split_engine,
        silent=False,
        start_split_precompute=False,
    )
    assert len(popups) == 1


def test_cloud_source_snapshot_is_hidden_when_master_snapshot_is_unavailable(
    main_window, sample_source_bundle, monkeypatch
) -> None:
    window = main_window
    bundle = sample_source_bundle
    monkeypatch.setattr(
        read_models,
        "load_master_indexes_for_desktop",
        lambda *_args, **_kwargs: read_models.MasterIndexReadResult(
            projects=ProjectIndex([]),
            vendors=VendorIndex([]),
            source=read_models.API_UNAVAILABLE_SOURCE,
        ),
    )

    window._on_v2_loaded(
        "business-api://source-transactions",
        bundle.records,
        bundle.cost_codes,
        bundle.projects,
        bundle.vendors,
        bundle.warnings,
        split_engine=None,
        silent=True,
        start_split_precompute=False,
    )

    assert window._business_api_source_runtime_state == "unavailable"
    assert window._business_api_source_read_only is True
    assert window._costflow_records == []
    assert window.all_records == []
    assert window._costflow_projects.all == []
    assert window._costflow_vendors.all == []


def test_project_info_view_uses_business_api_presented_view_when_flag_enabled(
    loaded_window, monkeypatch
) -> None:
    window = loaded_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    api_view = PresentedView(
        view_key="project_info",
        rows=(
            PresentedRow(
                row_key="P-API-INFO",
                section="confirmed",
                values={
                    "project_id": "P-API-INFO",
                    "project_number": "API-PINFO-001",
                    "project_name": "API Project Info Name",
                    "project_type": "Townhome",
                },
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_project_info_view_for_desktop",
        lambda db, cloud, fallback_view=None: read_models.ReadModelViewResult(
            view=api_view,
            source="api_live",
            snapshot_version="project_info:snap-grid",
        ),
    )

    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)

    row = next(
        r for r in window._v2_dyn_grid.grid_model().rows() if r.row_id == "project-info-P-API-INFO"
    )
    assert row.cells["project_info_project_id"] == "API-PINFO-001"
    assert row.cells["project_info_project_name"] == "API Project Info Name"


def test_off_process_rows_use_business_api_read_model_when_flag_enabled(
    loaded_window, monkeypatch
) -> None:
    window = loaded_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    read_models.invalidate_read_model_cache(window._costflow_db, "off_process_costs")
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _FakeClient(
            off_process_costs={
                "read_model": "off_process_costs",
                "snapshot_version": "off_process_costs:snap-window",
                "payload": {
                    "rows": [
                        {
                            "id": "opc-api-1",
                            "project_id": "P-API-1",
                            "project_name": "API Off Process Project",
                            "cost_code": "06-11-0010",
                            "amount": "99.5",
                            "cost_item": "Permit",
                            "cost_desc": "",
                            "vendor_id": "vendor-1",
                            "payee": "Vendor A",
                            "pay_date": "20260701",
                            "include_in_dynamic": "是",
                        }
                    ]
                },
            }
        ),
    )
    window._v2_bump_data_gen()

    rows = window._v2_off_process_rows()

    assert rows[0]["id"] == "opc-api-1"
    assert rows[0]["project_name"] == "API Off Process Project"

    window._v2_view_mode = ViewMode.OFF_PROCESS_COST
    window._v2_refresh_grid()
    rendered = window._v2_dyn_grid.grid_model().rows()
    assert any(
        row.cells.get("op_project") == "API Off Process Project"
        for row in rendered
        if not row.raw_cells.get("is_blank_add")
    )


def test_cost_summary_view_uses_business_api_presented_view_when_flag_enabled(
    loaded_window, monkeypatch
) -> None:
    window = loaded_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    api_view = PresentedView(
        view_key="cost_summary",
        rows=(
            PresentedRow(
                row_key="CS-API-1",
                section="confirmed",
                values={
                    "summary_project_id": "CS-API-1",
                    "summary_project_name": "API Summary Project",
                    "summary_incurred_cost": 654.0,
                    "summary_project_type": "Spec Home",
                    "summary_cost_owner": "Owner API",
                },
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_cost_summary_view_for_desktop",
        lambda db, cloud, filters=None, user_id="local", include_unconfirmed=True, cached_only=False, fallback_view=None: (
            read_models.ReadModelViewResult(
                view=api_view,
                source="api_live",
                snapshot_version="cost_summary:snap-grid",
            )
        ),
    )

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)

    row = next(r for r in window._v2_dyn_grid.grid_model().rows() if r.row_id == "summary-CS-API-1")
    assert row.cells["summary_project_name"] == "API Summary Project"
    assert row.cells["summary_incurred_cost"] == "654.00"


def test_cost_summary_permission_uses_business_api_snapshot_when_flag_enabled(
    loaded_window, monkeypatch, qapp
) -> None:
    window = loaded_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window.session.apply_login(user_id="api-perm-user", roles=("editor",))
    api_view = PresentedView(
        view_key="cost_summary",
        rows=(
            PresentedRow(
                row_key="CS-PERM-1",
                section="confirmed",
                values={
                    "summary_project_id": "CS-PERM-1",
                    "summary_project_name": "Permission API Summary",
                    "summary_pending_cost": 100.0,
                },
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_cost_summary_view_for_desktop",
        lambda db, cloud, filters=None, user_id="local", include_unconfirmed=True, cached_only=False, fallback_view=None: (
            read_models.ReadModelViewResult(
                view=api_view,
                source="api_live",
                snapshot_version="cost_summary:snap-perm",
            )
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_business_permission_snapshot_for_desktop",
        _denied_permission_snapshot,
    )

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    assert _wait_until(
        qapp,
        lambda: window.__dict__.get("_v2_permission_snapshot_state") == "ready",
    )

    row = next(
        r for r in window._v2_dyn_grid.grid_model().rows() if r.row_id == "summary-CS-PERM-1"
    )
    assert "summary_pending_cost" not in row.editable_override
    tooltip = row.tooltips["summary_project_name"]
    assert tooltip["message_key"] == "grid.tooltip.permission_denied"
    assert tooltip["params"]["diagnostics_id"]
    assert "api denied" not in str(tooltip)


def test_scoped_summary_rows_use_business_api_presented_view_when_flag_enabled(
    loaded_window, monkeypatch
) -> None:
    window = loaded_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    api_view = PresentedView(
        view_key="cost_summary",
        rows=(
            PresentedRow(
                row_key="SCOPED-API-1",
                section="confirmed",
                values={
                    "summary_project_id": "SCOPED-API-1",
                    "summary_project_name": "Scoped API Summary",
                    "summary_incurred_cost": 88.0,
                },
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_cost_summary_view_for_desktop",
        lambda db, cloud, filters=None, user_id="local", include_unconfirmed=True, cached_only=False, fallback_view=None: (
            read_models.ReadModelViewResult(
                view=api_view,
                source="api_live",
                snapshot_version="cost_summary:snap-scoped",
            )
        ),
    )

    rows = window._v2_scoped_summary_rows("project_id", "SCOPED-API-1", ("SCOPED-API-1",))

    assert len(rows) == 1
    assert rows[0].cells["summary_project_name"] == "Scoped API Summary"
    assert rows[0].cells["summary_incurred_cost"] == "88.00"


def test_scoped_project_info_rows_use_business_api_presented_view_when_flag_enabled(
    loaded_window, monkeypatch
) -> None:
    from costflow.services.scoped_views import Scope

    window = loaded_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    project_id = "SCOPED-PINFO-ID"
    api_view = PresentedView(
        view_key="project_info",
        rows=(
            PresentedRow(
                row_key=project_id,
                section="confirmed",
                values={
                    "project_id": project_id,
                    "project_number": "SCOPED-PINFO-1",
                    "project_name": "Scoped API Project Info",
                },
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_project_info_view_for_desktop",
        lambda db, cloud, fallback_view=None: read_models.ReadModelViewResult(
            view=api_view,
            source="api_live",
            snapshot_version="project_info:snap-scoped",
        ),
    )
    monkeypatch.setattr(
        "costflow.services.scoped_views.ScopedViewService.project_ids_for_scope",
        lambda self, scope: {project_id},
    )

    rows = window._v2_scoped_project_info_rows(Scope("project_id", project_id, (project_id,)))

    assert len(rows) == 1
    assert rows[0].cells["project_info_project_id"] == "SCOPED-PINFO-1"
    assert rows[0].cells["project_info_project_name"] == "Scoped API Project Info"


def test_scoped_metrics_rows_use_business_api_cost_summary_when_flag_enabled(
    loaded_window, monkeypatch
) -> None:
    from costflow.services.scoped_views import Scope

    window = loaded_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    project_id = "SCOPED-METRICS-1"
    api_view = PresentedView(
        view_key="cost_summary",
        rows=(
            PresentedRow(
                row_key=project_id,
                section="confirmed",
                values={
                    "summary_project_id": project_id,
                    "summary_project_name": "Scoped Metrics Project",
                    "summary_area": 120.0,
                    "summary_budget_amount": 500.0,
                    "summary_dynamic_cost": 450.0,
                    "summary_budget_unit_metric": 4.17,
                    "summary_dynamic_unit_metric": 3.75,
                },
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_cost_summary_view_for_desktop",
        lambda db, cloud, filters=None, user_id="local", include_unconfirmed=True, cached_only=False, fallback_view=None: (
            read_models.ReadModelViewResult(
                view=api_view,
                source="api_live",
                snapshot_version="cost_summary:snap-metrics",
            )
        ),
    )

    rows = window._v2_scoped_metrics_rows(Scope("project_id", project_id, (project_id,)))

    assert len(rows) == 1
    # 项目指标行没有科目身份；项目 ID/名称不得冒充“科目代码/英文描述”。
    assert rows[0].cells["metric_cc_code"] == ""
    assert rows[0].cells["metric_cc_desc"] == ""
    assert rows[0].raw_cells["project_id"] == project_id
    assert rows[0].cells["metric_area"] == "120.00"
    assert rows[0].cells["metric_dynamic_cost"] == "450.00"


def test_master_edit_refresh_hint_invalidates_business_api_caches_on_current_row_only_change(
    loaded_window, monkeypatch
) -> None:
    window = loaded_window
    db = window._costflow_db
    read_models.cache_read_model_envelope(
        db,
        "projects",
        {"read_model": "projects", "payload": []},
    )
    read_models.cache_read_model_envelope(
        db,
        "project_info",
        {"read_model": "project_info", "payload": {"view_key": "project_info", "rows": []}},
    )
    summary_scope = {
        "user_id": "local",
        "project_ids": [],
        "project_types": [],
        "cost_owners": [],
        "include_unconfirmed": False,
        "cached_only": False,
    }
    permission_scope = {"user_id": "local", "project_uid": "P-1"}
    read_models.cache_read_model_envelope(
        db,
        "cost_summary",
        {
            "read_model": "cost_summary",
            "scope": summary_scope,
            "payload": {"view_key": "cost_summary", "rows": []},
        },
        scope=summary_scope,
    )
    read_models.cache_read_model_envelope(
        db,
        "permissions_self",
        {
            "read_model": "permissions_self",
            "scope": permission_scope,
            "payload": {"actions": {}},
        },
        scope=permission_scope,
    )
    monkeypatch.setattr(window, "_v2_reload_master_indexes", lambda: None)
    monkeypatch.setattr(window, "_v2_refresh_grid", lambda: None)

    window._v2_apply_master_edit_refresh_hint("current_row_only", changed=True)

    assert read_models.load_cached_read_model_envelope(db, "projects") is None
    assert read_models.load_cached_read_model_envelope(db, "project_info") is None
    assert (
        read_models.load_cached_read_model_envelope(
            db,
            "cost_summary",
            scope=summary_scope,
        )
        is None
    )
    assert (
        read_models.load_cached_read_model_envelope(
            db,
            "permissions_self",
            scope=permission_scope,
        )
        is None
    )


def test_project_info_permission_uses_business_api_snapshot_when_flag_enabled(
    loaded_window, monkeypatch, qapp
) -> None:
    window = loaded_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window.session.apply_login(user_id="api-perm-user", roles=("editor",))
    api_view = PresentedView(
        view_key="project_info",
        rows=(
            PresentedRow(
                row_key="PINFO-PERM-1",
                section="confirmed",
                values={
                    "project_id": "PINFO-PERM-1",
                    "project_number": "PINFO-PERM-1",
                    "project_name": "Permission API Project Info",
                    "house_type": "Spec",
                },
            ),
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_project_info_view_for_desktop",
        lambda db, cloud, fallback_view=None: read_models.ReadModelViewResult(
            view=api_view,
            source="api_live",
            snapshot_version="project_info:snap-perm",
        ),
    )
    monkeypatch.setattr(
        read_models,
        "load_business_permission_snapshot_for_desktop",
        _denied_permission_snapshot,
    )

    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    assert _wait_until(
        qapp,
        lambda: window.__dict__.get("_v2_permission_snapshot_state") == "ready",
    )

    row = next(
        r
        for r in window._v2_dyn_grid.grid_model().rows()
        if r.row_id == "project-info-PINFO-PERM-1"
    )
    assert "project_info_house_type" not in row.editable_override
    tooltip = row.tooltips["project_info_project_name"]
    assert tooltip["message_key"] == "grid.tooltip.permission_denied"
    assert tooltip["params"]["diagnostics_id"]
    assert "api denied" not in str(tooltip)


def test_warm_presenter_caches_async_uses_business_api_read_model_when_flag_enabled(
    loaded_window, monkeypatch
) -> None:
    window = loaded_window
    SettingsDAO(window._costflow_db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    window._split_precompute_worker = None
    calls: list[tuple[object | None, bool, bool]] = []

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(
        read_models,
        "load_cost_summary_view_for_desktop",
        lambda db, cloud, filters=None, user_id="local", include_unconfirmed=True, cached_only=False, fallback_view=None: (
            calls.append((cloud, include_unconfirmed, cached_only))
            or read_models.ReadModelViewResult(
                view=None,
                source="api_live",
                snapshot_version="cost_summary:snap-warm",
            )
        ),
    )

    class _InlineThread:
        def __init__(self, *, target, daemon):
            self._target = target
            self.daemon = daemon

        def start(self):
            self._target()

    monkeypatch.setattr("threading.Thread", _InlineThread)

    window._warm_presenter_caches_async()

    assert calls == [(window._costflow_cloud, False, False)]


def test_business_api_read_models_are_default_authority_without_local_fallback(
    tmp_path, monkeypatch
) -> None:
    db = _open_test_db(tmp_path)
    monkeypatch.delenv(read_models.ENV_BUSINESS_API_READ_MODELS, raising=False)
    monkeypatch.delenv(read_models.ENV_BUSINESS_API_ALLOW_LOCAL_FALLBACK, raising=False)

    assert read_models.business_api_read_models_enabled(db)
    assert not read_models.business_api_local_fallback_allowed(db)

    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda db, cloud: _FakeClient(available=False),
    )
    monkeypatch.setattr(
        read_models,
        "_fallback_projects",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("production authority must not read local projects")
        ),
    )
    monkeypatch.setattr(
        read_models,
        "_fallback_vendors",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("production authority must not read local vendors")
        ),
    )

    result = read_models.load_master_indexes_for_desktop(db, object())

    assert result.source == read_models.API_UNAVAILABLE_SOURCE
    assert result.projects.all == []
    assert result.vendors.all == []
