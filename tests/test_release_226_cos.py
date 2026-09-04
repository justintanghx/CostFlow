from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import subprocess
import sys
import urllib.parse
from datetime import datetime
from http.client import HTTPMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "release_226_cos.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("release_226_cos", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha1(value: bytes) -> str:
    return hashlib.sha1(value).hexdigest().upper()


def _signed_build(tmp_path: Path) -> tuple[Path, dict[str, str], str, bytes, str]:
    source_archive = tmp_path / "CostFlow-2.2.6-source.zip"
    source_archive.write_bytes(b"source archive")
    gate = tmp_path / "quality-gate.json"
    gate.write_bytes(b'{"terminal_status":"passed"}\n')
    baseline_bytes = b"baseline_full_nupkg bytes"
    full_bytes = b"full_nupkg bytes"
    delta_bytes = b"delta_nupkg bytes"
    previous_full_name = f"CostFlow-2.2.5-{_sha256(baseline_bytes)[:12]}-full.nupkg"
    full_name = f"CostFlow-2.2.6-{_sha256(full_bytes)[:12]}-full.nupkg"
    delta_name = f"CostFlow-2.2.6-{_sha256(delta_bytes)[:12]}-delta.nupkg"
    previous_rows = [
        {
            "PackageId": "CostFlow",
            "Version": "2.2.5",
            "Type": "Full",
            "FileName": previous_full_name,
            "Size": len(baseline_bytes),
            "SHA1": _sha1(baseline_bytes),
            "SHA256": _sha256(baseline_bytes).upper(),
        }
    ]
    previous_feed_bytes = (
        json.dumps({"Assets": previous_rows}, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    previous_feed = tmp_path / "releases.win.previous.json"
    previous_feed.write_bytes(previous_feed_bytes)
    current_rows = [
        {
            "PackageId": "CostFlow",
            "Version": "2.2.6",
            "Type": "Full",
            "FileName": full_name,
            "Size": len(full_bytes),
            "SHA1": _sha1(full_bytes),
            "SHA256": _sha256(full_bytes).upper(),
        },
        {
            "PackageId": "CostFlow",
            "Version": "2.2.6",
            "Type": "Delta",
            "FileName": delta_name,
            "Size": len(delta_bytes),
            "SHA1": _sha1(delta_bytes),
            "SHA256": _sha256(delta_bytes).upper(),
        },
        *previous_rows,
    ]
    release_feed = tmp_path / "releases.win.json"
    release_feed.write_text(
        json.dumps({"Assets": current_rows}, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    asset_specs = (
        ("setup", "CostFlow-win-Setup-2.2.6.exe", b"setup bytes"),
        ("portable", "CostFlow-win-Portable-2.2.6.zip", b"portable bytes"),
        ("full_setup", "CostFlow-Full-Setup-2.2.6.exe", b"full_setup bytes"),
        ("baseline_full_nupkg", "CostFlow-2.2.5-full.nupkg", baseline_bytes),
        ("full_nupkg", full_name, full_bytes),
        ("delta_nupkg", delta_name, delta_bytes),
        ("feed", "releases.win.json", release_feed.read_bytes()),
    )
    assets: list[dict[str, Any]] = []
    for label, name, content in asset_specs:
        path = tmp_path / name
        if label != "feed":
            path.write_bytes(content)
        assets.append(
            {
                "label": label,
                "path": str(path.resolve()),
                "bytes": path.stat().st_size,
                "sha256": _sha256(path.read_bytes()),
            }
        )
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive.read_bytes()),
    }
    identity = [
        {
            "label": item["label"],
            "name": Path(item["path"]).name,
            "bytes": item["bytes"],
            "sha256": item["sha256"],
        }
        for item in assets
    ]
    asset_set_sha256 = _sha256(
        json.dumps(
            identity,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    )
    manifest = tmp_path / "signed-build-2.2.6.json"
    manifest.write_text(
        json.dumps(
            {
                "schema": "costflow.product_recovery_signed_build.v1",
                "ready": True,
                "release_version": "2.2.6",
                "binding": binding,
                "signer_thumbprint": "c" * 40,
                "full_gate": {
                    "status": "passed",
                    "path": str(gate.resolve()),
                    "sha256": _sha256(gate.read_bytes()),
                },
                "previous_feed": {
                    "path": str(previous_feed.resolve()),
                    "bytes": previous_feed.stat().st_size,
                    "sha256": _sha256(previous_feed_bytes),
                },
                "assets": assets,
                "remote_writes": False,
                "pfx_used": False,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return manifest, binding, asset_set_sha256, previous_feed_bytes, previous_full_name


class FakeRawStream:
    def __init__(self, value: bytes) -> None:
        self._value = value
        self._position = 0
        self.closed = False

    def read(self, size: int) -> bytes:
        chunk = self._value[self._position : self._position + size]
        self._position += len(chunk)
        return chunk

    def close(self) -> None:
        self.closed = True


class FakeBody:
    def __init__(self, value: bytes) -> None:
        self.raw = FakeRawStream(value)

    def get_raw_stream(self) -> FakeRawStream:
        return self.raw


class FakeCosClient:
    def __init__(self, value: bytes = b"immutable release bytes") -> None:
        self.value = value
        self.etag = '"etag-v1"'
        self.response_etag = self.etag
        self.reported_length = len(value)
        self.head_error: Exception | None = None
        self.get_error: Exception | None = None
        self.put_error: Exception | None = None
        self.objects: dict[str, bytes] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.bodies: list[FakeBody] = []
        self.uploaded_bodies: list[bytes] = []

    def head_object(self, **kwargs: Any) -> dict[str, str]:
        self.calls.append(("head", kwargs))
        if self.head_error is not None:
            raise self.head_error
        value = self.objects.get(kwargs["Key"], self.value)
        size = len(value) if kwargs["Key"] in self.objects else self.reported_length
        return {"ETag": self.etag, "Content-Length": str(size)}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("get", kwargs))
        if self.get_error is not None:
            raise self.get_error
        value = self.objects.get(kwargs["Key"], self.value)
        size = len(value) if kwargs["Key"] in self.objects else self.reported_length
        body = FakeBody(value)
        self.bodies.append(body)
        return {
            "ETag": self.response_etag,
            "Content-Length": str(size),
            "Body": body,
        }

    def put_object(self, **kwargs: Any) -> dict[str, str]:
        recorded = {key: value for key, value in kwargs.items() if key != "Body"}
        self.calls.append(("put", recorded))
        if self.put_error is not None:
            raise self.put_error
        self.uploaded_bodies.append(kwargs["Body"].read())
        return {"ETag": '"etag-uploaded"'}


class FakeSdkError(Exception):
    def __init__(self, status: int, sensitive_message: str) -> None:
        super().__init__(sensitive_message)
        self._status = status

    def get_status_code(self) -> int:
        return self._status


class FakeDestinationStore:
    def __init__(self, environment: str = "production") -> None:
        self.environment = environment
        self.remote_operations: list[str] = []

    def destination_identity(self, prefix: str) -> dict[str, str]:
        return {
            "provider": "tencent-cos",
            "environment": self.environment,
            "bucket": "release-bucket-123",
            "region": "ap-guangzhou",
            "prefix": prefix,
        }

    def public_readback_evidence(self, key: str) -> dict[str, str] | None:
        if self.environment != "production":
            return None
        name = key.rsplit("/", 1)[-1]
        cache_control = (
            "no-cache, no-store, max-age=0"
            if name == "releases.win.json"
            else "public, max-age=31536000, immutable"
        )
        return {
            "public_url_origin": "https://release-bucket-123.cos.ap-guangzhou.myqcloud.com",
            "cache_control": cache_control,
        }


class FakePublicResponse:
    def __init__(
        self,
        body: bytes,
        *,
        cache_control: str,
        status: int = 200,
        content_length: int | None = None,
        final_url: str | None = None,
    ) -> None:
        self._body = FakeRawStream(body)
        self.headers = {
            "Content-Length": str(len(body) if content_length is None else content_length),
            "Cache-Control": cache_control,
        }
        self.status = status
        self.final_url = final_url

    def read(self, size: int) -> bytes:
        return self._body.read(size)

    def close(self) -> None:
        self._body.close()

    def getcode(self) -> int:
        return self.status

    def geturl(self) -> str:
        assert self.final_url is not None
        return self.final_url


class FakePublicOpener:
    def __init__(self, *responses: FakePublicResponse) -> None:
        self.responses = list(responses)
        self.requests: list[Any] = []

    def __call__(self, request: Any) -> FakePublicResponse:
        self.requests.append(request)
        response = self.responses.pop(0)
        if response.final_url is None:
            response.final_url = request.full_url
        return response


def test_inspect_hashes_the_etag_bound_response_stream() -> None:
    module = _load_module()
    client = FakeCosClient()
    store = module.TencentCosObjectStore(client, "release-bucket-123")

    observed = store.inspect("stable/CostFlow-2.2.6-full.nupkg")

    assert observed == {"bytes": len(client.value), "sha256": _sha256(client.value)}
    assert client.calls == [
        (
            "head",
            {"Bucket": "release-bucket-123", "Key": "stable/CostFlow-2.2.6-full.nupkg"},
        ),
        (
            "get",
            {
                "Bucket": "release-bucket-123",
                "Key": "stable/CostFlow-2.2.6-full.nupkg",
                "IfMatch": '"etag-v1"',
            },
        ),
    ]
    assert client.bodies[0].raw.closed is True


def test_inspect_treats_head_404_as_missing() -> None:
    module = _load_module()
    client = FakeCosClient()
    client.head_error = FakeSdkError(404, "secret-id=do-not-print")
    store = module.TencentCosObjectStore(client, "release-bucket-123")

    assert store.inspect("missing.exe") is None
    assert [name for name, _kwargs in client.calls] == ["head"]


def test_inspect_fails_closed_on_head_403_without_sdk_details() -> None:
    module = _load_module()
    client = FakeCosClient()
    client.head_error = FakeSdkError(403, "secret-key=do-not-print")
    store = module.TencentCosObjectStore(client, "release-bucket-123")

    with pytest.raises(module.CosObjectStoreError, match="status 403") as caught:
        store.inspect("private.exe")

    assert "secret-key" not in str(caught.value)


def test_inspect_rejects_a_short_response_stream() -> None:
    module = _load_module()
    client = FakeCosClient(b"short")
    client.reported_length = 99
    store = module.TencentCosObjectStore(client, "release-bucket-123")

    with pytest.raises(module.CosObjectStoreError, match="short read"):
        store.inspect("truncated.exe")

    assert client.bodies[0].raw.closed is True


def test_inspect_rejects_etag_drift_between_head_and_get() -> None:
    module = _load_module()
    client = FakeCosClient()
    client.response_etag = '"etag-v2"'
    store = module.TencentCosObjectStore(client, "release-bucket-123")

    with pytest.raises(module.CosObjectStoreError, match="ETag changed"):
        store.inspect("drifted.exe")


def test_create_upload_is_atomic_and_marks_the_object_non_overwritable(tmp_path: Path) -> None:
    module = _load_module()
    client = FakeCosClient()
    store = module.TencentCosObjectStore(client, "release-bucket-123")
    source = tmp_path / "new-asset.exe"
    source.write_bytes(b"new signed bytes")

    store.upload_if_unchanged(source, "stable/new-asset.exe", expected_remote_sha256=None)

    assert client.calls == [
        (
            "put",
            {
                "Bucket": "release-bucket-123",
                "Key": "stable/new-asset.exe",
                "IfNoneMatch": "*",
                "Metadata": {"x-cos-forbid-overwrite": "true"},
                "CacheControl": "public, max-age=31536000, immutable",
            },
        )
    ]
    assert client.uploaded_bodies == [b"new signed bytes"]


def test_replace_upload_uses_the_etag_for_the_cached_expected_hash(tmp_path: Path) -> None:
    module = _load_module()
    client = FakeCosClient(b"old feed")
    store = module.TencentCosObjectStore(client, "release-bucket-123")
    observed = store.inspect("releases.win.json")
    source = tmp_path / "releases.win.json"
    source.write_bytes(b"new feed")

    store.upload_if_unchanged(
        source,
        "releases.win.json",
        expected_remote_sha256=observed["sha256"],
    )

    operation, kwargs = client.calls[-1]
    assert operation == "put"
    assert kwargs == {
        "Bucket": "release-bucket-123",
        "Key": "releases.win.json",
        "IfMatch": '"etag-v1"',
        "CacheControl": "no-cache, no-store, max-age=0",
    }
    assert client.uploaded_bodies == [b"new feed"]


@pytest.mark.parametrize("expected", ["0" * 64, "1" * 64])
def test_replace_upload_without_the_matching_inspection_cache_is_refused(
    tmp_path: Path, expected: str
) -> None:
    module = _load_module()
    client = FakeCosClient(b"old feed")
    store = module.TencentCosObjectStore(client, "release-bucket-123")
    if expected.startswith("1"):
        store.inspect("releases.win.json")
    source = tmp_path / "releases.win.json"
    source.write_bytes(b"new feed")

    with pytest.raises(module.CosObjectStoreError, match="inspection cache"):
        store.upload_if_unchanged(
            source,
            "releases.win.json",
            expected_remote_sha256=expected,
        )

    assert [name for name, _kwargs in client.calls].count("put") == 0


@pytest.mark.parametrize("status", [409, 412])
def test_conditional_upload_conflicts_fail_closed_without_sdk_details(
    tmp_path: Path, status: int
) -> None:
    module = _load_module()
    client = FakeCosClient()
    client.put_error = FakeSdkError(status, "secret-key=do-not-print")
    store = module.TencentCosObjectStore(client, "release-bucket-123")
    source = tmp_path / "new.exe"
    source.write_bytes(b"new bytes")

    with pytest.raises(module.CosObjectStoreError, match=f"status {status}") as caught:
        store.upload_if_unchanged(source, "new.exe", expected_remote_sha256=None)

    assert "secret-key" not in str(caught.value)


def test_readback_bypasses_cache_and_hashes_the_response_stream() -> None:
    module = _load_module()
    client = FakeCosClient(b"published release bytes")
    store = module.TencentCosObjectStore(client, "release-bucket-123")

    observed = store.readback("stable/published.exe", cache_bypass=True)

    assert observed["bytes"] == len(client.value)
    assert observed["sha256"] == _sha256(client.value)
    assert observed["cache_bypassed"] is True
    assert datetime.fromisoformat(observed["verified_at"].replace("Z", "+00:00")).tzinfo
    assert client.calls == [
        (
            "get",
            {
                "Bucket": "release-bucket-123",
                "Key": "stable/published.exe",
                "CacheControl": "no-cache",
            },
        )
    ]
    assert client.bodies[0].raw.closed is True


def test_readback_refuses_a_cacheable_request_without_calling_cos() -> None:
    module = _load_module()
    client = FakeCosClient()
    store = module.TencentCosObjectStore(client, "release-bucket-123")

    with pytest.raises(module.CosObjectStoreError, match="cache bypass"):
        store.readback("stable/published.exe", cache_bypass=False)

    assert client.calls == []


def test_readback_rejects_a_short_response_stream() -> None:
    module = _load_module()
    client = FakeCosClient(b"short")
    client.reported_length = 99
    store = module.TencentCosObjectStore(client, "release-bucket-123")

    with pytest.raises(module.CosObjectStoreError, match="short read"):
        store.readback("stable/truncated.exe", cache_bypass=True)


@pytest.mark.parametrize(
    ("key", "expected_cache_control"),
    [
        ("costflow/velopack/releases.win.json", "no-cache, no-store, max-age=0"),
        (
            "costflow/velopack/CostFlow 2.2.6 发布.exe",
            "public, max-age=31536000, immutable",
        ),
    ],
)
def test_production_readback_uses_public_https_with_cache_bypass_and_quoted_key(
    key: str,
    expected_cache_control: str,
) -> None:
    module = _load_module()
    body = b"public immutable bytes"
    response = FakePublicResponse(body, cache_control=expected_cache_control)
    opener = FakePublicOpener(response)
    sdk_client = FakeCosClient(b"credentialed response must not be used")
    store = module.TencentCosObjectStore(
        sdk_client,
        "release-bucket-123",
        region="ap-guangzhou",
        environment="production",
        public_opener=opener,
    )

    observed = store.readback(key, cache_bypass=True)

    assert observed["bytes"] == len(body)
    assert observed["sha256"] == _sha256(body)
    assert observed["cache_bypassed"] is True
    assert observed["public_url_origin"] == (
        "https://release-bucket-123.cos.ap-guangzhou.myqcloud.com"
    )
    assert observed["cache_control"] == expected_cache_control
    assert sdk_client.calls == []
    request = opener.requests[0]
    parsed = urllib.parse.urlsplit(request.full_url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "release-bucket-123.cos.ap-guangzhou.myqcloud.com"
    assert urllib.parse.unquote(parsed.path.lstrip("/")) == key
    cache_busters = urllib.parse.parse_qs(parsed.query).get("costflow_readback")
    assert cache_busters is not None and len(cache_busters) == 1 and cache_busters[0]
    request_headers = {name.casefold(): value for name, value in request.header_items()}
    assert request_headers["cache-control"] == "no-cache, no-store, max-age=0"
    assert request_headers["pragma"] == "no-cache"
    assert response._body.closed is True


@pytest.mark.parametrize(
    "response",
    [
        FakePublicResponse(
            b"redirect",
            cache_control="public, max-age=31536000, immutable",
            status=302,
        ),
        FakePublicResponse(
            b"redirected",
            cache_control="public, max-age=31536000, immutable",
            final_url="https://other.example.invalid/asset.exe",
        ),
    ],
)
def test_production_public_readback_refuses_redirects(response: FakePublicResponse) -> None:
    module = _load_module()
    opener = FakePublicOpener(response)
    store = module.TencentCosObjectStore(
        FakeCosClient(),
        "release-bucket-123",
        region="ap-guangzhou",
        environment="production",
        public_opener=opener,
    )

    with pytest.raises(module.CosObjectStoreError, match="status 302|redirect"):
        store.readback("stable/asset.exe", cache_bypass=True)

    assert response._body.closed is True


def test_production_public_readback_rejects_wrong_cache_policy() -> None:
    module = _load_module()
    response = FakePublicResponse(b"bytes", cache_control="public, max-age=60")
    store = module.TencentCosObjectStore(
        FakeCosClient(),
        "release-bucket-123",
        region="ap-guangzhou",
        environment="production",
        public_opener=FakePublicOpener(response),
    )

    with pytest.raises(module.CosObjectStoreError, match="cache policy"):
        store.readback("stable/asset.exe", cache_bypass=True)


def test_production_public_readback_rejects_short_content() -> None:
    module = _load_module()
    response = FakePublicResponse(
        b"short",
        content_length=99,
        cache_control="public, max-age=31536000, immutable",
    )
    store = module.TencentCosObjectStore(
        FakeCosClient(),
        "release-bucket-123",
        region="ap-guangzhou",
        environment="production",
        public_opener=FakePublicOpener(response),
    )

    with pytest.raises(module.CosObjectStoreError, match="short read"):
        store.readback("stable/asset.exe", cache_bypass=True)


def test_production_public_readback_uses_a_unique_query_for_each_request() -> None:
    module = _load_module()
    cache_control = "public, max-age=31536000, immutable"
    opener = FakePublicOpener(
        FakePublicResponse(b"bytes", cache_control=cache_control),
        FakePublicResponse(b"bytes", cache_control=cache_control),
    )
    store = module.TencentCosObjectStore(
        FakeCosClient(),
        "release-bucket-123",
        region="ap-guangzhou",
        environment="production",
        public_opener=opener,
    )

    store.readback("stable/asset.exe", cache_bypass=True)
    store.readback("stable/asset.exe", cache_bypass=True)

    queries = [urllib.parse.urlsplit(request.full_url).query for request in opener.requests]
    assert len(queries) == 2
    assert queries[0] != queries[1]


def test_production_public_readback_accepts_urllib_http_message_headers() -> None:
    module = _load_module()
    response = FakePublicResponse(
        b"bytes",
        cache_control="public, max-age=31536000, immutable",
    )
    headers = HTTPMessage()
    headers["Content-Length"] = "5"
    headers["Cache-Control"] = "public, max-age=31536000, immutable"
    response.headers = headers
    store = module.TencentCosObjectStore(
        FakeCosClient(),
        "release-bucket-123",
        region="ap-guangzhou",
        environment="production",
        public_opener=FakePublicOpener(response),
    )

    observed = store.readback("stable/asset.exe", cache_bypass=True)

    assert observed["sha256"] == _sha256(b"bytes")


@pytest.mark.parametrize(
    ("production", "expected_bucket", "expected_environment"),
    [
        (False, "staging-bucket-123", "staging"),
        (True, "production-bucket-123", "production"),
    ],
)
def test_phase9_factory_selects_bucket_and_enforces_safe_sdk_configuration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    production: bool,
    expected_bucket: str,
    expected_environment: str,
) -> None:
    module = _load_module()
    secret_id = "test-secret-id-never-log"
    secret_key = "test-secret-key-never-log"
    env_path = tmp_path / "phase9-cutover.env"
    env_path.write_text(
        "\n".join(
            [
                "PHASE9_COS_STAGING_BUCKET=staging-bucket-123",
                "PHASE9_COS_PROD_BUCKET=production-bucket-123",
                "PHASE9_COS_REGION=ap-guangzhou",
                f"PHASE9_COS_SECRET_ID={secret_id}",
                f"PHASE9_COS_SECRET_KEY={secret_key}",
            ]
        ),
        encoding="utf-8",
    )
    created: dict[str, Any] = {}

    class FakeConfig:
        def __init__(self, **kwargs: Any) -> None:
            created["config"] = kwargs

    class FakeSdkClient(FakeCosClient):
        def __init__(self, config: Any) -> None:
            super().__init__()
            created["client_config"] = config
            created["client"] = self

    monkeypatch.setitem(
        sys.modules,
        "qcloud_cos",
        SimpleNamespace(CosConfig=FakeConfig, CosS3Client=FakeSdkClient),
    )
    sdk_logger = logging.getLogger("qcloud_cos")
    old_level = sdk_logger.level
    for key in (
        "PHASE9_COS_STAGING_BUCKET",
        "PHASE9_COS_PROD_BUCKET",
        "PHASE9_COS_REGION",
        "PHASE9_COS_SECRET_ID",
        "PHASE9_COS_SECRET_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    try:
        store = module.from_phase9_env(env_path, production=production)
        configured_log_level = sdk_logger.level
        observed = store.inspect("proof.exe")
    finally:
        sdk_logger.setLevel(old_level)

    assert observed["sha256"] == _sha256(b"immutable release bytes")
    assert created["config"] == {
        "Region": "ap-guangzhou",
        "SecretId": secret_id,
        "SecretKey": secret_key,
        "Scheme": "https",
        "VerifySSL": True,
        "AllowRedirects": False,
    }
    assert created["client_config"] is not None
    assert created["client"].calls[0][1]["Bucket"] == expected_bucket
    assert store.destination_identity("/costflow/velopack/") == {
        "provider": "tencent-cos",
        "environment": expected_environment,
        "bucket": expected_bucket,
        "region": "ap-guangzhou",
        "prefix": "costflow/velopack",
    }
    assert all(
        os.environ.get(key) is None
        for key in (
            "PHASE9_COS_STAGING_BUCKET",
            "PHASE9_COS_PROD_BUCKET",
            "PHASE9_COS_REGION",
            "PHASE9_COS_SECRET_ID",
            "PHASE9_COS_SECRET_KEY",
        )
    )
    assert configured_log_level == logging.WARNING
    assert sdk_logger.level == old_level


def test_phase9_factory_reports_missing_names_without_secret_values(
    tmp_path: Path,
) -> None:
    module = _load_module()
    env_path = tmp_path / "phase9-cutover.env"
    env_path.write_text(
        "PHASE9_COS_STAGING_BUCKET=staging-bucket-123\n"
        "PHASE9_COS_REGION=ap-guangzhou\n"
        "PHASE9_COS_SECRET_ID=secret-id-never-print\n",
        encoding="utf-8",
    )

    with pytest.raises(module.CosObjectStoreError, match="PHASE9_COS_SECRET_KEY") as caught:
        module.from_phase9_env(env_path, production=False)

    assert "secret-id-never-print" not in str(caught.value)


def test_phase9_factory_sanitizes_sdk_construction_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_module()
    env_path = tmp_path / "phase9-cutover.env"
    env_path.write_text(
        "PHASE9_COS_PROD_BUCKET=production-bucket-123\n"
        "PHASE9_COS_REGION=ap-guangzhou\n"
        "PHASE9_COS_SECRET_ID=secret-id-never-print\n"
        "PHASE9_COS_SECRET_KEY=secret-key-never-print\n",
        encoding="utf-8",
    )

    class ExplodingConfig:
        def __init__(self, **_kwargs: Any) -> None:
            raise RuntimeError("secret-key-never-print")

    monkeypatch.setitem(
        sys.modules,
        "qcloud_cos",
        SimpleNamespace(CosConfig=ExplodingConfig, CosS3Client=object),
    )

    with pytest.raises(module.CosObjectStoreError, match="SDK initialization failed") as caught:
        module.from_phase9_env(env_path, production=True)

    assert "secret-key-never-print" not in str(caught.value)


def test_feed_baseline_binds_signed_build_to_no_cache_225_feed(
    tmp_path: Path,
) -> None:
    module = _load_module()
    signed_build, binding, asset_set_sha256, feed, remote_baseline_name = _signed_build(
        tmp_path
    )
    baseline_bytes = b"baseline_full_nupkg bytes"
    client = FakeCosClient()
    client.objects = {
        "costflow/velopack/releases.win.json": feed,
        f"costflow/velopack/{remote_baseline_name}": baseline_bytes,
    }
    store = module.TencentCosObjectStore(
        client,
        "release-bucket-123",
        region="ap-guangzhou",
        environment="production",
    )
    output = tmp_path / "feed-baseline-2.2.6.json"

    receipt = module.create_feed_baseline(
        signed_build_path=signed_build,
        object_store=store,
        prefix="costflow/velopack",
        output_path=output,
    )

    assert receipt["schema"] == "costflow.product_recovery_feed_baseline.v1"
    assert receipt["ready"] is True
    assert receipt["terminal_status"] == "passed"
    assert receipt["release_version"] == "2.2.6"
    assert receipt["previous_release_version"] == "2.2.5"
    assert receipt["binding"] == binding
    assert receipt["asset_set_sha256"] == asset_set_sha256
    assert receipt["destination"] == {
        "provider": "tencent-cos",
        "environment": "production",
        "bucket": "release-bucket-123",
        "region": "ap-guangzhou",
        "prefix": "costflow/velopack",
    }
    assert receipt["remote_key"] == "costflow/velopack/releases.win.json"
    assert receipt["feed_sha256"] == _sha256(feed)
    assert receipt["feed_bytes"] == len(feed)
    assert receipt["cache_bypassed"] is True
    assert receipt["remote_writes"] is False
    assert receipt["baseline_full_nupkg"] == {
        "name": remote_baseline_name,
        "remote_key": f"costflow/velopack/{remote_baseline_name}",
        "bytes": len(baseline_bytes),
        "sha256": _sha256(baseline_bytes),
        "cache_bypassed": True,
        "verified_at": receipt["baseline_full_nupkg"]["verified_at"],
    }
    assert json.loads(output.read_text(encoding="utf-8")) == receipt
    assert client.calls == [
        (
            "get",
            {
                "Bucket": "release-bucket-123",
                "Key": "costflow/velopack/releases.win.json",
                "CacheControl": "no-cache",
            },
        ),
        (
            "get",
            {
                "Bucket": "release-bucket-123",
                "Key": f"costflow/velopack/{remote_baseline_name}",
                "CacheControl": "no-cache",
            },
        ),
    ]
    signed_descriptor, _validated_binding, assets, _validated_asset_set = (
        module.release_226_tail._validate_signed_build(signed_build)
    )
    validated = module.release_226_tail._validate_feed_baseline(
        output,
        binding=binding,
        asset_set_sha256=asset_set_sha256,
        signed_build=signed_descriptor,
        assets=assets,
    )
    assert validated["feed_sha256"] == _sha256(feed)


@pytest.mark.parametrize(
    "assets",
    [
        [{"PackageId": "CostFlow", "Version": "2.2.6", "Type": "Full"}],
        [{"PackageId": "CostFlow", "Version": "2.2.5", "Type": "Delta"}],
    ],
)
def test_feed_baseline_rejects_a_feed_that_is_not_current_full_225(
    tmp_path: Path,
    assets: list[dict[str, str]],
) -> None:
    module = _load_module()
    signed_build, _binding, _asset_set_sha256, _feed, _remote_name = _signed_build(tmp_path)
    client = FakeCosClient(json.dumps({"Assets": assets}).encode())
    store = module.TencentCosObjectStore(
        client,
        "release-bucket-123",
        region="ap-guangzhou",
        environment="production",
    )
    output = tmp_path / "feed-baseline-2.2.6.json"

    with pytest.raises(module.CosObjectStoreError, match="current release"):
        module.create_feed_baseline(
            signed_build_path=signed_build,
            object_store=store,
            prefix="costflow/velopack",
            output_path=output,
        )

    assert output.exists() is False


def test_feed_baseline_rejects_a_remote_225_full_package_mismatch(tmp_path: Path) -> None:
    module = _load_module()
    signed_build, _binding, _asset_set_sha256, feed, remote_baseline_name = _signed_build(
        tmp_path
    )
    client = FakeCosClient()
    client.objects = {
        "costflow/velopack/releases.win.json": feed,
        f"costflow/velopack/{remote_baseline_name}": b"wrong baseline bytes",
    }
    store = module.TencentCosObjectStore(
        client,
        "release-bucket-123",
        region="ap-guangzhou",
        environment="production",
    )

    with pytest.raises(module.CosObjectStoreError, match="full package"):
        module.create_feed_baseline(
            signed_build_path=signed_build,
            object_store=store,
            prefix="costflow/velopack",
        )


def test_feed_baseline_rejects_an_unsafe_full_package_filename(tmp_path: Path) -> None:
    module = _load_module()
    signed_build, _binding, _asset_set_sha256, _feed, _remote_name = _signed_build(tmp_path)
    baseline_bytes = b"baseline_full_nupkg bytes"
    feed = json.dumps(
        {
            "Assets": [
                {
                    "PackageId": "CostFlow",
                    "Version": "2.2.5",
                    "Type": "Full",
                    "FileName": "../CostFlow-2.2.5-evil-full.nupkg",
                    "Size": len(baseline_bytes),
                    "SHA256": _sha256(baseline_bytes),
                },
            ]
        }
    ).encode()
    client = FakeCosClient(feed)
    store = module.TencentCosObjectStore(
        client,
        "release-bucket-123",
        region="ap-guangzhou",
        environment="production",
    )

    with pytest.raises(module.CosObjectStoreError, match="filename"):
        module.create_feed_baseline(
            signed_build_path=signed_build,
            object_store=store,
            prefix="costflow/velopack",
        )

    assert [kwargs["Key"] for name, kwargs in client.calls if name == "get"] == [
        "costflow/velopack/releases.win.json"
    ]


def test_cli_defaults_to_staging_dry_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_module()
    env_path = tmp_path / "phase9.env"
    manifest_path = tmp_path / "prepared.json"
    output_path = tmp_path / "plan.json"
    object_store = FakeDestinationStore("staging")
    observed: dict[str, Any] = {}

    def fake_factory(path: Path, *, production: bool) -> object:
        observed["factory"] = (path, production)
        return object_store

    def fake_promote_assets(prepared_manifest_path: Path, **kwargs: Any) -> dict[str, Any]:
        observed["tail"] = (prepared_manifest_path, kwargs)
        return {"schema": "promotion-plan", "remote_writes": False}

    monkeypatch.setattr(module, "from_phase9_env", fake_factory)
    monkeypatch.setattr(
        module.release_226_tail,
        "load_prepared_manifest",
        lambda _path: {"destination": object_store.destination_identity("stable")},
    )
    monkeypatch.setattr(module.release_226_tail, "promote_assets", fake_promote_assets)

    result = module.main(
        [
            "promote",
            "--phase9-env",
            str(env_path),
            "--target",
            "staging",
            "--prepared-manifest",
            str(manifest_path),
            "--prefix",
            "stable",
            "--json-out",
            str(output_path),
        ]
    )

    assert result == 0
    assert observed["factory"] == (env_path, False)
    forwarded_manifest, kwargs = observed["tail"]
    assert forwarded_manifest == manifest_path
    assert kwargs == {
        "object_store": object_store,
        "prefix": "stable",
        "apply": False,
        "confirmation": None,
    }
    written = json.loads(output_path.read_text(encoding="utf-8"))
    assert written["destination"] == object_store.destination_identity("stable")
    assert written["remote_writes"] is False


def test_cli_refuses_destination_mismatch_before_any_remote_preflight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_module()
    env_path = tmp_path / "phase9.env"
    manifest_path = tmp_path / "prepared.json"
    output_path = tmp_path / "plan.json"
    object_store = FakeDestinationStore("staging")
    promote_called = False

    monkeypatch.setattr(
        module,
        "from_phase9_env",
        lambda _path, *, production: object_store,
    )
    monkeypatch.setattr(
        module.release_226_tail,
        "load_prepared_manifest",
        lambda _path: {
            "destination": {
                **object_store.destination_identity("stable"),
                "environment": "production",
            }
        },
    )

    def unexpected_promote(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal promote_called
        promote_called = True
        return {}

    monkeypatch.setattr(module.release_226_tail, "promote_assets", unexpected_promote)

    with pytest.raises(module.CosObjectStoreError, match="destination"):
        module.main(
            [
                "promote",
                "--phase9-env",
                str(env_path),
                "--target",
                "staging",
                "--prepared-manifest",
                str(manifest_path),
                "--prefix",
                "stable",
                "--json-out",
                str(output_path),
            ]
        )

    assert promote_called is False
    assert object_store.remote_operations == []
    assert output_path.exists() is False


def test_direct_script_cli_entrypoint_loads_without_network() -> None:
    result = subprocess.run(
        [sys.executable, str(MODULE_PATH), "--help"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "baseline" in result.stdout
    assert "promote" in result.stdout


def test_cli_baseline_builds_the_executable_prepare_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_module()
    env_path = tmp_path / "phase9.env"
    signed_build = tmp_path / "signed-build.json"
    output_path = tmp_path / "feed-baseline.json"
    object_store = FakeDestinationStore()
    observed: dict[str, Any] = {}

    monkeypatch.setattr(
        module,
        "from_phase9_env",
        lambda path, *, production: (
            observed.update(factory=(path, production)) or object_store
        ),
    )

    def fake_create_feed_baseline(**kwargs: Any) -> dict[str, Any]:
        observed["baseline"] = kwargs
        return {"ready": True}

    monkeypatch.setattr(module, "create_feed_baseline", fake_create_feed_baseline)

    result = module.main(
        [
            "baseline",
            "--phase9-env",
            str(env_path),
            "--target",
            "prod",
            "--signed-build",
            str(signed_build),
            "--prefix",
            "costflow/velopack",
            "--json-out",
            str(output_path),
        ]
    )

    assert result == 0
    assert observed["factory"] == (env_path, True)
    assert observed["baseline"] == {
        "signed_build_path": signed_build,
        "object_store": object_store,
        "prefix": "costflow/velopack",
        "output_path": output_path,
    }


def test_cli_forwards_production_apply_and_confirmation_to_the_tail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_module()
    env_path = tmp_path / "phase9.env"
    manifest_path = tmp_path / "prepared.json"
    output_path = tmp_path / "receipt.json"
    object_store = FakeDestinationStore()
    observed: dict[str, Any] = {}

    monkeypatch.setattr(
        module,
        "from_phase9_env",
        lambda path, *, production: (
            observed.update(factory=(path, production)) or object_store
        ),
    )

    def fake_promote_assets(prepared_manifest_path: Path, **kwargs: Any) -> dict[str, Any]:
        observed["tail"] = (prepared_manifest_path, kwargs)
        return {
            "schema": "feed-readback",
            "remote_writes": True,
            "asset_readbacks": [
                {"name": "asset.exe", "remote_key": "asset.exe"},
                {"name": "releases.win.json", "remote_key": "releases.win.json"},
            ],
            "feed_readback": {"remote_key": "releases.win.json"},
        }

    monkeypatch.setattr(module.release_226_tail, "promote_assets", fake_promote_assets)
    monkeypatch.setattr(
        module.release_226_tail,
        "load_prepared_manifest",
        lambda _path: {"destination": object_store.destination_identity("")},
    )

    result = module.main(
        [
            "promote",
            "--phase9-env",
            str(env_path),
            "--target",
            "prod",
            "--prepared-manifest",
            str(manifest_path),
            "--apply",
            "--confirm",
            "PROMOTE COSTFLOW 2.2.6 FEED LAST",
            "--json-out",
            str(output_path),
        ]
    )

    assert result == 0
    assert observed["factory"] == (env_path, True)
    forwarded_manifest, kwargs = observed["tail"]
    assert forwarded_manifest == manifest_path
    assert kwargs == {
        "object_store": object_store,
        "prefix": "",
        "apply": True,
        "confirmation": "PROMOTE COSTFLOW 2.2.6 FEED LAST",
    }
    written = json.loads(output_path.read_text(encoding="utf-8"))
    assert written["destination"] == object_store.destination_identity("")
    assert written["remote_writes"] is True
    assert written["public_url_origin"] == (
        "https://release-bucket-123.cos.ap-guangzhou.myqcloud.com"
    )
    assert written["cache_control"] == {
        "feed": "no-cache, no-store, max-age=0",
        "versioned_assets": "public, max-age=31536000, immutable",
    }
    assert written["asset_readbacks"][0]["cache_control"] == (
        "public, max-age=31536000, immutable"
    )
    assert written["asset_readbacks"][1]["cache_control"] == (
        "no-cache, no-store, max-age=0"
    )
    assert written["feed_readback"]["cache_control"] == "no-cache, no-store, max-age=0"
