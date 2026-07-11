"""Retired Phase 9 data-source import worker module.

Desktop data-source import no longer owns a QThread execution path. Phase 9A
routes source imports through the business API so authority writes and queued
compute jobs are server-side.
"""

from __future__ import annotations

RETIRED_PHASE9_REASON = (
    "source import authority moved to business_api /imports/files and "
    "business_compute_jobs"
)
