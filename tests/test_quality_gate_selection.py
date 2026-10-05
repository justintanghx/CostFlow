"""Routine Gate selection must not execute separately authorized experiments."""

import builtins
import hashlib
import json
import runpy
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import phase7s_pytest_lanes as lanes


@pytest.mark.parametrize("platform", ["win32", "darwin"])
@pytest.mark.parametrize("module", [
    "test_fresh_cluster_ci.py",
    "test_native_auth_integration.py",
    "test_native_auth_source_postgres.py",
    "test_ops_backup_metadata_delivery.py",
    "test_ops_host_inventory_install.py",
    "test_private_postgres_source.py",
    "test_real_auth_recovery.py",
])
def test_linux_owner_modules_skip_before_native_imports(monkeypatch, platform, module):
    path = Path(__file__).with_name(module)
    real_import = builtins.__import__

    def importing(name, globals=None, locals=None, fromlist=(), level=0):
        if globals and globals.get("__file__") == str(path):
            if name == "sys":
                return SimpleNamespace(platform=platform)
            if name in {"scripts", "resource", "fcntl"}:
                pytest.fail("non-Linux collection reached Linux owner imports")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", importing)
    with pytest.raises((pytest.skip.Exception, unittest.SkipTest), match="Linux"):
        runpy.run_path(str(path))


@pytest.mark.parametrize("lane", ["a", "b", "c"])
def test_gate_collection_and_execution_exclude_opt_in_experiments(tmp_path, monkeypatch, lane):
    commands = []

    def run(command, repo):
        commands.append(command)
        if "--collect-only" in command:
            return subprocess.CompletedProcess(command, 0, "tests/test_retained.py::test_real\n", "")
        junit = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junit-xml=")))
        junit.write_text('<testsuite tests="1" failures="0" errors="0" skipped="0"/>', encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "1 passed\n", "")

    stream = SimpleNamespace(reconfigure=lambda **kwargs: None, write=lambda value: None)
    monkeypatch.setattr(lanes, "sys", SimpleNamespace(executable=sys.executable, stdout=stream, stderr=stream))
    monkeypatch.setattr(lanes, "_run_captured", run)
    # Even an inherited opt-in flag must not turn a routine Gate into an experiment.
    monkeypatch.setenv("COSTFLOW_RUN_V2_BASELINE", "1")
    monkeypatch.setenv("COSTFLOW_RUN_PRESEED_BASELINE", "1")
    result = lanes._run_lane(tmp_path, tmp_path, lane, postgres_mode="explicit_dsn")
    assert result["ready"] and result["counts"]["tests"] == 1
    assert len(commands) == (2 if lane == "b" else 1)
    for command in commands:
        marker_index = command.index("-m", command.index("pytest") + 1)
        assert command[marker_index + 1] == f"gate_{lane} and not performance_experiment"
        assert "--strict-markers" in command
    if lane == "b":
        assert "tests/test_retained.py" in commands[1]


@pytest.mark.parametrize("counts,exit_code,status", [
    (None, 0, "missing_or_empty_junit"),
    ({"tests": 0, "failures": 0, "errors": 0, "skipped": 0}, 0, "missing_or_empty_junit"),
    ({"tests": 2, "failures": 0, "errors": 0, "skipped": 1}, 0, "explicit_dsn_skip_forbidden"),
    ({"tests": 2, "failures": 1, "errors": 0, "skipped": 0}, 0, "test_failure"),
    ({"tests": 2, "failures": 0, "errors": 1, "skipped": 0}, 0, "test_failure"),
    ({"tests": 2, "failures": 0, "errors": 0, "skipped": 0}, 1, "test_failure"),
])
def test_explicit_postgres_gate_remains_fail_closed(counts, exit_code, status):
    assert lanes._lane_status("c", exit_code=exit_code, counts=counts,
                              postgres_mode="explicit_dsn") == (False, status)


