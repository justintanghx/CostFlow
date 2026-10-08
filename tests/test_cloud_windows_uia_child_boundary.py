"""Real offline subprocess/CLI transport; never evidence of native Windows UIA."""

import ast
import copy
import ctypes
import json
import subprocess
import sys
import sysconfig
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import cloud_windows_uia_capability as probe
from tests.synthetic_cli_fixture import write_synthetic_cli

native = probe.native
BINDING = {"source": {"commit": "a" * 40, "tree": "b" * 40},
           "target": {"pid": 41, "hwnd": 123, "creation": 133000000000000000}}


def root_receipt():
    metadata = {"root_owner_hwnd": 123, "parent_hwnd": 0,
                "uia": {"pid": 41, "native_hwnd": 123, "control_type_id": 50032,
                        "window_pattern": True, "is_modal": False, "is_dialog": False,
                        "offscreen": False, "enabled": True, "property_errors": {}}}
    return {"schema": native.ROOT_CAPABILITY_SCHEMA, **copy.deepcopy(BINDING),
            "facts": probe.root_facts(metadata, 41, 123)}


def json_child(value, *, role="root", binding=BINDING, exit_code=0):
    # Neither run_json nor subprocess.run is mocked. Only the child's synthetic input is fixed.
    code = "import json;print(json.dumps(" + repr(value) + "));raise SystemExit(" + str(exit_code) + ")"
    context = {"root_binding": binding} if role == "root" else {}
    return native.run_json(sys._base_executable, "-I", "-S", "-B", "-c", code,
                           role=role, timeout=5, **context)


def test_real_transport_accepts_exact_root_shape_and_all_false_is_not_native_pass():
    value = root_receipt()
    assert json_child(value) == value
    report = {"source": BINDING["source"], "target_root": value["facts"], "receipt": value,
              "checks": dict.fromkeys(probe.CHECKS, True),
              "hashes": dict.fromkeys(("script", "python_image", "winapp_image"), "c" * 64),
              "tool_diagnostic": {"resolved_expected_exe": True, "stdout_shape": "bare", "version_matches": True, "returncode": 0},
              "status": "passed", "checkpoint": "completed"}
    assert probe.safe_summary(report)["native_capability_passed"]  # Synthetic validator input only.
    value["facts"] = dict.fromkeys(probe.ROOT_FACTS, False)
    receipt = json_child(value)
    report.update(target_root=receipt["facts"], receipt=receipt)
    result = probe.safe_summary(report)
    assert not result["native_capability_passed"]
    assert all(key not in json.dumps(result) for key in ('"creation":', '"hwnd":', '"receipt":', '"target":'))


@pytest.mark.parametrize("path,kind", [
    ((), "extra"), ((), "missing"), (("source",), "extra"), (("source",), "missing"),
    (("target",), "extra"), (("target",), "missing"), (("facts",), "extra"), (("facts",), "missing"),
])
def test_real_transport_rejects_extra_or_missing_keys_at_each_level(path, kind):
    value = root_receipt()
    block = value
    for part in path:
        block = block[part]
    if kind == "extra":
        block["SECRET"] = "private path SID exception body"
    else:
        block.pop(next(iter(block)))
    assert_invalid(value)


def assert_invalid(value):
    with pytest.raises(native.HistoricalChildFailure) as caught:
        json_child(value)
    receipt = caught.value.receipt
    assert receipt["diagnostic_code"] == "child.json_invalid"
    assert receipt["child_process"]["role"] == "root"
    assert receipt["child_process"]["exit_code"] == 0
    assert not any(word in json.dumps(receipt) for word in ("SECRET", "private", "creation", "hwnd", "SID"))


