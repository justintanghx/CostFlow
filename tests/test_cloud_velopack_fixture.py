"""Synthetic offline contracts only; no Windows/tool/key/installer execution."""
import hashlib
import json
import struct
import zipfile
from pathlib import Path

import pytest
import yaml

from scripts import cloud_velopack_fixture as fixture
from scripts import release_signing_preflight as signing

ROOT = Path(__file__).resolve().parents[1]


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def authorization(tmp_path):
    approval = json.loads((ROOT / "scripts/cloud_velopack_fixture_approval.json").read_text())
    approval.update(enabled=True, implementation={"commit": "1" * 40, "tree": "2" * 40},
                    zero_spend={"approved": True, "evidence_sha256": "3" * 64})
    for name in fixture.FILES:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"SYNTHETIC PUBLIC SOURCE " + name.encode())
        approval["files"][name] = digest(path.read_bytes())
    context = {"repository": signing.REPOSITORY, "event": "push", "actor": "justintanghx",
        "triggering_actor": "justintanghx", "attempt": 1, "job": "velopack_fixture",
        "ref": fixture.ACTIVATION["ref"], "workflow_sha": "4" * 40, "activation_sha": "4" * 40,
        "push": {"created": True, "deleted": False, "forced": False, "before": "0" * 40, "after": "4" * 40},
        "hosted": "github-hosted", "os": "Windows", "implementation": approval["implementation"]}
    return approval, context, tmp_path


def test_one_bounded_fixture_approval_is_not_cost_authentication_or_product_signing(authorization):
    reply = fixture.verify_approval(*authorization)
    assert reply["approval_consistent"] is True
    assert reply["external_spend_evidence_authenticated"] is False
    assert all(reply[key] is False for key in fixture.PUBLIC_FLAGS)


def test_host_context_binds_identity_from_actual_clean_source_return_shape(authorization, tmp_path):
    approval, expected, root = authorization
    event = tmp_path / "event.json"
    event.write_text(json.dumps(expected["push"]))
    names = {"repository": "GITHUB_REPOSITORY", "event": "GITHUB_EVENT_NAME", "actor": "GITHUB_ACTOR",
             "triggering_actor": "GITHUB_TRIGGERING_ACTOR", "job": "GITHUB_JOB", "ref": "GITHUB_REF",
             "workflow_sha": "GITHUB_WORKFLOW_SHA", "hosted": "RUNNER_ENVIRONMENT", "os": "RUNNER_OS"}
    env = {name: expected[key] for key, name in names.items()}
    env.update(GITHUB_EVENT_PATH=str(event), GITHUB_RUN_ATTEMPT="1", GITHUB_SHA=expected["activation_sha"])
    source = {**approval["implementation"], "run_attempt": 1, "clean": True, "release_qualified": False}
    actual = fixture.host_context(env, source)
    assert actual == expected
    assert fixture.verify_approval(approval, actual, root)["approval_consistent"] is True


@pytest.mark.parametrize("change", ["disabled", "enabled_integer", "repeat", "minutes", "spend", "file",
    "created", "force", "before", "after", "attempt", "actor", "branch", "os", "workflow_sha"])
def test_native_fixture_rejects_scope_replay_cost_and_source_drift(authorization, change):
    approval, context, root = authorization
    if change == "disabled":
        approval["enabled"] = False
    elif change == "enabled_integer":
        approval["enabled"] = 1
    elif change == "repeat":
        approval["activation"]["max_runs"] = 2
    elif change == "minutes":
        approval["limits"]["max_minutes"] = 11
    elif change == "spend":
        approval["zero_spend"]["approved"] = False
    elif change == "file":
        approval["files"][next(iter(approval["files"]))] = "0" * 64
    elif change in {"created", "force", "before", "after"}:
        key = "forced" if change == "force" else change
        context["push"][key] = {"created": False, "forced": True, "before": "1" * 40, "after": "5" * 40}[key]
    else:
        key = "ref" if change == "branch" else change
        context[key] = {"attempt": 2, "actor": "someone", "ref": "refs/heads/main", "os": "Linux", "workflow_sha": "5" * 40}[key]
    with pytest.raises(signing.PreparationError):
        fixture.verify_approval(approval, context, root)


