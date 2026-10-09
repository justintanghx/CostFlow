"""Offline contracts and available local Docker info; no Actions/mutation."""
import ast
import hashlib
import json
import os
import resource
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import ten_service_cloud_ci as mod

ROOT = Path(__file__).resolve().parents[1]
NDK_VERSION = "27.3.13750724"


def sdk_fixture_capacity(sdk, *, fail_readback=False):
    """Explicit host-capacity model based on test-owned lstat allocation, no payload reads."""
    credit = 0
    for child in sdk.iterdir():
        info = child.lstat()
        if stat.S_ISDIR(info.st_mode):
            for directory, _, files in os.walk(child, followlinks=False):
                if Path(directory) != child:
                    credit += Path(directory).lstat().st_blocks * 512
                credit += sum((Path(directory) / name).lstat().st_blocks * 512 for name in files)
        else:
            credit += info.st_blocks * 512
    return SimpleNamespace(free=mod.CAPACITY_TARGET - credit - (1 if fail_readback and credit == 0 else 0))


@pytest.mark.parametrize("phase", ["preflight", "capture"])
def test_sdk_fwalk_classification_error_refuses_without_deletion(root_device_fixture, monkeypatch, phase):
    """Inject a stdlib classification error over real owned files, with modelled capacity."""
    import errno

    sdk = root_device_fixture / "android/sdk"
    payload = sdk / "platforms/unvisited/payload"
    payload.parent.mkdir(parents=True)
    payload.write_bytes(b"owned payload remains")
    monkeypatch.setattr(mod, "SDK_ROOT", sdk)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda _: SimpleNamespace(free=mod.CAPACITY_TARGET))
    actual_scandir = mod.os.scandir
    cap, errors = {}, []

    class Entry:
        def __init__(self, actual):
            self.actual = actual

        def __getattr__(self, name):
            return getattr(self.actual, name)

        def is_dir(self, *args, **kwargs):
            if not args and not kwargs and (phase == "preflight" or cap.get("capture_name")):
                errors.append("classification")
                raise OSError(errno.EIO, "synthetic classification failure")
            return self.actual.is_dir(*args, **kwargs)

    class Scan:
        def __init__(self, actual):
            self.actual = actual

        def __iter__(self):
            for entry in self.actual:
                yield Entry(entry) if entry.name == "unvisited" else entry

        def __enter__(self):
            self.actual.__enter__()
            return self

        def __exit__(self, *args):
            return self.actual.__exit__(*args)

    monkeypatch.setattr(mod.os, "scandir", lambda *a, **kw: Scan(actual_scandir(*a, **kw)))
    with pytest.raises(mod.Blocked, match="^sdk_scan_directory_incomplete$"):
        mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), lambda: None)
    assert errors == ["classification"] and cap["removed_children"] == 0
    assert cap["preflight_complete"] == (phase == "capture")
    assert not any(row.get("metadata_rechecked_after_capture") for row in cap["candidates"])
    if phase == "capture":
        payload = sdk / cap["capture_name"] / "platforms/unvisited/payload"
    else:
        assert not cap.get("capture_name")
    assert payload.read_bytes() == b"owned payload remains"


@pytest.mark.parametrize("phase", ["preflight", "capture"])
@pytest.mark.parametrize("fault", ["false_classification", "identity_skip"])
def test_sdk_fwalk_silent_directory_skip_refuses_without_deletion(root_device_fixture, monkeypatch, phase, fault):
    """Real stdlib quiet-skip paths must not certify an unchecked owned subtree."""
    sdk = root_device_fixture / "android/sdk"
    payload = sdk / "platforms/unvisited/payload"
    payload.parent.mkdir(parents=True)
    payload.write_bytes(b"owned payload remains")
    skipped_inode = payload.parent.stat().st_ino
    monkeypatch.setattr(mod, "SDK_ROOT", sdk)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda _: SimpleNamespace(free=mod.CAPACITY_TARGET))
    cap, errors = {}, []
    def active():
        return phase == "preflight" or cap.get("capture_name")
    actual_scandir, actual_samestat = mod.os.scandir, mod.os.path.samestat
    class Entry:
        def __init__(self, actual):
            self.actual = actual
        def __getattr__(self, name):
            return getattr(self.actual, name)
        def is_dir(self, *args, **kwargs):
            if not args and not kwargs and active() and fault == "false_classification":
                errors.append("classification_false")
                return False
            return self.actual.is_dir(*args, **kwargs)
    class Scan:
        def __init__(self, actual):
            self.actual = actual
        def __iter__(self):
            for item in self.actual:
                yield Entry(item) if item.name == "unvisited" else item
        def __enter__(self):
            self.actual.__enter__()
            return self
        def __exit__(self, *args):
            return self.actual.__exit__(*args)
    def quiet_identity_skip(left, right):
        if fault == "identity_skip" and active() and left.st_ino == skipped_inode and sys._getframe(1).f_code.co_name == "_fwalk":
            errors.append("identity_skip")
            return False
        return actual_samestat(left, right)
    monkeypatch.setattr(mod.os, "scandir", lambda *a, **kw: Scan(actual_scandir(*a, **kw)))
    monkeypatch.setattr(mod.os.path, "samestat", quiet_identity_skip)
    with pytest.raises(mod.Blocked, match="^sdk_scan_directory_incomplete$"):
        mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), lambda: None)
    assert len(errors) == 1 and cap["removed_children"] == 0
    assert cap["preflight_complete"] == (phase == "capture")
    if phase == "capture":
        payload = sdk / cap["capture_name"] / "platforms/unvisited/payload"
    else:
        assert not cap.get("capture_name")
    assert payload.read_bytes() == b"owned payload remains"


@pytest.mark.parametrize("shape", ["wide", "actual_eleven_large", "depth128", "depth129"])
def test_sdk_streaming_native_scale_fd_memory_and_time(root_device_fixture, shape, request):
    """Real owned SDK contents, stdlib walks/deletion, hard256MiB/256FD/60s limits."""
    base = root_device_fixture
    sdk = base / "android/sdk"
    sdk.mkdir(parents=True, mode=0o777)
    sdk.chmod(0o777)
    foreign = base / "protected-target"
    foreign.write_bytes(b"outside target remains")
    platforms = sdk / "platforms"
    platforms.mkdir(mode=0o777)
    if shape == "actual_eleven_large":
        # Exact observed prefix counts, with >30k platform entries and >256 sibling dirs.
        for name, count in {".temp": 1, "build-tools": 1184, "cmake": 7854,
                            "cmdline-tools": 295, "extras": 20073, "licenses": 2,
                            "ndk": 28582, "platform-tools": 15}.items():
            folder = sdk / name
            folder.mkdir(mode=0o777)
            for index in range(count - 1):
                (folder / f"leaf{index:05}").touch(mode=0o444)
        (sdk / ".knownPackages").touch(mode=0o444)
        (sdk / "packages-list.txt").touch(mode=0o444)
    if shape in {"wide", "actual_eleven_large"}:
        for index in range(1024 if shape == "wide" else 512):
            folder = platforms / f"directory{index:04}"
            folder.mkdir(mode=0o777)
            for leaf in range(1 if shape == "wide" else 80):
                (folder / f"leaf{leaf:03}").touch(mode=0o444)
        (platforms / "outside-link").symlink_to(foreign)
    else:
        folder = platforms
        for _ in range(int(shape.removeprefix("depth"))):
            folder = folder / "d"
            folder.mkdir(mode=0o777)
        (folder / "leaf").touch(mode=0o444)
    # Set only owned test fixture permissions; the SDK implementation never repairs modes.
    sdk.parent.chmod(0o555)
    code = r'''
import json,os,resource,signal,stat,sys,time
from pathlib import Path
from types import SimpleNamespace
from scripts import ten_service_cloud_ci as mod
sdk=Path(sys.argv[1]);shape=sys.argv[2];mod.SDK_ROOT=sdk
os.environ["GITHUB_RUN_ID"]="123"
assert os.geteuid()!=0 and not os.access(sdk.parent,os.W_OK,effective_ids=True)
descriptor,before=mod.storage.literal_directory_fd(sdk);os.close(descriptor)
resource.setrlimit(resource.RLIMIT_AS,(256*mod.MIB,256*mod.MIB))
resource.setrlimit(resource.RLIMIT_NOFILE,(256,256))
baseline=len(os.listdir("/proc/self/fd"));peak=baseline
original_open,original_dup=os.open,os.dup
def measured_open(*args,**kwargs):
    global peak
    descriptor=original_open(*args,**kwargs)
    assert stat.S_ISDIR(os.fstat(descriptor).st_mode),"SDK file contents opened"
    peak=max(peak,len(os.listdir("/proc/self/fd")))
    return descriptor
def measured_dup(*args,**kwargs):
    global peak
    descriptor=original_dup(*args,**kwargs)
    peak=max(peak,len(os.listdir("/proc/self/fd")))
    return descriptor
os.open,os.dup=measured_open,measured_dup
def forbidden_inventory(*args,**kwargs):
    raise AssertionError("whole-tree identity inventory used")
mod.storage.literal_tree_inventory=forbidden_inventory
mod.shutil.disk_usage=lambda _:SimpleNamespace(free=mod.CAPACITY_TARGET+(4096 if not os.listdir(sdk) else -4096))
def timeout(*args):
    raise TimeoutError("owned scale fixture exceeded60s")
signal.signal(signal.SIGALRM,timeout);signal.setitimer(signal.ITIMER_REAL,60)
started=time.monotonic();cap={};reason=None
try:
    mod.reclaim_sdk_contents(cap,started+60,(),lambda:None)
except mod.Blocked as error:
    reason=str(error)
finally:
    signal.setitimer(signal.ITIMER_REAL,0)
elapsed=time.monotonic()-started
descriptor,after=mod.storage.literal_directory_fd(sdk,before);os.close(descriptor)
rss=int(next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines() if line.startswith('VmHWM:')))*1024
result={"shape":shape,"euid":os.geteuid(),"reason":reason,"elapsed_seconds":elapsed,
    "peak_open_fds":peak,"final_open_fds":len(os.listdir("/proc/self/fd")),"baseline_open_fds":baseline,
    "maximum_rss_bytes":rss,"hard_address_space_bytes":256*mod.MIB,"hard_open_fd_limit":256,
    "root_and_ancestor_identities_preserved":before==after,"removed_children":cap["removed_children"],
    "entries":cap.get("entries"),"maximum_depth":max((c.get("maximum_depth",0) for c in cap["candidates"]),default=0),
    "candidate_names":[c["name"] for c in cap["candidates"]],"SDK_contents_empty":not os.listdir(sdk),
    "outside_target_preserved":(sdk.parent.parent/"protected-target").read_bytes()==b"outside target remains",
    "host_capacity_is_model":True,"native_ten_service_qualified":False,"production_calls":0}
assert result["final_open_fds"]==baseline and result["root_and_ancestor_identities_preserved"]
assert result["outside_target_preserved"] and elapsed<60 and rss<128*mod.MIB
if shape=="depth129":
    assert reason=="sdk_scan_depth_bound" and cap["removed_children"]==0 and not cap.get("capture_name")
else:
    assert reason is None and not os.listdir(sdk) and cap["capture_removed"]
    assert all(c["metadata_rechecked_after_capture"] and "inventory_sha256" not in c for c in cap["candidates"])
    assert peak<160 if shape=="depth128" else peak<32
if shape=="actual_eleven_large":
    assert len(cap["candidates"])==11 and cap["entries"]>99000
print(json.dumps(result,sort_keys=True))
'''
    try:
        result = subprocess.run([sys.executable, "-B", "-c", code, str(sdk), shape], cwd=ROOT,
            text=True, capture_output=True, timeout=70)
        assert result.returncode == 0, result.stderr
        record = json.loads(result.stdout.splitlines()[-1])
        request.node.user_properties.append(("native_streaming_sdk_scale", json.dumps(record, sort_keys=True)))
    finally:
        sdk.parent.chmod(0o755)