@pytest.mark.parametrize("path,bad", [
    (("schema",), native.PROBE_SCHEMA), (("schema",), [native.ROOT_CAPABILITY_SCHEMA]),
    (("source",), []), (("source", "commit"), "c" * 40), (("source", "tree"), "c" * 40),
    (("source", "commit"), "A" * 40), (("source", "tree"), 0),
    (("target",), []), (("target", "pid"), 42), (("target", "hwnd"), 124),
    (("target", "creation"), BINDING["target"]["creation"] + 1),
    (("target", "pid"), True), (("target", "hwnd"), 123.0),
    (("target", "creation"), str(BINDING["target"]["creation"])),
    (("target", "pid"), 2 ** 32), (("target", "hwnd"), 2 ** 64), (("target", "creation"), 0),
    (("facts",), []), (("facts", "readable"), 1), (("facts", "visible"), "True"),
    (("facts", "window_pattern"), None),
])
def test_real_transport_rejects_types_owner_generation_schema_and_source_drift(path, bad):
    value = root_receipt()
    block = value
    for part in path[:-1]:
        block = block[part]
    block[path[-1]] = bad
    assert_invalid(value)


@pytest.mark.parametrize("binding", [None, {}, {**BINDING, "SECRET": "secret"},
                                    {**BINDING, "target": {**BINDING["target"], "pid": True}}])
def test_root_role_requires_strict_expected_binding_before_child_start(binding):
    # A non-existent executable makes accidental subprocess creation observable.
    with pytest.raises(ValueError, match="Exact source-bound"):
        native.run_json("/not-an-executable", role="root", root_binding=binding)


def dpapi_receipt():
    return {"schema": native.PROBE_SCHEMA, "passed": True, "pid": 30,
            "dpapi_default_protector": True, "settings_preserved": True,
            "cache_canonical_hash": "c" * 64, "sqlite_integrity": "ok",
            "ownership_process": {"controller_pid": 10, "controller_created": 100.,
                                  "parent_pid": 20, "parent_created": 101.,
                                  "child_pid": 30, "child_created": 102., "launcher_hops": 1,
                                  "images_verified": True, "arguments_verified": True}}


@pytest.mark.parametrize("mutation", [None, "extra", "missing", "schema", "owner", "root-shape"])
def test_original_dpapi_role_real_transport_remains_independent_and_strict(mutation):
    value = dpapi_receipt()
    if mutation == "extra":
        value["SECRET"] = "private"
    elif mutation == "missing":
        value.pop("ownership_process")
    elif mutation == "schema":
        value["schema"] = native.ROOT_CAPABILITY_SCHEMA
    elif mutation == "owner":
        value["ownership_process"]["child_pid"] += 1
    elif mutation == "root-shape":
        value = root_receipt()
    if mutation is None:
        assert json_child(value, role="probe") == value
    else:
        with pytest.raises(native.HistoricalChildFailure) as caught:
            json_child(value, role="probe")
        assert caught.value.receipt["diagnostic_code"] == "child.json_invalid"
    with pytest.raises(ValueError, match="Exact source-bound"):
        native.run_json("/not-an-executable", role="probe", root_binding=BINDING)


def entry(*arguments):
    return (sys._base_executable, "-I", "-S", "-B", "-c", probe.BOOTSTRAP,
            sysconfig.get_path("purelib"), str(Path(probe.__file__).resolve()), *arguments)


def root_cli(*, creation=True):
    return entry("root-check", "--target-pid", "41", "--target-hwnd", "123",
                 *(("--target-creation", str(BINDING["target"]["creation"])) if creation else ()),
                 "--fixture-site", sysconfig.get_path("purelib"),
                 "--source-commit", BINDING["source"]["commit"], "--source-tree", BINDING["source"]["tree"])


def test_actual_root_cli_with_direct_bootstrap_and_run_json_on_linux_is_valid_refusal():
    assert sys.platform == "linux"  # No native environment is fabricated.
    receipt = native.run_json(*root_cli(), role="root", root_binding=BINDING, timeout=5)
    assert receipt == {"schema": native.ROOT_CAPABILITY_SCHEMA, **BINDING,
                       "facts": dict.fromkeys(probe.ROOT_FACTS, False)}
    assert native.valid_root_receipt(receipt, BINDING)
    assert not any(receipt["facts"].values())


