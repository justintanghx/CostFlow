"""Offline boundary checks. These doubles do not establish live API/PG acceptance."""

import asyncio
import hashlib
import json
from copy import deepcopy
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from business_api.api_source_nightly_schedule import (
    ApiSourceNightlySchedule,
    SourceClaim,
    _backend_configuration,
    original_import_key,
)
from business_api.api_source_nightly_worker import ApiSourceNightlyWorker
from business_api.file_imports import apply_business_file_import
from business_api.impact import ImpactGraph
from business_api.import_lifecycle import _scheduled_preview_identity
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.secure_file_imports import ImportRequest, SecureImportService, _parsed_fingerprint
from business_api.source_contract_authorization import (
    BACKEND_PROTOCOL,
    COMPUTE_JOBS,
    RUNTIME_FEATURE,
    SOURCE_ID,
    ScheduledSourceContractImport,
    require_source_binding,
    source_binding,
)
from business_api.source_contract_sync import (
    ContractScheduleConfig,
    SourceContractImportAdapter,
    install_source_contract_runtime,
)
from tests.test_source_contract_import import manifest, parse

USER = UserContext(user_id="configured-test-admin", role="super_admin")
GATES = (RUNTIME_FEATURE, "BUSINESS_API_LARK_API_SYNC_ENABLED",
         "BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED", "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED")


@pytest.fixture
def enabled(monkeypatch):
    for name in GATES:
        monkeypatch.setenv(name, "1")


def request_and_claim():
    claim = SourceClaim(SOURCE_ID, date(2026, 11, 10), 2, 1, str(uuid4()), str(uuid4()))
    payload = json.dumps(manifest()).encode()
    binding = source_binding(hashlib.sha256(payload).hexdigest())
    key = original_import_key("local", USER.user_id, SOURCE_ID, claim.slot_date.isoformat(), 2, claim.run_id)
    request = ImportRequest(import_type="contract_ledger", filename="source.json", org_id="local",
        idempotency_key=key, source_binding=binding, operation_id="operation", diagnostics_id="diagnostics",
        scheduled_authorization={"protocol": BACKEND_PROTOCOL, "source_id": SOURCE_ID,
            "slot_date": claim.slot_date.isoformat(), "config_revision": 2, "generation": 1,
            "claim_id": claim.claim_id, "run_id": claim.run_id, "configured_by": USER.user_id,
            "backend_actor": "api-source-nightly:sfh-contracts"})
    return request, claim, payload


class Cursor:
    def __init__(self, claim, request, payload):
        self.calls = []
        self.now = datetime.now(UTC)
        self.config = {"enabled": True, "publish_enabled": True, "config_revision": 2}
        self.audit = {"user_id": USER.user_id, "actor_session_id": "configured-real-session",
                      "payload": _backend_configuration(SOURCE_ID, USER, 2, True, True)}
        self.slot = {"state": "running", "generation": 1, "claim_id": claim.claim_id,
                     "lease_until": self.now + timedelta(minutes=5)}
        parsed = parse()
        self.run = {"run_id": str(uuid4()), "org_id": "local", "user_id": USER.user_id,
            "status": "applying", "apply_live": True, "apply_claim_id": str(uuid4()),
            "import_type": "contract_ledger", "file_hash": request.source_binding["file_hash"],
            "file_bytes": len(payload), "upload_payload": payload, "parser_version": "test",
            "preview_metadata": {"request": asdict(request), "parsed_fingerprint": _parsed_fingerprint(parsed)},
            "parsed_state": asdict(parsed), "preview_report": {"rows": 1}}

    async def execute(self, sql, args=()):
        self.calls.append((sql, args))
        if "source_schedule_configs" in sql:
            self.result = self.config
        elif "business_mutations" in sql:
            self.result = [self.audit]
        elif "source_schedule_slots" in sql:
            self.result = self.slot
        elif "file_import_runs" in sql:
            self.result = self.run
        elif "clock_timestamp() as db_now" in sql:
            self.result = {"db_now": self.now}
        else:
            raise AssertionError(sql)

    async def fetchone(self):
        return deepcopy(self.result)

    async def fetchall(self):
        return deepcopy(self.result)


