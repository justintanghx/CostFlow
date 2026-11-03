"""International Lark OAuth and directory proof; credentials never leave this server."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode, urlsplit

import httpx

from costflow.services.lark_profile import profile_avatar_url, profile_name

from .auth import AuthBackendUnavailable, AuthError

LARK_ORIGIN = "https://open.larksuite.com"
LARK_AUTHORIZE_ORIGIN = "https://accounts.larksuite.com"
PENDING_ROLE = "pending_permissions"
CHAT_PROOF_TIMEOUT_SECONDS = 10
ALL_ACTIVE_ORG_PROJECTS = "all_active_org_projects"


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
class ChatMemberPolicy:
    chat_id: str
    tenant_key: str
    editor_project_ids: tuple[str, ...]
    organization_read: bool = False
    cost_department_absence_confirmed: bool = False
    display_name: str = "成本沟通群"
    editor_project_scope: str = "explicit"

    def __post_init__(self) -> None:
        if (
            not isinstance(self.chat_id, str)
            or not self.chat_id.startswith("oc_")
            or len(self.chat_id) <= 3
            or any(char.isspace() or char in "@/?#" for char in self.chat_id)
            or not isinstance(self.tenant_key, str)
            or not self.tenant_key.strip()
            or self.tenant_key != self.tenant_key.strip()
            or not isinstance(self.editor_project_ids, tuple)
            or self.editor_project_scope not in {"explicit", ALL_ACTIVE_ORG_PROJECTS}
            or (self.editor_project_scope == "explicit" and not self.editor_project_ids)
            or (self.editor_project_scope == ALL_ACTIVE_ORG_PROJECTS and self.editor_project_ids)
            or any(not isinstance(value, str) or not value.strip() for value in self.editor_project_ids)
            or self.organization_read is not True
            or self.cost_department_absence_confirmed is not True
            or not isinstance(self.display_name, str)
        ):
            raise ValueError(
                "Chat policy requires a verified chat ID/tenant, confirmed Cost absence and explicit read/edit scope"
            )


def _editor_policy_from_json(raw: str) -> CostDepartmentPolicy | ChatMemberPolicy | None:
    policy = json.loads(raw)
    if policy is None:
        return None
    if not isinstance(policy, dict):
        raise ValueError("LARK_EDITOR_POLICY_JSON must explicitly select department or chat")
    dynamic = {"mode", "chat_id", "tenant_key", "cost_department_absence_confirmed",
               "organization_read", "editor_project_scope"}
    if policy.get("mode") == "chat" and set(policy) in (dynamic, dynamic | {"display_name"}):
        if policy["editor_project_scope"] != ALL_ACTIVE_ORG_PROJECTS:
            raise ValueError("Unknown Lark editor project scope")
        return ChatMemberPolicy(
            policy["chat_id"], policy["tenant_key"], (), policy["organization_read"],
            policy["cost_department_absence_confirmed"], policy.get("display_name", "成本沟通群"),
            editor_project_scope=ALL_ACTIVE_ORG_PROJECTS,
        )
    common = {"mode", "editor_project_ids", "organization_read"}
    if not isinstance(policy.get("editor_project_ids"), list):
        raise ValueError("Editor policy requires explicit project IDs")
    if policy.get("mode") == "department" and set(policy) == common | {"cost_department_id"}:
        return CostDepartmentPolicy(
            policy["cost_department_id"], tuple(policy["editor_project_ids"]), policy["organization_read"]
        )
    required = common | {"chat_id", "tenant_key", "cost_department_absence_confirmed"}
    if policy.get("mode") == "chat" and set(policy) in (required, required | {"display_name"}):
        return ChatMemberPolicy(
            policy["chat_id"], policy["tenant_key"], tuple(policy["editor_project_ids"]),
            policy["organization_read"], policy["cost_department_absence_confirmed"],
            policy.get("display_name", "成本沟通群"),
        )
    raise ValueError("Editor policy must select exactly one verified department or chat")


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
    editor_policy: CostDepartmentPolicy | ChatMemberPolicy | None = None

    @property
    def active_policy(self) -> CostDepartmentPolicy | ChatMemberPolicy | None:
        return self.editor_policy if self.editor_policy is not None else self.cost_policy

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
        if self.editor_policy is not None and (
            not isinstance(self.editor_policy, (CostDepartmentPolicy, ChatMemberPolicy))
            or self.cost_policy is not None
            or self.grants
        ):
            raise ValueError("Select exactly one editor policy; legacy grants cannot be combined")
        if isinstance(self.active_policy, ChatMemberPolicy) and self.active_policy.tenant_key != self.tenant_key:
            raise ValueError("Chat policy tenant must match the configured company")
        if (
            isinstance(self.active_policy, ChatMemberPolicy)
            and self.active_policy.editor_project_scope == ALL_ACTIVE_ORG_PROJECTS
            and (self.app_id, self.tenant_key, self.org_id, self.active_policy.chat_id) != (
                "cli_aa87c1d0d1355ed4", "122f944ae88f175a", "local",
                "oc_3bdfe3ab137a0ecae7c3b22d378f7fcf",
            )
        ):
            raise ValueError("Organization-wide Lark editing requires the verified AlphaX app/tenant/group")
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
            editor_policy=_editor_policy_from_json(os.environ.get("LARK_EDITOR_POLICY_JSON", "null")),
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
    group_editor: bool | None = None
    department_names: tuple[str, ...] = ()
    department_names_complete: bool = False
    avatar_url: str = ""


class LarkProvider:
    def __init__(self, settings: LarkSettings, *, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self.client = client or httpx.AsyncClient(
            timeout=10, follow_redirects=False, trust_env=False
        )
        self._owns_client = client is None
        self._department_labels = {}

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
                if path.endswith("/oauth/token"):
                    raise lark_error("lark_proof_rejected")
                raise lark_error("lark_proof_indeterminate", unavailable=True)
            data = response.json()
            if not isinstance(data, dict) or data.get("code", 0) != 0 or data.get("error"):
                if path.endswith("/oauth/token"):
                    raise lark_error("lark_proof_rejected")
                raise lark_error("lark_proof_indeterminate", unavailable=True)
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
            raise lark_error("lark_directory_unavailable", unavailable=True)
        result = await self._json(
            "GET",
            "/open-apis/contact/v3/users/" + quote(identity.open_id, safe=""),
            headers={"Authorization": f"Bearer {access}"},
            params={"user_id_type": "open_id", "department_id_type": "open_department_id"},
        )
        data = result.get("data")
        user = data.get("user") if isinstance(data, dict) else None
        if not isinstance(user, dict) or user.get("open_id") != identity.open_id:
            raise lark_error("lark_directory_incomplete", unavailable=True)
        status = user.get("status")
        if (
            not isinstance(status, dict)
            or type(status.get("is_activated")) is not bool
            or any(type(status.get(flag)) is not bool
                   for flag in ("is_frozen", "is_resigned", "is_exited", "is_unjoin"))
        ):
            raise lark_error("lark_directory_incomplete", unavailable=True)
        if status["is_activated"] is False or any(
            status[flag] is True for flag in ("is_frozen", "is_resigned", "is_exited", "is_unjoin")
        ):
            raise lark_error("lark_employee_inactive_or_unknown")
        departments = user.get("department_ids", [])
        if not isinstance(departments, list) or any(
            not isinstance(value, str) or not value for value in departments
        ):
            raise lark_error("lark_directory_incomplete", unavailable=True)
        policy = self.settings.active_policy
        if policy is not None:
            if not departments:
                raise lark_error("lark_directory_incomplete", unavailable=True)
        group_editor = None
        if isinstance(policy, ChatMemberPolicy):
            group_editor = await self._chat_member(identity, access, policy)
        elif isinstance(policy, CostDepartmentPolicy):
            result = await self._json(
                "GET",
                "/open-apis/contact/v3/departments/" + quote(policy.cost_department_id, safe=""),
                headers={"Authorization": f"Bearer {access}"},
                params={"department_id_type": "open_department_id"},
            )
            data = result.get("data")
            department = data.get("department") if isinstance(data, dict) else None
            if (isinstance(department, dict)
                    and department.get("open_department_id") == policy.cost_department_id
                    and isinstance(department.get("status"), dict)
                    and department["status"].get("is_deleted") is True):
                raise lark_error("lark_membership_or_permissions_changed")
            if (
                not isinstance(department, dict)
                or department.get("open_department_id") != policy.cost_department_id
                or department.get("name") != "Cost"
                or not isinstance(department.get("status"), dict)
                or department["status"].get("is_deleted") is not False
            ):
                raise lark_error("lark_directory_incomplete", unavailable=True)
        names, complete = await self._department_names(tuple(sorted(set(departments))), access)
        name = profile_name(user.get("name"))
        if name in {identity.open_id, user.get("union_id"), user.get("user_id")} or "\ufffd" in name:
            name = ""
        avatar = user.get("avatar")
        avatar_url = profile_avatar_url(avatar.get("avatar_240")) if isinstance(avatar, dict) else ""
        return LarkEmployee(identity, tuple(sorted(set(departments))), name, group_editor, names, complete, avatar_url)

    async def _department_names(self, departments, access):
        """Optional labels only: a missing label must never change a grant.

        The existing app/token reads only the employee's proven departments.
        Cache labels briefly, never directory membership or permission proof.
        """
        labels = {}
        now = time.monotonic()
        for key in departments:
            cached = self._department_labels.get(key)
            if cached and cached[0] > now:
                labels[key] = cached[1]
        missing = [key for key in departments if key not in labels]

        async def fetch(key):
            try:
                result = await self._json("GET", "/open-apis/contact/v3/departments/" + quote(key, safe=""),
                    headers={"Authorization": f"Bearer {access}"},
                    params={"department_id_type": "open_department_id"})
                department = (result.get("data") or {}).get("department")
                if not isinstance(department, dict) or department.get("open_department_id") != key:
                    return
                name = department.get("name")
                if (isinstance(name, str) and name.strip() and name != key and "\ufffd" not in name
                        and (department.get("status") or {}).get("is_deleted") is False):
                    labels[key] = name.strip()
                    self._department_labels[key] = (time.monotonic() + 60, name.strip())
            except (AuthError, TypeError, AttributeError):
                return

        try:
            async with asyncio.timeout(2):
                # Two requests at a time; no unbounded task fan-out.
                for position in range(0, len(missing), 2):
                    await asyncio.gather(*(fetch(key) for key in missing[position:position + 2]))
        except TimeoutError:
            pass
        self._department_labels = {key: value for key, value in self._department_labels.items() if value[0] > now}
        return tuple(dict.fromkeys(labels[key] for key in departments if key in labels)), bool(departments) and len(labels) == len(departments)

    async def _chat_member(self, identity: LarkIdentity, access: str, policy: ChatMemberPolicy) -> bool:
        # Never return an early positive: later pages can invalidate the whole proof.
        try:
            async with asyncio.timeout(CHAT_PROOF_TIMEOUT_SECONDS):
                cursor, expected_total = "", None
                cursors: set[str] = set()
                members: set[str] = set()
                eligible = False
                for _ in range(100):
                    params = {"member_id_type": "open_id", "page_size": 100}
                    if cursor:
                        params["page_token"] = cursor
                    result = await self._json(
                        "GET", "/open-apis/im/v1/chats/" + quote(policy.chat_id, safe="") + "/members",
                        headers={"Authorization": f"Bearer {access}"}, params=params,
                    )
                    data = result.get("data")
                    if (
                        not isinstance(data, dict)
                        or not isinstance(data.get("items"), list)
                        or type(data.get("has_more")) is not bool
                        or type(data.get("member_total")) is not int
                        or not 0 <= data["member_total"] <= 10000
                        or data.get("trigger_security_conf_limit", False) is not False
                    ):
                        raise lark_error("lark_proof_indeterminate", unavailable=True)
                    if expected_total is None:
                        expected_total = data["member_total"]
                    if expected_total != data["member_total"]:
                        raise lark_error("lark_proof_indeterminate", unavailable=True)
                    for member in data["items"]:
                        if (
                            not isinstance(member, dict)
                            or member.get("member_id_type") != "open_id"
                            or not isinstance(member.get("member_id"), str)
                            or not member["member_id"]
                            or not isinstance(member.get("tenant_key"), str)
                            or not member["tenant_key"]
                            or member["member_id"] in members
                        ):
                            raise lark_error("lark_proof_indeterminate", unavailable=True)
                        members.add(member["member_id"])
                        if (member["tenant_key"] == policy.tenant_key
                                and member["member_id"] == identity.open_id):
                            eligible = True
                    if len(members) > expected_total:
                        raise lark_error("lark_proof_indeterminate", unavailable=True)
                    if not data["has_more"]:
                        if len(members) != expected_total:
                            raise lark_error("lark_proof_indeterminate", unavailable=True)
                        return eligible
                    cursor = data.get("page_token")
                    if not data["items"] or not isinstance(cursor, str) or not cursor or cursor in cursors:
                        raise lark_error("lark_proof_indeterminate", unavailable=True)
                    cursors.add(cursor)
                raise lark_error("lark_proof_indeterminate", unavailable=True)
        except TimeoutError:
            raise lark_error("lark_unavailable", unavailable=True) from None
