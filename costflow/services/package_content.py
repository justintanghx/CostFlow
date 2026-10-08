"""Versioned Windows package content identity, independent of ZIP container bytes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import zipfile
from pathlib import Path

SCHEMA_VERSION = "costflow.package_content.v1"
MAX_FILES = 100_000
MAX_BYTES = 4 * 1024**3
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", re.IGNORECASE)


class PackageContentError(ValueError):
    """Retain a fixed predicate code without exposing package member names."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def _safe_member(info):
    if info.orig_filename != info.filename:
        raise PackageContentError("package member path was normalized by ZIP decoding", "PACKAGE_PATH_NORMALIZED")
    name = info.filename.rstrip("/") if info.is_dir() else info.filename
    parts = name.split("/")
    if (not name or "\\" in name or ":" in name or "\x00" in name
            or any(not part or part in {".", ".."} or part.endswith((".", " "))
                   or _RESERVED.fullmatch(part) for part in parts)):
        raise PackageContentError("package contains an unsafe Windows path", "PACKAGE_PATH_UNSAFE")
    file_type = stat.S_IFMT(info.external_attr >> 16)
    if info.create_system == 3 and file_type not in {0, stat.S_IFREG, stat.S_IFDIR}:
        raise PackageContentError("package contains a special filesystem entry", "PACKAGE_ENTRY_SPECIAL")
    if info.flag_bits & 1:
        raise PackageContentError("encrypted package members are unsupported", "PACKAGE_MEMBER_ENCRYPTED")
    return name


def package_content_digest(path) -> dict:
    """Hash every regular member's exact name, length and bytes in stable order.

    Directory entries, timestamps, compression, ordering and ZIP extra fields
    carry no Windows application content. Unsafe or ambiguous extraction paths
    are rejected before reading member bodies; signed binaries remain byte-bound.
    """
    entries = []
    total = 0
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        if len(members) > MAX_FILES:
            raise PackageContentError("package has too many members", "PACKAGE_MEMBER_COUNT_CAP")
        names = {}
        for info in members:
            name = _safe_member(info)
            key = name.casefold()
            if key in names:
                raise PackageContentError("package has colliding member paths", "PACKAGE_PATH_COLLISION")
            names[key] = info.is_dir()
            total += info.file_size
            if total > MAX_BYTES or info.file_size < 0:
                raise PackageContentError("package exceeds the unpacked size bound", "PACKAGE_UNPACKED_BYTES_CAP")
        for key in names:
            parts = key.split("/")
            if any(names.get("/".join(parts[:index])) is False for index in range(1, len(parts))):
                raise PackageContentError("package file collides with a directory", "PACKAGE_FILE_DIRECTORY_COLLISION")
        for info in sorted(members, key=lambda item: item.filename):
            if info.is_dir():
                continue
            digest = hashlib.sha256()
            size = 0
            with archive.open(info) as stream:
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    if size > info.file_size:
                        raise PackageContentError("package member size changed", "PACKAGE_MEMBER_SIZE_CHANGED")
                    digest.update(chunk)
            if size != info.file_size:
                raise PackageContentError("package member is incomplete", "PACKAGE_MEMBER_INCOMPLETE")
            entries.append({"path": info.filename, "size": size, "sha256": digest.hexdigest()})
    encoded = json.dumps({"schema_version": SCHEMA_VERSION, "files": entries},
                         ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {"schema_version": SCHEMA_VERSION, "sha256": hashlib.sha256(encoded).hexdigest(),
            "file_count": len(entries), "size": total}


def validated_content_digest(value):
    """Unknown/malformed optional metadata cannot authorize a reconstructed ZIP."""
    if not isinstance(value, dict) or value.get("schema_version") != SCHEMA_VERSION:
        return None
    digest = str(value.get("sha256") or "").lower()
    count, size = value.get("file_count"), value.get("size")
    if (re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or type(count) is not int or not 0 < count <= MAX_FILES
            or type(size) is not int or not 0 < size <= MAX_BYTES):
        return None
    return {"schema_version": SCHEMA_VERSION, "sha256": digest, "file_count": count, "size": size}


def bind_package_content(feed_path, package_path):
    """Add content identity only to the exact byte-verified new full feed asset."""
    feed_path, package_path = Path(feed_path), Path(package_path)
    payload = json.loads(feed_path.read_text(encoding="utf-8-sig"))
    assets = [row for row in payload["Assets"]
              if row.get("FileName") == package_path.name and row.get("Type") == "Full"]
    if len(assets) != 1:
        raise ValueError("feed must bind exactly one matching full package")
    with package_path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if (str(assets[0].get("SHA256") or "").lower() != digest
                or assets[0].get("Size") != stream.tell()):
            raise ValueError("full package bytes do not match the feed")
        stream.seek(0)
        assets[0]["ContentDigest"] = package_content_digest(stream)
    # Only generated feed metadata changes; the signed package is never rewritten.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=feed_path.parent,
                                         prefix=feed_path.name + ".", suffix=".next", delete=False) as handle:
            temporary = handle.name
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
            handle.write("\n")
        os.replace(temporary, feed_path)
        temporary = None
    finally:
        if temporary is not None:
            os.unlink(temporary)
