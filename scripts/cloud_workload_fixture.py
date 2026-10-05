"""Deterministic synthetic inputs and independent money oracle for cloud_workload.

Preparing these files never starts an API, database, worker or external import.
The oracle defines this fixture only; it is not a production business oracle.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

MODE = "representative-v1"
MAX_SOURCE_ROWS = 30_000
PROJECT_NAME = "Project A"
PROJECT_ID = "project-1"


def checked_size(count):
    if type(count) is not int or not 4 <= count <= MAX_SOURCE_ROWS or count % 2:
        raise ValueError("synthetic source count must be even, 4..30000")
    return count


def source_snapshot(count, phase=0):
    """Ordinary supported source fields; first two totals retain D's 50.00 control."""
    checked_size(count)
    if type(phase) is not int or phase not in (0, 1, 2):
        raise ValueError("synthetic phase must be 0, 1 or 2")
    rows = []
    changed = min((0, 100, 1000)[phase], count)
    for index in range(count):
        amount = (Decimal("32.78") if index == 0 else Decimal("17.22") if index == 1
                  else Decimal("100") + Decimal(index % 101) / 50)
        updated = phase if index < changed else 0
        amount += updated * 2
        text = f"{amount:.2f}"
        first = Decimal(int(amount * 100) // 3) / 100
        split = f"{first:.2f} | {amount - first:.2f}" if index < count // 2 else text
        rows.append({
            "record_key": f"load:{index:05d}", "request_no": f"SYNTHETIC-SCALE-{index:05d}",
            "amount": text, "flow_split_amount": split, "flow_type": "Speed Lark",
            "payee": "Acme", "desc_project": PROJECT_NAME,
            "sw_project_addr": f"{PROJECT_NAME} | {PROJECT_NAME}" if index < count // 2 else PROJECT_NAME,
            "sw_cost_code": "01-01-0010", "status": "Approved", "currency": "USD",
            "raw_json": {"__lark_source_times": {"updated_at": f"2026-09-0{updated + 1}T00:00:00Z"}},
        })
    return rows


def expected_leaves(count, phase=0):
    """Closed-form integer oracle, without reading input rows or calling SplitEngine."""
    checked_size(count)
    if type(phase) is not int or phase not in (0, 1, 2):
        raise ValueError("synthetic phase must be 0, 1 or 2")
    for index in range(count):
        cents = (3278, 1722)[index] if index < 2 else 10000 + 2 * (index % 101)
        if index < min((0, 100, 1000)[phase], count):
            cents += 200 * phase
        amounts = (cents // 3, cents - cents // 3) if index * 2 < count else (cents,)
        for ordinal, value in enumerate(amounts, 1):
            yield {"record_key": f"load:{index:05d}", "leaf_ordinal": ordinal,
                   "amount_cents": value, "recognized_project_id": PROJECT_ID}


def cents(value):
    amount = Decimal(str(value)) * 100
    if not amount.is_finite() or amount != amount.to_integral_value():
        raise ValueError("synthetic money readback must contain exact finite cents")
    return int(amount)


def edit_controls(count):
    """Stable fixture cells/values, shared by the manifest and runtime driver."""
    checked_size(count)
    return [
        {"record_key": f"load:{index:05d}", "leaf_ordinal": 1,
         "field": "remark" if actor % 2 == 0 else "split_amount",
         "phase_values": [f"manual-{actor}-{phase}" if actor % 2 == 0 else f"{150 + actor + phase}.00"
                          for phase in (1, 2)]}
        for actor, index in enumerate((0, 1, count - 2, count - 1))]


def select_edit_targets(actual, count):
    """Bind declared ordinals to runtime IDs; opaque ID ordering is not leaf order."""
    groups = defaultdict(list)
    ids = set()
    for row in actual:
        if row["row_id"] in ids:
            raise AssertionError("synthetic duplicate leaf identity")
        ids.add(row["row_id"])
        groups[row["record_key"]].append(row)
    targets = []
    for control in edit_controls(count):
        rows = sorted(groups[control["record_key"]], key=lambda r: (r["sort_order"], r["row_id"]))
        if len(rows) < control["leaf_ordinal"]:
            raise AssertionError("synthetic declared edit target is missing")
        targets.append(rows[control["leaf_ordinal"] - 1])
    return targets


def verify_financial_readback(published, payload, total_cents):
    """Require SQL and the shipping cost-summary payload to match one publication."""
    if not published or type(published["output_revision"]) is not int or published["output_revision"] <= 0:
        raise AssertionError("synthetic financial publication is missing")
    if cents(published["values"]["summary_dynamic_cost"]) != total_cents:
        raise AssertionError("synthetic SQL financial amount differs from independent oracle")
    if payload["source_complete"] is not True or len(payload["rows"]) != 1:
        raise AssertionError("synthetic financial API coverage is incomplete")
    revision = f'cost_summary:{published["output_revision"]}'
    if payload["projection_revision"] != revision or payload["rows"][0]["row_key"] != PROJECT_ID:
        raise AssertionError("synthetic financial API identity/revision differs from SQL")
    if cents(payload["rows"][0]["values"]["summary_dynamic_cost"]) != total_cents:
        raise AssertionError("synthetic API financial amount differs from independent oracle")
    return {"financial_sql_and_api_match": True, "financial_projection_revision": revision}


def verify_leaf_readback(actual, count, phase=0, *, manual_amounts=None):
    """Match every leaf identity/ordinal/amount/project, including manual controls.

    row_id is a runtime identity; manual_amounts contains only edits that the
    existing mutation path accepted. Note-only edits never authorize an amount.
    """
    expected = {(r["record_key"], r["leaf_ordinal"]): r for r in expected_leaves(count, phase)}
    groups = defaultdict(list)
    ids = set()
    for row in actual:
        if row["row_id"] in ids:
            raise AssertionError("synthetic duplicate leaf identity")
        ids.add(row["row_id"])
        groups[row["record_key"]].append(row)
    manual_amounts = manual_amounts or {}
    if not set(manual_amounts) <= ids:
        raise AssertionError("synthetic manual control identity is missing")
    observed = {}
    total = 0
    for key, rows in groups.items():
        for ordinal, row in enumerate(sorted(rows, key=lambda r: (r["sort_order"], r["row_id"])), 1):
            identity = (key, ordinal)
            if identity not in expected:
                raise AssertionError("synthetic unexpected leaf identity")
            oracle = expected[identity]
            amount = cents(row["split_amount"])
            required = cents(manual_amounts[row["row_id"]]) if row["row_id"] in manual_amounts else oracle["amount_cents"]
            if amount != required or row["recognized_project_id"] != oracle["recognized_project_id"]:
                raise AssertionError("synthetic leaf amount/project differs from independent oracle")
            observed[identity] = required
            total += amount
    if set(observed) != set(expected):
        raise AssertionError("synthetic leaf coverage differs from independent oracle")
    return {"source_rows": count, "leaf_rows": len(observed), "total_cents": total,
            "manual_amount_controls": len(manual_amounts), "phase": phase}


def phase_summary(count, phase):
    total, leaf_count = 0, 0
    for row in expected_leaves(count, phase):
        total += row["amount_cents"]
        leaf_count += 1
    return {"phase": phase, "changed_source_rows": min((0, 100, 1000)[phase], count),
            "source_rows": count, "leaf_rows": leaf_count, "automatic_total_cents": total}


def verify_source_readback(actual, count, phase=0):
    expected = defaultdict(int)
    for row in expected_leaves(count, phase):
        expected[row["record_key"]] += row["amount_cents"]
    observed = {row["record_key"]: cents(row["amount"]) for row in actual}
    if len(observed) != len(actual) or observed != expected:
        raise AssertionError("synthetic source identity/amount differs from independent oracle")
    return {"source_rows": len(observed), "source_total_cents": sum(observed.values()), "phase": phase}


def prepare_fixture(output, count):
    checked_size(count)
    root = Path(__file__).resolve().parents[1]
    if output.is_symlink() or output.resolve().is_relative_to(root):
        raise ValueError("synthetic fixture output must be new and outside checkout")
    started, cpu_started = time.perf_counter(), time.process_time()
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    files = {}

    def retain(name, payload, *, lines=False):
        path = output / name
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            if lines:
                for row in payload:
                    handle.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
            else:
                json.dump(payload, handle, sort_keys=True, separators=(",", ":"))
                handle.write("\n")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        files[name] = {"bytes": path.stat().st_size, "sha256": digest}

    baseline = source_snapshot(count)
    retain("initial-source.json", {"source_kind": "source_rows", "source_key": "speed_lark",
                                   "base_revision": 0, "import_mode": "incremental", "rows": baseline})
    retain("expected-leaves.jsonl", expected_leaves(count), lines=True)
    summaries = []
    for phase in (0, 1, 2):
        summaries.append(phase_summary(count, phase))
        if phase:
            changed = min((0, 100, 1000)[phase], count)
            retain(f"delta-{phase}.json", {"source_kind": "source_rows", "source_key": "speed_lark",
                                          "base_revision": phase, "import_mode": "incremental",
                                          "rows": source_snapshot(count, phase)[:changed]})
            retain(f"expected-delta-{phase}.jsonl", (row for row in expected_leaves(count, phase)
                   if int(row["record_key"].split(":")[1]) < changed), lines=True)
    # Estimate the actual retained inventory/compressed transport, never send it.
    from costflow.services.source_delta import build_source_inventory
    from costflow.services.source_delta_wire import encode_compressed_source_delta

    inventory = build_source_inventory(baseline, source_key="speed_lark", base_revision=0, import_mode="snapshot")
    body = {"source_kind": "source_rows", "source_key": "speed_lark", "base_revision": 0,
            "import_mode": "snapshot", "client_import_id": "synthetic-scale-initial",
            "rows": baseline, "inventory": inventory, "inventory_hash": "0" * 64, "removed_record_keys": []}
    inventory_bytes = len(json.dumps(inventory, separators=(",", ":")).encode())
    if inventory_bytes > 8 * 1024 * 1024:
        raise ValueError("synthetic inventory exceeds retained wire bound")
    logical_bytes = len(json.dumps(body, separators=(",", ":")).encode())
    wire = encode_compressed_source_delta(body, wire_limit=8 * 1024 * 1024)
    manifest = {
        "schema": "costflow.synthetic_business_fixture.v1", "mode": MODE, "source_rows": count,
        "target_leaf_rows": count * 3 // 2, "phases": summaries, "files": files,
        "project_seed": {"project_id": PROJECT_ID, "project_name": PROJECT_NAME, "cost_code": "01-01-0010"},
        "edit_controls": edit_controls(count),
        "same_row_race_editors": [3, 4],
        "required_cases": ["automatic_amount_refresh", "note_only_override_keeps_new_amount",
                           "explicit_amount_override_retained", "identical_import_replay", "stale_import_409",
                           "four_editor_overlap_200_or_409_then_fresh_edit", "same_row_one_winner_others_409"],
        "oracle_scope": "synthetic USD leaf counts/amounts/project identities; independent integer arithmetic",
        "execution_performed": False, "business_acceptance_qualified": False, "performance_qualified": False,
        "transport_estimate": {"inventory_bytes": inventory_bytes, "initial_logical_delta_bytes": logical_bytes,
                               "compressed_delta_bytes": len(wire), "wire_limit": 8 * 1024 * 1024,
                               "inventory_hash_placeholder": True, "requests_sent": 0},
    }
    retain("fixture-manifest.json", manifest)
    import psutil

    metrics = {"scope": "offline fixture generation only; excludes API/PG/worker/desktop",
               "source_rows": count, "leaf_rows_generated": count * 3 // 2,
               "oracle_rows_written": count * 3 // 2 + sum(
                   2 * min(changed, count // 2) + max(0, min(changed, count) - count // 2)
                   for changed in (100, 1000)),
               "wall_seconds": time.perf_counter() - started, "cpu_seconds": time.process_time() - cpu_started,
               "rss_at_completion_bytes": psutil.Process().memory_info().rss,
               "file_bytes_before_metrics": sum(row["bytes"] for row in files.values())}
    if sys.platform == "linux":
        import resource

        metrics["process_peak_rss_bytes"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    retain("generation.json", metrics)
    return {"output": str(output), "manifest": files["fixture-manifest.json"], **metrics}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-rows", type=int, default=1000)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(prepare_fixture(args.output, args.source_rows), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
