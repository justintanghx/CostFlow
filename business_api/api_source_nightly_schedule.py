"""Opt-in source-scoped nightly dispatch over the existing schedule configuration.

This owns no collector or writer. The publisher must call mark_published() with
its transaction cursor, after a complete one-source publication under the same
claim. A failed attempt never changes the currently published source version.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time

from psycopg.errors import LockNotAvailable

from costflow.integrations.lark_api_registry import _identifier, registered_sources

from .api_nightly_schedule import LEASE_SECONDS, _authorize, _claim_overlap_mutex
from .api_source_staging import digest, require_enabled
from .auth import ScheduledSfhActorRevoked
from .impact import ImpactGraph
from .permissions import (
    ACTION_IMPORT_PROJECT_MASTER,
    ACTION_IMPORT_SOURCE_DATA,
    ACTION_IMPORT_VENDOR_MASTER,
    check_business_permission,
)
from .sessions import SessionCheckError

MAX_ATTEMPTS = 3
RETRY_SECONDS = (0, 60, 300, 0)
ORIGINAL_IMPORT_FEATURE = "BUSINESS_API_SCHEDULED_ORIGINAL_IMPORT_ENABLED"
ORIGINAL_IMPORT_DENIED = "api_source_original_import_authorization_denied"
ORIGINAL_IMPORT_PROTOCOL = "source-original-import-authorization-v1"
BACKEND_IMPORT_PROTOCOL = "source-config-import-v1"
SERVER_CONFIGURATION_PROTOCOL = "server-local-source-configuration-v1"
_NATIVE_SOURCES = {"speed_lark", "payment"}
_IMPORT_ACTIONS = {"speed_lark": ACTION_IMPORT_SOURCE_DATA, "payment": ACTION_IMPORT_SOURCE_DATA,
                   "project_master": ACTION_IMPORT_PROJECT_MASTER,
                   "vendor_master": ACTION_IMPORT_VENDOR_MASTER,
                   "sfh_contracts": "import_contract_ledger"}


def source_import_type(source_id):
    return "contract_ledger" if source_id == "sfh_contracts" else source_id


def source_import_protocol(source_id):
    if source_id == "sfh_contracts":
        from .source_contract_authorization import BACKEND_PROTOCOL
        return BACKEND_PROTOCOL
    return BACKEND_IMPORT_PROTOCOL


def source_import_jobs(source_id, impact_graph):
    if source_id == "project_master":
        from .flow_contract_scope import project_contract_impact
        return project_contract_impact(impact_graph.resolve("import", source_id)).compute_jobs
    if source_id == "sfh_contracts":
        from .source_contract_authorization import COMPUTE_JOBS
        return COMPUTE_JOBS
    return impact_graph.resolve("import", "source_rows" if source_id in _NATIVE_SOURCES else source_id).compute_jobs


def _scheduled_actor(source_id, user):
    if getattr(user, "role", None) != "scheduled_source":
        return False
    if (source_id not in {"project_master", "vendor_master"} or user.org_id != "local"
            or user.user_id != "api-source-nightly:" + source_id.replace("_", "-")):
        raise ValueError(ORIGINAL_IMPORT_DENIED)
    return True


def _actor_snapshot(user):
    _authorize(user)
    if (not isinstance(user.user_id, str) or not user.user_id.strip()
            or type(user.project_ids) is not list
            or any(type(value) is not str for value in user.project_ids)):
        raise ValueError(ORIGINAL_IMPORT_DENIED)
    return {"user_id": user.user_id, "role": user.role, "org_id": user.org_id,
            "project_ids": list(user.project_ids)}


def _server_configuration_operator(value):
    """Validate the separate Unix operator audit; it never becomes a user role."""
    if (not isinstance(value, dict) or set(value) != {
            "protocol", "transport", "host", "unix_user", "unix_uid", "executor_uid"}
            or value["protocol"] != SERVER_CONFIGURATION_PROTOCOL
            or value["transport"] != "ssh_sudo"
            or type(value["unix_uid"]) is not int or value["unix_uid"] < 0
            or type(value["executor_uid"]) is not int or value["executor_uid"] != 0):
        raise ValueError("api_source_server_operator_invalid")
    import re
    if (type(value["host"]) is not str or not re.fullmatch(r"[A-Za-z0-9_.-]{1,253}", value["host"])
            or type(value["unix_user"]) is not str
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value["unix_user"])):
        raise ValueError("api_source_server_operator_invalid")
    return dict(value)


def _server_operator_subject(operator):
    return "server-operator:" + operator["host"] + ":" + str(operator["unix_uid"]) + ":" + operator["unix_user"]


def _backend_configuration(source_id, user, revision, enabled, publish_enabled, *, operator=None):
    if source_id in _NATIVE_SOURCES:
        from costflow.integrations.native_approval_source import CHANNELS
        channel = "payment_lark" if source_id == "payment" else source_id
        templates = sorted(template for template, key in CHANNELS.items() if key == channel)
        return {"protocol":"native-approval-source.v1","org_id":user.org_id,"source_id":source_id,
                "approval_codes":templates,"config_revision":revision,"enabled":enabled,
                "publish_enabled":publish_enabled,"configured_actor":_actor_snapshot(user)}
    registration = next(item for item in registered_sources() if item.source_id == source_id)
    result = {"protocol": BACKEND_IMPORT_PROTOCOL, "org_id": user.org_id, "source_id": source_id,
            "config_revision": revision, "enabled": enabled, "publish_enabled": publish_enabled,
            "registered_sheet_id": registration.sheet_id, "registration_hash": registration.registration_hash,
            "backend_actor": "api-source-nightly:" + source_id.replace("_", "-"),
            "configured_actor": _actor_snapshot(user)}
    if source_id == "sfh_contracts":
        from .source_contract_authorization import configuration_capability
        result["source_contract_import"] = configuration_capability()
    if operator is not None:
        result["configuration_operator"] = _server_configuration_operator(operator)
    return result


def original_import_key(org_id, user_id, source_id, slot_date, config_revision, run_id=None):
    if run_id is None:
        return "nightly-master-" + digest([org_id,user_id,source_id,slot_date,config_revision])
    canonical = str(uuid.UUID(run_id))
    if canonical != run_id:
        raise ValueError("api_source_run_identity_invalid")
    return "source-master-run-" + digest([org_id,user_id,source_id,canonical])


def _valid_slot_limit(value):
    # None is an explicit unbounded business-update grant. Positive legacy
    # grants stay bounded; bool/zero/negative values are never capabilities.
    return value is None or type(value) is int and value > 0


def _aware_timestamp(value):
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value) if isinstance(value, str) else value
        if not isinstance(parsed, datetime) or parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
        return parsed.astimezone(UTC)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("api_source_original_import_authorization_invalid") from None


async def require_original_import_config_authority(app, *, user, source_id, session_id):
    """The existing admin route additionally requires a real import-capable session."""
    from fastapi import HTTPException

    _authorize(user)
    checker = app.state.session_checker
    if (source_id not in _IMPORT_ACTIONS or not callable(getattr(checker, "require_active", None))
            or not checker.enabled or not isinstance(session_id, str) or not session_id.strip()):
        raise HTTPException(403, detail={"code": ORIGINAL_IMPORT_DENIED})
    try:
        await checker.require_active(user=user, session_id=session_id)
    except SessionCheckError as error:
        raise HTTPException(401, detail={"code": error.code}) from None
    decision = await check_business_permission(app.state.repository, user,
                                               action=_IMPORT_ACTIONS[source_id])
    if not decision.allowed:
        raise HTTPException(403, detail={"code": ORIGINAL_IMPORT_DENIED})
    return session_id



@dataclass(frozen=True)
class SourceClaim:
    source_id: str
    slot_date: date
    config_revision: int
    generation: int
    claim_id: str
    run_id: str | None = None


def _source(source_id: str) -> str:
    # Three provider tables form one Speed business source and one slot.
    if source_id in {"speed_1", "speed_2", "speed_3"} or (
            source_id != "speed_lark" and source_id not in {
                item.source_id for item in registered_sources()}):
        raise ValueError("api_source_schedule_unknown_source")
    return source_id


class ApiSourceNightlySchedule:
    def __init__(self, pool, *, authorization_deadline=None, impact_graph=None, repository=None, registered_master_resolver=None, current_actor_resolver=None, sfh_actor_resolver=None, native_actor_resolvers=None):
        self.pool = pool
        self.repository = repository
        self.registered_master_resolver = registered_master_resolver
        self.current_actor_resolver = current_actor_resolver
        self.sfh_actor_resolver = sfh_actor_resolver
        self.native_actor_resolvers = dict(native_actor_resolvers or {})
        self.authorization_deadline = authorization_deadline
        self.impact_graph = impact_graph or ImpactGraph()

    def _actor_reader(self, source_id):
        if source_id == "sfh_contracts":
            return self.sfh_actor_resolver
        if source_id in _NATIVE_SOURCES:
            return self.native_actor_resolvers.get(source_id)
        return self.current_actor_resolver

    async def configure_from_server_operator(self, source_id, *, configured_user_id, operator,
                                             enabled, time_zone, local_time,
                                             expected_config_revision):
        """Delegate a source using a real root-only maintenance operation, not a session."""
        from .models import UserContext
        if (source_id in _NATIVE_SOURCES or source_id == "sfh_contracts" or not hasattr(os, "geteuid") or os.geteuid() != 0
                or not callable(self.current_actor_resolver)
                or str(uuid.UUID(configured_user_id)) != configured_user_id):
            raise ValueError("api_source_server_operator_invalid")
        operator = _server_configuration_operator(operator)
        user = await self.current_actor_resolver(configured_user_id)
        if (not isinstance(user, UserContext) or user.user_id != configured_user_id
                or user.force_password_change):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        await self.configure(source_id, user=user, enabled=enabled, time_zone=time_zone,
            local_time=local_time, expected_config_revision=expected_config_revision,
            bind_import_actor=True, _server_operator=operator)
        return await self.status(source_id, user=user)

    async def configure(self, source_id: str, *, user, enabled: bool,
                        time_zone: str, local_time: time,
                        expected_config_revision: int | None = None,
                        original_import_authorization: dict | None = None,
                        authorization_deadline=None, actor_session_id: str = "", bind_import_actor: bool = False,
                        _server_operator=None):
        """Set one source clock without changing the legacy all-source clock."""
        _authorize(user)
        source_id = _source(source_id)
        operator = None
        if _server_operator is not None:
            # Only the root-only local command supplies this argument. No HTTP
            # route accepts it, and no human session is manufactured for it.
            if (not hasattr(os, "geteuid") or os.geteuid() != 0
                    or not bind_import_actor or actor_session_id
                    or original_import_authorization is not None):
                raise ValueError("api_source_server_operator_invalid")
            operator = _server_configuration_operator(_server_operator)
        if (type(enabled) is not bool or not isinstance(time_zone, str)
                or not 1 <= len(time_zone) <= 100 or not isinstance(local_time, time)
                or local_time.tzinfo is not None or local_time.microsecond):
            raise ValueError("api_source_schedule_config_invalid")
        if (expected_config_revision is not None and
                (type(expected_config_revision) is not int or expected_config_revision < 0)):
            raise ValueError("api_source_schedule_config_revision_invalid")
        if source_id in _NATIVE_SOURCES and bind_import_actor and (operator is not None
                or not actor_session_id or expected_config_revision is None or user.user_id == "local"):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        if type(bind_import_actor) is not bool or bind_import_actor and (
                source_id not in _IMPORT_ACTIONS or original_import_authorization is not None):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        if source_id == "sfh_contracts":
            from .source_contract_authorization import RUNTIME_FEATURE
            if (not bind_import_actor or original_import_authorization is not None
                    or expected_config_revision is None
                    or operator is not None or not isinstance(actor_session_id, str) or not actor_session_id.strip()
                    or enabled and os.environ.get(RUNTIME_FEATURE, "0") != "1"):
                raise ValueError(ORIGINAL_IMPORT_DENIED)
        if bind_import_actor:
            if self.repository is None or self.repository._pool is not self.pool:
                raise ValueError(ORIGINAL_IMPORT_DENIED)
            if source_id == "sfh_contracts" or source_id in _NATIVE_SOURCES:
                from .models import UserContext
                if not callable(self._actor_reader(source_id)):
                    raise ValueError(ORIGINAL_IMPORT_DENIED)
                current = await self._actor_reader(source_id)(user.user_id)
                if (type(user) is not UserContext or type(current) is not UserContext
                        or current.force_password_change or user.user_id == "local"
                        or _actor_snapshot(current) != _actor_snapshot(user)):
                    raise ValueError(ORIGINAL_IMPORT_DENIED)
            decision = await check_business_permission(self.repository, user, action=_IMPORT_ACTIONS[source_id])
            if not decision.allowed:
                raise ValueError(ORIGINAL_IMPORT_DENIED)
            _actor_snapshot(user)
        authorization = original_import_authorization
        if authorization is not None:
            if (source_id not in {"project_master", "vendor_master"} or not isinstance(authorization, dict)
                    or type(authorization.get("enabled")) is not bool
                    or expected_config_revision is None or not isinstance(actor_session_id, str)
                    or not actor_session_id.strip() or len(actor_session_id) > 200):
                raise ValueError("api_source_original_import_authorization_invalid")
            if authorization["enabled"]:
                registration = next(item for item in registered_sources() if item.source_id == source_id)
                jobs = authorization.get("job_types")
                if (set(authorization) not in ({"enabled", "expires_at", "registration_hash", "job_types"},
                                             {"enabled", "expires_at", "registration_hash", "job_types", "max_slots"})
                        or authorization.get("max_slots") is not None
                        or not enabled or os.environ.get(ORIGINAL_IMPORT_FEATURE, "0") != "1"
                        or authorization["registration_hash"] != registration.registration_hash
                        or type(jobs) is not list or any(type(job) is not str for job in jobs)
                        or len(jobs) != len(set(jobs))
                        or set(jobs) != set(self.impact_graph.resolve("import", source_id).compute_jobs)):
                    raise ValueError("api_source_original_import_authorization_invalid")
                expires = _aware_timestamp(authorization["expires_at"])
                deadline = _aware_timestamp(self.authorization_deadline)
                if (authorization_deadline is not None
                        and _aware_timestamp(authorization_deadline) != deadline):
                    raise ValueError("api_source_original_import_authorization_invalid")
                if expires > deadline:
                    raise ValueError("api_source_original_import_authorization_invalid")
            elif set(authorization) != {"enabled"}:
                raise ValueError("api_source_original_import_authorization_invalid")
        if enabled:
            require_enabled()
            if (os.environ.get("BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED", "0") != "1"
                    or os.environ.get("BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED", "0") != "1"):
                raise ValueError("api_source_schedule_worker_disabled")
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select 1 from pg_timezone_names where name=%s", (time_zone,))
                if await cur.fetchone() is None:
                    raise ValueError("api_source_schedule_unknown_time_zone")
                await cur.execute(
                    "insert into business_api_source_schedule_configs(org_id,source_id) "
                    "values(%s,%s) on conflict do nothing", (user.org_id, source_id))
                created = cur.rowcount == 1
                await cur.execute(
                    "select * from business_api_source_schedule_configs "
                    "where org_id=%s and source_id=%s for update", (user.org_id, source_id))
                row = await cur.fetchone()
                if (expected_config_revision is not None and
                        ((expected_config_revision == 0 and not created) or
                         (expected_config_revision > 0 and
                          (created or row["config_revision"] != expected_config_revision)))):
                    raise ValueError("api_source_schedule_config_revision_changed")
                bind_changed = False
                if bind_import_actor:
                    if operator is not None:
                        current = await self._actor_reader(source_id)(user.user_id)
                        if (current is None or current.force_password_change
                                or _actor_snapshot(current) != _actor_snapshot(user)):
                            raise ValueError(ORIGINAL_IMPORT_DENIED)
                        decision = await check_business_permission(self.repository, current,
                            action=_IMPORT_ACTIONS[source_id])
                        if not decision.allowed:
                            raise ValueError(ORIGINAL_IMPORT_DENIED)
                    await cur.execute("select user_id,payload from business_mutations "
                        "where entity_key=%s and operation='configure_source_schedule' "
                        "and entity_type='source_schedule' and entity_id=%s and revision=%s",
                        ("source_schedule:" + source_id, source_id, row["config_revision"]))
                    bindings = await cur.fetchall()
                    expected_binding = _backend_configuration(source_id,user,row["config_revision"],enabled,enabled,operator=operator)
                    audit_user = _server_operator_subject(operator) if operator is not None else user.user_id
                    bind_changed = (len(bindings) != 1 or bindings[0]["user_id"] != audit_user
                                    or bindings[0]["payload"] != expected_binding)
                if (row["enabled"], row["publish_enabled"], row["time_zone"],
                        row["local_time"]) != (enabled, enabled, time_zone, local_time) or authorization is not None or bind_changed:
                    await cur.execute(
                        "update business_api_source_schedule_configs "
                        "set enabled=%s,publish_enabled=%s,time_zone=%s,local_time=%s,"
                        "config_revision=config_revision+1,activated_at=clock_timestamp() "
                        "where org_id=%s and source_id=%s",
                        (enabled, enabled, time_zone, local_time, user.org_id, source_id))
                    await cur.execute(
                        "update business_api_source_schedule_slots "
                        "set state='cancelled',failure_code='config_changed',retry_at=null "
                        "where org_id=%s and source_id=%s "
                        "and state in ('ready','running','retry_wait')",
                        (user.org_id, source_id))
                    if bind_import_actor:
                        from psycopg.types.json import Jsonb
                        payload = _backend_configuration(source_id,user,row["config_revision"]+1,enabled,enabled,operator=operator)
                        await cur.execute(
                            "insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,"
                            "entity_key,actor_session_id,operation,entity_type,entity_id,base_revision,revision,payload) "
                            "values(%s,%s,%s,%s,%s,%s,'configure_source_schedule','source_schedule',%s,%s,%s,%s)",
                            (str(uuid.uuid4()),str(uuid.uuid4()),str(uuid.uuid4()),audit_user,
                             "source_schedule:"+source_id,actor_session_id,source_id,
                             row["config_revision"],row["config_revision"]+1,Jsonb(payload)))
                    if authorization is not None:
                        await cur.execute("select clock_timestamp() as db_now")
                        now = (await cur.fetchone())["db_now"]
                        if authorization["enabled"] and expires <= now:
                            raise ValueError("api_source_original_import_authorization_invalid")
                        grant_id = str(uuid.uuid4())
                        registration = next(item for item in registered_sources() if item.source_id == source_id)
                        grant = {"protocol": ORIGINAL_IMPORT_PROTOCOL, "enabled": authorization["enabled"],
                            "grant_id": grant_id, "org_id": user.org_id, "source_id": source_id,
                            "config_revision": row["config_revision"] + 1,
                            "subject_id": "api-source-nightly:" + source_id.replace("_", "-"),
                            "action": _IMPORT_ACTIONS[source_id], "registered_sheet_id": registration.sheet_id,
                            "registration_hash": registration.registration_hash, "import_mode": "incremental",
                            "expires_at": expires.isoformat() if authorization["enabled"] else None,
                            "job_types": sorted(authorization["job_types"]) if authorization["enabled"] else [],
                            "max_slots": authorization.get("max_slots"), "max_imports_per_slot": 1,
                            "authorized_by": user.user_id}
                        from psycopg.types.json import Jsonb
                        await cur.execute(
                            "insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,"
                            "entity_key,actor_session_id,operation,entity_type,entity_id,base_revision,revision,payload) "
                            "values(%s,%s,%s,%s,%s,%s,'authorize_original_import','source_schedule',%s,%s,%s,%s)",
                            (grant_id, str(uuid.uuid4()), str(uuid.uuid4()), user.user_id,
                             "source_schedule:" + source_id, actor_session_id, source_id,
                             row["config_revision"], row["config_revision"] + 1, Jsonb(grant)))

    async def configured_import_actor(self, source_id, *, cursor=None):
        """Bind the current trusted identity to the authenticated configuration owner."""
        from .models import UserContext
        source_id = _source(source_id)
        if source_id not in _IMPORT_ACTIONS or self.repository is None or self.repository._pool is not self.pool:
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        if cursor is None:
            async with self.pool.connection() as conn:
                async with conn.cursor() as cur:
                    return await self.configured_import_actor(source_id,cursor=cur)
        await cursor.execute("select * from business_api_source_schedule_configs "
            "where org_id='local' and source_id=%s for share",(source_id,))
        config = await cursor.fetchone()
        if not config or not config["enabled"] or not config["publish_enabled"]:
            return None
        await cursor.execute("select user_id,actor_session_id,payload from business_mutations "
            "where entity_key=%s and operation='configure_source_schedule' "
            "and entity_type='source_schedule' and entity_id=%s and revision=%s",
            ("source_schedule:"+source_id,source_id,config["config_revision"]))
        rows = await cursor.fetchall()
        if len(rows)!=1 or not isinstance(rows[0]["payload"],dict):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        payload=rows[0]["payload"]
        snapshot=payload.get("configured_actor")
        operator = payload.get("configuration_operator")
        if (source_id == "sfh_contracts" or source_id in _NATIVE_SOURCES) and (operator is not None
                or not str(rows[0].get("actor_session_id") or "").strip()):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        if operator is not None:
            operator = _server_configuration_operator(operator)
            if rows[0].get("actor_session_id") != "":
                raise ValueError(ORIGINAL_IMPORT_DENIED)
        elif source_id == "sfh_contracts" and not str(rows[0].get("actor_session_id") or "").strip():
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        audit_user = _server_operator_subject(operator) if operator is not None else snapshot.get("user_id") if isinstance(snapshot, dict) else None
        if (not isinstance(snapshot,dict) or set(snapshot)!={"user_id","role","org_id","project_ids"}
                or rows[0]["user_id"]!=audit_user or type(snapshot["project_ids"]) is not list
                or any(type(value) is not str for value in snapshot["project_ids"])
                or any(type(snapshot[key]) is not str for key in ("user_id","role","org_id"))):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        recorded_user=UserContext(**snapshot)
        if payload!=_backend_configuration(source_id,recorded_user,config["config_revision"],True,True,operator=operator):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        # The audit proves who configured this source, never their current role.
        # Only the app-owned identity backend may resolve that principal again;
        # no bearer/session or old role snapshot is used as a substitute.
        if not callable(self._actor_reader(source_id)):
            raise ValueError("api_source_backend_identity_unwired")
        user=await self._actor_reader(source_id)(snapshot["user_id"])
        if (not isinstance(user,UserContext) or user.user_id!=snapshot["user_id"]
                or user.org_id!=snapshot["org_id"]):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        if source_id == "sfh_contracts":
            if type(user) is not UserContext or user.user_id == "local":
                raise ValueError(ORIGINAL_IMPORT_DENIED)
            if user.force_password_change or user.role not in {"admin", "super_admin"}:
                raise ScheduledSfhActorRevoked(user.user_id)
        if user.force_password_change:
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        _actor_snapshot(user)
        if source_id == "sfh_contracts" and (type(user) is not UserContext or user.user_id == "local"):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        decision=await check_business_permission(self.repository,user,action=_IMPORT_ACTIONS[source_id])
        if not decision.allowed:
            if source_id == "sfh_contracts" and decision.allowed is False:
                raise ScheduledSfhActorRevoked(user.user_id, ORIGINAL_IMPORT_DENIED)
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        return user

    async def _resolved_master_registration(self, registration):
        """Revalidate a registered Wiki through the original resolver, never from request tokens."""
        from dataclasses import replace
        if registration.document_kind == "sheets":
            resolved = registration
        elif registration.document_kind == "wiki" and callable(self.registered_master_resolver):
            resolved = await self.registered_master_resolver(registration)
        else:
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        try:
            if (type(resolved) is not type(registration) or resolved.document_kind != "sheets"
                    or not resolved.sheet_id or _identifier(resolved.document_token) != resolved.document_token
                    or resolved != replace(registration,document_kind="sheets",document_token=resolved.document_token)):
                raise ValueError()
        except (ValueError,TypeError,AttributeError):
            raise ValueError(ORIGINAL_IMPORT_DENIED) from None
        return resolved

    async def require_backend_import_authorization(self, source_id, *, user, claim=None,
            request=None, cursor=None, job_types=(), native_page_admission=None):
        """Recheck the real configurer, source configuration and persistent run in the writer transaction."""
        if cursor is None:
            async with self.pool.connection() as conn:
                async with conn.cursor() as cur:
                    return await self.require_backend_import_authorization(source_id,user=user,
                        claim=claim,request=request,cursor=cur,job_types=job_types,
                        native_page_admission=native_page_admission)
        if native_page_admission and (source_id not in _NATIVE_SOURCES or claim is None or request or job_types):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        cur=cursor
        actual=await self.configured_import_actor(source_id,cursor=cur)
        if actual is None or _actor_snapshot(actual)!=_actor_snapshot(user):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        require_enabled()
        if (os.environ.get("BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED","0")!="1"
                or os.environ.get("BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED","0")!="1"):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        if source_id in _NATIVE_SOURCES and (request is not None or job_types and claim is None):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        registration = next((item for item in registered_sources() if item.source_id == source_id), None)
        allowed=source_import_jobs(source_id, self.impact_graph)
        if source_id == "sfh_contracts":
            from .source_contract_authorization import RUNTIME_FEATURE
            if os.environ.get(RUNTIME_FEATURE, "0") != "1":
                raise ValueError(ORIGINAL_IMPORT_DENIED)
        if (not isinstance(job_types,(tuple,list)) or any(type(job) is not str for job in job_types)
                or len(job_types)!=len(set(job_types)) or not set(job_types).issubset(allowed)):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        origin=None
        if request is not None:
            contract_source = source_id == "sfh_contracts"
            if contract_source:
                from .source_contract_authorization import require_source_binding
                require_source_binding(request.source_binding)
                resolved_registration = None
            else:
                resolved_registration = await self._resolved_master_registration(registration)
            origin,binding=request.scheduled_authorization,request.source_binding
            if (not isinstance(origin,dict) or set(origin)!={"protocol","source_id","slot_date",
                    "config_revision","generation","claim_id","run_id","configured_by","backend_actor"}
                    or origin["protocol"]!=source_import_protocol(source_id) or origin["source_id"]!=source_id
                    or origin["configured_by"]!=user.user_id
                    or origin["backend_actor"]!="api-source-nightly:"+source_id.replace("_","-")
                    or type(origin["config_revision"]) is not int
                    or type(origin["generation"]) is not int or not 1<=origin["generation"]<=MAX_ATTEMPTS
                    or request.org_id!=user.org_id or request.actor_session_id!=""
                    or request.import_type!=source_import_type(source_id) or request.import_mode!="incremental" or request.project_ids
                    or not isinstance(binding,dict)
                    or (not contract_source and (set(binding)!={"source_id","registered_sheet_id","worksheet_title","registration_hash","file_hash","provider_namespace"}
                    or binding["source_id"]!=source_id or binding["registered_sheet_id"]!=registration.sheet_id
                    or binding["registration_hash"]!=registration.registration_hash
                    or not isinstance(binding["worksheet_title"],str) or not binding["worksheet_title"].strip()
                    or len(binding["worksheet_title"])>128
                    or not isinstance(binding["file_hash"],str) or len(binding["file_hash"])!=64
                    or any(c not in "0123456789abcdef" for c in binding["file_hash"])
                    or type(binding["provider_namespace"]) is not list or len(binding["provider_namespace"])!=4
                    or binding["provider_namespace"]!=[registration.tenant,"international",
                        resolved_registration.document_token,registration.sheet_id]))):
                raise ValueError(ORIGINAL_IMPORT_DENIED)
            try:
                self._run_id(origin["run_id"])
                if str(uuid.UUID(origin["claim_id"]))!=origin["claim_id"]:
                    raise ValueError()
                origin_date=date.fromisoformat(origin["slot_date"])
                if origin_date.isoformat()!=origin["slot_date"]:
                    raise ValueError()
                if not contract_source:
                    for part in binding["provider_namespace"]:
                        _identifier(part)
            except (ValueError,TypeError,AttributeError):
                raise ValueError(ORIGINAL_IMPORT_DENIED) from None
            if request.idempotency_key!=original_import_key(user.org_id,user.user_id,source_id,
                    origin["slot_date"],origin["config_revision"],origin["run_id"]):
                raise ValueError(ORIGINAL_IMPORT_DENIED)
            if claim is None:
                await cur.execute("select * from business_api_source_schedule_slots "
                    "where org_id=%s and source_id=%s and run_id=%s for update",
                    (user.org_id,source_id,origin["run_id"]))
                slot=await cur.fetchone()
                if not slot:
                    raise ValueError(ORIGINAL_IMPORT_DENIED)
                claim=SourceClaim(source_id,slot["slot_date"],slot["config_revision"],
                    slot["generation"],str(slot["claim_id"]),str(slot["run_id"]))
        if claim is not None:
            if (not isinstance(claim,SourceClaim) or claim.source_id!=source_id
                    or type(claim.generation) is not int or not 1<=claim.generation<=MAX_ATTEMPTS):
                raise ValueError(ORIGINAL_IMPORT_DENIED)
            self._run_id(claim.run_id)
            if (origin is not None and (origin["run_id"]!=claim.run_id
                    or origin["slot_date"]!=claim.slot_date.isoformat()
                    or origin["config_revision"]!=claim.config_revision or origin["generation"]>claim.generation
                    or origin["generation"]==claim.generation and origin["claim_id"]!=claim.claim_id)):
                raise ValueError(ORIGINAL_IMPORT_DENIED)
            slot=await self._locked_claim(cur,claim,user.org_id, for_update=not native_page_admission)
            if native_page_admission is not None and slot["state"] != "running":
                raise ValueError("native_approval_schedule_claim_inactive")
            if slot["state"]=="published":
                receipt=slot.get("publication_receipt")
                if (not isinstance(receipt,dict)
                        or set(receipt)!={"source_id","slot_date","claim_id","batch_id","source_hash","dependency_hash"}
                        or receipt["source_id"]!=source_id or receipt["slot_date"]!=claim.slot_date.isoformat()
                        or receipt["claim_id"]!=claim.claim_id
                        or not isinstance(receipt["batch_id"],str) or not receipt["batch_id"]
                        or any(not isinstance(receipt[key],str) or len(receipt[key])!=64
                            or any(c not in "0123456789abcdef" for c in receipt[key])
                            for key in ("source_hash","dependency_hash"))
                        or request is not None and receipt["source_hash"]!=request.source_binding["file_hash"]):
                    raise ValueError(ORIGINAL_IMPORT_DENIED)
        elif job_types:
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        return {"protocol":source_import_protocol(source_id),"source_id":source_id,
                "configured_by":user.user_id,"backend_actor":"api-source-nightly:"+source_id.replace("_","-")}

    async def require_original_import_authorization(self, source_id, *, user, claim=None,
            request=None, cursor=None, job_types=()):
        """Recheck current authorization, registry and lease, including after publication.

        Stored origin metadata is evidence only. The live slot is always read from
        the database; an old generation never supplies the current lease owner.
        """
        if (not _scheduled_actor(source_id, user)
                or os.environ.get(ORIGINAL_IMPORT_FEATURE, "0") != "1"):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        if cursor is None:
            async with self.pool.connection() as conn:
                async with conn.cursor() as cur:
                    return await self.require_original_import_authorization(source_id, user=user,
                        claim=claim, request=request, cursor=cur, job_types=job_types)
        cur = cursor
        try:
            deadline = _aware_timestamp(self.authorization_deadline)
        except ValueError:
            raise ValueError(ORIGINAL_IMPORT_DENIED) from None
        require_enabled()
        if (os.environ.get("BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED", "0") != "1"
                or os.environ.get("BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED", "0") != "1"):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        await cur.execute(
            "select *,clock_timestamp() as db_now from business_api_source_schedule_configs "
            "where org_id=%s and source_id=%s for share", (user.org_id, source_id))
        config = await cur.fetchone()
        if (not config or not config["enabled"] or not config["publish_enabled"]
                or config["db_now"] >= deadline):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        await cur.execute(
            "select audit_id,user_id,actor_session_id,payload from business_mutations "
            "where entity_key=%s and operation='authorize_original_import' "
            "and entity_type='source_schedule' and entity_id=%s and revision=%s",
            ("source_schedule:" + source_id, source_id, config["config_revision"]))
        rows = await cur.fetchall()
        if len(rows) != 1:
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        audit, grant = rows[0], rows[0]["payload"]
        registration = next(item for item in registered_sources() if item.source_id == source_id)
        expected = {"protocol", "enabled", "grant_id", "org_id", "source_id", "config_revision",
                    "subject_id", "action", "registered_sheet_id", "registration_hash", "import_mode",
                    "expires_at", "job_types", "authorized_by", "max_slots", "max_imports_per_slot"}
        if (not isinstance(grant, dict) or set(grant) != expected or grant["enabled"] is not True
                or grant["protocol"] != ORIGINAL_IMPORT_PROTOCOL or grant["grant_id"] != audit["audit_id"]
                or not audit["user_id"] or not audit["actor_session_id"]
                or grant["authorized_by"] != audit["user_id"] or grant["org_id"] != user.org_id
                or grant["source_id"] != source_id or grant["subject_id"] != user.user_id
                or type(grant["config_revision"]) is not int or grant["config_revision"] != config["config_revision"]
                or grant["action"] != _IMPORT_ACTIONS[source_id] or grant["import_mode"] != "incremental"
                or not _valid_slot_limit(grant["max_slots"])
                or type(grant["max_imports_per_slot"]) is not int or grant["max_imports_per_slot"] != 1
                or grant["registered_sheet_id"] != registration.sheet_id
                or grant["registration_hash"] != registration.registration_hash
                or type(grant["job_types"]) is not list
                or any(type(job) is not str for job in grant["job_types"])
                or len(grant["job_types"]) != len(set(grant["job_types"]))
                or set(grant["job_types"]) != set(self.impact_graph.resolve("import", source_id).compute_jobs)
                or not isinstance(job_types, (list, tuple))
                or any(type(job) is not str for job in job_types)
                or not set(job_types).issubset(grant["job_types"])):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        try:
            expires = _aware_timestamp(grant["expires_at"])
        except ValueError:
            raise ValueError(ORIGINAL_IMPORT_DENIED) from None
        if not config["db_now"] < expires <= deadline:
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        origin = None
        if request is not None:
            origin, binding = request.scheduled_authorization, request.source_binding
            if (not isinstance(origin, dict)
                    or set(origin) not in ({"source_id", "slot_date", "config_revision", "generation", "claim_id", "grant_id"},
                        {"source_id", "slot_date", "config_revision", "generation", "claim_id", "grant_id", "run_id"})
                    or origin["source_id"] != source_id or origin["grant_id"] != grant["grant_id"]
                    or type(origin["config_revision"]) is not int or origin["config_revision"] != grant["config_revision"]
                    or type(origin["generation"]) is not int or not 1 <= origin["generation"] <= MAX_ATTEMPTS
                    or request.org_id != user.org_id or request.actor_session_id != ""
                    or request.import_type != source_id or request.import_mode != "incremental" or request.project_ids
                    or request.idempotency_key != original_import_key(user.org_id,user.user_id,source_id,
                        origin["slot_date"],origin["config_revision"],origin.get("run_id"))
                    or not isinstance(binding, dict)
                    or set(binding) != {"source_id", "registered_sheet_id", "worksheet_title", "registration_hash", "file_hash", "provider_namespace"}
                    or binding["source_id"] != source_id or binding["registered_sheet_id"] != registration.sheet_id
                    or binding["registration_hash"] != registration.registration_hash
                    or not isinstance(binding["worksheet_title"], str) or not binding["worksheet_title"].strip()
                    or len(binding["worksheet_title"]) > 128
                    or not isinstance(binding["file_hash"], str) or len(binding["file_hash"]) != 64
                    or any(c not in "0123456789abcdef" for c in binding["file_hash"])
                    or type(binding["provider_namespace"]) is not list or len(binding["provider_namespace"]) != 4
                    or binding["provider_namespace"][:2] != [registration.tenant, "international"]
                    or binding["provider_namespace"][3] != registration.sheet_id):
                raise ValueError(ORIGINAL_IMPORT_DENIED)
            try:
                if "run_id" in origin:
                    self._run_id(origin["run_id"])
                requested_date = date.fromisoformat(origin["slot_date"])
                if requested_date.isoformat() != origin["slot_date"]:
                    raise ValueError
                uuid.UUID(origin["claim_id"])
                for part in binding["provider_namespace"]:
                    _identifier(part)
            except (ValueError, TypeError, AttributeError):
                raise ValueError(ORIGINAL_IMPORT_DENIED) from None
            if claim is None:
                if origin.get("run_id") is not None:
                    run_id = str(uuid.UUID(origin["run_id"]))
                    if run_id != origin["run_id"]:
                        raise ValueError(ORIGINAL_IMPORT_DENIED)
                    where,args = "run_id=%s",(run_id,)
                else:
                    where,args = "slot_date=%s and config_revision=%s and trigger_kind='legacy'",(requested_date,origin["config_revision"])
                await cur.execute("select run_id,slot_date,config_revision,generation,claim_id,trigger_kind "
                    "from business_api_source_schedule_slots where org_id=%s and source_id=%s and "
                    +where+" for update",(user.org_id,source_id,*args))
                current = await cur.fetchone()
                if not current:
                    raise ValueError(ORIGINAL_IMPORT_DENIED)
                claim = SourceClaim(source_id,current["slot_date"],current["config_revision"],
                    current["generation"],str(current["claim_id"]),
                    None if current["trigger_kind"]=='legacy' else str(current["run_id"]))
        if claim is not None:
            if (not isinstance(claim, SourceClaim) or claim.source_id != source_id
                    or claim.config_revision != grant["config_revision"]
                    or type(claim.generation) is not int or not 1 <= claim.generation <= MAX_ATTEMPTS):
                raise ValueError(ORIGINAL_IMPORT_DENIED)
            if origin is not None and (origin.get("run_id") != claim.run_id
                    or origin["slot_date"] != claim.slot_date.isoformat()
                    or origin["generation"] > claim.generation
                    or (origin["generation"] == claim.generation and origin["claim_id"] != claim.claim_id)):
                raise ValueError(ORIGINAL_IMPORT_DENIED)
            slot = await self._locked_claim(cur, claim, user.org_id)
            if (slot["config_revision"] != grant["config_revision"]
                    or claim.run_id is not None and str(slot.get("grant_id")) != grant["grant_id"]):
                raise ValueError(ORIGINAL_IMPORT_DENIED)
        elif job_types:
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        return dict(grant)

    async def status(self, source_id: str, *, user):
        """Read source-only config and last slot; no all-source rows are touched."""
        _authorize(user)
        source_id = _source(source_id)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select enabled,publish_enabled,time_zone,local_time,config_revision,"
                    "activated_at from business_api_source_schedule_configs "
                    "where org_id=%s and source_id=%s", (user.org_id, source_id))
                config = await cur.fetchone()
                await cur.execute(
                    "select run_id,slot_date,state,generation,claim_id,config_revision,failure_code,retry_at,"
                    "publication_receipt,trigger_kind,created_at from business_api_source_schedule_slots "
                    "where org_id=%s and source_id=%s order by created_at desc nulls last,slot_date desc,run_id desc limit 1",
                    (user.org_id, source_id))
                slot = await cur.fetchone()
                result = {"source_id": source_id, "configured": config is not None,
                          "config": dict(config) if config else None,
                          "latest_slot": dict(slot) if slot else None}
                return result

    @staticmethod
    def _run_id(value):
        try:
            canonical = str(uuid.UUID(value))
            if canonical != value:
                raise ValueError
            return canonical
        except (ValueError, TypeError, AttributeError):
            raise ValueError("api_source_run_identity_invalid") from None

    @classmethod
    def _slot_identity(cls, claim, org_id):
        if claim.run_id is not None:
            return ("org_id=%s and source_id=%s and run_id=%s and config_revision=%s and slot_date=%s",
                    (org_id,claim.source_id,cls._run_id(claim.run_id),claim.config_revision,claim.slot_date))
        return ("org_id=%s and source_id=%s and slot_date=%s and config_revision=%s "
                "and trigger_kind='legacy'",(org_id,claim.source_id,claim.slot_date,claim.config_revision))

    @staticmethod
    def _run_result(row):
        return {key:row[key] for key in ("source_id","run_id","slot_date","config_revision",
            "state","generation","claim_id","failure_code","retry_at","publication_receipt","trigger_kind")}

    async def _head(self, cur, org_id, source_id):
        await cur.execute("insert into business_api_source_schedule_heads(org_id,source_id) "
            "values(%s,%s) on conflict do nothing",(org_id,source_id))
        await cur.execute("select source_id from business_api_source_schedule_heads "
            "where org_id=%s and source_id=%s for update nowait",(org_id,source_id))
        await cur.fetchone()

    async def lookup_run(self, source_id, request_id, *, user):
        _authorize(user)
        source_id,request_id = _source(source_id),self._run_id(request_id)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select * from business_api_source_schedule_slots "
                    "where org_id=%s and source_id=%s and run_id=%s",
                    (user.org_id,source_id,request_id))
                row = await cur.fetchone()
                return self._run_result(row) if row else None

    async def recoverable_publications(self, source_id, *, user):
        """Recover each unfinished original job owner, plus the latest published result."""
        _authorize(user)
        source_id = _source(source_id)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select *,clock_timestamp() as db_now from business_api_source_schedule_configs "
                    "where org_id=%s and source_id=%s for share",(user.org_id,source_id))
                config = await cur.fetchone()
                if not config or not config["enabled"] or not config["publish_enabled"]:
                    raise ValueError("api_source_schedule_config_changed")
                await cur.execute(
                    "select s.* from business_api_source_schedule_slots s "
                    "where s.org_id=%s and s.source_id=%s and s.config_revision=%s and s.state='published' "
                    "and (s.run_id=(select p.run_id from business_api_source_schedule_slots p "
                    "where p.org_id=%s and p.source_id=%s and p.config_revision=%s and p.state='published' "
                    "order by p.created_at desc nulls last,p.slot_date desc,p.run_id desc limit 1) "
                    "or exists(select 1 from file_import_runs r join business_compute_jobs j "
                    "on j.audit_id=r.result->>'audit_id' where r.org_id=s.org_id "
                    "and r.import_type=case when s.source_id='sfh_contracts' then 'contract_ledger' else s.source_id end "
                    "and r.user_id=%s and r.run_id::text=s.publication_receipt->>'batch_id' and r.status='succeeded' "
                    "and j.job_id in (select x->>'job_id' from jsonb_array_elements(r.result->'queued_jobs') x) "
                    "and (j.status in ('queued','ready','leased','running') "
                    "or j.status='failed' and j.attempts<j.max_attempts))) "
                    "order by s.created_at nulls first,s.slot_date,s.run_id",
                    (user.org_id,source_id,config["config_revision"],user.org_id,source_id,
                     config["config_revision"],user.user_id))
                return [dict(row) for row in await cur.fetchall()]

    async def request_update(self, source_id, request_id, *, user, requested_by, actor_session_id):
        """Queue one authenticated update intent; retries reuse its immutable UUID."""
        _authorize(requested_by)
        source_id,request_id = _source(source_id),self._run_id(request_id)
        _authorize(user)
        if (requested_by.org_id != user.org_id or not isinstance(actor_session_id,str)
                or not actor_session_id.strip() or len(actor_session_id)>200):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        request_hash = digest([user.org_id,source_id,request_id,requested_by.user_id])
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("set local lock_timeout='100ms'")
                await cur.execute("select *,clock_timestamp() as db_now from business_api_source_schedule_configs "
                    "where org_id=%s and source_id=%s for share",(user.org_id,source_id))
                config = await cur.fetchone()
                await self._head(cur,user.org_id,source_id)
                await cur.execute("select * from business_api_source_schedule_slots "
                    "where org_id=%s and source_id=%s and run_id=%s for update",
                    (user.org_id,source_id,request_id))
                prior = await cur.fetchone()
                if prior:
                    if (prior["trigger_kind"]!='request' or prior["request_hash"]!=request_hash
                            or prior["requested_by"]!=requested_by.user_id):
                        raise ValueError("api_source_run_identity_conflict")
                    return self._run_result(prior)
                require_enabled()
                if not config or not config["enabled"] or not config["publish_enabled"]:
                    raise ValueError("api_source_schedule_config_changed")
                await cur.execute("insert into business_api_source_schedule_slots "
                    "(org_id,source_id,run_id,slot_date,config_revision,state,generation,claim_id,lease_until,"
                    "trigger_key,trigger_kind,request_hash,requested_by,actor_session_id,grant_id,created_at) "
                    "values(%s,%s,%s,(clock_timestamp() at time zone %s)::date,%s,'ready',0,%s,clock_timestamp(),"
                    "%s,'request',%s,%s,%s,%s,clock_timestamp()) returning *",
                    (user.org_id,source_id,request_id,config["time_zone"],config["config_revision"],str(uuid.uuid4()),
                     'request:'+request_id,request_hash,requested_by.user_id,actor_session_id,
                     None))
                return self._run_result(await cur.fetchone())

    async def recollect_unpublished_project(self, origin_run_id, *, user, operator,
                                            expected_config_revision):
        """One operator-requested fresh capture; never reset or replay an old import."""
        if not hasattr(os, 'geteuid') or os.geteuid() != 0:
            raise ValueError('api_source_server_operator_invalid')
        if type(expected_config_revision) is not int or expected_config_revision < 1:
            raise ValueError('api_source_schedule_config_revision_changed')
        operator = _server_configuration_operator(operator)
        origin_run_id = self._run_id(origin_run_id)
        _authorize(user)
        require_enabled()
        key = 'recollect:' + origin_run_id
        run_id = str(uuid.uuid5(uuid.NAMESPACE_URL,
            'costflow:' + user.org_id + ':project_master:' + key))
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("set local lock_timeout='100ms'")
                await cur.execute("select * from business_api_source_schedule_configs "
                    "where org_id=%s and source_id='project_master' for share", (user.org_id,))
                config = await cur.fetchone()
                if (not config or not config['enabled'] or not config['publish_enabled']
                        or config['config_revision'] != expected_config_revision):
                    raise ValueError('api_source_schedule_config_revision_changed')
                if not await _claim_overlap_mutex(cur, user.org_id):
                    raise ValueError('api_source_recollect_busy')
                await self._head(cur, user.org_id, 'project_master')
                await self.require_backend_import_authorization('project_master', user=user, cursor=cur)
                await cur.execute("select * from business_api_source_schedule_slots "
                    "where org_id=%s and source_id='project_master' and run_id=%s for update",
                    (user.org_id, origin_run_id))
                origin = await cur.fetchone()
                if (not origin or origin['state'] != 'failed'
                        or origin['trigger_kind'] != 'nightly'
                        or not origin['trigger_key'].startswith('nightly:')
                        or origin['failure_code'] != 'unexpected_failure'
                        or origin['config_revision'] != expected_config_revision
                        or origin['publication_receipt'] is not None):
                    raise ValueError('api_source_recollect_origin_ineligible')
                # Any import record requires a separate outcome investigation, even failed ones.
                await cur.execute("select exists(select 1 from file_import_runs where org_id=%s "
                    "and import_type='project_master' and (idempotency_key=%s or "
                    "preview_metadata->'request'->'scheduled_authorization'->>'run_id'=%s)) as present",
                    (user.org_id, original_import_key(user.org_id,user.user_id,'project_master',
                        origin['slot_date'].isoformat(),expected_config_revision,origin_run_id), origin_run_id))
                if (await cur.fetchone())['present']:
                    raise ValueError('api_source_recollect_import_present')
                await cur.execute("select * from business_api_source_schedule_slots "
                    "where org_id=%s and source_id='project_master' and run_id=%s for update",
                    (user.org_id, run_id))
                prior = await cur.fetchone()
                request_hash = digest([user.org_id,'project_master',origin_run_id,expected_config_revision])
                if prior:
                    if prior['trigger_key'] != key or prior['request_hash'] != request_hash:
                        raise ValueError('api_source_run_identity_conflict')
                    return self._run_result(prior)
                await cur.execute("select exists(select 1 from business_api_source_schedule_slots "
                    "where org_id=%s and source_id='project_master' "
                    "and state in ('ready','running','retry_wait')) as present", (user.org_id,))
                if (await cur.fetchone())['present']:
                    raise ValueError('api_source_recollect_busy')
                await cur.execute("insert into business_api_source_schedule_slots "
                    "(org_id,source_id,run_id,slot_date,config_revision,state,generation,claim_id,lease_until,"
                    "trigger_key,trigger_kind,request_hash,requested_by,actor_session_id,grant_id,created_at) "
                    "values(%s,'project_master',%s,%s,%s,'ready',0,%s,clock_timestamp(),"
                    "%s,'nightly',%s,%s,'',null,clock_timestamp()) returning *",
                    (user.org_id,run_id,origin['slot_date'],expected_config_revision,str(uuid.uuid4()),
                     key,request_hash,_server_operator_subject(operator)))
                return self._run_result(await cur.fetchone())

    async def _resume_expired_vendor_import(self, cur, user, config):
        """Recover only a verified expired same-file apply within original retries.

        The caller holds the original current-config, source head and overlap
        mutex. Terminal source/input failures remain terminal. No new slot,
        capture, human session or authorization is constructed here.
        """
        from hashlib import sha256

        from psycopg.types.json import Jsonb

        from .file_imports import ParsedImportFile
        from .secure_file_imports import _request_from_durable, _verify_durable_preview_binding

        if config["source_id"] != "vendor_master":
            return None
        await cur.execute("select s.* from business_api_source_schedule_slots s "
            "where s.org_id=%s and s.source_id='vendor_master' and s.config_revision=%s "
            "and s.state='failed' and s.failure_code='qualification_failed' and s.generation>=1 and s.generation<%s "
            "and s.publication_receipt is null and exists(select 1 from file_import_runs r "
            "where r.org_id=s.org_id and r.user_id=%s and r.import_type=s.source_id "
            "and r.preview_metadata->'request'->'scheduled_authorization'->>'run_id'=s.run_id::text "
            "and r.status='applying' and r.result is null and r.error is null "
            "and r.apply_lease_until<=clock_timestamp()) "
            "order by s.created_at nulls first,s.run_id limit 2 for update of s",
            (user.org_id,config["config_revision"],MAX_ATTEMPTS,user.user_id))
        candidates=await cur.fetchall()
        if len(candidates) != 1:
            return None
        slot=candidates[0]
        run_id=str(slot["run_id"])
        key=original_import_key(user.org_id,user.user_id,"vendor_master",slot["slot_date"].isoformat(),
                                config["config_revision"],run_id)
        await cur.execute("select *,clock_timestamp() as db_now from file_import_runs "
            "where org_id=%s and user_id=%s and import_type='vendor_master' and idempotency_key=%s for update",
            (user.org_id,user.user_id,key))
        run=await cur.fetchone()
        if (not run or run["status"] != "applying" or run["result"] is not None or run["error"] is not None
                or run["confirmed_at"] is None or not run["preview_token_hash"] or not run["apply_claim_id"]
                or run["apply_lease_until"] is None or run["apply_lease_until"]>run["db_now"]):
            return None
        actual=await self.configured_import_actor("vendor_master",cursor=cur)
        if actual is None or _actor_snapshot(actual)!=_actor_snapshot(user):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        request=_request_from_durable(run)
        origin=request.scheduled_authorization
        registration=next(row for row in registered_sources() if row.source_id=="vendor_master")
        resolved=await self._resolved_master_registration(registration)
        binding=request.source_binding
        origin_keys={"protocol","source_id","slot_date","config_revision","generation", "claim_id", "run_id",
                     "configured_by","backend_actor"}
        binding_keys={"source_id","registered_sheet_id","worksheet_title","registration_hash","file_hash",
                      "provider_namespace"}
        if (request.import_type != "vendor_master" or request.org_id != user.org_id or request.actor_session_id
                or request.project_ids or request.import_mode != "incremental" or request.idempotency_key != key
                or not isinstance(origin,dict) or set(origin)!=origin_keys
                or origin["protocol"]!=BACKEND_IMPORT_PROTOCOL or origin["source_id"]!="vendor_master"
                or origin["run_id"]!=run_id or origin["configured_by"]!=user.user_id
                or origin["backend_actor"]!="api-source-nightly:vendor-master"
                or origin["config_revision"]!=config["config_revision"]
                or origin["slot_date"]!=slot["slot_date"].isoformat()
                or type(origin["generation"]) is not int or not 1<=origin["generation"]<=slot["generation"]
                or origin["generation"]==slot["generation"] and origin["claim_id"]!=str(slot["claim_id"])
                or not isinstance(binding,dict) or set(binding)!=binding_keys
                or binding["source_id"]!="vendor_master" or binding["file_hash"]!=run["file_hash"]
                or binding["registration_hash"]!=registration.registration_hash
                or binding["registered_sheet_id"]!=registration.sheet_id
                or binding["provider_namespace"]!=[registration.tenant,"international",
                                                     resolved.document_token,registration.sheet_id]
                or type(binding["worksheet_title"]) is not str or not binding["worksheet_title"].strip()
                or len(binding["worksheet_title"])>128):
            return None
        try:
            if str(uuid.UUID(origin["claim_id"]))!=origin["claim_id"]:
                return None
        except (ValueError,TypeError,AttributeError):
            return None
        upload=run["upload_payload"]
        if isinstance(upload,memoryview):
            upload=upload.tobytes()
        if (not isinstance(upload,bytes) or len(upload)!=run["file_bytes"]
                or sha256(upload).hexdigest()!=run["file_hash"]):
            return None
        parsed=ParsedImportFile(**dict(run["parsed_state"] or {}))
        _verify_durable_preview_binding(run,parsed=parsed)
        if (parsed.import_type!="vendor_master" or parsed.entity_type!="vendor_master"
                or not parsed.rows or parsed.rows_skipped
                or (run["preview_report"] or {}).get("rows")!=len(parsed.rows)
                or {row.get("source_sheet") for row in parsed.rows}!={binding["worksheet_title"]}):
            return None
        await cur.execute("select exists(select 1 from business_mutations where operation_id=%s "
            "or diagnostics_id=%s or idempotency_key=%s) as committed",
            (request.operation_id,request.diagnostics_id,request.idempotency_key))
        if (await cur.fetchone())["committed"]:
            return None
        actual=await self.configured_import_actor("vendor_master",cursor=cur)
        if actual is None or _actor_snapshot(actual)!=_actor_snapshot(user):
            raise ValueError(ORIGINAL_IMPORT_DENIED)
        audit_id="source-import-resume:"+digest([user.org_id,run_id,str(run["run_id"]),
                                                  run["file_hash"],slot["generation"]])
        payload={"protocol":"source-config-import-resume-v1","source_id":"vendor_master",
            "run_id":run_id,"import_run_id":str(run["run_id"]),"file_hash":run["file_hash"],
            "config_revision":config["config_revision"],"configured_by":user.user_id,
            "execution_actor":"api-source-nightly:vendor-master","prior_generation":slot["generation"],
            "prior_claim_id":str(slot["claim_id"]),"prior_failure_code":slot["failure_code"],
            "captured_generation":origin["generation"],"captured_claim_id":origin["claim_id"],
            "prior_apply_claim_id":str(run["apply_claim_id"]),
            "prior_apply_lease_until":run["apply_lease_until"].isoformat(),"no_commit_verified":True}
        await cur.execute("insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,"
            "entity_key,actor_session_id,operation,entity_type,entity_id,base_revision,revision,payload) "
            "values(%s,%s,%s,%s,%s,'','resume_original_import','source_schedule_run',%s,%s,%s,%s)",
            (audit_id,str(uuid.uuid4()),str(uuid.uuid4()),user.user_id,"source_schedule:vendor_master",
             run_id,slot["generation"],slot["generation"],Jsonb(payload)))
        await cur.execute("update business_api_source_schedule_slots set state='retry_wait',retry_at=%s "
            "where org_id=%s and source_id='vendor_master' and run_id=%s and state='failed' and generation=%s "
            "returning *",(config["db_now"],user.org_id,run_id,slot["generation"]))
        resumed=await cur.fetchone()
        if resumed is None:
            raise ValueError("api_source_schedule_claim_changed")
        return resumed

    async def claim(self, source_id: str, *, user) -> SourceClaim | None:
        """Claim one queued operation or one due clock event, independent of date capacity."""
        _authorize(user)
        require_enabled()
        source_id = _source(source_id)
        try:
            async with self.pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("set local lock_timeout='100ms'")
                    await cur.execute("select *,clock_timestamp() as db_now from business_api_source_schedule_configs "
                        "where org_id=%s and source_id=%s for share",(user.org_id,source_id))
                    config = await cur.fetchone()
                    if not config or not config["enabled"] or not config["publish_enabled"]:
                        return None
                    if not await _claim_overlap_mutex(cur,user.org_id):
                        return None
                    await cur.execute("select to_regclass('public.business_api_schedule_slots') is not null as present")
                    full_schedule = await cur.fetchone()
                    if not full_schedule or type(full_schedule.get("present")) is not bool:
                        raise ValueError("api_source_full_schedule_presence_unverified")
                    if full_schedule["present"]:
                        async with conn.transaction():
                            await cur.execute("select lease_until>clock_timestamp() as live from business_api_schedule_slots "
                                "where org_id=%s and state='running' for update nowait",(user.org_id,))
                            if any(row["live"] for row in await cur.fetchall()):
                                return None
                    await self._head(cur,user.org_id,source_id)
                    await cur.execute("select run_id,lease_until from business_api_source_schedule_slots "
                        "where org_id=%s and source_id=%s and state='running' for update",
                        (user.org_id,source_id))
                    if any(row["lease_until"]>config["db_now"] for row in await cur.fetchall()):
                        return None
                    await cur.execute("update business_api_source_schedule_slots set state='cancelled',"
                        "failure_code='config_changed',retry_at=null where org_id=%s and source_id=%s "
                        "and config_revision<>%s and state in ('ready','running','retry_wait')",
                        (user.org_id,source_id,config["config_revision"]))
                    await cur.execute("select * from business_api_source_schedule_slots "
                        "where org_id=%s and source_id=%s and config_revision=%s "
                        "and state in ('ready','running','retry_wait') "
                        "order by created_at nulls first,slot_date,run_id limit 1 for update",
                        (user.org_id,source_id,config["config_revision"]))
                    slot = await cur.fetchone()
                    if slot is None and source_id == "vendor_master":
                        slot = await self._resume_expired_vendor_import(cur,user,config)
                    if slot is None:
                        await cur.execute("select case when (clock_timestamp() at time zone %s)::time >= %s::time "
                            "then (clock_timestamp() at time zone %s)::date "
                            "else (clock_timestamp() at time zone %s)::date-1 end as slot_date",
                            (config["time_zone"],config["local_time"],config["time_zone"],config["time_zone"]))
                        slot_date = (await cur.fetchone())["slot_date"]
                        await cur.execute("select (%s::date+%s::time) at time zone %s as due_at",
                            (slot_date,config["local_time"],config["time_zone"]))
                        due_at = (await cur.fetchone())["due_at"]
                        if due_at<config["activated_at"] or due_at>config["db_now"]:
                            return None
                        trigger_key = 'nightly:'+slot_date.isoformat()+':'+str(config["config_revision"])
                        await cur.execute("select * from business_api_source_schedule_slots "
                            "where org_id=%s and source_id=%s and trigger_key=%s for update",
                            (user.org_id,source_id,trigger_key))
                        if await cur.fetchone() is not None:
                            return None
                        await cur.execute("insert into business_api_source_schedule_slots "
                            "(org_id,source_id,run_id,slot_date,config_revision,state,generation,claim_id,lease_until,"
                            "trigger_key,trigger_kind,request_hash,grant_id,created_at) "
                            "values(%s,%s,%s,%s,%s,'ready',0,%s,clock_timestamp(),%s,'nightly',%s,%s,clock_timestamp()) returning *",
                            (user.org_id,source_id,str(uuid.uuid4()),slot_date,config["config_revision"],str(uuid.uuid4()),
                             trigger_key,digest([user.org_id,source_id,trigger_key]),None))
                        slot = await cur.fetchone()
                    if slot["state"]=='retry_wait' and slot["retry_at"]>config["db_now"]:
                        return None
                    run_id = str(slot["run_id"])
                    if source_id == "vendor_master":
                        await cur.execute("select exists(select 1 from file_import_runs "
                            "where org_id=%s and user_id=%s and import_type=%s "
                            "and preview_metadata->'request'->'scheduled_authorization'->>'run_id'=%s "
                            "and status='applying' and apply_lease_until>clock_timestamp()) as live",
                            (user.org_id,user.user_id,source_id,run_id))
                        if (await cur.fetchone())["live"]:
                            return None
                    if slot["generation"]>=MAX_ATTEMPTS:
                        await cur.execute("update business_api_source_schedule_slots set state='failed',"
                            "failure_code='attempt_limit',retry_at=null where org_id=%s and source_id=%s and run_id=%s",
                            (user.org_id,source_id,run_id))
                        return None
                    generation,claim_id = slot["generation"]+1,str(uuid.uuid4())
                    await cur.execute("update business_api_source_schedule_slots set state='running',generation=%s,"
                        "claim_id=%s,lease_until=clock_timestamp()+(%s*interval '1 second'),retry_at=null,failure_code=null "
                        "where org_id=%s and source_id=%s and run_id=%s",
                        (generation,claim_id,LEASE_SECONDS,user.org_id,source_id,run_id))
                    return SourceClaim(source_id,slot["slot_date"],config["config_revision"],generation,claim_id,
                        None if slot["trigger_kind"]=='legacy' else run_id)
        except LockNotAvailable:
            return None

    async def _locked(self, cur, claim: SourceClaim, user):
        _authorize(user)
        return await self._locked_claim(cur, claim, user.org_id)

    async def _locked_claim(self, cur, claim: SourceClaim, org_id, *, for_update=True):
        _source(claim.source_id)
        await cur.execute(
            "select enabled,publish_enabled,config_revision "
            "from business_api_source_schedule_configs "
            "where org_id=%s and source_id=%s for share", (org_id, claim.source_id)
        )
        config = await cur.fetchone()
        where,args = self._slot_identity(claim,org_id)
        await cur.execute("select * from business_api_source_schedule_slots where "+where+(" for update" if for_update else ""),args)
        slot = await cur.fetchone()
        if not slot or slot["generation"] != claim.generation or str(slot["claim_id"]) != claim.claim_id:
            raise ValueError("api_source_schedule_stale_claim")
        if (not config or not config["enabled"] or not config["publish_enabled"]
                or config["config_revision"] != claim.config_revision):
            raise ValueError("api_source_schedule_config_changed")
        if slot["state"] == "published":
            return slot
        require_enabled()
        await cur.execute("select clock_timestamp() as db_now")
        now = (await cur.fetchone())["db_now"]
        if slot["state"] != "running" or slot["lease_until"] <= now:
            raise ValueError("api_source_schedule_claim_expired")
        return slot

    async def heartbeat(self, claim: SourceClaim, *, user):
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                slot = await self._locked(cur, claim, user)
                if slot["state"] != "running":
                    raise ValueError("api_source_schedule_already_published")
                where,args = self._slot_identity(claim,user.org_id)
                await cur.execute(
                    "update business_api_source_schedule_slots set "
                    "lease_until=clock_timestamp()+(%s * interval '1 second') "
                    "where "+where,
                    (LEASE_SECONDS,*args),
                )

    async def fail(self, claim: SourceClaim, *, user, failure_code: str, retryable: bool):
        """Retry this source only; no published source rows are touched."""
        if (failure_code not in {"capture_failed", "inputs_changed", "publication_failed",
                                 "qualification_failed", "unexpected_failure"}
                or type(retryable) is not bool):
            raise ValueError("api_source_schedule_failure_code_invalid")
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                slot = await self._locked(cur, claim, user)
                if slot["state"] == "published":
                    raise ValueError("api_source_schedule_already_published")
                final = not retryable or claim.generation >= MAX_ATTEMPTS
                where,args = self._slot_identity(claim,user.org_id)
                await cur.execute(
                    "update business_api_source_schedule_slots set state=%s,failure_code=%s,"
                    "retry_at=case when %s then null else clock_timestamp()+(%s * interval '1 second') end "
                    "where "+where,
                    ("failed" if final else "retry_wait", failure_code, final,
                     RETRY_SECONDS[claim.generation],*args),
                )
                return "failed" if final else "retry_wait"

    async def mark_published(self, cur, claim: SourceClaim, *, user, receipt: dict):
        """Call inside the source publisher's transaction, after its write."""
        expected = {"source_id", "slot_date", "claim_id", "batch_id", "source_hash",
                    "dependency_hash"}
        if (set(receipt) != expected or receipt["source_id"] != claim.source_id
                or receipt["slot_date"] != claim.slot_date.isoformat()
                or receipt["claim_id"] != claim.claim_id
                or not isinstance(receipt["batch_id"], str) or not receipt["batch_id"]
                or not isinstance(receipt["source_hash"], str)
                or len(receipt["source_hash"]) != 64
                or any(c not in "0123456789abcdef" for c in receipt["source_hash"])
                or not isinstance(receipt["dependency_hash"], str)
                or len(receipt["dependency_hash"]) != 64
                or any(c not in "0123456789abcdef" for c in receipt["dependency_hash"])):
            raise ValueError("api_source_schedule_receipt_invalid")
        slot = await self._locked(cur, claim, user)
        if slot["state"] == "published":
            if slot["publication_receipt"] != receipt:
                raise ValueError("api_source_schedule_receipt_changed")
            return
        from psycopg.types.json import Jsonb

        where,args = self._slot_identity(claim,user.org_id)
        await cur.execute("update business_api_source_schedule_slots set state='published',publication_receipt=%s "
            "where "+where,(Jsonb(receipt),*args))

    async def published_receipt(self, claim: SourceClaim, *, user) -> dict | None:
        """Read back the exact committed claim after an uncertain response."""
        _authorize(user)
        _source(claim.source_id)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                where,args = self._slot_identity(claim,user.org_id)
                await cur.execute("select state,generation,claim_id,publication_receipt "
                    "from business_api_source_schedule_slots where "+where,args)
                slot = await cur.fetchone()
                if (slot and slot["state"] == "published"
                        and slot["generation"] == claim.generation
                        and str(slot["claim_id"]) == claim.claim_id):
                    return slot["publication_receipt"]
                return None


