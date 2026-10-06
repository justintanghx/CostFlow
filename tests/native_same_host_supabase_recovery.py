"""Disabled-CI candidate: one cold official image, synthetic data, no production.

Reuses phase9 decode/restore/cleanup. --plan and --validate-only are offline.
--run is allowed only on the exact reviewed ephemeral GitHub Linux activation.
--batch-controls is the separately reviewed manual process/file lane, with no PG
image or database. Its short deadline never qualifies900seconds of elapsed time.
"""

import argparse
import hashlib
import io
import json
import os
import re
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import ops_backup_daily_diagnostics as daily  # noqa: E402
from scripts import phase9_local_dump_restore as restore  # noqa: E402
from tests.synthetic_recovery_paths import FixturePathRejected, FixturePaths  # noqa: E402

IMAGE = restore.SUPABASE_DIAGNOSTIC_IMAGE
IMAGE_ID = "sha256:8613ba8eab946dff6674a2db6aab75b80aa101da39035fe20f62b0c7591ab35d"
ACTIVATION_REF = "refs/heads/cloud/same-host-recovery-path-qualify-20261003"
REUSE = "parent_reused_20261003T1533_zeroUSD_StopYes_1657p7minutes"
MIB, GIB = 1024**2, 1024**3
TEXT_MAX = 64 * 1024
DIAGNOSTICS_MAX = 24 * 1024
STDERR_MAX = 4096
SAFE_STDERR_TOOLS = frozenset({"pg_dump", "zstd", "pg_restore", "psql", "pg_isready"})
KNOWN_EXEC_TOOLS = SAFE_STDERR_TOOLS | {"createdb"}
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


def error_facts(error):
    facts = {"exception_type": type(error).__name__[:64], "errno": None}
    if isinstance(error, OSError) and type(error.errno) is int:
        facts["errno"] = error.errno
    if isinstance(error, (restore.RestoreFailure, FixturePathRejected)):
        facts["error_code"] = error.error_code
    if isinstance(error, subprocess.CalledProcessError):
        facts["exit_code"] = error.returncode
    return facts  # Never exception messages/args, environment or command argv.


def safe_stderr(tool, raw):
    if tool not in SAFE_STDERR_TOOLS:
        return {"stderr_policy": "not_allowlisted"}
    text = raw[:STDERR_MAX].decode("utf-8", errors="replace")
    text = text.replace("synthetic-fixture-only-password", "[redacted]")
    if re.search(r"(?i)(password|secret|token|authorization|credential|api[_-]?key|access[_-]?key|cookie)\s*[:=]|bearer\s+|://[^\s/]*[@:]", text):
        return {"stderr_policy": "credential_pattern_suppressed", "stderr_sha256": hashlib.sha256(raw).hexdigest()}
    text = "".join(c if c in "\n\t" or ord(c) >= 32 else "?" for c in text)
    text = text.encode("utf-8")[:STDERR_MAX].decode("utf-8", errors="ignore")
    return {"stderr_policy": "bounded_synthetic_allowlist", "stderr": text,
            "stderr_capture_truncated": len(raw) > STDERR_MAX}


class Diagnostics:
    """Small receipt-local audit for this synthetic test; no raw stdout/argv."""

    def __init__(self, receipt):
        self.data = {"schema": "costflow.synthetic_stage_diagnostics.v1", "events": [], "events_dropped": 0}
        receipt["diagnostics"] = self.data
        self.active = None
        self.started = time.monotonic()

    def append(self, event):
        self.data["events"].append(event)
        if len(self.data["events"]) > 128:
            self.data["events"].pop(0)
            self.data["events_dropped"] += 1

    def stage(self, stage, tool="python"):
        if self.active is not None and self.active["status"] == "running":
            self.active.update(status="passed", elapsed_ms=int((time.monotonic() - self.started) * 1000))
        self.active = {"kind": "stage", "stage": stage, "tool": tool, "status": "running"}
        self.started = time.monotonic()
        self.data["last_stage"] = stage
        self.append(self.active)

    def fail(self, error):
        facts = {"stage": self.data.get("last_stage", "bootstrap"),
                 "tool": self.active["tool"] if self.active else "python", **error_facts(error)}
        if self.active is not None:
            self.active.update(status="failed", **error_facts(error))
        self.data.setdefault("primary_failure", facts)
        self.append({"kind": "exception", **facts})

    def observer(self, tool, operation=None):
        def observe(*, returncode, stderr, stderr_bytes, error):
            event = {"kind": "command", "stage": self.data.get("last_stage", "bootstrap"), "tool": tool,
                "exit_code": returncode, "stderr_bytes": stderr_bytes, **safe_stderr(tool, stderr)}
            if "stderr_capture_truncated" in event:
                event["stderr_capture_truncated"] = stderr_bytes > len(stderr)
            if operation is not None:
                event["operation"] = operation
            if error is not None:
                event.update(error_facts(error))
            self.append(event)
        return observe

    def bounded(self):
        while len(json.dumps(self.data, ensure_ascii=True).encode("ascii")) > DIAGNOSTICS_MAX:
            if len(self.data["events"]) > 1:
                self.data["events"].pop(0)
                self.data["events_dropped"] += 1
            else:
                self.data["events"][0].pop("stderr", None)
        return self.data


