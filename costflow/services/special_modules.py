"""Labor, worker, contract-ledger and supplier-maintenance services."""

from __future__ import annotations

import json
import re
import time
import uuid
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from ..db import AuditLogDAO, Database, FlowTransactionDAO, SettingsDAO, SyncQueueDAO
from ..master_data_sync import LOCAL_ORG_ID

LABOR_STATE_CONFIRMED = "confirmed"
LABOR_STATE_PENDING = "pending"


@dataclass(frozen=True)
class LaborEntry:
    worker_name: str
    trade: str = ""
    project_token: str = ""
    project_id: str = ""
    project_name: str = ""
    date_range: str = ""
    days: float | None = None
    hours: float | None = None
    day_rate: float | None = None
    hour_rate: float | None = None
    total_cost: float | None = None
    scope_cost_code: str = ""
    flow_cost_code: str = ""
    source_request_no: str = ""
    state: str = LABOR_STATE_PENDING
    confidence: float = 0.0
    raw_text: str = ""
    remark: str = ""


@dataclass(frozen=True)
class WorkerMasterRow:
    worker_name: str
    trade: str = ""
    day_rate: float | None = None
    hour_rate: float | None = None
    scope_cost_code: str = ""
    effective_date: str = ""
    row_id: str = ""


@dataclass(frozen=True)
class ContractLedgerRow:
    contract_no: str
    contract_name: str
    vendor: str
    contract_amount: float
    contract_split_scope_cost_code: str
    contract_split_amount: float
    vendor_id: str = ""
    payment_terms: str = ""
    signed_date: str = ""
    remark: str = ""
    contract_plan_no: str = ""
    contract_plan_name: str = ""
    project_id: str = ""
    contract_type: str = ""
    contract_status: str = "draft"
    contract_kind: str = ""
    attachment_url: str = ""


@dataclass(frozen=True)
class ContractLedgerDisplayRow:
    contract_id: str
    line_id: str
    contract_no: str
    contract_name: str
    vendor_id: str
    vendor: str
    contract_amount: float
    contract_split_scope_cost_code: str
    contract_split_amount: float
    signed_date: str = ""
    payment_terms: str = ""
    remark: str = ""
    contract_plan_no: str = ""
    contract_plan_name: str = ""
    project_id: str = ""
    project_name: str = ""
    contract_type: str = ""
    contract_status: str = ""
    contract_kind: str = ""
    attachment_url: str = ""
    revision: int = 1


@dataclass(frozen=True)
class ContractImportPreview:
    column_matches: Mapping[str, str]
    rows: tuple[ContractLedgerRow, ...]
    warnings: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()

    @property
    def can_import(self) -> bool:
        return not self.errors


@dataclass(frozen=True)
class SupplierMappingResult:
    raw_payee_name: str
    vendor_id: str
    vendor_name: str
    affected_record_keys: tuple[str, ...]
    audit_id: int


@dataclass(frozen=True)
class SupplierVendorRow:
    vendor_id: str
    vendor_name: str
    mapped_payee_count: int = 0
    flow_count: int = 0
    split_amount_total: float = 0.0


@dataclass(frozen=True)
class SupplierMappingRow:
    raw_payee_name: str
    vendor_id: str
    vendor_name: str
    mapping_state: str
    mapping_method: str
    confidence: float
    flow_count: int = 0
    split_amount_total: float = 0.0
    updated_at: str = ""
    updated_by: str = ""


@dataclass(frozen=True)
class SupplierUnmappedPayeeRow:
    raw_payee_name: str
    flow_count: int = 0
    split_amount_total: float = 0.0
    recognized_vendor_id: str = ""
    recognized_vendor_name: str = ""
    recognized_vendor_state: str = ""


