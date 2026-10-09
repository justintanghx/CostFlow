"""Synthetic local Git/process regressions; no real remote or Windows executable."""

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil
import pytest
import yaml

from scripts import cloud_dev


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "synthetic repo 空间"
    root.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args],
                                       stdin=subprocess.DEVNULL, timeout=5, text=True).strip()

    git("init", "-q")
    (root / ".gitattributes").write_text("*.txt text eol=crlf\n", encoding="utf-8")
    (root / "tracked.txt").write_bytes(b"synthetic\r\n")
    git("add", ".")
    git("-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
        "commit", "-qm", "Synthetic local source")
    return root, git, git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")


def test_real_source_crlf_spaces_and_unicode_remains_strict(repository, monkeypatch):
    root, _, commit, tree = repository
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    assert cloud_dev.check_source(commit, tree)["clean"] is True
    (root / "tracked.txt").write_bytes(b"changed\r\n")
    with pytest.raises(RuntimeError, match="clean checkout"):
        cloud_dev.check_source(commit, tree)


def test_real_untracked_temporary_file_cannot_be_ignored(repository, monkeypatch):
    root, _, commit, tree = repository
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    (root / "temporary.log").write_text("synthetic", encoding="utf-8")
    with pytest.raises(RuntimeError, match="clean checkout"):
        cloud_dev.check_source(commit, tree)


@pytest.mark.parametrize("args", [("rev-parse", "HEAD"), ("rev-parse", "HEAD^{tree}"),
                                  ("status", "--porcelain", "--untracked-files=all"),
                                  ("status", "--porcelain", "--untracked-files=normal"),
                                  ("status", "--porcelain"), ("rev-parse", "--show-toplevel"),
                                  ("rev-parse", "HEAD:tests/fixtures/inputs.zip"),
                                  ("ls-tree", "-z", "HEAD", "--", "scripts/cloud_windows_payload_qa_binding.json"),
                                  ("hash-object", "--no-filters", "--", "scripts/cloud_windows_payload_qa_binding.json"),
                                  ("ls-files", "--cached", "--others", "--exclude-standard", "-z")])