@pytest.fixture
def packaged_fixture(tmp_path):
    payload = tmp_path / "payload"
    (payload / "_internal").mkdir(parents=True)
    source_files = {"Fixture.exe": b"synthetic main; never launched", "_internal/data.bin": b"synthetic dependency",
                    "_internal/_baked_version.txt": b"0.0.2"}
    for name, raw in source_files.items():
        (payload / name).write_bytes(raw)
    nuspec = b"<package><metadata><id>CostFlowPackagingFixture</id><version>0.0.2</version></metadata></package>"
    generated = {"Squirrel.exe": b"synthetic locked updater", "Fixture_ExecutionStub.exe": b"synthetic generated stub",
                 "sq.version": nuspec}
    full_files = {"lib/app/" + name: raw for name, raw in {**source_files, **generated}.items()}
    full_files.update({"CostFlowPackagingFixture.nuspec": nuspec, "[Content_Types].xml": b"<Types/>", "_rels/.rels": b"<Relationships/>"})
    full, portable, setup = tmp_path / "full.nupkg", tmp_path / "portable.zip", tmp_path / "setup.exe"
    with zipfile.ZipFile(full, "w") as archive:
        for name, raw in full_files.items():
            archive.writestr(name, raw)
    portable_files = {"current/" + name: raw for name, raw in {**source_files, "sq.version": nuspec}.items()}
    portable_files.update({".portable": b"", "Update.exe": generated["Squirrel.exe"], "Fixture.exe": generated["Fixture_ExecutionStub.exe"]})
    with zipfile.ZipFile(portable, "w") as archive:
        for name, raw in portable_files.items():
            archive.writestr(name, raw)
    prefix = b"MZ" + b"SYNTHETIC HEADER".ljust(62, b"\0")
    header = struct.pack("<qq", 128, full.stat().st_size) + signing.VELOPACK_BUNDLE_MARKER
    setup.write_bytes(prefix + header + b"\0" * 16 + full.read_bytes() + b"synthetic signature trailer")
    return payload, full, portable, setup, generated, portable_files


def test_actual_vpk_portable_map_binds_all_generated_and_input_members(packaged_fixture):
    payload, full, portable, setup, generated, _ = packaged_fixture
    reply = fixture.validate_fixture_assets(payload, full, portable, setup, "0.0.2", digest(generated["Squirrel.exe"]))
    assert reply["portable"]["layout"] == "velopack_portable"
    assert reply["full"]["packaged_tree_matches"] is True
    assert reply["setup"]["embedded_package_matches"] is True
    assert reply["generated_stub_signing_qualified"] is False
    assert reply["setup"]["signature_verified"] is reply["setup"]["installer_executed"] is False


@pytest.mark.parametrize("change", ["dependency", "stub", "updater", "extra", "marker"])
def test_portable_generated_member_or_input_drift_is_rejected(packaged_fixture, change):
    payload, full, portable, setup, generated, files = packaged_fixture
    names = {"dependency": "current/_internal/data.bin", "stub": "Fixture.exe", "updater": "Update.exe", "extra": "unexpected.exe", "marker": ".portable"}
    files[names[change]] = b"changed"
    with zipfile.ZipFile(portable, "w") as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    with pytest.raises(signing.PreparationError):
        fixture.validate_fixture_assets(payload, full, portable, setup, "0.0.2", digest(generated["Squirrel.exe"]))


@pytest.mark.parametrize("change", ["package", "negative", "length", "outside", "duplicate", "missing"])
def test_setup_embedded_byte_proof_rejects_wrong_or_ambiguous_bundle(packaged_fixture, change):
    _, full, _, setup, _, _ = packaged_fixture
    raw = bytearray(setup.read_bytes())
    if change == "package":
        raw[130] ^= 1
    elif change in {"negative", "outside"}:
        raw[64:72] = struct.pack("<q", -1 if change == "negative" else len(raw) + 1)
    elif change == "length":
        raw[72:80] = struct.pack("<q", full.stat().st_size - 1)
    elif change == "duplicate":
        raw.extend(signing.VELOPACK_BUNDLE_MARKER)
    else:
        raw[80:112] = b"0" * 32
    setup.write_bytes(raw)
    with pytest.raises(signing.PreparationError):
        signing.verify_velopack_setup_bound(setup, full)


