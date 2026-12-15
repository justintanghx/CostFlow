"""Cloud-authoritative, permission-scoped source-row inspection reads."""

from __future__ import annotations

import base64
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from starlette.concurrency import run_in_threadpool

from costflow.services.cloud_dropdown_candidates import (
    source_keys_for_view,
    unavailable_source_payload,
)

from .currency import normalize_currency
from .models import ReadModelEnvelope, UserContext
from .read_models import ReadModelUnavailable, build_read_model_envelope

QueryRunner = Callable[[str, tuple[Any, ...]], Sequence[Mapping[str, Any]]]

SOURCE_TYPES = ("speed_lark", "payment_lark", "ramp")
CANONICAL_FIELDS = (
    "flow_type",
    "request_no",
    "status",
    "desc_project",
    "has_attachment",
    "attachment_count",
    "desc_reason",
    "desc_details",
    "desc_cost_code",
    "sw_cost_code",
    "payer",
    "payee",
    "amount",
    "flow_split_amount",
    "sw_split_amount",
    "d_door_numbers",
    "fg_door_numbers",
    "desc_project_addr",
    "sw_project_addr",
    "split_row_type",
    "split_basis",
    "remark",
    "currency",
)
PROVENANCE_FIELDS = (
    "source_artifact_path",
    "source_sheet",
    "source_record_id",
    "source_batch_id",
    "imported_at",
    "updated_at",
)


class SourceDataUnavailable(RuntimeError):
    """Raised when a requested authoritative source record is unavailable."""


class SourceDataNotFound(SourceDataUnavailable):
    """Raised when authority is healthy but the requested row does not exist."""


class InvalidSourceDataCursor(ValueError):
    """Raised when a project source-data cursor is stale or out of scope."""


