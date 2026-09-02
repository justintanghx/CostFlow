from __future__ import annotations

from pathlib import Path

import pytest

from costflow.db import SettingsDAO, open_db
from costflow.services import business_api_read_models as read_models
from costflow.services.business_api_client import (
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
        tmp_path / "flow-projection-cache.sqlite",
        protector=_TestProtector(),
        ttl_seconds=ttl_seconds,
    )


def _db(tmp_path: Path):
    db = open_db(str(tmp_path / "costflow.db"))
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    return db


def _envelope(
    *,
    details: list[dict],
    has_more: bool,
    cursor: str = "",
    revision: int = 7,
    canonical_hash: str = "page-hash",
    total_count: int | None = None,
) -> dict:
    project_ids = sorted({str(row["recognized_project_id"]) for row in details}) or ["P-1"]
    return {
        "read_model": "flow_projection",
        "snapshot_version": f"flow_projection:{revision}",
        "generated_at": "2026-07-11T10:00:00+00:00",
        "scope": {"project_ids": project_ids, "limit": 2, "cursor": cursor},
        "payload": {
            "schema_version": "flow_projection.v1",
            "output_revision": revision,
            "generated_at": "2026-07-11T10:00:00+00:00",
            "project_ids": project_ids,
            "details": details,
            "rollups": [
                {
                    "recognized_project_id": "P-1",
                    "split_amount": "30.50",
                    "row_count": 3,
                    "output_revision": revision,
                }
            ],
            "total_count": len(details) if total_count is None else total_count,
            "has_more": has_more,
            "next_cursor": cursor,
            "canonical_hash": canonical_hash,
        },
    }


def _detail(record_key: str, amount: str) -> dict:
    return {
        "recognized_project_id": "P-1",
        "source_key": "speed_lark",
        "record_key": record_key,
        "row_id": record_key,
        "recognized_cost_code": "03-01",
        "split_amount": amount,
        "source_batch_id": "batch-7",
        "output_revision": 7,
    }


class _PagedClient:
    def __init__(self, responses: list[ConditionalReadResult]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, tuple[tuple[str, str], ...], str]] = []

    def is_available(self) -> bool:
        return True

    def read_model_conditional(self, path, *, params=None, etag=""):
        self.calls.append((path, tuple(params or ()), etag))
        return self.responses.pop(0)

    def read_flow_projection_page(self, *, project_ids=(), limit=200, cursor="", etag=""):
        params = [("project_ids", value) for value in project_ids]
        params.append(("limit", str(limit)))
        if cursor:
            params.append(("cursor", cursor))
        return self.read_model_conditional("/read-models/flow-projection", params=params, etag=etag)


def test_flow_projection_live_keyset_pages_are_aggregated_and_display_shaped(
    tmp_path, monkeypatch
) -> None:
    db = _db(tmp_path)
    client = _PagedClient(
        [
            ConditionalReadResult(
                _envelope(
                    details=[_detail("r-1", "10.25"), _detail("r-2", "5.00")],
                    has_more=True,
                    cursor="cursor-2",
                    canonical_hash="hash-page-1",
                    total_count=3,
                ),
                200,
                '"etag-page-1"',
                False,
            ),
            ConditionalReadResult(
                _envelope(
                    details=[_detail("r-3", "15.25")],
                    has_more=False,
                    canonical_hash="hash-page-2",
                    total_count=3,
                ),
                200,
                '"etag-page-2"',
                False,
            ),
        ]
    )
    monkeypatch.setattr(
        read_models, "build_business_api_client_from_cloud", lambda _db, _cloud: client
    )
    monkeypatch.setattr(
        "costflow.db.FlowTransactionDAO.all_rows",
        lambda _self: (_ for _ in ()).throw(AssertionError("local flow DAO is forbidden")),
    )

    result = read_models.load_flow_projection_for_desktop(
        db,
        None,
        project_ids=("P-1",),
        page_size=2,
        cache=_cache(tmp_path),
    )

    assert result.source == "api_live"
    assert result.output_revision == 7
    assert result.canonical_hashes == ("hash-page-1", "hash-page-2")
    assert [row["row_key"] for row in result.detail_rows] == ["r-1", "r-2", "r-3"]
    assert result.detail_rows[0]["project_id"] == "P-1"
    assert result.detail_rows[0]["cost_code"] == "03-01"
    assert result.detail_rows[0]["amount"] == "10.25"
    assert result.rollup_rows[0]["amount"] == "30.50"
    assert client.calls[0][0] == "/read-models/flow-projection"
    assert ("cursor", "cursor-2") in client.calls[1][1]


def test_flow_projection_rejects_incomplete_or_duplicate_page_aggregation() -> None:
    incomplete = _envelope(
        details=[_detail("r-1", "10.00"), _detail("r-2", "20.00")],
        has_more=False,
        total_count=3,
    )
    with pytest.raises(read_models.BusinessApiError, match="total count"):
        read_models.combine_flow_projection_pages(
            [incomplete], project_ids=("P-1",), page_size=200
        )

    duplicate_first = _envelope(
        details=[_detail("duplicate", "10.00")],
        has_more=True,
        cursor="next",
        total_count=2,
        canonical_hash="hash-1",
    )
    duplicate_second = _envelope(
        details=[_detail("duplicate", "10.00")],
        has_more=False,
        total_count=2,
        canonical_hash="hash-2",
    )
    with pytest.raises(read_models.BusinessApiError, match="duplicate"):
        read_models.combine_flow_projection_pages(
            [duplicate_first, duplicate_second],
            project_ids=("P-1",),
            page_size=1,
        )