class LaborRecognitionService:
    """Parse source flow text into atomic labor entries without dropping ambiguity."""

    def parse_flow(
        self,
        *,
        payee: str = "",
        desc_reason: str = "",
        desc_details: str = "",
        amount: float | None = None,
        request_no: str = "",
        flow_cost_code: str = "",
    ) -> tuple[LaborEntry, ...]:
        text = " ".join(part for part in (desc_reason, desc_details) if part).strip()
        worker = _worker_name(payee, text)
        trade = _trade(text)
        date_range = _date_range(text)
        entries: list[LaborEntry] = []
        for days, token in _project_day_segments(text):
            entries.append(
                LaborEntry(
                    worker_name=worker,
                    trade=trade,
                    project_token=token,
                        project_name=token,
                    date_range=date_range,
                    days=days,
                    total_cost=None,
                    flow_cost_code=flow_cost_code,
                    source_request_no=request_no,
                    state=LABOR_STATE_PENDING,
                    confidence=0.6 if worker and days is not None else 0.35,
                    raw_text=text,
                )
            )
        if not entries:
            for segment in _rate_segments(text):
                days, hours, rate = segment
                day_rate = rate if days is not None and hours is None else None
                hour_rate = rate if hours is not None else None
                total = _labor_total(days, hours, day_rate, hour_rate)
                entries.append(
                    LaborEntry(
                        worker_name=worker,
                        trade=trade,
                        date_range=date_range,
                        days=days,
                        hours=hours,
                        day_rate=day_rate,
                        hour_rate=hour_rate,
                        total_cost=total,
                        flow_cost_code=flow_cost_code,
                        source_request_no=request_no,
                        state=LABOR_STATE_CONFIRMED if worker and rate else LABOR_STATE_PENDING,
                        confidence=0.85 if worker and rate else 0.45,
                        raw_text=text,
                    )
                )
        if not entries:
            entries.append(
                LaborEntry(
                    worker_name=worker,
                    trade=trade,
                    date_range=date_range,
                    total_cost=amount,
                    flow_cost_code=flow_cost_code,
                    source_request_no=request_no,
                    state=LABOR_STATE_PENDING,
                    confidence=0.25,
                    raw_text=text,
                )
            )
        return tuple(entries)

    def apply_worker_defaults(
        self,
        entries: tuple[LaborEntry, ...],
        worker_rows: tuple[WorkerMasterRow, ...],
    ) -> tuple[LaborEntry, ...]:
        """Fill missing labor fields from worker maintenance defaults."""
        by_worker: dict[str, WorkerMasterRow] = {}
        for row in worker_rows:
            key = row.worker_name.casefold().strip()
            if key and key not in by_worker:
                by_worker[key] = row

        enriched = []
        for entry in entries:
            worker = by_worker.get(entry.worker_name.casefold().strip())
            if worker is None:
                enriched.append(entry)
                continue
            day_rate = entry.day_rate if entry.day_rate is not None else worker.day_rate
            hour_rate = entry.hour_rate if entry.hour_rate is not None else worker.hour_rate
            total = entry.total_cost
            if total is None:
                total = _labor_total(entry.days, entry.hours, day_rate, hour_rate)
            enriched.append(
                replace(
                    entry,
                    trade=entry.trade or worker.trade,
                    day_rate=day_rate,
                    hour_rate=hour_rate,
                    total_cost=total,
                    scope_cost_code=entry.scope_cost_code or worker.scope_cost_code,
                )
            )
        return tuple(enriched)


