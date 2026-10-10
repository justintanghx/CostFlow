"""Live controller contracts with explicit inert native/compiler/process doubles.

Synthetic approvals, PE/CMS and cleanup codes below are test fixtures, never
native signing, authenticated CI, qualification evidence or deployable receipts.
"""
import copy
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import cloud_full_setup as full
from scripts import cloud_velopack_fixture as packer
from scripts import cloud_wrapper_checkpoint as wrapper
from scripts import cloud_wrapper_live_owner as live
from scripts import cloud_wrapper_signing as native
from scripts import release_signing_preflight as gate
from tests import test_cloud_full_setup as full_tests
from tests import test_cloud_wrapper_checkpoint as wrapper_tests
from tests import test_cloud_wrapper_signing as signing_tests
from tests.test_cloud_wrapper_checkpoint import document, put, synthetic_signature

prepared = wrapper_tests.prepared


@pytest.fixture
def owned(prepared, tmp_path, monkeypatch):
    # Reuse retained compiler/extractor fixture without pre-running its static
    # signing imports. The live sequence below invokes actual controller methods.
    with monkeypatch.context() as temporary:
        temporary.setattr(full_tests, "start_stub", lambda _: None)
        temporary.setattr(full_tests, "start_setup", lambda _: None)
        temporary.setattr(full_tests, "finish_pack", lambda _: (tmp_path / "pack/packages", None))
        assembled = full_tests.assembled.__wrapped__(prepared, tmp_path, monkeypatch)
    repository = native.ROOT
    control = tmp_path / "live-control"
    for name in {wrapper.MODULE, wrapper.VERIFIER, native.POLICY} | live.CODE:
        destination = control / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(repository / name, destination)
    monkeypatch.setattr(wrapper, "ROOT", control)
    source = {**prepared["plan"]["source"], "python": "3.13.7", "requirements_lock_sha256": "a" * 64}
    monkeypatch.setattr(wrapper_tests, "SOURCE", source)
    monkeypatch.setattr(signing_tests, "SOURCE", {k: source[k] for k in ("commit", "tree", "release_version")})
    policy = json.loads((repository / native.POLICY).read_text())
    policy.update(enabled=True, signing_allowed=True, key_handoff_approved=True,
                  source=copy.deepcopy(signing_tests.SOURCE), signer=copy.deepcopy(gate.SIGNER))
    policy["producer"] = {"commit": "3" * 40, "tree": "4" * 40,
        "ref": "refs/tags/synthetic-wrapper-test-only", "workflow_path": ".github/workflows/synthetic-wrapper.yml",
        "workflow_sha256": "5" * 64}
    owner_policy = document(control / native.POLICY, policy)
    plan = copy.deepcopy(prepared["plan"])
    plan.update(source=source, owner_policy=owner_policy,
        code={name: gate._sha256(control / name) for name in {wrapper.MODULE, wrapper.VERIFIER} | live.CODE})
    for role, stage in plan["stages"].items():
        stage.update(unsigned=None, signed=None, result=None)
        if role == "setup":
            stage["dependency"] = None
    plan_descriptor = document(prepared["plan_path"], plan)
    context = prepared["context"]
    context.update(plan_value=plan, plan={"path": plan_descriptor["path"], "sha256": plan_descriptor["sha256"]})
    full_plan = assembled["plan"]
    for name in live.CODE:
        destination = full.ROOT / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(repository / name, destination)
    full_plan.update(source=source, owner_policy=owner_policy, inner_checkpoint=plan_descriptor,
                     target={"unsigned": None, "signed": None},
                     code={name: gate._sha256(full.ROOT / name) for name in set(full.CODE) | live.CODE})
    full_descriptor = document(assembled["path"], full_plan)
    state = context["_invocation"]
    config = Path(context["output"]) / "wrapper-context.json"
    document(config, {k: v for k, v in context.items() if k not in {"plan_value", "_invocation"}})
    state.config_sha = gate._sha256(config)
    scratch = tmp_path / "runner-temp"
    scratch.mkdir()
    monkeypatch.setenv("RUNNER_TEMP", str(scratch))
    samples, selected_requests, invoked = {}, [], []
    test_native = assembled["native"]

    def select(descriptor):
        request = gate._json(wrapper.bound(descriptor), descriptor["sha256"])
        context = prepared["context"]
        state = wrapper.invocation(context)
        assert request["invocation"] == state.id and request["deadline"] == state.deadline
        assert "source" in request and request["policy_sha256"] == context["plan"]["sha256"]
        role = request["role"]
        folder = tmp_path / ("explicit-synthetic-" + role)
        folder.mkdir()
        sample = signing_tests.prepared.__wrapped__(SimpleNamespace(param=role), folder, monkeypatch)
        monkeypatch.setattr(wrapper, "verify_signature", test_native)
        manifest, approval, root = sample["manifest"], sample["approval"], sample["intake"]
        target = (prepared["stub"] if role == "stub" else prepared["temporary"] / wrapper.SETUP
                  if role == "setup" else Path(state.output) / "full-setup/unsigned" / native.target(policy, role))
        put(root / "payload" / target.name, target.read_bytes())
        put(root / "dependency", Path(descriptor["path"]).read_bytes())
        manifest.update(files=[{"path": target.name, **wrapper.identity(target)}],
                        dependency=wrapper.identity(root / "dependency"))
        approval["manifest_sha256"] = document(root / "unsigned.json", manifest)["sha256"]
        transport = Path(approval["transport"]["path"])
        wrapper_tests.archive(transport, {name: (root / name).read_bytes() for name in
            ("unsigned.json", "source.zip", "dependency", "payload/" + target.name)})
        artifact = sample["records"]["artifact.json"]
        artifact.update(wrapper.identity(transport))
        approval["metadata_sha256"]["artifact.json"] = document(root / "evidence/artifact.json", artifact)["sha256"]
        approval["transport"] = {"path": str(transport), **wrapper.identity(transport)}
        approval["verification_tools"].update(plan["verification_tools"])
        approval["signing"] = {"signtool_path": approval["verification_tools"]["signtool"]["path"],
                               "signtool_sha256": approval["verification_tools"]["signtool"]["sha256"]}
        selected = {"intake": str(root), "approval": document(folder / "approved.json", approval),
            "context": document(folder / "public-context.json", sample["context"]), "artifact": artifact}
        sample.update(selected=selected, target=target)
        samples[role] = sample
        selected_requests.append(request)
        return selected

    owner = live.PreparedNativeOwner(owner_policy, full_descriptor, select)
    owner.bind(context)
    context["_owner"] = owner

    def invoke(selected, root, approval, manifest, output, diagnostics):
        # Explicit native-owner double: verify the real retained public contract
        # and claims, write synthetic output, run retained exporter validation.
        role, name = manifest["role"], manifest["sign_targets"][0]
        sample = samples[role]
        assert not list(Path(approval["replay_root"]).iterdir())  # Preflight did not consume the native claim.
        native.verify_approval(policy, manifest, approval, selected["approval"]["sha256"],
                               root, sample["context"], claim=True)
        signed = put(output / "payload" / name, synthetic_signature((root / "payload" / name).read_bytes()))
        readback = copy.deepcopy(sample["readback"])
        readback.update(unsigned_manifest_sha256=approval["manifest_sha256"],
                        files=[{"path": name, **wrapper.identity(Path(signed["path"]))}])
        readback["signatures"][0]["sha256"] = signed["sha256"]
        readback_sha = document(output / "readback.json", readback)["sha256"]
        result = copy.deepcopy(sample["native"])
        result.update(approval_sha256=selected["approval"]["sha256"],
                      unsigned_manifest_sha256=approval["manifest_sha256"], readback_sha256=readback_sha)
        document(output / "result.json", result)
        document(output / "context.json", sample["context"])
        native.export_result(policy, manifest, approval, selected["approval"]["sha256"], root,
                             sample["context"], output, output / "wrapper-result.json")
        diagnostics["tree_cleanup_complete"] = True
        invoked.append(role)

    monkeypatch.setattr(owner, "_invoke", invoke)
    # Exporter's standalone verifier has its own bounded deadline; the live
    # controller then re-verifies with the original invocation deadline.
    def fake_verifier(path, role, policy, *, deadline, owned=False, diagnostics=None):
        wrapper.budget(deadline)
        if diagnostics is not None:
            diagnostics["tree_cleanup_complete"] = True
        assembled["calls"].append(("native", role))
        return {"verified": True, "role": role, **wrapper.identity(path)}
    monkeypatch.setattr(wrapper, "verify_signature", fake_verifier)
    test_native = fake_verifier
    assembled.update(owner=owner, samples=samples, requests=selected_requests, invoked=invoked,
                     full_descriptor=full_descriptor, owner_policy=owner_policy)
    return assembled


