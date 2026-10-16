"""Portable cloud-only setup/check entry point; never deploys or publishes."""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import importlib.metadata
import io
import json
import os
import posixpath
import re
import selectors
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
import venv
import xml.etree.ElementTree as ET
from contextlib import redirect_stdout
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "requirements/cloud-dev.lock"
UNSIGNED_RAW_LIMIT = 1024 * 1024
UNSIGNED_UPLOAD_LIMIT = 2 * 1024 * 1024
GIT_PREFLIGHT_TIMEOUT = 30
GIT_PREFLIGHT_OUTPUT_LIMIT = 1024 * 1024
SOURCE_BYTE_MATERIALS = (
    "scripts/qa/shipping-observation/install-plan.json",
    "scripts/qa/shipping-observation/README.md",
    "scripts/qa/shipping-observation/dispatch-plan.json",
    "scripts/qa/shipping-observation/signing-shipping-observed-unqualified.yml",
    "scripts/qa/shipping-observation/signing-shipping-dispatch-only.yml",
    "scripts/cloud_windows_payload_qa_binding.json",
    "scripts/CostFlowPublicRootObserver.cs",
    "scripts/CostFlowPublicRootConfirmation.cs",
    "docs/rehearsal/same-host-recovery-tat-proposal-20261003/resource-preflight.command.txt",
    "docs/rehearsal/daily-diagnostic-owner-update-proposal-20261003/new.command.txt",
)
PG9_STREAM_LIMIT = 4 * 1024 * 1024
PG9_REPORT_LIMIT = 1024 * 1024
PG9_REPORT_NAMES = ("identity.json", "qt.json", "junit.xml", "sql.json", "process-cleanup.json", "phase.json", "legacy-diagnostics.json", "source-preflight.json")
PG9_FRAME_PREFIX = "CF_PG9_REPORT_V1 "
PG9_PHASES = ("identity", "qt", "one", "nine")
PG9_MODULE_GROUPS = ("component8", "legacy1")
PG9_EXPORT_PHASES = ("identity", "qt", "one", *PG9_MODULE_GROUPS, "nine")
PG9_LEGACY_TMP = Path("/tmp/costflow-pg9-legacy")
PG9_LEGACY_TMP_BYTES = 128 * 1024**2
SMOKE = [
    "tests/test_source_refresh_field_protection.py",
    "tests/test_runtime_snapshot_transfer.py",
    "tests/test_flow_bundle.py",
    "tests/test_runtime_snapshot_cache.py",
]
PG = [
    "tests/test_speed_lark_publication_postgres.py",
    "tests/test_publication_input_admission_postgres.py",
    "tests/test_source_refresh_history_compat_postgres.py",
    "tests/test_source_inventory_collisions_postgres.py",
]
QUALIFICATION = {
    "finance-windows": [
        "tests/test_financial_ledger_desktop_postgres.py",
        "tests/test_financial_ledger_network_postgres.py",
        "tests/test_snapshot_cancellation_network.py",
        "tests/test_sse_cancellation_network.py",
    ],
    "finance-pg": [
        "tests/test_ledger_decision_accounting_postgres.py",
        "tests/test_financial_ledger_postgres.py",
        "tests/test_financial_authority_postgres.py",
        "tests/test_contract_financial_rollup_postgres.py",
    ],
}
# Windows runner-native integration is deliberately distinct from PG15 proof.
QUALIFICATION_PG = {"finance-windows": 170011, "finance-pg": 150008}