def command_tool(command):
    if "exec" in command:
        index = command.index("exec")
        if len(command) > index + 2:
            tool = Path(command[index + 2]).name
            if tool in KNOWN_EXEC_TOOLS:
                return tool
    return "docker"


def command_operation(command):
    parts = command[5:] if len(command) > 5 and command[1] == "--config" else command[1:]
    if parts[:1] == ["exec"]:
        return "exec_" + command_tool(command)
    if parts[:1] == ["image"] and len(parts) > 1 and parts[1] in ("inspect", "pull"):
        return "image_" + parts[1]
    return parts[0] if parts and parts[0] in ("run", "pull", "inspect", "ps", "rm", "info") else "other"


def fixture_stream(command, path, *, tool, timeout, private, capacity, diagnostics):
    """Bound one synthetic binary output and stderr without suppressing errors."""
    import resource

    diagnostics.stage("fixture_dump" if tool == "pg_dump" else "fixture_compress", tool)
    deadline = time.monotonic() + timeout

    def limits():
        resource.setrlimit(resource.RLIMIT_FSIZE, (8 * MIB, 8 * MIB))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    fd = None
    process = None
    prefix, stderr_bytes, error = bytearray(), 0, None
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as output:
            fd = None
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.PIPE,
                env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}, preexec_fn=limits, start_new_session=True)
            os.set_blocking(process.stderr.fileno(), False)
            with selectors.DefaultSelector() as selector:
                selector.register(process.stderr, selectors.EVENT_READ)
                while process.poll() is None or selector.get_map():
                    capacity()
                    require(time.monotonic() < deadline, "ci_" + tool + "_timeout")
                    for key, _ in selector.select(0.1):
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        stderr_bytes += len(chunk)
                        prefix.extend(chunk[:max(0, STDERR_MAX - len(prefix))])
                        require(stderr_bytes < 65536, "ci_" + tool + "_stderr_limit")
                require(process.returncode == 0, "ci_" + tool + "_exit_failed")
            output.flush()
            os.fsync(output.fileno())
    except BaseException as caught:
        error = caught
        diagnostics.fail(caught)
        raise
    finally:
        if fd is not None:
            os.close(fd)
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            process.stderr.close()
        diagnostics.observer(tool)(returncode=process.returncode if process else None,
            stderr=bytes(prefix), stderr_bytes=stderr_bytes, error=error)


def read_private(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_uid == os.geteuid() and before.st_nlink == 1 and not before.st_mode & 0o077
                and 0 < before.st_size <= limit, "ci_private_result_identity")
        raw = os.read(fd, limit + 1)
        require(len(raw) == before.st_size and restore._diagnostic_file_identity(before) == restore._diagnostic_file_identity(os.fstat(fd))
                == restore._diagnostic_file_identity(os.stat(path, follow_symlinks=False)), "ci_private_result_changed")
        return json.loads(raw)
    finally:
        os.close(fd)


@contextmanager
def fixture_binding(paths):
    global STATE, SOURCE
    original_state, original_source = STATE, SOURCE
    with paths.bind(restore, daily):
        STATE, SOURCE = paths.state, paths.source
        try:
            yield
        finally:
            STATE, SOURCE = original_state, original_source


def fixture_diagnose(captured):
    # Only the displayed directory changes; status, selection, hashes and
    # parent/leaf checks are the actual retained diagnostic's result.
    return {**daily.diagnose(captured), "directory": str(SOURCE),
            "synthetic_path_adapter": True, "production_default_directory": "/opt/costflow/backups/daily"}


def controller_entry(arguments, run_id, phase, evidence_path, fixture_record=None):
    with ExitStack() as bindings:
        if fixture_record is not None:
            try:
                paths = FixturePaths.attach(fixture_record)
                bindings.enter_context(fixture_binding(paths))
            except (FixturePathRejected, OSError, KeyError, TypeError, ValueError) as error:
                # A rejected state path is not a safe snapshot destination.
                # Only fixed bootstrap facts go to the already bounded private
                # child stdout; no message, argv, environment or traceback.
                print(json.dumps({"schema": "costflow.synthetic_child_binding_failure.v1",
                    "stage": "controller_fixture_binding", "tool": "filesystem", **error_facts(error)}, sort_keys=True))
                return 2
        return controller_bound(arguments, run_id, phase, evidence_path)


