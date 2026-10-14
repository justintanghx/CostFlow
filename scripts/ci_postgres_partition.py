"""Allocate retained CI lanes by real platform dependencies and prove their union."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import stat
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import cloud_dev  # noqa: E402
from scripts.phase7s_pytest_lanes import (  # noqa: E402
    _run_captured,
    _run_lane,
    _sanitize_evidence_file,
    _serialize_merged_junit,
    junit_coverage_checks,
    split_pytest_nodeid,
)

DOCKER_RECOVERY = "tests/test_phase9_database_recovery_postgres.py"
PUBLICATION_MODULE = "tests/test_publication_flow_identity_postgres.py"
# These process, filesystem, CA and host contracts belong to the Linux server.
# conftest excludes them before Windows imports; Linux receipts retain every node.
LINUX_OWNER_MODULES = frozenset({
    # Ordinary Unix ownership and actual pthread/SIGTERM cleanup contracts.
    "tests/test_ci_native_prerequisites.py",
    "tests/test_backup_native_encryption.py",
    "tests/test_backup_encrypted_transfer.py",
    "tests/test_cloud_environment_bootstrap.py",
    "tests/test_cloud_test_runtime.py",
    "tests/test_cloud_disk_restore.py",
    "tests/test_service_component_validation.py",
    "tests/test_ai_database_validation.py",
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
    "tests/test_backup_legacy_terminal.py",
    "tests/test_component_sql_contract_native.py",
    "tests/test_native_components_ci_proposal.py",
    "tests/test_native_components_delivery.py",
    "tests/test_ops_backup_daily_diagnostics.py",
    "tests/test_ops_backup_metadata_delivery_v2.py",
    "tests/test_ops_backup_metadata_delivery_v3.py",
    "tests/test_ops_backup_metadata_v2.py",
    "tests/test_ops_backup_metadata_v3.py",
    "tests/test_ops_backup_permission_diagnosis.py",
    "tests/test_ops_same_host_restore_preflight.py",
    "tests/test_review_failure_transport.py",
    "tests/test_review_pg_configuration_classification.py",
    "tests/test_same_host_batch_controls.py",
    "tests/test_same_host_decode_diagnostic.py",
    "tests/test_same_host_native_diagnostics.py",
    "tests/test_same_host_recovery_ci_proposal.py",
    "tests/test_same_host_restore_carrier.py",
    "tests/test_same_host_restore_diagnostic.py",
    "tests/test_synthetic_recovery_paths.py",
    "tests/test_ten_service_cleanup_wait.py",
    "tests/test_ten_service_cloud_ci.py",
    "tests/test_ten_service_cloud_cleanup.py",
    "tests/test_ten_service_cpu_hierarchy.py",
    "tests/test_ten_service_http_health.py",
    "tests/test_ten_service_log_diagnostics.py",
    "tests/test_ten_service_process_readback.py",
    "tests/test_ten_service_recipes.py",
    "tests/test_ten_service_sdk_subset.py",
    "tests/test_ten_service_session_scope.py",
    "tests/test_tencent_tat_backup_check.py",
    "tests/test_tencent_tat_backup_output.py",
    "tests/test_tencent_tat_restore_sdk.py",
})
LINUX_FUNCTIONS = frozenset({
    # Actual Linux refusal and Unix secure owner/mode/O_NOFOLLOW reads.
    ("tests/test_cloud_windows_uia_child_boundary.py", "test_actual_root_cli_with_direct_bootstrap_and_run_json_on_linux_is_valid_refusal"),
    ("tests/test_cloud_windows_uia_child_boundary.py", "test_actual_fixture_cli_rejects_linux_without_ready_hwnd_or_raw_exception"),
    ("tests/test_single_db_resource_plan.py", "test_offline_cli_never_connects_or_starts_runtime"),
    ("tests/test_single_db_resource_plan.py", "test_incomplete_cli_cannot_probe_runtime_or_turn_null_into_authority"),
    ("tests/test_real_auth_stack.py", "test_owned_tcp_relay_preserves_raw_bytes_half_close_and_cleanup"),
    ("tests/test_real_auth_stack.py", "test_native_fixture_signal_and_port_cleanup"),
    ("tests/test_real_auth_stack.py", "test_exact_source_commit_tree_rejects_arbitrary_descendant"),
    ("tests/test_real_auth_stack.py", "test_startup_observer_bounds_and_reaps"),
    ("tests/test_real_auth_stack.py", "test_observer_cleanup_after_capture_failure_and_foreign_identity"),
    ("tests/test_cloud_perf_guards.py", "test_only_new_synthetic_child_is_cross_uid_writable"),
    ("tests/test_cloud_perf_guards.py", "test_output_handoff_refuses_symlink_and_existing_files"),
    ("tests/test_cloud_git_preflight.py", "test_missing_promisor_tree_can_fetch_but_preflight_forbids_it"),
    ("tests/test_cloud_git_preflight.py", "test_promisor_owned_supervisor_keeps_failure_and_reaps_real_git_helpers"),
    ("tests/test_windows_acceptance_checkpoint.py", "test_native_linux_checkpoint_filesystem_links_are_rejected"),
    ("tests/test_cloud_windows_historical_diagnostic.py", "test_linux_cannot_execute_historical_native_profile_or_touch_output"),
    ("tests/test_cloud_windows_catalog.py", "test_linux_is_not_native_qualification"),
    ("tests/test_public_root_confirmation.py", "test_actual_discovery_and_native_confirmation_scope_complete_thread_enumeration"),
    ("tests/test_public_root_confirmation.py", "test_actual_observation_loop_waits_only_before_reservation_within_same_deadline"),
    ("tests/test_public_root_confirmation.py", "test_actual_ps_and_native_confirm_observed_exact_owned_root_delete_only"),
    ("tests/test_real_auth_stack.py", "test_observer_access_denied_preserves_safe_capture_without_bypassing_ownership"),
    ("tests/test_real_auth_stack.py", "test_owned_tls_relay_forwards_to_same_endpoint_and_reaps"),
    ("tests/test_server_rebuild_reference.py", "test_compose_native_parser_accepts_generated_synthetic_config_without_daemon_or_environment_reads"),
    ("tests/test_server_rebuild_reference.py", "test_native_compose_preserves_pooler_shell_and_stops_failed_stages"),
    ("tests/test_server_rebuild_reference.py", "test_native_compose_waits_for_health_and_blocks_dependents_on_failure"),
    # The generation controller uses Linux SIGALRM/masks, RLIMITs and private modes.
    ("tests/test_phase9_capture_business_restore_expected.py", "test_generation_keeps_one_snapshot_through_dump_and_oracle_and_binds_bytes"),
    ("tests/test_phase9_capture_business_restore_expected.py", "test_generation_failure_never_publishes_and_cleans_owned_files"),
    ("tests/test_phase9_capture_business_restore_expected.py", "test_generation_insufficient_initial_capacity_never_connects"),
    ("tests/test_phase9_capture_business_restore_expected.py", "test_generation_input_refusal_precedes_connection"),
    ("tests/test_phase9_capture_business_restore_expected.py", "test_generation_absolute_timeout_and_handler_restore"),
    ("tests/test_phase9_capture_business_restore_expected.py", "test_generation_rollback_failure_still_closes_and_removes_owned_partial"),
    ("tests/test_phase9_capture_business_restore_expected.py", "test_generation_publication_conflict_preserves_other_file_and_removes_own_links"),
    ("tests/test_phase9_capture_business_restore_expected.py", "test_generation_alarm_bounds_blocked_connector_and_sanitizes"),
    ("tests/test_phase9_capture_business_restore_expected.py", "test_generation_mismatched_database_identity_prevents_export_and_dump"),
    ("tests/test_phase9_capture_business_restore_expected.py", "test_generation_deadline_during_publication_removes_only_owned_links"),
    ("tests/test_phase9_capture_business_restore_expected.py", "test_generation_capture_runner_enforces_dump_limit_and_stream_cap_without_process"),
    ("tests/test_phase9_capture_business_restore_expected.py", "test_generation_signal_safe_owned_client_start_and_cleanup"),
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
              "linux-test-prerequisites.json", "linux-native-prerequisites.json"),
}
NODE_SCHEMA = "costflow.ci_partition.v2"
WINDOWS_A_JOB_SECONDS = 25 * 60
# 15s tree termination/capture, 60s PG cleanup, 120s report, 60s upload, 45s margin.
WINDOWS_A_RESERVE_SECONDS = 5 * 60


def windows_a_deadline(started_file: Path) -> float:
    if any(p.is_symlink() or p.is_junction() for p in (started_file, *started_file.parents)):
        raise ValueError("Aliased A budget marker")
    with started_file.open("rb") as stream:
        raw = stream.read(257)
    if len(raw) > 256:
        raise ValueError("Oversize A budget marker")
    value = json.loads(raw)
    started = value["started_monotonic"]
    if (value["schema"] != "costflow.ci_job_start.v1" or type(started) not in (float, int)
            or not math.isfinite(started) or not 0 <= started <= time.monotonic()):
        raise ValueError("Invalid A budget marker")
    return started + WINDOWS_A_JOB_SECONDS - WINDOWS_A_RESERVE_SECONDS


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _node_bytes(nodes: list[str]) -> bytes:
    return ("\n".join(nodes) + ("\n" if nodes else "")).encode("utf-8")


def _selection(receipt: dict, nodes: list[str]) -> list[str]:
    platform, lane = receipt["platform"], receipt.get("lane", "c")
    part = receipt.get("partition", "whole")
    return [node for node in nodes if node_platform(node, lane) == platform
            and (part == "whole" or node_partition(node, platform, lane) == part)]


def _write_partition(path: Path, receipt: dict) -> None:
    """Store one canonical collection; bind derived selections by count and SHA."""
    nodes, selected = receipt["all_nodeids"], receipt["selected_nodeids"]
    canonical = path.parent / "nodeids.txt"
    raw = _node_bytes(nodes)
    if not canonical.exists():
        with canonical.open("xb") as stream:
            stream.write(raw)
    assert canonical.read_bytes() == raw, "Canonical collection changed"
    assert selected == _selection(receipt, nodes), "Selection differs from platform partition"
    value = {**receipt, "schema": NODE_SCHEMA,
             "all_nodeids": {"path": "nodeids.txt", "count": len(nodes), "sha256": _sha(raw)},
             "selected_nodeids": {"selector": "platform_partition", "count": len(selected),
                                  "sha256": _sha(_node_bytes(selected))}}
    path.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")


def _report_file(root: Path, name: str) -> Path:
    relative = Path(name)
    if (relative.is_absolute() or relative.drive or ":" in name or "\\" in name or not relative.parts
            or any(part in {".", ".."} or part.startswith(".") for part in relative.parts)
            or relative.as_posix() != name):
        raise ValueError("Unsafe CI report reference")
    path = root / relative
    if any(p.is_symlink() or p.is_junction() for p in (root, path, *path.parents)):
        raise ValueError("Aliased CI report reference")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("CI report reference escapes report root")
    if not path.is_file():
        raise ValueError("Missing CI report reference")
    return path


def read_partition(path: Path) -> dict:
    """Read old receipts without granting them new qualification, or verify v2 refs."""
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if "schema" not in receipt:
        assert isinstance(receipt["all_nodeids"], list)
        assert isinstance(receipt["selected_nodeids"], list)
        return receipt
    assert receipt["schema"] == NODE_SCHEMA, "Unknown partition schema"
    reference = receipt["all_nodeids"]
    assert reference["path"] == "nodeids.txt", "Unknown canonical collection"
    raw = _report_file(path.parent, reference["path"]).read_bytes()
    assert _sha(raw) == reference["sha256"], "Canonical collection hash differs"
    nodes = raw.decode("utf-8").splitlines()
    assert _node_bytes(nodes) == raw and nodes == sorted(set(nodes)), "Invalid canonical nodes"
    assert len(nodes) == reference["count"], "Canonical collection count differs"
    selected = _selection(receipt, nodes)
    reference = receipt["selected_nodeids"]
    assert reference["selector"] == "platform_partition", "Unknown selection reference"
    assert len(selected) == reference["count"], "Selected count differs"
    assert _sha(_node_bytes(selected)) == reference["sha256"], "Selected hash differs"
    return {**receipt, "all_nodeids": nodes, "selected_nodeids": selected}


def _merged_junit(raw_reports) -> bytes:
    """Match the retained lane merger, including all suite diagnostics and failures."""
    root = ET.Element("testsuites")
    totals = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
    for raw in raw_reports:
        source = ET.fromstring(raw)
        suites = [source] if source.tag == "testsuite" else list(source.findall("testsuite"))
        if not suites:
            raise ValueError("JUnit contains no suite")
        for suite in suites:
            root.append(suite)
            for name in totals:
                totals[name] += int(suite.get(name, "0"))
    for name, value in totals.items():
        root.set(name, str(value))
    return _serialize_merged_junit(root)


def _compact_report(files: Mapping[str, bytes], *, cap: int | None = None) -> dict[str, bytes]:
    """Only replace provably redundant representations; retain originals at source."""
    packed, references, contexts = {}, {}, {}
    for receipt_name in files:
        if not receipt_name.endswith("partition.json"):
            continue
        try:
            receipt = json.loads(files[receipt_name])
        except (ValueError, UnicodeError):
            continue  # Failed/incomplete legacy output is still evidence.
        if not isinstance(receipt, dict) or receipt.get("schema") != NODE_SCHEMA:
            continue
        prefix = receipt_name.removesuffix("partition.json")
        canonical_name = prefix + "nodeids.txt"
        canonical = files[canonical_name]
        assert _sha(canonical) == receipt["all_nodeids"]["sha256"], "Canonical hash differs"
        nodes = canonical.decode("utf-8").splitlines()
        assert receipt["all_nodeids"]["path"] == "nodeids.txt"
        assert _node_bytes(nodes) == canonical and nodes == sorted(set(nodes))
        selected = _selection(receipt, nodes)
        assert len(nodes) == receipt["all_nodeids"]["count"]
        assert len(selected) == receipt["selected_nodeids"]["count"]
        assert _sha(_node_bytes(selected)) == receipt["selected_nodeids"]["sha256"]
        assert receipt["selected_nodeids"]["selector"] == "platform_partition"
        indices = {node: index for index, node in enumerate(nodes)}
        binding = {"path": canonical_name, "sha256": _sha(canonical), "count": len(nodes)}
        contexts[prefix] = (canonical_name, nodes, selected, indices, binding)
    total = 0
    for name in files:
        original = files[name]
        packed[name] = original
        candidates = [prefix for prefix in contexts if name.startswith(prefix)]
        if candidates:
            prefix = max(candidates, key=len)
            canonical_name, nodes, selected, indices, binding = contexts[prefix]
            relative = name[len(prefix):]
            recipe = None
            if name == canonical_name:
                relative = "canonical"
            if relative.endswith("nodeids.txt") or relative.endswith("collected-nodeids.json"):
                subset = selected
                if "/shard-" in relative:
                    # The original explicit selection binds the subset; every line
                    # must be one of this partition's selected canonical identities.
                    subset = original.decode("utf-8").splitlines()
                    if len(subset) != len(set(subset)) or not set(subset).issubset(selected):
                        subset = selected
                for newline in ("\n", "\r\n"):
                    text = _node_bytes(subset).decode("utf-8").replace("\n", newline).encode("utf-8")
                    array = (json.dumps(subset, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                    if original == text or original == array:
                        recipe = {"kind": "nodes", "indices": [indices[n] for n in subset],
                                  "format": "json" if original == array else "text", "newline": newline}
                        packed.pop(name)
                        break
            elif relative in {"collection.stdout.txt", "lane-b/pytest.stdout.txt"}:
                diagnostics, replaced = [], []
                for position, line in enumerate(original.splitlines(keepends=True)):
                    text = line.rstrip(b"\r\n")
                    node = text.decode("utf-8", errors="replace")
                    if node in indices:
                        replaced.append([position, indices[node], line[len(text):].decode("ascii")])
                    else:
                        diagnostics.append(line)
                if replaced:
                    packed[name] = b"".join(diagnostics)
                    recipe = {"kind": "stdout", "nodes": replaced, "count": len(replaced),
                              "diagnostics_sha256": _sha(packed[name])}
            elif relative == "lane-b/pytest.junit.xml":
                shards = sorted(n for n in files if n.startswith(prefix + "lane-b/shard-")
                                and n.endswith(".junit.xml"))
                shard_bytes = 0

                def shard_reports(names=shards):
                    nonlocal shard_bytes
                    for shard in names:
                        raw = files[shard]
                        shard_bytes += len(raw)
                        # Original shards remain indispensable, so their aggregate
                        # alone exceeding the unchanged cap cannot be repaired.
                        if cap is not None and shard_bytes > cap:
                            raise ValueError("CI report exceeds byte cap; nothing is uploaded")
                        yield raw

                try:
                    merged = _merged_junit(shard_reports()) if shards else None
                except (ET.ParseError, ValueError):
                    if cap is not None and shard_bytes > cap:
                        raise
                    merged = None  # Preserve malformed/partial failure evidence verbatim.
                if merged == original:
                    recipe = {"kind": "junit", "shards": [
                        {"path": n, "sha256": _sha(files[n])} for n in shards]}
                    packed.pop(name)
            if recipe is not None:
                references[name] = {**recipe, "canonical": binding,
                                    "bytes": len(original), "sha256": _sha(original)}

        total += len(packed.get(name, b""))
        if cap is not None and total > cap:
            raise ValueError("CI report exceeds byte cap; nothing is uploaded")
    if references:
        assert "report-references.json" not in files, "Report references already exist"
        packed["report-references.json"] = json.dumps(
            {"schema": "costflow.ci_report_references.v1", "files": references},
            separators=(",", ":")).encode("utf-8")
    return packed


def reconstruct_report_file(root: Path, name: str) -> bytes:
    """Losslessly restore a duplicate representation and verify every referenced byte."""
    manifest = json.loads(_report_file(root, "report-references.json").read_bytes())
    assert manifest["schema"] == "costflow.ci_report_references.v1"
    recipe = manifest["files"][name]
    binding = recipe["canonical"]
    canonical = _report_file(root, binding["path"]).read_bytes()
    assert _sha(canonical) == binding["sha256"], "Canonical reference hash differs"
    nodes = canonical.decode("utf-8").splitlines()
    assert len(nodes) == binding["count"] and _node_bytes(nodes) == canonical
    if recipe["kind"] == "nodes":
        subset = [nodes[index] for index in recipe["indices"]]
        raw = ((json.dumps(subset, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
               if recipe["format"] == "json" else _node_bytes(subset).replace(
                   b"\n", recipe["newline"].encode("ascii")))
    elif recipe["kind"] == "stdout":
        diagnostics = _report_file(root, name).read_bytes()
        assert _sha(diagnostics) == recipe["diagnostics_sha256"], "Diagnostic hash differs"
        lines = iter(diagnostics.splitlines(keepends=True))
        replacements = {pos: (index, newline) for pos, index, newline in recipe["nodes"]}
        assert len(replacements) == recipe["count"] == len(recipe["nodes"])
        output = []
        for position in range(len(diagnostics.splitlines(keepends=True)) + len(replacements)):
            if position in replacements:
                index, newline = replacements[position]
                output.append(nodes[index].encode("utf-8") + newline.encode("ascii"))
            else:
                output.append(next(lines))
        raw = b"".join(output)
    elif recipe["kind"] == "junit":
        reports = []
        for shard in recipe["shards"]:
            data = _report_file(root, shard["path"]).read_bytes()
            assert _sha(data) == shard["sha256"], "JUnit shard hash differs"
            reports.append(data)
        raw = _merged_junit(reports)
    else:
        raise ValueError("Unknown report reconstruction")
    assert len(raw) == recipe["bytes"] and _sha(raw) == recipe["sha256"], "Reconstruction hash differs"
    return raw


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


def _report_category(name: str) -> str:
    if name.endswith(".xml"):
        return "junit"
    if "nodeids" in name or name.endswith("partition.json") or name.endswith("report-references.json"):
        return "node_accounting"
    if name.endswith(".stdout.txt") or name.endswith(".stderr.txt") or name.endswith(".log"):
        return "diagnostics"
    return "other"


def stage_report(platform: str, root: Path, destination: Path, *, progress_only: bool = False) -> dict:
    """Bound the uncompressed snapshot, with safe counts even on every failure.

    Source files remain untouched. Only byte-proven duplicate representations
    become hash references. ZIP reservation, file and inventory caps are unchanged.
    """
    cap = REPORT_LIMITS[platform] - 1024 * 1024
    if progress_only and platform != "windows":
        raise ValueError("Progress fallback is only Windows A")
    if progress_only:
        cap = min(cap, 1024 * 1024)
    metrics = {
        "schema": "costflow.ci_report_inventory.v1", "platform": platform, "status": "failed",
        "inventory_complete": False, "entries": 0, "input_files": 0, "input_bytes": 0,
        "category_bytes": dict.fromkeys(("junit", "node_accounting", "diagnostics", "other"), 0),
        "raw_byte_cap": cap, "file_cap": 256, "entry_cap": 512,
        "exceeded_flags": {"bytes": False, "files": False, "entries": False},
    }
    if progress_only:
        metrics["diagnostics_only"] = True
    try:
        for path in (root, destination, *root.parents, *destination.parents):
            if path.is_symlink() or path.is_junction():
                raise ValueError("CI report path is aliased")
        root = root.resolve(strict=True)
        destination = destination.absolute()
        if not root.is_dir() or destination.exists() or destination.parent != root:
            raise ValueError("CI report destination must be a new direct child")
        files = {}
        inputs = REPORT_INPUTS[platform]
        if progress_only:
            inputs = ("costflow-lane-a/process.json", "costflow-lane-a/lane-a/process.json",
                      "costflow-ci-postgres-cleanup.json", *(
                          f"costflow-lane-a/lane-a/progress/progress-{worker}.json"
                          for worker in ("master", *(f"gw{i}" for i in range(8)))))
        pending = [root / name for name in inputs if (root / name).exists()
                   or (root / name).is_symlink()]
        while pending:
            path = pending.pop()
            metrics["entries"] += 1
            if metrics["entries"] > 512:
                metrics["exceeded_flags"]["entries"] = True
                raise ValueError("CI report inventory exceeds cap")
            if path.is_symlink() or path.is_junction():
                raise ValueError("CI report entry is aliased")
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                pending.extend(path.iterdir())
                continue
            relative = path.relative_to(root)
            # Existing Linux download/partition.json location remains unchanged.
            if platform == "linux" and relative.parts[0] == "costflow-c-linux":
                relative = Path(*relative.parts[1:])
            name = relative.as_posix()
            if (not stat.S_ISREG(info.st_mode) or len(name.encode("utf-8")) > 240
                    or any(part.startswith(".") for part in relative.parts)):
                raise ValueError("CI report entry is not an ordinary visible file")
            if name in files:
                raise ValueError("CI report output names collide")
            files[name] = path
            metrics["input_files"] += 1
            metrics["input_bytes"] += info.st_size
            metrics["category_bytes"][_report_category(name)] += info.st_size
            metrics["exceeded_flags"].update(
                bytes=metrics["input_bytes"] > cap, files=len(files) > 256)
        metrics["inventory_complete"] = True
        metrics["exceeded_flags"]["files"] = len(files) > 256
        if len(files) > 256:
            metrics["exceeded_flags"]["bytes"] = metrics["input_bytes"] > cap
            raise ValueError("CI report exceeds byte/file cap; nothing is uploaded")
        if not files:
            raise ValueError("CI report is empty")

        def read_file(path: Path) -> bytes:
            if any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)):
                raise ValueError("CI report changed during snapshot/readback")
            with path.open("rb") as stream:
                raw = stream.read(cap + 1)
            if len(raw) > cap:
                metrics["exceeded_flags"]["bytes"] = True
                raise ValueError("CI report readback exceeds byte cap")
            return raw

        digests = {}

        class OriginalFiles(Mapping):
            def __iter__(self):
                return iter(files)

            def __len__(self):
                return len(files)

            def __getitem__(self, name):
                raw = read_file(files[name])
                digest = _sha(raw)
                if name in digests and digests[name] != digest:
                    raise ValueError("CI report changed during snapshot/readback")
                digests[name] = digest
                return raw

        originals = OriginalFiles()
        try:
            packed = _compact_report(originals, cap=cap)
        except ValueError as error:
            if "byte cap" in str(error):
                metrics["exceeded_flags"]["bytes"] = True
            raise
        total = sum(len(raw) for raw in packed.values())
        metrics["bytes"] = total
        metrics["files"] = len(packed)
        metrics["packed_category_bytes"] = {
            category: sum(len(raw) for name, raw in packed.items()
                          if _report_category(name) == category)
            for category in metrics["category_bytes"]}
        metrics["exceeded_flags"].update(bytes=total > cap, files=len(packed) > 256)
        if any(metrics["exceeded_flags"].values()):
            raise ValueError("CI report exceeds byte/file cap; nothing is uploaded")
        # Re-read every original, including omitted duplicates, before publishing.
        for name, path in files.items():
            if _sha(read_file(path)) != digests[name]:
                raise ValueError("CI report changed during snapshot/readback")
        destination.mkdir(exist_ok=False)
        for name, raw in sorted(packed.items()):
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(raw)
            if read_file(target) != raw:
                raise ValueError("CI report changed during snapshot/readback")
        if "report-references.json" in packed:
            manifest = json.loads(packed["report-references.json"])
            for name in manifest["files"]:
                if _sha(reconstruct_report_file(destination, name)) != digests[name]:
                    raise ValueError("CI report reconstruction differs")
        for name, path in files.items():
            if _sha(read_file(path)) != digests[name]:
                raise ValueError("CI report changed during snapshot/readback")
        result = {"platform": platform, "files": len(packed), "bytes": total,
                  "artifact_bytes_reserved": REPORT_LIMITS[platform], "retention_days": 1}
        metrics["status"] = "passed"
        print(json.dumps(result, sort_keys=True), flush=True)
        return result
    finally:
        # Fixed categories only: never filenames, node parameters, paths or env.
        print(json.dumps(metrics, sort_keys=True), flush=True)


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
                  lane: str = "c", workers: int = 2, partition: str = "whole",
                  native_linux: bool = False, job_started_file: Path | None = None) -> int:
    if job_started_file is not None and (platform, lane, collect_only, native_linux) != ("windows", "a", False, False):
        raise ValueError("Job budget is only retained Windows A execution")
    deadline = windows_a_deadline(job_started_file) if job_started_file is not None else None
    if native_linux and (platform, lane) != ('linux', 'a'):
        raise ValueError('Native execution slices are only Linux A')
    if partition != "whole" and (platform, lane) != ("linux", "c"):
        raise ValueError("Only Linux C has separate server/publication jobs")
    if partition not in {"whole", "server", "publication"}:
        raise ValueError("Unknown CI partition")
    if os.environ.get("PYTEST_ADDOPTS", "").strip():
        raise ValueError("Remove PYTEST_ADDOPTS for complete qualification")
    if native_linux and not collect_only:
        from scripts.ci_native_prerequisites import prepared
        prepared()
    environment = None if collect_only else execution_environment(platform)
    output.mkdir(parents=True, exist_ok=False)
    collection_command = [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "--strict-markers",
            "-m",
            f"gate_{lane} and not performance_experiment",
        ]
    if deadline is None:
        collected = subprocess.run(collection_command, cwd=ROOT, capture_output=True,
                                   text=True, encoding="utf-8")
    else:
        collected = _run_captured(collection_command, ROOT, deadline=deadline,
                                  diagnostics=output / "process.json", capture_limit=4 * 1024 * 1024)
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
    _write_partition(destination, receipt)
    selection_file = output / "selected-nodeids.txt"
    selection_file.write_text("\n".join(selected) + ("\n" if selected else ""), encoding="utf-8")
    if collect_only:
        return 0
    if not selected:
        # No test execution is claimed. The union gate must prove the other
        # platform executed the complete lane from this same collection.
        receipt["selection_empty"] = True
        _write_partition(destination, receipt)
        return 0
    assert (os.name == "nt") == (platform == "windows"), "Wrong execution platform"
    assert os.environ.get("COSTFLOW_TEST_POSTGRES_DSN")
    assert os.environ.get("COSTFLOW_TEST_POSTGRES_ADMIN_DSN")
    if lane in {"a", "b"}:
        options = {'native_linux': True} if native_linux else {}
        if deadline is not None:
            options["deadline"] = deadline
        result = _run_lane(ROOT, output, lane, postgres_mode="explicit_dsn", workers=workers,
                           strict_coverage=True, nodeids_file=selection_file,
                           collected_universe=universe,
                           allowed_skips=ORIGINAL_OPTIONAL_NODES if (platform, lane) == ("windows", "a") else frozenset(),
                           **options)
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
        _write_partition(destination, receipt)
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
    _write_partition(destination, receipt)
    print(json.dumps({
        "schema": "costflow.ci_partition_result.v1", "platform": platform, "lane": lane,
        "partition": partition, "passed": receipt["passed"],
        "pytest_exit_code": result.returncode, "selected_parent_nodes": len(selected),
        "counts": receipt.get("counts"),
        "failed_checks": [name for name, passed in coverage_checks.items() if not passed],
    }), flush=True)
    return 0 if receipt["passed"] else 1


def verify(paths: list[Path]) -> None:
    receipts = [read_partition(path) for path in paths]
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
    parser.add_argument("--progress-only", action="store_true")
    parser.add_argument("--job-started-file", type=Path)
    parser.add_argument("--report-root", type=Path)
    parser.add_argument('--native-linux', action='store_true')
    args = parser.parse_args()
    if args.stage_report:
        assert args.platform and args.output and args.report_root and not args.verify
        try:
            stage_report(args.platform, args.report_root, args.output, progress_only=args.progress_only)
        except Exception:
            # Inventory JSON already gives safe fixed counters. Tracebacks from
            # filesystem/JSON errors could disclose paths or private parameters.
            print("CI report staging failed; nothing is uploaded", file=sys.stderr)
            raise SystemExit(1) from None
    elif args.verify:
        verify(args.verify)
    else:
        assert args.platform and args.output
        assert not args.progress_only
        raise SystemExit(run_partition(args.platform, args.output, collect_only=args.collect_only,
                                       lane=args.lane, workers=args.workers, partition=args.partition,
                                       native_linux=args.native_linux, job_started_file=args.job_started_file))
