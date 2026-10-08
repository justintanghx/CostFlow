"""Bounded report repair preserves exact nodes and every original diagnostic byte."""

from __future__ import annotations

import json
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path, PureWindowsPath

import pytest

from scripts import ci_postgres_partition as report
from scripts.phase7s_pytest_lanes import _merge_junit_reports, junit_coverage_checks


def _receipt(platform, lane, nodes, part="whole"):
    value = {
        "source_commit": "a" * 40, "source_tree": "b" * 40, "source_dirty": False,
        "platform": platform, "lane": lane, "partition": part,
        "all_nodeids": sorted(nodes),
        "environment": {
            "head": "a" * 40, "dirty": False, "python": "3.13.7",
            "postgres_version_num": 170011 if platform == "windows" else 150008,
            "lock_sha256": {"cloud-build.lock": "c" * 64, "cloud-dev.lock": "d" * 64},
        },
    }
    value["selected_nodeids"] = report._selection(value, value["all_nodeids"])
    value.update(executed=bool(value["selected_nodeids"]), passed=bool(value["selected_nodeids"]),
                 selection_empty=not value["selected_nodeids"], counts={"skipped": 0})
    return value


def _save(root, value):
    root.mkdir(parents=True)
    path = root / "partition.json"
    report._write_partition(path, value)
    return path


def _metrics(capsys):
    return json.loads(capsys.readouterr().out.splitlines()[-1])


def test_realistic_linux_inventory_deduplicates_without_larger_caps(tmp_path, capsys):
    # 12,513 long Windows nodes also exist in Linux's complete A collection.
    nodes = [f"tests/test_parameterized.py::test_case[{i:05d}-{'x' * 165}]" for i in range(12513)]
    nodes.append("tests/test_source_ingress.py::test_linux")
    value = _receipt("linux", "a", nodes)
    root = tmp_path / "costflow-lane-a-linux"
    _save(root, value)
    stdout = ("collection diagnostic before\n" + "\n".join(reversed(sorted(nodes)))
              + "\ncollection diagnostic after\n").encode()
    (root / "collection.stdout.txt").write_bytes(stdout)
    (root / "selected-nodeids.txt").write_bytes(report._node_bytes(value["selected_nodeids"]))
    (root / "failure.log").write_bytes(b"Original failure with full stack\n" * 300)
    original = {p.relative_to(tmp_path).as_posix(): p.read_bytes()
                for p in root.rglob("*") if p.is_file()}
    assert sum(map(len, original.values())) > 5 * 1024 * 1024
    destination = tmp_path / "staged"
    result = report.stage_report("linux", tmp_path, destination)
    metrics = _metrics(capsys)
    assert metrics["inventory_complete"] and metrics["status"] == "passed"
    assert metrics["input_bytes"] == sum(map(len, original.values()))
    assert metrics["raw_byte_cap"] == 4194304
    assert result["bytes"] <= 4194304 and result["files"] <= 256
    assert not any(metrics["exceeded_flags"].values())
    assert sum(metrics["category_bytes"].values()) == metrics["input_bytes"]
    assert sum(metrics["packed_category_bytes"].values()) == result["bytes"]
    for name, raw in original.items():
        assert (tmp_path / name).read_bytes() == raw
        if name.endswith(("collection.stdout.txt", "selected-nodeids.txt")):
            assert report.reconstruct_report_file(destination, name) == raw
        else:
            assert (destination / name).read_bytes() == raw
    assert (destination / "costflow-lane-a-linux/collection.stdout.txt").read_bytes() == (
        b"collection diagnostic before\ncollection diagnostic after\n")
    assert report.read_partition(destination / "costflow-lane-a-linux/partition.json") == {
        **value, "schema": report.NODE_SCHEMA}
    archive = tmp_path / "report.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as package:
        for file in destination.rglob("*"):
            if file.is_file():
                package.write(file, file.relative_to(destination).as_posix())
    assert archive.stat().st_size <= 5 * 1024 * 1024
    with zipfile.ZipFile(archive) as package:
        assert package.testzip() is None
        package.extractall(tmp_path / "download")
    assert report.reconstruct_report_file(
        tmp_path / "download", "costflow-lane-a-linux/collection.stdout.txt") == stdout


