"""Unified right-click selection and action services for the UI redesign."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Mapping, Protocol

from ..db import (
    AuditLogDAO,
    CellStateDAO,
    ConflictLogDAO,
    Database,
    DownloadsIndexDAO,
    TranslationCacheDAO,
)
from ..master_data_sync import LOCAL_ORG_ID
from .permissions import ACTION_EDIT_BUSINESS, ACTION_VIEW, PermissionDecision, PermissionService
from .translate import TranslationResult, translate_text

ACTION_TRANSLATE = "translate.selected_cells"
ACTION_DOWNLOAD = "download.selected_rows"
ACTION_AI_ANALYZE = "ai.analyze_selection"
ACTION_RECONCILE = "reconcile.local_selection"
ACTION_MODIFY_DETAILS = "details.modify"


@dataclass(frozen=True)
class SelectionCell:
    row_id: str
    record_id: int
    field_key: str
    display_text: str
    record_key: str = ""
    source_key: str = ""
    request_no: str = ""
    row_id_trace: str = ""
    project_id: str = ""
    flow_url: str = ""
    trace_metadata: Mapping[str, Any] = field(default_factory=dict)
    lineage: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SelectionRow:
    row_id: str
    record_id: int
    record_key: str = ""
    source_key: str = ""
    request_no: str = ""
    project_id: str = ""
    flow_url: str = ""
    attachment_count: str = ""
    values: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SelectionContext:
    view_key: str
    cells: tuple[SelectionCell, ...]
    rows: tuple[SelectionRow, ...]
    anchor: SelectionCell | None = None

    @property
    def affected_record_keys(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(row.record_key for row in self.rows if row.record_key))


@dataclass(frozen=True)
class MenuAction:
    action_id: str
    label: str
    allowed: bool
    reason: str = ""


@dataclass(frozen=True)
class TranslationCellResult:
    cell: SelectionCell
    translated_text: str
    provider: str
    cached: bool
    wrote_back: bool = False


@dataclass(frozen=True)
class DownloadRequest:
    record_id: int
    record_key: str
    url: str
    source_key: str = ""
    request_no: str = ""


@dataclass(frozen=True)
class DownloadResult:
    request: DownloadRequest
    file_path: str
    status: str


@dataclass(frozen=True)
class ActionResult:
    action_id: str
    allowed: bool
    reason: str = ""
    payload: Mapping[str, Any] = field(default_factory=dict)


class Downloader(Protocol):
    def download(self, requests: tuple[DownloadRequest, ...]) -> tuple[DownloadResult, ...]: ...


class AISelectionProvider(Protocol):
    def analyze(self, payloads: tuple[Mapping[str, Any], ...]) -> Any: ...


class SelectionResolver:
    """Normalize single-cell, range, ctrl-cell and row selections into one shape."""

    def resolve(
        self,
        *,
        view_key: str,
        rows: list[Mapping[str, Any]],
        selected_cells: list[tuple[str, str]] | None = None,
        selected_ranges: list[tuple[list[str], list[str]]] | None = None,
        ctrl_selected_cells: list[tuple[str, str]] | None = None,
        selected_row_ids: list[str] | None = None,
        anchor: tuple[str, str] | None = None,
    ) -> SelectionContext:
        rows_by_id = {
            str(_row_value(row, "row_id") or _row_value(row, "row_key")): row for row in rows
        }
        cell_keys: list[tuple[str, str]] = []
        cell_keys.extend(selected_cells or ())
        cell_keys.extend(ctrl_selected_cells or ())
        for range_row_ids, range_field_keys in selected_ranges or ():
            for row_id in range_row_ids:
                for field_key in range_field_keys:
                    cell_keys.append((row_id, field_key))
        for row_id in selected_row_ids or ():
            row = rows_by_id.get(str(row_id))
            for field_key in _field_keys(row):
                cell_keys.append((str(row_id), field_key))
        if anchor and not cell_keys:
            cell_keys.append(anchor)

        cells = tuple(
            self._cell(rows_by_id[row_id], row_id, field_key)
            for row_id, field_key in dict.fromkeys((str(r), str(f)) for r, f in cell_keys)
            if row_id in rows_by_id and field_key
        )
        row_ids = list(selected_row_ids or ())
        row_ids.extend(cell.row_id for cell in cells)
        affected_rows = tuple(
            self._row(rows_by_id[row_id], row_id)
            for row_id in dict.fromkeys(str(row_id) for row_id in row_ids)
            if row_id in rows_by_id and _record_id(rows_by_id[row_id]) >= 0
        )
        anchor_cell = None
        if anchor and str(anchor[0]) in rows_by_id:
            anchor_cell = self._cell(rows_by_id[str(anchor[0])], str(anchor[0]), str(anchor[1]))
        return SelectionContext(view_key, cells, affected_rows, anchor_cell)

    def _cell(self, row: Mapping[str, Any], row_id: str, field_key: str) -> SelectionCell:
        values = _values(row)
        trace = {
            "row_id": row_id,
            "record_id": _record_id(row),
            "record_key": _trace_value(row, values, "record_key"),
            "source_key": _trace_value(row, values, "source_key"),
            "request_no": _trace_value(row, values, "request_no"),
            "project_id": _trace_value(row, values, "project_id", "summary_project_id"),
            "field_key": field_key,
        }
        return SelectionCell(
            row_id=row_id,
            record_id=_record_id(row),
            field_key=field_key,
            display_text=str(values.get(field_key) or _raw_values(row).get(field_key) or ""),
            record_key=str(trace["record_key"] or ""),
            source_key=str(trace["source_key"] or ""),
            request_no=str(trace["request_no"] or ""),
            row_id_trace=row_id,
            project_id=str(trace["project_id"] or ""),
            flow_url=str(_trace_value(row, values, "flow_url", "url") or ""),
            trace_metadata=trace,
            lineage=_lineage_for(row, field_key),
        )

    def _row(self, row: Mapping[str, Any], row_id: str) -> SelectionRow:
        values = _values(row)
        return SelectionRow(
            row_id=row_id,
            record_id=_record_id(row),
            record_key=str(_trace_value(row, values, "record_key") or ""),
            source_key=str(_trace_value(row, values, "source_key") or ""),
            request_no=str(_trace_value(row, values, "request_no") or ""),
            project_id=str(_trace_value(row, values, "project_id", "summary_project_id") or ""),
            flow_url=str(_trace_value(row, values, "flow_url", "url") or ""),
            attachment_count=str(
                _trace_value(row, values, "attachment_count", "flow_attachment_count") or ""
            ),
            values=values,
        )


class RightClickActionService:
    """Action registry and executor shared by future grid/view controllers."""

    def __init__(
        self,
        db: Database,
        *,
        org_id: str = LOCAL_ORG_ID,
        permission_service: PermissionService | None = None,
        translator: Callable[[str], str | TranslationResult] | None = None,
        downloader: Downloader | None = None,
        ai_provider: AISelectionProvider | None = None,
    ):
        self.db = db
        self.org_id = org_id
        self.permissions = permission_service or PermissionService(db, org_id=org_id)
        self.translator = translator
        self.downloader = downloader
        self.ai_provider = ai_provider
        self.downloads = DownloadsIndexDAO(db)
        self.translation_cache = TranslationCacheDAO(db)
        self.cell_state = CellStateDAO(db)
        self.audit = AuditLogDAO(db)
        self.conflicts = ConflictLogDAO(db)

    def available_actions(
        self, context: SelectionContext, *, user_id: str = "local"
    ) -> tuple[MenuAction, ...]:
        return (
            self._menu_action(ACTION_TRANSLATE, "Translate selected cells", context, user_id),
            self._menu_action(ACTION_DOWNLOAD, "Download selected rows", context, user_id),
            self._menu_action(
                ACTION_AI_ANALYZE, "AI analyze selected rows/cells", context, user_id
            ),
            self._menu_action(
                ACTION_RECONCILE, "Local reconcile selected rows (OCR)", context, user_id
            ),
            self._menu_action(ACTION_MODIFY_DETAILS, "Modify details", context, user_id),
        )

    def translate_selection(
        self,
        context: SelectionContext,
        *,
        user_id: str = "local",
        write_back: bool = False,
    ) -> ActionResult:
        decision = self._ensure_permission(
            context,
            user_id,
            ACTION_EDIT_BUSINESS if write_back else ACTION_VIEW,
        )
        if not decision.allowed:
            return ActionResult(ACTION_TRANSLATE, False, decision.reason)
        results = []
        for cell in context.cells:
            translated = self._translate(cell.display_text)
            self.translation_cache.put(
                _translation_cache_key(cell.display_text),
                cell.display_text,
                translated.text,
                translated.provider,
            )
            if write_back:
                self.cell_state.upsert(
                    cell.record_id, cell.field_key, translated.text, source="user"
                )
            results.append(
                TranslationCellResult(
                    cell=cell,
                    translated_text=translated.text,
                    provider=translated.provider,
                    cached=translated.cached,
                    wrote_back=write_back,
                )
            )
        return ActionResult(
            ACTION_TRANSLATE,
            True,
            payload={"translations": tuple(asdict(result) for result in results)},
        )

    def download_selection(
        self, context: SelectionContext, *, user_id: str = "local"
    ) -> ActionResult:
        decision = self._ensure_permission(context, user_id, ACTION_VIEW)
        if not decision.allowed:
            return ActionResult(ACTION_DOWNLOAD, False, decision.reason)
        requests = tuple(
            DownloadRequest(
                record_id=row.record_id,
                record_key=row.record_key,
                url=row.flow_url,
                source_key=row.source_key,
                request_no=row.request_no,
            )
            for row in context.rows
            if row.record_id >= 0 and row.flow_url
        )
        if not requests:
            return ActionResult(ACTION_DOWNLOAD, False, "no downloadable rows in selection")
        if self.downloader is None:
            return ActionResult(ACTION_DOWNLOAD, False, "download adapter is not configured")
        results = self.downloader.download(requests)
        for result in results:
            if result.status == "success" and result.file_path:
                self.downloads.mark_downloaded(
                    result.request.record_id,
                    _link_hash(result.request.url),
                    result.file_path,
                )
        return ActionResult(
            ACTION_DOWNLOAD,
            True,
            payload={
                "requests": tuple(asdict(request) for request in requests),
                "results": tuple(asdict(result) for result in results),
            },
        )

    def ai_analyze_selection(
        self, context: SelectionContext, *, user_id: str = "local"
    ) -> ActionResult:
        decision = self._ensure_permission(context, user_id, ACTION_VIEW)
        if not decision.allowed:
            return ActionResult(ACTION_AI_ANALYZE, False, decision.reason)
        payloads = tuple(
            _ai_payload(cell, context) for cell in (context.cells or _row_anchor_cells(context))
        )
        if self.ai_provider is None:
            return ActionResult(
                ACTION_AI_ANALYZE,
                True,
                payload={"ai_payloads": payloads, "analysis": None},
            )
        analysis = self.ai_provider.analyze(payloads)
        return ActionResult(
            ACTION_AI_ANALYZE,
            True,
            payload={"ai_payloads": payloads, "analysis": analysis},
        )

    def modify_details(self, context: SelectionContext, *, user_id: str = "local") -> ActionResult:
        decision = self._ensure_permission(context, user_id, ACTION_VIEW)
        if not decision.allowed:
            return ActionResult(ACTION_MODIFY_DETAILS, False, decision.reason)
        cell = context.anchor or (context.cells[0] if context.cells else None)
        if cell is None:
            return ActionResult(ACTION_MODIFY_DETAILS, False, "no selected cell")
        details = self._details_for_cell(cell)
        return ActionResult(ACTION_MODIFY_DETAILS, True, payload={"details": details})

    def _details_for_cell(self, cell: SelectionCell) -> Mapping[str, Any]:
        conflicts = _conflict_rows(self.db, cell)
        if cell.field_key.startswith("override_"):
            override = _override_row(self.db, self.org_id, cell.project_id, cell.field_key)
            return {
                "kind": "override",
                "field_key": cell.field_key,
                "default_value": override.get("default_value_at_edit", ""),
                "override_value": override.get("override_value", ""),
                "reason": override.get("reason", ""),
                "audit_history": _audit_rows(self.db, cell, entity_type="project_cost_override"),
                "conflicts": conflicts,
            }
        if cell.lineage:
            return {
                "kind": "formula",
                "field_key": cell.field_key,
                "lineage": cell.lineage,
                "conflicts": conflicts,
            }
        return {
            "kind": "manual",
            "field_key": cell.field_key,
            "current_value": cell.display_text,
            "audit_history": _audit_rows(self.db, cell),
            "conflicts": conflicts,
        }

    def _menu_action(
        self,
        action_id: str,
        label: str,
        context: SelectionContext,
        user_id: str,
    ) -> MenuAction:
        decision = self._ensure_permission(context, user_id, ACTION_VIEW)
        return MenuAction(action_id, label, decision.allowed, decision.reason)

    def _ensure_permission(
        self, context: SelectionContext, user_id: str, action: str
    ) -> PermissionDecision:
        project_ids = tuple(
            dict.fromkeys(
                item.project_id for item in (*context.rows, *context.cells) if item.project_id
            )
        )
        if not project_ids:
            return self.permissions.check(user_id, action, scope={})
        for project_id in project_ids:
            decision = self.permissions.check(user_id, action, scope={"project_id": project_id})
            if not decision.allowed:
                return decision
        return decision

    def _translate(self, text: str) -> TranslationResult:
        if self.translator is None:
            return translate_text(text, db=self.db)
        result = self.translator(text)
        if isinstance(result, TranslationResult):
            return result
        return TranslationResult(str(result), "mock", False)


def _row_value(row: Mapping[str, Any], key: str) -> Any:
    if key in row:
        return row[key]
    values = row.get("values")
    if isinstance(values, Mapping):
        return values.get(key)
    return None


def _values(row: Mapping[str, Any]) -> Mapping[str, Any]:
    values = row.get("values") or row.get("cells") or {}
    return values if isinstance(values, Mapping) else {}


def _raw_values(row: Mapping[str, Any]) -> Mapping[str, Any]:
    values = row.get("raw_cells") or {}
    return values if isinstance(values, Mapping) else {}


def _field_keys(row: Mapping[str, Any] | None) -> tuple[str, ...]:
    if not row:
        return ()
    return tuple(str(key) for key in _values(row).keys())


def _record_id(row: Mapping[str, Any]) -> int:
    try:
        return int(row.get("record_id", -1))
    except (TypeError, ValueError):
        return -1


def _trace_value(row: Mapping[str, Any], values: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key]
        if key in values and values[key] not in (None, ""):
            return values[key]
    raw = _raw_values(row)
    for key in keys:
        if key in raw and raw[key] not in (None, ""):
            return raw[key]
    return ""


def _lineage_for(row: Mapping[str, Any], field_key: str) -> Mapping[str, Any]:
    lineage = row.get("lineage") or {}
    if not isinstance(lineage, Mapping):
        return {}
    item = lineage.get(field_key)
    if item is None:
        return {}
    if hasattr(item, "__dataclass_fields__"):
        return asdict(item)
    return dict(item) if isinstance(item, Mapping) else {"value": item}


def _row_anchor_cells(context: SelectionContext) -> tuple[SelectionCell, ...]:
    return tuple(
        SelectionCell(
            row_id=row.row_id,
            record_id=row.record_id,
            field_key="",
            display_text="",
            record_key=row.record_key,
            source_key=row.source_key,
            request_no=row.request_no,
            project_id=row.project_id,
            flow_url=row.flow_url,
            trace_metadata={
                "row_id": row.row_id,
                "record_id": row.record_id,
                "record_key": row.record_key,
                "source_key": row.source_key,
                "request_no": row.request_no,
            },
        )
        for row in context.rows
    )


def _ai_payload(cell: SelectionCell, context: SelectionContext) -> Mapping[str, Any]:
    return {
        "view_key": context.view_key,
        "record_key": cell.record_key,
        "source_key": cell.source_key,
        "request_no": cell.request_no,
        "row_id": cell.row_id,
        "record_id": cell.record_id,
        "field_key": cell.field_key,
        "selected_text": cell.display_text,
        "trace_metadata": dict(cell.trace_metadata),
    }


def _translation_cache_key(text: str, src: str = "auto", dst: str = "zh") -> str:
    payload = f"{src}|{dst}|{text}".encode("utf-8")
    return hashlib.sha1(payload).hexdigest()


def _link_hash(url: str) -> str:
    return hashlib.sha1(str(url or "").strip().encode("utf-8")).hexdigest()


def _audit_rows(
    db: Database,
    cell: SelectionCell,
    *,
    entity_type: str = "",
) -> tuple[Mapping[str, Any], ...]:
    params: list[Any] = []
    where = ["field_key=?"]
    params.append(cell.field_key)
    entity_keys = [cell.record_key, cell.row_id]
    if cell.project_id:
        entity_keys.append(f"{cell.project_id}:{cell.field_key}")
    placeholders = ",".join("?" for _ in entity_keys)
    where.append(f"entity_key IN ({placeholders})")
    params.extend(entity_keys)
    if entity_type:
        where.append("entity_type=?")
        params.append(entity_type)
    rows = db.fetchall(
        f"""
        SELECT * FROM audit_log
        WHERE {" AND ".join(where)}
        ORDER BY created_at ASC, id ASC
        """,
        params,
    )
    return tuple(_json_row(row) for row in rows)


def _conflict_rows(db: Database, cell: SelectionCell) -> tuple[Mapping[str, Any], ...]:
    keys = [cell.record_key, cell.row_id]
    placeholders = ",".join("?" for _ in keys)
    rows = db.fetchall(
        f"""
        SELECT * FROM conflict_log
        WHERE field_key=? AND entity_key IN ({placeholders})
        ORDER BY created_at ASC, id ASC
        """,
        [cell.field_key, *keys],
    )
    return tuple(_json_row(row) for row in rows)


def _override_row(db: Database, org_id: str, project_id: str, field_key: str) -> Mapping[str, Any]:
    row = db.fetchone(
        """
        SELECT * FROM cloud_project_cost_overrides
        WHERE org_id=? AND project_id=? AND field_key=? AND is_deleted=0
        """,
        (org_id, project_id, field_key),
    )
    return _json_row(row) if row else {}


def _json_row(row: Any) -> Mapping[str, Any]:
    out = {key: row[key] for key in row.keys()}
    for key in ("payload_json", "raw_json"):
        if key in out:
            try:
                out[key.removesuffix("_json")] = json.loads(out[key] or "{}")
            except json.JSONDecodeError:
                out[key.removesuffix("_json")] = {}
    return out
