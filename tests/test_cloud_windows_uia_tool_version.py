"""Fixed upstream output reconstruction and real offline CLI transport, not a Windows run."""

import ast
import hashlib
import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import cloud_windows_uia_capability as probe

FIXTURE = Path(__file__).parent / "fixtures/cloud_windows_uia_tool_version/v070-first-run-source-reconstructed.stdout.txt"
FIXTURE_SHA256 = "37ec42c883360bda6411d0c4e42dbf9d43bc9dc68d4a5d7a55cb4e0ee0f015fc"
# Source reconstruction: official v0.7.0/2fdd020c BannerHelper ASCII art + plain
# version header, FirstRunService's three info messages, stable InformationalVersion.
# TextWriterLogger has no Information prefix; console wrapping changes whitespace only.
# This file was not recovered from run 37613727989 or an official executable.
PUBLIC_FIRST_RUN = FIXTURE.read_text()


def test_source_reconstructed_stdout_proves_old_whole_output_contract_mismatch():
    assert hashlib.sha256(FIXTURE.read_bytes()).hexdigest() == FIXTURE_SHA256
    assert PUBLIC_FIRST_RUN.endswith("0.7.0\n")
    old_regex = r"(?:v)?0\.7\.0(?:\+[0-9a-f]{7,40})?"
    assert re.fullmatch(old_regex, PUBLIC_FIRST_RUN.strip()) is None
    assert probe.tool_version_output(PUBLIC_FIRST_RUN) == "0.7.0"


@pytest.mark.parametrize("value,expected", [
    ("0.7.0\n", "0.7.0"), ("0.7.0\r\n", "0.7.0"),
    ("v0.7.0\n", "v0.7.0"), ("0.7.0+" + "a" * 40 + "\n", "0.7.0+" + "a" * 40),
    (PUBLIC_FIRST_RUN, "0.7.0"), (PUBLIC_FIRST_RUN.replace("\n", "\r\n"), "0.7.0"),
    ("\n".join(textwrap.wrap(PUBLIC_FIRST_RUN, width=60)) + "\n0.7.0\n", None),
    ("\n".join(textwrap.wrap(PUBLIC_FIRST_RUN.rsplit("0.7.0\n", 1)[0], width=60)) + "\n0.7.0\n", "0.7.0"),
])
def test_real_cli_version_output_transport(tmp_path, value, expected):
    # An actual stdlib subprocess emits the fixed source-consistent public output.
    # No qa.command or subprocess.run mock and no claim to executing WinAppCli itself.
    tool = tmp_path / "winapp.exe"
    program = "import sys\nassert sys.argv[1:]==['--version']\nsys.stdout.write(" + repr(value) + ")\n"
    tool.write_text("#!" + sys._base_executable + "\n" + program)
    tool.chmod(0o700)
    diagnostic = probe.public_tool_diagnostic({"resolved_expected_exe": True})
    if expected is None:
        with pytest.raises(probe.Refusal, match="tool-rejected"):
            probe.tool_version_command(str(tool), probe.native.environment(), 3, diagnostic)
        assert diagnostic == {"resolved_expected_exe": True, "stdout_shape": "other", "version_matches": True, "returncode": 0}
    else:
        assert probe.tool_version_command(str(tool), probe.native.environment(), 3, diagnostic) == expected
        assert diagnostic["stdout_shape"] in {"bare", "fixed-welcome"}
        assert diagnostic["resolved_expected_exe"] and diagnostic["version_matches"] and diagnostic["returncode"] == 0