def _b_report(tmp_path):
    nodes = ["tests/test_one.py::test_a[中文]", "tests/test_two.py::test_b"]
    root = tmp_path / "costflow-lane-b"
    value = _receipt("windows", "b", nodes)
    _save(root, value)
    lane = root / "lane-b"
    lane.mkdir()
    (root / "selected-nodeids.txt").write_bytes(report._node_bytes(nodes).replace(b"\n", b"\r\n"))
    (lane / "selected-nodeids.txt").write_bytes(report._node_bytes(nodes))
    (lane / "collected-nodeids.json").write_bytes(
        (json.dumps(nodes, ensure_ascii=False, indent=2) + "\n").encode())
    (lane / "pytest.stdout.txt").write_bytes(
        (nodes[1] + "\r\nwarning\r\n" + nodes[0] + "\nFULL FAILURE\ntraceback\n").encode())
    shards = []
    for index, node in enumerate(nodes, 1):
        (lane / f"shard-{index:02d}-nodeids.txt").write_bytes(report._node_bytes([node]))
        junit = lane / f"shard-{index:02d}-test.junit.xml"
        junit.write_bytes(
            b'<testsuites><testsuite tests="1" failures="1" errors="0" skipped="0">'
            b'<testcase name="full"><failure message="original">FULL STACK\nline two</failure>'
            b'<system-out>non-node diagnostic</system-out></testcase></testsuite></testsuites>')
        shards.append(junit)
    _merge_junit_reports(shards, lane / "pytest.junit.xml")
    return root


@pytest.fixture(params=["\n", "\r\n"], ids=["lf-text-path", "crlf-text-path"])
def junit_text_path_newline(request, monkeypatch):
    # Exercise the real stdlib writer with either filesystem text newline policy.
    # Only opening text output changes; serialization, equality and hashes do not.
    real_open = open

    def text_path_open(path, mode="r", **kwargs):
        if mode == "w":
            kwargs["newline"] = request.param
        return real_open(path, mode, **kwargs)

    monkeypatch.setattr(ET, "open", text_path_open, raising=False)


def test_b_shards_stdout_and_selections_restore_byte_for_byte(tmp_path, junit_text_path_newline):
    root = _b_report(tmp_path)
    originals = {p.relative_to(tmp_path).as_posix(): p.read_bytes()
                 for p in root.rglob("*") if p.is_file()}
    destination = tmp_path / "staged"
    report.stage_report("windows", tmp_path, destination)
    manifest = json.loads((destination / "report-references.json").read_bytes())
    assert len(manifest["files"]) == 7
    for name, raw in originals.items():
        assert (tmp_path / name).read_bytes() == raw
        if name in manifest["files"]:
            assert report.reconstruct_report_file(destination, name) == raw
        else:
            assert (destination / name).read_bytes() == raw
    assert (destination / "costflow-lane-b/lane-b/pytest.stdout.txt").read_bytes() == (
        b"warning\r\nFULL FAILURE\ntraceback\n")
    assert not (destination / "costflow-lane-b/lane-b/pytest.junit.xml").exists()
    assert len(list(destination.rglob("shard-*.junit.xml"))) == 2


@pytest.mark.parametrize("defect", ["canonical", "diagnostic", "shard", "recipe_hash", "recipe_index",
                                   "junit_recipe_hash", "junit_recipe_bytes", "junit_shard_hash"])
