"""Disabled-CI candidate: one cold official image, synthetic data, no production.

Reuses phase9 decode/restore/cleanup. --plan and --validate-only are offline.
--run is allowed only on the exact reviewed ephemeral GitHub Linux activation.
"""

import argparse
import hashlib
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import ops_backup_daily_diagnostics as daily  # noqa: E402
from scripts import phase9_local_dump_restore as restore  # noqa: E402

IMAGE = restore.SUPABASE_DIAGNOSTIC_IMAGE
IMAGE_ID = "sha256:8613ba8eab946dff6674a2db6aab75b80aa101da39035fe20f62b0c7591ab35d"
ACTIVATION_REF = "refs/heads/cloud/same-host-recovery-qualify-20261003"
REUSE = "parent_reused_20261003T1533_zeroUSD_StopYes_1657p7minutes"
MIB, GIB = 1024**2, 1024**3
TEXT_MAX = 64 * 1024
STATE = restore.DIAGNOSTIC_STATE
SOURCE = Path("/opt/costflow/backups/daily")
SEED = """create table public.fixture(id integer primary key, value text not null);
insert into public.fixture select x, 'synthetic-' || x from generate_series(1,37) x;
grant select on public.fixture to public;
alter table public.fixture enable row level security;
create policy fixture_read on public.fixture for select using (id > 0);
create sequence public.fixture_sequence start 41;
create extension if not exists pgcrypto;
"""
ORACLE = """select json_build_object('version',current_setting('server_version_num')::int,
'rows',(select count(*) from public.fixture),'data_sha',(select md5(string_agg(id::text||':'||value,',' order by id)) from public.fixture),
'owner',(select r.rolname from pg_class c join pg_roles r on r.oid=c.relowner where c.oid='public.fixture'::regclass),
'acl',(select relacl::text from pg_class where oid='public.fixture'::regclass),
'rls',(select relrowsecurity from pg_class where oid='public.fixture'::regclass),
'policy',(select pg_get_expr(polqual,polrelid) from pg_policy where polrelid='public.fixture'::regclass),
'sequence',(select last_value from public.fixture_sequence),
'extensions',(select json_agg(extname order by extname) from pg_extension))::text;"""


def require(condition, code):
    if not condition:
        raise restore.RestoreFailure(code)


def write_private(path, value):
    raw = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, raw)
        os.fsync(fd)
    finally:
        os.close(fd)
    return hashlib.sha256(raw).hexdigest()


def reviewed_ci(environment, now=None):
    now = now or datetime.now(UTC)
    require(environment.get("GITHUB_ACTIONS") == "true" and environment.get("GITHUB_REPOSITORY") == "justintanghx/CostFlow"
            and environment.get("GITHUB_REF") == ACTIVATION_REF and environment.get("GITHUB_RUN_ATTEMPT") == "1",
            "ci_exact_one_attempt_required")
    require(environment.get("MAX_INCREMENTAL_USD") == "0" and environment.get("REVIEWED_PLAN") == "GitHubFree"
            and environment.get("REVIEWED_ZERO_USD_STOP_USAGE") == "true"
            and environment.get("ALLOWANCE_REUSE_REFERENCE") == REUSE, "ci_reused_zero_cost_review_required")
    reviewed = datetime.fromisoformat(environment.get("BUDGET_REVIEW_UTC", "").replace("Z", "+00:00"))
    require(reviewed.tzinfo is not None and 0 <= (now - reviewed).total_seconds() <= 30 * 3600,
            "ci_reused_review_window_expired")
    require(environment.get("FREE_MINUTES_REMAINING") == "1657.7", "ci_reviewed_allowance_identity")
    return {"parent_reused_review_reference": REUSE, "reviewed_at": reviewed.isoformat(), "reviewed_minutes": 1657.7,
            "worst_job_minutes": 25, "max_incremental_usd": 0, "stop_usage_zero_usd": True,
            "current_billing_api_read": False, "artifact_max_bytes": TEXT_MAX, "artifact_retention_days": 1}


