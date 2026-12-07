"""Package the complete sealed edition in files the shipping x86 updater can rebuild."""

import argparse
import hashlib
import sqlite3
import zipfile
from contextlib import ExitStack, closing
from pathlib import Path

from costflow.services.business_edition_crypto import (
    SHARED_VIEW_FORMAT,
    SUPPORTED_FORMATS,
    create_view_dictionary_table,
    edition_part_name,
    edition_root,
)


def _open_readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def split_edition(source, output):
    """Preserve every existing record, ciphertext and digest in stable key partitions."""
    output.mkdir(exist_ok=False)
    catalog = output / "business.sqlite"
    with closing(_open_readonly(source)) as original, closing(sqlite3.connect(catalog)) as index:
        original.execute("BEGIN")
        metadata = original.execute("SELECT format,key_id,root,sequence FROM edition_format").fetchall()
        if len(metadata) != 1 or metadata[0][0] not in SUPPORTED_FORMATS:
            raise ValueError("invalid sealed release database")
        tables = {r[0] for r in original.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        shared = metadata[0][0] == SHARED_VIEW_FORMAT
        if tables != ({"entries", "edition_format", "view_dictionaries"} if shared else {"entries", "edition_format"}):
            raise ValueError("expected the verified sealed release input")
        index.execute("CREATE TABLE edition_format(format TEXT,key_id TEXT,root TEXT,sequence INTEGER)")
        index.execute("CREATE TABLE entries(name BLOB PRIMARY KEY,body BLOB,digest BLOB NOT NULL) WITHOUT ROWID")
        index.execute("CREATE TABLE edition_files(prefix INTEGER PRIMARY KEY, length INTEGER, sha256 TEXT)")
        with index:
            index.execute("INSERT INTO edition_format VALUES (?,?,?,?)", metadata[0])
            if shared:
                create_view_dictionary_table(index)
                index.executemany("INSERT INTO view_dictionaries VALUES (?,?,?)",
                                  original.execute("SELECT name,body,digest FROM view_dictionaries ORDER BY name"))
            # Each partition has a fixed set of key prefixes across software releases.
            for prefix in range(256):
                first = bytes([prefix]) + bytes(31)
                last = bytes([prefix]) + b"\xff" * 31
                rows = original.execute(
                    "SELECT name,body,digest FROM entries WHERE name BETWEEN ? AND ? ORDER BY name",
                    (first, last),
                )
                part = output / edition_part_name(prefix)
                with closing(sqlite3.connect(part)) as data, data:
                    data.execute("CREATE TABLE entries(name BLOB PRIMARY KEY,body BLOB NOT NULL) WITHOUT ROWID")
                    for name, body, digest in rows:
                        data.execute("INSERT INTO entries VALUES (?,?)", (name, body))
                        index.execute("INSERT INTO entries VALUES (?,NULL,?)", (name, digest))
                index.execute("INSERT INTO edition_files VALUES (?,?,?)", (prefix, part.stat().st_size, _digest(part)))
            if edition_root(index) != metadata[0][2]:
                raise ValueError("installed index differs from the verified business records")
    return catalog


def edition_files(catalog):
    """Enumerate only the sealed database inputs named by the build catalog."""
    with closing(_open_readonly(catalog)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        formats = db.execute("SELECT format FROM edition_format").fetchall()
        if catalog.name != "business.sqlite" or len(formats) != 1 or formats[0][0] not in SUPPORTED_FORMATS:
            raise ValueError("invalid release database format")
        expected = {"entries", "edition_format", "edition_files"}
        if formats[0][0] == SHARED_VIEW_FORMAT:
            expected.add("view_dictionaries")
        if tables != expected:
            raise ValueError("release database contains unexpected tables")
        files = db.execute("SELECT prefix,length,sha256 FROM edition_files ORDER BY prefix").fetchall()
    if [r[0] for r in files] != list(range(256)):
        raise ValueError("release database partition directory is incomplete")
    return [(catalog.name, catalog.stat().st_size, _digest(catalog))] + [
        (edition_part_name(prefix), size, digest) for prefix, size, digest in files
    ]


def verify_edition(catalog, target):
    """Read the actual installed files or package members against the build catalog."""
    with ExitStack() as stack:
        archive = None if target.is_dir() else stack.enter_context(zipfile.ZipFile(target))
        for name, size, digest in edition_files(catalog):
            if archive is None:
                path = target / name
                actual_size = path.stat().st_size
                stream = path.open("rb")
            else:
                member = archive.getinfo("lib/app/_internal/costflow/assets/" + name)
                actual_size = member.file_size
                stream = archive.open(member)
            with stream:
                if actual_size != size or hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError(f"packaged business data differs: {name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("split", "verify"))
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    if args.operation == "split":
        split_edition(args.source, args.target)
    else:
        verify_edition(args.source, args.target)
