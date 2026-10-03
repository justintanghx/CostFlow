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


CONTENT_TYPES = (b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    b'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    b'<Default Extension="nuspec" ContentType="application/octet"/>'
    b'<Default Extension="exe" ContentType="application/octet"/>'
    b'<Default Extension="txt" ContentType="application/octet"/>'
    b'<Default Extension="bin" ContentType="application/octet"/>'
    b'<Default Extension="version" ContentType="application/octet"/></Types>')
RELATIONSHIPS = (b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    b'<Relationship Type="http://schemas.microsoft.com/packaging/2010/07/manifest" '
    b'Target="/CostFlowPackagingFixture.nuspec" Id="R1"/></Relationships>')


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
    "created", "force", "before", "after", "attempt", "actor", "branch", "os", "workflow_sha", "runtime"])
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
    elif change == "runtime":
        approval["fixture"]["runtime"] = "win-arm64"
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
    nuspec = (b"<package><metadata><id>CostFlowPackagingFixture</id><version>0.0.2</version>"
              b"<os>win</os><rid>win-x64</rid><machineArchitecture>x64</machineArchitecture>"
              b"<mainExe>Fixture.exe</mainExe></metadata></package>")
    generated = {"Squirrel.exe": b"synthetic locked updater", "Fixture_ExecutionStub.exe": b"synthetic generated stub",
                 "sq.version": nuspec}
    full_files = {"lib/app/" + name: raw for name, raw in {**source_files, **generated}.items()}
    full_files.update({"CostFlowPackagingFixture.nuspec": nuspec, "[Content_Types].xml": CONTENT_TYPES, "_rels/.rels": RELATIONSHIPS})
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


@pytest.mark.parametrize("change,code", [
    ("pre_inference_sq_version", "FIXTURE_PACKAGE_NUSPEC_BYTES_DIFFER"),
    ("rid", "FIXTURE_PACKAGE_RID_REJECTED"),
    ("arch", "FIXTURE_PACKAGE_ARCH_REJECTED"),
    ("os", "FIXTURE_PACKAGE_OS_REJECTED"),
    ("main", "FIXTURE_PACKAGE_MAIN_REJECTED"),
    ("xml", "FIXTURE_PACKAGE_NUSPEC_XML_REJECTED"),
    ("extra", "FIXTURE_FULL_COVERAGE_REJECTED"),
    ("updater", "FIXTURE_UPDATER_BYTES_DIFFER"),
])
def test_full_metadata_and_generated_byte_failures_keep_safe_specific_codes(packaged_fixture, change, code):
    _, full, _, _, _, _ = packaged_fixture
    with zipfile.ZipFile(full) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    spec = fixture.PACKAGE_ID + ".nuspec"
    if change == "pre_inference_sq_version":
        # Locked vpk generates sq.version before inferring x64 when RID is absent.
        files["lib/app/sq.version"] = files[spec].replace(b"win-x64", b"win").replace(
            b"<machineArchitecture>x64</machineArchitecture>", b"")
    elif change == "extra":
        files["lib/app/unexpected.exe"] = b"PRIVATE_SENTINEL"
    elif change == "updater":
        files["lib/app/Squirrel.exe"] = b"PRIVATE_SENTINEL"
    else:
        old, new = {"rid": (b"win-x64", b"win"), "arch": (b">x64<", b">arm64<"),
                    "os": (b">win<", b">linux<"), "main": (b"Fixture.exe", b"Other.exe"),
                    "xml": (b"<package>", b"PRIVATE_SENTINEL<")}[change]
        files[spec] = files[spec].replace(old, new)
    with zipfile.ZipFile(full, "w") as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    with pytest.raises(signing.PreparationError) as error:
        fixture.validate_fixture_assets(*packaged_fixture[:4], "0.0.2", digest(packaged_fixture[4]["Squirrel.exe"]))
    assert fixture.failure_code(error.value) == code
    assert "PRIVATE_" not in fixture.failure_code(error.value)


