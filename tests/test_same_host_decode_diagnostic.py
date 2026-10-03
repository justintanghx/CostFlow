import copy
import hashlib
import io
import json
import os
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import ops_backup_daily_diagnostics as daily
from scripts import phase9_local_dump_restore as mod

MIB = 1024**2
PAYLOAD = b"PGDMP-synthetic-prefix-not-an-actual-archive"


def private_json(path, record):
    path.write_text(json.dumps(record))
    path.chmod(0o600)
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def inputs(monkeypatch):
    # A private sibling keeps the real no-follow ancestor checks testable
    # without requiring another worker's owner-delivery directory.
    state = Path(tempfile.mkdtemp(prefix="costflow-synthetic-decode-", dir=mod.ROOT.parent))
    source_dir = state / "daily"
    source_dir.mkdir(mode=0o700)
    now = datetime.now(UTC)
    source_name = daily.allowed_names(now)[0]
    source = source_dir / source_name
    compressed = subprocess.run(["/usr/bin/zstd", "--compress", "--stdout", "--quiet"], input=PAYLOAD,
                                capture_output=True, check=True, timeout=5).stdout
    source.write_bytes(compressed)
    source.chmod(0o644)
    source_sha = hashlib.sha256(compressed).hexdigest()
    precheck = {"schema": "costflow.backup_daily_diagnostic.v1", "observed_at": now.isoformat(), "restore_admitted": False,
        "daily": {"status": "diagnostic_observation", "restore_admitted": False,
            "path_binding": "full_parent_directory_and_allowlisted_names_revalidated",
            "selected": {"status": "hash_observation", "stat_unchanged": True, "sha256": source_sha,
                         "bytes": len(compressed), "name": source_name, "format": "zstd_magic"}},
        "host_resources": {"schema": "costflow.same_host_restore_resource_observation.v1", "status": "resource_observation",
            "root": {"available_bytes": 8 * 1024**3}, "memory_bytes": {"MemAvailable": 3 * 1024**3, "SwapFree": MIB}}}
    precheck_path = state / "precheck.json"
    budget = {"schema": "costflow.same_host_decode_budget.v1", "instance_id": "lhins-aj1j9uqu",
        "accepted_decision_reference": "synthetic-decode-budget", "precheck_sha256": private_json(precheck_path, precheck),
        "source_dump_name": source_name, "source_dump_sha256": source_sha, "source_bytes": len(compressed),
        "decoder_sha256": hashlib.sha256(Path("/usr/bin/zstd").read_bytes()).hexdigest(), "maximum_decoded_bytes": MIB,
        "timeout_seconds": 5, "production_memory_reserve_bytes": 512 * MIB, "helper_memory_reserve_bytes": 128 * MIB,
        "production_root_reserve_bytes": 512 * MIB, "additional_root_peak_bytes": 5 * MIB, "swap_free_floor_bytes": MIB}
    budget_path = state / "budget.json"
    budget_sha = private_json(budget_path, budget)
    monkeypatch.setattr(mod, "DIAGNOSTIC_STATE", state)
    monkeypatch.setattr(daily, "COMPONENTS", tuple(source_dir.parts[1:]))
    monkeypatch.setattr(mod, "_diagnostic_capacity", lambda: (3 * 1024**3, 8 * 1024**3, MIB))
    storage_check = getattr(mod, "_diagnostic_storage_binding", None)
    monkeypatch.setattr(mod, "_diagnostic_storage_binding", lambda **_: (("synthetic-root", 1, 1),), raising=False)
    original_stat, original_fstat, original_open = os.stat, os.fstat, os.open
    fixture_uid = os.getuid()
    executor_root_uid = original_stat("/").st_uid

    def as_root(info):
        values = {key: getattr(info, key) for key in dir(info) if key.startswith("st_")}
        if info.st_uid in (fixture_uid, executor_root_uid):
            values["st_uid"] = 0
        return SimpleNamespace(**values)

    def open_file(name, flags, *args, **kwargs):
        # This executor owns fixture files but not its public zstd binary.
        # Remove NOATIME only for that synthetic binary read; this does not
        # qualify production root/FOWNER or the host's executable identity.
        if name in ("zstd", "/usr/bin/zstd"):
            flags &= ~os.O_NOATIME
        return original_open(name, flags, *args, **kwargs)

    monkeypatch.setattr(mod.os, "stat", lambda *a, **kw: as_root(original_stat(*a, **kw)))
    monkeypatch.setattr(mod.os, "fstat", lambda *a, **kw: as_root(original_fstat(*a, **kw)))
    monkeypatch.setattr(mod.os, "getuid", lambda: 0)
    monkeypatch.setattr(mod.os, "geteuid", lambda: 0)
    monkeypatch.setattr(mod.os, "open", open_file)
    return dict(state=state, source=source, budget=budget, budget_path=budget_path,
                budget_sha=budget_sha, precheck=precheck, precheck_path=precheck_path, storage_check=storage_check)