def test_flow_projection_304_revalidates_complete_encrypted_cache(tmp_path, monkeypatch) -> None:
    db = _db(tmp_path)
    cache = _cache(tmp_path, ttl_seconds=0)
    key = read_models.flow_projection_cache_key_for_desktop(None, project_ids=("P-1",), page_size=2)
    aggregate = read_models.combine_flow_projection_pages(
        [
            _envelope(
                details=[_detail("r-cache", "9.00")],
                has_more=False,
                canonical_hash="hash-cache",
            )
        ],
        project_ids=("P-1",),
        page_size=2,
    )
    cache.put(key, aggregate, etag='"etag-cache"', now=1)
    client = _PagedClient([ConditionalReadResult(None, 304, '"etag-cache"', True)])
    monkeypatch.setattr(
        read_models, "build_business_api_client_from_cloud", lambda _db, _cloud: client
    )

    result = read_models.load_flow_projection_for_desktop(
        db, None, project_ids=("P-1",), page_size=2, cache=cache
    )

    assert result.source == "api_cache"
    assert result.stale is False
    assert result.detail_rows[0]["row_key"] == "r-cache"
    assert client.calls == [
        (
            "/read-models/flow-projection",
            (("project_ids", "P-1"), ("limit", "2")),
            '"etag-cache"',
        )
    ]


def test_flow_projection_304_with_changed_etag_hides_unverified_cache(
    tmp_path, monkeypatch
) -> None:
    db = _db(tmp_path)
    cache = _cache(tmp_path, ttl_seconds=0)
    key = read_models.flow_projection_cache_key_for_desktop(None, project_ids=("P-1",), page_size=2)
    aggregate = read_models.combine_flow_projection_pages(
        [_envelope(details=[_detail("r-cache", "9.00")], has_more=False)],
        project_ids=("P-1",),
        page_size=2,
    )
    cache.put(key, aggregate, etag='"etag-cache"', now=1)
    client = _PagedClient([ConditionalReadResult(None, 304, '"wrong"', True)])
    monkeypatch.setattr(
        read_models, "build_business_api_client_from_cloud", lambda _db, _cloud: client
    )

    result = read_models.load_flow_projection_for_desktop(
        db, None, project_ids=("P-1",), page_size=2, cache=cache
    )

    assert result.source == read_models.API_UNAVAILABLE_SOURCE
    assert result.detail_rows == ()
    assert "ETag" in result.diagnostic


def test_flow_projection_transport_failure_hides_persisted_cache(tmp_path, monkeypatch) -> None:
    db = _db(tmp_path)
    cache = _cache(tmp_path, ttl_seconds=0)
    key = read_models.flow_projection_cache_key_for_desktop(None, project_ids=("P-1",), page_size=2)
    aggregate = read_models.combine_flow_projection_pages(
        [_envelope(details=[_detail("r-stale", "4.00")], has_more=False)],
        project_ids=("P-1",),
        page_size=2,
    )
    cache.put(key, aggregate, etag='"old"', now=1)

    class _OfflineClient:
        def is_available(self) -> bool:
            return True

        def read_flow_projection_page(self, **_kwargs):
            raise BusinessApiUnavailable("network offline")

    monkeypatch.setattr(
        read_models,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _OfflineClient(),
    )

    result = read_models.load_flow_projection_for_desktop(
        db, None, project_ids=("P-1",), page_size=2, cache=cache
    )

    assert result.source == read_models.API_UNAVAILABLE_SOURCE
    assert result.stale is False
    assert result.detail_rows == ()
    assert "network offline" in result.diagnostic


def test_flow_projection_offline_without_cache_is_explicit_and_never_local(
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
    monkeypatch.setattr(
        "costflow.db.FlowTransactionDAO.all_rows",
        lambda _self: (_ for _ in ()).throw(AssertionError("local fallback is forbidden")),
    )

    result = read_models.load_flow_projection_for_desktop(
        db,
        None,
        project_ids=("P-1",),
        cache=_cache(tmp_path),
    )

    assert result.source == read_models.API_UNAVAILABLE_SOURCE
    assert result.detail_rows == ()
    assert result.rollup_rows == ()
    assert result.diagnostic == "business api is unavailable"


def test_flow_projection_rejects_revision_drift_without_caching_partial_pages(
    tmp_path, monkeypatch
) -> None:
    db = _db(tmp_path)
    cache = _cache(tmp_path)
    client = _PagedClient(
        [
            ConditionalReadResult(
                _envelope(details=[_detail("r-1", "1")], has_more=True, cursor="next"),
                200,
                '"etag"',
                False,
            ),
            ConditionalReadResult(
                _envelope(
                    details=[{**_detail("r-2", "2"), "output_revision": 8}],
                    has_more=False,
                    revision=8,
                ),
                200,
                '"etag-2"',
                False,
            ),
        ]
    )
    monkeypatch.setattr(
        read_models, "build_business_api_client_from_cloud", lambda _db, _cloud: client
    )

    result = read_models.load_flow_projection_for_desktop(
        db, None, project_ids=("P-1",), page_size=2, cache=cache
    )

    assert result.source == read_models.API_UNAVAILABLE_SOURCE
    assert "output revision changed during pagination" in result.diagnostic
    assert cache.count() == 0


def test_flow_projection_service_has_no_legacy_compute_or_local_source_imports() -> None:
    source = Path(read_models.__file__).read_text(encoding="utf-8")
    projection_section = source[source.index("class FlowProjectionReadResult") :]

    assert "FlowTransactionDAO" not in projection_section
    assert "flow_transactions" not in projection_section
    assert "SplitEngine" not in projection_section
    assert "SyncEngine" not in projection_section
