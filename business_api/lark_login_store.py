"""Atomic OAuth transaction and opaque session persistence, isolated from GoTrue."""

from __future__ import annotations

import json
import uuid
from typing import Any

from .postgres_pool import AsyncPostgresPool


class PostgresLarkStore:
    """Uses the existing bounded runtime pool; migration is applied separately."""

    def __init__(self, pool: AsyncPostgresPool) -> None:
        self.pool = pool

    async def _one(self, sql: str, values: tuple) -> dict | None:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, values)
                row = await cur.fetchone() if cur.description else None
            await conn.commit()
        return dict(row) if row else None

    async def put_attempt(
        self, state_hash: str, poll_hash: str, verifier: str, expires: float
    ) -> None:
        from .lark_provider import lark_error

        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                # One transaction serializes admission across all API workers.
                await cur.execute("select pg_advisory_xact_lock(72839412)")
                await cur.execute(
                    "delete from business_lark_attempts where expires_at <= %s", (expires - 600,)
                )
                await cur.execute("select count(*) as count from business_lark_attempts")
                if (await cur.fetchone())["count"] >= 1000:
                    raise lark_error("lark_login_capacity", unavailable=True)
                await cur.execute(
                    "insert into business_lark_attempts(state_hash,poll_hash,verifier,expires_at) values (%s,%s,%s,%s)",
                    (state_hash, poll_hash, verifier, expires),
                )
            await conn.commit()

    async def claim_attempt(self, state_hash: str, now: float) -> dict | None:
        return await self._one(
            "update business_lark_attempts set status='processing' where state_hash=%s and status='waiting' and expires_at>%s returning verifier",
            (state_hash, now),
        )

    async def finish_attempt(self, state_hash: str, identity: dict | None, error: str = "") -> None:
        await self._one(
            "update business_lark_attempts set status=%s,identity=%s::jsonb,error_code=%s,verifier='' where state_hash=%s and status='processing'",
            ("failed" if error else "ready", json.dumps(identity), error, state_hash),
        )

    async def poll_attempt(self, poll_hash: str, now: float) -> dict | None:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select status,identity,error_code from business_lark_attempts where poll_hash=%s and expires_at>%s for update",
                    (poll_hash, now),
                )
                row = await cur.fetchone()
                if row and row["status"] in {"ready", "failed"}:
                    await cur.execute(
                        "delete from business_lark_attempts where poll_hash=%s", (poll_hash,)
                    )
            await conn.commit()
        return dict(row) if row else None

    async def identity_user_id(self, identity: dict) -> str:
        row = await self._one(
            """insert into business_lark_identities(provider,tenant_key,app_id,open_id,user_id)
               values (%s,%s,%s,%s,%s)
               on conflict(provider,tenant_key,app_id,open_id) do update set open_id=excluded.open_id
               returning user_id""",
            (
                *[identity[key] for key in ("provider", "tenant_key", "app_id", "open_id")],
                str(uuid.uuid4()),
            ),
        )
        return str(row["user_id"])

    async def active_project_ids(self, org_id: str) -> list[str]:
        row = await self._one(
            """select coalesce(array_agg(project_id order by project_id), '{}'::text[]) as project_ids
               from public.cloud_project_master where org_id=%s and coalesce(is_deleted,0)=0""",
            (org_id,),
        )
        return row["project_ids"]

    async def put_session(self, token_hash: str, row: dict) -> None:
        await self._one(
            "delete from business_lark_sessions where expires_at < %s", (row["expires_at"] - 3600,)
        )
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select public.register_lark_session(%s::uuid,%s::uuid)",
                    (row["user_id"], row["session_id"]),
                )
                await cur.execute(
                    "insert into business_lark_sessions(token_hash,session_id,user_id,identity,proof_hash,expires_at) values (%s,%s,%s,%s::jsonb,%s,%s)",
                    (
                        token_hash,
                        row["session_id"],
                        row["user_id"],
                        json.dumps(row["identity"]),
                        row["proof_hash"],
                        row["expires_at"],
                    ),
                )
            await conn.commit()

    async def session(self, token_hash: str, now: float) -> dict | None:
        row = await self._one(
            "select session_id,user_id,identity,proof_hash,expires_at from business_lark_sessions where token_hash=%s and expires_at>%s and not revoked",
            (token_hash, now),
        )
        if row:
            row["session_id"], row["user_id"] = str(row["session_id"]), str(row["user_id"])
        return row

    async def renew_session(self, token_hash: str, session_id: str, now: float, expires: float) -> bool:
        row = await self._one(
            """update business_lark_sessions set expires_at=%s
               where token_hash=%s and session_id=%s and expires_at>%s and not revoked
               returning session_id""",
            (expires, token_hash, session_id, now),
        )
        return row is not None

    async def revoke_identity(self, identity: dict) -> None:
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "update cloud_sessions set revoked_at=coalesce(revoked_at,now()) where session_id in (select session_id from business_lark_sessions where identity=%s::jsonb)",
                    (json.dumps(identity),),
                )
                await cur.execute(
                    "update business_lark_sessions set revoked=true where identity=%s::jsonb",
                    (json.dumps(identity),),
                )
            await conn.commit()

    async def end_session(self, session_id: str, user_id: str) -> None:
        await self._one(
            "update business_lark_sessions set revoked=true where session_id=%s and user_id=%s",
            (session_id, user_id),
        )

    async def touch_session(self, session_id: str, user_id: str, now: float) -> bool:
        row = await self._one(
            "select public.touch_lark_session(%s::uuid,%s::uuid) as active", (session_id, user_id)
        )
        return bool(row and row["active"])


