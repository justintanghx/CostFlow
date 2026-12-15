"""Desktop client facade for cloud-authoritative source-data inspection."""

from __future__ import annotations

import urllib.parse
from collections.abc import Mapping
from typing import Any

from costflow.services.cloud_dropdown_candidates import (
    parse_candidate_source,
    source_keys_for_view,
)
from costflow.services.cloud_runtime import (
    CloudScope,
    SnapshotEnvelope,
    SnapshotManifest,
    canonical_content_hash,
    canonical_snapshot_content_hash,
)
from costflow.services.cloud_view_authority import (
    ValidatedViewSnapshot,
    validate_view_snapshot,
)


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

    def read_attachments(self, task):
        path = "/read-models/source-data/attachments/{}/{}".format(
            urllib.parse.quote(task["source_key"], safe=""), urllib.parse.quote(task["record_key"], safe=""))
        payload = self._payload(self._client.read_model_conditional(path))
        if payload.get("url") != task["link"] or not payload.get("files"):
            raise ValueError("source_attachment_identity_changed")
        return payload["files"]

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

    def read_flow_record(self, *, source_key: str, record_key: str) -> dict[str, Any]:
        """Fetch and fail-closed validate one complete authoritative flow record."""

        clean_source = str(source_key or "").strip()
        clean_record = str(record_key or "").strip()
        path = "/read-models/source-data/flow-records/{}/{}".format(
            urllib.parse.quote(clean_source, safe=""),
            urllib.parse.quote(clean_record, safe=""),
        )
        payload = self._payload(self._client.read_model_conditional(path))
        return _validate_flow_record_payload(
            payload,
            source_key=clean_source,
            record_key=clean_record,
        )

    @staticmethod
    def _payload(response) -> dict[str, Any]:
        if response.not_modified or not isinstance(response.envelope, dict):
            raise RuntimeError("source-data response did not contain an authoritative payload")
        payload = response.envelope.get("payload")
        if not isinstance(payload, dict):
            raise RuntimeError("source-data payload is malformed")
        return dict(payload)


def validate_flow_record_snapshot(
    payload: Mapping[str, Any],
    *,
    account_id: str,
    org_id: str,
) -> ValidatedViewSnapshot:
    """Run the normal desktop cloud validator over an exact-record leaf bundle."""

    clean_account = str(account_id or "").strip()
    clean_org = str(org_id or "").strip()
    if not clean_account or not clean_org:
        raise RuntimeError("flow-record cloud scope identity is missing")
    clean = _validate_flow_record_payload(
        payload,
        source_key=str(payload.get("source_key") or "").strip(),
        record_key=str(payload.get("record_key") or "").strip(),
    )
    snapshot = dict(clean["snapshot"])
    paging = snapshot.get("paging")
    paging = dict(paging) if isinstance(paging, Mapping) else {}
    scope = CloudScope(
        account_id=clean_account,
        org_id=clean_org,
        project_id="__org__",
        view_key="flow",
    )
    content_hash = canonical_snapshot_content_hash(snapshot)
    manifest = SnapshotManifest(
        scope=scope,
        revision=str(clean["projection_revision"]),
        content_hash=content_hash,
        event_sequence=int(clean["event_sequence"]),
        total_count=int(paging.get("total_count", snapshot.get("total_count", 0)) or 0),
        full_content_hash=str(paging.get("full_content_hash") or content_hash),
        logical_hash=str(paging.get("logical_hash") or content_hash),
        state=str(snapshot.get("state") or ""),
        presentation_contract_version=str(
            snapshot.get("presentation_contract_version") or ""
        ),
        missing_requirements=tuple(snapshot.get("missing_requirements") or ()),
    )
    return validate_view_snapshot(
        SnapshotEnvelope(manifest=manifest, payload=snapshot),
        expected_scope=scope,
    )


def _validate_flow_record_payload(
    payload: Mapping[str, Any],
    *,
    source_key: str,
    record_key: str,
) -> dict[str, Any]:
    clean = dict(payload)
    supplied_hash = str(clean.get("content_hash") or "").strip()
    hash_payload = dict(clean)
    hash_payload.pop("content_hash", None)
    if not supplied_hash or supplied_hash != canonical_content_hash(hash_payload):
        raise RuntimeError("flow-record content hash is invalid")
    if (
        clean.get("schema_version") != "source_data.flow_record.v1"
        or not source_key
        or not record_key
        or str(clean.get("source_key") or "") != source_key
        or str(clean.get("record_key") or "") != record_key
    ):
        raise RuntimeError("flow-record identity is invalid")
    source = clean.get("source")
    if (
        not isinstance(source, Mapping)
        or str(source.get("source_type") or "") != source_key
        or str(source.get("record_key") or "") != record_key
    ):
        raise RuntimeError("flow-record source identity is invalid")
    projection_revision = str(clean.get("projection_revision") or "").strip()
    try:
        event_sequence = int(clean.get("event_sequence"))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("flow-record event sequence is invalid") from exc
    snapshot = clean.get("snapshot")
    if (
        not projection_revision
        or event_sequence < 0
        or not isinstance(snapshot, Mapping)
        or snapshot.get("schema_version") != "cloud_ui_snapshot.v1"
        or snapshot.get("view_key") != "flow"
        or snapshot.get("complete") is not True
        or str(snapshot.get("projection_revision") or "") != projection_revision
    ):
        raise RuntimeError("flow-record snapshot authority is invalid")
    rows = snapshot.get("rows")
    if (
        not isinstance(rows, list)
        or not rows
        or int(snapshot.get("total_count") or 0) != len(rows)
    ):
        raise RuntimeError("flow-record leaf set is invalid")
    candidate_sources = snapshot.get("candidate_sources")
    expected_sources = source_keys_for_view("flow")
    if not isinstance(candidate_sources, Mapping) or any(
        key not in candidate_sources for key in expected_sources
    ):
        raise RuntimeError("flow-record candidate sources are incomplete")
    for candidate_key in expected_sources:
        parsed = parse_candidate_source(candidate_sources, candidate_key)
        if parsed.state in {"ready", "ready_empty"} and not parsed.revision:
            raise RuntimeError("flow-record candidate source revision is missing")
    for row in rows:
        values = row.get("values") if isinstance(row, Mapping) else None
        if (
            not isinstance(values, Mapping)
            or str(row.get("entity_type") or "") != "split_row"
            or bool(row.get("is_group") or values.get("is_group"))
            or str(values.get("source_key") or "") != source_key
            or str(values.get("record_key") or "") != record_key
        ):
            raise RuntimeError("flow-record leaf identity is invalid")
    return clean
