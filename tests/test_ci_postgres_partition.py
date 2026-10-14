"""Hosted platform checks may only pass when every retained C node was executed."""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import pytest

from scripts import ci_postgres_partition as partition
from scripts.ci_postgres_partition import verify


def _receipts(tmp_path):
    shared = {
        "source_commit": "a" * 40,
        "source_tree": "b" * 40,
        "source_dirty": False,
        "all_nodeids": ["desktop", "api", "recovery"],
        "executed": True,
        "passed": True,
    }
    values = [
        {**shared, "platform": "windows", "selected_nodeids": ["desktop", "api"]},
        {**shared, "platform": "linux", "selected_nodeids": ["recovery"]},
    ]
    for value in values:
        value["environment"] = {
            "head": shared["source_commit"], "dirty": False, "python": "3.13.7",
            "postgres_version_num": 170011 if value["platform"] == "windows" else 150008,
            "lock_sha256": {"cloud-build.lock": "c" * 64, "cloud-dev.lock": "d" * 64},
        }
    paths = [tmp_path / "windows.json", tmp_path / "linux.json"]
    return values, paths


def _write(values, paths):
    for value, path in zip(values, paths, strict=True):
        path.write_text(json.dumps(value), encoding="utf-8")


def test_complementary_executed_partitions_cover_retained_c(tmp_path):
    values, paths = _receipts(tmp_path)
    _write(values, paths)
    verify(paths)


@pytest.mark.parametrize(
    "defect", ["missing", "duplicate", "candidate", "collection", "unexecuted", "failed", "dirty"]
)
def test_incomplete_or_mismatched_ci_partition_cannot_pass(tmp_path, defect):
    values, paths = _receipts(tmp_path)
    if defect == "missing":
        values[0]["selected_nodeids"] = ["desktop"]
    elif defect == "duplicate":
        values[0]["selected_nodeids"].append("recovery")
    elif defect == "candidate":
        values[1]["source_commit"] = "c" * 40
    elif defect == "collection":
        values[1]["all_nodeids"] = ["recovery"]
    elif defect == "unexecuted":
        values[1]["executed"] = False
    elif defect == "dirty":
        values[1]["source_dirty"] = True
    else:
        values[1]["passed"] = False
    _write(values, paths)
    with pytest.raises(AssertionError):
        verify(paths)


def test_partition_refuses_external_pytest_filter(tmp_path, monkeypatch):
    from scripts.ci_postgres_partition import run_partition

    monkeypatch.setenv("PYTEST_ADDOPTS", "-k one_case")
    with pytest.raises(ValueError, match="PYTEST_ADDOPTS"):
        run_partition("linux", tmp_path / "evidence", collect_only=True)


@pytest.mark.parametrize("defect", ["missing", "postgres", "python", "locks", "head", "dirty"])
def test_aggregate_rejects_environment_drift(tmp_path, defect):
    values, paths = _receipts(tmp_path)
    env = values[1]["environment"]
    if defect == "missing":
        values[1].pop("environment")
    elif defect == "postgres":
        env["postgres_version_num"] = 160002
    elif defect == "python":
        env["python"] = "3.13.8"
    elif defect == "locks":
        env["lock_sha256"]["cloud-dev.lock"] = "e" * 64
    elif defect == "head":
        env["head"] = "f" * 40
    else:
        env["dirty"] = True
    _write(values, paths)
    with pytest.raises(AssertionError):
        verify(paths)


def test_partition_preflight_checks_before_any_pytest(tmp_path, monkeypatch):
    from scripts import ci_postgres_partition as partition

    def reject(platform):
        raise RuntimeError("database preflight failed")

    monkeypatch.setattr(partition, "execution_environment", reject)
    with pytest.raises(RuntimeError, match="database preflight"):
        partition.run_partition("linux", tmp_path / "evidence", collect_only=False)
    assert not (tmp_path / "evidence").exists()


