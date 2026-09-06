"""Retire only hash-bound files from CostFlow's former private translation bundle.

The shipped catalog is the deletion manifest. Unknown files, reparse points,
changed bytes and locked files are preserved. No recursive deletion is used.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path, PurePosixPath

from costflow.paths import asset_path
from costflow.services._retirement_windows import delete_verified_file, remove_empty_directory

SCHEMA = "costflow.retired_translation.v1"
RESOURCE_NAMES = ("ollama_runtime", "translation_model")


class RetirementStopped(Exception):
    pass


def _plain_path(path):
    path = Path(path)
    if not path.is_absolute() or path.absolute() != path.resolve():
        raise ValueError("unsafe_path")
    for part in (path, *path.parents):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("linked_path")
    return path


def _identity(path):
    info = _plain_path(path).stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("not_regular_file")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _digest(path, cancelled):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            if cancelled():
                raise RetirementStopped()
            digest.update(chunk)
    return digest.hexdigest()


def _resource_plan(root, definition, cancelled):
    _plain_path(root)
    files = definition["files"]
    marker = definition["marker"]
    if marker not in files:
        raise ValueError("invalid_resource_marker")
    allowed_dirs = {"."}
    for name in files:
        relative = PurePosixPath(name)
        if relative.is_absolute() or any(part in {"", ".", ".."} or ":" in part or "\\" in part for part in relative.parts):
            raise ValueError("invalid_catalog_path")
        allowed_dirs.update(str(parent) for parent in relative.parents)
    pending, found, directories = [root], [], []
    while pending:
        if cancelled():
            raise RetirementStopped()
        directory = pending.pop()
        _plain_path(directory)
        directories.append(directory)
        with os.scandir(directory) as entries:
            for entry in entries:
                path = _plain_path(Path(entry.path))
                relative = path.relative_to(root).as_posix()
                if entry.is_dir(follow_symlinks=False):
                    if relative not in allowed_dirs:
                        raise ValueError("unknown_directory")
                    pending.append(path)
                elif relative in files:
                    found.append(path)
                else:
                    raise ValueError("unknown_file")
    verified = []
    if found and not (root / marker).is_file():
        raise ValueError("missing_resource_marker")
    for path in sorted(found, key=lambda item: (item.name == marker, str(item))):
        expected = files[path.relative_to(root).as_posix()]
        identity = _identity(path)
        if identity[2] != expected["size"] or _digest(path, cancelled) != expected["sha256"]:
            raise ValueError("resource_changed")
        if identity != _identity(path):
            raise ValueError("resource_changed")
        verified.append((path, identity))
    return verified, sorted(directories, key=lambda path: len(path.parts), reverse=True)


def retire_translation_resources(roots, *, cancelled=lambda: False, catalog=None, record_plan=None):
    """Plan before unlinking; cancellation/failure keeps each component's marker."""
    if catalog is None:
        catalog = json.loads(Path(asset_path("retired_translation_resources.json")).read_text(encoding="utf-8"))
    if catalog.get("schema") != SCHEMA or set(catalog.get("resources", {})) != set(RESOURCE_NAMES):
        raise ValueError("invalid_retirement_catalog")
    result = {"schema": SCHEMA, "planned": [], "deleted": [], "bytes_freed": 0, "issues": [], "cancelled": False}

    def check_cancelled():
        if cancelled():
            raise RetirementStopped()

    for base in dict.fromkeys(Path(value) for value in roots):
        if not base.is_absolute() or base == Path(base.anchor):
            result["issues"].append({"path": str(base), "reason": "unsafe_path"})
            continue
        for name in RESOURCE_NAMES:
            root = base / name
            if not os.path.lexists(root):
                continue
            try:
                planned, directories = _resource_plan(root, catalog["resources"][name], cancelled)
                result["planned"].extend({"path": str(path), "bytes": identity[2]} for path, identity in planned)
                if record_plan is not None:
                    record_plan(result)
                for path, identity in planned:
                    check_cancelled()
                    expected = catalog["resources"][name]["files"][path.relative_to(root).as_posix()]
                    delete_verified_file(path, identity, expected, check_cancelled)
                    result["deleted"].append(str(path))
                    result["bytes_freed"] += identity[2]
                for directory in directories:
                    remove_empty_directory(directory)  # Empty directories only, never a recursive delete.
            except RetirementStopped:
                result["cancelled"] = True
                return result
            except (OSError, ValueError) as error:
                reason = str(error) if isinstance(error, ValueError) else type(error).__name__
                result["issues"].append({"path": str(root), "reason": reason})
    return result


def write_retirement_report(path, result):
    """Write the exact planned/deleted files without granting future deletion authority."""
    path = Path(path)
    _plain_path(path.parent)
    if os.path.lexists(path):
        _plain_path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".retired-translation-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(result, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)  # Only this invocation's exclusively created file.