class SourceBindingError(RuntimeError):
    """Identify a fixed source-binding predicate without paths or Git output."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def check_qualification_platform(command: str) -> None:
    if os.environ.get("PYTEST_ADDOPTS", "").strip():
        raise RuntimeError("Remove PYTEST_ADDOPTS for fixed financial qualification")
    if command == "finance-windows" and os.name != "nt":
        raise RuntimeError("Real Windows required for financial desktop qualification")


def check_qualification_database(command: str) -> None:
    import psycopg

    check_test_database()
    with psycopg.connect(os.environ["COSTFLOW_TEST_POSTGRES_DSN"]) as connection:
        actual = int(connection.execute("show server_version_num").fetchone()[0])
    if actual != QUALIFICATION_PG[command]:
        raise RuntimeError(f"Qualification PostgreSQL version mismatch: {actual}")


def require_complete_qualification(output: Path, command: str) -> None:
    """Missing/empty/skipped reports are not successful qualification."""
    root = ET.parse(output / "junit.xml").getroot()
    suites = list(root.iter("testsuite"))
    counts = {
        key: sum(int(suite.get(key, "0")) for suite in suites)
        for key in ("tests", "failures", "errors", "skipped")
    }
    cases = list(root.iter("testcase"))
    nodes = json.loads((ROOT / "scripts/cloud_qualification_nodes.json").read_text())[command]
    expected = set()
    for node in nodes:
        module, *classes, name = node.split("::")
        expected.add((".".join([module[:-3].replace("/", "."), *classes]), name))
    actual = {(case.get("classname"), case.get("name")) for case in cases}
    if (not cases or counts["tests"] != len(cases) or len(cases) != len(expected)
            or actual != expected
            or any(counts[key] for key in ("failures", "errors", "skipped"))
            or any(case.find(tag) is not None for case in cases
                   for tag in ("failure", "error", "skipped"))):
        raise RuntimeError("Incomplete financial qualification; inspect JUnit")


def run(*args: str, env: dict | None = None) -> None:
    subprocess.run(args, cwd=ROOT, env=env, check=True)


def check_python() -> None:
    expected = (ROOT / ".python-version").read_text().strip()
    actual = ".".join(map(str, sys.version_info[:3]))
    if actual != expected:
        raise RuntimeError(
            f"Use Python {expected}; actual {actual}. No automatic interpreter change."
        )


def check_locks() -> None:
    recorded = json.loads((ROOT / "requirements/cloud-locks.json").read_text())
    expected = {
        "requirements.txt",
        "requirements-dev.txt",
        "business_api/requirements.txt",
        "requirements/cloud-dev.in",
        "requirements/cloud-build.in",
        "requirements/cloud-dev.lock",
        "requirements/cloud-build.lock",
    }
    if set(recorded["sha256"]) != expected:
        raise RuntimeError("Lock manifest file set differs from the reviewed inputs")
    for name, digest in recorded["sha256"].items():
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest:
            raise RuntimeError(
                f"Dependency input/lock drift: {name}; explicitly regenerate and review"
            )


def setup_ops_sdk(destination: Path) -> None:
    """Reuse setup for the optional pinned ops sidecar; never touch app locks."""
    destination = destination.absolute()
    if (destination.exists() or destination.is_symlink()
            or destination != destination.resolve()
            or ROOT == destination or ROOT in destination.parents
            or Path(sys.prefix).resolve() == destination.resolve()
            or Path(sys.prefix).resolve() in destination.parents
            or any(parent.is_symlink() for parent in destination.parents)):
        raise RuntimeError("Ops SDK requires a fresh path outside the repository and application runtime")
    environment = {key: value for key, value in os.environ.items() if not key.startswith("TENCENTCLOUD_")}
    run(sys.executable, "-I", "-B", "-m", "venv", str(destination), env=environment)
    python = destination / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    run(str(python), "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check", "install",
        "--require-hashes", "--only-binary=:all:", "--index-url", "https://pypi.org/simple",
        "-r", str(ROOT / "requirements/tencent-tat-readonly-sdk.txt"), env=environment)
    run(str(python), "-I", "-B", "-m", "pip", "--isolated", "check", env=environment)
    probe = ("import importlib.util,sys; s=importlib.util.spec_from_file_location('sdk_probe',sys.argv[1]); "
             "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); m._sdk()")
    run(str(python), "-I", "-B", "-c", probe, str(ROOT / "scripts/tencent_tat_readonly.py"), env=environment)
    print(json.dumps({"status": "ops_sdk_ready", "sdk_python": str(python),
                      "application_runtime_modified": False, "cloud_calls": 0}))


def check_runtime() -> dict:
    """Check the active locked distributions; never install or change the runtime."""
    try:
        from packaging.requirements import Requirement
    except ImportError:
        raise RuntimeError("Locked runtime dependency checker unavailable; run setup") from None
    checked, mismatches = 0, 0
    for name in ("cloud-build.lock", "cloud-dev.lock"):
        for line in (ROOT / "requirements" / name).read_text().splitlines():
            if not line or not line[0].isalnum():
                continue
            requirement = Requirement(line.removesuffix("\\").strip())
            if requirement.marker and not requirement.marker.evaluate():
                continue
            checked += 1
            try:
                version = importlib.metadata.version(requirement.name)
            except importlib.metadata.PackageNotFoundError:
                mismatches += 1
                continue
            mismatches += not requirement.specifier.contains(version)
    if not checked or mismatches:
        raise RuntimeError(f"Locked runtime mismatch: {mismatches} of {checked} requirements")
    for name in ("tencentcloud-sdk-python-common", "tencentcloud-sdk-python-lighthouse"):
        try:
            importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue
        raise RuntimeError("Optional Tencent SDK must remain outside the application runtime")
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "check"],
            cwd=ROOT, capture_output=True, timeout=60, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("Runtime dependency consistency check failed") from None
    if result.returncode != 0:
        raise RuntimeError("Runtime dependency consistency check failed")
    return {"active_locked_requirements": checked, "lock_mismatches": 0,
            "optional_tencent_sdk_in_application_venv": False, "pip_check": "passed"}


def git_preflight(repository: Path, *args: str, phase: str, env: dict | None = None) -> str:
    """Read local Git state without prompts, lazy fetches or unbounded pipe waits."""
    child_env = dict(os.environ if env is None else env)
    child_env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_NO_LAZY_FETCH="1",
                     GIT_ALLOW_PROTOCOL="", GIT_PAGER="cat")
    command = ["git", "--no-pager", "-c", "credential.helper=", "-c", "core.askPass=",
               "-c", "core.fsmonitor=false", "-C", str(repository), *args]
    print(json.dumps({"git_preflight": phase, "state": "start"}), file=sys.stderr, flush=True)
    # Regular files avoid communicate() waiting for a descendant that inherited a pipe.
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.run(command, env=child_env, stdin=subprocess.DEVNULL,
                                     stdout=output, stderr=errors, timeout=GIT_PREFLIGHT_TIMEOUT,
                                     check=False)
        except subprocess.TimeoutExpired:
            print(json.dumps({"git_preflight": phase, "state": "timeout"}), file=sys.stderr, flush=True)
            raise RuntimeError(f"Local Git preflight timed out: {phase}") from None
        if process.returncode != 0:
            print(json.dumps({"git_preflight": phase, "state": "failed"}), file=sys.stderr, flush=True)
            raise RuntimeError(f"Local Git preflight failed: {phase}")
        output.seek(0)
        raw = output.read(GIT_PREFLIGHT_OUTPUT_LIMIT + 1)
        if len(raw) > GIT_PREFLIGHT_OUTPUT_LIMIT:
            raise RuntimeError(f"Local Git preflight output exceeds cap: {phase}")
        try:
            result = raw.decode("utf-8")
        except UnicodeError:
            raise RuntimeError(f"Local Git preflight output invalid: {phase}") from None
    print(json.dumps({"git_preflight": phase, "state": "complete"}), file=sys.stderr, flush=True)
    return result


def check_material_bytes(*, env: dict | None = None) -> int:
    """Compare only versioned fixed materials to HEAD, without text conversion."""
    entries = git_preflight(ROOT, "ls-tree", "-z", "HEAD", "--", *SOURCE_BYTE_MATERIALS,
                            phase="source.material-blobs", env=env).split("\0")
    expected = {}
    for entry in filter(None, entries):
        metadata, name = entry.split("\t", 1)
        mode, kind, blob = metadata.split()
        if (name not in SOURCE_BYTE_MATERIALS or mode not in {"100644", "100755"}
                or kind != "blob" or re.fullmatch(r"[0-9a-f]{40}", blob) is None):
            raise SourceBindingError("Protected source material layout rejected", "SOURCE_MATERIAL_LAYOUT_REJECTED")
        path = ROOT / name
        if (not path.is_file() or any(part.is_symlink() or part.is_junction()
                                     for part in (path, *path.parents) if part != ROOT)):
            raise SourceBindingError("Protected source material layout rejected", "SOURCE_MATERIAL_LAYOUT_REJECTED")
        expected[name] = blob
    if expected:
        # --no-filters binds the bytes actually used by the runner, not Git's clean view.
        actual = git_preflight(ROOT, "hash-object", "--no-filters", "--", *expected,
                               phase="source.material-worktree", env=env).splitlines()
        if actual != list(expected.values()):
            raise SourceBindingError("Protected working-tree bytes differ from source blobs", "SOURCE_WORKTREE_BYTES_DIFFER")
    return len(expected)


def check_source(commit: str, tree: str, attempt: str = "1", *, env: dict | None = None) -> dict:
    """Bind an unsigned experiment to immutable, clean source before setup/build."""
    if any(not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{40}", value) is None
           for value in (commit, tree)):
        raise SourceBindingError("Unsigned source requires lowercase full commit and tree SHA", "SOURCE_PIN_FORMAT_REJECTED")
    if attempt != "1":
        raise SourceBindingError("Unsigned experiment permits attempt 1 only", "SOURCE_ATTEMPT_REJECTED")
    actual = {
        "commit": git_preflight(ROOT, "rev-parse", "HEAD", phase="source.commit", env=env).strip(),
        "tree": git_preflight(ROOT, "rev-parse", "HEAD^{tree}", phase="source.tree", env=env).strip(),
    }
    if actual != {"commit": commit, "tree": tree}:
        raise SourceBindingError("Unsigned source commit/tree mismatch", "SOURCE_COMMIT_TREE_DIFFER")
    if git_preflight(ROOT, "status", "--porcelain", "--untracked-files=all", phase="source.clean", env=env):
        raise SourceBindingError("Unsigned source requires a clean checkout", "SOURCE_DIRTY_REJECTED")
    check_material_bytes(env=env)
    return {**actual, "run_attempt": 1, "clean": True, "release_qualified": False}


def unsigned_evidence(build: Path, destination: str, commit: str, tree: str,
                      attempt: str, build_status: str) -> dict:
    """Stage only small source-bound evidence; binaries and build logs stay ephemeral."""
    binding = check_source(commit, tree, attempt)
    if build_status not in {"success", "failure", "cancelled", "skipped"}:
        raise RuntimeError("Invalid unsigned build outcome")
    build = Path(build)
    if build.is_symlink():
        raise RuntimeError("Unsigned evidence refuses symlink input")
    build = build.resolve()
    if build == ROOT or ROOT in build.parents:
        raise RuntimeError("Unsigned build evidence must be outside the repository")
    contents: dict[str, bytes] = {}
    for name in ("identity.json", "unsigned-build.json", "self-test.txt"):
        path = build / name
        if path.is_symlink():
            raise RuntimeError("Unsigned evidence refuses symlink input")
        if path.exists():
            if not path.is_file() or path.stat().st_size > UNSIGNED_RAW_LIMIT:
                raise RuntimeError("Unsigned evidence file is invalid or too large")
            raw = path.read_bytes()
            if len(raw) > UNSIGNED_RAW_LIMIT:
                raise RuntimeError("Unsigned evidence file exceeds raw limit")
            contents[name] = raw
    if build_status == "success":
        if set(contents) != {"identity.json", "unsigned-build.json", "self-test.txt"}:
            raise RuntimeError("Unsigned success is missing required evidence")
        try:
            source = json.loads(contents["identity.json"])
            result = json.loads(contents["unsigned-build.json"])
            self_test = contents["self-test.txt"].decode("utf-8")
        except (ValueError, UnicodeError) as exc:
            raise RuntimeError("Unsigned evidence JSON invalid") from exc
        if (not isinstance(source, dict) or not isinstance(result, dict)
                or source.get("head") != commit or source.get("tree") != tree
                or source.get("dirty") is not False
                or source.get("release_qualified") is not False
                or source.get("command") != "build-unsigned"
                or source.get("platform") != "win32"
                or result.get("schema") != "costflow.unsigned_build.v1"
                or result.get("source") != {"commit": commit, "tree": tree}
                or result.get("release_qualified") is not False
                or result.get("self_test_sha256") != hashlib.sha256(contents["self-test.txt"]).hexdigest()
                or not self_test.splitlines() or self_test.splitlines()[-1] != "SELFTEST_OK"
                or "SELFTEST_FAILED" in self_test):
            raise RuntimeError("Unsigned evidence source/self-test mismatch")
        executable = result.get("executable")
        if (not isinstance(executable, dict) or set(executable) != {"name", "bytes", "sha256"}
                or executable.get("name") != "CostFlow.exe"
                or type(executable.get("bytes")) is not int or executable["bytes"] <= 0
                or not isinstance(executable.get("sha256"), str)
                or re.fullmatch(r"[0-9a-f]{64}", executable["sha256"]) is None):
            raise RuntimeError("Unsigned executable descriptor invalid")
        executable_path = build / "dist" / "CostFlow" / "CostFlow.exe"
        if any(path.is_symlink() for path in (build / "dist", executable_path.parent, executable_path)):
            raise RuntimeError("Unsigned executable path must not be a symlink")
        if not executable_path.is_file() or executable_path.stat().st_size != executable["bytes"]:
            raise RuntimeError("Unsigned executable bytes missing or mismatched")
        digest = hashlib.sha256()
        with executable_path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != executable["sha256"]:
            raise RuntimeError("Unsigned executable hash mismatch")
    receipt = {
        "schema": "costflow.unsigned_packaging_evidence.v1", "source": binding,
        "build_status": build_status, "passed": build_status == "success",
        "release_qualified": False, "signed_qualified": False, "gui_qualified": False,
        "raw_limit_bytes": UNSIGNED_RAW_LIMIT, "upload_limit_bytes": UNSIGNED_UPLOAD_LIMIT,
        "retention_days": 1,
        "files": {name: {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                  for name, raw in contents.items()},
    }
    contents["receipt.json"] = (json.dumps(receipt, indent=2) + "\n").encode()
    if sum(map(len, contents.values())) > UNSIGNED_RAW_LIMIT:
        raise RuntimeError("Unsigned evidence exceeds aggregate raw limit")
    output = fresh_output(destination)
    for name, raw in contents.items():
        (output / name).write_bytes(raw)
    # Four fixed short filenames + ZIP metadata are far below the reserved 1 MiB.
    # upload-artifact must use compression-level: 0 and this directory only.
    return receipt


def check_test_database() -> None:
    """Fail closed before a test fixture can write to a supplied database."""
    for name in (
        "PGSERVICE",
        "PGSERVICEFILE",
        "PGHOSTADDR",
        "PGOPTIONS",
        "COSTFLOW_TEST_POSTGRES_SCHEMA",
    ):
        if os.environ.get(name):
            raise RuntimeError(f"Remove alternate libpq routing variable {name} for this task")
    if os.environ.get("COSTFLOW_TEST_POSTGRES_TARGET", "shadow") != "shadow":
        raise RuntimeError("Only a disposable shadow target is supported")
    for name, role in (
        ("COSTFLOW_TEST_POSTGRES_DSN", "costflow_business"),
        ("COSTFLOW_TEST_POSTGRES_ADMIN_DSN", "postgres"),
    ):
        value = os.environ.get(name, "")
        target = urlsplit(value)
        if (
            target.scheme not in ("postgres", "postgresql")
            or target.hostname != "127.0.0.1"
            or target.path != "/costflow_shadow"
            or target.username != role
            or target.query
            or target.fragment
            or target.port is None
        ):
            raise RuntimeError(
                f"{name} must explicitly target the disposable loopback costflow_shadow"
            )
    runtime = urlsplit(os.environ["COSTFLOW_TEST_POSTGRES_DSN"])
    admin = urlsplit(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"])
    if runtime.port != admin.port:
        raise RuntimeError("Disposable runtime/admin ports must match")


def fresh_output(value: str) -> Path:
    result = Path(value).resolve()
    if result == ROOT or ROOT in result.parents:
        raise RuntimeError("Evidence/build output must be a new directory outside the repository")
    result.mkdir(parents=True, exist_ok=False)
    return result


def identity() -> dict:
    """Hash source contents, never record secrets, environment values or DSNs."""
    names = (
        git_preflight(ROOT, "ls-files", "--cached", "--others", "--exclude-standard", "-z",
                      phase="identity.files")
        .split("\0")
    )
    hashes = {}
    for name in sorted(set(filter(None, names))):
        path = ROOT / name
        hashes[name] = (
            hashlib.sha256(path.read_bytes()).hexdigest()
            if path.is_file() and not path.is_symlink()
            else "absent-or-symlink"
        )
    packages = {}
    for name in ("psycopg", "psycopg-pool", "fastapi", "starlette", "anyio", "pytest"):
        try:
            packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            packages[name] = None
    return {
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "required_python": (ROOT / ".python-version").read_text().strip(),
        "lock_sha256": {
            name: hashes["requirements/" + name] for name in ("cloud-build.lock", "cloud-dev.lock")
        },
        "source_content_sha256": hashlib.sha256(
            json.dumps(hashes, sort_keys=True).encode()
        ).hexdigest(),
        "source_file_count": len(hashes),
        "scripts_sha256": {
            name: hashes["scripts/" + name] for name in ("cloud_dev.py", "cloud_workload.py")
        },
        "head": git_preflight(ROOT, "rev-parse", "HEAD", phase="identity.commit").strip(),
        "tree": git_preflight(ROOT, "rev-parse", "HEAD^{tree}", phase="identity.tree").strip(),
        "dirty": bool(git_preflight(ROOT, "status", "--porcelain", phase="identity.clean")),
        "packages": packages,
        "release_qualified": False,
    }


def save_identity(output: Path, command: str) -> None:
    result = identity()
    result["command"] = command
    if command in ("pg", "workload", *QUALIFICATION):
        import psycopg

        with psycopg.connect(os.environ["COSTFLOW_TEST_POSTGRES_DSN"]) as connection:
            result["postgres_version"] = connection.execute("select version()").fetchone()[0]
    (output / "identity.json").write_text(json.dumps(result, indent=2), encoding="utf-8")


def prepare_signing_policy(expected_commit: str, expected_tree: str) -> dict:
    """Measure a clean source into the existing disabled policy; never enable it."""
    try:
        from scripts import release_signing_preflight as signing
    except ModuleNotFoundError:
        import release_signing_preflight as signing
    check_source(expected_commit, expected_tree)
    check_python()
    check_locks()
    policy = json.loads((ROOT / "scripts/cloud_signing_policy.json").read_text())
    signing.check_policy(policy)
    version = re.search(r'__version__\s*=\s*"([^"]+)"',
                        (ROOT / "costflow/__init__.py").read_text())
    if version is None:
        raise RuntimeError("Committed release version unavailable")
    policy["source"] = {
        "commit": expected_commit, "tree": expected_tree, "release_version": version[1],
        "python": (ROOT / ".python-version").read_text().strip(),
        "lock_manifest_sha256": signing._sha256(ROOT / "requirements/cloud-locks.json"),
    }
    policy["recipe_sha256"] = {
        name: signing._sha256(ROOT / name) for name in policy["recipe_sha256"]
    }
    signing.check_policy(policy)
    check_source(expected_commit, expected_tree)
    return policy


def runtime_definition() -> dict:
    """Reviewed public artifacts for a separate ordinary-user Linux runtime."""
    definition = json.loads((ROOT / "requirements/cloud-test-runtime.json").read_text())
    if (definition["schema"] != "costflow.cloud_test_runtime.v1"
            or definition["platform"] != "linux/amd64"
            or any(re.fullmatch(r"[a-z/]+@sha256:[0-9a-f]{64}", definition[key]["reference"]) is None
                   for key in ("python", "postgres", "abi"))
            or definition["pwsh"]["url"] != "https://github.com/PowerShell/PowerShell/releases/download/"
            f"v{definition['pwsh']['version']}/powershell-{definition['pwsh']['version']}-linux-x64.tar.gz"
            or re.fullmatch(r"[0-9a-f]{64}", definition["pwsh"]["sha256"]) is None):
        raise RuntimeError("Cloud test runtime artifact definition rejected")
    compressed = sum(definition[key]["compressed_bytes"] for key in ("python", "postgres", "abi"))
    if compressed + definition["pwsh"]["bytes"] > definition["bounds"]["maximum_download_bytes"]:
        raise RuntimeError("Cloud test runtime download budget exceeded")
    return definition


def runtime_location(value: Path) -> Path:
    """Refuse symlinks, application checkouts and active interpreter locations."""
    path = value.absolute()
    prefix = Path(sys.prefix).resolve()
    if (path != path.resolve() or any(item.is_symlink() for item in (path, *path.parents))
            or path in (ROOT, prefix) or ROOT in path.parents or prefix in path.parents
            or path in ROOT.parents
            or (path in prefix.parents and prefix not in (path / "python", path / "venv-linked"))
            or not path.name.startswith("CostFlow-cloud-runtime-")):
        raise RuntimeError("Cloud test runtime requires an independent literal task directory")
    return path


def prepare_test_runtime(value: Path, component: str) -> dict:
    """Install one pinned component once; failures/partial state are never retried."""
    if sys.platform != "linux" or os.geteuid() == 0:
        raise RuntimeError("Cloud test runtime requires ordinary Linux identity")
    definition = runtime_definition()
    runtime = runtime_location(value)
    runtime.mkdir(mode=0o700, exist_ok=True)
    if runtime.stat().st_uid != os.geteuid() or runtime.stat().st_mode & 0o077:
        raise RuntimeError("Cloud test runtime ownership/mode mismatch")
    if shutil.disk_usage(runtime).free < definition["bounds"]["minimum_free_bytes"]:
        raise RuntimeError("Cloud test runtime disk headroom insufficient")
    evidence = runtime / "evidence"
    if evidence.is_symlink():
        raise RuntimeError("Cloud test runtime evidence symlink refused")
    evidence.mkdir(mode=0o700, exist_ok=True)
    report = evidence / f"install-{component}.json"
    if report.exists() or report.is_symlink():
        raise RuntimeError("Cloud test runtime attempt already recorded; preserve and inspect it")
    record = {"schema": "costflow.cloud_test_runtime_install.v1", "component": component,
              "uid": os.geteuid(), "runtime": str(runtime), "passed": False,
              "definition_sha256": hashlib.sha256(
                  (ROOT / "requirements/cloud-test-runtime.json").read_bytes()).hexdigest(),
              "stages": [], "container": {"state": "not_created"},
              "production_used": False, "original_host_prepare_qualified": False}

    def persist():
        report.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    def command(stage, argv, timeout=30):
        entry = {"stage": stage, "complete": False}
        record["stages"].append(entry)
        persist()
        # No inherited Python, credential, signing, Docker or package configuration.
        environment = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C", "LC_ALL": "C",
                       "PYTHONDONTWRITEBYTECODE": "1"}
        if component == "dependencies":
            # Preserve the platform's existing transport settings verbatim;
            # never substitute a proxy, index, credentials or Python settings.
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                        "http_proxy", "https_proxy", "all_proxy", "no_proxy"):
                if key in os.environ:
                    environment[key] = os.environ[key]
        if component == "pwsh":
            for category in ("CACHE", "CONFIG", "DATA"):
                directory = runtime / ("pwsh-" + category.lower())
                directory.mkdir(mode=0o700, exist_ok=True)
                environment[f"XDG_{category}_HOME"] = str(directory)
        output = evidence / f"{component}-{stage}.log"
        start = time.monotonic()
        with output.open("xb") as stream:
            result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=stream,
                                    stderr=subprocess.STDOUT, env=environment, timeout=timeout,
                                    check=False)
        entry.update(returncode=result.returncode, seconds=round(time.monotonic() - start, 3),
                     complete=True, log_bytes=output.stat().st_size)
        persist()
        if output.stat().st_size > 1024 * 1024 or result.returncode:
            raise RuntimeError(f"Cloud test runtime stage failed: {stage}")
        return output.read_text(encoding="utf-8")

    persist()
    try:
        if component == "pwsh":
            item = definition[component]
            archive, destination = runtime / "powershell.tar.gz", runtime / "pwsh"
            if archive.exists() or destination.exists():
                raise RuntimeError("Cloud test runtime artifact path already exists")
            digest, count = hashlib.sha256(), 0
            deadline = time.monotonic() + definition["bounds"]["download_timeout_seconds"]
            # Official source denial terminates this attempt; no mirror/fallback.
            with urlopen(item["url"], timeout=definition["bounds"]["download_timeout_seconds"]) as source:
                with archive.open("xb") as output:
                    while chunk := source.read(1024 * 1024):
                        if time.monotonic() >= deadline:
                            raise RuntimeError("PowerShell total download deadline exceeded")
                        count += len(chunk)
                        if count > item["bytes"]:
                            raise RuntimeError("PowerShell download size exceeded")
                        digest.update(chunk)
                        output.write(chunk)
            if count != item["bytes"] or digest.hexdigest() != item["sha256"]:
                raise RuntimeError("PowerShell download identity mismatch")
            record["archive"] = {"bytes": count, "sha256": digest.hexdigest(), "url": item["url"]}
            persist()
            destination.mkdir(mode=0o700)
            with tarfile.open(archive) as source:
                source.extractall(destination, filter="data")
            # Microsoft's archive has no executable bit; installation grants
            # only its owner execution, never system/user/group permissions.
            (destination / "pwsh").chmod(0o700)
            command("version", [str(destination / "pwsh"), "-NoLogo", "-NoProfile",
                                "-NonInteractive", "-Command", "$PSVersionTable.PSVersion.ToString()"])
        elif component == "dependencies":
            command("setup", [str(runtime / "python/bin/python3.13"), "-I", "-B", str(ROOT / "scripts/cloud_dev.py"),
                              "setup", "--symlinks", "--venv", str(runtime / "venv-linked")],
                    definition["bounds"]["setup_timeout_seconds"])
        else:
            item = definition[component]
            config = runtime / "docker-config"
            if config.is_symlink():
                raise RuntimeError("Cloud test runtime Docker configuration symlink refused")
            config.mkdir(mode=0o700, exist_ok=True)
            if any(config.iterdir()):
                raise RuntimeError("Cloud test runtime Docker configuration must be empty")
            docker = ["docker", "--host", "unix:///var/run/docker.sock", "--config", str(config)]
            command("pull", [*docker, "pull", "--platform", definition["platform"], item["reference"]],
                    definition["bounds"]["pull_timeout_seconds"])
            image = json.loads(command("image", [*docker, "image", "inspect", item["reference"]]))[0]
            if (image["Os"] != "linux" or image["Architecture"] != "amd64"
                    or item["reference"] not in image["RepoDigests"]):
                raise RuntimeError("Cloud test runtime image identity mismatch")
            record["image"] = {key: image[key] for key in ("Id", "Os", "Architecture", "RepoDigests", "Size")}
            persist()
            if component == "python":
                name, nonce = "costflow-runtime-" + uuid4().hex, uuid4().hex
                record["container"] = {"state": "planned", "name": name, "nonce": nonce,
                                       "image_id": image["Id"]}
                persist()
                identifier = command("create", [*docker, "create", "--name", name,
                    "--label", "costflow.runtime=" + nonce, "--network", "none", "--user", "1000:1000",
                    "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "--cpus", str(definition["bounds"]["cpus"]), "--memory", str(definition["bounds"]["memory_bytes"]),
                    "--pids-limit", str(definition["bounds"]["pids"]), "--entrypoint", "/bin/true", image["Id"]]).strip()
                record["container"].update(state="created", id=identifier)
                persist()
                try:
                    destination = runtime / component
                    if destination.exists() or destination.is_symlink():
                        raise RuntimeError("Cloud test runtime destination already exists")
                    destination.mkdir(mode=0o700)
                    command("copy", [*docker, "cp", identifier + ":/usr/local/.", str(destination)], 90)
                    version = command("version", [str(destination / "bin/python3.13"), "-I", "-B", "--version"])
                    if version.strip() != "Python " + item["version"]:
                        raise RuntimeError("Cloud test runtime Python version mismatch")
                except BaseException as error:
                    record.setdefault("failure", {"type": type(error).__name__, "message": str(error)})
                    raise
                finally:
                    identity = json.loads(command("container-identity", [*docker, "inspect", identifier]))[0]
                    if (identity["Id"] != identifier or identity["Image"] != image["Id"]
                            or identity["Name"] != "/" + name
                            or identity["Config"]["Labels"].get("costflow.runtime") != nonce
                            or identity["Config"]["User"] != "1000:1000"):
                        raise RuntimeError("Cloud test runtime container cleanup identity mismatch")
                    command("remove", [*docker, "rm", identifier])
                    remaining = command("absence", [*docker, "ps", "-a", "--no-trunc", "--format", "{{.ID}}",
                                                     "--filter", "id=" + identifier]).strip()
                    if remaining:
                        raise RuntimeError("Cloud test runtime container absence unproved")
                    record["container"]["absent"] = True
                    persist()
        record["passed"] = True
    except BaseException as error:
        record.setdefault("failure", {"type": type(error).__name__, "message": str(error)})
        raise
    finally:
        persist()
    return record


def test_runtime_smoke(value: Path, component: str) -> dict:
    """Functional evidence for isolated software, never original native qualification."""
    if sys.platform != "linux" or os.geteuid() == 0:
        raise RuntimeError("Cloud runtime smoke requires ordinary Linux identity")
    runtime, definition = runtime_location(value), runtime_definition()
    output = runtime / "evidence" / f"smoke-{component}.json"
    if (runtime.is_symlink() or (runtime / "evidence").is_symlink()
            or runtime.stat().st_uid != os.geteuid() or runtime.stat().st_mode & 0o077):
        raise RuntimeError("Cloud runtime smoke ownership/mode mismatch")
    if output.exists() or output.is_symlink():
        raise RuntimeError("Cloud runtime smoke already recorded; preserve first result")
    record = {"component": component, "passed": False, "uid": os.geteuid(),
              "original_host_prepare_qualified": False, "native_nodes_qualified": False,
              "container": {"state": "not_created"}}
    environment = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C", "LC_ALL": "C",
                   "PYTHONDONTWRITEBYTECODE": "1"}

    def persist():
        output.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    def run(stage, argv, timeout=30):
        log = output.with_name(f"smoke-{component}-{stage}.log")
        with log.open("xb") as stream:
            result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=stream,
                stderr=subprocess.STDOUT, env=environment, timeout=timeout, check=False)
        if result.returncode or log.stat().st_size > 1024 * 1024:
            raise RuntimeError(f"Cloud runtime smoke failed: {stage} ({result.returncode})")
        return log.read_text()

    persist()
    try:
        if component == "python":
            code = (
                "import os,fcntl,signal,json,sys; assert sys.version_info[:3]==(3,13,7); "
                "fd=os.memfd_create('costflow-runtime',os.MFD_ALLOW_SEALING); "
                "os.write(fd,b'owned'); "
                "seals=fcntl.F_SEAL_SEAL|fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_GROW|fcntl.F_SEAL_WRITE; "
                "fcntl.fcntl(fd,fcntl.F_ADD_SEALS,seals); "
                "assert fcntl.fcntl(fd,fcntl.F_GET_SEALS)==seals; "
                "os.lseek(fd,0,0); assert os.read(fd,5)==b'owned'; os.close(fd); "
                "pidfd=os.pidfd_open(os.getpid()); signal.pidfd_send_signal(pidfd,0); os.close(pidfd); "
                "cpus=os.sched_getaffinity(0); os.sched_setaffinity(0,{min(cpus)}); "
                "assert os.sched_getaffinity(0)=={min(cpus)}; "
                "print(json.dumps({'memfd_seal_readback':True,'pidfd_open_and_signal0':True,"
                "'affinity_readback':True,'fds_closed':True,'uid':os.geteuid()}))"
            )
            record["functional"] = json.loads(run("api", [str(runtime / "python/bin/python3.13"),
                                                        "-I", "-B", "-c", code]))
        elif component == "pwsh":
            for category in ("CACHE", "CONFIG", "DATA"):
                environment[f"XDG_{category}_HOME"] = str(runtime / ("pwsh-" + category.lower()))
            source, library = runtime / "shim.c", runtime / "shim.so"
            with source.open("x") as stream:
                stream.write("int costflow_fixture(void){return 1;}\n")
            run("gcc", ["gcc", "-shared", "-fPIC", "-Wall", "-Werror", str(source), "-o", str(library)])
            code = ('using System.Runtime.InteropServices; public class CostFlowRuntimeProbe {'
                    f'[DllImport({json.dumps(str(library))},EntryPoint="costflow_fixture")] '
                    'public static extern int Value(); }')
            if "'" in code or "\n" in code:
                raise RuntimeError("Cloud runtime shim path rejected")
            result = run("dllimport", [str(runtime / "pwsh/pwsh"), "-NoLogo", "-NoProfile",
                "-NonInteractive", "-Command", "$ErrorActionPreference='Stop'; "
                f"Add-Type -TypeDefinition '{code}'; "
                "if ([CostFlowRuntimeProbe]::Value() -ne 1) {exit 2}; "
                "$PSVersionTable.PSVersion.ToString()"])
            if result.strip() != definition["pwsh"]["version"]:
                raise RuntimeError("Cloud runtime PowerShell version mismatch")
            record["functional"] = {"version": result.strip(), "gcc_add_type_dllimport_return": 1}
        else:
            docker = ["docker", "--host", "unix:///var/run/docker.sock", "--config", str(runtime / "docker-config")]
            item = definition[component]
            image = json.loads(run("image", [*docker, "image", "inspect", item["reference"]]))[0]
            if (image["Os"] != "linux" or image["Architecture"] != "amd64"
                    or item["reference"] not in image["RepoDigests"]):
                raise RuntimeError("Cloud runtime smoke image mismatch")
            name, nonce = "costflow-runtime-" + uuid4().hex, uuid4().hex
            record["container"] = {"state": "planned", "name": name, "nonce": nonce, "image_id": image["Id"]}
            persist()
            payload = "set -eu; test \"$(id -u)\" != 0; timeout --version; bash --version; uname -m"
            user = "1000:1000"
            if component == "postgres":
                user = "postgres"
                payload = """set -eu
