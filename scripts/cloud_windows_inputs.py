"""Assemble only byte-bound frozen inputs; never overwrite or upload binaries."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

try:
    from scripts import cloud_dev
    from scripts import cloud_windows_acceptance as acceptance
except ImportError:
    import cloud_dev
    import cloud_windows_acceptance as acceptance

MAX_INPUT_BYTES = 1024**3
MAX_FILE_BYTES = 256 * 1024**2


def assemble(freeze: Path, expected_sha256: str, acquired: Path, output: str) -> dict:
    """Verify all source files before copying a bounded, flat, fresh input set."""
    roots = (freeze.parent, acquired)
    if any(root.is_symlink() or not root.is_dir() or root.resolve() != root.absolute() for root in roots):
        raise RuntimeError("Input roots must be literal directories without symlink ancestors")
    destination_path = Path(output).resolve()
    if any(destination_path == root.resolve() or root.resolve() in destination_path.parents for root in roots):
        raise RuntimeError("Output must be separate from both input roots")
    if freeze.is_symlink() or not freeze.is_file() or freeze.stat().st_size > 64 * 1024:
        raise RuntimeError("Frozen input manifest unavailable")
    if acceptance.digest(freeze) != expected_sha256:
        raise RuntimeError("Frozen input manifest SHA differs")
    value = json.loads(freeze.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("ready") is not True:
        raise RuntimeError("Frozen inputs not ready")
    source = value.get("source")
    if not isinstance(source, dict) or set(source) != {"commit", "tree"}:
        raise RuntimeError("Frozen source missing")
    cloud_dev.check_source(**source)
    rows = value.get("assets")
    if not isinstance(rows, dict) or not 1 <= len(rows) <= 16:
        raise RuntimeError("Frozen input inventory invalid")
    selected = []
    names = set()
    total = freeze.stat().st_size
    for row in rows.values():
        if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", row["name"]) is None
                or ".." in row["name"] or type(row.get("bytes")) is not int
                or not 0 < row["bytes"] <= MAX_FILE_BYTES):
            raise RuntimeError("Frozen file descriptor missing")
        total += row["bytes"]
        if total > MAX_INPUT_BYTES:
            raise RuntimeError("Frozen inputs exceed 1GiB")
        # bound_file validates names, integer sizes, hashes and symlinks.
        candidates = [root / row["name"] for root in roots if (root / row["name"]).exists()
                      or (root / row["name"]).is_symlink()]
        if len(candidates) != 1:
            raise RuntimeError("Frozen file absent or ambiguous across input roots")
        path = acceptance.bound_file(candidates[0].parent, row)
        key = path.name.casefold()
        if key in names or key == "freeze.json":
            raise RuntimeError("Overlapping or oversized frozen input")
        names.add(key)
        selected.append((path, row))
    destination = cloud_dev.fresh_output(output)
    for path, row in selected:
        digest = hashlib.sha256()
        count = 0
        with path.open("rb") as stream, (destination / row["name"]).open("xb") as target:
            while chunk := stream.read(1024 * 1024):
                count += len(chunk)
                if count > row["bytes"]:
                    raise RuntimeError("Input changed during assembly")
                digest.update(chunk)
                target.write(chunk)
        if count != row["bytes"] or digest.hexdigest() != row["sha256"]:
            raise RuntimeError("Input changed during assembly")
    # Copy exact manifest bytes last; an incomplete assembly lacks its entrypoint.
    payload = freeze.read_bytes()
    if hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise RuntimeError("Frozen manifest changed during assembly")
    (destination / "freeze.json").write_bytes(payload)
    cloud_dev.check_source(**source)
    return {"prepared": True, "executed": False, "files": len(selected), "bytes": total,
            "freeze_sha256": expected_sha256, "source": source, "uploaded_binaries": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", type=Path, required=True)
    parser.add_argument("--freeze-sha256", required=True)
    parser.add_argument("--acquired", type=Path, required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    cloud_dev.check_python()
    cloud_dev.check_locks()
    print(json.dumps(assemble(args.freeze, args.freeze_sha256, args.acquired, args.output)))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError, OSError):
        raise SystemExit("Frozen input assembly failed; no execution permitted") from None