def test_execution_environment_reuses_locked_database_checks(monkeypatch):
    from scripts import ci_postgres_partition as partition

    calls = []
    monkeypatch.setattr(partition.cloud_dev, "check_python", lambda: calls.append("python"))
    monkeypatch.setattr(partition.cloud_dev, "check_locks", lambda: calls.append("locks"))
    monkeypatch.setattr(partition.cloud_dev, "identity", lambda: {"dirty": False})
    monkeypatch.setattr(partition.cloud_dev, "check_qualification_database", calls.append)
    platform = "windows" if partition.os.name == "nt" else "linux"
    result = partition.execution_environment(platform)
    command = "finance-windows" if platform == "windows" else "finance-pg"
    assert calls == ["python", "locks", command]
    assert result["postgres_version_num"] == partition.cloud_dev.QUALIFICATION_PG[command]


def test_bounded_report_serial_upload_layout_preserves_full_coverage(tmp_path):
    values, _ = _receipts(tmp_path)
    paths = []
    for value in values:
        platform = value["platform"]
        root = tmp_path / platform
        original = root / ("costflow-c-" + platform) / "partition.json"
        original.parent.mkdir(parents=True)
        raw = json.dumps(value).encode()
        original.write_bytes(raw)
        destination = root / "staged"
        receipt = partition.stage_report(platform, root, destination)
        assert receipt["bytes"] == len(raw) and receipt["retention_days"] == 1
        archive = tmp_path / (platform + ".zip")
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as package:
            for file in destination.rglob("*"):
                if file.is_file():
                    package.write(file, file.relative_to(destination).as_posix())
        assert archive.stat().st_size <= partition.REPORT_LIMITS[platform]
        download = tmp_path / (platform + "-download")
        with zipfile.ZipFile(archive) as package:
            assert package.testzip() is None
            package.extractall(download)
        downloaded = download / ("costflow-c-windows/partition.json" if platform == "windows"
                                 else "partition.json")
        assert downloaded.read_bytes() == raw == original.read_bytes()
        paths.append(downloaded)
    verify(paths)


@pytest.mark.parametrize("defect", ["bytes", "files", "hidden", "symlink", "junction", "fifo"])
def test_report_cap_and_aliases_fail_before_staging(tmp_path, monkeypatch, defect):
    root = tmp_path / "runner"
    source = root / "costflow-c-linux"
    source.mkdir(parents=True)
    (source / "partition.json").write_bytes(b"full evidence")
    if defect == "bytes":
        monkeypatch.setitem(partition.REPORT_LIMITS, "linux", 1024 * 1024 + 12)
    elif defect == "files":
        for index in range(256):
            (source / f"report-{index}.txt").touch()
    elif defect == "hidden":
        (source / ".hidden").touch()
    elif defect == "symlink":
        (source / "alias").symlink_to(source / "partition.json")
    elif defect == "junction":
        monkeypatch.setattr(Path, "is_junction", lambda self: self.name == "partition.json")
    else:
        if not hasattr(os, "mkfifo"):
            pytest.skip("FIFO rejection runs on Linux")
        os.mkfifo(source / "pipe")
    with pytest.raises(ValueError):
        partition.stage_report("linux", root, root / "staged")
    assert not (root / "staged").exists()
    assert (source / "partition.json").read_bytes() == b"full evidence"


def test_report_is_new_destination_only_and_never_clips_failure_logs(tmp_path):
    source = tmp_path / "costflow-lane-a" / "lane-a"
    source.mkdir(parents=True)
    (source / "pytest.stdout.txt").write_bytes(b"failure details\n" * 100)
    destination = tmp_path / "staged"
    partition.stage_report("windows", tmp_path, destination)
    assert (destination / "costflow-lane-a/lane-a/pytest.stdout.txt").read_bytes() == (
        source / "pytest.stdout.txt").read_bytes()
    with pytest.raises(ValueError, match="new direct child"):
        partition.stage_report("windows", tmp_path, destination)
    with pytest.raises(ValueError, match="new direct child"):
        partition.stage_report("windows", tmp_path, tmp_path / "nested/staged")


