"""Keep a verified release edition readable while applying an authenticated delta."""
from __future__ import annotations

import base64
import hashlib
import os
import re
import sqlite3
import tempfile
import threading
import time
import zlib
from contextlib import closing
from pathlib import Path

from cryptography.exceptions import InvalidTag

from costflow.paths import state_dir

from .business_edition_delta import apply_patch


def _header(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        header = db.execute("SELECT key_id,root,sequence FROM edition_format").fetchone()
        if (not header or not all(isinstance(x, str) and re.fullmatch("[a-f0-9]{64}", x) for x in header[:2])
                or type(header[2]) is not int or header[2] < 0):
            raise ValueError("invalid business edition header")
        return header


class EditionSync:
    def __init__(self, fetch, keys, directory=None):
        self.fetch = fetch
        self.keys = keys
        self.directory = Path(directory or state_dir()) / "business-editions"
        self.lock = threading.Lock()
        self.next_check = {}

    def readable_path(self, seed):
        if not seed.is_file():
            return seed
        key_id, _, sequence = _header(seed)
        active = seed
        for candidate in (self.directory / key_id).glob("*.sqlite"):
            try:
                shadow_key, _, watermark = _header(candidate)
            except (ValueError, sqlite3.DatabaseError):
                continue
            if shadow_key == key_id and watermark > sequence:
                active, sequence = candidate, watermark
        return active

    def refresh(self, seed, scope):
        """Run only on a background read worker. Never issue a whole-database request."""
        if not seed.is_file() or not self.lock.acquire(blocking=False):
            return False
        try:
            active = self.readable_path(seed)
            key_id, base, sequence = _header(active)
            identity = (scope.org_id, key_id, base, sequence)
            now = time.monotonic()
            if now < self.next_check.get(identity, 0):
                return False
            self.next_check = {identity: now + 30}
            response = self.fetch(scope.account_id, base, 0, sequence)
            receipt = response["patch"]
            if receipt is None:
                return False
            if (receipt["base"] != base or type(receipt["sequence"]) is not int
                    or receipt["sequence"] <= sequence or type(receipt["size"]) is not int or receipt["size"] <= 0):
                raise ValueError("invalid business edition transition")
            key = self.keys.get(scope.org_id, scope.account_id, key_id)
            shadow = self.directory / key_id / (base + ".sqlite") if active == seed else active
            shadow.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=shadow.parent) as transfer:
                self._receive_patch(scope.account_id, base, sequence, response, receipt, transfer)
                if not shadow.exists():
                    with tempfile.TemporaryDirectory(dir=shadow.parent, prefix="edition-") as stage:
                        clone = Path(stage) / "edition.sqlite"
                        with closing(sqlite3.connect(seed.resolve().as_uri()+"?mode=ro",uri=True)) as original:
                            with closing(sqlite3.connect(clone)) as replica:
                                original.backup(replica)
                        try:
                            os.link(clone, shadow)
                        except FileExistsError:
                            pass  # Another window completed the same initial copy.
                with closing(sqlite3.connect(shadow)) as db:
                    db.execute("PRAGMA journal_mode=WAL")
                    if db.execute("SELECT root FROM edition_format").fetchone()[0] == receipt["head"]:
                        return True
                    apply_patch(db, key, base=base, head=receipt["head"], sequence=receipt["sequence"], patch=transfer)
            return True
        except (InvalidTag, zlib.error) as exc:
            raise ValueError("business edition authentication failed") from exc
        finally:
            self.lock.release()

    def _receive_patch(self, account, base, sequence, response, receipt, transfer):
        digest = hashlib.sha256()
        while True:
            offset = transfer.tell()
            if response["patch"] != receipt or response["offset"] != offset:
                raise ValueError("business edition transfer changed")
            chunk = base64.b64decode(response["bytes"], validate=True)
            if not chunk or offset + len(chunk) > receipt["size"]:
                raise ValueError("invalid business edition chunk")
            transfer.write(chunk)
            digest.update(chunk)
            if transfer.tell() == receipt["size"]:
                break
            response = self.fetch(account, base, transfer.tell(), sequence)
        if digest.hexdigest() != receipt["sha256"]:
            raise ValueError("business edition transfer hash mismatch")
