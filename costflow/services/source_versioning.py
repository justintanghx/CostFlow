from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

SENSITIVE_PATTERN = re.compile(
    r"(?i)(token|cookie|password|passwd|authorization|secret)=([^;\s]+)"
)


def compute_row_hash(row: Mapping[str, Any]) -> str:
    """Stable hash for read-only reconciliation of source-like row payloads."""

    volatile_keys = {"imported_at", "updated_at", "source_artifact_path", "source_row", "raw_json"}
    normalized = {key: row.get(key) for key in sorted(row) if key not in volatile_keys}
    return sha256_bytes(json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def collection_hash(fingerprints: Mapping[str, str]) -> str:
    """Stable hash for comparing already-built fingerprint maps."""

    return sha256_bytes(
        json.dumps(fingerprints, ensure_ascii=False, sort_keys=True).encode("utf-8")
    )


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sanitize_log_message(message: str) -> str:
    return SENSITIVE_PATTERN.sub(lambda match: f"{match.group(1)}=<redacted>", message)
