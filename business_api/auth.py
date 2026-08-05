"""Authentication boundary for the CostFlow business API."""

from __future__ import annotations

from typing import Protocol

import httpx

from .config import Settings
from .models import TokenResponse, UserContext


class AuthError(Exception):
    """Raised when the caller cannot be authenticated."""


class AuthBackendUnavailable(AuthError):
    """Raised when GoTrue cannot currently prove or reject authentication."""


class AuthBackend(Protocol):
    async def sign_in(self, username: str, password: str) -> TokenResponse:
        """Return Supabase-compatible tokens for username/password."""

    async def user_from_bearer(self, token: str) -> UserContext:
        """Return the authenticated user for an access token."""

    async def change_password(self, token: str, new_password: str) -> None:
        """Change the password associated with a valid bearer token."""


def username_to_email(username: str, domain: str) -> str:
    value = (username or "").strip()
    if not value:
        return ""
    if "@" in value:
        return value.lower()
    return f"{value.lower()}@{domain}"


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
        if response.status_code >= 500:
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

    async def change_password(self, token: str, new_password: str) -> None:
        clean_token = (token or "").strip()
        if not clean_token:
            raise AuthError("missing bearer token")
        try:
            response = await self._client.put(
                f"{self._settings.gotrue_url}/user",
                headers={
                    "Authorization": f"Bearer {clean_token}",
                    "apikey": self._settings.supabase_anon_key,
                },
                json={
                    "password": new_password,
                    "data": {"force_password_change": False},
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
            raise AuthError(f"password change rejected ({response.status_code})")
