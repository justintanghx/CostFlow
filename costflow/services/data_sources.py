"""External cost data source ingestion.

This module is intentionally UI-free. Callers pass either a local CSV/Excel
path or a Feishu/Lark URL, then receive a validation report. Rows are only
written after all required fields and numeric invariants have passed.
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from costflow.db import DataSourceMetaDAO, Database, ExternalCostSnapshotDAO
from costflow.services.budget_import import read_tabular_file
from costflow.services.cost_code_utils import looks_like_cost_code, normalise_cost_code

FEISHU_KEYRING_SERVICE = "costflow.feishu"
DEFAULT_DYNAMIC_COST_SOURCE = "scope.dynamic_cost"

EXTERNAL_COST_ALIASES: Dict[str, Tuple[str, ...]] = {
    "cost_code": (
        "cost code", "cost_code", "科目代码", "科目", "code",
        "动态成本cost code", "动态成本 cost code",
    ),
    "incurred_cost": (
        "已发生成本", "incurred cost", "incurred_cost",
        "actual cost", "committed cost",
    ),
    "pending_cost": (
        "待发生成本", "pending cost", "pending_cost",
        "unincurred cost", "remaining cost",
    ),
    "dynamic_cost": ("动态成本", "dynamic cost", "dynamic_cost", "total cost"),
    "source_record_id": ("record id", "record_id", "source_record_id", "源记录id", "记录id"),
    "request_no": ("request no.", "request no", "request_no", "流程编号"),
    "updated_at": ("updated at", "updated_at", "更新时间", "更新日期"),
}


@dataclass
class ParsedFeishuLink:
    source_type: str
    url: str
    token: str
    table_id: str = ""
    view_id: str = ""
    sheet_id: str = ""


@dataclass
class DataSourceImportReport:
    source_key: str = DEFAULT_DYNAMIC_COST_SOURCE
    rows_imported: int = 0
    rows_skipped: int = 0
    matched_columns: Dict[str, str] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    source_columns: List[str] = field(default_factory=list)
    preview_rows: List[Dict[str, object]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


@dataclass
class PreparedExternalCostImport:
    report: DataSourceImportReport
    cleaned_rows: List[Dict[str, object]] = field(default_factory=list)


def parse_feishu_link(url: str) -> ParsedFeishuLink:
    text = (url or "").strip()
    if not text:
        raise ValueError("飞书链接为空。")
    parsed = urllib.parse.urlparse(text)
    query = urllib.parse.parse_qs(parsed.query)
    path = parsed.path or ""

    def first(name: str) -> str:
        values = query.get(name) or []
        return str(values[0]).strip() if values else ""

    table_id = first("table")
    view_id = first("view")
    sheet_id = first("sheet")

    m = re.search(r"/base/([^/?#]+)", path)
    if m:
        return ParsedFeishuLink("bitable", text, m.group(1), table_id, view_id, sheet_id)
    m = re.search(r"/wiki/([^/?#]+)", path)
    if m and table_id:
        return ParsedFeishuLink("bitable", text, m.group(1), table_id, view_id, sheet_id)
    m = re.search(r"/sheets/([^/?#]+)", path)
    if m:
        return ParsedFeishuLink("sheet", text, m.group(1), table_id, view_id, sheet_id)
    raise ValueError("无法识别飞书链接结构，请提供 base/wiki/sheets 表格链接。")


def store_feishu_credentials(app_id: str, app_secret: str) -> None:
    try:
        import keyring
        keyring.set_password(FEISHU_KEYRING_SERVICE, "app_id", app_id or "")
        keyring.set_password(FEISHU_KEYRING_SERVICE, "app_secret", app_secret or "")
    except Exception as e:
        raise RuntimeError(f"保存飞书凭据失败: {e}") from e


def load_feishu_credentials() -> Tuple[str, str]:
    try:
        import keyring
        return (
            keyring.get_password(FEISHU_KEYRING_SERVICE, "app_id") or "",
            keyring.get_password(FEISHU_KEYRING_SERVICE, "app_secret") or "",
        )
    except Exception:
        return "", ""


class FeishuClient:
    def __init__(self, app_id: str, app_secret: str, *, timeout: int = 30):
        if not app_id or not app_secret:
            raise RuntimeError("飞书 App ID / App Secret 未配置。")
        self.app_id = app_id
        self.app_secret = app_secret
        self.timeout = timeout
        self._token = ""
        self._token_expires_at = 0.0

    def _tenant_token(self) -> str:
        if self._token and time.time() < self._token_expires_at - 60:
            return self._token
        data = self._request_json(
            "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
            {"app_id": self.app_id, "app_secret": self.app_secret},
            auth=False,
            timeout=10,
        )
        token = str(data.get("tenant_access_token") or "")
        if not token:
            raise RuntimeError(f"飞书鉴权失败: {data}")
        self._token = token
        self._token_expires_at = time.time() + float(data.get("expire") or 7200)
        return token

    def _request_json(
        self,
        url: str,
        payload: Optional[Dict[str, object]] = None,
        *,
        auth: bool = True,
        timeout: Optional[int] = None,
        method: str = "POST",
    ) -> Dict[str, object]:
        body = None if method.upper() == "GET" else json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if auth:
            headers["Authorization"] = f"Bearer {self._tenant_token()}"
        req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
        with urllib.request.urlopen(req, timeout=timeout or self.timeout) as rsp:
            text = rsp.read().decode("utf-8", errors="replace")
        data = json.loads(text or "{}")
        code = data.get("code", 0)
        if code not in (0, "0", None):
            if str(code) in {"99991663", "99991664", "401"}:
                self._token = ""
                self._token_expires_at = 0.0
            raise RuntimeError(f"飞书 API 返回错误 {code}: {data.get('msg') or data}")
        return data

    def fetch_rows(self, link: ParsedFeishuLink) -> List[Dict[str, object]]:
        if link.source_type == "sheet":
            return self._fetch_sheet_rows(link)
        return self._fetch_bitable_rows(link)

    def _fetch_bitable_rows(self, link: ParsedFeishuLink) -> List[Dict[str, object]]:
        if not link.table_id:
            raise RuntimeError("飞书多维表格链接缺少 table 参数。")
        rows: List[Dict[str, object]] = []
        page_token = ""
        while True:
            url = (
                f"https://open.feishu.cn/open-apis/bitable/v1/apps/{link.token}"
                f"/tables/{link.table_id}/records/search?page_size=500"
            )
            if page_token:
                url += "&page_token=" + urllib.parse.quote(page_token)
            payload: Dict[str, object] = {}
            if link.view_id:
                payload["view_id"] = link.view_id
            data = self._request_json(url, payload, timeout=self.timeout)
            page = data.get("data") or {}
            for item in page.get("items") or []:
                fields = item.get("fields") or {}
                if isinstance(fields, dict):
                    fields = dict(fields)
                    fields.setdefault("record_id", item.get("record_id") or "")
                    rows.append(fields)
            if not page.get("has_more"):
                break
            page_token = str(page.get("page_token") or "")
            if not page_token:
                break
        return rows

    def _fetch_sheet_rows(self, link: ParsedFeishuLink) -> List[Dict[str, object]]:
        if not link.sheet_id:
            raise RuntimeError("飞书电子表格链接缺少 sheet 参数。")
        range_token = urllib.parse.quote(f"{link.sheet_id}!A:ZZ", safe="")
        url = (
            f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/"
            f"{link.token}/values/{range_token}"
        )
        data = self._request_json(url, {}, timeout=self.timeout, method="GET")
        value_range = (data.get("data") or {}).get("valueRange") or {}
        values = value_range.get("values") or []
        if not values:
            return []
        headers = [str(c or "").strip() for c in values[0]]
        rows = []
        for raw in values[1:]:
            rows.append({headers[i]: raw[i] if i < len(raw) else "" for i in range(len(headers))})
        return rows

def read_external_cost_file_rows(path: str) -> List[Dict[str, object]]:
    df, read_error = read_tabular_file(path)
    if read_error:
        raise RuntimeError(read_error)
    assert df is not None
    return [dict(row) for _, row in df.iterrows()]


def read_external_cost_feishu_rows(
    url: str,
    *,
    app_id: str = "",
    app_secret: str = "",
) -> List[Dict[str, object]]:
    link = parse_feishu_link(url)
    if not app_id or not app_secret:
        app_id, app_secret = load_feishu_credentials()
    return FeishuClient(app_id, app_secret).fetch_rows(link)


def import_external_cost_file(
    path: str,
    db: Database,
    *,
    source_key: str = DEFAULT_DYNAMIC_COST_SOURCE,
    valid_cost_codes: Optional[Iterable[str]] = None,
) -> DataSourceImportReport:
    report = DataSourceImportReport(source_key=source_key)
    try:
        raw_rows = read_external_cost_file_rows(path)
    except Exception as e:
        report.errors.append(str(e))
        return report
    return import_external_cost_rows(
        raw_rows,
        db,
        source_key=source_key,
        source_detail=path,
        valid_cost_codes=valid_cost_codes,
    )


def import_external_cost_from_feishu(
    url: str,
    db: Database,
    *,
    source_key: str = DEFAULT_DYNAMIC_COST_SOURCE,
    app_id: str = "",
    app_secret: str = "",
    valid_cost_codes: Optional[Iterable[str]] = None,
) -> DataSourceImportReport:
    report = DataSourceImportReport(source_key=source_key)
    try:
        rows = read_external_cost_feishu_rows(
            url,
            app_id=app_id,
            app_secret=app_secret,
        )
    except Exception as e:
        report.errors.append(str(e))
        return report
    return import_external_cost_rows(
        rows,
        db,
        source_key=source_key,
        source_detail=url,
        valid_cost_codes=valid_cost_codes,
    )


def prepare_external_cost_import(
    raw_rows: List[Dict[str, object]],
    *,
    source_key: str = DEFAULT_DYNAMIC_COST_SOURCE,
    valid_cost_codes: Optional[Iterable[str]] = None,
) -> PreparedExternalCostImport:
    report = DataSourceImportReport(source_key=source_key)
    if not raw_rows:
        report.errors.append("no importable external cost rows found")
        return PreparedExternalCostImport(report=report)
    source_columns = list(raw_rows[0].keys())
    report.source_columns = [str(c) for c in source_columns]
    mapping = detect_external_cost_columns(report.source_columns)
    report.matched_columns = mapping
    cleaned, errors, skipped = validate_external_cost_rows(
        raw_rows,
        mapping,
        valid_cost_codes=set(valid_cost_codes or ()),
    )
    report.rows_skipped = skipped
    report.preview_rows = cleaned[:10]
    if errors:
        report.errors.extend(errors)
        return PreparedExternalCostImport(report=report)
    report.rows_imported = len(cleaned)
    return PreparedExternalCostImport(report=report, cleaned_rows=cleaned)


def import_external_cost_rows(
    raw_rows: List[Dict[str, object]],
    db: Database,
    *,
    source_key: str = DEFAULT_DYNAMIC_COST_SOURCE,
    source_detail: str = "",
    valid_cost_codes: Optional[Iterable[str]] = None,
) -> DataSourceImportReport:
    prepared = prepare_external_cost_import(
        raw_rows,
        source_key=source_key,
        valid_cost_codes=valid_cost_codes,
    )
    report = prepared.report
    if report.errors:
        DataSourceMetaDAO(db).set(
            source_key,
            status="failed",
            detail="; ".join(report.errors[:5]),
            excel_path=source_detail,
        )
        return report
    ExternalCostSnapshotDAO(db).replace_source(source_key, prepared.cleaned_rows)
    DataSourceMetaDAO(db).set(
        source_key,
        status="success",
        detail=f"imported {len(prepared.cleaned_rows)} external cost rows",
        excel_path=source_detail,
    )
    return report


def _legacy_import_external_cost_rows(
    raw_rows: List[Dict[str, object]],
    db: Database,
    *,
    source_key: str = DEFAULT_DYNAMIC_COST_SOURCE,
    source_detail: str = "",
    valid_cost_codes: Optional[Iterable[str]] = None,
) -> DataSourceImportReport:
    report = DataSourceImportReport(source_key=source_key)
    if not raw_rows:
        report.errors.append("数据源为空，未发现可导入行。")
        return report
    source_columns = list(raw_rows[0].keys())
    report.source_columns = [str(c) for c in source_columns]
    mapping = detect_external_cost_columns(report.source_columns)
    report.matched_columns = mapping
    cleaned, errors, skipped = validate_external_cost_rows(
        raw_rows,
        mapping,
        valid_cost_codes=set(valid_cost_codes or ()),
    )
    report.rows_skipped = skipped
    report.preview_rows = cleaned[:10]
    if errors:
        report.errors.extend(errors)
        DataSourceMetaDAO(db).set(source_key, status="failed", detail="; ".join(errors[:5]), excel_path=source_detail)
        return report
    ExternalCostSnapshotDAO(db).replace_source(source_key, cleaned)
    DataSourceMetaDAO(db).set(
        source_key,
        status="success",
        detail=f"导入 {len(cleaned)} 行线上动态成本。",
        excel_path=source_detail,
    )
    report.rows_imported = len(cleaned)
    return report


def detect_external_cost_columns(source_columns: List[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    normalised = {_norm_header(c): str(c) for c in source_columns}
    for key, aliases in EXTERNAL_COST_ALIASES.items():
        for alias in aliases:
            hit = normalised.get(_norm_header(alias))
            if hit:
                out[key] = hit
                break
    return out


def validate_external_cost_rows(
    raw_rows: List[Dict[str, object]],
    mapping: Dict[str, str],
    *,
    valid_cost_codes: Iterable[str],
) -> Tuple[List[Dict[str, object]], List[str], int]:
    errors: List[str] = []
    cleaned: List[Dict[str, object]] = []
    skipped = 0
    valid_lookup = {str(c).strip() for c in valid_cost_codes if str(c).strip()}
    required = ["cost_code", "incurred_cost"]
    for key in required:
        if not mapping.get(key):
            errors.append(f"缺少必填字段: {key}")
    if errors:
        return [], errors, 0

    seen: Dict[str, int] = {}
    for idx, row in enumerate(raw_rows, 2):
        code_raw = _as_text(row.get(mapping["cost_code"]))
        if not code_raw:
            skipped += 1
            continue
        code = _normalise_cost_code(code_raw)
        if not _looks_like_cost_code(code):
            errors.append(f"第 {idx} 行 Cost Code 格式非法: {code_raw}")
            continue
        if valid_lookup and code not in valid_lookup and code_raw not in valid_lookup:
            errors.append(f"第 {idx} 行 Cost Code 不在科目释义表中: {code_raw}")
            continue
        if code in seen:
            errors.append(f"第 {idx} 行 Cost Code 与第 {seen[code]} 行重复: {code}")
            continue
        seen[code] = idx

        incurred = _as_float(row.get(mapping.get("incurred_cost")))
        pending = _as_float(row.get(mapping.get("pending_cost"))) if mapping.get("pending_cost") else None
        dynamic = _as_float(row.get(mapping.get("dynamic_cost"))) if mapping.get("dynamic_cost") else None
        if incurred is None:
            errors.append(f"第 {idx} 行已发生成本不是有效数字。")
            continue
        if pending is not None and pending < 0:
            errors.append(f"第 {idx} 行待发生成本不能为负数。")
            continue
        if dynamic is None and pending is not None:
            dynamic = round(incurred + pending, 2)
        if dynamic is not None and pending is not None and abs(dynamic - incurred - pending) > 0.05:
            errors.append(f"第 {idx} 行动态成本不等于 已发生成本 + 待发生成本。")
            continue
        cleaned.append({
            "cost_code": code,
            "incurred_cost": round(incurred, 2),
            "pending_cost": round(pending, 2) if pending is not None else None,
            "dynamic_cost": round(dynamic, 2) if dynamic is not None else None,
            "source_record_id": _as_text(row.get(mapping.get("source_record_id"))) if mapping.get("source_record_id") else "",
            "request_no": _as_text(row.get(mapping.get("request_no"))) if mapping.get("request_no") else "",
            "updated_at": _as_timestamp(row.get(mapping.get("updated_at"))) if mapping.get("updated_at") else time.time(),
            "raw": {str(k): _normalise_cell(v) for k, v in row.items()},
        })
    if not cleaned and not errors:
        errors.append("未发现可导入的线上动态成本数据行。")
    return cleaned, errors, skipped


def _norm_header(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "").strip().casefold())


def _normalise_cost_code(value: str) -> str:
    return normalise_cost_code(_as_text(value))


def _looks_like_cost_code(value: str) -> bool:
    return looks_like_cost_code(value)


def _as_text(value) -> str:
    if value is None:
        return ""
    text = _normalise_cell(value)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text).strip()
    return "" if text.casefold() in {"nan", "none", "nat"} else text[:1000]


def _normalise_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip()


def _as_float(value) -> Optional[float]:
    text = _as_text(value)
    if not text or text in {"-", "--"}:
        return None
    text = text.replace(",", "").replace("$", "").replace("￥", "")
    try:
        return float(text)
    except ValueError:
        return None


def _as_timestamp(value) -> float:
    text = _as_text(value)
    if not text:
        return time.time()
    try:
        numeric = float(text)
        if numeric > 100000000000:
            return numeric / 1000.0
        if numeric > 1000000000:
            return numeric
    except ValueError:
        pass
    return time.time()
