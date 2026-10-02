"""Synthetic staged-baseline contracts; no Windows binaries or update execution."""

import json
import zipfile

import pytest
from test_cloud_windows_acceptance import (  # noqa: F401 -- shared synthetic fixture
    freeze,
    write_json,
)

from costflow.services.package_content import package_content_digest
from scripts import cloud_windows_acceptance as acceptance


def descriptor(path):
    return {"name": path.name, "bytes": path.stat().st_size, "sha256": acceptance.digest(path)}


@pytest.fixture
def staged(freeze, tmp_path, monkeypatch):  # noqa: F811 -- imported pytest fixture
    path, payload, files = freeze
    target = tmp_path / "retained-target-fixture.nupkg"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("lib/app/CostFlow.exe", b"synthetic never executed middle image")
        archive.writestr("lib/app/_internal/middle.txt", b"synthetic target member")
    files["target_delta"] = tmp_path / "target-delta.nupkg"
    files["target_delta"].write_bytes(b"synthetic delta, never passed to a native command")
    monkeypatch.setattr(acceptance, "STAGED_IDENTITIES", {
        role: (file.stat().st_size, acceptance.digest(file)) for role, file in files.items()
        if role in {"baseline_setup", "baseline_full", "target_delta"}})
    monkeypatch.setattr(acceptance.release_226_canary, "BASELINE_FULL_BYTES", target.stat().st_size)
    monkeypatch.setattr(acceptance.release_226_canary, "BASELINE_FULL_SHA256", acceptance.digest(target))
    history = {"Assets": []}
    for version, kind, file in (("2.4.4", "Full", files["baseline_full"]),
                                ("2.4.5", "Full", target), ("2.4.5", "Delta", files["target_delta"])):
        row = descriptor(file)
        history["Assets"].append({"PackageId": "CostFlow", "Version": version, "Type": kind,
                                   "FileName": row["name"], "Size": row["bytes"], "SHA256": row["sha256"]})
    history["Assets"][1]["ContentDigest"] = package_content_digest(target)
    files["historical_feed"] = tmp_path / "historical-feed.json"
    write_json(files["historical_feed"], history)
    monkeypatch.setattr(acceptance, "HISTORICAL_FEED_SHA256", acceptance.digest(files["historical_feed"]))
    payload.update(schema=acceptance.STAGED_SCHEMA, baseline_version="2.4.4", installed_baseline_version="2.4.5",
                   target_source=acceptance.TARGET_SOURCE.copy(), target_image=None)
    payload["assets"] = {role: descriptor(file) for role, file in files.items()}
    write_json(path, payload)
    return path, payload, files, target


def validate(staged):
    path = staged[0]
    return acceptance.validate_staged_freeze(path, acceptance.digest(path))


def rebind(staged, role):
    path, payload, files, _ = staged
    payload["assets"][role] = descriptor(files[role])
    write_json(path, payload)


def test_staged_preparation_is_distinct_and_two_hop(staged):
    context = validate(staged)
    plan = acceptance.transition_plan(context)
    assert [(row["version"], row["delta_required"]) for row in plan] == [("2.4.5", True), ("2.4.6", False)]
    assert "passed" not in context
    assert "target_image" not in context["images"]
    assert plan[0]["feed"]["Assets"][1]["ContentDigest"] == package_content_digest(staged[3])
    assert plan[0]["feed"]["Assets"][2]["FileName"] == staged[2]["target_delta"].name
    assert len(plan[1]["feed"]["Assets"]) == 1


def test_original_validator_does_not_accept_staged_profile(staged):
    with pytest.raises(RuntimeError, match="prerequisites"):
        acceptance.validate_freeze(staged[0], acceptance.digest(staged[0]))


def test_original_profile_still_has_one_full_hop(freeze):  # noqa: F811 -- imported pytest fixture
    context = acceptance.validate_freeze(freeze[0], acceptance.digest(freeze[0]))
    assert [(hop["version"], hop["delta_required"]) for hop in acceptance.transition_plan(context)] == [("2.4.6", False)]


