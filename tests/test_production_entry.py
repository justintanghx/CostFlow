"""Pure synthetic entry wiring checks. Never a real acceptance or service run."""

import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import image_only_controller as c


@pytest.fixture(autouse=True)
def no_commands(monkeypatch):
    def refuse(*_args, **_kwargs):
        pytest.fail("No external command is permitted by these pure tests")

    monkeypatch.setattr(c.subprocess, "run", refuse)
    monkeypatch.setattr(c.subprocess, "Popen", refuse)


@pytest.fixture
def inputs(tmp_path):
    files = []

    def ref(name, value=None):
        path = tmp_path / name
        raw = (
            ("TEST ONLY, NOT ACCEPTED: " + name).encode()
            if value is None
            else json.dumps(value, sort_keys=True).encode()
        )
        path.write_bytes(raw)
        item = {"path": str(path), "sha256": c.digest(raw)}
        files.append(item)
        return item

    source, review, rollback = [ref(name) for name in ("source", "role-review", "rollback")]
    inventory = {
        "scope": "all-installed-images-and-running-services",
        "source_report_sha256": source["sha256"],
        "review_sha256": review["sha256"],
        "current": [c.CURRENT],
        "rollback": [c.RECOVERY],
        "installed_before": [c.CURRENT],
        "service_images": dict.fromkeys(c.NAMES, c.CURRENT),
        "rollback_service_images": dict.fromkeys(c.NAMES, c.RECOVERY),
        "rollback_evidence": {c.RECOVERY: rollback["sha256"]},
    }
    plan = {
        "operation": "deployment",
        "migration_free": True,
        "candidate_image": c.CANDIDATE,
        "recovery_image": c.RECOVERY,
        "source": c.SOURCE,
        "recovery_source": c.RECOVERY_SOURCE,
        "artifact_sha256": c.ARTIFACT_SHA256,
        "receipt_directory": str(tmp_path / "never-created"),
        "protected_inventory": inventory,
        "io": {
            "scope": "production",
            "engine_mode": "classic",
            "managed_names": list(c.NAMES),
            "managed_services": list(c.SERVICES),
            "gateway_name": c.GATEWAY,
            "artifacts": {
                role: {"descriptor": ref(role + "-descriptor")}
                for role in ("recovery", "candidate")
            },
            "evidence": {
                name: ref(name)
                for name in (
                    "scope_review",
                    "completion",
                    "target",
                    "configuration",
                    "budget_assumptions",
                    "secondary_backup",
                )
            },
        },
        "probes": {name: ref(name + "-probe") for name in ("internal", "external", "drained")},
    }
    modules = {
        name: c.digest((Path(c.__file__).parent / name).read_bytes())
        for name in c.OPERATIONAL_MODULES
    }
    # This in-memory synthetic object exists only to exercise rejection paths.
    # It is neither persisted as approval nor used with an actual release plan.
    evidence = {
        "kind": "independently-reviewed-real-rehearsal",
        "plan_sha256": "a" * 64,
        "candidate_image": c.CANDIDATE,
        "recovery_image": c.RECOVERY,
        "recovery_source": c.RECOVERY_SOURCE,
        "result": "passed",
        "controller_sha256": modules["image_only_controller.py"],
        "operational_modules": modules,
        "evidence_files": files,
    }
    return SimpleNamespace(plan=plan, evidence=evidence, ref=ref)


def validate(inputs):
    c.validate_entry_inputs(inputs.plan, inputs.evidence, "a" * 64)


def test_complete_synthetic_binding_validates_without_constructing_adapter(inputs, monkeypatch):
    monkeypatch.setattr(
        c, "LocalReleaseIO", lambda *_: pytest.fail("Construction is not validation")
    )
    validate(inputs)


def test_factory_binds_concrete_adapter_and_live_gate_without_cached_fallback(inputs, monkeypatch):
    class FakeIO:
        def __init__(self, plan):
            self.plan, self.backend = plan, None

        def bind(self, backend):
            self.backend = backend

        def current_gate(self, owner):
            assert owner is token
            return {"operation": "deployment", "test_only": True}

    monkeypatch.setattr(c, "LocalReleaseIO", FakeIO)
    monkeypatch.setattr(
        c, "load_production_deploy_gate", lambda *_a, **_k: pytest.fail("No cached gate fallback")
    )
    backend = c.build_production_backend(inputs.plan)
    assert isinstance(backend, c.DockerBackend)
    assert backend.release_io.plan is inputs.plan
    assert backend.release_io.backend is backend
    assert backend.gate_path is backend.gate_sha is None
    token = SimpleNamespace(assert_owned=lambda: None)
    backend.lock_owner = token
    assert backend.gate() == {"operation": "deployment", "test_only": True}
    assert not Path(inputs.plan["receipt_directory"]).exists()