def test_reconstruction_rejects_tampering(tmp_path, defect, junit_text_path_newline):
    _b_report(tmp_path)
    destination = tmp_path / "staged"
    report.stage_report("windows", tmp_path, destination)
    target = "costflow-lane-b/lane-b/pytest.stdout.txt"
    if defect in {"canonical", "diagnostic", "shard"}:
        name = {"canonical": "costflow-lane-b/nodeids.txt", "diagnostic": target,
                "shard": "costflow-lane-b/lane-b/shard-01-test.junit.xml"}[defect]
        path = destination / name
        path.write_bytes(path.read_bytes() + b"tamper")
        if defect == "shard":
            target = "costflow-lane-b/lane-b/pytest.junit.xml"
    else:
        if defect.startswith("junit_"):
            target = "costflow-lane-b/lane-b/pytest.junit.xml"
        path = destination / "report-references.json"
        manifest = json.loads(path.read_bytes())
        recipe = manifest["files"][target]
        if defect in {"recipe_hash", "junit_recipe_hash"}:
            recipe["sha256"] = "0" * 64
        elif defect == "junit_recipe_bytes":
            recipe["bytes"] += 1
        elif defect == "junit_shard_hash":
            recipe["shards"][0]["sha256"] = "0" * 64
        else:
            recipe["nodes"][0][1] = 0
        path.write_text(json.dumps(manifest))
    with pytest.raises(AssertionError):
        report.reconstruct_report_file(destination, target)


def test_merged_junit_keeps_unicode_outcomes_counts_and_exact_nodes(tmp_path, junit_text_path_newline):
    nodes = ["tests/test_one.py::test_a[中文::nested]",
             "tests/test_two.py::TestSuite::test_b", "tests/test_three.py::test_c"]
    identities = [("tests.test_one", "test_a[中文::nested]"),
                  ("tests.test_two.TestSuite", "test_b"), ("tests.test_three", "test_c")]
    root = tmp_path / "costflow-lane-b"
    _save(root, _receipt("windows", "b", nodes))
    lane = root / "lane-b"
    lane.mkdir()
    paths, expected = [], []
    for index, (outcome, identity) in enumerate(zip(("failure", "error", "skipped"), identities, strict=True)):
        suite = ET.Element("testsuite", name=f"分片-{index}", tests="1",
                           failures=str(int(outcome == "failure")),
                           errors=str(int(outcome == "error")), skipped=str(int(outcome == "skipped")))
        case = ET.SubElement(suite, "testcase", classname=identity[0], name=identity[1])
        ET.SubElement(case, outcome, message="原始\r\nmessage").text = "FULL 中文 STACK\r\nline two\nline three"
        ET.SubElement(case, "system-out").text = "原始 stdout\r\nlast line\n"
        ET.SubElement(suite, "system-err").text = "原始 stderr\nlast line\n"
        source = suite
        if index:
            source = ET.Element("testsuites")
            source.append(suite)
        path = lane / f"shard-{index:02d}-test.junit.xml"
        path.write_bytes(ET.tostring(source, encoding="utf-8", xml_declaration=True))
        paths.append(path)
        parsed = ET.parse(path).getroot()
        expected.append(parsed if parsed.tag == "testsuite" else parsed.find("testsuite"))
    originals = [path.read_bytes() for path in paths]
    merged = lane / "pytest.junit.xml"
    _merge_junit_reports(paths, merged)
    raw = merged.read_bytes()
    assert b"\r\n" not in raw and "中文".encode() in raw
    assert raw == report._merged_junit(originals)
    actual = ET.fromstring(raw)
    assert actual.attrib == {"tests": "3", "failures": "1", "errors": "1", "skipped": "1"}
    for suite, original in zip(actual, expected, strict=True):
        assert suite.attrib == original.attrib
        assert suite.find("system-err").text == original.find("system-err").text
        case, original_case = suite.find("testcase"), original.find("testcase")
        assert case.attrib == original_case.attrib
        assert [(child.tag, child.attrib, child.text) for child in case] == [
            (child.tag, child.attrib, child.text) for child in original_case]
    checks = junit_coverage_checks(merged, nodes, allowed_skips=frozenset({nodes[-1]}))
    assert all(value for key, value in checks.items()
               if key not in {"no_suite_failures_or_errors", "no_child_failures_or_errors"})
    assert not checks["no_suite_failures_or_errors"] and not checks["no_child_failures_or_errors"]
    destination = tmp_path / "staged"
    report.stage_report("windows", tmp_path, destination)
    name = "costflow-lane-b/lane-b/pytest.junit.xml"
    assert report.reconstruct_report_file(destination, name) == raw
    assert merged.read_bytes() == raw
    assert [path.read_bytes() for path in paths] == originals
    assert [(destination / path.relative_to(tmp_path)).read_bytes() for path in paths] == originals