def test_sdk_stdlib_deletion_refuses_captured_root_replacement(sdk_tree):
    sdk, foreign = sdk_tree
    cap, applied = {}, False
    protected = sdk.parent / "protected-before-replacement"
    def checkpoint():
        nonlocal applied
        if applied or not any(c["status"] == "removal_pending" for c in cap.get("candidates", [])):
            return
        candidate = next(c for c in cap["candidates"] if c["status"] == "removal_pending")
        captured = sdk / cap["capture_name"] / candidate["name"]
        captured.rename(protected)
        captured.symlink_to(foreign)
        applied = True
    with pytest.raises(mod.Blocked, match="^sdk_child_identity_changed$"):
        mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), checkpoint)
    assert applied and cap["removed_children"] == 0 and protected.exists()
    assert foreign.read_bytes() == b"must_be_preserved"


def test_sdk_stdlib_deletion_unlinks_nested_symlink_replacement_without_following(sdk_tree):
    sdk, foreign = sdk_tree
    cap, applied = {}, False
    protected = sdk.parent / "protected-nested-original"
    def checkpoint():
        nonlocal applied
        if applied or not any(c["name"] == "ndk" and c["status"] == "removal_pending" for c in cap.get("candidates", [])):
            return
        nested = sdk / cap["capture_name"] / "ndk" / NDK_VERSION / "nested"
        nested.rename(protected)
        nested.symlink_to(protected, target_is_directory=True)
        applied = True
    mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), checkpoint)
    assert applied and not list(sdk.iterdir()) and (protected / "payload").exists()
    assert foreign.read_bytes() == b"must_be_preserved"


@pytest.mark.parametrize("boundary,code", [
    ("owner", "sdk_owner_or_device_unverified"), ("group", "sdk_owner_or_device_unverified"),
    ("device", "sdk_owner_or_device_unverified"), ("hardlink", "sdk_owner_or_device_unverified"),
    ("permissions", "sdk_directory_not_writable"), ("sticky", "sdk_sticky_directory_rejected"),
    ("mount", "sdk_mount_rejected"),
])
def test_sdk_capture_recheck_preserves_new_boundary_violation(monkeypatch, sdk_tree, boundary, code):
    sdk, foreign = sdk_tree
    cap, applied = {}, False
    actual_stat = mod.os.stat
    def changed_stat(*args, **kwargs):
        info = actual_stat(*args, **kwargs)
        if applied and boundary in {"owner", "group", "device"} and args[0] == "payload" and kwargs.get("dir_fd") is not None:
            fields = {key: getattr(info, key) for key in dir(info) if key.startswith("st_")}
            fields[{"owner": "st_uid", "group": "st_gid", "device": "st_dev"}[boundary]] += 100
            return SimpleNamespace(**fields)
        return info
    monkeypatch.setattr(mod.os, "stat", changed_stat)
    def checkpoint():
        nonlocal applied
        if applied or not any(c["name"] == "ndk" and c["status"] == "capture_pending" for c in cap.get("candidates", [])):
            return
        nested = sdk / "ndk" / NDK_VERSION / "nested"
        if boundary == "hardlink":
            os.link(nested / "payload", sdk.parent / "outside-hardlink")
        elif boundary in {"permissions", "sticky"}:
            nested.chmod(0o555 if boundary == "permissions" else 0o1777)
        elif boundary == "mount":
            monkeypatch.setattr(mod.storage, "literal_mounts", lambda: [sdk / "ndk"])
        applied = True
    try:
        with pytest.raises(mod.Blocked, match="^" + code + "$"):
            mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), checkpoint)
        payloads = [sdk / "ndk" / NDK_VERSION / "nested/payload",
                    sdk / cap["capture_name"] / "ndk" / NDK_VERSION / "nested/payload"]
        assert applied and any(path.exists() for path in payloads)
        assert not any(c["name"] == "ndk" and c["status"] == "removed" for c in cap["candidates"])
        assert foreign.read_bytes() == b"must_be_preserved"
    finally:
        for path in (sdk / "ndk" / NDK_VERSION / "nested",
                     sdk / cap.get("capture_name", "unused") / "ndk" / NDK_VERSION / "nested"):
            if path.is_dir():
                path.chmod(0o755)  # Restore only the newly owned fixture setup.


@pytest.mark.parametrize("returncode,payload,stderr,expected", [
    (2, b"", b"fatal error: failed to reserve page summary memory\n", "early_docker_cli_address_space_failed"),
    (1, b"", b"permission denied connecting to /var/run/docker.sock\n", "early_docker_socket_permission_denied"),
    (1, b"", b"Cannot connect to the Docker daemon at unix:///var/run/docker.sock\n", "early_docker_daemon_unavailable"),
    (1, b"", b"private-token-provider-message", "early_docker_info_failed"),
    (0, b"private-token-invalid-json", b"", "early_docker_info_json_invalid"),
    (0, b"[]", b"", "early_docker_info_schema_invalid"),
    (0, b"x" * mod.PUBLIC_LIMIT, b"", "early_docker_info_output_bound"),
])
def test_early_docker_diagnostics_are_bounded_fixed_codes(monkeypatch, tmp_path, returncode, payload, stderr, expected):
    def run(argv, **kwargs):
        assert argv == ["docker", "--config", str(tmp_path), "--host", "unix:///var/run/docker.sock",
            "info", "--format", "{{json .}}"]
        assert kwargs["env"] == {"PATH": "/usr/local/bin:/usr/bin:/bin"} and kwargs["timeout"] == 10
        assert kwargs["stdin"] == subprocess.DEVNULL
        kwargs["stdout"].write(payload)
        kwargs["stderr"].write(stderr)
        return SimpleNamespace(returncode=returncode)
    monkeypatch.setattr(mod.subprocess, "run", run)
    observation = {}
    with pytest.raises(mod.Blocked, match="^" + expected + "$"):
        mod.early_docker_info(tmp_path, observation)
    assert observation["returncode"] == returncode and observation["stdout_bytes"] == len(payload)
    assert "private-token" not in json.dumps(observation)


@pytest.mark.parametrize("error,expected", [
    (FileNotFoundError(2, "private-token"), "early_docker_cli_missing"),
    (PermissionError(13, "private-token"), "early_docker_exec_permission_denied"),
    (OSError(5, "private-token"), "early_docker_exec_failed"),
    (subprocess.TimeoutExpired("private-token", 10), "early_docker_info_timeout"),
])
def test_early_docker_exec_failures_do_not_copy_raw_diagnostic(monkeypatch, tmp_path, error, expected):
    def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr(mod.subprocess, "run", fail)
    observation = {}
    with pytest.raises(mod.Blocked, match="^" + expected + "$"):
        mod.early_docker_info(tmp_path, observation)
    assert observation["exec_errno"] == (error.errno if isinstance(error, OSError) else None)
    assert "private-token" not in json.dumps(observation)


@pytest.mark.parametrize("mode", ["inherited_256MiB", "fixed_prepare_boundary"])
def test_real_readonly_docker_cli_address_space_boundary(tmp_path, mode, request):
    """Real CLI/socket/JSON/rlimit; source/hosted identity modeled, stop before SDK."""
    if not shutil.which("docker", path="/usr/local/bin:/usr/bin:/bin") or not Path("/var/run/docker.sock").is_socket():
        pytest.skip("existing local Docker CLI/socket required; no daemon creation")
    if os.geteuid() == 0:
        pytest.skip("ordinary-user early entry required")
    control = tmp_path / "control"
    for path in (control / "scripts", tmp_path / "source", tmp_path / "private", tmp_path / "public"):
        path.mkdir(mode=0o700, parents=True)
    code = '''
import importlib.util,json,os,resource,sys,time
from pathlib import Path
spec=importlib.util.spec_from_file_location("early_entry",sys.argv[1])
module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
base=Path(sys.argv[2]); mode=sys.argv[3]
if mode == "inherited_256MiB":
    config=base/"private"/"config"; config.mkdir(mode=0o700)
    resource.setrlimit(resource.RLIMIT_AS,(256*module.MIB,256*module.MIB))
    observation={}
    try:
        module.early_docker_info(config,observation)
    except module.Blocked as error:
        print(json.dumps({"failure":str(error),"docker_info":observation}))
    else:
        raise AssertionError("Go CLI unexpectedly accepted inherited256MiB")
else:
    module.__file__=str(base/"control"/"scripts"/"ten_service_cloud_ci.py")
    module.verify_source=lambda *args: None
    module.subprocess.check_output=lambda *args,**kwargs: "e"*40
    os.environ.update(GITHUB_WORKSPACE=str(base),GITHUB_RUN_ID="123",CF_BOOTSTRAP_COMPLETED="true",CF_TEN_ABSOLUTE_DEADLINE=str(time.monotonic()+1440))
    original=resource.setrlimit
    def boundary(kind,pair):
        original(kind,pair)
        if kind == resource.RLIMIT_AS:
            assert pair == (256*module.MIB,256*module.MIB)
            raise module.Blocked("read_only_regression_boundary")
    resource.setrlimit=boundary
    review={"CF_SOURCE_SHA":"a"*40,"CF_SOURCE_TREE":"b"*40,"CF_CONSTRUCTION_SHA":"c"*40}
    assert module.prepare_capacity(base/"source",base/"private",base/"public",review) == 1
    record=json.loads((base/"public"/"summary.json").read_bytes())
    assert record["failure"] == "read_only_regression_boundary"
    assert record["capacity_preparation"]["docker_info"]["returncode"] == 0
    assert record["capacity_preparation"]["docker_info"]["json_object_verified"] is True
    assert resource.getrlimit(resource.RLIMIT_AS) == (256*module.MIB,256*module.MIB)
    assert record["capacity_preparation"]["selected"] == [] and record["capacity_preparation"]["removed_children"] == 0
    assert record["native_ten_service_qualified"] is False and record["production_calls"] == 0
    assert record["cleanup"]["complete"] is True and not (base/"private"/"early-docker-config").exists()
    print(json.dumps({"failure":record["failure"],"docker_info":record["capacity_preparation"]["docker_info"],
        "controller_address_space":resource.getrlimit(resource.RLIMIT_AS)}))
'''
    result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", code,
        str(ROOT / "scripts/ten_service_cloud_ci.py"), str(tmp_path), mode],
        capture_output=True, text=True, timeout=20, env={})
    assert result.returncode == 0 and result.stderr == "", result.stderr[:500]
    observation = json.loads(result.stdout.splitlines()[-1])
    request.node.user_properties.append(("real_readonly_docker_boundary", json.dumps(observation, sort_keys=True)))
    if mode == "inherited_256MiB":
        assert observation["failure"] == "early_docker_cli_address_space_failed"
        assert observation["docker_info"]["returncode"] == 2
    else:
        assert observation["controller_address_space"] == [256 * mod.MIB, 256 * mod.MIB]


@pytest.fixture
def root_device_fixture(tmp_path, request):
    """Use real matching device IDs; /tmp may be a separate reviewer tmpfs."""
    root_device, temporary_device = Path("/").stat().st_dev, tmp_path.stat().st_dev
    fixture = tmp_path
    if temporary_device != root_device:
        # A detached checkout may itself be on the reviewer's separate tmpfs.
        # Select a real task-owned root-device scratch parent explicitly; never
        # model or override the production device predicate.
        parent = Path(os.environ.get("COSTFLOW_TEST_ROOT_DEVICE_DIR", str(ROOT.parent)))
        assert parent.is_absolute() and parent.resolve() == parent and not parent.is_symlink(), "literal root-device fixture parent required"
        assert parent.stat().st_dev == root_device and os.access(parent, os.W_OK), "root-device fixture parent required"
        # Explicit task-owned output; retained for seven days, no recursive teardown.
        fixture = Path(tempfile.mkdtemp(prefix="costflow-sdk-root-device-fixture-", dir=parent))
    request.node.user_properties.extend([("pytest_tmp_device", temporary_device), ("root_device", root_device),
        ("fixture_device", fixture.stat().st_dev), ("fixture_path", str(fixture))])
    return fixture


