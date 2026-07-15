"""Server-side compute job execution policy for current cloud read models."""

from __future__ import annotations

from dataclasses import dataclass

KNOWN_JOB_TYPES = {
    "fingerprint_source_rows",
    "rebuild_split_rows",
    "rebuild_project_resolution",
    "rebuild_vendor_resolution",
    "recalculate_contract_rollups",
    "recalculate_project_rollups",
    "recalculate_supplier_rollups",
    "capture_cost_report_snapshot",
    "apply_ai_cost_analysis",
    "scan_cost_code_projection_changes",
}


@dataclass(frozen=True)
class ComputeJobExecution:
    status: str
    detail: str


def execute_compute_job(job_type: str) -> ComputeJobExecution:
    clean_job_type = str(job_type or "").strip()
    if clean_job_type in KNOWN_JOB_TYPES:
        detail = (
            f"known compute job {clean_job_type!r} has no persisted-output executor; "
            "it cannot be marked succeeded"
        )
        if clean_job_type == "rebuild_split_rows":
            detail = "rebuild_split_rows requires the durable PostgreSQL flow projection worker"
        return ComputeJobExecution(status="failed", detail=detail)
    return ComputeJobExecution(
        status="failed",
        detail=f"no approved server-side executor for compute job type {clean_job_type!r}",
    )