@pytest.mark.parametrize("field,value", [
    ("ready", False), ("ready", 1), ("baseline_version", "2.4.5"), ("installed_baseline_version", "2.4.6"),
    ("target_source", {"commit": "a" * 40, "tree": "b" * 40}),
    ("trust", "custom-in-memory-chain"), ("recovery", "true-rollback"),
    ("source", {"commit": "main", "tree": "a" * 40}), ("network", "production-feed"),
    ("uia", {"username": "", "update": "update"}), ("target_image", {"bytes": True, "sha256": "a" * 64}),
])
def test_staged_incomplete_or_unsafe_boundary_refused(staged, field, value):
    path, payload, _, _ = staged
    payload[field] = value
    write_json(path, payload)
    with pytest.raises(RuntimeError):
        validate(staged)


@pytest.mark.parametrize("role", ["baseline_setup", "baseline_full", "target_delta", "historical_feed"])
def test_known_source_identity_cannot_be_self_rebound(staged, role):
    files = staged[2]
    files[role].write_bytes(b"different synthetic bytes with newly declared sha")
    rebind(staged, role)
    with pytest.raises(RuntimeError):
        validate(staged)


@pytest.mark.parametrize("role", ["baseline_setup", "baseline_full", "target_delta", "historical_feed", "candidate_full"])
def test_missing_symlink_and_changed_bytes_never_execute(staged, role, monkeypatch):
    monkeypatch.setattr(acceptance, "command", lambda *a, **k: pytest.fail("Native execution forbidden"))
    staged[2][role].write_bytes(b"changed")
    with pytest.raises(RuntimeError):
        validate(staged)


@pytest.mark.parametrize("change", ["baseline_sha", "delta_sha", "target_sha", "target_size", "missing_base", "duplicate_delta",
                                     "missing_digest", "bad_digest", "unsafe_filename"])
def test_retained_feed_must_bind_complete_delta_lineage(staged, monkeypatch, change):
    file = staged[2]["historical_feed"]
    history = json.loads(file.read_text())
    rows = history["Assets"]
    if change == "baseline_sha":
        rows[0]["SHA256"] = "a" * 64
    elif change == "delta_sha":
        rows[2]["SHA256"] = "a" * 64
    elif change == "target_sha":
        rows[1]["SHA256"] = "a" * 64
    elif change == "target_size":
        rows[1]["Size"] += 1
    elif change == "missing_base":
        rows.pop(0)
    elif change == "duplicate_delta":
        rows.append(rows[2])
    elif change == "missing_digest":
        rows[1].pop("ContentDigest")
    elif change == "bad_digest":
        rows[1]["ContentDigest"]["file_count"] = False
    else:
        rows[1]["FileName"] = "../escape.nupkg"
    write_json(file, history)
    rebind(staged, "historical_feed")
    # Model an independently retained malformed feed, not a way for production
    # manifests to replace the shipped known historical hash.
    monkeypatch.setattr(acceptance, "HISTORICAL_FEED_SHA256", acceptance.digest(file))
    with pytest.raises(RuntimeError):
        validate(staged)


def test_recompressed_zip_accepts_only_anchored_members_and_reports_no_original_zip(staged, tmp_path):
    context = validate(staged)
    recompressed = tmp_path / "recompressed.nupkg"
    with zipfile.ZipFile(staged[3]) as source, zipfile.ZipFile(recompressed, "w", compression=zipfile.ZIP_DEFLATED) as dest:
        for name in reversed(source.namelist()):
            dest.writestr(name, source.read(name))
    assert acceptance.digest(recompressed) != acceptance.digest(staged[3])
    image = acceptance.verify_reconstructed_target(context, recompressed)
    assert image["sha256"] != acceptance.digest(recompressed)
    assert image == acceptance.release_226_canary._package_executable({"path": str(staged[3]), "sha256": acceptance.digest(staged[3])})


@pytest.mark.parametrize("change", ["exe", "other_member", "added_member", "missing_member", "unsafe_path", "case_collision"])
def test_patch_success_cannot_authorize_wrong_target_members(staged, tmp_path, change):
    context = validate(staged)
    wrong = tmp_path / "wrong.nupkg"
    with zipfile.ZipFile(staged[3]) as source, zipfile.ZipFile(wrong, "w") as dest:
        for name in source.namelist():
            if change == "missing_member" and name.endswith("middle.txt"):
                continue
            data = source.read(name)
            if (change == "exe" and name.endswith("CostFlow.exe")) or (change == "other_member" and name.endswith("middle.txt")):
                data = b"changed unbound bytes"
            dest.writestr(name, data)
        if change == "added_member":
            dest.writestr("lib/app/added.txt", b"unbound")
        elif change == "unsafe_path":
            dest.writestr("lib/app/../escape.txt", b"unsafe")
        elif change == "case_collision":
            dest.writestr("lib/app/COSTFLOW.EXE", b"ambiguous")
    with pytest.raises((RuntimeError, ValueError)):
        acceptance.verify_reconstructed_target(context, wrong)