@pytest.mark.parametrize("mode", ["--execute", "--prepare-capacity", "--capacity-report"])
def test_real_cli_rejects_unapproved_local_execution_with_visible_sanitized_reason(tmp_path, mode):
    private, public = tmp_path / "private", tmp_path / "public"
    private.mkdir(mode=0o700)
    public.mkdir(mode=0o700)
    result = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "scripts/ten_service_cloud_ci.py"),
        "--source-dir", str(ROOT), "--private-dir", str(private), "--public-dir", str(public), mode],
        env={}, capture_output=True, text=True, timeout=10)
    assert result.returncode == 2 and result.stderr == ""
    assert "reason=existing_manual_hosted_job_required" in result.stdout
    assert str(tmp_path) not in result.stdout
    record = json.loads((public / "summary.json").read_bytes())
    assert record["code"] == "existing_manual_hosted_job_required" and record["native_ten_service_qualified"] is False


@pytest.fixture
def sdk_tree(root_device_fixture, monkeypatch):
    tmp_path = root_device_fixture
    sdk = tmp_path / "android/sdk"
    ndk = sdk / "ndk" / NDK_VERSION
    (ndk / "nested").mkdir(parents=True)
    (ndk / "source.properties").write_text("Pkg.Desc = Android NDK\nPkg.Revision = " + NDK_VERSION + "\n")
    (ndk / "nested/payload").write_bytes(b"owned synthetic SDK" * 4096)
    tools = sdk / "cmdline-tools/latest"
    tools.mkdir(parents=True)
    (tools / "source.properties").write_text("Pkg.Desc = Android SDK Command-line Tools\nPkg.Revision = 12.0\n")
    (sdk / "licenses").mkdir()
    (sdk / "licenses/synthetic").write_text("owned fixture license")
    (sdk / ".knownPackages").write_text("owned SDK metadata")
    foreign = tmp_path / "protected-python-fixture"
    foreign.write_bytes(b"must_be_preserved")
    (ndk / "outside-link").symlink_to(foreign)
    monkeypatch.setattr(mod, "SDK_ROOT", sdk)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda _: sdk_fixture_capacity(sdk))
    return sdk, foreign


def test_real_unprivileged_sdk_contents_keep_nonwritable_parent_and_root_identities(sdk_tree, request):
    sdk, foreign = sdk_tree
    sdk.parent.chmod(0o555)  # Arrange only this newly owned test fixture.
    descriptor, before = mod.storage.literal_directory_fd(sdk)
    os.close(descriptor)
    cap = {}
    try:
        assert not os.access(sdk.parent, os.W_OK, effective_ids=True)
        assert os.access(sdk, os.W_OK | os.X_OK, effective_ids=True)
        mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), lambda: None)
        descriptor, after = mod.storage.literal_directory_fd(sdk, before)
        os.close(descriptor)
        assert before == after and not list(sdk.iterdir()) and foreign.read_bytes() == b"must_be_preserved"
        assert cap["root_preserved"] and cap["removed_children"] == 4 and cap["capture_removed"]
        assert all(row["status"] == "removed" for row in cap["candidates"])
        assert all("rows" not in row for row in cap["candidates"])
        request.node.user_properties.append(("real_sdk_contents_permission", json.dumps({
            "euid": os.geteuid(), "parent_writable": False, "sdk_writable": True, "root_identities_preserved": True,
            "removed_children": cap["removed_children"], "foreign_target_preserved": True,
            "host_capacity_is_model": True, "qualification": False}, sort_keys=True)))
    finally:
        sdk.parent.chmod(0o755)  # Test-owned permission setup only; SDK code never changes modes.


@pytest.mark.parametrize("case,code", [
    ("hardlink", "sdk_owner_or_device_unverified"), ("foreign_owner", "sdk_owner_or_device_unverified"),
    ("foreign_gid", "sdk_owner_or_device_unverified"), ("nonwritable_directory", "sdk_directory_not_writable"),
    ("sticky_root", "sdk_root_owner_unverified"), ("root_permission", "sdk_directory_not_writable"),
    ("special_file", "sdk_top_child_type_rejected"), ("pending_capture", "sdk_pending_capture_rejected"),
    ("insufficient", "unused_sdk_capacity_insufficient"),
])
def test_sdk_contents_preflight_refuses_without_any_deletion(monkeypatch, sdk_tree, case, code):
    sdk, foreign = sdk_tree
    ndk = sdk / "ndk" / NDK_VERSION
    permissions = None
    if case == "hardlink":
        os.link(ndk / "nested/payload", sdk.parent.parent / "external-hardlink")
    elif case in {"foreign_owner", "foreign_gid"}:
        actual = mod.os.stat
        def changed(*args, **kwargs):
            info = actual(*args, **kwargs)
            if args[0] == "payload" and kwargs.get("dir_fd") is not None:
                fields = {key: getattr(info, key) for key in dir(info) if key.startswith("st_")}
                fields["st_uid" if case == "foreign_owner" else "st_gid"] += 100
                return SimpleNamespace(**fields)
            return info
        monkeypatch.setattr(mod.os, "stat", changed)
    elif case == "nonwritable_directory":
        permissions = ndk / "nested"
        permissions.chmod(0o555)
    elif case == "sticky_root":
        permissions = sdk
        permissions.chmod(0o1755)
    elif case == "root_permission":
        permissions = sdk
        permissions.chmod(0o555)
    elif case == "special_file":
        os.mkfifo(sdk / "owned-fifo")
    elif case == "pending_capture":
        (sdk / ".costflow-sdk-capture-999").mkdir()
    elif case == "insufficient":
        monkeypatch.setattr(mod.shutil, "disk_usage", lambda _: SimpleNamespace(free=8 * mod.GIB))
    def forbidden(*args, **kwargs):
        pytest.fail("preflight called recursive deletion")
    forbidden.avoids_symlink_attacks = True
    monkeypatch.setattr(mod.shutil, "rmtree", forbidden)
    try:
        with pytest.raises(mod.Blocked, match="^" + code + "$"):
            mod.reclaim_sdk_contents({}, time.monotonic() + 10, (), lambda: None)
        assert (ndk / "nested/payload").exists() and foreign.read_bytes() == b"must_be_preserved"
        assert not (sdk / ".costflow-sdk-capture-123").exists()
    finally:
        if permissions is not None:
            permissions.chmod(0o755)


@pytest.mark.parametrize("ancestor", ["sdk", "android", "base"])
def test_sdk_ancestor_symlink_is_refused_before_content_mutation(monkeypatch, sdk_tree, ancestor):
    sdk, foreign = sdk_tree
    target = {"sdk": sdk, "android": sdk.parent, "base": sdk.parent.parent}[ancestor]
    relocated = target.with_name(target.name + "-relocated")
    target.rename(relocated)
    target.symlink_to(relocated, target_is_directory=True)
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda _: SimpleNamespace(free=mod.CAPACITY_TARGET - 4096))
    with pytest.raises((mod.Blocked, OSError, ValueError)):
        mod.reclaim_sdk_contents({}, time.monotonic() + 10, (), lambda: None)
    assert (sdk / "ndk" / NDK_VERSION / "nested/payload").exists()


@pytest.mark.parametrize("mutation", ["child_replacement", "ancestor_inode", "unknown_after_inventory", "captured_inventory"])
def test_sdk_contents_rebinds_capture_and_preserves_changed_payloads(monkeypatch, sdk_tree, mutation):
    sdk, foreign = sdk_tree
    cap = {}
    applied = False
    original = sdk.parent.parent / "protected-original"
    def checkpoint():
        nonlocal applied
        if applied:
            return
        if mutation == "captured_inventory" and any(row["status"] == "capture_pending" for row in cap["candidates"]):
            # Change later capacity before capture; streamed aggregate recheck must refuse it.
            (sdk / "ndk" / NDK_VERSION / "nested/payload").write_bytes(b"changed payload remains")
            applied = True
        elif mutation != "captured_inventory" and cap.get("preflight_complete") and not cap.get("capture_name"):
            if mutation == "child_replacement":
                (sdk / ".knownPackages").rename(original)
                (sdk / ".knownPackages").write_text("replacement must remain")
            elif mutation == "ancestor_inode":
                sdk.parent.rename(original)
                sdk.parent.mkdir()
                (original / "sdk").rename(sdk)
            else:
                (sdk / "customer-data").mkdir()
            applied = True
    with pytest.raises((mod.Blocked, OSError, ValueError)):
        mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), checkpoint)
    assert applied and sdk.exists() and foreign.read_bytes() == b"must_be_preserved"
    if mutation == "child_replacement":
        assert original.is_file()
        assert (sdk / ".knownPackages").read_text() == "replacement must remain"
        assert not cap.get("capture_name")
        assert cap["removed_children"] == 0
    elif mutation == "captured_inventory":
        assert (sdk / cap["capture_name"] / "ndk" / NDK_VERSION / "nested/payload").read_bytes() == b"changed payload remains"
    else:
        assert (sdk / "ndk" / NDK_VERSION / "nested/payload").exists()
        assert not any(path.name.startswith(".costflow") for path in sdk.iterdir())


def test_sdk_inventory_deadline_and_entry_bound_leave_all_files_intact(sdk_tree):
    sdk, _ = sdk_tree
    with pytest.raises(TimeoutError):
        mod.storage.literal_tree_inventory(sdk, deadline=time.monotonic() - 1)
    with pytest.raises(ValueError):
        mod.storage.literal_tree_inventory(sdk, deadline=time.monotonic() + 10, maximum_entries=1)
    assert (sdk / "ndk" / NDK_VERSION / "nested/payload").exists()


def test_same_device_bind_mount_refuses_sdk_contents_before_mutation(monkeypatch, sdk_tree):
    sdk, _ = sdk_tree
    monkeypatch.setattr(mod.storage, "literal_mounts", lambda: [Path("/"), sdk / "ndk"])
    with pytest.raises(mod.Blocked, match="sdk_mount_rejected"):
        mod.reclaim_sdk_contents({}, time.monotonic() + 10, (), lambda: None)
    assert (sdk / "ndk" / NDK_VERSION / "nested/payload").exists()


def test_capacity_finalizer_records_pending_child_without_resuming_cleanup(monkeypatch, sdk_tree):
    sdk, foreign = sdk_tree
    public = sdk.parent.parent / "public"
    public.mkdir()
    descriptor, identities = mod.storage.literal_directory_fd(sdk)
    os.close(descriptor)
    record = {"status": "blocked", "failure": "controller_interrupted", "native_ten_service_qualified": False,
        "capacity_preparation": {"schema": "costflow.ten_cloud_sdk_capacity.v2", "root_ancestor_identities": identities,
            "candidates": [{"name": "ndk", "status": "removal_pending"}]}}
    (public / "summary.json").write_text(json.dumps(record))
    monkeypatch.setattr(mod, "reclaim_sdk_contents", lambda *a: pytest.fail("finalizer resumed deletion"))
    assert mod.capacity_evidence(sdk.parent.parent / "private", public) == 0
    after = json.loads((public / "summary.json").read_text())
    assert after["capacity_preparation"]["pending_children"] == 1 and after["capacity_preparation"]["root_preserved"]
    assert after["failure"] == "controller_interrupted" and foreign.read_bytes() == b"must_be_preserved"
    assert set(path.name for path in public.iterdir()) == {"summary.json"}
    mod.public_receipt(public / "summary.json", {"status": "failed", "native_ten_service_qualified": False})
    assert json.loads((public / "summary.json").read_text())["capacity_preparation"]["pending_children"] == 1