def test_report_rejects_empty_inventory(tmp_path):
    with pytest.raises(ValueError, match="empty"):
        partition.stage_report("linux", tmp_path, tmp_path / "staged")


def test_ci_has_one_controlled_attempt_without_new_caches_or_unbounded_reports():
    import yaml

    workflow = yaml.safe_load((partition.ROOT / ".github/workflows/ci.yml").read_bytes())
    jobs = workflow["jobs"]
    assert set(jobs) == {"windows-checks", "windows-b", "windows-c", "postgres-linux",
                         "postgres-publication", "postgres-coverage"}
    windows = jobs["windows-checks"]
    linux = jobs["postgres-linux"]
    for name, lane, timeout in (("windows-checks", "a", 25), ("windows-b", "b", 35), ("windows-c", "c", 40)):
        assert jobs[name]["strategy"] == {"fail-fast": False, "matrix": {"include": [
            {"lane": lane, "timeout": timeout}]}}
    for name, selected, timeout in (("postgres-linux", "server", 40), ("postgres-publication", "publication", 25)):
        assert jobs[name]["strategy"] == {"fail-fast": False, "matrix": {"include": [
            {"partition": selected, "timeout": timeout}]}}
    assert windows["name"] == "windows-${{ matrix.lane }}"
    assert linux["name"] == "postgres-${{ matrix.partition }}"
    assert windows["timeout-minutes"] == linux["timeout-minutes"] == "${{ matrix.timeout }}"
    assert jobs["postgres-coverage"]["timeout-minutes"] == 5
    assert sum((2 if name.startswith("windows") else 1) * job["strategy"]["matrix"]["include"][0]["timeout"]
               for name, job in jobs.items() if "strategy" in job) + 5 == 270
    assert jobs["postgres-coverage"]["needs"] == [
        "postgres-linux", "windows-checks", "postgres-publication", "windows-b", "windows-c"]
    downloads = [step["with"]["name"] for step in jobs["postgres-coverage"]["steps"]
                 if step.get("uses", "").startswith("actions/download-artifact@")]
    assert downloads == ["costflow-windows-a", "costflow-windows-b", "costflow-windows-c",
                         "costflow-linux-server", "costflow-linux-publication"]
    assert 3 * partition.REPORT_LIMITS["windows"] + 2 * partition.REPORT_LIMITS["linux"] == 55 * 1024 * 1024
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["env"]["PIP_NO_CACHE_DIR"] == "1"
    sdk_setup = next(step for step in linux["steps"]
                    if step.get("name") == "Prepare isolated pinned Tencent SDK test runtime")
    assert sdk_setup["run"].index("COSTFLOW_TEST_APPLICATION_PYTHON={sys.executable}") < sdk_setup["run"].index("python -m venv")
    assert 'os.environ["GITHUB_ENV"]' in sdk_setup["run"]
    for name, job in jobs.items():
        assert not job.get("continue-on-error")
        for step in job["steps"]:
            assert "cache" not in step.get("with", {})
            if step.get("uses", "").startswith("actions/upload-artifact@"):
                assert name != "postgres-coverage"
                expected = "${{ always() && steps.report.outcome == 'success' }}"
                if name.startswith("windows"):
                    expected = ("${{ always() && matrix.lane == 'a' && (steps.report.outcome == 'success' || steps.report.outputs.progress_ready == 'true') }}"
                                if step["name"] == "Upload Windows A evidence within reserved budget" else
                                "${{ always() && matrix.lane != 'a' && steps.report.outcome == 'success' }}")
                assert step["if"] == expected
                assert step["with"]["retention-days"] == 1
                assert step["with"]["compression-level"] == 0
                assert step["with"]["overwrite"] is False
                assert step["with"]["if-no-files-found"] == "error"
                bound = next(s for s in job["steps"] if s.get("id") == "report")
                assert "--stage-report" in bound["run"] and bound["timeout-minutes"] == 2