class PostgresSourceDataProvider:
    """Read raw/canonical source rows using the existing restricted DB runner."""

    def __init__(
        self,
        *,
        query_runner: QueryRunner,
        org_id: str = "local",
        flow_record_reader: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self._query_runner = query_runner
        self._org_id = str(org_id or "local")
        self._flow_record_reader = flow_record_reader

    @classmethod
    def from_read_model_provider(cls, provider: Any) -> PostgresSourceDataProvider:
        """Reuse the configured provider's bounded PostgreSQL read path."""
        query_runner = getattr(provider, "_fetchall", None)
        if not callable(query_runner):
            raise TypeError("read-model provider does not expose a PostgreSQL query runner")
        return cls(
            query_runner=query_runner,
            org_id=str(getattr(provider, "_org_id", "local") or "local"),
            flow_record_reader=getattr(provider, "flow_record", None),
        )

    @property
    def org_id(self) -> str:
        return self._org_id

    def source_row(self, *, source_key: str, record_key: str) -> dict[str, Any]:
        clean_source = _source_key(source_key)
        clean_record = str(record_key or "").strip()
        if not clean_record:
            raise ValueError("record_key is required")
        projection_revision = self._projection_revision()
        rows = self._fetchall(
            _SOURCE_ROW_SQL,
            (self._org_id, self._org_id, clean_source, clean_record),
        )
        if not rows:
            raise SourceDataNotFound("authoritative source row was not found")
        row = _source_data_row(rows[0], projection_revision=projection_revision)
        return {
            "schema_version": "source_data.row.v1",
            **row,
        }

    def flow_record(self, *, source_key: str, record_key: str) -> dict[str, Any]:
        """Read one exact source record and its complete persisted leaf set."""

        clean_source = _source_key(source_key)
        clean_record = str(record_key or "").strip()
        if not clean_record:
            raise ValueError("record_key is required")
        if not callable(self._flow_record_reader):
            raise SourceDataUnavailable("authoritative flow-record reader is unavailable")
        try:
            payload = self._flow_record_reader(
                source_key=clean_source,
                record_key=clean_record,
            )
        except ReadModelUnavailable as exc:
            raise SourceDataUnavailable(str(exc)) from exc
        if not isinstance(payload, Mapping):
            raise SourceDataUnavailable("authoritative flow-record payload is malformed")
        source = payload.get("source")
        if (
            not isinstance(source, Mapping)
            or str(source.get("source_type") or "") != clean_source
            or str(source.get("record_key") or "") != clean_record
        ):
            raise SourceDataUnavailable("authoritative flow-record identity is malformed")
        return dict(payload)

    def project_source_rows(
        self,
        *,
        project_id: str,
        source_keys: tuple[str, ...] = (),
        limit: int = 200,
        cursor: str = "",
    ) -> dict[str, Any]:
        clean_project = str(project_id or "").strip()
        if not clean_project:
            raise ValueError("project_id is required")
        clean_sources = tuple(dict.fromkeys(_source_key(item) for item in source_keys))
        clean_limit = max(1, min(int(limit or 200), 500))
        projection_revision = self._projection_revision()
        after = _decode_cursor(
            cursor,
            project_id=clean_project,
            source_keys=clean_sources,
            projection_revision=projection_revision,
        )
        where = ""
        params: list[Any] = [
            self._org_id,
            self._org_id,
            clean_project,
        ]
        if clean_sources:
            where += " and source.source_key=any(%s)"
            params.append(list(clean_sources))
        if after:
            where += " and (source.source_key,source.record_key)>(%s,%s)"
            params.extend(after)
        rows = self._fetchall(
            _PROJECT_SOURCE_ROWS_SQL.format(extra_where=where),
            tuple(params + [clean_limit + 1]),
        )
        has_more = len(rows) > clean_limit
        page = rows[:clean_limit]
        rendered = [
            _source_data_row(row, projection_revision=projection_revision) for row in page
        ]
        next_cursor = ""
        if has_more and rendered:
            last = rendered[-1]
            next_cursor = _encode_cursor(
                project_id=clean_project,
                source_keys=clean_sources,
                projection_revision=projection_revision,
                key=(last["source_type"], last["record_key"]),
            )
        return {
            "schema_version": "source_data.project.v1",
            "project_id": clean_project,
            "source_keys": list(clean_sources),
            "projection_revision": projection_revision,
            "rows": rendered,
            "has_more": has_more,
            "next_cursor": next_cursor,
        }

    def _projection_revision(self) -> int:
        rows = self._fetchall(
            "select coalesce(max(output_revision),0) as projection_revision "
            "from business_flow_projection_outputs",
            (),
        )
        revision = int((rows[0] if rows else {}).get("projection_revision") or 0)
        if revision <= 0:
            raise SourceDataUnavailable("authoritative flow projection is unavailable")
        return revision

    def _fetchall(self, query: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        return [dict(row) for row in self._query_runner(query, params)]


def create_source_data_router(
    provider: PostgresSourceDataProvider,
    *,
    require_user: Callable[[], Awaitable[UserContext]],
    candidate_sources_reader: Callable[
        [], Awaitable[Mapping[str, Any]]
    ]
    | None = None,
) -> APIRouter:
    """Build authenticated read-only source and exact-record routes."""
    router = APIRouter()

    @router.get(
        "/read-models/source-data/rows/{source_key}/{record_key:path}",
        response_model=ReadModelEnvelope,
    )
    async def read_source_row(
        source_key: str,
        record_key: str,
        user: UserContext = Depends(require_user),
    ) -> ReadModelEnvelope:
        _require_org_access(provider, user)
        try:
            payload = await run_in_threadpool(
                lambda: provider.source_row(source_key=source_key, record_key=record_key)
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={"code": "invalid_source_row"}) from exc
        except SourceDataNotFound as exc:
            raise HTTPException(status_code=404, detail={"code": "source_row_not_found"}) from exc
        except SourceDataUnavailable as exc:
            raise HTTPException(
                status_code=503, detail={"code": "source_data_unavailable"}
            ) from exc
        _require_row_access(payload, user)
        return build_read_model_envelope(
            "source_data_row",
            scope={"source_key": source_key, "record_key": record_key},
            payload=payload,
        )

    @router.get("/read-models/source-data/attachments/{source_key}/{record_key:path}",
                response_model=ReadModelEnvelope)
    async def read_attachments(source_key: str, record_key: str, response: Response,
                               user: UserContext = Depends(require_user)) -> ReadModelEnvelope:
        _require_org_access(provider, user)
        response.headers["Cache-Control"] = "private, no-store"
        try:
            row = await run_in_threadpool(lambda: provider.source_row(source_key=source_key, record_key=record_key))
            _require_row_access(row, user)
            from .native_approval_instances import current_attachment_links

            payload = await current_attachment_links(row, user.org_id)
        except (SourceDataNotFound, ValueError, KeyError, TypeError, SourceDataUnavailable, RuntimeError):
            raise HTTPException(503, detail={"code": "source_attachments_unavailable"}) from None
        return build_read_model_envelope("source_data_attachments",
            scope={"source_key": source_key, "record_key": record_key}, payload=payload)

    @router.get(
        "/read-models/source-data/flow-records/{source_key}/{record_key:path}",
        response_model=ReadModelEnvelope,
    )
    async def read_flow_record(
        source_key: str,
        record_key: str,
        user: UserContext = Depends(require_user),
    ) -> ReadModelEnvelope:
        _require_org_access(provider, user)
        try:
            native = await run_in_threadpool(
                lambda: provider.flow_record(
                    source_key=source_key,
                    record_key=record_key,
                )
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_flow_record"},
            ) from exc
        except SourceDataUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "flow_record_unavailable"},
            ) from exc
        source = dict(native.get("source") or {})
        _require_row_access(source, user)
        flow_native = {key: value for key, value in native.items() if key != "source"}
        source_keys = source_keys_for_view("flow")
        candidate_sources = {
            key: unavailable_source_payload(key) for key in source_keys
        }
        if candidate_sources_reader is not None:
            try:
                supplied_sources = await candidate_sources_reader()
            except Exception:  # noqa: BLE001 - each unavailable source stays explicit
                supplied_sources = {}
            if isinstance(supplied_sources, Mapping):
                candidate_sources = {
                    key: (
                        dict(supplied_sources[key])
                        if isinstance(supplied_sources.get(key), Mapping)
                        else unavailable_source_payload(key)
                    )
                    for key in source_keys
                }
        from costflow.services.cloud_runtime import canonical_content_hash

        from .runtime_snapshots import normalize_runtime_snapshot

        result = {
            "schema_version": "source_data.flow_record.v1",
            "source_key": str(native.get("source_key") or ""),
            "record_key": str(native.get("record_key") or ""),
            "record_id": int(native.get("record_id") or 0),
            "projection_revision": str(native.get("projection_revision") or ""),
            "event_sequence": int(native.get("event_sequence") or 0),
            "source": source,
            "snapshot": normalize_runtime_snapshot(
                "flow",
                flow_native,
                candidate_sources=candidate_sources,
            ),
        }
        result["content_hash"] = canonical_content_hash(result)
        return build_read_model_envelope(
            "source_data_flow_record",
            scope={"source_key": source_key, "record_key": record_key},
            payload=result,
        )

    @router.get(
        "/read-models/source-data/projects/{project_id:path}",
        response_model=ReadModelEnvelope,
    )
    async def read_project_source_rows(
        project_id: str,
        source_keys: list[str] = Query(default_factory=list),
        limit: int = Query(default=200, ge=1, le=500),
        cursor: str = Query(default=""),
        user: UserContext = Depends(require_user),
    ) -> ReadModelEnvelope:
        _require_org_access(provider, user)
        _require_project_access(project_id, user)
        try:
            payload = await run_in_threadpool(
                lambda: provider.project_source_rows(
                    project_id=project_id,
                    source_keys=tuple(source_keys),
                    limit=limit,
                    cursor=cursor,
                )
            )
        except InvalidSourceDataCursor as exc:
            raise HTTPException(
                status_code=400, detail={"code": "invalid_source_data_cursor"}
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={"code": "invalid_source_scope"}) from exc
        except SourceDataUnavailable as exc:
            raise HTTPException(
                status_code=503, detail={"code": "source_data_unavailable"}
            ) from exc
        return build_read_model_envelope(
            "project_source_data",
            scope={
                "project_id": project_id,
                "source_keys": list(source_keys),
                "limit": limit,
                "cursor": cursor,
            },
            payload=payload,
        )

    return router


