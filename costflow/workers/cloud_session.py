"""Background login/session registration worker for the cloud gate."""

from __future__ import annotations

import uuid

from PyQt6.QtCore import QThread, pyqtSignal

from costflow.services.error_guard import log_exception


class CloudSessionLoginWorker(QThread):
    """Authenticate and prove an active session without blocking the Qt loop."""

    ready = pyqtSignal(object)
    failed = pyqtSignal(str, str)

    def __init__(
        self,
        client,
        username: str,
        password: str,
        *,
        remember: bool,
        remember_password: bool,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._username = str(username or "")
        self._password = str(password or "")
        self._remember = bool(remember)
        self._remember_password = bool(remember_password)
        self._attempt_id = uuid.uuid4().hex
        self._cancelled = False
        self.login_status = {}
        reserve = getattr(self._client, "reserve_login_attempt", None)
        if callable(reserve):
            reserve(self._attempt_id)

    def cancel_attempt(self) -> None:
        """Cancel only this worker's login ownership in the shared client."""
        # QThread does not retain an interruption request made before start().
        # Keep an explicit latch so a detached not-yet-started worker cannot
        # later emit a misleading failure or touch a newer login attempt.
        self._cancelled = True
        self.requestInterruption()
        self._discard_attempt()

    def _discard_attempt(self) -> None:
        cancel = getattr(self._client, "cancel_login_attempt", None)
        if callable(cancel):
            cancel(self._attempt_id)

    def complete_attempt(self) -> bool:
        """Commit ownership only from the UI thread's finished handler."""
        complete = getattr(self._client, "complete_login_attempt", None)
        if callable(complete):
            return bool(complete(self._attempt_id))
        return True

    def _prepare_offline_read(self, ready):
        from costflow.services.packaged_business_database import unlock_installed_edition

        try:
            unlock_installed_edition(self._client, ready["user_id"], ready["org_id"])
        except Exception as exc:
            # Preserve authenticated online access. The next view can retry
            # enrollment if the edition key service was temporarily unavailable.
            log_exception(exc, context="cloud_session.unlock_business_edition")

    def run(self) -> None:
        if self._cancelled:
            self._password = ""
            self._discard_attempt()
            return
        try:
            result = self._client.login_and_establish_session(
                self._username,
                self._password,
                remember=self._remember,
                remember_password=self._remember_password,
                login_attempt_id=self._attempt_id,
            )
            if self._cancelled or self.isInterruptionRequested():
                self.cancel_attempt()
                return
            ready = dict(result or {})
            if ready.get("active") is not True:
                from costflow.services.cloud import CloudSessionReadyError

                raise CloudSessionReadyError(
                    "server did not confirm an active session",
                    code="session_not_active",
                )
            user_id = str(self._client.current_user_id() or "").strip()
            role = str(self._client.current_role() or "").strip()
            org_id = str(self._client.current_org_id() or "").strip()
            project_ids = tuple(self._client.current_project_ids())
            heartbeat_user_id = str(ready.get("user_id") or "").strip()
            heartbeat_org_id = str(ready.get("org_id") or "").strip()
            heartbeat_project_ids = ready.get("project_ids")
            if (
                not user_id
                or user_id == "local"
                or not role
                or not org_id
                or heartbeat_user_id != user_id
                or not heartbeat_org_id
                or org_id != heartbeat_org_id
                or not isinstance(heartbeat_project_ids, list)
                or set(project_ids)
                != {
                    str(project_id or "").strip()
                    for project_id in heartbeat_project_ids
                    if str(project_id or "").strip()
                }
            ):
                from costflow.services.cloud import CloudSessionReadyError

                raise CloudSessionReadyError(
                    "authentication response omitted authoritative identity",
                    code="identity_incomplete",
                )
            needs_admin_mfa = bool(self._client.current_user_needs_admin_mfa_enrollment())
            ready.update(
                {
                    "user_id": user_id,
                    "role": role,
                    "org_id": org_id,
                    "project_ids": list(project_ids),
                    "needs_admin_mfa_enrollment": needs_admin_mfa,
                }
            )
        except Exception as exc:  # noqa: BLE001 - stable failure identity is marshalled to UI
            self._discard_attempt()
            if self._cancelled or self.isInterruptionRequested():
                return
            code = str(getattr(exc, "code", "") or "login_failed").strip()
            self.login_status = dict(getattr(exc, "login_status", {}) or {})
            diagnostics_id = str(
                getattr(exc, "diagnostics_id", "") or uuid.uuid4().hex
            ).strip()
            log_exception(
                exc,
                context=f"cloud_session.login [diagnostics_id={diagnostics_id}]",
            )
            self.failed.emit(code, diagnostics_id)
            return
        finally:
            self._password = ""
        if self._cancelled or self.isInterruptionRequested():
            self.cancel_attempt()
            return
        self._prepare_offline_read(ready)
        if not self._cancelled and not self.isInterruptionRequested():
            self.ready.emit(ready)