def setup_boundary():
    request, claim, payload = request_and_claim()
    repo = PostgresBusinessRepository("postgresql://unused-offline-test", connection_pool=object())

    async def resolver(_uid):
        return USER

    schedule = ApiSourceNightlySchedule(repo._pool, repository=repo, sfh_actor_resolver=resolver)
    cur = Cursor(claim, request, payload)
    capability = ScheduledSourceContractImport(schedule, request, claim,
        cur.run["run_id"], cur.run["apply_claim_id"])
    return repo, schedule, cur, capability


def test_default_off_never_creates_worker_or_reads_configuration(monkeypatch):
    monkeypatch.delenv(RUNTIME_FEATURE, raising=False)
    app = SimpleNamespace(state=SimpleNamespace())
    install_source_contract_runtime(app, None)
    assert app.state.source_contract_worker is None and app.state.source_contract_task is None


def test_configuration_requires_explicit_upsert_protocol_and_revision():
    fields = dict(enabled=True, time_zone="UTC", local_time="02:00", expected_config_revision=0,
                  import_protocol="costflow.source-contract-import.v1", mode="upsert")
    assert ContractScheduleConfig(**fields).mode == "upsert"
    for key in ("mode", "import_protocol", "expected_config_revision"):
        missing = {k: v for k, v in fields.items() if k != key}
        with pytest.raises(ValidationError):
            ContractScheduleConfig(**missing)
    with pytest.raises(ValidationError):
        ContractScheduleConfig(**{**fields, "mode": "replace_all_recoverable"})


@pytest.mark.parametrize("change", ["legacy_protocol", "master_source", "other_owner", "session", "other_key"])
def test_durable_structural_guard_cannot_reuse_master_or_foreign_identity(change):
    request, _claim, _payload = request_and_claim()
    saved = asdict(request)
    assert _scheduled_preview_identity(saved, user_id=USER.user_id, import_type="contract_ledger",
                                       org_id="local", idempotency_key=request.idempotency_key)
    if change == "legacy_protocol":
        saved["scheduled_authorization"]["protocol"] = "source-config-import-v1"
    elif change == "master_source":
        saved["scheduled_authorization"]["source_id"] = "vendor_master"
    elif change == "other_owner":
        saved["scheduled_authorization"]["configured_by"] = "other"
    elif change == "session":
        saved["actor_session_id"] = "invented"
    else:
        saved["idempotency_key"] = "other"
    assert not _scheduled_preview_identity(saved, user_id=USER.user_id, import_type="contract_ledger",
                                           org_id="local", idempotency_key=request.idempotency_key)


@pytest.mark.parametrize("change", [
    "missing_capability", "replacement", "target", "config_revision", "registration", "server_operator",
])
def test_existing_or_changed_configuration_never_grants_contract_authority(enabled, change):
    _repo, schedule, cur, _cap = setup_boundary()
    payload = cur.audit["payload"]
    if change == "missing_capability":
        payload.pop("source_contract_import")
    elif change == "replacement":
        payload["source_contract_import"]["mode"] = "replace_all_recoverable"
    elif change == "target":
        payload["source_contract_import"]["target"]["table_id"] = "other"
    elif change == "config_revision":
        cur.config["config_revision"] += 1
    elif change == "server_operator":
        operator = {"protocol": "server-local-source-configuration-v1", "transport": "ssh_sudo",
                    "host": "isolated", "unix_user": "owner", "unix_uid": 1000, "executor_uid": 0}
        cur.audit.update(actor_session_id="", user_id="server-operator:isolated:1000:owner",
            payload=_backend_configuration(SOURCE_ID, USER, 2, True, True, operator=operator))
    else:
        payload["registration_hash"] = "f" * 64
    with pytest.raises(ValueError, match="authorization_denied"):
        asyncio.run(schedule.configured_import_actor(SOURCE_ID, cursor=cur))


