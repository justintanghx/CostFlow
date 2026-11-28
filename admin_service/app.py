"""CostFlow 管理助手 (server-side admin helper) — Phase 2 用户管理.

Why this exists
---------------
Creating accounts and resetting other people's passwords needs Supabase's
*master key* (``service_role``). That key must NEVER ship inside the desktop
app — anyone could pull it out of the exe and take over the whole project. So
those privileged operations live here, in a tiny service that runs **on our own
server** next to Supabase, holding the master key in an environment variable.

How it stays safe
-----------------
* The master key is read from ``SERVICE_ROLE_KEY`` (env) and never returned.
* Every request must carry the caller's own login token
  (``Authorization: Bearer <access_token>``). We verify it against GoTrue and
  only allow callers whose role is ``admin`` / ``super_admin`` (stored in the
  user's ``app_metadata.role``, which only the master key can write — users
  cannot escalate themselves). A bootstrap allow-list (``ADMIN_USER_IDS``)
  covers the very first admin before any role has been assigned.

What it does NOT do
-------------------
No business data, no SQL, no cloud_* tables — purely user lifecycle on GoTrue.
Data sync arrives in a later phase through its own path.

Deploy: see ``README.md`` in this folder (one short OrcaTerm session).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

# --- configuration (all from the server environment, never the client) -------

# Internal address of Supabase (GoTrue). Inside docker-compose this is usually
# the Kong gateway service, e.g. http://kong:8000. Trailing slash trimmed.
SUPABASE_URL = os.environ.get("SUPABASE_URL", "http://kong:8000").rstrip("/")
SERVICE_ROLE_KEY = os.environ.get("SERVICE_ROLE_KEY", "")
# Existing vendor-only internal reader; blank verifier keeps it disabled.
SOURCE_IDENTITY_READ_TOKEN_SHA256 = os.environ.get("SOURCE_IDENTITY_READ_TOKEN_SHA256", "")
SOURCE_IDENTITY_SFH_TOKEN_SHA256 = os.environ.get("SOURCE_IDENTITY_SFH_TOKEN_SHA256", "")
SOURCE_IDENTITY_SFH_ACTOR_ID = os.environ.get("SOURCE_IDENTITY_SFH_ACTOR_ID", "")
# Usernames map to this internal email domain (must match the client).
INTERNAL_EMAIL_DOMAIN = os.environ.get("INTERNAL_EMAIL_DOMAIN", "costflow.local")
# Bootstrap admins: comma-separated GoTrue user ids that are always treated as
# admin even before any role is written (the first super_admin).
ADMIN_USER_IDS = {s.strip() for s in os.environ.get("ADMIN_USER_IDS", "").split(",") if s.strip()}

ADMIN_ROLES = {"admin", "super_admin"}
ASSIGNABLE_ROLES = {"editor", "guest", "special_editor"} | ADMIN_ROLES
GOTRUE = f"{SUPABASE_URL}/auth/v1"
REST = f"{SUPABASE_URL}/rest/v1"
REQUESTS_TABLE = "cloud_account_requests"
COMMON_WEAK_PASSWORDS = {
    "12345678",
    "password",
    "password1",
    "qwerty123",
    "admin123",
    "costflow",
    "costflow123",
    "letmein123",
}
EDIT_SCOPE_ACTION = "edit_scope"
IMPORT_PERMISSION_ACTIONS = {
    "import_source_data",
    "import_cost_code_dict",
    "import_project_master",
    "import_vendor_master",
    "import_project_area",
    "import_contract_scope",
    "import_contract_ledger",
    "import_budget",
}


def _bool_env(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "1" if default else "0").strip().lower()
    return raw in {"1", "true", "yes", "on"}


ADMIN_API_ENABLE_DOCS = _bool_env("ADMIN_API_ENABLE_DOCS", False)
ALLOW_PUBLIC_ACCOUNT_REQUESTS = _bool_env("ALLOW_PUBLIC_ACCOUNT_REQUESTS", False)
SENSITIVE_OPERATION_MAX_AGE_SECONDS = int(
    os.environ.get("SENSITIVE_OPERATION_MAX_AGE_SECONDS", "1800") or "1800"
)


app = FastAPI(title="CostFlow 管理助手", version="1.0")


def _disable_fastapi_docs() -> None:
    if ADMIN_API_ENABLE_DOCS:
        return
    blocked = {"/docs", "/redoc", "/openapi.json"}
    app.routes[:] = [route for route in app.routes if getattr(route, "path", "") not in blocked]
    app.openapi_url = None
    app.docs_url = None
    app.redoc_url = None


_disable_fastapi_docs()


def _svc_headers() -> dict[str, str]:
    """Headers carrying the master key — for privileged GoTrue admin calls."""
    return {
        "apikey": SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {SERVICE_ROLE_KEY}",
        "Content-Type": "application/json",
    }


async def current_user_by_id(
    user_id: str, *, transport: httpx.AsyncBaseTransport | None = None,
    require_explicit_scope: bool = False
) -> dict[str, Any]:
    """Internal current-identity reader; not an HTTP route or a session grant."""
    try:
        if type(user_id) is not str or str(uuid.UUID(user_id)) != user_id:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(400, detail={"code": "current_identity_id_invalid"}) from None
    if not SERVICE_ROLE_KEY:
        raise HTTPException(503, detail={"code": "current_identity_unavailable"})
    try:
        async with httpx.AsyncClient(
            timeout=15.0, follow_redirects=False, transport=transport
        ) as client:
            response = await client.get(
                f"{GOTRUE}/admin/users/{user_id}", headers=_svc_headers()
            )
    except httpx.HTTPError:
        raise HTTPException(503, detail={"code": "current_identity_unavailable"}) from None
    if response.status_code == 404:
        raise HTTPException(404, detail={"code": "current_identity_not_found"})
    if response.status_code != 200:
        raise HTTPException(503, detail={"code": "current_identity_unavailable"})
    try:
        data = response.json()
        if not isinstance(data, dict) or data.get("id") != user_id:
            raise ValueError()
        metadata = data.get("user_metadata")
        app_metadata = data.get("app_metadata")
        metadata = {} if metadata is None else metadata
        app_metadata = {} if app_metadata is None else app_metadata
        if not isinstance(metadata, dict) or not isinstance(app_metadata, dict):
            raise ValueError()
        role = app_metadata.get("role")
        org_id = app_metadata.get("org_id")
        projects = app_metadata.get("project_ids")
        projects = [] if projects is None else projects
        display_name = metadata.get("display_name")
        force_password_change = metadata.get("force_password_change", False)
        if (any(value is not None and type(value) is not str for value in (role, org_id, display_name))
                or type(force_password_change) is not bool
                or type(projects) is not list or any(type(value) is not str for value in projects)):
            raise ValueError()
        if require_explicit_scope:
            if not role or not org_id:
                raise ValueError()
            if role not in {"admin", "super_admin"} or org_id != "local":
                raise HTTPException(403, detail={"code": "source_identity_scope_denied"})
        role, org_id, display_name = role or "editor", org_id or "local", display_name or ""
        deleted_at = data.get("deleted_at")
        if deleted_at is not None and type(deleted_at) is not str:
            raise ValueError()
        banned_until = data.get("banned_until")
        if banned_until is not None:
            if type(banned_until) is not str:
                raise ValueError()
            ban = datetime.fromisoformat(banned_until[:-1] + "+00:00" if banned_until.endswith("Z") else banned_until)
            if ban.tzinfo is None or ban.utcoffset() is None:
                raise ValueError()
        else:
            ban = None
    except (ValueError, TypeError, OverflowError):
        raise HTTPException(503, detail={"code": "current_identity_response_invalid"}) from None
    # GoTrue's IsBanned compares now < banned_until; a past ban is not permanent.
    if deleted_at or ban is not None and _utcnow() < ban:
        raise HTTPException(403, detail={"code": "current_identity_inactive"})
    return {"user_id": user_id, "role": role, "display_name": display_name,
            "org_id": org_id, "project_ids": list(projects),
            "force_password_change": force_password_change}

class SourceIdentityReadRequest(BaseModel):
    model_config = {"extra": "forbid"}

    source_id: str
    org_id: str
    user_id: str

@app.post("/internal/source-identities/current")
async def read_current_source_identity(
    body: SourceIdentityReadRequest,
    read_token: str | None = Header(default=None, alias="X-CostFlow-Source-Identity-Token"),
) -> dict[str, Any]:
    """Read one current identity through a separate authenticated service boundary."""
    verifier = SOURCE_IDENTITY_READ_TOKEN_SHA256
    if (type(verifier) is not str or len(verifier) != 64
            or any(char not in "0123456789abcdef" for char in verifier)):
        raise HTTPException(503, detail={"code": "source_identity_reader_unconfigured"})
    if (type(read_token) is not str or len(read_token) != 64
            or any(char not in "0123456789abcdef" for char in read_token)
            or not hmac.compare_digest(hashlib.sha256(read_token.encode("ascii")).hexdigest(), verifier)):
        raise HTTPException(401, detail={"code": "source_identity_reader_unauthorized"})
    if body.source_id != "vendor_master" or body.org_id != "local":
        raise HTTPException(403, detail={"code": "source_identity_scope_denied"})
    user = await current_user_by_id(body.user_id)
    if user["org_id"] != body.org_id:
        raise HTTPException(403, detail={"code": "source_identity_scope_denied"})
    return {key: user[key] for key in
            ("user_id", "role", "org_id", "project_ids", "force_password_change")}


@app.post("/internal/source-identities/sfh/current")
async def read_current_sfh_identity(
    body: SourceIdentityReadRequest,
    read_token: str | None = Header(default=None, alias="X-CostFlow-Source-Identity-Token"),
) -> dict[str, Any]:
    """Verify the single configured import actor for contracts and native approvals."""
    import re

    verifier, actor = SOURCE_IDENTITY_SFH_TOKEN_SHA256, SOURCE_IDENTITY_SFH_ACTOR_ID
    try:
        if str(uuid.UUID(actor)) != actor:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(503, detail={"code": "source_identity_reader_unconfigured"}) from None
    if (not re.fullmatch("[0-9a-f]{64}", verifier)
            or hmac.compare_digest(verifier, SOURCE_IDENTITY_READ_TOKEN_SHA256)):
        raise HTTPException(503, detail={"code": "source_identity_reader_unconfigured"})
    if (type(read_token) is not str or not re.fullmatch("[0-9a-f]{64}", read_token)
            or not hmac.compare_digest(hashlib.sha256(read_token.encode("ascii")).hexdigest(), verifier)):
        raise HTTPException(401, detail={"code": "source_identity_reader_unauthorized"})
    if body.source_id not in {"sfh_contracts", "payment", "speed_lark"} or body.org_id != "local" or body.user_id != actor:
        raise HTTPException(403, detail={"code": "source_identity_scope_denied"})
    try:
        user = await current_user_by_id(actor, require_explicit_scope=True)
    except HTTPException as exc:
        detail = exc.detail
        if isinstance(detail, dict) and (exc.status_code, detail.get("code")) in {
            (404, "current_identity_not_found"), (403, "current_identity_inactive"),
            (403, "source_identity_scope_denied"),
        }:
            raise HTTPException(403, detail={"code": "sfh_current_actor_revoked"}) from None
        raise
    if (user["user_id"] != actor or user["org_id"] != "local"
            or user["role"] not in {"admin", "super_admin"} or user["force_password_change"]):
        raise HTTPException(403, detail={"code": "sfh_current_actor_revoked"})
    return {key: user[key] for key in
            ("user_id", "role", "org_id", "project_ids", "force_password_change")}


def _rest_headers(*, prefer: str = "") -> dict[str, str]:
    """Headers for PostgREST (the account-requests table). service_role bypasses
    RLS, so only this service — never applicants directly — touches the table."""
    h = _svc_headers()
    if prefer:
        h["Prefer"] = prefer
    return h


def username_to_email(username: str) -> str:
    u = (username or "").strip()
    if not u:
        return ""
    if "@" in u:
        return u.lower()
    return f"{u.lower()}@{INTERNAL_EMAIL_DOMAIN}"


def validate_password_policy(username: str, password: str) -> None:
    value = str(password or "")
    lowered = value.lower()
    normalized_username = str(username or "").strip().lower()
    if len(value) < 8:
        raise HTTPException(400, "password must be at least 8 characters")
    categories = sum(
        bool(check(value))
        for check in (
            lambda text: any(ch.islower() for ch in text),
            lambda text: any(ch.isupper() for ch in text),
            lambda text: any(ch.isdigit() for ch in text),
            lambda text: any(not ch.isalnum() for ch in text),
        )
    )
    if categories < 3:
        raise HTTPException(
            400,
            "password must include at least 3 of: lowercase, uppercase, digits, symbols",
        )
    if lowered in COMMON_WEAK_PASSWORDS:
        raise HTTPException(400, "password is too common")
    if normalized_username and normalized_username in lowered:
        raise HTTPException(400, "password must not contain the username")


def _force_password_change_metadata(meta: dict[str, Any] | None) -> dict[str, Any]:
    updated = dict(meta or {})
    updated["force_password_change"] = True
    updated["password_policy_version"] = "phase9a-strong-v1"
    return updated


def _simplify(user: dict[str, Any]) -> dict[str, Any]:
    """Project a GoTrue user record down to the fields the client UI shows."""
    meta = user.get("user_metadata") or {}
    appm = user.get("app_metadata") or {}
    email = user.get("email") or ""
    uid = user.get("id") or ""
    username = meta.get("username") or (email.split("@", 1)[0] if email else "")
    # Bootstrap admins (ADMIN_USER_IDS, e.g. the first owner) are effectively the
    # super-admins even before any role has been written — reflect that in both the
    # listing and the permission checks (require_admin reads this same field).
    role = appm.get("role") or ("super_admin" if uid in ADMIN_USER_IDS else "editor")
    raw_project_ids = appm.get("project_ids") or []
    project_ids = (
        [str(project_id) for project_id in raw_project_ids]
        if isinstance(raw_project_ids, list)
        else []
    )
    return {
        "user_id": uid,
        "username": username,
        "display_name": meta.get("display_name") or "",
        "department": meta.get("department") or "",
        "role": role,
        "org_id": str(appm.get("org_id") or "local"),
        "project_ids": project_ids,
        "active": not bool(user.get("banned_until")),
        "created_at": user.get("created_at") or "",
        "last_sign_in_at": user.get("last_sign_in_at") or "",
    }


async def require_admin(authorization: str | None = Header(default=None)) -> dict:
    """Verify the caller's login token and require an admin role.

    Returns the caller's (simplified) record on success; raises 401/403 otherwise.
    """
    if not SERVICE_ROLE_KEY:
        raise HTTPException(500, "服务器未配置 SERVICE_ROLE_KEY")
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "缺少登录令牌")
    token = authorization.split(" ", 1)[1].strip()
    async with httpx.AsyncClient(timeout=10.0) as cli:
        rsp = await cli.get(
            f"{GOTRUE}/user",
            headers={"apikey": SERVICE_ROLE_KEY, "Authorization": f"Bearer {token}"},
        )
    if rsp.status_code != 200:
        raise HTTPException(401, "登录令牌无效或已过期")
    user = rsp.json()
    caller = _simplify(user)
    is_admin = caller["user_id"] in ADMIN_USER_IDS or caller["role"] in ADMIN_ROLES
    if not is_admin:
        raise HTTPException(403, "需要管理员权限")
    return caller


def _bearer_token(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        return ""
    return authorization.split(" ", 1)[1].strip()


def _jwt_payload(token: str) -> dict[str, Any]:
    try:
        payload = token.split(".", 2)[1]
        padded = payload + "=" * (-len(payload) % 4)
        data = base64.urlsafe_b64decode(padded.encode("ascii"))
        decoded = json.loads(data.decode("utf-8"))
    except Exception:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _validate_recent_aal2(authorization: str | None, *, now: float | None = None) -> None:
    token = _bearer_token(authorization)
    claims = _jwt_payload(token)
    if claims.get("aal") != "aal2":
        raise HTTPException(403, "recent MFA verification is required for this operation")
    try:
        issued_at = int(claims.get("iat") or 0)
    except (TypeError, ValueError):
        issued_at = 0
    current = float(time.time() if now is None else now)
    if issued_at <= 0 or current - issued_at > SENSITIVE_OPERATION_MAX_AGE_SECONDS:
        raise HTTPException(403, "recent MFA verification has expired")


async def require_sensitive_admin(
    authorization: str | None = Header(default=None),
) -> dict:
    caller = await require_admin(authorization)
    _validate_recent_aal2(authorization)
    return caller


# --- request bodies ----------------------------------------------------------


class CreateUserBody(BaseModel):
    username: str
    password: str = Field(min_length=8)
    display_name: str = ""
    department: str = ""
    role: str = "editor"


class PasswordBody(BaseModel):
    new_password: str = Field(min_length=8)


class RoleBody(BaseModel):
    role: str


class ActiveBody(BaseModel):
    active: bool


# --- endpoints ---------------------------------------------------------------


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "configured": bool(SERVICE_ROLE_KEY)}


@app.get("/admin/users")
async def list_users(_: dict = Depends(require_admin)) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=15.0) as cli:
        rsp = await cli.get(f"{GOTRUE}/admin/users", headers=_svc_headers())
    if rsp.status_code != 200:
        raise HTTPException(rsp.status_code, f"列出用户失败: {rsp.text}")
    data = rsp.json()
    users = data.get("users", data) if isinstance(data, dict) else data
    return {"users": [_simplify(u) for u in users]}


async def _create_gotrue_user(
    username: str, password: str, display_name: str, department: str, role: str
) -> dict:
    """Create a GoTrue user (shared by direct create + request approval)."""
    email = username_to_email(username)
    if not email:
        raise HTTPException(400, "用户名不能为空")
    validate_password_policy(username, password)
    if role not in ASSIGNABLE_ROLES:
        raise HTTPException(400, "未知角色")
    payload = {
        "email": email,
        "password": password,
        "email_confirm": True,  # internal email, no real inbox to confirm
        "user_metadata": _force_password_change_metadata(
            {
                "username": (username or "").strip(),
                "display_name": (display_name or "").strip(),
                "department": (department or "").strip(),
            }
        ),
        "app_metadata": {"role": role},
    }
    async with httpx.AsyncClient(timeout=15.0) as cli:
        rsp = await cli.post(f"{GOTRUE}/admin/users", headers=_svc_headers(), json=payload)
    if rsp.status_code not in (200, 201):
        raise HTTPException(rsp.status_code, f"建号失败: {rsp.text}")
    return _simplify(rsp.json())


@app.post("/admin/users")
async def create_user(body: CreateUserBody, _: dict = Depends(require_sensitive_admin)) -> dict:
    return await _create_gotrue_user(
        body.username, body.password, body.display_name, body.department, body.role
    )


async def _update_user(user_id: str, attrs: dict[str, Any]) -> dict:
    async with httpx.AsyncClient(timeout=15.0) as cli:
        rsp = await cli.put(f"{GOTRUE}/admin/users/{user_id}", headers=_svc_headers(), json=attrs)
    if rsp.status_code != 200:
        raise HTTPException(rsp.status_code, f"更新失败: {rsp.text}")
    return _simplify(rsp.json())


async def _record_operator_recovery_audit(
    cli: httpx.AsyncClient,
    *,
    user_id: str,
    operator: str,
    reason: str,
    operation_id: str,
    diagnostics_id: str,
    outcome: str,
) -> None:
    payload = {
        "diagnostics_id": diagnostics_id,
        "operation_id": operation_id,
        "user_id": user_id,
        "event_type": "security",
        "severity": "info" if outcome in {"requested", "succeeded"} else "error",
        "message": "admin.break_glass_password",
        "context": {
            "audit_category": "admin",
            "action": "break_glass_password",
            "operator": operator,
            "reason": reason,
            "outcome": outcome,
        },
    }
    response = await cli.post(
        f"{REST}/business_diagnostics_events",
        headers=_rest_headers(prefer="return=minimal"),
        json=payload,
    )
    if response.status_code not in {200, 201, 204}:
        raise RuntimeError("operator recovery audit is unavailable")


async def operator_break_glass_password(
    *,
    username: str,
    temporary_password: str,
    operator: str,
    reason: str,
) -> dict[str, str | bool]:
    """Recover one administrator through a local operator-only command.

    The temporary password is accepted only in memory and is never returned or
    written to logs. There is intentionally no FastAPI route for this operation.
    """
    clean_username = str(username or "").strip()
    clean_operator = str(operator or "").strip()
    clean_reason = str(reason or "").strip()
    if not SERVICE_ROLE_KEY:
        raise RuntimeError("service-role authority is unavailable")
    if not clean_username or not clean_operator or not clean_reason:
        raise ValueError("username, operator, and reason are required")
    validate_password_policy(clean_username, temporary_password)
    operation_id = f"break-glass-{uuid.uuid4().hex}"
    diagnostics_id = uuid.uuid4().hex
    async with httpx.AsyncClient(timeout=20.0) as cli:
        listed = await cli.get(f"{GOTRUE}/admin/users", headers=_svc_headers())
        if listed.status_code != 200:
            raise RuntimeError("operator recovery could not read the user directory")
        data = listed.json()
        users = data.get("users", data) if isinstance(data, dict) else data
        matches = [
            user
            for user in (users if isinstance(users, list) else [])
            if str((user.get("user_metadata") or {}).get("username") or "").casefold()
            == clean_username.casefold()
            or str(user.get("email") or "").casefold()
            == username_to_email(clean_username).casefold()
        ]
        if len(matches) != 1:
            raise RuntimeError("operator recovery requires one exact user identity")
        user = matches[0]
        user_id = str(user.get("id") or "").strip()
        role = str((user.get("app_metadata") or {}).get("role") or "").strip()
        if not user_id or role not in ADMIN_ROLES:
            raise RuntimeError("operator recovery target is not an administrator")
        await _record_operator_recovery_audit(
            cli,
            user_id=user_id,
            operator=clean_operator,
            reason=clean_reason,
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
            outcome="requested",
        )
        security = await cli.post(
            f"{REST}/business_user_security",
            headers=_rest_headers(prefer="resolution=merge-duplicates,return=minimal"),
            params={"on_conflict": "user_id"},
            json={"user_id": user_id, "force_password_change": True},
        )
        if security.status_code not in {200, 201, 204}:
            raise RuntimeError("operator recovery security state could not be persisted")
        now = _utc_iso()
        revoked = await cli.patch(
            f"{REST}/cloud_sessions",
            headers=_rest_headers(prefer="return=minimal"),
            params={"user_id": f"eq.{user_id}", "revoked_at": "is.null"},
            json={
                "revoked_at": now,
                "revoked_by": clean_operator,
                "revoked_reason": "operator_break_glass_password",
                "last_seen_at": now,
            },
        )
        if revoked.status_code not in {200, 204}:
            raise RuntimeError("operator recovery could not revoke existing sessions")
        metadata = _force_password_change_metadata(user.get("user_metadata") or {})
        metadata["break_glass_recovery"] = True
        changed = await cli.put(
            f"{GOTRUE}/admin/users/{user_id}",
            headers=_svc_headers(),
            json={"password": temporary_password, "user_metadata": metadata},
        )
        if changed.status_code != 200:
            raise RuntimeError("operator recovery password update failed")
        auth_audit = await cli.post(
            f"{REST}/business_auth_audit",
            headers=_rest_headers(prefer="return=minimal"),
            json={
                "user_id": user_id,
                "event_type": "operator_break_glass_password",
                "operation_id": operation_id,
                "diagnostics_id": diagnostics_id,
            },
        )
        if auth_audit.status_code not in {200, 201, 204}:
            raise RuntimeError("operator recovery auth audit could not be persisted")
        await _record_operator_recovery_audit(
            cli,
            user_id=user_id,
            operator=clean_operator,
            reason=clean_reason,
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
            outcome="succeeded",
        )
    return {
        "ok": True,
        "user_id": user_id,
        "operation_id": operation_id,
        "diagnostics_id": diagnostics_id,
    }


@app.post("/admin/users/{user_id}/password")
async def reset_password(
    user_id: str, body: PasswordBody, _: dict = Depends(require_sensitive_admin)
) -> dict:
    async with httpx.AsyncClient(timeout=15.0) as cli:
        got = await cli.get(f"{GOTRUE}/admin/users/{user_id}", headers=_svc_headers())
    if got.status_code != 200:
        raise HTTPException(got.status_code, f"鎵句笉鍒扮敤鎴? {got.text}")
    user = got.json()
    username = str((user.get("user_metadata") or {}).get("username") or "")
    validate_password_policy(username, body.new_password)
    return await _update_user(
        user_id,
        {
            "password": body.new_password,
            "user_metadata": _force_password_change_metadata(user.get("user_metadata") or {}),
        },
    )


@app.post("/admin/users/{user_id}/role")
async def set_role(
    user_id: str, body: RoleBody, caller: dict = Depends(require_sensitive_admin)
) -> dict:
    if body.role not in ({"editor", "guest", "special_editor"} | ADMIN_ROLES):
        raise HTTPException(400, "未知角色")
    # Only a super_admin may grant/revoke admin-level roles.
    if body.role in ADMIN_ROLES and caller["role"] != "super_admin":
        raise HTTPException(403, "只有超级管理员可以设置管理员角色")
    return await _update_user(user_id, {"app_metadata": {"role": body.role}})


@app.post("/admin/users/{user_id}/active")
async def set_active(
    user_id: str, body: ActiveBody, _: dict = Depends(require_sensitive_admin)
) -> dict:
    # Ban = disable login; empty ban duration = re-enable.
    ban = "none" if body.active else "876000h"  # ~100 years
    return await _update_user(user_id, {"ban_duration": ban})


class ProfileBody(BaseModel):
    display_name: str = ""
    department: str = ""
    role: str = ""  # empty = leave role unchanged


class PermissionProfileBody(BaseModel):
    edit_scope_project_ids: list[str] = Field(default_factory=list)
    edit_scope_project_types: list[str] = Field(default_factory=list)
    import_denies: list[str] = Field(default_factory=list)


@app.post("/admin/users/{user_id}/profile")
async def update_profile(
    user_id: str, body: ProfileBody, caller: dict = Depends(require_sensitive_admin)
) -> dict:
    """Edit a user's name / department (and optionally role) in one go — what the
    double-click "编辑资料" dialog calls. Merges user_metadata so username is kept."""
    async with httpx.AsyncClient(timeout=15.0) as cli:
        got = await cli.get(f"{GOTRUE}/admin/users/{user_id}", headers=_svc_headers())
    if got.status_code != 200:
        raise HTTPException(got.status_code, f"找不到用户: {got.text}")
    meta = dict(got.json().get("user_metadata") or {})
    meta["display_name"] = body.display_name.strip()
    meta["department"] = body.department.strip()
    attrs: dict[str, Any] = {"user_metadata": meta}
    role = (body.role or "").strip()
    if role:
        if role not in ASSIGNABLE_ROLES:
            raise HTTPException(400, "未知角色")
        if role in ADMIN_ROLES and caller["role"] != "super_admin":
            raise HTTPException(403, "只有超级管理员可以设置管理员角色")
        attrs["app_metadata"] = {"role": role}
    return await _update_user(user_id, attrs)


def _utc_iso() -> str:
    return datetime.now(UTC).isoformat()


def _clean_values(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values or []:
        clean = str(value or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def _permission_rule_row(
    *,
    user_id: str,
    action: str,
    effect: str,
    scope_type: str = "global",
    scope_value: str = "",
) -> dict[str, Any]:
    now = _utc_iso()
    return {
        "id": str(uuid.uuid4()),
        "org_id": "local",
        "subject_type": "user",
        "subject_id": str(user_id or "").strip(),
        "scope_type": str(scope_type or "global").strip() or "global",
        "scope_value": str(scope_value or "").strip(),
        "action": str(action or "").strip(),
        "effect": str(effect or "allow").strip() or "allow",
        "created_at": now,
        "updated_at": now,
        "revision": 1,
        "is_deleted": 0,
        "deleted_at": None,
    }


async def _permission_rows_for_user(user_id: str) -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=15.0) as cli:
        rsp = await cli.get(
            f"{REST}/cloud_permission_rules",
            headers=_rest_headers(),
            params={
                "select": "id,action,effect,scope_type,scope_value,updated_at",
                "org_id": "eq.local",
                "subject_type": "eq.user",
                "subject_id": f"eq.{user_id}",
                "is_deleted": "eq.0",
                "order": "action.asc,scope_type.asc,scope_value.asc",
            },
        )
    if rsp.status_code != 200:
        raise HTTPException(rsp.status_code, f"璇诲彇鏉冮檺瑙勫垯澶辫触: {rsp.text}")
    rows = rsp.json()
    return rows if isinstance(rows, list) else []


@app.get("/admin/users/{user_id}/permission-rules")
async def list_permission_rules(user_id: str, _: dict = Depends(require_admin)) -> dict[str, Any]:
    return {"rules": await _permission_rows_for_user(user_id)}


@app.post("/admin/users/{user_id}/permission-profile")
async def replace_permission_profile(
    user_id: str,
    body: PermissionProfileBody,
    _: dict = Depends(require_sensitive_admin),
) -> dict[str, Any]:
    user_id = str(user_id or "").strip()
    if not user_id:
        raise HTTPException(400, "user_id is required")
    project_ids = _clean_values(body.edit_scope_project_ids)
    project_types = _clean_values(body.edit_scope_project_types)
    import_denies = _clean_values(body.import_denies)
    unknown_imports = sorted(set(import_denies) - IMPORT_PERMISSION_ACTIONS)
    if unknown_imports:
        raise HTTPException(400, f"unknown import permission action: {', '.join(unknown_imports)}")

    actions = sorted({EDIT_SCOPE_ACTION, *IMPORT_PERMISSION_ACTIONS})
    now = _utc_iso()
    async with httpx.AsyncClient(timeout=15.0) as cli:
        deleted = await cli.patch(
            f"{REST}/cloud_permission_rules",
            headers=_rest_headers(prefer="return=minimal"),
            params={
                "org_id": "eq.local",
                "subject_type": "eq.user",
                "subject_id": f"eq.{user_id}",
                "action": "in.(" + ",".join(actions) + ")",
                "is_deleted": "eq.0",
            },
            json={"is_deleted": 1, "deleted_at": now, "updated_at": now},
        )
        if deleted.status_code not in (200, 204):
            raise HTTPException(deleted.status_code, f"鏇存柊鏉冮檺瑙勫垯澶辫触: {deleted.text}")

        rows: list[dict[str, Any]] = []
        rows.extend(
            _permission_rule_row(
                user_id=user_id,
                action=EDIT_SCOPE_ACTION,
                effect="allow",
                scope_type="project",
                scope_value=project_id,
            )
            for project_id in project_ids
        )
        rows.extend(
            _permission_rule_row(
                user_id=user_id,
                action=EDIT_SCOPE_ACTION,
                effect="allow",
                scope_type="project_type",
                scope_value=project_type,
            )
            for project_type in project_types
        )
        rows.extend(
            _permission_rule_row(user_id=user_id, action=action, effect="deny")
            for action in import_denies
        )
        if rows:
            inserted = await cli.post(
                f"{REST}/cloud_permission_rules",
                headers=_rest_headers(prefer="return=representation"),
                json=rows,
            )
            if inserted.status_code not in (200, 201):
                raise HTTPException(
                    inserted.status_code,
                    f"鍐欏叆鏉冮檺瑙勫垯澶辫触: {inserted.text}",
                )
            inserted_rows = inserted.json()
        else:
            inserted_rows = []
    return {
        "ok": True,
        "user_id": user_id,
        "rules": inserted_rows if isinstance(inserted_rows, list) else rows,
    }


# --- account requests (注册申请: public submit + admin approve/reject) -------


class AccountRequestBody(BaseModel):
    username: str
    display_name: str = ""
    department: str = ""
    note: str = ""


class ApproveBody(BaseModel):
    password: str = Field(min_length=8)
    role: str = "editor"


@app.post("/account-requests")
async def submit_account_request(body: AccountRequestBody) -> dict:
    """PUBLIC — an un-logged-in person asks for an account. Stored server-side so
    the admin (on any machine) can review it. No auth (the caller has no account
    yet); validated + de-duplicated against pending rows."""
    if not ALLOW_PUBLIC_ACCOUNT_REQUESTS:
        raise HTTPException(404, "account requests are disabled for Phase 9A")
    username = (body.username or "").strip()
    if not username:
        raise HTTPException(400, "请填写用户名")
    async with httpx.AsyncClient(timeout=15.0) as cli:
        # Reject a duplicate pending request for the same username.
        existing = await cli.get(
            f"{REST}/{REQUESTS_TABLE}",
            headers=_rest_headers(),
            params={"select": "id", "username": f"eq.{username}", "status": "eq.pending"},
        )
        if existing.status_code == 200 and existing.json():
            raise HTTPException(409, "该用户名已提交过申请，请等待管理员审核")
        rsp = await cli.post(
            f"{REST}/{REQUESTS_TABLE}",
            headers=_rest_headers(prefer="return=minimal"),
            json={
                "username": username,
                "display_name": (body.display_name or "").strip(),
                "department": (body.department or "").strip(),
                "note": (body.note or "").strip(),
                "status": "pending",
            },
        )
    if rsp.status_code not in (200, 201):
        raise HTTPException(rsp.status_code, f"提交失败: {rsp.text}")
    return {"ok": True}


@app.get("/account-requests")
async def list_account_requests(_: dict = Depends(require_admin)) -> dict:
    """ADMIN — list pending account requests, oldest first."""
    async with httpx.AsyncClient(timeout=15.0) as cli:
        rsp = await cli.get(
            f"{REST}/{REQUESTS_TABLE}",
            headers=_rest_headers(),
            params={"status": "eq.pending", "order": "created_at.asc"},
        )
    if rsp.status_code != 200:
        raise HTTPException(rsp.status_code, f"读取申请失败: {rsp.text}")
    return {"requests": rsp.json()}


async def _set_request_status(req_id: str, status: str, decided_by: str) -> dict:
    async with httpx.AsyncClient(timeout=15.0) as cli:
        rsp = await cli.patch(
            f"{REST}/{REQUESTS_TABLE}",
            headers=_rest_headers(prefer="return=representation"),
            params={"id": f"eq.{req_id}"},
            json={"status": status, "decided_by": decided_by},
        )
    if rsp.status_code != 200:
        raise HTTPException(rsp.status_code, f"更新申请失败: {rsp.text}")
    rows = rsp.json()
    if not rows:
        raise HTTPException(404, "找不到该申请（可能已被处理）")
    return rows[0]


@app.post("/account-requests/{req_id}/approve")
async def approve_account_request(
    req_id: str, body: ApproveBody, caller: dict = Depends(require_sensitive_admin)
) -> dict:
    """ADMIN — approve: create the account with an initial password, mark approved."""
    if body.role in ADMIN_ROLES and caller["role"] != "super_admin":
        raise HTTPException(403, "只有超级管理员可以批准管理员角色")
    # Read the pending request.
    async with httpx.AsyncClient(timeout=15.0) as cli:
        got = await cli.get(
            f"{REST}/{REQUESTS_TABLE}",
            headers=_rest_headers(),
            params={"id": f"eq.{req_id}", "limit": "1"},
        )
    if got.status_code != 200 or not got.json():
        raise HTTPException(404, "找不到该申请")
    req = got.json()[0]
    if req.get("status") != "pending":
        raise HTTPException(409, "该申请已被处理")
    user = await _create_gotrue_user(
        req["username"],
        body.password,
        req.get("display_name") or "",
        req.get("department") or "",
        body.role,
    )
    await _set_request_status(req_id, "approved", caller.get("username") or "")
    return {"ok": True, "user": user}


@app.post("/account-requests/{req_id}/reject")
async def reject_account_request(
    req_id: str, caller: dict = Depends(require_sensitive_admin)
) -> dict:
    """ADMIN — reject a pending request."""
    await _set_request_status(req_id, "rejected", caller.get("username") or "")
    return {"ok": True}


# --- online sessions / device tracking (在线用户) --------------------------

SESSION_ONLINE_SECONDS = 180  # last_seen within this window = "online"
SESSION_LIST_WINDOW_SECONDS = 1800  # only list sessions seen within this window
SESSION_MAX_ABSOLUTE_AGE_SECONDS = 7 * 24 * 60 * 60
SESSIONS_TABLE = "cloud_sessions"


def _utcnow():
    from datetime import UTC, datetime

    return datetime.now(UTC)


def _session_exceeded_absolute_age(login_at: object, *, now=None) -> bool:
    """Fail closed when an existing session is older than seven days."""
    from datetime import UTC, datetime, timedelta

    if not login_at:
        return True
    try:
        parsed = datetime.fromisoformat(str(login_at).replace("Z", "+00:00"))
    except ValueError:
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    current = now or _utcnow()
    return current - parsed.astimezone(UTC) > timedelta(
        seconds=SESSION_MAX_ABSOLUTE_AGE_SECONDS
    )


async def require_user(authorization: str | None = Header(default=None)) -> dict:
    """Verify the caller's login token (ANY active user, not only admins) — for
    heartbeat / ending one's own session."""
    if not SERVICE_ROLE_KEY:
        raise HTTPException(500, "服务器未配置 SERVICE_ROLE_KEY")
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "缺少登录令牌")
    token = authorization.split(" ", 1)[1].strip()
    try:
        async with httpx.AsyncClient(timeout=10.0) as cli:
            rsp = await cli.get(
                f"{GOTRUE}/user",
                headers={"apikey": SERVICE_ROLE_KEY, "Authorization": f"Bearer {token}"},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "auth_backend_unavailable",
                "message": f"authentication backend unavailable: {exc}",
            },
        ) from exc
    # A busy/timed-out identity provider has not rejected the user's token.
    if rsp.status_code in {408, 425, 429} or rsp.status_code >= 500:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "auth_backend_unavailable",
                "message": f"authentication backend returned HTTP {rsp.status_code}",
            },
        )
    if rsp.status_code != 200:
        raise HTTPException(
            status_code=401,
            detail={"code": "invalid_token", "message": "login token is invalid or expired"},
        )
    return _simplify(rsp.json())


