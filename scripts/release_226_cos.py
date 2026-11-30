#!/usr/bin/env python3
"""Tencent COS adapter for the fail-closed CostFlow 2.4.6 release tail."""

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
_MULTIPART_THRESHOLD = 128 * 1024 * 1024
_PART_SIZE = 16 * 1024 * 1024
_MAX_CONTROL_BYTES = 2 * 1024 * 1024
OBJECT_VERIFICATION_SCHEMA = "costflow.cos_object_verification.v1"
FULL_VERIFY_CONFIRMATION = "VERIFY ONE FULL COS OBJECT"
FEED_CACHE_CONTROL = "no-cache, no-store, max-age=0"
IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"


def _is_control_key(key: str) -> bool:
    return str(key).rsplit("/", 1)[-1] in {
        release_226_tail.FEED_NAME, release_226_tail.PROMOTION_LOCK_NAME,
    }


def _optional_header(response: Any, name: str) -> str:
    try:
        return _header(response, name)
    except ValueError:
        return ""


def _crc64(response: Any) -> str:
    value = _optional_header(response, "x-cos-hash-crc64ecma")
    if not value.isdecimal() or not 0 <= int(value) < 2**64:
        raise CosObjectStoreError("COS verification requires a valid server CRC64")
    return str(int(value))


def _local_fingerprint(path: Path) -> dict[str, Any]:
    # crcmod is already a COS SDK dependency. CRC64 checks transmission, not
    # authenticity: retain the independently computed SHA256 and signed manifest.
    import crcmod

    crc = crcmod.Crc(0x142F0E1EBA9EA3693, initCrc=0, xorOut=0xFFFFFFFFFFFFFFFF, rev=True)
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK_SIZE):
            digest.update(chunk)
            crc.update(chunk)
            size += len(chunk)
    return {"sha256": digest.hexdigest(), "bytes": size, "crc64ecma": str(crc.crcValue)}


def _file_identity(path: Path) -> tuple[int, ...]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


class CosObjectStoreError(RuntimeError):
    """Sanitized, fail-closed COS release operation error."""

    http_status: int | None = None


def _status_code(exc: BaseException) -> int | None:
    if isinstance(exc, CosObjectStoreError):
        return exc.http_status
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
    response: Mapping[str, Any], *, capture: bool = False, max_bytes: int | None = None
) -> tuple[int, str, bytes | None]:
    body = response.get("Body")
    if body is None or not hasattr(body, "get_raw_stream"):
        raise ValueError("COS response body is not streamable")
    raw = body.get_raw_stream()
    digest = hashlib.sha256()
    captured = bytearray() if capture else None
    size = 0
    try:
        while chunk := raw.read(_CHUNK_SIZE if max_bytes is None else min(_CHUNK_SIZE, max_bytes - size + 1)):
            digest.update(chunk)
            size += len(chunk)
            if max_bytes is not None and size > max_bytes:
                raise CosObjectStoreError("COS control object exceeds the bounded read limit")
            if captured is not None:
                captured.extend(chunk)
    finally:
        close = getattr(raw, "close", None)
        if callable(close):
            close()
    return size, digest.hexdigest(), bytes(captured) if captured is not None else None