def plan():
    return {"schema": "costflow.same_host_synthetic_ci_plan.v1", "activation_disabled": True,
        "runner": "ubuntu-24.04 standard x64", "image": IMAGE, "image_id": IMAGE_ID,
        "compressed_layers_bytes": 680776146, "pull_attempts": 1, "pull_timeout_seconds": 240,
        "minimum_root_free_bytes": 10 * GIB, "maximum_observed_pull_root_growth_bytes": 4 * GIB,
        "root_reserve_bytes": 4 * GIB, "minimum_available_memory_bytes": 4 * GIB,
        "allowed_storage_drivers": ["overlay2", "overlayfs"], "reject_storage_driver": "vfs",
        "maximum_active_pg_containers": 1, "pg_cpus": 1, "pg_memory_mib": 768,
        "pgdata_tmpfs_mib": 256, "container_swap_disabled": True, "network": "none", "published_ports": 0,
        "maximum_dump_bytes": 8 * MIB, "maximum_decoded_bytes": 16 * MIB,
        "work_deadline_seconds": 1080, "cleanup_reserve_seconds": 120, "job_timeout_minutes": 25,
        "text_artifact_bytes": TEXT_MAX, "artifact_retention_days": 1, "production_inputs_allowed": False}


def validate(output):
    path = output / "receipt.json"
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= TEXT_MAX, "receipt_bound")
    record = json.loads(path.read_bytes())
    require(record.get("schema") == "costflow.same_host_synthetic_ci_receipt.v1"
            and record.get("status") in ("passed", "blocked", "cleanup_incomplete")
            and record.get("production_backup_restore_qualified") is False
            and record.get("full_stack_qualified") is False and record.get("production_data_used") is False,
            "receipt_scope")
    if record["status"] == "passed":
        require(all(record.get("checks", {}).get(key) is True for key in (
            "supabase_150008_startup", "exact_image_id", "network_none_no_ports_readonly_no_extra_caps",
            "bounded_decode_bound_source", "restore_oracle_owner_acl_rls_sequence_extensions",
            "controller_SIGKILL_observed", "intrinsic_expiry_after_controller_loss", "owned_cleanup_after_loss"))
            and record.get("owned_container_cleanup") is True, "receipt_complete")
    return record