def test_owned_live_apply_is_checked_again_under_writer_cursor(enabled):
    repo, _schedule, cur, cap = setup_boundary()
    asyncio.run(cap.require_authorized(repo, user=USER, parsed=parse(), cursor=cur))
    assert any("file_import_runs" in sql and "for update" in sql for sql, _ in cur.calls)
    assert {"rebuild_split_rows", "rebuild_vendor_resolution"}.issubset(COMPUTE_JOBS)
    cur.config["enabled"] = False
    with pytest.raises(ValueError, match="authorization_denied"):
        asyncio.run(cap.require_authorized(repo, user=USER, parsed=parse(), cursor=cur))


@pytest.mark.parametrize("change", ["expired_apply", "apply_claim", "parsed", "raw_bytes", "expired_slot", "stale_claim", "disabled_gate", "downgraded_actor"])
def test_scheduled_writer_rejects_drift_and_revocation(enabled, monkeypatch, change):
    repo, schedule, cur, cap = setup_boundary()
    parsed = parse()
    if change == "expired_apply":
        cur.run["apply_live"] = False
    elif change == "apply_claim":
        cur.run["apply_claim_id"] = str(uuid4())
    elif change == "parsed":
        parsed.rows[0]["fields"]["final"] = 999
    elif change == "raw_bytes":
        cur.run["upload_payload"] = b"other"
    elif change == "expired_slot":
        cur.slot["lease_until"] = cur.now - timedelta(seconds=1)
    elif change == "stale_claim":
        cur.slot["generation"] = 2
    elif change == "disabled_gate":
        monkeypatch.setenv(RUNTIME_FEATURE, "0")
    else:
        async def revoked(_uid):
            return USER.model_copy(update={"role": "guest"})
        schedule.sfh_actor_resolver = revoked
    with pytest.raises((ValueError, RuntimeError)):
        asyncio.run(cap.require_authorized(repo, user=USER, parsed=parsed, cursor=cur))


def test_callback_cannot_replace_real_scheduled_authorization(enabled):
    request, _claim, _payload = request_and_claim()
    repo, _schedule, _cur, _cap = setup_boundary()
    async def allow(*_args, **_kwargs):
        raise AssertionError("An arbitrary callback must never run")
    service = SecureImportService(repository=repo, org_id="local", lifecycle_store=object(), scheduled_authorizer=allow)
    with pytest.raises(ValueError, match="authorization_denied"):
        asyncio.run(service.authorize(user=USER, request=request))


def test_runtime_reuses_the_exact_app_owned_authorizer_object():
    repo, schedule, _cur, _cap = setup_boundary()
    async def revision(_request):
        return 0
    authorizer = schedule.require_backend_import_authorization
    service = SecureImportService(repository=repo, org_id="local", lifecycle_store=object(),
        current_revision=revision, scheduled_authorizer=authorizer)
    app = SimpleNamespace(state=SimpleNamespace(repository=repo, secure_import_service=service,
        scheduled_original_import_authorizer=authorizer, session_checker=None, impact_graph=ImpactGraph()))
    adapter = SourceContractImportAdapter(app)
    assert adapter.scheduled_authorizer is service._scheduled_authorizer
    # A fresh bound-method object is deliberately not interchangeable at this binding boundary.
    app.state.scheduled_original_import_authorizer = schedule.require_backend_import_authorization
    with pytest.raises(ValueError, match="service_binding_changed"):
        SourceContractImportAdapter(app)


def test_publication_callback_cannot_replace_schedule_receipt_writer():
    adapter = object.__new__(SourceContractImportAdapter)
    adapter.schedule = object()
    async def forbidden(*_args, **_kwargs):
        raise AssertionError("arbitrary receipt writer was called")
    with pytest.raises(ValueError, match="publication_binding_invalid"):
        asyncio.run(adapter.publish(claim=None, captured=None, receipt=None, user=USER,
                                    mark_published=forbidden))


def test_no_session_and_fake_capability_cannot_enter_writer():
    async def run(capability):
        return await apply_business_file_import(SimpleNamespace(), parse(), user=USER,
            impact=ImpactGraph().resolve("import", "contract_ledger"), operation_id="o", diagnostics_id="d",
            scheduled_contract_import=capability)
    for capability in (None, SimpleNamespace(require_authorized=lambda *_: None)):
        with pytest.raises(ValueError):
            asyncio.run(run(capability))


