"""Path/identity unit cases use a modeled root namespace, not native PG proof."""

import copy
import errno
import hashlib
import io
import json
import os
import stat
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import ops_backup_daily_diagnostics as daily
from scripts import phase9_local_dump_restore as restore
from tests import synthetic_recovery_paths as paths


@pytest.fixture
def namespace(tmp_path, monkeypatch):
    candidates = (tmp_path / "srv", tmp_path / "var-lib")
    for candidate in candidates:
        candidate.mkdir(mode=0o755)
    monkeypatch.setattr(paths, "CANDIDATES", candidates)
    original_stat, original_fstat = os.stat, os.fstat
    root_device = original_stat("/").st_dev
    different_device = set()

    def root_info(info, name):
        facts = {key: getattr(info, key) for key in dir(info) if key.startswith("st_")}
        facts["st_uid"] = 0
        facts["st_dev"] = root_device + 1 if Path(name) in different_device else root_device
        # The unit executor's /tmp is represented as a safe root ancestor;
        # the separate cached root-container evidence uses no such mapping.
        if str(name) == "/tmp":
            facts["st_mode"] = stat.S_IFDIR | 0o755
        return SimpleNamespace(**facts)

    monkeypatch.setattr(paths.os, "stat", lambda name, *a, **kw: root_info(original_stat(name, *a, **kw),
        os.readlink(f"/proc/self/fd/{kw['dir_fd']}") + "/" + str(name) if "dir_fd" in kw else name))
    monkeypatch.setattr(paths.os, "fstat", lambda fd: root_info(original_fstat(fd), os.readlink(f"/proc/self/fd/{fd}")))
    monkeypatch.setattr(paths.os, "getuid", lambda: 0)
    monkeypatch.setattr(paths.os, "geteuid", lambda: 0)
    return candidates, different_device


def create():
    return paths.FixturePaths.create(lambda *_: None)


def test_measured_parent_private_unique_children_and_unchanged_existing_modes(namespace):
    candidates, _ = namespace
    before = [candidate.stat().st_mode for candidate in candidates]
    first, second = create(), create()
    assert first.root.parent == candidates[0] and first.root != second.root
    assert first.state.stat().st_mode & 0o777 == first.source.stat().st_mode & 0o777 == 0o700
    assert before == [candidate.stat().st_mode for candidate in candidates]
    assert first.record()["production_paths_qualified"] is False
    first.recheck()


def test_world_writable_candidate_is_rejected_and_safe_fallback_is_measured(namespace):
    candidates, _ = namespace
    candidates[0].chmod(0o777)
    binding = create()
    assert binding.root.parent == candidates[1]
    assert binding.record()["rejected_parents"][0]["error_code"] == "ci_fixture_ancestor_owner_or_permissions"
    assert candidates[0].stat().st_mode & 0o777 == 0o777


@pytest.mark.parametrize("unsafe", ["permissions", "filesystem", "symlink", "missing"])
def test_no_safe_existing_parent_blocks_without_creating_run_root(namespace, unsafe):
    candidates, different_device = namespace
    for candidate in candidates:
        if unsafe == "permissions":
            candidate.chmod(0o777)
        elif unsafe == "filesystem":
            different_device.add(candidate)
        elif unsafe == "missing":
            candidate.rmdir()
        else:
            candidate.rmdir()
            candidate.symlink_to(candidate.parent, target_is_directory=True)
    with pytest.raises(paths.FixturePathRejected, match="ci_fixture_no_safe_existing_parent"):
        create()
    assert not list(candidates[0].parent.glob(paths.PREFIX + "*"))


@pytest.mark.parametrize("change", ["root_permissions", "state_permissions", "ancestor_permissions", "state_device", "root_inode"])
def test_binding_rechecks_every_ancestor_device_mode_and_inode(namespace, change):
    candidates, different_device = namespace
    binding = create()
    if change == "root_permissions":
        binding.root.chmod(0o755)
    elif change == "state_permissions":
        binding.state.chmod(0o755)
    elif change == "ancestor_permissions":
        candidates[0].chmod(0o777)
    elif change == "state_device":
        different_device.add(binding.state)
    else:
        binding.root.rename(binding.root.with_name(binding.root.name + "-retained"))
        binding.root.mkdir(mode=0o700)
        binding.state.mkdir(mode=0o700)
        binding.source.mkdir(mode=0o700)
    with pytest.raises(paths.FixturePathRejected):
        binding.recheck()


