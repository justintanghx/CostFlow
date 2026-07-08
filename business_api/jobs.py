"""Server-side compute job execution policy for current cloud read models."""

from __future__ import annotations

from dataclasses import dataclass

EXECUTABLE_QUERY_TIME_JOB_TYPES = {
    "fingerprint_source_rows",
    "rebuild_split_rows",
    "rebuild_project_resolution",
    "rebuild_vendor_resolution",
    "recalculate_contract_rollups",
    "recalculate_project_rollups",
    "recalculate_supplier_rollups",
}


@dataclass(frozen=True)
class ComputeJobExecution:
    status: str
    detail: str


def execute_compute_job(job_type: str) -> ComputeJobExecution:
    clean_job_type = str(job_type or "").strip()
    if clean_job_type in EXECUTABLE_QUERY_TIME_JOB_TYPES:
        return ComputeJobExecution(
            status="done",
            detail=(
                "completed server-side: current read models are computed from "
                "authoritative cloud tables at query time"
            ),
        )
    return ComputeJobExecution(
        status="failed",
        detail=f"no approved server-side executor for compute job type {clean_job_type!r}",
    )