def test_request_binding_is_entire_sfh_upsert_only():
    binding = source_binding("a" * 64)
    require_source_binding(binding)
    for bad in ({**binding, "mode": "replace_all_recoverable"},
                {**binding, "source_id": "adu_contracts"}, {**binding, "view_id": "filtered"}):
        with pytest.raises(ValueError):
            require_source_binding(bad)


def test_job_receipt_accepts_bounded_repeated_types_but_rejects_unknown_jobs():
    jobs = [{"job_id": "a" * 32, "job_type": "rebuild_split_rows"},
            {"job_id": "b" * 32, "job_type": "rebuild_split_rows"}]
    assert SourceContractImportAdapter._job_ids({"queued_jobs": jobs}, COMPUTE_JOBS) == ("a" * 32, "b" * 32)
    with pytest.raises(ValueError):
        SourceContractImportAdapter._job_ids({"queued_jobs": [{"job_id": "c" * 32, "job_type": "unknown"}]}, COMPUTE_JOBS)


def _receipt_consumer_fixture(monkeypatch, types, *, job_ids=None):
    """Use the real receipt consumer with an offline durable-admission double."""
    from contextlib import asynccontextmanager

    from business_api import compute_projection_jobs as engine
    from business_api.models import ComputeJobRunResponse

    request, _claim, _payload = request_and_claim()
    job_ids = job_ids or tuple(f"{index:032x}" for index in range(1, len(types) + 1))
    jobs = [{"job_id": job_id, "job_type": kind} for job_id, kind in zip(job_ids, types, strict=True)]
    result = {"entity_type": "contract_ledger", "audit_id": "audit", "operation_id": "operation",
              "diagnostics_id": "diagnostics", "queued_jobs": jobs}
    row = {"status": "succeeded", "org_id": USER.org_id, "user_id": USER.user_id,
           "run_id": "original-run", "result": result, "preview_metadata": {"request": asdict(request)}}
    marker = {"source_id": SOURCE_ID, "run_id": request.scheduled_authorization["run_id"],
              "import_run_id": row["run_id"]}
    persisted = {job["job_id"]: {**job, "audit_id": "audit", "operation_id": "operation",
        "diagnostics_id": "diagnostics", "status": "queued", "attempts": 0,
        "owner_user_id": USER.user_id, "not_before": datetime(2026, 11, 10, tzinfo=UTC),
        "created_at": datetime(2026, 11, 10, tzinfo=UTC),
        "request_scope": {"source_schedule_import": marker}} for job in jobs}
    observed = {"attempted": [], "authorized": [], "stop": None, "denied_type": None, "order_drift": None}

    def fairness_key(job):
        return job["not_before"], job["created_at"], job["job_id"]

    class Connection:
        async def execute(self, sql, params):
            assert "order by job.not_before,job.created_at,job.job_id" in sql
            assert "join business_mutations mutation on mutation.audit_id=job.audit_id" in sql
            ids, audit, operation, diagnostics, owner = params
            assert (audit, operation, diagnostics, owner) == ("audit", "operation", "diagnostics", USER.user_id)
            matches = sorted((job for job in persisted.values() if job["job_id"] in ids
                              and (job["audit_id"], job["operation_id"], job["diagnostics_id"], job["owner_user_id"])
                              == (audit, operation, diagnostics, owner)), key=fairness_key)
            rows = [{"job_id": job["job_id"], "job_type": job["job_type"]} for job in matches]
            if observed["order_drift"] == "missing":
                rows.pop()
            elif observed["order_drift"] == "extra":
                rows.append({"job_id": "f" * 32, "job_type": "rebuild_split_rows"})
            elif observed["order_drift"] == "duplicate":
                rows.append(rows[0])
            elif observed["order_drift"] == "type":
                rows[0]["job_type"] = "recalculate_supplier_rollups"

            async def fetchall():
                return rows

            return SimpleNamespace(fetchall=fetchall)

    class Pool:
        @asynccontextmanager
        async def connection(self):
            yield Connection()

    async def get_job(job_id, *, user):
        assert user == USER
        if job_id not in persisted:
            raise ValueError("unknown exact job identity")
        return SimpleNamespace(**persisted[job_id])

    async def authorize(cursor=None, job_types=()):
        observed["authorized"].append(tuple(job_types))
        if cursor is not None and job_types == (observed["denied_type"],):
            raise PermissionError("current actor revoked")

    async def run(_conn, *, max_jobs, target_job_ids, authorize_job, **kwargs):
        assert max_jobs == 1 and len(target_job_ids) == 1
        job = persisted[target_job_ids[0]]
        await authorize_job(object(), None)
        await authorize_job(object(), job)
        rank = engine._COMPUTE_JOB_DEPENDENCY_ORDER.index(job["job_type"])
        if any(value["operation_id"] == job["operation_id"] and value["status"] != "succeeded"
               and engine._COMPUTE_JOB_DEPENDENCY_ORDER.index(value["job_type"]) < rank
               for value in persisted.values()):
            return ComputeJobRunResponse()
        ready = [value for value in persisted.values() if value["status"] == "queued" and not any(
            dependency["operation_id"] == value["operation_id"] and dependency["status"] != "succeeded"
            and engine._COMPUTE_JOB_DEPENDENCY_ORDER.index(dependency["job_type"])
            < engine._COMPUTE_JOB_DEPENDENCY_ORDER.index(value["job_type"])
            for dependency in persisted.values())]
        if any(fairness_key(value) < fairness_key(job) for value in ready):
            return ComputeJobRunResponse()
        if observed["stop"] == "unclaimable":
            return ComputeJobRunResponse()
        observed["attempted"].append(job["job_id"])
        job["attempts"] += 1
        if observed["stop"] == "failed":
            job["status"] = "failed"
            return ComputeJobRunResponse(attempted=1, failed=1)
        job["status"] = "succeeded"
        return ComputeJobRunResponse(attempted=1, completed=1)

    monkeypatch.setattr(engine, "run_compute_projection_jobs", run)
    adapter = object.__new__(SourceContractImportAdapter)
    adapter.source_id, adapter.impact_graph = SOURCE_ID, ImpactGraph()
    adapter.repository = SimpleNamespace(_pool=Pool(), get_compute_job=get_job)
    return adapter, row, persisted, observed, authorize