@pytest.mark.parametrize("change", ["dependency", "dependency_same_length", "stub", "updater", "extra", "marker"])
def test_portable_generated_member_or_input_drift_is_rejected(packaged_fixture, change):
    payload, full, portable, setup, generated, files = packaged_fixture
    names = {"dependency": "current/_internal/data.bin", "dependency_same_length": "current/_internal/data.bin",
             "stub": "Fixture.exe", "updater": "Update.exe", "extra": "unexpected.exe", "marker": ".portable"}
    files[names[change]] = (b"x" * len(files[names[change]]) if change == "dependency_same_length" else b"changed")
    with zipfile.ZipFile(portable, "w") as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    with pytest.raises(signing.PreparationError) as error:
        fixture.validate_fixture_assets(payload, full, portable, setup, "0.0.2", digest(generated["Squirrel.exe"]))
    assert fixture.failure_code(error.value) == {"extra": "PACKAGED_TREE_PATH_COVERAGE",
        "dependency_same_length": "PACKAGED_MEMBER_BYTES"}.get(change, "PACKAGED_MEMBER_LENGTH")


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
    with pytest.raises(signing.PreparationError) as error:
        signing.verify_velopack_setup_bound(setup, full)
    assert fixture.failure_code(error.value) == {"package": "VELOPACK_SETUP_BYTES_DIFFER",
        "negative": "VELOPACK_SETUP_OFFSET_REJECTED", "length": "VELOPACK_SETUP_LENGTH_REJECTED",
        "outside": "VELOPACK_SETUP_BOUNDS_REJECTED", "duplicate": "VELOPACK_SETUP_HEADER_REJECTED",
        "missing": "VELOPACK_SETUP_HEADER_REJECTED"}[change]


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


@pytest.fixture
def public_tool_archive(tmp_path):
    lock = json.loads((ROOT / fixture.LOCK_NAME).read_text())
    assert lock["package"]["bytes"] == 130524468
    assert lock["package"]["sha256"] == "c3a2d80cef556dcd0dbd27b3c0363c642d79842be6b6955de116d30bfe2f399f"
    package = tmp_path / "synthetic-tool.nupkg"
    with zipfile.ZipFile(package, "w") as archive:
        for name in lock["members"]:
            raw = b"SYNTHETIC TOOL MEMBER " + name.encode()
            if name.endswith("runtimeconfig.json"):
                raw = json.dumps({"runtimeOptions": {"tfm": "net8.0", "framework": {
                    "name": "Microsoft.NETCore.App", "version": "8.0.0"}}}).encode()
            archive.writestr(name, raw)
            lock["members"][name] = {"bytes": len(raw), "sha256": digest(raw)}
        archive.writestr("vpk.nuspec", f'<package><metadata><id>vpk</id><version>1.2.0</version><repository commit="{fixture.SOURCE_COMMIT}"/></metadata></package>')
        archive.writestr("tools/net8.0/any/vpk.deps.json", json.dumps({"runtimeTarget": {
            "name": ".NETCoreApp,Version=v8.0"}, "libraries": {"vpk/1.2.0": {}}}))
        archive.writestr("vendor/signing/signtool.exe", b"public fixture ignored")
        archive.writestr("tools/net9.0/any/vpk.dll", b"public fixture ignored")
    lock["package"].update(bytes=package.stat().st_size, sha256=digest(package.read_bytes()))
    return lock, package


def test_tool_lock_extracts_only_net8_and_locked_native_helpers(tmp_path, public_tool_archive):
    lock, package = public_tool_archive
    out = tmp_path / "new-tool"
    diagnostic = {}
    entry = fixture.extract_locked_tool(package, out, lock, diagnostic)
    assert entry.is_file() and not (out / "vendor/signing").exists() and not (out / "tools/net9.0").exists()
    assert diagnostic["extraction"]["tool_version"] == "1.2.0"
    assert diagnostic["extraction"]["runtime"] == "Microsoft.NETCore.App 8.0.0"
    with pytest.raises(FileExistsError):
        fixture.extract_locked_tool(package, out, lock)