@pytest.mark.parametrize("runtime,admin", [("", ""), ("runtime", ""), ("", "admin")])
def test_candidate_gate_requires_both_postgres_bindings(runtime, admin):
    with pytest.raises(lanes.LaneConfigurationError):
        lanes.postgres_binding_mode(runtime_dsn=runtime, admin_dsn=admin, require_postgres=True)


@pytest.mark.parametrize("defect", ["none", "missing", "duplicate", "extra", "skip", "failure", "error", "counts"])
def test_complete_junit_rejects_false_green(tmp_path, defect):
    case = '<testcase classname="tests.test_retained" name="test_real"/>'
    cases = case
    count = 1
    if defect == "missing":
        cases = ""
    elif defect == "duplicate":
        cases += case
    elif defect == "extra":
        cases += '<testcase classname="tests.test_retained" name="test_other"/>'
    elif defect in ("skip", "failure", "error"):
        tag = "skipped" if defect == "skip" else defect
        cases = case.replace('/>', f'><{tag}/></testcase>')
    elif defect == "counts":
        count = 2
    path = tmp_path / "junit.xml"
    path.write_text(f'<testsuite tests="{count}" failures="0" errors="0" skipped="0">{cases}</testsuite>')
    assert lanes.complete_junit(path, ["tests/test_retained.py::test_real"]) == (defect == "none")


@pytest.mark.parametrize("failing", [False, True])
def test_strict_lane_preserves_real_unittest_subtest_outcomes(tmp_path, failing):
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers =\n    gate_a: retained lane\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_subtest.py").write_text(
        "import unittest, pytest\npytestmark = pytest.mark.gate_a\n"
        "class TestAssertions(unittest.TestCase):\n    def test_parent(self):\n"
        "        for value in (0, 1):\n            with self.subTest(value=value):\n"
        f"                self.assertFalse({failing!r} and value == 0)\n")
    output = tmp_path / "evidence"
    output.mkdir()
    result = lanes._run_lane(tmp_path, output, "a", postgres_mode="explicit_dsn", workers=2,
                             strict_coverage=True)
    assert result["ready"] is not failing
    assert result["collected_nodeids"] == ["tests/test_subtest.py::TestAssertions::test_parent"]
    if not failing:
        assert result["subtests_passed"] == 2
        assert result["counts"] == {"tests": 3, "failures": 0, "errors": 0, "skipped": 0}
    else:
        assert result["counts"]["failures"] > 0


