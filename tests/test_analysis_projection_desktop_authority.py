from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from costflow.db import SettingsDAO, open_db
from costflow.services import business_api_read_models as read_models
from costflow.services.business_api_client import (
    BusinessApiClient,
    BusinessApiUnavailable,
    ConditionalReadResult,
)
from costflow.services.business_api_read_cache import BusinessApiReadCache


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
    return {
        "row_key": row_key,
        "section": "confirmed",
        "group_key": row_key.removeprefix("scope:"),
        "values": {
            "scope_cost_code": row_key.removeprefix("scope:"),
            "flow_count": 1,
            "split_amount": amount,
            "flow_cost_codes": row_key.removeprefix("scope:"),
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
        "cost_code_count": 3,
        "cost_code_revision_sum": 9,
        "project_count": 1,
        "project_revision_sum": 2,
    }
    payload = {
        "schema_version": "analysis_projection.v1",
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


def test_analysis_projection_transport_failure_uses_only_complete_stale_cache(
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

    assert result.source == "api_cache_stale"
    assert result.stale is True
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