@pytest.mark.parametrize("change,code", [
    ("layout", "FIXTURE_TOOL_LAYOUT_MISSING"), ("version", "FIXTURE_TOOL_VERSION_REJECTED"),
    ("source", "FIXTURE_TOOL_SOURCE_REJECTED"), ("runtime", "FIXTURE_TOOL_RUNTIME_REJECTED"),
    ("dependencies", "FIXTURE_TOOL_DEPENDENCIES_REJECTED"),
    ("member_hash", "FIXTURE_EXTRACTED_MEMBER_HASH_REJECTED"),
    ("archive_hash", "FIXTURE_ARCHIVE_HASH_REJECTED"),
    ("member_cap", "FIXTURE_EXTRACTION_MEMBER_CAP"),
    ("nuspec_xml", "FIXTURE_NUSPEC_XML_REJECTED"),
    ("runtime_json", "FIXTURE_RUNTIME_JSON_REJECTED"),
    ("dependencies_json", "FIXTURE_DEPENDENCIES_JSON_REJECTED"),
])
def test_tool_startup_reports_exact_public_rejection_predicate(tmp_path, public_tool_archive, change, code):
    lock, package = public_tool_archive
    with zipfile.ZipFile(package) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    if change == "layout":
        del files["tools/net8.0/any/vpk.deps.json"]
    elif change == "version":
        files["vpk.nuspec"] = files["vpk.nuspec"].replace(b"1.2.0", b"9.9.9")
    elif change == "source":
        files["vpk.nuspec"] = files["vpk.nuspec"].replace(fixture.SOURCE_COMMIT.encode(), b"0" * 40)
    elif change == "runtime":
        files["tools/net8.0/any/vpk.runtimeconfig.json"] = b'{}'
    elif change == "dependencies":
        files["tools/net8.0/any/vpk.deps.json"] = b'{}'
    elif change == "member_cap":
        files["tools/net8.0/any/oversized.bin"] = b"x" * (16777216 + 1)
    elif change == "nuspec_xml":
        files["vpk.nuspec"] = b"PRIVATE_METADATA_SENTINEL"
    elif change == "runtime_json":
        files["tools/net8.0/any/vpk.runtimeconfig.json"] = b"PRIVATE_METADATA_SENTINEL"
    elif change == "dependencies_json":
        files["tools/net8.0/any/vpk.deps.json"] = b"PRIVATE_METADATA_SENTINEL"
    elif change == "member_hash":
        lock["members"]["vendor/update.exe"]["sha256"] = "0" * 64
    with zipfile.ZipFile(package, "w") as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    lock["package"].update(bytes=package.stat().st_size, sha256=digest(package.read_bytes()))
    if change == "archive_hash":
        lock["package"]["sha256"] = "0" * 64
    diagnostics = {}
    with pytest.raises(signing.PreparationError) as error:
        fixture.extract_locked_tool(package, tmp_path / "out", lock, diagnostics)
    assert fixture.failure_code(error.value) == code
    if change == "layout":
        assert diagnostics["missing_required_members"] == ["tools/net8.0/any/vpk.deps.json"]


@pytest.mark.parametrize("change,code", [("ok", None),
    ("status", "FIXTURE_DOWNLOAD_HTTP_STATUS"), ("url", "FIXTURE_DOWNLOAD_URL_REJECTED"),
    ("header", "FIXTURE_DOWNLOAD_CONTENT_LENGTH_REJECTED"),
    ("short", "FIXTURE_DOWNLOAD_LENGTH_REJECTED"), ("large", "FIXTURE_DOWNLOAD_BYTE_CAP"),
    ("hash", "FIXTURE_DOWNLOAD_HASH_REJECTED")])
