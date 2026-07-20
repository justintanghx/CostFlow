"""Pure validation for Ramp-only source import request fields."""

from __future__ import annotations

from costflow.constants import (
    RAMP_FORM_KEYS,
    RAMP_IDENTITY_VERSION,
    RAMP_SNAPSHOT_MODE,
)

RAMP_IMPORT_TYPE = "source_ramp"
RAMP_FIXTURE_IMPORT_TYPE = "phase9_fixture_source_ramp"
RAMP_IMPORT_TYPES = frozenset({RAMP_IMPORT_TYPE, RAMP_FIXTURE_IMPORT_TYPE})


def validate_source_import_contract(
    *,
    import_type: str,
    import_mode: str,
    form_key: str = "",
    snapshot_mode: str = "",
    identity_version: str = "",
    ramp_parser: bool = False,
) -> tuple[str, str, str, str]:
    """Return normalized fields or fail closed on a mixed request contract."""

    clean_type = str(import_type or "").strip()
    clean_import_mode = str(import_mode or "incremental").strip().casefold()
    clean_form_key = str(form_key or "").strip().casefold()
    clean_snapshot_mode = str(snapshot_mode or "").strip().casefold()
    clean_identity_version = str(identity_version or "").strip()
    is_ramp = clean_type in RAMP_IMPORT_TYPES or ramp_parser
    if is_ramp:
        if clean_form_key not in RAMP_FORM_KEYS:
            raise ValueError(
                "source_ramp form_key must be other_ramp or construction_ramp"
            )
        if clean_snapshot_mode != RAMP_SNAPSHOT_MODE:
            raise ValueError(
                "source_ramp snapshot_mode must be complete_form"
            )
        if clean_identity_version != RAMP_IDENTITY_VERSION:
            raise ValueError(
                "source_ramp identity_version must be ramp.identity.v2"
            )
        if clean_import_mode != "snapshot":
            raise ValueError(
                "source_ramp compatibility import_mode must be snapshot"
            )
    elif clean_form_key or clean_snapshot_mode or clean_identity_version:
        raise ValueError(
            "Ramp-only form_key, snapshot_mode, and identity_version "
            "are not accepted for non-Ramp imports"
        )
    elif clean_import_mode not in {"incremental", "snapshot"}:
        raise ValueError("import_mode must be incremental or snapshot")
    return (
        clean_import_mode,
        clean_form_key,
        clean_snapshot_mode,
        clean_identity_version,
    )