async def _server_local_entry(args):
    """Existing SSH/sudo authority is the entry boundary; never exposed by HTTP."""
    import asyncio
    import hashlib
    import json
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        raise ValueError("api_source_server_operator_invalid")
    if (args.source_id not in {"vendor_master", "project_master"}
            or args.action not in {"configure", "status", "read-master", "recollect"}
            or args.action == "recollect" and args.source_id != "project_master"
            or args.action == "read-master" and args.source_id != "vendor_master"):
        raise ValueError("api_source_server_action_invalid")
    raw = os.environ.get("COSTFLOW_SERVER_OPERATOR_CONTEXT", "")
    if not raw or len(raw) > 2048:
        raise ValueError("api_source_server_operator_invalid")
    operator = _server_configuration_operator(json.loads(raw))
    configured_user_id = str(uuid.UUID(args.configured_user_id))
    if configured_user_id != args.configured_user_id:
        raise ValueError("api_source_server_operator_invalid")
    # Import the already wired app, without running its startup/lifespan. Its
    # pool opens lazily; no second worker or application session is started.
    from .app import app, build_read_model_envelope
    schedule = getattr(app.state.scheduled_original_import_authorizer, "__self__", None)
    try:
        if (not isinstance(schedule, ApiSourceNightlySchedule)
                or schedule.repository is not app.state.repository
                or schedule.pool is not app.state.async_postgres_pool
                or not callable(schedule.current_actor_resolver)):
            raise ValueError("api_source_backend_identity_unwired")
        if args.action == "configure":
            result = await schedule.configure_from_server_operator(args.source_id,
                configured_user_id=configured_user_id, operator=operator,
                enabled=args.enabled, time_zone=args.time_zone,
                local_time=time.fromisoformat(args.local_time),
                expected_config_revision=args.expected_config_revision)
        else:
            user = await schedule.current_actor_resolver(configured_user_id)
            if user is None or user.force_password_change:
                raise ValueError(ORIGINAL_IMPORT_DENIED)
            _authorize(user)
            decision = await check_business_permission(schedule.repository, user,
                action=_IMPORT_ACTIONS[args.source_id])
            if not decision.allowed:
                raise ValueError(ORIGINAL_IMPORT_DENIED)
            if args.action == "recollect":
                result = await schedule.recollect_unpublished_project(args.origin_run_id,
                    user=user, operator=operator, expected_config_revision=args.expected_config_revision)
                return {"ok":True,"entry":"server_local","source_id":args.source_id,
                        "origin_run_id":args.origin_run_id,"run":result}
            if args.action == "read-master":
                owner = await schedule.configured_import_actor(args.source_id)
                if owner is None or owner.user_id != configured_user_id:
                    raise ValueError(ORIGINAL_IMPORT_DENIED)
                payload = await asyncio.to_thread(app.state.read_model_provider.vendor_master)
                envelope = build_read_model_envelope("vendor_master", payload=payload)
                rows = envelope.payload
                if (type(rows) is not list or any(not isinstance(row, dict)
                        or not row.get("vendor_uid") or not isinstance(row.get("vendor_name"), str)
                        for row in rows) or len({row["vendor_uid"] for row in rows}) != len(rows)):
                    raise ValueError("api_source_master_readback_invalid")
                return {"ok": True, "entry": "server_local", "read_model": "vendor_master",
                    "row_count": len(rows), "snapshot_version": envelope.snapshot_version,
                    "payload_sha256": hashlib.sha256(json.dumps(rows,sort_keys=True,
                        separators=(",", ":"),ensure_ascii=False).encode()).hexdigest()}
            result = await schedule.status(args.source_id, user=user)
        slot = result.get("latest_slot")
        return {"ok": True, "entry": "server_local", "source_id": args.source_id,
            "configuration_operator": operator, "configured": result["configured"],
            "config": result["config"], "latest_slot": ({key:slot.get(key) for key in
                ("run_id", "slot_date", "state", "generation", "claim_id", "config_revision",
                 "failure_code", "retry_at", "trigger_kind")} if slot else None)}
    finally:
        # Shut down only clients/pools owned by this short-lived CLI process.
        # Do not call app startup/shutdown handlers or touch the running worker.
        import sys
        primary_failure = sys.exc_info()[0] is not None
        cleanup_failed = False
        try:
            close = getattr(app.state.read_model_provider, "close", None)
            if callable(close):
                await asyncio.to_thread(close)
        except Exception:
            cleanup_failed = True
        try:
            close = getattr(app.state.auth_backend, "close", None)
            if app.state.owns_auth_backend and callable(close):
                await close()
        except Exception:
            cleanup_failed = True
        try:
            await app.state.async_postgres_pool.close()
        except Exception:
            cleanup_failed = True
        if cleanup_failed and not primary_failure:
            raise ValueError("api_source_server_cleanup_unverified")