def test_no_tool_key_or_vpk_signing_environment_is_read_or_forwarded():
    class Environment(dict):
        def __getitem__(self, key):
            assert key in {"SystemRoot", "PATH"}, key
            return super().__getitem__(key)
        def items(self):
            pytest.fail("environment values scanned")
    env = Environment(SystemRoot="C:\\Windows", PATH="synthetic path",
                      COSTFLOW_SIGNING_LEAF_PFX_B64="never read", GITHUB_TOKEN="never read", VPK_SIGN_PARAMS="never read")
    child = fixture.child_environment(env)
    assert not any(name in child for name in ("GITHUB_TOKEN", "COSTFLOW_SIGNING_LEAF_PFX_B64", "VPK_SIGN_PARAMS"))
    assert child["DOTNET_CLI_TELEMETRY_OPTOUT"] == "1"
    assert child["DOTNET_GENERATE_ASPNET_CERTIFICATE"] == "false"


def test_tool_lock_extracts_only_net8_and_locked_native_helpers(tmp_path):
    lock = json.loads((ROOT / fixture.LOCK_NAME).read_text())
    assert lock["package"]["bytes"] == 130524468
    assert lock["package"]["sha256"] == "c3a2d80cef556dcd0dbd27b3c0363c642d79842be6b6955de116d30bfe2f399f"
    package = tmp_path / "synthetic-tool.nupkg"
    with zipfile.ZipFile(package, "w") as archive:
        for name in lock["members"]:
            raw = b"SYNTHETIC TOOL MEMBER " + name.encode()
            archive.writestr(name, raw)
            lock["members"][name] = {"bytes": len(raw), "sha256": digest(raw)}
        archive.writestr("vendor/signing/signtool.exe", b"public fixture ignored")
        archive.writestr("tools/net9.0/any/vpk.dll", b"public fixture ignored")
    lock["package"].update(bytes=package.stat().st_size, sha256=digest(package.read_bytes()))
    out = tmp_path / "new-tool"
    entry = fixture.extract_locked_tool(package, out, lock)
    assert entry.is_file() and not (out / "vendor/signing").exists() and not (out / "tools/net9.0").exists()
    with pytest.raises(FileExistsError):
        fixture.extract_locked_tool(package, out, lock)