@pytest.mark.parametrize("case", ["cli-false", "json-true", "fractional", "expired"])
def test_guard_consumer_uses_actual_json_child_and_requires_all_nine_facts(monkeypatch, case):
    import psutil

    pid, hwnd, creation = BINDING["target"].values()
    base = Path(sys._base_executable)
    binding = {"identity": {"pid": pid, "creation": creation}}
    if case == "cli-false":
        argv = (*entry(), "fixture")
    else:
        # A stdlib-only synthetic child success; native predicates below are simulated.
        code = "import json;print(json.dumps(" + repr(root_receipt()) + "))"
        argv = (str(base), "-I", "-S", "-B", "-c", code, sysconfig.get_path("purelib"), str(probe.__file__), "fixture")
    process = SimpleNamespace(create_time=lambda: 1.0, exe=lambda: str(base), cmdline=lambda: list(argv), children=lambda: [])
    monkeypatch.setattr(psutil, "Process", lambda _pid: process)
    api = SimpleNamespace(GetAncestor=lambda *_: hwnd, GetWindow=lambda *_: 0,
                          IsWindowEnabled=lambda *_: True, GetParent=lambda *_: 0)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: api, raising=False)
    context = dict.fromkeys(("session_query_succeeded", "station_available", "station_is_winsta0",
                             "thread_desktop_available", "thread_desktop_is_default"), True)
    context["session_id"] = 1
    monkeypatch.setattr(native, "default_desktop", lambda _: None)
    monkeypatch.setattr(native, "desktop_context", lambda: context)
    monkeypatch.setattr(native, "local_process_session", lambda _: 1)
    monkeypatch.setattr(native, "local_session_active", lambda _: True)
    monkeypatch.setattr(native, "bind_owned_process", lambda *_: (1.0, base))
    monkeypatch.setattr(native, "gui_target_native_identity", lambda *_: (11, pid, "c" * 64))
    monkeypatch.setattr(native, "visible_windows", lambda _: {hwnd: pid})
    monkeypatch.setattr(native, "security_process_names", lambda *_a, **_k: dict.fromkeys(native.SECURITY_PROCESSES, []))
    script = Path(probe.__file__).resolve()
    proof = {"bytes": script.stat().st_size, "sha256": probe.qa.digest(script)}
    report = {"source": BINDING["source"]}
    child = SimpleNamespace(pid=pid, poll=lambda: None)
    deadline = time.monotonic() + 10 if case in {"cli-false", "json-true"} else 10.0
    guard = probe.native_guard(child, binding, hwnd, (1.0, base), {}, proof, argv, deadline, report)
    if case in {"fractional", "expired"}:
        moments = iter((0.0, 9.5 if case == "fractional" else 10.1))
        monkeypatch.setattr(probe.time, "monotonic", lambda: next(moments))
        def forbidden_child(*_a, **_k):
            pytest.fail("No child may start with a fractional or exhausted remaining root budget")
        monkeypatch.setattr(native.subprocess, "run", forbidden_child)
        with pytest.raises(probe.Refusal, match="timed-out"):
            guard(root=True)
        assert "target_root" not in report
    elif case == "cli-false":
        # Real root-check CLI on Linux returns a valid all-false envelope. This must
        # fail at the action consumer, not at old DPAPI transport validation.
        with pytest.raises(probe.Refusal, match="target-popup-rejected"):
            guard(root=True)
        assert report["target_root"] == dict.fromkeys(probe.ROOT_FACTS, False)
    else:
        guard(root=True)
        assert report["target_root"] == dict.fromkeys(probe.ROOT_FACTS, True)


def test_actual_root_cli_missing_generation_is_safe_failure_not_dpapi_fabrication():
    result = subprocess.run(root_cli(creation=False), capture_output=True, check=False, timeout=5,
                            cwd=probe.ROOT, env=native.environment())
    assert result.returncode == 1 and result.stderr == b""
    assert json.loads(result.stdout) == {"capability_entry": "failed", "failure_code": "ownership-rejected"}