@pytest.mark.parametrize("types", [
    ("recalculate_supplier_rollups", "recalculate_contract_rollups", "recalculate_project_rollups"),
    ("rebuild_split_rows", "rebuild_vendor_resolution", "rebuild_split_rows", "rebuild_vendor_resolution",
     "recalculate_contract_rollups", "recalculate_supplier_rollups", "recalculate_project_rollups"),
], ids=["legacy-supplier-first", "interleaved-batches"])
def test_exact_receipt_consumer_orders_verified_dependencies_without_changing_receipt(monkeypatch, types):
    adapter, row, persisted, observed, authorize = _receipt_consumer_fixture(monkeypatch, types)
    before = deepcopy(row)
    result = asyncio.run(adapter._consume_committed_import_jobs(row=row, user=USER, authorize=authorize))
    assert result["status"] == "succeeded"
    assert row == before and set(observed["attempted"]) == set(persisted)
    assert all(job["status"] == "succeeded" and job["attempts"] == 1 for job in persisted.values())
    flow_ids = [job_id for job_id, job in persisted.items() if job["job_type"] == "rebuild_split_rows"]
    assert [job_id for job_id in observed["attempted"] if job_id in flow_ids] == flow_ids
    for kind in types:
        assert (kind,) in observed["authorized"]


@pytest.mark.parametrize("key", ["not_before", "created_at", "job_id"])
def test_exact_receipt_consumer_uses_persisted_fairness_within_dependency_rank(monkeypatch, key):
    types = ("rebuild_split_rows", "rebuild_vendor_resolution", "rebuild_split_rows", "rebuild_vendor_resolution",
             "recalculate_contract_rollups", "recalculate_supplier_rollups", "recalculate_project_rollups")
    ids = tuple(f"{index:032x}" for index in (7, 6, 5, 4, 3, 2, 1))
    adapter, row, persisted, observed, authorize = _receipt_consumer_fixture(monkeypatch, types, job_ids=ids)
    for earlier in (ids[0], ids[1]):
        if key != "job_id":
            # Earlier time wins even though its UUID is larger. For not_before,
            # deliberately make created_at disagree as well.
            persisted[earlier][key] -= timedelta(seconds=1)
            if key == "not_before":
                persisted[earlier]["created_at"] += timedelta(seconds=1)
    before = deepcopy(row)
    result = asyncio.run(adapter._consume_committed_import_jobs(row=row, user=USER, authorize=authorize))
    expected = (ids[2], ids[0], ids[3], ids[1], *ids[4:]) if key == "job_id" else (ids[0], ids[2], ids[1], ids[3], *ids[4:])
    assert result["status"] == "succeeded" and observed["attempted"] == list(expected)
    assert row == before and all(job["attempts"] == 1 for job in persisted.values())