@pytest.mark.parametrize("variant", ["crlf", "declaration", "diagnostic"])
def test_noncanonical_merged_junit_is_retained_verbatim(tmp_path, variant):
    root = _b_report(tmp_path)
    merged = root / "lane-b/pytest.junit.xml"
    raw = merged.read_bytes()
    if variant == "crlf":
        raw = raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    elif variant == "declaration":
        raw = raw.removeprefix(b"<?xml version='1.0' encoding='utf-8'?>\n")
    else:
        raw = raw.replace(b"</testsuite>", b"<system-err>extra original diagnostic</system-err></testsuite>", 1)
    merged.write_bytes(raw)
    shards = sorted((root / "lane-b").glob("shard-*.junit.xml"))
    assert raw != report._merged_junit(path.read_bytes() for path in shards)
    destination = tmp_path / "staged"
    report.stage_report("windows", tmp_path, destination)
    name = "costflow-lane-b/lane-b/pytest.junit.xml"
    manifest = json.loads((destination / "report-references.json").read_bytes())
    assert name not in manifest["files"]
    assert (destination / name).read_bytes() == merged.read_bytes() == raw
    with pytest.raises(KeyError):
        report.reconstruct_report_file(destination, name)


def _full_set(tmp_path, compact=True):
    collections = {
        "a": ["tests/test_parameterized.py::test_a", "tests/test_source_ingress.py::test_linux"],
        "b": ["tests/test_one.py::test_b"],
        "c": ["tests/test_project_navigation_postgres.py::test_qt",
              "tests/test_source_inventory_cold.py::test_server",
              "tests/test_publication_flow_identity_postgres.py::test_publication"],
    }
    paths = []
    for lane, nodes in collections.items():
        for platform in ("windows", "linux"):
            parts = ("server", "publication") if (platform, lane) == ("linux", "c") else ("whole",)
            for part in parts:
                collection = [n for n in nodes if platform == "linux"
                              or n.split("::", 1)[0] not in report.LINUX_OWNER_MODULES]
                value = _receipt(platform, lane, collection, part)
                root = tmp_path / f"{platform}-{lane}-{part}"
                path = _save(root, value)
                if not compact:
                    path.write_text(json.dumps(value))
                paths.append(path)
    return paths


@pytest.mark.parametrize("compact", [False, True])
def test_old_and_compact_receipts_keep_original_seven_job_union(tmp_path, compact):
    report.verify(_full_set(tmp_path, compact))


@pytest.mark.parametrize("defect", ["canonical", "count", "selected_hash", "selector", "path",
                                   "candidate", "locks", "failed", "missing", "duplicate"])
def test_compact_union_never_grants_false_qualification(tmp_path, defect):
    paths = _full_set(tmp_path)
    path = paths[-1]
    value = json.loads(path.read_bytes())
    if defect == "canonical":
        (path.parent / "nodeids.txt").write_bytes(b"tamper\n")
    elif defect == "count":
        value["all_nodeids"]["count"] += 1
    elif defect == "selected_hash":
        value["selected_nodeids"]["sha256"] = "0" * 64
    elif defect == "selector":
        value["selected_nodeids"]["selector"] = "all"
    elif defect == "path":
        value["all_nodeids"]["path"] = "../nodeids.txt"
    elif defect == "candidate":
        value["source_commit"] = "f" * 40
    elif defect == "locks":
        value["environment"]["lock_sha256"]["cloud-dev.lock"] = "e" * 64
    elif defect == "failed":
        value["passed"] = False
    elif defect == "missing":
        paths.pop()
    else:
        paths.append(path)
    path.write_text(json.dumps(value))
    with pytest.raises(AssertionError):
        report.verify(paths)


