from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from costflow.app.controllers.filtering import FilteringMixin
from costflow.app.controllers.grid_controller import GridMixin
from costflow.db import SettingsDAO, open_db
from costflow.services import business_api_read_models as read_models
from costflow.services.business_api_client import (
    BusinessApiClient,
    BusinessApiUnavailable,
    ConditionalReadResult,
)
from costflow.services.business_api_read_cache import BusinessApiReadCache
from costflow.views.grid_columns import ViewMode, visible_columns
from costflow.views.presenter import build_footer_row


class _TestProtector:
    def protect(self, plaintext: bytes) -> bytes:
        return b"protected:" + plaintext[::-1]

    def unprotect(self, ciphertext: bytes) -> bytes:
        if not ciphertext.startswith(b"protected:"):
            raise ValueError("invalid protected payload")
        return ciphertext.removeprefix(b"protected:")[::-1]


def _cache(tmp_path: Path, *, ttl_seconds: float = 60) -> BusinessApiReadCache:
    return BusinessApiReadCache(
        tmp_path / "analysis-projection-cache.sqlite",
        protector=_TestProtector(),
        ttl_seconds=ttl_seconds,
    )


def _db(tmp_path: Path):
    db = open_db(str(tmp_path / "costflow.db"))
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    return db


def _canonical_hash(payload: dict) -> str:
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _row(row_key: str, *, amount: float = 10.0) -> dict:
    cost_code = row_key.removeprefix("scope:")
    return {
        "row_key": row_key,
        "section": "confirmed",
        "group_key": cost_code,
        "values": {
            "row_kind": "header",
            "parent_row_key": "",
            "cost_code_level": 3,
            "is_group": True,
            "merge_group": f"cc-{cost_code}",
            "scope_cost_code": cost_code,
            "cost_code_description": "Scope",
            "cost_code_description_zh": "范围",
            "bg_amount": "100.00",
            "subject_dynamic_cost": "100.00",
            "subject_incurred_dynamic_cost": f"{amount:,.2f}",
            "subject_unincurred_dynamic_cost": f"{100 - amount:,.2f}",
            "subject_budget_overrun": "0.00",
            "subject_budget_surplus": f"{100 - amount:,.2f}",
            "subject_contract_names": "",
            "subject_contract_amount": "",
            "subject_contract_commitment": 0.0,
            "footer_own": {
                "bg_amount": 100.0,
                "subject_incurred_dynamic_cost": amount,
                "subject_unincurred_dynamic_cost": 100 - amount,
                "subject_dynamic_cost": 100.0,
                "subject_budget_overrun": 0.0,
                "subject_budget_surplus": 100 - amount,
                "subject_contract_amount": 0.0,
            },
            "flow_count": 1,
            "flow_amount": f"{amount:,.2f}",
            "split_amount": f"{amount:,.2f}",
            "source_key": "",
            "record_key": "",
            "row_id": "",
            "record_id": 0,
            "project_id": "",
            "project_name": "",
            "request_no": "",
            "flow_type": "",
            "flow_status": "",
            "vendor_name": "",
            "flow_reason": "",
            "flow_details": "",
            "flow_cost_code": "",
            "contract_ids": [],
        },
    }


def _envelope(
    *,
    rows: list[dict],
    has_more: bool,
    next_cursor: str = "",
    request_cursor: str = "",
    view_key: str = "cost_code",
    project_ids: tuple[str, ...] = ("P-1",),
    revision: str = "projection-7",
    component_revisions: dict | None = None,
    generated_at: str = "2026-07-11T10:00:00+00:00",
    canonical_override: str = "",
) -> dict:
    components = component_revisions or {
        "flow": 7,
        "project_rollup": 8,
        "contract_rollup": 9,
        "cost_code_count": 3,
        "cost_code_revision_sum": 9,
        "project_count": 1,
        "project_revision_sum": 2,
    }
    payload = {
        "schema_version": "analysis_projection.v2",
        "view_key": view_key,
        "projection_revision": revision,
        "component_revisions": components,
        "generated_at": generated_at,
        "project_ids": list(project_ids),
        "rows": rows,
        "limit": 2,
        "has_more": has_more,
        "next_cursor": next_cursor,
    }
    payload["canonical_hash"] = canonical_override or _canonical_hash(payload)
    return {
        "read_model": "analysis_projection",
        "snapshot_version": f"analysis_projection:{revision}",
        "generated_at": generated_at,
        "scope": {
            "view_key": view_key,
            "project_ids": list(project_ids),
            "limit": 2,
            "cursor": request_cursor,
        },
        "payload": payload,
    }