def test_every_source_git_call_closes_stdin_and_times_out(repository, monkeypatch, args):
    root = repository[0]
    real_run = subprocess.run

    def stalled(command, **kwargs):
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["timeout"] == 0.15
        assert stat.S_ISREG(os.fstat(kwargs["stdout"].fileno()).st_mode)
        assert stat.S_ISREG(os.fstat(kwargs["stderr"].fileno()).st_mode)
        return real_run([sys.executable, "-c", "import time; time.sleep(5)"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", stalled)
    monkeypatch.setattr(cloud_dev, "GIT_PREFLIGHT_TIMEOUT", 0.15)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="timed out"):
        cloud_dev.git_preflight(root, *args, phase="synthetic.timeout")
    assert time.monotonic() - started < 2


def test_descendant_inherited_output_does_not_extend_timeout(tmp_path, monkeypatch):
    child = tmp_path / "synthetic_child.py"
    child_marker = tmp_path / "child.json"
    child.write_text(
        "import json,os,time\nfrom pathlib import Path\n"
        f"s=os.fstat(1);Path({str(child_marker)!r}).write_text(json.dumps({{'pid':os.getpid(),"
        "'stdout_device':s.st_dev,'stdout_inode':s.st_ino}))\ntime.sleep(2)\n", encoding="utf-8")
    marker = tmp_path / "owned-child-pid"
    timed_out = tmp_path / "parent-timeout.json"
    reaped = tmp_path / "supervisor-reaped.json"
    supervisor_source = tmp_path / "supervisor.py"
    program = ("import pathlib,subprocess,sys,time; "
               "p=subprocess.Popen([sys.executable,sys.argv[1]]); "
               "pathlib.Path(sys.argv[2]).write_text(str(p.pid)); time.sleep(5)")
    # Linux adoption belongs only to this new supervisor, never to pytest or PID1.
    supervisor_source.write_text(
        "import ctypes,json,os,subprocess,sys,time\nfrom pathlib import Path\n"
        "if sys.platform=='linux':\n"
        "    libc=ctypes.CDLL(None,use_errno=True)\n"
        "    if libc.prctl(36,1,0,0,0)!=0: raise OSError(ctypes.get_errno(),'subreaper refused')\n"
        f"marker=Path({str(marker)!r});timed=Path({str(timed_out)!r});reaped=Path({str(reaped)!r})\n"
        f"program={program!r}\n"
        "try:\n"
        "    subprocess.run([sys.executable,'-B','-c',program,sys.argv[1],str(marker)],timeout=.3,check=True)\n"
        "except subprocess.TimeoutExpired:\n"
        "    pid=int(marker.read_text());timed.write_text(json.dumps({'pid':pid,'parent_timed_out':True}))\n"
        "    identity={'pid':pid}\n"
        "    if sys.platform=='linux':\n"
        "        raw=Path('/proc/'+str(pid)+'/stat').read_text();parts=raw[raw.rfind(')')+2:].split()\n"
        "        identity.update(ppid=int(parts[1]),pgid=int(parts[2]),sid=int(parts[3]),starttime_ticks=int(parts[19]),"
        "boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip())\n"
        "        assert identity['ppid']==os.getpid()\n"
        "        waited,status=os.waitpid(pid,0);code=os.waitstatus_to_exitcode(status)\n"
        "    else:\n"
        "        import psutil\n"
        "        waited=pid;code=psutil.Process(pid).wait(timeout=5)\n"
        "    reaped.write_text(json.dumps({'pid':pid,'waited_pid':waited,'exit_code':code,"
        "'supervisor_pid':os.getpid(),'descendant_identity_before_wait':identity}))\n"
        "else: raise AssertionError('probe parent did not time out')\n", encoding="utf-8")
    supervisors = []
    output_identity = []

    def stalled(command, **kwargs):
        output = os.fstat(kwargs["stdout"].fileno())
        output_identity.append((output.st_dev, output.st_ino))
        supervisor = subprocess.Popen([sys.executable, "-B", str(supervisor_source), str(child)],
                                      stdin=subprocess.DEVNULL, stdout=kwargs["stdout"], stderr=kwargs["stderr"])
        supervisors.append(supervisor)
        stop = time.monotonic() + 1
        while not timed_out.exists():
            assert supervisor.poll() is None, "owned supervisor failed before the parent timeout"
            assert time.monotonic() < stop
            time.sleep(0.005)
        assert json.loads(timed_out.read_text())["parent_timed_out"]
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(cloud_dev.subprocess, "run", stalled)
    monkeypatch.setattr(cloud_dev, "GIT_PREFLIGHT_TIMEOUT", 0.3)
    started = time.monotonic()
    try:
        with pytest.raises(RuntimeError, match="timed out"):
            cloud_dev.git_preflight(tmp_path, "status", phase="synthetic.descendant")
        assert time.monotonic() - started < 1.5
        assert supervisors[0].poll() is None and psutil.pid_exists(int(marker.read_text()))
    finally:
        for supervisor in supervisors:
            assert supervisor.wait(timeout=6) == 0
    proof = json.loads(reaped.read_text())
    descendant = json.loads(child_marker.read_text())
    assert proof["pid"] == proof["waited_pid"] == descendant["pid"] == int(marker.read_text())
    assert proof["exit_code"] == 0 and not psutil.pid_exists(proof["pid"])
    if sys.platform == "linux":
        assert proof["descendant_identity_before_wait"]["ppid"] == proof["supervisor_pid"]
    assert (descendant["stdout_device"], descendant["stdout_inode"]) == output_identity[0]


def test_crlf_output_and_windows_argument_are_not_rewritten(tmp_path, monkeypatch, capsys):
    windows_path = Path(r"C:\synthetic path\源代码")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    real_run = subprocess.run

    def echo(command, **kwargs):
        assert command[-3:] == [str(windows_path), "rev-parse", "HEAD"]
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert kwargs["env"]["GIT_NO_LAZY_FETCH"] == "1"
        assert kwargs["env"]["GIT_ALLOW_PROTOCOL"] == ""
        assert kwargs["env"]["GCM_INTERACTIVE"] == "never"
        assert "credential.helper=" in command and "core.fsmonitor=false" in command
        return real_run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'local\\r\\n')"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", echo)
    assert cloud_dev.git_preflight(windows_path, "rev-parse", "HEAD", phase="synthetic.crlf") == "local\r\n"
    captured = capsys.readouterr()
    assert captured.out == "" and str(windows_path) not in captured.err
    assert all(set(json.loads(line)) == {"git_preflight", "state"} for line in captured.err.splitlines())


