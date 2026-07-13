"""Background login/session registration worker for the cloud gate."""

from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal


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
        except Exception as exc:  # noqa: BLE001 - exception is marshalled to the UI
            message = str(exc) or type(exc).__name__
            code = str(getattr(exc, "code", "") or "")
            if code:
                message = f"{message} [{code}]"
            diagnostics_id = str(getattr(exc, "diagnostics_id", "") or "")
            self.failed.emit(message, diagnostics_id)
            return
        finally:
            self._password = ""
        self.ready.emit(dict(result or {}))
