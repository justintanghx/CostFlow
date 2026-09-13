"""Measure the authoritative flow projection in one disposable 4c/4GiB database.

The command is intentionally narrow: it exercises the real PostgreSQL rebuild,
compares every optimized leaf field with a same-H run of the unoptimized
recognition algorithm, inventories/reconciles the pre-existing ``split_rows``
without treating old derived rows as current-rule Golden, creates a
distribution-preserving 2x source set with independent keys inside one
rollback-only transaction, and emits machine-readable evidence.
It must be run inside the exact-H Business API image with CPU and memory cgroup
limits; a DSN is read only from the named environment variable and is never
written to evidence or logs.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import shutil
import statistics
import sys
import tempfile
import time
from collections.abc import Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.flow_projection_jobs import rebuild_flow_projection  # noqa: E402
from business_api.job_control import (  # noqa: E402
    bind_job_runtime_control,
    reset_job_runtime_control,
)
from business_api.performance_evidence_binding import (  # noqa: E402
    load_business_performance_binding,
)
from costflow.constants import (  # noqa: E402
    FLOW_PROJECTION_DOUBLE_HARD_SECONDS,
    FLOW_PROJECTION_DOUBLE_TARGET_SECONDS,
    FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS,
    FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCES,
    FLOW_PROJECTION_MEASUREMENT_CPU_COUNT,
    FLOW_PROJECTION_MEASUREMENT_MEMORY_BYTES,
    FLOW_PROJECTION_PRODUCTION_HARD_SECONDS,
    FLOW_PROJECTION_PRODUCTION_TARGET_SECONDS,
    FLOW_PROJECTION_RATIO_HARD,
    FLOW_PROJECTION_RATIO_TARGET,
    FLOW_PROJECTION_RELEASE_VERSION,
    FLOW_PROJECTION_REUSED_SOURCE_KEYS,
)
from costflow.paths import (  # noqa: E402
    linux_cgroup_cpu_max_path,
    linux_cgroup_cpuset_effective_path,
    linux_cgroup_memory_max_path,
    linux_container_marker_path,
    linux_mountinfo_path,
)
from costflow.schema import record_id_for_key  # noqa: E402
from costflow.services import budget_recognition  # noqa: E402
from scripts.phase9_terminal_credentials import (  # noqa: E402
    safe_exception_evidence,
)

SCHEMA = "costflow.staging_machine_evidence.v1"
PREPARED_INPUT_SCHEMA = "costflow.projection_performance.inputs.v1"
EVIDENCE_TYPE = "performance"
RELEASE_VERSION = FLOW_PROJECTION_RELEASE_VERSION
EXPECTED_PRODUCTION_SOURCE_COUNTS = dict(FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS)
EXPECTED_PRODUCTION_SOURCES = FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCES
PRODUCTION_TARGET_SECONDS = FLOW_PROJECTION_PRODUCTION_TARGET_SECONDS
PRODUCTION_HARD_SECONDS = FLOW_PROJECTION_PRODUCTION_HARD_SECONDS
DOUBLE_TARGET_SECONDS = FLOW_PROJECTION_DOUBLE_TARGET_SECONDS
DOUBLE_HARD_SECONDS = FLOW_PROJECTION_DOUBLE_HARD_SECONDS
RATIO_TARGET = FLOW_PROJECTION_RATIO_TARGET
RATIO_HARD = FLOW_PROJECTION_RATIO_HARD
EXPECTED_CPU_COUNT = FLOW_PROJECTION_MEASUREMENT_CPU_COUNT
EXPECTED_MEMORY_BYTES = FLOW_PROJECTION_MEASUREMENT_MEMORY_BYTES
_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_IMAGE_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_DUPLICATE_PREFIX = "perf2x::"
_DUPLICATE_BATCH_SUFFIX = "::perf2x"
_PLANNER_STATISTICS_TABLES = (
    "source_transactions",
    "split_rows",
    "cloud_project_master",
    "cloud_project_mapping",
    "cloud_cost_code_dict",
    "business_projection_revisions",
    "business_flow_projection_leaf_rows",
    "business_flow_projection_rows",
)


@dataclass(frozen=True)
class DatasetResult:
    source_rows: int
    projection_rows: int
    warmup_seconds: float
    measured_seconds: tuple[float, float, float]
    median_seconds: float
    measured_nanoseconds: tuple[int, int, int]
    median_nanoseconds: int
    projection_sha256: str
    measured_projection_sha256: tuple[str, str, str]
    measured_projection_rows: tuple[int, int, int]
    measured_run_observations: tuple[dict[str, Any], dict[str, Any], dict[str, Any]]


class _RunCheckpointObserver:
    """Capture existing projection checkpoints without changing compute semantics."""

    def __init__(self, *, started_nanoseconds: int) -> None:
        self._started_nanoseconds = started_nanoseconds
        self.checkpoints: list[dict[str, Any]] = []

    async def checkpoint(
        self,
        _job: dict[str, Any],
        *,
        stage: str,
        current: int,
        total: int,
    ) -> bool:
        self.checkpoints.append(
            {
                "stage": stage,
                "current": current,
                "total": total,
                "offset_nanoseconds": time.perf_counter_ns() - self._started_nanoseconds,
            }
        )
        return False

    async def observe_cancellation(self, _job: dict[str, Any]) -> bool:
        return False

    async def finalize_cancelled(self, _job: dict[str, Any]) -> None:
        return None


class _RunSqlObserver:
    """Observe this collector's existing cursor without copying rows or SQL text."""

    def __init__(self, cursor):
        self._cursor = cursor
        self.statement_count = 0
        self.statement_ms = 0.0

    def __getattr__(self, name):
        return getattr(self._cursor, name)

    async def execute(self, *args, **kwargs):
        self.statement_count += 1
        started = time.perf_counter_ns()
        try:
            await self._cursor.execute(*args, **kwargs)
        finally:
            self.statement_ms += (time.perf_counter_ns() - started) / 1_000_000
        return self

    async def executemany(self, query, params_seq, **kwargs):
        def counted():
            for params in params_seq:
                self.statement_count += 1
                yield params

        started = time.perf_counter_ns()
        try:
            await self._cursor.executemany(query, counted(), **kwargs)
        finally:
            self.statement_ms += (time.perf_counter_ns() - started) / 1_000_000
        return self

    @asynccontextmanager
    async def copy(self, *args, **kwargs):
        self.statement_count += 1
        started = time.perf_counter_ns()
        try:
            async with self._cursor.copy(*args, **kwargs) as writer:
                yield writer
        finally:
            self.statement_ms += (time.perf_counter_ns() - started) / 1_000_000


async def _transaction_tuple_counts(cur):
    # Transaction-local table statistics count actual work, including repeated
    # scans. A SELECT count(*) result or a table's stock size is not rows read.
    await cur.execute("""select coalesce(sum(seq_tup_read+idx_tup_fetch),0)::bigint as rows_read,
        coalesce(sum(n_tup_ins+n_tup_upd+n_tup_del),0)::bigint as rows_written
        from pg_stat_xact_user_tables""")
    row = await cur.fetchone()
    return {key: int(row[key]) for key in ("rows_read", "rows_written")}


