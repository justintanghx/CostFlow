"""International Lark OAuth and directory proof; credentials never leave this server."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode, urlsplit

import httpx

from .auth import AuthBackendUnavailable, AuthError

LARK_ORIGIN = "https://open.larksuite.com"
LARK_AUTHORIZE_ORIGIN = "https://accounts.larksuite.com"
PENDING_ROLE = "pending_permissions"


def lark_error(code: str, *, unavailable: bool = False) -> AuthError:
    error = AuthBackendUnavailable if unavailable else AuthError
    return error(
        "Lark identity could not be verified", code=code, status_code=503 if unavailable else 401
    )


@dataclass(frozen=True)
class DepartmentGrant:
    department_ids: tuple[str, ...]
    role: str
    project_ids: tuple[str, ...]
    organization_read: bool = False


@dataclass(frozen=True)
class CostDepartmentPolicy:
    cost_department_id: str
    editor_project_ids: tuple[str, ...]
    organization_read: bool = False

    def __post_init__(self) -> None:
        if (
            not isinstance(self.cost_department_id, str)
            or not self.cost_department_id.strip()
            or self.cost_department_id != self.cost_department_id.strip()
            or not isinstance(self.editor_project_ids, tuple)
            or not self.editor_project_ids
            or any(not isinstance(value, str) or not value.strip() for value in self.editor_project_ids)
            or self.organization_read is not True
        ):
            raise ValueError(
                "Cost policy requires a verified department ID, explicit editor projects and organization read approval"
            )


@dataclass(frozen=True)
class LarkSettings:
    app_id: str
    app_secret: str = field(repr=False)
    tenant_key: str
    org_id: str
    redirect_uri: str
    scopes: tuple[str, ...] = ()
    grants: tuple[DepartmentGrant, ...] = ()
    transaction_seconds: int = 300
    session_seconds: int = 3600
    cost_policy: CostDepartmentPolicy | None = None

    def __post_init__(self) -> None:
        callback = urlsplit(self.redirect_uri)
        if (
            not all((self.app_id, self.app_secret, self.tenant_key, self.org_id))
            or callback.scheme != "https"
            or not callback.netloc
            or callback.username
            or callback.query
            or callback.fragment
            or not callback.path.endswith("/auth/lark/callback")
        ):
            raise ValueError(
                "Lark requires explicit app, tenant, org and HTTPS callback"
            )
        if self.scopes != ():
            # authen/v1/user_info requires no user scopes. Directory proof uses app scopes.
            raise ValueError("This Lark sign-in flow does not support additional user scopes")
        if not 30 <= self.transaction_seconds <= 600 or not 60 <= self.session_seconds <= 3600:
            raise ValueError("Lark transaction/session lifetime is outside the supported bound")
        if self.cost_policy is not None and (
            not isinstance(self.cost_policy, CostDepartmentPolicy) or self.grants
        ):
            raise ValueError("Cost policy cannot be combined with exact department grants")
        seen = set()
        for grant in self.grants:
            key = frozenset(grant.department_ids)
            if (
                not key
                or len(key) != len(grant.department_ids)
                or "" in key
                or key in seen
                or grant.role not in {"guest", "editor", "special_editor"}
                or not grant.project_ids
                or any(not isinstance(value, str) or not value for value in grant.project_ids)
                or not isinstance(grant.organization_read, bool)
            ):
                raise ValueError(
                    "Lark grants require a unique exact department set, existing non-admin role and explicit projects"
                )
            seen.add(key)

    @classmethod
    def from_env(cls) -> LarkSettings:
        # No OAuth user scope is needed; backend app scopes remain separately approved.
        grants = json.loads(os.environ.get("LARK_DEPARTMENT_GRANTS_JSON", "[]"))
        if not isinstance(grants, list):
            raise ValueError("LARK_DEPARTMENT_GRANTS_JSON must be a list")
        policy = json.loads(os.environ.get("LARK_COST_DEPARTMENT_POLICY_JSON", "null"))
        if policy is not None and (
            not isinstance(policy, dict)
            or set(policy) != {"cost_department_id", "editor_project_ids", "organization_read"}
            or not isinstance(policy["editor_project_ids"], list)
        ):
            raise ValueError(
                "LARK_COST_DEPARTMENT_POLICY_JSON requires department ID, editor projects and organization read approval"
            )
        return cls(
            app_id=os.environ.get("LARK_APP_ID", "").strip(),
            app_secret=os.environ.get("LARK_APP_SECRET", "").strip(),
            tenant_key=os.environ.get("LARK_TENANT_KEY", "").strip(),
            org_id=os.environ.get("LARK_ORG_ID", "").strip(),
            redirect_uri=os.environ.get("LARK_REDIRECT_URI", "").strip(),
            scopes=tuple(os.environ.get("LARK_LOGIN_SCOPES", "").split()),
            grants=tuple(
                DepartmentGrant(
                    tuple(row["department_ids"]),
                    row["role"],
                    tuple(row["project_ids"]),
                    row.get("organization_read", False),
                )
                for row in grants
            ),
            cost_policy=CostDepartmentPolicy(
                policy["cost_department_id"],
                tuple(policy["editor_project_ids"]),
                policy["organization_read"],
            ) if policy is not None else None,
        )


@dataclass(frozen=True)
class LarkIdentity:
    tenant_key: str
    app_id: str
    open_id: str

    def values(self) -> dict[str, str]:
        return {
            "provider": "lark",
            "tenant_key": self.tenant_key,
            "app_id": self.app_id,
            "open_id": self.open_id,
        }


@dataclass(frozen=True)
class LarkEmployee:
    identity: LarkIdentity
    department_ids: tuple[str, ...]
    display_name: str = ""


class LarkProvider:
    def __init__(self, settings: LarkSettings, *, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self.client = client or httpx.AsyncClient(
            timeout=10, follow_redirects=False, trust_env=False
        )
        self._owns_client = client is None

    async def close(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    def authorize_url(self, state: str, verifier: str) -> str:
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        return (
            LARK_AUTHORIZE_ORIGIN
            + "/open-apis/authen/v1/authorize?"
            + urlencode(
                {
                    "client_id": self.settings.app_id,
                    "redirect_uri": self.settings.redirect_uri,
                    "response_type": "code",
                    "state": state,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                }
            )
        )

    async def _json(self, method: str, path: str, **kwargs) -> dict:
        try:
            response = await self.client.request(method, LARK_ORIGIN + path, **kwargs)
            if response.status_code in {408, 429} or response.status_code >= 500:
                raise lark_error("lark_unavailable", unavailable=True)
            if response.status_code != 200:
                raise lark_error("lark_proof_rejected")
            data = response.json()
            if not isinstance(data, dict) or data.get("code", 0) != 0 or data.get("error"):
                raise lark_error("lark_proof_rejected")
            return data
        except (httpx.HTTPError, ValueError, TypeError):
            # Provider bodies, URLs, codes and tokens must never become user/log messages.
            raise lark_error("lark_unavailable", unavailable=True) from None

    async def exchange(self, code: str, verifier: str) -> LarkIdentity:
        token = await self._json(
            "POST",
            "/open-apis/authen/v2/oauth/token",
            json={
                "grant_type": "authorization_code",
                "client_id": self.settings.app_id,
                "client_secret": self.settings.app_secret,
                "code": code,
                "redirect_uri": self.settings.redirect_uri,
                "code_verifier": verifier,
            },
        )
        access = token.get("access_token")
        if not isinstance(access, str) or not access:
            raise lark_error("lark_token_incomplete")
        info = await self._json(
            "GET", "/open-apis/authen/v1/user_info", headers={"Authorization": f"Bearer {access}"}
        )
        data = info.get("data")
        if (
            not isinstance(data, dict)
            or data.get("tenant_key") != self.settings.tenant_key
            or not isinstance(data.get("open_id"), str)
            or not data["open_id"]
        ):
            raise lark_error("lark_tenant_or_identity_rejected")
        return LarkIdentity(data["tenant_key"], self.settings.app_id, data["open_id"])

    async def employee(self, identity: LarkIdentity) -> LarkEmployee:
        if (
            identity.tenant_key != self.settings.tenant_key
            or identity.app_id != self.settings.app_id
        ):
            raise lark_error("lark_tenant_or_identity_rejected")
        tenant = await self._json(
            "POST",
            "/open-apis/auth/v3/tenant_access_token/internal",
            json={
                "app_id": self.settings.app_id,
                "app_secret": self.settings.app_secret,
            },
        )
        access = tenant.get("tenant_access_token")
        if not isinstance(access, str) or not access:
            raise lark_error("lark_directory_unavailable")
        result = await self._json(
            "GET",
            "/open-apis/contact/v3/users/" + quote(identity.open_id, safe=""),
            headers={"Authorization": f"Bearer {access}"},
            params={"user_id_type": "open_id", "department_id_type": "open_department_id"},
        )
        data = result.get("data")
        user = data.get("user") if isinstance(data, dict) else None
        if not isinstance(user, dict) or user.get("open_id") != identity.open_id:
            raise lark_error("lark_directory_incomplete")
        status = user.get("status")
        if (
            not isinstance(status, dict)
            or status.get("is_activated") is not True
            or any(
                status.get(flag) is not False
                for flag in ("is_frozen", "is_resigned", "is_exited", "is_unjoin")
            )
        ):
            raise lark_error("lark_employee_inactive_or_unknown")
        departments = user.get("department_ids", [])
        if not isinstance(departments, list) or any(
            not isinstance(value, str) or not value for value in departments
        ):
            raise lark_error("lark_directory_incomplete")
        policy = self.settings.cost_policy
        if policy is not None:
            if not departments:
                raise lark_error("lark_directory_incomplete")
            result = await self._json(
                "GET",
                "/open-apis/contact/v3/departments/" + quote(policy.cost_department_id, safe=""),
                headers={"Authorization": f"Bearer {access}"},
                params={"department_id_type": "open_department_id"},
            )
            data = result.get("data")
            department = data.get("department") if isinstance(data, dict) else None
            if (
                not isinstance(department, dict)
                or department.get("open_department_id") != policy.cost_department_id
                or department.get("name") != "Cost"
                or not isinstance(department.get("status"), dict)
                or department["status"].get("is_deleted") is not False
            ):
                raise lark_error("lark_directory_incomplete")
        return LarkEmployee(identity, tuple(sorted(set(departments))), str(user.get("name") or ""))