@pytest.mark.parametrize("name", c.OPERATIONAL_MODULES)
def test_every_operational_module_requires_exact_bytes(inputs, name):
    inputs.evidence["operational_modules"][name] = "0" * 64
    with pytest.raises(RuntimeError, match="Operational module drift"):
        validate(inputs)


@pytest.mark.parametrize("mode", ["missing", "extra", "controller-alias"])
def test_module_set_and_controller_binding_cannot_be_partial(inputs, mode):
    if mode == "missing":
        inputs.evidence["operational_modules"].pop("release_io.py")
    elif mode == "extra":
        inputs.evidence["operational_modules"]["unreviewed.py"] = "0" * 64
    else:
        inputs.evidence["controller_sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="module files|Controller review"):
        validate(inputs)


@pytest.mark.parametrize("field,value", [("operation", "cleanup"), ("migration_free", False)])
def test_wrong_operation_or_migration_refuses(inputs, field, value):
    inputs.plan[field] = value
    with pytest.raises(RuntimeError, match="deployment operation"):
        validate(inputs)


@pytest.mark.parametrize(
    "field,value",
    [
        ("scope", "isolated-rehearsal"),
        ("engine_mode", "oci"),
        ("managed_names", ["test-api", "test-worker"]),
        ("lock_path", "/tmp/other-lock"),
    ],
)
def test_rehearsal_or_different_target_cannot_enter_production(inputs, field, value):
    inputs.plan["io"][field] = value
    with pytest.raises(RuntimeError, match="target/engine/lock"):
        validate(inputs)


def test_uploaded_source_copy_is_not_free_staging(inputs):
    inputs.plan["io"]["artifacts"]["candidate"]["source_path"] = "/tmp/already-uploaded.tar"
    with pytest.raises(RuntimeError, match="input pipe"):
        validate(inputs)


def test_managed_roles_cannot_hide_behind_live_gate_early_return(inputs):
    inventory = inputs.plan["protected_inventory"]
    inventory["service_images"] = dict.fromkeys(c.SERVICES, c.CURRENT)
    with pytest.raises(RuntimeError, match="Managed production"):
        validate(inputs)


@pytest.mark.parametrize("field", ["source_report_sha256", "review_sha256", "rollback_evidence"])
def test_role_source_hash_syntax_without_verified_file_is_not_evidence(inputs, field):
    inventory = inputs.plan["protected_inventory"]
    inventory[field] = {c.RECOVERY: "0" * 64} if field == "rollback_evidence" else "0" * 64
    with pytest.raises(RuntimeError, match="verified review file"):
        validate(inputs)


def test_changed_evidence_bytes_refuse(inputs):
    Path(inputs.evidence["evidence_files"][0]["path"]).write_bytes(b"same claim, different bytes")
    with pytest.raises(RuntimeError, match="artifact drift"):
        validate(inputs)


def test_plan_reference_outside_reviewed_files_refuses(inputs):
    inputs.plan["io"]["evidence"]["secondary_backup"] = {"path": "unreviewed", "sha256": "0" * 64}
    with pytest.raises(RuntimeError, match="outside"):
        validate(inputs)


@pytest.mark.parametrize(
    "field,value",
    [("result", "pending"), ("plan_sha256", "0" * 64), ("kind", "isolated-rehearsal")],
)
def test_pending_or_unrelated_or_raw_fixture_result_is_not_review(inputs, field, value):
    inputs.evidence[field] = value
    with pytest.raises(RuntimeError, match="acceptance missing"):
        validate(inputs)


def test_retained_approval_requires_actual_file_and_same_embedded_content(inputs):
    inventory = inputs.plan["protected_inventory"]
    retained = "sha256:" + "d" * 64
    approval = {
        "schema": "costflow.retained_image_approval.v1",
        "scope": "retain-only-not-rollback",
        "source_inventory_sha256": inventory["source_report_sha256"],
        "review_reference": "TEST ONLY",
        "images": [
            {
                "image_id": retained,
                "category": "historical",
                "reason": "TEST ONLY",
                "rollback_eligible": False,
            }
        ],
    }
    reference = inputs.ref("retained", approval)
    inventory.update(
        retained=[retained],
        retained_approval=approval,
        retained_approval_sha256=c.fingerprint(approval),
    )
    inventory["installed_before"].append(retained)
    inputs.plan.update(
        retained_approval_path=reference["path"], retained_approval_file_sha256=reference["sha256"]
    )
    validate(inputs)
    changed = copy.deepcopy(approval)
    changed["images"][0]["reason"] = "Different review"
    inventory.update(retained_approval=changed, retained_approval_sha256=c.fingerprint(changed))
    with pytest.raises(RuntimeError, match="Embedded retained"):
        validate(inputs)


def setup_cli(inputs, monkeypatch, *, apply):
    argv = [
        "controller",
        "--plan",
        "synthetic-plan",
        "--plan-sha256",
        "a" * 64,
        "--rehearsal",
        "synthetic-review",
        "--rehearsal-sha256",
        "b" * 64,
    ]
    if apply:
        argv.append("--apply")
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(
        c,
        "bound_json",
        lambda path, _hash: inputs.plan if path == "synthetic-plan" else inputs.evidence,
    )
    calls = []
    backend = object()

    def build(plan):
        assert plan is inputs.plan
        calls.append("build-with-reviewed-plan")
        return backend

    def locked(value):
        assert value is backend
        calls.append("same-backend-to-single-lock-owner")

    monkeypatch.setattr(c, "build_production_backend", build)
    monkeypatch.setattr(c, "locked_release", locked)
    return calls


def test_valid_explicit_apply_uses_same_factory_and_lock(inputs, monkeypatch):
    calls = setup_cli(inputs, monkeypatch, apply=True)
    c.main()
    assert calls == ["build-with-reviewed-plan", "same-backend-to-single-lock-owner"]


def test_valid_without_apply_remains_input_only(inputs, monkeypatch):
    calls = setup_cli(inputs, monkeypatch, apply=False)
    c.main()
    assert calls == []


@pytest.mark.parametrize(
    "failure", ["pending-review", "module-drift", "wrong-operation", "missing-source"]
)
def test_invalid_inputs_refuse_before_adapter_or_lock(inputs, monkeypatch, failure):
    calls = setup_cli(inputs, monkeypatch, apply=True)
    if failure == "pending-review":
        inputs.evidence["result"] = "pending"
    elif failure == "module-drift":
        inputs.evidence["operational_modules"]["release_io.py"] = "0" * 64
    elif failure == "wrong-operation":
        inputs.plan["operation"] = "cleanup"
    else:
        inputs.plan["protected_inventory"]["source_report_sha256"] = "0" * 64
    with pytest.raises(RuntimeError):
        c.main()
    assert calls == []


def test_exact_2426_application_and_bridge_bindings():
    assert c.SOURCE == (
        "36f55ef607eb120d8b7337203f5581efa480f212",
        "261a42fe5cce3d27679cd60ba6aa86eaa31de266",
        "13c4bcdaf5854f31128a7a6eef566bf1dd0186967bf495c707c95e6746c0c6af",
    )
    assert c.CANDIDATE == (
        "sha256:c1d55f1818e3c65d2ea4ae2462b1b34845199006f655dce573a77eded70ffc06"
    )
    assert c.ARTIFACT_SHA256["candidate"] == (
        "4b7f292a573b81d005f185870602cc3040bc9ed8a5423f82ede7d90dca089e93"
    )
    assert c.RECOVERY_SOURCE[0] == "c0fdf09500e5f3901141df434a5ab18b2ccd85f5"
    assert c.RECOVERY == (
        "sha256:611961328f949190c6f9aee6d8556077fadafdf34b5a2d54c790f8a43c3fd69d"
    )
    assert c.ARTIFACT_SHA256["recovery"] == (
        "f97d81208c33e6984b22604cc30a0d8a4a0c5b281cbb72adf979af981b16f6d0"
    )


@pytest.mark.parametrize("field", ["candidate_image", "source", "artifact_sha256"])
def test_previous_application_bindings_refuse(inputs, field):
    plan = inputs.plan
    old = {
        "candidate_image": (
            "sha256:f0f860cb58d4fcb5fb14f60222008095f5310ba1bc0203b3523fb52df6bd09f6"
        ),
        "source": (
            "5f0faa4db928ef81e2c94ce57e791ef8f196de02",
            "5178b5ecfcace3c1991a6d5bb4b0f551822f3fff",
            "9e412c4a4d6f6b38f3fad6e3e405c019f442b2bf34af9e5050573c41145d5a10",
        ),
        "artifact_sha256": {
            **c.ARTIFACT_SHA256,
            "candidate": "13993241e72944560fb1f54f3c4e476fd3e6efd7d38382240345557899b435ee",
        },
    }
    plan[field] = old[field]
    with pytest.raises(RuntimeError):
        c.validate_bindings(plan)
