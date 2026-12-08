"""Pure synthetic controller tests. No Docker, network, services or acceptance."""

import copy
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import image_only_controller as c
import single_lock_release as s
from production_capacity_fixture import with_capacity

NOW = datetime(2026, 11, 10, 12, tzinfo=UTC)
GIB = 1024**3
INFRA = "sha256:" + "a" * 64
INFRA_OLD = "sha256:" + "b" * 64


@pytest.fixture(autouse=True)
def no_external_commands(monkeypatch):
    def refuse(*args, **kwargs):
        pytest.fail("No subprocess is allowed in synthetic controller tests")

    monkeypatch.setattr(c.subprocess, "run", refuse)


def plan():
    return dict(
        candidate_image=c.CANDIDATE,
        recovery_image=c.RECOVERY,
        source=c.SOURCE,
        recovery_source=c.RECOVERY_SOURCE,
        artifact_sha256=c.ARTIFACT_SHA256,
        receipt_directory="unused",
        backup_target_sha256="1" * 64,
        transaction_deadline=(NOW + timedelta(hours=1)).isoformat(),
        configuration_sha256="2" * 64,
        required_state_sha256="4" * 64,
        protected_inventory={
            "scope": "all-installed-images-and-running-services",
            "source_report_sha256": "4" * 64,
            "review_sha256": "5" * 64,
            "current": [c.CURRENT, INFRA],
            "rollback": [c.HISTORICAL, INFRA_OLD, c.RECOVERY],
            "installed_before": [c.CURRENT, INFRA, c.HISTORICAL, INFRA_OLD],
            "service_images": {
                **dict.fromkeys(c.SERVICES, c.CURRENT),
                "database": INFRA,
                "gateway": INFRA,
            },
            "rollback_service_images": {
                **dict.fromkeys(c.SERVICES, c.RECOVERY),
                "database": INFRA_OLD,
            },
            "rollback_evidence": {
                c.HISTORICAL: "6" * 64,
                INFRA_OLD: "7" * 64,
                c.RECOVERY: "8" * 64,
            },
        },
        phase_budget={
            phase: dict(
                remaining_peak_bytes=2 * GIB
                + {
                    "before_stage": 1000,
                    "before_recovery_load": 800,
                    "before_candidate_load": 600,
                    "before_switch": 0,
                }[phase],
                max_consumed_bytes=GIB,
                new_backup_bytes=0,
                remaining_worst_case_seconds=600,
            )
            for phase in s.PHASES
        },
    )


class FakeOwner:
    def __init__(self, calls, busy=False):
        self.calls, self.busy, self.active = calls, busy, False
        self.acquired_at = NOW
        self.owner_sha256 = "8" * 64

    def __enter__(self):
        self.calls.append("acquire")
        if self.busy:
            raise BlockingIOError("Synthetic concurrent lock held")
        self.active = True
        return self

    def assert_owned(self):
        if not self.active:
            raise RuntimeError("Synthetic lock lost")

    def __exit__(self, *_):
        self.calls.append("release")
        self.active = False