def _require_org_access(provider: PostgresSourceDataProvider, user: UserContext) -> None:
    if str(user.org_id or "").strip() != provider.org_id:
        raise HTTPException(status_code=403, detail={"code": "organization_access_denied"})


def _require_project_access(project_id: str, user: UserContext) -> None:
    # Project grants limit edits, not reads of authoritative source rows.
    del project_id, user


def _require_row_access(payload: Mapping[str, Any], user: UserContext) -> None:
    # Authentication and organization identity are checked by the router.
    del payload, user


def _source_data_row(row: Mapping[str, Any], *, projection_revision: int) -> dict[str, Any]:
    raw_fields = _json_object(row.get("raw_json"))
    currency = normalize_currency(raw_fields.get("currency") or row.get("currency"))
    recognition = _json_list(row.get("recognition_rows"))
    canonical = {key: row.get(key) for key in CANONICAL_FIELDS}
    canonical["currency"] = currency
    provenance = {key: row.get(key) for key in PROVENANCE_FIELDS}
    provenance["logical_row"] = row.get("source_row")
    content_hash = str(row.get("content_hash") or "").strip()
    if not content_hash:
        raise SourceDataUnavailable("authoritative source-row fingerprint is unavailable")
    return {
        "source_type": str(row.get("source_key") or ""),
        "currency": currency,
        "record_key": str(row.get("record_key") or ""),
        "raw_fields": raw_fields,
        "canonical_fields": canonical,
        "provenance": provenance,
        "recognition": recognition,
        "recognized_project_ids": sorted(
            {
                str(item.get("project_id") or "").strip()
                for item in recognition
                if str(item.get("project_id") or "").strip()
            }
        ),
        "url": str(row.get("url") or ""),
        "revision": int(row.get("revision") or 0),
        "projection_revision": int(projection_revision),
        "fingerprint_revision": int(row.get("fingerprint_revision") or 0),
        "content_hash": content_hash,
    }