@pytest.mark.parametrize("outcome", ["pass", "failure", "skip", "worker_interrupted"])
def test_real_ci_pytest_entry_stages_and_reads_back_exact_outcomes(tmp_path, outcome):
    """Exercise the retained subprocess runner and real report CLI without a DB."""
    repo = tmp_path / "fixture"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    entry = scripts / "phase7s_pytest_lanes.py"
    shutil.copyfile(lanes.__file__, entry)
    (repo / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
    (repo / "pytest.ini").write_text("[pytest]\nmarkers =\n    gate_a: retained lane\n"
                                    "    gate_b: retained lane\n    gate_c: retained lane\n")
    tests = repo / "tests"
    tests.mkdir()
    (tests / "test_contract.py").write_text(
        "import os, unittest, pytest\npytestmark = pytest.mark.gate_a\n"
        "class TestParent(unittest.TestCase):\n"
        "    def test_subtests(self):\n"
        "        for value in (0, 1):\n"
        "            with self.subTest(value=value):\n"
        "                self.assertLess(value, 2)\n"
        "@pytest.mark.parametrize('value', [0, 1], "
        "ids=['password=synthetic-secret', 'route[::1]'])\n"
        "def test_parameters(value):\n"
        f"    outcome = {outcome!r}\n"
        "    if value == 0 and outcome == 'failure':\n"
        "        pytest.fail('KEEP_SYNTHETIC_FAILURE')\n"
        "    if value == 0 and outcome == 'skip':\n"
        "        pytest.skip('undeclared capability absent')\n"
        "    if value == 0 and outcome == 'worker_interrupted':\n"
        "        os._exit(73)\n"
        "    assert value in (0, 1)\n",
        encoding="utf-8",
    )
    for module, marker in [("test_local_b.py", "b"), ("test_project_navigation_postgres.py", "c"),
                           ("test_local_server.py", "c"), ("test_publication_flow_identity_postgres.py", "c")]:
        (tests / module).write_text(f"import pytest\npytestmark = pytest.mark.gate_{marker}\n"
                                    "def test_local_contract():\n    assert True\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Contract fixture",
                    "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture"], check=True)
    report_root = tmp_path / "reports"
    report_root.mkdir()
    output = report_root / "costflow-lane-a-linux"
    completed = subprocess.run(
        [sys.executable, str(entry), "--lane", "a", "--strict-coverage", "--workers", "2",
         "--evidence-dir", str(output)],
        cwd=repo, capture_output=True, text=True, timeout=45,
    )
    result = json.loads((output / "pytest-lanes.json").read_text())
    lane = result["lanes"][0]
    assert len(lane["collected_nodeids"]) == 3
    assert lane["ready"] is (outcome == "pass")
    assert (completed.returncode == 0) is (outcome == "pass")
    assert lane["coverage_checks"]
    if outcome == "pass":
        assert all(lane["coverage_checks"].values())
        assert lane["subtests_passed"] == 2
        assert lane["counts"] == {"tests": 5, "failures": 0, "errors": 0, "skipped": 0}
    else:
        assert not all(lane["coverage_checks"].values())
    junit = output / "lane-a/pytest.junit.xml"
    assert "synthetic-secret" not in junit.read_text()
    staged = report_root / "staged"
    report_entry = Path(__file__).resolve().parents[1] / "scripts/ci_postgres_partition.py"
    subprocess.run([sys.executable, str(report_entry), "--stage-report", "--platform", "linux",
                    "--report-root", str(report_root), "--output", str(staged)],
                   check=True, capture_output=True, timeout=15)
    originals = [path for path in output.rglob("*") if path.is_file()]
    assert originals
    for original in originals:
        readback = staged / original.relative_to(report_root)
        assert readback.read_bytes() == original.read_bytes()
        assert hashlib.sha256(readback.read_bytes()).digest() == hashlib.sha256(original.read_bytes()).digest()

    # Real pytest outcomes feed the real aggregate CLI. OS/PG binding fields are
    # explicit format fixtures: these local entries claim no native qualification.
    results = {("windows", "a", "whole"): (result, lane)}
    b_output = tmp_path / "b-entry"
    subprocess.run([sys.executable, str(entry), "--lane", "b", "--strict-coverage",
                    "--evidence-dir", str(b_output)], cwd=repo, capture_output=True,
                   text=True, timeout=45, check=True)
    b_summary = json.loads((b_output / "pytest-lanes.json").read_text())
    results[("windows", "b", "whole")] = (b_summary, b_summary["lanes"][0])
    c_collected = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "--strict-markers",
                                  "-m", "gate_c and not performance_experiment"],
                                 cwd=repo, capture_output=True, text=True, timeout=15, check=True)
    c_universe = sorted(line for line in c_collected.stdout.splitlines() if line.startswith("tests/"))
    assert len(c_universe) == 3
    for platform, part, module in [
        ("windows", "whole", "test_project_navigation_postgres.py"),
        ("linux", "server", "test_local_server.py"),
        ("linux", "publication", "test_publication_flow_identity_postgres.py"),
    ]:
        selected_file = tmp_path / f"{platform}-{part}-selection.txt"
        selected_file.write_text(f"tests/{module}::test_local_contract\n")
        c_output = tmp_path / f"{platform}-{part}-entry"
        c_output.mkdir()
        c_junit = c_output / "junit.xml"
        # The retained C entry runs pytest directly; its DB preflight is outside
        # this local pytest/report/aggregate contract fixture.
        c_completed = subprocess.run([
            sys.executable, "-m", "pytest", "--strict-markers", "-m", "gate_c and not performance_experiment",
            "@" + str(selected_file), "--junitxml=" + str(c_junit), "--verbose", "--durations=10",
        ], cwd=repo, capture_output=True, text=True, timeout=45, check=True)
        lanes._sanitize_evidence_file(c_junit)
        c_nodes = selected_file.read_text().splitlines()
        c_counts = lanes._junit_counts(c_junit)
        c_passed = (c_completed.returncode == 0 and all(lanes.junit_coverage_checks(c_junit, c_nodes).values())
                    and not any(c_counts[key] for key in ("failures", "errors", "skipped")))
        assert c_passed
        results[(platform, "c", part)] = (result, {
            "lane_universe": c_universe, "collected_nodeids": c_nodes, "counts": c_counts, "ready": c_passed,
        })
    receipt_paths = []
    for platform, current_lane, part in [
        ("windows", "a", "whole"), ("linux", "a", "whole"),
        ("windows", "b", "whole"), ("linux", "b", "whole"),
        ("windows", "c", "whole"), ("linux", "c", "server"), ("linux", "c", "publication"),
    ]:
        empty = platform == "linux" and current_lane in {"a", "b"}
        summary, executed_lane = results[("windows", current_lane, "whole") if empty
                                         else (platform, current_lane, part)]
        assert summary["source_dirty"] is False
        assert (summary["source_commit"], summary["source_tree"]) == (result["source_commit"], result["source_tree"])
        receipt = {
            "qualification_scope": "local_pytest_entry_contract",
            "native_windows_execution_claimed": False, "native_postgres_execution_claimed": False,
            "source_commit": summary["source_commit"], "source_tree": summary["source_tree"], "source_dirty": False,
            "platform": platform, "lane": current_lane, "partition": part,
            "all_nodeids": executed_lane["lane_universe"],
            "selected_nodeids": [] if empty else executed_lane["collected_nodeids"],
            "executed": not empty, "passed": False if empty else executed_lane["ready"],
            "selection_empty": empty, "counts": {"skipped": 0} if empty else executed_lane["counts"],
            "environment": {
                "contract_fixture": True, "head": summary["source_commit"], "dirty": False,
                "python": "3.13.7", "postgres_version_num": 170011 if platform == "windows" else 150008,
                "lock_sha256": {"cloud-build.lock": "c" * 64, "cloud-dev.lock": "d" * 64},
            },
        }
        receipt_path = tmp_path / f"{platform}-{current_lane}-{part}.json"
        receipt_path.write_text(json.dumps(receipt))
        receipt_paths.append(receipt_path)
    aggregate = subprocess.run([sys.executable, str(report_entry), "--verify", *map(str, receipt_paths)],
                               capture_output=True, text=True, timeout=15)
    assert (aggregate.returncode == 0) is (outcome == "pass")
    if outcome == "pass":
        assert json.loads(aggregate.stdout)["passed"] is True
    else:
        assert "AssertionError" in aggregate.stderr