def run(args):
    allowance = reviewed_ci(os.environ)
    require(os.getuid() == os.geteuid() == 0, "ci_ephemeral_root_required")
    require(re.fullmatch("[0-9a-f]{40}", args.source_commit or "") and re.fullmatch("[0-9a-f]{40}", args.source_tree or ""), "ci_frozen_source_required")
    git = ["git", "-c", "safe.directory=" + str(ROOT), "-C", str(ROOT)]
    require(subprocess.check_output([*git, "rev-parse", "HEAD"]).decode().strip() == args.source_commit
            and subprocess.check_output([*git, "rev-parse", "HEAD^{tree}"]).decode().strip() == args.source_tree
            and not subprocess.check_output([*git, "status", "--porcelain"]).strip(),
            "ci_source_identity")
    output = args.output.absolute()
    require(not output.exists() and output.resolve() == output and not output.is_relative_to(ROOT), "ci_new_output_required")
    output.mkdir(mode=0o700)
    private = Path(tempfile.mkdtemp(prefix="samehost-ci-", dir=output))
    config = private / "docker-config"
    config.mkdir(mode=0o700)
    deadline = time.monotonic() + 1080
    receipt = {"schema": "costflow.same_host_synthetic_ci_receipt.v1", "status": "blocked", "plan": plan(),
        "source_commit": args.source_commit, "source_tree": args.source_tree, "allowance": allowance,
        "production_backup_restore_qualified": False, "full_stack_qualified": False, "production_data_used": False,
        "checks": {}, "owned_container_cleanup": False, "image_pull_attempts": 0}
    owned, expected_names = {}, {}
    pull_completed = False
    created_state = False
    initial_free = restore._diagnostic_capacity()[1]
    cleanup_mode = False
    storage_binding = None

    def storage():
        binding = restore._diagnostic_storage_binding(include_docker=True)
        for path in (SOURCE, output, private):
            item = path.stat(follow_symlinks=False)
            require(path.resolve() == path and path.is_dir() and item.st_uid == 0
                    and not item.st_mode & 0o022 and item.st_dev == binding[0][1], "ci_storage_not_bound_to_root_budget")
            binding += ((str(path), item.st_dev, item.st_ino),)
        return binding

    def capacity():
        if cleanup_mode:
            require(time.monotonic() < deadline, "ci_cleanup_deadline")
            return
        if storage_binding is not None:
            require(storage() == storage_binding, "ci_storage_binding_changed")
        memory, free, _ = restore._diagnostic_capacity()
        require(time.monotonic() < deadline and memory >= 2 * GIB and free >= 4 * GIB, "ci_deadline_or_resource_reserve")
        require(initial_free - free <= 4 * GIB, "ci_observed_docker_growth_limit")

    def docker(command, **kwargs):
        capacity()
        arguments = ["docker", "--config", str(config), "--host", "unix:///var/run/docker.sock", *command[1:]]
        kwargs["timeout"] = min(kwargs.get("timeout", 10), max(0.1, deadline - time.monotonic()))
        kwargs["env"] = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
        return restore._diagnostic_run(arguments, private_dir=private, check_capacity=capacity, **kwargs)

    def inspect(cid):
        result = restore._run(docker, ["docker", "inspect", "--format", "{{json .}}", cid], timeout=10)
        require(result.returncode == 0, "ci_owned_inspect_failed")
        item = json.loads(result.stdout)
        require(item["Id"] == cid and item["Image"] == IMAGE_ID, "ci_owned_image_identity")
        return item

    def scalar(cid, database, sql):
        result = restore._run(docker, ["docker", "exec", cid, "psql", "-U", restore.RESTORE_ROLE, "-d", database,
            "-AtX", "--set=ON_ERROR_STOP=1", "--quiet", "--command", sql], timeout=30)
        require(result.returncode == 0, "ci_synthetic_sql_failed")
        return result.stdout.strip()

    try:
        require(initial_free >= 10 * GIB and restore._diagnostic_capacity()[0] >= 4 * GIB, "ci_initial_headroom")
        info = restore._run(docker, ["docker", "info", "--format", "{{json .}}"], timeout=10)
        host = json.loads(info.stdout)
        require(info.returncode == 0 and host["Driver"] in ("overlay2", "overlayfs")
                and host["DockerRootDir"] == "/var/lib/docker", "ci_docker_backing_profile")
        receipt["docker_driver"] = host["Driver"]
        require(not Path("/opt/costflow").exists() and not Path("/var/lib/costflow-ops").exists(), "ci_synthetic_paths_must_be_absent")
        STATE.mkdir(mode=0o700, parents=True)
        SOURCE.mkdir(mode=0o700, parents=True)
        created_state = True
        storage_binding = storage()
        receipt["root_storage_binding"] = storage_binding
        for identity in (IMAGE, IMAGE_ID):
            present = restore._run(docker, ["docker", "image", "inspect", "--format", "{{.Id}}", identity], timeout=10)
            require(present.returncode != 0 and not present.stdout.strip()
                    and present.stderr.strip() == "Error response from daemon: No such image: " + identity,
                    "ci_cold_image_absence_unverified")
        receipt["image_pull_attempts"] = 1
        pulled = restore._run(docker, ["docker", "pull", "--quiet", "--platform", "linux/amd64", IMAGE], timeout=240)
        require(pulled.returncode == 0, "ci_single_pull_failed_no_retry")
        pull_completed = True
        image_id, _ = restore._image_provenance(runner=docker, image=IMAGE, timeout=10)
        require(image_id == IMAGE_ID, "ci_exact_public_image_id")
        receipt["checks"]["exact_image_id"] = True
        defaults = STATE / "image-defaults"
        defaults.mkdir(mode=0o700)
        vendor = ROOT / "deployment/server-reference/vendor/supabase/pg15-image-defaults"
        for relative, digest in restore.SUPABASE_IMAGE_DEFAULTS.items():
            raw = (vendor / relative).read_bytes()
            require(hashlib.sha256(raw).hexdigest() == digest, "ci_public_defaults_hash")
            path = defaults / relative
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_bytes(raw)
            path.chmod(0o644)
        mounted = restore._diagnostic_image_defaults(IMAGE)
        source_dump = STATE / "source-marker.dump"
        source_dump.write_bytes(b"PGDMP-synthetic-startup-marker")
        source_dump.chmod(0o600)
        startup = restore._diagnostic_startup(runner=docker, budget={"image": IMAGE,
            "image_startup_sha256": restore._diagnostic_startup_digest(["docker-entrypoint.sh", "postgres", "-D", "/etc/postgresql"]), "timeout_seconds": 180})
        run_id = "20261003t000000z-synthetic-source"
        name = restore.CONTAINER_PREFIX + run_id
        sha = hashlib.sha256(source_dump.read_bytes()).hexdigest()
        expected_names[name] = (run_id, sha)
        cid = restore._create_container(runner=docker, dump_path=source_dump, dump_sha256=sha, image=IMAGE,
            container_name=name, run_id=run_id, password="synthetic-fixture-only-password", timeout=10,
            memory_mib=768, cpus=1, network_none=True, pgdata_tmpfs_mib=256,
            diagnostic_startup_argv=startup, diagnostic_image_defaults=mounted)
        owned[cid] = (name, run_id, sha)
        restore._verify_container_identity(runner=docker, container_id=cid, container_name=name, image_id=IMAGE_ID, run_id=run_id, dump_sha256=sha, timeout=10)
        profile = {"image": IMAGE, "pgdata_tmpfs_mib": 256, "timeout_seconds": 180,
            "image_startup_sha256": restore._diagnostic_startup_digest(["docker-entrypoint.sh", "postgres", "-D", "/etc/postgresql"])}
        restore._verify_resource_limits(runner=docker, container_id=cid, memory_mib=768, cpus=1, timeout=10, log_none=True)
        restore._verify_diagnostic_isolation(runner=docker, container_id=cid, dump_path=source_dump, budget=profile, timeout=10)
        restore._wait_ready(runner=docker, container_id=cid, database="postgres", timeout=5, sleeper=time.sleep, log_none=True)
        restore._verify_restore_role(runner=docker, container_id=cid, database="postgres", timeout=10)
        restore._create_restore_database(runner=docker, container_id=cid, database="fixture", timeout=10)
        scalar(cid, "fixture", SEED)
        oracle = json.loads(scalar(cid, "fixture", ORACLE))
        require(oracle["version"] == 150008 and oracle["rows"] == 37, "ci_fixture_oracle")
        receipt["checks"]["supabase_150008_startup"] = True
        receipt["checks"]["network_none_no_ports_readonly_no_extra_caps"] = True
        # Only a bounded synthetic pg_dump crosses Docker stdout into a private file.
        raw_dump = STATE / "fixture.dump"
        with raw_dump.open("xb") as stream:
            command = ["docker", "--config", str(config), "--host", "unix:///var/run/docker.sock", "exec", cid,
                       "pg_dump", "-U", restore.RESTORE_ROLE, "-d", "fixture", "-Fc"]
            def limits():
                import resource
                resource.setrlimit(resource.RLIMIT_FSIZE, (8 * MIB, 8 * MIB))
                resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            result = subprocess.run(command, stdout=stream, stderr=subprocess.DEVNULL, timeout=30,
                                    env={"PATH": "/usr/bin:/bin"}, preexec_fn=limits)
            require(result.returncode == 0, "ci_synthetic_dump_failed")
        raw_dump.chmod(0o600)
        require(0 < raw_dump.stat().st_size <= 8 * MIB and raw_dump.read_bytes()[:5] == b"PGDMP", "ci_dump_bound")
        restore._verify_container_identity(runner=docker, container_id=cid, container_name=name, image_id=IMAGE_ID, run_id=run_id, dump_sha256=sha, timeout=10)
        require(restore._run(docker, ["docker", "rm", "--force", cid], timeout=10).returncode == 0, "ci_source_cleanup")
        owned.pop(cid)
        source_file = SOURCE / daily.allowed_names(datetime.now(UTC))[0]
        with source_file.open("xb") as stream:
            result = subprocess.run(["/usr/bin/zstd", "--compress", "--stdout", "--quiet", str(raw_dump)], stdout=stream,
                                    stderr=subprocess.DEVNULL, timeout=20, preexec_fn=limits, env={"PATH": "/usr/bin:/bin"})
        require(result.returncode == 0 and source_file.stat().st_size <= 8 * MIB, "ci_compressed_fixture_bound")
        source_file.chmod(0o644)
        captured = datetime.now(UTC)
        precheck = {"schema": "costflow.backup_daily_diagnostic.v1", "observed_at": captured.isoformat(),
            "host_resources": daily.preflight.observe(), "daily": daily.diagnose(captured), "restore_admitted": False}
        precheck_sha = write_private(STATE / "precheck.json", precheck)
        selected = precheck["daily"]["selected"]
        budget = {"schema": "costflow.same_host_decode_budget.v1", "instance_id": "lhins-aj1j9uqu",
            "accepted_decision_reference": "synthetic-test-only-no-production", "precheck_sha256": precheck_sha,
            "source_dump_name": source_file.name, "source_dump_sha256": selected["sha256"], "source_bytes": selected["bytes"],
            "decoder_sha256": hashlib.sha256(Path("/usr/bin/zstd").read_bytes()).hexdigest(), "maximum_decoded_bytes": 16 * MIB,
            "timeout_seconds": 30, "production_memory_reserve_bytes": 2 * GIB, "helper_memory_reserve_bytes": 128 * MIB,
            "production_root_reserve_bytes": 4 * GIB, "additional_root_peak_bytes": 20 * MIB, "swap_free_floor_bytes": 0}
        sha_budget = write_private(STATE / "decode-budget.json", budget)
        stream = io.StringIO()
        code = restore.main(["--same-host-decode", "--budget-json", str(STATE / "decode-budget.json"),
            "--expected-budget-sha256", sha_budget, "--precheck-json", str(STATE / "precheck.json"),
            "--json-out", str(STATE / "decode-result.json"), "--apply"], stdout=stream)
        decoded = json.loads(stream.getvalue())
        require(code == 0 and decoded["status"] == "decoded_source_bound"
                and decoded["decoded_sha256"] == hashlib.sha256(raw_dump.read_bytes()).hexdigest(), "ci_real_decode_binding")
        receipt["checks"]["bounded_decode_bound_source"] = True
        dump = STATE / decoded["decoded_basename"]
        for phase, seconds in (("positive", 180), ("controller-loss", 45)):
            capacity()
            captured = datetime.now(UTC)
            fresh = {**precheck, "observed_at": captured.isoformat(), "host_resources": daily.preflight.observe(), "daily": daily.diagnose(captured)}
            fresh_path = STATE / (phase + "-precheck.json")
            fresh_sha = write_private(fresh_path, fresh)
            trial = {"schema": "costflow.same_host_diagnostic_budget.v1", "instance_id": "lhins-aj1j9uqu",
                "accepted_decision_reference": "synthetic-test-only-" + phase, "precheck_sha256": fresh_sha,
                "source_dump_sha256": selected["sha256"], "decoded_dump_sha256": decoded["decoded_sha256"], "decoded_bytes": decoded["decoded_bytes"],
                "decoded_source_binding_reference": "measured-synthetic-decode-result", "image": IMAGE, "image_id": IMAGE_ID,
                "image_startup_sha256": profile["image_startup_sha256"], "memory_mib": 768, "pgdata_tmpfs_mib": 256,
                "production_memory_reserve_bytes": 2 * GIB, "helper_memory_reserve_bytes": 128 * MIB,
                "production_root_reserve_bytes": 4 * GIB, "additional_root_peak_bytes": 20 * MIB, "swap_free_floor_bytes": 0,
                "docker_root_dir": "/var/lib/docker", "timeout_seconds": seconds,
                "isolated_image_startup_qualification_reference": "source-image-startup-observed",
                "controller_loss_cleanup_qualification_reference": "synthetic-test-subject-not-production-attestation"}
            trial_path = STATE / (phase + "-budget.json")
            trial_sha = write_private(trial_path, trial)
            run_id = "20261003t000000z-synthetic-" + phase
            name = restore.CONTAINER_PREFIX + run_id
            expected_names[name] = (run_id, decoded["decoded_sha256"])
            controller_args = ["--same-host-diagnostic", "--dump", str(dump), "--budget-json", str(trial_path),
                "--expected-budget-sha256", trial_sha, "--precheck-json", str(fresh_path), "--json-out", str(STATE / (phase + "-result.json")), "--apply"]
            script = "import os,signal,sys\nsys.path.insert(0," + repr(str(ROOT)) + ")\nfrom scripts import phase9_local_dump_restore as m\n"
            if phase == "positive":
                script += ("original=m._diagnostic_run\ndef pause_after_aggregate(command,**kwargs):\n"
                    " result=original(command,**kwargs)\n"
                    " if command[-1]==m.DIAGNOSTIC_SQL and result.returncode==0: os.kill(os.getpid(),signal.SIGSTOP)\n"
                    " return result\nm._diagnostic_run=pause_after_aggregate\n")
            script += "sys.exit(m.main(" + repr(controller_args) + ",run_id_factory=lambda:" + repr(run_id) + "))"
            child = subprocess.Popen([sys.executable, "-I", "-B", "-c", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     env={"PATH": "/usr/bin:/bin"}, start_new_session=True)
            try:
                flight = STATE / ("flight-" + trial_sha + ".json")
                finish = time.monotonic() + 60
                while not flight.exists():
                    capacity()
                    require(child.poll() is None and time.monotonic() < finish, "ci_child_flight_not_verified")
                    time.sleep(0.1)
                runtime = restore._diagnostic_record(flight)
                cid = runtime["container_id"]
                owned[cid] = (name, run_id, decoded["decoded_sha256"])
                require(runtime["isolation_and_resource_limits_verified"] is True, "ci_child_isolation_marker")
                if phase == "positive":
                    # A test-only pause follows the real aggregate subprocess;
                    # no result, SQL, restore or resource assertion is replaced.
                    while True:
                        capacity()
                        state = Path(f"/proc/{child.pid}/status").read_text()[:8192]
                        if any(line.startswith("State:") and "T (stopped)" in line for line in state.splitlines()):
                            break
                        require(child.poll() is None, "ci_positive_child_exited_before_oracle")
                        time.sleep(0.1)
                    observed = json.loads(scalar(cid, restore.DEFAULT_RESTORE_DATABASE, ORACLE))
                    require(observed == oracle and inspect(cid)["State"]["OOMKilled"] is False, "ci_preserved_source_oracle")
                    receipt["checks"]["restore_oracle_owner_acl_rls_sequence_extensions"] = True
                    os.kill(child.pid, signal.SIGCONT)
                    require(child.wait(timeout=seconds + 15) == 0, "ci_positive_controller_failed")
                    owned.pop(cid)
                else:
                    os.kill(child.pid, signal.SIGKILL)
                    require(child.wait(timeout=5) == -signal.SIGKILL, "ci_controller_not_killed")
                    receipt["checks"]["controller_SIGKILL_observed"] = True
                    finish = time.monotonic() + seconds + 10
                    while inspect(cid)["State"]["Running"]:
                        capacity()
                        require(time.monotonic() < finish, "ci_intrinsic_expiry_not_observed")
                        time.sleep(0.25)
                    require(inspect(cid)["State"]["OOMKilled"] is False, "ci_expiry_was_not_oom")
                    receipt["checks"]["intrinsic_expiry_after_controller_loss"] = True
                    stream = io.StringIO()
                    code = restore.main(["--same-host-cleanup", "--budget-json", str(trial_path), "--expected-budget-sha256", trial_sha,
                        "--json-out", str(STATE / "controller-loss-cleanup.json"), "--remove-owned-decoded"], stdout=stream)
                    require(code == 0 and not dump.exists(), "ci_owned_loss_cleanup_failed")
                    owned.pop(cid)
                    receipt["checks"]["owned_cleanup_after_loss"] = True
            finally:
                if child.poll() is None:
                    os.kill(child.pid, signal.SIGCONT)
                    child.kill()
                child.wait(timeout=5)
        receipt["status"] = "passed"
    except (restore.RestoreFailure, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        receipt["error_code"] = error.error_code if isinstance(error, restore.RestoreFailure) else "ci_synthetic_operation_failed"
    finally:
        deadline = time.monotonic() + 120  # Reserved exact owned cleanup is independent of work admission.
        cleanup_mode = True
        cleanup_errors = []
        for cid, (name, run_id, sha) in list(owned.items()):
            try:
                restore._verify_container_identity(runner=docker, container_id=cid, container_name=name, image_id=IMAGE_ID,
                    run_id=run_id, dump_sha256=sha, timeout=10)
                require(restore._run(docker, ["docker", "rm", "--force", cid], timeout=10).returncode == 0, "ci_owned_cleanup")
            except (restore.RestoreFailure, OSError, ValueError):
                cleanup_errors.append("container_identity_or_removal_unverified")
        # Verify every exact run name, including unknown creation results; no label-wide deletion.
        for name in expected_names:
            try:
                result = restore._run(docker, ["docker", "ps", "-aq", "--filter", "name=^/" + name + "$"], timeout=10)
                require(result.returncode == 0 and not result.stdout.strip(), "ci_owned_absence_failed")
            except (restore.RestoreFailure, OSError, ValueError, subprocess.TimeoutExpired):
                cleanup_errors.append("owned_container_absence_unverified")
        receipt["owned_container_cleanup"] = not cleanup_errors
        receipt["private_synthetic_files_remain_until_ephemeral_VM_teardown"] = created_state
        receipt["image_pull_completed"] = pull_completed
        receipt["partial_pull_disposal_observed"] = False
        receipt["image_disposal_policy"] = "ephemeral hosted VM teardown; teardown not observed here"
        if cleanup_errors:
            receipt.update(status="cleanup_incomplete", cleanup_errors=cleanup_errors)
        raw = (json.dumps(receipt, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
        require(len(raw) <= TEXT_MAX, "receipt_bound")
        path = output / "receipt.json"
        path.write_bytes(raw)
        path.chmod(0o644)
        os.chown(output, ROOT.stat().st_uid, ROOT.stat().st_gid)
    return 0 if receipt["status"] == "passed" else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--run", action="store_true")
    group.add_argument("--validate-only", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tree")
    args = parser.parse_args(argv)
    if not args.run and not args.validate_only:
        print(json.dumps(plan(), sort_keys=True))
        return 0
    require(args.output is not None, "ci_output_required")
    if args.validate_only:
        validate(args.output)
        print("synthetic receipt validated")
        return 0
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
