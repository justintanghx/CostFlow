"""Synthetic control-flow checks only; never Docker/SSH/production."""

import copy
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from image_only_controller import UncertainCommandOutcome, bound_json, runtime, transaction


@pytest.mark.parametrize('samples,expected_error', [([2, 0, 1, 0, 0], None), (['unknown'], 'readback failed'), ([2] * 20, 'did not drain')])
def test_incumbent_database_drain_requires_consecutive_quiet_samples(monkeypatch, samples, expected_error):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    import image_only_controller as controller

    backend = object.__new__(controller.DockerBackend)
    backend.assert_locked = lambda: None
    backend.names = ['api']
    backend.old = {'api': {'Id': 'original'}}
    backend.inspect = lambda name: {'State': {'Running': True}, 'NetworkSettings': {'Networks': {
        'original': {'IPAddress': '10.0.0.4' if name == 'original' else '10.0.0.2'}}}}
    backend.release_io = SimpleNamespace(cfg={'database': {'container': 'db'}},
        backup=SimpleNamespace(timeout=20, _psql=lambda: ['psql']))
    backend.plan = {'transaction_deadline': (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat(),
                    'phase_budget': {'before_switch': {'remaining_worst_case_seconds': 30}}}
    tick = [0]
    monkeypatch.setattr(controller.time, 'monotonic', lambda: tick[0])
    monkeypatch.setattr(controller.time, 'sleep', lambda seconds: tick.__setitem__(0, tick[0] + seconds))
    pending = iter(samples)

    def observe(command, *, timeout):
        assert command[:2] == ['psql', '-c'] and timeout == 5
        assert command[-1].startswith('select count(*) from pg_stat_activity')
        assert "client_addr=inet '10.0.0.4'" in command[-1] and "state is distinct from 'idle'" in command[-1]
        return str(next(pending)).encode()

    backend.run = observe
    if expected_error:
        with pytest.raises(RuntimeError, match=expected_error):
            backend.wait_for_api_database_work()
    else:
        backend.wait_for_api_database_work()
        assert list(pending) == []


def test_notification_requires_positive_heartbeat_and_matching_response(monkeypatch):
    from image_only_controller import DockerBackend

    backend = object.__new__(DockerBackend)
    api = {"State": {"StartedAt": "2026-11-25T00:00:00Z"}, "Id": "old-api"}
    packet = b"IP 10.0.0.4.8080 > 10.0.0.3.4141: tcp 18\nwitnessed\n"
    for witness, route, eligible in ((b"witnessed\n", b"events", False),
                                      (packet, b"unclassified", False), (packet, b"events", True)):
        replies = iter((witness, route))
        monkeypatch.setattr(backend, "run", lambda *a, values=replies, **kw: next(values))
        assert backend.confirm_event_stream([], api, "10.0.0.3", "10.0.0.4", 4141) is eligible


def test_confirmed_notification_requires_exact_socket_cookie():
    from image_only_controller import DockerBackend

    backend = object.__new__(DockerBackend)
    backend.assert_locked = lambda: None
    stream = (17, "ESTAB", "10.0.0.3:4141", "10.0.0.4:8080")
    for wildcard in ("0", "ffffffffffffffff"):
        with pytest.raises(RuntimeError, match="kernel identity"):
            backend.end_confirmed_subscription([], {wildcard: stream}, stream)


def test_publication_modes_bind_candidate_and_restore_original_runtime():
    from image_only_controller import ENV_KEYS, LABEL_KEYS, DockerBackend, publication_environment

    modes = {"BUSINESS_PROJECT_PUBLICATION_MODE": "deferred_v1",
             "BUSINESS_SCALAR_EDIT_MODE": "atomic_v1", "BUSINESS_SOURCE_FLOW_DELTAS": "1"}
    plan = {"operation": "contract-091092", "publication_environment": modes,
            "source": ["commit", "tree", "archive"], "recovery_source": ["old", "old-tree", "old-archive"]}
    assert publication_environment({"operation": "contract-091092"}) == {}
    with pytest.raises(RuntimeError, match="Invalid publication environment"):
        publication_environment({**plan, "operation": "deployment"})
    with pytest.raises(RuntimeError, match="Invalid publication environment"):
        publication_environment({**plan, "publication_environment": {**modes, "EXTRA": "1"}})

    backend = object.__new__(DockerBackend)
    backend.plan = plan
    backend.names = backend.services = ("business_api", "projection_job_executor")
    backend.candidate, backend.recovery = "new", "old"
    backend.source, backend.recovery_source = tuple(plan["source"]), tuple(plan["recovery_source"])
    backend.hook = lambda name: None
    backend.old = {name: {"Image": "old", "State": {"Running": True}, "HostConfig": {},
                          "Config": {"Env": ["BUSINESS_PROJECT_PUBLICATION_MODE=eager", "BUSINESS_SCALAR_EDIT_MODE="]}}
                   for name in backend.names}
    for reverse in (False, True):
        live = copy.deepcopy(backend.old)
        for name, override in backend.overrides(reverse).items():
            env = dict(row.split("=", 1) for row in live[name]["Config"]["Env"])
            env.update(override["environment"])
            live[name]["Image"] = override["image"]
            live[name]["Config"] = {"Env": [f"{k}={v}" for k, v in env.items()],
                                    "Labels": dict(zip(LABEL_KEYS, (env[k] for k in ENV_KEYS), strict=True))}
        backend.inspect = live.__getitem__
        backend.verify(reverse)
        for name in backend.names:
            env = live[name]["Config"]["Env"]
            saved = list(env)
            env[:] = [row for row in env if not row.startswith("BUSINESS_SOURCE_FLOW_DELTAS=")]
            if reverse:
                env.append("BUSINESS_SOURCE_FLOW_DELTAS=1")
            with pytest.raises(RuntimeError, match="Runtime configuration changed"):
                backend.verify(reverse)
            env[:] = saved


class Fake:
    def __init__(self, fail=None, recovery_fail=False):
        self.fail, self.recovery_fail, self.calls = fail, recovery_fail, []

    def event(self, name):
        self.calls.append(name)
        if name == self.fail or (name == "replace-old" and self.recovery_fail):
            raise TimeoutError("Outcome uncertain")

    def preflight(self):
        self.event("preflight")

    def prepare(self):
        self.event("prepare")

    def drain(self):
        self.event("drain")

    def drained_readback(self):
        self.event("drained-readback")

    def resume_original(self):
        self.event("resume-original")

    def uncertain_readback(self):
        self.event("bounded-uncertain-readback")

    def replace(self, old):
        self.replacement_started = True
        self.event("replace-old" if old else "replace-new")

    def verify(self, old):
        self.event("verify-old" if old else "verify-new")

    def restore_gateway(self):
        # Inject once, since second invocation is the recovery action.
        self.calls.append("gateway")
        if self.fail == "gateway":
            self.fail = None
            raise TimeoutError("Outcome uncertain")

    def smoke(self, old=False):
        self.event("smoke-old" if old else "smoke")

    def recover_ingress(self):
        self.event("inspect-and-close-ingress")

    def final_readback(self, old):
        self.event("readback-old" if old else "readback")

    def record(self, status):
        self.calls.append(status)


def test_receipt_update_requires_applied_schema_and_keeps_uncertain_writes():
    from image_only_controller import SFH_RECEIPT_UPDATE

    backend = Fake()
    backend.plan = {"operation": SFH_RECEIPT_UPDATE}
    backend.verify_applied_sfh_schema = lambda: backend.event("check-applied-schema")
    transaction(backend)
    assert backend.calls.count("check-applied-schema") == 2
    assert backend.calls.index("check-applied-schema") < backend.calls.index("replace-new")
    assert "candidate_write_exposure_pending_manual_recovery_only" in str(backend.calls)

    backend.fail = "verify-new"
    backend.calls.clear()
    with pytest.raises(TimeoutError):
        transaction(backend)
    assert "bounded-uncertain-readback" in backend.calls
    assert "replace-old" not in backend.calls

    backend.contract_schema_phase = object()
    with pytest.raises(RuntimeError, match="forbids any schema phase"):
        transaction(backend)


def test_success_order():
    fake = Fake()
    transaction(fake)
    assert fake.calls == [
        "preflight",
        "prepare",
        "drain",
        "drained-readback",
        "replace-new",
        "verify-new",
        "gateway",
        "verify-new",
        "smoke",
        "readback",
        "deployed",
    ]


@pytest.mark.parametrize("stage", ["preflight", "prepare"])
def test_before_service_mutation_does_not_recreate(stage):
    fake = Fake(stage)
    with pytest.raises(TimeoutError):
        transaction(fake)
    assert "replace-old" not in fake.calls
    assert "replace-new" not in fake.calls


@pytest.mark.parametrize("stage", ["replace-new", "verify-new", "gateway", "smoke", "readback"])
def test_failure_or_uncertain_outcome_reads_back_then_rolls_back_once(stage):
    fake = Fake(stage)
    with pytest.raises(TimeoutError):
        transaction(fake)
    assert fake.calls[-1] == "rolled_back"
    assert fake.calls.count("replace-old") == 1
    assert fake.calls.index("inspect-and-close-ingress") < fake.calls.index("replace-old")
    assert "deployed" not in fake.calls
    assert fake.calls.count("replace-new") <= 1


def test_recovery_failure_is_not_success():
    fake = Fake("verify-new", recovery_fail=True)
    with pytest.raises(TimeoutError):
        transaction(fake)
    assert fake.calls[-1] == "recovery_incomplete"
    assert "rolled_back" not in fake.calls
    assert "deployed" not in fake.calls


def test_hash_binding_rejects_changed_inputs(tmp_path):
    path = tmp_path / "receipt.json"
    path.write_text("{}")
    with pytest.raises(RuntimeError):
        bound_json(path, "a" * 64)


def test_runtime_comparison_preserves_non_provenance_environment():
    original = {
        "Id": "a" * 64,
        "Config": {
            "Image": "old",
            "Hostname": "a" * 12,
            "Env": ["PASSWORD=never-output", "COSTFLOW_IMAGE_SOURCE_COMMIT=old"],
            "Labels": {"com.costflow.source.commit": "old"},
        },
        "HostConfig": {"Privileged": False},
    }
    updated = copy.deepcopy(original)
    updated["Id"] = "b" * 64
    updated["Config"].update(
        Image="new",
        Hostname="b" * 12,
        Env=["PASSWORD=never-output", "COSTFLOW_IMAGE_SOURCE_COMMIT=new"],
    )
    assert runtime(original, True) == runtime(updated, True)
    updated["HostConfig"]["Privileged"] = True
    assert runtime(original, True) != runtime(updated, True)
    updated["HostConfig"]["Privileged"] = False
    updated["Config"]["Env"][0] = "PASSWORD=drift"
    assert runtime(original, True) != runtime(updated, True)


def test_cli_missing_acceptance_has_no_production_action():
    script = Path(__file__).resolve().parents[1] / "scripts" / "image_only_controller.py"
    result = subprocess.run([sys.executable, str(script), "--apply"], capture_output=True)
    assert result.returncode != 0
    assert b"No success claimed" in result.stdout


@pytest.mark.parametrize("stage", ["drain", "drained-readback"])
def test_drain_failure_resumes_original_without_replacement(stage):
    fake = Fake(stage)
    with pytest.raises(TimeoutError):
        transaction(fake)
    assert fake.calls[-2:] == ["resume-original", "aborted_original_restored"]
    assert "replace-new" not in fake.calls and "replace-old" not in fake.calls


@pytest.mark.parametrize("stage", ["drain", "replace-new"])
def test_uncertain_daemon_mutation_never_submits_opposite_operation(stage):
    fake = Fake()
    original_event = fake.event

    def event(name):
        original_event(name)
        if name == stage:
            raise UncertainCommandOutcome("synthetic uncertainty")

    fake.event = event
    with pytest.raises(UncertainCommandOutcome):
        transaction(fake)
    assert fake.calls[-1] == "uncertain_operation_manual_readback_required"
    assert "replace-old" not in fake.calls and "resume-original" not in fake.calls


def test_known_refusal_before_first_up_resumes_original():
    fake = Fake()

    def refuse(_):
        raise RuntimeError("known pre-command drift")

    fake.replace = refuse
    with pytest.raises(RuntimeError):
        transaction(fake)
    assert fake.calls[-2:] == ["resume-original", "aborted_original_restored"]


def test_resolved_base_drift_is_rejected_before_prepare(tmp_path):
    from image_only_controller import DockerBackend, fingerprint

    backend = DockerBackend.__new__(DockerBackend)
    backend.hashes = {}
    backend.commands = {"api": ["docker", "compose"]}
    backend.plan = {"compose_sha256": {"api": fingerprint({"DB_HOST": "approved"})}}
    backend.run = lambda *_: b'{"DB_HOST":"changed-after-preflight"}'
    with pytest.raises(RuntimeError, match="effective Compose changed"):
        backend.drift()


@pytest.mark.parametrize("failure", ["interrupt", "timeout-exit-race", "cleanup-timeout"])
def test_post_launch_interruption_always_remains_uncertain(monkeypatch, failure):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    import image_only_controller as module

    backend = module.DockerBackend.__new__(module.DockerBackend)
    backend.lock_owner = SimpleNamespace(assert_owned=lambda: None)
    backend.plan = {"transaction_deadline": (datetime.now(UTC) + timedelta(minutes=10)).isoformat()}

    class Process:
        pid = 123
        calls = 0

        def communicate(self, **kwargs):
            self.calls += 1
            if self.calls == 1 and failure == "interrupt":
                raise KeyboardInterrupt()
            if self.calls == 1 or failure == "cleanup-timeout":
                raise subprocess.TimeoutExpired("synthetic", 1)
            return b"", b""

    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **kw: Process())

    def kill(*_):
        if failure == "timeout-exit-race":
            raise ProcessLookupError()

    monkeypatch.setattr(module.os, "killpg", kill, raising=False)
    with pytest.raises(UncertainCommandOutcome):
        backend.run(["docker", "compose", "up"], timeout=1)