def _source_key(value: Any) -> str:
    clean = str(value or "").strip()
    if clean not in SOURCE_TYPES:
        raise ValueError(f"unsupported source type: {clean}")
    return clean


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {"raw_json": value}
        if isinstance(parsed, Mapping):
            return {str(key): item for key, item in parsed.items()}
    return {}


def _json_list(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, str) and value.strip():
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return []
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    rows = [dict(item) for item in value if isinstance(item, Mapping)]
    return sorted(
        rows,
        key=lambda item: json.dumps(
            item, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
        ),
    )


def _encode_cursor(
    *,
    project_id: str,
    source_keys: tuple[str, ...],
    projection_revision: int,
    key: tuple[str, str],
) -> str:
    raw = json.dumps(
        {
            "project_id": project_id,
            "source_keys": list(source_keys),
            "projection_revision": projection_revision,
            "key": list(key),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(
    cursor: str,
    *,
    project_id: str,
    source_keys: tuple[str, ...],
    projection_revision: int,
) -> tuple[str, str] | None:
    clean = str(cursor or "").strip()
    if not clean:
        return None
    try:
        padded = clean + "=" * (-len(clean) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except (ValueError, json.JSONDecodeError) as exc:
        raise InvalidSourceDataCursor("source-data cursor is malformed") from exc
    if (
        payload.get("project_id") != project_id
        or tuple(payload.get("source_keys") or ()) != source_keys
        or int(payload.get("projection_revision") or 0) != projection_revision
    ):
        raise InvalidSourceDataCursor("source-data cursor scope or revision changed")
    key = tuple(str(item or "") for item in payload.get("key") or ())
    if len(key) != 2 or not all(key):
        raise InvalidSourceDataCursor("source-data cursor key is invalid")
    return key[0], key[1]


_SOURCE_COLUMNS = """
source.source_key,source.record_key,source.flow_type,source.request_no,source.status,
source.desc_project,source.has_attachment,source.url,source.attachment_count,
source.desc_reason,source.desc_details,source.desc_cost_code,source.sw_cost_code,
source.payer,source.payee,source.amount,source.flow_split_amount,source.sw_split_amount,
source.d_door_numbers,source.fg_door_numbers,source.desc_project_addr,
source.sw_project_addr,source.split_row_type,source.split_basis,source.remark,
source.source_artifact_path,source.source_sheet,source.source_row,
source.source_record_id,source.imported_at,source.updated_at,source.raw_json,
source.source_batch_id,source.revision
"""

_SOURCE_ROW_SQL = f"""
select {_SOURCE_COLUMNS},fingerprint.row_fingerprint content_hash,
       fingerprint.output_revision fingerprint_revision,
       coalesce(recognition.recognition_rows,'[]'::jsonb) recognition_rows
from source_transactions source
join business_source_fingerprint_rows fingerprint
  on fingerprint.org_id=source.org_id and fingerprint.source_key=source.source_key
 and fingerprint.record_key=source.record_key
 and (source.updated_at<=0 or fingerprint.updated_at>=to_timestamp(source.updated_at))
left join lateral (
  select jsonb_agg(distinct jsonb_build_object(
    'project_id',leaf.recognized_project_id,
    'project_name',leaf.recognized_project_name,
    'cost_code',leaf.recognized_cost_code,
    'cost_code_state',leaf.recognized_cost_code_state
  )) recognition_rows
  from business_flow_projection_leaf_rows leaf
  where leaf.org_id=%s and leaf.is_leaf=true
    and leaf.source_key=source.source_key and leaf.record_key=source.record_key
) recognition on true
where source.org_id=%s and source.source_key=%s and source.record_key=%s
  and coalesce(source.is_deleted,0)=0
"""

_PROJECT_SOURCE_ROWS_SQL = f"""
select {_SOURCE_COLUMNS},fingerprint.row_fingerprint content_hash,
       fingerprint.output_revision fingerprint_revision,
       jsonb_agg(distinct jsonb_build_object(
  'project_id',leaf.recognized_project_id,
  'project_name',leaf.recognized_project_name,
  'cost_code',leaf.recognized_cost_code,
  'cost_code_state',leaf.recognized_cost_code_state
)) recognition_rows
from source_transactions source
join business_source_fingerprint_rows fingerprint
  on fingerprint.org_id=source.org_id and fingerprint.source_key=source.source_key
 and fingerprint.record_key=source.record_key
 and (source.updated_at<=0 or fingerprint.updated_at>=to_timestamp(source.updated_at))
join business_flow_projection_leaf_rows leaf
  on leaf.source_key=source.source_key and leaf.record_key=source.record_key
 and leaf.org_id=%s and leaf.is_leaf=true
where source.org_id=%s and leaf.recognized_project_id=%s
  and coalesce(source.is_deleted,0)=0{{extra_where}}
group by source.source_key,source.record_key,
         fingerprint.row_fingerprint,fingerprint.output_revision
order by source.source_key,source.record_key
limit %s
"""