def test_sanitized_parameter_aliases_remain_incomplete(tmp_path):
    nodeids = ["tests/test_retained.py::test_real[password=one]",
               "tests/test_retained.py::test_real[password=two]"]
    report = tmp_path / "junit.xml"
    report.write_text('<testsuite tests="2" failures="0" errors="0" skipped="0">'
                      '<testcase classname="tests.test_retained" name="test_real[password=[redacted]]"/>'
                      '<testcase classname="tests.test_retained" name="test_real[password=[redacted]]"/>'
                      '</testsuite>')
    assert not lanes.junit_coverage_checks(report, nodeids)["unique_expected_identities"]
    assert not lanes.complete_junit(report, nodeids)


@pytest.mark.parametrize("module,function,lane,expected", [
    ("tests/test_real_auth_stack.py", "test_native_fixture_signal_and_port_cleanup", "a", "linux"),
    ("tests/test_source_refresh_postgres.py", "test_source_inventory_http_requires_permission_and_valid_identity", "c", "windows"),
    ("tests/test_read_inno_payload.py", "test_extracted_bytes_rechecked_after_final_tool_readback", "b", "linux"),
])
def test_parameter_separators_cannot_change_real_platform_ownership(module, function, lane, expected):
    from scripts.ci_postgres_partition import node_platform

    assert node_platform(f"{module}::{function}", lane) == expected
    assert node_platform(f"{module}::{function}[left::right]", lane) == expected


