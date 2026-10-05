"""Pinned cloud preparation and paired settings; never publishes an environment.

Execution requires explicit source and directory bindings. The reviewed defaults
describe a candidate only. Render both settings from one clean definition commit;
stage its SHA-bound helper without rewriting historical Python source.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

REPOSITORY = "https://github.com/justintanghx/CostFlow.git"
BRANCH = "cloud/cloud-chain-integration-20261002"
COMMIT = "95fda64de9e06ddd31be23edcf09319dee42740a"
TREE = "b95947a2c40e6131159b4c882e0fb7982ac72009"
PYTHON_VERSION = "3.13.7"
CHECKOUT = Path("/workspace/CostFlow-Recovery-task-95fda64d")
VENV = Path("/workspace/CostFlow-Recovery-venv-95fda64d")
LOCK_HASHES = {
    "requirements/cloud-locks.json": "0cdf6ccf7022ca3345ab4d28c58c3aac7596ae4ec41f69bfc7c65c3523475f01",
    "requirements/cloud-build.lock": "bf8824b83da90e76b9bd4854d756d08ba3e85f934ffe13ca9ae529e83d500002",
    "requirements/cloud-dev.lock": "f9b3e560dcd1f62a1ddde8c8f61447a1dd33944b3c9725b8a3e249fa19163477",
}
REQUIRED_HELPERS = (
    "scripts/phase9_synthetic_api_rehearsal.py",
    "scripts/phase9_synthetic_migration_rehearsal.py",
    "scripts/tencent_readonly.py",
    "scripts/ops_host_inventory.py",
)
LOCK_INPUTS = {
    "requirements.txt",
    "requirements-dev.txt",
    "business_api/requirements.txt",
    "requirements/cloud-dev.in",
    "requirements/cloud-build.in",
    "requirements/cloud-dev.lock",
    "requirements/cloud-build.lock",
}

RUNTIME_PROBE = r"""
import importlib.metadata as metadata
import json, pathlib, sys
from packaging.requirements import Requirement
checkout = pathlib.Path(sys.argv[1])
checked, mismatches = 0, 0
for name in ('cloud-build.lock', 'cloud-dev.lock'):
    for line in (checkout / 'requirements' / name).read_text().splitlines():
        if not line or not line[0].isalnum():
            continue
        requirement = Requirement(line.removesuffix('\\').strip())
        if requirement.marker and not requirement.marker.evaluate():
            continue
        checked += 1
        try:
            mismatches += not requirement.specifier.contains(metadata.version(requirement.name))
        except metadata.PackageNotFoundError:
            mismatches += 1
optional = []
for name in ('tencentcloud-sdk-python-common', 'tencentcloud-sdk-python-lighthouse'):
    try:
        metadata.version(name)
        optional.append(name)
    except metadata.PackageNotFoundError:
        pass
print(json.dumps({'python_version': '.'.join(map(str, sys.version_info[:3])),
                  'prefix': sys.prefix, 'executable': sys.executable,
                  'active_locked_requirements': checked, 'lock_mismatches': mismatches,
                  'optional_tencent_sdk_in_application_venv': bool(optional)}))
