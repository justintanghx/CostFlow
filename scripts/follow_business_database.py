"""Publish byte updates from committed database changes, outside desktop/API requests."""
from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

import psycopg

from costflow.services.business_edition_crypto import org_key, read_entry, unframe
from scripts.export_business_database import BUSINESS_TABLES, export_database, seal_database
from scripts.publish_business_edition_patch import publish_patch

LOG = logging.getLogger(__name__)


def verify_notifications(conn):
    """Require the commit notifications on every data source before going idle."""
    expected = {(relation, trigger) for relation in (*BUSINESS_TABLES, "business_report_snapshots")
                for trigger in ("costflow_edition_insert", "costflow_edition_delete",
                                "costflow_edition_content", "costflow_edition_truncate")}
    rows = conn.execute("""SELECT c.relname,t.tgname FROM pg_trigger t
        JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND t.tgfoid=to_regproc('public.costflow_notify_business_edition')
          AND t.tgenabled IN ('O','A')""").fetchall()
    if not expected.issubset(rows):
        raise ValueError("business edition notification migration is incomplete")


def listen(primary, changed):
    while True:
        try:
            with psycopg.connect(service=primary, autocommit=True) as conn:
                verify_notifications(conn)
                conn.execute("LISTEN costflow_business_edition")
                # LISTEN is committed before catch-up starts, including after a
                # disconnect. Writes during an export queue the next capture.
                changed.set()
                for _ in conn.notifies():
                    changed.set()
        except (psycopg.Error, OSError, ValueError) as exc:
            LOG.error("Edition notification connection unavailable (%s)", type(exc).__name__)
            time.sleep(10)


def capture_connection(primary, source):
    with psycopg.connect(service=primary, autocommit=True) as conn:
        identity, database, lsn = conn.execute("""SELECT system_identifier,current_database(),
                pg_current_wal_insert_lsn() FROM pg_control_system()""").fetchone()
    conn = psycopg.connect(service=source)
    try:
        deadline = time.monotonic() + 60
        while True:
            with conn.transaction():
                system, name, ready = conn.execute("""SELECT system_identifier,current_database(),
                    CASE WHEN pg_is_in_recovery() THEN pg_last_wal_replay_lsn() >= %s::pg_lsn ELSE true END
                    FROM pg_control_system()""", (lsn,)).fetchone()
            if (system, name) != (identity, database):
                raise ValueError("edition source and notification database identities differ")
            if ready:
                return conn
            if time.monotonic() >= deadline:
                raise TimeoutError("edition source has not replayed the committed change")
            time.sleep(1)
    except BaseException:
        conn.close()
        raise


def event_cursor(path, org, key):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        entry = read_entry(db, key, "edition", org)
        if entry is None:
            raise ValueError("business edition organization mismatch")
        header, _ = unframe(entry)
        return int(header[1])


def promote_pending(seed, state, publication, org, key):
    current, pending = state / "current.sqlite", state / "pending.sqlite"
    previous = current if current.exists() else seed
    if event_cursor(pending, org, key) < event_cursor(previous, org, key):
        raise ValueError("business edition event cursor regressed")
    receipt = publish_patch(previous, pending, publication, key)
    if receipt is None:
        pending.unlink()
    else:
        # If interrupted after making the receipt visible, the exact same
        # pending file is available for the idempotent publication on restart.
        os.replace(pending, current)
    return receipt


def capture(seed, state, publication, org, key, connect):
    pending = state / "pending.sqlite"
    if pending.exists():
        promote_pending(seed, state, publication, org, key)
    with tempfile.TemporaryDirectory(dir=state, prefix="capture-") as private:
        raw = Path(private) / "source.sqlite"
        export_database(raw, org, None, connect=connect)
        seal_database(raw, pending, key)
    return promote_pending(seed, state, publication, org, key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("seed", "state", "publication", "master-key-file"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("org", "primary-service", "source-service"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    key = org_key(args.master_key_file.read_bytes(), args.org)
    event_cursor(args.seed, args.org, key)
    args.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The publisher runs on the Linux build host with a private durable volume.
    # Readers on Windows never run an export or acquire this writer lock.
    import fcntl

    with (args.state / "publisher.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        changed = threading.Event()
        threading.Thread(target=listen, args=(args.primary_service, changed), daemon=True).start()
        while changed.wait():
            time.sleep(1)  # Coalesce notifications before taking a snapshot.
            changed.clear()
            try:
                receipt = capture(args.seed, args.state, args.publication, args.org, key,
                                  lambda: capture_connection(args.primary_service, args.source_service))
                LOG.info("Edition publication completed, patch bytes %d", receipt["size"] if receipt else 0)
            except (OSError, ValueError, sqlite3.Error, psycopg.Error) as exc:
                LOG.error("Edition capture deferred (%s)", type(exc).__name__)
                time.sleep(30)
                changed.set()


if __name__ == "__main__":
    main()