@pytest.mark.parametrize("drift", ["missing", "extra", "duplicate", "type", "owner", "org"])
def test_exact_receipt_consumer_rejects_unbound_persisted_order(monkeypatch, drift):
    adapter, row, persisted, observed, authorize = _receipt_consumer_fixture(
        monkeypatch, ("recalculate_contract_rollups", "recalculate_supplier_rollups"))
    user = USER
    if drift == "owner":
        next(iter(persisted.values()))["owner_user_id"] = "foreign-owner"
    elif drift == "org":
        row["org_id"] = "foreign-org"
        user = USER.model_copy(update={"org_id": "foreign-org"})
    else:
        observed["order_drift"] = drift
    with pytest.raises(ValueError, match="api_original_file_(job_owner_changed|commit_unbound)"):
        asyncio.run(adapter._consume_committed_import_jobs(row=row, user=user, authorize=authorize))
    assert observed["attempted"] == [] and all(job["attempts"] == 0 for job in persisted.values())


def test_exact_receipt_consumer_does_not_overtake_foreign_global_job(monkeypatch):
    adapter, row, persisted, observed, authorize = _receipt_consumer_fixture(
        monkeypatch, ("recalculate_contract_rollups", "recalculate_supplier_rollups"))
    foreign = {**deepcopy(next(iter(persisted.values()))), "job_id": "f" * 32, "operation_id": "foreign-operation"}
    foreign["not_before"] -= timedelta(seconds=1)
    persisted[foreign["job_id"]] = foreign
    before = deepcopy(row)
    result = asyncio.run(adapter._consume_committed_import_jobs(row=row, user=USER, authorize=authorize))
    assert result["status"] == "pending" and row == before
    assert observed["attempted"] == [] and all(job["attempts"] == 0 for job in persisted.values())


@pytest.mark.parametrize("change", ["unknown", "forged-type", "foreign-operation", "extra-id", "revoked"])
def test_exact_receipt_consumer_rejects_unverified_identity_before_output(monkeypatch, change):
    adapter, row, persisted, observed, authorize = _receipt_consumer_fixture(
        monkeypatch, ("recalculate_supplier_rollups", "recalculate_contract_rollups"))
    first = row["result"]["queued_jobs"][0]
    if change == "unknown":
        first["job_type"] = "unknown"
    elif change == "forged-type":
        first["job_type"] = "recalculate_contract_rollups"
    elif change == "foreign-operation":
        persisted[first["job_id"]]["operation_id"] = "foreign"
    elif change == "extra-id":
        row["result"]["queued_jobs"].append({"job_id": "f" * 32, "job_type": "recalculate_contract_rollups"})
    else:
        observed["denied_type"] = "recalculate_contract_rollups"
    with pytest.raises((ValueError, PermissionError)):
        asyncio.run(adapter._consume_committed_import_jobs(row=row, user=USER, authorize=authorize))
    assert observed["attempted"] == [] and all(job["attempts"] == 0 for job in persisted.values())