def _full_receipts(tmp_path):
    shared, _ = _receipts(tmp_path)
    nodes = {
        "a": ["tests/test_cloud_paths.py::test_client", "tests/test_cloud_environment_bootstrap.py::test_host",
              "tests/test_cloud_disk_restore.py::test_simulated_lifecycle_cleans_exact_owned_ids_and_new_empty_volume",
              "tests/test_cloud_disk_restore.py::test_real_unprivileged_python_child_can_use_client_as_ceiling",
              "tests/test_phase9_capture_business_restore_expected.py::test_generation_keeps_one_snapshot_through_dump_and_oracle_and_binds_bytes",
              "tests/test_phase9_capture_business_restore_expected.py::test_generation_signal_safe_owned_client_start_and_cleanup[spawn]",
              "tests/test_phase9_capture_business_restore_expected.py::test_default_connector_uses_autocommit_for_explicit_repeatable_read_begin"],
        "b": ["tests/test_cloud_view_authority.py::test_desktop"],
        "c": ["tests/test_project_navigation_postgres.py::test_qt", "tests/test_source_inventory_cold.py::test_server",
              "tests/test_publication_flow_identity_postgres.py::test_publication"],
    }
    values, paths = [], []
    for lane, universe in nodes.items():
        for base in shared:
            platform = base["platform"]
            selected = sorted(node for node in universe if partition.node_platform(node, lane) == platform)
            collection = sorted(node for node in universe if platform == "linux"
                                or node.split("::", 1)[0] not in partition.LINUX_OWNER_MODULES)
            values.append({**base, "lane": lane, "all_nodeids": collection,
                           "selected_nodeids": selected, "executed": bool(selected),
                           "passed": bool(selected), "selection_empty": not selected})
            paths.append(tmp_path / f"{platform}-{lane}.json")
    return values, paths


def test_platform_union_executes_linux_ops_and_retains_desktop_clients(tmp_path):
    values, paths = _full_receipts(tmp_path)
    _write(values, paths)
    verify(paths)
    module = "tests/test_cloud_disk_restore.py"
    assert module in partition.LINUX_OWNER_MODULES
    windows_a, linux_a = values[:2]
    for node in linux_a["all_nodeids"]:
        if node.startswith(module + "::"):
            assert node in linux_a["selected_nodeids"] and node not in windows_a["all_nodeids"]
            assert all(partition.node_platform(node, lane) == "linux" for lane in ("a", "b", "c"))


def test_snapshot_generation_functions_are_linux_and_neutral_capture_remains_windows(tmp_path):
    import ast

    module = "tests/test_phase9_capture_business_restore_expected.py"
    source = Path(__file__).resolve().parents[1] / module
    functions = {n.name for n in ast.parse(source.read_text()).body
                 if isinstance(n, ast.FunctionDef) and n.name.startswith("test_generation_")}
    registered = {function for path, function in partition.LINUX_FUNCTIONS if path == module}
    assert functions == registered and module not in partition.LINUX_OWNER_MODULES
    neutral = module + "::test_default_connector_uses_autocommit_for_explicit_repeatable_read_begin"
    for function in functions:
        node = module + "::" + function
        assert all(partition.node_platform(node + "[case]", lane) == "linux" for lane in ("a", "b", "c"))
        assert all(partition.node_platform(node + "_neighbor", lane) == "windows" for lane in ("a", "b"))
    assert all(partition.node_platform(neutral, lane) == "windows" for lane in ("a", "b"))
    values, paths = _full_receipts(tmp_path)
    _write(values, paths)
    verify(paths)
    windows_a, linux_a = values[:2]
    assert neutral in windows_a["selected_nodeids"] and neutral not in linux_a["selected_nodeids"]
    for node in linux_a["all_nodeids"]:
        if node.startswith(module + "::test_generation_"):
            assert node in linux_a["selected_nodeids"] and node not in windows_a["selected_nodeids"]