class HeartbeatBody(BaseModel):
    session_id: str
    device_name: str = ""
    machine_id: str = ""
    app_version: str = ""


class EndSessionBody(BaseModel):
    session_id: str


@app.post("/sessions/heartbeat")
async def session_heartbeat(body: HeartbeatBody, caller: dict = Depends(require_user)) -> dict:
    """Upsert this running instance's session row (called every ~60s while open).
    Returns how many OTHER sessions of the same user are currently online."""
    from datetime import timedelta

    now = _utcnow()
    row = {
        "session_id": body.session_id,
        "user_id": caller["user_id"],
        "username": caller.get("username") or "",
        "device_name": body.device_name,
        "machine_id": body.machine_id,
        "app_version": body.app_version,
        "last_seen_at": now.isoformat(),
    }
    try:
        async with httpx.AsyncClient(timeout=15.0) as cli:
            existing = await cli.get(
                f"{REST}/{SESSIONS_TABLE}",
                headers=_rest_headers(),
                params={
                    "select": "session_id,revoked_at,login_at",
                    "session_id": f"eq.{body.session_id}",
                    "user_id": f"eq.{caller['user_id']}",
                },
            )
            if existing.status_code >= 500:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "session_backend_unavailable",
                        "message": "session store is temporarily unavailable",
                    },
                )
            if existing.status_code != 200:
                raise HTTPException(
                    status_code=existing.status_code,
                    detail={
                        "code": "session_heartbeat_rejected",
                        "message": "session state could not be verified",
                    },
                )
            rows = existing.json()
            if rows and rows[0].get("revoked_at"):
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "session_revoked",
                        "message": "session was revoked by an administrator",
                    },
                )
            if rows and _session_exceeded_absolute_age(rows[0].get("login_at"), now=now):
                raise HTTPException(
                    status_code=401,
                    detail={
                        "code": "session_expired",
                        "message": "session exceeded the seven day absolute age limit",
                    },
                )
            up = await cli.post(
                f"{REST}/{SESSIONS_TABLE}",
                headers=_rest_headers(prefer="resolution=merge-duplicates,return=minimal"),
                json=row,
            )
            if up.status_code not in (200, 201, 204):
                if up.status_code >= 500:
                    raise HTTPException(
                        status_code=503,
                        detail={
                            "code": "session_backend_unavailable",
                            "message": "session heartbeat is temporarily unavailable",
                        },
                    )
                raise HTTPException(
                    status_code=up.status_code,
                    detail={
                        "code": "session_heartbeat_rejected",
                        "message": "session heartbeat was rejected",
                    },
                )
            since = (now - timedelta(seconds=SESSION_ONLINE_SECONDS)).isoformat()
            others = await cli.get(
                f"{REST}/{SESSIONS_TABLE}",
                headers=_rest_headers(),
                params={
                    "select": "session_id,device_name",
                    "user_id": f"eq.{caller['user_id']}",
                    "session_id": f"neq.{body.session_id}",
                    "last_seen_at": f"gte.{since}",
                },
            )
            if others.status_code >= 500:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "session_backend_unavailable",
                        "message": "session presence is temporarily unavailable",
                    },
                )
            if others.status_code != 200:
                raise HTTPException(
                    status_code=others.status_code,
                    detail={
                        "code": "session_heartbeat_rejected",
                        "message": "session presence could not be verified",
                    },
                )
    except HTTPException:
        raise
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "session_backend_unavailable",
                "message": f"session backend unavailable: {exc}",
            },
        ) from exc
    rows = others.json()
    return {
        "ok": True,
        "active": True,
        "user_id": str(caller["user_id"]),
        "org_id": str(caller.get("org_id") or "local"),
        "project_ids": list(caller.get("project_ids") or []),
        "others_online": len(rows),
        "other_devices": [r.get("device_name") or "" for r in rows],
    }


