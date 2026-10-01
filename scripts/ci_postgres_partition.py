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

from scripts import cloud_dev  # noqa: E402
from scripts.phase7s_pytest_lanes import complete_junit  # noqa: E402

DOCKER_RECOVERY = "tests/test_phase9_database_recovery_postgres.py"


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def execution_environment(platform: str) -> dict:
    """Fail before fixtures if the candidate, locks, OS or DB binding drift."""
    if (os.name == "nt") != (platform == "windows"):
        raise RuntimeError("Wrong execution platform")
    cloud_dev.check_python()
    cloud_dev.check_locks()
    result = cloud_dev.identity()
    if result["dirty"]:
        raise RuntimeError("C qualification requires a clean committed candidate")
    command = "finance-windows" if platform == "windows" else "finance-pg"
    # Reuse the already exercised loopback/role/routing and exact PG version checks.
    cloud_dev.check_qualification_database(command)
    result["postgres_version_num"] = cloud_dev.QUALIFICATION_PG[command]
    return result


def run_partition(platform: str, output: Path, *, collect_only: bool) -> int:
    if os.environ.get("PYTEST_ADDOPTS", "").strip():
        raise ValueError("Remove PYTEST_ADDOPTS for complete qualification")
    environment = None if collect_only else execution_environment(platform)
    output.mkdir(parents=True, exist_ok=False)
    collected = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "--strict-markers",
            "-m",
            "gate_c and not performance_experiment",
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
    recovery = {node for node in universe if node.split("::", 1)[0] == DOCKER_RECOVERY}
    assert recovery and len(recovery) < len(universe), "C partition is empty or incomplete"
    selected = sorted(recovery if platform == "linux" else set(universe) - recovery)
    receipt = {
        "source_commit": git("rev-parse", "HEAD"),
        "source_tree": git("rev-parse", "HEAD^{tree}"),
        "source_dirty": bool(git("status", "--porcelain")),
        "environment": environment,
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
    selection = [DOCKER_RECOVERY] if platform == "linux" else ["--ignore=" + DOCKER_RECOVERY]
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--strict-markers",
            "-m",
            "gate_c and not performance_experiment",
            *selection,
            "--junitxml=" + str(output.resolve() / "junit.xml"),
            "--durations=10",
        ],
        cwd=ROOT,
    )
    receipt["executed"] = True
    receipt["exit_code"] = result.returncode
    junit = output / "junit.xml"
    if junit.is_file():
        document = ET.parse(junit).getroot()
        suites = list(document.iter("testsuite"))
        counts = {
            key: sum(int(suite.get(key, "0")) for suite in suites)
            for key in ("tests", "failures", "errors", "skipped")
        }
        expected_cases = set()
        for node in selected:
            module, *classes, name = node.split("::")
            classname = ".".join([module[:-3].replace("/", "."), *classes])
            expected_cases.add((classname, name))
        actual_cases = {
            (case.get("classname"), case.get("name")) for case in document.iter("testcase")
        }
        receipt["counts"] = counts
        receipt["executed_nodeids_match"] = actual_cases == expected_cases
        receipt["passed"] = (
            result.returncode == 0
            and counts["tests"] == len(selected)
            and receipt["executed_nodeids_match"]
            and not any(counts[key] for key in ("failures", "errors", "skipped"))
            and complete_junit(junit, selected)
        )
    destination.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return 0 if receipt["passed"] else 1


def verify(paths: list[Path]) -> None:
    receipts = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    assert len(receipts) == 2 and {r["platform"] for r in receipts} == {"windows", "linux"}
    first, second = receipts
    assert all(r["executed"] and r["passed"] for r in receipts)
    assert all(r.get("source_dirty") is False for r in receipts), "Missing or dirty CI identity"
    for receipt in receipts:
        environment = receipt.get("environment") or {}
        expected_pg = 170011 if receipt["platform"] == "windows" else 150008
        assert environment.get("postgres_version_num") == expected_pg, "Wrong or absent PG version"
        assert environment.get("head") == receipt["source_commit"], "Environment source differs"
        assert environment.get("dirty") is False, "Missing or dirty environment identity"
        assert environment.get("python") == "3.13.7", "Wrong or absent Python version"
        assert set(environment.get("lock_sha256", {})) == {"cloud-build.lock", "cloud-dev.lock"}
    assert first["environment"]["lock_sha256"] == second["environment"]["lock_sha256"], "Different locks"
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
