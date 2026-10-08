"""Portable cloud-only setup/check entry point; never deploys or publishes."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import tempfile
import venv
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit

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


def check_material_bytes() -> int:
    """Compare only versioned fixed materials to HEAD, without text conversion."""
    entries = git_preflight(ROOT, "ls-tree", "-z", "HEAD", "--", *SOURCE_BYTE_MATERIALS,
                            phase="source.material-blobs").split("\0")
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
                               phase="source.material-worktree").splitlines()
        if actual != list(expected.values()):
            raise SourceBindingError("Protected working-tree bytes differ from source blobs", "SOURCE_WORKTREE_BYTES_DIFFER")
    return len(expected)


def check_source(commit: str, tree: str, attempt: str = "1") -> dict:
    """Bind an unsigned experiment to immutable, clean source before setup/build."""
    if any(not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{40}", value) is None
           for value in (commit, tree)):
        raise SourceBindingError("Unsigned source requires lowercase full commit and tree SHA", "SOURCE_PIN_FORMAT_REJECTED")
    if attempt != "1":
        raise SourceBindingError("Unsigned experiment permits attempt 1 only", "SOURCE_ATTEMPT_REJECTED")
    actual = {
        "commit": git_preflight(ROOT, "rev-parse", "HEAD", phase="source.commit").strip(),
        "tree": git_preflight(ROOT, "rev-parse", "HEAD^{tree}", phase="source.tree").strip(),
    }
    if actual != {"commit": commit, "tree": tree}:
        raise SourceBindingError("Unsigned source commit/tree mismatch", "SOURCE_COMMIT_TREE_DIFFER")
    if git_preflight(ROOT, "status", "--porcelain", "--untracked-files=all", phase="source.clean"):
        raise SourceBindingError("Unsigned source requires a clean checkout", "SOURCE_DIRTY_REJECTED")
    check_material_bytes()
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    sub.add_parser("verify-material-bytes")
    setup = sub.add_parser("setup")
    setup.add_argument(
        "--venv", required=True, help="New disposable virtualenv; existing paths refused"
    )
    setup.add_argument("--ops-sdk", action="store_true", help="Separate hash-locked Tencent ops sidecar only")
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
    if args.command == "verify-material-bytes":
        print(json.dumps({"protected_material_count": check_material_bytes(),
                          "working_tree_bytes_match": True, "release_qualified": False}))
        return 0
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
        if args.ops_sdk:
            setup_ops_sdk(Path(args.venv))
            return 0
        destination = Path(args.venv).resolve()
        if destination.exists():
            raise RuntimeError("Virtualenv already exists; choose a new path, do not overwrite it")
        venv.EnvBuilder(with_pip=True).create(destination)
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
