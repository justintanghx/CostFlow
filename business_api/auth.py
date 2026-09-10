"""Authentication boundary for the CostFlow business API."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import Protocol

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
        )

    async def close(self) -> None:
        await self._client.aclose()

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