def run(inputs, *, apply=True, name="result.json"):
    stdout = io.StringIO()
    argv = ["--same-host-decode", "--budget-json", str(inputs["budget_path"]), "--expected-budget-sha256", inputs["budget_sha"],
            "--precheck-json", str(inputs["precheck_path"]), "--json-out", str(inputs["state"] / name)]
    if apply:
        argv.append("--apply")
    code = mod.main(argv, stdout=stdout)
    return code, json.loads(stdout.getvalue())


def test_plan_does_not_read_source_binary_or_create_decode_attempt(inputs, monkeypatch):
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *_a, **_kw: pytest.fail("plan executes no decoder"))
    code, record = run(inputs, apply=False)
    assert code == 0 and record["status"] == "planned" and record["restore_admitted"] is False
    assert not list(inputs["state"].glob("decoded-*")) and not list(inputs["state"].glob("decode-attempt-*"))


def test_actual_local_zstd_stream_hard_limits_private_binding_and_no_repeat(inputs):
    code, record = run(inputs)
    assert code == 0 and record["status"] == "decoded_source_bound", record
    decoded = inputs["state"] / record["decoded_basename"]
    assert decoded.read_bytes() == PAYLOAD and decoded.stat().st_mode & 0o777 == 0o600
    assert record["decoded_sha256"] == hashlib.sha256(PAYLOAD).hexdigest()
    assert record["decoded_bytes"] == len(PAYLOAD) and record["archive_readability_qualified"] is False
    assert record["container_or_database_created"] is False and "synthetic-prefix" not in json.dumps(record)
    assert run(inputs, name="second.json")[0] == 2


def test_invalid_synthetic_frame_records_real_decoder_exit_stderr_and_internal_stage(inputs):
    raw = b"\x28\xb5\x2f\xfd-invalid-synthetic-zstd-frame"
    inputs["source"].write_bytes(raw)
    source_sha = hashlib.sha256(raw).hexdigest()
    inputs["precheck"]["daily"]["selected"].update(sha256=source_sha, bytes=len(raw))
    inputs["budget"].update(source_dump_sha256=source_sha, source_bytes=len(raw),
        precheck_sha256=private_json(inputs["precheck_path"], inputs["precheck"]))
    inputs["budget_sha"] = private_json(inputs["budget_path"], inputs["budget"])
    observed = []
    stdout = io.StringIO()
    code = mod.main(["--same-host-decode", "--budget-json", str(inputs["budget_path"]),
        "--expected-budget-sha256", inputs["budget_sha"], "--precheck-json", str(inputs["precheck_path"]),
        "--json-out", str(inputs["state"] / "invalid-result.json"), "--apply"], stdout=stdout,
        synthetic_decode_observer=lambda **facts: observed.append(facts))
    result = json.loads(stdout.getvalue())
    assert code == 2 and result["failure_stage"] == "decode_process"
    assert result["exception_type"] == "RestoreFailure" and result["errno"] is None
    assert result["cleanup"] == "owned_partial_removed"
    assert observed[0]["returncode"] != 0 and observed[0]["stderr"]
    assert len(observed[0]["stderr"]) <= 4096 and b"invalid-synthetic" not in observed[0]["stderr"]


