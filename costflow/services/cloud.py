"""Supabase cloud sync + auth (item 13).

Tables mirrored to Supabase Postgres:

    cell_state            (record_id, column, value, updated_at, user_id)
    split_rows            (row_id, ..., user_id)
    contracts             (contract_id, ..., user_id)
    budgets               (project_key, cost_code, ..., user_id)

Sync algorithm:

  1. ``push_local_changes`` — for each local ``cell_state`` row with
     ``sync_dirty=1`` (plus a legacy timestamp fallback), upsert to Supabase
     with the current user_id, then clear ``sync_dirty`` for rows that still
     match the pushed value.
  2. ``pull_remote_changes`` — for each cloud row newer than the last seen
     server version, write the cloud value into local SQLite as the displayed
     value. If a local user draft differs, return a conflict so the inbox can
     keep that draft.
  3. Conflicts default to cloud display. A local draft only overwrites cloud
     after the user explicitly chooses that action in the conflict inbox.

Login goes through the business API auth facade, which calls Supabase GoTrue
server-side and returns the caller token plus user policy metadata.
"""

from __future__ import annotations

import logging
import sqlite3
import ssl
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import quote

from costflow.deployment import SERVICE_BASE

from ..db import Database

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Configuration (loaded from settings table)
# ---------------------------------------------------------------------------

CONFIG_KEYS = {
    "url": "cloud.supabase_url",
    "anon_key": "cloud.supabase_anon_key",
    "user_id": "cloud.user_id",
    "user_email": "cloud.user_email",
    "username": "cloud.username",
    "force_password_change": "cloud.force_password_change",
    "remember": "cloud.remember",
    "remember_pw": "cloud.remember_pw",
    "password_enc": "cloud.password_enc",
    "last_online_auth_ts": "cloud.last_online_auth_ts",
    "machine_id": "cloud.machine_id",
    "admin_api": "cloud.admin_api_url",
    "last_push": "cloud.last_push_ts",
    "last_pull": "cloud.last_pull_ts",
}


# Users log in with a short username; GoTrue needs an email, so we map the
# username deterministically to an internal address in this reserved domain.
INTERNAL_EMAIL_DOMAIN = "costflow.local"
PASSWORD_POLICY_VERSION = "phase9a-strong-v1"
OFFLINE_RELOGIN_GRACE_SECONDS = 7 * 24 * 60 * 60
SESSION_REFRESH_MARGIN_SECONDS = 60
COMMON_WEAK_PASSWORDS = {
    "12345678",
    "123456789",
    "1234567890",
    "abc123456",
    "admin123",
    "password",
    "password1",
    "password123",
    "qwerty123",
}


class SecretProtectionError(RuntimeError):
    """The requested credential could not be protected with Windows DPAPI."""


def _protect_secret(text: str) -> str:
    """Encrypt the login password for at-rest storage (记住密码).

    Windows: DPAPI (CryptProtectData) ties the ciphertext to the current OS user
    account — it is useless on another machine/account, and the plaintext never
    hits disk. There is deliberately no reversible fallback.
    """
    if not text:
        return ""
    import base64

    try:
        import ctypes
        from ctypes import wintypes

        class _BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        data = text.encode("utf-8")
        buf = ctypes.create_string_buffer(data, len(data))
        blob_in = _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _BLOB()
        if not ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
        ):
            raise OSError("CryptProtectData failed")
        enc = ctypes.string_at(blob_out.pbData, int(blob_out.cbData))
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)
        return "d:" + base64.b64encode(enc).decode("ascii")
    except Exception as exc:
        raise SecretProtectionError("secure credential storage is unavailable") from exc


def _unprotect_secret(blob: str) -> str:
    """Reverse :func:`_protect_secret`; returns "" on any failure."""
    if not blob or ":" not in blob:
        return ""
    import base64

    scheme, _, payload = blob.partition(":")
    try:
        raw = base64.b64decode(payload)
        if scheme != "d":
            return ""
        import ctypes
        from ctypes import wintypes

        class _BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        buf = ctypes.create_string_buffer(raw, len(raw))
        blob_in = _BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _BLOB()
        if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
        ):
            raise OSError("CryptUnprotectData failed")
        dec = ctypes.string_at(blob_out.pbData, int(blob_out.cbData))
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)
        return dec.decode("utf-8")
    except Exception:
        return ""


def username_to_email(username: str) -> str:
    """Map a login username to its internal GoTrue email (Phase 1 登录).

    ``zhangsan`` → ``zhangsan@costflow.local``. A value that already contains
    ``@`` is treated as a full email and passed through (lower-cased). Returns
    ``""`` for empty input.
    """
    u = (username or "").strip()
    if not u:
        return ""
    if "@" in u:
        return u.lower()
    return f"{u.lower()}@{INTERNAL_EMAIL_DOMAIN}"


def validate_password_policy(username: str, password: str) -> str | None:
    """Return a translation key when the password violates the Phase 9A policy."""
    text = password or ""
    if len(text) < 8:
        return "password.policy.strong"
    classes = 0
    classes += any(ch.islower() for ch in text)
    classes += any(ch.isupper() for ch in text)
    classes += any(ch.isdigit() for ch in text)
    classes += any(not ch.isalnum() for ch in text)
    if classes < 3:
        return "password.policy.strong"
    lowered = text.casefold()
    normalized_username = (username or "").strip().casefold()
    if normalized_username and normalized_username in lowered:
        return "password.policy.username"
    if lowered in COMMON_WEAK_PASSWORDS:
        return "password.policy.weak"
    return None


# Filed public production endpoint.  Desktop production traffic uses the
# platform CA store and mandatory hostname verification; there is no IP or
# self-signed-certificate fallback.
DEFAULT_SUPABASE_URL = SERVICE_BASE
DEFAULT_SUPABASE_ANON_KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJyb2xlIjoiYW5vbiIsImlzcyI6InN1cGFiYXNlIiwiaWF0IjoxNzgxNDI1MDQzLCJleHAiOjIwOTY3ODUwNDN9.EjeVZ8LENNhu1zkxpRx7W4WAyBnRlT9UyNKXhs56KPI"
VERIFY_TLS = True

# Server-side admin helper (admin_service/) — holds the master key, gates privileged
# user-management (create / reset password / role / disable). Shares Kong's TLS port
# via the /admin-api route. The master key never reaches the client; we only send the
# caller's own login token.
DEFAULT_ADMIN_API_URL = SERVICE_BASE + "/admin-api"


def _cloud_tls_ca_pem() -> str | None:
    """Legacy compatibility hook; production no longer embeds a private CA."""
    return None


def _cloud_ssl_context(*, ca_pem: str | None = None) -> ssl.SSLContext:
    """Return a hostname-checking context backed by system or explicit test CA."""
    context = ssl.create_default_context(cadata=ca_pem or None)
    context.check_hostname = True
    return context


def _httpx_verify_value(*, verify_tls: bool = VERIFY_TLS) -> ssl.SSLContext | bool:
    if not verify_tls:
        return False
    return _cloud_ssl_context()


class CloudSessionReadyError(RuntimeError):
    """Authentication succeeded but an active server session was not proven."""

    def __init__(self, message: str, *, code: str, diagnostics_id: str = "", status_code: int = 0) -> None:
        super().__init__(message)
        self.code = str(code or "session_not_active")
        self.diagnostics_id = str(diagnostics_id or "")
        self.status_code = int(status_code)


def is_temporary_session_failure(error: object) -> bool:
    """A failed transport/registration attempt does not revoke a published login."""
    code = str(getattr(error, "code", "") or "")
    status = int(getattr(error, "status_code", 0) or 0)
    return code in {
        "auth_backend_unavailable", "session_backend_unavailable", "session_refresh_unavailable", "lark_unavailable",
    } or status in {408, 425, 429} or status >= 500


def _sdk_refresh_rejection_code(error: object) -> str:
    """Use the Auth API's structured rejection, never exception-message guesses."""
    try:
        from supabase_auth.errors import AuthApiError
    except ImportError:
        try:
            from gotrue.errors import AuthApiError
        except ImportError:
            return ""

    if not isinstance(error, AuthApiError) or error.status not in {400, 401, 403, 422}:
        return ""
    return {
        "refresh_token_not_found": "session_revoked",
        "refresh_token_already_used": "session_revoked",
        "session_not_found": "session_revoked",
        "session_expired": "session_expired",
        "user_banned": "invalid_token",
        "user_not_found": "invalid_token",
    }.get(str(getattr(error, "code", "") or ""), "")


class CloudPasswordChangeError(RuntimeError):
    """Stable, localizable password-change failure from the Business API."""

    def __init__(self, code: str, *, diagnostics_id: str = "") -> None:
        super().__init__(str(code or "password_change_failed"))
        self.code = str(code or "password_change_failed")
        self.diagnostics_id = str(diagnostics_id or "")


@dataclass(frozen=True)
class _AuthContext:
    """Unpublished authentication material used by the session heartbeat."""

    access_token: str
    refresh_token: str
    user_id: str
    email: str
    username: str
    role: str
    org_id: str
    project_ids: tuple[str, ...]
    force_password_change: bool
    password_policy_version: str


# ---------------------------------------------------------------------------
# Conflict representation
# ---------------------------------------------------------------------------


@dataclass
class SyncConflict:
    record_id: int
    column: str
    local_value: str
    local_updated_at: float
    remote_value: str
    remote_updated_at: float


#: 旧库兼容: cell_state 早期没有 server_updated_at, 只能临时比较本机墙钟和服务器墙钟。两 ts 落在此
#: 容差内且值不同 → 无法确信本地真更晚, 记录冲突并采用云端显示。超容差才视为确实旧远端。
_CELL_CLOCK_SKEW_TOLERANCE_S = 120.0


# ---------------------------------------------------------------------------
# Client wrapper
# ---------------------------------------------------------------------------