def test_child_attaches_same_measured_record_and_scoped_constants_preserve_real_functions(namespace):
    binding = create()
    attached = paths.FixturePaths.attach(binding.record())
    initial = (restore.DIAGNOSTIC_STATE, daily.COMPONENTS, restore.main, daily.open_directory, daily.diagnose)
    with attached.bind(restore, daily):
        assert restore.DIAGNOSTIC_STATE == binding.state and daily.COMPONENTS == binding.source.parts[1:]
        assert (restore.main, daily.open_directory, daily.diagnose) == initial[2:]
        fd, observed = daily.open_directory()
        os.close(fd)
        assert observed[-1][:2] == (binding.source.stat().st_dev, binding.source.stat().st_ino)
    assert (restore.DIAGNOSTIC_STATE, daily.COMPONENTS, restore.main, daily.open_directory, daily.diagnose) == initial


def test_binding_restores_production_defaults_even_after_failure(namespace):
    binding = create()
    with pytest.raises(RuntimeError), binding.bind(restore, daily):
        raise RuntimeError("synthetic failure")
    assert restore.DIAGNOSTIC_STATE == paths.PRODUCTION_STATE and daily.COMPONENTS == paths.PRODUCTION_COMPONENTS


@pytest.mark.parametrize("change", ["state", "source", "root", "inode", "production_claim"])
def test_child_rejects_unbound_or_production_paths(namespace, change):
    binding = create()
    record = copy.deepcopy(binding.record())
    if change == "production_claim":
        record["production_paths_qualified"] = True
    elif change == "root":
        record["root"] = "/opt/costflow"
    elif change == "inode":
        record["chains"]["root"][-1][2] += 1
    else:
        record[change] = "/opt/costflow/backups/daily"
    with pytest.raises(paths.FixturePathRejected):
        paths.FixturePaths.attach(record)


def test_partial_creation_cleanup_removes_only_owned_empty_directories(namespace):
    candidates, _ = namespace
    creation = {}
    def stop(stage, *_):
        if stage == "fixture_binding":
            raise RuntimeError("synthetic failure")
    with pytest.raises(RuntimeError):
        paths.FixturePaths.create(stop, creation=creation)
    assert not list(candidates[0].glob(paths.PREFIX + "*"))
    assert creation["root_created"] and creation["cleanup"] == "owned_empty_creation_removed"
    assert creation["residue_possible"] is False


@pytest.mark.parametrize("name", ["state", "daily"])
def test_created_child_replacement_is_rejected_and_foreign_empty_directory_retained(namespace, name):
    candidates, _ = namespace
    replacement = None
    def replace(stage, *_):
        nonlocal replacement
        if stage == "fixture_binding":
            root = next(candidates[0].iterdir())
            replacement = root / name
            replacement.rename(root / (name + "-retained"))
            replacement.mkdir(mode=0o700)
    with pytest.raises(paths.FixturePathRejected, match="ci_fixture_created_identity_rejected"):
        paths.FixturePaths.create(replace)
    assert replacement.is_dir() and replacement.with_name(name + "-retained").is_dir()


def test_existing_non_root_owned_parent_is_rejected_without_owner_change(namespace, monkeypatch):
    candidates, _ = namespace
    original = paths.os.fstat
    def wrong_owner(fd):
        info = original(fd)
        if Path(os.readlink(f"/proc/self/fd/{fd}")) in candidates:
            facts = {key: getattr(info, key) for key in dir(info) if key.startswith("st_")}
            facts["st_uid"] = 1000
            return SimpleNamespace(**facts)
        return info
    monkeypatch.setattr(paths.os, "fstat", wrong_owner)
    with pytest.raises(paths.FixturePathRejected, match="ci_fixture_no_safe_existing_parent"):
        create()
    assert not list(candidates[0].glob(paths.PREFIX + "*"))


