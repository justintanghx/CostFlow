"""Offline boundaries; real transactions are covered in the separate PG lane."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from business_api.api_source_nightly_schedule import (
    ApiSourceNightlySchedule,
    SourceClaim,
    _backend_configuration,
)
from business_api.api_source_staging import digest
from business_api.models import UserContext
from business_api.original_form_authorization import (
    PROTOCOL,
    RUNTIME_FEATURE,
    ScheduledOriginalForms,
    require_scheduled_owner,
)
from business_api.original_form_refresh import refresh_original_forms
from business_api.original_form_sync import install_original_form_runtime
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from business_api.source_refresh import PostgresSourceRefresh
from costflow.services.original_form_batches import (
    original_form_chunk_size,
    require_original_form_receipt,
)

USER = UserContext(user_id="original-form-configurer", role="super_admin")
GATES = (RUNTIME_FEATURE, "BUSINESS_API_LARK_API_SYNC_ENABLED", "BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED",
         "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED")


@pytest.fixture
def gates(monkeypatch):
    for name in GATES:
        monkeypatch.setenv(name, "1")


class Cursor:
    def __init__(self, source_id, claim, progress):
        self.config = {"enabled": True, "publish_enabled": True, "config_revision": 1}
        self.audit = {"user_id": USER.user_id, "actor_session_id": "real-config-session",
                      "payload": _backend_configuration(source_id, USER, 1, True, True)}
        self.now = datetime.now(UTC)
        self.slot = {"generation": 1, "claim_id": claim.claim_id, "state": "running",
                     "lease_until": self.now + timedelta(minutes=3), "progress": progress}
        self.calls = []

    async def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if "source_schedule_configs" in sql:
            self.result = self.config
        elif "business_mutations" in sql:
            self.result = [self.audit]
        elif "source_schedule_slots" in sql:
            self.result = self.slot
        elif "clock_timestamp() as db_now" in sql:
            self.result = {"db_now": self.now}
        else:
            raise AssertionError(sql)

    async def fetchone(self):
        return deepcopy(self.result)

    async def fetchall(self):
        return deepcopy(self.result)


def setup(source_id="speed_lark"):
    repo = PostgresBusinessRepository("postgresql://unused-offline", connection_pool=object())
    repo.source_refresh = PostgresSourceRefresh(repo._pool)
    async def actor(_user_id):
        return USER
    schedule = ApiSourceNightlySchedule(repo._pool, repository=repo, current_actor_resolver=actor)
    claim = SourceClaim(source_id, date.today(), 1, 1, str(uuid4()), str(uuid4()))
    source_key = "payment_lark" if source_id == "payment" else "speed_lark"
    scope = {"user_id": USER.user_id, "source_key": source_key, "run_id": claim.run_id,
             "config_revision": 1, "record_keys": ["existing"]}
    progress = {"protocol": PROTOCOL, "scope": scope, "scope_hash": digest(scope),
                "opening": {"index": 0, "record_keys": ["existing"], "begin_key": "original-begin"}}
    cap = ScheduledOriginalForms(schedule, claim, digest(scope), 0, ("existing",), "original-begin")
    return repo, schedule, Cursor(source_id, claim, progress), cap


@pytest.mark.parametrize("source_id", ["payment", "speed_lark"])
def test_real_binding_rechecks_current_configuration_and_owned_chunk(gates, source_id):
    repo, _schedule, cur, cap = setup(source_id)
    source_key = "payment_lark" if source_id == "payment" else "speed_lark"
    asyncio.run(cap.require_authorized(repo.source_refresh, user=USER, session_id="", source_key=source_key, cursor=cur))
    assert any("source_schedule_slots" in sql and "for update" in sql for sql, _ in cur.calls)


@pytest.mark.parametrize("change", ["owner", "source", "session", "scope", "chunk", "begin", "old_capability",
                                        "disabled", "expired", "current_actor", "lease_binding", "runtime"])
def test_scheduled_form_authority_rejects_drift(gates, monkeypatch, change):
    repo, schedule, cur, cap = setup()
    user, source, session, lease = USER, "speed_lark", "", None
    if change == "owner":
        user = USER.model_copy(update={"user_id": "other"})
    elif change == "source":
        source = "payment_lark"
    elif change == "session":
        session = "fake-session"
    elif change == "scope":
        cur.slot["progress"]["scope"]["record_keys"] = ["other"]
    elif change == "chunk":
        cap = replace(cap, record_keys=("other",))
    elif change == "begin":
        cap = replace(cap, begin_key="other")
    elif change == "old_capability":
        cur.audit["payload"].pop("original_forms")
    elif change == "disabled":
        cur.config["enabled"] = False
    elif change == "expired":
        cur.slot["lease_until"] = cur.now - timedelta(seconds=1)
    elif change == "runtime":
        monkeypatch.setenv(RUNTIME_FEATURE, "0")
    elif change == "lease_binding":
        lease = SimpleNamespace(scheduled_authorization={"protocol": "old"})
    else:
        async def revoked(_user_id):
            return USER.model_copy(update={"role": "guest"})
        schedule.current_actor_resolver = revoked
    with pytest.raises(ValueError):
        asyncio.run(cap.require_authorized(repo.source_refresh, user=user, session_id=session,
            source_key=source, cursor=cur, lease=lease))


def test_empty_session_and_callable_are_not_scheduled_authority():
    with pytest.raises(MutationRejected):
        asyncio.run(refresh_original_forms(None, user=USER, session_id="", source_key="speed_lark",
            record_keys=["k"], begin_key="begin", impact=None, operation_id="op", diagnostics_id="diag"))
    with pytest.raises(ValueError, match="scheduled_original_form_authorization_denied"):
        asyncio.run(require_scheduled_owner(lambda: True, None, user=USER, session_id="",
            source_key="speed_lark", cursor=None))


def test_default_off_does_not_create_worker_or_read_repository(monkeypatch):
    monkeypatch.delenv(RUNTIME_FEATURE, raising=False)
    install_original_form_runtime(SimpleNamespace(), None)


def test_shared_batch_limits_and_receipt_scope():
    assert original_form_chunk_size("payment_lark") == 25
    assert original_form_chunk_size("speed_lark") == 250
    require_original_form_receipt({"original_form_record_keys": ["b", "a"]}, ["a", "b"])
    with pytest.raises(ValueError, match="scope_mismatch"):
        require_original_form_receipt({"original_form_record_keys": ["a"]}, ["a", "b"])


def test_ordinary_lease_serialization_keeps_original_decoder_shape():
    from business_api.source_refresh import RefreshHead, RefreshLease

    lease = RefreshLease.begin(RefreshHead(), run_id="run", user_id="human", session_id="real-session",
        source_key="speed_lark", base_revision=0, now=1)
    original_fields = {"run_id", "user_id", "session_id", "source_key", "base_revision", "generation",
        "lease_until", "hard_deadline", "status", "artifact_hash", "artifact_bytes", "manifest_hash",
        "audit_id", "source_batch_id"}
    assert set(lease.state()) == original_fields
    assert "scheduled_authorization" not in lease.public()
    assert RefreshLease(**lease.state()).state() == lease.state()
    scheduled = replace(lease, session_id="", scheduled_authorization={"protocol": PROTOCOL})
    assert scheduled.state()["scheduled_authorization"] == {"protocol": PROTOCOL}
