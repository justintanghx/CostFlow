"""Path and source binding for the existing synthetic component, never same-host admission."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

PROFILE = "restore_component"
SUPPORT = "tests/restore_component_harness"
PATH_KEYS = ("source_root", "backend_root", "runtime_root", "deps_root", "identity_root", "state_root")
RUNTIME_ROOTS = {"official-musl-runtime": ("runtime_root", "official-musl-runtime"),
                 "official-gnu-runtime": ("runtime_root", "official-gnu-runtime"),
                 "python-dependencies": ("deps_root", ""), "worker-identity": ("identity_root", "")}


def add_arguments(parser, *, controller=False):
    for key in PATH_KEYS:
        parser.add_argument("--" + key.replace("_", "-"), type=Path, required=True)
    parser.add_argument("--build-context", type=Path, action="append", default=[])
    parser.add_argument("--expected-commit")
    parser.add_argument("--expected-tree")
    if controller:
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--apply", action="store_true")
        group.add_argument("--describe", action="store_true")
    else:
        parser.add_argument("--execute", action="store_true")


def canonical(path, *, existing=True):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("absolute_literal_path_required")
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise ValueError("symlink_path")
    if existing and not path.is_dir():
        raise ValueError("existing_directory_required")
    return path


def resolve_paths(args, repository):
    repository = canonical(repository)
    contexts = [repository, *(canonical(p) for p in args.build_context)]
    values = {key: canonical(getattr(args, key), existing=key != "state_root") for key in PATH_KEYS}
    # Public snapshots may be named read-only BuildKit inputs, never code.
    # Writable/private state must stay outside every input and build context.
    code_roots = [repository, values["source_root"], values["backend_root"]]
    for key in ("runtime_root", "deps_root", "identity_root"):
        path = values[key]
        if any(path.is_relative_to(p) or p.is_relative_to(path) for p in code_roots):
            raise ValueError("public_runtime_overlaps_code")
    state = values["state_root"]
    if any(state.is_relative_to(p) or p.is_relative_to(state) for p in [*contexts, *code_roots]):
        raise ValueError("state_overlaps_code_or_context")
    if state.exists() or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", state.name) is None:
        raise ValueError("new_state_required")
    parent = canonical(state.parent)
    info = parent.stat()
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("private_state_parent_required")
    for key in ("runtime_root", "deps_root", "identity_root"):
        path = values[key]
        if state.is_relative_to(path) or path.is_relative_to(state):
            raise ValueError("state_overlaps_runtime")
    return values


def read_json(path):
    raw = path.read_bytes()
    if len(raw) > 1024 * 1024:
        raise ValueError("binding_file_limit")
    value = json.loads(raw)
    if type(value) is not dict:
        raise ValueError("binding_shape")
    return value


def file_sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def relative_name(name):
    path = Path(name)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError("binding_relative_path")
    return path


def verify_entry_bindings(repository, support):
    binding = read_json(support / "code-manifest.json")
    for name, digest in binding["entry_files"].items():
        path = repository / relative_name(name)
        if path.is_symlink() or file_sha(path) != digest:
            raise ValueError("entry_binding")
    for name, digest in binding["execution_files"].items():
        if Path(name).name != name or (support / name).is_symlink() or file_sha(support / name) != digest:
            raise ValueError("execution_binding")
    return binding


def git(repository, *args):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    result = subprocess.run(["git", "-C", str(repository), *args], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, env=env)
    if result.returncode or result.stderr:
        raise ValueError("local_git_binding")
    return result.stdout


def execution_binding(args, repository):
    if (re.fullmatch(r"[0-9a-f]{40}", args.expected_commit or "") is None
            or re.fullmatch(r"[0-9a-f]{40}", args.expected_tree or "") is None
            or git(repository, "rev-parse", "HEAD").decode().strip() != args.expected_commit
            or git(repository, "rev-parse", "HEAD^{tree}").decode().strip() != args.expected_tree
            or git(repository, "status", "--porcelain").strip()):
        raise ValueError("reviewed_clean_repository_required")


def verify_runtime(values, binding):
    observed = {}
    for name, item in binding["runtime_files"].items():
        relative_name(name)
        prefix, relative = name.split("/", 1)
        relative_name(relative)
        key, suffix = RUNTIME_ROOTS[prefix]
        path = values[key] / suffix / relative
        canonical(path.parent)
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_size != item["bytes"]
                or file_sha(path) != item["sha256"]):
            raise ValueError("runtime_binding")
        observed[name] = item
    # No unbound .pth/sitecustomize or tool can join the executable closure.
    for prefix in ("official-musl-runtime", "official-gnu-runtime", "python-dependencies"):
        key, suffix = RUNTIME_ROOTS[prefix]
        root = values[key] / suffix
        actual = set()
        for path in root.rglob("*"):
            if path.is_symlink():
                raise ValueError("runtime_symlink")
            if path.is_file():
                actual.add(prefix + "/" + path.relative_to(root).as_posix())
        if actual != {name for name in observed if name.startswith(prefix + "/")}:
            raise ValueError("runtime_inventory")
    return len(observed)


def verify_sources(values, profile):
    source = values["source_root"]
    for suffix, expected in (("^{commit}", profile["generator"]["commit"]),
                             ("^{tree}", profile["generator"]["tree"])):
        if git(source, "rev-parse", "HEAD" + suffix).decode().strip() != expected:
            raise ValueError("frozen_generator_identity")
    if git(source, "status", "--porcelain").strip():
        raise ValueError("frozen_generator_dirty")
    for key in ("backend", "prerequisite"):
        identity = profile[key]
        if git(source, "rev-parse", identity["commit"] + "^{tree}").decode().strip() != identity["tree"]:
            raise ValueError("frozen_object_identity")
    backend = values["backend_root"] / "phase9_local_dump_restore.py"
    if backend.is_symlink() or backend.read_bytes() != git(source, "show", profile["backend"]["commit"] + ":scripts/phase9_local_dump_restore.py"):
        raise ValueError("backend_bytes")


def plan(args, repository):
    values = resolve_paths(args, repository)
    repository = canonical(repository)
    support = repository / SUPPORT
    binding = verify_entry_bindings(repository, support)
    profile = read_json(repository / "requirements/cloud-test-runtime.json")[PROFILE]
    if (profile["schema"] != "costflow.restore_component_profile.v1"
            or file_sha(repository / relative_name(profile["dependency_lock"]["path"])) != profile["dependency_lock"]["sha256"]
            or profile["generator"] != binding["generator"]
            or any(profile["backend"][k] != binding["backend"][k] for k in ("commit", "tree"))):
        raise ValueError("profile_binding")
    verify_sources(values, profile)
    runtime_count = verify_runtime(values, binding)
    ready = True
    try:
        execution_binding(args, repository)
    except ValueError:
        ready = False
    argv = [sys.executable, "-B", str(support / "harness_controller.py"), "--apply"]
    for key in PATH_KEYS:
        argv.extend(["--" + key.replace("_", "-"), str(values[key])])
    for context in args.build_context:
        argv.extend(["--build-context", str(context)])
    if ready:
        argv.extend(["--expected-commit", args.expected_commit, "--expected-tree", args.expected_tree])
    return {"schema": "costflow.restore_component.plan.v1", "profile": profile,
            "execution_performed": False, "bound_plan_ready": ready,
            "live_capacity_and_container_gates_checked": False,
            "not_ready_reason": None if ready else "reviewed_clean_entry_commit_and_tree_required",
            "source_checkout": str(values["source_root"]), "backend_root": str(values["backend_root"]),
            "runtime_paths": {k: str(v) for k, v in values.items()},
            "code_manifest_sha256": file_sha(support / "code-manifest.json"),
            "bound_runtime_files": runtime_count, "execute_argv": argv if ready else None,
            "budgets": profile["budgets"], "same_host_entry_admitted": False,
            "full_restore_qualification": False}


def dispatch(args, repository):
    argv = [sys.executable, "-B", str(repository / SUPPORT / "harness_controller.py"),
            "--apply" if args.execute else "--describe"]
    for key in PATH_KEYS:
        argv.extend(["--" + key.replace("_", "-"), str(getattr(args, key))])
    for path in args.build_context:
        argv.extend(["--build-context", str(path)])
    for key in ("expected_commit", "expected_tree"):
        if getattr(args, key):
            argv.extend(["--" + key.replace("_", "-"), getattr(args, key)])
    return subprocess.call(argv)
