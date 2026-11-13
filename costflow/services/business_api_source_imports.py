"""Desktop adapters for business-api-backed source file imports."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from typing import Any

from costflow.constants import (
    LARK_SOURCE_IMPORT_TIMEOUT_SECONDS,
    RAMP_IDENTITY_VERSION,
    RAMP_SNAPSHOT_MODE,
    SOURCE_IMPORT_CONFIRM_TIMEOUT_SECONDS,
    SOURCE_PAYMENT_LARK,
    SOURCE_RAMP,
    SOURCE_SPEED_LARK,
)
from costflow.db import SettingsDAO
from costflow.master_data_sync import LOCAL_ORG_ID

from .business_api_client import (
    BusinessApiError,
    BusinessApiUnavailable,
    build_business_api_client_from_cloud,
)
from .raw_file_import_client import (
    ImportCancelled,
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
}


def _pending_identity_slot(
    *,
    org_id: str,
    import_type: str,
    file_path: str,
    import_mode: str = "incremental",
    form_key: str = "",
    column_mapping: dict | None = None,
) -> str:
    """Bind one recoverable preview identity to its exact import input."""

    digest = hashlib.sha256()
    with open(file_path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    binding = "|".join(
        (
            str(org_id),
            str(import_type),
            digest.hexdigest(),
            str(import_mode),
            str(form_key),
        )
    )
    if column_mapping is not None:
        binding += "|" + json.dumps(column_mapping, sort_keys=True, ensure_ascii=True)
    return f"imports.pending_preview.{hashlib.sha256(binding.encode('utf-8')).hexdigest()}"


def _load_pending_identity(db, fallback: dict[str, str], slot: str) -> dict[str, Any]:
    try:
        raw = str(SettingsDAO(db).get(slot, "") or "").strip()
    except Exception:
        raw = fallback.get(slot, "")
    try:
        value = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        value = {}
    return dict(value) if isinstance(value, dict) else {}


def _save_pending_identity(
    db,
    fallback: dict[str, str],
    slot: str,
    value: dict[str, Any],
) -> None:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"))
    fallback[slot] = encoded
    try:
        SettingsDAO(db).set(slot, encoded)
    except Exception:
        pass


def _clear_pending_identity(db, fallback: dict[str, str], slot: str) -> None:
    fallback.pop(slot, None)
    try:
        SettingsDAO(db).set(slot, "")
    except Exception:
        pass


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

    def __init__(
        self,
        worker: RawFileImportWorker,
        *,
        invalidate_caches,
        clear_pending_identity=lambda: None,
        capture=None,
        original_forms=None,
    ) -> None:
        self._worker = worker
        self._invalidate_caches = invalidate_caches
        self._clear_pending_identity = clear_pending_identity
        self._capture = capture
        self._original_forms = original_forms
        self._progress = None
        self._continuation_cancelled = False

    def _continue_forms(self, response):
        if self._original_forms is not None:
            try:
                response["original_form_refresh"] = self._original_forms(
                    response, self._progress, lambda: self._continuation_cancelled)
            except Exception:
                response["original_form_refresh"] = {"status": "pending", "error_code": "original_form_continuation_failed"}
        state = response.get("original_form_refresh", {}).get("status", "not_required")
        if state in {"completed", "not_required"}:
            self._clear_pending_identity()
        return response

    def _finish_capture(self, status="", *, uncertain=False):
        if self._capture is not None:
            try:
                if uncertain:
                    self._capture.stop_heartbeat()
                else:
                    self._capture.close(status)
            except Exception:
                self._capture.stop_heartbeat()

    def preview(self, *, progress=None) -> dict[str, Any]:
        self._progress = progress
        try:
            response = self._worker.preview(progress=progress)
            if (
                str(response.get("status") or "").strip().casefold()
                == "succeeded"
            ):
                if response.get("business_changed") is not False:
                    self._invalidate_caches()
                self._finish_capture()
                response = self._continue_forms(dict(response))
            return response
        except Exception as exc:
            uncertain = bool(getattr(exc, "retryable", False)
                             or getattr(self._worker, "preview_outcome_unknown", False))
            self._finish_capture("cancelled" if isinstance(exc, ImportCancelled) else "failed",
                                 uncertain=uncertain)
            if not isinstance(exc, ImportCancelled) and not uncertain:
                self._clear_pending_identity()
            raise

    def confirm(
        self,
        *,
        ramp_resolutions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        try:
            response = dict(self._worker.confirm(ramp_resolutions=ramp_resolutions))
        except Exception as exc:
            self._finish_capture("cancelled" if isinstance(exc, ImportCancelled) else "failed",
                                 uncertain=bool(getattr(exc, "retryable", False)))
            raise
        if (
            str(response.get("status") or "").strip().casefold()
            == "succeeded"
            or (
                response.get("ok") is True
                and response.get("preview_token") is None
            )
        ):
            response.setdefault("status", "succeeded")
            if response.get("business_changed") is not False:
                self._invalidate_caches()
            self._finish_capture()
            response = self._continue_forms(response)
        return response

    def cancel_preview(self) -> dict[str, Any]:
        response = self._worker.cancel_preview()
        if response.get("status") == "recovery_deferred":
            return response
        self._finish_capture("cancelled")
        self._clear_pending_identity()
        return response

    def request_cancel(self) -> None:
        self._continuation_cancelled = True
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
        self._pending_import_identities: dict[str, str] = {}

    def begin_capture(self, *, source_key, download_root):
        from costflow.paths import downloads_dir

        from .source_refresh import AutomaticSourceCapture

        if self._cloud is None or not self._cloud.session_id():
            raise BusinessApiUnavailable("automatic collection requires an active session")
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        return AutomaticSourceCapture(client, source_key=source_key,
            session_id=str(self._cloud.session_id()), download_root=downloads_dir(download_root)).start()

    def _continue_original_forms(self, response, progress, cancelled=None):
        from .original_form_continuation import continue_original_forms
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        return continue_original_forms(client, self._db, response, progress=progress, cancelled=cancelled)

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
        if response.get("business_changed") is not False:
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
        capture=None,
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
        if capture is not None:
            capture.verify_file(file_path)
            if capture.source_key != clean_source_key or capture.session_id != actor_session_id:
                raise ValueError("collection session or source changed")
        from costflow import __version__

        if clean_source_key == SOURCE_RAMP:
            if not form_key:
                from costflow.integrations.ramp_canonical import detect_ramp_form

                form_key = detect_ramp_form(file_path)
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
        base_revision = (capture.info["base_revision"] if capture is not None
                         else self._source_base_revision(clean_source_key))
        identity_slot = self._identity_slot(
            import_type=import_type,
            file_path=file_path,
            import_mode=normalized_import_mode,
            form_key=normalized_form_key,
        )
        if capture is not None:
            identity_slot += "." + capture.info["run_id"]
        pending = self._load_pending_identity(identity_slot)
        pending_key = str(pending.get("idempotency_key") or "").strip()
        request_revision = int(pending.get("base_revision", base_revision))
        request = RawImportRequest(
            import_type=import_type,
            file_path=str(file_path),
            org_id=self._org_id,
            actor_session_id=actor_session_id,
            idempotency_key=(capture.info["commit_idempotency_key"] if capture is not None
                             else pending_key or f"{import_type}-{uuid.uuid4().hex}"),
            base_revision=request_revision,
            client_version=str(__version__),
            import_mode=normalized_import_mode,
            form_key=normalized_form_key,
            snapshot_mode=normalized_snapshot_mode,
            identity_version=normalized_identity_version,
            capture=capture,
            lark_import_intent="manual_file" if capture is None and clean_source_key in {
                "speed_lark", "payment_lark"} else "",
        )
        operation_timeout = (
            SOURCE_IMPORT_CONFIRM_TIMEOUT_SECONDS
            if clean_source_key == SOURCE_RAMP
            else LARK_SOURCE_IMPORT_TIMEOUT_SECONDS
        )
        raw_client = build_raw_file_import_client_from_cloud(
            self._db,
            self._cloud,
            timeout_seconds=operation_timeout,
            confirm_timeout_seconds=operation_timeout,
        )
        payment_capture_file = clean_source_key == SOURCE_PAYMENT_LARK and str(file_path).lower().endswith(".json")
        if payment_capture_file and capture is not None:
            raise ValueError("payment_capture_file_requires_manual_file_authority")
        use_delta = not payment_capture_file and (capture is not None or clean_source_key != SOURCE_RAMP and (
            not pending_key or pending.get("protocol") == "source.delta.v1"))
        if not pending_key:
            self._save_pending_identity(
                identity_slot,
                {
                    "idempotency_key": request.idempotency_key,
                    "base_revision": request.base_revision,
                    "protocol": "source.delta.v1" if use_delta else "raw_file",
                },
            )
        if use_delta:
            from .source_delta import SourceDeltaWorker

            raw_worker = SourceDeltaWorker(raw_client, request, source_key=clean_source_key,
                                          resume_existing=bool(pending_key))
        elif payment_capture_file:
            raw_worker = RawFileImportWorker(raw_client, request, resume_existing=bool(pending_key),
                                             resume_only=bool(pending_key))
        elif clean_source_key in {"speed_lark", "payment_lark"}:
            raw_worker = RawFileImportWorker(raw_client, request, resume_existing=True, resume_only=True)
        else:
            raw_worker = RawFileImportWorker(raw_client, request, resume_existing=bool(pending_key))
        return BusinessApiSourceImportLifecycle(
            raw_worker,
            invalidate_caches=self._invalidate_caches,
            clear_pending_identity=lambda: self._clear_pending_identity(identity_slot),
            capture=capture,
            original_forms=self._continue_original_forms,
        )

    def _identity_slot(
        self,
        *,
        import_type: str,
        file_path: str,
        import_mode: str,
        form_key: str,
    ) -> str:
        return _pending_identity_slot(
            org_id=self._org_id,
            import_type=import_type,
            file_path=file_path,
            import_mode=import_mode,
            form_key=form_key,
        )

    def _load_pending_identity(self, slot: str) -> dict[str, Any]:
        return _load_pending_identity(
            self._db,
            self._pending_import_identities,
            slot,
        )

    def _save_pending_identity(self, slot: str, value: dict[str, Any]) -> None:
        _save_pending_identity(
            self._db,
            self._pending_import_identities,
            slot,
            value,
        )

    def _clear_pending_identity(self, slot: str) -> None:
        _clear_pending_identity(
            self._db,
            self._pending_import_identities,
            slot,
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
        self._pending_import_identities: dict[str, str] = {}

    def project_directory_review_client(self):
        client = build_business_api_client_from_cloud(self._db, self._cloud)
        if not client.is_available():
            raise BusinessApiUnavailable("business API is unavailable")
        return client

    def begin_project_directory_review(self, *, client, origin_run_id: str, entries: list[dict]):
        return BusinessApiProjectDirectoryReview(
            self._db, client, origin_run_id=origin_run_id, entries=entries,
        )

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
        column_mapping: dict | None = None,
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

        selected_project_ids = ()
        if clean_import_type == "project_budget" and column_mapping is not None:
            from .budget_workbook_reader import validate_budget_selection

            selected = validate_budget_selection(column_mapping)
            with open(file_path, "rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != column_mapping["file_sha256"]:
                    raise ValueError("budget_selection_file_changed")
            selected_project_ids = tuple(row["project_id"] for row in selected)
        base_revision = self._import_base_revision(clean_import_type)
        identity_slot = _pending_identity_slot(
            org_id=self._org_id,
            import_type=clean_import_type,
            file_path=file_path,
            column_mapping=column_mapping,
        )
        pending = _load_pending_identity(
            self._db,
            self._pending_import_identities,
            identity_slot,
        )
        pending_key = str(pending.get("idempotency_key") or "").strip()
        request = RawImportRequest(
            import_type=clean_import_type,
            file_path=str(file_path),
            org_id=self._org_id,
            actor_session_id=actor_session_id,
            idempotency_key=pending_key or f"{clean_import_type}-{uuid.uuid4().hex}",
            base_revision=int(pending.get("base_revision", base_revision)),
            client_version=str(__version__),
            column_mapping=column_mapping,
            project_ids=selected_project_ids,
        )
        if not pending_key:
            _save_pending_identity(
                self._db,
                self._pending_import_identities,
                identity_slot,
                {
                    "idempotency_key": request.idempotency_key,
                    "base_revision": request.base_revision,
                },
            )
        raw_worker = RawFileImportWorker(
            build_raw_file_import_client_from_cloud(self._db, self._cloud),
            request,
            resume_existing=bool(pending_key),
        )
        return BusinessApiSourceImportLifecycle(
            raw_worker,
            invalidate_caches=self._invalidate_caches,
            clear_pending_identity=lambda: _clear_pending_identity(
                self._db,
                self._pending_import_identities,
                identity_slot,
            ),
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


class BusinessApiProjectDirectoryReview:
    """Use the original durable import lifecycle for explicit directory decisions."""

    def __init__(self, db, client, *, origin_run_id: str, entries: list[dict]):
        import threading

        self._db, self._client = db, client
        self._origin = str(origin_run_id)
        self._entries = json.loads(json.dumps(entries))
        binding = json.dumps([self._origin, self._entries, client._actor_session()],
                             sort_keys=True, ensure_ascii=True)
        self._slot = "imports.project_directory_review." + hashlib.sha256(binding.encode()).hexdigest()
        self._fallback = {}
        pending = _load_pending_identity(db, self._fallback, self._slot)
        self._request_id = str(pending.get("request_id") or uuid.uuid4())
        # No preview token or account secret is stored in desktop settings.
        _save_pending_identity(db, self._fallback, self._slot, {"request_id": self._request_id})
        self._cancelled = threading.Event()
        self._preview = {}

    def request_cancel(self) -> None:
        self._cancelled.set()

    def preview(self, *, progress=None) -> dict:
        if self._cancelled.is_set():
            raise ImportCancelled("project review cancelled")
        response = self._client.preview_project_directory_review(
            self._origin, request_id=self._request_id, entries=self._entries)
        self._preview = dict(response)
        if response.get("status") == "succeeded":
            _clear_pending_identity(self._db, self._fallback, self._slot)
        elif (response.get("status") != "awaiting_confirmation"
              or not response.get("run_id") or not response.get("preview_token")
              or type(response.get("base_revision")) is not int):
            raise BusinessApiError("invalid project review preview")
        return response

    def confirm(self, *, ramp_resolutions=None) -> dict:
        if ramp_resolutions:
            raise ValueError("project review does not accept flow resolutions")
        if self._cancelled.is_set():
            return self.cancel_preview()
        response = self._client.confirm_project_directory_review(
            self._preview["run_id"], preview_token=self._preview["preview_token"],
            base_revision=self._preview["base_revision"])
        if response.get("status") != "succeeded":
            raise BusinessApiError("project review result is not confirmed; reopen to check its result")
        _clear_pending_identity(self._db, self._fallback, self._slot)
        return response

    def cancel_preview(self) -> dict:
        if not self._preview or self._preview.get("status") == "succeeded":
            return dict(self._preview or {"status": "cancelled"})
        response = self._client.cancel_project_directory_review(
            self._preview["run_id"], request_id=self._request_id,
            base_revision=self._preview["base_revision"])
        if response.get("status") != "cancelled":
            raise BusinessApiError("project review cancellation is unverified")
        _clear_pending_identity(self._db, self._fallback, self._slot)
        return response