@pytest.mark.parametrize("case", ["success", "wrong_revision", "permission_denied", "threshold_sufficient", "above_sufficient", "target_readback_failed", "rmtree_timeout", "unverified_source", "memory_insufficient", "host_cpu_insufficient", "time_insufficient", "time_narrow", "scan_depth_bound"])
def test_post_bootstrap_preparation_real_tree_and_explicit_host_capacity_models(monkeypatch, root_device_fixture, case):
    tmp_path = root_device_fixture
    sdk = tmp_path / "android/sdk"
    ndk = sdk / "ndk" / NDK_VERSION
    (ndk / "nested").mkdir(parents=True)
    (ndk / "nested/payload").write_bytes(b"owned synthetic SDK" * 4096)
    (ndk / "source.properties").write_text("Pkg.Desc = Android NDK\nPkg.Revision = " +
        ("wrong" if case == "wrong_revision" else NDK_VERSION) + "\n")
    tools = sdk / "cmdline-tools/latest"
    tools.mkdir(parents=True)
    (tools / "source.properties").write_text("Pkg.Desc = Android SDK Command-line Tools\nPkg.Revision = 12.0\n")
    if case == "permission_denied":
        (ndk / "nested").chmod(0o555)
    source, control, private, public, docker_root = (tmp_path / name for name in ("source", "control", "private", "public", "docker"))
    for path in (source, control, private, public, docker_root):
        path.mkdir(mode=0o700)
    (control / "scripts").mkdir()
    monkeypatch.setattr(mod, "__file__", str(control / "scripts/ten_service_cloud_ci.py"))
    monkeypatch.setattr(mod, "SDK_ROOT", sdk)
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("CF_BOOTSTRAP_COMPLETED", "true")
    monkeypatch.setenv("ImageOS", "ubuntu24")
    monkeypatch.setenv("ImageVersion", "20260927.320.1")
    monkeypatch.setenv("CF_TEN_ABSOLUTE_DEADLINE", str(time.monotonic() + 1300))
    if case == "time_insufficient":
        monkeypatch.setenv("CF_TEN_ABSOLUTE_DEADLINE", str(time.monotonic() + 1160))
    elif case == "time_narrow":
        monkeypatch.setenv("CF_TEN_ABSOLUTE_DEADLINE", str(time.monotonic() + 1195))
    monkeypatch.setattr(mod, "verify_source", lambda *a: None)
    monkeypatch.setattr(mod.subprocess, "check_output", lambda *a, **kw: "e" * 40)
    def docker_info(argv, **kw):
        assert case != "time_insufficient", "time refusal reached Docker"
        kw["stdout"].write(json.dumps({"Driver": "overlay2", "NCPU": 1 if case == "host_cpu_insufficient" else 2,
            "MemTotal": 3 * mod.GIB if case == "memory_insufficient" else 6 * mod.GIB,
            "DockerRootDir": str(docker_root)}).encode())
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(mod.subprocess, "run", docker_info)
    limits = []
    monkeypatch.setattr(mod.resource, "setrlimit", lambda kind, pair: limits.append((kind, pair)))
    sufficient = case in {"threshold_sufficient", "above_sufficient"}
    free = mod.CAPACITY_TARGET + (4096 if case == "above_sufficient" else 0)
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda _: SimpleNamespace(free=free) if sufficient else
        sdk_fixture_capacity(sdk, fail_readback=case == "target_readback_failed"))
    if sufficient:
        monkeypatch.setattr(mod, "reclaim_sdk_contents", lambda *a: pytest.fail("sufficient capacity opened SDK"))
    if case == "scan_depth_bound":
        monkeypatch.setattr(mod, "SDK_SCAN_MAX_DEPTH", 0)
    if case == "rmtree_timeout":
        def slow_rmtree(*args, **kwargs):
            mod.signal.setitimer(mod.signal.ITIMER_REAL, 0.01)
            time.sleep(0.05)
            pytest.fail("recursive cleanup escaped alarm deadline")
        slow_rmtree.avoids_symlink_attacks = True
        monkeypatch.setattr(mod.shutil, "rmtree", slow_rmtree)
    review = {"CF_SOURCE_SHA": mod.SDK_UNUSED_SOURCE[0], "CF_SOURCE_TREE": mod.SDK_UNUSED_SOURCE[1], "CF_CONSTRUCTION_SHA": "c" * 40}
    if case == "unverified_source":
        review["CF_SOURCE_SHA"] = "a" * 40
    old_alarm = mod.signal.getsignal(mod.signal.SIGALRM)
    try:
        result = mod.prepare_capacity(source, private, public, review)
        record = json.loads((public / "summary.json").read_text())
        cap = record["capacity_preparation"]
        assert limits == ([] if case == "time_insufficient" else [(resource.RLIMIT_AS, (256 * mod.MIB, 256 * mod.MIB))])
        assert mod.signal.getsignal(mod.signal.SIGALRM) == old_alarm and mod.signal.getitimer(mod.signal.ITIMER_REAL) == (0.0, 0.0)
        assert not (private / "early-docker-config").exists() and not record["native_ten_service_qualified"]
        assert cap["bootstrap_completed"] and cap["planning_target_bytes"] == 20 * mod.GIB + 64 * mod.MIB
        assert record["production_calls"] == 0 and set(path.name for path in public.iterdir()) == {"summary.json"}
        if sufficient:
            assert result == 0 and cap["reclamation_required"] is False and cap["selected"] == []
        elif case in {"success", "wrong_revision", "time_narrow"}:
            assert result == 0 and not list(sdk.iterdir()) and cap["root_preserved"] and cap["removed_children"] == 2
            assert 0 < cap["sdk_preparation_budget_seconds"] <= (14 if case == "time_narrow" else 109)
        else:
            assert result == 1 and record["failure"] == {"unverified_source": "sdk_unused_source_unverified",
                "memory_insufficient": "early_host_memory_insufficient", "host_cpu_insufficient": "early_host_cpu_insufficient",
                "time_insufficient": "early_capacity_time_insufficient",
                "scan_depth_bound": "sdk_scan_depth_bound",
                "permission_denied": "sdk_directory_not_writable", "target_readback_failed": "sdk_reclaim_readback_insufficient", "rmtree_timeout": "early_capacity_inventory_deadline"}[case]
            assert cap["removed_children"] == (2 if case == "target_readback_failed" else 0)
            if case == "rmtree_timeout":
                assert cap["pending_children"] == 1 and cap["root_preserved"] and cap["error_class"] == "TimeoutError"
                assert cap["failed_operation"] == "delete" and cap["sdk_cleanup"]["complete"] is False
                assert record["cleanup"]["complete"] is False
                assert record["cleanup"]["stages"]["images_containers"]["complete"] is True
            entry = record["capacity_observations"]["entry"]
            assert record["failed_stage"] == "capacity_preparation" and type(entry["root_available_bytes"]) is int
            assert entry["root_required_bytes"] == mod.CAPACITY_TARGET and entry["seconds_required"] == 1170
            if case == "memory_insufficient":
                assert entry["available_memory_bytes"] == 3 * mod.GIB and entry["required_memory_bytes"] == 4544 * mod.MIB
            if case == "host_cpu_insufficient":
                assert entry["host_cpu_millicores"] == 1000 and entry["host_cpu_required_millicores"] == 2000
    finally:
        if case == "permission_denied":
            (ndk / "nested").chmod(0o755)


@pytest.mark.parametrize("family", ["emulator", "tools", "other-sdk-content", ".temp", "cmake/4.1.2.7", "cmdline-tools/another-version"])
def test_sdk_all_unused_families_are_classification_only_and_contents_are_never_read(monkeypatch, sdk_tree, family):
    sdk, foreign = sdk_tree
    package = sdk / family
    package.mkdir(parents=True)
    (package / "package.xml").write_text("malformed fixture XML; no semantic gate")
    (package / "source.properties").write_text("unknown fixture; no semantic gate")
    outside = sdk.parent / "android-sibling"
    outside.write_bytes(b"outside SDK scope")
    original_open, original_read = os.open, Path.read_text
    def metadata_open(path, flags, *args, **kwargs):
        descriptor = original_open(path, flags, *args, **kwargs)
        assert stat.S_ISDIR(os.fstat(descriptor).st_mode), "SDK cleanup opened file contents"
        return descriptor
    def metadata_read(path, *args, **kwargs):
        assert not path.is_relative_to(sdk), "SDK cleanup read file contents"
        return original_read(path, *args, **kwargs)
    monkeypatch.setattr(os, "open", metadata_open)
    monkeypatch.setattr(Path, "read_text", metadata_read)
    cap = {}
    mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (outside,), lambda: None)
    assert not list(sdk.iterdir()) and outside.read_bytes() == b"outside SDK scope"
    assert foreign.read_bytes() == b"must_be_preserved" and cap["snapshot_complete"]
    assert any(row["name"] == family.split("/")[0] for row in cap["candidates"])



def test_sdk_empty_root_has_distinct_reason_and_complete_metadata(monkeypatch, root_device_fixture):
    sdk = root_device_fixture / "android/sdk"
    sdk.mkdir(parents=True)
    monkeypatch.setattr(mod, "SDK_ROOT", sdk)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    cap, checkpoints = {}, []
    with pytest.raises(mod.Blocked, match="^sdk_empty$"):
        mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), lambda: checkpoints.append(json.loads(json.dumps(cap))))
    assert cap["snapshot_complete"] and cap["children_count_exact"] and cap["children_count"] == 0
    assert cap["candidates"] == [] and cap["removed_children"] == 0 and cap["root_preserved"]
    assert checkpoints[-1]["root_identity"]["inode"] == sdk.stat().st_ino and not list(sdk.iterdir())


def test_sdk_literal_top_links_and_escaped_names_do_not_follow_targets(monkeypatch, sdk_tree, tmp_path, capsys):
    sdk, foreign = sdk_tree
    cross_device = tmp_path / "protected-other-device"
    cross_device.write_bytes(b"other-device target remains")
    link = sdk / 'unrecognized\n"literal\\name'
    link.symlink_to(cross_device)
    (sdk / "platforms").symlink_to(sdk.parent, target_is_directory=True)
    (sdk / "ordinary-file").write_bytes(b"owned ordinary rebuildable contents")
    monkeypatch.setattr(os, "readlink", lambda *a, **kw: pytest.fail("SDK cleanup read symlink targets"))
    cap = {}
    mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), lambda: None)
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 and lines[0].startswith("CostFlow SDK metadata: ")
    observed = json.loads(lines[0].removeprefix("CostFlow SDK metadata: "))
    hashed = hashlib.sha256()
    for row in observed["candidates"]:
        hashed.update(json.dumps({key: value for key, value in row.items() if key != "status"},
            sort_keys=True, separators=(",", ":")).encode() + b"\n")
    assert observed["observed_metadata_sha256"] == hashed.hexdigest()
    assert any(row["name"] == link.name and row["identity"][1] == "l" for row in observed["candidates"])
    assert not list(sdk.iterdir()) and cross_device.read_bytes() == b"other-device target remains"
    assert foreign.read_bytes() == b"must_be_preserved" and cap["removed_children"] == 7


@pytest.mark.parametrize("bound", ["count", "serialized_metadata"])
def test_sdk_metadata_bounds_refuse_before_capture_and_preserve_complete_literal_names(monkeypatch, sdk_tree, bound):
    sdk, _ = sdk_tree
    names = [f"owned-{index:02}" for index in range(mod.SDK_TOP_ENTRIES + 1)] if bound == "count" else [
        f"{index:02}-" + "界" * 80 for index in range(24)]
    for name in names:
        (sdk / name).mkdir()
    cap = {}
    with pytest.raises(mod.Blocked, match="^sdk_metadata_bound$"):
        mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), lambda: None)
    assert cap["snapshot_complete"] is False and cap["removed_children"] == 0
    assert len(json.dumps(cap, ensure_ascii=True).encode()) < mod.SDK_METADATA_LIMIT
    assert all((sdk / name).is_dir() for name in names) and not cap.get("capture_name")
    assert all(row["name"] in names + ["ndk", "cmdline-tools", "licenses", ".knownPackages"] for row in cap["candidates"])
    assert cap["children_count_exact"] == (bound != "count")