class FakeIO:
    def __init__(self, backend):
        self.backend = backend
        self.installed = set(backend.plan["protected_inventory"]["installed_before"])
        self.change = lambda phase, value: None

    def event(self, name, owner):
        owner.assert_owned()
        self.backend.calls.append(name)
        if self.backend.fail == name:
            raise RuntimeError("Synthetic stage failure or uncertain outcome")

    def collect(self, phase, request_id, owner):
        self.event(phase, owner)
        p = self.backend.plan
        backup = dict(
            kind="export",
            target_sha256=p["backup_target_sha256"],
            completed_at=(NOW - timedelta(minutes=1)).isoformat(),
            reference="synthetic-only.dump",
            bytes=100,
            sha256="9" * 64,
            readback_verified=True,
            complete=True,
        )
        backups = {name: copy.deepcopy(backup) for name in ("hourly", "daily_secondary")}
        value = dict(
            phase=phase,
            request_id=request_id,
            captured_at=NOW.isoformat(),
            target_sha256=p["backup_target_sha256"],
            configuration_sha256=p["configuration_sha256"],
            required_state_sha256=p["required_state_sha256"],
            budget_sha256=s.fingerprint(p["phase_budget"]),
            root_free_bytes=22 * GIB,
            root_total_bytes=40 * GIB,
            root_usage_percent=45,
            backup_dir_bytes=100,
            installed_image_ids=sorted(self.installed),
            running_service_images=copy.deepcopy(p["protected_inventory"]["service_images"]),
            backups=backups,
            backup_coverage={
                name: dict(
                    backup_sha256=s.fingerprint(b),
                    covers_state_sha256=p["required_state_sha256"],
                    readback_verified=True,
                )
                for name, b in backups.items()
            },
        )
        value.update(
            projected_deploy_bytes=p["phase_budget"][phase]["remaining_peak_bytes"],
            projected_post_deploy_free_bytes=value["root_free_bytes"]
            - p["phase_budget"][phase]["remaining_peak_bytes"],
            images={
                "current": [c.CURRENT],
                "rollback": [c.RECOVERY],
                "candidate": [c.CANDIDATE],
                "installed": sorted(self.installed),
            },
        )
        with_capacity(value)
        cap, fs = value["capacity"], value["filesystem"]
        cap["stage"] = fs["stage"] = value["sample_stage"] = phase
        cap["allowances"]["docker_metadata_bytes"] = 0 if phase == "before_switch" else 100
        cap["sample_sha256"] = s.fingerprint(fs)
        for role, artifact in cap["artifacts"].items():
            artifact["archive_sha256"] = c.ARTIFACT_SHA256[role]
            artifact["archive_present"] = phase != "before_stage"
            artifact["image_present"] = phase == "before_switch" or (
                role == "recovery" and phase == "before_candidate_load"
            )
        self.change(phase, value)
        return value

    def stage_and_verify(self, owner):
        self.event("stage", owner)

    def load_and_verify(self, role, image, owner):
        self.event("load-" + role, owner)
        self.installed.add(image)


class FakeBackend:
    def __init__(self):
        self.plan = plan()
        self.candidate, self.recovery = c.CANDIDATE, c.RECOVERY
        self.calls, self.fail, self.lock_owner = [], None, None
        self.release_io = FakeIO(self)

    def switch_transaction(self):
        self.lock_owner.assert_owned()
        self.calls.extend(["switch", "business-readback"])

    def execute(self, busy=False):
        s.locked_release(self, lock_factory=lambda: FakeOwner(self.calls, busy), clock=lambda: NOW)


def test_same_owner_encloses_refresh_staging_serial_load_switch_readback():
    b = FakeBackend()
    b.execute()
    assert b.calls == [
        "acquire",
        "before_stage",
        "stage",
        "before_recovery_load",
        "load-recovery",
        "before_candidate_load",
        "load-candidate",
        "before_switch",
        "switch",
        "business-readback",
        "release",
    ]
    assert b.lock_owner is None


def test_concurrent_refusal_before_even_refresh():
    b = FakeBackend()
    with pytest.raises(BlockingIOError):
        b.execute(busy=True)
    assert b.calls == ["acquire"]


@pytest.mark.parametrize("phase", s.PHASES)
def test_each_refresh_failure_stops_before_next_mutation(phase):
    b = FakeBackend()
    b.fail = phase
    with pytest.raises(RuntimeError):
        b.execute()
    assert b.calls[-2:] == [phase, "release"]
    assert "switch" not in b.calls


@pytest.mark.parametrize("event", ["stage", "load-recovery", "load-candidate"])
def test_staging_load_failure_or_uncertainty_never_retries_cleans_or_switches(event):
    b = FakeBackend()
    b.fail = event
    with pytest.raises(RuntimeError):
        b.execute()
    assert b.calls[-2:] == [event, "release"]
    assert b.calls.count(event) == 1
    assert "switch" not in b.calls