async def measure_database_roundtrip(cur, *, sample_count=20):
    """Measure the existing connection path, outside business-operation timers.

    This includes driver, transport, scheduling and trivial server execution;
    it is not pure network RTT and must never be subtracted from acceptance.
    """
    if type(sample_count) is not int or not 2 <= sample_count <= 100:
        raise ValueError("database roundtrip probe requires 2-100 samples")
    samples = []
    for index in range(sample_count + 1):
        started = time.perf_counter_ns()
        await cur.execute("select 1 as probe_value")
        row = await cur.fetchone()
        elapsed = (time.perf_counter_ns() - started) / 1_000_000
        if row != {"probe_value": 1}:
            raise RuntimeError("database roundtrip probe returned an invalid result")
        if index:
            samples.append(elapsed)
    ordered = sorted(samples)
    return {
        "method": "serial_select_one_with_fetch",
        "sample_count": sample_count,
        "warmup_statement_count": 1,
        "p50_ms": statistics.median(samples),
        "p95_ms": ordered[math.ceil(sample_count * 0.95) - 1],
        "min_ms": ordered[0], "max_ms": ordered[-1],
        "total_sample_ms": sum(samples),
        "excluded_from_business_timer": True,
        "subtracted_from_business_latency": False,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn-env", default="PHASE9_STAGING_DATABASE_URL")
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--business-scenario", type=Path, required=True)
    parser.add_argument("--business-gate", type=Path, required=True)
    parser.add_argument("--prepared-input-manifest", type=Path)
    parser.add_argument("--image-digest", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cpu-max-path", type=Path, default=linux_cgroup_cpu_max_path())
    parser.add_argument(
        "--memory-max-path",
        type=Path,
        default=linux_cgroup_memory_max_path(),
    )
    parser.add_argument(
        "--cpuset-effective-path",
        type=Path,
        default=linux_cgroup_cpuset_effective_path(),
    )
    parser.add_argument("--mountinfo-path", type=Path, default=linux_mountinfo_path())
    parser.add_argument(
        "--i-understand-disposable-database",
        action="store_true",
        help="Required: all writes occur in one transaction that is rolled back.",
    )
    return parser


def _validate_binding(args: argparse.Namespace) -> None:
    if not _IMAGE_DIGEST.fullmatch(args.image_digest):
        raise ValueError("--image-digest must be sha256:<64 lowercase hex characters>")
    if not args.i_understand_disposable_database:
        raise ValueError("--i-understand-disposable-database is required")
    if getattr(args, "prepared_input_manifest", None) is None:
        raise ValueError("--prepared-input-manifest is required for formal collection")


def validate_projection_performance_evidence(
    payload: Any,
    *,
    expected_binding: dict[str, str],
    expected_business_evidence: dict[str, Any],
) -> list[str]:
    """Independently validate the raw projection/server collector artifact."""
    failures: list[str] = []
    root = payload if isinstance(payload, dict) else {}
    if (
        root.get("schema") != SCHEMA
        or root.get("evidence_type") != EVIDENCE_TYPE
        or root.get("release_version") != RELEASE_VERSION
        or root.get("terminal_status") != "passed"
        or root.get("ready") is not True
        or root.get("binding") != expected_binding
        or root.get("business_evidence") != expected_business_evidence
        or root.get("blocking_failures") != []
    ):
        failures.append("projection performance envelope is incomplete or drifted")
    prepared_manifest = root.get("prepared_input_manifest")
    prepared_manifest = prepared_manifest if isinstance(prepared_manifest, dict) else {}
    if (
        set(prepared_manifest) != {"schema", "bytes", "sha256"}
        or prepared_manifest.get("schema") != PREPARED_INPUT_SCHEMA
        or not isinstance(prepared_manifest.get("bytes"), int)
        or isinstance(prepared_manifest.get("bytes"), bool)
        or prepared_manifest.get("bytes", 0) < 1
        or _HEX64.fullmatch(str(prepared_manifest.get("sha256") or "")) is None
    ):
        failures.append("prepared projection input manifest binding is incomplete")
    source_image = root.get("source_image")
    source_image = source_image if isinstance(source_image, dict) else {}
    embedded_source = source_image.get("embedded_source")
    embedded_source = embedded_source if isinstance(embedded_source, dict) else {}
    expected_embedded = {
        field: expected_binding.get(field)
        for field in ("commit", "tree", "source_archive_sha256")
    }
    if (
        _IMAGE_DIGEST.fullmatch(str(source_image.get("image_digest") or "")) is None
        or embedded_source != expected_embedded
    ):
        failures.append("projection source image binding is incomplete or drifted")

    performance = root.get("performance")
    performance = performance if isinstance(performance, dict) else {}
    if performance.get("passed") is not True:
        failures.append("projection performance payload did not pass")
    environment = performance.get("environment")
    environment = environment if isinstance(environment, dict) else {}
    failures.extend(_environment_failures(environment))
    if not isinstance(performance.get("database_connection"), dict) or not isinstance(
        performance.get("database_config"),
        dict,
    ):
        failures.append("projection database identity is missing")
    if not performance.get("planner_statistics_refreshed") or not performance.get(
        "planner_statistics_refreshed_after_double"
    ):
        failures.append("projection planner statistics proof is missing")

    datasets = performance.get("datasets")
    datasets = datasets if isinstance(datasets, dict) else {}
    if set(datasets) != {"production", "synthetic_2x"}:
        failures.append("projection dataset matrix is incomplete")

    def validate_dataset(
        name: str,
        *,
        expected_source_rows: int,
    ) -> tuple[int, int]:
        row = datasets.get(name)
        row = row if isinstance(row, dict) else {}
        projection_rows = row.get("projection_rows")
        measured_seconds = row.get("measured_seconds")
        measured_nanoseconds = row.get("measured_nanoseconds")
        if (
            row.get("source_rows") != expected_source_rows
            or not isinstance(projection_rows, int)
            or isinstance(projection_rows, bool)
            or projection_rows < 1
            or not isinstance(row.get("warmup_seconds"), (int, float))
            or isinstance(row.get("warmup_seconds"), bool)
            or not math.isfinite(float(row["warmup_seconds"]))
            or float(row["warmup_seconds"]) < 0
            or not isinstance(measured_seconds, list)
            or len(measured_seconds) != 3
            or any(
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(float(value))
                or float(value) <= 0
                for value in measured_seconds
            )
            or row.get("median_seconds") != sorted(measured_seconds)[1]
            or not isinstance(measured_nanoseconds, list)
            or len(measured_nanoseconds) != 3
            or any(
                not isinstance(value, int)
                or isinstance(value, bool)
                or value <= 0
                for value in measured_nanoseconds
            )
            or row.get("median_nanoseconds") != sorted(measured_nanoseconds)[1]
            or _HEX64.fullmatch(str(row.get("projection_sha256") or "")) is None
            or not isinstance(row.get("measured_run_observations"), list)
            or len(row["measured_run_observations"]) != 3
            or any(
                not isinstance(item, dict)
                for item in row["measured_run_observations"]
            )
        ):
            failures.append(f"projection {name} measurement contract is incomplete")
        measured_hashes = row.get("measured_projection_sha256")
        measured_rows = row.get("measured_projection_rows")
        if (
            not isinstance(measured_hashes, list)
            or measured_hashes
            != [row.get("projection_sha256"), row.get("projection_sha256"), row.get("projection_sha256")]
            or not isinstance(measured_rows, list)
            or measured_rows != [projection_rows, projection_rows, projection_rows]
        ):
            failures.append(
                f"projection {name} measured hashes or rows drifted"
            )
        return (
            projection_rows if isinstance(projection_rows, int) else 0,
            row.get("median_nanoseconds")
            if isinstance(row.get("median_nanoseconds"), int)
            else 0,
        )

    production_rows, production_median = validate_dataset(
        "production",
        expected_source_rows=EXPECTED_PRODUCTION_SOURCES,
    )
    doubled_rows, doubled_median = validate_dataset(
        "synthetic_2x",
        expected_source_rows=EXPECTED_PRODUCTION_SOURCES * 2,
    )
    if production_rows < 1 or doubled_rows != production_rows * 2:
        failures.append("projection synthetic_2x row parity is not exact")

    distribution = performance.get("source_distribution")
    distribution = distribution if isinstance(distribution, dict) else {}
    if (
        distribution.get("production_source_rows") != EXPECTED_PRODUCTION_SOURCES
        or distribution.get("production_source_counts")
        != EXPECTED_PRODUCTION_SOURCE_COUNTS
        or distribution.get("expected_production_source_counts")
        != EXPECTED_PRODUCTION_SOURCE_COUNTS
        or distribution.get("synthetic_2x_source_rows")
        != EXPECTED_PRODUCTION_SOURCES * 2
        or distribution.get("independent_primary_keys") is not True
        or distribution.get(
            "source_field_project_cost_code_distribution_preserved"
        )
        is not True
        or _HEX64.fullmatch(
            str(distribution.get("production_distribution_sha256") or "")
        )
        is None
        or _HEX64.fullmatch(
            str(distribution.get("synthetic_2x_distribution_sha256") or "")
        )
        is None
    ):
        failures.append("projection source distribution proof is incomplete")

    parity = performance.get("parity")
    parity = parity if isinstance(parity, dict) else {}
    split_inventory = parity.get("existing_split_inventory")
    split_inventory = (
        split_inventory if isinstance(split_inventory, dict) else {}
    )
    if (
        parity.get("unoptimized_oracle_rows") != production_rows
        or _HEX64.fullmatch(
            str(parity.get("unoptimized_oracle_sha256") or "")
        )
        is None
        or parity.get("production_full_field_oracle_hash_match") is not True
        or parity.get("synthetic_2x_normalized_double_oracle_hash_match")
        is not True
        or parity.get("production_measured_hashes_stable") is not True
        or parity.get("synthetic_2x_measured_hashes_stable") is not True
        or not isinstance(split_inventory.get("active_rows"), int)
        or isinstance(split_inventory.get("active_rows"), bool)
        or split_inventory.get("active_rows", 0) < 1
        or not isinstance(split_inventory.get("total_rows_including_deleted"), int)
        or split_inventory.get("total_rows_including_deleted", 0)
        < split_inventory.get("active_rows", 0)
        or _HEX64.fullmatch(
            str(split_inventory.get("active_sha256") or "")
        )
        is None
        or not isinstance(
            split_inventory.get("reconciliation_to_current_rule_oracle"),
            dict,
        )
    ):
        failures.append("projection parity proof is incomplete")

    gates = performance.get("gates")
    gates = gates if isinstance(gates, dict) else {}
    if (
        gates.get("status") != "green"
        or gates.get("ratio_status") != "green"
        or gates.get("passed") is not True
        or gates.get("release_allowed") is not True
        or gates.get("target_met") is not True
        or gates.get("production_median_nanoseconds") != production_median
        or gates.get("synthetic_2x_median_nanoseconds") != doubled_median
        or gates.get("warnings") != []
    ):
        failures.append("projection performance gates are not GREEN")
    return failures


def _image_source_binding(
    requested_binding: dict[str, str],
) -> tuple[dict[str, str], list[str]]:
    embedded = {
        "commit": os.environ.get("COSTFLOW_IMAGE_SOURCE_COMMIT", ""),
        "tree": os.environ.get("COSTFLOW_IMAGE_SOURCE_TREE", ""),
        "source_archive_sha256": os.environ.get("COSTFLOW_IMAGE_SOURCE_ARCHIVE_SHA256", ""),
    }
    requested = {
        field: str(requested_binding.get(field) or "")
        for field in ("commit", "tree", "source_archive_sha256")
    }
    failures = [
        f"embedded image {field} does not match requested binding"
        for field in requested
        if embedded[field] != requested[field]
    ]
    return embedded, failures


def _effective_environment(
    cpu_path: Path,
    memory_path: Path,
    *,
    cpuset_path: Path | None = None,
    container_marker: Path | None = None,
) -> dict[str, Any]:
    marker = container_marker or linux_container_marker_path()
    quota_text, period_text = cpu_path.read_text(encoding="ascii").strip().split()[:2]
    if quota_text == "max":
        raise RuntimeError("measurement CPU cgroup is unlimited")
    quota = int(quota_text)
    period = int(period_text)
    cpu_count = quota / period
    memory_text = memory_path.read_text(encoding="ascii").strip()
    if memory_text == "max":
        raise RuntimeError("measurement memory cgroup is unlimited")
    memory_bytes = int(memory_text)
    cpuset_count = _cpuset_count(cpuset_path.read_text(encoding="ascii")) if cpuset_path else None
    visible_cpu_count = (
        len(os.sched_getaffinity(0))
        if callable(getattr(os, "sched_getaffinity", None))
        else os.cpu_count()
    )
    return {
        "in_container": marker.exists(),
        "cpu_quota": quota,
        "cpu_period": period,
        "effective_cpu_count": cpu_count,
        "cpuset_cpu_count": cpuset_count,
        "visible_cpu_count": visible_cpu_count,
        "memory_limit_bytes": memory_bytes,
    }


def _source_mount_evidence(mountinfo_path: Path, source_root: Path) -> dict[str, Any]:
    source = source_root.as_posix().rstrip("/") or "/"
    mount_points = []
    for line in mountinfo_path.read_text(encoding="utf-8").splitlines():
        fields = line.split(" - ", 1)[0].split()
        if len(fields) < 5:
            continue
        mount_point = (
            fields[4]
            .replace(r"\040", " ")
            .replace(r"\011", "\t")
            .replace(r"\012", "\n")
            .replace(r"\134", "\\")
        )
        if mount_point == source or mount_point.startswith(f"{source}/"):
            mount_points.append(mount_point)
    return {
        "source_root": source,
        "source_root_mount_points": sorted(mount_points),
        "source_bind_mount": bool(mount_points),
    }


def _cpuset_count(value: str) -> int:
    count = 0
    for part in value.strip().split(","):
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-", 1)
            count += int(end) - int(start) + 1
        else:
            count += 1
    return count


def _environment_failures(environment: dict[str, Any]) -> list[str]:
    failures = []
    if environment.get("in_container") is not True:
        failures.append("measurement did not run inside a container")
    if environment.get("effective_cpu_count") != EXPECTED_CPU_COUNT:
        failures.append("effective CPU limit is not exactly 4 cores")
    if environment.get("cpuset_cpu_count") != EXPECTED_CPU_COUNT:
        failures.append("effective CPU set is not exactly 4 cores")
    if environment.get("visible_cpu_count") != EXPECTED_CPU_COUNT:
        failures.append("container-visible CPU count is not exactly 4 cores")
    if environment.get("memory_limit_bytes") != EXPECTED_MEMORY_BYTES:
        failures.append("memory limit is not exactly 4 GiB")
    if environment.get("source_bind_mount") is True:
        failures.append("Business API source root is covered by a runtime mount")
    return failures


async def _database_identity(cur: Any) -> dict[str, Any]:
    await cur.execute(
        """select current_database() as database_name,
          current_setting('server_version') as server_version,
          current_setting('shared_buffers') as shared_buffers,
          current_setting('work_mem') as work_mem,
          current_setting('effective_cache_size') as effective_cache_size,
          current_setting('jit') as jit,
          current_setting('max_connections') as max_connections"""
    )
    return dict(await cur.fetchone() or {})


async def _count(cur: Any, sql: str) -> int:
    await cur.execute(sql)
    row = await cur.fetchone()
    return int((row or {}).get("row_count") or 0)


async def _source_distribution(cur: Any) -> tuple[list[str], str]:
    await cur.execute(
        """select source_key,coalesce(desc_project,'') as desc_project,
          coalesce(sw_project_addr,'') as sw_project_addr,
          coalesce(desc_cost_code,'') as desc_cost_code,
          coalesce(sw_cost_code,'') as sw_cost_code,count(*) as row_count
        from source_transactions where coalesce(is_deleted,0)=0
        group by source_key,coalesce(desc_project,''),coalesce(sw_project_addr,''),
          coalesce(desc_cost_code,''),coalesce(sw_cost_code,'')
        order by source_key,desc_project,sw_project_addr,desc_cost_code,sw_cost_code"""
    )
    lines = [_canonical_line(dict(row)) for row in await cur.fetchall()]
    return lines, _lines_sha256(lines)


async def _active_source_counts(cur: Any) -> dict[str, int]:
    await cur.execute(
        """select source_key,count(*) as row_count
        from source_transactions where coalesce(is_deleted,0)=0
        group by source_key order by source_key"""
    )
    return {
        str(row["source_key"]): int(row["row_count"])
        for row in await cur.fetchall()
    }


def _doubled_distribution_matches(production: list[str], doubled: list[str]) -> bool:
    expected = []
    for line in production:
        row = json.loads(line)
        row["row_count"] = int(row["row_count"]) * 2
        expected.append(_canonical_line(row))
    return doubled == expected


async def _refresh_planner_statistics(cur: Any) -> tuple[str, ...]:
    """Refresh statistics outside the timed rebuilds using a fixed allowlist."""
    for table in _PLANNER_STATISTICS_TABLES:
        await cur.execute(f"analyze {table}")
    return _PLANNER_STATISTICS_TABLES


async def _authoritative_split_lines(cur: Any) -> list[str]:
    await cur.execute(
        """select split.org_id,source.source_key,split.record_key,split.record_id,
          split.row_id,split.parent_row_id,split.level,split.sort_order,
          not exists(
            select 1 from split_rows child
            where child.org_id=split.org_id
              and child.record_key=split.record_key
              and child.parent_row_id=split.row_id
              and coalesce(child.is_deleted,0)=0
          ) as is_leaf,
          split.project_name,split.cost_code,split.recognized_project_id,
          split.recognized_project_state,split.recognized_project_name,
          split.recognized_cost_code,split.recognized_cost_code_state,
          split.recognized_cost_code_desc,split.split_amount,
          (coalesce(split.is_user_modified,0)=1) as is_user_modified,
          source.source_batch_id
        from split_rows split
        join source_transactions source
          on source.source_key in ('speed_lark','ramp','payment_lark')
         and source.record_key=split.record_key
         and coalesce(source.is_deleted,0)=0
        where split.org_id='local' and coalesce(split.is_deleted,0)=0
        order by source.source_key,split.record_key,split.sort_order,split.row_id"""
    )
    return sorted(_canonical_line(dict(row)) for row in await cur.fetchall())


async def _projection_lines(
    cur: Any,
    *,
    output_revision: int,
    duplicate_record_ids: dict[int, tuple[int, str]],
) -> list[str]:
    await cur.execute(
        """select org_id,source_key,record_key,record_id,row_id,parent_row_id,
          level,sort_order,is_leaf,project_name,cost_code,recognized_project_id,
          recognized_project_state,recognized_project_name,recognized_cost_code,
          recognized_cost_code_state,recognized_cost_code_desc,split_amount,
          is_user_modified,source_batch_id
        from business_flow_projection_leaf_rows
        where output_revision=%s
        order by source_key,record_key,sort_order,row_id""",
        (output_revision,),
    )
    return sorted(
        _canonical_line(_normalize_duplicate_projection(dict(row), duplicate_record_ids))
        for row in await cur.fetchall()
    )


def _normalize_duplicate_projection(
    row: dict[str, Any],
    duplicate_record_ids: dict[int, tuple[int, str]],
) -> dict[str, Any]:
    duplicate_record_id = int(row.get("record_id") or 0)
    original = duplicate_record_ids.get(duplicate_record_id)
    if original is None:
        return row
    original_record_id, original_record_key = original
    row["record_key"] = original_record_key
    row["record_id"] = original_record_id
    row["source_batch_id"] = str(row.get("source_batch_id") or "").removesuffix(
        _DUPLICATE_BATCH_SUFFIX
    )
    for field in ("row_id", "parent_row_id"):
        value = str(row.get(field) or "")
        if value.startswith(_DUPLICATE_PREFIX):
            value = value.removeprefix(_DUPLICATE_PREFIX)
        elif value.startswith(f"{duplicate_record_id}-"):
            value = f"{original_record_id}-{value.split('-', 1)[1]}"
        row[field] = value or None if field == "parent_row_id" else value
    return row


def _duplicate_projection_row_id(
    value: Any,
    *,
    original_record_id: int,
    duplicate_record_id: int,
) -> str:
    row_id = str(value or "")
    if row_id.startswith(f"{original_record_id}-"):
        return f"{duplicate_record_id}-{row_id.split('-', 1)[1]}"
    return f"{_DUPLICATE_PREFIX}{row_id}"


def _canonical_line(row: dict[str, Any]) -> str:
    normalized = {
        key: _amount_value(value) if key == "split_amount" else _json_value(value)
        for key, value in sorted(row.items())
    }
    return json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _amount_value(value: Any) -> str:
    try:
        normalized = Decimal(str(value or 0)).normalize()
    except InvalidOperation:
        return str(value)
    return format(normalized, "f")


def _lines_sha256(lines: Iterable[str]) -> str:
    digest = hashlib.sha256()
    for line in lines:
        digest.update(line.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _database_connection_identity(dsn_env: str, dsn: str) -> dict[str, str]:
    return {
        "dsn_env": dsn_env,
        "dsn_sha256": hashlib.sha256(dsn.encode("utf-8")).hexdigest(),
    }


async def _run_once(
    cur: Any,
    *,
    savepoint: str,
    duplicate_record_ids: dict[int, tuple[int, str]],
    collect_hash: bool,
) -> tuple[int, int, list[str], dict[str, Any]]:
    await cur.execute(f"savepoint {savepoint}")
    database_roundtrip = await measure_database_roundtrip(cur)
    tuple_counts_before = await _transaction_tuple_counts(cur)
    started = time.perf_counter_ns()
    process_cpu_started = time.process_time_ns()
    observer = _RunCheckpointObserver(started_nanoseconds=started)
    sql_observer = _RunSqlObserver(cur)
    token = bind_job_runtime_control(observer)
    try:
        result = await rebuild_flow_projection(
            sql_observer,
            {
                "job_id": f"performance-{savepoint}",
                "operation_id": f"performance-{savepoint}",
                "job_type": "rebuild_split_rows",
                "source_key": "",
                "source_batch_id": "performance-measurement",
            },
        )
    finally:
        reset_job_runtime_control(token)
    elapsed = time.perf_counter_ns() - started
    process_cpu_elapsed = time.process_time_ns() - process_cpu_started
    tuple_counts_after = await _transaction_tuple_counts(cur)
    lines = (
        await _projection_lines(
            cur,
            output_revision=result.output_revision,
            duplicate_record_ids=duplicate_record_ids,
        )
        if collect_hash
        else []
    )
    await cur.execute(f"rollback to savepoint {savepoint}")
    return (
        elapsed,
        result.leaf_rows,
        lines,
        {
            "wall_nanoseconds": elapsed,
            "process_cpu_nanoseconds": process_cpu_elapsed,
            "checkpoints": observer.checkpoints,
            "operation_id": f"performance-{savepoint}",
            "sql_statement_count": sql_observer.statement_count,
            "sql_statement_ms": sql_observer.statement_ms,
            "database_roundtrip_probe": database_roundtrip,
            "rows_read": tuple_counts_after["rows_read"] - tuple_counts_before["rows_read"],
            "rows_written": tuple_counts_after["rows_written"] - tuple_counts_before["rows_written"],
            "rows_read_semantics": "postgres_transaction_table_tuple_visits",
        },
    )


async def _measure_dataset(
    cur: Any,
    *,
    label: str,
    source_rows: int,
    duplicate_record_ids: dict[int, tuple[int, str]],
) -> tuple[DatasetResult, list[str]]:
    warmup, _warmup_rows, _lines, _warmup_observation = await _run_once(
        cur,
        savepoint=f"{label}_warmup",
        duplicate_record_ids=duplicate_record_ids,
        collect_hash=False,
    )
    durations_ns: list[int] = []
    hashes: list[str] = []
    measured_rows: list[int] = []
    measured_run_observations: list[dict[str, Any]] = []
    canonical_lines: list[str] = []
    projection_rows = 0
    for index in range(3):
        elapsed, projection_rows, lines, observation = await _run_once(
            cur,
            savepoint=f"{label}_measured_{index}",
            duplicate_record_ids=duplicate_record_ids,
            collect_hash=True,
        )
        durations_ns.append(elapsed)
        hashes.append(_lines_sha256(lines))
        measured_rows.append(projection_rows)
        measured_run_observations.append(observation)
        if not canonical_lines:
            canonical_lines = lines
    return (
        DatasetResult(
            source_rows=source_rows,
            projection_rows=projection_rows,
            warmup_seconds=warmup / 1_000_000_000,
            measured_seconds=tuple(value / 1_000_000_000 for value in durations_ns),
            median_seconds=statistics.median(durations_ns) / 1_000_000_000,
            measured_nanoseconds=(durations_ns[0], durations_ns[1], durations_ns[2]),
            median_nanoseconds=statistics.median(durations_ns),
            projection_sha256=hashes[0],
            measured_projection_sha256=(hashes[0], hashes[1], hashes[2]),
            measured_projection_rows=(measured_rows[0], measured_rows[1], measured_rows[2]),
            measured_run_observations=(
                measured_run_observations[0],
                measured_run_observations[1],
                measured_run_observations[2],
            ),
        ),
        canonical_lines,
    )


async def _oracle_projection(
    cur: Any,
) -> tuple[int, int, list[str]]:
    """Run the exact unoptimized recognition algorithm once as semantic Golden."""
    original_workers = os.environ.get("COSTFLOW_PROJECTION_WORKERS")
    original_process = budget_recognition._rf_process
    original_fuzz = budget_recognition._rf_fuzz
    os.environ["COSTFLOW_PROJECTION_WORKERS"] = "1"
    budget_recognition._rf_process = None
    budget_recognition._rf_fuzz = None
    try:
        elapsed, rows, lines, _observation = await _run_once(
            cur,
            savepoint="production_unoptimized_oracle",
            duplicate_record_ids={},
            collect_hash=True,
        )
        return elapsed, rows, lines
    finally:
        budget_recognition._rf_process = original_process
        budget_recognition._rf_fuzz = original_fuzz
        if original_workers is None:
            os.environ.pop("COSTFLOW_PROJECTION_WORKERS", None)
        else:
            os.environ["COSTFLOW_PROJECTION_WORKERS"] = original_workers


def _reconcile_lines(
    existing_lines: list[str],
    oracle_lines: list[str],
) -> dict[str, Any]:
    key_fields = ("source_key", "record_key", "row_id")
    existing = [json.loads(line) for line in existing_lines]
    oracle = [json.loads(line) for line in oracle_lines]
    existing_by_key = {tuple(row.get(field) for field in key_fields): row for row in existing}
    oracle_by_key = {tuple(row.get(field) for field in key_fields): row for row in oracle}
    mismatches: dict[str, int] = {}
    for key in existing_by_key.keys() & oracle_by_key.keys():
        left = existing_by_key[key]
        right = oracle_by_key[key]
        for field in sorted(left.keys() | right.keys()):
            if left.get(field) != right.get(field):
                mismatches[field] = mismatches.get(field, 0) + 1
    return {
        "existing_only_rows": len(existing_by_key.keys() - oracle_by_key.keys()),
        "oracle_only_rows": len(oracle_by_key.keys() - existing_by_key.keys()),
        "field_mismatch_counts": mismatches,
        "same_current_rule_semantics": existing_lines == oracle_lines,
    }


async def _duplicate_distribution(
    cur: Any,
) -> dict[int, tuple[int, str]]:
    await cur.execute(
        """select source_key,record_key from source_transactions
        where coalesce(is_deleted,0)=0 order by source_key,record_key"""
    )
    sources = [dict(row) for row in await cur.fetchall()]
    duplicate_record_ids = {
        record_id_for_key(f"{_DUPLICATE_PREFIX}{row['record_key']}"): (
            record_id_for_key(str(row["record_key"])),
            str(row["record_key"]),
        )
        for row in sources
    }
    await cur.execute(
        """insert into source_transactions(
          source_key,record_key,flow_type,request_no,status,desc_project,has_attachment,
          url,attachment_count,desc_reason,desc_details,desc_cost_code,sw_cost_code,payer,
          payee,amount,flow_split_amount,sw_split_amount,d_door_numbers,fg_door_numbers,
          desc_project_addr,sw_project_addr,split_row_type,split_basis,remark,
          source_artifact_path,source_sheet,source_row,source_record_id,imported_at,
          updated_at,raw_json,source_batch_id,org_id,revision,is_deleted,deleted_at
        )
        select source_key,%s||record_key,flow_type,request_no,status,desc_project,
          has_attachment,url,attachment_count,desc_reason,desc_details,desc_cost_code,
          sw_cost_code,payer,payee,amount,flow_split_amount,sw_split_amount,d_door_numbers,
          fg_door_numbers,desc_project_addr,sw_project_addr,split_row_type,split_basis,
          remark,source_artifact_path,source_sheet,source_row+1000000,
          %s||coalesce(source_record_id,record_key),imported_at,updated_at,
          coalesce(raw_json,'{}'::jsonb)||jsonb_build_object(
            'performance_duplicate',true,'original_record_key',record_key
          ),coalesce(source_batch_id,'')||%s,org_id,revision,0,null
        from source_transactions where coalesce(is_deleted,0)=0""",
        (_DUPLICATE_PREFIX, _DUPLICATE_PREFIX, _DUPLICATE_BATCH_SUFFIX),
    )
    await cur.execute(
        """select selected.* from split_rows selected
        where selected.org_id='local' and coalesce(selected.is_deleted,0)=0
          and (
            exists (
              select 1 from source_transactions source
              where source.org_id=selected.org_id
                and source.record_key=selected.record_key
                and source.source_key=any(%s)
                and coalesce(source.is_deleted,0)=0
            )
            or exists (
              select 1 from split_rows changed
              where changed.org_id=selected.org_id
                and changed.record_key=selected.record_key
                and coalesce(changed.is_deleted,0)=0
                and coalesce(changed.is_user_modified,0)=1
            )
          )
        order by record_key,sort_order,row_id""",
        (list(FLOW_PROJECTION_REUSED_SOURCE_KEYS),),
    )
    manual_rows = [dict(row) for row in await cur.fetchall()]
    if manual_rows:
        columns = tuple(manual_rows[0])
        sql = (
            f"insert into split_rows({','.join(columns)}) values("
            + ",".join(["%s"] * len(columns))
            + ")"
        )
        values = []
        for row in manual_rows:
            duplicate_record_key = f"{_DUPLICATE_PREFIX}{row['record_key']}"
            original_record_id = record_id_for_key(str(row["record_key"]))
            duplicate_record_id = record_id_for_key(duplicate_record_key)
            row["record_key"] = duplicate_record_key
            row["record_id"] = duplicate_record_id
            row["row_id"] = _duplicate_projection_row_id(
                row["row_id"],
                original_record_id=original_record_id,
                duplicate_record_id=duplicate_record_id,
            )
            parent = str(row.get("parent_row_id") or "")
            row["parent_row_id"] = (
                _duplicate_projection_row_id(
                    parent,
                    original_record_id=original_record_id,
                    duplicate_record_id=duplicate_record_id,
                )
                if parent
                else None
            )
            values.append(tuple(row[column] for column in columns))
        await cur.executemany(sql, values)
    return duplicate_record_ids


def _gate_payload(
    production: DatasetResult,
    doubled: DatasetResult,
    *,
    parity: bool,
) -> tuple[dict[str, Any], list[str]]:
    ratio_numerator = doubled.median_nanoseconds
    ratio_denominator = production.median_nanoseconds
    exact_ratio = Fraction(ratio_numerator, ratio_denominator)
    ratio = float(exact_ratio)
    ratio_target = Fraction(str(RATIO_TARGET))
    ratio_hard = Fraction(str(RATIO_HARD))
    failures: list[str] = []
    for index, value in enumerate(production.measured_seconds, start=1):
        if value > PRODUCTION_HARD_SECONDS:
            failures.append(
                f"production measured run {index} exceeds 30 second hard limit"
            )
    for index, value in enumerate(doubled.measured_seconds, start=1):
        if value > DOUBLE_HARD_SECONDS:
            failures.append(
                f"synthetic_2x measured run {index} exceeds 60 second hard limit"
            )
    if exact_ratio > ratio_hard:
        failures.append("synthetic_2x/production median ratio exceeds 2.5")
    if not parity:
        failures.append("projection count/full-field hash parity failed")
    target_met = (
        production.median_seconds <= PRODUCTION_TARGET_SECONDS
        and doubled.median_seconds <= DOUBLE_TARGET_SECONDS
        and exact_ratio <= ratio_target
    )
    ratio_status = (
        "green" if exact_ratio <= ratio_target else "amber" if exact_ratio <= ratio_hard else "red"
    )
    warnings: list[str] = []
    if not target_met:
        if exact_ratio > ratio_target:
            warnings.append("synthetic_2x/production median ratio is above 2.2 target")
        if production.median_seconds > PRODUCTION_TARGET_SECONDS:
            warnings.append("production median is above 15 second target")
        if doubled.median_seconds > DOUBLE_TARGET_SECONDS:
            warnings.append("synthetic_2x median is above 30 second target")
    status = "red" if failures else "green" if target_met else "amber"
    return (
        {
            "status": status,
            "passed": not failures,
            "release_allowed": not failures,
            "target_met": target_met,
            "production_target_seconds": PRODUCTION_TARGET_SECONDS,
            "production_hard_seconds": PRODUCTION_HARD_SECONDS,
            "synthetic_2x_target_seconds": DOUBLE_TARGET_SECONDS,
            "synthetic_2x_hard_seconds": DOUBLE_HARD_SECONDS,
            "ratio_target": RATIO_TARGET,
            "ratio_hard": RATIO_HARD,
            "ratio_status": ratio_status,
            "production_median_nanoseconds": ratio_denominator,
            "synthetic_2x_median_nanoseconds": ratio_numerator,
            "median_ratio": ratio,
            "median_ratio_exact": f"{ratio_numerator}/{ratio_denominator}",
            "warnings": warnings,
        },
        failures,
    )


async def _collect(args: argparse.Namespace) -> dict[str, Any]:
    prepared_input_manifest: dict[str, Any] | None = None
    if args.prepared_input_manifest is None:
        business = load_business_performance_binding(
            args.business_scenario,
            args.business_gate,
        )
    else:
        manifest_path = args.prepared_input_manifest.resolve()
        try:
            manifest_raw = manifest_path.read_bytes()
            prepared = json.loads(manifest_raw.decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("prepared projection inputs are unreadable") from exc
        prepared_input_manifest = {
            "schema": PREPARED_INPUT_SCHEMA,
            "bytes": len(manifest_raw),
            "sha256": hashlib.sha256(manifest_raw).hexdigest(),
        }
        expected_labels = {
            "business_scenario",
            "business_gate",
            "canonical_raw",
            "source_archive",
            "canonical_snapshot",
            "migration_ledger",
            "fixture_manifest",
            "runtime_manifest",
            "legacy_oracle_db.database",
            "legacy_oracle_db.shm",
            "legacy_oracle_db.wal",
        }
        canonical = prepared.get("canonical") if isinstance(prepared, Mapping) else None
        files = prepared.get("files") if isinstance(prepared, Mapping) else None
        if (
            not isinstance(prepared, Mapping)
            or set(prepared) != {"schema", "ready", "canonical", "files"}
            or prepared.get("schema") != PREPARED_INPUT_SCHEMA
            or prepared.get("ready") is not True
            or not isinstance(canonical, Mapping)
            or set(canonical) != {"binding", "business_evidence"}
            or not isinstance(files, Mapping)
            or set(files) != expected_labels
        ):
            raise RuntimeError("prepared projection input manifest is invalid")
        canonical_binding = canonical.get("binding")
        canonical_evidence = canonical.get("business_evidence")
        if not isinstance(canonical_binding, Mapping) or not isinstance(
            canonical_evidence, Mapping
        ):
            raise RuntimeError("prepared projection canonical binding is invalid")
        canonical_producers = canonical_evidence.get("producer_inputs")
        if not isinstance(canonical_producers, Mapping):
            raise RuntimeError("prepared projection producer binding is invalid")
        bundle_root = manifest_path.parent
        actual_files: dict[str, Path] = {}
        for label in sorted(expected_labels):
            descriptor = files.get(label)
            if not isinstance(descriptor, Mapping) or set(descriptor) != {
                "relative_path",
                "canonical_path",
                "bytes",
                "sha256",
            }:
                raise RuntimeError("prepared projection file descriptor is invalid")
            relative = Path(str(descriptor.get("relative_path") or ""))
            if (
                not relative.parts
                or relative.is_absolute()
                or ".." in relative.parts
                or relative.drive
            ):
                raise RuntimeError("prepared projection file path escapes its bundle")
            actual = (bundle_root / relative).resolve()
            if bundle_root != actual and bundle_root not in actual.parents:
                raise RuntimeError("prepared projection file path escapes its bundle")
            if not actual.is_file():
                raise RuntimeError("prepared projection file is missing")
            digest = hashlib.sha256(actual.read_bytes()).hexdigest()
            if (
                descriptor.get("bytes") != actual.stat().st_size
                or str(descriptor.get("sha256") or "").lower() != digest
            ):
                raise RuntimeError("prepared projection file bytes drifted")
            if label == "business_scenario":
                canonical_descriptor = canonical_evidence.get("scenario")
            elif label == "business_gate":
                canonical_descriptor = canonical_evidence.get("gate")
            else:
                canonical_descriptor = canonical_producers.get(label)
            if (
                not isinstance(canonical_descriptor, Mapping)
                or str(descriptor.get("canonical_path") or "")
                != str(canonical_descriptor.get("path") or "")
                or descriptor.get("bytes") != canonical_descriptor.get("bytes")
                or str(descriptor.get("sha256") or "").lower()
                != str(canonical_descriptor.get("sha256") or "").lower()
            ):
                raise RuntimeError("prepared projection canonical descriptor drifted")
            actual_files[label] = actual
        if (
            args.business_scenario.resolve() != actual_files["business_scenario"]
            or args.business_gate.resolve() != actual_files["business_gate"]
        ):
            raise RuntimeError("prepared projection scenario or Gate path drifted")
        try:
            scenario_payload = json.loads(
                actual_files["business_scenario"].read_text(encoding="utf-8")
            )
            gate_payload = json.loads(actual_files["business_gate"].read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("prepared projection scenario or Gate is invalid") from exc
        if not isinstance(scenario_payload, dict) or not isinstance(gate_payload, dict):
            raise RuntimeError("prepared projection scenario or Gate is invalid")
        producer_inputs = scenario_payload.get("producer_inputs")
        release_identity = scenario_payload.get("release_identity")
        gate_identity = gate_payload.get("release_identity")
        if not isinstance(producer_inputs, dict) or not isinstance(release_identity, dict):
            raise RuntimeError("prepared projection scenario binding is invalid")
        source_archive_descriptor = canonical_producers.get("source_archive")
        if (
            dict(release_identity) != dict(canonical_binding)
            or not isinstance(gate_identity, dict)
            or dict(gate_identity) != dict(canonical_binding)
            or not isinstance(source_archive_descriptor, Mapping)
            or str(canonical_binding.get("source_archive_path") or "")
            != str(source_archive_descriptor.get("path") or "")
        ):
            raise RuntimeError("prepared projection canonical identity drifted")
        with tempfile.TemporaryDirectory(prefix="costflow-projection-rebind-") as temporary:
            rebound_root = Path(temporary)
            for label in (
                "canonical_raw",
                "source_archive",
                "canonical_snapshot",
                "migration_ledger",
                "fixture_manifest",
                "runtime_manifest",
            ):
                declared = producer_inputs.get(label)
                if not isinstance(declared, dict):
                    raise RuntimeError("prepared projection producer binding is invalid")
                declared["path"] = str(actual_files[label])
            legacy = producer_inputs.get("legacy_oracle_db")
            components = legacy.get("components") if isinstance(legacy, dict) else None
            if not isinstance(components, dict) or set(components) != {"database", "shm", "wal"}:
                raise RuntimeError("prepared projection SQLite binding is invalid")
            rebound_components: dict[str, dict[str, Any]] = {}
            for component in sorted(components):
                declared = components[component]
                if not isinstance(declared, dict):
                    raise RuntimeError("prepared projection SQLite binding is invalid")
                declared["path"] = str(actual_files[f"legacy_oracle_db.{component}"])
                rebound_components[component] = {
                    "path": declared["path"],
                    "bytes": declared["bytes"],
                    "sha256": declared["sha256"],
                }
            legacy["binding_sha256"] = hashlib.sha256(
                json.dumps(
                    rebound_components,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            release_identity["source_archive_path"] = str(actual_files["source_archive"])
            gate_payload["release_identity"] = dict(release_identity)
            rebound_scenario = rebound_root / "business-scenario.json"
            rebound_gate = rebound_root / "business-gate.json"
            rebound_scenario.write_text(
                json.dumps(scenario_payload, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )
            rebound_gate.write_text(
                json.dumps(gate_payload, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )
            rebound = load_business_performance_binding(rebound_scenario, rebound_gate)
        rebound_binding = dict(rebound["binding"])
        expected_rebound_binding = {
            **dict(canonical_binding),
            "source_archive_path": str(actual_files["source_archive"]),
        }
        if rebound_binding != expected_rebound_binding:
            raise RuntimeError("prepared projection release identity drifted")
        rebound_producers = rebound["business_evidence"].get("producer_inputs")
        if not isinstance(rebound_producers, Mapping):
            raise RuntimeError("prepared projection producer validation is incomplete")
        for label in sorted(expected_labels - {"business_scenario", "business_gate"}):
            rebound_descriptor = rebound_producers.get(label)
            canonical_descriptor = canonical_producers.get(label)
            if (
                not isinstance(rebound_descriptor, Mapping)
                or not isinstance(canonical_descriptor, Mapping)
                or dict(rebound_descriptor)
                != {
                    **dict(canonical_descriptor),
                    "path": str(actual_files[label]),
                }
            ):
                raise RuntimeError("prepared projection producer content drifted")
        business = {
            "binding": dict(canonical_binding),
            "business_evidence": dict(canonical_evidence),
        }
    binding = dict(business["binding"])
    business_evidence = dict(business["business_evidence"])
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:  # pragma: no cover - production image dependency
        raise RuntimeError("psycopg is required in the Business API image") from exc

    dsn = os.environ.get(args.dsn_env, "").strip()
    if not dsn:
        raise RuntimeError(f"database DSN environment variable is missing: {args.dsn_env}")
    environment = _effective_environment(
        args.cpu_max_path,
        args.memory_max_path,
        cpuset_path=args.cpuset_effective_path,
    )
    environment.update(_source_mount_evidence(args.mountinfo_path, ROOT))
    failures = _environment_failures(environment)
    image_source_binding, image_binding_failures = _image_source_binding(binding)
    failures.extend(image_binding_failures)
    os.environ["COSTFLOW_PROJECTION_WORKERS"] = str(EXPECTED_CPU_COUNT)
    connection = await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row)
    try:
        async with connection.cursor() as cur:
            identity = await _database_identity(cur)
            if identity.get("database_name") != args.expected_database:
                failures.append("database identity does not match --expected-database")
            planner_statistics_refreshed = await _refresh_planner_statistics(cur)
            source_rows = await _count(
                cur,
                """select count(*) as row_count from source_transactions
                where coalesce(is_deleted,0)=0""",
            )
            split_rows = await _count(
                cur,
                """select count(*) as row_count from split_rows
                where org_id='local'""",
            )
            if source_rows != EXPECTED_PRODUCTION_SOURCES:
                failures.append(
                    f"active source count is {source_rows}, expected {EXPECTED_PRODUCTION_SOURCES}"
                )
            source_counts = await _active_source_counts(cur)
            if source_counts != EXPECTED_PRODUCTION_SOURCE_COUNTS:
                failures.append("active source partitions do not match the 2.2.2 release snapshot")
            production_distribution, production_distribution_sha256 = await _source_distribution(
                cur
            )
            existing_split_lines = await _authoritative_split_lines(cur)
            existing_split_sha256 = _lines_sha256(existing_split_lines)
            if not existing_split_lines or split_rows < len(existing_split_lines):
                failures.append("existing split inventory count/hash binding is incomplete")
            oracle_nanoseconds, oracle_rows, oracle_lines = await _oracle_projection(cur)
            oracle_sha256 = _lines_sha256(oracle_lines)
            os.environ["COSTFLOW_PROJECTION_WORKERS"] = str(EXPECTED_CPU_COUNT)
            production, production_lines = await _measure_dataset(
                cur,
                label="production",
                source_rows=source_rows,
                duplicate_record_ids={},
            )
            production_parity = (
                production_lines == oracle_lines
                and all(value == oracle_sha256 for value in production.measured_projection_sha256)
                and all(value == oracle_rows for value in production.measured_projection_rows)
            )
            duplicate_record_ids = await _duplicate_distribution(cur)
            doubled_sources = await _count(
                cur,
                """select count(*) as row_count from source_transactions
                where coalesce(is_deleted,0)=0""",
            )
            if doubled_sources != source_rows * 2:
                failures.append("synthetic_2x source count is not exactly double production")
            independent_primary_keys = len(duplicate_record_ids) == source_rows and all(
                duplicate_id != original_id
                for duplicate_id, (original_id, _original_key) in duplicate_record_ids.items()
            )
            if not independent_primary_keys:
                failures.append("synthetic_2x record identifiers are not collision-free")
            planner_statistics_refreshed_after_double = await _refresh_planner_statistics(cur)
            doubled_distribution, doubled_distribution_sha256 = await _source_distribution(cur)
            distribution_preserved = _doubled_distribution_matches(
                production_distribution,
                doubled_distribution,
            )
            if not distribution_preserved:
                failures.append("synthetic_2x source/project/cost-code distribution differs")
            doubled, doubled_lines = await _measure_dataset(
                cur,
                label="synthetic_2x",
                source_rows=doubled_sources,
                duplicate_record_ids=duplicate_record_ids,
            )
            doubled_oracle_lines = sorted(oracle_lines + oracle_lines)
            doubled_oracle_sha256 = _lines_sha256(doubled_oracle_lines)
            doubled_parity = (
                doubled_lines == doubled_oracle_lines
                and all(
                    value == doubled_oracle_sha256 for value in doubled.measured_projection_sha256
                )
                and all(value == oracle_rows * 2 for value in doubled.measured_projection_rows)
            )
            parity = production_parity and doubled_parity
            gates, gate_failures = _gate_payload(production, doubled, parity=parity)
            failures.extend(gate_failures)
    finally:
        await connection.rollback()
        await connection.close()
    ready = not failures
    return {
        "schema": SCHEMA,
        "evidence_type": EVIDENCE_TYPE,
        "release_version": RELEASE_VERSION,
        "binding": binding,
        "business_evidence": business_evidence,
        "prepared_input_manifest": prepared_input_manifest,
        "source_image": {
            "image_digest": args.image_digest,
            "embedded_source": image_source_binding,
        },
        "terminal_status": "passed" if ready else "failed",
        "ready": ready,
        "performance": {
            "passed": ready,
            "environment": environment,
            "database_connection": _database_connection_identity(args.dsn_env, dsn),
            "database_config": identity,
            "planner_statistics_refreshed": planner_statistics_refreshed,
            "planner_statistics_refreshed_after_double": (
                planner_statistics_refreshed_after_double
            ),
            "datasets": {
                "production": asdict(production),
                "synthetic_2x": asdict(doubled),
            },
            "source_distribution": {
                "production_source_rows": source_rows,
                "production_source_counts": source_counts,
                "expected_production_source_counts": EXPECTED_PRODUCTION_SOURCE_COUNTS,
                "synthetic_2x_source_rows": doubled_sources,
                "independent_primary_keys": independent_primary_keys,
                "source_field_project_cost_code_distribution_preserved": distribution_preserved,
                "production_distribution_sha256": production_distribution_sha256,
                "synthetic_2x_distribution_sha256": doubled_distribution_sha256,
            },
            "parity": {
                "unoptimized_oracle_rows": oracle_rows,
                "unoptimized_oracle_sha256": oracle_sha256,
                "unoptimized_oracle_seconds_diagnostic_only": oracle_nanoseconds / 1_000_000_000,
                "production_full_field_oracle_hash_match": production_parity,
                "synthetic_2x_normalized_double_oracle_hash_match": doubled_parity,
                "production_measured_hashes_stable": len(set(production.measured_projection_sha256))
                == 1,
                "synthetic_2x_measured_hashes_stable": len(set(doubled.measured_projection_sha256))
                == 1,
                "existing_split_inventory": {
                    "total_rows_including_deleted": split_rows,
                    "active_rows": len(existing_split_lines),
                    "active_sha256": existing_split_sha256,
                    "reconciliation_to_current_rule_oracle": _reconcile_lines(
                        existing_split_lines,
                        oracle_lines,
                    ),
                },
            },
            "gates": gates,
        },
        "blocking_failures": failures,
    }


async def _failure_database_readback(args: argparse.Namespace) -> dict[str, Any]:
    """Return a minimal non-secret database identity after collector failure."""

    dsn = str(os.environ.get(args.dsn_env) or "").strip()
    if not dsn:
        return {"available": False, "reason": "dsn_missing"}
    try:
        import psycopg
        from psycopg.rows import dict_row

        connection = await psycopg.AsyncConnection.connect(dsn, row_factory=dict_row)
        try:
            async with connection.cursor() as cur:
                cur.execute(
                    """select current_database() as database_name,
                    current_setting('server_version') as server_version,
                    (select count(*) from source_transactions
                     where coalesce(is_deleted,0)=0) as active_source_rows"""
                )
                row = dict(await cur.fetchone() or {})
        finally:
            await connection.rollback()
            await connection.close()
    except Exception as exc:
        return {
            "available": False,
            "error": safe_exception_evidence(
                "projection_performance_database_readback",
                exc,
            ),
        }
    return {
        "available": True,
        "database_name": str(row.get("database_name") or ""),
        "server_version": str(row.get("server_version") or ""),
        "active_source_rows": int(row.get("active_source_rows") or 0),
    }


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv[:1] == ["prepare-linux-inputs"]:
        prepare_parser = argparse.ArgumentParser(
            description="Prepare exact-H projection inputs for the Linux measurement image"
        )
        prepare_parser.add_argument("--business-scenario", type=Path, required=True)
        prepare_parser.add_argument("--business-gate", type=Path, required=True)
        prepare_parser.add_argument("--output-dir", type=Path, required=True)
        try:
            prepare_args = prepare_parser.parse_args(raw_argv[1:])
            output_dir = prepare_args.output_dir.resolve()
            if output_dir.exists():
                raise ValueError(f"--output-dir must not already exist: {output_dir}")
            if output_dir == ROOT or ROOT in output_dir.parents:
                raise ValueError("--output-dir must be outside the source checkout")
            output_dir.parent.mkdir(parents=True, exist_ok=True)
            business = load_business_performance_binding(
                prepare_args.business_scenario,
                prepare_args.business_gate,
            )
            canonical_evidence = business["business_evidence"]
            producer_files = canonical_evidence["producer_inputs"]
            expected_producers = {
                "canonical_raw",
                "source_archive",
                "canonical_snapshot",
                "migration_ledger",
                "fixture_manifest",
                "runtime_manifest",
                "legacy_oracle_db.database",
                "legacy_oracle_db.shm",
                "legacy_oracle_db.wal",
            }
            if set(producer_files) != expected_producers:
                raise ValueError("formal BUSINESS producer file set is unsupported")
            canonical_files: dict[str, Mapping[str, Any]] = {
                "business_scenario": canonical_evidence["scenario"],
                "business_gate": canonical_evidence["gate"],
                **dict(producer_files),
            }
            with tempfile.TemporaryDirectory(
                prefix="costflow-projection-inputs-",
                dir=output_dir.parent,
                ignore_cleanup_errors=True,
            ) as temporary:
                temporary_root = Path(temporary)
                files_dir = temporary_root / "files"
                files_dir.mkdir()
                prepared_files: dict[str, dict[str, Any]] = {}
                for index, label in enumerate(sorted(canonical_files), start=1):
                    descriptor = canonical_files[label]
                    source = Path(str(descriptor.get("path") or "")).resolve()
                    if not source.is_file():
                        raise ValueError(f"formal BUSINESS producer file is missing: {label}")
                    suffix = "".join(source.suffixes[-2:]) or ".bin"
                    destination = files_dir / (f"{index:02d}-{label.replace('.', '-')}{suffix}")
                    shutil.copyfile(source, destination)
                    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
                    if (
                        destination.stat().st_size != descriptor.get("bytes")
                        or digest != str(descriptor.get("sha256") or "").lower()
                    ):
                        raise ValueError(f"formal BUSINESS producer copy drifted: {label}")
                    prepared_files[label] = {
                        "relative_path": destination.relative_to(temporary_root).as_posix(),
                        "canonical_path": str(descriptor.get("path") or ""),
                        "bytes": destination.stat().st_size,
                        "sha256": digest,
                    }
                manifest = {
                    "schema": PREPARED_INPUT_SCHEMA,
                    "ready": True,
                    "canonical": {
                        "binding": dict(business["binding"]),
                        "business_evidence": dict(canonical_evidence),
                    },
                    "files": prepared_files,
                }
                manifest_path = temporary_root / "input-manifest.json"
                manifest_path.write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                temporary_root.replace(output_dir)
            final_manifest = output_dir / "input-manifest.json"
            print(
                json.dumps(
                    {
                        "ready": True,
                        "output_dir": str(output_dir),
                        "manifest": {
                            "path": str(final_manifest),
                            "bytes": final_manifest.stat().st_size,
                            "sha256": hashlib.sha256(final_manifest.read_bytes()).hexdigest(),
                        },
                    },
                    separators=(",", ":"),
                )
            )
            return 0
        except Exception as exc:
            error = safe_exception_evidence("projection_prepare_linux_inputs", exc)
            print(
                json.dumps(
                    {"ready": False, "execution_failure": error},
                    separators=(",", ":"),
                )
            )
            return 1
    args = _parser().parse_args(raw_argv)
    stage = "input"
    try:
        _validate_binding(args)
        if args.output.exists():
            raise ValueError(f"--output must not already exist: {args.output}")
        stage = "projection_performance"
        payload = asyncio.run(_collect(args))
    except Exception as exc:
        error = safe_exception_evidence("projection_performance", exc)
        failure = {
            "schema": SCHEMA,
            "evidence_type": EVIDENCE_TYPE,
            "release_version": RELEASE_VERSION,
            "terminal_status": "failed",
            "ready": False,
            "performance": {"passed": False},
            "execution_failure": {
                "stage": stage,
                "id": "projection_server",
                "exception": error,
                "database_readback": asyncio.run(_failure_database_readback(args)),
            },
            "blocking_failures": [f"projection_server:{error['stable_error_code']}"],
        }
        if not args.output.exists():
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(failure, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        print(
            json.dumps(
                {
                    "ready": False,
                    "output": str(args.output),
                    "error_code": error["stable_error_code"],
                },
                separators=(",", ":"),
            )
        )
        return 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "ready": payload["ready"],
                "output": str(args.output),
                "blocking_failure_count": len(payload["blocking_failures"]),
            },
            separators=(",", ":"),
        )
    )
    return 0 if payload["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