def test_new_workflow_remains_disabled_exactly_bounded_and_key_free():
    path = ROOT / ".github/workflows/cloud-velopack-fixture.yml"
    value = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    job = value["jobs"]["velopack_fixture"]
    assert job["if"].strip().startswith("false &&") and job["runs-on"] == "windows-2025"
    assert job["timeout-minutes"] == "10" and value["permissions"] == {"contents": "read"}
    assert value["on"]["push"]["branches"] == [fixture.ACTIVATION["ref"].removeprefix("refs/heads/")]
    assert all(not pin for pin in job["env"].values() if pin not in {"1"})
    assert "secrets." not in path.read_text() and "cache" not in path.read_text()
    uploads = [step for step in job["steps"] if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert len(uploads) == 1 and uploads[0]["with"]["retention-days"] == "1"
    assert uploads[0]["with"]["path"].endswith("/public/result.json")
    approval = json.loads((ROOT / "scripts/cloud_velopack_fixture_approval.json").read_text())
    assert approval["enabled"] is False and approval["zero_spend"]["approved"] is False
    assert approval["limits"] == fixture.LIMITS


@pytest.mark.parametrize("late_mutation", ["none", "reconstruction", "source", "tool", "archive"])
def test_fixture_control_flow_fakes_bind_outputs_and_reject_stale_success(tmp_path, monkeypatch, late_mutation):
    """All command results are mocked. This never constitutes native evidence."""
    import shutil
    source_root, runner_temp = tmp_path / "source", tmp_path / "runner"
    source_root.mkdir()
    runner_temp.mkdir()
    for name in fixture.FILES:
        path = source_root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, path)
    lock = json.loads((source_root / fixture.LOCK_NAME).read_text())
    vendor = b"SYNTHETIC MOCK UPDATER"
    member_bytes = {name: b"SYNTHETIC MOCK MEMBER " + name.encode() for name in lock["members"]}
    member_bytes["vendor/update.exe"] = vendor
    lock["members"] = {name: {"bytes": len(raw), "sha256": digest(raw)} for name, raw in member_bytes.items()}
    mock_archive = b"SYNTHETIC MOCK ARCHIVE"
    lock["package"].update(bytes=len(mock_archive), sha256=digest(mock_archive))
    (source_root / fixture.LOCK_NAME).write_text(json.dumps(lock))
    approval = json.loads((ROOT / "scripts/cloud_velopack_fixture_approval.json").read_text())
    approval.update(enabled=True, implementation={"commit": "1" * 40, "tree": "2" * 40},
                    zero_spend={"approved": True, "evidence_sha256": "3" * 64})
    approval["files"] = {name: digest((source_root / name).read_bytes()) for name in fixture.FILES}
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"created": True, "deleted": False, "forced": False,
                                "before": "0" * 40, "after": "4" * 40}))
    env = {"GITHUB_ACTIONS": "true", "RUNNER_TEMP": str(runner_temp), "GITHUB_EVENT_PATH": str(event),
        "FROZEN_PROBE_SHA": "1" * 40, "FROZEN_PROBE_TREE": "2" * 40,
        "GITHUB_REPOSITORY": signing.REPOSITORY, "GITHUB_EVENT_NAME": "push", "GITHUB_ACTOR": "justintanghx",
        "GITHUB_TRIGGERING_ACTOR": "justintanghx", "GITHUB_JOB": "velopack_fixture", "GITHUB_REF": fixture.ACTIVATION["ref"],
        "GITHUB_WORKFLOW_SHA": "4" * 40, "GITHUB_SHA": "4" * 40, "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "123",
        "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Windows"}
    monkeypatch.setattr(fixture.sys, "platform", "win32")
    source_checks = 0
    def check_source(*args):
        nonlocal source_checks
        source_checks += 1
        if late_mutation == "source" and source_checks == 2:
            raise RuntimeError("Synthetic late source drift")
        return {**approval["implementation"], "run_attempt": 1, "clean": True, "release_qualified": False}
    monkeypatch.setattr(fixture.cloud_dev, "check_source", check_source)
    monkeypatch.setattr(fixture, "download_tool", lambda p, _: p.write_bytes(mock_archive))
    def extract(_, destination, __):
        for name, raw in member_bytes.items():
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        return destination / "tools/net8.0/any/vpk.dll"
    monkeypatch.setattr(fixture, "extract_locked_tool", extract)
    monkeypatch.setattr(fixture.shutil, "which", lambda _: str(source_root / "dotnet.exe"))
    (source_root / "dotnet.exe").write_bytes(b"SYNTHETIC MOCK HOST")
    original_hash = signing._sha256
    monkeypatch.setattr(signing, "_sha256", lambda p: "5" * 64 if str(p).endswith("csc.exe") else original_hash(p))
    calls = []
    def tool_command(args, cwd, child, logs, label):
        calls.append(label)
        if label == "runtimes":
            return "Microsoft.NETCore.App 8.0.0 [SYNTHETIC]"
        if label == "pack-help":
            return "--packId --skipVeloAppCheck --delta"
        if label.startswith("compile"):
            output = Path(next(arg.removeprefix("/out:") for arg in args if arg.startswith("/out:")))
            output.write_bytes(b"SYNTHETIC MOCK PE " + label.encode())
            return ""
        release = cwd / "releases"
        if label.startswith("pack-"):
            version = label.removeprefix("pack-")
            payload = cwd / ("payload-" + version)
            nuspec = f"<package><metadata><id>{fixture.PACKAGE_ID}</id><version>{version}</version></metadata></package>".encode()
            source = {row["path"]: (payload / row["path"]).read_bytes() for row in signing.inventory_rows(payload)}
            generated = {"Squirrel.exe": vendor, "Fixture_ExecutionStub.exe": b"SYNTHETIC MOCK STUB " + version.encode(), "sq.version": nuspec}
            full = release / f"{fixture.PACKAGE_ID}-{version}-full.nupkg"
            with zipfile.ZipFile(full, "w") as archive:
                for name, raw in {**source, **generated}.items():
                    archive.writestr("lib/app/" + name, raw)
                for name, raw in {fixture.PACKAGE_ID + ".nuspec": nuspec, "[Content_Types].xml": b"<Types/>", "_rels/.rels": b"<Relationships/>"}.items():
                    archive.writestr(name, raw)
            portable = release / f"{fixture.PACKAGE_ID}-win-Portable.zip"
            with zipfile.ZipFile(portable, "w") as archive:
                for name, raw in {**source, "sq.version": nuspec}.items():
                    archive.writestr("current/" + name, raw)
                archive.writestr(".portable", b"")
                archive.writestr("Update.exe", vendor)
                archive.writestr("Fixture.exe", generated["Fixture_ExecutionStub.exe"])
            setup = release / f"{fixture.PACKAGE_ID}-win-Setup.exe"
            setup.write_bytes(b"MZ" + b"\0" * 62 + struct.pack("<qq", 128, full.stat().st_size)
                             + signing.VELOPACK_BUNDLE_MARKER + b"\0" * 16 + full.read_bytes())
            if version == "0.0.2":
                (release / f"{fixture.PACKAGE_ID}-0.0.2-delta.nupkg").write_bytes(b"SYNTHETIC MOCK DELTA")
            def row(path, v, kind):
                raw = path.read_bytes()
                return {"PackageId": fixture.PACKAGE_ID, "Version": v, "Type": kind, "FileName": path.name,
                        "Size": len(raw), "SHA256": digest(raw), "SHA1": hashlib.sha1(raw).hexdigest()}  # noqa: S324
            rows = [row(release / f"{fixture.PACKAGE_ID}-0.0.1-full.nupkg", "0.0.1", "Full")]
            if version == "0.0.2":
                rows.extend([row(full, version, "Full"), row(release / f"{fixture.PACKAGE_ID}-0.0.2-delta.nupkg", version, "Delta")])
            (release / "releases.win.json").write_text(json.dumps({"Assets": rows}))
            return ""
        assert label == "patch"
        assert args[1:3] == ["patch", "--old"] and args[4] == "--delta" and args[6] == "--output"
        # Mock stand-in for native command output; copying is NOT patch evidence.
        Path(args[7]).write_bytes((release / f"{fixture.PACKAGE_ID}-0.0.2-full.nupkg").read_bytes())
        return ""
    monkeypatch.setattr(fixture, "command", tool_command)
    original_validate = fixture.validate_fixture_assets
    count = 0
    def validate(*args):
        nonlocal count
        result = original_validate(*args)
        count += 1
        if count == 4 and late_mutation in {"reconstruction", "tool", "archive"}:
            relative = {"reconstruction": "reconstructed.nupkg", "tool": "tools/vendor/update.exe",
                        "archive": "vpk.1.2.0.nupkg"}[late_mutation]
            (runner_temp / "costflow-velopack-fixture" / relative).write_bytes(b"changed after final inputs")
        return result
    monkeypatch.setattr(fixture, "validate_fixture_assets", validate)
    result = fixture.run_fixture(approval, "6" * 64, lock, source_root, env)
    assert result["succeeded"] is (late_mutation == "none")
    assert result["native_velopack_mechanics_verified"] is (late_mutation == "none")
    assert calls.count("patch") == 1 and calls.count("pack-0.0.1") == calls.count("pack-0.0.2") == 1
    assert all(result[key] is False for key in fixture.PUBLIC_FLAGS)
    receipt = json.loads((runner_temp / "costflow-velopack-fixture/public/result.json").read_text())
    assert receipt == result
