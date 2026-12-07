"""Read an installed organization's business edition without a network dependency."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import zlib
from contextlib import closing
from pathlib import Path

from costflow.paths import asset_path, state_dir

from .business_edition_crypto import (
    PAGED_FORMAT,
    SHARED_VIEW_FORMAT,
    SUPPORTED_FORMATS,
    decode_key,
    key_id,
    read_entry,
    unframe,
)


class EditionKeyCache:
    """Unlock once after login and retain an OS-protected key for offline use."""

    def __init__(self, fetch, protector, directory=None):
        self.fetch = fetch
        self.protector = protector
        self.directory = Path(directory or state_dir()) / "business-edition-keys"
        self.keys = {}
        self.view_dictionaries = {}
        self.lock = threading.Lock()
        self.unlock_locks = {}

    def get(self, org, account, expected, *, cached_only=False):
        identity = (org, account, expected)
        name = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        path = self.directory / name

        def cached_key():
            key = self.keys.get(identity)
            if key is not None:
                return key
            if path.is_file():
                key = self.protector.unprotect(path.read_bytes())
                if key_id(key) == expected:
                    self.keys[identity] = key
                    return key
            return None

        key = cached_key()
        if key is not None or cached_only:
            return key
        with self.lock:
            unlock = self.unlock_locks.setdefault(identity, threading.Lock())
        with unlock:
            key = cached_key()
            if key is not None:
                return key
            if self.fetch is None:
                raise ValueError("organization edition has not been unlocked on this desktop")
            result = self.fetch(account, expected)
            if result.get("org_id") != org:
                raise ValueError("business edition organization mismatch")
            key = decode_key(result["key"], expected)
            self.directory.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as file:
                temp = Path(file.name)
                try:
                    file.write(self.protector.protect(key))
                except BaseException:
                    file.close()
                    temp.unlink(missing_ok=True)
                    raise
            try:
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
            self.keys[identity] = key
            return key

    def view_dictionary(self, view, identity, load):
        """Reuse the authenticated reference across local reads in this session."""
        with self.lock:
            saved = self.view_dictionaries.get(view)
            if saved is not None and saved[0] == identity:
                return saved[1]
        reference = load()
        with self.lock:
            self.view_dictionaries[view] = (identity, reference)
        return reference


def activated_database_path() -> Path:
    return Path(asset_path("business.sqlite"))


def installed_edition_key_id():
    seed = activated_database_path()
    if not seed.is_file():
        return None
    with closing(sqlite3.connect(seed.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        fmt, expected = db.execute("SELECT format,key_id FROM edition_format").fetchone()
        if fmt not in SUPPORTED_FORMATS:
            raise ValueError("unsupported installed business edition")
    return expected


def unlock_installed_edition(cloud, account, org, *, enrollment=None):
    """Persist the authenticated reader's key before the login worker signals success."""
    expected = installed_edition_key_id()
    if expected is None:
        return
    from .business_api_client import build_business_api_client_from_cloud
    from .business_api_read_cache import DpapiPayloadProtector

    def fetch(expected_account, expected_key):
        result = enrollment if enrollment is not None else build_business_api_client_from_cloud(cloud.db, cloud).business_edition_key(expected_key)
        if result.get("user_id") != expected_account:
            raise ValueError("business edition login identity changed")
        return result

    EditionKeyCache(fetch, DpapiPayloadProtector()).get(org, account, expected)


def has_organization_edition(path, scope, keys):
    if keys is None or not path.is_file():
        return False
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        expected, = db.execute("SELECT key_id FROM edition_format").fetchone()
        key = keys.get(scope.org_id, scope.account_id, expected)
        return read_entry(db, key, "edition", scope.org_id) is not None


def scope_cursor(path, scope, keys, *, records=None):
    if keys is None or not path.is_file():
        return None
    from cryptography.exceptions import InvalidTag

    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            expected, = db.execute("SELECT key_id FROM edition_format").fetchone()
            key = keys.get(scope.org_id, scope.account_id, expected, cached_only=True)
            if key is None:
                return None
            if records and scope.view_key == "project_facts":
                updated = records.project_publication(db, scope, cursor_only=True)
                if updated is not None:
                    return updated
            selected = () if tuple(scope.project_ids) == (scope.project_id,) else scope.project_ids
            cursor = read_entry(db, key, "cursor", scope.project_id, scope.view_key,
                                json.dumps(sorted(selected), separators=(",", ":")))
            return int(cursor) if cursor is not None else None
    except (InvalidTag, ValueError, sqlite3.DatabaseError, zlib.error):
        return None


OFFLINE_READER_SETTING = "cloud.authenticated_offline_reader.v1"


def read_packaged_report(path, org, account, keys, report_id, *, records=None):
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        expected, = db.execute("SELECT key_id FROM edition_format").fetchone()
        key = keys.get(org, account, expected, cached_only=True)
        if key is None:
            return None
        parts = ("report_history", org) if report_id is None else ("report", org, report_id)
        entry = None
        if records is not None:
            from .cloud_runtime import CloudScope

            entry = records.report_entry(db, CloudScope(account, org, "__org__", "cost_report"), *parts)
        if entry is None:
            entry = read_entry(db, key, *parts)
        if not entry:
            return None
        if report_id is None:
            return json.loads(entry)
        summary, body = unframe(entry)
        if summary["report_id"] != report_id:
            raise ValueError("business report identity mismatch")
        return {**summary, "payload": json.loads(body)}


