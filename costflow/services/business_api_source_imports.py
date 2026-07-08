"""Desktop adapters for business-api-backed source imports."""

from __future__ import annotations

import uuid
from typing import Any

from .business_api_client import BusinessApiUnavailable, build_business_api_client_from_cloud


class BusinessApiExternalCostImportAdapter:
    def __init__(self, db, cloud) -> None:
        self._db = db
        self._cloud = cloud

    def import_rows(
        self,
        *,
        source_key: str,
        source_detail: str,
        source_columns: list[str],
        matched_columns: dict[str, str],
        rows: list[dict[str, Any]],
        rows_skipped: int = 0,
    ) -> dict[str, Any]:
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; this import requires online cloud authority"
            )
        clean_source_key = str(source_key or "").strip()
        base_revision = client.source_revision(
            source_kind="external_costs",
            source_key=clean_source_key,
        )
        response = client.import_source(
            {
                "source_kind": "external_costs",
                "source_key": clean_source_key,
                "base_revision": base_revision,
                "client_import_id": uuid.uuid4().hex,
                "source_detail": str(source_detail or "").strip(),
                "source_columns": [str(item) for item in source_columns],
                "matched_columns": {
                    str(key): str(value) for key, value in matched_columns.items() if str(key).strip()
                },
                "rows": [dict(row) for row in rows],
                "rows_skipped": max(0, int(rows_skipped or 0)),
            }
        )
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api source-import cache invalidate warning: {exc}")
        return response


def import_external_cost_source_via_business_api(
    mode: str,
    value: str,
    db,
    cloud,
    *,
    source_key: str = "scope.dynamic_cost",
    app_id: str = "",
    app_secret: str = "",
    valid_cost_codes=None,
):
    from costflow.services.data_sources import (
        prepare_external_cost_import,
        read_external_cost_feishu_rows,
        read_external_cost_file_rows,
    )

    if str(mode or "").strip() == "file":
        raw_rows = read_external_cost_file_rows(value)
    elif str(mode or "").strip() == "feishu":
        raw_rows = read_external_cost_feishu_rows(
            value,
            app_id=app_id,
            app_secret=app_secret,
        )
    else:
        raise RuntimeError(f"unknown data-source import mode: {mode}")

    prepared = prepare_external_cost_import(
        raw_rows,
        source_key=source_key,
        valid_cost_codes=valid_cost_codes,
    )
    report = prepared.report
    if report.errors:
        return report

    BusinessApiExternalCostImportAdapter(db, cloud).import_rows(
        source_key=source_key,
        source_detail=value,
        source_columns=list(report.source_columns),
        matched_columns=dict(report.matched_columns),
        rows=list(prepared.cleaned_rows),
        rows_skipped=report.rows_skipped,
    )
    return report


class BusinessApiFlowSourceImportAdapter:
    def __init__(self, db, cloud) -> None:
        self._db = db
        self._cloud = cloud

    def import_rows(
        self,
        *,
        source_key: str,
        source_detail: str,
        rows: list[dict[str, Any]],
    ) -> dict[str, Any]:
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; this import requires online cloud authority"
            )
        clean_source_key = str(source_key or "").strip()
        base_revision = client.source_revision(
            source_kind="source_rows",
            source_key=clean_source_key,
        )
        response = client.import_source(
            {
                "source_kind": "source_rows",
                "source_key": clean_source_key,
                "base_revision": base_revision,
                "client_import_id": uuid.uuid4().hex,
                "source_detail": str(source_detail or "").strip(),
                "source_columns": [],
                "matched_columns": {},
                "rows": [dict(row) for row in rows],
                "rows_skipped": 0,
            }
        )
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api source-import cache invalidate warning: {exc}")
        return response
