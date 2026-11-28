"""Authentication boundary for the CostFlow business API."""

from __future__ import annotations

import base64
import json
import os
import re
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from .config import Settings
from .models import TokenResponse, UserContext


class AuthError(Exception):
    """Raised when the caller cannot be authenticated."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "authentication_failed",
        status_code: int = 401,
    ) -> None:
        super().__init__(message)
        self.code = str(code or "authentication_failed")
        self.status_code = int(status_code)


class ScheduledSfhActorRevoked(AuthError, ValueError):
    """Positive current revocation evidence, not a connectivity or binding error."""

    def __init__(self, actor_id: str, message: str = "api_schedule_forbidden"):
        super().__init__(message, code="account_inactive", status_code=403)
        self.actor_id = actor_id


class AuthBackendUnavailable(AuthError):
    """Raised when GoTrue cannot currently prove or reject authentication."""


@dataclass(frozen=True)
class PasswordChangeAuthorization:
    """Verified bearer/current-password context carried into the write step."""

    user_id: str
    user_metadata: dict[str, object]


class AuthBackend(Protocol):
    async def sign_in(self, username: str, password: str) -> TokenResponse:
        """Return Supabase-compatible tokens for username/password."""

    async def user_from_bearer(self, token: str) -> UserContext:
        """Return the authenticated user for an access token."""

    async def verify_password_change(
        self,
        token: str,
        current_password: str,
        new_password: str,
    ) -> PasswordChangeAuthorization:
        """Verify current password, AAL and policy without changing authority."""

    async def apply_password_change(
        self,
        token: str,
        new_password: str,
        authorization: PasswordChangeAuthorization,
    ) -> None:
        """Apply a previously verified password change."""


def username_to_email(username: str, domain: str) -> str:
    value = (username or "").strip()
    if not value:
        return ""
    if "@" in value:
        return value.lower()
    return f"{value.lower()}@{domain}"


PASSWORD_POLICY_VERSION = "phase9a-strong-v1"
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


def validate_password_policy(username: str, password: str) -> None:
    """Enforce the same strong-password contract as the desktop and Admin API."""
    value = str(password or "")
    lowered = value.casefold()
    normalized_username = str(username or "").strip().casefold()
    categories = sum(
        bool(check(value))
        for check in (
            lambda text: any(ch.islower() for ch in text),
            lambda text: any(ch.isupper() for ch in text),
            lambda text: any(ch.isdigit() for ch in text),
            lambda text: any(not ch.isalnum() for ch in text),
        )
    )
    if len(value) < 8 or categories < 3:
        raise AuthError(
            "new password does not satisfy the strong password policy",
            code="password_policy_strong",
            status_code=400,
        )
    if normalized_username and normalized_username in lowered:
        raise AuthError(
            "new password must not contain the username",
            code="password_policy_username",
            status_code=400,
        )
    if lowered in COMMON_WEAK_PASSWORDS:
        raise AuthError(
            "new password is too common",
            code="password_policy_weak",
            status_code=400,
        )


def _jwt_payload(token: str) -> dict[str, object]:
    """Read already-authenticated JWT claims for server-side AAL enforcement."""
    try:
        segment = str(token or "").split(".")[1]
        padded = segment + "=" * (-len(segment) % 4)
        decoded = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (IndexError, ValueError, TypeError, json.JSONDecodeError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _has_verified_totp_factor(user: dict[str, object]) -> bool:
    factors = user.get("factors")
    if not isinstance(factors, list):
        return False
    return any(
        isinstance(factor, dict)
        and str(factor.get("factor_type") or "").lower() == "totp"
        and str(factor.get("status") or "").lower() == "verified"
        for factor in factors
    )


class SupabaseAuthBackend:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = httpx.AsyncClient(
            timeout=self._settings.request_timeout_seconds,
            verify=self._settings.verify_tls,
            follow_redirects=False,
        )

    async def close(self) -> None:
        await self._client.aclose()

    def _source_identity_url(self, *, sfh: bool = False) -> str:
        value = self._settings.sfh_identity_read_url if sfh else self._settings.source_identity_read_url
        member = "/internal/source-identities/sfh/current" if sfh else "/internal/source-identities/current"
        try:
            parsed = urlsplit(value)
            if (type(value) is not str or value != value.strip() or not value
                    or self._settings.verify_tls is not True or parsed.scheme != "https"
                    or not parsed.hostname or parsed.username is not None or parsed.password is not None
                    or parsed.query or parsed.fragment or "?" in value or "#" in value
                    or any(character.isspace() for character in value)
                    or parsed.path not in {member, "/admin-api" + member}):
                raise ValueError()
            _ = parsed.port  # Reject malformed or out-of-range ports without echoing the URL.
            if sfh and self._settings.sfh_identity_peer_origin != "https://" + parsed.netloc:
                raise ValueError()
            _ = parsed.port  # Reject malformed or out-of-range ports without echoing the URL.
        except (ValueError,TypeError,AttributeError):
            raise AuthBackendUnavailable("source identity reader is not configured",
                code="backend_current_identity_unwired",status_code=503) from None
        return value

    def _source_identity_token(self, *, sfh: bool = False) -> str:
        try:
            path = Path(self._settings.sfh_identity_read_token_file if sfh else self._settings.source_identity_read_token_file)
            if sfh and self._settings.source_identity_read_token_file:
                vendor_path = Path(self._settings.source_identity_read_token_file)
                if path.resolve() == vendor_path.resolve():
                    raise ValueError()
            if not path.is_absolute() or path.is_symlink():
                raise ValueError()
            with path.open("rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError()
                raw = stream.read(67)
            if raw.endswith(b"\r\n"):
                raw = raw[:-2]
            elif raw.endswith(b"\n"):
                raw = raw[:-1]
            token = raw.decode("ascii")
            if re.fullmatch("[0-9a-f]{64}",token) is None:
                raise ValueError()
        except (OSError,ValueError,TypeError,UnicodeError):
            raise AuthBackendUnavailable("source identity reader is not configured",
                code="backend_current_identity_unwired",status_code=503) from None
        return token

    @property
    def current_identity_source_ids(self) -> frozenset[str]:
        """Advertise only the dedicated source-specific reader, never alias vendor."""
        if self.sfh_identity_reader_ready:
            return frozenset({"vendor_master", "sfh_contracts"})
        return frozenset({"vendor_master"})

    @property
    def sfh_identity_reader_ready(self) -> bool:
        try:
            actor = self._settings.sfh_identity_actor_id
            if str(uuid.UUID(actor)) != actor:
                return False
            self._source_identity_url(sfh=True)
            self._source_identity_token(sfh=True)
        except (AuthBackendUnavailable, TypeError, ValueError, AttributeError):
            return False
        return True

    async def current_sfh_user_by_id(self, user_id: str) -> UserContext:
        if user_id != self._settings.sfh_identity_actor_id:
            raise AuthError("configured SFH identity does not match", code="current_identity_scope_denied")
        return await self._current_source_user_by_id(user_id, sfh=True)

    @property
    def current_identity_reader_ready(self) -> bool:
        try:
            self._source_identity_url()
            self._source_identity_token()
        except AuthBackendUnavailable:
            return False
        return True

    async def current_user_by_id(self, user_id: str) -> UserContext:
        """Keep the existing vendor-master identity route and credential."""
        return await self._current_source_user_by_id(user_id, sfh=False)

    @property
    def native_identity_reader_ready(self) -> bool:
        return self.sfh_identity_reader_ready

    async def current_native_user_by_id(self, source_id: str, user_id: str) -> UserContext:
        if source_id not in {"payment", "speed_lark"} or user_id != self._settings.sfh_identity_actor_id:
            raise AuthError("configured approval identity does not match", code="current_identity_scope_denied")
        return await self._current_source_user_by_id(user_id, sfh=True, source_id=source_id)

    async def _current_source_user_by_id(self, user_id: str, *, sfh: bool, source_id: str = "") -> UserContext:
        """Read current authoritative identity without a human bearer or cached role."""
        try:
            if type(user_id) is not str or str(uuid.UUID(user_id)) != user_id:
                raise ValueError()
        except (ValueError,TypeError,AttributeError):
            raise AuthError("current identity id invalid",code="current_identity_id_invalid") from None
        url = self._source_identity_url(sfh=sfh)
        token = self._source_identity_token(sfh=sfh)
        try:
            response = await self._client.post(url,follow_redirects=False,
                headers={"X-CostFlow-Source-Identity-Token":token},
                json={"source_id":source_id or ("sfh_contracts" if sfh else "vendor_master"),"org_id":"local","user_id":user_id})
        except httpx.HTTPError:
            raise AuthBackendUnavailable("current identity provider unavailable",
                code="backend_current_identity_unavailable",status_code=503) from None
        if response.status_code in {403,404}:
            if sfh:
                try:
                    detail = response.json()
                except ValueError:
                    detail = None
                if (response.status_code == 403 and len(response.content) <= 512
                        and detail == {"detail": {"code": "sfh_current_actor_revoked"}}):
                    raise ScheduledSfhActorRevoked(user_id)
                raise AuthBackendUnavailable("SFH identity revocation not established",
                    code="backend_current_identity_unavailable", status_code=503)
            raise AuthError("current identity is inactive or unavailable",code="account_inactive")
        if response.status_code == 401:
            raise AuthBackendUnavailable("current identity reader authentication rejected",
                code="backend_current_identity_reader_unauthorized",status_code=503)
        if response.status_code != 200:
            raise AuthBackendUnavailable("current identity provider unavailable",
                code="backend_current_identity_unavailable",status_code=503)
        try:
            if len(response.content)>65536:
                raise ValueError()
            data=response.json()
            if (not isinstance(data,dict)
                    or set(data)!={"user_id","role","org_id","project_ids","force_password_change"}
                    or any(type(data[key]) is not str for key in ("user_id","role","org_id"))
                    or data["user_id"]!=user_id or data["org_id"]!="local"
                    or not data["role"] or data["role"]!=data["role"].strip()
                    or type(data["project_ids"]) is not list
                    or any(type(value) is not str for value in data["project_ids"])
                    or type(data["force_password_change"]) is not bool):
                raise ValueError()
            return UserContext.model_validate(data)
        except (ValueError,TypeError,KeyError):
            raise AuthBackendUnavailable("current identity provider response invalid",
                code="backend_current_identity_response_invalid",status_code=503) from None

    async def sign_in(self, username: str, password: str) -> TokenResponse:
        if not self._settings.supabase_anon_key:
            raise AuthError("SUPABASE_ANON_KEY is not configured")
        email = username_to_email(username, self._settings.internal_email_domain)
        payload = {"email": email, "password": password}
        headers = {"apikey": self._settings.supabase_anon_key}
        try:
            response = await self._client.post(
                f"{self._settings.gotrue_url}/token?grant_type=password",
                headers=headers,
                json=payload,
            )
        except httpx.HTTPError as exc:
            raise AuthBackendUnavailable(f"auth backend unreachable: {exc}") from exc
        if response.status_code >= 500:
            raise AuthBackendUnavailable(
                f"auth backend unavailable ({response.status_code})"
            )
        if response.status_code != 200:
            raise AuthError(f"login rejected ({response.status_code})")
        data = response.json() or {}
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        metadata = user.get("user_metadata") if isinstance(user, dict) else {}
        metadata = metadata if isinstance(metadata, dict) else {}
        app_metadata = user.get("app_metadata") if isinstance(user, dict) else {}
        app_metadata = app_metadata if isinstance(app_metadata, dict) else {}
        raw_projects = app_metadata.get("project_ids") or []
        project_ids = (
            [str(value) for value in raw_projects] if isinstance(raw_projects, list) else []
        )
        return TokenResponse(
            access_token=str(data.get("access_token") or ""),
            refresh_token=str(data.get("refresh_token") or ""),
            expires_in=int(data.get("expires_in") or 0),
            token_type=str(data.get("token_type") or "bearer"),
            user_id=str(user.get("id") or ""),
            username=str(username or "").strip(),
            role=str(app_metadata.get("role") or "editor"),
            display_name=str(metadata.get("display_name") or ""),
            org_id=str(app_metadata.get("org_id") or "local"),
            project_ids=project_ids,
            force_password_change=bool(metadata.get("force_password_change")),
            password_policy_version=str(metadata.get("password_policy_version") or ""),
        )

    async def user_from_bearer(self, token: str) -> UserContext:
        token = (token or "").strip()
        if not token:
            raise AuthError("missing token")
        if not self._settings.supabase_anon_key:
            raise AuthError("SUPABASE_ANON_KEY is not configured")
        try:
            response = await self._client.get(
                f"{self._settings.gotrue_url}/user",
                headers={
                    "Authorization": f"Bearer {token}",
                    "apikey": self._settings.supabase_anon_key,
                },
            )
        except httpx.HTTPError as exc:
            raise AuthBackendUnavailable(f"auth backend unreachable: {exc}") from exc
        # Do not turn temporary identity-provider throttling into global logout.
        if response.status_code in {408, 425, 429} or response.status_code >= 500:
            raise AuthBackendUnavailable(
                f"auth backend unavailable ({response.status_code})"
            )
        if response.status_code != 200:
            raise AuthError(f"token rejected ({response.status_code})")
        data = response.json() or {}
        user_id = str(data.get("id") or "")
        if not user_id:
            raise AuthError("no user id in auth response")
        metadata = data.get("user_metadata") or {}
        app_metadata = data.get("app_metadata") or {}
        raw_projects = app_metadata.get("project_ids") or []
        project_ids = (
            [str(value) for value in raw_projects] if isinstance(raw_projects, list) else []
        )
        return UserContext(
            user_id=user_id,
            role=str(app_metadata.get("role") or "editor"),
            display_name=str(metadata.get("display_name") or ""),
            org_id=str(app_metadata.get("org_id") or "local"),
            project_ids=project_ids,
            force_password_change=bool(metadata.get("force_password_change")),
        )

    async def change_password(
        self,
        token: str,
        current_password: str,
        new_password: str,
    ) -> None:
        """Compatibility wrapper for direct callers outside the Business API route."""

        authorization = await self.verify_password_change(
            token,
            current_password,
            new_password,
        )
        await self.apply_password_change(token, new_password, authorization)

    async def verify_password_change(
        self,
        token: str,
        current_password: str,
        new_password: str,
    ) -> PasswordChangeAuthorization:
        clean_token = (token or "").strip()
        if not clean_token or not current_password or not new_password:
            raise AuthError(
                "current and new passwords are required",
                code="password_fields_required",
                status_code=400,
            )
        headers = {
            "Authorization": f"Bearer {clean_token}",
            "apikey": self._settings.supabase_anon_key,
        }
        try:
            user_response = await self._client.get(
                f"{self._settings.gotrue_url}/user",
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise AuthBackendUnavailable(
                f"password change backend unreachable: {exc}"
            ) from exc
        if user_response.status_code >= 500:
            raise AuthBackendUnavailable(
                f"password change backend unavailable ({user_response.status_code})"
            )
        if user_response.status_code != 200:
            raise AuthError("password change token is invalid", code="invalid_token")
        user = user_response.json() or {}
        user_id = str(user.get("id") or "").strip()
        if not user_id:
            raise AuthError("password change token has no user identity", code="invalid_token")
        email = str(user.get("email") or "").strip().lower()
        metadata = user.get("user_metadata")
        metadata = dict(metadata) if isinstance(metadata, dict) else {}
        username = str(metadata.get("username") or email.partition("@")[0]).strip()
        try:
            verify_response = await self._client.post(
                f"{self._settings.gotrue_url}/token?grant_type=password",
                headers={"apikey": self._settings.supabase_anon_key},
                json={"email": email, "password": current_password},
            )
        except httpx.HTTPError as exc:
            raise AuthBackendUnavailable(
                f"current-password verification backend unreachable: {exc}"
            ) from exc
        if verify_response.status_code >= 500:
            raise AuthBackendUnavailable(
                f"current-password verification unavailable ({verify_response.status_code})"
            )
        if verify_response.status_code != 200:
            raise AuthError(
                "current password is incorrect",
                code="current_password_invalid",
                status_code=400,
            )
        if _has_verified_totp_factor(user) and _jwt_payload(clean_token).get("aal") != "aal2":
            raise AuthError(
                "MFA verification is required before changing the password",
                code="mfa_aal2_required",
                status_code=403,
            )
        validate_password_policy(username, new_password)
        metadata["force_password_change"] = False
        metadata["password_policy_version"] = PASSWORD_POLICY_VERSION
        metadata.pop("break_glass_recovery", None)
        return PasswordChangeAuthorization(
            user_id=user_id,
            user_metadata=metadata,
        )

    async def apply_password_change(
        self,
        token: str,
        new_password: str,
        authorization: PasswordChangeAuthorization,
    ) -> None:
        clean_token = (token or "").strip()
        if not clean_token or not new_password or not authorization.user_id:
            raise AuthError(
                "verified password change context is incomplete",
                code="password_fields_required",
                status_code=400,
            )
        try:
            response = await self._client.put(
                f"{self._settings.gotrue_url}/user",
                headers={
                    "Authorization": f"Bearer {clean_token}",
                    "apikey": self._settings.supabase_anon_key,
                },
                json={
                    "password": new_password,
                    "data": dict(authorization.user_metadata),
                },
            )
        except httpx.HTTPError as exc:
            raise AuthBackendUnavailable(
                f"password change backend unreachable: {exc}"
            ) from exc
        if response.status_code >= 500:
            raise AuthBackendUnavailable(
                f"password change backend unavailable ({response.status_code})"
            )
        if response.status_code not in {200, 204}:
            raise AuthError(
                f"password change rejected ({response.status_code})",
                code="password_change_rejected",
                status_code=400,
            )