def test_sdk_real_other_device_root_is_refused_without_mutation(monkeypatch, tmp_path, request):
    fixture = tmp_path
    if fixture.stat().st_dev == Path("/").stat().st_dev and Path("/tmp").stat().st_dev != Path("/").stat().st_dev:
        fixture = Path(tempfile.mkdtemp(prefix="costflow-sdk-other-device-fixture-", dir="/tmp"))
    sdk = fixture / "android/sdk"
    sdk.mkdir(parents=True)
    payload = sdk / "owned-payload"
    payload.write_bytes(b"retain different-device SDK")
    if sdk.stat().st_dev == Path("/").stat().st_dev:
        pytest.skip("no existing writable other-device fixture root")
    monkeypatch.setattr(mod, "SDK_ROOT", sdk)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    cap = {}
    with pytest.raises(mod.Blocked, match="^sdk_root_rejected$"):
        mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), lambda: None)
    assert payload.read_bytes() == b"retain different-device SDK" and cap["removed_children"] == 0
    request.node.user_properties.append(("real_other_device_refusal", json.dumps({
        "root_device": Path("/").stat().st_dev, "fixture_device": sdk.stat().st_dev, "mutation": False})))


def test_sdk_descendant_other_device_metadata_is_refused_before_mutation(monkeypatch, sdk_tree):
    sdk, _ = sdk_tree
    actual = mod.os.stat
    def changed(*args, **kwargs):
        info = actual(*args, **kwargs)
        if args[0] == "payload" and kwargs.get("dir_fd") is not None:
            fields = {key: getattr(info, key) for key in dir(info) if key.startswith("st_")}
            fields["st_dev"] += 1
            return SimpleNamespace(**fields)
        return info
    monkeypatch.setattr(mod.os, "stat", changed)
    cap = {}
    with pytest.raises(mod.Blocked, match="^sdk_owner_or_device_unverified$"):
        mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), lambda: None)
    assert cap["scan_failure"]["device"] != sdk.stat().st_dev and cap["removed_children"] == 0
    assert not cap.get("capture_name")


@pytest.mark.parametrize("mutation", ["mode", "inode", "symlink"])
def test_sdk_capture_full_identity_rebind_refuses_changed_private_bucket(monkeypatch, sdk_tree, mutation):
    sdk, foreign = sdk_tree
    cap, applied = {}, False
    def checkpoint():
        nonlocal applied
        if applied or not cap.get("capture_name"):
            return
        bucket = sdk / cap["capture_name"]
        if mutation == "mode":
            bucket.chmod(0o755)
        else:
            bucket.rename(sdk / "protected-capture-original")
            if mutation == "inode":
                bucket.mkdir(mode=0o700)
            else:
                bucket.symlink_to(sdk.parent, target_is_directory=True)
        applied = True
    with pytest.raises(mod.Blocked, match="^sdk_capture_identity_changed$"):
        mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), checkpoint)
    assert applied and cap["removed_children"] == 0 and (sdk / "ndk" / NDK_VERSION / "nested/payload").exists()
    assert foreign.read_bytes() == b"must_be_preserved"


def test_sdk_insufficient_credit_records_snapshot_and_preflight_without_mutation(monkeypatch, sdk_tree):
    sdk, _ = sdk_tree
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda _: SimpleNamespace(free=8 * mod.GIB))
    cap, snapshots = {}, []
    with pytest.raises(mod.Blocked, match="^unused_sdk_capacity_insufficient$"):
        mod.reclaim_sdk_contents(cap, time.monotonic() + 10, (), lambda: snapshots.append(json.loads(json.dumps(cap))))
    assert snapshots[-1]["preflight_complete"] and cap["snapshot_complete"]
    assert cap["conservative_reclaim_bytes"] > 0 and cap["removed_children"] == 0 and not cap.get("capture_name")


def test_sdk_deadline_before_capture_preserves_payloads_and_roots(sdk_tree):
    sdk, _ = sdk_tree
    cap = {}
    with pytest.raises(mod.Blocked, match="^sdk_cleanup_deadline_or_reserve$"):
        mod.reclaim_sdk_contents(cap, time.monotonic() - 1, (), lambda: None)
    assert cap["root_identity"]["inode"] == sdk.stat().st_ino and cap["removed_children"] == 0
    assert (sdk / "ndk" / NDK_VERSION / "nested/payload").exists() and not cap.get("capture_name")



def test_capacity_requires_successful_bootstrap_marker_before_any_Docker_or_SDK_read(monkeypatch, tmp_path):
    monkeypatch.delenv("CF_BOOTSTRAP_COMPLETED", raising=False)
    monkeypatch.setattr(mod, "early_docker_info", lambda *a: pytest.fail("missing bootstrap reached Docker"))
    with pytest.raises(mod.Blocked, match="post_bootstrap_capacity_required"):
        mod.prepare_capacity(tmp_path, tmp_path, tmp_path, {})


def test_public_diagnostic_does_not_echo_arbitrary_text_paths_or_non_numeric_values(capsys):
    mod.public_diagnostic({"status": "failed", "failure": "private://fixture-secret\nraw output",
        "failed_stage": "preflight\nprivate_output", "cleanup": {"status": "complete"},
        "capacity_observations": {"entry": {"root_available_bytes": 13146099712,
            "root_deficit_bytes": "fixture_secret", "seconds_remaining": True, "cpu_hierarchy": "raw_output"}}})
    output = capsys.readouterr().out
    assert "root_available_bytes=13146099712" in output and "reason=unavailable" in output
    assert "fixture" not in output and "raw" not in output and output.count("\n") == 1


@pytest.mark.parametrize("reason,expected", [
    ("ten_service_stage_deadline", "ten_service_stage_deadline"),
    ("docker:command_rejected", "docker_command_rejected"),
    ("ten_service_health_timeout_kong", "ten_service_health_timeout_kong"),
    ("private_identifier_token", "runtime_contract_failure_unavailable"),
    ("ten_service_private_identifier_token", "runtime_contract_failure_unavailable"),
    ("private://business-token\nraw exception", "runtime_contract_failure_unavailable"),
])
def test_runtime_reason_must_be_fixed_reviewed_source_identifier(reason, expected):
    assert mod.source_reason_code(ROOT, reason) == expected


def test_every_fixed_runtime_reason_is_idempotent_across_two_reductions(monkeypatch):
    codes = set()
    for relative in (mod.SOURCE_EXECUTOR, 'scripts/real_auth_recovery.py', 'scripts/real_auth_stack.py',
        'scripts/real_auth_rehearsal.py', 'scripts/phase9_synthetic_migration_rehearsal.py', 'scripts/ten_service_cloud_ci.py'):
        codes.update(node.value for node in ast.walk(ast.parse((ROOT / relative).read_bytes()))
            if isinstance(node, ast.Constant) and type(node.value) is str and len(node.value) <= 80
            and mod.public_code(node.value.replace(':', '_'), None) is not None)
    assert 'docker:command_rejected' in codes and len(codes) > 100
    # AST parsing is pure and its trees are read-only here. Cache just the parser
    # in this exhaustive test; every reduction still reads/verifies real files.
    parse, walk, parsed, walked = mod.ast.parse, mod.ast.walk, {}, {}
    def cached_parse(raw):
        if raw not in parsed:
            parsed[raw] = parse(raw)
        return parsed[raw]
    def cached_walk(tree):
        if tree not in walked:
            walked[tree] = tuple(walk(tree))
        return iter(walked[tree])
    monkeypatch.setattr(mod.ast, 'parse', cached_parse)
    monkeypatch.setattr(mod.ast, 'walk', cached_walk)
    for code in sorted(codes):
        first = mod.source_reason_code(ROOT, code)
        assert first == code.replace(':', '_'), code
        assert mod.source_reason_code(ROOT, first) == first, code
    for code in ('ten_service_health_timeout_kong', 'path:declarative_file'):
        first = mod.source_reason_code(ROOT, code)
        assert first != 'runtime_contract_failure_unavailable'
        assert mod.source_reason_code(ROOT, first) == first


def test_original_start_classifications_survive_receipt_recovery_and_public_reductions(capsys):
    value = {'stage': 'db_start', 'exception_type': 'RehearsalBlocked', 'reason': 'docker:command_rejected',
        'command': {'operation': 'start', 'exit_code': 1, 'captured_bytes': 257,
            'codes': ['oci_runtime_create_failed', 'permission_denied'], 'os_error_numbers': [13, True, -1, 9999],
            'classified_bytes': 257, 'classification_limit_bytes': 16384, 'classification_truncated': False,
            'stderr': 'password=private-secret /private/path'}}
    first = mod.runtime_failure_metadata(ROOT, value)
    second = mod.runtime_evidence_diagnostics(ROOT, {'failure_diagnostic': first})
    third = mod.runtime_evidence_diagnostics(ROOT, second)
    assert third['failure_diagnostic'] == first
    assert first['reason'] == 'docker_command_rejected'
    assert first['command']['codes'] == ['oci_runtime_create_failed', 'permission_denied']
    assert first['command']['os_error_numbers'] == [13]
    mod.public_diagnostic({'status': 'failed', 'runtime_evidence': third})
    output = capsys.readouterr().out
    assert 'command_exit_code=1' in output and 'command_code=oci_runtime_create_failed' in output
    assert 'command_os_error=13' in output and 'private' not in output and 'private' not in json.dumps(third)


def test_runtime_reason_catalog_missing_source_stays_fixed_without_echoing_paths(tmp_path):
    assert mod.source_reason_code(tmp_path, "ten_service_stage_deadline") == "runtime_reason_source_unavailable"


def test_runtime_failure_and_terminal_codes_survive_private_receipt_reduction_without_secrets(tmp_path, capsys):
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.private, owner.source = tmp_path, ROOT
    (tmp_path / "runtime").mkdir(mode=0o700)
    path = tmp_path / "runtime/receipt.json"
    path.write_text(json.dumps({"status": "failed", "failure": "docker:command_rejected",
        "terminal_failure": "ten_service_sampler_terminal", "exception_type": "OperationalError",
        "elapsed_seconds": 4.0, "cleanup": {"complete": False},
        "private_password": "private_identifier_token", "readback": {"business_row": "never_publish"},
        "resource_samples": [{"elapsed_seconds": 0, "root_available_bytes": 13 * mod.GIB, "available_memory_bytes": 6 * mod.GIB},
            {"elapsed_seconds": 1, "root_available_bytes": 12 * mod.GIB, "available_memory_bytes": 5 * mod.GIB}]}))
    metadata = owner.runtime_metadata()
    assert metadata["failure"] == "docker_command_rejected" and metadata["terminal_failure"] == "ten_service_sampler_terminal"
    assert metadata["exception_type"] == "OperationalError" and metadata["resource_sampling"]["count"] == 2
    assert metadata["resource_sampling"]["minimum_root_available_bytes"] == 12 * mod.GIB
    mod.public_diagnostic({"status": "failed", "failure": "ten_service_runtime_failed", "failed_stage": "current_ten_service_runtime",
        "failed_substage": "frozen_executor", "runtime_evidence": metadata, "cleanup": {"status": "cleanup_incomplete", "errors": ["cleanup_deadline"]}})
    output = capsys.readouterr().out
    assert "runtime_failure=docker_command_rejected" in output and "runtime_terminal_failure=ten_service_sampler_terminal" in output
    assert "cleanup_reason=cleanup_deadline" in output and "failed_substage=frozen_executor" in output
    assert "private_identifier" not in json.dumps(metadata) and "never_publish" not in json.dumps(metadata) and str(tmp_path) not in output
    record = json.loads(path.read_text())
    record["failure"] = "ten_service_private_identifier_token"
    record["terminal_failure"] = "private_identifier_token"
    record["exception_type"] = ["private_identifier_token"]
    path.write_text(json.dumps(record))
    after = owner.runtime_metadata()
    assert after["failure"] == after["terminal_failure"] == "runtime_contract_failure_unavailable"
    assert after["exception_type"] == "exception_unavailable" and "private_identifier_token" not in json.dumps(after)