PLATFORM_FIXTURE_LINUX_NODES = (
    "tests/test_cloud_windows_uia_child_boundary.py::test_actual_root_cli_with_direct_bootstrap_and_run_json_on_linux_is_valid_refusal",
    "tests/test_cloud_windows_uia_child_boundary.py::test_actual_fixture_cli_rejects_linux_without_ready_hwnd_or_raw_exception",
    "tests/test_single_db_resource_plan.py::test_offline_cli_never_connects_or_starts_runtime",
    "tests/test_single_db_resource_plan.py::test_incomplete_cli_cannot_probe_runtime_or_turn_null_into_authority",
)


@pytest.mark.parametrize("node", PLATFORM_FIXTURE_LINUX_NODES)
def test_only_exact_platform_fixture_functions_have_linux_ownership(node):
    module, function = node.split("::")
    assert module not in partition.LINUX_OWNER_MODULES
    for lane in ("a", "b"):
        assert partition.node_platform(node, lane) == "linux"
        assert partition.node_platform(node + "[synthetic]", lane) == "linux"
        assert partition.node_platform(module + "::" + function + "_neighbor", lane) == "windows"
        assert partition.node_platform("tests/test_other.py::" + function, lane) == "windows"


@pytest.mark.parametrize("fault", ["assertion", "interrupt", "timeout"])
def test_promisor_supervisor_parameters_are_retained_only_on_linux(fault):
    module = "tests/test_cloud_git_preflight.py"
    function = "test_promisor_owned_supervisor_keeps_failure_and_reaps_real_git_helpers"
    node = f"{module}::{function}[{fault}]"
    neighbor = f"{module}::{function}_neighbor[{fault}]"
    assert module not in partition.LINUX_OWNER_MODULES
    assert node not in partition.ORIGINAL_OPTIONAL_NODES
    for lane in ("a", "b"):
        nodes = [node, neighbor]
        assert partition._selection({"platform": "linux", "lane": lane}, nodes) == [node]
        assert partition._selection({"platform": "windows", "lane": lane}, nodes) == [neighbor]
        assert partition.node_platform("tests/test_other.py::" + function, lane) == "windows"


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_windows_checkpoint_native_links_are_retained_only_on_linux(link_kind):
    module = "tests/test_windows_acceptance_checkpoint.py"
    function = "test_native_linux_checkpoint_filesystem_links_are_rejected"
    node = f"{module}::{function}[{link_kind}]"
    neighbor = f"{module}::{function}_neighbor[{link_kind}]"
    assert module not in partition.LINUX_OWNER_MODULES
    assert node not in partition.ORIGINAL_OPTIONAL_NODES
    for lane in ("a", "b"):
        nodes = [node, neighbor]
        assert partition._selection({"platform": "linux", "lane": lane}, nodes) == [node]
        assert partition._selection({"platform": "windows", "lane": lane}, nodes) == [neighbor]
        assert partition.node_platform("tests/test_other.py::" + function, lane) == "windows"


def test_exact_platform_fixture_ownership_preserves_complete_union_and_rejects_misrouting(tmp_path):
    values, paths = _full_receipts(tmp_path)
    for value in values:
        if value["lane"] == "a":
            # Both hosts still collect these modules; allocation changes only the four functions.
            value["all_nodeids"] = sorted(value["all_nodeids"] + list(PLATFORM_FIXTURE_LINUX_NODES))
            if value["platform"] == "linux":
                value["selected_nodeids"] = sorted(value["selected_nodeids"] + list(PLATFORM_FIXTURE_LINUX_NODES))
    _write(values, paths)
    verify(paths)
    windows, linux = values[:2]
    for node in PLATFORM_FIXTURE_LINUX_NODES:
        assert node in linux["selected_nodeids"] and node not in windows["selected_nodeids"]
    windows["selected_nodeids"].append(PLATFORM_FIXTURE_LINUX_NODES[0])
    _write(values, paths)
    with pytest.raises(AssertionError, match="Wrong platform dependency selection"):
        verify(paths)