class InMemoryLarkStore:
    """Explicit mock/development store; never selected by server defaults."""

    def __init__(self) -> None:
        self.attempts: dict[str, dict[str, Any]] = {}
        self.identities: dict[tuple, str] = {}
        self.sessions: dict[str, dict[str, Any]] = {}
        self.project_catalog: dict[str, list[str]] = {}

    async def active_project_ids(self, org_id: str) -> list[str]:
        return list(self.project_catalog.get(org_id, []))

    async def put_attempt(self, state_hash, poll_hash, verifier, expires):
        self.attempts = {
            key: row for key, row in self.attempts.items() if row["expires_at"] > expires - 600
        }
        if len(self.attempts) >= 1000:
            raise RuntimeError("Lark login capacity reached")
        self.attempts[state_hash] = {
            "poll_hash": poll_hash,
            "verifier": verifier,
            "expires_at": expires,
            "status": "waiting",
            "identity": None,
            "error_code": "",
        }

    async def claim_attempt(self, state_hash, now):
        row = self.attempts.get(state_hash)
        if not row or row["expires_at"] <= now or row["status"] != "waiting":
            return None
        row["status"] = "processing"
        return {"verifier": row["verifier"]}

    async def finish_attempt(self, state_hash, identity, error=""):
        row = self.attempts[state_hash]
        row.update(
            status="failed" if error else "ready", identity=identity, error_code=error, verifier=""
        )

    async def poll_attempt(self, poll_hash, now):
        for key, row in self.attempts.items():
            if row["poll_hash"] == poll_hash and row["expires_at"] > now:
                if row["status"] in {"ready", "failed"}:
                    del self.attempts[key]
                return dict(row)
        return None

    async def identity_user_id(self, identity):
        return self.identities.setdefault(tuple(sorted(identity.items())), str(uuid.uuid4()))

    async def put_session(self, token_hash, row):
        self.sessions[token_hash] = dict(row, revoked=False)

    async def session(self, token_hash, now):
        row = self.sessions.get(token_hash)
        return dict(row) if row and row["expires_at"] > now and not row["revoked"] else None

    async def renew_session(self, token_hash, session_id, now, expires):
        row = self.sessions.get(token_hash)
        if not row or row["session_id"] != session_id or row["expires_at"] <= now or row["revoked"]:
            return False
        row["expires_at"] = expires
        return True

    async def revoke_identity(self, identity):
        for row in self.sessions.values():
            if row["identity"] == identity:
                row["revoked"] = True

    async def end_session(self, session_id, user_id):
        for row in self.sessions.values():
            if row["session_id"] == session_id and row["user_id"] == user_id:
                row["revoked"] = True

    async def touch_session(self, session_id, user_id, now):
        for row in self.sessions.values():
            if (
                row["session_id"] == session_id
                and row["user_id"] == user_id
                and not row["revoked"]
                and row["expires_at"] > now
            ):
                row["last_seen_at"] = now
                return True
        return False