@pytest.mark.parametrize(
    "case",
    [
        "prelock",
        "stale",
        "future",
        "request",
        "target",
        "configuration",
        "budget",
        "coverage",
        "state",
        "backup-hash",
        "incomplete-backup",
        "stale-backup",
        "temporary-backup",
        "missing-secondary",
        "low-before",
        "usage",
        "extra-installed",
        "omitted-installed",
        "omitted-infrastructure",
        "missing-inventory",
        "lock-owner",
        "archive-drift",
    ],
)
def test_drifting_or_unproven_evidence_refuses_before_staging(case):
    b = FakeBackend()

    def change(phase, v):
        if case in ("prelock", "stale", "future"):
            seconds = {"prelock": -1, "stale": -601, "future": 1}[case]
            v["captured_at"] = (NOW + timedelta(seconds=seconds)).isoformat()
        if case == "lock-owner":
            v["capacity"]["lock"]["owner_sha256"] = "0" * 64
        if case == "archive-drift":
            v["capacity"]["artifacts"]["candidate"]["archive_sha256"] = "0" * 64
        if case == "request":
            v["request_id"] = "cached"
        if case == "target":
            v["target_sha256"] = "0" * 64
        if case == "configuration":
            v["configuration_sha256"] = "0" * 64
        if case == "budget":
            v["budget_sha256"] = "0" * 64
        if case == "coverage":
            v["capacity"]["backup_coverage"]["hourly"]["readback_verified"] = False
        if case == "state":
            v["required_state_sha256"] = "0" * 64
        if case == "backup-hash":
            v["backups"]["hourly"]["sha256"] = "0" * 64
        if case == "incomplete-backup":
            v["backups"]["hourly"]["complete"] = False
        if case == "stale-backup":
            v["backups"]["hourly"]["completed_at"] = (NOW - timedelta(hours=3)).isoformat()
        if case == "temporary-backup":
            v["backups"]["hourly"]["reference"] += ".tmp"
        if case == "missing-secondary":
            del v["backups"]["daily_secondary"]
        if case == "low-before":
            v["root_free_bytes"] = 14 * GIB
        if case == "usage":
            v["root_usage_percent"] = 66
        if case == "extra-installed":
            v["installed_image_ids"].append("sha256:" + "f" * 64)
        if case == "omitted-installed":
            v["installed_image_ids"].remove(INFRA_OLD)
        if case == "omitted-infrastructure":
            del v["running_service_images"]["database"]

    b.release_io.change = change
    if case == "missing-inventory":
        del b.plan["protected_inventory"]
    with pytest.raises((RuntimeError, ValueError, KeyError)):
        b.execute()
    assert "stage" not in b.calls


def test_phase_budget_drift_and_actual_consumption_overrun_fail_closed():
    b = FakeBackend()
    b.plan["phase_budget"]["before_stage"]["remaining_peak_bytes"] = 11 * GIB
    with pytest.raises((RuntimeError, ValueError), match="budget|inconsistent"):
        b.execute()
    assert "stage" not in b.calls
    b = FakeBackend()

    def change(phase, value):
        if phase == "before_recovery_load":
            value["root_free_bytes"] -= 2 * GIB
            value["projected_post_deploy_free_bytes"] -= 2 * GIB
            fs = value["filesystem"]
            fs["free_bytes"] -= 2 * GIB
            fs["available_bytes"] -= 2 * GIB
            fs["used_bytes"] += 2 * GIB
            value["root_usage_percent"] = 50
            value["capacity"]["sample_sha256"] = s.fingerprint(fs)

    b.release_io.change = change
    with pytest.raises(RuntimeError, match="exceeded"):
        b.execute()
    assert "load-recovery" not in b.calls


def test_missing_adapter_is_a_hard_block_not_a_noop():
    b = FakeBackend()
    b.release_io = None
    with pytest.raises(RuntimeError, match="adapter"):
        b.execute()
    assert b.calls == []


@pytest.mark.parametrize("case", ["four-image", "extras-as-current", "unproven-rollback"])
def test_incomplete_or_manufactured_protection_is_rejected(case):
    p = plan()
    inventory = p["protected_inventory"]
    if case == "four-image":
        inventory["current"] = [c.CURRENT]
    elif case == "extras-as-current":
        inventory["current"].append(INFRA_OLD)
    else:
        del inventory["rollback_evidence"][INFRA_OLD]
    with pytest.raises(RuntimeError):
        s.validate_inventory(inventory, c.CANDIDATE, c.RECOVERY)


def test_production_backend_without_owner_refuses_before_subprocess():
    b = c.DockerBackend(plan(), "unused", "unused")
    with pytest.raises(RuntimeError, match="owner"):
        b.run(["never-executed"])


def test_current_candidate_and_cancel_bridge_bindings_are_pinned():
    assert c.SOURCE[0] == "5f0faa4db928ef81e2c94ce57e791ef8f196de02"
    assert c.CANDIDATE == "sha256:f0f860cb58d4fcb5fb14f60222008095f5310ba1bc0203b3523fb52df6bd09f6"
    assert c.RECOVERY_SOURCE[0] == "c0fdf09500e5f3901141df434a5ab18b2ccd85f5"
    assert c.RECOVERY == "sha256:611961328f949190c6f9aee6d8556077fadafdf34b5a2d54c790f8a43c3fd69d"
    assert (
        c.BRIDGE_LABELS["com.costflow.compatibility.purpose"]
        == "rollback-summary-overlay-cancel-fix"
    )
    with pytest.raises(RuntimeError):
        c.validate_bindings({**plan(), "recovery_image": c.CURRENT})


