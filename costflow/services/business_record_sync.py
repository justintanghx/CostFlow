"""Keep changed organization records in a local encrypted SQLite transaction."""

import gzip
import hashlib
import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESSIV

from costflow.paths import state_dir

from .business_collections import BUSINESS_TABLES, bucket_for, directory_bytes, directory_hash
from .business_edition_crypto import frame, read_entry, unframe, write_entry
from .snapshot_parts import read_changed_payload

_SCHEMA = "CREATE TABLE IF NOT EXISTS entries(name BLOB PRIMARY KEY, body BLOB NOT NULL, digest BLOB NOT NULL) WITHOUT ROWID"


def _data(db, seed, key, *parts):
    raw = read_entry(db, key, *parts)
    return read_entry(seed, key, *parts) if raw is None else raw


class BusinessRecordSync:
    def __init__(self, fetch, keys, directory=None):
        self.fetch = fetch
        self.keys = keys
        self.directory = Path(directory or state_dir()) / "business-records"
        self.lock = threading.Lock()
        self.active = False
        self.wakeup = threading.Event()
        self.status = "pending"
        self.closed = threading.Event()

    def close(self):
        self.closed.set()
        self.wakeup.set()

    def schedule(self, seed, scope, *, changed=False):
        if self.closed.is_set() or not seed.is_file():
            return
        with self.lock:
            if self.active:
                if changed:
                    self.wakeup.set()
                return
            self.active = True
        threading.Thread(
            target=self._run,
            args=(seed, scope),
            name="CostFlow local business records",
            daemon=True,
        ).start()

    def _run(self, seed, scope):
        from . import perf_log

        while not self.closed.is_set():
            self.wakeup.clear()
            try:
                result = self.sync(seed, scope)
                self.status = "idle"
                if result:
                    perf_log.mark("BUSINESS-RECORDS-VERIFIED", **result)
            except Exception as exc:
                self.status = "deferred"
                perf_log.mark(
                    "BUSINESS-RECORDS-UPDATE-DEFERRED",
                    error=type(exc).__name__,
                    code=str(getattr(exc, "code", ""))[:80],
                )
            # PostgreSQL statistics can arrive after a business event. A bounded
            # idle revision check also catches that flush and interrupted reads.
            self.wakeup.wait(60)
        with self.lock:
            self.active = False

    def _identity(self, seed, scope):
        key_id, root = seed.execute("SELECT key_id,root FROM edition_format").fetchone()
        key = self.keys.get(scope.org_id, scope.account_id, key_id, cached_only=True)
        if not key or read_entry(seed, key, "edition", scope.org_id) is None:
            return None
        identity = hashlib.sha256(
            directory_bytes([scope.org_id, scope.account_id, root])
        ).hexdigest()
        return key, self.directory / (identity + ".sqlite")

    def project_publication(self, seed, scope, *, cursor_only=False):
        """Resolve the current native project publication in one committed generation."""
        binding = self._identity(seed, scope)
        if binding is None:
            return None
        key, path = binding
        if not path.is_file():
            return None
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='entries'").fetchone():
                return None
            entry = read_entry(db, key, "project_publication", scope.project_id)
            if entry is None:
                return None
            identity, cursor = json.loads(entry)
            if cursor_only:
                return cursor
            raw = _data(db, seed, key, "row", "business_project_runtime_snapshots", identity)
            published = json.loads(raw)
            if (
                published["org_id"] != scope.org_id
                or published["project_id"] != scope.project_id
                or published["view_key"] != "project_facts"
            ):
                raise ValueError("local publication scope mismatch")
            header = [
                str(published["revision"]),
                published["content_hash"],
                {**published["manifest"], "event_sequence": cursor},
            ]
            compressed = published["payload_gzip"]
            if not compressed.startswith(chr(92) + "x"):
                raise ValueError("invalid native project publication")
            return header, gzip.decompress(bytes.fromhex(compressed[2:]))

    def report_entry(self, seed, scope, *parts):
        binding = self._identity(seed, scope)
        if binding is None:
            return None
        key, path = binding
        if not path.is_file():
            return None
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='entries'").fetchone():
                return None
            return read_entry(db, key, *parts)

    def read_row(self, seed_path, scope, table, identity):
        if table not in BUSINESS_TABLES:
            raise ValueError("unknown business collection")
        with closing(sqlite3.connect(seed_path.resolve().as_uri() + "?mode=ro", uri=True)) as seed:
            binding = self._identity(seed, scope)
            if binding is None:
                return None
            key, path = binding
            if path.is_file():
                with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                    ready = db.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='entries'"
                    ).fetchone()
                    row = read_entry(db, key, "row", table, identity) if ready else None
                    if row is not None:
                        return row or None
            return read_entry(seed, key, "row", table, identity)

    def sync(self, seed_path, scope):
        def request(operation, **kwargs):
            if self.closed.is_set():
                raise InterruptedError("record synchronization closed")
            return self.fetch(scope, {"operation": operation, **kwargs})

        def transfer(old, operation, *, first=None, **params):
            first = first or request(operation, **params)
            root = first["root"]

            def fetch(keys):
                answer = request(operation, **params, root=root, parts=keys)
                if answer.get("root") != root:
                    raise ValueError("business data changed during transfer")
                return answer["parts"]

            return read_changed_payload(old, root, fetch)

        with closing(sqlite3.connect(seed_path.resolve().as_uri() + "?mode=ro", uri=True)) as seed:
            binding = self._identity(seed, scope)
            if binding is None:
                return None
            key, path = binding
            self.directory.mkdir(parents=True, exist_ok=True)
            with (
                closing(sqlite3.connect(path, timeout=10)) as db,
                closing(sqlite3.connect("")) as staged,
            ):
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='entries'").fetchone():
                    db.execute("PRAGMA journal_mode=WAL")
                    db.execute(_SCHEMA)
                staged.execute(_SCHEMA)
                cipher = AESSIV(key)

                def put(raw, *parts):
                    write_entry(staged, cipher, key, raw, *parts)

                previous = read_entry(db, key, "verified_state", scope.org_id)
                known = json.loads(previous) if previous else {}
                previous_hash = hashlib.sha256(previous).hexdigest() if previous else None
                state = request("state", base=previous_hash)
                if previous_hash and state.get("digest") == previous_hash:
                    return None
                tables = state["tables"]
                if set(tables) != {*BUSINESS_TABLES, "report_history"}:
                    raise ValueError("business collection scope mismatch")
                changed = [name for name in BUSINESS_TABLES if known.get(name) != tables[name]]
                reports_changed = known.get("report_history") != tables["report_history"]
                if not changed and not reports_changed:
                    return None
                verify = {}
                projects = set()
                writes = removals = 0
                for table in changed:
                    args = {"table": table, "state": tables[table]}
                    raw_roots = _data(db, seed, key, "record_roots", table)
                    if raw_roots is None:
                        raise ValueError("installed business row directory unavailable")
                    base_roots = json.loads(raw_roots)
                    base = hashlib.sha256(raw_roots).hexdigest()
                    response = request("roots", base=base, **args)
                    if response.get("digest") == base:
                        continue
                    roots = response["roots"]
                    digest = hashlib.sha256(directory_bytes(roots)).hexdigest()
                    if digest != response.get("digest"):
                        raise ValueError("cloud business table root mismatch")
                    verify[table] = digest
                    if len(roots) != 256 or len(base_roots) != 256:
                        raise ValueError("invalid business collection directory")
                    for number, target in enumerate(roots):
                        if target == base_roots[number]:
                            continue
                        parts = ("record_directory", table, str(number))
                        before = json.loads(_data(db, seed, key, *parts) or b"{}")
                        if directory_hash(before) != base_roots[number]:
                            raise ValueError("local business directory mismatch")
                        after = transfer(before, "directory", **args, bucket=number)
                        if directory_hash(after) != target or any(
                            bucket_for(i) != number for i in after
                        ):
                            raise ValueError("cloud business directory mismatch")
                        if table in {
                            "business_project_analysis_heads",
                            "business_project_runtime_snapshots",
                        }:
                            for identity in before.keys() | after.keys():
                                if before.get(identity) != after.get(identity):
                                    primary = json.loads(identity)
                                    if primary[0] != scope.org_id:
                                        raise ValueError("native publication organization changed")
                                    projects.add(primary[1])
                        for i in before.keys() - after.keys():
                            put(b"", "row", table, i)
                            removals += 1
                        updates = [i for i, h in after.items() if before.get(i) != h]
                        for pos in range(0, len(updates), 32):
                            ids = updates[pos : pos + 32]
                            old = {}
                            for i in ids:
                                raw = _data(db, seed, key, "row", table, i)
                                if raw:
                                    old[i] = raw.decode()
                            new = transfer(old, "rows", **args, identities=ids)
                            if new.keys() != set(ids):
                                raise ValueError("incomplete changed business records")
                            for i, value in new.items():
                                raw = value.encode()
                                if hashlib.sha256(raw).hexdigest() != after[i]:
                                    raise ValueError("business row content mismatch")
                                put(raw, "row", table, i)
                                writes += 1
                        put(directory_bytes(after), *parts)
                    if roots != base_roots:
                        put(directory_bytes(roots), "record_roots", table)
                from .runtime_presentation import PRESENTATION_CONTRACT_VERSION

                def current_row(table, *primary):
                    identity = json.dumps(primary, ensure_ascii=False, separators=(", ", ": "))
                    raw = read_entry(staged, key, "row", table, identity)
                    if raw is None:
                        raw = _data(db, seed, key, "row", table, identity)
                    return json.loads(raw) if raw else None

                for project in projects:
                    head = current_row("business_project_analysis_heads", scope.org_id, project)
                    if not head or not head["manifest"].get("facts"):
                        continue
                    digest = head["manifest"]["facts"]["content_hash"]
                    primary = (
                        scope.org_id,
                        project,
                        head["revision"],
                        "project_facts",
                        PRESENTATION_CONTRACT_VERSION,
                        digest,
                    )
                    row = current_row("business_project_runtime_snapshots", *primary)
                    if not row or row["content_hash"] != digest:
                        raise ValueError("native project head and publication disagree")
                    cursor = max(
                        (
                            current_row("business_event_scope_heads", scope.org_id, location) or {}
                        ).get("delivery_sequence", 0)
                        for location in (project, "__org__")
                    )
                    put(
                        directory_bytes([json.dumps(primary, ensure_ascii=False), cursor]),
                        "project_publication",
                        project,
                    )
                if reports_changed:
                    args = {"state": tables["report_history"]}
                    first = request("reports", **args)
                    previous_root = read_entry(db, key, "report_root", scope.org_id)
                    if previous_root != first["root"].encode("ascii"):
                        history = json.loads(
                            _data(db, seed, key, "report_history", scope.org_id) or b"[]"
                        )
                        old = {}
                        for summary in history:
                            report = summary["report_id"]
                            _, body = unframe(_data(db, seed, key, "report", scope.org_id, report))
                            old[report] = json.loads(body)
                        current = transfer(
                            {"history": history, "reports": old}, "reports", first=first, **args
                        )
                        updates = current["reports"]
                        summaries = {r["report_id"]: r for r in current["history"]}
                        if updates.keys() != summaries.keys() or len(summaries) != len(
                            current["history"]
                        ):
                            raise ValueError("business report directory mismatch")
                        before = {r["report_id"]: r for r in history}
                        for report in old.keys() - updates.keys():
                            put(b"", "report", scope.org_id, report)
                        for report, body in updates.items():
                            if (
                                report not in old
                                or before[report] != summaries[report]
                                or old[report] != body
                            ):
                                put(
                                    frame(summaries[report], directory_bytes(body)),
                                    "report",
                                    scope.org_id,
                                    report,
                                )
                        if history != current["history"]:
                            put(directory_bytes(current["history"]), "report_history", scope.org_id)
                        put(first["root"].encode("ascii"), "report_root", scope.org_id)
                        verify["report_history"] = first["root"]
                confirmed = request("verify", verify=verify) if verify else request("state")
                if confirmed["tables"] != tables:
                    raise ValueError("business data changed before local commit")
                put(directory_bytes(tables), "verified_state", scope.org_id)
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if (
                        self.closed.is_set()
                        or read_entry(db, key, "verified_state", scope.org_id) != previous
                    ):
                        raise ValueError("business data state changed before local commit")
                    db.executemany(
                        "INSERT OR REPLACE INTO entries(name,body,digest) VALUES(?,?,?)",
                        staged.execute("SELECT name,body,digest FROM entries"),
                    )
                return {"tables": len(changed), "updated": writes, "removed": removals}
