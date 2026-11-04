#!/usr/bin/env python3
"""Tencent COS adapter for the explicitly selected CostFlow release tail."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import re
import ssl
import sys
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    from scripts import release_226_tail
except ImportError:  # Direct ``python scripts/release_226_cos.py`` execution.
    import release_226_tail  # type: ignore[no-redef]


_CHUNK_SIZE = 1024 * 1024
FEED_CACHE_CONTROL = "no-cache, no-store, max-age=0"
IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"


class CosObjectStoreError(RuntimeError):
    """Sanitized, fail-closed COS release operation error."""


def _status_code(exc: BaseException) -> int | None:
    getter = getattr(exc, "get_status_code", None)
    if not callable(getter):
        return None
    try:
        return int(getter())
    except Exception:
        return None


def _sdk_error(operation: str, exc: BaseException) -> CosObjectStoreError:
    if isinstance(exc, CosObjectStoreError):
        return exc
    status = _status_code(exc)
    suffix = f" (status {status})" if status is not None else ""
    return CosObjectStoreError(f"COS {operation} failed{suffix}")


def _header(response: Any, name: str) -> str:
    items = getattr(response, "items", None)
    if not callable(items):
        raise ValueError("COS response headers are invalid")
    wanted = name.casefold()
    for key, value in items():
        if str(key).casefold() == wanted:
            return str(value).strip()
    raise ValueError(f"COS response is missing {name}")


def _content_length(response: Any) -> int:
    try:
        value = int(_header(response, "Content-Length"))
    except (TypeError, ValueError):
        raise CosObjectStoreError("COS response has an invalid Content-Length") from None
    if value < 0:
        raise CosObjectStoreError("COS response has an invalid Content-Length")
    return value


def _close_body(response: Mapping[str, Any]) -> None:
    body = response.get("Body")
    getter = getattr(body, "get_raw_stream", None)
    if not callable(getter):
        return
    try:
        raw = getter()
        close = getattr(raw, "close", None)
        if callable(close):
            close()
    except Exception:
        return


def _consume_body(
    response: Mapping[str, Any], *, capture: bool = False
) -> tuple[int, str, bytes | None]:
    body = response.get("Body")
    if body is None or not hasattr(body, "get_raw_stream"):
        raise ValueError("COS response body is not streamable")
    raw = body.get_raw_stream()
    digest = hashlib.sha256()
    captured = bytearray() if capture else None
    size = 0
    try:
        while chunk := raw.read(_CHUNK_SIZE):
            digest.update(chunk)
            size += len(chunk)
            if captured is not None:
                captured.extend(chunk)
    finally:
        close = getattr(raw, "close", None)
        if callable(close):
            close()
    return size, digest.hexdigest(), bytes(captured) if captured is not None else None


def _hash_body(response: Mapping[str, Any]) -> tuple[int, str]:
    size, sha256, _content = _consume_body(response)
    return size, sha256


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
    except OSError:
        raise CosObjectStoreError("feed baseline output could not be created") from None


def _cache_control_for_key(key: str) -> str:
    name = str(key).rsplit("/", 1)[-1]
    return FEED_CACHE_CONTROL if name == release_226_tail.FEED_NAME else IMMUTABLE_CACHE_CONTROL


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def _default_public_opener() -> Any:
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        _NoRedirectHandler(),
    )

    def open_request(request: urllib.request.Request) -> Any:
        return opener.open(request, timeout=60)

    return open_request


def _cache_directives(value: str) -> set[str]:
    return {part.strip().casefold() for part in value.split(",") if part.strip()}


class TencentCosObjectStore:
    """Exclusive-lock :mod:`qcloud_cos` implementation of release-tail ObjectStore."""

    def __init__(
        self,
        client: Any,
        bucket: str,
        *,
        region: str | None = None,
        environment: str | None = None,
        public_opener: Any | None = None,
    ) -> None:
        self._client = client
        self._bucket = str(bucket).strip()
        if not self._bucket:
            raise ValueError("COS bucket is required")
        self._region = str(region or "").strip()
        self._environment = str(environment or "").strip()
        self._public_opener = public_opener
        self._inspection_cache: dict[str, dict[str, Any]] = {}
        self._public_readbacks: dict[str, dict[str, str]] = {}
        self._owned_locks: dict[str, bytes] = {}
        self._release_attempted: set[tuple[str, bytes]] = set()
        self._strict_transport = False
        send_request = getattr(client, "send_request", None)
        if callable(send_request):
            # put_object/delete_object discard status and return only headers.
            # Check the real HTTP response before that lossy SDK conversion.
            client._retry = 0

            def strict_send(method: str, *args: Any, **kwargs: Any) -> Any:
                response = send_request(method, *args, **kwargs)
                expected = {"PUT": 200, "DELETE": 204, "GET": 200, "HEAD": 200}.get(method.upper())
                if expected is not None and getattr(response, "status_code", None) != expected:
                    status = getattr(response, "status_code", "unknown")
                    raise CosObjectStoreError(f"COS {method} failed (status {status})")
                return response

            client.send_request = strict_send
            self._strict_transport = True

    def _lock_bytes(self, key: str, owner: Mapping[str, Any]) -> bytes:
        try:
            destination = dict(owner["destination"])
            if destination != self.destination_identity(destination["prefix"]):
                raise ValueError("destination")
            if key != release_226_tail._remote_key(destination["prefix"], release_226_tail.PROMOTION_LOCK_NAME):
                raise ValueError("key")
            if owner.get("schema") != "costflow.release_promotion_lock.v1":
                raise ValueError("schema")
            if re.fullmatch(r"[0-9a-f]{32}", str(owner.get("nonce", ""))) is None:
                raise ValueError("nonce")
            for field in ("previous_feed_sha256", "target_feed_sha256", "prepared_manifest_sha256"):
                release_226_tail._require_hex(owner.get(field), 64, field=field)
            binding = owner["binding"]
            for field, length in (("commit", 40), ("tree", 40), ("source_archive_sha256", 64)):
                release_226_tail._require_hex(binding.get(field), length, field=field)
            return json.dumps(dict(owner), sort_keys=True, separators=(",", ":")).encode("utf-8")
        except (KeyError, TypeError, ValueError):
            raise CosObjectStoreError("COS promotion lock identity is invalid") from None

    def acquire_lock(self, key: str, owner: Mapping[str, Any]) -> None:
        content = self._lock_bytes(key, owner)
        if not self._strict_transport or key in self._owned_locks:
            raise CosObjectStoreError("COS promotion lock acquisition is unavailable")
        # Forbid-overwrite does not protect a versioned bucket. Absence of
        # Status is the provider's never-enabled state, not Suspended.
        try:
            versioning = self._client.get_bucket_versioning(Bucket=self._bucket)
        except Exception:
            raise CosObjectStoreError("COS bucket versioning could not be verified") from None
        if not isinstance(versioning, Mapping) or "Status" in versioning:
            raise CosObjectStoreError("COS bucket versioning must be never enabled")
        try:
            self._client.put_object(
                Bucket=self._bucket, Key=key, Body=io.BytesIO(content),
                IfNoneMatch="*", Metadata={"x-cos-forbid-overwrite": "true"},
                CacheControl=FEED_CACHE_CONTROL,
            )
        except Exception as exc:
            raise _sdk_error("promotion lock acquisition", exc) from None
        _descriptor, actual = self._readback(key, cache_bypass=True, capture=True)
        if actual != content:
            raise CosObjectStoreError("COS promotion lock owner readback mismatch")
        self._owned_locks[key] = content

    def assert_lock_owned(self, key: str, owner: Mapping[str, Any]) -> None:
        content = self._lock_bytes(key, owner)
        if self._owned_locks.get(key) != content or (key, content) in self._release_attempted:
            raise CosObjectStoreError("COS promotion lock is not owned or release was attempted")
        _descriptor, actual = self._readback(key, cache_bypass=True, capture=True)
        if actual != content:
            raise CosObjectStoreError("COS promotion lock ownership lost")

    def release_lock(self, key: str, owner: Mapping[str, Any]) -> None:
        self.assert_lock_owned(key, owner)
        content = self._owned_locks[key]
        # Mark before dispatch. A timeout may have deleted the lock; retrying
        # could delete a newer owner, so this capability is strictly one-shot.
        self._release_attempted.add((key, content))
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except Exception as exc:
            raise _sdk_error("promotion lock release outcome uncertain; do not retry", exc) from None
        del self._owned_locks[key]

    def destination_identity(self, prefix: str) -> dict[str, str]:
        """Return the non-secret destination authority bound into receipts."""

        if not self._region or self._environment not in {"staging", "production"}:
            raise CosObjectStoreError("COS destination identity is incomplete")
        remote_feed = release_226_tail._remote_key(prefix, release_226_tail.FEED_NAME)
        suffix = release_226_tail.FEED_NAME
        normalized_prefix = remote_feed[: -len(suffix)].rstrip("/")
        return {
            "provider": "tencent-cos",
            "environment": self._environment,
            "bucket": self._bucket,
            "region": self._region,
            "prefix": normalized_prefix,
        }

    def inspect(self, key: str) -> Mapping[str, Any] | None:
        try:
            head = self._client.head_object(Bucket=self._bucket, Key=key)
        except Exception as exc:
            if _status_code(exc) == 404:
                self._inspection_cache.pop(key, None)
                return None
            raise _sdk_error("inspect", exc) from None
        try:
            etag = _header(head, "ETag")
            head_size = _content_length(head)
        except (TypeError, ValueError, CosObjectStoreError):
            raise CosObjectStoreError("COS inspect response is invalid") from None
        try:
            response = self._client.get_object(
                Bucket=self._bucket,
                Key=key,
                IfMatch=etag,
            )
        except Exception as exc:
            raise _sdk_error("inspect read", exc) from None
        try:
            response_etag = _header(response, "ETag")
            response_size = _content_length(response)
        except (TypeError, ValueError, CosObjectStoreError):
            _close_body(response)
            raise CosObjectStoreError("COS inspect read response is invalid") from None
        if response_etag != etag:
            _close_body(response)
            raise CosObjectStoreError("COS object ETag changed during inspection")
        try:
            size, sha256 = _hash_body(response)
        except Exception:
            raise CosObjectStoreError("COS inspect read stream failed") from None
        if size != response_size or size != head_size:
            raise CosObjectStoreError("COS inspect short read")
        self._inspection_cache[key] = {"etag": etag, "sha256": sha256, "bytes": size}
        return {"bytes": size, "sha256": sha256}

    def upload_if_unchanged(
        self,
        source: Path,
        key: str,
        *,
        expected_remote_sha256: str | None,
    ) -> None:
        source_path = Path(source).resolve()
        if not self._strict_transport:
            raise CosObjectStoreError("COS upload requires a status-preserving transport")
        if not source_path.is_file():
            raise CosObjectStoreError("COS upload source is missing")
        headers: dict[str, Any] = {"CacheControl": _cache_control_for_key(key)}
        if expected_remote_sha256 is None:
            if key.rsplit("/", 1)[-1] == release_226_tail.FEED_NAME:
                raise CosObjectStoreError("COS feed creation is forbidden; an owned lock and prior feed are required")
            headers["IfNoneMatch"] = "*"
            headers["Metadata"] = {"x-cos-forbid-overwrite": "true"}
        else:
            if key.rsplit("/", 1)[-1] != release_226_tail.FEED_NAME:
                raise CosObjectStoreError("COS immutable payload replacement is forbidden")
            expected = str(expected_remote_sha256).strip().lower()
            cached = self._inspection_cache.get(key)
            if cached is None or str(cached.get("sha256")).lower() != expected:
                raise CosObjectStoreError(
                    "COS replacement refused: expected hash is not bound to the inspection cache"
                )
            etag = str(cached.get("etag") or "").strip()
            if not etag:
                raise CosObjectStoreError("COS replacement refused: inspection cache has no ETag")
            prefix = key.rpartition("/")[0]
            lock_key = release_226_tail._remote_key(prefix, release_226_tail.PROMOTION_LOCK_NAME)
            content = self._owned_locks.get(lock_key)
            if content is None:
                raise CosObjectStoreError("COS feed replacement requires the owned channel lock")
            owner = json.loads(content)
            self.assert_lock_owned(lock_key, owner)
            if expected != owner["previous_feed_sha256"]:
                raise CosObjectStoreError("COS feed expected hash is not bound to the lock")
            if release_226_tail._sha256(source_path) != owner["target_feed_sha256"]:
                raise CosObjectStoreError("COS feed target hash is not bound to the lock")
            current = self.inspect(key)
            if current is None or current["sha256"] != expected:
                raise CosObjectStoreError("COS feed changed while holding the promotion lock")
            self.assert_lock_owned(lock_key, owner)
        try:
            with source_path.open("rb") as body:
                self._client.put_object(
                    Bucket=self._bucket,
                    Body=body,
                    Key=key,
                    **headers,
                )
        except Exception as exc:
            status = _status_code(exc)
            operation = "conditional upload rejected" if status in {409, 412} else "upload"
            raise _sdk_error(operation, exc) from None
        self._inspection_cache.pop(key, None)

    def _readback(
        self, key: str, *, cache_bypass: bool, capture: bool
    ) -> tuple[dict[str, Any], bytes | None]:
        if cache_bypass is not True:
            raise CosObjectStoreError("COS readback requires cache bypass")
        try:
            response = self._client.get_object(
                Bucket=self._bucket,
                Key=key,
                CacheControl="no-cache",
            )
        except Exception as exc:
            raise _sdk_error("readback", exc) from None
        try:
            response_size = _content_length(response)
        except (TypeError, ValueError, CosObjectStoreError):
            _close_body(response)
            raise CosObjectStoreError("COS readback response is invalid") from None
        try:
            size, sha256, content = _consume_body(response, capture=capture)
        except Exception:
            raise CosObjectStoreError("COS readback stream failed") from None
        if size != response_size:
            raise CosObjectStoreError("COS readback short read")
        return {
            "bytes": size,
            "sha256": sha256,
            "cache_bypassed": True,
            "verified_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }, content

    def readback(self, key: str, *, cache_bypass: bool) -> Mapping[str, Any]:
        if self._environment == "production":
            return self._public_readback(key, cache_bypass=cache_bypass)
        descriptor, _content = self._readback(key, cache_bypass=cache_bypass, capture=False)
        return descriptor

    def _public_origin(self) -> str:
        if (
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", self._bucket) is None
            or re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", self._region) is None
        ):
            raise CosObjectStoreError("COS public destination hostname is invalid")
        return f"https://{self._bucket}.cos.{self._region}.myqcloud.com"

    def _public_readback(self, key: str, *, cache_bypass: bool) -> Mapping[str, Any]:
        if cache_bypass is not True:
            raise CosObjectStoreError("COS public readback requires cache bypass")
        origin = self._public_origin()
        encoded_key = urllib.parse.quote(str(key), safe="/")
        query = urllib.parse.urlencode({"costflow_readback": uuid.uuid4().hex})
        url = f"{origin}/{encoded_key}?{query}"
        request = urllib.request.Request(
            url,
            headers={
                "Cache-Control": FEED_CACHE_CONTROL,
                "Pragma": "no-cache",
            },
            method="GET",
        )
        opener = self._public_opener or _default_public_opener()
        try:
            response = opener(request)
        except Exception as exc:
            raise _sdk_error("public readback", exc) from None
        try:
            getcode = getattr(response, "getcode", None)
            status = int(getcode() if callable(getcode) else getattr(response, "status", 0))
            geturl = getattr(response, "geturl", None)
            final_url = str(geturl() if callable(geturl) else "")
            if status != 200:
                raise CosObjectStoreError(f"COS public readback failed (status {status})")
            if final_url != url:
                raise CosObjectStoreError("COS public readback redirect was refused")
            headers = getattr(response, "headers", None)
            if not callable(getattr(headers, "items", None)):
                raise CosObjectStoreError("COS public readback response headers are invalid")
            expected_size = _content_length(headers)
            expected_cache = _cache_control_for_key(key)
            observed_cache = _header(headers, "Cache-Control")
            if _cache_directives(observed_cache) != _cache_directives(expected_cache):
                raise CosObjectStoreError("COS public readback cache policy mismatch")
            digest = hashlib.sha256()
            size = 0
            while chunk := response.read(_CHUNK_SIZE):
                digest.update(chunk)
                size += len(chunk)
            if size != expected_size:
                raise CosObjectStoreError("COS public readback short read")
        except CosObjectStoreError:
            raise
        except Exception:
            raise CosObjectStoreError("COS public readback response is invalid") from None
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        evidence = {
            "public_url_origin": origin,
            "cache_control": expected_cache,
        }
        self._public_readbacks[key] = evidence
        return {
            "bytes": size,
            "sha256": digest.hexdigest(),
            "cache_bypassed": True,
            "verified_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            **evidence,
        }

    def public_readback_evidence(self, key: str) -> dict[str, str] | None:
        evidence = self._public_readbacks.get(key)
        return None if evidence is None else dict(evidence)

    def _readback_bytes(self, key: str) -> tuple[dict[str, Any], bytes]:
        descriptor, content = self._readback(key, cache_bypass=True, capture=True)
        if content is None:
            raise CosObjectStoreError("COS feed readback content is unavailable")
        return descriptor, content


def _read_phase9_env(path: Path) -> dict[str, str]:
    resolved = Path(path).resolve()
    try:
        lines = resolved.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        raise CosObjectStoreError("Phase 9 COS environment file is unreadable") from None
    values: dict[str, str] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, _, value = stripped.partition("=")
        values[name.strip()] = value.strip()
    return values


def from_phase9_env(path: Path, *, production: bool) -> TencentCosObjectStore:
    """Build a TLS-strict COS adapter without exporting secrets to the process."""

    values = _read_phase9_env(path)
    bucket_name = "PHASE9_COS_PROD_BUCKET" if production else "PHASE9_COS_STAGING_BUCKET"
    required = (
        bucket_name,
        "PHASE9_COS_REGION",
        "PHASE9_COS_SECRET_ID",
        "PHASE9_COS_SECRET_KEY",
    )
    missing = [name for name in required if not values.get(name)]
    if missing:
        raise CosObjectStoreError(
            "Phase 9 COS environment is missing required names: " + ", ".join(missing)
        )
    logging.getLogger("qcloud_cos").setLevel(logging.WARNING)
    try:
        from qcloud_cos import CosConfig, CosS3Client

        config = CosConfig(
            Region=values["PHASE9_COS_REGION"],
            SecretId=values["PHASE9_COS_SECRET_ID"],
            SecretKey=values["PHASE9_COS_SECRET_KEY"],
            Scheme="https",
            VerifySSL=True,
            AllowRedirects=False,
        )
        client = CosS3Client(config, retry=0)
    except Exception:
        raise CosObjectStoreError("COS SDK initialization failed") from None
    return TencentCosObjectStore(
        client,
        values[bucket_name],
        region=values["PHASE9_COS_REGION"],
        environment="production" if production else "staging",
    )


def _validate_previous_feed(content: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(content.decode("utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError):
        raise CosObjectStoreError("COS feed baseline is not valid JSON") from None
    if not isinstance(payload, Mapping) or not isinstance(payload.get("Assets"), list):
        raise CosObjectStoreError("COS feed baseline has no asset list")
    versions: list[tuple[int, int, int]] = []
    current_full: list[Mapping[str, Any]] = []
    for raw in payload["Assets"]:
        if not isinstance(raw, Mapping):
            raise CosObjectStoreError("COS feed baseline contains an invalid asset")
        if raw.get("PackageId") != "CostFlow":
            continue
        version_text = str(raw.get("Version") or "").strip()
        match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version_text)
        if match is None:
            raise CosObjectStoreError("COS feed baseline contains an invalid CostFlow version")
        version = tuple(int(part) for part in match.groups())
        versions.append(version)
        if version_text == release_226_tail.PREVIOUS_VERSION and raw.get("Type") == "Full":
            current_full.append(raw)
    expected = tuple(int(part) for part in release_226_tail.PREVIOUS_VERSION.split("."))
    if not versions or max(versions) != expected or len(current_full) != 1:
        raise CosObjectStoreError(
            f"COS feed current release must be exactly {release_226_tail.PREVIOUS_VERSION}"
        )
    full = current_full[0]
    name = str(full.get("FileName") or "").strip()
    escaped_version = re.escape(release_226_tail.PREVIOUS_VERSION)
    if (
        not name
        or Path(name).name != name
        or "/" in name
        or "\\" in name
        or re.fullmatch(
            rf"CostFlow-{escaped_version}(?:-[A-Za-z0-9][A-Za-z0-9._-]*)?-full\.nupkg",
            name,
        )
        is None
    ):
        raise CosObjectStoreError("COS feed baseline Full filename is unsafe or invalid")
    try:
        size = int(full.get("Size"))
    except (TypeError, ValueError):
        raise CosObjectStoreError("COS feed baseline Full size is invalid") from None
    sha256 = str(full.get("SHA256") or "").strip().lower()
    if size <= 0 or re.fullmatch(r"[0-9a-f]{64}", sha256) is None:
        raise CosObjectStoreError("COS feed baseline Full descriptor is invalid")
    return {"name": name, "bytes": size, "sha256": sha256}


def create_feed_baseline(
    *,
    signed_build_path: Path,
    object_store: TencentCosObjectStore,
    prefix: str = "",
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Bind the signed build to the verified, no-cache 2.4.5 production feed."""

    _signed, binding, assets, asset_set_sha256 = release_226_tail._validate_signed_build(
        signed_build_path
    )
    destination = object_store.destination_identity(prefix)
    remote_key = release_226_tail._remote_key(prefix, release_226_tail.FEED_NAME)
    readback, content = object_store._readback_bytes(remote_key)
    feed_baseline = _validate_previous_feed(content)
    baseline = next(item for item in assets if item["label"] == "baseline_full_nupkg")
    baseline_remote_key = release_226_tail._remote_key(prefix, feed_baseline["name"])
    baseline_readback, _baseline_content = object_store._readback_bytes(baseline_remote_key)
    if (
        baseline_readback["bytes"] != baseline["bytes"]
        or baseline_readback["sha256"] != baseline["sha256"]
        or baseline_readback["bytes"] != feed_baseline["bytes"]
        or baseline_readback["sha256"] != feed_baseline["sha256"]
    ):
        raise CosObjectStoreError(
            "COS remote 2.4.5 full package does not match the signed-build baseline"
        )
    receipt = {
        "schema": release_226_tail.FEED_BASELINE_SCHEMA,
        "ready": True,
        "terminal_status": "passed",
        "release_version": release_226_tail.RELEASE_VERSION,
        "previous_release_version": release_226_tail.PREVIOUS_VERSION,
        "binding": binding,
        "asset_set_sha256": asset_set_sha256,
        "destination": destination,
        "remote_key": remote_key,
        "feed_bytes": readback["bytes"],
        "feed_sha256": readback["sha256"],
        "cache_bypassed": True,
        "verified_at": readback["verified_at"],
        "baseline_full_nupkg": {
            "name": feed_baseline["name"],
            "remote_key": baseline_remote_key,
            "bytes": baseline_readback["bytes"],
            "sha256": baseline_readback["sha256"],
            "cache_bypassed": True,
            "verified_at": baseline_readback["verified_at"],
        },
        "remote_writes": False,
    }
    if output_path is not None:
        _write_json(output_path, receipt)
    return receipt


