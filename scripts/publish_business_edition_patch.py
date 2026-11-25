"""Prepare a forward-only edition update for an authenticated publication directory."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from costflow.services.business_edition_crypto import FORMAT, key_id, org_key
from costflow.services.business_edition_delta import edition_root, write_patch


def _existing_transition(path, base, head, sequence):
    receipt = json.loads(path.read_bytes())
    if (receipt["base"], receipt["head"], receipt["sequence"]) != (base, head, sequence):
        raise ValueError("conflicting immutable edition publication")
    digest = receipt["sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("invalid immutable edition payload digest")
    with path.with_name(digest + ".patch").open("rb") as payload:
        if (os.fstat(payload.fileno()).st_size != receipt["size"]
                or hashlib.file_digest(payload, "sha256").hexdigest() != digest):
            raise ValueError("conflicting immutable edition payload")
    return receipt


def publish_patch(old: Path, new: Path, directory: Path, key: bytes):
    def read_db(path):
        return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)

    identity = key_id(key)
    directory = directory / identity
    directory.mkdir(parents=True, exist_ok=True)
    with closing(read_db(old)) as previous, closing(read_db(new)) as current:
        previous.execute("BEGIN")
        current.execute("BEGIN")
        old_header, = previous.execute("SELECT * FROM edition_format").fetchall()
        new_header, = current.execute("SELECT * FROM edition_format").fetchall()
        if (old_header[:2] != (FORMAT, identity) or new_header[:2] != (FORMAT, identity)
                or any(not isinstance(h[2], str) or not re.fullmatch(r"[a-f0-9]{64}", h[2])
                       for h in (old_header, new_header))
                or new_header[3] < old_header[3]):
            raise ValueError("edition update must advance the same organization")
        if old_header[2] == new_header[2]:
            if edition_root(previous) != old_header[2] or edition_root(current) != new_header[2]:
                raise ValueError("edition content directory mismatch")
            return None  # Same business bytes and cursors. No transition to advertise.
        if new_header[3] == old_header[3]:
            raise ValueError("different edition roots at the same capture time")
        published = directory / (old_header[2] + ".json")
        # Content can return to a previous state (for example, a report
        # correction and its undo). Preserve every old client's next hop.
        if published.exists() and json.loads(published.read_bytes())["sequence"] <= old_header[3]:
            history = directory / old_header[2]
            history.mkdir(exist_ok=True)
            published = history / (str(old_header[3]) + ".json")
        if published.exists():
            base, head = edition_root(previous), edition_root(current)
            if (base, head) != (old_header[2], new_header[2]):
                raise ValueError("edition content directory mismatch")
            return _existing_transition(published, base, head, new_header[3])
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as out:
            staged = Path(out.name)
            try:
                base, head = write_patch(previous, current, key, out)
                if (base, head) != (old_header[2], new_header[2]):
                    raise ValueError("edition content directory mismatch")
                out.flush()
                os.fsync(out.fileno())
            except BaseException:
                out.close()
                staged.unlink(missing_ok=True)
                raise
        try:
            with staged.open("rb") as payload:
                digest = hashlib.file_digest(payload, "sha256").hexdigest()
            receipt = dict(base=base, head=head, sequence=new_header[3], sha256=digest, size=staged.stat().st_size)
            target = directory / (digest + ".patch")
            try:
                os.link(staged, target)
            except FileExistsError:
                with target.open("rb") as existing:
                    if hashlib.file_digest(existing, "sha256").hexdigest() != digest:
                        raise ValueError("conflicting immutable edition payload") from None
        finally:
            staged.unlink(missing_ok=True)
    # Make the transition visible only after the complete payload is durable.
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as out:
        staged = Path(out.name)
        try:
            out.write(json.dumps(receipt).encode())
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            out.close()
            staged.unlink(missing_ok=True)
            raise
    try:
        target = published
        try:
            os.link(staged, target)
        except FileExistsError:
            return _existing_transition(target, base, head, new_header[3])
    finally:
        staged.unlink(missing_ok=True)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("previous", "current", "publication", "master-key-file"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--org", required=True)
    args = parser.parse_args()
    receipt = publish_patch(args.previous, args.current, args.publication, org_key(args.master_key_file.read_bytes(), args.org))
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