def phase(value, role, monkeypatch):
    prepared, context = value["prepared"], value["context"]
    target = prepared["stub"]
    if role == "setup":
        shutil.copyfile(prepared["full"], prepared["temporary"] / f"CostFlow-{context['version']}-full.nupkg")
        target = prepared["temporary"] / wrapper.SETUP
        put(target, prepared["setup_raw"])
    state = context["_invocation"]
    process = SimpleNamespace(callback_identity=lambda *_: {"pid": os.getpid()},
                              callback_target=lambda *_: target)
    with monkeypatch.context() as patch:
        patch.delitem(wrapper._INVOCATIONS, state.id)
        child = wrapper.read_context(Path(state.output) / "wrapper-context.json", state.config_sha)
    def barrier(child, actual_role, which, content):
        directory = Path(state.output) / "wrapper-events"
        wrapper.write_json(directory / (actual_role + "." + which + ".json"),
            {"invocation": state.id, "pid": os.getpid(), "role": actual_role, **content})
        state.poll(context, process)
        reply = directory / (actual_role + (".start.json" if which == "ready" else ".accepted.json"))
        return gate._json(reply, gate._sha256(reply))
    with monkeypatch.context() as patch:
        patch.setattr(wrapper, "barrier", barrier)
        wrapper.callback(child, target)