def _attach_public_readback_evidence(
    receipt: dict[str, Any], object_store: TencentCosObjectStore
) -> None:
    raw_rows = receipt.get("asset_readbacks")
    if not isinstance(raw_rows, list) or not raw_rows:
        raise CosObjectStoreError("production promotion has no public asset readbacks")
    rows: list[dict[str, Any]] = []
    origins: set[str] = set()
    for raw in raw_rows:
        if not isinstance(raw, Mapping):
            raise CosObjectStoreError("production promotion asset readback is invalid")
        row = dict(raw)
        key = str(row.get("remote_key") or "")
        evidence = object_store.public_readback_evidence(key)
        if evidence is None:
            raise CosObjectStoreError("production promotion public readback evidence is missing")
        for field, value in evidence.items():
            if field in row and row[field] != value:
                raise CosObjectStoreError("production promotion public readback evidence drifted")
            row[field] = value
        origins.add(evidence["public_url_origin"])
        rows.append(row)
    raw_feed = receipt.get("feed_readback")
    if not isinstance(raw_feed, Mapping):
        raise CosObjectStoreError("production promotion feed readback is invalid")
    feed = dict(raw_feed)
    feed_key = str(feed.get("remote_key") or "")
    feed_evidence = object_store.public_readback_evidence(feed_key)
    if feed_evidence is None:
        raise CosObjectStoreError("production promotion public feed readback is missing")
    for field, value in feed_evidence.items():
        if field in feed and feed[field] != value:
            raise CosObjectStoreError("production promotion public feed readback drifted")
        feed[field] = value
    origins.add(feed_evidence["public_url_origin"])
    if len(origins) != 1:
        raise CosObjectStoreError("production promotion public readback origins differ")
    receipt["asset_readbacks"] = rows
    receipt["feed_readback"] = feed
    receipt["public_url_origin"] = origins.pop()
    receipt["cache_control"] = {
        "feed": FEED_CACHE_CONTROL,
        "versioned_assets": IMMUTABLE_CACHE_CONTROL,
    }