def read_prepared_flow(path, scope, keys):
    """Read the release-built FLOW index using the identity established at login."""
    if keys is None or scope.view_key != "flow" or scope.project_id != "__org__" or not path.is_file():
        return None
    from cryptography.exceptions import InvalidTag

    from . import packaged_flow

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        fmt, expected = db.execute("SELECT format,key_id FROM edition_format").fetchone()
        key = keys.get(scope.org_id, scope.account_id, expected, cached_only=True)
        if fmt not in SUPPORTED_FORMATS or key is None:
            return None
        selected = json.dumps(sorted(scope.project_ids), separators=(",", ":"))
        try:
            return packaged_flow.read(path, db, key, scope, selected,
                                      load_json=_load_view_payload if fmt == SHARED_VIEW_FORMAT else json.loads)
        except (InvalidTag, ValueError, TypeError, KeyError, sqlite3.DatabaseError, zlib.error) as exc:
            import logging

            logging.getLogger(__name__).warning("Packaged FLOW index rejected (%s)", type(exc).__name__)
            return None


def _load_view_payload(data):
    # Bound the transient comparison buffer. Larger snapshots and JSON that
    # doesn't reproduce byte-for-byte keep the original Python decoder.
    if len(data) <= 16 * 1024 * 1024:
        try:
            import orjson

            value = orjson.loads(data)
            if orjson.dumps(value) == data:
                return value
            del value
        except (ImportError, ValueError, TypeError):
            pass
    return json.loads(data)


def read_packaged_snapshot(path: Path, scope, *, keys=None, records=None, cached_only=False):
    """Read one verified scope from the immutable installation or an isolated build input."""
    from .cloud_runtime import (
        SnapshotEnvelope,
        SnapshotManifest,
        SnapshotVerificationError,
        _manifest_from_payload,
        _verify_snapshot,
    )
    from .project_facts import decode_project_facts

    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("BEGIN")
        selected = tuple(scope.project_ids)
        if selected == (scope.project_id,):
            selected = ()
        selection = json.dumps(sorted(selected), separators=(",", ":"))
        if keys is not None:
            format_id, expected_key = conn.execute("SELECT format,key_id FROM edition_format").fetchone()
            if format_id not in SUPPORTED_FORMATS:
                raise ValueError("unsupported business database format")
            key = keys.get(scope.org_id, scope.account_id, expected_key, cached_only=cached_only)
            if key is None:
                return None
            entry = read_entry(conn, key, "edition", scope.org_id)
            if entry is None:
                return None
            (authenticated_format, sequence, *_), _ = unframe(entry)
            logical_format = PAGED_FORMAT if format_id == SHARED_VIEW_FORMAT else format_id
            if authenticated_format != logical_format:
                raise ValueError("business edition format mismatch")
            updated = records.project_publication(conn, scope) if records and scope.view_key == "project_facts" else None
            if updated is not None:
                header, compressed = updated
            else:
                if scope.view_key == "project_facts":
                    entry = read_entry(conn, key, "facts", scope.project_id)
                else:
                    entry = read_entry(conn, key, "view", scope.project_id, scope.view_key, selection,
                                       cached_dictionary=getattr(keys, "view_dictionary", None))
                if entry is None:
                    return None
                header, compressed = unframe(entry)
        else:
            # Build verification reads the private input before sealing.
            edition = conn.execute("SELECT org_id,event_sequence FROM edition").fetchone()
            if edition is None or edition[0] != scope.org_id:
                return None
            sequence = edition[1]
            if scope.view_key == "project_facts":
                row = conn.execute("SELECT revision,content_hash,manifest,payload_gzip FROM desktop_project_facts WHERE project_id=?",
                                   (scope.project_id,)).fetchone()
                if row is None:
                    return None
                header, compressed = (row[0], row[1], json.loads(row[2])), row[3]
            else:
                row = conn.execute("SELECT manifest,payload FROM desktop_views WHERE project_id=? AND view_key=? AND project_ids=?",
                                   (scope.project_id, scope.view_key, selection)).fetchone()
                if row is None:
                    return None
                header, compressed = json.loads(row[0]), row[1]
    data = compressed if keys is not None else gzip.decompress(compressed)
    if scope.view_key != "project_facts":
        manifest = _manifest_from_payload(scope, header)
        payload = (_load_view_payload(data) if keys is not None and format_id == SHARED_VIEW_FORMAT
                   else json.loads(data))
        if manifest.content_hash_schema == "flow_bucket_root.v1":
            from .flow_bucket_hash import bundle_root_context
            from .flow_row_store import FlowRowStore

            binding = dict(revision=manifest.revision, scope_key=scope.project_id, view_key=scope.view_key)
            payload["rows"] = FlowRowStore(bundle_root_context(binding, payload), payload["rows"])
        envelope = SnapshotEnvelope(manifest, payload)
        _verify_snapshot(envelope, expected=manifest)
        return envelope
    revision, digest, metadata = header
    payload, _, _ = decode_project_facts(data, expected_hash=digest, expected_org_id=scope.org_id,
                                          expected_project_id=scope.project_id)
    if str(payload.get("revision")) != str(revision) or metadata["state"] not in {"ready", "verified_empty"}:
        raise SnapshotVerificationError("business database has an incomplete project publication")
    manifest = SnapshotManifest(scope=scope, revision=str(revision), event_sequence=metadata.get("event_sequence", sequence),
                                content_hash=digest, state=metadata["state"], total_count=metadata["total_count"],
                                presentation_contract_version=metadata["presentation_contract_version"])
    return SnapshotEnvelope(manifest, payload)