def test_runtime_structured_diagnostics_reduce_all_private_fields_and_keep_official_exception_types(tmp_path, capsys):
    value = {"stage": "db_seed_schema", "exception_type": "DuplicateFunction", "reason": "database_exception",
        "sqlstate": "42723", "errno": 13, "exit_code": 1, "http_status": 403,
        "message": "postgresql://synthetic:private-secret@127.0.0.1/db", "Authorization": "Bearer private-token",
        "source_frames": [{"file": "phase9_synthetic_api_rehearsal.py", "line": 812, "private": "private-token"},
            {"file": "/workspace/private-secret.py", "line": 1}],
        "command": {"operation": "exec", "exit_code": 1, "captured_bytes": 123, "argv": ["private-secret"]}}
    reduced = mod.runtime_failure_metadata(ROOT, value)
    assert reduced["stage"] == "db_seed_schema" and reduced["exception_type"] == "DuplicateFunction"
    assert reduced["sqlstate"] == "42723" and reduced["errno"] == 13 and reduced["exit_code"] == 1
    assert reduced["source_frames"] == [{"file": "phase9_synthetic_api_rehearsal.py", "line": 812}]
    assert reduced["command"] == {"operation": "exec", "exit_code": 1, "captured_bytes": 123}
    assert "private" not in json.dumps(reduced)
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.private, owner.source = tmp_path, ROOT
    (tmp_path / "runtime").mkdir(mode=0o700)
    record = {"status": "failed", "cleanup": {"complete": False}, "failure_diagnostic": value,
        "container_diagnostics": [{"service": "db", "scope": "owned_synthetic_only", "exit_code": 1,
            "log_summary": {"codes": ["permission_denied"], "captured_bytes": 120, "capture_limit": None,
                "message": "password=private-secret Authorization: Bearer private-token"}}]}
    (tmp_path / "runtime/receipt.json").write_text(json.dumps(record))
    metadata = owner.runtime_metadata()
    assert metadata["failure_diagnostic"] == reduced and "private" not in json.dumps(metadata)
    mod.public_diagnostic({"status": "failed", "runtime_evidence": metadata})
    output = capsys.readouterr().out
    assert "runtime_failure_diagnostic_stage=db_seed_schema" in output and "exception_type=DuplicateFunction" in output
    assert "sqlstate=42723" in output and "private" not in output


@pytest.mark.parametrize("field,value", [("stage", ["private-secret"]), ("stage", "private_secret"),
    ("exception_type", ["private-secret"]), ("exception_type", "PrivateSecret"), ("sqlstate", "private-secret"),
    ("errno", True), ("exit_code", 1000000), ("command", {"operation": ["private-secret"]}),
    ("command", {"operation": "start", "codes": ["private-secret", None, ["private-secret"]],
        "os_error_numbers": ["private-secret", True, -13, 9999], "classification_truncated": "private-secret",
        "classified_bytes": -1, "classification_limit_bytes": 1000000}),
    ("source_frames", [{"file": ["private-secret"], "line": 1}])])
def test_runtime_diagnostic_malformed_types_fail_closed_without_echo(field, value):
    diagnostic = {"stage": "db_ready", "exception_type": "OperationalError", "reason": "database_exception"}
    diagnostic[field] = value
    reduced = mod.runtime_failure_metadata(ROOT, diagnostic)
    assert "private" not in json.dumps(reduced) and "1000000" not in json.dumps(reduced)


def test_runtime_source_frame_read_failure_never_masks_original_diagnostic(monkeypatch):
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, "private-secret")))
    value = {"stage": "worker_import", "exception_type": "IntegrityError", "reason": "database_exception",
        "sqlstate": "23505", "source_frames": [{"file": "business_api/postgres_repository.py", "line": 123}]}
    result = mod.runtime_failure_metadata(ROOT, value)
    assert result["sqlstate"] == "23505" and result["exception_type"] == "IntegrityError"
    assert result["source_frames"] == [] and "private-secret" not in json.dumps(result)


@pytest.mark.parametrize("error", [PermissionError(13, "private-secret"), KeyError("private-secret"), ValueError("private-secret")])
def test_recovery_entry_failure_keeps_original_runtime_cause_and_recovery_exception(monkeypatch, tmp_path, error):
    private, public = tmp_path / "private", tmp_path / "public"
    private.mkdir(mode=0o700)
    public.mkdir(mode=0o700)
    previous = {"stage": "db_seed_schema", "exception_type": "UndefinedTable", "reason": "database_exception", "sqlstate": "42P01"}
    (public / "summary.json").write_text(json.dumps({"failure": "ten_service_runtime_failed", "runtime_evidence": {
        "failure_diagnostic": previous, "private": "private-secret"}}))
    original_require = mod.require
    def modeled_host_guard(condition, code):
        if code != "hosted_private_root_required":
            original_require(condition, code)
    monkeypatch.setattr(mod, "require", modeled_host_guard)  # No actual hosted or Docker execution.
    monkeypatch.setattr(mod, "inputs", lambda: {})
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setattr(mod, "recover", lambda *a: (_ for _ in ()).throw(error))
    assert mod.main(["--recover", "--source-dir", str(ROOT), "--private-dir", str(private), "--public-dir", str(public)]) == 2
    record = json.loads((public / "summary.json").read_text())
    assert record["runtime_evidence"]["failure_diagnostic"]["sqlstate"] == "42P01"
    diagnostic = record["runtime_evidence"]["recovery_diagnostic"]
    assert diagnostic["stage"] == "owned_recovery" and diagnostic["exception_type"] == type(error).__name__
    if isinstance(error, OSError):
        assert diagnostic["errno"] == 13
    assert record["native_ten_service_qualified"] is False and "private-secret" not in json.dumps(record)


def test_public_phase_resource_numbers_survive_failed_acquisition_and_omit_arbitrary_text(capsys):
    record = {"status": "failed", "failed_stage": "serial_images", "failure": "docker_pull_failed", "failed_substage": "external_image_auth",
        "cleanup": {"status": "cleanup_incomplete", "errors": ["partial_pull_cleanup_unverifiable", "private://raw-token"]},
        "capacity_observations": {"entry": {"root_available_bytes": mod.CAPACITY_TARGET, "host_cpu_millicores": 1000},
            "pg_acquisition": {"count": 2, "minimum_root_available_bytes": 20 * mod.GIB, "minimum_available_memory_bytes": 5 * mod.GIB},
            "serial_acquisition": {"count": 3, "minimum_root_available_bytes": 13 * mod.GIB, "minimum_available_memory_bytes": "private-token"}}}
    mod.public_diagnostic(record)
    output = capsys.readouterr().out
    assert "pg_acquisition_count=2" in output and "serial_acquisition_minimum_root_available_bytes=" + str(13 * mod.GIB) in output
    assert "host_cpu_millicores=1000" in output and "private" not in output and "raw-token" not in output


@pytest.mark.parametrize("elapsed,expected", [(0.25, "serial_acquisition_elapsed_seconds=0.250"),
    (-1, None), (True, None), (float("nan"), None), (float("inf"), None), ("private_identifier_token", None)])
def test_public_phase_time_accepts_only_finite_numeric_readback(capsys, elapsed, expected):
    mod.public_diagnostic({"status": "failed", "capacity_observations": {"serial_acquisition": {"elapsed_seconds": elapsed}}})
    output = capsys.readouterr().out
    assert (expected in output) if expected else "serial_acquisition_elapsed_seconds" not in output
    assert "private_identifier" not in output and "nan" not in output and "inf" not in output


@pytest.mark.parametrize("case", ["exit_failure", "output_bound", "permission", "missing"])
def test_real_owned_cli_fixture_records_only_safe_command_failure_numbers(monkeypatch, tmp_path, capsys, case, request):
    from scripts import real_auth_stack as owners
    binary = tmp_path / "docker"
    if case != "missing":
        binary.write_text("#!" + sys.executable + "\nimport sys\n" + (
            "sys.stdout.write('x'*65536)\n" if case == "output_bound" else
            "sys.stderr.write('private_identifier_token\\n');sys.exit(7)\n"))
        binary.chmod(0o400 if case == "permission" else 0o755)
    original = owners.clean_env()
    monkeypatch.setattr(owners, "clean_env", lambda: original | {"PATH": str(tmp_path)})
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.run_id, owner.phase, owner.deadline = "e" * 32, None, time.monotonic() + 10
    owner.owners, owner.docker_config, owner.observations = owners, tmp_path, {}
    owner.owner = owners.OwnedStack({})
    owner.owner.run_id = owner.run_id
    owner.journal = lambda: None
    if case == "output_bound":
        with pytest.raises(mod.Blocked, match="acquisition_output_bound"):
            owner.command(["docker", "pull", "synthetic-fixture"], timeout=5)
    elif case in {"permission", "missing"}:
        with pytest.raises(PermissionError if case == "permission" else FileNotFoundError):
            owner.command(["docker", "pull", "synthetic-fixture"], timeout=5)
    else:
        result = owner.command(["docker", "pull", "synthetic-fixture"], timeout=5)
        assert result.returncode == 7
    metadata = owner.observations["acquisition_command_failure"]
    assert metadata["operation"] == "docker_pull" and metadata["output_limit_bytes"] == 65536
    if case in {"permission", "missing"}:
        assert metadata["errno"] == (13 if case == "permission" else 2)
    else:
        assert metadata["captured_bytes"] == (65536 if case == "output_bound" else len(b"private_identifier_token\n"))
    mod.public_diagnostic({"status": "failed", "failed_stage": "serial_images", "failure": "docker_pull_failed",
        "capacity_observations": owner.observations})
    assert "private_identifier" not in capsys.readouterr().out and "private_identifier" not in json.dumps(owner.observations)
    assert all(process.poll() is not None for process, _ in owner.owner.processes)
    request.node.user_properties.append(("real_owned_cli_diagnostics", json.dumps({"case": case, "metadata": metadata,
        "real_docker_invocations": 0, "owned_children_reaped": True})))


def test_outer_entry_failure_preserves_typed_previous_capacity_and_fixed_stage(monkeypatch, tmp_path, capsys):
    public, private = tmp_path / "public", tmp_path / "private"
    public.mkdir(mode=0o700)
    private.mkdir(mode=0o700)
    (public / "summary.json").write_text(json.dumps({"capacity_preparation": {"schema": "costflow.ten_cloud_sdk_capacity.v2"},
        "capacity_observations": {"entry": {"root_available_bytes": mod.CAPACITY_TARGET, "seconds_remaining": 1200,
            "private_field": "private_token"}}}))
    monkeypatch.setattr(mod, "inputs", lambda: {})
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    assert mod.main(["--execute", "--source-dir", str(tmp_path), "--private-dir", str(private), "--public-dir", str(public)]) == 2
    record = json.loads((public / "summary.json").read_text())
    assert record["failed_stage"] == "controller_entry" and record["code"] == "hosted_private_root_required"
    assert record["capacity_observations"]["entry"] == {"root_available_bytes": mod.CAPACITY_TARGET, "seconds_remaining": 1200}
    assert "private_token" not in json.dumps(record) and "stage=controller_entry" in capsys.readouterr().out


@pytest.mark.parametrize("failed_key,stage", [("GATE_OUTCOME", "hosted_and_budget_gate"),
    ("CONTROL_CHECKOUT_OUTCOME", "construction_checkout"), ("SOURCE_CHECKOUT_OUTCOME", "source_checkout"),
    ("PYTHON_SETUP_OUTCOME", "python_setup"), ("BOOTSTRAP_OUTCOME", "bootstrap")])
