"""Inert wiring doubles only; no authenticated receipt or native qualification."""

import copy
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import cloud_full_setup as full
from scripts import cloud_windows_acceptance as qa
from scripts import cloud_wrapper_checkpoint as wrapper
from scripts import release_signing_preflight as gate
from tests import test_cloud_windows_payload_functional as fixtures
from tests import test_cloud_wrapper_checkpoint as wrapper_fixtures

synthetic_intake = fixtures.synthetic_intake
hosted = fixtures.hosted
native_flow_simulation = fixtures.native_flow_simulation
prepared = wrapper_fixtures.prepared


def test_combined_disabled_checkpoints_bind_current_controls_without_authority():
    root = Path(__file__).resolve().parents[1]
    for relative, names in (("wrapper-checkpoint-20261009", (wrapper.MODULE, wrapper.VERIFIER)),
                            ("full-setup-import-20261009", full.CODE)):
        value = json.loads((root / "docs/signing-owner-approval" / relative / "checkpoint.disabled.json").read_bytes())
        assert value["source"] == {} and value["version"] == ""
        assert all(value[key] is False for key in ("enabled", "import_approved", "signing_allowed", "promotion_allowed"))
        assert value["code"] == {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in names}


def write_json(path, value):
    raw = json.dumps(value, sort_keys=True).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def checkpoint_inputs(tmp_path, binding):
    options = {}
    for name in ("wrapper_checkpoint", "full_setup_checkpoint"):
        path = tmp_path / (name + ".json")
        options[name] = path
        options[name + "_sha256"] = write_json(path, {"source": binding["source"]})
    completion = tmp_path / "owner-completion.json"
    options.update(full_setup_completion=completion, full_setup_completion_sha256="f" * 64)
    return options


