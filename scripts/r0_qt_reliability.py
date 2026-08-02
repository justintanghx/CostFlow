#!/usr/bin/env python3
"""Run immutable fresh-process R0 Qt reliability sample sets."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import psutil

if __package__ in {None, ""}:
    from phase7s_identity import file_descriptor, write_identity_manifests
else:
    from scripts.phase7s_identity import file_descriptor, write_identity_manifests


TARGET_NODE = (
    "tests/test_signed_gui_acceptance.py::"
    "test_perform_qt_action_drives_ramp_form_file_and_preview_cancel"
)
SIGNED_GUI_MODULE = "tests/test_signed_gui_acceptance.py"
EXPECTED_P = "63571feecc46eb21e7fd4aa94e862a49e74b99d6bb738097537369cc18f4b1c1"
CAUSAL_INJECTION = "queued_clock_jump_after_entry"
CALLBACK_OWNERSHIP_INJECTION = "release_A_callback_during_B_cancelled_modal"
DIAGNOSTIC_PROBE_SECONDS = 5.0
SAMPLE_HARD_CAP_SECONDS = 180.0
REQUIRED_MODAL_OPERATIONS = {
    "click_source_import:ramp",
    "select_form:other_ramp",
    "select_bound_fixture",
    "cancel_preview",
    "acknowledge_cancelled",
    "close_after_cancel",
}
FIXED_SAMPLE_COUNTS = {
    "diagnose-ownership": 10,
    "verify-ownership": 10,
    "diagnose-causal": 10,
    "verify-causal": 10,
    "qualify-exact": 300,
    "qualify-module": 30,
    "qualify-gate-b-normal": 20,
    "qualify-gate-b-load": 20,
}
_LOAD_CODE = "while True:\n sum(range(20000))"


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _junit_counts(path: Path) -> dict[str, int] | None:
    if not path.is_file():
        return None
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    if not suites:
        return None
    return {
        name: sum(int(suite.attrib.get(name, "0")) for suite in suites)
        for name in ("tests", "failures", "errors", "skipped")
    }


def _command_for(kind: str, sample_root: Path) -> tuple[list[str], Path | None]:
    if kind in {
        "diagnose-ownership",
        "verify-ownership",
        "diagnose-causal",
        "verify-causal",
        "qualify-exact",
    }:
        junit = sample_root / "pytest.junit.xml"
        return [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            TARGET_NODE,
            f"--junit-xml={junit}",
        ], junit
    if kind == "qualify-module":
        junit = sample_root / "pytest.junit.xml"
        return [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            SIGNED_GUI_MODULE,
            f"--junit-xml={junit}",
        ], junit
    evidence = sample_root / "gate-b"
    return [
        sys.executable,
        "scripts/phase7s_pytest_lanes.py",
        "--lane",
        "b",
        "--evidence-dir",
        str(evidence),
        "--expected-p",
        EXPECTED_P,
    ], None


def _process_snapshot(process: psutil.Process) -> dict[str, Any]:
    try:
        children = process.children(recursive=True)
        return {
            "running": process.is_running(),
            "status": process.status(),
            "thread_count": process.num_threads(),
            "children": [
                {"pid": child.pid, "name": child.name(), "status": child.status()}
                for child in children
                if child.is_running()
            ],
        }
    except (psutil.Error, OSError):
        return {"running": False, "status": "unavailable", "thread_count": 0, "children": []}


def _terminate_owned(process: subprocess.Popen[Any]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _run_sample(repo: Path, root: Path, kind: str, index: int) -> dict[str, Any]:
    sample_root = root / f"sample-{index:03d}"
    sample_root.mkdir()
    stdout_path = sample_root / "stdout.txt"
    stderr_path = sample_root / "stderr.txt"
    diagnostic_path = sample_root / "qt-sample.json"
    command, junit_path = _command_for(kind, sample_root)
    env = dict(os.environ)
    env["COSTFLOW_R0_SAMPLE_RECEIPT"] = str(diagnostic_path)
    if kind in {"diagnose-causal", "verify-causal"}:
        env["COSTFLOW_R0_CAUSAL_INJECTION"] = CAUSAL_INJECTION
    else:
        env.pop("COSTFLOW_R0_CAUSAL_INJECTION", None)
    if kind in {"diagnose-ownership", "verify-ownership"}:
        env["COSTFLOW_R0_CALLBACK_OWNERSHIP_INJECTION"] = CALLBACK_OWNERSHIP_INJECTION
    else:
        env.pop("COSTFLOW_R0_CALLBACK_OWNERSHIP_INJECTION", None)
    controlled_load = kind == "qualify-gate-b-load"
    load_processes: list[subprocess.Popen[Any]] = []
    if controlled_load:
        for _ in range(2):
            load_processes.append(
                subprocess.Popen(
                    [sys.executable, "-c", _LOAD_CODE],
                    cwd=repo,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            )
    started = time.monotonic()
    seen_children: dict[int, psutil.Process] = {}
    probe: dict[str, Any] | None = None
    hard_cap_expired = False
    with stdout_path.open("wb") as stdout_handle, stderr_path.open("wb") as stderr_handle:
        process = subprocess.Popen(
            command,
            cwd=repo,
            env=env,
            stdout=stdout_handle,
            stderr=stderr_handle,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        observed = psutil.Process(process.pid)
        while process.poll() is None:
            try:
                for child in observed.children(recursive=True):
                    seen_children[child.pid] = child
            except (psutil.Error, OSError):
                pass
            elapsed = time.monotonic() - started
            if probe is None and elapsed >= DIAGNOSTIC_PROBE_SECONDS:
                probe = _process_snapshot(observed)
            if elapsed >= SAMPLE_HARD_CAP_SECONDS:
                hard_cap_expired = True
                _terminate_owned(process)
                break
            time.sleep(0.02)
        exit_code = process.wait()
    for load in load_processes:
        _terminate_owned(load)
    residual_children = []
    for pid, child in sorted(seen_children.items()):
        try:
            if child.is_running():
                residual_children.append(
                    {"pid": pid, "name": child.name(), "status": child.status()}
                )
        except (psutil.Error, OSError):
            continue
    stdout_text = stdout_path.read_text(encoding="utf-8", errors="replace")
    stderr_text = stderr_path.read_text(encoding="utf-8", errors="replace")
    diagnostic = (
        json.loads(diagnostic_path.read_text(encoding="utf-8"))
        if diagnostic_path.is_file()
        else None
    )
    gate_receipt_path = sample_root / "gate-b" / "phase7s-pytest-lanes.json"
    gate_receipt = (
        json.loads(gate_receipt_path.read_text(encoding="utf-8"))
        if gate_receipt_path.is_file()
        else None
    )
    error_text = "\n".join((stdout_text, stderr_text, str((diagnostic or {}).get("error") or "")))
    deadline = "modal_driver_deadline_exceeded" in error_text
    modal_operations = {
        str(row.get("operation") or "") for row in (diagnostic or {}).get("modal_sequence", [])
    }
    if diagnostic and not modal_operations and deadline:
        modal_operations = {
            operation
            for operation in REQUIRED_MODAL_OPERATIONS
            if operation in str(diagnostic.get("error") or "")
        }
    target_pass = bool(diagnostic and diagnostic.get("result") == "PASS")
    clean_teardown = bool(
        diagnostic
        and not diagnostic.get("watchdog_threads_after")
        and not diagnostic.get("visible_qt_dialogs_after")
        and not residual_children
    )
    callback_ownership = list((diagnostic or {}).get("callback_ownership") or [])
    ownership_events = {str(row.get("event") or "") for row in callback_ownership}
    ownership_crossing_observed = bool(
        {
            "callback_registered",
            "action_finished",
            "action_started",
            "modal_shown",
            "callback_executed",
            "callback_returned",
        }.issubset(ownership_events)
        and any(
            row.get("event") == "callback_registered" and row.get("callback_owner") == "A"
            for row in callback_ownership
        )
        and any(
            row.get("event") == "action_finished"
            and row.get("action_owner") == "A"
            and row.get("pending_callback_count") == 1
            for row in callback_ownership
        )
        and any(
            row.get("event") == "modal_shown"
            and row.get("action_owner") == "B"
            and row.get("modal_title") == "Import Cancelled"
            for row in callback_ownership
        )
        and any(
            row.get("event") == "callback_executed"
            and row.get("callback_owner") == "A"
            and row.get("current_action_owner") == "B"
            and row.get("modal_title") == "Import Cancelled"
            and row.get("modal_visible_before") is True
            for row in callback_ownership
        )
    )
    stale_callback_effect = bool(
        ownership_crossing_observed
        and any(
            row.get("event") == "callback_returned"
            and row.get("callback_owner") == "A"
            and row.get("current_action_owner") == "B"
            and row.get("modal_visible_after") is False
            for row in callback_ownership
        )
    )
    stale_callback_rendered_inert = bool(
        ownership_crossing_observed
        and any(
            row.get("event") == "callback_returned"
            and row.get("callback_owner") == "A"
            and row.get("current_action_owner") == "B"
            and row.get("modal_visible_after") is True
            for row in callback_ownership
        )
    )
    archived_incomplete_sequence = bool(
        {
            "click_source_import:ramp",
            "select_form:other_ramp",
            "select_bound_fixture",
            "cancel_preview",
        }.issubset(modal_operations)
        and "acknowledge_cancelled" not in modal_operations
        and "close_after_cancel" not in modal_operations
    )
    if kind == "diagnose-ownership":
        accepted = bool(
            exit_code != 0
            and deadline
            and not target_pass
            and ownership_crossing_observed
            and stale_callback_effect
            and archived_incomplete_sequence
            and not hard_cap_expired
            and not residual_children
        )
    elif kind == "verify-ownership":
        accepted = bool(
            exit_code == 0
            and target_pass
            and not deadline
            and ownership_crossing_observed
            and stale_callback_rendered_inert
            and not stale_callback_effect
            and clean_teardown
            and not hard_cap_expired
            and REQUIRED_MODAL_OPERATIONS.issubset(modal_operations)
        )
    elif kind == "diagnose-causal":
        accepted = bool(
            exit_code != 0
            and deadline
            and not target_pass
            and not hard_cap_expired
            and not residual_children
            and {"click_source_import:ramp"}.issubset(modal_operations)
        )
    else:
        accepted = bool(
            exit_code == 0
            and target_pass
            and not deadline
            and clean_teardown
            and not hard_cap_expired
            and REQUIRED_MODAL_OPERATIONS.issubset(modal_operations)
        )
        if gate_receipt is not None:
            accepted = accepted and bool(gate_receipt.get("ready"))
    return {
        "sample": index,
        "kind": kind,
        "command": command,
        "controlled_load": controlled_load,
        "diagnostic_probe_seconds": DIAGNOSTIC_PROBE_SECONDS,
        "probe": probe,
        "formal_timeout_changed": False,
        "exit_code": exit_code,
        "duration_ms": round((time.monotonic() - started) * 1000.0, 3),
        "deadline_count": int(deadline),
        "residual_child_process_count": len(residual_children),
        "residual_children": residual_children,
        "discarded": False,
        "missing_sample_receipt": diagnostic is None,
        "modal_operations": sorted(modal_operations),
        "clean_teardown": clean_teardown,
        "callback_ownership": callback_ownership,
        "ownership_crossing_observed": ownership_crossing_observed,
        "stale_callback_effect": stale_callback_effect,
        "stale_callback_rendered_inert": stale_callback_rendered_inert,
        "archived_incomplete_sequence": archived_incomplete_sequence,
        "accepted": accepted,
        "junit_counts": _junit_counts(junit_path) if junit_path else None,
        "stdout": file_descriptor(stdout_path),
        "stderr": file_descriptor(stderr_path),
        "qt_sample": file_descriptor(diagnostic_path) if diagnostic_path.is_file() else None,
        "gate_b_receipt": file_descriptor(gate_receipt_path)
        if gate_receipt_path.is_file()
        else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=tuple(FIXED_SAMPLE_COUNTS), required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    output = args.output_dir.resolve()
    checkpoint = args.checkpoint.resolve()
    if output.exists():
        raise SystemExit(f"output directory must be new: {output}")
    if not checkpoint.is_file():
        raise SystemExit(f"checkpoint missing: {checkpoint}")
    output.mkdir(parents=True)
    identity_before = write_identity_manifests(repo, output / "identity-before")
    if identity_before["P"]["identity_sha256"] != EXPECTED_P:
        raise SystemExit("R0 runner refuses changed P identity")
    count = FIXED_SAMPLE_COUNTS[args.kind]
    samples = [_run_sample(repo, output, args.kind, index) for index in range(1, count + 1)]
    identity_after = write_identity_manifests(repo, output / "identity-after")
    identities_stable = all(
        identity_before[kind]["identity_sha256"] == identity_after[kind]["identity_sha256"]
        for kind in ("P", "T")
    )
    accepted_count = sum(int(sample["accepted"]) for sample in samples)
    receipt = {
        "schema": "costflow.r0.qt_reliability_samples.v1",
        "kind": args.kind,
        "node": TARGET_NODE,
        "sample_count": count,
        "accepted_count": accepted_count,
        "deadline_count": sum(sample["deadline_count"] for sample in samples),
        "residual_child_process_count": sum(
            sample["residual_child_process_count"] for sample in samples
        ),
        "discarded_count": sum(int(sample["discarded"]) for sample in samples),
        "missing_sample_receipt_count": sum(
            int(sample["missing_sample_receipt"]) for sample in samples
        ),
        "formal_timeout_changed": False,
        "controlled_load": args.kind == "qualify-gate-b-load",
        "causal_injection": (
            CAUSAL_INJECTION if args.kind in {"diagnose-causal", "verify-causal"} else None
        ),
        "callback_ownership_injection": (
            CALLBACK_OWNERSHIP_INJECTION
            if args.kind in {"diagnose-ownership", "verify-ownership"}
            else None
        ),
        "checkpoint": file_descriptor(checkpoint),
        "P": identity_after["P"],
        "T": identity_after["T"],
        "identities_stable": identities_stable,
        "ready": accepted_count == count and identities_stable,
        "samples": samples,
    }
    receipt_path = output / "r0-qt-samples.json"
    _write_json(receipt_path, receipt)
    print(
        json.dumps(
            {
                **{
                    key: receipt[key]
                    for key in ("kind", "sample_count", "accepted_count", "deadline_count", "ready")
                },
                "receipt": file_descriptor(receipt_path),
            },
            ensure_ascii=False,
        )
    )
    return 0 if receipt["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