class CloudClient:
    """Lazy Supabase client wrapper.

    Importing ``supabase`` only when actually needed keeps the optional
    dependency lazy (the app must remain runnable without it).
    """

    def __init__(self, db: Database, *, admin_api_url: str | None = None):
        self.db = db
        self._auth_lock = threading.RLock()
        self._client_lock = threading.RLock()
        # Heartbeat and request callers share one refresh owner. SDK timers are
        # disabled so rotating refresh credentials cannot race this lock.
        self._session_refresh_lock = threading.Lock()
        self._admin_api_url_override = str(admin_api_url or "").strip().rstrip("/")
        self._client = None
        self._user_id: str | None = None
        self._user_email: str | None = None
        self._username: str | None = None
        self._user_force_password_change = False
        self._user_metadata: dict[str, Any] = {}
        self._user_role: str | None = None  # 从登录 JWT app_metadata.role 取(Phase 5 角色传播)
        self._org_id = ""
        self._project_ids: tuple[str, ...] = ()
        self._business_access_token = ""
        self._business_refresh_token = ""
        self._session_ready = False
        self._active_login_attempt_id = ""
        self._configured = False
        self._load_config()

    # ---- config ----
    def _setting(self, key: str) -> str | None:
        from ..db import SettingsDAO

        return SettingsDAO(self.db).get(key)

    def _save_setting(self, key: str, value: str) -> None:
        from ..db import SettingsDAO

        SettingsDAO(self.db).set(key, value)

    def _load_config(self) -> None:
        url = self._setting(CONFIG_KEYS["url"])
        key = self._setting(CONFIG_KEYS["anon_key"])
        if url and key:
            self._configured = True

    def configure(self, url: str, anon_key: str) -> None:
        self._save_setting(CONFIG_KEYS["url"], url)
        self._save_setting(CONFIG_KEYS["anon_key"], anon_key)
        self._configured = True
        self._discard_supabase_client()

    def ensure_default_config(self) -> bool:
        """Auto-configure from the embedded server URL + anon key (Phase 1 登录).

        Lets the app connect to our server without ever showing the user server
        settings. When both embedded values are present and nothing is configured
        yet, persist them. Empty defaults leave the client unconfigured and the
        cloud-authoritative login gate fails closed.
        """
        if not (DEFAULT_SUPABASE_URL and DEFAULT_SUPABASE_ANON_KEY):
            return self._configured
        cur_url = self._setting(CONFIG_KEYS["url"])
        cur_key = self._setting(CONFIG_KEYS["anon_key"])
        if cur_url != DEFAULT_SUPABASE_URL or cur_key != DEFAULT_SUPABASE_ANON_KEY:
            # Persist / upgrade to the current embedded endpoint (e.g. http→https).
            try:
                self.configure(DEFAULT_SUPABASE_URL, DEFAULT_SUPABASE_ANON_KEY)
            except Exception as e:
                print(f"default cloud config warning: {e}")
        else:
            self._configured = True
        try:
            from costflow.services.business_api_client import (
                DEFAULT_BUSINESS_API_URL,
                SETTING_BUSINESS_API_URL,
            )
            from costflow.services.business_api_read_models import (
                SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK,
                SETTING_BUSINESS_API_READ_MODELS,
            )
            from costflow.services.cloud_ai import DEFAULT_GATEWAY_URL, SETTING_GATEWAY_URL

            self._save_setting(SETTING_BUSINESS_API_URL, DEFAULT_BUSINESS_API_URL)
            self._save_setting(SETTING_BUSINESS_API_READ_MODELS, "1")
            self._save_setting(SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK, "0")
            self._save_setting(SETTING_GATEWAY_URL, DEFAULT_GATEWAY_URL)
        except Exception as e:
            print(f"default business api authority config warning: {e}")
        return self._configured

    @property
    def is_configured(self) -> bool:
        return self._configured

    @property
    def is_logged_in(self) -> bool:
        with self._auth_lock:
            return bool(self._session_ready and self._user_id and self._business_access_token)

    @property
    def is_session_ready(self) -> bool:
        """Whether this launch has an explicitly active server session."""
        with self._auth_lock:
            return bool(self._session_ready and self._user_id and self._business_access_token)

    def _ensure_client(self):
        with self._client_lock:
            if self._client:
                return self._client
            if not self._configured:
                raise RuntimeError("尚未配置 Supabase URL / Anon Key")
            from supabase import create_client
            from supabase.lib.client_options import SyncClientOptions

            url = self._setting(CONFIG_KEYS["url"])
            key = self._setting(CONFIG_KEYS["anon_key"])
            options = SyncClientOptions(auto_refresh_token=False)
            if str(url or "").lower().startswith("https"):
                try:
                    import httpx
                    options = SyncClientOptions(
                        auto_refresh_token=False,
                        httpx_client=httpx.Client(verify=_httpx_verify_value(), trust_env=False)
                    )
                except Exception as e:
                    print(f"cloud TLS option warning: {e}")
            self._client = create_client(url, key, options)
            return self._client

    def _discard_supabase_client(self) -> None:
        """Drop a transport-poisoned SDK client without clearing auth state."""

        with self._client_lock:
            client = self._client
            self._client = None
        if client is None:
            return
        closed: set[int] = set()
        for candidate in (
            getattr(getattr(client, "auth", None), "_http_client", None),
            getattr(client, "_http_client", None),
        ):
            if candidate is None or id(candidate) in closed:
                continue
            closed.add(id(candidate))
            close = getattr(candidate, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    @staticmethod
    def _is_retryable_transport_error(exc: BaseException) -> bool:
        retryable_names = {
            "ConnectError",
            "ConnectTimeout",
            "NetworkError",
            "PoolTimeout",
            "ReadError",
            "ReadTimeout",
            "RemoteProtocolError",
            "TimeoutException",
            "WriteError",
            "WriteTimeout",
        }
        current: BaseException | None = exc
        seen: set[int] = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            module = type(current).__module__
            if module.startswith(("httpx", "httpcore")) and type(current).__name__ in retryable_names:
                return True
            current = current.__cause__ or current.__context__
        return False

    def _rebuild_supabase_session_client(
        self,
        access_token: str,
        refresh_token: str,
    ):
        self._discard_supabase_client()
        client = self._ensure_client()
        client.auth.set_session(access_token, refresh_token)
        return client

    # ---- auth ----
    def _business_auth_context_from_payload(
        self,
        payload: dict[str, Any],
        *,
        username: str,
    ) -> _AuthContext | None:
        access_token = str(payload.get("access_token") or "").strip()
        user_id = str(payload.get("user_id") or "").strip()
        role = str(payload.get("role") or "").strip()
        org_id = str(payload.get("org_id") or "").strip()
        raw_project_ids = payload.get("project_ids")
        if (
            not access_token
            or not user_id
            or user_id == "local"
            or not role
            or not org_id
            or not isinstance(raw_project_ids, list)
        ):
            return None
        project_ids = tuple(
            dict.fromkeys(
                str(project_id or "").strip()
                for project_id in raw_project_ids
                if str(project_id or "").strip()
            )
        )
        context = _AuthContext(
            access_token=access_token,
            refresh_token=str(payload.get("refresh_token") or ""),
            user_id=user_id,
            email=str(payload.get("email") or username_to_email(username) or username or ""),
            username=(username or "").strip(),
            role=role,
            org_id=org_id,
            project_ids=project_ids,
            force_password_change=bool(payload.get("force_password_change")),
            password_policy_version=str(payload.get("password_policy_version") or ""),
        )
        return context

    def _establish_supabase_auth_context(
        self,
        context: _AuthContext,
        *,
        attempt_id: str,
    ) -> _AuthContext:
        """Hydrate and verify the SDK session before publishing login success.

        Business, Admin and MFA operations must use one authenticated token pair.
        Treating SDK hydration as optional lets the Business heartbeat succeed while
        direct MFA calls have no session, which closes the login window before the
        user can enter the application.
        """
        if not context.refresh_token or context.access_token.count(".") != 2:
            raise CloudSessionReadyError(
                "authentication session material was incomplete",
                code="session_backend_unavailable",
        )
        try:
            self._require_active_login_attempt(attempt_id)
            sdk_client = self._ensure_client()
            # A newer attempt may replace the shared SDK client while the old
            # attempt is obtaining it.  Recheck before mutating the captured
            # client.  If supersession happens after this check, the newer
            # reservation discards the captured client, so old tokens still
            # cannot be written into the newer attempt's client.
            self._require_active_login_attempt(attempt_id)
            auth = sdk_client.auth
            auth.set_session(
                context.access_token,
                context.refresh_token,
            )
            session_response = auth.get_session()
            if hasattr(session_response, "session"):
                session = getattr(session_response, "session", None)
            else:
                session = session_response
            access_token = str(getattr(session, "access_token", "") or "").strip()
            refresh_token = str(getattr(session, "refresh_token", "") or "").strip()
            session_user = getattr(session, "user", None)
            session_user_id = str(getattr(session_user, "id", "") or "").strip()
            if not session_user_id:
                session_user_id = self._jwt_subject(access_token)
            if (
                session is None
                or not access_token
                or not refresh_token
                or session_user_id != context.user_id
            ):
                raise ValueError("SDK authentication session did not match the login identity")
            self._require_active_login_attempt(attempt_id)
        except CloudSessionReadyError:
            raise
        except Exception as exc:
            raise CloudSessionReadyError(
                "authentication session initialization failed",
                code="session_backend_unavailable",
            ) from exc
        return replace(
            context,
            access_token=access_token,
            refresh_token=refresh_token,
        )

    def reserve_login_attempt(self, attempt_id: str) -> None:
        """Make one login attempt the sole owner of this process' auth state."""
        clean_attempt_id = str(attempt_id or "").strip()
        if not clean_attempt_id:
            raise ValueError("login attempt ID is required")
        with self._auth_lock:
            self.clear_live_session(revoke_remote=False)
            self._active_login_attempt_id = clean_attempt_id

    def _require_active_login_attempt(self, attempt_id: str) -> None:
        with self._auth_lock:
            is_active = self._active_login_attempt_id == attempt_id
        if not is_active:
            raise CloudSessionReadyError(
                "login attempt was cancelled or superseded",
                code="login_cancelled",
            )

    def _discard_login_attempt(self, attempt_id: str) -> bool:
        """Clear local auth only when the exact originating attempt still owns it."""
        with self._auth_lock:
            if self._active_login_attempt_id != attempt_id:
                return False
            self.clear_live_session(revoke_remote=False)
            return True

    def cancel_login_attempt(self, attempt_id: str) -> bool:
        """Cancel one UI login attempt without touching a newer attempt or other device."""
        return self._discard_login_attempt(str(attempt_id or "").strip())

    def complete_login_attempt(self, attempt_id: str) -> bool:
        """Release attempt ownership after the worker has finished post-login checks."""
        with self._auth_lock:
            if self._active_login_attempt_id != str(attempt_id or "").strip():
                return False
            self._active_login_attempt_id = ""
            return True

    def _publish_business_auth_context(
        self,
        context: _AuthContext,
        *,
        attempt_id: str,
    ) -> None:
        """Atomically expose a session only after heartbeat/scope verification."""
        with self._auth_lock:
            if self._active_login_attempt_id != attempt_id:
                raise CloudSessionReadyError(
                    "login attempt was cancelled or superseded",
                    code="login_cancelled",
                )
            self._business_access_token = context.access_token
            self._business_refresh_token = context.refresh_token
            self._user_id = context.user_id
            self._user_email = context.email
            self._username = context.username
            self._user_role = context.role
            self._org_id = context.org_id
            self._project_ids = context.project_ids
            self._user_force_password_change = context.force_password_change
            self._user_metadata = {
                "force_password_change": context.force_password_change,
                "password_policy_version": context.password_policy_version,
            }
            self._session_ready = True

    def _persist_and_publish_login_attempt(
        self,
        context: _AuthContext,
        *,
        attempt_id: str,
        remember: bool,
        remember_password: bool,
        password: str,
    ) -> None:
        """Atomically bind remembered settings and live identity to one attempt."""
        with self._auth_lock:
            if self._active_login_attempt_id != attempt_id:
                raise CloudSessionReadyError(
                    "login attempt was cancelled or superseded",
                    code="login_cancelled",
                )
            self._persist_business_auth_settings(
                context,
                remember=remember,
                remember_password=remember_password,
                password=password,
            )
            self._publish_business_auth_context(context, attempt_id=attempt_id)

    @staticmethod
    def _jwt_subject(access_token: str) -> str:
        """Return the unverified JWT subject for same-session correlation only.

        Server endpoints still perform signature and claim verification.  This
        local value is used solely to prevent adopting a refreshed SDK session
        belonging to a different user.
        """
        import base64
        import json

        try:
            payload = str(access_token or "").split(".", 2)[1]
            payload += "=" * (-len(payload) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
            return str(claims.get("sub") or "").strip()
        except Exception:
            return ""

    @staticmethod
    def _jwt_expires_at(access_token: str) -> int | None:
        """Read the unverified expiry only to decide when to request a refresh."""
        import base64
        import json

        try:
            payload = str(access_token or "").split(".", 2)[1]
            payload += "=" * (-len(payload) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
            expires_at = claims.get("exp")
            if isinstance(expires_at, bool):
                return None
            return int(expires_at)
        except (IndexError, TypeError, ValueError, json.JSONDecodeError):
            return None

    @classmethod
    def _session_needs_refresh(cls, session: object, access_token: str) -> bool:
        expires_at = getattr(session, "expires_at", None)
        if isinstance(expires_at, bool):
            expires_at = None
        try:
            expiry = int(expires_at) if expires_at is not None else None
        except (TypeError, ValueError):
            expiry = None
        if expiry is None:
            expiry = cls._jwt_expires_at(access_token)
        return bool(
            expiry is not None
            and expiry <= int(time.time()) + SESSION_REFRESH_MARGIN_SECONDS
        )

    def _synchronize_supabase_session(self, *, rejected_access_token: str = "") -> None:
        """Renew/adopt SDK access and refresh tokens under one desktop lock.

        The Business API publishes a session only after authoritative heartbeat
        and scope checks. Heartbeats and authenticated requests drive the SDK's
        refresh flow here, rather than racing its independent timer. Published
        Business/Admin credentials always adopt the same rotated token pair.
        """
        with self._auth_lock:
            if (
                not self._session_ready
                or not self._user_id
                or not self._business_refresh_token
                or self._business_access_token.count(".") != 2
            ):
                return
            expected_user_id = str(self._user_id)

        with self._session_refresh_lock:
            with self._auth_lock:
                if not self._session_ready or str(self._user_id or "") != expected_user_id:
                    return
                published_access_token = str(self._business_access_token)
                published_refresh_token = str(self._business_refresh_token)
                if rejected_access_token and published_access_token != rejected_access_token:
                    return  # Another request already renewed this token.
            try:
                # get_session() is local when the JWT is current and performs
                # the SDK's supported refresh flow when it is near expiry.
                session = self._ensure_client().auth.get_session()
            except Exception as exc:
                session_error: Exception | None = exc
                if self._is_retryable_transport_error(exc):
                    try:
                        rebuilt = self._rebuild_supabase_session_client(
                            published_access_token,
                            published_refresh_token,
                        )
                        session = rebuilt.auth.get_session()
                    except Exception as retry_exc:
                        session_error = retry_exc
                    else:
                        session_error = None
                        log.info("cloud session transport recovered with a fresh SDK client")
                if session_error is None:
                    pass
                elif not _sdk_refresh_rejection_code(session_error) and not self._session_needs_refresh(object(), published_access_token):
                    log.warning(
                        "cloud session token synchronization failed: %s",
                        type(session_error).__name__,
                    )
                    return
                else:
                    self._raise_session_refresh_failure(
                        session_error, expected_user_id, published_access_token, published_refresh_token,
                    )
                    return  # An error from a superseded login cannot revoke the current one.
            if session is None:
                if not self._session_needs_refresh(object(), published_access_token):
                    return
                session_refresh_token = published_refresh_token
            else:
                session = getattr(session, "session", None) or session
                session_refresh_token = str(
                    getattr(session, "refresh_token", "") or published_refresh_token
                ).strip()
            session_access_token = str(
                getattr(session, "access_token", "") if session is not None else ""
            ).strip()
            if not session_access_token:
                session_access_token = published_access_token
            if (self._session_needs_refresh(session or object(), session_access_token)
                    or (rejected_access_token and session_access_token == rejected_access_token)):
                try:
                    refreshed = self._ensure_client().auth.refresh_session(
                        session_refresh_token
                    )
                except Exception as exc:
                    self._raise_session_refresh_failure(
                        exc, expected_user_id, published_access_token, published_refresh_token,
                    )
                    return
                session = getattr(refreshed, "session", None) or refreshed
            access_token = str(getattr(session, "access_token", "") or "").strip()
            refresh_token = str(getattr(session, "refresh_token", "") or "").strip()
            session_user = getattr(session, "user", None)
            refreshed_user_id = str(getattr(session_user, "id", "") or "").strip()
            if not refreshed_user_id:
                refreshed_user_id = self._jwt_subject(access_token)
            if not access_token or not refresh_token:
                return
            if refreshed_user_id != expected_user_id:
                raise CloudSessionReadyError(
                    "refreshed authentication identity does not match the active session",
                    code="session_refresh_identity_mismatch",
                )
            with self._auth_lock:
                if (not self._session_ready or str(self._user_id or "") != expected_user_id
                        or self._business_access_token != published_access_token
                        or self._business_refresh_token != published_refresh_token):
                    return
                self._business_access_token = access_token
                self._business_refresh_token = refresh_token

    def refresh_access_token(self, rejected_access_token: str) -> str:
        """Renew a server-rejected JWT once, sharing the existing rotation lock.

        Local clock/SDK expiry estimates cannot overrule a server rejection.
        A different login must never inherit the rejected request's authority.
        """
        expected_user_id = self._jwt_subject(rejected_access_token)
        with self._auth_lock:
            if not self._session_ready or not self._business_refresh_token:
                return ""
            if not expected_user_id or self._user_id != expected_user_id:
                raise CloudSessionReadyError(
                    "request authentication was superseded",
                    code="session_refresh_unavailable",
                )
        self._synchronize_supabase_session(rejected_access_token=rejected_access_token)
        with self._auth_lock:
            token = str(self._business_access_token or "")
            if (not self._session_ready or self._user_id != expected_user_id
                    or not token or token == rejected_access_token):
                raise CloudSessionReadyError(
                    "access token renewal did not produce current credentials",
                    code="session_refresh_unavailable",
                )
            return token

    def _raise_session_refresh_failure(self, error, expected_user_id, expected_access, expected_refresh):
        with self._auth_lock:
            if (not self._session_ready or self._user_id != expected_user_id
                    or self._business_access_token != expected_access
                    or self._business_refresh_token != expected_refresh):
                return
        code = _sdk_refresh_rejection_code(error)
        raise CloudSessionReadyError(
            "cloud session refresh was rejected" if code else "cloud session refresh is temporarily unavailable",
            code=code or "session_refresh_unavailable",
            status_code=int(getattr(error, "status", 0) or 0),
        ) from error

    def _current_auth_context(self, *, synchronize: bool = True) -> _AuthContext | None:
        if synchronize:
            self._synchronize_supabase_session()
        with self._auth_lock:
            if not self._business_access_token or not self._user_id:
                return None
            return _AuthContext(
                access_token=self._business_access_token,
                refresh_token=self._business_refresh_token,
                user_id=str(self._user_id),
                email=str(self._user_email or ""),
                username=str(self._username or ""),
                role=str(self._user_role or ""),
                org_id=self._org_id,
                project_ids=self._project_ids,
                force_password_change=self._user_force_password_change,
                password_policy_version=str(
                    self._user_metadata.get("password_policy_version") or ""
                ),
            )

    def _persist_business_auth_settings(
        self,
        context: _AuthContext,
        *,
        remember: bool,
        remember_password: bool,
        password: str,
    ) -> None:
        """Commit remembered identity only after the online login contract succeeds."""
        protected_password = _protect_secret(password) if remember_password else ""
        settings = [
            (CONFIG_KEYS["user_id"], context.user_id),
            (CONFIG_KEYS["user_email"], context.email),
            (
                CONFIG_KEYS["force_password_change"],
                "1" if context.force_password_change else "0",
            ),
            (CONFIG_KEYS["last_online_auth_ts"], str(time.time())),
            (CONFIG_KEYS["username"], context.username),
            (
                CONFIG_KEYS["remember"],
                "1" if (remember or remember_password) else "0",
            ),
            (CONFIG_KEYS["password_enc"], protected_password if remember_password else ""),
            (CONFIG_KEYS["remember_pw"], "1" if remember_password else "0"),
        ]
        guarded_snapshot = None
        if self.db.cloud_authority_guard_active:
            guarded_snapshot = [
                (key, self.db.cloud_authority_setting_value(key)) for key, _value in settings
            ]
        # SettingsDAO.set uses the shared connection in autocommit mode.  Keep
        # this logically single credential record in one explicit transaction
        # so a late disk/write failure cannot retain only part of the identity.
        try:
            with self.db.transaction():
                for key, value in settings:
                    self._save_setting(key, value)
        except Exception:
            # Temporary trigger callbacks update the guarded in-memory cache as
            # rows are attempted. SQLite rolls back the table; restore the exact
            # pre-transaction cache values as the matching in-process rollback.
            if guarded_snapshot is not None:
                for key, value in guarded_snapshot:
                    self.db._cloud_authority_update_setting_cache(key, value)
            raise

    def _business_api_auth_login(self, username: str, password: str) -> dict[str, Any]:
        from .business_api_client import build_business_api_client

        client = build_business_api_client(self.db, lambda: "")
        payload = client.auth_login(username, password)
        self._costflow_verified_business_api_url = client._base_url
        return payload

    def _validate_session_scope(
        self,
        heartbeat: dict[str, Any],
        *,
        auth_context: _AuthContext,
    ) -> None:
        heartbeat_user_id = str(heartbeat.get("user_id") or "").strip()
        heartbeat_org_id = str(heartbeat.get("org_id") or "").strip()
        heartbeat_project_ids = heartbeat.get("project_ids")
        if (
            not heartbeat_user_id
            or heartbeat_user_id != auth_context.user_id
            or not heartbeat_org_id
            or heartbeat_org_id != auth_context.org_id
            or not isinstance(heartbeat_project_ids, list)
            or {
                str(project_id or "").strip()
                for project_id in heartbeat_project_ids
                if str(project_id or "").strip()
            }
            != set(auth_context.project_ids)
        ):
            raise CloudSessionReadyError(
                "server session scope did not match the authenticated identity",
                code="session_scope_mismatch",
                diagnostics_id=str(heartbeat.get("diagnostics_id") or ""),
            )

    def login(self, email: str, password: str) -> bool:
        """Compatibility wrapper that still enforces the active-session barrier."""
        self.login_and_establish_session(email, password)
        return True

    def login_with_username(
        self,
        username: str,
        password: str,
        *,
        remember: bool = True,
        remember_password: bool = False,
    ) -> bool:
        """Log in and publish success only after the active-session heartbeat."""
        username = (username or "").strip()
        if not username or not password:
            return False
        self.login_and_establish_session(
            username,
            password,
            remember=remember,
            remember_password=remember_password,
        )
        return True

    def login_and_establish_session(
        self,
        username: str,
        password: str,
        *,
        remember: bool = True,
        remember_password: bool = False,
        login_attempt_id: str | None = None,
    ) -> dict[str, Any]:
        """Authenticate, register this launch, then publish the login as ready.

        The auth payload is held in memory until ``/sessions/heartbeat`` returns
        an explicit ``active=true``.  Therefore startup reads cannot obtain a
        completed login before the server-side session row exists.
        """
        clean_username = str(username or "").strip()
        if not clean_username or not password:
            raise CloudSessionReadyError(
                "username and password are required",
                code="credentials_required",
            )
        worker_owned_attempt = bool(str(login_attempt_id or "").strip())
        attempt_id = str(login_attempt_id or uuid.uuid4().hex).strip()
        if worker_owned_attempt:
            self._require_active_login_attempt(attempt_id)
        else:
            self.reserve_login_attempt(attempt_id)
        try:
            payload = self._business_api_auth_login(clean_username, password)
        except Exception:
            self._discard_login_attempt(attempt_id)
            raise
        self._require_active_login_attempt(attempt_id)
        auth_context = self._business_auth_context_from_payload(
            payload, username=clean_username
        )
        if auth_context is None:
            self._discard_login_attempt(attempt_id)
            raise CloudSessionReadyError(
                "authentication response was incomplete",
                code="authentication_failed",
            )
        try:
            auth_context = self._establish_supabase_auth_context(
                auth_context,
                attempt_id=attempt_id,
            )
        except Exception:
            self._discard_login_attempt(attempt_id)
            raise
        self._require_active_login_attempt(attempt_id)
        try:
            heartbeat = self.session_heartbeat(auth_context=auth_context)
        except CloudSessionReadyError:
            self._discard_login_attempt(attempt_id)
            raise
        except Exception as exc:
            diagnostics_id = str(getattr(exc, "diagnostics_id", "") or "")
            self._discard_login_attempt(attempt_id)
            raise CloudSessionReadyError(
                "active session registration failed",
                code=str(getattr(exc, "code", "session_registration_failed") or ""),
                diagnostics_id=diagnostics_id,
            ) from exc
        self._require_active_login_attempt(attempt_id)
        if heartbeat.get("active") is not True:
            diagnostics_id = str(heartbeat.get("diagnostics_id") or "")
            self._discard_login_attempt(attempt_id)
            raise CloudSessionReadyError(
                "server did not confirm an active session",
                code="session_not_active",
                diagnostics_id=diagnostics_id,
            )
        try:
            self._validate_session_scope(heartbeat, auth_context=auth_context)
        except CloudSessionReadyError:
            self._discard_login_attempt(attempt_id)
            raise
        try:
            self._persist_and_publish_login_attempt(
                auth_context,
                attempt_id=attempt_id,
                remember=remember,
                remember_password=remember_password,
                password=password,
            )
        except CloudSessionReadyError:
            self._discard_login_attempt(attempt_id)
            raise
        except SecretProtectionError as exc:
            self._discard_login_attempt(attempt_id)
            raise CloudSessionReadyError(
                "secure credential persistence failed",
                code="credential_protection_failed",
            ) from exc
        except Exception as exc:
            self._discard_login_attempt(attempt_id)
            raise CloudSessionReadyError(
                "remembered identity persistence failed",
                code="identity_persistence_failed",
            ) from exc
        if not worker_owned_attempt:
            self.complete_login_attempt(attempt_id)
        return dict(heartbeat)

    def ensure_active_session(self, *, force: bool = False) -> dict[str, Any]:
        """Return or re-register the active launch session.

        ``force=True`` is reserved for the single exact ``session_unknown``
        recovery performed by :mod:`costflow.services.cloud_runtime`.
        """
        if self._business_access_token.startswith("cf_lark_"):
            return self.session_heartbeat()
        if self.is_session_ready and not force:
            return {
                "active": True,
                "session_id": self.session_id(),
                "user_id": self.current_user_id(),
                "org_id": self.current_org_id(),
                "project_ids": list(self.current_project_ids()),
            }
        auth_context = self._current_auth_context()
        if auth_context is None:
            raise CloudSessionReadyError(
                "authentication is required before session registration",
                code="session_not_ready",
            )
        try:
            heartbeat = self.session_heartbeat(auth_context=auth_context)
        except CloudSessionReadyError as exc:
            if not is_temporary_session_failure(exc):
                with self._auth_lock:
                    self._session_ready = False
            raise
        if heartbeat.get("active") is not True:
            with self._auth_lock:
                self._session_ready = False
            raise CloudSessionReadyError(
                "server did not confirm an active session",
                code="session_not_active",
                diagnostics_id=str(heartbeat.get("diagnostics_id") or ""),
            )
        try:
            self._validate_session_scope(heartbeat, auth_context=auth_context)
        except CloudSessionReadyError:
            self.clear_live_session(revoke_remote=False)
            raise
        with self._auth_lock:
            self._session_ready = True
        return dict(heartbeat)

    def logout(self) -> None:
        from .packaged_business_database import OFFLINE_READER_SETTING

        self._save_setting(OFFLINE_READER_SETTING, "")
        if self._business_access_token:
            try:
                from .business_api_client import build_business_api_client

                build_business_api_client(
                    self.db,
                    lambda: self._business_access_token,
                    actor_session_id_provider=self.session_id,
                    base_url=(
                        str(
                            getattr(
                                self,
                                "_costflow_verified_business_api_url",
                                "",
                            )
                            or ""
                        ).strip()
                        or None
                    ),
                ).auth_logout()
            except Exception:
                pass
        if self._client:
            try:
                self._client.auth.sign_out()
            except Exception:
                pass
        with self._auth_lock:
            self._business_access_token = ""
            self._business_refresh_token = ""
            self._session_ready = False
            self._active_login_attempt_id = ""
            self._user_id = None
            self._user_email = None
            self._username = None
            self._user_role = None
            self._org_id = ""
            self._project_ids = ()
            self._user_force_password_change = False
            self._user_metadata = {}
        self._save_setting(CONFIG_KEYS["remember"], "0")
        self._save_setting(CONFIG_KEYS["remember_pw"], "0")
        self._save_setting(CONFIG_KEYS["password_enc"], "")
        self._save_setting(CONFIG_KEYS["force_password_change"], "0")

    def clear_live_session(self, *, revoke_remote: bool = False) -> None:
        """Drop live auth state immediately, optionally revoking it remotely.

        Local identity and scope are cleared before any network operation so a
        lost server session can make the desktop fail closed without waiting
        for a remote sign-out timeout.  Automatic startup/session-loss paths
        must never revoke refresh tokens on the user's other devices.  Explicit
        user logout uses :meth:`logout`; callers that intentionally revoke the
        Supabase session must opt in here.
        """
        with self._auth_lock:
            self._business_access_token = ""
            self._business_refresh_token = ""
            self._session_ready = False
            self._active_login_attempt_id = ""
            self._user_id = None
            self._user_email = None
            self._username = None
            self._user_role = None
            self._org_id = ""
            self._project_ids = ()
            self._user_force_password_change = False
            self._user_metadata = {}
        if revoke_remote and self._client:
            try:
                self._client.auth.sign_out()
            except Exception:
                pass
        self._discard_supabase_client()

    def restore_user_from_settings(self) -> str | None:
        """Return remembered prefill identity without publishing a live login.

        The active user/token/scope fields remain empty until authentication and
        ``/sessions/heartbeat`` have both completed successfully.
        """
        return self._setting(CONFIG_KEYS["user_id"])

    def remembered_password(self) -> str | None:
        """Decrypted stored password for pre-fill, or ``None`` (记住密码).

        Only returns a value when the user opted into 记住密码 on a prior login.
        Decryption failures (e.g. the settings copied to another machine) yield
        ``None`` so the user simply types the password again.
        """
        if self._setting(CONFIG_KEYS["remember_pw"]) != "1":
            return None
        encrypted = self._setting(CONFIG_KEYS["password_enc"]) or ""
        if not encrypted.startswith("d:"):
            self._save_setting(CONFIG_KEYS["password_enc"], "")
            self._save_setting(CONFIG_KEYS["remember_pw"], "0")
            return None
        pw = _unprotect_secret(encrypted)
        if not pw:
            self._save_setting(CONFIG_KEYS["password_enc"], "")
            self._save_setting(CONFIG_KEYS["remember_pw"], "0")
        return pw or None

    def current_username(self) -> str:
        """Login username of the current user (empty when unknown/logged out)."""
        with self._auth_lock:
            return str(self._username or "") if self._session_ready else ""

    def current_user_id(self) -> str:
        """User id of the logged-in user (empty string when logged out)."""
        with self._auth_lock:
            return str(self._user_id or "") if self._session_ready else ""

    def current_role(self) -> str:
        """Role from the login JWT (``app_metadata.role``), e.g. ``super_admin`` / ``special_editor``
        / ``guest``. Empty when logged out / offline / no role assigned (Phase 5 角色传播)。"""
        with self._auth_lock:
            return str(self._user_role or "") if self._session_ready else ""

    def current_org_id(self) -> str:
        """Server-authoritative organization id for the active login."""
        with self._auth_lock:
            return str(self._org_id or "") if self._session_ready else ""

    def current_project_ids(self) -> tuple[str, ...]:
        """Authorized project ids returned by the active server login."""
        with self._auth_lock:
            return tuple(self._project_ids or ()) if self._session_ready else ()

    def current_user_requires_password_change(self) -> bool:
        with self._auth_lock:
            return bool(self._session_ready and self._user_force_password_change)

    def current_user_is_admin(self) -> bool:
        return self.current_role() in {"super_admin", "admin"}

    def remembered_user_requires_password_change(self) -> bool:
        remembered = self.remembered_user() or {}
        return bool(remembered.get("force_password_change"))

    def last_online_auth_ts(self) -> float:
        try:
            return float(self._setting(CONFIG_KEYS["last_online_auth_ts"]) or 0.0)
        except Exception:
            return 0.0

    def offline_relogin_expired(self, *, now: float | None = None) -> bool:
        last = self.last_online_auth_ts()
        if last <= 0:
            return True
        current = float(time.time() if now is None else now)
        return (current - last) >= OFFLINE_RELOGIN_GRACE_SECONDS

    def offline_relogin_readonly_reason(self, *, now: float | None = None) -> str:
        if not self.offline_relogin_expired(now=now):
            return ""
        return "已超过 7 天未在线重新登录，本次离线进入仅允许只读。请联网登录一次后继续编辑。"

    def _password_change_error(self, error: object) -> CloudPasswordChangeError:
        code = str(getattr(error, "code", "") or "password_change_failed")
        diagnostics_id = str(getattr(error, "diagnostics_id", "") or "")
        if code in {
            "password_change_security_pending",
            "password_change_outcome_unknown",
            "password_changed_security_pending",
        }:
            self._user_force_password_change = True
            self._user_metadata = {
                **dict(self._user_metadata or {}),
                "force_password_change": True,
            }
            self._save_setting(CONFIG_KEYS["force_password_change"], "1")
        if code in {
            "password_change_outcome_unknown",
            "password_changed_security_pending",
        }:
            # The old remembered password is unsafe once the authority may have
            # committed the write.  Keep the live restricted session so the
            # user can retry/finalize without being stranded at LoginWindow.
            self._save_setting(CONFIG_KEYS["remember_pw"], "0")
            self._save_setting(CONFIG_KEYS["password_enc"], "")
        return CloudPasswordChangeError(code, diagnostics_id=diagnostics_id)

    @property
    def is_lark_session(self) -> bool:
        """Whether the active business identity uses Lark rather than a local password."""
        return self._business_access_token.startswith("cf_lark_")

    def change_password(
        self,
        current_password: str,
        new_password: str,
        *,
        mfa_totp_code: str = "",
    ) -> bool:
        """Change the current user's password through the Business API authority."""
        if not self.is_session_ready or not current_password or not new_password:
            raise CloudPasswordChangeError("password_fields_required")
        policy_error = validate_password_policy(self._username or "", new_password)
        if policy_error:
            raise CloudPasswordChangeError(policy_error)
        from .business_api_client import BusinessApiError, build_business_api_client_from_cloud

        api = build_business_api_client_from_cloud(self.db, self)
        try:
            result = api.auth_change_password(current_password, new_password)
        except BusinessApiError as exc:
            if getattr(exc, "code", "") != "mfa_aal2_required":
                raise self._password_change_error(exc) from exc
            factor_id = self.mfa_verified_totp_factor_id()
            if not str(mfa_totp_code or "").strip():
                raise CloudPasswordChangeError(
                    "mfa_totp_required",
                    diagnostics_id=getattr(exc, "diagnostics_id", ""),
                ) from exc
            if not factor_id:
                raise CloudPasswordChangeError(
                    "mfa_aal2_required",
                    diagnostics_id=getattr(exc, "diagnostics_id", ""),
                ) from exc
            try:
                self.mfa_verify_totp_code(factor_id, mfa_totp_code)
            except Exception as verify_exc:
                raise CloudPasswordChangeError("mfa_totp_invalid") from verify_exc
            try:
                result = api.auth_change_password(current_password, new_password)
            except BusinessApiError as retry_exc:
                raise self._password_change_error(retry_exc) from retry_exc
        if result.get("ok") is not True:
            raise CloudPasswordChangeError("password_change_failed")
        self._user_metadata = {
            **dict(self._user_metadata or {}),
            "force_password_change": False,
            "password_policy_version": PASSWORD_POLICY_VERSION,
        }
        self._user_metadata.pop("break_glass_recovery", None)
        self._user_force_password_change = False
        self._save_setting(CONFIG_KEYS["force_password_change"], "0")
        self._save_setting(CONFIG_KEYS["remember_pw"], "0")
        self._save_setting(CONFIG_KEYS["password_enc"], "")
        return True

    # ---- self-service MFA (Phase 9S admin TOTP baseline) ----
    def _mfa_api(self):
        if not self.is_session_ready:
            raise CloudSessionReadyError(
                "authentication session is unavailable",
                code="session_backend_unavailable",
            )
        self._synchronize_supabase_session()
        c = self._ensure_client()
        auth = getattr(c, "auth", None)
        try:
            session_response = auth.get_session() if auth is not None else None
        except Exception as exc:
            raise CloudSessionReadyError(
                "authentication session is unavailable",
                code="session_backend_unavailable",
            ) from exc
        if session_response is None:
            raise CloudSessionReadyError(
                "authentication session is unavailable",
                code="session_backend_unavailable",
            )
        if hasattr(session_response, "session"):
            session = getattr(session_response, "session", None)
        else:
            session = session_response
        if session is None:
            raise CloudSessionReadyError(
                "authentication session is unavailable",
                code="session_backend_unavailable",
            )
        session_user = getattr(session, "user", None)
        session_user_id = str(getattr(session_user, "id", "") or "").strip()
        session_access_token = str(
            getattr(session, "access_token", "") or ""
        ).strip()
        if not session_user_id:
            session_user_id = self._jwt_subject(session_access_token)
        with self._auth_lock:
            expected_user_id = str(self._user_id or "").strip()
        if (
            not expected_user_id
            or not session_access_token
            or session_user_id != expected_user_id
        ):
            raise CloudSessionReadyError(
                "authentication session identity does not match the active login",
                code="session_backend_unavailable",
            )
        mfa = getattr(auth, "mfa", None)
        if mfa is None:
            raise RuntimeError("当前服务器未启用 TOTP 多因素认证，无法完成管理员安全基线。")
        return mfa

    @staticmethod
    def _factor_to_dict(factor: Any) -> dict[str, str]:
        return {
            "id": str(getattr(factor, "id", "") or ""),
            "factor_type": str(getattr(factor, "factor_type", "") or ""),
            "status": str(getattr(factor, "status", "") or ""),
            "friendly_name": str(getattr(factor, "friendly_name", "") or ""),
        }

    def mfa_list_factors(self) -> list[dict[str, str]]:
        rsp = self._mfa_api().list_factors()
        factors = getattr(rsp, "all", None) or []
        return [self._factor_to_dict(factor) for factor in factors]

    def mfa_verified_totp_factor_id(self) -> str:
        """Return one verified TOTP factor identity, or empty when MFA is disabled."""
        for factor in self.mfa_list_factors():
            if factor.get("factor_type") == "totp" and factor.get("status") == "verified":
                return str(factor.get("id") or "")
        return ""

    def current_user_has_verified_totp(self) -> bool:
        return any(
            factor.get("factor_type") == "totp" and factor.get("status") == "verified"
            for factor in self.mfa_list_factors()
        )

    def current_user_needs_admin_mfa_enrollment(self) -> bool:
        if not self.current_user_is_admin():
            return False
        return not self.current_user_has_verified_totp()

    def mfa_prepare_totp_enrollment(
        self,
        *,
        friendly_name: str = "",
        issuer: str = "CostFlow",
    ) -> dict[str, str]:
        mfa = self._mfa_api()
        for factor in self.mfa_list_factors():
            if factor.get("factor_type") == "totp" and factor.get("status") != "verified":
                factor_id = factor.get("id") or ""
                if factor_id:
                    try:
                        mfa.unenroll({"factor_id": factor_id})
                    except Exception:
                        pass
        device_name = self.device_name()
        display_name = friendly_name.strip() if friendly_name else f"CostFlow {device_name}"
        rsp = mfa.enroll(
            {
                "factor_type": "totp",
                "friendly_name": display_name,
                "issuer": issuer,
            }
        )
        factor_id = str(getattr(rsp, "id", "") or "")
        totp = getattr(rsp, "totp", None)
        if not factor_id or totp is None:
            raise RuntimeError("服务器未返回可用的 TOTP 绑定信息。")
        return {
            "factor_id": factor_id,
            "friendly_name": str(getattr(rsp, "friendly_name", "") or display_name),
            "qr_code": str(getattr(totp, "qr_code", "") or ""),
            "secret": str(getattr(totp, "secret", "") or ""),
            "uri": str(getattr(totp, "uri", "") or ""),
        }

    def mfa_verify_totp_code(self, factor_id: str, code: str) -> dict[str, str]:
        factor_id = str(factor_id or "").strip()
        normalized_code = "".join(ch for ch in str(code or "") if ch.isdigit())
        if not factor_id or not normalized_code:
            raise RuntimeError("请输入 6 位动态验证码。")
        rsp = self._mfa_api().challenge_and_verify(
            {"factor_id": factor_id, "code": normalized_code}
        )
        user = getattr(rsp, "user", None)
        if user and getattr(user, "id", None):
            self._user_id = user.id
            self._user_email = str(getattr(user, "email", "") or self._user_email or "")
            self._user_role = str((getattr(user, "app_metadata", None) or {}).get("role") or "")
            self._user_metadata = dict(getattr(user, "user_metadata", None) or {})
            self._user_force_password_change = bool(
                self._user_metadata.get("force_password_change")
            )
            self._save_setting(CONFIG_KEYS["user_id"], self._user_id)
            self._save_setting(CONFIG_KEYS["user_email"], self._user_email or "")
            self._save_setting(
                CONFIG_KEYS["force_password_change"],
                "1" if self._user_force_password_change else "0",
            )
            self._save_setting(CONFIG_KEYS["last_online_auth_ts"], str(time.time()))
        tokens = {
            "access_token": str(getattr(rsp, "access_token", "") or ""),
            "refresh_token": str(getattr(rsp, "refresh_token", "") or ""),
        }
        if tokens["access_token"]:
            self._business_access_token = tokens["access_token"]
        if tokens["refresh_token"]:
            self._business_refresh_token = tokens["refresh_token"]
        return tokens

    # ---- admin user management (Phase 2, via server-side admin helper) ----
    def admin_api_url(self) -> str:
        """Base URL of the server-side admin helper (admin_service/)."""
        return self._admin_api_url_override or DEFAULT_ADMIN_API_URL.rstrip("/")

    def _access_token(self) -> str:
        """Current published login JWT, or ``""`` when no session is ready.

        Remembered identity alone never publishes this token.
        """
        self._synchronize_supabase_session()
        with self._auth_lock:
            if self._session_ready and self._business_access_token:
                return self._business_access_token
        return ""

    def _admin_request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        access_token: str | None = None,
        _auth_retry: bool = True,
    ) -> Any:
        """Call the admin helper with the caller's token; raise a friendly error.

        Returns the parsed JSON body on success. Never sends the master key — only
        the user's own access token (the server holds the master key).
        """
        token = (
            str(access_token or "").strip()
            if access_token is not None
            else self._access_token()
        )
        if not token:
            raise RuntimeError("请先在线登录后再使用用户管理（当前为离线会话）。")
        import httpx

        url = f"{self.admin_api_url()}{path}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "X-CostFlow-Client-Version": self.app_version(),
        }
        try:
            with httpx.Client(verify=_httpx_verify_value(), timeout=20.0, trust_env=False) as cli:
                rsp = cli.request(method, url, headers=headers, json=payload)
        except Exception as e:
            if path == "/sessions/heartbeat":
                raise CloudSessionReadyError(
                    f"session backend unavailable: {e}",
                    code="session_backend_unavailable",
                ) from e
            raise RuntimeError(f"连接管理服务失败：{e}") from e
        if rsp.status_code >= 400:
            detail: Any = ""
            code = "http_error"
            response_headers = getattr(rsp, "headers", {}) or {}
            diagnostics_id = str(response_headers.get("X-CostFlow-Diagnostics-Id") or "")
            try:
                body = rsp.json()
                detail = body.get("message") or body.get("detail") or ""
                code = str(body.get("code") or code)
                diagnostics_id = str(body.get("diagnostics_id") or diagnostics_id)
            except Exception:
                detail = (rsp.text or "")[:200]
            if isinstance(detail, dict):
                code = str(detail.get("code") or code)
                detail = detail.get("message") or str(detail)
            if (rsp.status_code == 401 and code in {"invalid_token", "token_expired"}
                    and _auth_retry and (access_token is None or path == "/sessions/heartbeat")):
                renewed = self.refresh_access_token(token)
                if renewed:
                    return self._admin_request(
                        method, path, payload, access_token=renewed, _auth_retry=False,
                    )
            if path == "/sessions/heartbeat":
                if (rsp.status_code in {408, 425, 429} or rsp.status_code >= 500) and code not in {
                    "auth_backend_unavailable", "session_backend_unavailable", "session_refresh_unavailable",
                }:
                    code = "session_backend_unavailable"
                raise CloudSessionReadyError(
                    str(detail or f"session service returned HTTP {rsp.status_code}"),
                    code=code,
                    diagnostics_id=diagnostics_id,
                    status_code=rsp.status_code,
                )
            raise RuntimeError(detail or f"管理服务返回错误（{rsp.status_code}）。")
        try:
            return rsp.json()
        except Exception:
            return {}

    def admin_list_users(self) -> list[dict]:
        """List all accounts (admin only). Each row: user_id/username/display_name/
        department/role/active/created_at/last_sign_in_at."""
        data = self._admin_request("GET", "/admin/users")
        return list(data.get("users", []))

    def admin_create_user(
        self,
        username: str,
        password: str,
        *,
        display_name: str = "",
        department: str = "",
        role: str = "editor",
    ) -> dict:
        """Create a team account (admin only). Returns the new user's record."""
        return self._admin_request(
            "POST",
            "/admin/users",
            {
                "username": username,
                "password": password,
                "display_name": display_name,
                "department": department,
                "role": role,
            },
        )

    def admin_reset_password(
        self,
        user_id: str,
        new_password: str,
        *,
        access_token: str | None = None,
    ) -> dict:
        """Set another user's password with the caller's current or supplied JWT.

        Password reset requires a recent AAL2 token.  The UI step-up path passes
        that exact token explicitly so a concurrent session refresh cannot
        replace it with the older AAL1 login token between verification and the
        privileged write.
        """
        return self._admin_request(
            "POST",
            f"/admin/users/{user_id}/password",
            {"new_password": new_password},
            access_token=access_token,
        )

    def admin_set_role(self, user_id: str, role: str) -> dict:
        """Change another user's role (admin only; admin roles need super_admin)."""
        return self._admin_request("POST", f"/admin/users/{user_id}/role", {"role": role})

    def admin_update_user(
        self, user_id: str, *, display_name: str = "", department: str = "", role: str = ""
    ) -> dict:
        """Edit a user's name / department (and optionally role) — the 编辑资料 dialog.

        Empty ``role`` leaves the role unchanged.
        """
        return self._admin_request(
            "POST",
            f"/admin/users/{user_id}/profile",
            {
                "display_name": display_name,
                "department": department,
                "role": role,
            },
        )

    def admin_set_active(self, user_id: str, active: bool) -> dict:
        """Enable / disable (ban) another user's login (admin only)."""
        return self._admin_request(
            "POST", f"/admin/users/{user_id}/active", {"active": bool(active)}
        )

    def admin_list_permission_rules(self, user_id: str) -> list[dict]:
        """List active cloud permission rules for a user (admin only)."""
        encoded = quote(str(user_id or "").strip(), safe="")
        data = self._admin_request("GET", f"/admin/users/{encoded}/permission-rules")
        return list(data.get("rules", []))

    def admin_replace_permission_profile(
        self,
        user_id: str,
        *,
        edit_scope_project_ids: list[str] | None = None,
        edit_scope_project_types: list[str] | None = None,
        import_denies: list[str] | None = None,
    ) -> dict:
        """Replace a user's cloud edit-scope and import-deny profile (admin only)."""
        encoded = quote(str(user_id or "").strip(), safe="")
        return self._admin_request(
            "POST",
            f"/admin/users/{encoded}/permission-profile",
            {
                "edit_scope_project_ids": list(edit_scope_project_ids or []),
                "edit_scope_project_types": list(edit_scope_project_types or []),
                "import_denies": list(import_denies or []),
            },
        )

    # ---- account requests (admin-managed only for Phase 9A) ----
    def _admin_public_request(self, method: str, path: str, payload: dict | None = None) -> Any:
        """Call the admin helper WITHOUT a login token (for the public submit path).

        Used by an un-logged-in applicant; the server stores the request for an
        admin to review later. Never sends any key.
        """
        import httpx

        url = f"{self.admin_api_url()}{path}"
        try:
            with httpx.Client(verify=_httpx_verify_value(), timeout=20.0, trust_env=False) as cli:
                rsp = cli.request(
                    method,
                    url,
                    headers={
                        "Content-Type": "application/json",
                        "X-CostFlow-Client-Version": self.app_version(),
                    },
                    json=payload,
                )
        except Exception as e:
            raise RuntimeError(f"连接服务器失败：{e}") from e
        if rsp.status_code >= 400:
            detail = ""
            try:
                detail = rsp.json().get("detail") or ""
            except Exception:
                detail = (rsp.text or "")[:200]
            raise RuntimeError(detail or f"服务器返回错误（{rsp.status_code}）。")
        try:
            return rsp.json()
        except Exception:
            return {}

    def submit_account_request(
        self, username: str, *, display_name: str = "", department: str = "", note: str = ""
    ) -> bool:
        """Public account requests are disabled for Phase 9A.

        Accounts must be created by an administrator. The server endpoint is
        also expected to return 404 unless a later phase explicitly reopens it.
        """
        if not (username or "").strip():
            return False
        raise RuntimeError(
            "account requests are disabled for Phase 9A; ask an administrator to create the account"
        )

    def admin_list_account_requests(self) -> list[dict]:
        """List pending account requests (admin only)."""
        data = self._admin_request("GET", "/account-requests")
        return list(data.get("requests", []))

    def admin_approve_request(self, req_id: str, password: str, role: str = "editor") -> dict:
        """Approve a request → create the account with an initial password (admin only)."""
        return self._admin_request(
            "POST",
            f"/account-requests/{req_id}/approve",
            {"password": password, "role": role},
        )

    def admin_reject_request(self, req_id: str) -> dict:
        """Reject a pending account request (admin only)."""
        return self._admin_request("POST", f"/account-requests/{req_id}/reject")

    # ---- online sessions / device tracking (Phase 3 在线用户) ----
    def machine_id(self) -> str:
        """Stable per-machine id (persisted), so the same computer is one device."""
        mid = self._setting(CONFIG_KEYS["machine_id"])
        if not mid:
            import uuid

            mid = uuid.uuid4().hex
            self._save_setting(CONFIG_KEYS["machine_id"], mid)
        return mid

    def session_id(self) -> str:
        """Per-launch session id (one row per running app instance)."""
        if not getattr(self, "_session_id", None):
            import uuid

            self._session_id = str(uuid.uuid4())
        return self._session_id

    @staticmethod
    def device_name() -> str:
        import socket

        try:
            return socket.gethostname() or "未知设备"
        except Exception:
            return "未知设备"

    @staticmethod
    def app_version() -> str:
        try:
            from .. import __version__

            return str(__version__)
        except Exception:
            return ""

    def session_heartbeat(self, *, auth_context: _AuthContext | None = None) -> dict:
        """Tell the server this instance is alive (every ~60s). Returns
        ``{others_online, other_devices}`` for the multi-login reminder."""
        context = auth_context or self._current_auth_context()
        if context is not None and context.access_token.startswith("cf_lark_"):
            from .business_api_client import build_business_api_client_from_cloud

            try:
                user = build_business_api_client_from_cloud(self.db, self).auth_me()
            except Exception as exc:
                raise CloudSessionReadyError("Lark session verification failed", code=str(getattr(exc, "code", "session_backend_unavailable")), diagnostics_id=str(getattr(exc, "diagnostics_id", "")), status_code=int(getattr(exc, "status_code", 0) or 0)) from None
            if (user.get("user_id") != context.user_id or user.get("role") != context.role
                    or user.get("org_id") != context.org_id or tuple(user.get("project_ids", [])) != context.project_ids):
                raise CloudSessionReadyError("Lark session scope changed", code="account_changed")
            return {"active": True, "session_id": self.session_id(), **user, "needs_admin_mfa_enrollment": False}
        if context is None:
            raise CloudSessionReadyError(
                "authentication is required before session registration",
                code="session_not_ready",
            )
        return self._admin_request(
            "POST",
            "/sessions/heartbeat",
            {
                "session_id": self.session_id(),
                "device_name": self.device_name(),
                "machine_id": self.machine_id(),
                "app_version": self.app_version(),
            },
            access_token=context.access_token,
        )

    def session_end(self) -> dict:
        """Drop this instance's session row (on logout / close)."""
        if self._business_access_token.startswith("cf_lark_"):
            from .business_api_client import build_business_api_client_from_cloud

            return build_business_api_client_from_cloud(self.db, self).auth_logout()
        return self._admin_request("POST", "/sessions/end", {"session_id": self.session_id()})

    def accept_lark_login(self, receipt: dict, *, attempt_id: str) -> dict:
        """Publish a fresh server-proven Lark session only to its originating login."""
        from .business_api_client import build_business_api_client

        self._require_active_login_attempt(attempt_id)
        token, session_id = str(receipt.get("access_token", "")), str(receipt.get("session_id", ""))
        claimed = receipt.get("user")
        if (receipt.get("business_access") is not True or not token.startswith("cf_lark_")
                or not session_id or not isinstance(claimed, dict)):
            raise CloudSessionReadyError("Lark permissions are pending", code="lark_permissions_pending")
        api = build_business_api_client(self.db, lambda: token, actor_session_id_provider=lambda: session_id)
        from .packaged_business_database import installed_edition_key_id, unlock_installed_edition

        try:
            expected_key = installed_edition_key_id()
        except (ValueError, OSError, sqlite3.Error):
            expected_key = None  # A damaged local edition cannot block online login.
        verified = api.auth_me(edition_key_id=expected_key) if expected_key else api.auth_me()
        user = dict(verified)
        enrollment = user.pop("business_edition", None)
        # Provider image URLs/name may change between poll and /auth/me; only
        # the fresh response supplies display data, never authorization inputs.
        cosmetic_fields = {"display_name", "avatar_url"}
        claimed_identity = {key: value for key, value in claimed.items() if key not in cosmetic_fields}
        verified_identity = {key: value for key, value in user.items() if key not in cosmetic_fields}
        if (verified_identity != claimed_identity or not user.get("user_id") or user["user_id"] == "local"
                or user.get("role") not in {"guest", "editor", "special_editor"} or not user.get("org_id")
                or not isinstance(user.get("project_ids"), list)):
            raise CloudSessionReadyError("Lark identity proof changed", code="identity_incomplete")
        # The directory may omit basic profile fields. The same verified OAuth
        # poll already supplied display-only data; retain it after identity proof.
        user = dict(user)
        for field in cosmetic_fields:
            if not user.get(field) and isinstance(claimed.get(field), str):
                user[field] = claimed[field]
        context = _AuthContext(access_token=token, refresh_token="", user_id=user["user_id"], email="",
            username=str(user.get("display_name") or user["user_id"]), role=user["role"], org_id=user["org_id"],
            project_ids=tuple(user["project_ids"]), force_password_change=False, password_policy_version="")
        with self._auth_lock:
            self._require_active_login_attempt(attempt_id)
            self._session_id = session_id
            self._costflow_verified_business_api_url = api._base_url
            self._publish_business_auth_context(context, attempt_id=attempt_id)
        if enrollment is not None and expected_key:
            try:
                unlock_installed_edition(self, user["user_id"], user["org_id"], enrollment=enrollment)
            except Exception as exc:
                logging.getLogger(__name__).warning("Offline edition enrollment deferred (%s)", type(exc).__name__)
        return {"active": True, "session_id": session_id, **user, "needs_admin_mfa_enrollment": False}

    def admin_list_sessions(self) -> list[dict]:
        """List recent sessions with an online flag (admin only)."""
        data = self._admin_request("GET", "/sessions")
        return list(data.get("sessions", []))

    def admin_force_offline(self, session_id: str) -> dict:
        """Force a session offline (admin only)."""
        return self._admin_request("POST", f"/sessions/{session_id}/force-offline")

    def remembered_user(self) -> dict | None:
        """Cached identity for online-login username prefill, or ``None``.

        Returns ``{"user_id", "username", "email"}`` only when a prior login set
        the *remember* flag. It never establishes a session or authorizes cached
        business data. If the user separately opts into remember-password, its
        DPAPI ciphertext is stored for same-Windows-account prefill only.
        """
        if self._setting(CONFIG_KEYS["remember"]) != "1":
            return None
        uid = self._setting(CONFIG_KEYS["user_id"])
        if not uid:
            return None
        return {
            "user_id": uid,
            "username": self._setting(CONFIG_KEYS["username"]) or "",
            "email": self._setting(CONFIG_KEYS["user_email"]) or "",
            "force_password_change": self._setting(CONFIG_KEYS["force_password_change"]) == "1",
            "offline_relogin_expired": self.offline_relogin_expired(),
        }

    def current_user_label(self) -> str:
        """登录用户的友好标识(邮箱优先, 其次 user_id); 未登录返回空串。供拍照人/编制人显示。"""
        if not self.is_logged_in:
            return ""
        return str(self._user_email or self._user_id or "")

    # ---- sync ----
    def push_local_changes(self, progress: Callable[[str], None] | None = None) -> int:
        progress = progress or (lambda m: None)
        if not self.is_logged_in:
            raise RuntimeError("请先登录云端账号")
        c = self._ensure_client()
        last = float(self._setting(CONFIG_KEYS["last_push"]) or 0.0)
        rows = self.db.fetchall(
            """
            SELECT record_id, column, value, updated_at, is_user_modified, sync_dirty
            FROM cell_state
            WHERE sync_dirty=1
               OR (updated_at > ? AND is_user_modified=1 AND source='user')
            """,
            (last,),
        )
        if not rows:
            progress("没有需要推送的修改。")
            return 0
        payload = [
            {
                "record_id": r["record_id"],
                "column": r["column"],
                "value": r["value"] or "",
                "updated_at": r["updated_at"],
                "user_id": self._user_id,
            }
            for r in rows
        ]
        progress(f"推送 {len(payload)} 个修改至云端…")
        rsp = c.table("cell_state").upsert(payload).execute()
        # ★水位线取「本批已推行的最大 updated_at」, 绝不用本地墙钟 now(审计 #3, 同 Lane B 的 R6 / Lane A
        # pull 端 max_ts 纪律)。旧 now=time.time() 有竞态: 若某格在上面 SELECT 之后、此处之前被改写
        # (updated_at 落在 (last, now) 区间但未进本批), 下次 push 用 updated_at>now 会**永久跳过**它。
        # 改取本批 max(updated_at): 该并发格的 updated_at 必 > 本批所有行(它写得更晚)→ 下次 push 仍取到。
        max_pushed = max(float(r["updated_at"] or 0.0) for r in rows)
        self._save_setting(CONFIG_KEYS["last_push"], str(max_pushed))
        returned = {
            (int(r.get("record_id")), str(r.get("column"))): float(r.get("updated_at") or 0.0)
            for r in list(getattr(rsp, "data", None) or [])
            if r.get("record_id") is not None and r.get("column") is not None
        }
        with self.db.transaction(suppress_outbox=True) as conn:
            for r in rows:
                rid = int(r["record_id"])
                col = str(r["column"])
                server_ts = returned.get((rid, col))
                if server_ts is None:
                    server_ts = float(r["updated_at"] or 0.0)
                conn.execute(
                    """
                    UPDATE cell_state
                    SET sync_dirty=0, server_updated_at=?
                    WHERE record_id=? AND column=? AND value=?
                    """,
                    (server_ts, rid, col, r["value"] or ""),
                )
        return len(payload)

    def pull_remote_changes(
        self, progress: Callable[[str], None] | None = None
    ) -> tuple[int, list[SyncConflict]]:
        progress = progress or (lambda m: None)
        if not self.is_logged_in:
            raise RuntimeError("请先登录云端账号")
        c = self._ensure_client()
        last = float(self._setting(CONFIG_KEYS["last_pull"]) or 0.0)
        # .gte(非 .gt): 批量写常共享同一 now 时间戳, 用 > 会把恰好等于水位线的边界行永久漏掉;
        # 用 >= 重取边界行无害(server_updated_at + 幂等 upsert 重放安全)。
        # 分页拉(审计 H3 修复, 同 Lane B): 单次 select 超 PostgREST ~1000 行会静默截断 + 水位线越过未取行
        # → 永久漏行; cell_state 是最大的表(~2.6万格)。order_by=主键(record_id,column)稳定全序, 跨页不跳/不重。
        rows: list[dict] = []
        _page = 1000
        _start = 0
        while True:
            _rsp = (
                c.table("cell_state")
                .select("*")
                .gte("updated_at", last)
                .order("record_id")
                .order("column")
                .range(_start, _start + _page - 1)
                .execute()
            )
            _batch = _rsp.data or []
            rows.extend(_batch)
            if len(_batch) < _page:
                break
            _start += _page
        conflicts: list[SyncConflict] = []
        applied = 0
        max_ts = last  # ★水位线取「已见最大远端 ts」, 绝不用本地墙钟(同 Lane B 的 R6, 防时钟偏移永久漏行)
        for r in rows:
            rid = int(r["record_id"])
            col = r["column"]
            remote_val = r.get("value") or ""
            remote_ts = float(r.get("updated_at") or 0.0)
            if remote_ts > max_ts:
                max_ts = remote_ts
            local = self.db.fetchone(
                "SELECT value, source, updated_at, is_user_modified, sync_dirty, server_updated_at "
                "FROM cell_state WHERE record_id=? AND column=?",
                (rid, col),
            )
            if local:
                lts = float(local["updated_at"] or 0.0)
                local_val = local["value"] or ""
                server_seen = float(local["server_updated_at"] or 0.0)
                if remote_ts <= server_seen:
                    continue  # already saw this cloud version; do not roll local drafts back
                if (
                    int(local["sync_dirty"] or 0) or str(local["source"] or "") == "user"
                ) and local_val != remote_val:
                    conflicts.append(
                        SyncConflict(
                            record_id=rid,
                            column=col,
                            local_value=local_val,
                            local_updated_at=lts,
                            remote_value=remote_val,
                            remote_updated_at=remote_ts,
                        )
                    )
                    if remote_ts <= lts:
                        continue
                elif (
                    lts > remote_ts
                    and local_val != remote_val
                    and str(local["source"] or "") == "user"
                    and remote_ts >= lts - _CELL_CLOCK_SKEW_TOLERANCE_S
                ):
                    conflicts.append(
                        SyncConflict(
                            record_id=rid,
                            column=col,
                            local_value=local_val,
                            local_updated_at=lts,
                            remote_value=remote_val,
                            remote_updated_at=remote_ts,
                        )
                    )
                    continue
                elif lts > remote_ts and local_val != remote_val:
                    continue  # stale remote row must never roll a newer local cloud/refresh value back
                if lts == remote_ts and local_val == remote_val:
                    continue  # idempotent .gte boundary replay; do not rewrite or count as a new pull
            self.db.execute(
                "INSERT INTO cell_state("
                "record_id, column, value, source, updated_at, is_user_modified, sync_dirty, server_updated_at"
                ") "
                "VALUES(?,?,?,?,?,1,0,?) "
                "ON CONFLICT(record_id, column) DO UPDATE SET "
                "  value=excluded.value, source='cloud', updated_at=excluded.updated_at, "
                "  is_user_modified=1, sync_dirty=0, server_updated_at=excluded.server_updated_at",
                (rid, col, remote_val, "cloud", remote_ts, remote_ts),
            )
            applied += 1
        self._save_setting(CONFIG_KEYS["last_pull"], str(max_ts))
        progress(f"同步：应用 {applied} 个云端修改，{len(conflicts)} 个冲突。")
        return applied, conflicts

    def push_rows(self, table: str, rows: list[dict[str, object]]) -> int:
        """Upsert mirror-table rows to Supabase via PostgREST (Phase 4 车道 B).

        ``rows`` 必须是完整行(含主键列): PostgREST upsert 按云表主键解决冲突, 缺列会被
        写成 NULL/默认, 所以同步引擎重读"本地权威整行"再调本方法, 不直接塞队列里的部分 payload。
        软删用 ``is_deleted=1`` 走同一通道(绝不硬删, 保历史)。仅在已登录时调用。"""
        if not rows:
            return 0
        if not self.is_logged_in:
            raise RuntimeError("请先登录云端账号")
        c = self._ensure_client()
        c.table(table).upsert(rows).execute()
        return len(rows)

    @staticmethod
    def _mirror_key_cols(table: str) -> tuple:
        """某镜像表的主键列(构成全序, 供分页 ORDER BY)。查 MIRROR_ENTITIES 注册表; 未注册 → ()。"""
        try:
            from costflow.services.sync_engine import MIRROR_ENTITIES

            for m in MIRROR_ENTITIES.values():
                if getattr(m, "table", None) == table:
                    return tuple(getattr(m, "key_cols", ()) or ())
        except Exception:  # noqa: BLE001 — 取不到主键退化为不排序(小表单页, 同改前)
            pass
        return ()

    def any_changes_since(self, watermarks: dict[str, float]) -> bool | None:
        """P1 空转预检: 一次 RPC ``cf_any_changes(wms)`` 问服务器「**任一**镜像表有没有
        ``updated_at > 本表水位线`` 的行」。``True`` = 有(需拉); ``False`` = 全无(可跳过 27 表逐表 pull,
        把空转 tick 的 27 round-trip ≈1.4s 砍成一次 ≈ms)。

        ★返回 ``None`` = RPC 不存在(服务器还没跑 SQL)/网络错/未登录 —— 调用方据此 **fail-safe**: 一律
        照常全量 pull, 绝不因预检漏拉(铁律 不遗漏)。``watermarks`` 必须是调用方 pull 循环用的**同一**
        每表水位线 {table: wm}, 这样服务器逐表 ``exists(updated_at>wm)`` 与本地逐表 pull 判定完全一致。"""
        if not (self.is_configured and self.is_logged_in):
            return None
        try:
            c = self._ensure_client()
            resp = c.rpc("cf_any_changes", {"wms": watermarks}).execute()
            val = getattr(resp, "data", None)
            return val if isinstance(val, bool) else None
        except Exception:  # noqa: BLE001 — RPC 缺失/网络错 → None → 调用方全量 pull(fail-safe)
            return None

    def pull_rows(self, table: str, since: float = 0.0) -> list[dict[str, object]]:
        """拉某镜像表里 ``updated_at >= since`` 的远端行(Phase 4 车道 B 下行)。

        含软删行(``is_deleted=1`` 也带 ``updated_at`` → 会被拉到, 让本机据 LWW 应用软删)。
        ``since`` 是水位线(数值); 服务器侧 ``updated_at`` 为数值列, PostgREST 数值比较。
        仅在已登录时调用; 返回行 dict 列表(空表 / 无更新 → ``[]``)。

        ★分页(owner 2026-06-21 同步验收 必修2): 委托 :meth:`pull_rows_columns`(全列 + 该表主键全序
        ``.range`` 逐页), 防 PostgREST 默认 ~1000 行**静默截断** —— 否则 >1000 行的大表(自定义格/预算行等)
        落数据/水位线推进时会**永久漏掉**截断的尾巴, 且第2层内容对账查得出、一键全量补齐却补不全(自相矛盾)。
        .gte(非 .gt): 批量写共享同一 now 时间戳, 用 > 会把恰好等于水位线的边界行漏掉; 重取边界行无害
        (``_apply_remote`` 数值 LWW 让重放幂等)。"""
        if not self.is_logged_in:
            raise RuntimeError("请先登录云端账号")
        return self.pull_rows_columns(table, since, ("*",), order_by=self._mirror_key_cols(table))

    def pull_rows_columns(
        self,
        table: str,
        since: float = 0.0,
        columns: Iterable[str] = ("*",),
        *,
        page_size: int = 1000,
        order_by: Iterable[str] = (),
    ) -> list[dict[str, object]]:
        """同 :meth:`pull_rows` 但**只取指定列**(M4.3 源数据: 周期性只拉轻量元数据, 不拉大 blob)。

        源数据整批表 ``payload_json`` 每行可达数 MB; 用 ``select(*)`` + ``.gte`` 水位线会把边界行的
        大 blob 每个同步周期都重传一遍, 撑爆链路。故周期 pull 只取 ``content_hash`` 等元数据列判断
        「变没变」, 真变了才用 :meth:`fetch_one` 取那一个源的完整 payload。仅登录时调用。

        **分页**(``.range`` 逐页拉到短页为止): PostgREST 默认最多回 ~1000 行, 不分页会**静默截断** →
        超过该数的表会把截掉的尾巴误判成缺失(第2层内容对账假阳性)。逐页拼回完整集合, 源数据拉取一并受益。

        ⚠ **``order_by`` 必须给一组能构成全序的列**(如该表主键), offset 分页才稳: 无 ORDER BY 时 Postgres
        各次请求的返回顺序不保证一致 → 跨页边界行会被跳过/重复(评审 REAL#3/#7/#8: 内容对账假分叉)。
        内容对账传镜像表主键(唯一→全序)。不传则不排序(仅适用于一页装得下的小表)。"""
        if not self.is_logged_in:
            raise RuntimeError("请先登录云端账号")
        c = self._ensure_client()
        sel = ",".join(columns)
        order_cols = list(order_by)
        out: list[dict[str, object]] = []
        start = 0
        while True:
            q = c.table(table).select(sel).gte("updated_at", since)
            for col in order_cols:  # 稳定全序 → 跨页不跳行/不重行
                q = q.order(col)
            rsp = q.range(start, start + page_size - 1).execute()
            batch = list(rsp.data or [])
            out.extend(batch)
            if len(batch) < page_size:
                break
            start += page_size
        return out

    def fetch_one(
        self, table: str, *, columns: Iterable[str] = ("*",), **eq: object
    ) -> dict[str, object] | None:
        """按等值过滤取单行(M4.3: 只对「内容变了」的那个源拉完整 payload)。仅登录时调用。

        ``columns`` 默认取全列; 传指定列(如 ``("content_hash",)``)只取轻量元数据、不下载大 blob
        —— #62 源流水陈旧守卫: push 前只需读云端现值的 ``content_hash`` 做比对(CAS), 不必把整批
        payload 下载回来。等值过滤列经 ``**eq`` 传(``org_id=...`` / ``source_key=...``)。"""
        if not self.is_logged_in:
            raise RuntimeError("请先登录云端账号")
        c = self._ensure_client()
        q = c.table(table).select(",".join(columns))
        for k, v in eq.items():
            q = q.eq(k, v)
        rsp = q.limit(1).execute()
        data = list(rsp.data or [])
        return data[0] if data else None

    def remote_count(
        self, table: str, *, exclude_deleted: bool = False, user_modified_only: bool = False
    ) -> int:
        """服务器某表行数, 给「数据对账」比对本机用(硬化 C)。

        ``exclude_deleted=True`` → 只数有效行(``is_deleted=0``, 排除软删 tombstone), 与本机同口径
        (镜像表 is_deleted NOT NULL DEFAULT 0, 故 eq(0) 无 NULL 漏数之虞); cell_state 等无此列的表传 False。
        ``user_modified_only=True`` → 只数 ``is_user_modified=1``(审计 A5: split_rows 本地只数手动行,
        云端须同口径, 否则自动行/手动孤儿造成永久假红灯)。
        ``count='exact'`` + ``limit(1)`` 只回总数不拉全表(兼容各版 supabase-py)。仅登录时调用。"""
        if not self.is_logged_in:
            raise RuntimeError("请先登录云端账号")
        c = self._ensure_client()
        q = c.table(table).select("*", count="exact")
        if exclude_deleted:
            q = q.eq("is_deleted", 0)
        if user_modified_only:
            q = q.eq("is_user_modified", 1)
        rsp = q.limit(1).execute()
        return int(getattr(rsp, "count", None) or 0)