class WorkerMasterService:
    """DAO for worker master rows; same worker may have multiple scope codes."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id
        self.audit = AuditLogDAO(db)
        self.sync_queue = SyncQueueDAO(db)

    def upsert_worker(self, row: WorkerMasterRow, *, updated_by: str = "local") -> str:
        row_id = row.row_id or str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"{self.org_id}:{row.worker_name}:{row.scope_cost_code}:{row.effective_date}",
            )
        )
        now = str(time.time())
        self.db.execute(
            """
            INSERT INTO cloud_worker_master(
                id, org_id, worker_name, labor_trade, day_rate, hour_rate,
                scope_cost_code, effective_date, created_at, updated_at, is_deleted, deleted_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,0,NULL)
            ON CONFLICT(id) DO UPDATE SET
                worker_name=excluded.worker_name,
                labor_trade=excluded.labor_trade,
                day_rate=excluded.day_rate,
                hour_rate=excluded.hour_rate,
                scope_cost_code=excluded.scope_cost_code,
                effective_date=excluded.effective_date,
                updated_at=excluded.updated_at,
                is_deleted=0,
                deleted_at=NULL,
                revision=cloud_worker_master.revision+1
            """,
            (
                row_id,
                self.org_id,
                row.worker_name,
                row.trade,
                row.day_rate,
                row.hour_rate,
                row.scope_cost_code,
                row.effective_date,
                now,
                now,
            ),
        )
        self.audit.append(
            entity_type="worker_master",
            entity_key=row_id,
            action="upsert",
            created_by=updated_by,
            source_window="worker_master",
        )
        self.sync_queue.enqueue(
            entity_type="worker_master",
            entity_key=row_id,
            action="upsert",
            payload={"org_id": self.org_id, "worker_name": row.worker_name},
        )
        return row_id

    def list_workers(self, worker_name: str = "") -> tuple[WorkerMasterRow, ...]:
        params: list[Any] = [self.org_id]
        where = "org_id=? AND is_deleted=0"
        if worker_name:
            where += " AND worker_name=?"
            params.append(worker_name)
        return tuple(
            WorkerMasterRow(
                row_id=str(row["id"]),
                worker_name=str(row["worker_name"] or ""),
                trade=str(row["labor_trade"] or ""),
                day_rate=row["day_rate"],
                hour_rate=row["hour_rate"],
                scope_cost_code=str(row["scope_cost_code"] or ""),
                effective_date=str(row["effective_date"] or ""),
            )
            for row in self.db.fetchall(
                f"SELECT * FROM cloud_worker_master WHERE {where} ORDER BY worker_name, scope_cost_code",
                params,
            )
        )


class LaborProjectResolverService:
    """Resolve labor project fields from the shared Project mapping contract."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id

    def apply_project_defaults(self, entries: tuple[LaborEntry, ...]) -> tuple[LaborEntry, ...]:
        projects = self._projects()
        if not projects:
            return entries
        project_ids = {project["project_id"] for project in projects.values()}
        project_names = {
            str(project["project_name"] or "").casefold(): project
            for project in projects.values()
            if str(project["project_name"] or "").strip()
        }
        mappings = self._project_mappings()
        flows = self._flows_by_request_no()
        return tuple(
            self._resolve_entry(
                entry,
                projects,
                project_ids,
                project_names,
                mappings,
                flows.get(entry.source_request_no.casefold().strip(), {}),
            )
            for entry in entries
        )

    def _resolve_entry(
        self,
        entry: LaborEntry,
        projects: Mapping[str, Mapping[str, Any]],
        project_ids: set[str],
        project_names: Mapping[str, Mapping[str, Any]],
        mappings: Mapping[str, Mapping[str, Any]],
        flow: Mapping[str, Any],
    ) -> LaborEntry:
        if entry.project_id:
            project = projects.get(entry.project_id)
            if project and not entry.project_name:
                return replace(entry, project_name=str(project["project_name"] or ""))
            return entry

        tokens = _labor_project_tokens(entry, flow)
        for token in tokens:
            mapped = mappings.get(token.casefold())
            if mapped is None:
                continue
            project_id = str(mapped.get("project_id") or "")
            if not project_id:
                return replace(
                    entry,
                    project_token=entry.project_token or token,
                    remark=_append_remark(entry.remark, "项目映射表标记为未匹配，需人工确认"),
                )
            project = projects.get(project_id)
            if project is not None:
                return _with_labor_project(
                    entry,
                    token,
                    project_id,
                    str(project["project_name"] or ""),
                    "项目映射表自动匹配",
                )
            return replace(
                entry,
                project_token=entry.project_token or token,
                remark=_append_remark(entry.remark, "映射 Project ID 不在 Project 主数据中"),
            )

        recognized_project_id = str(flow.get("recognized_project_id") or "")
        recognized_state = str(flow.get("recognized_project_state") or "")
        if recognized_project_id and recognized_state in {"confirmed", "suggested", "manual_override"}:
            project = projects.get(recognized_project_id)
            if project is not None:
                return _with_labor_project(
                    entry,
                    tokens[0] if tokens else entry.project_token,
                    recognized_project_id,
                    str(project["project_name"] or flow.get("recognized_project_name") or ""),
                    "流程识别缓存自动匹配",
                )

        for token in tokens:
            if token in project_ids:
                project = projects[token]
                return _with_labor_project(
                    entry,
                    token,
                    token,
                    str(project["project_name"] or ""),
                    "Project ID 精确匹配",
                )
            project = project_names.get(token.casefold())
            if project is not None:
                return _with_labor_project(
                    entry,
                    token,
                    str(project["project_id"] or ""),
                    str(project["project_name"] or ""),
                    "项目名称精确匹配",
                )
        return entry

    def _projects(self) -> dict[str, Mapping[str, Any]]:
        return {
            str(row["project_id"]): {key: row[key] for key in row.keys()}
            for row in self.db.fetchall(
                """
                SELECT project_id, project_name FROM cloud_project_master
                WHERE org_id=? AND is_deleted=0
                """,
                (self.org_id,),
            )
            if str(row["project_id"] or "").strip()
        }

    def _project_mappings(self) -> dict[str, Mapping[str, Any]]:
        return {
            str(row["source_project_token"]).casefold(): {key: row[key] for key in row.keys()}
            for row in self.db.fetchall(
                """
                SELECT source_project_token, project_id, mapping_state, mapping_method
                FROM cloud_project_mapping
                WHERE org_id=? AND is_deleted=0
                """,
                (self.org_id,),
            )
            if str(row["source_project_token"] or "").strip()
        }

    def _flows_by_request_no(self) -> dict[str, Mapping[str, Any]]:
        return {
            str(row.get("request_no") or "").casefold().strip(): row
            for row in FlowTransactionDAO(self.db).all_rows()
            if str(row.get("request_no") or "").strip()
        }