def test_actual_fixture_cli_rejects_linux_without_ready_hwnd_or_raw_exception():
    result = subprocess.run(entry("fixture"), capture_output=True, check=False, timeout=5,
                            cwd=probe.ROOT, env=native.environment())
    assert result.returncode == 1 and result.stderr == b""
    assert json.loads(result.stdout) == {"capability_entry": "failed", "failure_code": "host-rejected"}


def test_dpapi_validator_original_ast_unchanged():
    baseline = subprocess.run(("git", "show", "a362477a12cafa72905f6e57115bbd0c6b655426:"
                               "scripts/cloud_windows_historical_diagnostic.py"),
                              cwd=probe.ROOT, capture_output=True, check=True).stdout
    current = Path(native.__file__).read_bytes()
    def validator(raw):
        return ast.dump(next(node for node in ast.parse(raw).body
                             if isinstance(node, ast.FunctionDef) and node.name == "valid_probe_receipt"))
    assert validator(baseline) == validator(current)


def test_probe_local_source_check_real_git_and_original_general_checker_unchanged(tmp_path, monkeypatch):
    repository = tmp_path / "synthetic-source"
    repository.mkdir()
    commands = [("init", "--quiet"), ("-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
                                       "commit", "--quiet", "--allow-empty", "-m", "synthetic offline source")]
    for args in commands:
        subprocess.run(("git", "-C", str(repository), *args), check=True, capture_output=True, timeout=3)
    commit, tree = [subprocess.run(("git", "-C", str(repository), "rev-parse", ref), check=True,
                                  capture_output=True, timeout=3).stdout.decode().strip()
                    for ref in ("HEAD", "HEAD^{tree}")]
    monkeypatch.setattr(probe, "ROOT", repository)
    probe.bounded_source_check(commit, tree, time.monotonic() + 5)
    with pytest.raises(probe.Refusal, match="source-rejected"):
        probe.bounded_source_check("c" * 40, tree, time.monotonic() + 5)
    (repository / "untracked-synthetic").write_text("fixture")
    with pytest.raises(probe.Refusal, match="source-rejected"):
        probe.bounded_source_check(commit, tree, time.monotonic() + 5)
    assert probe.cloud_dev.GIT_PREFLIGHT_TIMEOUT == 30


@pytest.mark.parametrize("case", ["success", "timeout", "last-git-late", "already-expired"])
def test_each_probe_source_command_has_12_second_and_remaining_deadline_cap(monkeypatch, case):
    now, calls = [25.0 if case == "already-expired" else 0.0], []
    monkeypatch.setattr(probe.time, "monotonic", lambda: now[0])
    outputs = [BINDING["source"]["commit"] + "\n", BINDING["source"]["tree"] + "\n", ""]
    def child(command, **kwargs):
        calls.append((command, kwargs["timeout"]))
        assert 0 < kwargs["timeout"] <= 12
        assert kwargs["timeout"] == min(12, 25 - now[0])
        assert kwargs["env"]["GIT_NO_LAZY_FETCH"] == "1"
        assert kwargs["env"]["GIT_ALLOW_PROTOCOL"] == ""
        if case == "timeout":
            raise subprocess.TimeoutExpired("private command path", kwargs["timeout"], stderr="SECRET")
        kwargs["stdout"].write(outputs[len(calls) - 1].encode())
        now[0] = 25 if case == "last-git-late" and len(calls) == 3 else now[0] + (1 if case == "success" else 10)
        return subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(probe.subprocess, "run", child)
    if case == "success":
        probe.bounded_source_check(**BINDING["source"], deadline=25)
        assert len(calls) == 3
    else:
        with pytest.raises((probe.Refusal, subprocess.TimeoutExpired)) as caught:
            probe.bounded_source_check(**BINDING["source"], deadline=25)
        if case != "timeout":
            assert isinstance(caught.value, probe.Refusal) and caught.value.code == "timed-out"
        assert len(calls) == {"timeout": 1, "last-git-late": 3, "already-expired": 0}[case]


