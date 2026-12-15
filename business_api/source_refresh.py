"""Server-issued collection order. A lease is not a provider freshness proof."""
from __future__ import annotations

from dataclasses import asdict, dataclass

FEATURE = "lark_refresh_generation_v1"
SOURCES = {"speed_lark": "speed.all-tables.v1", "payment_lark": "payment.current-table.v1"}
LEASE_SECONDS = 120
MAX_SECONDS = 1800


class RefreshRejected(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass
class RefreshHead:
    issued_generation: int = 0
    committed_generation: int = 0
    active_run_id: str | None = None
    lease_until: float = 0


@dataclass
class RefreshLease:
    run_id: str
    user_id: str
    session_id: str
    source_key: str
    base_revision: int
    generation: int
    lease_until: float
    hard_deadline: float
    status: str = "collecting"
    artifact_hash: str = ""
    artifact_bytes: int = 0
    manifest_hash: str = ""
    audit_id: str = ""
    source_batch_id: str = ""
    scheduled_authorization: dict | None = None

    @classmethod
    def begin(cls, head, *, run_id, user_id, session_id, source_key, base_revision, now,
              scheduled_authorization=None):
        if (source_key not in SOURCES or not session_id and scheduled_authorization is None
                or session_id and scheduled_authorization is not None):
            raise RefreshRejected("source_refresh_invalid_scope")
        if head.active_run_id and head.lease_until > now:
            raise RefreshRejected("source_refresh_busy")
        head.issued_generation += 1
        head.active_run_id = run_id
        head.lease_until = now + LEASE_SECONDS
        return cls(run_id, user_id, session_id, source_key, base_revision,
                   head.issued_generation, head.lease_until, now + MAX_SECONDS,
                   scheduled_authorization=scheduled_authorization)

    def require_current(self, head, *, user_id, session_id):
        if (self.user_id != user_id or self.session_id != session_id
                or self.status not in {"collecting", "sealed"}
                or head.active_run_id != self.run_id
                or head.issued_generation != self.generation
                or head.committed_generation >= self.generation):
            raise RefreshRejected("source_refresh_expired_or_replaced")

    def require_live(self, head, *, now, user_id, session_id):
        self.require_current(head, user_id=user_id, session_id=session_id)
        if now >= min(self.lease_until, head.lease_until, self.hard_deadline):
            raise RefreshRejected("source_refresh_expired_or_replaced")

    def renew(self, head, **identity):
        self.require_live(head, **identity)
        self.lease_until = min(identity["now"] + LEASE_SECONDS, self.hard_deadline)
        head.lease_until = self.lease_until

    def seal(self, head, *, artifact_hash, manifest_hash, artifact_bytes, **identity):
        self.require_live(head, **identity)
        binding = (artifact_hash, manifest_hash, artifact_bytes)
        if self.status == "sealed" and binding != (
                self.artifact_hash, self.manifest_hash, self.artifact_bytes):
            raise RefreshRejected("source_refresh_input_changed")
        if (any(len(value) != 64 or any(c not in "0123456789abcdef" for c in value)
                for value in (artifact_hash, manifest_hash)) or artifact_bytes <= 0):
            raise RefreshRejected("source_refresh_invalid_artifact")
        self.artifact_hash, self.manifest_hash, self.artifact_bytes = binding
        self.status = "sealed"

    def complete(self, head, *, commit_deadline=None, **identity):
        if commit_deadline is None:
            self.require_live(head, **identity)
        else:
            # The same transaction retains the head row lock from admission
            # through this call. Renewal cannot acquire that lock; its short
            # collection lease must not expire an already-admitted commit.
            self.require_current(head, user_id=identity["user_id"], session_id=identity["session_id"])
            if identity["now"] >= min(commit_deadline, self.hard_deadline):
                raise RefreshRejected("source_refresh_commit_deadline")
        if self.status != "sealed":
            raise RefreshRejected("source_refresh_not_sealed")
        self.status = "succeeded"
        head.committed_generation = self.generation
        head.active_run_id = None
        head.lease_until = 0

    def require_commit(self, head, *, source_key, generation, base_revision,
                       artifact_hash, artifact_bytes, manifest_hash, idempotency_key, **identity):
        self.require_live(head, **identity)
        if self.status != "sealed":
            raise RefreshRejected("source_refresh_not_sealed")
        if (source_key, generation, base_revision, artifact_hash, artifact_bytes,
                manifest_hash, idempotency_key) != (
                self.source_key, self.generation, self.base_revision, self.artifact_hash,
                self.artifact_bytes, self.manifest_hash, f"lark-refresh:{self.run_id}"):
            raise RefreshRejected("source_refresh_input_changed")

    def public(self):
        return {**self.state(), "export_scope_id": SOURCES[self.source_key],
                "heartbeat_seconds": 30, "commit_idempotency_key": f"lark-refresh:{self.run_id}"}

    def state(self):
        # Keep ordinary human rows readable by the existing pre-extension
        # RefreshLease(**state) decoder. Only explicitly scheduled rows carry
        # the new authority field and require the matching runtime.
        value = asdict(self)
        if self.scheduled_authorization is None:
            value.pop("scheduled_authorization")
        return value


@dataclass(frozen=True)
class ValidatedRefresh:
    """Constructed only after checking persistent state; never an HTTP model."""
    head: RefreshHead
    lease: RefreshLease
    commit_deadline: float | None = None


def manifest_hash(inventory):
    from .change_events import canonical_content_hash

    return canonical_content_hash({"source_key": inventory.source_key,
        "items": sorted((item.record_key, item.content_hash) for item in inventory.items)})


class PostgresSourceRefresh:
    """Short collection transactions, with final fencing on the caller's cursor."""
    def __init__(self, pool):
        self.pool = pool

    async def _require_owner(self, cur, *, user, session_id, source_key, capability=None, lease=None, admission=False):
        if capability is not None:
            from .original_form_authorization import require_scheduled_owner
            await require_scheduled_owner(capability, self, user=user, session_id=session_id,
                source_key=source_key, cursor=cur, lease=lease, admission=admission)
        elif not session_id or lease is not None and lease.scheduled_authorization is not None:
            raise RefreshRejected("source_refresh_session_required")

    async def available(self):
        from .source_refresh_schema import ready

        try:
            async with self.pool.connection() as conn:
                async with conn.cursor() as cur:
                    return await ready(cur)
        except Exception:
            # A catalog/role/permission failure cannot advertise capability.
            return False

    async def _clock(self, cur):
        await cur.execute("select extract(epoch from clock_timestamp())::double precision as clock")
        return float((await cur.fetchone())["clock"])

    async def _head(self, cur, org_id, source_key, *, lock=True, nowait=False):
        if source_key not in SOURCES or org_id != "local":
            raise RefreshRejected("source_refresh_invalid_scope")
        if lock and not nowait:
            await cur.execute("insert into business_source_refresh_heads(org_id,source_key) "
                              "values(%s,%s) on conflict do nothing", (org_id, source_key))
        clause = " for update nowait" if nowait else " for update"
        await cur.execute("select issued_generation,committed_generation,active_run_id::text as active_run_id,"
                          "lease_until from business_source_refresh_heads where org_id=%s and source_key=%s"
                          + (clause if lock else ""), (org_id, source_key))
        row = await cur.fetchone()
        return RefreshHead(**dict(row)) if row else RefreshHead()

    async def _run(self, cur, org_id, source_key, run_id):
        await cur.execute("select state from business_source_refresh_runs where org_id=%s "
                          "and source_key=%s and run_id=%s", (org_id, source_key, run_id))
        row = await cur.fetchone()
        if not row:
            raise RefreshRejected("source_refresh_not_found")
        return RefreshLease(**dict(row["state"]))

    async def _save(self, cur, org_id, head, lease):
        from psycopg.types.json import Jsonb

        await cur.execute("update business_source_refresh_runs set state=%s where org_id=%s and run_id=%s",
                          (Jsonb(lease.state()), org_id, lease.run_id))
        await cur.execute("update business_source_refresh_heads set issued_generation=%s,"
                          "committed_generation=%s,active_run_id=%s,lease_until=%s "
                          "where org_id=%s and source_key=%s",
                          (head.issued_generation, head.committed_generation, head.active_run_id,
                           head.lease_until, org_id, lease.source_key))

    async def begin(self, *, user, session_id, source_key, begin_key, scheduled_original_forms=None):
        import uuid

        from psycopg.types.json import Jsonb

        from .dependency_scopes import lock_source_import_inputs

        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await lock_source_import_inputs(cur, org_id=user.org_id)
                await self._require_owner(cur, user=user, session_id=session_id, source_key=source_key,
                                          capability=scheduled_original_forms)
                head = await self._head(cur, user.org_id, source_key)
                await cur.execute("select state from business_source_refresh_runs where org_id=%s "
                                  "and user_id=%s and source_key=%s and begin_key=%s",
                                  (user.org_id, user.user_id, source_key, begin_key))
                previous = await cur.fetchone()
                if previous:
                    lease = RefreshLease(**dict(previous["state"]))
                    await self._require_owner(cur, user=user, session_id=session_id, source_key=source_key,
                                              capability=scheduled_original_forms, lease=lease)
                    if lease.session_id != session_id:
                        raise RefreshRejected("source_refresh_session_changed")
                    if lease.status in {"collecting", "sealed"}:
                        lease.require_live(head, now=await self._clock(cur), user_id=user.user_id,
                                           session_id=session_id)
                    return lease.public()
                now = await self._clock(cur)
                if head.active_run_id and head.lease_until <= now:
                    expired = await self._run(cur, user.org_id, source_key, head.active_run_id)
                    expired.status = "expired"
                    head.active_run_id = None
                    head.lease_until = 0
                    await self._save(cur, user.org_id, head, expired)
                await cur.execute("select revision from business_revisions where entity_key=%s",
                                  (f"source_rows:{source_key}",))
                revision = await cur.fetchone()
                lease = RefreshLease.begin(head, run_id=str(uuid.uuid4()), user_id=user.user_id,
                    session_id=session_id, source_key=source_key,
                    base_revision=int(revision["revision"]) if revision else 0, now=now,
                    scheduled_authorization=(scheduled_original_forms.binding if scheduled_original_forms is not None else None))
                await cur.execute("insert into business_source_refresh_runs(run_id,org_id,source_key,"
                                  "generation,user_id,begin_key,state) values(%s,%s,%s,%s,%s,%s,%s)",
                                  (lease.run_id, user.org_id, source_key, lease.generation,
                                   user.user_id, begin_key, Jsonb(lease.state())))
                await self._save(cur, user.org_id, head, lease)
                return lease.public()

    async def operate(self, *, user, session_id, source_key, run_id, action, scheduled_original_forms=None):
        from .native_approval_import import NativeSchedulePage

        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await self._require_owner(cur, user=user, session_id=session_id, source_key=source_key,
                                          capability=scheduled_original_forms)
                # A native commit holds its generation until it rechecks the
                # schedule. Never hold that schedule row waiting for the writer.
                head = await self._head(cur, user.org_id, source_key, nowait=(
                    action == "renew" and isinstance(scheduled_original_forms, NativeSchedulePage)
                ))
                lease = await self._run(cur, user.org_id, source_key, run_id)
                await self._require_owner(cur, user=user, session_id=session_id, source_key=source_key,
                                          capability=scheduled_original_forms, lease=lease)
                if (lease.user_id, lease.session_id) != (user.user_id, session_id):
                    raise RefreshRejected("source_refresh_session_changed")
                if action == "renew":
                    lease.renew(head, now=await self._clock(cur), user_id=user.user_id,
                                session_id=session_id)
                elif action in {"failed", "cancelled"}:
                    # An old close cannot clear its successor's coordination head.
                    if lease.status in {"collecting", "sealed"}:
                        lease.status = action
                    if head.active_run_id == run_id:
                        head.active_run_id = None
                        head.lease_until = 0
                elif action != "read":
                    raise RefreshRejected("source_refresh_invalid_action")
                await self._save(cur, user.org_id, head, lease)
                return lease.public()

    async def validate(self, cur, body, *, user, session_id, seal=False, lock=True, scheduled_original_forms=None):
        capture = getattr(body, "capture", None)
        if scheduled_original_forms is not None or capture is not None and not session_id:
            await self._require_owner(cur, user=user, session_id=session_id, source_key=body.source_key,
                                      capability=scheduled_original_forms, admission=lock and not seal)
        head = await self._head(cur, user.org_id, body.source_key, lock=lock)
        now = await self._clock(cur)
        if capture is None:
            if head.active_run_id and head.lease_until > now:
                raise RefreshRejected("source_refresh_busy")
            # Legacy automatic and manual requests are indistinguishable.
            # Coordinated mode rejects both unless the new manual-file entry
            # explicitly declares its intent; this grants no ordering bypass.
            if getattr(body, "lark_import_intent", None) != "manual_file":
                raise RefreshRejected("source_refresh_client_update_required")
            return None
        if body.import_mode != "incremental":
            raise RefreshRejected("source_refresh_incremental_required")
        lease = await self._run(cur, user.org_id, body.source_key, capture.run_id)
        await self._require_owner(cur, user=user, session_id=session_id, source_key=body.source_key,
                                  capability=scheduled_original_forms, lease=lease, admission=lock and not seal)
        inventory = getattr(body, "inventory", body)
        if not hasattr(inventory, "items") or not hasattr(inventory, "protocol"):
            raise RefreshRejected("source_refresh_delta_required")
        digest = manifest_hash(inventory)
        if (capture.generation != lease.generation or body.base_revision != lease.base_revision
                or capture.export_scope_id != SOURCES[body.source_key]
                or inventory.protocol != "source.delta.lark.v2"):
            raise RefreshRejected("source_refresh_input_changed")
        identity = dict(now=now, user_id=user.user_id, session_id=session_id)
        if seal:
            lease.seal(head, artifact_hash=capture.artifact_sha256, artifact_bytes=capture.artifact_bytes,
                       manifest_hash=digest, **identity)
            await self._save(cur, user.org_id, head, lease)
        else:
            lease.require_commit(head, source_key=body.source_key, generation=capture.generation,
                base_revision=body.base_revision, artifact_hash=capture.artifact_sha256,
                artifact_bytes=capture.artifact_bytes, manifest_hash=digest,
                idempotency_key=body.idempotency_key, **identity)
        return ValidatedRefresh(head, lease, lease.hard_deadline if lock and not seal else None)

    async def finish(self, cur, context, *, user, session_id, audit_id, source_batch_id, scheduled_original_forms=None):
        # Called after all business work, on exactly the same transaction cursor.
        if context.commit_deadline is None:
            raise RefreshRejected("source_refresh_commit_not_admitted")
        await self._require_owner(cur, user=user, session_id=session_id, source_key=context.lease.source_key,
                                  capability=scheduled_original_forms, lease=context.lease)
        context.lease.complete(context.head, now=await self._clock(cur),
                               user_id=user.user_id, session_id=session_id,
                               commit_deadline=context.commit_deadline)
        context.lease.audit_id = audit_id
        context.lease.source_batch_id = source_batch_id
        await self._save(cur, user.org_id, context.head, context.lease)
