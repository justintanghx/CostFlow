"""Allocate hosted CI's C tests by OS capability; the local full Gate is unchanged."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.phase7s_pytest_lanes import LANE_PYTEST_ARGS  # noqa: E402

DOCKER_RECOVERY = "tests/test_phase9_database_recovery_postgres.py"
DOCKER_POLICY = "tests/test_projection_replay_postgres.py"
# The pre-093 dump uses GRANT ALL. PostgreSQL 17 adds MAINTAIN, changing the
# ACL fingerprint. Restore it on the pinned 15.8 fixture used by the local gate.
LEGACY_SCHEDULE = "tests/test_source_schedule_legacy_postgres.py"
LINUX_MODULES = (DOCKER_RECOVERY, DOCKER_POLICY, LEGACY_SCHEDULE)
PROJECT_READBACK = (
    "tests/test_cloud_edit_responsiveness_postgres.py::"
    "test_two_desktops_edit_code_and_amount_without_waiting_for_other_project[project_fields-production_occ]"
)


def select_nodes(universe: list[str], platform: str) -> list[str]:
    linux = {node for node in universe if node.split("::", 1)[0] in LINUX_MODULES}
    assert linux and len(linux) < len(universe), "C partition is empty or incomplete"
    return sorted(linux if platform == "linux" else set(universe) - linux)


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def run_partition(platform: str, output: Path, *, collect_only: bool) -> int:
    output.mkdir(parents=True, exist_ok=False)
    collected = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            *LANE_PYTEST_ARGS["c"],
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    (output / "collection.stdout.txt").write_text(collected.stdout, encoding="utf-8")
    (output / "collection.stderr.txt").write_text(collected.stderr, encoding="utf-8")
    if collected.returncode:
        return collected.returncode
    universe = sorted(
        {
            line.strip()
            for line in collected.stdout.splitlines()
            if line.startswith("tests/") and "::" in line
        }
    )
    selected = select_nodes(universe, platform)
    receipt = {
        "source_commit": git("rev-parse", "HEAD"),
        "source_tree": git("rev-parse", "HEAD^{tree}"),
        "platform": platform,
        "all_nodeids": universe,
        "selected_nodeids": selected,
        "executed": False,
        "passed": False,
    }
    destination = output / "partition.json"
    destination.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    if collect_only:
        return 0
    assert (os.name == "nt") == (platform == "windows"), "Wrong execution platform"
    assert os.environ.get("COSTFLOW_TEST_POSTGRES_DSN")
    assert os.environ.get("COSTFLOW_TEST_POSTGRES_ADMIN_DSN")
    # The complementary selection is checked again across both CI artifacts.
    selection = list(LINUX_MODULES) if platform == "linux" else ["--ignore=" + module for module in LINUX_MODULES]
    # Keep the two Qt desktop scenarios in separate processes on the hosted
    # Windows runner. Both must supply their exact, disjoint JUnit case sets.
    batches = []
    remaining = set(selected)
    if platform == "windows" and PROJECT_READBACK in remaining:
        batches.append(("project-readback.xml", [PROJECT_READBACK], {PROJECT_READBACK}))
        selection.append("--deselect=" + PROJECT_READBACK)
        remaining.remove(PROJECT_READBACK)
    batches.append(("junit.xml", selection, remaining))
    counts = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
    matched = True
    exit_code = 0
    for name, args, expected in batches:
        junit = output.resolve() / name
        result = subprocess.run(
            [sys.executable, "-m", "pytest", *LANE_PYTEST_ARGS["c"], *args,
             "--junitxml=" + str(junit), "--durations=10"],
            cwd=ROOT,
        )
        exit_code = exit_code or result.returncode
        if not junit.is_file():
            matched = False
            continue
        document = ET.parse(junit).getroot()
        for suite in document.iter("testsuite"):
            for key in counts:
                counts[key] += int(suite.get(key, "0"))
        expected_cases = set()
        for node in expected:
            module, *classes, case_name = node.split("::")
            classname = ".".join([module[:-3].replace("/", "."), *classes])
            expected_cases.add((classname, case_name))
        cases = list(document.iter("testcase"))
        actual_cases = {(case.get("classname"), case.get("name")) for case in cases}
        if len(cases) != len(expected) or actual_cases != expected_cases:
            matched = False
    receipt["executed"] = True
    receipt["exit_code"] = exit_code
    receipt["counts"] = counts
    receipt["executed_nodeids_match"] = matched
    receipt["passed"] = (
        exit_code == 0 and matched and counts["tests"] == len(selected)
        and not any(counts[key] for key in ("failures", "errors", "skipped"))
    )
    destination.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return 0 if receipt["passed"] else 1


def verify(paths: list[Path]) -> None:
    receipts = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    assert len(receipts) == 2 and {r["platform"] for r in receipts} == {"windows", "linux"}
    first, second = receipts
    assert all(r["executed"] and r["passed"] for r in receipts)
    for key in ("source_commit", "source_tree", "all_nodeids"):
        assert first[key] == second[key], "CI partitions were collected from different candidates"
    a, b = (set(r["selected_nodeids"]) for r in receipts)
    assert not a & b and a | b == set(first["all_nodeids"]), "C tests missing or allocated twice"
    print(
        json.dumps(
            {
                "passed": True,
                "source_commit": first["source_commit"],
                "source_tree": first["source_tree"],
                "c_tests": len(a | b),
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=("windows", "linux"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--collect-only", action="store_true")
    parser.add_argument("--verify", nargs=2, type=Path)
    args = parser.parse_args()
    if args.verify:
        verify(args.verify)
    else:
        assert args.platform and args.output
        raise SystemExit(run_partition(args.platform, args.output, collect_only=args.collect_only))
