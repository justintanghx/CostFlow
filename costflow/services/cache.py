"""Auto-cache service (item 14).

Every 10 minutes:

  1. WAL-checkpoint the SQLite database to flush dirty pages.
  2. Dump the user-modified ``cell_state`` + ``split_rows`` + ``contracts``
     + ``budgets`` tables to a JSON blob.
  3. Zip the JSON + the live ``costflow.db`` snapshot into
     ``state/auto_cache/cache_YYYYMMDD_HHMMSS.zip``.
  4. Keep at most ``KEEP_LAST`` snapshots (default 30); rotate the rest.

On app start, if a ``state/.unclean`` lockfile is present from the previous
run, ``offer_recovery`` returns the most recent cache path so the UI can
prompt the user.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import threading
import time
import zipfile
from dataclasses import dataclass

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from ..db import Database
from ..paths import state_dir

CACHE_DIRNAME = "auto_cache"
STATE_DIRNAME = "state"
LOCKFILE = ".unclean"
PREFS_FILENAME = "user_prefs.json"
KEEP_LAST = 30
INTERVAL_MS = 10 * 60 * 1000   # 10 minutes
_DEVICE_PREFS_LOCK = threading.RLock()


def _device_user_prefs_path(script_dir: str) -> tuple[str, str]:
    base_state = state_dir(script_dir)
    user = getpass.getuser() or "default"
    safe_user = re.sub(r"[^A-Za-z0-9_.-]+", "_", user) or "default"
    path = os.path.join(base_state, f"user_prefs_{safe_user}.json")
    legacy_path = os.path.join(base_state, PREFS_FILENAME)
    if not os.path.isfile(path) and os.path.isfile(legacy_path):
        try:
            shutil.copyfile(legacy_path, path)
        except OSError:
            pass
    return safe_user, path


def get_device_user_pref(script_dir: str, key: str, default=None):
    """Read one presentation preference without constructing legacy caches."""
    _, path = _device_user_prefs_path(script_dir)
    with _DEVICE_PREFS_LOCK:
        if not os.path.isfile(path):
            return default
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError):
            return default
        return data.get(key, default) if isinstance(data, dict) else default


def set_device_user_pref(script_dir: str, key: str, value) -> None:
    """Persist one presentation preference without cloud or business I/O."""
    _, path = _device_user_prefs_path(script_dir)
    with _DEVICE_PREFS_LOCK:
        data: dict = {}
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, json.JSONDecodeError):
                pass
        data[str(key)] = value
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
        except OSError as exc:
            print(f"set_device_user_pref error: {exc}")


@dataclass
class CacheSnapshot:
    path: str
    timestamp: float
    bytes: int


class AutoCacheService(QObject):
    snapshotTaken = pyqtSignal(str)   # path
    snapshotFailed = pyqtSignal(str)

    def __init__(self, script_dir: str, db: Database, parent=None):
        super().__init__(parent)
        self.script_dir = script_dir
        self.db = db
        # State lives under the canonical ``data/state`` folder.
        base_state = state_dir(script_dir)
        self.cache_dir = os.path.join(base_state, CACHE_DIRNAME)
        self.lock_path = os.path.join(base_state, LOCKFILE)
        # 按当前 OS 用户名隔离 user_prefs：多人共用同一份脚本目录（例如 Google Drive
        # 同步文件夹）时也能保持筛选/列偏好独立。
        safe_user, prefs_path = _device_user_prefs_path(script_dir)
        self.prefs_user = safe_user
        self.prefs_path = prefs_path
        os.makedirs(self.cache_dir, exist_ok=True)
        self._lock = threading.RLock()
        self._dirty = False
        self._snapshot_running = False
        self._timer = QTimer(self)
        self._timer.setInterval(INTERVAL_MS)
        self._timer.timeout.connect(self.snapshot_async)

    # ---- lifecycle -----------------------------------------------------
    def start(self) -> None:
        # Drop a lockfile so an unclean shutdown can be detected next launch.
        try:
            with open(self.lock_path, "w", encoding="utf-8") as fh:
                fh.write(str(time.time()))
        except OSError:
            pass
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        try:
            if os.path.isfile(self.lock_path):
                os.remove(self.lock_path)
        except OSError:
            pass

    # ---- snapshot ------------------------------------------------------
    def snapshot_async(self) -> None:
        with self._lock:
            if self._snapshot_running or not self._dirty:
                return
            self._snapshot_running = True
        threading.Thread(target=self._safe_snapshot, daemon=True).start()

    def _safe_snapshot(self) -> None:
        try:
            path = self.snapshot(force=True)
            if path:
                self.snapshotTaken.emit(path)
        except Exception as e:  # noqa: BLE001
            self.snapshotFailed.emit(str(e))
        finally:
            with self._lock:
                self._snapshot_running = False

    def mark_dirty(self) -> None:
        with self._lock:
            self._dirty = True

    def snapshot(self, *, force: bool = False) -> str | None:
        with self._lock:
            if not force and not self._dirty:
                return None
            ts = time.strftime("%Y%m%d_%H%M%S")
            zip_path = os.path.join(self.cache_dir, f"cache_{ts}.zip")
            # 1. Checkpoint. PASSIVE avoids the worst active-use stalls; the
            # SQLite backup API still gives us a consistent DB snapshot.
            try:
                self.db.checkpoint(truncate=False)
            except Exception:
                pass
            # 2. Snapshot DB file via APIs
            tmp_db = zip_path + ".db"
            self._copy_db(tmp_db)
            # 3. JSON dump of writable tables
            tmp_json = zip_path + ".json"
            self._dump_json(tmp_json)
            # 4. Zip both
            try:
                with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    zf.write(tmp_db, arcname="costflow.db")
                    zf.write(tmp_json, arcname="state.json")
            finally:
                for p in (tmp_db, tmp_json):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            # 5. Rotate
            self._rotate()
            self._dirty = False
            return zip_path

    def _copy_db(self, dest: str) -> None:
        # Use SQLite backup API for a consistent snapshot.
        import sqlite3
        src = self.db._conn  # type: ignore[attr-defined]
        try:
            with sqlite3.connect(dest) as backup:
                src.backup(backup)
        except Exception:
            # Fall back to a brutal file copy (WAL was just checkpointed)
            shutil.copyfile(self.db.path, dest)

    def _dump_json(self, dest: str) -> None:
        payload = {
            "ts": time.time(),
            "cell_state": [dict(r) for r in self.db.fetchall(
                "SELECT * FROM cell_state WHERE is_user_modified=1"
            )],
            "split_rows": [dict(r) for r in self.db.fetchall(
                "SELECT * FROM split_rows WHERE is_user_modified=1"
            )],
            "contracts": [dict(r) for r in self.db.fetchall("SELECT * FROM contracts")],
            "budgets": [dict(r) for r in self.db.fetchall("SELECT * FROM budgets")],
        }
        with open(dest, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, default=str)

    def _rotate(self) -> None:
        snaps = self._list_snapshots()
        if len(snaps) <= KEEP_LAST:
            return
        for s in snaps[: len(snaps) - KEEP_LAST]:
            try:
                os.remove(s.path)
            except OSError:
                pass

    def _list_snapshots(self) -> list[CacheSnapshot]:
        out: list[CacheSnapshot] = []
        if not os.path.isdir(self.cache_dir):
            return out
        for name in os.listdir(self.cache_dir):
            if not name.startswith("cache_") or not name.endswith(".zip"):
                continue
            p = os.path.join(self.cache_dir, name)
            try:
                st = os.stat(p)
                out.append(CacheSnapshot(path=p, timestamp=st.st_mtime, bytes=st.st_size))
            except OSError:
                continue
        out.sort(key=lambda s: s.timestamp)
        return out

    # ---- user prefs (small JSON, separate from cache snapshots) ---------
    def _load_prefs(self) -> dict:
        if not os.path.isfile(self.prefs_path):
            return {}
        try:
            with open(self.prefs_path, encoding="utf-8") as fh:
                data = json.load(fh)
                return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_prefs(self, data: dict) -> None:
        try:
            os.makedirs(os.path.dirname(self.prefs_path), exist_ok=True)
            with open(self.prefs_path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
        except OSError as e:
            print(f"AutoCacheService._save_prefs error: {e}")

    def get_user_pref(self, key: str, default=None):
        with self._lock:
            return self._load_prefs().get(key, default)

    def set_user_pref(self, key: str, value) -> None:
        with self._lock:
            data = self._load_prefs()
            data[key] = value
            self._save_prefs(data)

    # ---- recovery -------------------------------------------------------
    def offer_recovery(self) -> CacheSnapshot | None:
        """If lockfile is present from previous run, return the newest snapshot."""
        if not os.path.isfile(self.lock_path):
            return None
        snaps = self._list_snapshots()
        if not snaps:
            return None
        return snaps[-1]

    # ---- public helpers used by UI -----------------------------------------
    def list_snapshots(self) -> list[CacheSnapshot]:
        """Return all cached snapshots sorted oldest -> newest."""
        return self._list_snapshots()

    def cache_dir_path(self) -> str:
        return self.cache_dir

    def export_snapshot(self, src_path: str, dest_path: str) -> None:
        """Copy a snapshot zip to ``dest_path``. Raises on failure."""
        shutil.copyfile(src_path, dest_path)

    def snapshot_now(self) -> str | None:
        """Synchronously create a snapshot and return its path."""
        return self.snapshot(force=True)

    def protected_cells_dump(self) -> list[dict]:
        """Return user-protected ``cell_state`` rows (``is_user_modified=1``)
        as plain dicts for read-only inspection."""
        try:
            return [
                dict(r)
                for r in self.db.fetchall(
                    "SELECT record_id, column, value, source, updated_at "
                    "FROM cell_state WHERE is_user_modified=1 "
                    "ORDER BY record_id, column"
                )
            ]
        except Exception as e:  # noqa: BLE001
            print(f"protected_cells_dump warning: {e}")
            return []