@pytest.mark.parametrize("failure", ["root_stat", "root_open", "state_stat", "daily_stat"])
def test_unbound_partial_creation_is_retained_and_reported(namespace, monkeypatch, failure):
    candidates, _ = namespace
    creation = {}
    original_stat, original_open = paths.os.stat, paths.os.open
    injected = False
    def fail_stat(name, *args, **kwargs):
        nonlocal injected
        wanted = str(name).startswith(paths.PREFIX) if failure == "root_stat" else str(name) == failure.removesuffix("_stat")
        if failure.endswith("_stat") and wanted and "dir_fd" in kwargs and not injected:
            injected = True
            raise OSError(errno.EIO, "PRIVATE_MESSAGE_NEVER_RETAIN")
        return original_stat(name, *args, **kwargs)
    def fail_open(name, *args, **kwargs):
        nonlocal injected
        if failure == "root_open" and str(name).startswith(paths.PREFIX) and "dir_fd" in kwargs and not injected:
            injected = True
            raise OSError(errno.EIO, "PRIVATE_MESSAGE_NEVER_RETAIN")
        return original_open(name, *args, **kwargs)
    monkeypatch.setattr(paths.os, "stat", fail_stat)
    monkeypatch.setattr(paths.os, "open", fail_open)
    with pytest.raises(OSError):
        paths.FixturePaths.create(lambda *_: None, creation=creation)
    assert injected and creation["root_created"] and creation["residue_possible"]
    assert Path(creation["run_root"]).is_dir() and Path(creation["run_root"]).parent == candidates[0]
    assert "PRIVATE_MESSAGE" not in str(creation)


def test_adapter_executes_real_daily_selection_and_retained_bounded_zstd_decode(namespace, monkeypatch):
    binding = create()
    original_open = paths.os.open
    def open_fixture(name, flags, *args, **kwargs):
        # Only the modeled non-root executor's public binary NOATIME read needs
        # this compatibility shim. No decoder, selection or result is replaced.
        if name in ("zstd", "/usr/bin/zstd"):
            flags &= ~os.O_NOATIME
        return original_open(name, flags, *args, **kwargs)
    monkeypatch.setattr(paths.os, "open", open_fixture)
    payload = b"PGDMP-synthetic-adapter-not-an-actual-archive"
    compressed = subprocess.run(["/usr/bin/zstd", "--compress", "--stdout", "--quiet"],
        input=payload, capture_output=True, check=True, timeout=5).stdout
    observed = []
    def private(path, value):
        raw = json.dumps(value).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        return hashlib.sha256(raw).hexdigest()
    with binding.bind(restore, daily):
        now = datetime.now(UTC)
        source = binding.source / daily.allowed_names(now)[0]
        source.write_bytes(compressed)
        source.chmod(0o644)
        selected = daily.diagnose(now)
        assert selected["status"] == "diagnostic_observation" and selected["selected"]["sha256"] == hashlib.sha256(compressed).hexdigest()
        precheck = {"schema": "costflow.backup_daily_diagnostic.v1", "observed_at": now.isoformat(),
            "daily": selected, "host_resources": daily.preflight.observe(), "restore_admitted": False}
        precheck_path = binding.state / "precheck.json"
        budget = {"schema": "costflow.same_host_decode_budget.v1", "instance_id": "lhins-aj1j9uqu",
            "accepted_decision_reference": "synthetic-adapter-unit-real-decoder", "precheck_sha256": private(precheck_path, precheck),
            "source_dump_name": source.name, "source_dump_sha256": hashlib.sha256(compressed).hexdigest(), "source_bytes": len(compressed),
            "decoder_sha256": hashlib.sha256(Path("/usr/bin/zstd").read_bytes()).hexdigest(), "maximum_decoded_bytes": 16 * 1024**2,
            "timeout_seconds": 30, "production_memory_reserve_bytes": 2 * 1024**3, "helper_memory_reserve_bytes": 128 * 1024**2,
            "production_root_reserve_bytes": 4 * 1024**3, "additional_root_peak_bytes": 20 * 1024**2, "swap_free_floor_bytes": 0}
        budget_path = binding.state / "decode-budget.json"
        budget_sha = private(budget_path, budget)
        stream = io.StringIO()
        code = restore.main(["--same-host-decode", "--budget-json", str(budget_path), "--expected-budget-sha256", budget_sha,
            "--precheck-json", str(precheck_path), "--json-out", str(binding.state / "result.json"), "--apply"],
            stdout=stream, synthetic_decode_observer=lambda **facts: observed.append(facts))
        result = json.loads(stream.getvalue())
        assert code == 0 and result["status"] == "decoded_source_bound", result
        assert (binding.state / result["decoded_basename"]).read_bytes() == payload
        assert result["decoded_sha256"] == hashlib.sha256(payload).hexdigest() and observed[0]["returncode"] == 0
        assert result["archive_readability_qualified"] is False and result["container_or_database_created"] is False