def test_git_errors_do_not_expose_child_output(tmp_path, monkeypatch, capsys):
    real_run = subprocess.run

    def failure(command, **kwargs):
        return real_run([sys.executable, "-c",
                         "import sys; print('synthetic-private', file=sys.stderr); sys.exit(1)"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", failure)
    with pytest.raises(RuntimeError, match="preflight failed") as error:
        cloud_dev.git_preflight(tmp_path, "status", phase="synthetic.error")
    assert "synthetic-private" not in str(error.value) + capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="Synthetic shell remote-helper witness runs on Linux")
def test_missing_promisor_tree_can_fetch_but_preflight_forbids_it(repository, tmp_path, monkeypatch):
    root, git, commit, tree = repository
    marker = tmp_path / "synthetic-remote-called"
    helper = tmp_path / "git-remote-synthetic"
    helper.write_text("#!/bin/sh\nprintf invoked > '" + str(marker) + "'\nexit 1\n", encoding="utf-8")
    helper.chmod(0o700)
    git("config", "remote.origin.url", "synthetic::unused")
    git("config", "remote.origin.promisor", "true")
    git("config", "extensions.partialClone", "origin")
    # Remove only the known loose object created by this synthetic fixture.
    (root / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
           "GIT_ALLOW_PROTOCOL": "synthetic", "GIT_TERMINAL_PROMPT": "0"}
    env.pop("GIT_NO_LAZY_FETCH", None)
    native = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD^{tree}"], env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    assert native.returncode != 0 and marker.exists()  # Local fake helper, no network.
    marker.unlink()
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    monkeypatch.setenv("PATH", env["PATH"])
    with pytest.raises(RuntimeError, match="preflight failed: source.tree"):
        cloud_dev.check_source(commit, tree)
    assert not marker.exists()


def test_preflight_output_cap_fails_closed(tmp_path, monkeypatch):
    real_run = subprocess.run

    def output(command, **kwargs):
        return real_run([sys.executable, "-c", "print('x' * 32)"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", output)
    monkeypatch.setattr(cloud_dev, "GIT_PREFLIGHT_OUTPUT_LIMIT", 16)
    with pytest.raises(RuntimeError, match="output exceeds cap"):
        cloud_dev.git_preflight(tmp_path, "status", phase="synthetic.cap")


def test_nul_filename_output_is_preserved_exactly(tmp_path, monkeypatch):
    real_run = subprocess.run

    def output(command, **kwargs):
        return real_run([sys.executable, "-c",
                         "import sys; sys.stdout.buffer.write(b' spaced name\\n.txt\\x00')"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", output)
    assert cloud_dev.git_preflight(tmp_path, "ls-files", "-z", phase="synthetic.names") == " spaced name\n.txt\0"


def test_source_status_whitespace_is_not_accepted_as_clean(monkeypatch):
    commit, tree = "a" * 40, "b" * 40

    def output(repository, *args, **kwargs):
        if args[0] == "ls-tree":
            return ""  # This metadata-only fixture has no protected material entries.
        return " \r\n" if args[0] == "status" else (commit if args[-1] == "HEAD" else tree) + "\r\n"

    monkeypatch.setattr(cloud_dev, "git_preflight", output)
    with pytest.raises(RuntimeError, match="clean checkout"):
        cloud_dev.check_source(commit, tree)


MATERIAL = "scripts/qa/shipping-observation/signing-shipping-observed-unqualified.yml"
ATTRIBUTES = (cloud_dev.ROOT / ".gitattributes").read_bytes()
BYTE_FORMS = [b"synthetic\nLF\n", "合成 UTF8\n".encode(),
              b"\xef\xbb\xbfsynthetic BOM\n", b"original\r\nCRLF\r\n",
              b"original mixed\r\nLF\n"]


def material_git(root, *args, override=False):
    """Real local Git, scoped config only; no network, credential or HOME edits."""
    env = {**os.environ, "GIT_CONFIG_COUNT": "0", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
           "GIT_ALLOW_PROTOCOL": "file", "GIT_NO_LAZY_FETCH": "1"}
    if override:
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.autocrlf", GIT_CONFIG_VALUE_0="false")
    return subprocess.check_output(["git", "-C", str(root), *args], env=env,
                                   stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=5)


def material_checkout(tmp_path, raw, *, protected, override=False):
    source, checkout = tmp_path / "source", tmp_path / "checkout"
    source.mkdir()
    material_git(source, "init", "-q")
    material_git(source, "config", "core.autocrlf", "false")
    path = source / MATERIAL
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    if protected:
        (source / ".gitattributes").write_bytes(ATTRIBUTES)
    material_git(source, "add", ".")
    material_git(source, "-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
                 "commit", "-qm", "Synthetic fixed material")
    material_git(tmp_path, "clone", "-q", "--no-checkout", "--no-hardlinks", str(source), str(checkout))
    material_git(checkout, "config", "core.autocrlf", "true")
    material_git(checkout, "checkout", "-q", "HEAD", override=override)
    assert material_git(checkout, "show", "HEAD:" + MATERIAL) == raw
    return checkout


def test_real_shipping_lf_checkout_can_be_clean_with_different_bytes(tmp_path, monkeypatch):
    raw = (cloud_dev.ROOT / MATERIAL).read_bytes()
    assert len(raw) == 8954 and raw.count(b"\n") == 133 and b"\r" not in raw
    assert hashlib.sha256(raw).hexdigest() == "62812d141decf472030fc88c87a3e45491263cc0a9fc8346f84758c0c3135bff"
    root = material_checkout(tmp_path, raw, protected=False)
    actual = (root / MATERIAL).read_bytes()
    assert actual == raw.replace(b"\n", b"\r\n") and len(actual) == 9087
    assert hashlib.sha256(actual).hexdigest() == "da4e82ae31be1fd97109f3d965849f88f6528c03416fb55229fcfdd43abc9f0f"
    assert material_git(root, "status", "--porcelain") == b""
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "0")  # Keep this real witness at autocrlf=true on CI too.
    commit = material_git(root, "rev-parse", "HEAD").decode().strip()
    tree = material_git(root, "rev-parse", "HEAD^{tree}").decode().strip()
    with pytest.raises(cloud_dev.SourceBindingError) as error:
        cloud_dev.check_source(commit, tree)
    assert error.value.code == "SOURCE_WORKTREE_BYTES_DIFFER"


@pytest.mark.parametrize("raw", BYTE_FORMS)
@pytest.mark.parametrize(("protected", "override"), [(True, False), (False, True)])
def test_real_checkout_preserves_lf_utf8_bom_crlf_and_mixed_bytes(tmp_path, monkeypatch, raw, protected, override):
    root = material_checkout(tmp_path, raw, protected=protected, override=override)
    assert (root / MATERIAL).read_bytes() == raw
    assert hashlib.sha256((root / MATERIAL).read_bytes()).digest() == hashlib.sha256(raw).digest()
    assert material_git(root, "status", "--porcelain") == b""
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    assert cloud_dev.check_material_bytes() == 1


@pytest.mark.parametrize("change", ["bytes", "missing"])
def test_real_protected_material_drift_is_rejected(tmp_path, monkeypatch, change):
    root = material_checkout(tmp_path, b"synthetic fixed\n", protected=True)
    path = root / MATERIAL
    if change == "bytes":
        path.write_bytes(b"synthetic wrong SHA\n")
        assert hashlib.sha256(path.read_bytes()).digest() != hashlib.sha256(b"synthetic fixed\n").digest()
    elif change == "missing":
        path.unlink()  # Only the named synthetic fixture file.
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    with pytest.raises(cloud_dev.SourceBindingError) as error:
        cloud_dev.check_material_bytes()
    assert error.value.code == ("SOURCE_WORKTREE_BYTES_DIFFER" if change == "bytes" else "SOURCE_MATERIAL_LAYOUT_REJECTED")


def test_material_guard_ignores_untracked_private_file_and_logs_no_contents(tmp_path, monkeypatch, capsys):
    root = material_checkout(tmp_path, b"synthetic fixed\n", protected=True)
    (root / "synthetic-private.env").write_bytes(b"SYNTHETIC_PRIVATE_FILE_CONTENT")
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    assert cloud_dev.check_material_bytes() == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert "SYNTHETIC_PRIVATE" not in captured.err and "synthetic-private.env" not in captured.err


def test_material_attributes_and_windows_checkout_contract(tmp_path):
    root = material_checkout(tmp_path, b"synthetic fixed\n", protected=True)
    attrs = material_git(root, "check-attr", "text", "--", *cloud_dev.SOURCE_BYTE_MATERIALS).decode().splitlines()
    assert len(attrs) == 10 and all(row.endswith(": text: unset") for row in attrs)
    retained = ["deployment/server-reference/vendor/supabase/docker/docker-compose.yml",
                "business_api/sql/001_example.sql", "scripts/CostFlowCurrentUserRoot.cs"]
    attrs = material_git(root, "check-attr", "text", "eol", "--", *retained).decode().splitlines()
    assert all(row.endswith(": text: set") or row.endswith(": eol: lf") for row in attrs)
    workflow = yaml.safe_load((cloud_dev.ROOT / ".github/workflows/ci.yml").read_bytes())
    job = workflow["jobs"]["windows-checks"]
    assert {key: job["env"][key] for key in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0")} == {
        "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.autocrlf", "GIT_CONFIG_VALUE_0": "false"}
    steps = job["steps"]
    checkout = next(i for i, row in enumerate(steps) if row.get("uses", "").startswith("actions/checkout@"))
    verify = next(i for i, row in enumerate(steps) if "verify-material-bytes" in row.get("run", ""))
    setup = next(i for i, row in enumerate(steps) if row.get("name") == "Install dependencies and browser")
    assert checkout < verify < setup
    assert steps[verify]["id"] == "material_bytes" and steps[verify]["timeout-minutes"] == 1
    for name in ("Retained lane A", "Retained lane B with module isolation", "C desktop and client PostgreSQL partition"):
        condition = next(row["if"] for row in steps if row.get("name") == name)
        assert "steps.material_bytes.outcome == 'success'" in condition and "!cancelled()" in condition