@pytest.mark.parametrize("bad", [
    None, b"0.7.0", "", " \n", "0.7.1", "0.7.0.0", "0.7.0-preview.1", "0.7.0+unknown",
    "prefix 0.7.0", "0.7.0\n0.7.0", "0.8.0\n0.7.0", "PRIVATE path SID API body\n0.7.0",
    "0.7.0\nPRIVATE", PUBLIC_FIRST_RUN + "0.7.0\n",
    PUBLIC_FIRST_RUN.replace("Version 0.7.0", "Version 0.6.0"),
    PUBLIC_FIRST_RUN.rsplit("0.7.0\n", 1)[0] + "0.8.0\n",
    PUBLIC_FIRST_RUN.replace("Welcome to", "SECRET Welcome to"),
    PUBLIC_FIRST_RUN.replace("Windows App Development CLI - Version", "Windows App Development CLI Version"),
    "\x1b[32m" + PUBLIC_FIRST_RUN, PUBLIC_FIRST_RUN + "[WARNING] PRIVATE\n",
    " " * 4097 + "0.7.0\n",
])
def test_wrong_version_unknown_prefix_extra_output_and_sensitive_content_still_fail_closed(bad):
    diagnostic = probe.public_tool_diagnostic({"resolved_expected_exe": True, "returncode": 0})
    with pytest.raises(probe.Refusal) as caught:
        probe.tool_version_output(bad, diagnostic)
    assert caught.value.code == str(caught.value) == "tool-rejected"
    report = {"source": {"commit": "a" * 40, "tree": "b" * 40}, "checkpoint": "tool",
              "status": "failed", "failure_code": caught.value.code,
              "checks": {"source_bound": True, "runtime_locked": True}, "raw_stdout": bad,
              "tool_diagnostic": diagnostic}
    result = probe.safe_summary(report)
    probe.validate_summary(result)
    assert result["checks"]["source_bound"] and result["checks"]["runtime_locked"]
    assert not result["checks"]["tool_version"] and not result["native_capability_passed"]
    assert not any(word in json.dumps(result) for word in ("PRIVATE", "SECRET", "raw_stdout", "SID"))