@pytest.mark.parametrize("defect", ["bytes", "files", "entries"])
def test_failure_always_prints_safe_counts_and_completeness(tmp_path, capsys, defect):
    root = tmp_path / "costflow-c-linux"
    root.mkdir()
    if defect == "bytes":
        (root / "private-param.log").write_bytes(b"x" * 4194305)
    elif defect == "files":
        for index in range(257):
            (root / f"private-param-{index}.log").write_bytes(b"x")
    else:
        for index in range(513):
            (root / f"private-param-{index}").mkdir()
    with pytest.raises(ValueError):
        report.stage_report("linux", tmp_path, tmp_path / "staged")
    output = capsys.readouterr().out
    assert str(tmp_path) not in output and "private-param" not in output
    metrics = json.loads(output.splitlines()[-1])
    assert metrics["status"] == "failed" and metrics["exceeded_flags"][defect]
    assert metrics["inventory_complete"] is (defect != "entries")
    assert metrics["entry_cap"] == 512 and metrics["file_cap"] == 256
    assert not (tmp_path / "staged").exists()
    if defect == "bytes":
        assert metrics["input_files"] == 1 and metrics["input_bytes"] == 4194305
        assert metrics["category_bytes"]["diagnostics"] == 4194305


def test_packed_report_still_refuses_byte_cap_and_preserves_nonduplicates(tmp_path, monkeypatch, capsys):
    root = _b_report(tmp_path)
    # An unrelated list and a partial/malformed JUnit remain verbatim evidence.
    (root / "unexpected-nodeids.txt").write_bytes(b"not a duplicate\n")
    (root / "lane-b/pytest.junit.xml").write_bytes(b"original partial failure JUnit")
    raw = {p.relative_to(tmp_path).as_posix(): p.read_bytes()
           for p in root.rglob("*") if p.is_file()}
    packed = report._compact_report(raw)
    assert packed["costflow-lane-b/unexpected-nodeids.txt"] == b"not a duplicate\n"
    assert packed["costflow-lane-b/lane-b/pytest.junit.xml"] == b"original partial failure JUnit"
    monkeypatch.setitem(report.REPORT_LIMITS, "windows", 1024 * 1024 + sum(map(len, packed.values())) - 1)
    with pytest.raises(ValueError, match="cap"):
        report.stage_report("windows", tmp_path, tmp_path / "staged")
    assert _metrics(capsys)["exceeded_flags"]["bytes"]
    assert not (tmp_path / "staged").exists()
    assert all((tmp_path / name).read_bytes() == data for name, data in raw.items())


def test_changed_omitted_original_is_rejected_before_snapshot(tmp_path, monkeypatch, capsys):
    root = _b_report(tmp_path)
    compact = report._compact_report

    def changed(files, **kwargs):
        packed = compact(files, **kwargs)
        (root / "selected-nodeids.txt").write_bytes(b"changed")
        return packed

    monkeypatch.setattr(report, "_compact_report", changed)
    with pytest.raises(ValueError, match="changed"):
        report.stage_report("windows", tmp_path, tmp_path / "staged")
    assert _metrics(capsys)["status"] == "failed"
    assert not (tmp_path / "staged").exists()


@pytest.mark.parametrize("success", [False, True])
def test_collection_arguments_and_failure_diagnostics_remain_supported(tmp_path, monkeypatch, success):
    nodes = ["tests/test_parameterized.py::test_b", "tests/test_parameterized.py::test_a"]
    stdout = "\n".join(nodes) + "\noriginal collection warning\n"
    calls = []

    def collect(args, **kwargs):
        calls.append(args)
        assert kwargs["capture_output"] and "--strict-markers" in args
        return subprocess.CompletedProcess(args, 0 if success else 2, stdout, "FULL original error\n")

    monkeypatch.setattr(report.subprocess, "run", collect)
    monkeypatch.setattr(report, "git", lambda *args: "" if args[0] == "status" else "a" * 40)
    output = tmp_path / "output"
    assert report.run_partition("windows", output, collect_only=True, lane="b") == (0 if success else 2)
    assert len(calls) == 1 and calls[0][-1] == "gate_b and not performance_experiment"
    assert (output / "collection.stdout.txt").read_text() == stdout
    assert (output / "collection.stderr.txt").read_text() == "FULL original error\n"
    if success:
        value = report.read_partition(output / "partition.json")
        assert value["all_nodeids"] == sorted(nodes) == value["selected_nodeids"]
        assert not value["executed"] and not value["passed"]
    else:
        assert not (output / "partition.json").exists()