def main(argv: list[str] | None = None) -> int:
    """Run a supported promotion with an explicitly selected COS target."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-version", choices=("2.4.6", "2.4.15"), default="2.4.6")
    commands = parser.add_subparsers(dest="command", required=True)

    baseline = commands.add_parser("baseline")
    baseline.add_argument("--phase9-env", type=Path, required=True)
    baseline.add_argument("--target", choices=("staging", "prod"), required=True)
    baseline.add_argument("--signed-build", type=Path, required=True)
    baseline.add_argument("--prefix", default="")
    baseline.add_argument("--json-out", type=Path, required=True)

    promote = commands.add_parser("promote")
    promote.add_argument("--phase9-env", type=Path, required=True)
    promote.add_argument("--target", choices=("staging", "prod"), required=True)
    promote.add_argument("--prepared-manifest", type=Path, required=True)
    promote.add_argument("--prefix", default="")
    promote.add_argument("--apply", action="store_true")
    promote.add_argument("--confirm")
    promote.add_argument("--json-out", type=Path, required=True)
    restore = commands.add_parser("restore-feed", help="Restore the bound prior feed only")
    restore.add_argument("--phase9-env", type=Path, required=True)
    restore.add_argument("--target", choices=("staging", "prod"), required=True)
    restore.add_argument("--prepared-manifest", type=Path, required=True)
    restore.add_argument("--prefix", default="")
    restore.add_argument("--apply", action="store_true")
    restore.add_argument("--confirm")
    restore.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args(argv)
    release_226_tail.select_release_version(args.release_version)

    object_store = from_phase9_env(args.phase9_env, production=args.target == "prod")
    if args.command == "baseline":
        create_feed_baseline(
            signed_build_path=args.signed_build,
            object_store=object_store,
            prefix=args.prefix,
            output_path=args.json_out,
        )
        print(args.json_out)
        return 0

    prepared = release_226_tail.load_prepared_manifest(args.prepared_manifest)
    prepared_destination = prepared.get("destination")
    runtime_destination = object_store.destination_identity(args.prefix)
    if not isinstance(prepared_destination, Mapping):
        raise CosObjectStoreError("prepared promotion destination is missing or invalid")
    prepared_destination = dict(prepared_destination)
    if args.target == "prod" and prepared_destination.get("environment") != "production":
        raise CosObjectStoreError("production promotion cannot use a staging destination")
    if runtime_destination != prepared_destination:
        raise CosObjectStoreError("prepared promotion destination does not match runtime COS")

    operation = (
        release_226_tail.restore_previous_feed
        if args.command == "restore-feed" else release_226_tail.promote_assets
    )
    result = operation(
        args.prepared_manifest,
        object_store=object_store,
        prefix=args.prefix,
        apply=args.apply,
        confirmation=args.confirm,
        **({"output_path": args.json_out} if args.apply else {}),
    )
    if args.apply:
        # The tail persists complete public readbacks before its one-shot
        # unlock. Any uncertain release propagates instead of returning success.
        print(args.json_out)
        return 0
    receipt = dict(result)
    receipt["destination"] = prepared_destination
    _write_json(args.json_out, receipt)
    print(args.json_out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