def test_source_after_late_success_cannot_publish_completed_or_source_bound(monkeypatch):
    report = {"source": BINDING["source"], "checks": {"source_bound": True},
              "status": "failed", "checkpoint": "source-after"}
    now = [99.0]
    monkeypatch.setattr(probe.time, "monotonic", lambda: now[0])
    def late_source(*_args):
        now[0] = 100.0  # An otherwise successful final check exhausts the whole budget.
    monkeypatch.setattr(probe, "bounded_source_check", late_source)
    with pytest.raises(probe.Refusal, match="timed-out"):
        probe.complete_source_check(report, *BINDING["source"].values(), 100.0)
    assert report["checks"]["source_bound"] is False
    assert report["status"] == "failed" and report["checkpoint"] == "source-after"
    assert not probe.safe_summary(report)["native_capability_passed"]


# Test-only, stdlib child CLI: recorded v0.7.0 JSON shapes, no UIA/Windows claims.
SYNTHETIC_CLI = '''import json,sys
from pathlib import Path
state_path=Path(sys.argv[0]).with_suffix('.state')
log_path=Path(sys.argv[0]).with_suffix('.calls')
failure=FAILURE
a=sys.argv[1:]
assert a[0]=='ui' and a[-3:]==['-w','123','--json']
assert '-a' not in a
with log_path.open('a') as f: f.write(json.dumps(a)+'\\n')
verb,args=a[1],a[2:-3]
counter=state_path.read_text() if state_path.exists() else '0'
if verb=='search':
    name,kind=args[0],args[2]
    assert args[1]=='--type'
    count=2 if failure=='multiple' else 1
    value={'matchCount':count,'hasMore':False,'matches':[{'selector':'runtime-'+kind,'name':name,'type':kind}]*count}
elif verb=='get-property':
    selector=args[0]
    kind,name=('Button','CostFlowCapabilityInvoke') if selector=='runtime-Button' else ('Edit','CostFlowCapabilityCounter')
    value={'elementId':selector,'element':{'name':name,'type':kind,'isEnabled':True,'isOffscreen':False,'width':100,'height':20,'isInvokable':failure!='missing-pattern'},
           'properties':{'IsReadOnly':'True','Value':counter} if kind=='Edit' else {}}
elif verb=='get-value': value={'elementId':args[0],'text':counter}
elif verb=='invoke':
    assert args==['runtime-Button','--action','invoke']
    state_path.write_text('0' if failure=='no-effect' else '1')
    value={'elementId':args[0],'hwnd':124 if failure=='wrong-hwnd' else 123,'requestedAction':'invoke','performedAction':'invoke','pattern':'InvokePattern'}
else: raise SystemExit(2)
print(json.dumps(value))
'''


@pytest.mark.parametrize("failure,code", [(None, None), ("multiple", "UIA control missing or ambiguous"),
                                        ("missing-pattern", "invoke-pattern-missing"),
                                        ("no-effect", "no-effect"), ("wrong-hwnd", "invoke-result-rejected")])
def test_real_uia_helper_and_cli_subprocess_cross_action_boundary(tmp_path, failure, code):
    tool = write_synthetic_cli(tmp_path / "synthetic-uia-cli", SYNTHETIC_CLI.replace("FAILURE", repr(failure)))
    def call(verb, *args):
        return probe.qa.uia(verb, 41, *args, window=123, env=native.environment(), timeout=3, executable=str(tool))
    checks = {}
    if code is None:
        probe.exercise(41, 123, call, lambda: None, checks, lambda _: None)
        assert checks["counter_one"] is True
    else:
        with pytest.raises(RuntimeError, match=code):
            probe.exercise(41, 123, call, lambda: None, checks, lambda _: None)
        assert checks.get("counter_one") is not True
    calls = [json.loads(row) for row in tool.with_suffix(".calls").read_text().splitlines()]
    invokes = [row for row in calls if row[1] == "invoke"]
    assert len(invokes) == (0 if failure in {"multiple", "missing-pattern"} else 1)
    assert all(row[-3:] == ["-w", "123", "--json"] for row in calls)
    assert not any(row[1] in {"focus", "click", "send-keys", "set-value"} for row in calls)