def test_current_artifact_download_layout_still_verifies_seven_receipts(tmp_path):
    paths = _full_set(tmp_path / "fixtures")
    receipts = [report.read_partition(path) for path in paths]
    downloaded = []
    for platform, lane, part in (("windows", "a", "whole"), ("windows", "b", "whole"),
                                 ("windows", "c", "whole"), ("linux", "c", "server"),
                                 ("linux", "c", "publication")):
        root = tmp_path / f"runner-{platform}-{lane}-{part}"
        jobs = [r for r in receipts if r["platform"] == platform
                and ((r["lane"], r["partition"]) == (lane, part)
                     or (platform, part) == ("linux", "server") and r["lane"] in {"a", "b"})]
        for value in jobs:
            name = (f"costflow-c-{platform}" if value["lane"] == "c" else
                    f"costflow-lane-{value['lane']}" + ("-linux" if platform == "linux" else ""))
            _save(root / name, value)
            (root / name / "selected-nodeids.txt").write_bytes(report._node_bytes(value["selected_nodeids"]))
            (root / name / "collection.stdout.txt").write_bytes(report._node_bytes(value["all_nodeids"]))
        destination = root / "download"
        report.stage_report(platform, root, destination)
        for value in jobs:
            name = ("" if platform == "linux" and value["lane"] == "c" else
                    f"costflow-c-{platform}/" if value["lane"] == "c" else
                    f"costflow-lane-{value['lane']}" + ("-linux/" if platform == "linux" else "/"))
            downloaded.append(destination / name / "partition.json")
    report.verify(downloaded)


def test_cli_failure_has_counters_and_no_path_or_parameter_traceback(tmp_path):
    root = tmp_path / "private-absolute-path"
    source = root / "costflow-c-linux"
    source.mkdir(parents=True)
    (source / ".private-parameter").touch()
    result = subprocess.run(
        [sys.executable, "-B", report.__file__, "--stage-report", "--platform", "linux",
         "--report-root", str(root), "--output", str(root / "staged")],
        text=True, capture_output=True, check=False)
    assert result.returncode == 1
    metrics = json.loads(result.stdout.splitlines()[-1])
    assert metrics["status"] == "failed" and not metrics["inventory_complete"]
    assert str(root) not in result.stdout + result.stderr
    assert "private-parameter" not in result.stdout + result.stderr
    assert result.stderr == "CI report staging failed; nothing is uploaded\n"


@pytest.mark.parametrize("name", ["C:outside", "D:outside", "C:", "C:/outside",
                                  "folder/file:stream", "folder/C:outside"])
def test_report_reference_rejects_windows_drive_and_colon_syntax(tmp_path, name):
    # Pure path semantics only: this does not claim a native Windows reproduction.
    if name in {"C:outside", "D:outside"}:
        windows = PureWindowsPath(name)
        assert windows.drive and not windows.is_absolute()
    with pytest.raises(ValueError, match="Unsafe CI report reference"):
        report._report_file(tmp_path, name)


@pytest.mark.parametrize("name", ["nodeids.txt", "report-references.json",
                                  "costflow-lane-b/lane-b/shard-01-test.junit.xml"])
def test_report_reference_keeps_legal_paths_and_bytes(tmp_path, name):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"original report bytes")
    reference = report._report_file(tmp_path, name)
    assert reference == path and reference.read_bytes() == b"original report bytes"
    assert reference.resolve().is_relative_to(tmp_path.resolve())


def test_report_reference_rejects_resolved_escape(tmp_path, monkeypatch):
    path = tmp_path / "nodeids.txt"
    path.write_bytes(b"original report bytes")
    resolve = Path.resolve

    def escaped(self, *args, **kwargs):
        return tmp_path.parent / "outside" if self == path else resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", escaped)
    with pytest.raises(ValueError, match="escapes report root"):
        report._report_file(tmp_path, "nodeids.txt")