def test_existing_workflow_finalizer_identifies_prerequisite_failure_without_new_wrapper(monkeypatch, tmp_path, failed_key, stage):
    workflow = yaml.load((ROOT / ".github/workflows/ten-service-cloud-rehearsal.yml").read_text(), Loader=yaml.BaseLoader)
    step = next(step for step in workflow["jobs"]["postgres-linux"]["steps"] if step.get("id") == "evidence")
    code = step["run"].split(" <<'PY'\n", 1)[1].split("\nPY", 1)[0]
    public = tmp_path / "costflow-ten-public"
    public.mkdir(mode=0o700)
    (public / "summary.json").write_text(json.dumps({"status": "blocked", "code": "preflight_incomplete", "native_ten_service_qualified": False}))
    keys = ("GATE_OUTCOME", "CONTROL_CHECKOUT_OUTCOME", "SOURCE_CHECKOUT_OUTCOME", "PYTHON_SETUP_OUTCOME",
        "BOOTSTRAP_OUTCOME", "CAPACITY_OUTCOME", "REHEARSAL_OUTCOME")
    for index, key in enumerate(keys):
        monkeypatch.setenv(key, "success" if index < keys.index(failed_key) else "failure" if key == failed_key else "skipped")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    exec(compile(code, "existing_evidence_step", "exec"), {})
    record = json.loads((public / "summary.json").read_text())
    assert record["failed_stage"] == stage and record["code"] == stage + "_failed"
    assert record["status"] == "failed" and record["native_ten_service_qualified"] is False
    assert set(path.name for path in public.iterdir()) == {"summary.json"} and (public / "summary.json").stat().st_size <= mod.PUBLIC_LIMIT


def test_stdlib_only_early_module_starts_under_isolated_no_site_python_and_312_syntax():
    for path in (ROOT / "scripts/ten_service_cloud_ci.py", ROOT / "scripts/storage_lifecycle_audit.py"):
        ast.parse(path.read_text(), feature_version=(3, 12))
    source = (
        "import importlib.util, sys\n"
        "s=importlib.util.spec_from_file_location('costflow_early_fixture',sys.argv[1])\n"
        "m=importlib.util.module_from_spec(s);s.loader.exec_module(m)\n"
        "assert not {'httpx','psycopg','psutil','PySide6'} & set(sys.modules)\n"
        "print('stdlib_early_startup_passed')\n"
    )
    result = subprocess.run(["/usr/bin/python3", "-I", "-S", "-B", "-c", source, str(ROOT / "scripts/ten_service_cloud_ci.py")],
        env={}, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0 and result.stdout == "stdlib_early_startup_passed\n" and result.stderr == ""


def test_real_git_source_binding_rejects_dirty_changed_identity_and_symlink_path(tmp_path):
    source = tmp_path / "source"
    (source / "scripts").mkdir(parents=True)
    executor = source / mod.SOURCE_EXECUTOR
    executor.write_text("# synthetic source binding fixture\n")
    def git(*args):
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=SyntheticFixture",
            "-c", "user.email=fixture@invalid.example", *args], cwd=source, text=True, timeout=10,
            env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}).strip()
    git("init", "--quiet")
    git("add", mod.SOURCE_EXECUTOR)
    git("commit", "--quiet", "-m", "synthetic fixture")
    sha, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
    mod.verify_source(source, sha, tree)
    with pytest.raises(mod.Blocked, match="source_identity_changed"):
        mod.verify_source(source, "0" * 40, tree)
    executor.write_text("# changed synthetic source\n")
    with pytest.raises(mod.Blocked, match="source_identity_changed"):
        mod.verify_source(source, sha, tree)
    linked = tmp_path / "linked-source"
    linked.symlink_to(source, target_is_directory=True)
    with pytest.raises(mod.Blocked, match="source_path_rejected"):
        mod.verify_source(linked, sha, tree)


@pytest.fixture
def env():
    return dict(GITHUB_ACTIONS="true", GITHUB_REPOSITORY="justintanghx/CostFlow", GITHUB_JOB="postgres-linux",
        GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_RUN_ATTEMPT="1", GITHUB_RUN_ID="123",
        RUNNER_ENVIRONMENT="github-hosted", RUNNER_OS="Linux", RUNNER_ARCH="X64",
        CF_SOURCE_SHA="a" * 40, CF_SOURCE_TREE="b" * 40, CF_CONSTRUCTION_SHA="c" * 40,
        CF_ZERO_SPEND_EVIDENCE_SHA256="d" * 64, CF_ZERO_INCREMENTAL_SPEND="true",
        CF_BUDGET_REVIEWED_AT=datetime.now(UTC).isoformat(), CF_INCLUDED_MINUTES="25",
        CF_INCLUDED_ARTIFACT_BYTES=str(2 * mod.MIB))


@pytest.mark.parametrize("key,value", [
    ("RUNNER_ENVIRONMENT", "self-hosted"), ("RUNNER_OS", "Windows"), ("RUNNER_ARCH", "ARM64"),
    ("GITHUB_EVENT_NAME", "push"), ("GITHUB_RUN_ATTEMPT", "2"), ("GITHUB_JOB", "production"),
    ("GITHUB_REPOSITORY", "foreign/CostFlow"), ("CF_ZERO_INCREMENTAL_SPEND", "false"),
    ("CF_INCLUDED_MINUTES", "24"), ("CF_INCLUDED_ARTIFACT_BYTES", "2097151"),
    ("CF_SOURCE_SHA", "$(touch /tmp/never)"), ("CF_CONSTRUCTION_SHA", "main"),
])
def test_manual_hosted_review_guard(env, key, value):
    assert mod.inputs(env)["CF_SOURCE_SHA"] == "a" * 40
    env[key] = value
    with pytest.raises(mod.Blocked):
        mod.inputs(env)


def test_stale_or_naive_owner_cost_review_is_blocked(env):
    for value in ((datetime.now(UTC) - timedelta(hours=2)).isoformat(), "2026-10-05T12:00:00"):
        env["CF_BUDGET_REVIEWED_AT"] = value
        with pytest.raises(mod.Blocked):
            mod.inputs(env)


def test_workflow_is_manual_single_hosted_job_and_bounded_public_only():
    value = yaml.load((ROOT / ".github/workflows/ten-service-cloud-rehearsal.yml").read_text(), Loader=yaml.BaseLoader)
    assert set(value["on"]) == {"workflow_dispatch"} and len(value["on"]["workflow_dispatch"]["inputs"]) == 8
    assert value["permissions"] == {"contents": "read"}
    assert set(value["jobs"]) == {"postgres-linux"}
    job = value["jobs"]["postgres-linux"]
    assert job["runs-on"] == "ubuntu-24.04" and job["timeout-minutes"] == "25"
    assert "services" not in job and "matrix" not in job
    steps = job["steps"]
    assert all(len(step["uses"].split("@")[-1]) == 40 for step in steps if "uses" in step)
    checks = [step for step in steps if step.get("uses", "").startswith("actions/checkout")]
    assert [s["with"]["path"] for s in checks] == ["control", "source"]
    assert all(s["with"]["persist-credentials"] == "false" for s in checks)
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload"))
    assert upload["with"]["retention-days"] == "1"
    assert upload["with"]["path"].splitlines() == ["${{ runner.temp }}/costflow-ten-public/summary.json"]
    early = next(s for s in steps if s.get("id") == "capacity")
    assert "--prepare-capacity" in early["run"] and early["timeout-minutes"] == "2"
    assert steps.index(early) > next(i for i, s in enumerate(steps) if s.get("uses", "").startswith("actions/setup-python"))
    assert steps.index(early) > next(i for i, s in enumerate(steps) if s.get("id") == "bootstrap")
    assert "sudo" not in early["run"]
    assert "--capacity-report" in next(s for s in steps if s.get("id") == "evidence")["run"]
    assert "--recover" in next(s for s in steps if s.get("id") == "evidence")["run"]
    assert steps[-1]["name"].startswith("Require terminal success")
    assert "cap.get('pending_children',0) == 0" in steps[-1]["run"]
    assert "cap['root_after_bytes'] >= 20*1024**3+64*1024**2" in steps[-1]["run"]
    assert "cap['root_preserved'] is True and cap['capture_removed'] is True" in steps[-1]["run"]
    text = (ROOT / ".github/workflows/ten-service-cloud-rehearsal.yml").read_text()
    assert "secrets." not in text and "workflow_dispatch" in text and "self-hosted" not in text


def test_all_embedded_workflow_python_blocks_compile():
    value = yaml.load((ROOT / ".github/workflows/ten-service-cloud-rehearsal.yml").read_text(), Loader=yaml.BaseLoader)
    for step in value["jobs"]["postgres-linux"]["steps"]:
        body = step.get("run", "")
        if " <<'PY'\n" in body:
            compile(body.split(" <<'PY'\n", 1)[1].split("\nPY", 1)[0], step["name"], "exec")


def test_bound_recipe_keeps_shipping_command_without_mirror_or_tls_exception():
    raw = (ROOT / "business_api/Dockerfile").read_text()
    lock = json.loads((ROOT / "business_api/build-lock.json").read_bytes())
    manifest = (ROOT / "business_api/base-image.manifest.json").read_bytes()
    output = mod.recipe(raw, "python@" + lock["base_image"]["digest"], "b" * 32,
                        base_lock=lock, base_manifest=manifest)
    assert output.startswith("FROM python@sha256:")
    assert raw.split("\n", 1)[1] in output
    assert "PIP_ONLY_BINARY=:all:" in output and "https://pypi.org/simple" in output
    assert "trusted-host" not in output and "PIP_CERT" not in output
    with pytest.raises(mod.Blocked):
        mod.recipe("FROM python:3.13\nFROM foreign:latest\n", "unused", "b" * 32)


def test_owned_image_graph_deletes_children_and_preserves_baseline():
    images = {"child": {"Parent": "parent"}, "parent": {"Parent": "baseline"}}
    assert mod.image_removal_order(images, {"baseline"}) == ["child", "parent"]
    with pytest.raises(mod.Blocked, match="baseline"):
        mod.image_removal_order(images, {"parent"})
    with pytest.raises(mod.Blocked, match="cycle"):
        mod.image_removal_order({"a": {"Parent": "b"}, "b": {"Parent": "a"}}, set())
    with pytest.raises(mod.Blocked, match="unbound"):
        mod.image_removal_order({"a": {"Parent": "foreign"}}, set())


@pytest.mark.parametrize("service", ["business_api", "admin_service", "ai_gateway"])
def test_actual_build_adapter_emits_bounded_shipping_recipe_and_current_labels(tmp_path, env, service):
    from scripts import phase9_synthetic_api_rehearsal as rt
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.source, owner.review, owner.rt, owner.run_id = ROOT, mod.inputs(env), rt, "e" * 32
    context = tmp_path / "context"
    context.mkdir()
    if service != "business_api":
        (context / service).mkdir()
    calls = []
    owner.context = lambda *a: context
    def file(path, raw):
        path.write_bytes(raw)
        return path
    owner.file = file
    owner.docker = lambda *a, **k: calls.append((a, k)) or ""
    image = {"Id": "sha256:" + "f" * 64, "Size": 200 * mod.MIB, "Config": {"Labels": {mod.LABEL: owner.run_id}}}
    owner.inspect = lambda kind, target, absent=False: None if absent else image if kind == "image" else {"State": {"Running": False, "ExitCode": 0, "OOMKilled": False}}
    owner.helper = lambda *a, **k: ("0" * 64, '[["fastapi", "0.115.6"]]')
    owner.remove_helper = lambda *a: calls.append(("helper_removed", {}))
    lock = json.loads((ROOT / service / "build-lock.json").read_bytes())
    base = "python@" + lock["base_image"]["digest"]
    result = owner.build(service, base, "2" * 64)
    build = calls[0][0]
    assert build[0] == "build" and "--memory" in build and build[build.index("--memory") + 1] == "1024m"
    assert "--memory-swap" in build and "--cpu-quota" in build and "--pull=false" in build
    assert "--no-cache" in build and "--quiet" in build and "--force-rm" in build
    bound = (context / "Dockerfile.bound").read_text()
    assert next(line for line in bound.splitlines() if line.startswith("FROM ")) == "FROM " + base
    assert result["source_commit"] == env["CF_SOURCE_SHA"] and result["declared_volumes"] == []
    assert result["dependency_inventory_sha256"] == rt.smoke.digest([["fastapi", "0.115.6"]])
    raw = (ROOT / service / "Dockerfile").read_text()
    assert result["build_recipe_sha256"] == hashlib.sha256((context / "Dockerfile.bound").read_bytes()).hexdigest()
    assert raw[raw.index("\n", raw.index("FROM python:")) + 1:] in (context / "Dockerfile.bound").read_text()
    final = (context / "Dockerfile.identity").read_text()
    assert "com.costflow.synthetic.dependency-inventory-sha256" in final
    for key in ("source_commit", "source_tree", "source_archive_sha256", "build_recipe_sha256", "dependency_inventory_sha256"):
        assert f'LABEL com.costflow.synthetic.{key.replace("_", "-")}="{result[key]}"\n' in final
    assert final.startswith("FROM sha256:") and "RUN " not in final