@pytest.mark.parametrize("field,value", [
    ("job_type", "recalculate_supplier_rollups"),
    ("audit_id", "foreign-audit"),
    ("diagnostics_id", "foreign-diagnostics"),
])
def test_exact_receipt_consumer_rechecks_claim_identity_after_bound_preflight(monkeypatch, field, value):
    from business_api import compute_projection_jobs as engine
    from business_api.api_source_nightly_worker import SourceQualificationError

    adapter, row, persisted, observed, authorize = _receipt_consumer_fixture(
        monkeypatch, ("recalculate_contract_rollups", "recalculate_supplier_rollups"))
    before = deepcopy(row)
    run = engine.run_compute_projection_jobs
    reached_run = []

    async def drift_before_authorize(conn, *, target_job_ids, **kwargs):
        # Entered only after both the full preflight and per-job bound read pass.
        job = persisted[target_job_ids[0]]
        assert job["job_type"] == "recalculate_contract_rollups"
        assert value != job[field]
        if field == "job_type":
            assert value in COMPUTE_JOBS
        reached_run.append(job["job_id"])
        job[field] = value
        return await run(conn, target_job_ids=target_job_ids, **kwargs)

    monkeypatch.setattr(engine, "run_compute_projection_jobs", drift_before_authorize)
    with pytest.raises(SourceQualificationError, match="^api_original_file_job_owner_changed$"):
        asyncio.run(adapter._consume_committed_import_jobs(row=row, user=USER, authorize=authorize))
    assert reached_run == [row["result"]["queued_jobs"][0]["job_id"]]
    assert row == before and observed["attempted"] == []
    assert all(job["attempts"] == 0 and job["status"] == "queued" for job in persisted.values())


def test_receipt_dependency_order_uses_the_claim_order_and_rejects_unknown_types():
    from business_api.compute_projection_jobs import (
        _COMPUTE_JOB_DEPENDENCY_ORDER,
        _compute_job_dependency_order_sql,
        compute_job_dependency_rank,
    )

    sql = _compute_job_dependency_order_sql("job.job_type")
    for rank, kind in enumerate(_COMPUTE_JOB_DEPENDENCY_ORDER):
        assert compute_job_dependency_rank(kind) == rank
        assert f"when '{kind}' then {rank + 1}" in sql
    with pytest.raises(ValueError):
        compute_job_dependency_rank("unknown")
    for operation in ("insert", "update", "delete", "restore"):
        kinds = ImpactGraph().resolve(operation, "split_row").compute_jobs
        assert kinds == sorted(kinds, key=compute_job_dependency_rank)


@pytest.mark.parametrize("stop,attempts", [("unclaimable", 0), ("failed", 1)])
def test_exact_receipt_consumer_keeps_pending_on_claim_or_execution_failure(monkeypatch, stop, attempts):
    adapter, row, persisted, observed, authorize = _receipt_consumer_fixture(
        monkeypatch, ("recalculate_contract_rollups", "recalculate_supplier_rollups"))
    observed["stop"] = stop
    result = asyncio.run(adapter._consume_committed_import_jobs(row=row, user=USER, authorize=authorize))
    assert result["status"] == "pending" and sum(job["attempts"] for job in persisted.values()) == attempts
    assert persisted[row["result"]["queued_jobs"][1]["job_id"]]["attempts"] == 0


def test_worker_default_off_never_resolves_actor(monkeypatch):
    monkeypatch.setenv("BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED", "0")
    async def forbidden():
        raise AssertionError("disabled worker touched current identity")
    worker = ApiSourceNightlyWorker(None, user=None, source_id=SOURCE_ID,
        collector=None, publisher=None, schedule=object(), actor_resolver=forbidden)
    assert asyncio.run(worker.run_once()) == {"status": "disabled"}


@pytest.mark.parametrize("reason,retry", [
    ("backend_current_identity_unavailable", True),
    ("backend_current_identity_reader_unauthorized", False),
    ("backend_current_identity_response_invalid", False),
])
def test_native_capture_only_retries_provider_outage(enabled, reason, retry):
    from business_api.auth import AuthBackendUnavailable

    async def claim(source_id, *, user):
        return SimpleNamespace(source_id=source_id, generation=1, run_id=str(uuid4()))

    async def capture(slot):
        raise AuthBackendUnavailable("identity", code=reason, status_code=503)

    async def fail(slot, *, user, failure_code, retryable):
        assert retryable is retry
        if retry:
            assert failure_code == "capture_failed"
        return "retry_wait" if retryable else "failed"

    worker = ApiSourceNightlyWorker(None, user=USER, source_id="speed_lark", collector=capture,
        publisher=pytest.fail, schedule=SimpleNamespace(claim=claim, fail=fail))
    assert asyncio.run(worker.run_once())["status"] == ("retry_wait" if retry else "failed")