def test_real_pytest_junit_preserves_class_names_and_parameter_suffixes(tmp_path):
    """Use pytest's own collection/JUnit to check eleven non-colliding identities."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_identity.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('value', range(9), ids=[\n"
        "    'plain', 'left::right', 'route[::1]', 'left[right::tail]',\n"
        "    'password=synthetic-secret', 'postgres://user:synthetic-secret@localhost/db',\n"
        "    'quote\\\"<&>', 'spaces in id', 'TestClass::test_same',\n"
        "])\n"
        "def test_parameters(value):\n    assert value >= 0\n"
        "class TestFirst:\n    def test_same(self):\n        assert True\n"
        "class TestSecond:\n    def test_same(self):\n        assert True\n",
        encoding="utf-8",
    )
    collected = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q"],
                               cwd=tmp_path, capture_output=True, text=True, timeout=15, check=True)
    nodeids = [line for line in collected.stdout.splitlines() if line.startswith("tests/")]
    assert len(nodeids) == 11
    report = tmp_path / "junit.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-q", f"--junitxml={report}"],
                   cwd=tmp_path, capture_output=True, text=True, timeout=15, check=True)
    lanes._sanitize_evidence_file(report)
    assert "synthetic-secret" not in report.read_text()
    assert len({lanes.junit_node_identity(node) for node in nodeids}) == 11
    assert lanes.complete_junit(report, nodeids)
    assert not lanes.complete_junit(report, nodeids + [nodeids[0]])


@pytest.mark.parametrize("refused,timed_out", [(111, 110), (10061, 10060)])
def test_real_collection_errno_cases_use_stable_semantic_ids(refused, timed_out):
    """Collect the retained cases with both errno tables; no OS qualification."""
    command = (
        f"import errno, pytest; errno.ECONNREFUSED={refused}; errno.ETIMEDOUT={timed_out}; "
        "raise SystemExit(pytest.main(['--collect-only', '-q', 'tests/test_real_auth_stack.py', "
        "'-k', 'test_port_absence_requires_positive_refusal']))"
    )
    collected = subprocess.run([sys.executable, "-c", command], cwd=Path(__file__).resolve().parents[1],
                               capture_output=True, text=True, timeout=15, check=True)
    nodeids = [line for line in collected.stdout.splitlines() if line.startswith("tests/")]
    assert nodeids == [
        f"tests/test_real_auth_stack.py::test_port_absence_requires_positive_refusal[{name}]"
        for name in ("connected", "connection-refused", "access-denied", "timed-out")
    ]


@pytest.mark.parametrize("allowed", [False, True])
def test_exact_optional_skip_remains_visible_and_cannot_admit_another_node(tmp_path, allowed):
    report = tmp_path / "junit.xml"
    report.write_text('<testsuite tests="1" failures="0" errors="0" skipped="1">'
                     '<testcase classname="tests.test_opt_in" name="test_owner_input">'
                     '<skipped message="external owner input absent"/></testcase></testsuite>')
    node = "tests/test_opt_in.py::test_owner_input"
    skips = frozenset({node if allowed else "tests/test_opt_in.py::test_another"})
    assert lanes.complete_junit(report, [node], allowed_skips=skips) is allowed


def test_strict_lane_rejects_inherited_selection_before_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k one_case")
    with pytest.raises(lanes.LaneConfigurationError, match="PYTEST_ADDOPTS"):
        lanes._run_lane(tmp_path, tmp_path, "a", postgres_mode="explicit_dsn", strict_coverage=True)


def test_strict_lane_collects_and_checks_actual_nodes(tmp_path, monkeypatch):
    def run(command, repo):
        if "--collect-only" in command:
            return subprocess.CompletedProcess(command, 0, "tests/test_retained.py::test_real\n", "")
        junit = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junit-xml=")))
        junit.write_text('<testsuite tests="1" failures="0" errors="0" skipped="0">'
                         '<testcase classname="tests.test_retained" name="test_wrong"/></testsuite>')
        return subprocess.CompletedProcess(command, 0, "", "")

    stream = SimpleNamespace(reconfigure=lambda **kwargs: None, write=lambda value: None)
    monkeypatch.setattr(lanes, "sys", SimpleNamespace(executable=sys.executable, stdout=stream, stderr=stream))
    monkeypatch.setattr(lanes, "_run_captured", run)
    result = lanes._run_lane(tmp_path, tmp_path, "a", postgres_mode="explicit_dsn", strict_coverage=True)
    assert not result["ready"]
    assert result["collected_nodeids"] == ["tests/test_retained.py::test_real"]


@pytest.mark.parametrize("contents", ["", "tests/x.py::test_a\ntests/x.py::test_a\n",
                                      "tests/other.py::test_a\n", " tests/x.py::test_a\n"])
def test_reviewed_node_selection_rejects_empty_duplicate_stale_and_whitespace(tmp_path, contents):
    path = tmp_path / "nodes.txt"
    path.write_text(contents)
    with pytest.raises(lanes.LaneConfigurationError):
        lanes.selected_nodeids(path, ["tests/x.py::test_a"])


@pytest.mark.parametrize("lane", ["a", "b"])
def test_reviewed_selection_accounts_for_gap_and_rejects_nonzero_process(tmp_path, monkeypatch, lane):
    selected = tmp_path / "selection.txt"
    selected.write_text("tests/first.py::test_one\ntests/second.py::test_two\n")
    executed = []

    def run(command, repo):
        if "--collect-only" in command:
            return subprocess.CompletedProcess(command, 0,
                "tests/first.py::test_one\ntests/first.py::test_omitted\ntests/second.py::test_two\n", "")
        argument_file = Path(next(arg[1:] for arg in command if arg.startswith("@")))
        nodes = argument_file.read_text().splitlines()
        executed.extend(nodes)
        path = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junit-xml=")))
        cases = "".join(f'<testcase classname="{node.split("::")[0][:-3].replace("/", ".")}" '
                        f'name="{node.split("::")[1]}"/>' for node in nodes)
        path.write_text(f'<testsuite tests="{len(nodes)}" failures="0" errors="0" skipped="0">'
                        f'{cases}</testsuite>')
        return subprocess.CompletedProcess(command, 1 if nodes[0].startswith("tests/first") else 0, "", "")

    stream = SimpleNamespace(reconfigure=lambda **kwargs: None, write=lambda value: None)
    monkeypatch.setattr(lanes, "sys", SimpleNamespace(executable=sys.executable, stdout=stream, stderr=stream))
    monkeypatch.setattr(lanes, "_run_captured", run)
    result = lanes._run_lane(tmp_path, tmp_path, lane, postgres_mode="explicit_dsn",
                             strict_coverage=True, nodeids_file=selected)
    assert executed == ["tests/first.py::test_one", "tests/second.py::test_two"]
    assert not result["ready"] and not result["full_lane"]
    assert result["coverage_scope"] == "reviewed_node_selection"
    assert result["unexecuted_nodeids"] == ["tests/first.py::test_omitted"]
