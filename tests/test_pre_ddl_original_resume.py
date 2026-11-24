import copy
from pathlib import Path
import sys
import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT)]
from image_only_controller import DockerBackend, UncertainCommandOutcome, transaction
from phase9_business_api_deploy import _source_contract_preparation
from release_io import FixedContractSchemaPhase
from single_lock_release import ORDINARY_WINDOW_MAY_WRITE


class Owner:
    def __init__(self):
        self.held = True
    def assert_owned(self):
        assert self.held, "Lost lock"


class Database:
    def __init__(self, preparation, condition):
        self.preparation = preparation
        self.condition = condition
    def read_ledger(self):
        if self.condition == "foreign_target":
            raise RuntimeError("Actual database target changed")
        rows = [
            dict(migration_version=r["version"], filename=r["filename"], sha256=r["ledger_sha256"])
            for r in self.preparation["baseline"]
        ]
        if self.condition == "migrated_ledger":
            rows.append(dict(migration_version="091", filename="new", sha256="0"*64))
        return rows
    def read_baseline_schema_absent(self):
        return self.condition != "partial_schema"


class Backend(DockerBackend):
    def __init__(self, path, condition):
        self.lock_owner = Owner()
        self.root = path
        self.condition = condition
        self.names = ("a", "w")
        self.gateway_name = "g"
        self.current = "incumbent"
        self.plan = {"operation": "contract-091092", "migration_free": False,
                     "contract_release_only": True, "target_kind": "isolated-local-rehearsal",
                     "io": {"scope": "isolated-rehearsal"}}
        preparation = _source_contract_preparation()
        self.contract_schema_phase = FixedContractSchemaPhase(
            preparation, Database(preparation, condition), root=ROOT, scope="isolated-rehearsal")
        self.events = []
        self.actual = {
            k: {"Id": k * 64, "Image": self.current if k != "g" else "gateway",
                "Config": {"Env": ["TEST_ONLY=1"]}, "HostConfig": {"Binds": []},
                "Mounts": [{"Type": "volume", "Name": "fixture-" + k}],
                "NetworkSettings": {"Networks": {"internal":
                    {"IPAddress": "192.0.2." + str(i), "NetworkID": "f"*64, "Aliases": [k]}}},
                "State": {"Running": True}}
            for i, k in enumerate(("a", "w", "g"), 1)
        }
        self.old = {k: copy.deepcopy(self.actual[k]) for k in self.names}
        self.gateway = copy.deepcopy(self.actual["g"])

    def preflight(self): self.assert_locked()
    def prepare(self): self.assert_locked()
    def drain(self):
        for k in ("w", "a", "g"):
            self.actual[k]["State"]["Running"] = False
    def drained_readback(self):
        if self.condition == "lost_lock":
            self.lock_owner.held = False
        elif self.condition == "foreign_gateway":
            self.actual["g"]["Config"]["Env"] = ["TEST_ONLY=2"]
        elif self.condition == "foreign_worker":
            self.actual["w"]["Id"] = "d" * 64
        elif self.condition == "foreign_mount":
            self.actual["w"]["Mounts"][0]["Name"] = "foreign"
        elif self.condition == "foreign_network":
            self.actual["a"]["NetworkSettings"]["Networks"]["internal"]["Aliases"] = ["foreign"]
        elif self.condition == "partial_window":
            (self.root / ORDINARY_WINDOW_MAY_WRITE).touch()
        elif self.condition == "db_state_ambiguous":
            self.contract_schema_phase.attempted = True
        elif self.condition == "unknown_drain":
            raise UncertainCommandOutcome("unconfirmed")
        raise ValueError("intentional drain readback failure")
    def inspect(self, name): return copy.deepcopy(self.actual[name])
    def run(self, argv):
        self.assert_locked()
        assert argv[:2] == ["docker", "start"]
        match = next(d for d in self.actual.values() if d["Id"] == argv[2])
        match["State"]["Running"] = True
        self.events.append(("start_exact", argv[2]))
    def hook(self, name): self.events.append(("hook", name))
    def record(self, status): self.events.append(("record", status))
    def uncertain_readback(self): self.events.append(("uncertain", None))


def test_known_pre_ddl_failure_resumes_only_exact_incumbents(tmp_path):
    b = Backend(tmp_path, "known")
    with pytest.raises(ValueError, match="intentional"):
        transaction(b)
    assert not b.contract_schema_phase.attempted and b.replacement_started is False
    assert b.events == [("start_exact", "w"*64), ("start_exact", "a"*64),
                        ("start_exact", "g"*64), ("hook", "internal"), ("hook", "external"),
                        ("record", "aborted_original_restored")]
    assert all(d["State"]["Running"] for d in b.actual.values())


@pytest.mark.parametrize("condition,error,status", [
    ("foreign_gateway", "Original container changed", "original_restore_incomplete"),
    ("foreign_worker", "Original container changed", "original_restore_incomplete"),
    ("foreign_mount", "Original container changed", "original_restore_incomplete"),
    ("foreign_network", "Original container changed", "original_restore_incomplete"),
    ("foreign_target", "database target changed", "contract_recovery_not_qualified_manual_readback_required"),
    ("migrated_ledger", "baseline ledger", "contract_recovery_not_qualified_manual_readback_required"),
    ("partial_schema", "Original schema", "contract_recovery_not_qualified_manual_readback_required"),
    ("partial_window", "may have written", "contract_recovery_not_qualified_manual_readback_required"),
    ("db_state_ambiguous", "not pristine", "contract_recovery_not_qualified_manual_readback_required"),
    ("lost_lock", "Lost lock", "contract_recovery_not_qualified_manual_readback_required"),
    ("unknown_drain", "unconfirmed", "uncertain_operation_manual_readback_required"),
])
def test_uncertain_or_drifted_drain_never_restarts_any_original(tmp_path, condition, error, status):
    b = Backend(tmp_path, condition)
    with pytest.raises((RuntimeError, AssertionError, ValueError), match=error):
        transaction(b)
    assert ("record", status) in b.events
    assert not any(e[0] == "start_exact" for e in b.events)
    assert not any(d["State"]["Running"] for d in b.actual.values())
