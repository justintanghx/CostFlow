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

    def run(self) -> None:
        try:
            result = self._client.login_and_establish_session(
                self._username,
                self._password,
                remember=self._remember,
                remember_password=self._remember_password,
            )
            if self.isInterruptionRequested():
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
            if self.isInterruptionRequested():
                return
            code = str(getattr(exc, "code", "") or "login_failed").strip()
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
        if not self.isInterruptionRequested():
            self.ready.emit(ready)