def packed(value, monkeypatch):
    phase(value, "stub", monkeypatch)
    phase(value, "setup", monkeypatch)
    packages, sealed = wrapper_tests.finish_pack(value["prepared"])
    value.update(packages=packages, sealed=sealed)
    return sealed


def test_actual_live_calls_wait_for_fresh_role_then_compile_and_cleanup(owned, monkeypatch):
    seal = packed(owned, monkeypatch)
    assert owned["invoked"] == ["stub", "setup"] and owned["owner"].completion is None
    descriptor = owned["owner"](copy.deepcopy(seal))
    assert owned["invoked"] == ["stub", "setup", "full_setup"]
    completion = gate._json(wrapper.bound(descriptor), descriptor["sha256"])
    assert completion["pack"] == seal and completion["target"]["unsigned"]
    assert owned["owner"].readback["temporary_cleanup_complete"] is True
    assert owned["owner"].readback["succeeded"] is True
    assert sum(Path(c[0]).name == "ISCC.exe" for c in owned["calls"]) == 1
    assert not (Path(os.environ["RUNNER_TEMP"]) / "costflow-prepared-signing").exists()
    assert len(owned["requests"]) == 3
    for role, sample in owned["samples"].items():
        replay = Path(sample["approval"]["replay_root"])
        assert {p.suffix for p in replay.iterdir()} == {".claim", ".export"}
        archive = Path(owned["context"]["output"]) / "owner-results" / role
        original = json.loads((archive / "native/wrapper-result.json").read_text())
        adapted = json.loads((archive / "result.json").read_text())
        assert set(original["source"]) == {"commit", "tree", "release_version"}
        assert adapted["source"] == owned["context"]["plan_value"]["source"]
        assert adapted["cleanup"] == original["cleanup"] and adapted["native_codes"] == original["native_codes"]
    with pytest.raises(gate.PreparationError, match="REPLAY"):
        owned["owner"](seal)


