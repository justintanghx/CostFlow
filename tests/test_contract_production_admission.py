"""Synthetic production admission wiring; no production or PostgreSQL qualification."""

import copy
import hashlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import image_only_controller as controller  # noqa: E402
from contract_production_admission import (  # noqa: E402
    MODULES,
    SHARED_MODULES,
    ContractProductionAdmission,
    digest,
    plan_binding,
)
from phase9_business_api_deploy import _source_contract_preparation  # noqa: E402
from release_io import FixedContractSchemaPhase, LocalReleaseIO  # noqa: E402
from test_contract_schema_phase import Database, Owner  # noqa: E402

from business_api import source_contract_schema as schema  # noqa: E402


def inputs():
    plan = dict(
        operation="contract-091092",
        migration_free=False,
        current_image="old",
        candidate_image="new",
        recovery_image="recovery",
        source=["a", "b", "c"],
        recovery_source=["d", "e", "f"],
        artifact_sha256={"candidate": "x", "recovery": "y"},
        backup_target_sha256="target",
        io={"scope": "production", "evidence": {}},
    )
    qualification = dict(
        kind="contract-091092-real-qualification",
        result="passed",
        plan_sha256=plan_binding(plan),
        old_image_retained_schema_compatible=True,
        runtime_ready_verified=True,
        business_inputs_verified=True,
        migrations=[
            {k: r[k] for k in ("version", "filename", "ledger_sha256")}
            for r in schema.migration_contracts(ROOT)
        ],
        operational_modules={
            **{n: hashlib.sha256((ROOT / "scripts" / n).read_bytes()).hexdigest() for n in MODULES},
            **{n: hashlib.sha256((ROOT / n).read_bytes()).hexdigest() for n in SHARED_MODULES},
        },
        schema_guard_sha256=hashlib.sha256(
            (ROOT / "business_api/source_contract_schema.py").read_bytes()
        ).hexdigest(),
        rebuild_snapshot_sha256=hashlib.sha256(
            (ROOT / "business_api/source_contract_rebuild.py").read_bytes()
        ).hexdigest(),
        business_fence={"org_ids": ["org"], "snapshots": {"org": "expected"}},
    )
    qualification.update(
        {
            k: copy.deepcopy(plan[k])
            for k in (
                "current_image",
                "candidate_image",
                "recovery_image",
                "source",
                "recovery_source",
                "artifact_sha256",
                "backup_target_sha256",
            )
        }
    )
    return plan, qualification


@pytest.mark.parametrize(
    "key,value",
    [
        ("old_image_retained_schema_compatible", False),
        ("runtime_ready_verified", False),
        ("candidate_image", "other"),
        ("current_image", "other"),
        ("plan_sha256", "wrong"),
        ("schema_guard_sha256", "wrong"),
        ("migrations", []),
    ],
)
def test_missing_or_changed_qualification_rejected(key, value):
    plan, proof = inputs()
    proof[key] = value
    with pytest.raises(ValueError):
        ContractProductionAdmission(plan, proof, root=ROOT)


def admitted():
    plan, proof = inputs()
    admission = ContractProductionAdmission(plan, proof, root=ROOT)
    owner = Owner()
    io = SimpleNamespace(plan=plan, backend=SimpleNamespace(lock_owner=owner))
    io.guard = lambda owner, seconds=0: owner.assert_owned()
    io.clock = lambda: datetime(2026, 11, 12, tzinfo=UTC)
    io.deadline = io.clock() + timedelta(minutes=5)
    admission.bind(io, owner)
    return plan, admission, owner, io


def test_plan_reference_does_not_require_recursive_hash():
    plan, proof = inputs()
    plan["io"]["evidence"]["contract_qualification"] = {"path": "bound", "sha256": "bound"}
    assert plan_binding(plan) == proof["plan_sha256"]
    ContractProductionAdmission(plan, proof, root=ROOT)


def test_different_owner_or_mutated_plan_rejected():
    plan, admission, owner, io = admitted()
    with pytest.raises(ValueError):
        admission.guard(io, Owner())
    plan["candidate_image"] = "changed"
    with pytest.raises(ValueError):
        admission.guard(io, owner)


