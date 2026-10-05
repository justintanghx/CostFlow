"""Allocate retained CI lanes by real platform dependencies and prove their union."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import cloud_dev  # noqa: E402
from scripts.phase7s_pytest_lanes import (  # noqa: E402
    _run_lane,
    _sanitize_evidence_file,
    junit_coverage_checks,
    split_pytest_nodeid,
)

DOCKER_RECOVERY = "tests/test_phase9_database_recovery_postgres.py"
PUBLICATION_MODULE = "tests/test_publication_flow_identity_postgres.py"
# These process, filesystem, CA and host contracts belong to the Linux server.
# conftest excludes them before Windows imports; Linux receipts retain every node.
LINUX_OWNER_MODULES = frozenset({
    "tests/test_backup_native_encryption.py",
    "tests/test_backup_encrypted_transfer.py",
    "tests/test_cloud_environment_bootstrap.py",
    "tests/test_fresh_cluster_ci.py",
    "tests/test_native_auth_integration.py",
    "tests/test_native_auth_source_postgres.py",
    "tests/test_ops_backup_metadata.py",
    "tests/test_ops_backup_metadata_delivery.py",
    "tests/test_ops_host_inventory.py",
    "tests/test_ops_host_inventory_install.py",
    "tests/test_phase9_synthetic_api_rehearsal.py",
    "tests/test_phase9_synthetic_migration_rehearsal.py",
    "tests/test_private_postgres_source.py",
    "tests/test_real_auth_recovery.py",
    "tests/test_source_ingress.py",
    "tests/test_tencent_readonly_client.py",
    "tests/test_tencent_tat_readonly_client.py",
    "tests/test_tencent_tat_report.py",
})
LINUX_FUNCTIONS = frozenset({
    ("tests/test_real_auth_stack.py", "test_owned_tcp_relay_preserves_raw_bytes_half_close_and_cleanup"),
    ("tests/test_real_auth_stack.py", "test_native_fixture_signal_and_port_cleanup"),
    ("tests/test_real_auth_stack.py", "test_exact_source_commit_tree_rejects_arbitrary_descendant"),
    ("tests/test_real_auth_stack.py", "test_startup_observer_bounds_and_reaps"),
    ("tests/test_real_auth_stack.py", "test_observer_cleanup_after_capture_failure_and_foreign_identity"),
    ("tests/test_cloud_perf_guards.py", "test_only_new_synthetic_child_is_cross_uid_writable"),
    ("tests/test_cloud_perf_guards.py", "test_output_handoff_refuses_symlink_and_existing_files"),
    ("tests/test_cloud_git_preflight.py", "test_missing_promisor_tree_can_fetch_but_preflight_forbids_it"),
    ("tests/test_cloud_windows_historical_diagnostic.py", "test_linux_cannot_execute_historical_native_profile_or_touch_output"),
})
LINUX_PARAMETER_NODES = frozenset({
    "tests/test_cloud_release_assets.py::test_partial_replacement_after_exclusive_open_is_never_owned[open-posix-handle]",
    "tests/test_ci_postgres_partition.py::test_report_cap_and_aliases_fail_before_staging[fifo]",
})
# Existing external-data/tool opt-ins retain their original status. They remain
# visible in exact node accounting and are never reported as executed or passed.
ORIGINAL_OPTIONAL_NODES = frozenset({
    "tests/test_correctness_oracle.py::test_oracle_snapshot_nonempty_and_deterministic",
    "tests/test_correctness_oracle.py::test_oracle_detects_a_planted_difference",
    "tests/test_sync_replay_oracle.py::test_real_db_sync_replay",
    "tests/test_product_content_types.py::test_locked_actual_nuget_and_velopack_consumers_read_retained_xml",
})
WINDOWS_C_MODULES = frozenset({
    "tests/test_cloud_edit_responsiveness_postgres.py",
    "tests/test_deferred_project_publication_api_postgres.py",
    "tests/test_financial_ledger_desktop_postgres.py",
    "tests/test_financial_ledger_network_postgres.py",
    "tests/test_metrics_cloud_scope_postgres.py",
    "tests/test_payment_projection_storage.py",
    "tests/test_project_facts_client_postgres.py",
    "tests/test_project_navigation_postgres.py",
    "tests/test_project_profile_edit_navigation_postgres.py",
    # This real desktop runtime uses the default encrypted snapshot store.
    # Its six FLOW page cases require native DPAPI, including cross-cache reads.
    "tests/test_runtime_query_flow_postgres.py",
    "tests/test_source_import_lifecycle_ui.py",
    "tests/test_source_status_network_postgres.py",
})
WINDOWS_C_FUNCTIONS = frozenset({
    ("tests/test_publication_flow_identity_postgres.py", "test_complete_flow_separate_process_memory"),
    ("tests/test_publication_flow_identity_postgres.py", "test_scalar_edit_full_flow_context_binding"),
    ("tests/test_publication_flow_identity_postgres.py", "test_complete_flow_bundle_without_project_financial_publication"),
    ("tests/test_source_refresh_postgres.py", "test_source_inventory_http_requires_permission_and_valid_identity"),
})
LINUX_EXTRACTOR_FUNCTIONS = frozenset({
    "test_only_pinned_extractor_runs_and_extracted_programs_are_data",
    "test_extracted_bytes_rechecked_after_final_tool_readback",
    "test_extractor_drift_and_unknown_formats_cannot_qualify",
})
REPORT_LIMITS = {"windows": 15 * 1024 * 1024, "linux": 5 * 1024 * 1024}
REPORT_INPUTS = {
    "windows": ("costflow-lane-a", "costflow-lane-b", "costflow-c-windows",
                "touched-source-ruff.json", "costflow-ci-postgres.log", "costflow-ci-postgres-cleanup.json"),
    "linux": ("costflow-c-linux", "costflow-lane-a-linux", "costflow-lane-b-linux",
              "linux-test-prerequisites.json"),
}


def node_platform(node: str, lane: str) -> str:
    module, _, function = split_pytest_nodeid(node)
    function = function.split("[", 1)[0]
    if module in LINUX_OWNER_MODULES or (module, function) in LINUX_FUNCTIONS or node in LINUX_PARAMETER_NODES:
        return "linux"
    if module == "tests/test_read_inno_payload.py" and function in LINUX_EXTRACTOR_FUNCTIONS:
        return "linux"
    if lane != "c" or module in WINDOWS_C_MODULES or (module, function) in WINDOWS_C_FUNCTIONS:
        return "windows"
    return "linux"


def node_partition(node: str, platform: str, lane: str) -> str:
    """Keep serial C tests in independent PostgreSQL jobs, by whole module."""
    if (platform, lane) == ("linux", "c"):
        return "publication" if node.split("::", 1)[0] == PUBLICATION_MODULE else "server"
    return "whole"


def stage_report(platform: str, root: Path, destination: Path) -> dict:
    """Snapshot complete existing reports; oversize or aliased evidence fails CI.

    Keep one MiB for ZIP headers/deflate overhead within the service reservation.
    Missing inputs on a failed test job are allowed; no existing file is truncated.
    """
    for path in (root, destination, *root.parents, *destination.parents):
        if path.is_symlink() or path.is_junction():
            raise ValueError("CI report path is aliased")
    root = root.resolve(strict=True)
    destination = destination.absolute()
    if not root.is_dir() or destination.exists() or destination.parent != root:
        raise ValueError("CI report destination must be a new direct child")
    cap = REPORT_LIMITS[platform] - 1024 * 1024
    files = []
    pending = [root / name for name in REPORT_INPUTS[platform] if (root / name).exists()
               or (root / name).is_symlink()]
    visited = total = 0
    while pending:
        path = pending.pop()
        visited += 1
        if visited > 512 or path.is_symlink() or path.is_junction():
            raise ValueError("CI report entry is aliased or inventory exceeds cap")
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            pending.extend(path.iterdir())
            continue
        relative = path.relative_to(root)
        # Linux download's existing partition.json location is unchanged.
        if platform == "linux" and relative.parts[0] == "costflow-c-linux":
            relative = Path(*relative.parts[1:])
        if (not stat.S_ISREG(mode) or len(relative.as_posix().encode("utf-8")) > 240
                or any(part.startswith(".") for part in relative.parts)):
            raise ValueError("CI report entry is not an ordinary visible file")
        total += path.stat().st_size
        files.append((path, relative))
        if total > cap or len(files) > 256:
            raise ValueError("CI report exceeds byte/file cap; nothing is uploaded")
    if not files:
        raise ValueError("CI report is empty")

    def file_digest(path: Path) -> bytes:
        digest = hashlib.sha256()
        read = 0
        with path.open("rb") as stream:
            while chunk := stream.read(65536):
                read += len(chunk)
                if read > cap:
                    raise ValueError("CI report readback exceeds byte cap")
                digest.update(chunk)
        return digest.digest()

    destination.mkdir(exist_ok=False)
    copied = 0
    for source, relative in sorted(files, key=lambda item: item[1].as_posix()):
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        with source.open("rb") as original, target.open("xb") as staged:
            while chunk := original.read(65536):
                copied += len(chunk)
                if copied > cap:
                    raise ValueError("CI report grew beyond byte cap")
                digest.update(chunk)
                staged.write(chunk)
        if (source.is_symlink() or source.is_junction()
                or file_digest(source) != digest.digest()
                or file_digest(target) != digest.digest()):
            raise ValueError("CI report changed during snapshot/readback")
    result = {"platform": platform, "files": len(files), "bytes": copied,
              "artifact_bytes_reserved": REPORT_LIMITS[platform], "retention_days": 1}
    print(json.dumps(result, sort_keys=True))
    return result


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


def run_partition(platform: str, output: Path, *, collect_only: bool,
                  lane: str = "c", workers: int = 2, partition: str = "whole") -> int:
    if partition != "whole" and (platform, lane) != ("linux", "c"):
        raise ValueError("Only Linux C has separate server/publication jobs")
    if partition not in {"whole", "server", "publication"}:
        raise ValueError("Unknown CI partition")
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
            f"gate_{lane} and not performance_experiment",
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
        [
            line.strip()
            for line in collected.stdout.splitlines()
            if line.startswith("tests/") and "::" in line
        ]
    )
    assert universe and len(universe) == len(set(universe)), "Retained lane collection is empty or duplicated"
    selected = [node for node in universe if node_platform(node, lane) == platform
                and (partition == "whole" or node_partition(node, platform, lane) == partition)]
    receipt = {
        "source_commit": git("rev-parse", "HEAD"),
        "source_tree": git("rev-parse", "HEAD^{tree}"),
        "source_dirty": bool(git("status", "--porcelain")),
        "environment": environment,
        "platform": platform,
        "lane": lane,
        "partition": partition,
        "all_nodeids": universe,
        "selected_nodeids": selected,
        "executed": False,
        "passed": False,
    }
    destination = output / "partition.json"
    destination.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    selection_file = output / "selected-nodeids.txt"
    selection_file.write_text("\n".join(selected) + ("\n" if selected else ""), encoding="utf-8")
    if collect_only:
        return 0
    if not selected:
        # No test execution is claimed. The union gate must prove the other
        # platform executed the complete lane from this same collection.
        receipt["selection_empty"] = True
        destination.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
        return 0
    assert (os.name == "nt") == (platform == "windows"), "Wrong execution platform"
    assert os.environ.get("COSTFLOW_TEST_POSTGRES_DSN")
    assert os.environ.get("COSTFLOW_TEST_POSTGRES_ADMIN_DSN")
    if lane in {"a", "b"}:
        result = _run_lane(ROOT, output, lane, postgres_mode="explicit_dsn", workers=workers,
                           strict_coverage=True, nodeids_file=selection_file,
                           collected_universe=universe,
                           allowed_skips=ORIGINAL_OPTIONAL_NODES if (platform, lane) == ("windows", "a") else frozenset())
        receipt.update(executed=True, passed=result["ready"], exit_code=result["exit_code"],
                       counts=result["counts"], parent_nodes=len(result["collected_nodeids"]),
                       subtests_passed=result["subtests_passed"],
                       skipped_optional_nodeids=result["skipped_optional_nodeids"],
                       all_selected_executed=not result["skipped_optional_nodeids"],
                       executed_nodeids_match=result["ready"] and
                       result["collected_nodeids"] == selected)
        # Full node identities live in partition.json and the execution manifest;
        # retain commands, shard outcomes and counts without three duplicate lists.
        summary = {key: value for key, value in result.items()
                   if key not in {"lane_universe", "collected_nodeids", "unexecuted_nodeids"}}
        (output / "pytest-lanes.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        destination.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
        print(json.dumps({
            "schema": "costflow.ci_partition_result.v1", "platform": platform, "lane": lane,
            "partition": partition, "passed": receipt["passed"],
            "pytest_exit_code": result["exit_code"], "status": result["status"],
            "selected_parent_nodes": len(selected), "counts": result["counts"],
            "subtests_passed": result["subtests_passed"],
            "failed_checks": [name for name, passed in result["coverage_checks"].items() if not passed],
        }), flush=True)
        return 0 if receipt["passed"] else 1
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--strict-markers",
            "-m",
            "gate_c and not performance_experiment",
            "@" + str(selection_file.resolve()),
            "--junitxml=" + str(output.resolve() / "junit.xml"),
            # Retain each active node in the original log if CI interrupts pytest.
            "--verbose",
            "--durations=10",
        ],
        cwd=ROOT,
    )
    receipt["executed"] = True
    receipt["exit_code"] = result.returncode
    junit = output / "junit.xml"
    coverage_checks = {"valid_report_and_selection": False}
    if junit.is_file():
        _sanitize_evidence_file(junit)
        document = ET.parse(junit).getroot()
        suites = list(document.iter("testsuite"))
        counts = {
            key: sum(int(suite.get(key, "0")) for suite in suites)
            for key in ("tests", "failures", "errors", "skipped")
        }
        coverage_checks = junit_coverage_checks(junit, selected)
        receipt["counts"] = counts
        receipt["executed_nodeids_match"] = coverage_checks["exact_node_identities"]
        receipt["passed"] = (
            result.returncode == 0
            and counts["tests"] == len(selected)
            and receipt["executed_nodeids_match"]
            and not any(counts[key] for key in ("failures", "errors", "skipped"))
            and all(coverage_checks.values())
        )
    destination.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps({
        "schema": "costflow.ci_partition_result.v1", "platform": platform, "lane": lane,
        "partition": partition, "passed": receipt["passed"],
        "pytest_exit_code": result.returncode, "selected_parent_nodes": len(selected),
        "counts": receipt.get("counts"),
        "failed_checks": [name for name, passed in coverage_checks.items() if not passed],
    }), flush=True)
    return 0 if receipt["passed"] else 1


def verify(paths: list[Path]) -> None:
    receipts = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    lanes = {"c"} if len(receipts) == 2 else {"a", "b", "c"}
    keys = [(r["platform"], r.get("lane", "c"), r.get("partition", "whole")) for r in receipts]
    whole = {(platform, lane, "whole") for platform in ("windows", "linux") for lane in lanes}
    split = (whole - {("linux", "c", "whole")}) | {
        ("linux", "c", "server"), ("linux", "c", "publication")}
    assert len(keys) == len(set(keys)), "Duplicated CI job receipt"
    assert set(keys) == (split if len(receipts) == 7 else whole), "Missing or unknown CI partition"
    first = receipts[0]
    assert all(r.get("source_dirty") is False for r in receipts), "Missing or dirty CI identity"
    for receipt in receipts:
        environment = receipt.get("environment") or {}
        expected_pg = 170011 if receipt["platform"] == "windows" else 150008
        assert environment.get("postgres_version_num") == expected_pg, "Wrong or absent PG version"
        assert environment.get("head") == receipt["source_commit"], "Environment source differs"
        assert environment.get("dirty") is False, "Missing or dirty environment identity"
        assert environment.get("python") == "3.13.7", "Wrong or absent Python version"
        assert set(environment.get("lock_sha256", {})) == {"cloud-build.lock", "cloud-dev.lock"}
        assert first["environment"]["lock_sha256"] == environment["lock_sha256"], "Different locks"
        for key in ("source_commit", "source_tree"):
            assert first[key] == receipt[key], "CI partitions were collected from different candidates"
        for key in ("all_nodeids", "selected_nodeids"):
            assert len(receipt[key]) == len(set(receipt[key])), "Duplicated collected or selected node"
        optional = receipt.get("skipped_optional_nodeids", [])
        assert len(optional) == len(set(optional)) and set(optional).issubset(ORIGINAL_OPTIONAL_NODES)
        assert not optional or (receipt["platform"], receipt.get("lane")) == ("windows", "a")
        assert set(optional).issubset(receipt["selected_nodeids"])
        assert receipt.get("counts", {}).get("skipped", 0) == len(optional), "Unexpected skipped tests"
        if receipt["selected_nodeids"]:
            assert receipt["executed"] and receipt["passed"], "Selected tests did not all pass"
        else:
            assert len(receipts) in {6, 7} and receipt.get("selection_empty") is True
            assert receipt["executed"] is False and receipt["passed"] is False
    counts = {}
    for lane in sorted(lanes):
        windows = next(r for r in receipts if (r["platform"], r.get("lane", "c")) == ("windows", lane))
        linux_jobs = [r for r in receipts if (r["platform"], r.get("lane", "c")) == ("linux", lane)]
        universe = set(linux_jobs[0]["all_nodeids"])
        assert all(r["all_nodeids"] == linux_jobs[0]["all_nodeids"] for r in linux_jobs), "Different Linux C collections"
        if len(receipts) == 2:
            assert windows["all_nodeids"] == linux_jobs[0]["all_nodeids"], "Different C collections"
        else:
            expected_windows_collection = {
                node for node in universe if node.split("::", 1)[0] not in LINUX_OWNER_MODULES}
            assert set(windows["all_nodeids"]) == expected_windows_collection, "Platform collection lost nodes"
            for receipt in (windows, *linux_jobs):
                expected = {node for node in universe if node_platform(node, lane) == receipt["platform"]}
                part = receipt.get("partition", "whole")
                if part != "whole":
                    expected = {node for node in expected if node_partition(node, receipt["platform"], lane) == part}
                assert set(receipt["selected_nodeids"]) == expected, "Wrong platform dependency selection"
        linux_nodes = [node for receipt in linux_jobs for node in receipt["selected_nodeids"]]
        assert len(linux_nodes) == len(set(linux_nodes)), "Linux C nodes allocated twice"
        a, b = set(windows["selected_nodeids"]), set(linux_nodes)
        assert not a & b and a | b == universe, "Retained tests missing or allocated twice"
        counts[lane] = {"total": len(universe), "windows": len(a), "linux": len(b),
                        "optional_unexecuted": len(windows.get("skipped_optional_nodeids", []))}
    print(
        json.dumps(
            {
                "passed": True,
                "source_commit": first["source_commit"],
                "source_tree": first["source_tree"],
                "c_tests": counts["c"]["total"],
                "lanes": counts,
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=("windows", "linux"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--collect-only", action="store_true")
    parser.add_argument("--lane", choices=("a", "b", "c"), default="c")
    parser.add_argument("--partition", choices=("whole", "server", "publication"), default="whole")
    parser.add_argument("--workers", type=int, choices=(2, 4, 8), default=2)
    parser.add_argument("--verify", nargs="+", type=Path)
    parser.add_argument("--stage-report", action="store_true")
    parser.add_argument("--report-root", type=Path)
    args = parser.parse_args()
    if args.stage_report:
        assert args.platform and args.output and args.report_root and not args.verify
        stage_report(args.platform, args.report_root, args.output)
    elif args.verify:
        verify(args.verify)
    else:
        assert args.platform and args.output
        raise SystemExit(run_partition(args.platform, args.output, collect_only=args.collect_only,
                                       lane=args.lane, workers=args.workers, partition=args.partition))