def hosted_controller(monkeypatch, source):
    monkeypatch.setattr(qa, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(fixtures.acquisition, "sys", SimpleNamespace(platform="win32"))
    for key, value in {"GITHUB_REPOSITORY": "justintanghx/CostFlow-Signing", "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/" + fixtures.acquisition.PAYLOAD_QA_BRANCH,
        "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx",
        "GITHUB_WORKFLOW_REF": "justintanghx/CostFlow-Signing/" + fixtures.acquisition.PAYLOAD_QA_WORKFLOW_PATH
            + "@refs/heads/" + fixtures.acquisition.PAYLOAD_QA_BRANCH,
        "FROZEN_SOURCE_SHA": source["commit"], "FROZEN_SOURCE_TREE": source["tree"],
        "GITHUB_SHA": "c" * 40, "GITHUB_WORKFLOW_SHA": "c" * 40}.items():
        monkeypatch.setenv(key, value)


def select_options(current, binding, options, scope="full"):
    return qa.payload_checkpoint_options(current, binding, scope,
        options.get("wrapper_checkpoint"), options.get("wrapper_checkpoint_sha256"),
        options.get("full_setup_checkpoint"), options.get("full_setup_checkpoint_sha256"),
        options.get("full_setup_completion"), options.get("full_setup_completion_sha256"))


@pytest.mark.parametrize("change", ["absent", "partial", "hash", "source", "relative", "legacy", "scope"])
def test_current_route_requires_exact_complete_chain_before_side_effects(tmp_path, change):
    binding = {"source": {"commit": "a" * 40, "tree": "b" * 40, "release_version": "2.4.8-rc.1"}}
    options = checkpoint_inputs(tmp_path, binding)
    current = {"input": {"binding": binding}}
    scope = "full"
    if change == "absent":
        options = {}
    elif change == "partial":
        options.pop("full_setup_completion_sha256")
    elif change == "hash":
        options["wrapper_checkpoint_sha256"] = "g" * 64
    elif change == "source":
        options["full_setup_checkpoint_sha256"] = write_json(options["full_setup_checkpoint"], {"source": {}})
    elif change == "relative":
        options["wrapper_checkpoint"] = Path("relative.json")
    elif change == "legacy":
        current = None
    else:
        scope = "shipping-observation"
    with pytest.raises(RuntimeError):
        select_options(current, binding, options, scope)
    assert not (tmp_path / "owner-completion.json").exists()


@pytest.mark.parametrize("change", [None, "old_pack", "policy", "oversize", "alias", "changed_bytes"])
def test_completion_selector_reads_only_the_hash_bound_live_pack(tmp_path, change):
    binding = {"source": {"commit": "a" * 40, "tree": "b" * 40, "release_version": "2.4.8-rc.1"}}
    options = checkpoint_inputs(tmp_path, binding)
    sealed = {"invocation": "inert-new-invocation-not-an-accepted-receipt"}
    value = {"schema": "costflow.full_setup_completion.v1", "pack": sealed,
             "policy_sha256": options["full_setup_checkpoint_sha256"], "result": {}}
    if change == "old_pack":
        value["pack"] = {"invocation": "inert-old-invocation"}
    elif change == "policy":
        value["policy_sha256"] = "0" * 64
    raw = json.dumps(value, sort_keys=True).encode()
    options["full_setup_completion_sha256"] = hashlib.sha256(raw).hexdigest()
    result = select_options({"input": {}}, binding, options)
    assert not options["full_setup_completion"].exists()  # Deferred until actual pack.
    if change == "alias":
        target = tmp_path / "other.json"
        target.write_bytes(raw)
        options["full_setup_completion"].symlink_to(target)
    else:
        options["full_setup_completion"].write_bytes(b"x" * 65537 if change == "oversize" else raw)
    if change == "changed_bytes":
        options["full_setup_completion"].write_bytes(raw + b" ")
    if change:
        with pytest.raises((RuntimeError, gate.PreparationError)):
            result["full_setup_completion"](sealed)
    else:
        selected = result["full_setup_completion"](sealed)
        assert selected == {"path": str(options["full_setup_completion"]), "bytes": len(raw),
                            "sha256": options["full_setup_completion_sha256"]}


def test_live_owner_selector_is_forwarded_without_inventing_a_future_completion(tmp_path):
    binding = {"source": {"commit": "a" * 40, "tree": "b" * 40}}
    options = checkpoint_inputs(tmp_path, binding)
    calls = []
    def owned_selector(sealed):
        calls.append(sealed)
        raise RuntimeError("No native owner result in this inert fixture")
    options.update(full_setup_completion=owned_selector, full_setup_completion_sha256=None)
    result = select_options({"input": {}}, binding, options)
    assert result["full_setup_completion"] is owned_selector and calls == []
    assert not (tmp_path / "owner-completion.json").exists()


def inert_pack(context, options):
    def row(name):
        return {"path": name, "bytes": 1, "sha256": "a" * 64}
    names = ("CostFlow-win-Setup.exe", f"CostFlow-{context['version']}-full.nupkg", "releases.win.json")
    rows = [row(name) for name in names]
    seal = {"schema": "costflow.wrapper_pack_readback.v1", "invocation": "b" * 32,
            "plan_sha256": options["wrapper_checkpoint_sha256"], "stub_event_sha256": "c" * 64,
            "setup_event_sha256": "d" * 64, "signature_import_verified": True,
            "release_qualified": False, "promotion_allowed": False,
            **{key: {field: row(name)[field] for field in ("bytes", "sha256")}
               for key, name in zip(("setup", "full", "feed"), names, strict=True)}}
    outer = {"schema": "costflow.full_setup_readback.v1", "invocation": seal["invocation"],
        "plan_sha256": options["full_setup_checkpoint_sha256"], "completion_sha256": options["full_setup_completion_sha256"],
        "source": context["binding"]["source"], "version": context["version"], "signed": {"bytes": 1, "sha256": "e" * 64},
        "succeeded": True, "temporary_cleanup_complete": True, "full_setup_signature_import_verified": True,
        "readback": {"nested": {"pack_readback": copy.deepcopy(seal)}},
        **{key: False for key in ("installer_executed", "trust_store_changed", "release_qualified", "promotion_allowed")}}
    return {"packages": rows, "generated_setup_signing_qualified": False, "readback": {
        "fixture_files": [row("CostFlow_ExecutionStub.exe")], "generated_stub_sha256": "a" * 64,
        "generated_stub_signing_qualified": False}, "wrapper_import": seal, "full_setup_import": outer}


@pytest.mark.parametrize("change", [None, "no_wrapper", "no_outer", "cleanup", "old_invocation", "wrong_plan", "setup_drift"])
def test_actual_qa_entry_forwards_checkpoints_and_blocks_invalid_readback(synthetic_intake, tmp_path, monkeypatch, hosted, change):
    path, archive, baseline = synthetic_intake(current=True)
    current = fixtures.load_synthetic_current(path)
    binding, source = current["input"]["binding"], current["input"]["controller_source"]
    options = checkpoint_inputs(tmp_path, binding)
    hosted_controller(monkeypatch, source)
    monkeypatch.setattr(qa.cloud_dev, "check_source", lambda **pins: pins == source or pytest.fail("Controller drift"))
    monkeypatch.setattr(qa, "observe_functional_pe", lambda *args, **kwargs: None)
    calls, flows = [], []
    context = {}
    original = qa.prepare_payload_context
    def intake(*args, **kwargs):
        context.update(original(*args, **kwargs))
        return context
    monkeypatch.setattr(qa, "prepare_payload_context", intake)
    def pack(payload, version, output, inventory, **kwargs):
        assert payload == context["payload"] and inventory == context["inventory"]
        assert version == binding["source"]["release_version"]
        assert 0 < kwargs["deadline"] - qa.time.monotonic() <= 1170
        for key in ("wrapper_checkpoint", "wrapper_checkpoint_sha256", "full_setup_checkpoint", "full_setup_checkpoint_sha256"):
            assert kwargs[key] == options[key]
        assert callable(kwargs["full_setup_completion"])
        calls.append(True)
        result = inert_pack(context, options)
        if change == "no_wrapper":
            result.pop("wrapper_import")
            result.pop("full_setup_import")
        elif change == "no_outer":
            result.pop("full_setup_import")
        elif change == "cleanup":
            result["full_setup_import"]["temporary_cleanup_complete"] = False
        elif change == "old_invocation":
            result["full_setup_import"]["invocation"] = "0" * 32
        elif change == "wrong_plan":
            result["full_setup_import"]["plan_sha256"] = "0" * 64
        elif change == "setup_drift":
            result["wrapper_import"]["setup"]["sha256"] = "0" * 64
        return result
    monkeypatch.setattr(fixtures.packer, "pack_verified_payload", pack)
    def flow(_context, _packed, _root, _source, _started, stages, _readings, **kwargs):
        flows.append(True)
        for name in stages:
            stages[name] = "passed"
    monkeypatch.setattr(qa, "functional_native_flow", flow)
    output = tmp_path / "qa"
    result = qa.run_payload_functional(binding, archive, *baseline, str(output), source,
        qa.PAYLOAD_QA_CONFIRM, datetime.now(UTC).isoformat(), current_input=current, **options)
    assert calls == [True] and flows == ([] if change else [True])
    assert result["passed"] is (change is None)
    assert result["complete_installer_chain_qualified"] is False and result["full_setup_installer_executed"] is False
    assert result["stages"]["pack_readback"] == ("blocked" if change else "passed")
    if not change:
        manifest = json.loads((output / "reports/package-manifest.json").read_bytes())
        assert manifest["wrapper_signed"] is True and manifest["full_setup_signature_import_verified"] is True
        assert manifest["complete_installer_chain_qualified"] is False


def test_native_candidate_setup_and_stub_require_owner_signer(native_flow_simulation, monkeypatch):
    sim = native_flow_simulation
    sim.packed["wrapper_import"] = {"signature_import_verified": True}  # Inert native boundary double.
    observations = []
    monkeypatch.setattr(qa, "observe_functional_pe", lambda path, proof, signer, **kwargs:
                        observations.append((path.name, signer, kwargs)))
    sim.run()
    candidates = [row for row in observations if row[2]["bind_owner_certificate"]]
    assert {row[0] for row in candidates} == {"CostFlow-win-Setup.exe", "CostFlow_ExecutionStub.exe"}
    assert all(row[1] == qa.SIGNER and row[2]["unsigned_generated"] is False for row in candidates)
    assert any(name == "Squirrel.exe" and signer is None and kwargs["unsigned_generated"] is True
               for name, signer, kwargs in observations)


def test_current_qa_cli_forwards_all_explicit_checkpoint_bindings(synthetic_intake, tmp_path, monkeypatch, capsys):
    path, archive, baseline = synthetic_intake(current=True)
    current = fixtures.load_synthetic_current(path)
    binding = current["input"]["binding"]
    options = checkpoint_inputs(tmp_path, binding)
    monkeypatch.setattr(qa.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(qa.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(qa.cloud_dev, "check_source", lambda *args: None)
    forwarded = []
    def entry(*args, **kwargs):
        forwarded.append(kwargs)
        return {"passed": False, "complete_installer_chain_qualified": False}
    monkeypatch.setattr(qa, "run_payload_functional", entry)
    arguments = ["cloud_windows_acceptance", "--profile", "current-source", "--freeze", str(path),
        "--freeze-sha256", qa.digest(path), "--source-commit", "d" * 40, "--source-tree", "e" * 40,
        "--expected-application-commit", "a" * 40, "--expected-application-tree", "b" * 40,
        "--expected-application-version", binding["source"]["release_version"], "--apply",
        "--signed-archive", str(archive), "--baseline-setup", str(baseline[0]), "--baseline-full", str(baseline[1]),
        "--output", str(tmp_path / "qa"), "--batch-started-utc", datetime.now(UTC).isoformat()]
    for key, value in options.items():
        arguments.extend(["--" + key.replace("_", "-"), str(value)])
    monkeypatch.setattr(qa.sys, "argv", arguments)
    assert qa.main() == 1
    assert len(forwarded) == 1
    assert all(forwarded[0][key] == value for key, value in options.items())
    assert json.loads(capsys.readouterr().out)["complete_installer_chain_qualified"] is False


@pytest.mark.parametrize("change", [None, "expired", "nan", "infinite", "boolean"])
def test_wrapper_invocation_cannot_renew_shared_work_deadline(prepared, tmp_path, change):
    old = prepared["context"]
    deadline = wrapper.time.monotonic() + 45
    if change:
        deadline = {"expired": 0, "nan": float("nan"), "infinite": float("inf"), "boolean": True}[change]
    def invoke():
        return wrapper.prepare(old["plan"]["path"], old["plan"]["sha256"], prepared["payload"],
            old["version"], old["inventory"], tmp_path / "new-live-output", deadline=deadline)
    if change:
        with pytest.raises(gate.PreparationError, match="DEADLINE"):
            invoke()
    else:
        fresh = invoke()
        assert fresh["deadline"] == wrapper.invocation(fresh).deadline == deadline
    assert not (tmp_path / "new-live-output").exists()
