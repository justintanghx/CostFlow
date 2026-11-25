"""Prepare a forward-only edition update for an authenticated publication directory."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from costflow.services.business_edition_crypto import FORMAT, key_id, org_key
from costflow.services.business_edition_delta import build_patch


def publish_patch(old: Path, new: Path, directory: Path, key: bytes):
    def read_db(path):
        return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)

    with closing(read_db(old)) as previous, closing(read_db(new)) as current:
        identity = key_id(key)
        old_header, = previous.execute("SELECT * FROM edition_format").fetchall()
        new_header, = current.execute("SELECT * FROM edition_format").fetchall()
        if (old_header[:2] != (FORMAT, identity) or new_header[:2] != (FORMAT, identity)
                or new_header[3] <= old_header[3]):
            raise ValueError("edition update must advance the same organization")
        base, head, patch = build_patch(previous, current, key)
        if (base, head) != (old_header[2], new_header[2]):
            raise ValueError("edition content directory mismatch")
    directory = directory / identity
    directory.mkdir(parents=True, exist_ok=True)
    receipt = dict(base=base, head=head, sequence=new_header[3], sha256=hashlib.sha256(patch).hexdigest(),
                   size=len(patch))
    # Immutable objects first. Make the transition discoverable only after
    # the complete payload is durable in the publication directory.
    for target, content in ((directory / (receipt["sha256"] + ".patch"), patch),
                            (directory / (base + ".json"), json.dumps(receipt).encode())):
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as file:
            temp = Path(file.name)
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        try:
            try:
                os.link(temp, target)
            except FileExistsError:
                if target.read_bytes() != content:
                    raise ValueError("conflicting immutable edition publication") from None
        finally:
            temp.unlink(missing_ok=True)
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