@pytest.mark.parametrize("status", ["not_due", "published", "disabled"])
def test_loop_reconciles_previous_receipts_without_a_new_due_capture(enabled, status):
    async def scenario():
        stop = asyncio.Event()
        calls = []
        async def reconcile():
            calls.append("original-receipt-jobs")
            stop.set()
        worker = ApiSourceNightlyWorker(None, user=USER, source_id=SOURCE_ID,
            collector=None, publisher=None, schedule=object(), reconcile=reconcile)
        async def tick():
            if status == "disabled":
                asyncio.get_running_loop().call_later(0.01, stop.set)
            return {"status": status}
        worker.run_once = tick
        await asyncio.wait_for(worker.run(stop, poll_seconds=1), timeout=2)
        assert calls == ([] if status == "disabled" else ["original-receipt-jobs"])
        assert worker.last_result == {"status": status}
    asyncio.run(scenario())


def test_actual_app_installs_only_bound_sfh_routes_with_all_gates(enabled):
    from business_api.app import create_app
    from business_api.config import Settings
    from business_api.import_lifecycle import PostgresImportLifecycleStore
    from tests.test_source_contract_recovery_entry import Auth, Sessions

    class CurrentAuth(Auth):
        # This test-owned identity adapter is not production credential evidence.
        current_identity_source_ids = frozenset({"sfh_contracts"})

        sfh_identity_reader_ready = True

        async def current_sfh_user_by_id(self, user_id):
            return self.user if user_id == self.user.user_id else None

    repo = PostgresBusinessRepository("postgresql://unused-offline-test")
    store = PostgresImportLifecycleStore("postgresql://unused-offline-test", connection_pool=repo._pool)
    app = create_app(Settings(supabase_anon_key="test"), repository=repo,
        auth_backend=CurrentAuth(USER), session_checker=Sessions(), import_lifecycle_store=store)
    paths = set(app.openapi()["paths"])
    assert "/api-sources/sfh-contracts/nightly" in paths
    assert "/api-sources/sfh-contracts/nightly/runs" in paths
    assert "/api-sources/sfh-contracts/nightly/runs/{request_id}" in paths
    assert not any("payment" in path and "nightly" in path for path in paths)
    assert not any("speed" in path and "nightly" in path for path in paths)
    worker = app.state.source_contract_worker
    assert worker.schedule is app.state.scheduled_original_import_authorizer.__self__
    assert worker.collector.__self__.service is app.state.secure_import_service
    assert worker.reconcile.__self__ is worker.collector.__self__


@pytest.mark.parametrize("scope", [None, frozenset({"vendor_master"}), "sfh_contracts"])
def test_actual_app_refuses_missing_vendor_only_or_malformed_identity_scope(enabled, scope):
    from business_api.app import create_app
    from business_api.config import Settings
    from business_api.import_lifecycle import PostgresImportLifecycleStore
    from tests.test_source_contract_recovery_entry import Auth, Sessions

    class UnscopedAuth(Auth):
        current_identity_source_ids = scope
        @property
        def current_identity_reader_ready(self):
            raise AssertionError("scope rejection must happen before reading credential readiness")
        async def current_user_by_id(self, _user_id):
            raise AssertionError("unapproved identity scope must never be read")

    repo = PostgresBusinessRepository("postgresql://unused-offline-test")
    store = PostgresImportLifecycleStore("postgresql://unused-offline-test", connection_pool=repo._pool)
    with pytest.raises(RuntimeError, match="source_contract_identity_scope_unwired"):
        create_app(Settings(supabase_anon_key="test"), repository=repo,
            auth_backend=UnscopedAuth(USER), session_checker=Sessions(), import_lifecycle_store=store)


def test_retained_supabase_identity_bridge_does_not_advertise_sfh():
    from business_api.auth import SupabaseAuthBackend
    from business_api.config import Settings

    async def scenario():
        backend = SupabaseAuthBackend(Settings(supabase_anon_key="test"))
        try:
            assert backend.current_identity_source_ids == frozenset({"vendor_master"})
        finally:
            await backend.close()
    asyncio.run(scenario())
