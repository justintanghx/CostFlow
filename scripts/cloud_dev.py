"""Portable cloud-only setup/check entry point; never deploys or publishes."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import subprocess
import sys
import venv
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "requirements/cloud-dev.lock"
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
        subprocess.check_output(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT
        )
        .decode()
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
        "head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT)),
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    setup = sub.add_parser("setup")
    setup.add_argument(
        "--venv", required=True, help="New disposable virtualenv; existing paths refused"
    )
    sub.add_parser("static")
    for name in ("smoke", "pg", "workload", "build-unsigned", *QUALIFICATION):
        child = sub.add_parser(name)
        child.add_argument("--output", required=True)
        if name == "workload":
            child.add_argument("--rows", type=int, choices=(1000, 10000, 30000), default=1000)
    args = parser.parse_args()
    if args.command == "doctor":
        print(json.dumps(identity(), indent=2))
        return 0
    check_python()
    check_locks()
    if args.command in QUALIFICATION:
        check_qualification_platform(args.command)
        check_qualification_database(args.command)
    if args.command == "setup":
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
        run(str(python), "-m", "pip", "check")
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
        )
        run(sys.executable, "scripts/gen_docs.py", "--check")
        run("git", "diff", "--check")
        return 0
    if args.command in ("pg", "workload"):
        check_test_database()
    if args.command == "build-unsigned":
        if os.name != "nt":
            raise RuntimeError("Windows cloud runner required; no cross-build qualification")
        if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
            raise RuntimeError("Build requires a clean committed candidate")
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
        if "SELFTEST_OK" not in (output / "self-test.txt").read_text(encoding="utf-8"):
            raise RuntimeError("Frozen self-test did not report SELFTEST_OK")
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
