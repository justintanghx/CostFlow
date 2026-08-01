#!/usr/bin/env python3
"""Run the deterministic Phase 7S pytest lanes with P/T-bound receipts."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    from phase7s_identity import (
        canonical_text_descriptor,
        file_descriptor,
        write_identity_manifests,
    )
else:
    from scripts.phase7s_identity import (
        canonical_text_descriptor,
        file_descriptor,
        write_identity_manifests,
    )


LANE_PYTEST_ARGS = {
    "a": ("--strict-markers", "-n", "8", "--dist", "loadfile", "-m", "gate_a"),
    "b": ("--strict-markers", "-m", "gate_b"),
    "c": ("--strict-markers", "-m", "gate_c"),
}
LANE_ORDER = ("a", "b", "c")
MODULE_ISOLATED_LANES = frozenset({"b"})
RUNTIME_DSN_ENV = "COSTFLOW_TEST_POSTGRES_DSN"
ADMIN_DSN_ENV = "COSTFLOW_TEST_POSTGRES_ADMIN_DSN"


class LaneConfigurationError(ValueError):
    """Raised when the real-PostgreSQL binding is only partially configured."""


def identity_hashes_match(before: dict[str, Any], after: dict[str, Any]) -> bool:
    return all(
        before[kind]["identity_sha256"] == after[kind]["identity_sha256"] for kind in ("P", "T")
    )


def collected_lane_modules(stdout: str) -> tuple[str, ...]:
    modules: list[str] = []
    for raw_line in stdout.splitlines():
        nodeid = raw_line.strip()
        if "::" not in nodeid:
            continue
        module = nodeid.split("::", 1)[0].replace("\\", "/")
        if not module.startswith("tests/") or not module.endswith(".py"):
            continue
        if module not in modules:
            modules.append(module)
    return tuple(modules)


def postgres_binding_mode(*, runtime_dsn: str, admin_dsn: str) -> str:
    runtime_present = bool(str(runtime_dsn or "").strip())
    admin_present = bool(str(admin_dsn or "").strip())
    if runtime_present != admin_present:
        raise LaneConfigurationError("both runtime and admin PostgreSQL DSNs are required")
    return "explicit_dsn" if runtime_present else "missing_dsn"


def _junit_counts(path: Path) -> dict[str, int]:
    root = ET.parse(path).getroot()
    nodes = (
        [root]
        if root.tag == "testsuite" or root.attrib.get("tests")
        else list(root.findall("testsuite"))
    )
    if not nodes:
        raise ValueError("JUnit report contains no testsuite counters")
    return {
        name: sum(int(node.attrib.get(name, "0")) for node in nodes)
        for name in ("tests", "failures", "errors", "skipped")
    }


def _write_json(path: Path, payload: Any) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def _merge_junit_reports(paths: list[Path], destination: Path) -> None:
    root = ET.Element("testsuites")
    totals = {name: 0 for name in ("tests", "failures", "errors", "skipped")}
    for path in paths:
        source = ET.parse(path).getroot()
        suites = [source] if source.tag == "testsuite" else list(source.findall("testsuite"))
        if not suites:
            raise ValueError(f"JUnit report contains no testsuite: {path}")
        for suite in suites:
            root.append(suite)
            for name in totals:
                totals[name] += int(suite.attrib.get(name, "0"))
    for name, value in totals.items():
        root.set(name, str(value))
    ET.indent(root)
    ET.ElementTree(root).write(destination, encoding="utf-8", xml_declaration=True)


def _run_captured(command: list[str], repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=repo,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )


def _lane_ready(
    lane: str,
    *,
    exit_code: int,
    counts: dict[str, int] | None,
    postgres_mode: str,
) -> tuple[bool, str]:
    if counts is None or counts["tests"] <= 0:
        return False, "missing_or_empty_junit"
    if exit_code != 0 or counts["failures"] or counts["errors"]:
        return False, "test_failure"
    if lane != "c":
        return True, "executed"
    if postgres_mode == "missing_dsn":
        ready = counts["skipped"] == counts["tests"]
        return ready, "skipped_missing_dsn" if ready else "missing_dsn_not_fully_skipped"
    ready = counts["skipped"] == 0
    return ready, "executed_explicit_dsn" if ready else "explicit_dsn_skip_forbidden"


def _run_lane(
    repo: Path,
    evidence_dir: Path,
    lane: str,
    *,
    expected_p: str,
    postgres_mode: str,
) -> dict[str, Any]:
    lane_root = evidence_dir / f"lane-{lane}"
    lane_root.mkdir()
    before = write_identity_manifests(repo, lane_root / "identity-before")
    if expected_p and before["P"]["identity_sha256"] != expected_p:
        raise RuntimeError("Phase 7S lane would run against a changed P identity")
    junit = lane_root / "pytest.junit.xml"
    stdout_path = lane_root / "pytest.stdout.txt"
    stderr_path = lane_root / "pytest.stderr.txt"
    commands: list[list[str]] = []
    shards: list[dict[str, Any]] = []
    collection: dict[str, Any] | None = None
    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []
    exit_code = 0
    if lane in MODULE_ISOLATED_LANES:
        collection_command = [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "--strict-markers",
            "-m",
            f"gate_{lane}",
        ]
        collected = _run_captured(collection_command, repo)
        collection_stdout = lane_root / "collection.stdout.txt"
        collection_stderr = lane_root / "collection.stderr.txt"
        collection_stdout.write_text(collected.stdout, encoding="utf-8", newline="\n")
        collection_stderr.write_text(collected.stderr, encoding="utf-8", newline="\n")
        modules = collected_lane_modules(collected.stdout)
        collection = {
            "command": collection_command,
            "exit_code": collected.returncode,
            "modules": list(modules),
            "stdout": file_descriptor(collection_stdout),
            "stderr": file_descriptor(collection_stderr),
        }
        if collected.returncode != 0 or not modules:
            exit_code = collected.returncode or 5
            stdout_chunks.append(collected.stdout)
            stderr_chunks.append(collected.stderr)
        else:
            shard_junits: list[Path] = []
            for index, module in enumerate(modules, start=1):
                stem = Path(module).stem
                shard_junit = lane_root / f"shard-{index:02d}-{stem}.junit.xml"
                shard_stdout = lane_root / f"shard-{index:02d}-{stem}.stdout.txt"
                shard_stderr = lane_root / f"shard-{index:02d}-{stem}.stderr.txt"
                command = [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    *LANE_PYTEST_ARGS[lane],
                    module,
                    f"--junit-xml={shard_junit}",
                ]
                commands.append(command)
                completed = _run_captured(command, repo)
                shard_stdout.write_text(completed.stdout, encoding="utf-8", newline="\n")
                shard_stderr.write_text(completed.stderr, encoding="utf-8", newline="\n")
                stdout_chunks.append(completed.stdout)
                stderr_chunks.append(completed.stderr)
                shard_counts = _junit_counts(shard_junit) if shard_junit.is_file() else None
                if shard_junit.is_file():
                    shard_junits.append(shard_junit)
                if completed.returncode != 0 and exit_code == 0:
                    exit_code = completed.returncode
                shards.append(
                    {
                        "module": module,
                        "command": command,
                        "exit_code": completed.returncode,
                        "counts": shard_counts,
                        "junit": (file_descriptor(shard_junit) if shard_junit.is_file() else None),
                        "stdout": file_descriptor(shard_stdout),
                        "stderr": file_descriptor(shard_stderr),
                    }
                )
            if len(shard_junits) == len(modules):
                _merge_junit_reports(shard_junits, junit)
            elif exit_code == 0:
                exit_code = 1
    else:
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            *LANE_PYTEST_ARGS[lane],
            f"--junit-xml={junit}",
        ]
        commands.append(command)
        completed = _run_captured(command, repo)
        exit_code = completed.returncode
        stdout_chunks.append(completed.stdout)
        stderr_chunks.append(completed.stderr)
    stdout_text = "".join(stdout_chunks)
    stderr_text = "".join(stderr_chunks)
    stdout_path.write_text(stdout_text, encoding="utf-8", newline="\n")
    stderr_path.write_text(stderr_text, encoding="utf-8", newline="\n")
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    sys.stdout.write(stdout_text)
    sys.stderr.write(stderr_text)
    counts = _junit_counts(junit) if junit.is_file() else None
    after = write_identity_manifests(repo, lane_root / "identity-after")
    identities_stable = identity_hashes_match(before, after)
    ready, status = _lane_ready(
        lane,
        exit_code=exit_code,
        counts=counts,
        postgres_mode=postgres_mode,
    )
    ready = ready and identities_stable
    if not identities_stable:
        status = "identity_changed_during_lane"
    receipt = {
        "schema": "costflow.phase7s.pytest_lane.v1",
        "lane": lane.upper(),
        "commands": commands,
        "collection": collection,
        "shards": shards,
        "exit_code": exit_code,
        "counts": counts,
        "postgres_binding_mode": postgres_mode if lane == "c" else "not_applicable",
        "status": status,
        "ready": ready,
        "P": after["P"],
        "T": after["T"],
        "identities_stable_during_lane": identities_stable,
        "junit": file_descriptor(junit) if junit.is_file() else None,
        "stdout": file_descriptor(stdout_path),
        "stderr": file_descriptor(stderr_path),
    }
    receipt_path = lane_root / "lane-receipt.json"
    _write_json(receipt_path, receipt)
    return {**receipt, "receipt": file_descriptor(receipt_path)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lane", choices=(*LANE_ORDER, "all"), required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument(
        "--expected-p",
        default=os.environ.get("COSTFLOW_PHASE7S_BASELINE_P", "").strip().lower(),
    )
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    evidence_dir = args.evidence_dir.resolve()
    if evidence_dir.exists():
        raise SystemExit(f"evidence directory must be new: {evidence_dir}")
    evidence_dir.mkdir(parents=True)
    postgres_mode = postgres_binding_mode(
        runtime_dsn=os.environ.get(RUNTIME_DSN_ENV, ""),
        admin_dsn=os.environ.get(ADMIN_DSN_ENV, ""),
    )
    selected = LANE_ORDER if args.lane == "all" else (args.lane,)
    lanes = [
        _run_lane(
            repo,
            evidence_dir,
            lane,
            expected_p=args.expected_p,
            postgres_mode=postgres_mode,
        )
        for lane in selected
    ]
    identities = write_identity_manifests(repo, evidence_dir / "identity-final")
    plan = canonical_text_descriptor(repo / "docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md")
    receipt = {
        "schema": "costflow.phase7s.pytest_lanes.v1",
        "selected": list(selected),
        "ready": all(lane["ready"] for lane in lanes),
        "postgres_binding_mode": postgres_mode,
        "canonical_plan": plan,
        "P": identities["P"],
        "T": identities["T"],
        "lanes": lanes,
        "formal_performance_started": False,
        "formal_acceptance_started": False,
    }
    _write_json(evidence_dir / "phase7s-pytest-lanes.json", receipt)
    return 0 if receipt["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