def _etag(envelope: dict) -> str:
    return f'"{envelope["payload"]["canonical_hash"]}"'


def _legacy_v1_aggregate() -> dict:
    payload = {
        "schema_version": "analysis_projection.v1",
        "view_key": "cost_code",
        "projection_revision": "projection-v1",
        "component_revisions": {"flow": 6},
        "generated_at": "2026-07-10T00:00:00+00:00",
        "project_ids": ["P-1"],
        "rows": [],
        "limit": 2,
        "has_more": False,
        "next_cursor": "",
        "page_canonical_hashes": ["v1-page"],
        "complete": True,
    }
    payload["aggregate_hash"] = _canonical_hash(payload)
    return {
        "read_model": "analysis_projection",
        "snapshot_version": "analysis_projection:projection-v1",
        "generated_at": payload["generated_at"],
        "scope": {
            "view_key": "cost_code",
            "project_ids": ["P-1"],
            "limit": 2,
            "cursor": "",
        },
        "payload": payload,
    }


class _PagedClient:
    def __init__(self, responses: list[ConditionalReadResult]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def is_available(self) -> bool:
        return True

    def read_analysis_projection_page(self, **kwargs):
        self.calls.append(dict(kwargs))
        return self.responses.pop(0)


def _explode(*_args, **_kwargs):
    raise AssertionError("local analysis computation is forbidden")


def _install_local_explosions(monkeypatch) -> None:
    monkeypatch.setattr("costflow.db.FlowTransactionDAO.all_rows", _explode)
    monkeypatch.setattr("costflow.services.project_views.CostSummaryPresenter.build_view", _explode)
    monkeypatch.setattr(read_models, "SplitEngine", _explode, raising=False)
    monkeypatch.setattr(read_models, "SyncEngine", _explode, raising=False)


def test_business_api_client_reads_scoped_analysis_page_and_rejects_unknown_view() -> None:
    seen = []

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None):
        seen.append((method, url, dict(headers), body))
        return 200, json.dumps({"payload": {"rows": []}}), {"ETag": '"analysis-etag"'}

    client = BusinessApiClient(
        base_url="https://example.test/business-api",
        token_provider=lambda: "token-1",
        transport=transport,
    )

    result = client.read_analysis_projection_page(
        view_key="cost_code",
        project_ids=("P-2", "P-1"),
        limit=200,
        cursor="opaque-cursor",
        etag='"previous"',
    )

    assert seen[0][0] == "GET"
    assert seen[0][1].endswith(
        "/read-models/analysis/cost_code?project_ids=P-2&project_ids=P-1&limit=200&cursor=opaque-cursor"
    )
    assert seen[0][2]["If-None-Match"] == '"previous"'
    assert result.etag == '"analysis-etag"'
    with pytest.raises(ValueError, match="unsupported analysis projection view"):
        client.read_analysis_projection_page(view_key="supplier")
    assert len(seen) == 1


def test_analysis_projection_live_pages_aggregate_exact_nested_rows_without_local_compute(
    tmp_path, monkeypatch
) -> None:
    db = _db(tmp_path)
    first = _envelope(
        rows=[_row("scope:01-00-0010")],
        has_more=True,
        next_cursor="cursor-2",
    )
    second = _envelope(
        rows=[_row("scope:01-00-0020", amount=20.0)],
        has_more=False,
        request_cursor="cursor-2",
    )
    client = _PagedClient(
        [
            ConditionalReadResult(first, 200, _etag(first), False),
            ConditionalReadResult(second, 200, _etag(second), False),
        ]
    )
    monkeypatch.setattr(
        read_models, "build_business_api_client_from_cloud", lambda _db, _cloud: client
    )
    _install_local_explosions(monkeypatch)

    result = read_models.load_analysis_projection_for_desktop(
        db,
        None,
        view_key="cost_code",
        project_ids=("P-1",),
        page_size=2,
        cache=_cache(tmp_path),
    )

    assert result.source == "api_live"
    assert result.view_key == "cost_code"
    assert result.projection_revision == "projection-7"
    assert result.project_ids == ("P-1",)
    assert result.rows == (_row("scope:01-00-0010"), _row("scope:01-00-0020", amount=20.0))
    assert result.canonical_hashes == (
        first["payload"]["canonical_hash"],
        second["payload"]["canonical_hash"],
    )
    assert client.calls[0]["etag"] == ""
    assert client.calls[1]["cursor"] == "cursor-2"
    assert client.calls[1]["etag"] == ""


