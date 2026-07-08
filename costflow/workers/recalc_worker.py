"""Retired workbook recalculation worker module.

Phase 9A cloud-client builds must not expose a desktop-side Excel recalculation
worker as a production long-running path. The historical
``WorkbookRecalculateWorker`` implementation was unused by the current
application shell and has been removed instead of hidden behind UI state.
Workbook changes now refresh CostFlow views through controller/read-model paths,
while authoritative compute work is tracked by the business API job lifecycle.
"""

from __future__ import annotations

RETIRED_PHASE9_REASON = "desktop Excel recalculation worker removed for cloud cutover"
