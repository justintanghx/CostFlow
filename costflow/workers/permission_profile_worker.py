"""Guarded Qt workers for cloud permission-profile administration."""

from __future__ import annotations

import threading
from collections.abc import Callable

from PyQt6.QtCore import QThread, pyqtSignal

from costflow.workers.business_api_read_worker import ReadGenerationGuard

SessionIdentity = tuple[object, ...]
SessionIdentityReader = Callable[[], SessionIdentity]
PermissionReferenceLoader = Callable[[], tuple[list[tuple[str, str]], list[str]]]
PermissionRulesLoader = Callable[[], list[dict]]
PermissionProfileSaver = Callable[[], object]


class _PermissionProfileWorker(QThread):
    """Share cancellation plus generation/session publication guards."""

    failed = pyqtSignal(int, object)
    invalidated = pyqtSignal(int)

    def __init__(
        self,
        *,
        generation: int,
        guard: ReadGenerationGuard,
        expected_session_identity: SessionIdentity,
        current_session_identity: SessionIdentityReader,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._generation = int(generation)
        self._guard = guard
        self._expected_session_identity = tuple(expected_session_identity)
        self._current_session_identity = current_session_identity
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def _generation_is_current(self) -> bool:
        return not self._cancelled.is_set() and self._guard.is_current(self._generation)

    def _session_is_current(self) -> bool:
        try:
            return (
                tuple(self._current_session_identity())
                == self._expected_session_identity
            )
        except Exception:  # noqa: BLE001 - an unreadable identity fails closed
            return False

    def _may_publish(self) -> bool:
        return self._generation_is_current() and self._session_is_current()

    def _report_invalidated(self) -> None:
        if self._generation_is_current() and not self._session_is_current():
            self.invalidated.emit(self._generation)

    def _report_failure(self, exc: Exception) -> None:
        if self._may_publish():
            self.failed.emit(self._generation, exc)
        else:
            self._report_invalidated()


class PermissionProfileLoadWorker(_PermissionProfileWorker):
    """Load cloud reference rows and permission rules off the Qt event loop."""

    loaded = pyqtSignal(int, object)

    def __init__(
        self,
        *,
        generation: int,
        guard: ReadGenerationGuard,
        expected_session_identity: SessionIdentity,
        current_session_identity: SessionIdentityReader,
        load_reference: PermissionReferenceLoader,
        load_rules: PermissionRulesLoader,
        parent=None,
    ) -> None:
        super().__init__(
            generation=generation,
            guard=guard,
            expected_session_identity=expected_session_identity,
            current_session_identity=current_session_identity,
            parent=parent,
        )
        self._load_reference = load_reference
        self._load_rules = load_rules

    def run(self) -> None:
        if not self._may_publish():
            self._report_invalidated()
            return
        try:
            projects, project_types = self._load_reference()
            if not self._may_publish():
                self._report_invalidated()
                return
            rules = self._load_rules()
        except Exception as exc:  # noqa: BLE001 - UI must surface cloud failures
            self._report_failure(exc)
            return
        if not self._may_publish():
            self._report_invalidated()
            return
        self.loaded.emit(
            self._generation,
            {
                "projects": [
                    (str(project_id), str(project_name))
                    for project_id, project_name in projects
                ],
                "project_types": [str(value) for value in project_types],
                "rules": [dict(row) for row in rules],
            },
        )


class PermissionProfileSaveWorker(_PermissionProfileWorker):
    """Replace one cloud permission profile off the Qt event loop."""

    completed = pyqtSignal(int, object)

    def __init__(
        self,
        *,
        generation: int,
        guard: ReadGenerationGuard,
        expected_session_identity: SessionIdentity,
        current_session_identity: SessionIdentityReader,
        save: PermissionProfileSaver,
        parent=None,
    ) -> None:
        super().__init__(
            generation=generation,
            guard=guard,
            expected_session_identity=expected_session_identity,
            current_session_identity=current_session_identity,
            parent=parent,
        )
        self._save = save

    def run(self) -> None:
        if not self._may_publish():
            self._report_invalidated()
            return
        try:
            result = self._save()
        except Exception as exc:  # noqa: BLE001 - UI must surface cloud failures
            self._report_failure(exc)
            return
        if not self._may_publish():
            self._report_invalidated()
            return
        self.completed.emit(self._generation, result)


class AdminPasswordResetWorker(_PermissionProfileWorker):
    """Perform one AAL2 step-up and password reset away from the Qt event loop."""

    completed = pyqtSignal(int, object)

    def __init__(
        self,
        *,
        generation: int,
        guard: ReadGenerationGuard,
        expected_session_identity: SessionIdentity,
        current_session_identity: SessionIdentityReader,
        client,
        user_id: str,
        new_password: str,
        totp_code: str,
        missing_factor_message: str = "No verified authenticator is available.",
        missing_token_message: str = "MFA verification did not return an AAL2 token.",
        parent=None,
    ) -> None:
        super().__init__(
            generation=generation,
            guard=guard,
            expected_session_identity=expected_session_identity,
            current_session_identity=current_session_identity,
            parent=parent,
        )
        self._client = client
        self._user_id = str(user_id or "")
        self._new_password = str(new_password or "")
        self._totp_code = str(totp_code or "")
        self._missing_factor_message = str(missing_factor_message)
        self._missing_token_message = str(missing_token_message)

    def clear_secrets(self) -> None:
        self._new_password = ""
        self._totp_code = ""

    def run(self) -> None:
        new_password = self._new_password
        totp_code = self._totp_code
        access_token = ""
        try:
            if not self._may_publish():
                self._report_invalidated()
                return
            factor_id = str(self._client.mfa_verified_totp_factor_id() or "")
            if not factor_id:
                raise RuntimeError(self._missing_factor_message)
            if not self._may_publish():
                self._report_invalidated()
                return
            tokens = self._client.mfa_verify_totp_code(factor_id, totp_code)
            if isinstance(tokens, dict):
                access_token = str(tokens.get("access_token") or "").strip()
            if not access_token:
                raise RuntimeError(self._missing_token_message)
            if not self._may_publish():
                self._report_invalidated()
                return
            result = self._client.admin_reset_password(
                self._user_id,
                new_password,
                access_token=access_token,
            )
        except Exception as exc:  # noqa: BLE001 - UI must surface reset failures
            self._report_failure(exc)
            return
        finally:
            self.clear_secrets()
            new_password = ""
            totp_code = ""
            access_token = ""
        if not self._may_publish():
            self._report_invalidated()
            return
        self.completed.emit(self._generation, result)