@pytest.mark.parametrize("lost", [False, True])
def test_actual_transaction_calls_production_phase_under_original_owner(lost):
    plan, admission, owner, io = admitted()
    database = Database(_source_contract_preparation(), lost=lost)
    database.owner, database.release_io = owner, io
    phase = FixedContractSchemaPhase(
        _source_contract_preparation(), database, root=ROOT, scope="production", admission=admission
    )
    events = []

    class Backend:
        def __getattr__(self, name):
            return lambda *args: events.append(name)

    backend = Backend()
    backend.plan, backend.lock_owner, backend.release_io = plan, owner, io
    backend.contract_schema_phase = phase
    original = database.apply_fixed_091_092

    def apply(contracts):
        assert events[-1] == "drained_readback"
        events.append("fixed_pair")
        original(contracts)

    database.apply_fixed_091_092 = apply
    if lost:
        with pytest.raises(controller.UncertainCommandOutcome):
            controller.transaction(backend)
        assert phase.progress.state == "additive_schema_verified"
        assert "replace" not in events and "resume_original" not in events
    else:
        controller.transaction(backend)
        assert (
            events.index("fixed_pair") < events.index("replace") < events.index("restore_gateway")
        )
        assert phase.progress.state == "candidate_observed"
    assert database.calls == 1


def test_production_target_checks_exact_container_network_and_system():
    plan, admission, owner, io = admitted()
    approved = dict(
        daemon_id="daemon",
        container="db",
        container_id="cid",
        image="image",
        host="10.0.0.2",
        port=5432,
        database="db",
        system_identifier="123",
        host_boundary={"NetworkMode": "net", "PortBindings": {}, "Binds": []},
        networks={"net": {"NetworkID": "nid", "IPAddress": "10.0.0.2"}},
    )
    admission.qualification["database_target"] = approved
    io.cfg = {"database": {"container": "db"}}
    identity = {"database": "db", "system_identifier": "123"}
    io.target_binding = {"target": {"database": identity}}
    io.docker = lambda *a: "daemon"
    io.backup = SimpleNamespace(read_database_identity=lambda: identity)
    actual = {
        "Id": "cid",
        "Image": "image",
        "State": {"Running": True},
        "HostConfig": copy.deepcopy(approved["host_boundary"]),
        "NetworkSettings": {"Networks": copy.deepcopy(approved["networks"])},
    }
    io.inspect = lambda name: actual
    assert admission.target(io, owner)["container_id"] == "cid"
    actual["NetworkSettings"]["Networks"]["net"]["IPAddress"] = "10.0.0.3"
    with pytest.raises(ValueError, match="boundary"):
        admission.target(io, owner)


def test_fence_uses_current_snapshot_and_rejects_new_manual_edit():
    from business_api.source_contract_rebuild import TABLES

    plan, admission, owner, io = admitted()
    io.cfg = {"managed_names": ["api", "worker"], "gateway_name": "gateway"}
    io.inspect = lambda name: {"State": {"Running": False}}
    calls = []

    class Connection:
        def execute(self, sql, args=None):
            calls.append((sql, args))
            return self

        def fetchall(self):
            return [{"row_data": {"revision": 3}}]

    db = SimpleNamespace(release_io=io, owner=owner, maintenance=Connection())
    db._execute = lambda connection, sql, args=None: connection.execute(sql, args)
    expected = digest({table: [{"row_data": {"revision": 3}}] for table in TABLES})
    admission.qualification["business_fence"]["snapshots"] = {"org": expected}
    admission.latest_fence(db)
    assert calls[0][0].startswith("lock table public.cloud_contract_ledger")
    assert all(args == ("org",) for sql, args in calls[1:])
    assert all("{alias}" not in sql for sql, _args in calls)
    split_sql = next(sql for sql, _args in calls if "from public.split_rows t" in sql)
    assert "a.org_id=t.org_id and a.row_id=t.row_id" in split_sql
    admission.qualification["business_fence"]["snapshots"] = {"org": "stale"}
    with pytest.raises(ValueError, match="Latest protected"):
        admission.latest_fence(db)


@pytest.mark.parametrize("unknown", [False, True])
def test_real_replace_orders_api_ready_business_transition_before_worker(unknown):
    events = []

    def transition(owner):
        events.append("business")
        if unknown:
            raise TimeoutError("unknown business outcome")

    backend = SimpleNamespace(
        plan={"operation": "contract-091092"},
        root=Path("receipt"),
        names=["api", "worker"],
        services=["api-service", "worker-service"],
        commands={"api": ["compose-api"], "worker": ["compose-worker"]},
        lock_owner=Owner(),
        drift=lambda: None,
        run=lambda args: events.append(args[0]),
        hook=lambda name: events.append(name),
        release_io=SimpleNamespace(finish_contract_business_transition=transition),
        contract_schema_phase=SimpleNamespace(admission=SimpleNamespace(guard=lambda *a: None)),
    )
    if unknown:
        with pytest.raises(controller.UncertainCommandOutcome):
            controller.DockerBackend.replace(backend, False)
        assert events == ["compose-api", "contract_api_ready", "business"]
    else:
        controller.DockerBackend.replace(backend, False)
        assert events == ["compose-api", "contract_api_ready", "business", "compose-worker"]