def test_anonymous_direct_download_reports_status_length_hash_and_origin(tmp_path, monkeypatch, change, code):
    lock = json.loads((ROOT / fixture.LOCK_NAME).read_text())
    raw = b"SYNTHETIC PUBLIC TOOL ARCHIVE"
    lock["package"].update(bytes=len(raw), sha256=digest(raw))
    class Response:
        status = 302 if change == "status" else 200
        headers = {"Content-Length": str(len(raw) + 1 if change == "header" else len(raw))}
        closed = False
        reads = 0
        def geturl(self):
            return "PRIVATE_URL_SENTINEL" if change == "url" else fixture.TOOL_URL
        def read(self, size):
            assert size == 1048576
            self.reads += 1
            if self.reads > 1:
                return b""
            return raw[:-1] if change == "short" else raw + b"x" if change == "large" else raw
        def close(self):
            self.closed = True
    response = Response()
    class Transport:
        def open(self, url, headers, timeout):
            assert url == fixture.TOOL_URL and headers == {"Accept": "application/octet-stream"} and timeout == 30
            return response
    monkeypatch.setattr(fixture.cloud_release_assets, "HttpTransport", Transport)
    if change == "hash":
        lock["package"]["sha256"] = "0" * 64
    diagnostics = {}
    path = tmp_path / "download.nupkg"
    if code is None:
        fixture.download_tool(path, lock, diagnostics)
        assert path.read_bytes() == raw and diagnostics["download"]["archive_sha256_verified"] is True
    else:
        with pytest.raises(signing.PreparationError) as error:
            fixture.download_tool(path, lock, diagnostics)
        assert fixture.failure_code(error.value) == code
    assert response.closed is True and "PRIVATE_URL_SENTINEL" not in json.dumps(diagnostics)


def test_system_host_hardlinks_are_observed_without_weakening_owned_file_guards(tmp_path):
    original, shared = tmp_path / "system.exe", tmp_path / "shared.exe"
    original.write_bytes(b"SYNTHETIC PUBLIC HOST")
    shared.hardlink_to(original)
    reply = fixture.host_identity(shared)
    assert reply["hardlinks"] == 2 and reply["sha256"] == digest(original.read_bytes())
    assert reply["observed_only"] is True and reply["ownership_required"] is False
    with pytest.raises(signing.PreparationError) as error:
        signing._sha256(shared)
    assert error.value.code == "FILE_HARDLINK_REFUSED"


@pytest.mark.parametrize("kind,code", [("link", "FIXTURE_HOST_PATH_REJECTED"),
    ("directory", "FIXTURE_HOST_FILE_REJECTED"), ("suffix", "FIXTURE_HOST_PATH_REJECTED")])
def test_host_observation_refuses_links_directories_and_private_file_suffixes(tmp_path, kind, code):
    path = tmp_path / ("host.pfx" if kind == "suffix" else "host.exe")
    if kind == "link":
        target = tmp_path / "target.exe"
        target.write_bytes(b"SYNTHETIC PUBLIC HOST")
        path.symlink_to(target)
    elif kind == "directory":
        path.mkdir()
    else:
        path.write_bytes(b"SYNTHETIC PUBLIC DATA; NO PRIVATE VALUES")
    with pytest.raises(signing.PreparationError) as error:
        fixture.host_identity(path)
    assert fixture.failure_code(error.value) == code


@pytest.mark.parametrize("kind,code", [("dns", "FIXTURE_DNS_FAILED"),
    ("tls", "FIXTURE_TLS_CERTIFICATE_REJECTED"), ("timeout", "FIXTURE_TIMEOUT"),
    ("unknown_code", "FIXTURE_UNCLASSIFIED_CODE")])
def test_failure_categories_never_include_exception_values(kind, code):
    private = "PRIVATE_URL_TOKEN_PATH_SENTINEL"
    error = {"dns": fixture.urllib.error.URLError(fixture.socket.gaierror(private)),
        "tls": fixture.urllib.error.URLError(fixture.ssl.SSLCertVerificationError(private)),
        "timeout": fixture.subprocess.TimeoutExpired(private, 120),
        "unknown_code": signing.PreparationError(private, "FIXTURE_" + private)}[kind]
    assert fixture.failure_code(error) == code
    assert "PRIVATE_" not in json.dumps(fixture.failure_numbers(error))


