"""Desktop adapters for business-api-backed source file imports."""

from __future__ import annotations

import os
import uuid
from typing import Any

from costflow.constants import (
    RAMP_IDENTITY_VERSION,
    RAMP_SNAPSHOT_MODE,
    SOURCE_IMPORT_CONFIRM_TIMEOUT_SECONDS,
    SOURCE_PAYMENT_LARK,
    SOURCE_RAMP,
    SOURCE_SPEED_LARK,
)
from costflow.master_data_sync import LOCAL_ORG_ID

from .business_api_client import (
    BusinessApiError,
    BusinessApiUnavailable,
    build_business_api_client_from_cloud,
)
from .raw_file_import_client import (
    RawFileImportWorker,
    RawImportRequest,
    build_raw_file_import_client_from_cloud,
)
from .source_import_contract import validate_source_import_contract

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


class BusinessApiImportConfirmationRequired(BusinessApiError):
    """Raised when a legacy immediate-import caller receives a server preview."""


def _require_terminal_import_success(response: dict[str, Any]) -> dict[str, Any]:
    status = str(response.get("status") or "").strip().casefold()
    if status == "succeeded" and not response.get("preview_token"):
        return response
    raise BusinessApiImportConfirmationRequired(
        "explicit preview confirmation required; the legacy immediate import path "
        "did not receive a terminal succeeded response"
    )


class BusinessApiSourceImportLifecycle:
    """Preview-first source import with post-confirm-only cache invalidation."""

    def __init__(self, worker: RawFileImportWorker, *, invalidate_caches) -> None:
        self._worker = worker
        self._invalidate_caches = invalidate_caches

    def preview(self, *, progress=None) -> dict[str, Any]:
        return self._worker.preview(progress=progress)

    def confirm(
        self,
        *,
        ramp_resolutions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        response = dict(
            self._worker.confirm(ramp_resolutions=ramp_resolutions)
        )
        if (
            str(response.get("status") or "").strip().casefold()
            == "succeeded"
            or (
                response.get("ok") is True
                and response.get("preview_token") is None
            )
        ):
            response.setdefault("status", "succeeded")
            self._invalidate_caches()
        return response

    def cancel_preview(self) -> dict[str, Any]:
        return self._worker.cancel_preview()

    def request_cancel(self) -> None:
        self._worker.cancel()

    def cancel(self) -> None:
        """Compatibility alias for callers outside the Qt worker boundary."""

        self.request_cancel()


class BusinessApiFlowSourceImportAdapter:
    def __init__(self, db, cloud, *, org_id: str = LOCAL_ORG_ID) -> None:
        self._db = db
        self._cloud = cloud
        self._org_id = str(org_id or "").strip()
        if not self._org_id:
            raise ValueError("business API source import requires an explicit org_id")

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
        response = _require_terminal_import_success(response)
        self._invalidate_caches()
        return response

    def begin_import(
        self,
        *,
        source_key: str,
        file_path: str,
        source_detail: str = "",
        import_mode: str = "incremental",
        form_key: str = "",
    ) -> BusinessApiSourceImportLifecycle:
        """Create an explicit preview/confirm/cancel lifecycle for one source file."""
        clean_source_key = str(source_key or "").strip()
        import_type = SOURCE_FILE_IMPORT_TYPES.get(clean_source_key)
        if not import_type:
            raise ValueError(f"unsupported source file import: {clean_source_key}")
        if self._cloud is None:
            raise BusinessApiUnavailable(
                "business api is unavailable; this file import requires online cloud authority"
            )
        actor_session_id = str(self._cloud.session_id() or "").strip()
        if not actor_session_id:
            raise BusinessApiUnavailable("business api import requires an active cloud session")
        from costflow import __version__

        if clean_source_key == SOURCE_RAMP:
            import_mode = "snapshot"
            snapshot_mode = RAMP_SNAPSHOT_MODE
            identity_version = RAMP_IDENTITY_VERSION
        else:
            snapshot_mode = ""
            identity_version = ""
        (
            normalized_import_mode,
            normalized_form_key,
            normalized_snapshot_mode,
            normalized_identity_version,
        ) = validate_source_import_contract(
            import_type=import_type,
            import_mode=import_mode,
            form_key=form_key,
            snapshot_mode=snapshot_mode,
            identity_version=identity_version,
        )
        request = RawImportRequest(
            import_type=import_type,
            file_path=str(file_path),
            org_id=self._org_id,
            actor_session_id=actor_session_id,
            idempotency_key=f"{import_type}-{uuid.uuid4().hex}",
            base_revision=self._source_base_revision(clean_source_key),
            client_version=str(__version__),
            import_mode=normalized_import_mode,
            form_key=normalized_form_key,
            snapshot_mode=normalized_snapshot_mode,
            identity_version=normalized_identity_version,
        )
        if clean_source_key == SOURCE_RAMP:
            raw_client = build_raw_file_import_client_from_cloud(
                self._db,
                self._cloud,
                confirm_timeout_seconds=(
                    SOURCE_IMPORT_CONFIRM_TIMEOUT_SECONDS
                ),
            )
        else:
            raw_client = build_raw_file_import_client_from_cloud(
                self._db,
                self._cloud,
            )
        raw_worker = RawFileImportWorker(raw_client, request)
        return BusinessApiSourceImportLifecycle(
            raw_worker,
            invalidate_caches=self._invalidate_caches,
        )

    def _source_base_revision(self, source_key: str) -> int:
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; the authoritative source revision is required"
            )
        return client.source_revision(source_kind="source_rows", source_key=source_key)

    def _invalidate_caches(self) -> None:
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api source-import cache invalidate warning: {exc}")
        try:
            from .split_cache import invalidate_source_split_cache

            invalidate_source_split_cache(self._db)
        except Exception as exc:
            print(f"business api source-import split-cache invalidate warning: {exc}")


