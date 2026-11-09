"""Lark identity admission, verified department policy and transaction-bound sessions."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
import uuid

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from .auth import AuthBackendUnavailable, AuthError
from .lark_login_store import InMemoryLarkStore, PostgresLarkStore
from .lark_provider import (
    ALL_ACTIVE_ORG_PROJECTS,
    PENDING_ROLE,
    ChatMemberPolicy,
    LarkEmployee,
    LarkIdentity,
    LarkProvider,
    lark_error,
)
from .models import UserContext

LARK_TOKEN_PREFIX = "cf_lark_"


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _identity(data: dict) -> LarkIdentity:
    if data.get("provider") != "lark":
        raise lark_error("lark_identity_invalid")
    profile = data.get("profile")
    profile = profile if isinstance(profile, dict) else {}
    return LarkIdentity(
        data["tenant_key"], data["app_id"], data["open_id"],
        profile.get("display_name") if isinstance(profile.get("display_name"), str) else "",
        profile.get("avatar_url") if isinstance(profile.get("avatar_url"), str) else "",
    )


class LarkLoginService:
    def __init__(
        self,
        provider: LarkProvider,
        store: PostgresLarkStore | InMemoryLarkStore,
        *,
        clock=time.time,
    ) -> None:
        self.provider, self.store, self.clock = provider, store, clock

    async def close(self) -> None:
        await self.provider.close()

    async def begin(self) -> dict:
        state, poll_secret, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        await self.store.put_attempt(
            _hash(state),
            _hash(poll_secret),
            verifier,
            self.clock() + self.provider.settings.transaction_seconds,
        )
        return {
            "authorization_url": self.provider.authorize_url(state, verifier),
            "poll_secret": poll_secret,
            "expires_in": self.provider.settings.transaction_seconds,
        }

    async def callback(self, state: str, code: str, error: str = "") -> None:
        attempt = await self.store.claim_attempt(_hash(state), self.clock()) if state else None
        if not attempt:
            raise lark_error("lark_state_invalid_or_expired")
        if error or not code:
            await self.store.finish_attempt(_hash(state), None, "lark_authorization_cancelled")
            raise lark_error("lark_authorization_cancelled")
        try:
            identity = await self.provider.exchange(code, attempt["verifier"])
            await self.provider.employee(
                identity
            )  # Never trust departments supplied by the desktop.
        except AuthError as exc:
            await self.store.finish_attempt(_hash(state), None, exc.code)
            raise
        # Display data is scoped to this verified OAuth attempt, not the stable
        # identity or permission proof used for persistent session revocation.
        await self.store.finish_attempt(_hash(state), {
            **identity.values(),
            "profile": {"display_name": identity.display_name, "avatar_url": identity.avatar_url},
        })

    def _user(self, employee: LarkEmployee, user_id: str) -> UserContext:
        policy = self.provider.settings.active_policy
        if policy is not None:
            if isinstance(policy, ChatMemberPolicy):
                if type(employee.group_editor) is not bool:
                    raise lark_error("lark_proof_rejected")
                editor = employee.group_editor
            else:
                editor = policy.cost_department_id in employee.department_ids
            return UserContext(
                user_id=user_id,
                role="editor" if editor else "guest",
                display_name=employee.display_name,
                avatar_url=employee.avatar_url,
                org_id=self.provider.settings.org_id,
                project_ids=list(policy.editor_project_ids) if editor else [],
            )
        # Match the entire set. No first-department, union-of-privileges or admin inference.
        grant = next(
            (
                grant
                for grant in self.provider.settings.grants
                if grant.organization_read
                and frozenset(grant.department_ids) == frozenset(employee.department_ids)
            ),
            None,
        )
        return UserContext(
            user_id=user_id,
            role=grant.role if grant else PENDING_ROLE,
            display_name=employee.display_name,
            avatar_url=employee.avatar_url,
            org_id=self.provider.settings.org_id,
            project_ids=list(grant.project_ids) if grant else [],
        )

    def _proof_hash(self, employee: LarkEmployee, user_id: str) -> str:
        policy = self.provider.settings.active_policy
        policy_key = {"mode": "exact"}
        if isinstance(policy, ChatMemberPolicy):
            policy_key = {"mode": "chat", "chat_id": policy.chat_id, "tenant_key": policy.tenant_key}
            if policy.editor_project_scope == ALL_ACTIVE_ORG_PROJECTS:
                policy_key["project_scope"] = ALL_ACTIVE_ORG_PROJECTS
        elif policy is not None:
            policy_key = {"mode": "department", "department_id": policy.cost_department_id}
        return _hash(
            json.dumps(
                {
                    "departments": sorted(employee.department_ids),
                    "editor_policy": policy_key,
                    "user": self._user(employee, user_id).model_dump(exclude={"display_name", "avatar_url"}),
                },
                sort_keys=True,
            )
        )

    async def _current_user(self, employee: LarkEmployee, user_id: str) -> UserContext:
        user = self._user(employee, user_id)
        policy = self.provider.settings.active_policy
        if not (
            user.role == "editor" and isinstance(policy, ChatMemberPolicy)
            and policy.editor_project_scope == ALL_ACTIVE_ORG_PROJECTS
        ):
            return user
        try:
            projects = await self.store.active_project_ids(user.org_id)
            if not isinstance(projects, list) or any(
                not isinstance(value, str) or not value or value != value.strip() for value in projects
            ) or len(set(projects)) != len(projects):
                raise ValueError("Invalid project identities")
        except Exception:
            raise lark_error("lark_project_catalog_unavailable", unavailable=True) from None
        # Empty is read-only, never an implicit wildcard or a global-import grant.
        # The stable proof binds the policy mode; catalog changes need no new login.
        return user.model_copy(update={"project_ids": projects, "role": "editor" if projects else "guest"})

    async def poll(self, poll_secret: str) -> dict:
        row = await self.store.poll_attempt(_hash(poll_secret), self.clock())
        if not row:
            raise lark_error("lark_transaction_invalid_or_expired")
        if row["status"] in {"waiting", "processing"}:
            return {"status": "waiting"}
        if row["status"] == "failed":
            raise lark_error(row["error_code"])
        identity = _identity(row["identity"])
        employee = await self.provider.employee(identity)
        user_id = await self.store.identity_user_id(identity.values())
        user = await self._current_user(employee, user_id)
        token, session_id = LARK_TOKEN_PREFIX + secrets.token_urlsafe(32), str(uuid.uuid4())
        await self.store.put_session(
            _hash(token),
            {
                "session_id": session_id,
                "user_id": user_id,
                "identity": identity.values(),
                "proof_hash": self._proof_hash(employee, user_id),
                "expires_at": self.clock() + self.provider.settings.session_seconds,
            },
        )
        return {
            "status": "authenticated",
            "access_token": token,
            "token_type": "bearer",
            "session_id": session_id,
            "expires_in": self.provider.settings.session_seconds,
            "business_access": user.role != PENDING_ROLE,
            "user": user.model_dump(),
        }

    async def authenticate(self, token: str, session_id: str) -> UserContext:
        row = await self.store.session(_hash(token), self.clock())
        if not row or not secrets.compare_digest(row["session_id"], session_id):
            raise lark_error("lark_session_invalid_or_expired")
        identity = _identity(row["identity"])
        try:
            employee = await self.provider.employee(identity)
        except AuthBackendUnavailable:
            raise  # No cached grants during an outage. The request remains denied.
        except AuthError as exc:
            if exc.code in {
                "lark_employee_inactive_or_unknown", "lark_tenant_or_identity_rejected",
                "lark_membership_or_permissions_changed",
            }:
                await self.store.revoke_identity(identity.values())
            raise
        if not secrets.compare_digest(
            row["proof_hash"], self._proof_hash(employee, row["user_id"])
        ):
            # A complete paginated group listing can still straddle a group
            # update. Deny this request and require a second independent proof
            # before revoking every device for the identity.
            try:
                confirmed = await self.provider.employee(identity)
            except AuthBackendUnavailable:
                raise
            except AuthError:
                raise lark_error("lark_proof_indeterminate", unavailable=True) from None
            if secrets.compare_digest(
                row["proof_hash"], self._proof_hash(confirmed, row["user_id"])
            ):
                raise lark_error("lark_proof_indeterminate", unavailable=True)
            await self.store.revoke_identity(identity.values())
            raise lark_error("lark_membership_or_permissions_changed")
        user = await self._current_user(employee, row["user_id"])
        # Refresh only a verified, still-active session. A login that is idle
        # past its expiry still needs a fresh Lark authorization.
        now = self.clock()
        if row["expires_at"] - now <= self.provider.settings.session_seconds / 2:
            if not await self.store.renew_session(
                _hash(token), session_id, now, now + self.provider.settings.session_seconds
            ):
                raise lark_error("lark_session_invalid_or_expired")
        return user


class LarkPollRequest(BaseModel):
    model_config = {"extra": "forbid"}
    poll_secret: str = Field(min_length=40, max_length=128)


def create_lark_router(service: LarkLoginService) -> APIRouter:
    router = APIRouter(prefix="/auth/lark")

    def rejected(exc: AuthError) -> HTTPException:
        return HTTPException(
            status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)}
        )

    @router.post("/start")
    async def start(response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        return await service.begin()

    @router.get("/callback", response_class=HTMLResponse)
    async def callback(state: str = "", code: str = "", error: str = "") -> HTMLResponse:
        # No redirect destination or tokens are reflected into this browser response.
        try:
            await service.callback(state, code, error)
            text, status = "Lark sign-in completed. Return to CostFlow.", 200
        except AuthError as exc:
            text, status = (
                "Lark sign-in could not be completed. Return to CostFlow and retry.",
                exc.status_code,
            )
        return HTMLResponse(
            text,
            status_code=status,
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
            },
        )

    @router.post("/poll")
    async def poll(body: LarkPollRequest, response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        try:
            return await service.poll(body.poll_secret)
        except AuthError as exc:
            raise rejected(exc) from None

    return router
