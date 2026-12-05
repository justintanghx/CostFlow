"""Structured, current-identity authority for existing-row original-form refresh."""
from dataclasses import asdict, dataclass

from costflow.integrations.lark_api_registry import registered_sources

from .api_source_staging import digest

PROTOCOL = "source-config-original-forms-v1"
RUNTIME_FEATURE = "BUSINESS_API_ORIGINAL_FORM_RUNTIME_ENABLED"
SOURCES = {"payment": "payment_lark", "speed_lark": "speed_lark"}
DENIED = "scheduled_original_form_authorization_denied"


def configuration_capability(source_id):
    if source_id not in SOURCES:
        raise ValueError(DENIED)
    units = {"payment"} if source_id == "payment" else {"speed_1", "speed_2", "speed_3"}
    targets = {s.source_id: {"registration_hash": s.registration_hash, "target": asdict(s.bitable_target())}
               for s in registered_sources() if s.source_id in units}
    if set(targets) != units:
        raise ValueError(DENIED)
    return {"protocol": PROTOCOL, "source_key": SOURCES[source_id], "targets": targets,
            "existing_rows_only": True, "after_source_import": True,
            "evidence_schema": "costflow.original-form.v1"}


@dataclass(frozen=True)
class ScheduledOriginalForms:
    schedule: object
    claim: object
    scope_hash: str
    index: int
    record_keys: tuple[str, ...]
    begin_key: str

    @property
    def binding(self):
        return {"protocol": PROTOCOL, "source_id": self.claim.source_id, "run_id": self.claim.run_id,
                "config_revision": self.claim.config_revision, "scope_hash": self.scope_hash,
                "index": self.index, "record_keys": list(self.record_keys), "begin_key": self.begin_key}

    async def require_authorized(self, store, *, user, session_id, source_key, cursor, lease=None):
        from .api_source_nightly_schedule import ApiSourceNightlySchedule, SourceClaim
        from .models import UserContext
        from .source_contract_authorization import require_schedule_binding

        schedule = self.schedule
        require_schedule_binding(schedule, getattr(schedule, "repository", None))
        if (type(self.claim) is not SourceClaim or self.claim.source_id not in SOURCES
                or type(user) is not UserContext or user.role not in {"admin", "super_admin"}
                or user.force_password_change or user.user_id == "local" or user.org_id != "local"
                or session_id != "" or source_key != SOURCES[self.claim.source_id]
                or schedule.pool is not store.pool or schedule.repository.source_refresh is not store
                or type(self.index) is not int or self.index < 0 or type(self.record_keys) is not tuple
                or not self.record_keys or len(set(self.record_keys)) != len(self.record_keys)):
            raise ValueError(DENIED)
        await ApiSourceNightlySchedule.require_backend_import_authorization(
            schedule, self.claim.source_id, user=user, claim=self.claim, cursor=cursor)
        slot = await schedule._locked_claim(cursor, self.claim, user.org_id)
        progress = slot.get("progress") or {}
        scope = progress.get("scope") or {}
        opening = progress.get("opening") or {}
        from costflow.services.original_form_batches import original_form_chunk_size
        chunks = progress.get("chunks", [])
        completed = [key for chunk in chunks for key in chunk["record_keys"]]
        records = scope.get("record_keys", [])
        if (progress.get("protocol") != PROTOCOL or progress.get("scope_hash") != self.scope_hash
                or digest(scope) != self.scope_hash or scope.get("user_id") != user.user_id
                or scope.get("source_key") != source_key or scope.get("run_id") != self.claim.run_id
                or scope.get("config_revision") != self.claim.config_revision
                or opening.get("index") != self.index or opening.get("record_keys") != list(self.record_keys)
                or self.index != len(chunks) or completed != records[:len(completed)]
                or list(self.record_keys) != records[len(completed):len(completed) + original_form_chunk_size(source_key)]
                or opening.get("begin_key") != self.begin_key
                or lease is not None and lease.scheduled_authorization != self.binding):
            raise ValueError(DENIED)
        return scope


async def require_scheduled_owner(capability, store, *, user, session_id, source_key, cursor, lease=None, admission=False):
    """A request body, callable or stored marker cannot substitute for this check."""
    from .native_approval_import import NativeSchedulePage
    if type(capability) is NativeSchedulePage:
        # The writer holds the source head. Its independent heartbeat must be able to renew
        # the schedule slot until finish() takes the exclusive claim fence before commit.
        return await capability.require_authorized(store, user=user, session_id=session_id,
            source_key=source_key, cursor=cursor, lease=lease, admission=admission)
    if type(capability) is not ScheduledOriginalForms:
        raise ValueError(DENIED)
    return await capability.require_authorized(store, user=user, session_id=session_id,
        source_key=source_key, cursor=cursor, lease=lease)