def test_partial_helper_create_is_registered_before_command_fails():
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.owner = SimpleNamespace(containers=[])
    owner.run_id = "a" * 32
    owner.owners = SimpleNamespace(LABEL="owner.label")
    owner.inspect = lambda *a, **k: None
    trace = []
    owner.journal = lambda: trace.append(list(owner.owner.containers))
    def fail(*a, **k):
        assert owner.owner.containers == [("owned", "sha256:" + "b" * 64)]
        raise mod.Blocked("ambiguous_create")
    owner.docker = fail
    with pytest.raises(mod.Blocked):
        owner.helper("owned", "sha256:" + "b" * 64, ["/bin/true"])
    assert trace == [[("owned", "sha256:" + "b" * 64)]]


def test_tracked_context_preserves_nonroot_readability_under_private_ancestor(tmp_path):
    import io
    import tarfile
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as archive:
        directory = tarfile.TarInfo("business_api")
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        archive.addfile(directory)
        code = tarfile.TarInfo("business_api/app.py")
        raw = b"synthetic_fixture = True\n"
        code.size, code.mode = len(raw), 0o644
        archive.addfile(code, io.BytesIO(raw))
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.private, owner.source, owner.files, owner.dirs = tmp_path, ROOT, [], []
    owner.command = lambda *a, **k: SimpleNamespace(returncode=0, stdout=payload.getvalue())
    context = owner.context("source", ["business_api"])
    assert context.stat().st_mode & 0o777 == 0o700
    assert (context / "business_api").stat().st_mode & 0o777 == 0o755
    assert (context / "business_api/app.py").stat().st_mode & 0o777 == 0o644


def test_resource_samples_refuse_floor_and_growth_without_fake_fit(monkeypatch):
    values = {"free": 14 * mod.GIB, "memory": 6 * mod.GIB}
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda p: SimpleNamespace(free=values["free"]))
    recovery = SimpleNamespace(memory_headroom=lambda: {"effective_available_bytes": values["memory"]})
    samples = mod.Samples(recovery, peak=5 * mod.GIB)
    samples.sample()
    values["free"] = 8 * mod.GIB - 1
    with pytest.raises(mod.Blocked, match="reserve"):
        samples.sample()
    values["free"], values["memory"] = 14 * mod.GIB, mod.GIB - 1
    with pytest.raises(mod.Blocked):
        samples.sample()


def test_public_summary_bound_cannot_upload_unbounded_content(tmp_path):
    with pytest.raises(mod.Blocked, match="bound"):
        mod.public_receipt(tmp_path / "summary.json", {"unsafe": "x" * (48 * 1024)})
    assert not (tmp_path / "summary.json").exists()


@pytest.mark.parametrize("failure", [True, False])
@pytest.mark.parametrize("sdk_incomplete", [True, False])
def test_current_controller_or_failure_always_runs_cleanup_and_sanitizes(monkeypatch, tmp_path, env, failure, sdk_incomplete):
    import signal
    state = {"cleanup": False}
    monkeypatch.setattr(mod, "verify_source", lambda *a: None)
    rt = SimpleNamespace(smoke=SimpleNamespace(SmokeFailure=type("SmokeFailure", (ValueError,), {})))
    owners = SimpleNamespace(deferred_signals=nullcontext, contract=SimpleNamespace(RehearsalBlocked=type("Blocked", (ValueError,), {})))
    monkeypatch.setattr(mod, "load_runtime", lambda *a: (rt, None, owners))
    class Fake:
        def __init__(self, *a):
            self.run_id, self.stage, self.runtime_result = "a" * 32, "build_business_api", None
        def execute(self):
            if failure:
                raise RuntimeError("private_fixture_never_publish")
            self.runtime_result = {"status": "passed", "ten_service_qualified": True}
        def cleanup(self):
            state["cleanup"] = True
            return {"complete": True}
        def runtime_metadata(self):
            return {"oracles": {"auth_session_cases": 15}}
    monkeypatch.setattr(mod, "Acquisition", Fake)
    monkeypatch.setenv("CF_TEN_ABSOLUTE_DEADLINE", str(time.monotonic() + 1200))
    monkeypatch.setenv("GITHUB_RUN_ID", env["GITHUB_RUN_ID"])
    if sdk_incomplete:
        (tmp_path / "summary.json").write_text(json.dumps({"capacity_preparation": {
            "schema": "costflow.ten_cloud_sdk_capacity.v2", "sdk_cleanup": {"complete": False}}}))
    old = signal.getsignal(signal.SIGTERM)
    result = mod.run(tmp_path, tmp_path, tmp_path, mod.inputs(env))
    assert state["cleanup"] is True and result == int(failure or sdk_incomplete)
    receipt = json.loads((tmp_path / "summary.json").read_text())
    assert receipt["native_ten_service_qualified"] is (not failure and not sdk_incomplete)
    assert "private_fixture" not in (tmp_path / "summary.json").read_text()
    assert signal.getsignal(signal.SIGTERM) == old


@pytest.mark.parametrize("foreign_path", [False, True])
@pytest.mark.parametrize("runtime_state", [None, "passed", "failed", "malformed"])
def test_always_recovery_accepts_only_same_run_literal_paths(monkeypatch, tmp_path, env, foreign_path, runtime_state):
    from scripts import phase9_synthetic_api_rehearsal as rt
    private, public = tmp_path / "private", tmp_path / "public"
    private.mkdir(mode=0o700)
    public.mkdir(mode=0o700)
    run_id = "e" * 32
    class Owner:
        def __init__(self, *a, **k):
            self.containers, self.processes, self.files, self.ports = [], [], [], []
    owners = SimpleNamespace(OwnedStack=Owner, psutil=SimpleNamespace(pid_exists=lambda pid: False))
    monkeypatch.setattr(mod, "verify_source", lambda *a: None)
    monkeypatch.setattr(mod, "load_runtime", lambda *a: (rt, None, owners))
    monkeypatch.setenv("GITHUB_RUN_ID", env["GITHUB_RUN_ID"])
    review = mod.inputs(env)
    state = {"schema": "costflow.ten_cloud_owned.v1", "run_id": run_id, "github_run_id": env["GITHUB_RUN_ID"],
        "review": review, "baseline": {}, "baseline_images": [], "pulls": [], "files": [], "dirs": [],
        "active": None, "runtime_result": {"status": "passed"},
        "owned": {"run_id": run_id, "owned_private_directory": str(private / "inputs"),
            "owned_private_files": [], "network": "cf-auth-" + run_id, "network_creation_attempted": False,
            "containers": [], "processes": [], "ports": []}}
    if foreign_path:
        state["files"] = [str(tmp_path / "foreign.py")]
    journal = private / "state-000.json"
    journal.write_text(json.dumps(state))
    journal.chmod(0o600)
    if runtime_state is not None:
        (private / "runtime").mkdir()
        record = {"status": runtime_state, "cleanup": {"complete": runtime_state == "passed"},
            "elapsed_seconds": 63.38, "private": "private-fixture-token"}
        if runtime_state == "passed":
            record["acceptance"] = {"readback": {"session_scope": "current_protocol", "session_rows": 1,
                "session_revoked": True, "seed_session_rows": 2, "seed_sessions_unchanged": True,
                "session_acl_verified": True, "total_session_rows": 3, "operator_users": 2,
                "verified_totp_factors": 1, "private_user_id": "private-fixture-identity"},
                "snapshots": [], "proofs": {}}
        else:
            record["failure_diagnostic"] = {"stage": "admin_sql", "reason": "ten_service_session_and_mfa_sql",
                "exception_type": "SmokeFailure", "sql_probe": {"session_rows": 0,
                    "private_user_id": "private-fixture-identity"}}
        (private / "runtime/receipt.json").write_text(
            "private-fixture-invalid-json" if runtime_state == "malformed" else json.dumps(record))
    called = []
    monkeypatch.setattr(mod.Acquisition, "cleanup", lambda self: called.append(self) or {"complete": True})
    if foreign_path:
        with pytest.raises(mod.Blocked, match="context_path_rejected"):
            mod.recover(ROOT, private, public, review)
        assert not called
    else:
        assert mod.recover(ROOT, private, public, review) == 0 and len(called) == 1
        result = json.loads((public / "summary.json").read_text())
        assert result["native_ten_service_qualified"] is False and result["status"] == "failed"
        assert result["cleanup"]["complete"] is True
        if runtime_state is not None:
            if runtime_state == "malformed":
                assert result["runtime_evidence"]["metadata_diagnostic"]["stage"] == "runtime_metadata"
                assert result["runtime_evidence"]["metadata_diagnostic"]["exception_type"] == "JSONDecodeError"
            elif runtime_state == "passed":
                assert result["runtime_evidence"]["status"] == runtime_state
                assert result["runtime_evidence"]["oracles"]["seed_sessions_unchanged"] is True
                assert result["runtime_evidence"]["oracles"]["total_session_rows"] == 3
            else:
                assert result["runtime_evidence"]["status"] == runtime_state
                assert result["runtime_evidence"]["failure_diagnostic"]["sql_probe"] == {"session_rows": 0}
            assert "private-fixture" not in json.dumps(result)


def test_completed_controller_receipt_is_not_replayed(tmp_path):
    public = tmp_path / "public"
    public.mkdir()
    (public / "summary.json").write_text(json.dumps({"status": "failed", "cleanup": {"complete": True}}))
    assert mod.recover(tmp_path / "missing-source", tmp_path / "missing-private", public, {}) == 0


def test_real_bounded_command_can_copy_pinned_helper_sized_fixture(tmp_path, monkeypatch):
    from scripts import real_auth_stack as owners
    binary = tmp_path / "docker"
    binary.write_text("#!" + __import__("sys").executable + "\n"
        "import pathlib,sys\npathlib.Path(sys.argv[-1]).write_bytes(b'x'*804616)\n")
    binary.chmod(0o755)
    original = owners.clean_env()
    monkeypatch.setattr(owners, "clean_env", lambda: original | {"PATH": str(tmp_path) + ":" + original["PATH"]})
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.run_id, owner.phase, owner.deadline = "e" * 32, None, time.monotonic() + 10
    owner.owners, owner.docker_config = owners, tmp_path
    owner.owner = owners.OwnedStack({})
    owner.owner.run_id = owner.run_id
    owner.journal = lambda: None
    target = tmp_path / "copied-helper"
    result = owner.command(["docker", "cp", "synthetic:/bin/busybox", str(target)], timeout=5)
    assert result.returncode == 0 and target.stat().st_size == 804616
    assert result.stdout == "" and all(process.poll() is not None for process, _ in owner.owner.processes)
