"""Read-only Lark API transport using the existing server application identity.

Tokens remain in the server process. Callers receive validated JSON or bounded export bytes; HTTP
bodies, provider error text and credentials never enter exception messages.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from urllib.parse import urlsplit

import httpx

MAX_RESPONSE_BYTES = 16 * 1024 * 1024
APP_ID = "cli_aa87c1d0d1355ed4"
LARK_ORIGIN = "https://open.larksuite.com"


class LarkReadError(ValueError):
    pass


class LarkReadTransport:
    def __init__(self, provider=None):
        if provider is None:
            from business_api.lark_provider import LarkProvider, LarkSettings

            provider = LarkProvider(LarkSettings.from_env())
        self.provider = provider
        if self.provider.settings.app_id != APP_ID:
            raise LarkReadError("lark_read_app_identity_mismatch")
        self._token = None

    async def __aenter__(self):
        try:
            await self._refresh()
        except BaseException:
            await self.provider.close()
            raise
        return self

    async def __aexit__(self, *_):
        self._token = None
        await self.provider.close()

    async def _refresh(self):
        try:
            result = await self.provider._json(
                "POST", "/open-apis/auth/v3/tenant_access_token/internal",
                json={"app_id": self.provider.settings.app_id,
                      "app_secret": self.provider.settings.app_secret},
            )
            token = result.get("tenant_access_token")
            if not isinstance(token, str) or not token:
                raise LarkReadError("lark_read_token_unavailable")
            self._token = token
        except LarkReadError:
            raise
        except Exception:
            raise LarkReadError("lark_read_token_unavailable") from None

    async def download_export(self, file_token: str) -> bytes:
        if not isinstance(file_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", file_token):
            raise LarkReadError("lark_export_file_token_invalid")
        return await self.request(
            "GET", f"/open-apis/drive/v1/export_tasks/file/{file_token}/download",
            response_bytes=True)

    async def request(self, method: str, path: str, *, params=None, body=None,
                      response_bytes: bool = False, attempts: int = 5) -> dict | bytes:
        if type(attempts) is not int or not 1 <= attempts <= 5:
            raise LarkReadError("lark_read_retry_bound")
        if response_bytes and (method != "GET" or not re.fullmatch(
                r"/open-apis/drive/v1/export_tasks/file/[A-Za-z0-9_-]{1,256}/download", path)):
            raise LarkReadError("lark_read_endpoint_unapproved")
        if path == "/open-apis/drive/v1/export_tasks" and method == "POST" and attempts != 1:
            raise LarkReadError("lark_export_creation_retry_forbidden")
        if method not in {"GET", "POST"} or not path.startswith("/open-apis/"):
            raise LarkReadError("lark_read_endpoint_unapproved")
        url = LARK_ORIGIN + path
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc != "open.larksuite.com":
            raise LarkReadError("lark_read_endpoint_unapproved")
        if not self._token:
            raise LarkReadError("lark_read_token_unavailable")
        for attempt in range(attempts):
            try:
                async with self.provider.client.stream(
                    method, url,
                    headers={"Authorization": "Bearer " + self._token},
                    params=params or {}, **({"json": body} if body is not None else {}),
                ) as response:
                    if response.status_code == 401 and attempt == 0:
                        await self._refresh()
                        continue
                    if response.status_code == 403:
                        raise LarkReadError("lark_read_document_or_scope_forbidden")
                    if response.status_code == 429 or 500 <= response.status_code < 600:
                        if attempt == attempts - 1:
                            raise LarkReadError("lark_read_retry_exhausted")
                        await asyncio.sleep(min(4.0, 0.25 * 2**attempt) + random.uniform(0, 0.1))
                        continue
                    if response.status_code != 200:
                        raise LarkReadError("lark_read_http_rejected")
                    payload = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(payload) + len(chunk) > MAX_RESPONSE_BYTES:
                            raise LarkReadError("lark_read_response_byte_bound")
                        payload.extend(chunk)
                    if response_bytes:
                        return bytes(payload)
                    result = json.loads(payload)
                    if not isinstance(result, dict) or result.get("code") != 0:
                        raise LarkReadError("lark_read_provider_rejected")
                    return result
            except LarkReadError:
                raise
            except (httpx.HTTPError, OSError, ValueError, TypeError) as error:
                if attempt == attempts - 1:
                    code = ("lark_read_transport_timeout" if isinstance(
                        error, httpx.TimeoutException) else
                        "lark_read_transport_protocol" if isinstance(
                        error, httpx.ProtocolError) else
                        "lark_read_transport_network" if isinstance(
                        error, (httpx.NetworkError, OSError)) else
                        "lark_read_transport_decode" if isinstance(
                        error, (ValueError, TypeError)) else
                        "lark_read_transport_failed")
                    raise LarkReadError(code) from None
                await asyncio.sleep(min(4.0, 0.25 * 2**attempt) + random.uniform(0, 0.1))
        raise LarkReadError("lark_read_retry_exhausted")
