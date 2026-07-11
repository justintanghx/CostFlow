"""Fail-closed detection for explicitly requested legacy local recovery."""

from __future__ import annotations

import os

from costflow.db import SettingsDAO
from costflow.services.business_api_read_models import (
    ENV_BUSINESS_API_READ_MODELS,
    SETTING_BUSINESS_API_READ_MODELS,
)

_EXPLICIT_FALSE_VALUES = {"0", "false", "no", "off"}


def local_flow_recovery_explicitly_enabled(db) -> bool:
    """Return true only for an explicit environment or persisted opt-out."""
    raw_environment = str(os.environ.get(ENV_BUSINESS_API_READ_MODELS, "") or "").strip()
    if raw_environment:
        return raw_environment.casefold() in _EXPLICIT_FALSE_VALUES
    try:
        stored = SettingsDAO(db).get(SETTING_BUSINESS_API_READ_MODELS, None)
    except Exception:
        return False
    if stored is None:
        return False
    return str(stored).strip().casefold() in _EXPLICIT_FALSE_VALUES