def controller_bound(arguments, run_id, phase, evidence_path):
    """Test-only child: keep actual helper assertions and write atomic diagnostics."""
    record = {}
    diagnostics = Diagnostics(record)
    original = restore._diagnostic_run

    def save():
        raw = (json.dumps(diagnostics.bounded(), sort_keys=True) + "\n").encode("ascii")
        temporary = evidence_path.with_suffix(".pending")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, raw)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temporary, evidence_path)

    def observed(command, **kwargs):
        tool = command_tool(command)
        diagnostics.stage("controller_" + tool, tool)
        try:
            result = original(command, synthetic_observer=diagnostics.observer(tool, command_operation(command)), **kwargs)
        except Exception as error:
            diagnostics.fail(error)
            raise
        finally:
            save()
        if phase == "positive" and command[-1] == restore.DIAGNOSTIC_SQL and result.returncode == 0:
            os.kill(os.getpid(), signal.SIGSTOP)
        return result

    restore._diagnostic_run = observed
    diagnostics.stage("controller_enter")
    save()
    try:
        stream = io.StringIO()
        code = restore.main(arguments, run_id_factory=lambda: run_id, stdout=stream)
        diagnostics.data["helper_exit_code"] = code
        result = json.loads(stream.getvalue())
        diagnostics.data["helper_result"] = summary(result)
        if code != 0:
            diagnostics.data.setdefault("primary_failure", {"stage": result.get("failure_stage", "controller_helper"),
                "tool": "pg_restore" if result.get("failure_stage") == "pg_restore" else "restore_helper",
                "exception_type": result.get("exception_type", "RestoreFailure"), "errno": result.get("errno"),
                "error_code": result.get("error_code", "ci_controller_helper_failed")})
        return code
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        diagnostics.fail(error)
        raise
    finally:
        restore._diagnostic_run = original
        save()


def spawn_controller(program, private, *, file_limit=65536):
    import resource

    require(file_limit in (65536, 16 * MIB), "ci_controller_file_limit")

    def limits():
        resource.setrlimit(resource.RLIMIT_FSIZE, (file_limit, file_limit))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    out, err = tempfile.TemporaryFile(dir=private), tempfile.TemporaryFile(dir=private)
    try:
        child = subprocess.Popen([sys.executable, "-I", "-B", "-c", program], stdout=out, stderr=err,
            env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}, preexec_fn=limits, start_new_session=True)
        return child, out, err
    except BaseException:
        out.close()
        err.close()
        raise