@app.post("/sessions/end")
async def session_end(body: EndSessionBody, caller: dict = Depends(require_user)) -> dict:
    """Remove one's own session (on logout / app close)."""
    async with httpx.AsyncClient(timeout=10.0) as cli:
        await cli.delete(
            f"{REST}/{SESSIONS_TABLE}",
            headers=_rest_headers(),
            params={
                "session_id": f"eq.{body.session_id}",
                "user_id": f"eq.{caller['user_id']}",
            },
        )
    return {"ok": True}


@app.get("/sessions")
async def list_sessions(_: dict = Depends(require_admin)) -> dict:
    """ADMIN — list recent sessions (device/user/version/time) with an online flag."""
    from datetime import datetime, timedelta

    now = _utcnow()
    since = (now - timedelta(seconds=SESSION_LIST_WINDOW_SECONDS)).isoformat()
    async with httpx.AsyncClient(timeout=15.0) as cli:
        rsp = await cli.get(
            f"{REST}/{SESSIONS_TABLE}",
            headers=_rest_headers(),
            params={"last_seen_at": f"gte.{since}", "order": "last_seen_at.desc"},
        )
    if rsp.status_code != 200:
        raise HTTPException(rsp.status_code, f"读取会话失败: {rsp.text}")
    online_since = now - timedelta(seconds=SESSION_ONLINE_SECONDS)
    out = []
    for r in rsp.json():
        is_online = False
        try:
            last = (r.get("last_seen_at") or "").replace("Z", "+00:00")
            is_online = datetime.fromisoformat(last) >= online_since
        except Exception:
            is_online = False
        out.append({**r, "online": is_online})
    return {"sessions": out}


