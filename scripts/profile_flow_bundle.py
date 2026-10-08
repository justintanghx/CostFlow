"""Bounded local DEFAULT-v6 read/validation profiler; no network or database."""
from __future__ import annotations

import argparse
import cProfile
import gzip
import hashlib
import importlib.util
import json
import pstats
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

from business_api.runtime_snapshot_transfer import encode_flow_bundle
from business_api.runtime_snapshots import runtime_row_authority
from costflow.services import bounded_json, cloud_runtime, cloud_view_authority, flow_bundle
from costflow.services.bounded_json import CanonicalJsonFloat
from costflow.services.flow_row_store import freeze_flow_row
from costflow.services.runtime_presentation import normalize_runtime_presentation_row

ROOT = Path(__file__).resolve().parents[1]


def fixture(count, *, project_id="project"):
    # Reference carrier setup is outside every measured product interval.
    spec = importlib.util.spec_from_file_location("reference_carrier", ROOT / "tests/test_cloud_view_authority.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    scope = module._Scope("synthetic-account", "synthetic-org", project_id, "flow", ("project",))
    payload = module._envelope(scope, flow_row_count=count).payload
    for index, row in enumerate(payload["rows"]):
        values = row["values"]
        values.update(row_id=f"r{index}", record_id=index + 1, split_amount=f"{index % 71 - 35}.25",
                      flow_amount=f"{index % 71 - 35}.25", remark=f"manual 中文 {index}",
                      recognized_project_id="project", _contract_allocation_selection=True,
                      allocation_assignment_revision=index + 3)
        structure, normalized = normalize_runtime_presentation_row("flow", row_key=row["row_key"], raw=row, values=values)
        row.update(structure)
        row["values"] = values = normalized
        row.update(runtime_row_authority("flow", {"row_id": f"r{index}", "row_revision": index + 1},
                                        values, {}, row_key=row["row_key"]))
    full = cloud_runtime.canonical_flow_content_hash(payload["rows"])
    paging = payload["paging"]
    paging.update(full_content_hash=full, result_content_hash=full)
    footer = payload["presentation"]["metadata"]["authoritative_footer"]
    footer["result_content_hash"] = full
    footer["content_hash"] = cloud_runtime.canonical_content_hash({k: v for k, v in footer.items() if k != "content_hash"})
    metadata = {"view_key": "flow", "scope_key": project_id, "revision": "flow:r1", "event_sequence": 7,
                "total_count": count, "full_content_hash": full,
                "content_hash": cloud_runtime.canonical_snapshot_content_hash(payload)}
    metadata.update(state=payload["state"], presentation_contract_version=payload["presentation_contract_version"],
                    missing_requirements=[], logical_hash=payload["paging"]["logical_hash"],
                    authoritative_footer=payload["presentation"]["metadata"]["authoritative_footer"])
    return scope, payload, metadata, encode_flow_bundle(metadata, payload, row_encoding="normalized-row-arrays.v6")


def sample(fn, repeats):
    wall, cpu, memory = [], [], []
    process_handle = psutil.Process()
    for _ in range(repeats):
        before = process_handle.memory_info().rss
        peak = [before]
        done = threading.Event()
        def watch(stop_marker=done, peak_sample=peak):
            while not stop_marker.wait(0.02):
                peak_sample[0] = max(peak_sample[0], process_handle.memory_info().rss)
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        start, process = time.perf_counter(), time.process_time()
        try:
            fn()
        finally:
            cpu.append(time.process_time() - process)
            wall.append(time.perf_counter() - start)
            done.set()
            watcher.join(1)
        after = process_handle.memory_info().rss
        peak[0] = max(peak[0], after)
        memory.append({"rss_before": before, "sampled_peak_rss": peak[0], "rss_after": after,
                       "sampled_increase_from_before": max(0, peak[0] - before)})
    result = {"wall_seconds": wall, "median_wall_seconds": statistics.median(wall),
              "process_cpu_seconds": cpu, "memory": memory}
    print(json.dumps({"probe": fn.__name__, "median_seconds": result["median_wall_seconds"],
                      "max_sampled_peak_rss": max(r["sampled_peak_rss"] for r in memory)}), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, choices=(100, 1500, 4500, 45000), default=1500)
    parser.add_argument("--repeats", type=int, choices=(3, 5, 7), default=5)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profile-target", choices=("product", "canonical"), default="product")
    args = parser.parse_args()
    if args.rows == 45000 and (args.repeats != 3 or args.profile_target != "canonical"):
        parser.error("45k requires three samples and the focused canonical profile")
    if args.output.exists() or args.output.is_symlink():
        raise RuntimeError("Choose a new evidence directory")
    args.output.mkdir(parents=True)
    print(json.dumps({"phase": "fixture", "rows": args.rows}), flush=True)
    scope, payload, metadata, wire = fixture(args.rows)
    print(json.dumps({"phase": "fixture-ready", "wire_bytes": len(wire), "rss": psutil.Process().memory_info().rss}), flush=True)
    decoded = flow_bundle.read_flow_bundle([wire], expected_row_encoding="normalized-row-arrays.v6")
    footer = payload["presentation"]["metadata"]["authoritative_footer"]
    manifest = cloud_runtime.SnapshotManifest(scope=scope, revision=metadata["revision"], content_hash=metadata["content_hash"],
                               event_sequence=7, state=payload["state"],
                               presentation_contract_version=payload["presentation_contract_version"],
                               missing_requirements=(), total_count=args.rows,
                               full_content_hash=metadata["full_content_hash"], logical_hash=payload["paging"]["logical_hash"],
                               authoritative_footer=footer, content_hash_schema="snapshot_canonical.v1")
    # Production attaches independently fetched preferences after bundle decode.
    decoded["payload"]["preferences"] = payload["preferences"]
    envelope = cloud_runtime.SnapshotEnvelope(manifest=manifest, payload=decoded["payload"])
    def validate():
        return cloud_view_authority.validate_view_snapshot(envelope, expected_scope=scope)
    validate()
    def product():
        current = flow_bundle.read_flow_bundle([wire], expected_row_encoding="normalized-row-arrays.v6")
        current["payload"]["preferences"] = payload["preferences"]
        candidate = cloud_runtime.SnapshotEnvelope(manifest=manifest, payload=current["payload"])
        cloud_runtime._verify_snapshot(candidate, expected=manifest)
        return cloud_view_authority.validate_view_snapshot(candidate, expected_scope=scope)
    lines = gzip.decompress(wire).splitlines(keepends=True)
    def strict_json():
        return [json.loads(line.decode("utf-8"), object_pairs_hook=flow_bundle._unique_object,
                           parse_constant=flow_bundle._reject_constant, parse_float=CanonicalJsonFloat) for line in lines]
    # Isolate serializer/probe CPU from the cryptographic digest itself.
    business = dict(decoded["payload"])
    business.pop("preferences", None)
    presentation = dict(business["presentation"])
    presentation["metadata"] = {k: v for k, v in presentation["metadata"].items() if k != "authoritative_footer"}
    business["presentation"] = presentation
    canonical_bytes = b"".join(cloud_runtime._canonical_json_bytes(business))
    assert hashlib.sha256(canonical_bytes).hexdigest() == metadata["content_hash"]
    stages = {"product_read_runtime_verify_and_view_validation": sample(product, args.repeats),
              "read_with_integrity": sample(lambda: flow_bundle.read_flow_bundle([wire]), args.repeats),
              "view_validation_with_integrity": sample(validate, args.repeats),
              "runtime_verification_with_integrity": sample(lambda: cloud_runtime._verify_snapshot(envelope, expected=manifest), args.repeats),
              "strict_json_decode_only": sample(strict_json, args.repeats),
              "gzip_decompression_only": sample(lambda: gzip.decompress(wire), args.repeats),
              "freeze_and_column_pack": sample(lambda: [freeze_flow_row(row, {}) for row in payload["rows"]], args.repeats),
              "row_shallow_copies_only": sample(lambda: [(dict(row), dict(row["values"]),
                    {k: dict(v) for k, v in row["field_mutations"].items()}) for row in decoded["payload"]["rows"]], args.repeats),
              "canonical_33_field_flow_hash": sample(lambda: cloud_runtime.canonical_flow_content_hash(decoded["payload"]["rows"]), args.repeats),
              "bounded_row_size_probe_only": sample(lambda: [bounded_json.small_json_subtree(row, max_nodes=4096)
                    for row in decoded["payload"]["rows"]], args.repeats),
              "canonical_snapshot_encoding_only": sample(lambda: sum(map(len, cloud_runtime._canonical_json_bytes(business))), args.repeats),
              "sha256_preencoded_snapshot_only": sample(lambda: hashlib.sha256(canonical_bytes).hexdigest(), args.repeats),
              "canonical_snapshot_hash": sample(lambda: cloud_runtime.canonical_snapshot_content_hash(decoded["payload"]), args.repeats),
              "row_validation_and_normalization": sample(lambda: [cloud_view_authority._validate_row(row) for row in decoded["payload"]["rows"]], args.repeats)}
    profile = cProfile.Profile()
    profile.runcall(product if args.profile_target == "product" else
                    lambda: cloud_runtime.canonical_snapshot_content_hash(decoded["payload"]))
    profile.dump_stats(str(args.output / "product.prof"))
    records = []
    hash_callers = {}
    for (filename, line, name), (primitive, calls, own, cumulative, callers) in pstats.Stats(profile).stats.items():
        if name in {"canonical_snapshot_content_hash", "canonical_flow_content_hash"}:
            hash_callers[name] = [{"file": caller_file, "line": caller_line, "caller": caller_name, "profile_stats": counts}
                                 for (caller_file, caller_line, caller_name), counts in callers.items()]
        records.append({"file": filename, "line": line, "function": name, "calls": calls,
                        "primitive_calls": primitive, "own_seconds": own, "cumulative_seconds": cumulative})
    records.sort(key=lambda r: r["own_seconds"], reverse=True)
    def assertions():
        assert decoded == {**metadata, "payload": payload}
        assert [r["row_key"] for r in decoded["payload"]["rows"]] == [r["row_key"] for r in payload["rows"]]
        assert all(a["values"]["split_amount"] == b["values"]["split_amount"] and
                   a["values"]["remark"] == b["values"]["remark"] and
                   a["row_revision"] == b["row_revision"] and a["field_mutations"] == b["field_mutations"]
                   for a, b in zip(decoded["payload"]["rows"], payload["rows"], strict=True))
    assertion_time = sample(assertions, 3)
    failures = {}
    for name, transfer in (("truncated", [wire[:-8]]), ("trailing", [wire + wire]),
                           ("corrupted", [wire[:-8] + b"\x00" * 8])):
        try:
            flow_bundle.read_flow_bundle(transfer)
        except flow_bundle.FlowBundleError:
            failures[name] = "rejected"
        else:
            raise AssertionError(f"Accepted {name} transfer")
    try:
        flow_bundle.read_flow_bundle([wire], expected_row_encoding="normalized-row-arrays.v5")
    except flow_bundle.FlowBundleError:
        failures["negotiated_version_mismatch"] = "rejected"
    else:
        raise AssertionError("Accepted wrong encoding")
    def cancelled():
        yield wire[:32]
        raise cloud_runtime.CloudRuntimeError("snapshot transfer cancelled")
    try:
        flow_bundle.read_flow_bundle(cancelled())
    except cloud_runtime.CloudRuntimeError:
        failures["cancelled_transfer"] = "propagated; no candidate returned"
    else:
        raise AssertionError("Accepted cancelled transfer")
    mutated = dict(decoded["payload"])
    mutated["projection_revision"] = "wrong-revision"
    try:
        cloud_view_authority.validate_view_snapshot(cloud_runtime.SnapshotEnvelope(manifest, mutated), expected_scope=scope)
    except cloud_view_authority.SnapshotValidationError:
        failures["modified_post_read_payload"] = "rejected at view trust boundary"
    else:
        raise AssertionError("Accepted modified post-read payload")
    result = {"source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
              "python": sys.version, "rows": args.rows, "row_encoding": "normalized-row-arrays.v6",
              "content_hash_schema": "snapshot_canonical.v1", "wire_bytes": len(wire),
              "decoded_bytes": sum(map(len, lines)), "wire_sha256": hashlib.sha256(wire).hexdigest(),
              "content_hash": metadata["content_hash"], "full_content_hash": metadata["full_content_hash"],
              "stages": stages, "product_profile": records, "profile_target": args.profile_target, "hash_callers": hash_callers,
              "profiler_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "product_files_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in (
                  "costflow/services/flow_bundle.py", "costflow/services/cloud_runtime.py",
                  "costflow/services/cloud_view_authority.py", "costflow/services/bounded_json.py",
                  "costflow/services/runtime_presentation.py", "costflow/services/flow_row_store.py")},
              "harness_assertions_only": assertion_time, "negative_checks": failures,
              "fixture_note": "test carrier metadata created outside timing; shipping authority/presentation normalization supplies measured rows; separate production preferences attachment retained",
              "retained_harness_buffers": {"compressed_wire_bytes": len(wire), "decoded_lines_bytes": sum(map(len, lines)), "preencoded_canonical_bytes": len(canonical_bytes)},
              "memory_note": "20ms RSS sampling includes retained raw fixture, decoded oracle and harness buffers; incremental peaks are not allocation totals and not whole-machine4GB qualification",
              "timing_note": "isolated probes overlap; never sum them; cProfile overhead is separate from uninstrumented samples",
              "limits": "synthetic representative45000-row corpus or subset, local Linux; no GUI,4GB,network,PG or container claim"}
    (args.output / "profile.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"rows": args.rows, "stages_median_seconds": {k: v["median_wall_seconds"] for k, v in stages.items()},
                      "top_product_functions": records[:8], "output": str(args.output)}, indent=2))


if __name__ == "__main__":
    main()
