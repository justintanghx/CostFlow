"""Persistent split-row cache (Phase 1.5).

Problem the cache solves
------------------------

The Lark&Ramp_total workbook has ~70k rows. Running ``SplitEngine.auto_split``
on every record at app start takes 60-180 s — enough to make every launch feel
broken. The cache stores the resulting ``SplitRow`` tree in SQLite keyed by a
content fingerprint of the workbook (mtime + size + sha1 of the first 1 MB).

Lifecycle
---------

1.  After the loader produces ``Records``, the main window calls
    ``SplitCacheService.is_fresh(excel_path)``.
2.  Fresh → ``load_all()`` returns the persisted rows and we hydrate the
    engine in O(N) without re-running classification.
3.  Stale (or no entry) → run ``SplitPrecomputeWorker`` which loops
    ``engine.auto_split(rec)`` with a progress signal, then ``store_all()`` to
    persist the new tree. Subsequent restarts hit case 2.

The fingerprint deliberately uses the first 1 MB sha1 rather than the whole
file: the typical XLSM is 80-120 MB, so a full hash adds 1-2 s to every check
for negligible robustness gain (mtime + size already make accidental collisions
astronomically unlikely).
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence

from ..db import Database, SplitCacheMetaDAO, SplitRowDAO
from ..split_engine import SplitEngine, SplitRow


log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Fingerprint
# ---------------------------------------------------------------------------

_FINGERPRINT_PREFIX_BYTES = 1 * 1024 * 1024  # 1 MB
_SPLIT_ALGORITHM_VERSION = "explicit-project-amounts-v1"


def compute_fingerprint(excel_path: str) -> str:
    """Cheap content fingerprint: mtime + size + sha1(first 1 MB).

    Returns ``""`` if the file can't be read (so callers treat the cache as
    stale and force a rebuild rather than crashing).
    """
    try:
        st = os.stat(excel_path)
    except OSError:
        return ""
    try:
        h = hashlib.sha1()
        with open(excel_path, "rb") as fh:
            h.update(fh.read(_FINGERPRINT_PREFIX_BYTES))
        return f"{_SPLIT_ALGORITHM_VERSION}|{int(st.st_mtime)}|{st.st_size}|{h.hexdigest()}"
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

@dataclass
class CacheStatus:
    fresh: bool
    fingerprint: str
    row_count: int = 0
    record_count: int = 0


class SplitCacheService:
    """Read/write the persistent split-row cache."""

    def __init__(self, db: Database):
        self.db = db
        self._meta = SplitCacheMetaDAO(db)
        self._rows = SplitRowDAO(db)

    # ---- staleness check --------------------------------------------------
    def status(self, excel_path: str) -> CacheStatus:
        fp = compute_fingerprint(excel_path)
        if not fp:
            return CacheStatus(fresh=False, fingerprint="")
        entry = self._meta.get(excel_path)
        if not entry:
            return CacheStatus(fresh=False, fingerprint=fp)
        fresh = entry["fingerprint"] == fp
        return CacheStatus(
            fresh=fresh,
            fingerprint=fp,
            row_count=int(entry["row_count"]),
            record_count=int(entry["record_count"]),
        )

    def is_fresh(self, excel_path: str) -> bool:
        return self.status(excel_path).fresh

    # ---- whole-table load -------------------------------------------------
    def load_all(self) -> List[Dict]:
        """Return the persisted split-row rows ready for ``SplitEngine.hydrate_from_db_rows``."""
        return [dict(r) for r in self._rows.all_rows()]

    # ---- bulk write -------------------------------------------------------
    def store_all(
        self,
        excel_path: str,
        fingerprint: str,
        engine: SplitEngine,
        *,
        clear_first: bool = True,
    ) -> int:
        """Persist every SplitRow currently held by ``engine``.

        Returns the number of rows persisted. We DELETE non-user-modified rows
        first so a refresh that yields fewer rows for a record doesn't leave
        stragglers behind, then INSERT OR REPLACE the engine state.
        """
        rows_written = 0
        record_count = 0
        with self.db.transaction() as conn:
            if clear_first:
                conn.execute("DELETE FROM split_rows WHERE is_user_modified=0")
            for record_id, rows in engine.rows_by_record.items():
                record_count += 1
                for r in rows:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO split_rows(
                            row_id, record_id, parent_row_id, level, sort_order,
                            project_name, cost_code, split_amount, split_basis,
                            warning_flags, is_user_modified, updated_at
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            r.row_id, r.record_id, r.parent_row_id, r.level,
                            r.sort_order, r.project_name, r.cost_code,
                            float(r.split_amount or 0.0), r.split_basis or "",
                            self._json_flags(r.warning_flags),
                            1 if r.is_user_modified else 0,
                            time.time(),
                        ),
                    )
                    rows_written += 1
        self._meta.set(excel_path, fingerprint, rows_written, record_count)
        return rows_written

    # ---- incremental update ----------------------------------------------
    def update_for_records(
        self,
        excel_path: str,
        engine: SplitEngine,
        changed_record_ids: Iterable[int],
    ) -> int:
        """Re-persist only the supplied records (used after edits / refresh).

        Does NOT update the fingerprint; the caller decides whether the cache
        as a whole remains fresh.
        """
        rows_written = 0
        with self.db.transaction() as conn:
            for rid in changed_record_ids:
                conn.execute(
                    "DELETE FROM split_rows WHERE record_id=? AND is_user_modified=0",
                    (rid,),
                )
                for r in engine.rows_by_record.get(rid, []):
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO split_rows(
                            row_id, record_id, parent_row_id, level, sort_order,
                            project_name, cost_code, split_amount, split_basis,
                            warning_flags, is_user_modified, updated_at
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            r.row_id, r.record_id, r.parent_row_id, r.level,
                            r.sort_order, r.project_name, r.cost_code,
                            float(r.split_amount or 0.0), r.split_basis or "",
                            self._json_flags(r.warning_flags),
                            1 if r.is_user_modified else 0,
                            time.time(),
                        ),
                    )
                    rows_written += 1
        return rows_written

    def invalidate(self, excel_path: str) -> None:
        """Force the next start to recompute splits (e.g. after a 自动更新)."""
        self._meta.clear(excel_path)

    # ---- internal --------------------------------------------------------
    @staticmethod
    def _json_flags(flags: Sequence[str]) -> str:
        import json
        return json.dumps(list(flags or []))