def test_numeric_file_failure_retains_errno_without_filename_or_message():
    error = PermissionError(13, "PRIVATE_MESSAGE_SENTINEL", "PRIVATE_FILENAME_SENTINEL")
    assert fixture.failure_code(error) == "FIXTURE_FILE_ACCESS_DENIED"
    assert fixture.failure_numbers(error) == {"errno": 13}


@pytest.mark.parametrize("exit_code", [0, 2])
def test_command_reports_numeric_exit_and_log_length_without_tool_text(tmp_path, monkeypatch, exit_code):
    logs = tmp_path / "logs"
    logs.mkdir()
    def run(args, **kwargs):
        kwargs["stdout"].write(b"PRIVATE_TOOL_TEXT_SENTINEL")
        return fixture.subprocess.CompletedProcess(args, exit_code)
    monkeypatch.setattr(fixture.subprocess, "run", run)
    diagnostics = {}
    if exit_code:
        with pytest.raises(signing.PreparationError) as error:
            fixture.command(["synthetic"], tmp_path, {}, logs, "pack-help", diagnostics)
        assert fixture.failure_code(error.value) == "FIXTURE_COMMAND_EXIT_REJECTED"
    else:
        assert fixture.command(["synthetic"], tmp_path, {}, logs, "pack-help", diagnostics)
    assert diagnostics["commands"]["pack-help"]["exit_code"] == exit_code
    assert "PRIVATE_" not in json.dumps(diagnostics)


