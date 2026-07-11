"""Desktop adapters for business-api-backed source file imports."""

from __future__ import annotations

import os
import uuid
from typing import Any

from costflow.constants import SOURCE_PAYMENT_LARK, SOURCE_RAMP, SOURCE_SPEED_LARK

from .business_api_client import BusinessApiUnavailable, build_business_api_client_from_cloud

SOURCE_FILE_IMPORT_TYPES = {
    SOURCE_SPEED_LARK: "source_speed_lark",
    SOURCE_PAYMENT_LARK: "source_payment_lark",
    SOURCE_RAMP: "source_ramp",
}

BUSINESS_FILE_IMPORT_TYPES = {
    "contract_ledger",
    "cost_code_dict",
    "off_process_cost",
    "project_area",
    "project_budget",
    "project_master",
    "vendor_master",
    "worker_roster",
}


class BusinessApiFlowSourceImportAdapter:
    def __init__(self, db, cloud) -> None:
        self._db = db
        self._cloud = cloud

    def import_file(
        self,
        *,
        source_key: str,
        file_path: str,
        source_detail: str = "",
    ) -> dict[str, Any]:
        clean_source_key = str(source_key or "").strip()
        import_type = SOURCE_FILE_IMPORT_TYPES.get(clean_source_key)
        if not import_type:
            raise ValueError(f"unsupported source file import: {clean_source_key}")
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; this file import requires online cloud authority"
            )
        response = client.import_file(
            import_type=import_type,
            file_path=file_path,
            source_detail=str(source_detail or os.path.basename(file_path)).strip(),
            client_import_id=f"{import_type}-{uuid.uuid4().hex}",
        )
        self._invalidate_caches()
        return response

    def _invalidate_caches(self) -> None:
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api source-import cache invalidate warning: {exc}")


class BusinessApiFileImportAdapter:
    def __init__(self, db, cloud) -> None:
        self._db = db
        self._cloud = cloud

    def import_file(
        self,
        *,
        import_type: str,
        file_path: str,
        source_detail: str = "",
    ) -> dict[str, Any]:
        clean_import_type = str(import_type or "").strip()
        if clean_import_type not in BUSINESS_FILE_IMPORT_TYPES:
            raise ValueError(f"unsupported business file import: {clean_import_type}")
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; file imports require online cloud authority"
            )
        response = client.import_file(
            import_type=clean_import_type,
            file_path=file_path,
            source_detail=str(source_detail or os.path.basename(file_path)).strip(),
            client_import_id=f"{clean_import_type}-{uuid.uuid4().hex}",
        )
        self._invalidate_caches()
        return response

    def _invalidate_caches(self) -> None:
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api file-import cache invalidate warning: {exc}")
