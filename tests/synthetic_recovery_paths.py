"""Synthetic-only path binding; retained production modules/guards are unchanged."""

import os
import re
import secrets
import stat
from contextlib import contextmanager
from pathlib import Path

CANDIDATES = (Path("/srv"), Path("/var/lib"))
PREFIX = "costflow-ci-recovery-"
PRODUCTION_STATE = Path("/var/lib/costflow-ops/same-host-recovery")
PRODUCTION_COMPONENTS = ("opt", "costflow", "backups", "daily")


def directory_identity(info):
    return (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode)


class FixturePathRejected(Exception):
    def __init__(self, code):
        self.error_code = code
        super().__init__(code)


def directory_chain(path):
    """Open every ancestor without links; require root ownership and root FS."""
    path = Path(path)
    if not path.is_absolute() or path != path.absolute() or any(part in (".", "..") for part in path.parts):
        raise FixturePathRejected("ci_fixture_literal_absolute_path_required")
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    result, current = [], Path("/")
    try:
        for component in (None, *path.parts[1:]):
            if component is not None:
                child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
                                dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
                current /= component
            info = os.fstat(descriptor)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise FixturePathRejected("ci_fixture_ancestor_owner_or_permissions")
            if result and info.st_dev != result[0][1]:
                raise FixturePathRejected("ci_fixture_ancestor_not_root_filesystem")
            result.append((str(current), info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode))
        return tuple(result)
    finally:
        os.close(descriptor)


