"""Copy one completed local download into its selected supplier directories."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path


def _digest(path: Path) -> bytes:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def copy_download_targets(task: dict, base_directory: str, *, is_running=lambda: True) -> list[str]:
    """Retry only filesystem copies; never overwrite a different existing file."""
    base = Path(base_directory).resolve()
    destinations = [Path(value).resolve() for value in task.get("target_dirs", ())]
    if not destinations:
        return []
    if any(not directory.is_relative_to(base) for directory in destinations):
        raise ValueError("archive directory is outside the selected folder")
    primary = destinations[0]
    if "_download_files" not in task:
        task["_download_files"] = [
            (str(path.resolve()), _digest(path).hex())
            for path in sorted(primary.iterdir())
            if path.is_file() and path.resolve().is_relative_to(primary)
        ]
    failures = []
    for destination in destinations[1:]:
        if not is_running():
            failures.append(str(destination))
            continue
        try:
            destination.mkdir(parents=True, exist_ok=True)
            for filename, digest in task["_download_files"]:
                source = Path(filename)
                if not source.is_relative_to(primary) or _digest(source).hex() != digest:
                    raise ValueError("downloaded source file changed before archiving")
                target = destination / source.name
                if not target.resolve().is_relative_to(destination):
                    raise ValueError("archive file points outside its folder")
                if target.exists():
                    if _digest(target).hex() != digest:
                        raise FileExistsError("a different archive file already exists")
                    continue
                created = False
                try:
                    with source.open("rb") as incoming, target.open("xb") as outgoing:
                        created = True
                        shutil.copyfileobj(incoming, outgoing)
                except BaseException:
                    if created:
                        target.unlink(missing_ok=True)
                    raise
                if _digest(target).hex() != digest:
                    target.unlink()
                    raise OSError("archive copy hash mismatch")
        except (OSError, ValueError):
            failures.append(str(destination))
    task["_copy_failures"] = failures
    return failures