def test_command_timeout_reports_fixed_label_and_cap_without_exception_text(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    logs.mkdir()
    def run(*args, **kwargs):
        raise fixture.subprocess.TimeoutExpired("PRIVATE_COMMAND_SENTINEL", 120)
    monkeypatch.setattr(fixture.subprocess, "run", run)
    diagnostics = {}
    with pytest.raises(fixture.subprocess.TimeoutExpired) as error:
        fixture.command(["synthetic"], tmp_path, {}, logs, "pack-help", diagnostics)
    assert fixture.failure_code(error.value) == "FIXTURE_TIMEOUT"
    assert diagnostics == {"commands": {"pack-help": {
        "exit_code": None, "timed_out": True, "timeout_seconds": 120}}}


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


@pytest.mark.parametrize("late_mutation", ["none", "reconstruction", "source", "tool", "archive",
    "download_error", "extract_error", "missing_dotnet", "compiler_missing", "net8_missing", "vpk_badhelp"])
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
            raise fixture.cloud_dev.SourceBindingError("Synthetic late source drift", "SOURCE_COMMIT_TREE_DIFFER")
        return {**approval["implementation"], "run_attempt": 1, "clean": True, "release_qualified": False}
    monkeypatch.setattr(fixture.cloud_dev, "check_source", check_source)
    def download(p, lock, diagnostics):
        if late_mutation == "download_error":
            raise fixture.urllib.error.URLError("PRIVATE_URL_SENTINEL")
        p.write_bytes(mock_archive)
    monkeypatch.setattr(fixture, "download_tool", download)
    def extract(_, destination, __, diagnostics):
        if late_mutation == "extract_error":
            raise signing.PreparationError("PRIVATE_PATH_SENTINEL", "FIXTURE_TOOL_LAYOUT_MISSING")
        for name, raw in member_bytes.items():
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        return destination / "tools/net8.0/any/vpk.dll"
    monkeypatch.setattr(fixture, "extract_locked_tool", extract)
    monkeypatch.setattr(fixture.shutil, "which", lambda _: None if late_mutation == "missing_dotnet"
                        else str(source_root / "dotnet.exe"))
    (source_root / "dotnet.exe").write_bytes(b"SYNTHETIC MOCK HOST")
    original_host = fixture.host_identity
    def host(p):
        if str(p).endswith("csc.exe"):
            if late_mutation == "compiler_missing":
                raise FileNotFoundError("PRIVATE_PATH_SENTINEL")
            return {"sha256": "5" * 64, "bytes": 1, "hardlinks": 2,
                    "observed_only": True, "ownership_required": False}
        return original_host(p)
    monkeypatch.setattr(fixture, "host_identity", host)
    calls = []
    def tool_command(args, cwd, child, logs, label, diagnostics):
        calls.append(label)
        if label == "runtimes":
            return "Microsoft.NETCore.App " + ("9.0.0" if late_mutation == "net8_missing" else "8.0.0") + " [SYNTHETIC]"
        if label == "pack-help":
            return "PRIVATE_HELP_SENTINEL" if late_mutation == "vpk_badhelp" else "--packId --skipVeloAppCheck --delta --runtime"
        if label.startswith("compile"):
            output = Path(next(arg.removeprefix("/out:") for arg in args if arg.startswith("/out:")))
            output.write_bytes(b"SYNTHETIC MOCK PE " + label.encode())
            return ""
        release = cwd / "releases"
        if label.startswith("pack-"):
            assert args[args.index("--packTitle") + 1] == "Fixture"
            assert args[args.index("--runtime") + 1] == "win-x64"
            version = label.removeprefix("pack-")
            payload = cwd / ("payload-" + version)
            nuspec = (f"<package><metadata><id>{fixture.PACKAGE_ID}</id><version>{version}</version>"
                      "<os>win</os><rid>win-x64</rid><machineArchitecture>x64</machineArchitecture>"
                      "<mainExe>Fixture.exe</mainExe></metadata></package>").encode()
            source = {row["path"]: (payload / row["path"]).read_bytes() for row in signing.inventory_rows(payload)}
            generated = {"Squirrel.exe": vendor, "Fixture_ExecutionStub.exe": b"SYNTHETIC MOCK STUB " + version.encode(), "sq.version": nuspec}
            full = release / f"{fixture.PACKAGE_ID}-{version}-full.nupkg"
            with zipfile.ZipFile(full, "w") as archive:
                for name, raw in {**source, **generated}.items():
                    archive.writestr("lib/app/" + name, raw)
                for name, raw in {fixture.PACKAGE_ID + ".nuspec": nuspec, "[Content_Types].xml": CONTENT_TYPES, "_rels/.rels": RELATIONSHIPS}.items():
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
    startup_codes = {"download_error": ("tool-download", "FIXTURE_NETWORK_FAILED"),
        "extract_error": ("tool-extraction", "FIXTURE_TOOL_LAYOUT_MISSING"),
        "missing_dotnet": ("dotnet-path", "FIXTURE_DOTNET_NOT_FOUND"),
        "compiler_missing": ("compiler-readback", "FIXTURE_FILE_MISSING"),
        "net8_missing": ("runtime-observation", "FIXTURE_NET8_RUNTIME_MISSING"),
        "vpk_badhelp": ("vpk-command-contract", "FIXTURE_VPK_COMMAND_CONTRACT_REJECTED")}
    expected_packs = 0 if late_mutation in startup_codes else 1
    assert calls.count("patch") == calls.count("pack-0.0.1") == calls.count("pack-0.0.2") == expected_packs
    if late_mutation in startup_codes:
        assert (result["stage"], result["failure_code"]) == startup_codes[late_mutation]
        assert result["completed_pack_calls"] == 0 and result["patch_invoked"] is False
    late_codes = {"reconstruction": "FIXTURE_FINAL_RECONSTRUCTED_HASH_DIFFER",
        "source": "SOURCE_COMMIT_TREE_DIFFER", "tool": "PUBLIC_FILE_LENGTH_DIFFER",
        "archive": "FIXTURE_FINAL_TOOL_ARCHIVE_HASH_DIFFER"}
    if late_mutation in late_codes:
        assert result["failure_code"] == late_codes[late_mutation]
    assert "PRIVATE_" not in json.dumps(result)
    assert all(result[key] is False for key in fixture.PUBLIC_FLAGS)
    receipt = json.loads((runner_temp / "costflow-velopack-fixture/public/result.json").read_text())
    assert receipt == result