class BusinessApiFileImportAdapter:
    def __init__(self, db, cloud, *, org_id: str = LOCAL_ORG_ID) -> None:
        self._db = db
        self._cloud = cloud
        self._org_id = str(org_id or "").strip()
        if not self._org_id:
            raise ValueError("business API file import requires an explicit org_id")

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
        response = _require_terminal_import_success(response)
        self._invalidate_caches()
        return response

    def begin_import(
        self,
        *,
        import_type: str,
        file_path: str,
        source_detail: str = "",
    ) -> BusinessApiSourceImportLifecycle:
        """Create an explicit preview/confirm/cancel lifecycle for a business file."""
        clean_import_type = str(import_type or "").strip()
        if clean_import_type not in BUSINESS_FILE_IMPORT_TYPES:
            raise ValueError(f"unsupported business file import: {clean_import_type}")
        if self._cloud is None:
            raise BusinessApiUnavailable(
                "business api is unavailable; file imports require online cloud authority"
            )
        actor_session_id = str(self._cloud.session_id() or "").strip()
        if not actor_session_id:
            raise BusinessApiUnavailable("business api import requires an active cloud session")
        from costflow import __version__

        request = RawImportRequest(
            import_type=clean_import_type,
            file_path=str(file_path),
            org_id=self._org_id,
            actor_session_id=actor_session_id,
            idempotency_key=f"{clean_import_type}-{uuid.uuid4().hex}",
            base_revision=self._import_base_revision(clean_import_type),
            client_version=str(__version__),
        )
        raw_worker = RawFileImportWorker(
            build_raw_file_import_client_from_cloud(self._db, self._cloud),
            request,
        )
        return BusinessApiSourceImportLifecycle(
            raw_worker,
            invalidate_caches=self._invalidate_caches,
        )

    def _import_base_revision(self, import_type: str) -> int:
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable(
                "business api is unavailable; the authoritative import revision is required"
            )
        return client.source_revision(source_kind="file_import", source_key=import_type)

    def _invalidate_caches(self) -> None:
        try:
            from .business_api_read_models import invalidate_all_read_model_caches

            invalidate_all_read_model_caches(self._db)
        except Exception as exc:
            print(f"business api file-import cache invalidate warning: {exc}")