class ContractLedgerService:
    """Contract ledger write service plus flexible import preflight."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id
        self.audit = AuditLogDAO(db)
        self.sync_queue = SyncQueueDAO(db)

    def preview_rows(
        self,
        data: Any,
        column_matches: Mapping[str, str] | None = None,
    ) -> ContractImportPreview:
        records, columns = _records_and_columns(data)
        matches = dict(column_matches or _match_columns(columns, CONTRACT_COLUMN_ALIASES))
        errors = []
        for required in (
            "contract_no",
            "contract_name",
            "vendor",
            "contract_amount",
            "contract_split_scope_cost_code",
            "contract_split_amount",
        ):
            if required not in matches:
                errors.append(f"Missing required column: {required}")
        rows = tuple(_contract_row_from_record(record, matches) for record in records) if not errors else ()
        warnings = tuple(
            f"{row.contract_no}: Contract split Cost Code is treated as scope_cost_code; "
            "flow_cost_code needs confirmation"
            for row in rows
            if row.contract_split_scope_cost_code and not _looks_scope_code(row.contract_split_scope_cost_code)
        )
        return ContractImportPreview(matches, rows, warnings, tuple(errors))

    def commit_preview(
        self,
        preview: ContractImportPreview,
        *,
        imported_by: str = "local",
        duplicate_policy: str = "update",
    ) -> tuple[str, ...]:
        if not preview.can_import:
            raise ValueError("Cannot import contract ledger preview with errors")
        ids = []
        for row in preview.rows:
            if duplicate_policy == "skip" and self.contract_exists(row.contract_no):
                continue
            ids.append(self.upsert_contract(row, updated_by=imported_by))
        return tuple(ids)

    def contract_exists(self, contract_no: str) -> bool:
        row = self.db.fetchone(
            """
            SELECT 1 FROM cloud_contract_ledger
            WHERE org_id=? AND contract_no=? AND is_deleted=0
            LIMIT 1
            """,
            (self.org_id, contract_no),
        )
        return row is not None

    def duplicate_contract_nos(self, rows: tuple[ContractLedgerRow, ...]) -> tuple[str, ...]:
        seen = []
        for row in rows:
            if row.contract_no and row.contract_no not in seen and self.contract_exists(row.contract_no):
                seen.append(row.contract_no)
        return tuple(seen)

    def list_contracts(self) -> tuple[ContractLedgerDisplayRow, ...]:
        rows = self.db.fetchall(
            """
            SELECT
                c.id AS contract_id,
                COALESCE(l.id, '') AS line_id,
                c.contract_no,
                c.contract_name,
                COALESCE(c.vendor_id, '') AS vendor_id,
                COALESCE(c.vendor_name, '') AS vendor_name,
                COALESCE(c.contract_amount, 0) AS contract_amount,
                COALESCE(l.scope_cost_code, '') AS scope_cost_code,
                COALESCE(l.split_amount, 0) AS split_amount,
                COALESCE(c.signed_date, '') AS signed_date,
                COALESCE(c.payment_terms, '') AS payment_terms,
                COALESCE(c.remark, '') AS remark,
                COALESCE(c.contract_plan_no, '') AS contract_plan_no,
                COALESCE(c.contract_plan_name, '') AS contract_plan_name,
                COALESCE(c.project_id, '') AS project_id,
                COALESCE(pm.project_name, '') AS project_name,
                COALESCE(c.contract_type, '') AS contract_type,
                COALESCE(c.contract_status, '') AS contract_status,
                COALESCE(c.contract_kind, '') AS contract_kind,
                COALESCE(c.attachment_url, '') AS attachment_url,
                c.revision
            FROM cloud_contract_ledger c
            LEFT JOIN cloud_contract_ledger_lines l
                ON l.contract_id = c.id AND l.is_deleted=0
            LEFT JOIN cloud_project_master pm
                ON pm.org_id = c.org_id AND pm.project_id = c.project_id
            WHERE c.org_id=? AND c.is_deleted=0
            ORDER BY c.updated_at DESC, c.contract_no, l.scope_cost_code
            """,
            (self.org_id,),
        )
        return tuple(
            ContractLedgerDisplayRow(
                contract_id=str(row["contract_id"] or ""),
                line_id=str(row["line_id"] or ""),
                contract_no=str(row["contract_no"] or ""),
                contract_name=str(row["contract_name"] or ""),
                vendor_id=str(row["vendor_id"] or ""),
                vendor=str(row["vendor_name"] or ""),
                contract_amount=float(row["contract_amount"] or 0),
                contract_split_scope_cost_code=str(row["scope_cost_code"] or ""),
                contract_split_amount=float(row["split_amount"] or 0),
                signed_date=str(row["signed_date"] or ""),
                payment_terms=str(row["payment_terms"] or ""),
                remark=str(row["remark"] or ""),
                contract_plan_no=str(row["contract_plan_no"] or ""),
                contract_plan_name=str(row["contract_plan_name"] or ""),
                project_id=str(row["project_id"] or ""),
                project_name=str(row["project_name"] or ""),
                contract_type=str(row["contract_type"] or ""),
                contract_status=str(row["contract_status"] or ""),
                contract_kind=str(row["contract_kind"] or ""),
                attachment_url=str(row["attachment_url"] or ""),
                revision=int(row["revision"] or 1),
            )
            for row in rows
        )

    def upsert_contract(self, row: ContractLedgerRow, *, updated_by: str = "local") -> str:
        contract_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{self.org_id}:{row.contract_no}"))
        line_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{contract_id}:{row.contract_split_scope_cost_code}"))
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO cloud_contract_ledger(
                    id, org_id, contract_no, contract_name, vendor_id, vendor_name,
                    contract_amount, payment_terms, signed_date, remark,
                    contract_plan_no, contract_plan_name, project_id,
                    contract_type, contract_status, contract_kind, attachment_url,
                    created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    contract_name=excluded.contract_name,
                    vendor_id=excluded.vendor_id,
                    vendor_name=excluded.vendor_name,
                    contract_amount=excluded.contract_amount,
                    payment_terms=excluded.payment_terms,
                    signed_date=excluded.signed_date,
                    remark=excluded.remark,
                    contract_plan_no=excluded.contract_plan_no,
                    contract_plan_name=excluded.contract_plan_name,
                    project_id=excluded.project_id,
                    contract_type=excluded.contract_type,
                    contract_status=excluded.contract_status,
                    contract_kind=excluded.contract_kind,
                    attachment_url=excluded.attachment_url,
                    updated_at=excluded.updated_at,
                    revision=cloud_contract_ledger.revision+1,
                    is_deleted=0,
                    deleted_at=NULL
                """,
                (
                    contract_id,
                    self.org_id,
                    row.contract_no,
                    row.contract_name,
                    row.vendor_id,
                    row.vendor,
                    row.contract_amount,
                    row.payment_terms,
                    row.signed_date,
                    row.remark,
                    row.contract_plan_no,
                    row.contract_plan_name,
                    row.project_id,
                    row.contract_type,
                    row.contract_status,
                    row.contract_kind,
                    row.attachment_url,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO cloud_contract_ledger_lines(
                    id, org_id, contract_id, scope_cost_code, split_amount, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?)
                """,
                (
                    line_id,
                    self.org_id,
                    contract_id,
                    row.contract_split_scope_cost_code,
                    row.contract_split_amount,
                    now,
                    now,
                ),
            )
        self.audit.append(
            entity_type="contract_ledger",
            entity_key=contract_id,
            action="upsert",
            field_key="contract_split_scope_cost_code",
            new_value=row.contract_split_scope_cost_code,
            source_window="contract_ledger",
            created_by=updated_by,
        )
        self.sync_queue.enqueue(
            entity_type="contract_ledger",
            entity_key=contract_id,
            action="upsert",
            payload={"org_id": self.org_id, "contract_no": row.contract_no},
        )
        return contract_id


class SupplierMappingService:
    """Supplier maintenance writes vendor mappings and recognition cache columns."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id
        self.audit = AuditLogDAO(db)
        self.sync_queue = SyncQueueDAO(db)

    def list_vendors(self) -> tuple[SupplierVendorRow, ...]:
        """Return Vendor master rows with mapping and flow statistics for the UI."""
        mappings = self.list_mappings()
        by_vendor: dict[str, list[SupplierMappingRow]] = defaultdict(list)
        for mapping in mappings:
            by_vendor[mapping.vendor_id].append(mapping)
        rows = []
        for row in self.db.fetchall(
            """
            SELECT vendor_id, vendor_name
            FROM cloud_vendor_master
            WHERE org_id=? AND is_deleted=0
            ORDER BY vendor_name, vendor_id
            """,
            (self.org_id,),
        ):
            vendor_id = str(row["vendor_id"] or "")
            vendor_mappings = by_vendor.get(vendor_id, [])
            rows.append(
                SupplierVendorRow(
                    vendor_id=vendor_id,
                    vendor_name=str(row["vendor_name"] or ""),
                    mapped_payee_count=len(vendor_mappings),
                    flow_count=sum(item.flow_count for item in vendor_mappings),
                    split_amount_total=round(
                        sum(item.split_amount_total for item in vendor_mappings),
                        2,
                    ),
                )
            )
        return tuple(rows)

    def list_mappings(self, vendor_id: str = "") -> tuple[SupplierMappingRow, ...]:
        """Return manual or recognized raw-payee mappings with flow statistics."""
        stats = self._payee_stats()
        params: list[Any] = [self.org_id]
        where = "org_id=? AND is_deleted=0"
        if vendor_id:
            where += " AND vendor_id=?"
            params.append(vendor_id)
        rows = []
        for row in self.db.fetchall(
            f"""
            SELECT raw_vendor_name, vendor_id, vendor_name, mapping_state,
                   mapping_method, confidence, updated_at
            FROM cloud_vendor_mapping
            WHERE {where}
            ORDER BY vendor_name, raw_vendor_name
            """,
            params,
        ):
            raw_payee = str(row["raw_vendor_name"] or "")
            key = raw_payee.casefold()
            count, split_total = stats.get(key, (0, 0.0))
            rows.append(
                SupplierMappingRow(
                    raw_payee_name=raw_payee,
                    vendor_id=str(row["vendor_id"] or ""),
                    vendor_name=str(row["vendor_name"] or ""),
                    mapping_state=str(row["mapping_state"] or ""),
                    mapping_method=str(row["mapping_method"] or ""),
                    confidence=float(row["confidence"] or 0),
                    flow_count=count,
                    split_amount_total=round(split_total, 2),
                    updated_at=str(row["updated_at"] or ""),
                    updated_by=self._last_mapping_user(raw_payee),
                )
            )
        return tuple(rows)

    def list_unmapped_payees(self) -> tuple[SupplierUnmappedPayeeRow, ...]:
        """Return source payees that still need a confirmed vendor mapping."""
        mapped = {
            str(row["raw_vendor_name"] or "").casefold()
            for row in self.db.fetchall(
                """
                SELECT raw_vendor_name FROM cloud_vendor_mapping
                WHERE org_id=? AND is_deleted=0
                """,
                (self.org_id,),
            )
        }
        stats = self._payee_stats()
        recognized = self._payee_recognition()
        rows = []
        for key, (flow_count, split_total) in stats.items():
            if key in mapped:
                continue
            raw_payee = recognized.get(key, {}).get("raw_payee_name", "")
            if not raw_payee:
                continue
            rows.append(
                SupplierUnmappedPayeeRow(
                    raw_payee_name=raw_payee,
                    flow_count=flow_count,
                    split_amount_total=round(split_total, 2),
                    recognized_vendor_id=str(recognized.get(key, {}).get("recognized_vendor_id") or ""),
                    recognized_vendor_name=str(recognized.get(key, {}).get("recognized_vendor_name") or ""),
                    recognized_vendor_state=str(recognized.get(key, {}).get("recognized_vendor_state") or ""),
                )
            )
        return tuple(sorted(rows, key=lambda item: item.raw_payee_name.casefold()))

    def map_payee(
        self,
        *,
        raw_payee_name: str,
        vendor_id: str,
        vendor_name: str,
        updated_by: str = "local",
    ) -> SupplierMappingResult:
        now = str(time.time())
        self.db.execute(
            """
            INSERT INTO cloud_vendor_mapping(
                org_id, raw_vendor_name, vendor_id, vendor_name, mapping_state,
                mapping_method, confidence, created_at, updated_at, is_deleted, deleted_at
            ) VALUES(?,?,?,?,?,?,?,?,?,0,NULL)
            ON CONFLICT(org_id, raw_vendor_name) DO UPDATE SET
                vendor_id=excluded.vendor_id,
                vendor_name=excluded.vendor_name,
                mapping_state=excluded.mapping_state,
                mapping_method=excluded.mapping_method,
                confidence=excluded.confidence,
                updated_at=excluded.updated_at,
                is_deleted=0,
                deleted_at=NULL,
                revision=cloud_vendor_mapping.revision+1
            """,
            (
                self.org_id,
                raw_payee_name,
                vendor_id,
                vendor_name,
                "manual_override",
                "manual",
                1.0,
                now,
                now,
            ),
        )
        self._save_vendor_alias(raw_payee_name, vendor_id)
        affected = []
        flow_dao = FlowTransactionDAO(self.db)
        for row in flow_dao.all_rows():
            if str(row.get("payee") or "").casefold() != raw_payee_name.casefold():
                continue
            record_key = str(row.get("record_key") or "")
            flow_dao.update_vendor_recognition(
                record_key,
                vendor_id=vendor_id,
                vendor_name=vendor_name,
                state="manual_override",
                method="manual",
                score=1.0,
            )
            affected.append(record_key)
        audit_id = self.audit.append(
            entity_type="vendor_mapping",
            entity_key=raw_payee_name,
            action="upsert",
            field_key="recognized_vendor_id",
            new_value=vendor_id,
            source_window="supplier_maintenance",
            created_by=updated_by,
            payload={"affected_record_keys": affected},
        )
        self.sync_queue.enqueue(
            entity_type="vendor_mapping",
            entity_key=raw_payee_name,
            action="upsert",
            payload={"org_id": self.org_id, "vendor_id": vendor_id},
        )
        return SupplierMappingResult(raw_payee_name, vendor_id, vendor_name, tuple(affected), audit_id)

    def _save_vendor_alias(self, raw_payee_name: str, vendor_id: str) -> None:
        """Bridge local vendor_mapping changes into the legacy supplier presenter."""
        dao = SettingsDAO(self.db)
        raw = dao.get("vendor_aliases", "{}")
        try:
            aliases = json.loads(raw or "{}")
        except json.JSONDecodeError:
            aliases = {}
        if not isinstance(aliases, dict):
            aliases = {}
        aliases[raw_payee_name] = vendor_id
        dao.set("vendor_aliases", json.dumps(aliases, ensure_ascii=False, sort_keys=True))

    def _payee_stats(self) -> dict[str, tuple[int, float]]:
        flow_rows = self.db.fetchall(
            """
            SELECT record_key, source_row, payee
            FROM flow_transactions
            WHERE COALESCE(payee, '') <> ''
            """
        )
        split_totals = self._leaf_split_totals_by_record_id()
        grouped: dict[str, dict[str, Any]] = {}
        for row in flow_rows:
            raw_payee = str(row["payee"] or "").strip()
            if not raw_payee:
                continue
            key = raw_payee.casefold()
            bucket = grouped.setdefault(key, {"record_keys": set(), "split_total": 0.0})
            bucket["record_keys"].add(str(row["record_key"] or ""))
            record_ids = self._possible_record_ids(row)
            split_total = 0.0
            for record_id in record_ids:
                split_total = split_totals.get(record_id, 0.0)
                if split_total:
                    break
            bucket["split_total"] += split_total
        return {
            key: (len(value["record_keys"]), float(value["split_total"]))
            for key, value in grouped.items()
        }

    def _payee_recognition(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for row in self.db.fetchall(
            """
            SELECT payee, recognized_vendor_id, recognized_vendor_name, recognized_vendor_state
            FROM flow_transactions
            WHERE COALESCE(payee, '') <> ''
            ORDER BY updated_at DESC
            """
        ):
            raw_payee = str(row["payee"] or "").strip()
            key = raw_payee.casefold()
            if not key or key in out:
                continue
            out[key] = {
                "raw_payee_name": raw_payee,
                "recognized_vendor_id": row["recognized_vendor_id"],
                "recognized_vendor_name": row["recognized_vendor_name"],
                "recognized_vendor_state": row["recognized_vendor_state"],
            }
        return out

    def _leaf_split_totals_by_record_id(self) -> dict[int, float]:
        rows = self.db.fetchall("SELECT row_id, record_id, parent_row_id, split_amount FROM split_rows")
        parent_ids = {str(row["parent_row_id"]) for row in rows if row["parent_row_id"]}
        totals: dict[int, float] = defaultdict(float)
        for row in rows:
            if str(row["row_id"] or "") in parent_ids:
                continue
            try:
                record_id = int(row["record_id"])
            except (TypeError, ValueError):
                continue
            totals[record_id] += _to_float(row["split_amount"])
        return dict(totals)

    @staticmethod
    def _possible_record_ids(row: Mapping[str, Any]) -> tuple[int, ...]:
        ids = []
        for value in (row["source_row"], row["record_key"]):
            try:
                record_id = int(str(value or "").strip())
            except (TypeError, ValueError):
                continue
            if record_id not in ids:
                ids.append(record_id)
        return tuple(ids)

    def _last_mapping_user(self, raw_payee_name: str) -> str:
        row = self.db.fetchone(
            """
            SELECT created_by
            FROM audit_log
            WHERE entity_type='vendor_mapping'
              AND entity_key=?
              AND source_window='supplier_maintenance'
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (raw_payee_name,),
        )
        return str(row["created_by"] or "") if row else ""


CONTRACT_COLUMN_ALIASES = {
    "contract_no": {"contract no", "contract_no", "合同编号"},
    "contract_name": {"contract name", "contract_name", "合同名称"},
    "vendor": {"vendor", "vendor_name", "供应商"},
    "vendor_id": {"vendor id", "vendor_id", "供应商 id", "供应商ID"},
    "contract_amount": {"contract amount", "contract_amount", "合同金额"},
    "contract_split_scope_cost_code": {
        "contract split cost code",
        "contract_split_scope_cost_code",
        "scope_cost_code",
        "合同拆分 cost code",
    },
    "contract_split_amount": {
        "contract split amount",
        "contract_split_amount",
        "split amount",
        "合同拆分金额",
    },
    "payment_terms": {"payment terms", "payment_terms", "付款条件"},
    "signed_date": {"signed date", "signed_date", "签约日期"},
    "remark": {"remark", "备注"},
    "contract_plan_no": {"contract plan no", "contract_plan_no", "合约规划编号"},
    "contract_plan_name": {"contract plan name", "contract_plan_name", "合约规划名称"},
    "project_id": {"project id", "project_id", "Project ID", "项目id", "项目ID"},
    "contract_type": {"contract type", "contract_type", "合同类型"},
    "contract_status": {"contract status", "contract_status", "合同状态"},
    "contract_kind": {"contract kind", "contract_kind", "主合同/变更合同"},
    "attachment_url": {"attachment url", "attachment_url", "附件链接"},
}


def _worker_name(payee: str, text: str) -> str:
    if payee.strip():
        return payee.strip()
    match = re.match(r"([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,3})\s+labor\b", text)
    return match.group(1).strip() if match else ""


def _labor_project_tokens(entry: LaborEntry, flow: Mapping[str, Any]) -> tuple[str, ...]:
    values = [
        entry.project_token,
        flow.get("source_project_token"),
        flow.get("source_project_text"),
        flow.get("sw_project_addr"),
        flow.get("desc_project_addr"),
        flow.get("desc_project"),
    ]
    tokens = []
    for value in values:
        cleaned = _clean_token(value)
        if cleaned:
            tokens.append(cleaned)
    return tuple(dict.fromkeys(tokens))


def _with_labor_project(
    entry: LaborEntry,
    project_token: str,
    project_id: str,
    project_name: str,
    method_label: str,
) -> LaborEntry:
    return replace(
        entry,
        project_token=entry.project_token or project_token,
        project_id=project_id,
        project_name=project_name,
        remark=_append_remark(entry.remark, method_label),
    )


def _append_remark(existing: str, addition: str) -> str:
    if not addition:
        return existing
    if not existing:
        return addition
    if addition in existing:
        return existing
    return f"{existing}; {addition}"


def _trade(text: str) -> str:
    lower = text.casefold()
    for trade in ("labor", "carpenter", "plumber", "electrician"):
        if trade in lower:
            return trade
    return ""


def _date_range(text: str) -> str:
    match = re.search(
        r"\b(\d{1,2}\s*-\s*\d{1,2}\s+[A-Za-z]{3,9}|\d{1,2}\s+[A-Za-z]{3,9})\b",
        text,
    )
    return match.group(1).strip() if match else ""


def _project_day_segments(text: str) -> list[tuple[float | None, str]]:
    segments = []
    for match in re.finditer(
        r"(?P<days>\d+(?:\.\d+)?)\s*days?\s+at\s+(?P<token>[^|]+?)(?=\||$)",
        text,
        flags=re.IGNORECASE,
    ):
        segments.append((_to_float_or_none(match.group("days")), match.group("token").strip()))
    return segments


def _rate_segments(text: str) -> list[tuple[float | None, float | None, float | None]]:
    segments = []
    consumed: list[tuple[int, int]] = []
    for match in re.finditer(
        r"(?P<days>\d+(?:\.\d+)?)\s*days?\s*\*\s*(?P<rate>\d+(?:\.\d+)?)",
        text,
        flags=re.IGNORECASE,
    ):
        segments.append((_to_float_or_none(match.group("days")), None, _to_float_or_none(match.group("rate"))))
        consumed.append(match.span())
    for match in re.finditer(
        r"(?:(?P<days>\d+(?:\.\d+)?)\s*days?)?\s*"
        r"(?:(?P<hours>\d+(?:\.\d+)?)\s*h(?:ours?)?)?\s*\*?\s*(?P<rate>\d+(?:\.\d+)?)",
        text,
        flags=re.IGNORECASE,
    ):
        if any(start <= match.start() < end for start, end in consumed):
            continue
        if not match.group("days") and not match.group("hours"):
            continue
        segments.append(
            (
                _to_float_or_none(match.group("days")),
                _to_float_or_none(match.group("hours")),
                _to_float_or_none(match.group("rate")),
            )
        )
    return segments


def _labor_total(
    days: float | None,
    hours: float | None,
    day_rate: float | None,
    hour_rate: float | None,
) -> float | None:
    total = 0.0
    if days is not None and day_rate is not None:
        total += days * day_rate
    if hours is not None and hour_rate is not None:
        total += hours * hour_rate
    return round(total, 2) if total else None


def _records_and_columns(data: Any) -> tuple[list[Mapping[str, Any]], list[str]]:
    if hasattr(data, "to_dict") and hasattr(data, "columns"):
        return data.to_dict(orient="records"), [str(col) for col in data.columns]
    if isinstance(data, list) and data:
        return data, [str(key) for key in data[0]]
    return [], []


def _match_columns(columns: list[str], aliases: Mapping[str, set[str]]) -> dict[str, str]:
    normalized = {_normalize_header(column): column for column in columns}
    matches = {}
    for field_key, names in aliases.items():
        for name in names | {field_key}:
            column = normalized.get(_normalize_header(name))
            if column:
                matches[field_key] = column
                break
    return matches


def _contract_row_from_record(
    record: Mapping[str, Any], matches: Mapping[str, str]
) -> ContractLedgerRow:
    def value(field: str) -> Any:
        return record.get(matches[field]) if field in matches else ""

    return ContractLedgerRow(
        contract_no=str(value("contract_no") or ""),
        contract_name=str(value("contract_name") or ""),
        vendor=str(value("vendor") or ""),
        contract_amount=_to_float(value("contract_amount")),
        contract_split_scope_cost_code=str(value("contract_split_scope_cost_code") or ""),
        contract_split_amount=_to_float(value("contract_split_amount")),
        vendor_id=str(value("vendor_id") or ""),
        payment_terms=str(value("payment_terms") or ""),
        signed_date=str(value("signed_date") or ""),
        remark=str(value("remark") or ""),
        contract_plan_no=str(value("contract_plan_no") or ""),
        contract_plan_name=str(value("contract_plan_name") or ""),
        project_id=str(value("project_id") or ""),
        contract_type=str(value("contract_type") or ""),
        contract_status=str(value("contract_status") or "draft"),
        contract_kind=str(value("contract_kind") or ""),
        attachment_url=str(value("attachment_url") or ""),
    )


def _normalize_header(value: Any) -> str:
    return re.sub(r"[\s_\-]+", "", str(value or "").casefold())


def _clean_token(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def _looks_scope_code(value: str) -> bool:
    return bool(re.search(r"\d{2}[-.]\d{2}[-.]\d{4}", value))


def _to_float(value: Any) -> float:
    try:
        return float(str(value or "0").replace(",", "").strip() or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _to_float_or_none(value: Any) -> float | None:
    if value in (None, ""):
        return None
    return _to_float(value)