def collect_controller(phase, child, out, err, evidence_path, receipt, diagnostics):
    result = {"exit_code": child.returncode, "stdout_bytes": os.fstat(out.fileno()).st_size,
              "stderr_bytes": os.fstat(err.fileno()).st_size, "stderr_policy": "python_stderr_not_allowlisted"}
    if 0 < result["stdout_bytes"] <= 4096:
        out.seek(0)
        try:
            bootstrap = json.loads(out.read(4096))
            keys = {"schema", "stage", "tool", "exception_type", "errno", "error_code"}
            if (type(bootstrap) is dict and set(bootstrap) <= keys
                    and bootstrap.get("schema") == "costflow.synthetic_child_binding_failure.v1"
                    and bootstrap.get("stage") == "controller_fixture_binding" and bootstrap.get("tool") == "filesystem"
                    and type(bootstrap.get("exception_type")) is str
                    and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", bootstrap["exception_type"])
                    and (bootstrap.get("errno") is None or type(bootstrap["errno"]) is int)
                    and ("error_code" not in bootstrap or (type(bootstrap["error_code"]) is str
                        and re.fullmatch(r"ci_fixture_[a-z_]{1,64}", bootstrap["error_code"])))):
                result["fixture_binding_failure"] = bootstrap
                diagnostics.append({"kind": "exception", **bootstrap, "controller_phase": phase})
        except (ValueError, TypeError):
            pass
    err.seek(max(0, result["stderr_bytes"] - STDERR_MAX))
    tail = err.read(STDERR_MAX).decode("utf-8", errors="replace")
    classes = re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]{0,63}(?:Error|Exception)):", tail)
    if classes:
        result["python_exception_type"] = classes[-1]
    numbers = re.findall(r"\[Errno ([0-9]{1,4})\]", tail)
    if numbers:
        result["python_exception_errno"] = int(numbers[-1])
    for key, path, limit in (("diagnostics", evidence_path, DIAGNOSTICS_MAX),
                             ("helper_result", STATE / (phase + "-result.json"), 16384)):
        try:
            item = read_private(path, limit)
            if key == "diagnostics":
                result["last_stage"] = item.get("last_stage")
                if "primary_failure" in item:
                    result["primary_failure"] = item["primary_failure"]
                for event in item.get("events", []):
                    diagnostics.append({**event, "controller_phase": phase})
            else:
                result[key] = summary(item)
        except (OSError, ValueError, restore.RestoreFailure) as error:
            result[key + "_read_failure"] = error_facts(error)
    receipt.setdefault("controllers", {})[phase] = result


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
    return {"schema": "costflow.same_host_synthetic_ci_plan.v1", "proposal_default_disabled": True,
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
    require(record.get("schema") in ("costflow.same_host_synthetic_ci_receipt.v1", "costflow.same_host_synthetic_ci_receipt.v2")
            and record.get("status") in ("passed", "blocked", "cleanup_incomplete")
            and record.get("production_backup_restore_qualified") is False
            and record.get("full_stack_qualified") is False and record.get("production_data_used") is False,
            "receipt_scope")
    if record["schema"].endswith(".v2"):
        diagnostics = record.get("diagnostics", {})
        require(diagnostics.get("schema") == "costflow.synthetic_stage_diagnostics.v1"
                and len(json.dumps(diagnostics, ensure_ascii=True).encode("ascii")) <= DIAGNOSTICS_MAX,
                "receipt_diagnostics_bound")
        if record["status"] != "passed":
            failure = diagnostics.get("primary_failure", {})
            require(all(type(failure.get(key)) is str and failure[key] for key in ("stage", "tool", "exception_type"))
                    and "errno" in failure, "receipt_failure_location")
    if record["status"] == "passed":
        require(all(record.get("checks", {}).get(key) is True for key in (
            "supabase_150008_startup", "exact_image_id", "network_none_no_ports_readonly_no_extra_caps",
            "bounded_decode_bound_source", "restore_oracle_owner_acl_rls_sequence_extensions",
            "controller_SIGKILL_observed", "intrinsic_expiry_after_controller_loss", "owned_cleanup_after_loss"))
            and record.get("owned_container_cleanup") is True, "receipt_complete")
    return record


def summary(record):
    keys = ("schema", "status", "error_code", "failure_stage", "exception_type", "errno", "cleanup",
        "aggregates", "resource_admission", "decoded_bytes", "decoded_sha256", "decoded_basename",
        "failure", "source_failure", "cleanup_failure", "terminal_failure", "final_revalidation",
        "selected", "path_binding", "today_name", "previous_name")
    result = {key: record[key] for key in keys if key in record}
    require(len(json.dumps(result, ensure_ascii=True).encode("ascii")) <= 4096, "ci_result_summary_bound")
    return result


def write_receipt(receipt, diagnostics, context):
    diagnostics.stage("receipt_write", "filesystem")
    diagnostics.bounded()
    raw = (json.dumps(receipt, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
    require(len(raw) <= TEXT_MAX, "receipt_bound")
    output = context["output"]
    fd = os.open(output / "receipt.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    try:
        os.write(fd, raw)
        os.fsync(fd)
        os.fchmod(fd, 0o644)
    finally:
        os.close(fd)
    os.chown(output, ROOT.stat().st_uid, ROOT.stat().st_gid)
    context["written"] = True


def run(args):
    receipt = {"schema": "costflow.same_host_synthetic_ci_receipt.v2", "status": "blocked", "plan": plan(),
        "production_backup_restore_qualified": False, "full_stack_qualified": False, "production_data_used": False,
        "checks": {}, "owned_container_cleanup": False, "image_pull_attempts": 0,
        "workflow_activated_for_this_run": False}
    diagnostics = Diagnostics(receipt)
    context = {"output": None, "written": False, "bindings": ExitStack(), "fixture": None}
    try:
        return run_checked(args, receipt, diagnostics, context)
    except (Exception, KeyboardInterrupt) as error:
        diagnostics.fail(error)
        receipt.update(status="blocked", error_code="ci_bootstrap_or_receipt_failed")
        if context["output"] is not None and not (context["output"] / "receipt.json").exists():
            try:
                write_receipt(receipt, diagnostics, context)
            except (OSError, restore.RestoreFailure) as write_error:
                diagnostics.fail(write_error)
        if not context["written"]:
            print(json.dumps({"schema": "costflow.synthetic_early_stop.v1",
                "failure": diagnostics.data["primary_failure"], "receipt_written": False}, sort_keys=True))
        return 2
    finally:
        context["bindings"].close()


def run_checked(args, receipt, diagnostics, context):
    diagnostics.stage("reviewed_authority")
    allowance = reviewed_ci(os.environ)
    receipt["workflow_activated_for_this_run"] = True
    diagnostics.stage("root_route")
    require(os.getuid() == os.geteuid() == 0, "ci_ephemeral_root_required")
    diagnostics.stage("source_commit_tree", "git")
    require(re.fullmatch("[0-9a-f]{40}", args.source_commit or "") and re.fullmatch("[0-9a-f]{40}", args.source_tree or ""), "ci_frozen_source_required")
    git = ["git", "-c", "safe.directory=" + str(ROOT), "-C", str(ROOT)]
    require(subprocess.check_output([*git, "rev-parse", "HEAD"]).decode().strip() == args.source_commit
            and subprocess.check_output([*git, "rev-parse", "HEAD^{tree}"]).decode().strip() == args.source_tree
            and not subprocess.check_output([*git, "status", "--porcelain"]).strip(),
            "ci_source_identity")
    output = args.output.absolute()
    diagnostics.stage("new_output", "filesystem")
    require(not output.exists() and output.resolve() == output and not output.is_relative_to(ROOT), "ci_new_output_required")
    output.mkdir(mode=0o700)
    context["output"] = output
    diagnostics.stage("private_io_setup", "filesystem")
    private = Path(tempfile.mkdtemp(prefix="samehost-ci-", dir=output))
    config = private / "docker-config"
    config.mkdir(mode=0o700)
    deadline = time.monotonic() + 1080
    receipt.update(source_commit=args.source_commit, source_tree=args.source_tree, allowance=allowance)
    owned, expected_names = {}, {}
    pull_completed = False
    created_state = False
    diagnostics.stage("initial_resources", "filesystem")
    initial_memory, initial_free, initial_swap = restore._diagnostic_capacity()
    diagnostics.data["initial_resources"] = {"memory_available_bytes": initial_memory,
        "root_available_bytes": initial_free, "swap_free_bytes": initial_swap}
    cleanup_mode = False
    storage_binding = None

    def storage():
        context["fixture"].recheck()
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
        diagnostics.data["latest_resources"] = {"memory_available_bytes": memory, "root_available_bytes": free}
        require(time.monotonic() < deadline and memory >= 2 * GIB and free >= 4 * GIB, "ci_deadline_or_resource_reserve")
        require(initial_free - free <= 4 * GIB, "ci_observed_docker_growth_limit")

    def docker(command, **kwargs):
        capacity()
        arguments = ["docker", "--config", str(config), "--host", "unix:///var/run/docker.sock", *command[1:]]
        kwargs["timeout"] = min(kwargs.get("timeout", 10), max(0.1, deadline - time.monotonic()))
        kwargs["env"] = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
        return restore._diagnostic_run(arguments, private_dir=private, check_capacity=capacity,
            synthetic_observer=diagnostics.observer(command_tool(command), command_operation(command)), **kwargs)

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
        diagnostics.stage("initial_admission", "filesystem")
        require(initial_free >= 10 * GIB and restore._diagnostic_capacity()[0] >= 4 * GIB, "ci_initial_headroom")
        for tool in ("docker", "zstd"):
            diagnostics.stage("host_" + tool + "_path", tool)
            path = Path("/usr/bin/" + tool)
            info = path.stat()
            require(path.is_file() and os.access(path, os.X_OK), "ci_" + tool + "_not_executable")
            diagnostics.data.setdefault("host_tools", {})[tool] = {"path": str(path), "resolved_path": str(path.resolve()),
                "bytes": info.st_size, "mode": info.st_mode, "uid": info.st_uid, "gid": info.st_gid}
            diagnostics.stage("host_" + tool + "_version", tool)
            version = restore._diagnostic_run([str(path), "--version"], private_dir=private, check_capacity=capacity,
                env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}, timeout=10,
                synthetic_observer=diagnostics.observer(tool))
            require(version.returncode == 0, "ci_" + tool + "_version_failed")
            diagnostics.data["host_tools"][tool]["version"] = version.stdout.strip()[:256]
        diagnostics.stage("docker_backing", "docker")
        info = restore._run(docker, ["docker", "info", "--format", "{{json .}}"], timeout=10)
        host = json.loads(info.stdout)
        require(info.returncode == 0 and host["Driver"] in ("overlay2", "overlayfs")
                and host["DockerRootDir"] == "/var/lib/docker", "ci_docker_backing_profile")
        receipt["docker_driver"] = host["Driver"]
        diagnostics.stage("fixed_synthetic_paths", "filesystem")
        require(not Path("/opt/costflow").exists() and not Path("/var/lib/costflow-ops").exists(), "ci_synthetic_paths_must_be_absent")
        paths = FixturePaths.create(diagnostics.stage, creation=receipt.setdefault("synthetic_fixture_creation", {}))
        context["fixture"] = paths
        context["bindings"].enter_context(fixture_binding(paths))
        receipt["synthetic_fixture_path_binding"] = paths.record()
        created_state = True
        diagnostics.stage("root_storage_binding", "filesystem")
        storage_binding = storage()
        receipt["root_storage_binding"] = storage_binding
        for identity in (IMAGE, IMAGE_ID):
            diagnostics.stage("cold_image_absence", "docker")
            present = restore._run(docker, ["docker", "image", "inspect", "--format", "{{.Id}}", identity], timeout=10)
            require(present.returncode != 0 and not present.stdout.strip()
                    and present.stderr.strip() == "Error response from daemon: No such image: " + identity,
                    "ci_cold_image_absence_unverified")
        receipt["image_pull_attempts"] = 1
        diagnostics.stage("single_image_pull", "docker")
        pulled = restore._run(docker, ["docker", "pull", "--quiet", "--platform", "linux/amd64", IMAGE], timeout=240)
        require(pulled.returncode == 0, "ci_single_pull_failed_no_retry")
        pull_completed = True
        diagnostics.stage("image_provenance", "docker")
        image_id, _ = restore._image_provenance(runner=docker, image=IMAGE, timeout=10)
        require(image_id == IMAGE_ID, "ci_exact_public_image_id")
        receipt["checks"]["exact_image_id"] = True
        diagnostics.stage("public_defaults", "filesystem")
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
        diagnostics.stage("pinned_startup", "docker")
        startup = restore._diagnostic_startup(runner=docker, budget={"image": IMAGE,
            "image_startup_sha256": restore._diagnostic_startup_digest(["docker-entrypoint.sh", "postgres", "-D", "/etc/postgresql"]), "timeout_seconds": 180})
        run_id = "20261003t000000z-synthetic-source"
        name = restore.CONTAINER_PREFIX + run_id
        sha = hashlib.sha256(source_dump.read_bytes()).hexdigest()
        expected_names[name] = (run_id, sha)
        diagnostics.stage("source_create", "docker")
        cid = restore._create_container(runner=docker, dump_path=source_dump, dump_sha256=sha, image=IMAGE,
            container_name=name, run_id=run_id, password="synthetic-fixture-only-password", timeout=10,
            memory_mib=768, cpus=1, network_none=True, pgdata_tmpfs_mib=256,
            diagnostic_startup_argv=startup, diagnostic_image_defaults=mounted)
        owned[cid] = (name, run_id, sha)
        diagnostics.stage("source_container_identity", "docker")
        restore._verify_container_identity(runner=docker, container_id=cid, container_name=name, image_id=IMAGE_ID, run_id=run_id, dump_sha256=sha, timeout=10)
        profile = {"image": IMAGE, "pgdata_tmpfs_mib": 256, "timeout_seconds": 180,
            "image_startup_sha256": restore._diagnostic_startup_digest(["docker-entrypoint.sh", "postgres", "-D", "/etc/postgresql"])}
        diagnostics.stage("source_isolation_resources", "docker")
        restore._verify_resource_limits(runner=docker, container_id=cid, memory_mib=768, cpus=1, timeout=10, log_none=True)
        restore._verify_diagnostic_isolation(runner=docker, container_id=cid, dump_path=source_dump, budget=profile, timeout=10)
        diagnostics.stage("source_ready", "pg_isready")
        restore._wait_ready(runner=docker, container_id=cid, database="postgres", timeout=5, sleeper=time.sleep, log_none=True)
        diagnostics.stage("source_role", "psql")
        restore._verify_restore_role(runner=docker, container_id=cid, database="postgres", timeout=10)
        diagnostics.stage("source_database", "docker")
        restore._create_restore_database(runner=docker, container_id=cid, database="fixture", timeout=10)
        diagnostics.stage("source_seed", "psql")
        scalar(cid, "fixture", SEED)
        diagnostics.stage("source_oracle", "psql")
        oracle = json.loads(scalar(cid, "fixture", ORACLE))
        require(oracle["version"] == 150008 and oracle["rows"] == 37, "ci_fixture_oracle")
        receipt["checks"]["supabase_150008_startup"] = True
        receipt["checks"]["network_none_no_ports_readonly_no_extra_caps"] = True
        diagnostics.stage("image_pg_dump_version", "pg_dump")
        version = restore._run(docker, ["docker", "exec", cid, "/usr/bin/pg_dump", "--version"], timeout=10)
        require(version.returncode == 0 and "15.8" in version.stdout, "ci_image_pg_dump_version_failed")
        diagnostics.data["image_pg_dump"] = {"path": "/usr/bin/pg_dump", "version": version.stdout.strip()[:256]}
        # Only a bounded synthetic pg_dump crosses Docker stdout into a private file.
        raw_dump = STATE / "fixture.dump"
        command = ["/usr/bin/docker", "--config", str(config), "--host", "unix:///var/run/docker.sock", "exec", cid,
                   "/usr/bin/pg_dump", "-U", restore.RESTORE_ROLE, "-d", "fixture", "-Fc"]
        fixture_stream(command, raw_dump, tool="pg_dump", timeout=30, private=private, capacity=capacity, diagnostics=diagnostics)
        diagnostics.stage("fixture_dump_readback", "filesystem")
        require(0 < raw_dump.stat().st_size <= 8 * MIB and raw_dump.read_bytes()[:5] == b"PGDMP", "ci_dump_bound")
        diagnostics.stage("source_remove", "docker")
        restore._verify_container_identity(runner=docker, container_id=cid, container_name=name, image_id=IMAGE_ID, run_id=run_id, dump_sha256=sha, timeout=10)
        require(restore._run(docker, ["docker", "rm", "--force", cid], timeout=10).returncode == 0, "ci_source_cleanup")
        owned.pop(cid)
        source_file = SOURCE / daily.allowed_names(datetime.now(UTC))[0]
        fixture_stream(["/usr/bin/zstd", "--compress", "--stdout", "--quiet", str(raw_dump)], source_file,
            tool="zstd", timeout=20, private=private, capacity=capacity, diagnostics=diagnostics)
        diagnostics.stage("fixture_compressed_readback", "filesystem")
        require(source_file.stat().st_size <= 8 * MIB, "ci_compressed_fixture_bound")
        source_file.chmod(0o644)
        diagnostics.stage("daily_precheck", "filesystem")
        captured = datetime.now(UTC)
        precheck = {"schema": "costflow.backup_daily_diagnostic.v1", "observed_at": captured.isoformat(),
            "host_resources": daily.preflight.observe(), "daily": fixture_diagnose(captured), "restore_admitted": False}
        receipt["source_daily_precheck"] = summary(precheck["daily"])
        require(precheck["daily"].get("status") == "diagnostic_observation" and "selected" in precheck["daily"],
                "ci_daily_precheck_not_selected")
        diagnostics.stage("precheck_persist", "filesystem")
        precheck_sha = write_private(STATE / "precheck.json", precheck)
        selected = precheck["daily"]["selected"]
        diagnostics.stage("decoder_identity_read", "zstd")
        decoder_sha = hashlib.sha256(Path("/usr/bin/zstd").read_bytes()).hexdigest()
        diagnostics.stage("decode_budget", "filesystem")
        budget = {"schema": "costflow.same_host_decode_budget.v1", "instance_id": "lhins-aj1j9uqu",
            "accepted_decision_reference": "synthetic-test-only-no-production", "precheck_sha256": precheck_sha,
            "source_dump_name": source_file.name, "source_dump_sha256": selected["sha256"], "source_bytes": selected["bytes"],
            "decoder_sha256": decoder_sha, "maximum_decoded_bytes": 16 * MIB,
            "timeout_seconds": 30, "production_memory_reserve_bytes": 2 * GIB, "helper_memory_reserve_bytes": 128 * MIB,
            "production_root_reserve_bytes": 4 * GIB, "additional_root_peak_bytes": 20 * MIB, "swap_free_floor_bytes": 0}
        sha_budget = write_private(STATE / "decode-budget.json", budget)
        stream = io.StringIO()
        diagnostics.stage("bounded_decode", "zstd")
        code = restore.main(["--same-host-decode", "--budget-json", str(STATE / "decode-budget.json"),
            "--expected-budget-sha256", sha_budget, "--precheck-json", str(STATE / "precheck.json"),
            "--json-out", str(STATE / "decode-result.json"), "--apply"], stdout=stream,
            synthetic_decode_observer=diagnostics.observer("zstd"))
        decoded = json.loads(stream.getvalue())
        receipt["decode_result"] = summary(decoded)
        require(code == 0 and decoded["status"] == "decoded_source_bound"
                and decoded["decoded_sha256"] == hashlib.sha256(raw_dump.read_bytes()).hexdigest(), "ci_real_decode_binding")
        receipt["checks"]["bounded_decode_bound_source"] = True
        dump = STATE / decoded["decoded_basename"]
        for phase, seconds in (("positive", 180), ("controller-loss", 45)):
            diagnostics.stage(phase + "_fresh_precheck", "filesystem")
            capacity()
            captured = datetime.now(UTC)
            fresh = {**precheck, "observed_at": captured.isoformat(), "host_resources": daily.preflight.observe(), "daily": fixture_diagnose(captured)}
            receipt.setdefault("trial_prechecks", {})[phase] = summary(fresh["daily"])
            require(fresh["daily"].get("status") == "diagnostic_observation" and "selected" in fresh["daily"],
                    "ci_trial_precheck_not_selected")
            fresh_path = STATE / (phase + "-precheck.json")
            fresh_sha = write_private(fresh_path, fresh)
            diagnostics.stage(phase + "_budget", "filesystem")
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
            evidence_path = STATE / (phase + "-diagnostics.json")
            script = "import sys,runpy\nsys.path.insert(0," + repr(str(ROOT)) + ")\nn=runpy.run_path(" + repr(str(Path(__file__).resolve())) + ")\n"
            script += "sys.exit(n['controller_entry'](" + repr(controller_args) + "," + repr(run_id) + "," + repr(phase) + ",n['Path'](" + repr(str(evidence_path)) + ")," + repr(paths.record()) + "))"
            diagnostics.stage(phase + "_spawn")
            child, child_out, child_err = spawn_controller(script, private)
            try:
                diagnostics.stage(phase + "_flight", "docker")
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
                    diagnostics.stage("positive_oracle_pause", "psql")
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
                    diagnostics.stage("positive_controller_finish")
                    os.kill(child.pid, signal.SIGCONT)
                    require(child.wait(timeout=seconds + 15) == 0, "ci_positive_controller_failed")
                    owned.pop(cid)
                else:
                    diagnostics.stage("controller_loss_SIGKILL")
                    os.kill(child.pid, signal.SIGKILL)
                    require(child.wait(timeout=5) == -signal.SIGKILL, "ci_controller_not_killed")
                    receipt["checks"]["controller_SIGKILL_observed"] = True
                    diagnostics.stage("controller_loss_intrinsic_expiry", "docker")
                    finish = time.monotonic() + seconds + 10
                    while inspect(cid)["State"]["Running"]:
                        capacity()
                        require(time.monotonic() < finish, "ci_intrinsic_expiry_not_observed")
                        time.sleep(0.25)
                    require(inspect(cid)["State"]["OOMKilled"] is False, "ci_expiry_was_not_oom")
                    receipt["checks"]["intrinsic_expiry_after_controller_loss"] = True
                    diagnostics.stage("controller_loss_owned_cleanup", "docker")
                    stream = io.StringIO()
                    code = restore.main(["--same-host-cleanup", "--budget-json", str(trial_path), "--expected-budget-sha256", trial_sha,
                        "--json-out", str(STATE / "controller-loss-cleanup.json"), "--remove-owned-decoded"], stdout=stream)
                    receipt["owned_loss_cleanup_result"] = summary(json.loads(stream.getvalue()))
                    require(code == 0 and not dump.exists(), "ci_owned_loss_cleanup_failed")
                    owned.pop(cid)
                    receipt["checks"]["owned_cleanup_after_loss"] = True
            finally:
                try:
                    if child.poll() is None:
                        os.kill(child.pid, signal.SIGCONT)
                        child.kill()
                    child.wait(timeout=5)
                finally:
                    collect_controller(phase, child, child_out, child_err, evidence_path, receipt, diagnostics)
                    child_out.close()
                    child_err.close()
        receipt["status"] = "passed"
    except (Exception, KeyboardInterrupt) as error:
        diagnostics.fail(error)
        receipt["error_code"] = error.error_code if isinstance(error, (restore.RestoreFailure, FixturePathRejected)) else "ci_synthetic_operation_failed"
    finally:
        deadline = time.monotonic() + 120  # Reserved exact owned cleanup is independent of work admission.
        cleanup_mode = True
        cleanup_errors = []
        for cid, (name, run_id, sha) in list(owned.items()):
            diagnostics.stage("final_owned_cleanup", "docker")
            try:
                restore._verify_container_identity(runner=docker, container_id=cid, container_name=name, image_id=IMAGE_ID,
                    run_id=run_id, dump_sha256=sha, timeout=10)
                require(restore._run(docker, ["docker", "rm", "--force", cid], timeout=10).returncode == 0, "ci_owned_cleanup")
            except Exception as error:
                diagnostics.fail(error)
                cleanup_errors.append("container_identity_or_removal_unverified")
        # Verify every exact run name, including unknown creation results; no label-wide deletion.
        for name in expected_names:
            diagnostics.stage("final_exact_name_absence", "docker")
            try:
                result = restore._run(docker, ["docker", "ps", "-aq", "--filter", "name=^/" + name + "$"], timeout=10)
                require(result.returncode == 0 and not result.stdout.strip(), "ci_owned_absence_failed")
            except Exception as error:
                diagnostics.fail(error)
                cleanup_errors.append("owned_container_absence_unverified")
        receipt["owned_container_cleanup"] = not cleanup_errors
        receipt["private_synthetic_files_remain_until_ephemeral_VM_teardown"] = (
            created_state or receipt.get("synthetic_fixture_creation", {}).get("residue_possible", False))
        receipt["image_pull_completed"] = pull_completed
        receipt["partial_pull_disposal_observed"] = False
        receipt["image_disposal_policy"] = "ephemeral hosted VM teardown; teardown not observed here"
        if cleanup_errors:
            receipt.update(status="cleanup_incomplete", cleanup_errors=cleanup_errors)
        write_receipt(receipt, diagnostics, context)
    return 0 if receipt["status"] == "passed" else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--run", action="store_true")
    group.add_argument("--validate-only", action="store_true")
    group.add_argument("--batch-controls", action="store_true")
    group.add_argument("--validate-batch-controls", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tree")
    args = parser.parse_args(argv)
    if args.batch_controls or args.validate_batch_controls:
        from tests import native_same_host_batch_controls as controls

        require(args.output is not None, "ci_output_required")
        if args.validate_batch_controls:
            controls.read_report(args.output / "receipt.json")
            return 0
        return controls.run(args)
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