def test_target_image_descriptor_must_match_anchored_executable(staged):
    path, payload, _, target = staged
    payload["target_image"] = {"bytes": 42, "sha256": "a" * 64}
    write_json(path, payload)
    context = validate(staged)
    with pytest.raises(RuntimeError, match="executable"):
        acceptance.verify_reconstructed_target(context, target)


def test_signed_candidate_cannot_be_rebound_to_historical_release(staged):
    path, payload, files, _ = staged
    signed = json.loads(files["signed_build"].read_text())
    signed["binding"]["commit"] = "095e488d85ac9c5540d8383992054922af42d2c0"
    write_json(files["signed_build"], signed)
    rebind(staged, "signed_build")
    with pytest.raises(RuntimeError, match="provenance"):
        validate(staged)


def test_example_is_incomplete_and_preserves_original_gate():
    example = json.loads((acceptance.cloud_dev.ROOT / "scripts/cloud_windows_staged.example.json").read_text())
    assert example["ready"] is False
    assert example["assets"]["target_delta"]["bytes"] == 1555570
    assert example["target_image"] is None
    original = json.loads((acceptance.cloud_dev.ROOT / "scripts/cloud_windows_acceptance.example.json").read_text())
    assert original["schema"] == acceptance.SCHEMA
    assert original["assets"]["baseline_setup"]["sha256"] == "93668959de068b78ea93143ae84fec8eecd05a8b8162fd7438e892dbbbd1d200"