def test_flock_adapter_requests_one_nonblocking_existing_inode_and_refuses_contention(monkeypatch):
    """Kernel behavior is faked; Linux flock/process-death rehearsal is still missing."""
    calls, held = [], set()

    def flock(fd, flags):
        calls.append(("flock", flags))
        if held:
            raise BlockingIOError("Synthetic contention")
        held.add(fd)

    def close(fd):
        calls.append(("close", fd))
        held.discard(fd)

    ids = iter([10, 11])

    def open_lock(path, flags):
        calls.append(("open", path, flags))
        return next(ids)

    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(flock=flock, LOCK_EX=2, LOCK_NB=4))
    info = SimpleNamespace(st_mode=0o100600, st_dev=1, st_ino=2)
    # Only the lock adapter should see synthetic descriptors and inode metadata.
    monkeypatch.setattr(
        s,
        "os",
        SimpleNamespace(
            O_RDONLY=os.O_RDONLY,
            O_CREAT=os.O_CREAT,
            O_NOFOLLOW=131072,
            O_CLOEXEC=524288,
            open=open_lock,
            close=close,
            stat=lambda path, *, follow_symlinks: info,
            fstat=lambda fd: info,
            getpid=os.getpid,
        ),
    )
    with s.ProductionWriteLock() as owner:
        with pytest.raises(BlockingIOError):
            with s.ProductionWriteLock():
                pytest.fail("Second owner was admitted")
        owner.assert_owned()
        assert held == {10}
    assert not held
    assert [row for row in calls if row[0] == "flock"] == [("flock", 6), ("flock", 6)]
    assert all(not row[2] & s.os.O_CREAT for row in calls if row[0] == "open")


@pytest.mark.parametrize("emulate_crlf_checkout", [False, True], ids=["working-tree", "CRLF"])
def test_integrated_gate_matches_reviewed_python310_compatibility_content(emulate_crlf_checkout):
    root = Path(__file__).resolve().parents[1]
    import hashlib

    gate_bytes = (root / "scripts/production_deploy_gate.py").read_bytes()
    if emulate_crlf_checkout:
        gate_bytes = gate_bytes.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    # Source review identity tolerates checkout line endings. Runtime artifact
    # and uploaded-file checks still bind their exact, unnormalized bytes.
    reviewed_content = gate_bytes.replace(b"\r\n", b"\n")
    assert (
        hashlib.sha256(reviewed_content).hexdigest()
        == "a53a597508b09d1604fcdb80d5b93fef842b7ef8c510cdb49c81f4d315eea7b0"
    )
    assert "validate_remaining_capacity" in (root / "scripts/production_deploy_gate.py").read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize(
    "case", ["valid", "missing-approval", "missing-installed", "rollback-claim"]
)
def test_controller_retains_full_history_only_with_independent_binding(case):
    b = FakeBackend()
    item = "sha256:" + "f" * 64
    inventory = b.plan["protected_inventory"]
    approval = {
        "schema": "costflow.retained_image_approval.v1",
        "scope": "retain-only-not-rollback",
        "source_inventory_sha256": "a" * 64,
        "review_reference": "synthetic test, not production approval",
        "images": [
            {
                "image_id": item,
                "category": "historical",
                "reason": "Preserve without eligibility",
                "rollback_eligible": False,
            }
        ],
    }
    inventory.update(
        retained=[item],
        retained_approval=approval,
        retained_approval_sha256=s.fingerprint(approval),
    )
    inventory["installed_before"].append(item)
    b.release_io.installed.add(item)
    if case == "missing-approval":
        inventory.pop("retained_approval")
    if case == "missing-installed":
        inventory["installed_before"].remove(item)
    if case == "rollback-claim":
        approval["images"][0]["rollback_eligible"] = True
    if case == "valid":
        b.execute()
        assert item in b.release_io.installed
        assert item not in inventory["rollback"]
    else:
        with pytest.raises((RuntimeError, ValueError)):
            b.execute()
        assert b.calls == []