@pytest.mark.parametrize("change", ["request", "artifact", "source", "role", "extra_target", "old_ci"])
def test_fresh_preparation_mismatch_rejects_before_owner(owned, monkeypatch, change):
    original = owned["owner"].select
    def altered(descriptor):
        selected = original(descriptor)
        sample = owned["samples"]["stub"]
        if change == "request":
            put(sample["intake"] / "dependency", b"old invocation")
        elif change == "artifact":
            selected["artifact"] = {**selected["artifact"], "id": "999"}
        elif change == "old_ci":
            p = sample["intake"] / "evidence/ci.json"
            record = json.loads(p.read_text())
            record["workflow_sha256"] = "0" * 64
            digest = document(p, record)["sha256"]
            sample["approval"]["metadata_sha256"]["ci.json"] = digest
            selected["approval"] = document(Path(selected["approval"]["path"]), sample["approval"])
        else:
            manifest = sample["manifest"]
            if change == "source":
                manifest["source"] = {**manifest["source"], "commit": "9" * 40}
            elif change == "role":
                manifest["role"] = "full_setup"
            else:
                manifest["sign_targets"].append("other.exe")
            digest = document(sample["intake"] / "unsigned.json", manifest)["sha256"]
            sample["approval"]["manifest_sha256"] = digest
            selected["approval"] = document(Path(selected["approval"]["path"]), sample["approval"])
        return selected
    monkeypatch.setattr(owned["owner"], "select", altered)
    with pytest.raises(gate.PreparationError):
        phase(owned, "stub", monkeypatch)
    assert owned["invoked"] == [] and owned["context"]["_invocation"].cancelled
    assert not (Path(owned["context"]["output"]) / "wrapper-events/stub.json").exists()


@pytest.mark.parametrize("change", ["exit", "cleanup", "extra_output", "drift", "native_codes"])
def test_owner_failure_never_accepts_or_retries_and_preserves_claims(owned, monkeypatch, change):
    original = owned["owner"]._invoke
    def failed(*args):
        selected, root, approval, manifest, output, diagnostics = args
        if change == "exit":
            raise RuntimeError("explicit owner failure")
        original(*args)
        if change == "cleanup":
            diagnostics["tree_cleanup_complete"] = False
        elif change == "extra_output":
            put(output / "unknown.bin", b"preserved")
        elif change == "drift":
            put(owned["prepared"]["stub"], b"changed unsigned")
        else:
            p = output / "result.json"
            result = json.loads(p.read_text())
            result["native_codes"]["KeyDelete"] = "0x00000001"
            document(p, result)
    monkeypatch.setattr(owned["owner"], "_invoke", failed)
    with pytest.raises((gate.PreparationError, RuntimeError)):
        phase(owned, "stub", monkeypatch)
    state = owned["context"]["_invocation"]
    assert state.cancelled and not state.accepted and owned["owner"].completion is None
    if change != "exit":
        assert (Path(os.environ["RUNNER_TEMP"]) / "costflow-prepared-signing").exists()
        assert list(Path(owned["samples"]["stub"]["approval"]["replay_root"]).iterdir())
    with pytest.raises(gate.PreparationError):
        owned["owner"].wrapper_target("stub", owned["prepared"]["stub"])


@pytest.mark.parametrize("change", ["seal", "full_cleanup", "deadline"])
def test_full_completion_cannot_precede_real_cleanup_or_accept_old_pack(owned, monkeypatch, change):
    seal = packed(owned, monkeypatch)
    if change == "seal":
        seal["invocation"] = "prior invocation"
    elif change == "deadline":
        owned["context"]["_invocation"].deadline = 0
    else:
        def failure(*_):
            raise RuntimeError("explicit cleanup failure")
        monkeypatch.setattr(full, "cleanup", failure)
    with pytest.raises((gate.PreparationError, RuntimeError)):
        owned["owner"](seal)
    assert owned["owner"].completion is None
    assert not (Path(owned["context"]["output"]) / "owner-results/completion.json").exists()


def test_default_native_policy_rejects_before_selection(tmp_path):
    descriptor = {"path": str(native.ROOT / native.POLICY), **wrapper.identity(native.ROOT / native.POLICY)}
    def forbidden(*_):
        pytest.fail("disabled policy invoked selector")
    with pytest.raises(gate.PreparationError, match="WRAPPER_SIGNING_DISABLED"):
        live.PreparedNativeOwner(descriptor, {"path": "never read"}, forbidden)
    assert list(tmp_path.iterdir()) == []