test "$(id -u)" != 0
export PATH=/usr/lib/postgresql/16/bin:/usr/bin:/bin
for tool in initdb postgres psql pg_ctl pg_dump pg_restore pg_isready createdb pg_dumpall; do "$tool" --version; done
test -f /usr/share/postgresql/16/postgres.bki
test -f /usr/share/postgresql/16/extension/hstore.control
test -f /usr/lib/postgresql/16/lib/hstore.so
mkdir -m 700 /tmp/costflow /tmp/costflow/socket
initdb -D /tmp/costflow/data -L /usr/share/postgresql/16 -U synthetic --auth-local=trust --auth-host=reject --no-locale --encoding=UTF8
postgres -D /tmp/costflow/data -k /tmp/costflow/socket -p 55439 -c listen_addresses= -c shared_buffers=16MB -c max_connections=8 > /tmp/costflow/server.log 2>&1 &
server=$!
cleanup() { kill -TERM "$server" 2>/dev/null || true; wait "$server" || true; }
trap cleanup EXIT HUP INT TERM
ready=0
for iteration in $(seq 1 100); do if pg_isready -h /tmp/costflow/socket -p 55439 -U synthetic >/dev/null; then ready=1; break; fi; sleep .05; done
test "$ready" = 1
createdb -h /tmp/costflow/socket -p 55439 -U synthetic synthetic
psql -AtX -v ON_ERROR_STOP=1 -h /tmp/costflow/socket -p 55439 -U synthetic -d synthetic -c "CREATE EXTENSION hstore; CREATE TABLE fixture(id integer); INSERT INTO fixture VALUES(1); SELECT current_setting('server_version_num'), current_setting('listen_addresses'), 'a=>b'::hstore->'a';"
pg_dump -h /tmp/costflow/socket -p 55439 -U synthetic -d synthetic -Fc -f /tmp/costflow/dump
pg_restore --list /tmp/costflow/dump
pg_dumpall -h /tmp/costflow/socket -p 55439 -U synthetic --globals-only > /tmp/costflow/globals.sql
pg_ctl -D /tmp/costflow/data -m fast -w stop
wait "$server"
trap - EXIT HUP INT TERM
if pg_isready -h /tmp/costflow/socket -p 55439 -U synthetic; then exit 9; fi
printf 'CF_SOCKET_HSTORE_DUMP_LIST_STOP_PASSED\\n'
"""
            identifier = run("create", [*docker, "create", "--name", name, "--label", "costflow.runtime=" + nonce,
                "--network", "none", "--user", user, "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--cpus", str(definition["bounds"]["cpus"]),
                "--memory", str(definition["bounds"]["memory_bytes"]), "--pids-limit", str(definition["bounds"]["pids"]),
                "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=192m,mode=1777", "--entrypoint", "/usr/bin/timeout",
                image["Id"], "--signal=TERM", "--kill-after=5s", "50s", "/bin/sh", "-c", payload]).strip()
            record["container"].update(state="created", id=identifier)
            persist()
            try:
                result = run("functional", [*docker, "start", "-a", identifier], definition["bounds"]["smoke_timeout_seconds"])
                if component == "postgres" and ("160015||b" not in result or "CF_SOCKET_HSTORE_DUMP_LIST_STOP_PASSED" not in result):
                    raise RuntimeError("Cloud runtime PostgreSQL functional evidence incomplete")
                record["functional"] = {"network": "none", "nonroot": True, "version": item.get("version"),
                                        "socket_hstore_dump_list_stop": component == "postgres"}
            except BaseException as error:
                record.setdefault("failure", {"type": type(error).__name__, "message": str(error)})
                raise
            finally:
                identity = json.loads(run("identity", [*docker, "inspect", identifier]))[0]
                if (identity["Id"] != identifier or identity["Image"] != image["Id"]
                        or identity["Config"]["User"] != user or identity["Name"] != "/" + name
                        or identity["Config"]["Labels"].get("costflow.runtime") != nonce):
                    raise RuntimeError("Cloud runtime smoke cleanup identity mismatch")
                run("remove", [*docker, "rm", "-f", identifier])
                if run("absence", [*docker, "ps", "-a", "--no-trunc", "--format", "{{.ID}}", "--filter", "id=" + identifier]).strip():
                    raise RuntimeError("Cloud runtime smoke container absence unproved")
                record["container"]["absent"] = True
        record["passed"] = True
    except BaseException as error:
        record.setdefault("failure", {"type": type(error).__name__, "message": str(error)})
        raise
    finally:
        persist()
    return record


def pg9_command(argv: list[str], path: Path, seconds: float) -> tuple[int, str]:
    """Capture both streams from process start; stop at the byte/time limit."""
    deadline = time.monotonic() + seconds
    with path.open("xb") as stream:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, start_new_session=True,
            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"})
        total = 0
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("CF_PG9_COMMAND_DEADLINE")
                    for key, _ in selector.select(min(remaining, 0.1)):
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        available = PG9_STREAM_LIMIT - total
                        stream.write(chunk[:available])
                        stream.flush()
                        total += min(len(chunk), available)
                        if len(chunk) > available:
                            raise RuntimeError("CF_PG9_LOG_LIMIT")
                code = process.wait(timeout=max(0.01, deadline - time.monotonic()))
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
            process.stdout.close()
            stream.flush()
            os.fsync(stream.fileno())
    return code, path.read_bytes().decode("utf-8", errors="replace")


def pg9_selected_nodes(phase: str) -> list[str]:
    nodes = json.loads((ROOT / "scripts/ci_native_nodeids.json").read_text())["pg9"]
    if len(nodes) != len(set(nodes)) or len(nodes) != 9:
        raise RuntimeError("CF_PG9_NODES")
    if phase in {"identity", "qt"}:
        return []
    if phase == "nine":
        return nodes
    if phase in PG9_MODULE_GROUPS:
        modules = {"component8": ("tests/test_component_sql_contract_native.py", 8),
                   "legacy1": ("tests/test_backup_legacy_terminal.py", 1)}
        selected = [node for node in nodes if node.split("::", 1)[0] == modules[phase][0]]
        if len(selected) != modules[phase][1]:
            raise RuntimeError("CF_PG9_MODULE_NODES")
        return selected
    if phase != "one":
        raise RuntimeError("CF_PG9_PHASE")
    node = "tests/test_component_sql_contract_native.py::test_real_psql_executor_catalog_variables_transactions_and_role_defaults"
    if node not in nodes:
        raise RuntimeError("CF_PG9_MINIMUM_NODE")
    return [node]


def pg9_check_junit(path: Path, selected: list[str]) -> None:
    cases = list(ET.parse(path).getroot().iter("testcase"))
    expected = {(node.split("::")[0][:-3].replace("/", "."), node.split("::")[-1]) for node in selected}
    actual = {(case.get("classname"), case.get("name")) for case in cases}
    if (actual != expected or len(cases) != len(selected)
            or any(case.find(tag) is not None for case in cases for tag in ("failure", "error", "skipped"))):
        raise RuntimeError("CF_PG9_JUNIT")


def pg9_aggregate_modules(output: Path) -> dict:
    """Index both complete original SQL files; aggregate JUnit without merging SQL keys."""
    index = {"schema": "costflow.pg9.module_sql_index.v1", "module_reports": {}}
    suites = ET.Element("testsuites", name="retained PG9")
    for group in PG9_MODULE_GROUPS:
        sql = output / group / "sql.json"
        if not sql.exists():
            index["module_reports"][group] = {"state": "missing", "path": group + "/sql.json"}
        else:
            if sql.is_symlink() or not sql.is_file() or sql.stat().st_size > PG9_REPORT_LIMIT:
                raise RuntimeError("CF_PG9_MODULE_SQL_PATH_OR_SIZE")
            data = sql.read_bytes()
            index["module_reports"][group] = {"state": "present", "path": group + "/sql.json",
                                               "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        junit = output / group / "junit.xml"
        if junit.exists():
            if junit.is_symlink() or junit.stat().st_size > PG9_REPORT_LIMIT:
                raise RuntimeError("CF_PG9_MODULE_JUNIT_PATH_OR_SIZE")
            source = ET.parse(junit).getroot()
            suites.extend([source] if source.tag == "testsuite" else list(source))
    with (output / "sql.json").open("x") as stream:
        json.dump(index, stream, indent=2)
        stream.write("\n")
    with (output / "junit.xml").open("xb") as stream:
        ET.ElementTree(suites).write(stream, encoding="utf-8", xml_declaration=True)
    return index


def pg9_module_sequence(output: Path, seconds: float) -> int:
    """Both modules share the original nine-stage budget and fresh process/output state."""
    deadline = time.monotonic() + min(seconds, runtime_definition()["pg9_container"]["nine_seconds"]) - 8
    failure = None
    try:
        if any((output / group).exists() or (output / group).is_symlink() for group in PG9_MODULE_GROUPS):
            raise RuntimeError("CF_PG9_MODULE_OUTPUT_EXISTING")
        for group in PG9_MODULE_GROUPS:
            remaining = deadline - time.monotonic()
            limit = remaining - 5
            if limit <= 0:
                raise TimeoutError("CF_PG9_MODULE_DEADLINE")
            completed = subprocess.run(["/usr/bin/timeout", "--signal=TERM", "--kill-after=5s", str(limit) + "s",
                sys.executable, "-I", "-B", str(ROOT / "scripts/cloud_dev.py"), "pg9-container-side",
                "--phase", group, "--output", str(output / group), "--budget-seconds", str(limit)],
                stdin=subprocess.DEVNULL, timeout=remaining, check=False)
            if completed.returncode:
                raise RuntimeError("CF_PG9_GROUP_" + group.upper() + "_EXIT_" + str(completed.returncode))
    except BaseException as error:
        failure = error
    try:
        index = pg9_aggregate_modules(output)
        if failure is None:
            if any(item["state"] != "present" for item in index["module_reports"].values()):
                raise RuntimeError("CF_PG9_MODULE_SQL_MISSING")
            pg9_check_junit(output / "junit.xml", pg9_selected_nodes("nine"))
    except BaseException:
        if failure is None:
            raise
        traceback.print_exc()
    if failure is not None:
        raise failure
    return 0


def pg9_legacy_diagnostics(output: Path, pytest_root: Path | None = None, *, exec_authorized: bool = False) -> dict:
    """Read only: relevant mountinfo, date inode/mode, and shebang interpreter identity."""
    pytest_root = pytest_root if pytest_root is not None else output / "pytest"
    result = {"exec_authorized": exec_authorized, "mount_or_mode_changed": False, "pytest_root": str(pytest_root),
              "mountinfo_source": "/proc/self/mountinfo", "mounts": [], "date_files": []}
    paths = sorted({*pytest_root.glob("**/valid/bin/date"), *pytest_root.glob("**/damaged/bin/date")})
    if len(paths) > 8:
        raise RuntimeError("CF_PG9_DIAGNOSTIC_PATH_LIMIT")
    result["date_files_state"] = "observed" if paths else "not_found"
    relevant = [output, ROOT, Path(sys.executable), pytest_root, Path("/tmp"), Path("/var/lib/postgresql/data"), *paths]
    with Path("/proc/self/mountinfo").open() as stream:
        for line in stream:
            fields = line.rstrip().split()
            mount = Path(re.sub(r"\\(040|011|012|134)", lambda match: chr(int(match[1], 8)), fields[4]))
            if any(path == mount or mount in path.parents for path in relevant):
                if len(line) > 8192 or sum(len(item) for item in result["mounts"]) + len(line) > 65536:
                    raise RuntimeError("CF_PG9_DIAGNOSTIC_MOUNT_LIMIT")
                result["mounts"].append(line.rstrip())
    if exec_authorized:
        scratch = pytest_root.parent
        result["scratch_mount"] = {"path": str(scratch), "state": "missing"}
        if scratch.exists() or scratch.is_symlink():
            identity = scratch.lstat()
            filesystem = os.statvfs(scratch)
            result["scratch_mount"].update(state="observed", device=identity.st_dev, inode=identity.st_ino,
                mode=oct(identity.st_mode), uid=identity.st_uid, gid=identity.st_gid,
                is_symlink=scratch.is_symlink(), is_directory=scratch.is_dir(),
                capacity_bytes=filesystem.f_blocks * filesystem.f_frsize,
                noexec=bool(filesystem.f_flag & os.ST_NOEXEC))
    for path in paths:
        stat = path.lstat()
        row = {"path": str(path), "device": stat.st_dev, "inode": stat.st_ino,
               "mode": oct(stat.st_mode), "uid": stat.st_uid, "gid": stat.st_gid, "is_symlink": path.is_symlink()}
        if path.is_file() and not path.is_symlink():
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                line = os.read(fd, 512).split(b"\n", 1)[0].decode("utf-8", errors="replace")
            finally:
                os.close(fd)
            row["shebang"] = line if line.startswith("#!") else None
            if line.startswith("#!"):
                tokens = shlex.split(line[2:])
                names = tokens[:1]
                if tokens and Path(tokens[0]).name == "env" and len(tokens) == 2:
                    names.append(shutil.which(tokens[1], path="/usr/bin:/bin"))
                row["shebang_targets"] = []
                for name in filter(None, names):
                    target = Path(name)
                    if target.is_absolute() and target.is_file():
                        identity = target.stat()
                        row["shebang_targets"].append({"path": str(target), "resolved": str(target.resolve()),
                            "device": identity.st_dev, "inode": identity.st_ino, "mode": oct(identity.st_mode)})
        result["date_files"].append(row)
    return result


def pg9_check_legacy_scope(diagnostics: dict) -> None:
    """Accept only the dedicated exec tmpfs; parent/data mounts remain noexec."""
    scratch = diagnostics.get("scratch_mount", {})
    if (diagnostics.get("exec_authorized") is not True
            or diagnostics.get("pytest_root") != str(PG9_LEGACY_TMP / "pytest")
            or scratch.get("path") != str(PG9_LEGACY_TMP) or scratch.get("state") != "observed"
            or scratch.get("is_symlink") is not False or scratch.get("is_directory") is not True
            or (scratch.get("uid"), scratch.get("gid")) != (1000, 1000)
            or int(scratch.get("mode", "0"), 8) & 0o7777 != 0o700
            or scratch.get("capacity_bytes") != PG9_LEGACY_TMP_BYTES or scratch.get("noexec") is not False):
        raise RuntimeError("CF_PG9_LEGACY_EXEC_SCOPE")
    mounts = {}
    for line in diagnostics["mounts"]:
        fields = line.split()
        separator = fields.index("-")
        mount = re.sub(r"\\(040|011|012|134)", lambda match: chr(int(match[1], 8)), fields[4])
        mounts[mount] = (set(fields[5].split(",")), fields[separator + 1])
    for path, required in (("/", {"ro"}), (str(ROOT), {"ro"}),
            ("/tmp", {"rw", "nosuid", "nodev", "noexec"}),
            ("/var/lib/postgresql/data", {"rw", "nosuid", "nodev", "noexec"}),
            (str(PG9_LEGACY_TMP), {"rw", "nosuid", "nodev"})):
        options, kind = mounts.get(path, (set(), None))
        if (not required.issubset(options) or ("noexec" in options and path == str(PG9_LEGACY_TMP))
                or (path in {"/tmp", "/var/lib/postgresql/data", str(PG9_LEGACY_TMP)} and kind != "tmpfs")):
            raise RuntimeError("CF_PG9_LEGACY_EXEC_MOUNT")


def qt_dependency_location(runtime: Path, value: Path) -> Path:
    root = value.absolute()
    if (root != root.resolve() or root.is_symlink() or root.parent != runtime
            or not root.name.startswith("qt-dependencies-") or not root.is_dir()):
        raise RuntimeError("CF_QT_DEPENDENCY_PATH")
    return root


def qt_dependency_tree(root: Path) -> dict:
    """Hash a private tree without following links outside it or counting hardlinks twice."""
    files, inodes, total = {}, {}, 0
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            if not path.resolve().is_relative_to(root):
                raise RuntimeError("CF_QT_SYMLINK_ESCAPE")
            files[relative] = {"symlink": os.readlink(path)}
        elif path.is_file():
            stat = path.stat()
            inode = (stat.st_dev, stat.st_ino)
            if inode in inodes:
                files[relative] = {"hardlink": inodes[inode]}
            else:
                inodes[inode] = relative
                total += stat.st_size
                files[relative] = {"bytes": stat.st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        elif not path.is_dir():
            raise RuntimeError("CF_QT_SPECIAL_FILE")
    return {"files": files, "unique_regular_bytes": total}


def unpack_qt_dependencies(value: Path, dependency: Path) -> dict:
    """Offline unpack of the reviewed signed package closure, with no dpkg installation."""
    runtime = runtime_location(value)
    root = qt_dependency_location(runtime, dependency)
    lock_data = (ROOT / "requirements/cloud-qt-dependencies.json").read_bytes()
    lock = json.loads(lock_data)
    if (root / "dependency-plan.json").read_bytes() != lock_data:
        raise RuntimeError("CF_QT_DEPENDENCY_LOCK")
    destination = root / "extracted"
    receipt = root / "unpack-receipt.json"
    if receipt.exists() or destination.is_symlink() or (destination.exists() and any(destination.iterdir())):
        raise RuntimeError("CF_QT_UNPACK_EXISTING")
    if os.geteuid() != 1000 or os.getegid() != 1000:
        raise RuntimeError("CF_QT_UNPACK_UID")
    destination.mkdir(mode=0o700, exist_ok=True)
    record = {"passed": False, "lock_sha256": hashlib.sha256(lock_data).hexdigest(),
              "host_packages_modified": False, "maintainer_scripts_executed": False,
              "packages": [], "normalized_absolute_symlinks": []}
    deadline, total, links = time.monotonic() + 300, 0, []

    def target(name):
        relative = name.removeprefix("./")
        if relative.startswith("/") or ".." in Path(relative).parts:
            raise RuntimeError("CF_QT_ARCHIVE_ESCAPE")
        path = destination / relative
        if path.parent.resolve() != path.parent:
            raise RuntimeError("CF_QT_ARCHIVE_PARENT")
        return path

    try:
        if shutil.disk_usage(root).free < lock["bounds"]["minimum_disk_free_bytes"]:
            raise RuntimeError("CF_QT_UNPACK_DISK")
        for item in lock["packages"]:
            archive = root / "cache/archives" / Path(item["filename"]).name
            if (archive.is_symlink() or archive.stat().st_size != item["bytes"]
                    or hashlib.sha256(archive.read_bytes()).hexdigest() != item["sha256"]):
                raise RuntimeError("CF_QT_PACKAGE_HASH")
            remaining = min(30, deadline - time.monotonic())
            if remaining <= 0:
                raise TimeoutError("CF_QT_UNPACK_DEADLINE")
            with subprocess.Popen(["/usr/bin/timeout", "--kill-after=2s", str(remaining) + "s",
                    "/usr/bin/dpkg-deb", "--fsys-tarfile", str(archive)], stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}) as child:
                try:
                    with tarfile.open(fileobj=child.stdout, mode="r|") as source:
                        for member in source:
                            if time.monotonic() >= deadline:
                                raise TimeoutError("CF_QT_UNPACK_DEADLINE")
                            path = target(member.name)
                            if member.isdir():
                                path.mkdir(mode=0o755, parents=True, exist_ok=True)
                            elif member.isfile():
                                total += member.size
                                if total > lock["bounds"]["maximum_library_unpacked_bytes"]:
                                    raise RuntimeError("CF_QT_UNPACK_LIMIT")
                                path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                                with source.extractfile(member) as incoming, path.open("xb") as outgoing:
                                    shutil.copyfileobj(incoming, outgoing, 65536)
                                path.chmod(member.mode & 0o555 | 0o400)
                            elif member.issym() or member.islnk():
                                links.append((path, member.linkname, member.islnk()))
                            else:
                                raise RuntimeError("CF_QT_ARCHIVE_TYPE")
                    if child.wait(timeout=3) != 0:
                        raise RuntimeError("CF_QT_UNPACK_PROCESS")
                finally:
                    if child.poll() is None:
                        child.kill()
                    child.wait(timeout=3)
        for path, name, hardlink in links:
            path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            if hardlink:
                original = target(name)
                if original.is_symlink() or not original.is_file():
                    raise RuntimeError("CF_QT_HARDLINK_TARGET")
                os.link(original, path)
            else:
                normalized = posixpath.normpath(name.lstrip("/") if name.startswith("/")
                                                else posixpath.join(path.parent.relative_to(destination).as_posix(), name))
                if normalized == ".." or normalized.startswith("../"):
                    raise RuntimeError("CF_QT_SYMLINK_ESCAPE")
                relative = posixpath.relpath(normalized, path.parent.relative_to(destination).as_posix())
                path.symlink_to(relative)
                if name.startswith("/"):
                    record["normalized_absolute_symlinks"].append({"path": path.relative_to(destination).as_posix(),
                                                                  "original": name, "private_target": relative})
        tree = qt_dependency_tree(destination)
        record.update(tree=tree, packages=[{key: item[key] for key in ("package", "version", "sha256")}
                                          for item in lock["packages"]], passed=True)
    except BaseException as error:
        record.setdefault("failure", {"type": type(error).__name__, "code": str(error)})
        raise
    finally:
        with receipt.open("x") as stream:
            json.dump(record, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
    return record


def pg9_qt_dependencies(runtime: Path, dependency: Path) -> tuple[Path, dict]:
    root = qt_dependency_location(runtime, dependency)
    lock_data = (ROOT / "requirements/cloud-qt-dependencies.json").read_bytes()
    lock = json.loads(lock_data)
    receipt = json.loads((root / "unpack-receipt.json").read_text())
    tree = root / "extracted"
    if (tree.is_symlink() or tree.resolve() != tree or receipt.get("passed") is not True
            or receipt["lock_sha256"] != hashlib.sha256(lock_data).hexdigest()
            or receipt["packages"] != [{key: item[key] for key in ("package", "version", "sha256")} for item in lock["packages"]]
            or receipt["tree"]["unique_regular_bytes"] > lock["bounds"]["maximum_library_unpacked_bytes"]
            or receipt["tree"] != qt_dependency_tree(tree)):
        raise RuntimeError("CF_PG9_QT_DEPENDENCY_HASH")
    return tree, {"lock_sha256": receipt["lock_sha256"], "unique_regular_bytes": receipt["tree"]["unique_regular_bytes"],
                  "package_count": len(receipt["packages"]), "mount": "/cf/qt-deps",
                  "base_status_sha256": lock.get("base_status", {}).get("sha256"),
                  "loader_path": "/cf/qt-deps/usr/lib/x86_64-linux-gnu:/cf/qt-deps/lib/x86_64-linux-gnu",
                  "postgres_child_environment": {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}}


def export_pg9_reports(output: Path, phase: str, code: int, manifest: dict, selected: list[str]) -> None:
    """Export only bounded fixed reports before this process/container exits."""
    files = {}
    total = 0
    for name in PG9_REPORT_NAMES:
        path = output / name
        if not path.exists():
            files[name] = {"state": "missing"}
            continue
        if path.is_symlink() or not path.is_file() or path.stat().st_size > PG9_REPORT_LIMIT:
            raise RuntimeError("CF_PG9_REPORT_PATH_OR_SIZE")
        data = path.read_bytes()
        total += len(data)
        if total > PG9_REPORT_LIMIT:
            raise RuntimeError("CF_PG9_REPORT_LIMIT")
        files[name] = {"state": "present", "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                       "base64": base64.b64encode(data).decode("ascii")}
    frame = {"schema": "costflow.pg9.report.v1", "run_id": manifest["nonce"], "phase": phase,
             "source_sha256": manifest["sha256"], "selected_nodes": selected, "exit_code": code,
             "files": files, "export_complete": True}
    # A newline also separates the frame from pytest's progress line on failures.
    print("\n" + PG9_FRAME_PREFIX + json.dumps(frame, separators=(",", ":")), flush=True)


def pg9_qt_check(output: Path, dependencies: dict | None) -> dict:
    """Inspect the complete retained offscreen Qt path, then really import Widgets."""
    import PyQt6

    base = Path(PyQt6.__file__).parent
    targets = [next(base.glob(name + ".*.so")) for name in ("QtCore", "QtGui", "QtWidgets")]
    targets += [base / "Qt6/lib" / ("libQt6" + name + ".so.6") for name in ("Core", "Gui", "Widgets")]
    targets += [base / "Qt6/plugins/platforms/libqoffscreen.so"]
    result = {"loader_path": os.environ.get("LD_LIBRARY_PATH"), "dependencies": dependencies, "ldd": []}
    try:
        for target in targets:
            completed = subprocess.run(["/usr/bin/ldd", str(target)], capture_output=True, text=True,
                                       timeout=3, check=False)
            result["ldd"].append({"target": str(target), "exit_code": completed.returncode,
                                  "output": completed.stdout + completed.stderr})
            if completed.returncode or "not found" in completed.stdout + completed.stderr:
                raise RuntimeError("CF_PG9_QT_LOADER")
        from PyQt6 import QtCore, QtGui, QtWidgets

        result.update(modules=[module.__name__ for module in (QtCore, QtGui, QtWidgets)],
                      qt_version=QtCore.QT_VERSION_STR, pyqt_version=QtCore.PYQT_VERSION_STR)
        return result
    finally:
        (output / "qt.json").write_text(json.dumps(result, indent=2) + "\n")


def pg9_source_preflight(output: Path) -> dict:
    """No database: delayed symbols, original path predicates, resources and nine collectors."""
    sys.path.insert(0, str(ROOT))
    report = {"passed": False, "database_started": False, "fixtures_executed": False, "ancestors": []}
    for path in dict.fromkeys([Path("/"), Path("/tmp"), *reversed(output.parents), output]):
        info = path.lstat()
        report["ancestors"].append({"path": str(path), "device": info.st_dev, "inode": info.st_ino,
                                    "mode": oct(info.st_mode), "uid": info.st_uid, "gid": info.st_gid})
    try:
        symbols = []
        for node in ast.walk(ast.parse((ROOT / "scripts/phase9_local_dump_restore.py").read_bytes())):
            if not isinstance(node, ast.ImportFrom) or not (node.module or "").startswith("scripts"):
                continue
            for alias in node.names:
                module = importlib.import_module(node.module + "." + alias.name if node.module == "scripts" else node.module)
                if node.module != "scripts":
                    getattr(module, alias.name)
                symbols.append({"line": node.lineno, "module": module.__name__, "symbol": alias.name})
        report["delayed_symbols"] = symbols
        restore = importlib.import_module("scripts.phase9_local_dump_restore")
        marker = output / "source-preflight-marker.json"
        raw = b'{"preflight":"owned-file-only"}\n'
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, raw)
            os.fsync(fd)
        finally:
            os.close(fd)
        digest = hashlib.sha256(raw).hexdigest()
        if (restore._component_read({"path": str(marker), "bytes": len(raw), "sha256": digest},
                                    maximum=1024, collect=True)[1] != raw
                or restore._component_record(marker, digest) != {"preflight": "owned-file-only"}):
            raise RuntimeError("CF_PG9_PREFLIGHT_PRIVATE_FILE")
        report["private_file_adapter_checked"] = True
        resources = {}
        for relative in ("admin_service/backup.sh", "docs/recovery_coverage_manifest.template.json"):
            data = (ROOT / relative).read_bytes()
            if relative.endswith(".json"):
                json.loads(data)
            elif not data.startswith(b"#!/"):
                raise RuntimeError("CF_PG9_BACKUP_SOURCE")
            resources[relative] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        report["resources"] = resources
        import pytest

        class CollectOnly:
            nodes = []

            def pytest_collection_modifyitems(self, items):
                self.nodes = [item.nodeid for item in items]

            def pytest_fixture_setup(self, fixturedef, request):
                raise RuntimeError("CF_PG9_PREFLIGHT_FIXTURE_EXECUTION")

            def pytest_runtest_setup(self, item):
                raise RuntimeError("CF_PG9_PREFLIGHT_TEST_EXECUTION")

        collector = CollectOnly()
        with redirect_stdout(io.StringIO()) as captured:
            code = pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", *pg9_selected_nodes("nine")],
                               plugins=[collector])
        report.update(collected_nodes=collector.nodes, collection_stdout=captured.getvalue()[:8192])
        if code or len(collector.nodes) != 9 or set(collector.nodes) != set(pg9_selected_nodes("nine")):
            raise RuntimeError("CF_PG9_SOURCE_PREFLIGHT_COLLECTION")
        report["passed"] = True
        return report
    except BaseException as error:
        report["failure"] = {"type": type(error).__name__, "message": str(error)}
        raise
    finally:
        with (output / "source-preflight.json").open("x") as stream:
            json.dump(report, stream, indent=2)
            stream.write("\n")


def pg9_container_side(phase: str, output: Path, budget_seconds: float | None = None) -> int:
    """Keep real imports, plugins, fixtures and SQL assertions; export every exit."""
    import pwd

    output.mkdir(mode=0o700, parents=True)
    manifest = json.loads((ROOT / "source-manifest.json").read_text())
    selected = pg9_selected_nodes(phase)
    legacy_exec = phase == "legacy1" and "legacy_exec" in manifest
    pytest_root = PG9_LEGACY_TMP / "pytest" if legacy_exec else output / "pytest"
    code, pytest_exit = 1, None
    failure = None
    old_handler = signal.getsignal(signal.SIGTERM)

    def terminate(signum, frame):
        raise InterruptedError("CF_PG9_TERMINATED")

    signal.signal(signal.SIGTERM, terminate)
    try:
        if os.geteuid() != 1000 or os.getegid() != 1000 or pwd.getpwuid(1000).pw_name != "costflow":
            raise RuntimeError("CF_PG9_UID")
        for relative, digest in manifest["sha256"].items():
            data = (ROOT / relative).read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                raise RuntimeError("CF_PG9_BIND_CONTENT")
            if "git_blobs" in manifest and hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != manifest["git_blobs"][relative]:
                raise RuntimeError("CF_PG9_BIND_GIT_BLOB")
        check_python()
        check_locks()
        runtime = check_runtime()
        identity = {"uid": os.geteuid(), "gid": os.getegid(), "pid": os.getpid(), "python": sys.version.split()[0],
                    "executable": sys.executable, "base_prefix": sys.base_prefix, "runtime": runtime,
                    "bind_nonce": manifest["nonce"], "source_hashes_checked": len(manifest["sha256"]),
                    "pg_bin": "/usr/lib/postgresql/16/bin", "pg_share": "/usr/share/postgresql/16",
                    "original_host_prepare_qualified": False}
        if "git_blobs" in manifest:
            if set(manifest["git_blobs"]) != set(manifest["sha256"]):
                raise RuntimeError("CF_PG9_BIND_GIT_INVENTORY")
            identity.update(source_git_blobs=manifest["git_blobs"], source_commit=manifest["source_commit"],
                            source_tree=manifest["source_tree"])
        if legacy_exec:
            if manifest["legacy_exec"] != {"path": str(PG9_LEGACY_TMP), "bytes": PG9_LEGACY_TMP_BYTES}:
                raise RuntimeError("CF_PG9_LEGACY_EXEC_BIND")
            if pytest_root.exists() or pytest_root.is_symlink():
                raise RuntimeError("CF_PG9_LEGACY_TMP_EXISTING")
            scope = pg9_legacy_diagnostics(output, pytest_root, exec_authorized=True)
            pg9_check_legacy_scope(scope)
            identity["legacy_tmpfs"] = scope["scratch_mount"]
        if manifest.get("qt_dependencies"):
            if os.environ.get("LD_LIBRARY_PATH") != manifest["qt_dependencies"]["loader_path"]:
                raise RuntimeError("CF_PG9_QT_LOADER_PATH")
            if hashlib.sha256(Path("/var/lib/dpkg/status").read_bytes()).hexdigest() != manifest["qt_dependencies"]["base_status_sha256"]:
                raise RuntimeError("CF_PG9_QT_BASE_STATUS")
            identity["qt_dependencies"] = manifest["qt_dependencies"]
        if phase == "identity":
            pg9_source_preflight(output)
            clean = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
            identity["postgres_tool_environment"] = clean
            identity["postgres_tool_versions"] = {}
            for tool in runtime_definition()["postgres"]["tools"]:
                version = subprocess.run([identity["pg_bin"] + "/" + tool, "--version"], env=clean,
                                         capture_output=True, text=True, timeout=2, check=True)
                identity["postgres_tool_versions"][tool] = version.stdout.strip()
        (output / "identity.json").write_text(json.dumps(identity, indent=2) + "\n")
        if phase == "identity":
            code = 0
        elif phase == "qt":
            pg9_qt_check(output, manifest.get("qt_dependencies"))
            code = 0
        elif phase == "nine":
            code = pg9_module_sequence(output, budget_seconds if budget_seconds is not None
                                       else runtime_definition()["pg9_container"]["nine_seconds"])
        else:
            import pytest

            os.environ.update(COSTFLOW_TEST_PG_BIN=identity["pg_bin"], COSTFLOW_TEST_PG_SHARE=identity["pg_share"],
                              COSTFLOW_TEST_SQL_EVIDENCE=str(output / "sql.json"))
            pytest_exit = int(pytest.main(["-q", "-p", "no:cacheprovider", "--basetemp=" + str(pytest_root),
                                          "--junitxml=" + str(output / "junit.xml"), *selected]))
            code = pytest_exit
            if code == 0:
                pg9_check_junit(output / "junit.xml", selected)
    except BaseException as error:
        failure = {"type": type(error).__name__, "message": str(error)}
        traceback.print_exc()
        code = code or 1
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            remaining = []
            for entry in Path("/proc").iterdir():
                if entry.name.isdigit():
                    try:
                        if (entry / "comm").read_text().strip() in {"postgres", "pg_ctl", "initdb"}:
                            remaining.append(int(entry.name))
                    except FileNotFoundError:
                        continue
            sockets = {*output.glob("**/socket/.s.PGSQL.*"), *pytest_root.glob("**/socket/.s.PGSQL.*")}
            cleanup = {"pytest_exit": pytest_exit, "selected_nodes": selected,
                       "remaining_postgres_pids": remaining, "remaining_pg_socket_files": len(sockets),
                       "temporary_data": "private container tmpfs; removal pending"}
            (output / "process-cleanup.json").write_text(json.dumps(cleanup, indent=2) + "\n")
            if remaining or sockets:
                failure = failure or {"type": "RuntimeError", "message": "CF_PG9_PROCESS_CLEANUP"}
                code = code or 1
        except BaseException as error:
            failure = failure or {"type": type(error).__name__, "message": str(error)}
            code = code or 1
            traceback.print_exc()
        if phase == "legacy1":
            try:
                diagnostics = pg9_legacy_diagnostics(output, pytest_root, exec_authorized=legacy_exec)
                with (output / "legacy-diagnostics.json").open("x") as stream:
                    json.dump(diagnostics, stream, indent=2)
                    stream.write("\n")
            except BaseException as error:
                failure = failure or {"type": type(error).__name__, "message": str(error)}
                code = code or 1
                traceback.print_exc()
        try:
            state = {"phase": phase, "exit_code": code, "pytest_exit": pytest_exit,
                     "selected_nodes": selected, "failure": failure}
            (output / "phase.json").write_text(json.dumps(state, indent=2) + "\n")
            export_pg9_reports(output, phase, code, manifest, selected)
        finally:
            signal.signal(signal.SIGTERM, old_handler)
    return code


def pg9_container_entry(output: Path, *, source_preflight_only: bool = False) -> int:
    """Single attached entry: identity, Qt, one real node, then all nine once."""
    deadline = time.monotonic() + runtime_definition()["pg9_container"]["container_seconds"] - 10
    for phase in (("identity",) if source_preflight_only else PG9_PHASES):
        remaining = deadline - time.monotonic()
        seconds = min(runtime_definition()["pg9_container"][phase + "_seconds"], int(remaining) - 5)
        if seconds <= 0:
            return 124
        result = subprocess.run(["/usr/bin/timeout", "--signal=TERM", "--kill-after=5s", str(seconds) + "s",
            sys.executable, "-I", "-B", str(ROOT / "scripts/cloud_dev.py"), "pg9-container-side",
            "--phase", phase, "--output", str(output / phase), "--budget-seconds", str(seconds)], stdin=subprocess.DEVNULL,
            timeout=min(remaining, seconds + 6), check=False)
        if result.returncode:
            return result.returncode
    return 0


def collect_pg9_reports(log: Path, output: Path, manifest: dict) -> dict:
    """Validate and persist complete stdout frames before exact container cleanup."""
    phases = {}
    incomplete = []
    for line in log.read_bytes().splitlines():
        if not line.startswith(PG9_FRAME_PREFIX.encode()):
            continue
        try:
            frame = json.loads(line[len(PG9_FRAME_PREFIX):])
        except json.JSONDecodeError:
            incomplete.append({"code": "CF_PG9_TRUNCATED_EXPORT", "captured_bytes": len(line)})
            continue
        phase = frame["phase"]
        if (frame.get("schema") != "costflow.pg9.report.v1" or frame.get("export_complete") is not True
                or phase not in PG9_EXPORT_PHASES or phase in phases or frame["run_id"] != manifest["nonce"]
                or frame["source_sha256"] != manifest["sha256"]
                or frame["selected_nodes"] != pg9_selected_nodes(phase)
                or set(frame["files"]) != set(PG9_REPORT_NAMES)):
            raise RuntimeError("CF_PG9_EXPORT_IDENTITY")
        phase_dir = output / "nine" / phase if phase in PG9_MODULE_GROUPS else output / phase
        if (phase_dir.is_symlink() or phase_dir.resolve() != phase_dir
                or (phase_dir.exists() and (phase != "nine" or not any(group in phases for group in PG9_MODULE_GROUPS)))):
            raise RuntimeError("CF_PG9_EXPORT_PATH")
        phase_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        missing, total = [], 0
        proof = {"exit_code": frame["exit_code"], "selected_nodes": frame["selected_nodes"],
                 "run_id": frame["run_id"], "files": {}, "reports_persisted_before_cleanup": True}
        for name, item in frame["files"].items():
            if item["state"] == "missing":
                missing.append(name)
                proof["files"][name] = {"state": "missing"}
                continue
            if item["state"] != "present" or not isinstance(item["bytes"], int) or not 0 <= item["bytes"] <= PG9_REPORT_LIMIT:
                raise RuntimeError("CF_PG9_EXPORT_SIZE")
            data = base64.b64decode(item["base64"], validate=True)
            total += len(data)
            if len(data) != item["bytes"] or hashlib.sha256(data).hexdigest() != item["sha256"] or total > PG9_REPORT_LIMIT:
                raise RuntimeError("CF_PG9_EXPORT_HASH")
            path = phase_dir / name
            with path.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
                raise RuntimeError("CF_PG9_EXPORT_READBACK")
            proof["files"][name] = {key: item[key] for key in ("state", "bytes", "sha256")}
        proof["missing_reports"] = missing
        phases[phase] = proof
        with (phase_dir / "export-readback.json").open("x") as stream:
            json.dump(proof, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
    if incomplete:
        with (output / "export-errors.json").open("x") as stream:
            json.dump(incomplete, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
    return phases


def pg9_export_order(phases: dict) -> bool:
    ordered = list(phases)
    if "nine" not in phases:
        return ordered == list(PG9_EXPORT_PHASES[:len(ordered)]) and not any(group in phases for group in PG9_MODULE_GROUPS)
    groups = [group for group in PG9_MODULE_GROUPS if group in phases]
    if (groups != list(PG9_MODULE_GROUPS[:len(groups)])
            or ordered != ["identity", "qt", "one", *groups, "nine"]
            or any(phases[phase]["exit_code"] for phase in ("identity", "qt", "one"))):
        return False
    if len(groups) == 2 and phases["component8"]["exit_code"]:
        return False
    if phases["nine"]["exit_code"] == 0:
        return len(groups) == 2 and all(phases[group]["exit_code"] == 0 for group in groups)
    return True


def pg9_check_module_readback(output: Path) -> None:
    index = json.loads((output / "nine/sql.json").read_text())
    if index["schema"] != "costflow.pg9.module_sql_index.v1" or set(index["module_reports"]) != set(PG9_MODULE_GROUPS):
        raise RuntimeError("CF_PG9_MODULE_INDEX")
    for group in PG9_MODULE_GROUPS:
        path = output / "nine" / group / "sql.json"
        data = path.read_bytes()
        if index["module_reports"][group] != {"state": "present", "path": group + "/sql.json",
                "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}:
            raise RuntimeError("CF_PG9_MODULE_READBACK")
        pg9_check_junit(output / "nine" / group / "junit.xml", pg9_selected_nodes(group))
    pg9_check_junit(output / "nine/junit.xml", pg9_selected_nodes("nine"))


def pg9_container(value: Path, destination: Path, qt_dependencies: Path | None = None, *, legacy_exec: bool = False,
                  source_preflight_only: bool = False) -> dict:
    """One cached image, exact read-only binds, one real fixture then all PG9."""
    if sys.platform != "linux" or os.geteuid() != 1000 or os.getegid() != 1000:
        raise RuntimeError("CF_PG9_HOST_UID")
    definition = runtime_definition()
    bounds = definition["pg9_container"]
    runtime, output = runtime_location(value), destination.absolute()
    if (output != output.resolve() or output.is_symlink() or output.exists()
            or runtime / "evidence" != output.parent):
        raise RuntimeError("CF_PG9_OUTPUT")
    if shutil.disk_usage(runtime).free < 4 * 1024**3:
        raise RuntimeError("CF_PG9_DISK")
    output.mkdir(mode=0o700)
    record = {"passed": False, "container": {"state": "not_created"},
              "source_commit": git_preflight(ROOT, "rev-parse", "HEAD", phase="pg9.commit").strip(),
              "source_tree": git_preflight(ROOT, "rev-parse", "HEAD^{tree}", phase="pg9.tree").strip(),
              "network_requests": 0, "original_host_prepare_qualified": False,
              "legacy_exec_authorized": legacy_exec is True, "source_preflight_only": source_preflight_only,
              "native_nodes_qualified": False}
    expected_phases = ["identity"] if source_preflight_only else list(PG9_EXPORT_PHASES)
    receipt = output / "receipt.json"

    def persist():
        data = (json.dumps(record, indent=2) + "\n").encode()
        pending = output / ("receipt-" + uuid4().hex + ".partial")
        with pending.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, receipt)
        if receipt.read_bytes() != data:
            raise RuntimeError("CF_PG9_RECEIPT_READBACK")

    def command(stage, argv, seconds=20, *, required=True):
        code, content = pg9_command(argv, output / (stage + ".log"), seconds)
        if required and code:
            raise RuntimeError("CF_PG9_" + stage.upper())
        return code, content

    persist()
    docker = ["docker", "--host", "unix:///var/run/docker.sock", "--config", str(runtime / "docker-config")]
    try:
        if legacy_exec is not True:
            raise RuntimeError("CF_PG9_LEGACY_EXEC_APPROVAL_REQUIRED")
        _, raw = command("image", [*docker, "image", "inspect", definition["postgres"]["reference"]])
        image = json.loads(raw)[0]
        if (image["Id"] != "sha256:e8538db784b854a9baac5c1be6d059dcf0db257af2d94c8c5807b5fc15f11222"
                or definition["postgres"]["reference"] not in image["RepoDigests"]
                or (image["Os"], image["Architecture"]) != ("linux", "amd64")):
            raise RuntimeError("CF_PG9_IMAGE")
        staged = output / "source"
        staged.mkdir(mode=0o700)
        hashes, blobs = {}, {}
        for relative in bounds["source_files"]:
            source_file = ROOT / relative
            if source_file.is_symlink() or not source_file.is_file() or source_file.resolve() != source_file:
                raise RuntimeError("CF_PG9_SOURCE_PATH")
            content = source_file.read_bytes()
            digest = hashlib.sha256(content).hexdigest()
            if relative in bounds.get("frozen_source_sha256", {}) and digest != bounds["frozen_source_sha256"][relative]:
                raise RuntimeError("CF_PG9_FROZEN_SOURCE")
            blob = git_preflight(ROOT, "rev-parse", record["source_commit"] + ":" + relative,
                                 phase="pg9.source_blob").strip()
            if hashlib.sha1(f"blob {len(content)}\0".encode() + content).hexdigest() != blob:
                raise RuntimeError("CF_PG9_SOURCE_GIT_BLOB")
            blobs[relative] = blob
            target = staged / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(content)
            hashes[relative] = digest
        nonce = uuid4().hex
        manifest = {"nonce": nonce, "sha256": hashes, "git_blobs": blobs,
                    "source_commit": record["source_commit"], "source_tree": record["source_tree"],
                    "legacy_exec": {"path": str(PG9_LEGACY_TMP), "bytes": PG9_LEGACY_TMP_BYTES}}
        extra_binds, loader_env = [], []
        if qt_dependencies is not None:
            private, dependency_identity = pg9_qt_dependencies(runtime, qt_dependencies)
            extra_binds = [(private, Path(dependency_identity["mount"]))]
            loader_env = ["LD_LIBRARY_PATH=" + dependency_identity["loader_path"]]
            manifest["qt_dependencies"] = dependency_identity
            record["qt_dependencies"] = dependency_identity
        (staged / "source-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        passwd = output / "passwd"
        passwd.write_text("root:x:0:0:root:/root:/bin/sh\ncostflow:x:1000:1000:isolated fixture:/tmp:/bin/sh\n")
        name = "costflow-pg9-" + uuid4().hex
        record["container"] = {"state": "planned", "name": name, "nonce": nonce, "image_id": image["Id"]}
        record["source_sha256"] = hashes
        record["source_git_blobs"] = blobs
        record["legacy_tmpfs"] = manifest["legacy_exec"]
        persist()
        binds = [(staged, Path("/cf/source")), (passwd, Path("/etc/passwd")),
                 (runtime / "python", runtime / "python"), (runtime / "venv-linked", runtime / "venv-linked"), *extra_binds]
        mount_args = []
        for source_file, target in binds:
            if source_file.is_symlink() or not source_file.exists():
                raise RuntimeError("CF_PG9_BIND_PATH")
            mount_args += ["--mount", f"type=bind,source={source_file},target={target},readonly"]
        _, identifier = command("create", [*docker, "create", "--pull=never", "--name", name,
            "--label", "costflow.pg9=" + nonce, "--network", "none", "--user", "1000:1000", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--cpus", str(bounds["cpus"]),
            "--memory", str(bounds["memory_bytes"]), "--pids-limit", str(bounds["pids"]),
            "--tmpfs", f"/tmp:rw,nosuid,nodev,noexec,size={bounds['tmp_bytes'] - PG9_LEGACY_TMP_BYTES},mode=1777,uid=0,gid=0",
            "--tmpfs", f"{PG9_LEGACY_TMP}:rw,nosuid,nodev,exec,size={PG9_LEGACY_TMP_BYTES},mode=0700,uid=1000,gid=1000",
            "--tmpfs", "/var/lib/postgresql/data:rw,nosuid,nodev,noexec,size=1m,uid=1000,gid=1000",
            *mount_args, "--workdir", "/cf/source", "--entrypoint", "/usr/bin/timeout", image["Id"],
            "--signal=TERM", "--kill-after=5s", str(bounds["container_seconds"]) + "s", "/usr/bin/env", "-i",
            "PATH=/usr/bin:/bin", "LANG=C", "LC_ALL=C", "PYTHONDONTWRITEBYTECODE=1", "QT_QPA_PLATFORM=offscreen",
            *loader_env,
            str(runtime / "venv-linked/bin/python"), "-I", "-B", "/cf/source/scripts/cloud_dev.py",
            "pg9-container-entry", "--output", "/tmp/cf-pg9", *(["--source-preflight-only"] if source_preflight_only else [])])
        identifier = identifier.strip()
        record["container"].update(state="created", id=identifier)
        record.update(phases={}, report_export_complete=False, execution_complete=False)
        persist()
        try:
            client_exit = None
            try:
                client_exit, _ = command("execution", [*docker, "start", "-a", identifier],
                                         bounds["container_seconds"] + 10, required=False)
            except BaseException as error:
                record.setdefault("failure", {"code": "CF_PG9_CAPTURE", "type": type(error).__name__,
                                              "message": str(error), "original_log": "execution.log"})
                raise
            finally:
                # Reports already crossed stdout while tmpfs was mounted. Read back
                # those host bytes before container removal, even after a hard kill.
                try:
                    _, state_raw = command("terminal-state", [*docker, "inspect", "--format", "{{json .State}}", identifier])
                    terminal = json.loads(state_raw)
                    code = terminal["ExitCode"] if not terminal["Running"] else None
                    record["execution"] = {"client_exit_code": client_exit, "container_exit_code": code,
                                           "state": terminal, "capture_finished": client_exit is not None}
                    manifest = {"nonce": nonce, "sha256": hashes}
                    record["phases"] = collect_pg9_reports(output / "execution.log", output, manifest)
                    record["export_errors"] = json.loads((output / "export-errors.json").read_text()) if (output / "export-errors.json").exists() else []
                    phases = record["phases"]
                    ordered = list(phases)
                    record["report_export_complete"] = bool(
                        client_exit is not None and not record["export_errors"] and ordered and pg9_export_order(phases)
                        and phases[ordered[-1]]["exit_code"] == code
                        and (code != 0 or ordered == expected_phases))
                    for phase, proof in phases.items():
                        if proof["exit_code"]:
                            record.setdefault("failure", {"code": "CF_PG9_" + phase.upper(),
                                "exit_code": proof["exit_code"], "original_log": "execution.log",
                                "phase_report": phase + "/phase.json"})
                    record["execution_complete"] = bool(code == 0 and ordered == expected_phases
                                                         and all(p["exit_code"] == 0 for p in phases.values()))
                    persist()
                except BaseException as error:
                    record.setdefault("failure", {"code": "CF_PG9_EXPORT", "type": type(error).__name__,
                                                  "message": str(error), "original_log": "execution.log"})
                    persist()
                    raise
            if not record["report_export_complete"] or not record["execution_complete"] or record.get("failure"):
                raise RuntimeError(record.get("failure", {}).get("code", "CF_PG9_INCOMPLETE"))
            for phase, proof in record["phases"].items():
                required = {"identity.json", "phase.json", "process-cleanup.json"}
                if phase == "identity":
                    required.add("source-preflight.json")
                required |= {"qt.json"} if phase == "qt" else {"junit.xml", "sql.json"} if phase in {"one", "nine", *PG9_MODULE_GROUPS} else set()
                if phase == "legacy1":
                    required.add("legacy-diagnostics.json")
                if required.intersection(proof["missing_reports"]):
                    raise RuntimeError("CF_PG9_REPORTS")
            preflight = json.loads((output / "identity/source-preflight.json").read_text())
            if (preflight["passed"] is not True or preflight["database_started"] is not False
                    or preflight["fixtures_executed"] is not False or len(preflight["collected_nodes"]) != 9
                    or set(preflight["collected_nodes"]) != set(pg9_selected_nodes("nine"))):
                raise RuntimeError("CF_PG9_SOURCE_PREFLIGHT_READBACK")
            if not source_preflight_only:
                pg9_check_module_readback(output)
        except BaseException as error:
            record.setdefault("failure", {"code": "CF_PG9_EXECUTION", "type": type(error).__name__,
                                          "message": str(error)})
            raise
        finally:
            try:
                _, raw = command("cleanup-identity", [*docker, "inspect", identifier])
                identity = json.loads(raw)[0]
                if (identity["Id"] != identifier or identity["Image"] != image["Id"]
                        or identity["Name"] != "/" + name or identity["Config"]["User"] != "1000:1000"
                        or identity["Config"]["Labels"].get("costflow.pg9") != nonce):
                    raise RuntimeError("CF_PG9_CLEANUP_IDENTITY")
                command("remove", [*docker, "rm", "-f", "-v", identifier])
                _, remaining = command("absence", [*docker, "ps", "-a", "--no-trunc", "--format", "{{.ID}}", "--filter", "id=" + identifier])
                if remaining.strip():
                    raise RuntimeError("CF_PG9_ABSENCE")
                record["container"].update(absent=True, private_tmpfs_removed=True)
            except BaseException as error:
                record["cleanup_failure"] = {"type": type(error).__name__, "message": str(error)}
                raise
            finally:
                persist()
        record["passed"] = True
        record["native_nodes_qualified"] = not source_preflight_only
    except BaseException as error:
        record.setdefault("failure", {"code": "CF_PG9_PREPARATION", "type": type(error).__name__})
        record["passed"] = False
        raise
    finally:
        persist()
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    restore_component = sub.add_parser("restore-component", help="Pinned synthetic component; plan only by default")
    if sys.argv[1:2] == ["restore-component"]:
        sys.path.insert(0, str(ROOT))
        from scripts import restore_component_profile
        restore_component_profile.add_arguments(restore_component)
    sub.add_parser("verify-material-bytes")
    components = sub.add_parser("verify-components", help="Plan-only by default; Linux three-service component checks")
    components.add_argument("--expected-commit", required=True)
    components.add_argument("--expected-tree", required=True)
    components.add_argument("--execute", action="store_true")
    components.add_argument("--mode", choices=("three-components", "ai-database", "ai-inputs"), default="three-components")
    components.add_argument("--ai-image-id", help="Exact cached AI image ID; required for ai-database execution")
    components.add_argument("--output", type=Path)
    components.add_argument("--build-proxy-config", type=Path)
    components.add_argument("--trust-existing-proxy-ca", action="store_true")
    components.add_argument("--ca-file", type=Path)
    components.add_argument("--ca-sha256")
    components.add_argument("--ca-der-sha256")
    components.add_argument("--ca-authorization", help="Current task approval description; a flag is not approval")
    setup = sub.add_parser("setup")
    setup.add_argument(
        "--venv", required=True, help="New disposable virtualenv; existing paths refused"
    )
    setup.add_argument("--ops-sdk", action="store_true", help="Separate hash-locked Tencent ops sidecar only")
    setup.add_argument("--symlinks", action="store_true", help="Linux venv links keep relocated Python's own shared library")
    runtime = sub.add_parser("prepare-test-runtime", help="One pinned ordinary-user component in an independent directory")
    runtime.add_argument("--runtime", type=Path, required=True)
    runtime.add_argument("--component", choices=("python", "postgres", "pwsh", "abi", "dependencies"), required=True)
    runtime_smoke = sub.add_parser("test-runtime-smoke", help="Synthetic isolated software checks only")
    runtime_smoke.add_argument("--runtime", type=Path, required=True)
    runtime_smoke.add_argument("--component", choices=("python", "postgres", "pwsh", "abi"), required=True)
    pg9 = sub.add_parser("pg9-container", help="Retained PG9 in an existing isolated PG16 image; no network")
    pg9.add_argument("--runtime", type=Path, required=True)
    pg9.add_argument("--output", type=Path, required=True)
    pg9.add_argument("--qt-dependencies", type=Path, help="Verified private Qt package tree; read-only bind")
    pg9.add_argument("--legacy-exec", action="store_true", help="Requires task approval: exec only in the bounded private legacy tmpfs")
    pg9.add_argument("--source-preflight-only", action="store_true", help="Collect nine nodes and check delayed imports/resources; no database fixtures")
    qt_unpack = sub.add_parser("unpack-qt-dependencies", help="Offline private unpack of hash-locked Debian packages")
    qt_unpack.add_argument("--runtime", type=Path, required=True)
    qt_unpack.add_argument("--qt-dependencies", type=Path, required=True)
    pg9_side = sub.add_parser("pg9-container-side", help=argparse.SUPPRESS)
    pg9_side.add_argument("--phase", choices=PG9_EXPORT_PHASES, required=True)
    pg9_side.add_argument("--output", type=Path, required=True)
    pg9_side.add_argument("--budget-seconds", type=float)
    pg9_entry = sub.add_parser("pg9-container-entry", help=argparse.SUPPRESS)
    pg9_entry.add_argument("--output", type=Path, required=True)
    pg9_entry.add_argument("--source-preflight-only", action="store_true")
    sub.add_parser("static")
    for command in ("verify-source", "unsigned-evidence", "prepare-signing-policy"):
        child = sub.add_parser(command)
        child.add_argument("--expected-commit", required=True)
        child.add_argument("--expected-tree", required=True)
        child.add_argument("--attempt", required=True)
        if command == "unsigned-evidence":
            child.add_argument("--build", type=Path, required=True)
            child.add_argument("--output", required=True)
            child.add_argument("--build-status", required=True)
    for name in ("smoke", "pg", "workload", "build-unsigned", *QUALIFICATION):
        child = sub.add_parser(name)
        child.add_argument("--output", required=True)
        if name == "build-unsigned":
            child.add_argument("--expected-commit")
            child.add_argument("--expected-tree")
            child.add_argument("--attempt", default="1")
        if name == "workload":
            child.add_argument("--rows", type=int, choices=(1000, 10000, 30000), default=1000)
    args = parser.parse_args()
    check_python()
    check_locks()
    if args.command == "restore-component":
        return restore_component_profile.dispatch(args, ROOT)
    if args.command == "verify-components":
        sys.path.insert(0, str(ROOT))
        from scripts import service_component_validation

        return service_component_validation.entry(args, ROOT)
    if args.command == "verify-material-bytes":
        print(json.dumps({"protected_material_count": check_material_bytes(),
                          "working_tree_bytes_match": True, "release_qualified": False}))
        return 0
    if args.command == "prepare-test-runtime":
        print(json.dumps(prepare_test_runtime(args.runtime, args.component), indent=2))
        return 0
    if args.command == "test-runtime-smoke":
        print(json.dumps(test_runtime_smoke(args.runtime, args.component), indent=2))
        return 0
    if args.command == "pg9-container":
        print(json.dumps(pg9_container(args.runtime, args.output, args.qt_dependencies, legacy_exec=args.legacy_exec,
                                      source_preflight_only=args.source_preflight_only), indent=2))
        return 0
    if args.command == "unpack-qt-dependencies":
        result = unpack_qt_dependencies(args.runtime, args.qt_dependencies)
        print(json.dumps({key: value for key, value in result.items() if key != "tree"}, indent=2))
        return 0
    if args.command == "pg9-container-side":
        return pg9_container_side(args.phase, args.output, args.budget_seconds)
    if args.command == "pg9-container-entry":
        return pg9_container_entry(args.output, source_preflight_only=args.source_preflight_only)
    if args.command == "doctor":
        runtime = check_runtime()
        print(json.dumps({**identity(), "runtime": runtime}, indent=2))
        return 0
    if args.command == "prepare-signing-policy":
        if args.attempt != "1":
            raise RuntimeError("Only first-attempt preparation is supported")
        print(json.dumps(prepare_signing_policy(args.expected_commit, args.expected_tree), indent=2))
        return 0
    if args.command == "verify-source":
        print(json.dumps(check_source(args.expected_commit, args.expected_tree, args.attempt)))
        return 0
    if args.command == "unsigned-evidence":
        print(json.dumps(unsigned_evidence(args.build, args.output, args.expected_commit,
                                          args.expected_tree, args.attempt, args.build_status)))
        return 0
    if args.command in QUALIFICATION:
        check_qualification_platform(args.command)
        check_qualification_database(args.command)
    if args.command == "setup":
        if args.symlinks and os.name == "nt":
            raise RuntimeError("Explicit linked runtime preparation requires Linux")
        if args.ops_sdk:
            setup_ops_sdk(Path(args.venv))
            return 0
        destination = Path(args.venv).resolve()
        if destination.exists():
            raise RuntimeError("Virtualenv already exists; choose a new path, do not overwrite it")
        venv.EnvBuilder(with_pip=True, symlinks=args.symlinks).create(destination)
        python = destination / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        run(
            str(python),
            "-m",
            "pip",
            "install",
            "--require-hashes",
            "--only-binary=:all:",
            "-r",
            str(ROOT / "requirements/cloud-build.lock"),
        )
        run(
            str(python),
            "-m",
            "pip",
            "install",
            "--require-hashes",
            "--no-build-isolation",
            "--only-binary=:all:",
            "--no-binary=crcmod",
            "-r",
            str(LOCK),
        )
        run(str(python), "-I", "-B", str(ROOT / "scripts/cloud_dev.py"), "doctor")
        print(f"Use {python} for subsequent commands")
        return 0
    if args.command == "static":
        run(
            sys.executable,
            "-m",
            "compileall",
            "-q",
            "business_api",
            "costflow",
            "scripts",
            "tests",
            "CostFlow.py",
        )
        run(
            sys.executable,
            "-m",
            "ruff",
            "check",
            "scripts/cloud_dev.py",
            "scripts/cloud_workload.py",
            "tests/test_cloud_dev_contract.py",
            "tests/test_cloud_unsigned_packaging.py",
        )
        run(sys.executable, "scripts/gen_docs.py", "--check")
        run("git", "diff", "--check")
        return 0
    if args.command in ("pg", "workload"):
        check_test_database()
    if args.command == "build-unsigned":
        if os.name != "nt":
            raise RuntimeError("Windows cloud runner required; no cross-build qualification")
        if git_preflight(ROOT, "status", "--porcelain", phase="build.clean"):
            raise RuntimeError("Build requires a clean committed candidate")
        if args.expected_commit or args.expected_tree:
            check_source(args.expected_commit or "", args.expected_tree or "", args.attempt)
        output = fresh_output(args.output)
        save_identity(output, args.command)
        run(
            sys.executable,
            "-m",
            "PyInstaller",
            "CostFlow.spec",
            "--noconfirm",
            "--distpath",
            str(output / "dist"),
            "--workpath",
            str(output / "work"),
        )
        executable = output / "dist/CostFlow/CostFlow.exe"
        run(str(executable), "--self-test", str(output / "self-test.txt"))
        self_test = (output / "self-test.txt").read_text(encoding="utf-8")
        if (not self_test.splitlines() or self_test.splitlines()[-1] != "SELFTEST_OK"
                or "SELFTEST_FAILED" in self_test):
            raise RuntimeError("Frozen self-test did not report SELFTEST_OK")
        source = json.loads((output / "identity.json").read_text(encoding="utf-8"))
        check_source(source["head"], source["tree"], args.attempt)
        (output / "unsigned-build.json").write_text(json.dumps({
            "schema": "costflow.unsigned_build.v1",
            "source": {"commit": source["head"], "tree": source["tree"]},
            "executable": {"name": "CostFlow.exe", "bytes": executable.stat().st_size,
                           "sha256": hashlib.sha256(executable.read_bytes()).hexdigest()},
            "self_test_sha256": hashlib.sha256((output / "self-test.txt").read_bytes()).hexdigest(),
            "release_qualified": False,
        }, indent=2), encoding="utf-8")
        return 0
    output = fresh_output(args.output)
    save_identity(output, args.command)
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONFAULTHANDLER": "1"}
    selected = QUALIFICATION.get(args.command, SMOKE if args.command == "smoke" else PG)
    if args.command == "workload":
        env.update(WORKLOAD_ROWS=str(args.rows), WORKLOAD_OUTPUT=str(output), FIXED_ARRIVAL="1")
        selected = ["scripts/cloud_workload.py"]
    run(
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "--strict-markers",
        *selected,
        "--junitxml=" + str(output / "junit.xml"),
        env=env,
    )
    if args.command in QUALIFICATION:
        require_complete_qualification(output, args.command)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Cloud task failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