"""


class BootstrapError(Exception):
    """Fixed error codes only; subprocess diagnostics never reach the report."""

    def __init__(self, code, stage):
        super().__init__(code)
        self.stage = stage


def require(condition, code, stage):
    if not condition:
        raise BootstrapError(code, stage)


def run(arguments, *, cwd=None, stage, timeout=120):
    # Existing authorized Git/package access only; never discover/print secrets.
    environment = dict(os.environ, GIT_TERMINAL_PROMPT="0", PYTHONDONTWRITEBYTECODE="1")
    try:
        result = subprocess.run(
            list(map(str, arguments)),
            cwd=cwd,
            env=environment,
            capture_output=True,
            text=True,
            check=True,
            timeout=timeout,
        )
        return result.stdout.strip()
    except subprocess.TimeoutExpired:
        raise BootstrapError("CommandTimeout", stage) from None
    except (OSError, subprocess.CalledProcessError):
        raise BootstrapError("CommandFailed", stage) from None


def checked_path(value):
    path = Path(value).absolute()
    require(path == path.resolve(), "SymlinkOrNoncanonicalPath", "paths")
    require(
        any(root in path.parents for root in (Path("/workspace"), Path("/tmp"))),
        "DisposablePathRequired",
        "paths",
    )
    return path


def check_pin(commit, tree):
    require(
        all(type(value) is str and re.fullmatch(r"[0-9a-f]{40}", value)
            for value in (commit, tree)),
        "ExplicitFullSourcePinRequired", "arguments",
    )


def check_source(checkout, *, commit=COMMIT, tree=TREE):
    check_pin(commit, tree)
    checkout = checked_path(checkout)
    require(checkout.is_dir(), "PreparedCheckoutMissing", "source_identity")

    def git(*arguments):
        return run(["git", *arguments], cwd=checkout, stage="source_identity")

    require(
        Path(git("rev-parse", "--show-toplevel")).resolve() == checkout,
        "CheckoutRootMismatch",
        "source_identity",
    )
    require(git("rev-parse", "HEAD") == commit, "SourceCommitMismatch", "source_identity")
    require(git("rev-parse", "HEAD^{tree}") == tree, "SourceTreeMismatch", "source_identity")
    require(not git("branch", "--show-current"), "DetachedSourceRequired", "source_identity")
    require(
        not git("status", "--porcelain", "--untracked-files=all"),
        "PreparedCheckoutDirty",
        "source_identity",
    )
    try:
        for name, expected in LOCK_HASHES.items():
            require(
                hashlib.sha256((checkout / name).read_bytes()).hexdigest() == expected,
                "PinnedLockDrift",
                "source_locks",
            )
        manifest = json.loads((checkout / "requirements/cloud-locks.json").read_text())
        require(set(manifest["sha256"]) == LOCK_INPUTS, "LockInputSetMismatch", "source_locks")
        for name, expected in manifest["sha256"].items():
            require(
                hashlib.sha256((checkout / name).read_bytes()).hexdigest() == expected,
                "LockInputDrift",
                "source_locks",
            )
        require(
            (checkout / ".python-version").read_text().strip() == PYTHON_VERSION,
            "SourcePythonPinMismatch",
            "source_locks",
        )
        require(
            all((checkout / name).is_file() for name in REQUIRED_HELPERS),
            "PublishedHelpersMissing",
            "source_locks",
        )
    except (OSError, ValueError, TypeError, KeyError):
        raise BootstrapError("SourceLockReadInvalid", "source_locks") from None
    return {
        "checkout": str(checkout),
        "commit": commit,
        "tree": tree,
        "branch": "detached",
        "git_status": "",
        "lock_sha256": LOCK_HASHES,
    }


def check_runtime(checkout, venv):
    venv = checked_path(venv)
    python = venv / "bin/python"
    require(python.is_file(), "CachedVenvMissing", "runtime")
    try:
        result = json.loads(
            run([python, "-I", "-B", "-c", RUNTIME_PROBE, checkout], stage="runtime")
        )
    except (ValueError, TypeError):
        raise BootstrapError("RuntimeProbeInvalid", "runtime") from None
    try:
        require(isinstance(result, dict), "RuntimeProbeInvalid", "runtime")
        for field in (
            "python_version",
            "prefix",
            "active_locked_requirements",
            "lock_mismatches",
            "optional_tencent_sdk_in_application_venv",
        ):
            require(field in result, "RuntimeProbeInvalid", "runtime")
        require(
            isinstance(result["prefix"], str)
            and type(result["active_locked_requirements"]) is int
            and type(result["lock_mismatches"]) is int,
            "RuntimeProbeInvalid",
            "runtime",
        )
    except (ValueError, TypeError, KeyError):
        raise BootstrapError("RuntimeProbeInvalid", "runtime") from None
    require(
        result["python_version"] == PYTHON_VERSION and Path(result["prefix"]).resolve() == venv,
        "PythonIdentityMismatch",
        "runtime",
    )
    require(
        result["active_locked_requirements"] > 0 and result["lock_mismatches"] == 0,
        "LockedRuntimeMismatch",
        "runtime",
    )
    require(
        result["optional_tencent_sdk_in_application_venv"] is False,
        "OptionalSDKMustRemainIsolated",
        "runtime",
    )
    run(
        [python, "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check", "check"],
        stage="pip_check",
    )
    return dict(result, pip_check="passed", dependencies_installed=False)


def verify(checkout, venv, *, require_cwd=True, commit=COMMIT, tree=TREE):
    # Identity fails before any runtime/setup action, including on the old a32b checkout.
    if require_cwd:
        require(
            Path.cwd().resolve() == Path(checkout).resolve(),
            "TaskCwdMismatch",
            "source_identity",
        )
    source = check_source(checkout, commit=commit, tree=tree)
    return {
        "status": "passed",
        "mode": "verify",
        "source": source,
        "runtime": check_runtime(checkout, venv),
    }


def repository_marker(marker):
    """Allow only the managed empty marker; fail closed on worktrees/other markers."""
    try:
        if marker.is_symlink():
            return True
        if not marker.exists():
            return False
        return not marker.is_dir() or any(marker.iterdir())
    except OSError:
        raise BootstrapError("RepositoryBoundaryUnreadable", "paths") from None


def prepare(checkout, venv, *, local_source=None, allow_locked_install=False,
            commit=COMMIT, tree=TREE):
    check_pin(commit, tree)
    require(
        ".".join(map(str, sys.version_info[:3])) == PYTHON_VERSION,
        "BootstrapPythonMismatch",
        "bootstrap_python",
    )
    checkout, venv = checked_path(checkout), checked_path(venv)
    require(
        checkout != venv and checkout not in venv.parents and venv not in checkout.parents,
        "CheckoutVenvOverlap",
        "paths",
    )
    if not checkout.exists():
        require(
            not any(repository_marker(parent / ".git") for parent in checkout.parents),
            "CheckoutInsideRepository",
            "paths",
        )
        if local_source is None:
            source = REPOSITORY
            selection = ["--single-branch", "--branch", BRANCH]
        else:
            source = checked_path(local_source)
            require(source.is_dir(), "LocalSourceMissing", "local_source")
            require(
                run(["git", "rev-parse", commit + "^{tree}"], cwd=source, stage="local_source")
                == tree,
                "LocalSourcePinMissing",
                "local_source",
            )
            selection = ["--no-local"]
        checkout.parent.mkdir(parents=True, exist_ok=True)
        run(
            [
                "git",
                "clone",
                "--no-checkout",
                "--no-tags",
                "--depth",
                "1",
                *selection,
                source,
                checkout,
            ],
            stage="clone",
        )
        run(
            ["git", "fetch", "--no-tags", "--depth", "1", "origin", commit],
            cwd=checkout,
            stage="fetch_pin",
        )
        run(["git", "checkout", "--detach", commit], cwd=checkout, stage="checkout_pin")
    check_source(checkout, commit=commit, tree=tree)
    installed = False
    if not venv.exists():
        require(allow_locked_install, "LockedInstallApprovalRequired", "setup")
        run(
            [
                sys.executable,
                "-I",
                "-B",
                checkout / "scripts/cloud_dev.py",
                "setup",
                "--venv",
                venv,
            ],
            cwd=checkout,
            stage="locked_setup",
            timeout=1200,
        )
        installed = True
    result = verify(checkout, venv, require_cwd=False, commit=commit, tree=tree)
    result.update(mode="prepare", local_source_validation=local_source is not None)
    result["runtime"]["dependencies_installed"] = installed
    return result


def plan(*, commit=COMMIT, tree=TREE, checkout=CHECKOUT, venv=VENV):
    check_pin(commit, tree)
    return {
        "status": "candidate_not_published",
        "mode": "plan",
        "source": {"repository": REPOSITORY, "branch_hint": BRANCH, "commit": commit, "tree": tree},
        "checkout": str(checkout),
        "venv": str(venv),
        "python": PYTHON_VERSION,
        "lock_sha256": LOCK_HASHES,
        "source_checkout_is_detached_at_pin": True,
        "existing_wrong_checkout_or_venv_is_never_repaired": True,
        "optional_sdk_is_separate": True,
        "network_calls": 0,
        "settings_published": False,
    }


def render_settings(checkout, venv, *, commit, tree, helper_source_commit, helper_source_tree):
    """Render two settings from one verified repository definition, without writes."""
    check_pin(commit, tree)
    check_pin(helper_source_commit, helper_source_tree)
    checkout, venv = checked_path(checkout), checked_path(venv)
    require(checkout != venv and checkout not in venv.parents and venv not in checkout.parents,
            "CheckoutVenvOverlap", "paths")
    definition = Path(__file__).resolve().parents[1]
    require(run(["git", "rev-parse", "HEAD"], cwd=definition, stage="definition_identity")
            == helper_source_commit, "DefinitionCommitMismatch", "definition_identity")
    require(run(["git", "rev-parse", "HEAD^{tree}"], cwd=definition, stage="definition_identity")
            == helper_source_tree, "DefinitionTreeMismatch", "definition_identity")
    require(not run(["git", "status", "--porcelain", "--untracked-files=all"],
                    cwd=definition, stage="definition_identity"),
            "DefinitionDirty", "definition_identity")
    helper_sha256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    helper = "/workspace/CostFlow-Recovery-bootstrap-" + helper_sha256[:12] + ".py"
    values = {
        "COMMIT": commit, "TREE": tree, "CHECKOUT": str(checkout), "VENV": str(venv),
        "HELPER": helper, "HELPER_SHA256": helper_sha256,
        "HELPER_SOURCE_COMMIT": helper_source_commit, "HELPER_SOURCE_TREE": helper_source_tree,
    }
    values.update({key + "_SHELL": shlex.quote(value) for key, value in list(values.items())})
    result = plan(commit=commit, tree=tree, checkout=checkout, venv=venv)
    result.update(mode="render-settings", helper_source_commit=helper_source_commit,
                  helper_source_tree=helper_source_tree, helper=helper, helper_sha256=helper_sha256)
    for field, filename in (("install_script", "install.sh.in"), ("start_skill", "start.md.in")):
        content = (definition / "docs/cloud-environment" / filename).read_text(encoding="utf-8")
        for key, value in values.items():
            content = content.replace("@COSTFLOW_" + key + "@", value)
        require("@COSTFLOW_" not in content, "UnresolvedSettingsMarker", "settings_render")
        result[field] = content
        result[field + "_sha256"] = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise BootstrapError("InvalidArguments", "arguments")


def main(argv=None):
    try:
        parser = Parser(description=__doc__)
        parser.add_argument(
            "mode", choices=("plan", "verify", "prepare", "render-settings"), nargs="?", default="plan"
        )
        parser.add_argument("--checkout", type=Path)
        parser.add_argument("--venv", type=Path)
        parser.add_argument("--commit")
        parser.add_argument("--tree")
        parser.add_argument("--helper-source-commit")
        parser.add_argument("--helper-source-tree")
        parser.add_argument("--local-source", type=Path)
        parser.add_argument("--allow-locked-install", action="store_true")
        args = parser.parse_args(argv)
        if args.mode != "plan":
            check_pin(args.commit, args.tree)
            require(args.checkout is not None and args.venv is not None,
                    "ExplicitTaskPathsRequired", "arguments")
        else:
            check_pin(args.commit or COMMIT, args.tree or TREE)
        require(args.mode == "render-settings" or
                (args.helper_source_commit is None and args.helper_source_tree is None),
                "DefinitionPinsRequireSettingsRender", "arguments")
        require(
            args.mode == "prepare" or (args.local_source is None and not args.allow_locked_install),
            "PreparationFlagsRequirePrepare",
            "arguments",
        )
        result = (
            plan(commit=args.commit or COMMIT, tree=args.tree or TREE,
                 checkout=args.checkout or CHECKOUT, venv=args.venv or VENV)
            if args.mode == "plan"
            else (
                render_settings(args.checkout, args.venv, commit=args.commit, tree=args.tree,
                                helper_source_commit=args.helper_source_commit,
                                helper_source_tree=args.helper_source_tree)
                if args.mode == "render-settings" else
                verify(args.checkout, args.venv, commit=args.commit, tree=args.tree)
                if args.mode == "verify"
                else prepare(
                    args.checkout,
                    args.venv,
                    local_source=args.local_source,
                    allow_locked_install=args.allow_locked_install,
                    commit=args.commit,
                    tree=args.tree,
                )
            )
        )
        print(json.dumps(result, indent=2))
        return 0
    except BootstrapError as exc:
        print(json.dumps({"status": "blocked", "stage": exc.stage, "error": str(exc)}))
        return 1
    except Exception:
        print(
            json.dumps(
                {"status": "blocked", "stage": "preflight", "error": "SanitizedBootstrapFailure"}
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