@app.post("/sessions/{session_id}/force-offline")
async def force_offline(session_id: str, admin: dict = Depends(require_sensitive_admin)) -> dict:
    """ADMIN — revoke a session so it cannot keep using business APIs."""
    now = _utcnow().isoformat()
    async with httpx.AsyncClient(timeout=10.0) as cli:
        rsp = await cli.patch(
            f"{REST}/{SESSIONS_TABLE}",
            headers=_rest_headers(),
            params={"session_id": f"eq.{session_id}"},
            json={
                "revoked_at": now,
                "revoked_by": admin.get("user_id") or admin.get("username") or "admin",
                "revoked_reason": "admin_force_offline",
                "last_seen_at": now,
            },
        )
        if rsp.status_code not in (200, 204):
            raise HTTPException(rsp.status_code, f"revoke session failed: {rsp.text}")
    return {"ok": True}


def _operator_cli() -> int:
    """Run local-only Admin operator commands without exposing a web route."""
    import argparse
    import asyncio
    import getpass

    parser = argparse.ArgumentParser(prog="python -m admin_service.app")
    commands = parser.add_subparsers(dest="command", required=True)
    recover = commands.add_parser("break-glass-password")
    recover.add_argument("--username", required=True)
    recover.add_argument("--operator", required=True)
    recover.add_argument("--reason", required=True)
    args = parser.parse_args()
    if args.command != "break-glass-password":
        return 2
    first = getpass.getpass("Temporary password: ")
    second = getpass.getpass("Confirm temporary password: ")
    if not first or first != second:
        print("Operator recovery rejected: passwords did not match.")
        return 2
    try:
        result = asyncio.run(
            operator_break_glass_password(
                username=args.username,
                temporary_password=first,
                operator=args.operator,
                reason=args.reason,
            )
        )
    finally:
        first = ""
        second = ""
    print(
        json.dumps(
            {
                "ok": bool(result.get("ok")),
                "user_id": result.get("user_id", ""),
                "operation_id": result.get("operation_id", ""),
                "diagnostics_id": result.get("diagnostics_id", ""),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(_operator_cli())