@pytest.fixture
def native_boundary(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import psutil

    from scripts import cloud_windows_signature

    user_root = tmp_path / "fresh-user"
    user_root.mkdir()
    monkeypatch.setattr(acceptance, "os", SimpleNamespace(name="nt", environ={
        "GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "GITHUB_RUN_ATTEMPT": "1", "APPDATA": str(user_root),
    }))
    monkeypatch.setattr(psutil, "process_iter", lambda *args: [])
    monkeypatch.setattr(acceptance.cloud_dev, "check_source", lambda **kwargs: {})
    monkeypatch.setattr(cloud_windows_signature, "inspect", lambda *args, **kwargs: {
        "native_os_trust": {"qualified": False}, "process_local": {"qualified": False}})
    return user_root


def test_staged_native_trust_failure_still_blocks_despite_custom_diagnostic(staged, native_boundary, monkeypatch, tmp_path):
    context = validate(staged)
    monkeypatch.setattr(acceptance, "signature", lambda *a: (_ for _ in ()).throw(RuntimeError("Untrusted")))
    monkeypatch.setattr(acceptance, "command", lambda *a, **kw: pytest.fail("No executable may run"))
    monkeypatch.setattr(acceptance, "profile", lambda *a, **kw: pytest.fail("No profile access"))
    result = acceptance.execute(context, str(tmp_path / "task"), acceptance.CONFIRMATION)
    assert result["failure"] == {"step": "signatures", "type": "RuntimeError"}
    assert result["original_245_setup"] == "unverified"
    assert result["original_245_full_zip"] == "unverified"
    assert result["release_qualified"] is False and result["passed"] is False
    assert not (native_boundary / "CostFlow").exists()
    assert len(result["steps"]["signature_assessment"]) == 5


@pytest.mark.parametrize("failure", ["wrong_members", "patch_error", "target_native_trust", "target_descriptor"])
def test_prepatch_blocks_all_application_and_installer_invocation(staged, native_boundary, monkeypatch, tmp_path, failure):
    import shutil

    context = validate(staged)
    commands = []
    if failure == "target_descriptor":
        context["freeze"]["target_image"] = {"bytes": 1, "sha256": "a" * 64}

    def run(*args, **kwargs):
        commands.append(args)
        assert args[1] == "patch", "No application or installer may execute before lineage and trust"
        if failure == "patch_error":
            raise RuntimeError("synthetic patch failure")
        output = args[args.index("--output") + 1]
        shutil.copyfile(staged[3] if failure != "wrong_members" else staged[2]["baseline_full"], output)
        return ""

    def trusted(file, *_args):
        if failure == "target_native_trust" and file.parent.name == "target-image":
            raise RuntimeError("Untrusted target")
        return {"status": "Valid", "signer": acceptance.SIGNER}

    monkeypatch.setattr(acceptance, "command", run)
    monkeypatch.setattr(acceptance, "signature", trusted)
    monkeypatch.setattr(acceptance, "profile", lambda *args, **kwargs: pytest.fail("No profile access"))
    result = acceptance.execute(context, str(tmp_path / "task"), acceptance.CONFIRMATION)
    assert result["passed"] is False
    assert result["failure"]["step"] == "prepatch_target_identity"
    assert len(commands) == 1
    assert not (native_boundary / "CostFlow").exists()
    assert result["cleanup"] == []


def test_staged_dry_cli_never_runs_patch(staged, monkeypatch, capsys):
    monkeypatch.setattr(acceptance.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(acceptance.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(acceptance.cloud_dev, "check_source", lambda **kwargs: {})
    monkeypatch.setattr(acceptance, "command", lambda *args, **kwargs: pytest.fail("Dry preparation cannot execute"))
    monkeypatch.setattr(acceptance.sys, "argv", ["acceptance", "--profile", "staged-244-245", "--freeze", str(staged[0]),
                                              "--freeze-sha256", acceptance.digest(staged[0])])
    assert acceptance.main() == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["prepared"] is True and receipt["executed"] is False
    assert receipt["profile"] == "staged-244-245" and receipt["native_trust"] == "unverified"


@pytest.mark.parametrize("cancel", [False, True])
def test_synthetic_native_transition_and_cancel_cleanup(staged, native_boundary, monkeypatch, tmp_path, cancel):
    """Model owned native processes and installed state; no binary is executed."""
    import shutil
    import xml.etree.ElementTree as ET
    from pathlib import Path
    from types import SimpleNamespace

    import psutil

    context = validate(staged)
    output = tmp_path / "task"
    registry = {}
    next_pid = 100
    installed_versions = []
    commands = []
    terminations = []

    class Process:
        def __init__(self, exe, parent=0):
            nonlocal next_pid
            next_pid += 1
            self.pid = next_pid
            self.image = Path(exe)
            self.parent = parent
            self.running = True
            self.args = []
            registry[self.pid] = self

        def exe(self):
            return str(self.image)

        def create_time(self):
            return float(self.pid)

        def ppid(self):
            return self.parent

        def is_running(self):
            return self.running

        def wait(self, timeout):
            if self.running:
                raise psutil.TimeoutExpired(timeout, self.pid)
            return 0

        def terminate(self):
            self.running = False
            terminations.append(self.pid)

        @property
        def info(self):
            return {"name": self.image.name, "exe": str(self.image), "ppid": self.parent, "cmdline": self.args}

    unrelated = Process(tmp_path / "unrelated.exe")

    def get_process(pid):
        item = registry[pid]
        if not item.running:
            raise psutil.NoSuchProcess(pid)
        return item

    def install_image(install, package, version):
        current = install / "current"
        current.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(package) as archive:
            (current / "CostFlow.exe").write_bytes(archive.read("lib/app/CostFlow.exe"))
        (current / "sq.version").write_text(f"<package><version>{version}</version></package>")
        installed_versions.append(version)

    def run(*args, **kwargs):
        commands.append(args)
        if args[1] == "patch":
            shutil.copyfile(staged[3], args[args.index("--output") + 1])
        elif args[1] == "--self-test":
            Path(args[2]).write_text("SELFTEST_OK\n")
        elif args[1] == "--silent":
            install = Path(args[args.index("--installto") + 1])
            install_image(install, staged[2]["baseline_full"], "2.4.4")
            shutil.copyfile(staged[2]["baseline_updater"], install / "Update.exe")
            (install / "packages").mkdir()
            shutil.copyfile(staged[2]["baseline_full"], install / "packages/CostFlow-2.4.4-full.nupkg")
        else:
            pytest.fail("Unexpected native command")
        return ""

    def native_uia(verb, pid, *arguments):
        process = get_process(pid)
        if verb == "inspect":
            return {"windows": [{"hwnd": "0x123"}]}
        if verb == "get-property":
            return {"element": {"type": "Edit" if arguments[0] == context["freeze"]["uia"]["username"] else "Button",
                                "isOffscreen": False, "width": 100, "height": 20}}
        if verb == "wait-for" and arguments[0] == context["freeze"]["uia"]["update"] and cancel:
            raise RuntimeError("Synthetic UI cancellation")
        if verb == "invoke":
            install = process.image.parent.parent
            old_version = ET.parse(install / "current/sq.version").findtext(".//version")
            package = staged[3] if old_version == "2.4.4" else staged[2]["candidate_full"]
            version = "2.4.5" if old_version == "2.4.4" else "2.4.6"
            updater = Process(install / "Update.exe", process.pid)
            updater.args = [str(updater.image), "apply", "--waitPid", str(process.pid)]
            if version == "2.4.5":
                shutil.copyfile(package, install / "packages/CostFlow-2.4.5-full.nupkg")
            install_image(install, package, version)
            Process(install / "current/CostFlow.exe", updater.pid)
            process.running = False
            log = native_boundary / "CostFlow/update.log"
            with log.open("a") as stream:
                stream.write(f"pid={pid}\nvp_spawn_apply Popen waitPid={pid}\n")
                if version == "2.4.5":
                    stream.write("vp_download DONE (verified delta→full) CostFlow-2.4.5-full.nupkg\n")
        return {}

    monkeypatch.setattr(psutil, "process_iter", lambda *args: [item for item in registry.values() if item.running])
    monkeypatch.setattr(psutil, "Process", get_process)
    monkeypatch.setattr(acceptance.subprocess, "Popen", lambda args, **kwargs: SimpleNamespace(pid=Process(args[0]).pid))
    monkeypatch.setattr(acceptance, "command", run)
    monkeypatch.setattr(acceptance, "signature", lambda *args: {"status": "Valid", "signer": acceptance.SIGNER})
    monkeypatch.setattr(acceptance, "profile", lambda *args, **kwargs: {"synthetic": True})
    monkeypatch.setattr(acceptance, "uia", native_uia)
    monkeypatch.setattr(acceptance, "native_close", lambda process: setattr(process, "running", False))
    # Keep updater visible for its observation iteration, then make it exit for cleanup.
    real_wait = Process.wait

    def wait(process, timeout):
        if process.image.name == "Update.exe":
            process.running = False
        return real_wait(process, timeout)

    monkeypatch.setattr(Process, "wait", wait)
    result = acceptance.execute(context, str(output), acceptance.CONFIRMATION)
    assert unrelated.running is True and unrelated.pid not in terminations
    if cancel:
        assert result["passed"] is False
        assert result["failure"] == {"step": "shipping_delta_244_to_245", "type": "RuntimeError"}
        assert len(terminations) == 1
        assert result["cleanup"] == [{"pid": terminations[0], "forced_after_failure": True}]
        assert installed_versions == ["2.4.4"]
    else:
        assert result["passed"] is True and result["failure"] is None
        assert installed_versions == ["2.4.4", "2.4.5", "2.4.6", "2.4.4"]
        assert all(step in result["steps"] for step in ["shipping_delta_244_to_245", "second_launch_2.4.5",
                                                       "shipping_full_245_to_candidate", "second_launch_2.4.6"])
        assert terminations == []
    assert result["original_245_setup"] == "unverified" and result["original_245_full_zip"] == "unverified"
    assert result["true_rollback"] == "unverified" and result["release_qualified"] is False
    assert json.loads((output / "evidence/receipt.json").read_text()) == result


def test_target_zip_cannot_change_between_member_binding_and_executable_read(staged, monkeypatch):
    from costflow.services import package_content

    context = validate(staged)
    target = staged[3]
    trusted_digest = context["target_content"]

    def digest_then_change(path):
        with zipfile.ZipFile(path, "a") as archive:
            archive.writestr("lib/app/unbound-after-digest.txt", b"unbound")
        return trusted_digest

    monkeypatch.setattr(package_content, "package_content_digest", digest_then_change)
    with pytest.raises(RuntimeError):
        acceptance.verify_reconstructed_target(context, target)