def test_analysis_projection_304_revalidates_complete_encrypted_cache(
    tmp_path, monkeypatch
) -> None:
    db = _db(tmp_path)
    cache = _cache(tmp_path, ttl_seconds=0)
    key = read_models.analysis_projection_cache_key_for_desktop(
        None,
        view_key="cost_code",
        project_ids=("P-1",),
        page_size=2,
    )
    page = _envelope(rows=[_row("scope:cached")], has_more=False)
    aggregate = read_models.combine_analysis_projection_pages(
        [page],
        view_key="cost_code",
        project_ids=("P-1",),
        page_size=2,
    )
    cache.put(key, aggregate, etag='"etag-cache"', now=1)
    client = _PagedClient([ConditionalReadResult(None, 304, '"etag-cache"', True)])
    monkeypatch.setattr(
        read_models, "build_business_api_client_from_cloud", lambda _db, _cloud: client
    )

    result = read_models.load_analysis_projection_for_desktop(
        db,
        None,
        view_key="cost_code",
        project_ids=("P-1",),
        page_size=2,
        cache=cache,
    )

    assert result.source == "api_cache"
    assert result.stale is False
    assert result.rows == (_row("scope:cached"),)
    assert client.calls == [
        {
            "view_key": "cost_code",
            "project_ids": ("P-1",),
            "limit": 2,
            "cursor": "",
            "etag": '"etag-cache"',
        }
    ]


def test_v1_verified_cache_is_never_displayed_and_forces_online_v2_revalidation(
    tmp_path, monkeypatch
) -> None:
    db = _db(tmp_path)
    cache = _cache(tmp_path)
    key = read_models.analysis_projection_cache_key_for_desktop(
        None,
        view_key="cost_code",
        project_ids=("P-1",),
        page_size=2,
    )
    cache.put(key, _legacy_v1_aggregate(), etag='"v1-etag"')
    page = _envelope(rows=[_row("scope:v2")], has_more=False)
    client = _PagedClient(
        [ConditionalReadResult(page, 200, _etag(page), False)]
    )
    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: client,
    )

    result = read_models.load_analysis_projection_for_desktop(
        db,
        None,
        view_key="cost_code",
        project_ids=("P-1",),
        page_size=2,
        cache=cache,
    )

    assert result.source == "api_live"
    assert result.rows == (_row("scope:v2"),)
    assert client.calls[0]["etag"] == '"v1-etag"'


def test_v1_cache_is_fail_closed_when_online_revalidation_is_unavailable(
    tmp_path, monkeypatch
) -> None:
    db = _db(tmp_path)
    cache = _cache(tmp_path)
    key = read_models.analysis_projection_cache_key_for_desktop(
        None,
        view_key="cost_code",
        project_ids=("P-1",),
        page_size=2,
    )
    cache.put(key, _legacy_v1_aggregate(), etag='"v1-etag"')

    class _OfflineClient:
        def is_available(self) -> bool:
            return True

        def read_analysis_projection_page(self, **_kwargs):
            raise BusinessApiUnavailable("network offline")

    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _OfflineClient(),
    )

    result = read_models.load_analysis_projection_for_desktop(
        db,
        None,
        view_key="cost_code",
        project_ids=("P-1",),
        page_size=2,
        cache=cache,
    )

    assert result.source == "api_unavailable"
    assert result.rows == ()
    assert "incomplete" in result.diagnostic


