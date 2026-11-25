"""System-browser Lark login; only a transaction secret and CostFlow receipt reach Qt."""

from __future__ import annotations

import threading
import time
from urllib.parse import parse_qs, urlsplit

from PyQt6.QtCore import pyqtSignal

from costflow.services.business_api_client import build_business_api_client
from costflow.workers.cloud_session import CloudSessionLoginWorker


def revoke_lark_receipt(db, receipt: dict) -> tuple[bool, str]:
    """Confirm remote sign-out or an ended credential; cancellation remains best-effort."""
    try:
        build_business_api_client(
            db,
            lambda: str(receipt["access_token"]),
            actor_session_id_provider=lambda: str(receipt["session_id"]),
        ).auth_logout()
        return True, ""
    except Exception as exc:
        if str(getattr(exc, "code", "")) in {
            "session_revoked",
            "session_unknown",
            "session_expired",
            "invalid_token",
            "token_expired",
            "lark_session_invalid_or_expired",
            "lark_membership_or_permissions_changed",
            "lark_employee_inactive_or_unknown",
            "lark_directory_incomplete",
            "lark_directory_unavailable",
            "lark_proof_rejected",
            "lark_tenant_or_identity_rejected",
        }:
            return True, ""  # Confirmed revocation/expiry already ended this credential.
        # A disabled flag denies access without revoking stored credentials.
        # Cancellation may ignore this result; explicit sign-out must display it.
        return False, str(getattr(exc, "diagnostics_id", ""))


class LarkLoginWorker(CloudSessionLoginWorker):
    browser_requested = pyqtSignal(str)

    def __init__(self, client, parent=None) -> None:
        super().__init__(client, "", "", remember=False, remember_password=False, parent=parent)
        self._receipt = None

    def cancel_attempt(self) -> None:
        super().cancel_attempt()
        receipt, self._receipt = self._receipt, None
        if receipt is not None:
            threading.Thread(
                target=revoke_lark_receipt, args=(self._client.db, receipt), daemon=True
            ).start()

    def run(self) -> None:
        delivered = False
        try:
            if self._cancelled:
                return
            api = build_business_api_client(self._client.db, lambda: "")
            if urlsplit(api._base_url).scheme != "https":
                raise ValueError("Lark sign-in requires an HTTPS CostFlow service")
            started = api.lark_login_start()
            url, poll_secret = (
                str(started.get("authorization_url", "")),
                str(started.get("poll_secret", "")),
            )
            target = urlsplit(url)
            query = parse_qs(target.query)
            if (
                target.scheme != "https"
                or target.netloc != "accounts.larksuite.com"
                or target.path != "/open-apis/authen/v1/authorize"
                or target.fragment
                or not query.get("state")
                or query.get("code_challenge_method") != ["S256"]
                or not poll_secret
                or poll_secret in url
                or set(query)
                - {
                    "client_id",
                    "redirect_uri",
                    "response_type",
                    "state",
                    "code_challenge",
                    "code_challenge_method",
                    "scope",
                }
            ):
                raise ValueError("Lark authorization transaction is invalid")
            self.browser_requested.emit(url)
            deadline = time.monotonic() + min(600, max(0, int(started.get("expires_in", 0))))
            while (
                not self._cancelled
                and not self.isInterruptionRequested()
                and time.monotonic() < deadline
            ):
                result = api.lark_login_poll(poll_secret)
                if result.get("status") == "authenticated":
                    self._receipt = result
                    if self._cancelled or self.isInterruptionRequested():
                        return
                    self._client._require_active_login_attempt(self._attempt_id)
                    if result.get("business_access") is True:
                        ready = self._client.accept_lark_login(result, attempt_id=self._attempt_id)
                        self._prepare_offline_read(ready)
                    else:
                        ready = {"permissions_pending": True, "receipt": result}
                    if self._cancelled or self.isInterruptionRequested():
                        return
                    self.ready.emit(ready)
                    delivered = True  # The matching UI handler takes receipt ownership.
                    return
                if result.get("status") != "waiting":
                    raise ValueError("Lark login response is invalid")
                self.msleep(1000)
            if not self._cancelled:
                raise TimeoutError("Lark login transaction expired")
        except Exception as exc:
            if not self._cancelled:
                self.failed.emit(
                    str(getattr(exc, "code", "lark_login_failed")),
                    str(getattr(exc, "diagnostics_id", "")),
                )
            self._discard_attempt()
        finally:
            if self._receipt is not None and (not delivered or self._cancelled):
                revoke_lark_receipt(self._client.db, self._receipt)
                self._receipt = None