def test_live_templates_pin_current_source_but_leave_every_admission_disabled():
    root = native.ROOT
    folder = root / "docs/signing-owner-approval/wrapper-checkpoint-20261009/live-owner-20261010"
    for name in ("wrapper", "full-setup"):
        value = json.loads((folder / (name + ".disabled.json")).read_bytes())
        assert value["source"] == {} and value["version"] == ""
        assert all(value[key] is False for key in
                   ("enabled", "import_approved", "signing_allowed", "promotion_allowed"))
        assert all(gate._sha256(root / p) == digest for p, digest in value["code"].items())
        assert value["owner_policy"]["path"] == ""
        assert value["owner_policy"]["sha256"] == gate._sha256(root / native.POLICY)
        if name == "wrapper":
            assert all(stage["unsigned"] is None and stage["signed"] is None and stage["result"] is None
                       for stage in value["stages"].values())
            assert value["stages"]["setup"]["dependency"] is None
        else:
            assert value["assembly_approved"] is False
            assert value["target"] == {"unsigned": None, "signed": None}


def test_public_packer_uses_concrete_owner_and_exactly_one_full_compile(owned, tmp_path, monkeypatch):
    prepared = owned["prepared"]
    owner = live.PreparedNativeOwner(owned["owner_policy"], owned["full_descriptor"], owned["owner"].select)
    monkeypatch.setattr(owner, "_invoke", owned["owner"]._invoke)
    monkeypatch.setattr(packer, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(packer.shutil, "which", lambda _: "inert-dotnet")
    raw_archive, raw_tool = b"inert package", b"inert vpk"
    lock_path = Path(packer.LOCK_NAME)
    lock = json.loads(lock_path.read_text())
    lock.update(package={"sha256": hashlib.sha256(raw_archive).hexdigest()})
    lock["members"]["tools/net8.0/any/vpk.dll"] = {
        "bytes": len(raw_tool), "sha256": hashlib.sha256(raw_tool).hexdigest()}
    document(lock_path, lock)
    deadline = time.monotonic() + 120
    def download(path, _lock, *, deadline):
        path.write_bytes(raw_archive)
    def extract(_archive, destination, _lock):
        put(destination / "vendor/update.exe", prepared["files"]["lib/app/Squirrel.exe"])
        put(destination / "tools/net8.0/any/vpk.dll", raw_tool)
        return destination / "tools/net8.0/any/vpk.dll"
    pack_calls = []
    def command(args, cwd, *_args, **kwargs):
        if args[-1] == "--list-runtimes":
            return "Microsoft.NETCore.App 8.0.1"
        pack_calls.append(args)
        original = prepared["temporary"]
        temporary = cwd / "vpk-temp/temp.1"
        shutil.copytree(original, temporary)
        prepared.update(context=kwargs["wrapper_context"], temporary=temporary,
                        stub=temporary / "PreprocessPackDirWin" / wrapper.STUB)
        owned.update(context=prepared["context"], owner=owner)
        packed(owned, monkeypatch)
        return "inert tool exit; actual checkpoint/owner controllers executed"
    monkeypatch.setattr(packer, "download_tool", download)
    monkeypatch.setattr(packer, "extract_locked_tool", extract)
    monkeypatch.setattr(packer, "command", command)
    output = Path(os.environ["RUNNER_TEMP"]) / "fresh-pack"
    reply = packer.pack_verified_payload(prepared["payload"], prepared["context"]["version"], output,
        gate.inventory_rows(prepared["payload"]), deadline=deadline,
        wrapper_checkpoint=prepared["plan_path"], wrapper_checkpoint_sha256=gate._sha256(prepared["plan_path"]),
        full_setup_checkpoint=owned["path"], full_setup_checkpoint_sha256=gate._sha256(owned["path"]),
        full_setup_completion=owner)
    assert len(pack_calls) == 1 and owned["invoked"] == ["stub", "setup", "full_setup"]
    assert sum(Path(c[0]).name == "ISCC.exe" for c in owned["calls"]) == 1
    assert reply["full_setup_import"] == owner.readback and owner.completion
    assert reply["full_setup_import"]["temporary_cleanup_complete"] is True
    assert reply["signing_performed"] is True and reply["private_key_used"] is True
    assert reply["release_qualified"] is False


@pytest.mark.parametrize("correct", [True, False])
def test_real_ps7_public_barrier_invokes_same_process_dummy_owner(tmp_path, correct):
    pwsh = shutil.which("pwsh")
    if pwsh is None:
        pytest.fail("PS7 required for public launch barrier validation")
    barrier = tmp_path / "Invoke-LivePreparedOwner.ps1"
    shutil.copyfile(native.ROOT / live.BOOTSTRAP, barrier)
    # No real owner, signing module, keys or credentials in this fixture folder.
    owner = tmp_path / "Invoke-PreparedSigning.ps1"
    owner.write_text("param([switch]$WrapperMode,[string]$Version,[string]$Approval,"
        "[string]$ApprovalSha256,[string]$PolicySha256,[string]$InputRoot,[string]$OutputRoot,"
        "[string]$Confirmation)\n"
        "@{pid=$PID;wrapper=$WrapperMode.IsPresent;version=$Version;approval=$Approval;"
        "input=$InputRoot;output=$OutputRoot;confirmation=$Confirmation}|ConvertTo-Json -Compress\n"
        "exit 0\n")
    token = "1" * 32
    command = [pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(barrier),
        "-StartToken", token, "-Version", "0.0.2", "-Approval", "public-approval",
        "-ApprovalSha256", "a" * 64, "-PolicySha256", "b" * 64,
        "-InputRoot", "public-intake", "-OutputRoot", "literal-output"]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    stdout, _ = process.communicate(((token if correct else "2" * 32) + "\n").encode(), timeout=20)
    if correct:
        assert process.returncode == 0
        reply = json.loads(stdout)
        assert reply["pid"] == process.pid and reply["wrapper"] is True
        assert reply["version"] == "0.0.2" and reply["input"] == "public-intake"
        assert reply["output"] == "literal-output" and reply["approval"] == "public-approval"
        assert reply["confirmation"] == "SIGN ONLY THE APPROVED CURRENT COSTFLOW ARTIFACT"
    else:
        assert process.returncode != 0 and not stdout


@pytest.mark.parametrize("failure", [None, "assign", "timeout", "cleanup"])
def test_owner_process_keeps_native_family_in_retained_job(owned, monkeypatch, failure):
    observed = []
    class Incoming:
        def write(self, data):
            assert observed[-1] == "assigned"
            observed.append(("start", data))
        def close(self):
            observed.append("stdin_closed")
    class Process:
        stdin = Incoming()
        returncode = 0
        def poll(self):
            return None if failure == "timeout" else 0
        def kill(self):
            observed.append("killed")
        def wait(self, timeout):
            observed.append("waited")
    process = Process()
    class Job:
        def assign(self, child):
            assert child is process
            if failure == "assign":
                raise RuntimeError("explicit assignment failure")
            observed.append("assigned")
        def close(self):
            observed.append("job_closed")
            if failure == "cleanup":
                raise RuntimeError("explicit Job cleanup failure")
    monkeypatch.setattr(wrapper, "WindowsJob", Job)
    monkeypatch.setattr(live.subprocess, "Popen", lambda *_a, **_k: process)
    if failure == "timeout":
        calls = 0
        original = wrapper.budget
        def exhausted(deadline, cap=90):
            nonlocal calls
            calls += 1
            if calls > 1:
                raise gate.PreparationError("explicit deadline", "WRAPPER_DEADLINE")
            return original(deadline, cap)
        monkeypatch.setattr(wrapper, "budget", exhausted)
    diagnostics = {}
    if failure:
        with pytest.raises((RuntimeError, gate.PreparationError)):
            owned["owner"]._process(["inert PS barrier"], owned["context"]["invocation"], diagnostics)
    else:
        owned["owner"]._process(["inert PS barrier"], owned["context"]["invocation"], diagnostics)
    assert "job_closed" in observed and "waited" in observed
    assert diagnostics["tree_cleanup_complete"] is (failure != "cleanup")
    if failure == "assign":
        assert not any(isinstance(row, tuple) for row in observed)