@pytest.mark.parametrize("case,shape,match,code,failure", [
    ("missing", None, False, None, "tool-rejected"), ("shim", None, False, None, "tool-rejected"),
    ("wrong-version", "bare", False, 0, "tool-rejected"),
    ("unknown-prefix", "other", True, 0, "tool-rejected"),
    ("nonzero-valid-version", "bare", True, 7, "operation-failed"),
    ("nonzero-private", "other", False, 7, "operation-failed"),
])
def test_tool_stage_real_synthetic_cli_preserves_primary_and_not_executed_cleanup(
        tmp_path, monkeypatch, capsys, case, shape, match, code, failure):
    # Simulated host/preflight only; actual version command subprocess, projection,
    # fsync/readback and stdout are unmocked. No native Windows qualification.
    commit, tree = "a" * 40, "b" * 40
    environment = {"RUNNER_TEMP": str(tmp_path), "GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows",
                   "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": commit}
    monkeypatch.setattr(probe, "os", SimpleNamespace(name="nt", environ=environment, fsync=probe.os.fsync))
    monkeypatch.setattr(probe.sys, "platform", "win32")
    monkeypatch.setattr(probe, "bounded_source_check", lambda *_: None)
    monkeypatch.setattr(probe.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(probe.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(probe.importlib.metadata, "version", lambda name: probe.RUNTIME[name])
    tool = tmp_path / ("winapp.cmd" if case == "shim" else "winapp.exe")
    raw = "0.8.0\n" if case == "wrong-version" else "PRIVATE path API body\n0.7.0\n" if case == "unknown-prefix" else \
          "PRIVATE path SID API body\n" if case == "nonzero-private" else "0.7.0\n"
    tool.write_text("#!" + sys._base_executable + "\nimport sys\nassert sys.argv[1:]==['--version']\n"
                    "sys.stdout.write(" + repr(raw) + ")\nraise SystemExit(" + str(code or 0) + ")\n")
    tool.chmod(0o700)
    monkeypatch.setattr(probe.shutil, "which", lambda *_a, **_k: None if case == "missing" else str(tool))
    monkeypatch.setattr(probe.native, "local_image_path", Path)
    # Watch fixture launches only; version transport uses subprocess.run/Popen.
    monkeypatch.setattr(probe.native, "hold_owned_handle", lambda *_a, **_k: pytest.fail("Qt child must not start"))
    result = probe.execute(commit, tree, tmp_path / "costflow-uia-capability", probe.CONFIRM)
    assert result["schema"] == "costflow.owned_qt_uia_capability.v2"
    assert result["checkpoint"] == "tool" and result["failure_code"] == failure
    assert result["tool_diagnostic"] == {"resolved_expected_exe": case not in {"missing", "shim"},
                                          "stdout_shape": shape, "version_matches": match, "returncode": code}
    assert result["checks"]["source_bound"] and result["checks"]["runtime_locked"]
    assert not result["checks"]["tool_version"] and not result["checks"]["cleanup_passed"]
    assert not any(result["checks"][k] for k in ("child_bound", "window_bound", "explicit_invoke", "counter_one"))
    assert result["hashes"] == dict.fromkeys(("script", "python_image", "winapp_image"))
    stdout = capsys.readouterr().out
    assert json.loads(stdout) == result == probe.validate_summary(result)
    assert (tmp_path / "costflow-uia-capability/safe-summary.json").read_text() == stdout
    assert not any(token in stdout for token in ("PRIVATE", "SID", str(tmp_path), "API body"))


@pytest.mark.parametrize("key,bad", [("resolved_expected_exe", 0), ("version_matches", 1),
                                    ("stdout_shape", "PRIVATE"), ("returncode", True),
                                    ("returncode", 2 ** 32), ("returncode", -(2 ** 31) - 1),
                                    ("raw_api_body", "PRIVATE")])
def test_tool_diagnostic_strict_validator_rejects_wrong_types_unknown_values_and_extra_keys(key, bad):
    value = probe.safe_summary({"source": {"commit": "a" * 40, "tree": "b" * 40}, "checkpoint": "tool"})
    value["tool_diagnostic"][key] = bad
    with pytest.raises(probe.Refusal, match="operation-failed"):
        probe.validate_summary(value)


def test_tool_diagnostic_exact_object_type_cannot_be_replaced_by_dict_subclass():
    class OtherDict(dict):
        pass
    value = probe.safe_summary({"source": {"commit": "a" * 40, "tree": "b" * 40}, "checkpoint": "tool"})
    value["tool_diagnostic"] = OtherDict(value["tool_diagnostic"])
    with pytest.raises(probe.Refusal, match="operation-failed"):
        probe.validate_summary(value)


@pytest.mark.parametrize("code", [-(2 ** 31), -9, 0, 7, 2 ** 32 - 1])
def test_returncode_boundary_projection_is_restricted_and_has_no_other_fields(code):
    value = probe.public_tool_diagnostic({"returncode": code, "path": "PRIVATE", "raw_stdout": "PRIVATE"})
    assert value == {"resolved_expected_exe": False, "stdout_shape": None, "version_matches": False, "returncode": code}
    assert "PRIVATE" not in json.dumps(value)


def test_tool_path_gate_and_version_set_are_unchanged_from_executed_source():
    old = subprocess.run(("git", "show", "42548e92b30b80f28f662df2550b2d2a25babeee:"
                          "scripts/cloud_windows_uia_capability.py"), cwd=probe.ROOT,
                         capture_output=True, check=True, timeout=3).stdout
    current = Path(probe.__file__).read_bytes()
    def gate(raw):
        function = next(node for node in ast.parse(raw).body if isinstance(node, ast.FunctionDef) and node.name == "execute")
        return next(node for node in ast.walk(function) if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name) and node.func.id == "require"
                    and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "tool-rejected")
    assert ast.dump(gate(old)) == ast.dump(gate(current))
    def version_regex(raw):
        return [node.value for node in ast.walk(ast.parse(raw))
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith(r"(?:v)?0\.")]
    assert version_regex(old) == version_regex(current)