def server_main():
    """Normal source maintenance via the existing server operator, without a password."""
    import argparse
    import asyncio
    import json
    parser = argparse.ArgumentParser(description="Server-local source configuration and readback")
    parser.add_argument("action", choices=("configure", "status", "read-master", "recollect"))
    parser.add_argument("--source-id", choices=("vendor_master", "project_master"), required=True)
    parser.add_argument("--configured-user-id", required=True)
    parser.add_argument("--enabled", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--time-zone", default="Asia/Shanghai")
    parser.add_argument("--local-time", default="02:00:00")
    parser.add_argument("--expected-config-revision", type=int)
    parser.add_argument("--origin-run-id")
    args = parser.parse_args()
    if args.action == "read-master" and args.source_id != "vendor_master":
        parser.error("read-master requires --source-id vendor_master")
    if args.action == "configure" and args.expected_config_revision is None:
        parser.error("configure requires --expected-config-revision")
    if args.action == "recollect" and (args.source_id != "project_master"
            or not args.origin_run_id or args.expected_config_revision is None):
        parser.error("recollect requires project_master, --origin-run-id and --expected-config-revision")
    try:
        result = asyncio.run(_server_local_entry(args))
    except Exception as error:
        codes = {ORIGINAL_IMPORT_DENIED, "api_source_server_operator_invalid",
            "api_source_server_action_invalid",
            "api_source_backend_identity_unwired", "api_source_schedule_config_revision_changed",
            "api_source_schedule_worker_disabled", "api_source_schedule_config_invalid",
            "api_source_schedule_unknown_time_zone", "api_source_master_readback_invalid",
            "api_source_server_cleanup_unverified",
            "api_source_recollect_busy", "api_source_recollect_origin_ineligible",
            "api_source_recollect_import_present", "api_source_run_identity_conflict",
            "account_inactive", "password_change_required", "backend_current_identity_unavailable",
            "backend_current_identity_reader_unauthorized", "backend_current_identity_unwired"}
        code = getattr(error, "code", None)
        if type(code) is not str or code not in codes:
            value = error.args[0] if len(error.args) == 1 else None
            code = value if type(value) is str and value in codes else "api_source_server_operation_failed"
        print(json.dumps({"ok": False, "entry": "server_local", "code": code,
            "error_class": type(error).__name__ if type(error).__name__ in {
                "ValueError", "AuthError", "AuthBackendUnavailable", "ReadModelUnavailable"} else "OtherError"}))
        return 1
    print(json.dumps(result, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    # Canonical import prevents a second class identity when invoked with -m.
    from importlib import import_module
    raise SystemExit(import_module("business_api.api_source_nightly_schedule").server_main())
