"""Labor, worker, contract-ledger and supplier-maintenance services."""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping

from ..db import AuditLogDAO, Database, FlowTransactionDAO, SyncQueueDAO
from ..master_data_sync import LOCAL_ORG_ID

LABOR_STATE_CONFIRMED = "confirmed"
LABOR_STATE_PENDING = "pending"


@dataclass(frozen=True)
class LaborEntry:
    worker_name: str
    trade: str = ""
    project_token: str = ""
    project_id: str = ""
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
    payment_terms: str = ""
    signed_date: str = ""
    remark: str = ""
    contract_plan_no: str = ""
    contract_plan_name: str = ""
    project_id: str = ""
    contract_status: str = "draft"
    contract_kind: str = ""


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


class ContractLedgerService:
    """Contract ledger write service plus flexible import preflight."""

    def __init__(self, db: Database, *, org_id: str = LOCAL_ORG_ID):
        self.db = db
        self.org_id = org_id
        self.audit = AuditLogDAO(db)
        self.sync_queue = SyncQueueDAO(db)

    def preview_rows(self, data: Any) -> ContractImportPreview:
        records, columns = _records_and_columns(data)
        matches = _match_columns(columns, CONTRACT_COLUMN_ALIASES)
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
            "Contract split Cost Code is treated as scope_cost_code; flow_cost_code needs confirmation"
            for row in rows
            if row.contract_split_scope_cost_code and not _looks_scope_code(row.contract_split_scope_cost_code)
        )
        return ContractImportPreview(matches, rows, warnings, tuple(errors))

    def commit_preview(
        self,
        preview: ContractImportPreview,
        *,
        imported_by: str = "local",
    ) -> tuple[str, ...]:
        if not preview.can_import:
            raise ValueError("Cannot import contract ledger preview with errors")
        ids = []
        for row in preview.rows:
            ids.append(self.upsert_contract(row, updated_by=imported_by))
        return tuple(ids)

    def upsert_contract(self, row: ContractLedgerRow, *, updated_by: str = "local") -> str:
        contract_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{self.org_id}:{row.contract_no}"))
        line_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{contract_id}:{row.contract_split_scope_cost_code}"))
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO cloud_contract_ledger(
                    id, org_id, contract_no, contract_name, vendor_name,
                    contract_amount, payment_terms, signed_date, remark,
                    contract_plan_no, contract_plan_name, project_id,
                    contract_status, contract_kind, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    contract_name=excluded.contract_name,
                    vendor_name=excluded.vendor_name,
                    contract_amount=excluded.contract_amount,
                    payment_terms=excluded.payment_terms,
                    signed_date=excluded.signed_date,
                    remark=excluded.remark,
                    contract_plan_no=excluded.contract_plan_no,
                    contract_plan_name=excluded.contract_plan_name,
                    project_id=excluded.project_id,
                    contract_status=excluded.contract_status,
                    contract_kind=excluded.contract_kind,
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
                    row.vendor,
                    row.contract_amount,
                    row.payment_terms,
                    row.signed_date,
                    row.remark,
                    row.contract_plan_no,
                    row.contract_plan_name,
                    row.project_id,
                    row.contract_status,
                    row.contract_kind,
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


CONTRACT_COLUMN_ALIASES = {
    "contract_no": {"contract no", "contract_no", "合同编号"},
    "contract_name": {"contract name", "contract_name", "合同名称"},
    "vendor": {"vendor", "vendor_name", "供应商"},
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
    "project_id": {"project id", "project_id"},
    "contract_status": {"contract status", "contract_status", "合同状态"},
    "contract_kind": {"contract kind", "contract_kind", "主合同/变更合同"},
}


def _worker_name(payee: str, text: str) -> str:
    if payee.strip():
        return payee.strip()
    match = re.match(r"([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,3})\s+labor\b", text)
    return match.group(1).strip() if match else ""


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
        payment_terms=str(value("payment_terms") or ""),
        signed_date=str(value("signed_date") or ""),
        remark=str(value("remark") or ""),
        contract_plan_no=str(value("contract_plan_no") or ""),
        contract_plan_name=str(value("contract_plan_name") or ""),
        project_id=str(value("project_id") or ""),
        contract_status=str(value("contract_status") or "draft"),
        contract_kind=str(value("contract_kind") or ""),
    )


def _normalize_header(value: Any) -> str:
    return re.sub(r"[\s_\-]+", "", str(value or "").casefold())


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
