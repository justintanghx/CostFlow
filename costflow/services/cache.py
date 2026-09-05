"""Device presentation preferences; no business backups or recovery."""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import threading

from ..paths import state_dir

PREFS_FILENAME = "user_prefs.json"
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


class DevicePreferences:
    """Small compatibility object for the existing desktop preference callers."""

    def __init__(self, script_dir: str):
        self.script_dir = script_dir

    def get_user_pref(self, key: str, default=None):
        return get_device_user_pref(self.script_dir, key, default)

    def set_user_pref(self, key: str, value) -> None:
        set_device_user_pref(self.script_dir, key, value)