def test_unbudgeted_decode_state_filesystem_blocks_before_partial_creation(inputs, monkeypatch):
    monkeypatch.setattr(mod, "_diagnostic_storage_binding", inputs['storage_check'])
    original_stat = mod.os.stat

    def other_filesystem(path, *args, **kwargs):
        info = original_stat(path, *args, **kwargs)
        if Path(path) == inputs['state']:
            facts = {key: getattr(info, key) for key in dir(info) if key.startswith('st_')}
            facts['st_dev'] = original_stat('/').st_dev + 1
            return SimpleNamespace(**facts)
        return info

    monkeypatch.setattr(mod.os, 'stat', other_filesystem)
    code, record = run(inputs)
    assert code == 2 and record['error_code'] == 'diagnostic_storage_not_bound_to_root_budget'
    assert not list(inputs['state'].glob('decoded-*'))


@pytest.mark.parametrize("change", [{"maximum_decoded_bytes": True}, {"additional_root_peak_bytes": 1},
    {"helper_memory_reserve_bytes": 0}, {"decoder_sha256": None}, {"source_dump_name": "../../private"},
    {"maximum_decoded_bytes": 4 * 1024**3 + 1}, {"timeout_seconds": 181}, {"accepted_decision_reference": None}])
def test_incomplete_or_unbound_decode_budget_blocks(inputs, change):
    budget = copy.deepcopy(inputs["budget"])
    budget.update(change)
    with pytest.raises(mod.RestoreFailure, match="budget_or_precheck"):
        mod._decode_budget(budget, inputs["precheck"], now=datetime.now(UTC))


def test_stale_or_failed_precheck_cannot_admit_decoder(inputs):
    stale = copy.deepcopy(inputs["precheck"])
    stale["observed_at"] = (datetime.now(UTC) - timedelta(minutes=6)).isoformat()
    with pytest.raises(mod.RestoreFailure):
        mod._decode_budget(inputs["budget"], stale, now=datetime.now(UTC))
    stale["observed_at"] = datetime.now(UTC).isoformat()
    stale["daily"]["status"] = "partial_observation"
    with pytest.raises(mod.RestoreFailure):
        mod._decode_budget(inputs["budget"], stale, now=datetime.now(UTC))


@pytest.mark.parametrize("change", ["marker", "source", "reserve", "decoder_identity", "decoded_limit"])
def test_apply_rejects_change_or_limit_and_cleans_only_new_partial(inputs, monkeypatch, change):
    if change == "marker":
        inputs["source"].with_name(inputs["source"].name + ".tmp").write_bytes(b"unfinished")
    elif change == "source":
        inputs["source"].write_bytes(b"PRIVATE-invalid-zstd")
    elif change == "reserve":
        monkeypatch.setattr(mod, "_diagnostic_capacity", lambda: (MIB, MIB, 0))
    else:
        inputs["budget"]["decoder_sha256" if change == "decoder_identity" else "maximum_decoded_bytes"] = "0" * 64 if change == "decoder_identity" else 8
        inputs["budget_sha"] = private_json(inputs["budget_path"], inputs["budget"])
    code, record = run(inputs)
    assert code == 2 and record["status"] == "blocked" and "PRIVATE" not in json.dumps(record)
    assert not list(inputs["state"].glob("decoded-*"))
    if change == "decoded_limit":
        assert record["cleanup"] == "owned_partial_removed"


def test_real_decoder_process_wall_timeout_kills_child(inputs):
    script = inputs["state"] / "synthetic-slow-decoder"
    script.write_text("#!/usr/bin/python3\nimport time\ntime.sleep(5)\n")
    script.chmod(0o700)
    source = os.open(inputs["source"], os.O_RDONLY)
    binary = os.open(script, os.O_RDONLY)
    output = os.open(inputs["state"] / "timeout-output", os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with pytest.raises(mod.RestoreFailure, match="decode_timeout"):
            mod._bounded_decode(source, output, binary_fd=binary, maximum_bytes=MIB, timeout=1, check_capacity=lambda: None)
    finally:
        for fd in (source, binary, output):
            os.close(fd)