def test_sfh_schema_free_images_require_their_reviewed_predecessor_and_artifacts():
    from image_only_controller import validate_bindings
    from single_lock_release import (
        SFH_CHOICES_CANDIDATE,
        SFH_IMAGE_ARTIFACTS,
        SFH_RECEIPT_CANDIDATE,
        SFH_RECEIPT_INCUMBENT,
        SFH_RECEIPT_UPDATE,
    )

    for previous, candidate in ((SFH_RECEIPT_INCUMBENT, SFH_RECEIPT_CANDIDATE),
                                (SFH_RECEIPT_CANDIDATE, SFH_CHOICES_CANDIDATE)):
        recovery_source, recovery_tar = SFH_IMAGE_ARTIFACTS[previous]
        source, candidate_tar = SFH_IMAGE_ARTIFACTS[candidate]
        asset = {"config_id": previous, "oci_index": "sha256:" + "a" * 64, "bytes": 123}
        plan = {"operation": SFH_RECEIPT_UPDATE, "migration_free": True, "current_image": previous,
                "candidate_image": candidate, "recovery_image": previous, "source": source,
                "recovery_source": recovery_source, "artifact_sha256": {"candidate": candidate_tar,
                "recovery": recovery_tar}, "io": {"scope":"production", "artifacts":{"recovery":asset}},
                "verified_incumbent_rollback": {"config_id":previous,"oci_index":asset["oci_index"],
                    "archive_bytes":asset["bytes"],"archive_sha256":recovery_tar}}
        validate_bindings(plan)
        if candidate == SFH_CHOICES_CANDIDATE:
            validate_bindings({**plan, "pristine_resume": {"path": "independently-bound"}})
        else:
            with pytest.raises(RuntimeError):
                validate_bindings({**plan, "pristine_resume": {}})
        for mismatch in ({"current_image":candidate}, {"recovery_source":source},
                         {"source":recovery_source}, {"migration_free":False},
                         {"artifact_sha256":{"candidate":recovery_tar,"recovery":recovery_tar}}):
            with pytest.raises(RuntimeError):
                validate_bindings({**plan, **mismatch})
