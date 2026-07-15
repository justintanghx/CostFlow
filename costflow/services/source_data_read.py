"""Desktop client facade for cloud-authoritative source-data inspection."""

from __future__ import annotations

import urllib.parse
from typing import Any


class SourceDataReadService:
    """Fetch source rows directly from the authenticated Business API."""

    def __init__(self, client) -> None:
        self._client = client

    def read_row(self, *, source_key: str, record_key: str) -> dict[str, Any]:
        path = "/read-models/source-data/rows/{}/{}".format(
            urllib.parse.quote(str(source_key or ""), safe=""),
            urllib.parse.quote(str(record_key or ""), safe=""),
        )
        return self._payload(self._client.read_model_conditional(path))

    def read_project_page(
        self,
        *,
        project_id: str,
        source_keys: tuple[str, ...] = (),
        cursor: str = "",
        limit: int = 200,
    ) -> dict[str, Any]:
        path = "/read-models/source-data/projects/{}".format(
            urllib.parse.quote(str(project_id or ""), safe="")
        )
        params: list[tuple[str, str]] = [
            ("source_keys", str(source_key)) for source_key in source_keys if source_key
        ]
        params.append(("limit", str(max(1, min(int(limit or 200), 500)))))
        if cursor:
            params.append(("cursor", str(cursor)))
        return self._payload(self._client.read_model_conditional(path, params=params))

    @staticmethod
    def _payload(response) -> dict[str, Any]:
        if response.not_modified or not isinstance(response.envelope, dict):
            raise RuntimeError("source-data response did not contain an authoritative payload")
        payload = response.envelope.get("payload")
        if not isinstance(payload, dict):
            raise RuntimeError("source-data payload is malformed")
        return dict(payload)