def _hash_body(response: Mapping[str, Any]) -> tuple[int, str]:
    size, sha256, _content = _consume_body(response, max_bytes=_MAX_CONTROL_BYTES)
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
        self._public_readbacks: dict[str, dict[str, Any]] = {}
        self._owned_locks: dict[str, bytes] = {}
        self._release_attempted: set[tuple[str, bytes]] = set()
        self._strict_transport = False
        self._local_assets: dict[str, dict[str, Any]] = {}
        self._trusted_verifications: dict[str, dict[str, Any]] = {}
        self._upload_verifications: dict[str, dict[str, str]] = {}
        self._upload_attempted: set[str] = set()
        self._full_verification_attempted: set[str] = set()
        send_request = getattr(client, "send_request", None)
        if callable(send_request):
            # put_object/delete_object discard status and return only headers.
            # Check the real HTTP response before that lossy SDK conversion.
            client._retry = 0

            def strict_send(method: str, *args: Any, **kwargs: Any) -> Any:
                response = send_request(method, *args, **kwargs)
                expected = {"PUT": 200, "POST": 200, "DELETE": 204, "GET": 200, "HEAD": 200}.get(method.upper())
                if expected is not None and getattr(response, "status_code", None) != expected:
                    status = getattr(response, "status_code", "unknown")
                    error = CosObjectStoreError(f"COS {method} failed (status {status})")
                    error.http_status = status if isinstance(status, int) else None
                    raise error
                return response

            client.send_request = strict_send
            self._strict_transport = True

    def bind_local_asset(
        self, key: str, *, path: Path, sha256: str, size: int, release_version: str,
    ) -> None:
        """Bind an already signed/manifest-checked local file; never read remotely."""
        if _is_control_key(key):
            return
        if re.fullmatch(r"\d+\.\d+\.\d+", release_version) is None:
            raise CosObjectStoreError("COS verification release version is invalid")
        named_version = re.search(r"\d+\.\d+\.\d+", key.rsplit("/", 1)[-1])
        if named_version and named_version.group() != release_version:
            raise CosObjectStoreError("COS verification release version differs from the object name")
        source = Path(path).resolve()
        before = _file_identity(source)
        fingerprint = _local_fingerprint(source)
        if (_file_identity(source) != before or fingerprint["sha256"] != sha256
                or fingerprint["bytes"] != size):
            raise CosObjectStoreError("COS local verification differs from the signed asset")
        self._local_assets[key] = {
            **fingerprint, "path": source, "file_identity": before,
            "release_version": release_version,
        }

    def bind_local_assets(self, assets: list[dict[str, Any]], *, prefix: str, release_version: str) -> None:
        for item in assets:
            key = release_226_tail._remote_key(prefix, str(item["name"]))
            self.bind_local_asset(key, path=Path(item["path"]), sha256=item["sha256"],
                                  size=item["bytes"], release_version=release_version)

    def load_verification_receipt(self, path: Path) -> None:
        """Trust only an explicitly selected local receipt, never object metadata."""
        try:
            content = Path(path).read_bytes()
            payload = json.loads(content.decode("utf-8-sig"))
        except (OSError, UnicodeError, ValueError):
            raise CosObjectStoreError("COS verification receipt is unreadable or invalid") from None
        if not isinstance(payload, Mapping):
            raise CosObjectStoreError("COS verification receipt is invalid")
        if payload.get("ready") is not True:
            raise CosObjectStoreError("COS verification receipt is not ready")
        schema = payload.get("schema")
        if schema == OBJECT_VERIFICATION_SCHEMA:
            rows = [payload]
        elif schema == release_226_tail.FEED_READBACK_SCHEMA:
            lock = payload.get("promotion_lock")
            if not isinstance(lock, Mapping) or lock.get("release_state") != "released":
                raise CosObjectStoreError("COS verification receipt has no completed lock release")
            rows = payload.get("asset_readbacks", [])
        else:
            raise CosObjectStoreError("COS verification receipt schema is unsupported")
        destination = payload.get("destination") or {}
        if (not isinstance(destination, Mapping)
                or destination != self.destination_identity(str(destination.get("prefix", "")))):
            raise CosObjectStoreError("COS verification receipt destination differs")
        version = str(payload.get("release_version") or "")
        if re.fullmatch(r"\d+\.\d+\.\d+", version) is None or not isinstance(rows, list) or not rows:
            raise CosObjectStoreError("COS verification receipt version or rows are invalid")
        pending = {}
        for row in rows:
            if not isinstance(row, Mapping):
                raise CosObjectStoreError("COS verification receipt row is invalid")
            key = str(row.get("remote_key") or "")
            if (not key or any(part in {"", ".", ".."} for part in key.split("/"))
                    or any(char in key for char in "\\?#") or key in pending):
                raise CosObjectStoreError("COS verification receipt object path is invalid or duplicated")
            if _is_control_key(key):
                continue
            proof = row.get("verification") or {}
            if not isinstance(proof, Mapping) or not isinstance(proof.get("object"), Mapping):
                raise CosObjectStoreError("COS verification receipt lacks bound object evidence")
            identity = proof.get("object") or {}
            if (proof.get("method") not in {
                "local_sha256_cos_crc64", "upload_crc64_local_sha256",
                "trusted_receipt_head", "public_full_body_sha256",
            } or not identity or identity.get("release_version") != version
                    or identity.get("remote_key") != key
                    or identity.get("bucket") != self._bucket
                    or identity.get("region") != self._region
                    or identity.get("environment") != self._environment
                    or identity.get("bytes") != row.get("bytes")
                    or type(row.get("bytes")) is not int or row["bytes"] <= 0
                    or (self._environment == "production" and row.get("public_url_origin") != self._public_origin())
                    or not str(identity.get("etag") or "")
                    or not str(identity.get("last_modified") or "")
                    or (destination["prefix"] and not key.startswith(str(destination["prefix"]).rstrip("/") + "/"))
                    or re.fullmatch(r"[0-9a-f]{64}", str(row.get("sha256"))) is None):
                raise CosObjectStoreError("COS verification receipt lacks bound object evidence")
            full = proof["method"] == "public_full_body_sha256"
            expected_source = ("public_body" if full else "trusted_receipt"
                               if proof["method"] == "trusted_receipt_head" else "local_file")
            if (proof.get("remote_full_body_sha256_verified") is not full
                    or proof.get("body_bytes_downloaded") != (row["bytes"] if full else 0)
                    or proof.get("sha256_source") != expected_source
                    or (expected_source == "trusted_receipt" and re.fullmatch(
                        r"[0-9a-f]{64}", str(proof.get("receipt_sha256"))) is None)):
                raise CosObjectStoreError("COS verification receipt evidence type is invalid")
            named_version = re.search(r"\d+\.\d+\.\d+", key.rsplit("/", 1)[-1])
            if named_version and named_version.group() != version:
                raise CosObjectStoreError("COS verification receipt release version differs from object name")
            _crc64({"x-cos-hash-crc64ecma": identity.get("crc64ecma", "")})
            pending[key] = {
                "row": row, "receipt_sha256": hashlib.sha256(content).hexdigest(),
            }
        self._trusted_verifications.update(pending)

    def _object_identity(self, key: str, headers: Any, version: str) -> dict[str, Any]:
        try:
            etag, modified = _header(headers, "ETag"), _header(headers, "Last-Modified")
        except ValueError:
            raise CosObjectStoreError("COS verification object identity is incomplete") from None
        if not etag or not modified:
            raise CosObjectStoreError("COS verification object identity is incomplete")
        return {
            "bucket": self._bucket, "region": self._region, "environment": self._environment,
            "remote_key": key, "release_version": version,
            "etag": etag, "last_modified": modified, "bytes": _content_length(headers),
            "crc64ecma": _crc64(headers),
            "version_id": _optional_header(headers, "x-cos-version-id"),
        }

    def _metadata_verified(self, key: str, head: Any, *, public: bool) -> dict[str, Any]:
        if key in self._upload_attempted and key not in self._upload_verifications:
            raise CosObjectStoreError("COS upload verification is unresolved; reconcile, do not downgrade")
        local, trusted = self._local_assets.get(key), self._trusted_verifications.get(key)
        if local is None and trusted is None:
            raise CosObjectStoreError(
                "COS verification requires a signed local asset or a trusted object receipt; "
                "no implicit payload download is allowed"
            )
        old_row = trusted["row"] if trusted else None
        if local and _file_identity(local["path"]) != local["file_identity"]:
            raise CosObjectStoreError("COS verification local file changed")
        version = local["release_version"] if local else old_row["verification"]["object"]["release_version"]
        identity = self._object_identity(key, head, version)
        if trusted:
            if identity != old_row["verification"]["object"]:
                raise CosObjectStoreError("COS verification receipt object changed; reuse refused")
            actual_sha = old_row["sha256"]
            if local and (local["sha256"] != actual_sha or local["bytes"] != identity["bytes"]):
                raise CosObjectStoreError("COS verification receipt differs from the signed local asset")
            proof = {"method": "trusted_receipt_head", "sha256_source": "trusted_receipt",
                     "receipt_sha256": trusted["receipt_sha256"]}
        else:
            if (_file_identity(local["path"]) != local["file_identity"]
                    or identity["bytes"] != local["bytes"]
                    or identity["crc64ecma"] != local["crc64ecma"]):
                raise CosObjectStoreError("COS verification CRC64/length or local file changed")
            uploaded = self._upload_verifications.get(key)
            if uploaded and any(identity[field] != uploaded[field] for field in ("etag", "crc64ecma")):
                raise CosObjectStoreError("COS verification upload response identity changed")
            actual_sha = local["sha256"]
            proof = {"method": "upload_crc64_local_sha256" if uploaded else "local_sha256_cos_crc64",
                     "sha256_source": "local_file"}
        if public:
            public_head = self._public_head(key)
            if self._object_identity(key, public_head, version) != identity:
                raise CosObjectStoreError("COS public HEAD object differs from the provider HEAD")
        proof.update(object=identity, remote_full_body_sha256_verified=False, body_bytes_downloaded=0,
                     checked_via=["provider_head", "public_head"] if public else ["provider_head"])
        result = {
            "bytes": identity["bytes"], "sha256": actual_sha, "verification": proof,
            "cache_bypassed": True,
            "verified_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        if public:
            result.update(public_url_origin=self._public_origin(), cache_control=_cache_control_for_key(key))
            self._public_readbacks[key] = {
                "public_url_origin": result["public_url_origin"],
                "cache_control": result["cache_control"], "verification": proof,
            }
        return result

    def recheck_public_receipt(self, key: str) -> dict[str, Any]:
        """Recheck an explicitly trusted object receipt without SDK credentials."""
        if key not in self._trusted_verifications:
            raise CosObjectStoreError("COS public verification requires a trusted object receipt")
        result = self._metadata_verified(key, self._public_head(key), public=False)
        result["verification"]["checked_via"] = ["public_head"]
        result.update(public_url_origin=self._public_origin(), cache_control=_cache_control_for_key(key))
        return result

    def _public_head(self, key: str) -> Any:
        url = f"{self._public_origin()}/{urllib.parse.quote(str(key), safe='/')}"
        request = urllib.request.Request(url, method="HEAD", headers={
            "Cache-Control": FEED_CACHE_CONTROL, "Pragma": "no-cache",
        })
        response = None
        try:
            response = (self._public_opener or _default_public_opener())(request)
            if response.getcode() != 200 or response.geturl() != url:
                raise CosObjectStoreError("COS public HEAD status/redirect was refused")
            headers = dict(response.headers.items())
            if _cache_directives(_header(headers, "Cache-Control")) != _cache_directives(_cache_control_for_key(key)):
                raise CosObjectStoreError("COS public HEAD cache policy mismatch")
            return headers
        except CosObjectStoreError:
            raise
        except Exception as exc:
            raise _sdk_error("public HEAD verification", exc) from None
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass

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
            head = self._client.head_object(Bucket=self._bucket, Key=key, CacheControl="no-cache")
        except Exception as exc:
            if _status_code(exc) == 404:
                self._inspection_cache.pop(key, None)
                return None
            raise _sdk_error("inspect", exc) from None
        if not _is_control_key(key):
            result = self._metadata_verified(key, head, public=False)
            self._inspection_cache[key] = {"etag": _header(head, "ETag"), **result}
            return result
        try:
            etag = _header(head, "ETag")
            head_size = _content_length(head)
        except (TypeError, ValueError, CosObjectStoreError):
            raise CosObjectStoreError("COS inspect response is invalid") from None
        if head_size > _MAX_CONTROL_BYTES:
            raise CosObjectStoreError("COS control object exceeds the bounded read limit")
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
        if response_size > _MAX_CONTROL_BYTES or response_size != head_size:
            _close_body(response)
            raise CosObjectStoreError("COS control object length changed or exceeds the bounded read limit")
        try:
            size, sha256 = _hash_body(response)
        except Exception:
            raise CosObjectStoreError("COS inspect read stream failed") from None
        if size != response_size or size != head_size:
            raise CosObjectStoreError("COS inspect short read")
        self._inspection_cache[key] = {"etag": etag, "sha256": sha256, "bytes": size}
        return {"bytes": size, "sha256": sha256}

    def _upload_immutable_parts(self, key: str, source: Path, headers: dict[str, Any]) -> Mapping[str, Any]:
        from qcloud_cos.cos_exception import CosClientError

        lock_key = release_226_tail._remote_key(key.rpartition("/")[0], release_226_tail.PROMOTION_LOCK_NAME)
        if lock_key not in self._owned_locks:
            raise CosObjectStoreError("COS multipart publication requires the owned channel lock")
        owner = json.loads(self._owned_locks[lock_key])
        self.assert_lock_owned(lock_key, owner)
        target = {"Bucket": self._bucket, "Key": key}
        initiated = self._client.create_multipart_upload(**target, **headers)
        upload_id = initiated.get("UploadId")
        if not upload_id:
            raise CosObjectStoreError("COS multipart initiation returned no upload ID")
        target["UploadId"] = upload_id
        parts = []
        digest = hashlib.sha256()
        try:
            with source.open("rb") as stream:
                while chunk := stream.read(_PART_SIZE):
                    number = len(parts) + 1
                    digest.update(chunk)
                    # Repeating the same bytes in the same private part slot is
                    # idempotent. Initiation and final publication are one-shot.
                    for attempt in range(3):
                        try:
                            part = self._client.upload_part(**target, PartNumber=number, Body=chunk, EnableMD5=True)
                            break
                        except CosClientError:
                            if attempt == 2:
                                raise
                    parts.append({"PartNumber": number, "ETag": _header(part, "ETag")})
            if digest.hexdigest() != self._local_assets[key]["sha256"]:
                raise CosObjectStoreError("COS multipart bytes differ from the signed asset")
            self.assert_lock_owned(lock_key, owner)
        except BaseException:
            self._client.abort_multipart_upload(**target)
            raise
        try:
            return self._client.complete_multipart_upload(
                **target, MultipartUpload={"Part": parts}, IfNoneMatch="*",
                Metadata={"x-cos-forbid-overwrite": "true"},
            )
        except Exception as exc:
            if _status_code(exc) in {304, 409, 412}:
                self._client.abort_multipart_upload(**target)
            raise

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
        if _is_control_key(key) and source_path.stat().st_size > _MAX_CONTROL_BYTES:
            raise CosObjectStoreError("COS control upload exceeds the bounded read limit")
        payload = not _is_control_key(key)
        if payload:
            if key in self._upload_attempted:
                raise CosObjectStoreError("COS upload already attempted; reconcile its outcome, do not retry")
            local = self._local_assets.get(key)
            if local is None:
                named_version = re.search(r"\d+\.\d+\.\d+", key.rsplit("/", 1)[-1])
                self.bind_local_asset(
                    key, path=source_path, sha256=release_226_tail._sha256(source_path),
                    size=source_path.stat().st_size,
                    release_version=named_version.group() if named_version else release_226_tail.RELEASE_VERSION,
                )
                local = self._local_assets[key]
            if source_path != local["path"] or _file_identity(source_path) != local["file_identity"]:
                raise CosObjectStoreError("COS upload source differs from the verified local asset")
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
            if payload:
                self._upload_attempted.add(key)
            if payload and local["bytes"] >= _MULTIPART_THRESHOLD:
                response = self._upload_immutable_parts(key, source_path, headers)
            else:
                with source_path.open("rb") as body:
                    response = self._client.put_object(Bucket=self._bucket, Body=body, Key=key, **headers)
        except Exception as exc:
            status = _status_code(exc)
            operation = "conditional upload rejected" if status in {409, 412} else "upload"
            raise _sdk_error(operation, exc) from None
        if payload:
            crc = _crc64(response)
            etag = _optional_header(response, "ETag")
            if not etag or crc != local["crc64ecma"]:
                raise CosObjectStoreError("COS upload response CRC64/identity verification failed; do not retry")
            self._upload_verifications[key] = {"etag": etag, "crc64ecma": crc}
        self._inspection_cache.pop(key, None)

    def _readback(
        self, key: str, *, cache_bypass: bool, capture: bool
    ) -> tuple[dict[str, Any], bytes | None]:
        if cache_bypass is not True:
            raise CosObjectStoreError("COS readback requires cache bypass")
        if not _is_control_key(key):
            raise CosObjectStoreError("COS payload verification does not implicitly download a body")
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
            if response_size > _MAX_CONTROL_BYTES:
                raise CosObjectStoreError("COS control object exceeds the bounded read limit")
        except (TypeError, ValueError, CosObjectStoreError):
            _close_body(response)
            raise CosObjectStoreError("COS readback response is invalid") from None
        try:
            size, sha256, content = _consume_body(response, capture=capture, max_bytes=_MAX_CONTROL_BYTES)
        except Exception:
            raise CosObjectStoreError("COS readback stream failed") from None
        if size != response_size:
            raise CosObjectStoreError("COS readback short read")
        return {
            "bytes": size,
            "sha256": sha256,
            "cache_bypassed": True,
            "verified_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "verification": {"method": "provider_full_body_sha256", "sha256_source": "provider_body",
                             "remote_full_body_sha256_verified": True, "body_bytes_downloaded": size},
        }, content

    def readback(self, key: str, *, cache_bypass: bool) -> Mapping[str, Any]:
        if cache_bypass is not True:
            raise CosObjectStoreError("COS readback requires cache bypass")
        if not _is_control_key(key):
            try:
                head = self._client.head_object(Bucket=self._bucket, Key=key, CacheControl="no-cache")
            except Exception as exc:
                raise _sdk_error("verification HEAD", exc) from None
            return self._metadata_verified(key, head, public=self._environment == "production")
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

    def _public_readback(
        self, key: str, *, cache_bypass: bool, full_payload: bool = False,
        expected_identity: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        if cache_bypass is not True:
            raise CosObjectStoreError("COS public readback requires cache bypass")
        if not _is_control_key(key) and not full_payload:
            raise CosObjectStoreError("COS full payload download requires explicit verification")
        if full_payload and expected_identity is None:
            raise CosObjectStoreError("COS full payload requires an expected HEAD identity and length")
        origin = self._public_origin()
        encoded_key = urllib.parse.quote(str(key), safe="/")
        query = urllib.parse.urlencode({"costflow_readback": uuid.uuid4().hex})
        url = f"{origin}/{encoded_key}?{query}"
        request = urllib.request.Request(
            url,
            headers={
                "Cache-Control": FEED_CACHE_CONTROL,
                "Pragma": "no-cache",
                **({"If-Match": str(expected_identity["etag"])} if expected_identity else {}),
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
            if expected_identity is not None:
                if self._object_identity(key, headers, str(expected_identity["release_version"])) != expected_identity:
                    raise CosObjectStoreError("COS public GET object identity or expected length changed")
                # Bound the stream to the independently authorized HEAD length,
                # even if a later response misreports or ignores its length.
                expected_size = int(expected_identity["bytes"])
            if not full_payload and expected_size > _MAX_CONTROL_BYTES:
                raise CosObjectStoreError("COS control object exceeds the bounded read limit")
            expected_cache = _cache_control_for_key(key)
            observed_cache = _header(headers, "Cache-Control")
            if _cache_directives(observed_cache) != _cache_directives(expected_cache):
                raise CosObjectStoreError("COS public readback cache policy mismatch")
            digest = hashlib.sha256()
            size = 0
            while chunk := response.read(min(_CHUNK_SIZE, expected_size - size + 1)):
                digest.update(chunk)
                size += len(chunk)
                if size > expected_size:
                    raise CosObjectStoreError("COS public readback exceeds its declared length")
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
            "verification": {
                "method": "public_full_body_sha256", "sha256_source": "public_body",
                "remote_full_body_sha256_verified": True, "body_bytes_downloaded": size,
            },
        }
        self._public_readbacks[key] = evidence
        return {
            "bytes": size,
            "sha256": digest.hexdigest(),
            "cache_bypassed": True,
            "verified_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            **evidence,
        }

    def verify_full_object(
        self, key: str, *, release_version: str, expected_sha256: str, expected_bytes: int,
        confirmation: str, output_path: Path,
    ) -> dict[str, Any]:
        """Explicit one-shot public download; normal inspect/promote never calls it."""
        if confirmation != FULL_VERIFY_CONFIRMATION:
            raise CosObjectStoreError("COS full verification requires exact confirmation")
        if _is_control_key(key) or key in self._full_verification_attempted or Path(output_path).exists():
            raise CosObjectStoreError("COS full verification requires a new one-shot output; reuse existing evidence")
        release_226_tail._require_hex(expected_sha256, 64, field="expected_sha256")
        if expected_bytes <= 0 or re.fullmatch(r"\d+\.\d+\.\d+", release_version) is None:
            raise CosObjectStoreError("COS full verification expected descriptor is invalid")
        named_version = re.search(r"\d+\.\d+\.\d+", key.rsplit("/", 1)[-1])
        if named_version and named_version.group() != release_version:
            raise CosObjectStoreError("COS full verification release version differs from object name")
        try:
            head = self._client.head_object(Bucket=self._bucket, Key=key, CacheControl="no-cache")
        except Exception as exc:
            raise _sdk_error("full verification HEAD", exc) from None
        identity = self._object_identity(key, head, release_version)
        if identity["bytes"] != expected_bytes:
            raise CosObjectStoreError("COS full verification expected length differs")
        self._full_verification_attempted.add(key)
        descriptor = dict(self._public_readback(
            key, cache_bypass=True, full_payload=True, expected_identity=identity,
        ))
        # HEAD after GET binds the receipt to the same provider generation.
        after = self._client.head_object(Bucket=self._bucket, Key=key, CacheControl="no-cache")
        if (self._object_identity(key, after, release_version) != identity
                or descriptor["bytes"] != expected_bytes or descriptor["sha256"] != expected_sha256):
            raise CosObjectStoreError("COS full verification content or object identity differs")
        descriptor["verification"]["object"] = identity
        receipt = {
            "schema": OBJECT_VERIFICATION_SCHEMA, "ready": True, "release_version": release_version,
            "destination": self.destination_identity(key.rpartition("/")[0]),
            "remote_key": key, **descriptor,
        }
        _write_json(output_path, receipt)
        return receipt

    def public_readback_evidence(self, key: str) -> dict[str, Any] | None:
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
    object_store.bind_local_asset(
        baseline_remote_key, path=Path(baseline["path"]), sha256=baseline["sha256"],
        size=baseline["bytes"], release_version=release_226_tail.PREVIOUS_VERSION,
    )
    try:
        baseline_readback = object_store.readback(baseline_remote_key, cache_bypass=True)
    except CosObjectStoreError as exc:
        raise CosObjectStoreError(f"COS remote full package verification failed: {exc}") from None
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
            "verification": baseline_readback["verification"],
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
    """Run the 2.4.6 promotion tail with an explicitly selected COS target."""

    parser = argparse.ArgumentParser(description=__doc__)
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
    verify = commands.add_parser("verify-object", help="Explicit one-shot full verification; never an automatic fallback")
    verify.add_argument("--phase9-env", type=Path, required=True)
    verify.add_argument("--target", choices=("staging", "prod"), required=True)
    verify.add_argument("--remote-key", required=True)
    verify.add_argument("--release-version", required=True)
    verify.add_argument("--expected-sha256", required=True)
    verify.add_argument("--expected-bytes", type=int, required=True)
    verify.add_argument("--confirm", required=True)
    verify.add_argument("--json-out", type=Path, required=True)
    for command in (baseline, promote, restore):
        command.add_argument("--verification-receipt", action="append", type=Path, default=[])
    args = parser.parse_args(argv)

    object_store = from_phase9_env(args.phase9_env, production=args.target == "prod")
    if args.command == "verify-object":
        object_store.verify_full_object(
            args.remote_key, release_version=args.release_version,
            expected_sha256=args.expected_sha256, expected_bytes=args.expected_bytes,
            confirmation=args.confirm, output_path=args.json_out,
        )
        print(args.json_out)
        return 0
    for receipt in args.verification_receipt:
        object_store.load_verification_receipt(receipt)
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
