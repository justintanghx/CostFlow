"""Live, read-only Lark source capture into caller-owned unpublished page sinks.

The collector supplies acquisition facts, not a financial publication decision.
JSON capture does not retain whole tables. Native master XLSX export retains
one bounded workbook for the original importer. Neither path sends a navigation
view, filter or sort to the Base search endpoint.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass, replace
from urllib.parse import quote, urlsplit
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

from costflow.integrations.lark_api_capture import CaptureError, capture_table_async
from costflow.integrations.lark_api_registry import SourceRegistration, registered_sources
from costflow.integrations.lark_budget_selection import paused_sfh_sheet_ids, sfh_sheet_selection
from costflow.integrations.lark_document_links import (
    BudgetLinkObservation,
    budget_directory_fields,
    directory_project_name,
    observe_budget_link,
    resolve_wiki,
)


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _sheet_col(number: int) -> str:
    result = ""
    while number:
        number, digit = divmod(number - 1, 26)
        result = chr(65 + digit) + result
    return result


_DIRECT_SHEET_VALUE = re.compile(
    r"=\s*(?:'((?:[^']|'')+)'|([^'!]+))!\$?([A-Z]+)\$?([1-9][0-9]*)\s*\Z"
)


@dataclass(frozen=True)
class LiveSheetReceipt:
    document_token: str
    sheet_id: str
    pages: int
    semantic_hash: str
    revision: str | None
    rows: int
    columns: int


class LarkLiveCapture:
    def __init__(self, transport):
        self.transport = transport

    async def resolve(self, source: SourceRegistration) -> SourceRegistration:
        if source.document_kind != "wiki":
            return source
        data = (await self.transport.request(
            "GET", "/open-apis/wiki/v2/spaces/get_node",
            params={"token": source.document_token},
        ))["data"]
        return resolve_wiki(source, data["node"])

    async def master_excel(self, source_id: str, *, cancelled=lambda: False) -> dict:
        """Export one registered master workbook; bind its exact target tab."""
        from business_api.import_lifecycle import inspect_archive

        if source_id not in {"project_master", "vendor_master"}:
            raise CaptureError("lark_master_excel_source_unapproved")
        registered = next(source for source in registered_sources() if source.source_id == source_id)
        source = await self.resolve(registered)
        if source.document_kind != "sheets" or not source.sheet_id:
            raise CaptureError("lark_master_excel_sheet_required")
        before = (await self.sheets(source.document_token,
                  selected_sheet_ids=frozenset({source.sheet_id})))[source.sheet_id]
        title = before.get("title")
        if not isinstance(title, str) or not title or len(title) > 128:
            raise CaptureError("lark_master_excel_title_invalid")
        if cancelled():
            raise asyncio.CancelledError
        created = await self.transport.request(
            "POST", "/open-apis/drive/v1/export_tasks", attempts=1,
            body={"file_extension": "xlsx", "token": source.document_token, "type": "sheet"})
        ticket = created.get("data", {}).get("ticket")
        if not isinstance(ticket, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", ticket):
            raise CaptureError("lark_master_excel_ticket_invalid")
        result = None
        for _ in range(30):
            if cancelled():
                raise asyncio.CancelledError
            envelope = await self.transport.request(
                "GET", f"/open-apis/drive/v1/export_tasks/{ticket}",
                params={"token": source.document_token})
            result = envelope.get("data", {}).get("result")
            if not isinstance(result, dict) or type(result.get("job_status")) is not int:
                raise CaptureError("lark_master_excel_status_invalid")
            if result["job_status"] == 0:
                break
            if result["job_status"] not in {1, 2}:
                raise CaptureError("lark_master_excel_export_failed")
            await asyncio.sleep(1)
        else:
            raise CaptureError("lark_master_excel_export_timeout")
        if result.get("file_extension") != "xlsx" or result.get("type") != "sheet":
            raise CaptureError("lark_master_excel_result_changed")
        # Lark export status may omit the optional source-token echo. Creation
        # and ticket polling remain bound to the same resolved registered source.
        if "token" in result and (type(result["token"]) is not str
                                  or result["token"] != source.document_token):
            # A present invalid echo is still rejected; never retain its value.
            value = result["token"]
            if value is None:
                failure = "null"
            elif type(value) is not str:
                failure = "non_string"
            elif not value:
                failure = "empty"
            elif len(value) > 200:
                failure = "invalid_length"
            elif value.strip() == source.document_token:
                failure = "whitespace_mismatch"
            elif value.casefold() == source.document_token.casefold():
                failure = "case_mismatch"
            else:
                failure = "value_mismatch"
            error = CaptureError("lark_master_excel_document_changed")
            error.capture_identity_failure = failure
            raise error
        payload = await self.transport.download_export(result.get("file_token"))
        if not isinstance(payload, bytes) or not payload:
            raise CaptureError("lark_master_excel_download_invalid")
        if type(result.get("file_size")) is not int or result["file_size"] != len(payload):
            raise CaptureError("lark_master_excel_size_changed")
        try:
            inspect_archive(payload)
            with ZipFile(BytesIO(payload)) as archive:
                names = [item.attrib.get("name") for item in ElementTree.fromstring(
                    archive.read("xl/workbook.xml")).iter()
                    if item.tag.rsplit("}", 1)[-1] == "sheet"]
            if names.count(title) != 1:
                raise CaptureError("lark_master_excel_target_not_unique")
        except CaptureError:
            raise
        except Exception:
            raise CaptureError("lark_master_excel_archive_invalid") from None
        after = (await self.sheets(source.document_token,
                 selected_sheet_ids=frozenset({source.sheet_id})))[source.sheet_id]
        if before != after or await self.resolve(registered) != source:
            raise CaptureError("lark_master_excel_target_changed")
        return {
            "payload": payload,
            "source_binding": {"source_id": source_id, "registered_sheet_id": source.sheet_id,
                "worksheet_title": title, "registration_hash": registered.registration_hash,
                "file_hash": hashlib.sha256(payload).hexdigest(),
                "provider_namespace": [registered.tenant, "international",
                                       source.document_token, source.sheet_id]},
        }

    async def fields(self, source: SourceRegistration) -> tuple[list[dict], str]:
        if source.document_kind != "base" or not source.table_id:
            raise CaptureError("lark_base_source_required")
        path = (f"/open-apis/bitable/v1/apps/{source.document_token}"
                f"/tables/{source.table_id}/fields")
        fields, seen, cursor = [], set(), None
        for _ in range(100):
            params = {"page_size": 100}
            if cursor:
                params["page_token"] = cursor
            data = (await self.transport.request("GET", path, params=params))["data"]
            items = data.get("items")
            if not isinstance(items, list) or len(items) > 100 or type(data.get("has_more")) is not bool:
                raise CaptureError("lark_field_page_invalid")
            fields.extend(items)
            if len(fields) > 10_000:
                raise CaptureError("lark_field_bound")
            if not data["has_more"]:
                ids = [field.get("field_id") for field in fields]
                if any(not isinstance(value, str) for value in ids) or len(ids) != len(set(ids)):
                    raise CaptureError("lark_field_identity_invalid")
                return fields, _hash(sorted(fields, key=lambda field: field["field_id"]))
            cursor = data.get("page_token")
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise CaptureError("lark_field_cursor_invalid")
            seen.add(cursor)
        raise CaptureError("lark_field_page_bound")

    async def base(self, source: SourceRegistration, stage_page, *, cancelled=lambda: False,
                   schema_observer=None, projector=None):
        """Complete schema-stable full-table traversal; stage_page owns the sink."""
        source = await self.resolve(source)
        schema, before = await self.fields(source)
        if schema_observer is not None:
            await schema_observer(schema)
        target = source.bitable_target()

        async def search(url, *, params, body):
            if url != target.search_url or body != {} or set(params) - {"page_size", "page_token"}:
                raise CaptureError("lark_base_filtered_request_forbidden")
            path = urlsplit(url).path
            envelope = await self.transport.request("POST", path, params=params, body={})
            return projector(envelope) if projector is not None else envelope

        capture = await capture_table_async(target, search, stage_page, cancelled=cancelled)
        _, after = await self.fields(source)
        if before != after:
            raise CaptureError("lark_base_schema_changed")
        return source, schema, capture, before

    async def sheets(self, document_token: str, *,
                     selected_sheet_ids: frozenset[str] | None = None) -> dict[str, dict]:
        data = (await self.transport.request(
            "GET", f"/open-apis/sheets/v3/spreadsheets/{document_token}/sheets/query",
        ))["data"]
        rows = data.get("sheets")
        if not isinstance(rows, list) or len(rows) > 1000:
            raise CaptureError("lark_sheets_metadata_invalid")
        by_id = {}
        for row in rows:
            sheet_id = row.get("sheet_id") if isinstance(row, dict) else None
            grid = (row.get("grid_properties") or row.get("gridProperties") or {}) if isinstance(row, dict) else {}
            nr, nc = grid.get("row_count"), grid.get("column_count")
            invalid = (not isinstance(sheet_id, str) or not sheet_id or sheet_id in by_id
                       or type(nr) is not int or type(nc) is not int
                       or not 1 <= nr <= 100_000 or not 1 <= nc <= 256)
            # An explicit Budget Link or reviewed source choice selects a
            # stable sheet ID. Other tabs cannot be promoted by title/position,
            # and their broken grid metadata must not invalidate that selection.
            # Whole-workbook discovery remains strict when no sheet was chosen.
            if (invalid and selected_sheet_ids is not None and isinstance(sheet_id, str)
                    and sheet_id not in selected_sheet_ids and sheet_id not in by_id):
                continue
            if invalid:
                raise CaptureError("lark_sheets_metadata_invalid")
            by_id[sheet_id] = {"rows": nr, "columns": nc, "title": row.get("title"),
                               "hidden": row.get("hidden")}
        if selected_sheet_ids is not None and not selected_sheet_ids <= set(by_id):
            raise CaptureError("lark_sheet_id_missing")
        return by_id

    async def range(self, token: str, region: str, render: str):
        if render not in {"UnformattedValue", "Formula"}:
            raise CaptureError("lark_sheet_render_unapproved")
        data = (await self.transport.request(
            "GET", f"/open-apis/sheets/v2/spreadsheets/{token}/values/"
                   + quote(region, safe="!:"), params={"valueRenderOption": render},
        ))["data"]
        value_range = data.get("valueRange")
        if not isinstance(value_range, dict):
            raise CaptureError("lark_sheet_range_incomplete")
        values = value_range.get("values", [])
        if not isinstance(values, list):
            raise CaptureError("lark_sheet_range_incomplete")
        revision = value_range.get("revision")
        if (revision is not None and
                (type(revision) not in {str, int} or not str(revision).strip())):
            raise CaptureError("lark_sheet_revision_invalid")
        return values, revision

    async def sheet(self, token: str, sheet_id: str, stage_range, *, formulas=True,
                    columns: tuple[int, ...] | None = None,
                    require_paired_revision: bool = False,
                    max_cells=1_000_000) -> LiveSheetReceipt:
        before = await self.sheets(token, selected_sheet_ids=frozenset({sheet_id}))
        if sheet_id not in before:
            raise CaptureError("lark_sheet_id_missing")
        nr, nc = before[sheet_id]["rows"], before[sheet_id]["columns"]
        if (columns is not None and (not columns or len(columns) != len(set(columns))
                or any(type(column) is not int or not 1 <= column <= nc for column in columns))):
            raise CaptureError("lark_sheet_column_selection_invalid")
        if nr * (len(columns) if columns is not None else nc) > max_cells:
            raise CaptureError("lark_sheet_cell_bound")
        digest, revisions, pages = hashlib.sha256(), set(), 0
        windows = ([(column, column) for column in columns] if columns is not None else
                   [(left, min(nc, left + 99)) for left in range(1, nc + 1, 100)])
        for left, right in windows:
            width = right - left + 1
            step = min(500, max(1, 5000 // width))
            for first in range(1, nr + 1, step):
                last = min(nr, first + step - 1)
                region = f"{sheet_id}!{_sheet_col(left)}{first}:{_sheet_col(right)}{last}"
                if formulas:
                    # Both representations refer to the same range. Bound
                    # concurrency to this pair, then verify their revisions
                    # before either representation reaches the staging sink.
                    value_task = asyncio.create_task(self.range(token, region, "UnformattedValue"))
                    formula_task = asyncio.create_task(self.range(token, region, "Formula"))
                    try:
                        (values, vr), (formula_values, fr) = await asyncio.gather(
                            value_task, formula_task)
                    except BaseException:
                        value_task.cancel()
                        formula_task.cancel()
                        await asyncio.gather(value_task, formula_task, return_exceptions=True)
                        raise
                else:
                    values, vr = await self.range(token, region, "UnformattedValue")
                    formula_values, fr = [], None
                if formulas and (vr is None or fr is None):
                    if require_paired_revision or (vr is None) != (fr is None):
                        raise CaptureError("lark_sheet_revision_missing")
                    second_values, _ = await self.range(token, region, "UnformattedValue")
                    second_formulas, _ = await self.range(token, region, "Formula")
                    if values != second_values or formula_values != second_formulas:
                        raise CaptureError("lark_sheet_observation_changed")
                if (len(values) > last - first + 1 or any(len(row) > width for row in values)
                        or formulas and (len(formula_values) > last - first + 1
                                         or any(len(row) > width for row in formula_values))):
                    raise CaptureError("lark_sheet_range_out_of_bounds")
                if vr is not None:
                    revisions.add(str(vr))
                if fr is not None:
                    revisions.add(str(fr))
                if len(revisions) > 1:
                    raise CaptureError("lark_sheet_revision_changed")
                digest.update(_hash([region, values, formula_values]).encode())
                await stage_range(region, values, formula_values)
                pages += 1
                if pages > 1000:
                    raise CaptureError("lark_sheet_page_bound")
        after = await self.sheets(token, selected_sheet_ids=frozenset({sheet_id}))
        if before.get(sheet_id) != after.get(sheet_id):
            raise CaptureError("lark_sheet_metadata_changed")
        return LiveSheetReceipt(token, sheet_id, pages, digest.hexdigest(),
                                next(iter(revisions), None), nr,
                                len(columns) if columns is not None else nc)

    async def sfh_source_plan(self):
        """Discover linked sheets plus user overrides, without choosing budgets by title."""
        source = next(item for item in registered_sources() if item.source_id == "sfh_budget")
        token = source.document_token
        metadata = await self.sheets(token)
        summary = metadata.get("8MC0X5")
        if summary is None or summary["rows"] > 10_000:
            raise CaptureError("sfh_summary_sheet_unqualified")
        selected = sfh_sheet_selection()
        excluded = set(paused_sfh_sheet_ids()) | {
            sid for row in selected.values() for sid in row.get("excluded_alternate_sheet_ids", ())
        }
        result = {}
        ambiguous_targets = set()
        revision = None
        observed_pages = []
        observed_summary_targets = {}
        titles = {}
        for sheet_id, item in metadata.items():
            title = item.get("title")
            if isinstance(title, str):
                titles.setdefault(title, []).append(sheet_id)
        for first in range(1, summary["rows"] + 1, 500):
            last = min(summary["rows"], first + 499)
            region = f"8MC0X5!F{first}:F{last}"
            rows, observed = await self.range(token, region, "UnformattedValue")
            formula_region = f"8MC0X5!AH{first}:AI{last}"
            formulas, formula_revision = await self.range(token, formula_region, "Formula")
            if (len(rows) > last - first + 1 or len(formulas) > last - first + 1
                    or any(not isinstance(row, list) or len(row) > 1 for row in rows)
                    or any(not isinstance(row, list) or len(row) > 2 for row in formulas)):
                raise CaptureError("sfh_summary_range_invalid")
            observed_pages.append((region, rows, observed, "UnformattedValue"))
            observed_pages.append((formula_region, formulas, formula_revision, "Formula"))
            if (revision is not None and any(
                    value is not None and str(revision) != str(value)
                    for value in (observed, formula_revision))
                    or observed is not None and formula_revision is not None
                    and str(observed) != str(formula_revision)):
                raise CaptureError("sfh_summary_revision_changed")
            revision = observed if observed is not None else formula_revision if formula_revision is not None else revision
            for offset, cells in enumerate(rows):
                value = cells[0] if cells else None
                if not isinstance(value, list):
                    continue
                targets = {part.get("cellPosition", {}).get("sheetId")
                           for part in value if isinstance(part, dict)
                           and isinstance(part.get("cellPosition"), dict)}
                targets.discard(None)
                observed_summary_targets[first + offset] = sorted(
                    target for target in targets if isinstance(target, str)
                )
                if len(targets) != 1:
                    continue
                sheet_id = next(iter(targets))
                if sheet_id in metadata and sheet_id not in excluded:
                    if sheet_id in result and result[sheet_id]["summary_row"] != first + offset:
                        ambiguous_targets.add(sheet_id)
                    text = "".join(str(part.get("text") or "") for part in value
                                   if isinstance(part, dict)).strip()
                    proof = {"kind": "sfh_summary_link", "summary_sheet_id": "8MC0X5",
                             "target_sheet_id": sheet_id, "summary_row": first + offset,
                             "revision": revision}
                    if text and len(text.encode("utf-8")) <= 512:
                        proof["linked_project_name"] = text
                    matches = set()
                    formula_cells = formulas[offset] if offset < len(formulas) else []
                    for formula in formula_cells[:2]:
                        match = _DIRECT_SHEET_VALUE.fullmatch(formula) if isinstance(formula, str) else None
                        if not match or match[3] != "J":
                            continue
                        title = match[1].replace("''", "'") if match[1] is not None else match[2]
                        if titles.get(title) == [sheet_id]:
                            matches.add(int(match[4]))
                    if len(matches) == 1:
                        proof["summary_total_row"] = next(iter(matches))
                    result[sheet_id] = proof
        for sheet_id in ambiguous_targets:
            result[sheet_id].pop("linked_project_name", None)
            result[sheet_id].pop("summary_total_row", None)
        observation_hash = _hash(observed_pages)
        for region, rows, observed, render in observed_pages:
            current_rows, current_revision = await self.range(token, region, render)
            if current_rows != rows or current_revision != observed:
                raise CaptureError("sfh_summary_observation_changed")
        for proof in result.values():
            proof["summary_hash"] = observation_hash
        for sheet_id, choice in selected.items():
            if sheet_id not in metadata:
                raise CaptureError("sfh_selected_sheet_missing")
            proof = {"kind": "user_selection", "basis": choice.get("basis", "confirmed_name")}
            summary_row = choice.get("summary_row")
            if type(summary_row) is int:
                observed = observed_summary_targets.get(summary_row, [])
                proof.update({
                    "summary_row": summary_row,
                    "summary_hash": observation_hash,
                    "observed_summary_target_sheet_ids": observed,
                    "summary_link_disagreement": observed != [sheet_id],
                })
            result[sheet_id] = proof
        if metadata != await self.sheets(token):
            raise CaptureError("sfh_summary_metadata_changed")
        return result

    async def budget_links(self, stage_page=None, stage_schema=None):
        """Read every Budget Link row; blank/anomalous observations never delete data."""
        directory = next(item for item in registered_sources() if item.source_id == "budget_directory")
        observations = []
        seen_records = set()
        out_of_scope = 0
        names = {}

        async def on_schema(schema):
            names.update(budget_directory_fields(schema, directory=directory))
            if stage_schema is not None:
                await stage_schema(schema)

        async def page(_number, _cursor, envelope, _receipt):
            nonlocal out_of_scope
            for record in envelope["data"]["items"]:
                record_id = record["record_id"]
                if record_id in seen_records:
                    continue
                seen_records.add(record_id)
                fields = record["fields"]
                raw_type = fields.get(names["project_type"])
                if isinstance(raw_type, list) and len(raw_type) == 1:
                    raw_type = raw_type[0]
                if isinstance(raw_type, dict):
                    raw_type = raw_type.get("text") or raw_type.get("name")
                if not isinstance(raw_type, str) or raw_type.strip().casefold() not in {"adu", "community"}:
                    out_of_scope += 1
                    continue
                raw = fields.get(names["budget_link"])
                if isinstance(raw, list) and len(raw) == 1:
                    raw = raw[0]
                link = raw if isinstance(raw, str) else (raw.get("link") or raw.get("url")) if isinstance(raw, dict) else None
                raw_name = fields.get(names["project_name"])
                try:
                    project_name = directory_project_name(raw_name).strip()
                except ValueError:
                    if raw_name is None and (link is None or link == ""):
                        observations.append(BudgetLinkObservation(
                            record_id, "no_budget_source", None,
                            "budget_directory_project_name_missing"))
                        continue
                    raise CaptureError("budget_directory_project_name_unreadable") from None
                if not project_name or len(project_name.encode("utf-8")) > 512:
                    raise CaptureError("budget_directory_project_name_unreadable")
                observations.append(replace(
                    observe_budget_link(record_id, link, directory=directory),
                    project_name=project_name,
                ))
            if stage_page is not None:
                await stage_page(_number, _cursor, envelope, _receipt)
        # Field IDs are checked before any record is interpreted, against the
        # same schema fingerprint bound to this full-table capture.
        _, _, capture, _ = await self.base(directory, page, schema_observer=on_schema)
        if len(observations) + out_of_scope != capture.unique_count:
            raise CaptureError("budget_directory_observation_incomplete")
        return tuple(observations), capture