@pytest.mark.parametrize("row_count", [201, 400, 401, 775, 1001, 45945])
def test_real_encrypted_runtime_flow_pages_stay_on_windows_c(row_count):
    node = ("tests/test_runtime_query_flow_postgres.py::"
            f"test_cold_flow_pages_keep_one_authoritative_identity[{row_count}]")
    assert partition.node_platform(node, "c") == "windows"
    assert partition.node_platform(
        "tests/test_source_inventory_cold.py::test_server", "c"
    ) == "linux"


def _split_receipts(tmp_path):
    values, paths = _full_receipts(tmp_path)
    original = values.pop()
    paths.pop()
    assert (original["platform"], original["lane"]) == ("linux", "c")
    for part in ("server", "publication"):
        selected = [node for node in original["selected_nodeids"]
                    if partition.node_partition(node, "linux", "c") == part]
        assert selected
        values.append({**original, "partition": part, "selected_nodeids": selected})
        paths.append(tmp_path / f"linux-c-{part}.json")
    return values, paths


def test_independent_serial_postgres_jobs_preserve_exact_full_lane_union(tmp_path):
    values, paths = _split_receipts(tmp_path)
    _write(values, paths)
    verify(paths)


@pytest.mark.parametrize("defect", ["missing", "wrong_partition", "duplicate_node", "collection",
                                   "candidate", "failed", "unexecuted", "unknown"])
def test_split_postgres_jobs_refuse_incomplete_or_wrong_evidence(tmp_path, defect):
    values, paths = _split_receipts(tmp_path)
    if defect == "missing":
        values.pop()
        paths.pop()
    elif defect == "wrong_partition":
        values[-1]["selected_nodeids"], values[-2]["selected_nodeids"] = (
            values[-2]["selected_nodeids"], values[-1]["selected_nodeids"])
    elif defect == "duplicate_node":
        values[-1]["selected_nodeids"] += values[-2]["selected_nodeids"]
    elif defect == "collection":
        values[-1]["all_nodeids"] = values[-1]["all_nodeids"][:-1]
    elif defect == "candidate":
        values[-1]["source_commit"] = "f" * 40
    elif defect == "failed":
        values[-1]["passed"] = False
    elif defect == "unexecuted":
        values[-1]["executed"] = False
    else:
        values[-1]["partition"] = "unknown"
    _write(values, paths)
    with pytest.raises(AssertionError):
        verify(paths)


@pytest.mark.parametrize(("platform", "lane"), [("windows", "c"), ("linux", "a"), ("linux", "b")])
def test_split_partition_cannot_be_used_for_other_platforms_or_lanes(tmp_path, platform, lane):
    with pytest.raises(ValueError, match="Only Linux C"):
        partition.run_partition(platform, tmp_path / "never-created", collect_only=True,
                                lane=lane, partition="publication")
    assert not (tmp_path / "never-created").exists()


@pytest.mark.parametrize("defect", ["lost_host", "wrong_os", "missing_collection", "duplicate",
                                   "empty_execution", "candidate", "extra_lane"])
def test_all_lane_union_rejects_missing_misrouted_or_false_execution(tmp_path, defect):
    values, paths = _full_receipts(tmp_path)
    if defect == "lost_host":
        values[1]["selected_nodeids"] = []
        values[1].update(selection_empty=True, executed=False, passed=False)
    elif defect == "wrong_os":
        values[4]["selected_nodeids"], values[5]["selected_nodeids"] = (
            values[5]["selected_nodeids"], values[4]["selected_nodeids"])
    elif defect == "missing_collection":
        values[0]["all_nodeids"] = []
    elif defect == "duplicate":
        values[1]["selected_nodeids"] *= 2
    elif defect == "empty_execution":
        values[3]["executed"] = True
    elif defect == "candidate":
        values[1]["source_commit"] = "e" * 40
    else:
        values[3]["lane"] = "a"
    _write(values, paths)
    with pytest.raises(AssertionError):
        verify(paths)