def test_cost_code_footer_uses_header_own_facts_and_never_detail_copies() -> None:
    header = _row("scope:01-00-0010", amount=30.0)
    first_detail = deepcopy(header)
    first_detail["row_key"] = "detail:speed:record-1:leaf-1"
    first_detail["values"].update(
        {
            "row_kind": "detail",
            "parent_row_key": "scope:01-00-0010",
            "cost_code_level": 4,
            "is_group": False,
            "footer_own": {},
            "subject_contract_commitment": 0.0,
            "bg_amount": "",
            "flow_amount": "100.00",
            "split_amount": "10.00",
            "source_key": "speed",
            "record_key": "record-1",
            "row_id": "leaf-1",
            "record_id": 77,
        }
    )
    second_detail = deepcopy(first_detail)
    second_detail["row_key"] = "detail:speed:record-1:leaf-2"
    second_detail["values"]["row_id"] = "leaf-2"
    second_detail["values"]["split_amount"] = "20.00"
    result = SimpleNamespace(
        rows=(header, first_detail, second_detail),
        view_key="cost_code",
        source="api_cache",
    )
    harness = SimpleNamespace(
        _business_api_analysis_projection_result=result,
        _business_api_analysis_projection_state="api_cache",
        _v2_view_mode=ViewMode.COST_CODE,
    )

    rows = GridMixin._v2_cloud_analysis_projection_rows(harness)
    footer = build_footer_row(
        rows,
        visible_columns(ViewMode.COST_CODE),
        ViewMode.COST_CODE,
    )

    assert footer is not None
    assert footer.cells["bg_amount"] == "100.00"
    assert footer.cells["subject_incurred_dynamic_cost"] == "30.00"
    assert footer.cells["subject_dynamic_cost"] == "100.00"
    assert footer.cells["flow_amount"] == "100.00"
    assert footer.cells["split_amount"] == "30.00"
    assert rows[1].raw_cells["__footer_own"] == {}
    assert "footer_own" not in rows[1].cells


def test_verified_v2_rows_sort_locally_without_another_api_read() -> None:
    result = SimpleNamespace(
        rows=(
            _row("scope:02", amount=20.0),
            _row("scope:01", amount=10.0),
        ),
        view_key="cost_code",
        source="api_cache",
    )

    class _NoNetwork:
        def read_analysis_projection_page(self, **_kwargs):
            raise AssertionError("verified-revision sorting must not access the network")

    harness = SimpleNamespace(
        _business_api_analysis_projection_result=result,
        _business_api_analysis_projection_state="api_cache",
        _v2_view_mode=ViewMode.COST_CODE,
        _v2_grid_header_filters={},
        _v2_grid_header_sorts={"cc_code": "asc"},
        _v2_dyn_grid=None,
        _business_api_client=_NoNetwork(),
        _v2_keep_just_added_ledger_rows=lambda _all, filtered: filtered,
    )

    rows = GridMixin._v2_cloud_analysis_projection_rows(harness)
    sorted_rows = FilteringMixin._v2_apply_header_filters_to_rows(harness, rows)

    assert [row.cells["cc_code"] for row in sorted_rows] == ["01", "02"]


def test_analysis_projection_transport_failure_hides_persisted_cache(
    tmp_path, monkeypatch
) -> None:
    db = _db(tmp_path)
    cache = _cache(tmp_path, ttl_seconds=0)
    key = read_models.analysis_projection_cache_key_for_desktop(
        None,
        view_key="metrics",
        project_ids=("P-1",),
        page_size=2,
    )
    page = _envelope(
        rows=[],
        has_more=False,
        view_key="metrics",
        component_revisions={"project_rollup": 8, "project_count": 1},
    )
    aggregate = read_models.combine_analysis_projection_pages(
        [page],
        view_key="metrics",
        project_ids=("P-1",),
        page_size=2,
    )
    cache.put(key, aggregate, etag='"old"', now=1)

    class _OfflineClient:
        def is_available(self) -> bool:
            return True

        def read_analysis_projection_page(self, **_kwargs):
            raise BusinessApiUnavailable("network offline")

    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _OfflineClient(),
    )

    result = read_models.load_analysis_projection_for_desktop(
        db,
        None,
        view_key="metrics",
        project_ids=("P-1",),
        page_size=2,
        cache=cache,
    )

    assert result.source == read_models.API_UNAVAILABLE_SOURCE
    assert result.stale is False
    assert result.rows == ()
    assert "network offline" in result.diagnostic