class FixturePaths:
    """One new private run root; no production path or arbitrary CLI path input."""

    def __init__(self, root, chains):
        self.root = Path(root)
        self.state = self.root / "state"
        self.source = self.root / "daily"
        self.chains = chains

    @classmethod
    def create(cls, stage, creation=None):
        creation = {} if creation is None else creation
        creation.update(schema="costflow.synthetic_fixture_creation.v1", root_created=False,
                        children_created=[], children_identity_bound=[], residue_possible=False,
                        cleanup="not_needed")
        if os.getuid() != 0 or os.geteuid() != 0:
            raise FixturePathRejected("ci_fixture_native_root_required")
        stage("fixture_parent_selection", "filesystem")
        rejected, parent, binding = [], None, None
        for candidate in CANDIDATES:
            try:
                binding = directory_chain(candidate)
            except (OSError, FixturePathRejected) as error:
                rejected.append({"parent": str(candidate), "exception_type": type(error).__name__,
                    "errno": error.errno if isinstance(error, OSError) else None,
                    "error_code": getattr(error, "error_code", "ci_fixture_parent_open_failed")})
                continue
            parent = candidate
            break
        if parent is None:
            raise FixturePathRejected("ci_fixture_no_safe_existing_parent")
        stage("fixture_create", "filesystem")
        root = parent / (PREFIX + secrets.token_hex(16))
        creation.update(parent=str(parent), run_root=str(root))
        # No parents=True, chmod, chown, existing-directory reuse or retry.
        if directory_chain(parent) != binding:
            raise FixturePathRejected("ci_fixture_parent_changed_before_create")
        parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
        root_fd, created, root_identity = None, {}, None
        try:
            if directory_identity(os.fstat(parent_fd)) != binding[-1][1:] or directory_chain(parent) != binding:
                raise FixturePathRejected("ci_fixture_parent_changed_before_create")
            os.mkdir(root.name, mode=0o700, dir_fd=parent_fd)
            creation.update(root_created=True, residue_possible=True, cleanup="unbound_identity_retained")
            root_identity = directory_identity(os.stat(root.name, dir_fd=parent_fd, follow_symlinks=False))
            root_fd = os.open(root.name, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=parent_fd)
            if directory_identity(os.fstat(root_fd)) != root_identity:
                raise FixturePathRejected("ci_fixture_root_changed_after_create")
            for name in ("state", "daily"):
                os.mkdir(name, mode=0o700, dir_fd=root_fd)
                creation["children_created"].append(name)
                created[name] = directory_identity(os.stat(name, dir_fd=root_fd, follow_symlinks=False))
                creation["children_identity_bound"].append(name)
            stage("fixture_binding", "filesystem")
            chains = {name: directory_chain(path) for name, path in
                      (("root", root), ("state", root / "state"), ("source", root / "daily"))}
            if (chains["root"][-1][1:] != root_identity
                    or chains["state"][-1][1:] != created["state"]
                    or chains["source"][-1][1:] != created["daily"] or
                    any(chain[:len(binding)] != binding or stat.S_IMODE(chain[-1][5]) != 0o700 for chain in chains.values())):
                raise FixturePathRejected("ci_fixture_created_identity_rejected")
            paths = cls(root, chains)
            paths.rejected_parents = rejected
            creation.update(identity_bound=True, cleanup="ephemeral_VM_teardown_not_observed")
            return paths
        except BaseException:
            # Remove only exact newly created empty children after full recheck.
            try:
                if (root_fd is not None and directory_chain(parent) == binding
                        and directory_identity(os.fstat(root_fd)) == root_identity
                        and directory_identity(os.stat(root.name, dir_fd=parent_fd, follow_symlinks=False)) == root_identity):
                    creation["cleanup"] = "owned_empty_cleanup_attempted_residue_possible"
                    for name in reversed(tuple(created)):
                        if directory_identity(os.stat(name, dir_fd=root_fd, follow_symlinks=False)) == created[name]:
                            os.rmdir(name, dir_fd=root_fd)
                    os.rmdir(root.name, dir_fd=parent_fd)
                    creation.update(cleanup="owned_empty_creation_removed", residue_possible=False)
            except (OSError, FixturePathRejected):
                pass
            raise
        finally:
            if root_fd is not None:
                os.close(root_fd)
            os.close(parent_fd)

    def recheck(self):
        if self.root.parent not in CANDIDATES or not re.fullmatch(PREFIX + r"[0-9a-f]{32}", self.root.name):
            raise FixturePathRejected("ci_fixture_closed_root_required")
        for name, path in (("root", self.root), ("state", self.state), ("source", self.source)):
            if directory_chain(path) != self.chains[name] or stat.S_IMODE(self.chains[name][-1][5]) != 0o700:
                raise FixturePathRejected("ci_fixture_bound_chain_changed")

    def record(self):
        self.recheck()
        return {"schema": "costflow.synthetic_fixture_paths.v1", "root": str(self.root),
            "state": str(self.state), "source": str(self.source),
            "chains": {key: [list(item) for item in chain] for key, chain in self.chains.items()},
            "rejected_parents": getattr(self, "rejected_parents", []),
            "production_state": str(PRODUCTION_STATE),
            "production_source": "/" + "/".join(PRODUCTION_COMPONENTS),
            "production_paths_qualified": False,
            "fixture_disposal": "private run files remain until ephemeral VM teardown; teardown not observed"}

    @classmethod
    def attach(cls, record):
        if record.get("schema") != "costflow.synthetic_fixture_paths.v1" or record.get("production_paths_qualified") is not False:
            raise FixturePathRejected("ci_fixture_child_binding_required")
        paths = cls(record["root"], {name: tuple(tuple(item) for item in chain) for name, chain in record["chains"].items()})
        if record["state"] != str(paths.state) or record["source"] != str(paths.source) or set(paths.chains) != {"root", "state", "source"}:
            raise FixturePathRejected("ci_fixture_child_paths_mismatch")
        paths.recheck()
        return paths

    @contextmanager
    def bind(self, restore, daily):
        self.recheck()
        original_state, original_components = restore.DIAGNOSTIC_STATE, daily.COMPONENTS
        if original_state != PRODUCTION_STATE or original_components != PRODUCTION_COMPONENTS:
            raise FixturePathRejected("ci_fixture_unmodified_production_defaults_required")
        restore.DIAGNOSTIC_STATE = self.state
        daily.COMPONENTS = self.source.parts[1:]
        try:
            yield
        finally:
            restore.DIAGNOSTIC_STATE, daily.COMPONENTS = original_state, original_components