def test_business_transition_receipt_cannot_silently_allow_worker_resume():
    plan, admission, owner, io = admitted()
    io.guard = lambda owner, seconds=0: owner.assert_owned()
    io.contract_admission = admission
    io.cfg = {"managed_names": ["api", "worker"], "gateway_name": "gateway"}
    io.inspect = lambda name: {"State": {"Running": False}}
    io.contract_business_transition = lambda owner: None
    with pytest.raises(RuntimeError, match="unproven"):
        LocalReleaseIO.finish_contract_business_transition(io, owner)


@pytest.mark.parametrize("failed_close", [False, True])
def test_both_sessions_are_closed_even_if_first_close_fails(failed_close):
    calls = []

    class Connection:
        def __init__(self, name):
            self.name = name

        def close(self):
            calls.append(self.name)
            if failed_close and self.name == "maintenance":
                raise TimeoutError("unconfirmed close")

    io = SimpleNamespace(
        active_contract_sessions=(Connection("maintenance"), Connection("runtime"))
    )
    if failed_close:
        with pytest.raises(RuntimeError, match="close outcome"):
            LocalReleaseIO.close_contract_sessions(io, Owner())
    else:
        LocalReleaseIO.close_contract_sessions(io, Owner())
    assert calls == ["maintenance", "runtime"]
    assert io.active_contract_sessions == ()


def test_original_single_lock_installs_and_closes_contract_phase_under_same_owner():
    from test_single_lock_release import FakeBackend

    backend = FakeBackend()
    backend.plan["operation"] = "contract-091092"
    owners = []

    def preflight(owner):
        owner.assert_owned()
        assert owner is backend.lock_owner
        backend.calls.append("protocol-preflight")

    def install(owner):
        owner.assert_owned()
        owners.append(owner)
        backend.calls.append("install-contract")

    def close(owner):
        owner.assert_owned()
        assert owners == [owner]
        backend.calls.append("close-contract")

    backend.release_io.install_contract_phase = install
    backend.release_io.preflight_contract_transition = preflight
    backend.release_io.close_contract_sessions = close
    backend.execute()
    assert backend.calls.index("protocol-preflight") < backend.calls.index("stage")
    assert (
        backend.calls.index("before_switch")
        < backend.calls.index("install-contract")
        < backend.calls.index("switch")
    )
    assert backend.calls[-2:] == ["close-contract", "release"]
    assert backend.lock_owner is None


def test_schema_compatibility_never_restores_old_rules_after_business_started():
    plan, admission, owner, io = admitted()
    admission.business_transition_started = True
    with pytest.raises(ValueError, match="old rules"):
        admission.recovery(io, owner)


def test_uncertain_business_callback_is_not_replayed():
    plan, admission, owner, io = admitted()
    io.guard = lambda owner, seconds=0: owner.assert_owned()
    io.contract_admission = admission
    io.cfg = {"managed_names": ["api", "worker"], "gateway_name": "gateway"}
    io.inspect = lambda name: {"State": {"Running": False}}
    calls = []

    def unknown(owner):
        calls.append(owner)
        raise TimeoutError("unknown")

    io.contract_business_transition = unknown
    with pytest.raises(TimeoutError):
        LocalReleaseIO.finish_contract_business_transition(io, owner)
    with pytest.raises(RuntimeError, match="replayed"):
        LocalReleaseIO.finish_contract_business_transition(io, owner)
    assert calls == [owner]


def test_concrete_transport_functions_must_match_reviewed_sources():
    plan, admission, owner, io = admitted()
    reference = {
        "path": str(Path(__file__).resolve()),
        "sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    admission.qualification["transport_sources"] = {
        "sessions": dict(reference),
        "business_transition": dict(reference),
    }
    admission.bind_transports(inputs, admitted)
    admission.qualification["transport_sources"]["sessions"]["sha256"] = "wrong"
    with pytest.raises(ValueError, match="source drift"):
        admission.bind_transports(inputs, admitted)


def test_unreviewed_adapter_cannot_enter_production():
    plan, admission, owner, io = admitted()
    with pytest.raises(ValueError, match="source qualification"):
        admission.bind_transports(inputs, admitted)


def test_lost_owner_does_not_prevent_closing_either_existing_session():
    calls = []

    class LostOwner:
        def assert_owned(self):
            raise RuntimeError("lost")

    io = SimpleNamespace(
        active_contract_sessions=(
            SimpleNamespace(close=lambda: calls.append("maintenance")),
            SimpleNamespace(close=lambda: calls.append("runtime")),
        )
    )
    with pytest.raises(RuntimeError, match="close outcome"):
        LocalReleaseIO.close_contract_sessions(io, LostOwner())
    assert calls == ["maintenance", "runtime"]