def test_analysis_projection_no_cache_unavailable_is_explicit_and_never_local(
    tmp_path, monkeypatch
) -> None:
    db = _db(tmp_path)

    class _UnavailableClient:
        def is_available(self) -> bool:
            return False

    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _UnavailableClient(),
    )
    _install_local_explosions(monkeypatch)

    result = read_models.load_analysis_projection_for_desktop(
        db,
        None,
        view_key="fee_category",
        project_ids=("P-1",),
        cache=_cache(tmp_path),
    )

    assert result.source == "api_unavailable"
    assert result.rows == ()
    assert result.stale is False
    assert result.diagnostic == "business api is unavailable"


@pytest.mark.parametrize("drift", ["revision", "scope", "view", "components", "cursor"])
def test_analysis_projection_rejects_revision_scope_view_component_or_cursor_drift(
    tmp_path, monkeypatch, drift
) -> None:
    db = _db(tmp_path)
    cache = _cache(tmp_path)
    first = _envelope(rows=[_row("scope:first")], has_more=True, next_cursor="next")
    kwargs = {
        "rows": [_row("scope:second")],
        "has_more": False,
        "request_cursor": "next",
    }
    if drift == "revision":
        kwargs["revision"] = "projection-8"
    elif drift == "scope":
        kwargs["project_ids"] = ("P-2",)
    elif drift == "view":
        kwargs["view_key"] = "fee_category"
    elif drift == "components":
        kwargs["component_revisions"] = {"flow": 8}
    elif drift == "cursor":
        kwargs["request_cursor"] = "wrong-cursor"
    second = _envelope(**kwargs)
    client = _PagedClient(
        [
            ConditionalReadResult(first, 200, _etag(first), False),
            ConditionalReadResult(second, 200, _etag(second), False),
        ]
    )
    monkeypatch.setattr(
        read_models, "build_business_api_client_from_cloud", lambda _db, _cloud: client
    )

    result = read_models.load_analysis_projection_for_desktop(
        db,
        None,
        view_key="cost_code",
        project_ids=("P-1",),
        page_size=2,
        cache=cache,
    )

    assert result.source == "api_unavailable"
    assert result.rows == ()
    assert "changed during pagination" in result.diagnostic or "cursor" in result.diagnostic
    assert cache.count() == 0


@pytest.mark.parametrize("broken", ["canonical_hash", "etag"])
def test_analysis_projection_rejects_canonical_hash_or_etag_mismatch(
    tmp_path, monkeypatch, broken
) -> None:
    db = _db(tmp_path)
    cache = _cache(tmp_path)
    page = _envelope(
        rows=[_row("scope:bad")],
        has_more=False,
        canonical_override="wrong-hash" if broken == "canonical_hash" else "",
    )
    response_etag = '"wrong-etag"' if broken == "etag" else _etag(page)
    client = _PagedClient([ConditionalReadResult(page, 200, response_etag, False)])
    monkeypatch.setattr(
        read_models, "build_business_api_client_from_cloud", lambda _db, _cloud: client
    )

    result = read_models.load_analysis_projection_for_desktop(
        db,
        None,
        view_key="cost_code",
        project_ids=("P-1",),
        page_size=2,
        cache=cache,
    )

    assert result.source == "api_unavailable"
    assert "canonical hash" in result.diagnostic or "ETag" in result.diagnostic
    assert cache.count() == 0


def test_analysis_projection_unknown_view_fails_closed_without_network_or_cache(tmp_path) -> None:
    db = _db(tmp_path)
    client = _PagedClient([])
    cache = _cache(tmp_path)

    result = read_models.load_analysis_projection_for_desktop(
        db,
        None,
        view_key="supplier",
        project_ids=("P-1",),
        cache=cache,
        client=client,
    )

    assert result.source == "api_unavailable"
    assert result.rows == ()
    assert "unsupported analysis projection view" in result.diagnostic
    assert client.calls == []
    assert cache.count() == 0