def test_production_query_budget_shrinks_and_expiry_prevents_ddl():
    from contract_schema_executor import FixedContractDatabase

    plan, admission, owner, io = admitted()
    now = [io.clock()]
    io.clock = lambda: now[0]
    io.deadline = now[0] + timedelta(seconds=4)

    def guard(owner, seconds=0):
        owner.assert_owned()
        if (io.deadline - io.clock()).total_seconds() <= seconds:
            raise RuntimeError("deadline exhausted")

    io.guard = guard
    statements = []
    connection = SimpleNamespace(execute=lambda sql: statements.append(sql))
    db = object.__new__(FixedContractDatabase)
    db.admission = admission
    db._execute(connection, "select 1")
    assert statements[0] == "set local statement_timeout='3000ms'"
    now[0] += timedelta(seconds=2)
    db._execute(connection, "set local statement_timeout='30s'")
    assert "set local statement_timeout='1000ms'" in statements
    assert "set local statement_timeout='30s'" not in statements
    now[0] += timedelta(seconds=2)
    with pytest.raises(RuntimeError, match="deadline"):
        db._execute(connection, "DDL MUST NOT EXECUTE")
    assert "DDL MUST NOT EXECUTE" not in statements


def test_rehearsal_real_constructor_preserves_inherited_override_sources():
    import image_only_controller as c
    from rehearsal_entry import RehearsalBackend

    names = ["costflow-2426-rehearsal-api", "costflow-2426-rehearsal-worker"]
    plan = dict(
        source=c.SOURCE,
        recovery_source=c.RECOVERY_SOURCE,
        artifact_sha256=c.ARTIFACT_SHA256,
        candidate_image="oci-new",
        recovery_image="oci-recovery",
        current_image="old",
        target_kind="isolated-local-rehearsal",
        receipt_directory="unused",
        io=dict(
            scope="isolated-rehearsal",
            engine_mode="oci",
            database={"container": "fixture-db"},
            managed_names=names,
            managed_services=["api", "worker"],
            gateway_name="costflow-2426-rehearsal-gateway",
        ),
        protected_inventory={
            "service_images": dict.fromkeys(names, "old"),
            "rollback_service_images": dict.fromkeys(names, "oci-recovery"),
        },
    )
    io = SimpleNamespace(
        ensure_descriptors=lambda: None,
        bind=lambda b: None,
        descriptors={
            "candidate": {"config_id": c.CANDIDATE, "oci_index": "oci-new"},
            "recovery": {"config_id": c.RECOVERY, "oci_index": "oci-recovery"},
        },
    )
    backend = RehearsalBackend(plan, io)
    assert tuple(backend.overrides(False)["api"]["environment"].values()) == c.SOURCE
    assert tuple(backend.overrides(True)["api"]["environment"].values()) == c.RECOVERY_SOURCE


def test_deadline_expiry_before_commit_rolls_back_fixed_pair():
    from test_contract_schema_executor import inputs as database_inputs
    from test_contract_schema_executor import make

    metadata, maintenance = database_inputs()
    executor = make(metadata, maintenance)
    expired = [False]

    class Budget:
        def server_endpoint(self, *, maintenance):
            return dict(database="fixture", host="owned", port=5432)

        def verify_session(self, database, connection, *, maintenance):
            pass

        def guard(self, io, owner):
            if expired[0]:
                raise RuntimeError("deadline expired before commit")

        def sql_budget(self, connection):
            self.guard(None, None)

        def latest_fence(self, database):
            pass

    executor.admission = Budget()
    original = maintenance.execute

    def execute(sql, args=None):
        result = original(sql, args)
        if sql.startswith("select prosrc from pg_proc"):
            expired[0] = True
        return result

    maintenance.execute = execute
    with pytest.raises(RuntimeError, match="before commit"):
        executor.apply_fixed_091_092(schema.migration_contracts(ROOT))
    assert len(maintenance.ledger) == 75
    assert maintenance.info.transaction_status == 0
    assert executor.attempted is True


@pytest.mark.parametrize("changed", [False, True])
def test_shared_maintenance_source_missing_or_drift_rejected(changed):
    plan, proof = inputs()
    key = "business_api/contract_maintenance_acl.py"
    if changed:
        proof["operational_modules"][key] = "0" * 64
    else:
        del proof["operational_modules"][key]
    with pytest.raises(ValueError, match="Shared maintenance contract source drift"):
        ContractProductionAdmission(plan, proof, root=ROOT)
