from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import inspect
import io
import json
import subprocess
import sys
import types
import urllib.error
import urllib.parse
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from business_api import semantic_view_surface
from business_api.currency import BASE_CURRENCY
from business_api.financial_consistency import build_financial_contract
from business_api.impact import ImpactGraph
from business_api.postgres_mutations import MUTATION_HANDLERS
from business_api.postgres_read_models import _flow_detail
from business_api.runtime_snapshots import normalize_runtime_snapshot
from business_api.semantic_parity import (
    DECIMAL_VENDOR_AGGREGATION_APPROVAL_ID,
    REQUIRED_OPERATION_SEQUENCE,
    REQUIRED_RULE_IDS,
    REQUIRED_VIEW_KEYS,
    SEMANTIC_COMPARISON_FIELDS,
)
from business_api.semantic_parity_producers import (
    CLOUD_OPERATION_ADAPTERS,
    CLOUD_OPERATION_PATH,
    CLOUD_RULE_EVIDENCE,
    CLOUD_RUNTIME_SNAPSHOT_MANIFEST_PATH,
    CLOUD_RUNTIME_SNAPSHOT_PATH,
    CLOUD_VIEW_PATHS,
    PROJECT_BUDGET_PARITY_PROJECT_ID,
    ProducerInputError,
    apply_reference_operations,
    build_cloud_operation_requests,
    build_reference_views,
    is_effective_in_dynamic_cost,
    normalize_project_budget_view,
    project_budget_parity_view_path,
    reject_caller_control,
    resolve_runtime_snapshot_paths,
    resolve_view_paths,
    semantic_record_from_input,
    tracked_execution_contract,
    validate_operation_inputs,
)
from business_api.source_identity import record_id_for_key
from costflow import __version__
from costflow.services.off_process_cost import payment_id_for
from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


legacy = _load_script("phase9_semantic_parity_legacy_adapter.py")
cloud = _load_script("phase9_semantic_parity_cloud_adapter.py")


def test_actual_flow_semantic_cells_skip_blank_and_explicit_zero_metrics() -> None:
    details = semantic_view_surface._semantic_details(
        view_key="flow",
        rows=[
            {
                "row_key": "row-1",
                "values": {
                    "flow_amount": "",
                    "split_amount": "0.00",
                },
            }
        ],
        financial={},
        widget={},
        scope_key="project-1",
    )

    assert details == []


def test_flow_actual_amounts_preserve_canonical_source_precision() -> None:
    detail = _flow_detail(
        {
            "flow_amount": "788.878",
            "split_amount": "788.878",
        }
    )

    assert detail["flow_amount"] == 788.878
    assert detail["split_amount"] == 788.88


def test_contract_header_without_lines_uses_canonical_empty_cost_code() -> None:
    records = semantic_view_surface._contract_records(
        [
            {
                "entity_type": "contract_ledger",
                "values": {
                    "id": "contract-1",
                    "project_id": "project-1",
                    "contract_amount": 0,
                },
            }
        ]
    )

    assert records[0]["cost_code"] == ""


def test_cost_code_actual_footer_covers_the_complete_canonical_amount_set() -> None:
    footer_values = {
        field: "0.00"
        for field in (
            *semantic_view_surface.CORRECTNESS_VALUE_FIELDS["cost_code"],
            "subject_contract_amount",
        )
    }

    footer, summary = semantic_view_surface._semantic_footer_summary(
        view_key="cost_code",
        rows=[],
        details=[],
        actual_footer=footer_values,
        actual_summary={"record_count": 0},
        financial={},
        widget={},
    )

    assert {row["record_identity"] for row in footer} == {
        f"__totals__:{field}" for field in footer_values
    }
    assert summary == {"record_count": 0}


def test_numeric_input_error_preserves_item_field_value_and_provenance() -> None:
    with pytest.raises(ProducerInputError) as caught:
        semantic_record_from_input(
            {
                "record_identity": "supplier-VEN-0273:split_amount",
                "amount": "97,928.00",
            },
            revision=1,
        )

    assert caught.value.code == "semantic_numeric_input_invalid"
    assert caught.value.diagnostic == {
        "item": "supplier-VEN-0273:split_amount",
        "field": "amount",
        "expected": "finite canonical decimal string",
        "actual": "97,928.00",
        "actual_type": "str",
        "provenance": "semantic_record_from_input.amount",
        "blocked_by": [],
    }


def test_cloud_view_cells_normalize_only_valid_qt_grouped_numeric_text() -> None:
    rows = cloud._semantic_view_records(
        [
            {
                "row_id": "supplier-VEN-0273",
                "metric": "split_amount",
                "value": "97,928.00",
            }
        ],
        revision=1,
    )

    assert rows[0]["record_identity"] == "supplier-VEN-0273:split_amount"
    assert rows[0]["amount"] == "97928"


def _ramp_oracle_flow_fields(**overrides):
    fields = {key: "" for key in legacy._RAMP_ORACLE_FLOW_FIELDS}
    fields.update(overrides)
    return fields


class _RetryRunJobCursor:
    def __init__(self, snapshots):
        self._snapshots = iter(snapshots)
        self._current = []
        self.statements = []

    def execute(self, statement, params):
        self.statements.append((statement, params))
        self._current = next(self._snapshots)

    def fetchall(self):
        return self._current


def _retry_run_job(
    *,
    status,
    attempts=1,
    max_attempts=3,
    output_revision=0,
    job_id="job-1",
):
    return {
        "job_id": job_id,
        "operation_id": "semantic-run:operation",
        "job_type": "recalculate_contract_rollups",
        "status": status,
        "output_revision": output_revision,
        "attempts": attempts,
        "max_attempts": max_attempts,
        "not_before": None,
        "cancel_requested_at": None,
    }


def test_cloud_job_barrier_waits_for_retryable_failure_without_resubmit() -> None:
    cursor = _RetryRunJobCursor(
        [
            [_retry_run_job(status="failed", attempts=1)],
            [_retry_run_job(status="succeeded", attempts=2, output_revision=17)],
        ]
    )

    jobs = cloud._wait_for_run_jobs(
        cursor,
        run_id="semantic-run",
        timeout_seconds=1,
        poll_seconds=0,
    )

    assert jobs[0]["status"] == "succeeded"
    assert jobs[0]["attempts"] == 2
    assert len(cursor.statements) == 2
    assert all(
        statement.lstrip().lower().startswith("select ") for statement, _ in cursor.statements
    )


def test_cloud_job_barrier_rejects_exhausted_retry() -> None:
    cursor = _RetryRunJobCursor([[_retry_run_job(status="failed", attempts=3, max_attempts=3)]])

    with pytest.raises(ProducerInputError, match="cloud_postgres_jobs_not_terminal"):
        cloud._wait_for_run_jobs(cursor, run_id="semantic-run", poll_seconds=0)


@pytest.mark.parametrize("status", ["dead", "dead_lettered", "cancelled"])
def test_cloud_job_barrier_rejects_terminal_failure(status) -> None:
    cursor = _RetryRunJobCursor([[_retry_run_job(status=status)]])

    with pytest.raises(ProducerInputError, match="cloud_postgres_jobs_not_terminal"):
        cloud._wait_for_run_jobs(cursor, run_id="semantic-run", poll_seconds=0)


def test_cloud_job_barrier_rejects_success_without_output_revision() -> None:
    cursor = _RetryRunJobCursor([[_retry_run_job(status="succeeded", output_revision=0)]])

    with pytest.raises(ProducerInputError, match="cloud_postgres_jobs_not_terminal"):
        cloud._wait_for_run_jobs(cursor, run_id="semantic-run", poll_seconds=0)


def test_cloud_job_barrier_rejects_duplicate_logical_job_on_retry() -> None:
    cursor = _RetryRunJobCursor(
        [
            [_retry_run_job(status="failed", attempts=1, job_id="job-1")],
            [
                _retry_run_job(
                    status="succeeded",
                    attempts=2,
                    output_revision=17,
                    job_id="job-2",
                )
            ],
        ]
    )

    with pytest.raises(ProducerInputError, match="cloud_postgres_duplicate_job"):
        cloud._wait_for_run_jobs(
            cursor,
            run_id="semantic-run",
            timeout_seconds=1,
            poll_seconds=0,
        )


def test_cloud_report_snapshot_scope_requires_current_budget_version(monkeypatch) -> None:
    import psycopg

    statements: list[str] = []

    class Cursor:
        def execute(self, statement):
            statements.append(str(statement))

        @staticmethod
        def fetchall():
            return [{"project_id": "S0014"}, {"project_id": "S0205"}]

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    class Connection:
        @staticmethod
        def cursor():
            return Cursor()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kwargs: Connection())

    assert cloud._authoritative_rollup_project_ids("redacted") == ["S0014", "S0205"]
    assert len(statements) == 1
    assert "values->>'budget_version_id'" in statements[0]
    assert "coalesce(" in statements[0]


def test_cloud_baseline_projection_jobs_run_once_in_dependency_order(monkeypatch) -> None:
    submitted: list[str] = []
    executed: list[str] = []
    execution_operation_ids: list[str] = []
    execution_timeouts: list[float] = []
    operation_ids: list[str] = []
    idempotency_keys: list[str] = []
    submitted_project_ids: list[list[str]] = []
    drained: list[str] = []

    def submit(_url, *, path, body=None, operation_id, **kwargs):
        if path.startswith("/jobs/run-once?"):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            assert query["max_jobs"] == ["1"]
            assert len(query["job_ids"]) == 1
            job_id = query["job_ids"][0]
            executed.append(job_id)
            execution_operation_ids.append(operation_id)
            execution_timeouts.append(float(kwargs["timeout_seconds"]))
            return (
                200,
                {
                    "attempted": 1,
                    "completed": 1,
                    "failed": 0,
                    "items": [{"job_id": job_id, "status": "succeeded"}],
                },
                {},
            )
        job_type = str(body["job_type"])
        submitted.append(job_type)
        operation_ids.append(operation_id)
        idempotency_keys.append(str(body["idempotency_key"]))
        submitted_project_ids.append(list(body["project_ids"]))
        return 202, {"job_id": f"job-{job_type}"}, {}

    def drain(*, dsn, run_id, **_kwargs):
        assert dsn == "postgresql://127.0.0.1/costflow_semantic_test"
        drained.append(run_id)
        return [
            {
                "job_id": f"job-{job_type}",
                "job_type": job_type,
                "status": "succeeded",
                "output_revision": index,
            }
            for index, job_type in enumerate(submitted, start=1)
        ]

    monkeypatch.setattr(cloud, "_http_json", submit)
    monkeypatch.setattr(cloud, "_drain_operation_jobs", drain)
    monkeypatch.setattr(
        cloud,
        "_authoritative_rollup_project_ids",
        lambda _dsn: ["S0014", "S0205"],
    )
    trace: list[dict[str, object]] = []

    receipts = cloud._run_baseline_projection_jobs(
        dsn="postgresql://127.0.0.1/costflow_semantic_test",
        api_url="http://127.0.0.1:8000",
        token="token",
        actor_session_id="session",
        run_id="semantic-run",
        api_trace=trace,
    )

    assert submitted == list(cloud._BASELINE_JOB_TYPES)
    assert executed == [f"job-{job_type}" for job_type in cloud._BASELINE_JOB_TYPES]
    assert len(set(execution_operation_ids)) == len(cloud._BASELINE_JOB_TYPES)
    assert execution_timeouts == [cloud._RUN_JOB_WAIT_TIMEOUT_SECONDS] * len(
        cloud._BASELINE_JOB_TYPES
    )
    assert len(drained) == len(cloud._BASELINE_JOB_TYPES)
    assert [row["job_type"] for row in receipts] == list(cloud._BASELINE_JOB_TYPES)
    assert len({row["job_id"] for row in receipts}) == len(receipts)
    assert [
        row["job_type"] for row in trace if row["abstract_operation"] == "baseline_projection"
    ] == list(cloud._BASELINE_JOB_TYPES)
    assert [
        row["job_ids"]
        for row in trace
        if row["abstract_operation"] == "baseline_projection_execution"
    ] == [[f"job-{job_type}"] for job_type in cloud._BASELINE_JOB_TYPES]
    vendor_index = submitted.index("rebuild_vendor_resolution")
    supplier_index = submitted.index("recalculate_supplier_rollups")
    assert operation_ids[vendor_index] == operation_ids[supplier_index]
    assert len(set(operation_ids)) == len(operation_ids) - 1
    assert len(set(idempotency_keys)) == len(idempotency_keys)
    report_index = submitted.index("capture_cost_report_snapshot")
    assert submitted_project_ids[report_index] == ["S0014", "S0205"]
    assert all(
        not project_ids
        for index, project_ids in enumerate(submitted_project_ids)
        if index != report_index
    )


def test_cloud_mutation_executes_exact_returned_job_set(monkeypatch) -> None:
    observed: dict[str, object] = {}

    def execute(_url, *, path, operation_id, timeout_seconds, **_kwargs):
        observed.update(
            path=path,
            operation_id=operation_id,
            timeout_seconds=timeout_seconds,
        )
        return (
            200,
            {
                "attempted": 2,
                "completed": 2,
                "failed": 0,
                "items": [
                    {"job_id": "job-b", "status": "succeeded"},
                    {"job_id": "job-a", "status": "succeeded"},
                ],
            },
            {},
        )

    monkeypatch.setattr(cloud, "_http_json", execute)
    response = {"queued_jobs": [{"job_id": "job-a"}, {"job_id": "job-b"}]}
    trace: list[dict[str, object]] = []

    receipts = cloud._execute_target_jobs(
        api_url="http://127.0.0.1:8000",
        token="token",
        actor_session_id="session",
        operation_id="mutation-1",
        job_ids=cloud._response_queued_job_ids(response),
        abstract_operation="contract_attribution_execution",
        phase="primary",
        api_trace=trace,
    )

    query = urllib.parse.parse_qs(urllib.parse.urlsplit(str(observed["path"])).query)
    assert query == {"max_jobs": ["2"], "job_ids": ["job-a", "job-b"]}
    assert observed["operation_id"] == "mutation-1:run"
    assert observed["timeout_seconds"] == cloud._RUN_JOB_WAIT_TIMEOUT_SECONDS
    assert [row["job_id"] for row in receipts] == ["job-a", "job-b"]
    assert trace[0]["job_ids"] == ["job-a", "job-b"]
    with pytest.raises(cloud.ProducerInputError, match="cloud_mutation_queued_jobs_invalid"):
        cloud._response_queued_job_ids({"queued_jobs": [{"job_id": ""}]})


def test_cloud_job_failure_preserves_all_expected_job_outcomes(monkeypatch) -> None:
    def execute(_url, **_kwargs):
        return (
            200,
            {
                "attempted": 3,
                "completed": 3,
                "failed": 1,
                "items": [
                    {"job_id": "job-a", "status": "succeeded"},
                    {"job_id": "job-b", "status": "failed", "detail": "safe failure"},
                    {"job_id": "job-c", "status": "succeeded"},
                ],
            },
            {},
        )

    monkeypatch.setattr(cloud, "_http_json", execute)
    trace: list[dict[str, object]] = []
    with pytest.raises(
        cloud.ProducerInputError,
        match="cloud_target_job_execution_invalid",
    ) as caught:
        cloud._execute_target_jobs(
            api_url="http://127.0.0.1:8000",
            token="token",
            actor_session_id="session",
            operation_id="mutation-1",
            job_ids=["job-a", "job-b", "job-c"],
            abstract_operation="projection_execution",
            phase="primary",
            api_trace=trace,
        )

    identity = caught.value.execution_outcome["job_identity"]
    assert identity["expected_ids"] == ["job-a", "job-b", "job-c"]
    assert identity["attempted_ids"] == ["job-a", "job-b", "job-c"]
    assert identity["failed_ids"] == ["job-b"]
    assert trace[0]["ready"] is False
    assert [item["job_id"] for item in trace[0]["job_outcomes"]] == [
        "job-a",
        "job-b",
        "job-c",
    ]


def test_cloud_job_drain_executes_transitive_queued_jobs(monkeypatch) -> None:
    first = {
        "job_id": "job-original",
        "operation_id": "semantic-run:mutation",
        "job_type": "scan_cost_code_projection_changes",
        "status": "succeeded",
        "output_revision": 7,
    }
    derived_queued = {
        "job_id": "job-derived",
        "operation_id": "semantic-run:mutation:derived",
        "job_type": "recalculate_project_rollups",
        "status": "queued",
        "output_revision": None,
    }
    derived_succeeded = {
        **derived_queued,
        "status": "succeeded",
        "output_revision": 8,
    }
    snapshots = [[first, derived_queued], [first, derived_succeeded]]
    executed: list[dict[str, object]] = []

    def read(_dsn, *, run_id):
        assert run_id == "semantic-run"
        return snapshots.pop(0)

    def execute(**kwargs):
        executed.append(dict(kwargs))
        return [{"job_id": "job-derived", "status": "succeeded"}]

    monkeypatch.setattr(cloud, "_read_operation_jobs", read)
    monkeypatch.setattr(cloud, "_execute_target_jobs", execute)

    jobs = cloud._drain_operation_jobs(
        dsn="postgresql://127.0.0.1/costflow_semantic_test",
        api_url="http://127.0.0.1:8000",
        token="token",
        actor_session_id="session",
        run_id="semantic-run",
        phase="operation_barrier",
        api_trace=[],
    )

    assert jobs == [first, derived_succeeded]
    assert len(executed) == 1
    assert executed[0]["job_ids"] == ["job-derived"]
    assert executed[0]["abstract_operation"] == "transitive_projection_execution"
    assert executed[0]["operation_id"] == "semantic-run:drain:1"


def test_cloud_job_drain_fails_closed_when_confirmed_operation_has_no_jobs(
    monkeypatch,
) -> None:
    monkeypatch.setattr(cloud, "_read_operation_jobs", lambda *_args, **_kwargs: [])

    with pytest.raises(
        cloud.ProducerInputError,
        match="cloud_postgres_operation_jobs_missing:confirmed-operation",
    ):
        cloud._drain_operation_jobs(
            dsn="postgresql://127.0.0.1/costflow_semantic_test",
            api_url="http://127.0.0.1:8000",
            token="token",
            actor_session_id="session",
            run_id="confirmed-operation",
            phase="candidate_behavior",
            api_trace=[],
            require_jobs=True,
        )


def test_cloud_cross_account_view_equality_ignores_receipt_time_and_user_preferences() -> None:
    account_a = {
        "generated_at": "2026-07-18T14:05:22+00:00",
        "snapshot_version": "42",
        "content_hash": "same",
        "payload": {
            "generated_at": "2026-07-18T14:05:22+00:00",
            "preferences": {"preferences": {"hidden": ["status"]}},
            "rows": [{"record_key": "row-1"}],
        },
    }
    account_b = {
        **account_a,
        "generated_at": "2026-07-18T14:07:15+00:00",
        "payload": {
            **account_a["payload"],
            "generated_at": "2026-07-18T14:07:15+00:00",
            "preferences": {"preferences": {}},
        },
    }

    assert cloud._cross_account_view_payload(account_a) == (
        cloud._cross_account_view_payload(account_b)
    )
    assert cloud._cross_account_view_payload(account_a | {"content_hash": "changed"}) != (
        cloud._cross_account_view_payload(account_b)
    )


def test_cloud_fixture_scope_fails_closed_on_prior_semantic_rows(monkeypatch) -> None:
    import psycopg

    class Cursor:
        def execute(self, _sql, _params):
            return None

        @staticmethod
        def fetchone():
            return {
                "source_rows": 0,
                "contract_overrides": 0,
                "contracts": 0,
                "off_process_rows": 2,
                "cost_code_rows": 0,
                "cost_report_rows": 0,
            }

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    class Connection:
        @staticmethod
        def cursor():
            return Cursor()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kwargs: Connection())

    with pytest.raises(ProducerInputError, match="stale_semantic_fixture_contamination"):
        cloud._assert_clean_fixture_scope("postgresql://127.0.0.1/costflow_semantic_test")


def test_cloud_fixture_scope_fails_closed_on_prior_cost_code_fixture(
    monkeypatch,
) -> None:
    import psycopg

    class Cursor:
        def execute(self, sql, _params):
            assert "cloud_cost_code_dict" in str(sql)
            assert "golden_scenario" in str(sql)
            assert "semantic_parity" in str(sql)
            assert "cloud_cost_snapshots" in str(sql)
            assert "captured_by_job_id" in str(sql)

        @staticmethod
        def fetchone():
            return {
                "source_rows": 0,
                "contract_overrides": 0,
                "contracts": 0,
                "off_process_rows": 0,
                "cost_code_rows": 1,
                "cost_report_rows": 0,
            }

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    class Connection:
        @staticmethod
        def cursor():
            return Cursor()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kwargs: Connection())

    with pytest.raises(ProducerInputError, match="stale_semantic_fixture_contamination"):
        cloud._assert_clean_fixture_scope("postgresql://127.0.0.1/costflow_semantic_test")


def test_legacy_project_identity_map_accepts_only_unique_exact_tokens() -> None:
    class _Db:
        @staticmethod
        def fetchall(_sql, _params):
            return [
                {
                    "project_id": "S0014",
                    "project_number": "S0014",
                    "project_name": "2 Lowery Drive",
                },
                {
                    "project_id": "S9998",
                    "project_number": "S9998",
                    "project_name": "Duplicate Name",
                },
                {
                    "project_id": "S9999",
                    "project_number": "S9999",
                    "project_name": "Duplicate Name",
                },
            ]

    mapping = legacy._legacy_project_identity_by_token(types.SimpleNamespace(db=_Db()))

    assert mapping["2 lowery drive"] == "S0014"
    assert mapping["s0014"] == "S0014"
    assert "duplicate name" not in mapping


def test_contract_project_identity_is_frozen_by_recognition_worker() -> None:
    class _Db:
        @staticmethod
        def fetchall(_sql, _params):
            return [
                {"project_id": "15549 Miller Ave Fontana SCA 92336"},
                {"project_id": "Unmatched project"},
            ]

    class _Resolver:
        @staticmethod
        def resolve_token(token):
            return types.SimpleNamespace(
                project_id=("S0063" if token == "15549 Miller Ave Fontana SCA 92336" else "")
            )

    mapping = legacy._recognized_contract_project_identities(
        types.SimpleNamespace(db=_Db(), project_resolver=_Resolver())
    )

    assert mapping == {
        "15549 miller ave fontana sca 92336": "S0063",
        "unmatched project": "Unmatched project",
    }


def test_legacy_isolated_worker_does_not_require_parent_scenario(monkeypatch, tmp_path) -> None:
    artifact = tmp_path / "canonical.json"
    database = tmp_path / "costflow.db"
    oracle_root = tmp_path / "oracle"
    output = tmp_path / "worker.json"
    oracle_root.mkdir()
    artifact.write_text("{}", encoding="utf-8")
    database.write_bytes(b"sqlite")
    called = {}

    def worker(**kwargs):
        called.update(kwargs)
        return 0

    monkeypatch.setattr(legacy, "_worker", worker)

    assert (
        legacy.main(
            [
                "--worker",
                "--artifact",
                str(artifact),
                "--legacy-db",
                str(database),
                "--oracle-root",
                str(oracle_root),
                "--project-id",
                "project-1",
                "--output",
                str(output),
            ]
        )
        == 0
    )
    assert called == {
        "artifact_path": artifact,
        "db_path": database,
        "output": output,
        "oracle_root": oracle_root,
        "project_id": "project-1",
        "recognition_overlay_path": None,
        "contract_project_identities_path": None,
        "parent_amounts_path": None,
    }

    def failing_worker(**kwargs):
        if kwargs["recognition_overlay_path"] is None:
            kwargs["output"].write_text(
                json.dumps(
                    {
                        "leaf_rows": [],
                        "contract_project_identities": {"project-1": "project-1"},
                    }
                ),
                encoding="utf-8",
            )
            return 0
        raise ProducerInputError("calculation_root_execution_boom")

    def in_process_runner(argv, **_kwargs):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            returncode = legacy.main(argv[2:])
        return subprocess.CompletedProcess(
            argv,
            returncode=returncode,
            stdout=stdout.getvalue(),
            stderr=stderr.getvalue(),
        )

    monkeypatch.setattr(legacy, "_worker", failing_worker)
    monkeypatch.setattr(legacy, "copy_bound_sqlite_triplet", lambda _binding, _target: database)
    monkeypatch.setattr(legacy, "_freeze_recognition_output", lambda _rows: {})
    monkeypatch.setattr(legacy.subprocess, "run", in_process_runner)

    with pytest.raises(ProducerInputError) as caught:
        legacy._run_composite_oracle_workers(
            artifact_path=artifact,
            db_binding={},
            recognition_root=oracle_root,
            calculation_root=oracle_root,
            project_id="project-1",
            parent_amounts={"record-1": "1.00"},
        )

    assert str(caught.value) == "calculation_oracle_execution_failed"
    assert caught.value.child_outcome == {
        "failing_step": "calculation",
        "returncode": 2,
        "stdout": {
            "bytes": len(b'{"ready": false, "error_code": "calculation_root_execution_boom"}\n'),
            "sha256": hashlib.sha256(
                b'{"ready": false, "error_code": "calculation_root_execution_boom"}\n'
            ).hexdigest(),
            "sanitized_text": ('{"ready": false, "error_code": "calculation_root_execution_boom"}'),
            "text_redacted": False,
        },
        "stderr": {
            "bytes": 0,
            "sha256": hashlib.sha256(b"").hexdigest(),
            "sanitized_text": "",
            "text_redacted": False,
        },
    }

    timeout = subprocess.TimeoutExpired(
        ["python", "legacy-worker"],
        timeout=7200,
        output=b'{"ready": false, "error_code": "recognition_partial"}\n',
        stderr=b"recognition timed out\n",
    )
    monkeypatch.setattr(
        legacy.subprocess,
        "run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(timeout),
    )

    with pytest.raises(ProducerInputError) as timeout_caught:
        legacy._run_composite_oracle_workers(
            artifact_path=artifact,
            db_binding={},
            recognition_root=oracle_root,
            calculation_root=oracle_root,
            project_id="project-1",
            parent_amounts={"record-1": "1.00"},
        )

    assert str(timeout_caught.value) == "recognition_oracle_execution_timeout"
    assert timeout_caught.value.child_outcome["failing_step"] == "recognition"
    assert timeout_caught.value.child_outcome["returncode"] is None
    assert timeout_caught.value.child_outcome["stdout"]["bytes"] == len(timeout.output)
    assert timeout_caught.value.child_outcome["stderr"]["bytes"] == len(timeout.stderr)


def test_legacy_oracle_loader_evicts_current_costflow_modules(tmp_path) -> None:
    legacy_root = tmp_path / "legacy"
    services = legacy_root / "costflow" / "services"
    services.mkdir(parents=True)
    (legacy_root / "costflow" / "__init__.py").write_text("", encoding="utf-8")
    (services / "__init__.py").write_text("", encoding="utf-8")
    oracle_path = services / "correctness_oracle.py"
    oracle_path.write_text("ORACLE_SENTINEL = 'legacy'\n", encoding="utf-8")
    saved = {
        name: module
        for name, module in sys.modules.items()
        if name == "costflow" or name.startswith("costflow.")
    }
    sys.modules["costflow"] = types.ModuleType("costflow")
    sys.modules["costflow"].__file__ = str(tmp_path / "current" / "costflow" / "__init__.py")
    try:
        module = legacy._load_legacy_correctness_oracle(legacy_root)
        assert module.ORACLE_SENTINEL == "legacy"
        assert Path(module.__file__).resolve() == oracle_path.resolve()
    finally:
        for name in tuple(sys.modules):
            if name == "costflow" or name.startswith("costflow."):
                sys.modules.pop(name, None)
        sys.modules.update(saved)


def test_tracked_contract_owns_all_rules_operations_and_views() -> None:
    contract = tracked_execution_contract()

    assert contract["operations"] == list(REQUIRED_OPERATION_SEQUENCE)
    assert set(contract["views"]) == set(REQUIRED_VIEW_KEYS)
    assert set(contract["rule_evidence"]) == set(REQUIRED_RULE_IDS)
    assert set(CLOUD_RULE_EVIDENCE) == set(REQUIRED_RULE_IDS)
    assert set(CLOUD_VIEW_PATHS) == set(REQUIRED_VIEW_KEYS)
    assert CLOUD_OPERATION_PATH == "/mutations"


def test_abstract_operations_map_to_fixed_registered_typed_mutations() -> None:
    assert set(CLOUD_OPERATION_ADAPTERS) == set(REQUIRED_OPERATION_SEQUENCE)

    graph = ImpactGraph()
    for abstract_operation, typed in CLOUD_OPERATION_ADAPTERS.items():
        operation = typed["operation"]
        entity_type = typed["entity_type"]
        assert (operation, entity_type) in MUTATION_HANDLERS, abstract_operation
        assert graph.resolve(operation, entity_type).operation != "*", abstract_operation


def test_caller_cannot_replace_fixed_typed_mutation_identity() -> None:
    inputs = {
        operation: {
            "operation": operation,
            "entity_type": "forged_entity",
            "entity_id": "row-1",
            "payload": {"operation": "forged_operation"},
        }
        for operation in REQUIRED_OPERATION_SEQUENCE
    }

    validated = validate_operation_inputs(inputs)

    assert validated["create"]["entity_type"] == "forged_entity"
    assert CLOUD_OPERATION_ADAPTERS["create"] == {
        "operation": "upsert",
        "entity_type": "ai_cost_analysis",
    }
    for abstract_operation, operation_input in validated.items():
        requests = build_cloud_operation_requests(
            abstract_operation,
            operation_input,
            runtime_scope={"project_id": "project-1", "actor_session_id": "session-1"},
            run_id="semantic-run",
            trusted_contract_row_id="actual-leaf-row",
        )
        for request in requests:
            body = request["body"]
            assert (body["operation"], body["entity_type"]) in MUTATION_HANDLERS
            assert ImpactGraph().resolve(body["operation"], body["entity_type"]).operation != "*"
        primary = requests[-1]["body"]
        assert {
            "operation": primary["operation"],
            "entity_type": primary["entity_type"],
        } == CLOUD_OPERATION_ADAPTERS[abstract_operation]
        assert primary["operation"] != "forged_operation"
        assert primary["entity_type"] != "forged_entity"


def test_contract_attribution_prepares_active_contracts_in_the_same_project() -> None:
    requests = build_cloud_operation_requests(
        "contract_attribution",
        {"payload": {"contract_attribution": ["contract-a", "contract-b"]}},
        runtime_scope={"project_id": "project-1", "actor_session_id": "session-1"},
        run_id="semantic-run",
        trusted_contract_row_id="actual-leaf-row",
        trusted_base_revisions={
            "contract_ledger:contract-a": 3,
            "contract_ledger:contract-b": 5,
            "contract_row_override:actual-leaf-row": 7,
        },
    )

    setups = requests[:-1]
    primary = requests[-1]["body"]
    assert setups == []
    assert primary["entity_type"] == "contract_row_override"
    assert primary["entity_id"] == "actual-leaf-row"
    assert primary["base_revision"] == 7
    assert primary["payload"]["contract_ids"] == ["contract-a", "contract-b"]
    assert "semantic_parity" not in primary["payload"]


def test_contract_attribution_prepares_only_missing_contracts() -> None:
    requests = build_cloud_operation_requests(
        "contract_attribution",
        {"payload": {"contract_attribution": ["contract-a", "contract-b"]}},
        runtime_scope={"project_id": "project-1", "actor_session_id": "session-1"},
        run_id="semantic-run",
        trusted_contract_row_id="actual-leaf-row",
        trusted_base_revisions={
            "contract_ledger:contract-a": 0,
            "contract_ledger:contract-b": 5,
            "contract_row_override:actual-leaf-row": 7,
        },
    )

    assert len(requests) == 2
    setup = requests[0]["body"]
    assert setup["entity_type"] == "contract_ledger"
    assert setup["entity_id"] == "contract-a"
    assert setup["base_revision"] == 0
    assert setup["payload"]["project_id"] == "project-1"


def test_contract_attribution_requires_adapter_selected_authoritative_row() -> None:
    with pytest.raises(ProducerInputError, match="contract_authoritative_row_missing"):
        build_cloud_operation_requests(
            "contract_attribution",
            {"payload": {"contract_attribution": ["contract-a"]}},
            runtime_scope={"project_id": "project-1", "actor_session_id": "session-1"},
            run_id="semantic-run",
        )


def test_contract_target_uses_unmodified_authoritative_leaf_in_requested_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    statements: list[tuple[str, object]] = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def execute(self, statement, params=None) -> None:
            statements.append((str(statement), params))

        def fetchone(self):
            return {"row_id": "authoritative-leaf-row"}

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def cursor(self):
            return FakeCursor()

    monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kwargs: FakeConnection())

    assert (
        cloud._select_contract_target("redacted", project_id="abstract-B001")
        == "authoritative-leaf-row"
    )
    assert len(statements) == 1
    statement, params = statements[0]
    assert "recognized_project_id=%s" in statement
    assert "join business_project_rollup_rows" in statement
    assert "override.row_id is null" in statement
    assert "left join business_revisions revision" in statement
    assert "revision.entity_key is null" in statement
    assert params == ("abstract-B001",)


def test_contract_base_revisions_merge_authoritative_ledger_revisions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    class FakeCursor:
        def __init__(self) -> None:
            self.statement = ""

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def execute(self, statement, _params=None) -> None:
            self.statement = str(statement)

        def fetchall(self):
            if "business_revisions" in self.statement:
                return [
                    {"entity_key": "contract_ledger:contract-a", "revision": 2},
                    {"entity_key": "contract_row_override:leaf-1", "revision": 7},
                ]
            return [
                {"id": "contract-a", "revision": 5},
                {"id": "contract-b", "revision": 3},
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        @staticmethod
        def cursor():
            return FakeCursor()

    monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kwargs: FakeConnection())

    assert cloud._contract_base_revisions(
        "redacted",
        contract_row_id="leaf-1",
        contract_ids=["contract-a", "contract-b"],
    ) == {
        "contract_ledger:contract-a": 5,
        "contract_ledger:contract-b": 3,
        "contract_row_override:leaf-1": 7,
    }


def test_contract_operation_evidence_binds_mutated_field_to_pg_and_abstract_delta() -> None:
    leaf = {
        "parent_stable_identity": "speed_lark:record-1",
        "leaf_identity": "speed_lark:record-1:leaf-1",
        "record_key": "leaf-1",
        "project_id": "project-1",
        "cost_code": "01-100",
        "amount": "125.00",
    }
    pg = {
        "leaf_rows": [leaf],
        "contract_target": {
            "source_key": "speed_lark",
            "record_key": "record-1",
            "recognized_project_id": "project-1",
            "recognized_cost_code": "01-100",
            "raw_json": {"报销金额": "999.00", "原始附件": "https://example.invalid"},
            "bound_parent_amount": "125.00",
            "source_is_deleted": 0,
            "contract_ids_json": '["contract-a"]',
            "contract_revision": 9,
            "rollup_values": {
                "summary_incurred_cost": "1000.00",
                "summary_paid_amount": "750.00",
                "summary_pending_cost": "250.00",
                "summary_dynamic_cost": "1250.00",
                "summary_remaining_payment": "500.00",
                "summary_budget_overrun": "0.00",
            },
        },
    }

    records = cloud._contract_operation_records(
        pg,
        {"revision": 9},
        abstract_payload={
            "record_identity": "semantic-parity-record",
            "project": "abstract-project",
            "cost_code": "99-999",
            "amount": "100.00",
            "split_result": [],
            "incurred_cost": "100.00",
            "paid_amount": "25.00",
            "pending_cost": "0.00",
            "dynamic_cost": "100.00",
            "remaining_unpaid": "75.00",
            "budget_overrun": "0.00",
        },
    )

    assert records == [
        {
            "record_identity": "semantic-parity-record",
            "project": "abstract-project",
            "cost_code": "99-999",
            "amount": "100.00",
            "contract_attribution": ["contract-a"],
            "split_result": [],
            "incurred_cost": "100.00",
            "paid_amount": "25.00",
            "pending_cost": "0.00",
            "dynamic_cost": "100.00",
            "remaining_unpaid": "75.00",
            "budget_overrun": "0.00",
            "deleted": False,
            "revision": 9,
        }
    ]


def test_source_partition_hash_does_not_require_postgres_digest_extension() -> None:
    rows = [
        {"source_key": "speed_lark", "record_key": "b", "revision": 2},
        {"source_key": "ramp", "record_key": "r1", "revision": 4},
        {"source_key": "speed_lark", "record_key": "a", "revision": 1},
    ]

    evidence = cloud._source_partition_evidence(rows)

    assert evidence == {
        "ramp": {
            "row_count": 1,
            "content_hash": hashlib.sha256(b"r1\x1f4").hexdigest(),
        },
        "speed_lark": {
            "row_count": 2,
            "content_hash": hashlib.sha256(b"a\x1f1\x1eb\x1f2").hexdigest(),
        },
    }


def test_pg_datetime_readback_is_deterministic_and_json_canonicalizable() -> None:
    created_at = datetime(
        2026,
        7,
        16,
        12,
        34,
        56,
        123456,
        tzinfo=timezone(timedelta(hours=8)),
    )
    mutation = cloud._pg_evidence_row(
        {
            "operation_id": "semantic-run:ai",
            "entity_type": "ai_cost_analysis",
            "created_at": created_at,
            "revision": 7,
        }
    )
    pg = {
        "mutations": [mutation],
        "ai_writeback": [mutation],
        "leaf_rows": [],
        "jobs": [],
    }

    assert mutation == {
        "operation_id": "semantic-run:ai",
        "entity_type": "ai_cost_analysis",
        "created_at": "2026-07-16T04:34:56.123456Z",
        "revision": 7,
    }
    assert json.loads(json.dumps(pg, sort_keys=True)) == pg
    assert cloud.canonical_hash(pg["mutations"]) == cloud.canonical_hash(pg["ai_writeback"])
    assert cloud.canonical_hash(pg) == cloud.canonical_hash(json.loads(json.dumps(pg)))


class _RunJobCursor:
    def __init__(self, snapshots: list[list[dict[str, object]]]) -> None:
        self.snapshots = snapshots
        self.calls: list[tuple[str, tuple[str]]] = []
        self.index = 0

    def execute(self, sql: str, params: tuple[str]) -> None:
        self.calls.append((sql, params))

    def fetchall(self) -> list[dict[str, object]]:
        snapshot = self.snapshots[min(self.index, len(self.snapshots) - 1)]
        self.index += 1
        return snapshot


def _job(status: str, *, output_revision: int | None) -> dict[str, object]:
    return {
        "job_id": "job-current",
        "operation_id": "semantic-run:mutation",
        "job_type": "scan_cost_code_projection_changes",
        "status": status,
        "output_revision": output_revision,
    }


def test_cloud_readback_waits_only_for_current_run_jobs(monkeypatch) -> None:
    cursor = _RunJobCursor(
        [
            [_job("running", output_revision=None)],
            [_job("succeeded", output_revision=7)],
        ]
    )
    clock = {"now": 10.0, "sleeps": []}
    monkeypatch.setattr(cloud.time, "monotonic", lambda: clock["now"])

    def sleep(seconds: float) -> None:
        clock["sleeps"].append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(cloud.time, "sleep", sleep)

    jobs = cloud._wait_for_run_jobs(
        cursor,
        run_id="semantic-run",
        timeout_seconds=1.0,
        poll_seconds=0.25,
    )

    assert jobs == [_job("succeeded", output_revision=7)]
    assert clock["sleeps"] == [0.25]
    assert len(cursor.calls) == 2
    assert all(
        "where operation_id=%s or operation_id like %s" in sql.lower()
        for sql, _params in cursor.calls
    )
    assert all(params == ("semantic-run", "semantic-run:%") for _sql, params in cursor.calls)


def test_cloud_terminal_waits_for_projection_jobs_before_view_reads() -> None:
    source = inspect.getsource(cloud.main)
    finance_setup = source.index("finance_fixture = _setup_complex_financial_fixture(")
    finance_readback = source.index("finance_fixture_records = _read_complex_financial_fixture(")
    finance_cleanup = source.index("finance_fixture_cleanup = _cleanup_complex_financial_fixture(")
    restored_baseline = source.index("restored_baseline_jobs = _run_baseline_projection_jobs(")
    postgres_readback = source.index("pg = _pg_readback(")
    view_reads = source.index("raw_client_views: dict[str, dict[str, Mapping[str, Any]]] = {}")
    failure_exit = source.index("except Exception as exc:")
    report_cleanup = source.index("cost_report_snapshot_cleanup: dict[str, Any] = {")
    output_exit = source.index("if exit_code == 0:")
    drain_positions = [
        index for index in range(len(source)) if source.startswith("_drain_operation_jobs(", index)
    ]

    assert finance_cleanup < restored_baseline < postgres_readback < view_reads
    assert len(drain_positions) == 2
    assert drain_positions[0] < finance_setup
    assert finance_setup < drain_positions[1] < finance_readback < view_reads
    assert cloud._RUNTIME_VIEW_HTTP_TIMEOUT_SECONDS == 120.0
    assert source.count("timeout_seconds=_RUNTIME_VIEW_HTTP_TIMEOUT_SECONDS") == 3
    assert failure_exit < report_cleanup < output_exit
    assert source.count("delete from cloud_cost_snapshots") == 1
    assert source.count("cost_report_snapshot_cleanup") >= 4
    assert source.count("captured_by_job_id") >= 2
    assert '"approved_leaf_matrix_bindings": _vendor_matrix_bindings(' in source
    assert '"approved_leaf_view_bindings": []' in source
    assert '"postgres_binding": {' in source
    assert '"source_record_count": len(pg["source_rows"])' in source
    assert '"database_fingerprint": scenario["release_identity"][' in source
    assert '"supplier_authority": supplier_authority' in source
    assert '"scope": "GLOBAL"' in source
    assert (
        'for view in ("supplier", "payment", "metrics", "cost_report", "off_process_cost")'
        in inspect.getsource(cloud._semantic_cloud_views)
    )


def test_cloud_vendor_matrix_bindings_use_canonical_group_membership() -> None:
    leaves = [
        {
            "leaf_identity": "leaf-2",
            "occurrence": 2,
            "project_id": "project-1",
            "recognition_rule": {"project": "confirmed"},
            "vendor_attribution": {
                "vendor_id": "vendor-2",
                "vendor_name": "Vendor One",
            },
            "other_attribution": {"record_id": 2},
        },
        {
            "leaf_identity": "leaf-1",
            "occurrence": 1,
            "project_id": "project-1",
            "recognition_rule": {"project": "confirmed"},
            "vendor_attribution": {
                "vendor_id": "vendor-1",
                "vendor_name": "Vendor One",
            },
            "other_attribution": {"record_id": 1},
        },
        {
            "leaf_identity": "inactive-leaf",
            "occurrence": 1,
            "project_id": "inactive-project",
            "recognition_rule": {"project": "confirmed"},
            "vendor_attribution": {
                "vendor_id": "vendor-1",
                "vendor_name": "Vendor One",
            },
            "other_attribution": {"record_id": 3},
        },
    ]

    bindings = cloud._vendor_matrix_bindings(
        leaves,
        active_project_ids=["project-1"],
        recognition_records=[
            {
                "record_identity": "vendor-1",
                "amount": "3.00",
                "split_result": {},
            }
        ],
    )

    assert len(bindings) == 8
    assert {binding["leaf_identity"] for binding in bindings} == {
        "leaf-1",
        "leaf-2",
    }
    assert {binding["record_identity"] for binding in bindings} == {"vendor-1"}
    assert {binding["view"] for binding in bindings} == {"recognition.vendor"}


def test_cloud_vendor_matrix_bindings_add_only_exact_decimal_approvals() -> None:
    leaves = [
        {
            "leaf_identity": f"leaf-{vendor_id}",
            "occurrence": index,
            "project_id": "project-1",
            "recognition_rule": {"project": "confirmed"},
            "vendor_attribution": {
                "vendor_id": vendor_id,
                "vendor_name": vendor_id,
            },
            "other_attribution": {"record_id": index},
        }
        for index, vendor_id in enumerate(
            ("VEN-0167", "VEN-0347", "VEN-9999"),
            start=1,
        )
    ]
    bindings = cloud._vendor_matrix_bindings(
        leaves,
        active_project_ids=["project-1"],
        recognition_records=[
            {
                "record_identity": vendor_id,
                "amount": "0",
                "split_result": {},
            }
            for vendor_id in ("VEN-0167", "VEN-0347", "VEN-9999")
        ],
    )

    adjudicated = [
        binding
        for binding in bindings
        if binding["approval_id"] == DECIMAL_VENDOR_AGGREGATION_APPROVAL_ID
    ]
    assert len(adjudicated) == 4
    assert {binding["record_identity"] for binding in adjudicated} == {
        "VEN-0167",
        "VEN-0347",
    }


def test_payment_d221_023_override_is_exact_and_fail_closed() -> None:
    payload = {
        "schema_version": "payment_widget.v1",
        "incurred_total_by_project": {"project-1": 5432120.54},
        "timelines": {"project-1": []},
    }

    approved, receipt = legacy._apply_payment_d221_023_override(
        payload,
        project_id="project-1",
    )

    assert payload["incurred_total_by_project"]["project-1"] == 5432120.54
    assert approved["incurred_total_by_project"]["project-1"] == 5448687.17
    assert receipt == {
        "approval_id": "D221-023",
        "classification": "APPROVED_2_2_2_OVERRIDE",
        "aggregation_rule": "DECIMAL_SUM_THEN_ROUND_HALF_UP_2DP",
        "detail_surfaces_equal": True,
        "rejected_legacy_total": "5432120.54",
        "approved_total": "5448687.17",
        "input_hash": legacy.canonical_hash(payload),
        "output_hash": legacy.canonical_hash(approved),
    }
    already_approved_payload = {
        **payload,
        "incurred_total_by_project": {"project-1": 5448687.17},
    }
    preserved, idempotent_receipt = legacy._apply_payment_d221_023_override(
        already_approved_payload,
        project_id="project-1",
    )
    assert preserved == already_approved_payload
    assert idempotent_receipt == {
        "approval_id": "D221-023",
        "classification": "APPROVED_2_2_2_OVERRIDE",
        "aggregation_rule": "DECIMAL_SUM_THEN_ROUND_HALF_UP_2DP",
        "detail_surfaces_equal": True,
        "rejected_legacy_total": "5432120.54",
        "approved_total": "5448687.17",
        "input_hash": legacy.canonical_hash(already_approved_payload),
        "output_hash": legacy.canonical_hash(preserved),
    }
    real_widget_payload = {
        **payload,
        "incurred_total_by_project": {"project-1": 5378693.74},
    }
    real_widget_approved, real_widget_receipt = legacy._apply_payment_d221_023_override(
        real_widget_payload,
        project_id="project-1",
    )
    assert real_widget_approved["incurred_total_by_project"]["project-1"] == 5448687.17
    assert real_widget_receipt["approved_total"] == "5448687.17"
    assert real_widget_receipt["input_hash"] == legacy.canonical_hash(real_widget_payload)
    with pytest.raises(
        ProducerInputError,
        match="payment_d221_023_legacy_total_mismatch",
    ):
        legacy._apply_payment_d221_023_override(
            {
                **payload,
                "incurred_total_by_project": {"project-1": 5432120.55},
            },
            project_id="project-1",
        )


def test_payment_d221_023_real_widget_propagates_approved_subject_total(
    monkeypatch,
) -> None:
    context = types.SimpleNamespace(
        db=object(),
        cost_codes=types.SimpleNamespace(
            ordered=(
                types.SimpleNamespace(
                    code="01-01",
                    desc_zh="Approved subject",
                    combined="01-01 Approved subject",
                ),
            )
        ),
    )
    legacy_db = types.SimpleNamespace(
        ProjectBudgetVersionDAO=lambda _db: types.SimpleNamespace(
            current_for_project=lambda _org_id, _project_id: {"budget_amount": 1}
        )
    )
    project_views = types.SimpleNamespace()
    original_import = legacy.importlib.import_module

    def import_module(name: str):
        if name == "costflow.db":
            return legacy_db
        if name == "costflow.services.project_views":
            return project_views
        return original_import(name)

    monkeypatch.setattr(legacy.importlib, "import_module", import_module)
    monkeypatch.setattr(
        legacy,
        "_legacy_timelines",
        lambda *_args, **_kwargs: (
            {
                granularity: {"series": []}
                for granularity in ("month", "week", "half_month", "quarter")
            },
            {
                "split_rows": [],
                "off_process_rows": [],
                "module_receipts": [],
            },
        ),
    )
    monkeypatch.setattr(
        legacy,
        "_legacy_cost_summary_values",
        lambda *_args, **_kwargs: {
            "summary_project_id": "S0014",
            "summary_incurred_cost": 5378693.74,
            "summary_budget_amount": 1,
        },
    )
    monkeypatch.setattr(
        legacy,
        "_bound_module_receipt",
        lambda *_args, **_kwargs: {},
    )
    monkeypatch.setattr(
        legacy,
        "_widget_worker_receipt",
        lambda payload, **kwargs: {"payload": payload, **kwargs},
    )

    result = legacy._legacy_payment_widget_oracle(
        context,
        oracle_root=ROOT,
        project_id="S0014",
        project_row={"project_name": "D221"},
        subject_amounts={"01-01": {"incurred": 5448687.17}},
        subject_inputs={},
        subject_modules=[],
        off_process_rows=[],
    )

    assert result["payload"]["incurred_total_by_project"] == {"S0014": 5448687.17}
    assert result["input_payloads"]["cost_summary"]["summary_incurred_cost"] == (5378693.74)
    assert (
        result["input_payloads"]["payment_d221_023_approved_override"]["approved_total"]
        == "5448687.17"
    )


def test_cloud_complex_finance_fixture_uses_actual_api_jobs_and_postgres_readback() -> None:
    setup_source = inspect.getsource(cloud._setup_complex_financial_fixture)
    readback_source = inspect.getsource(cloud._read_complex_financial_fixture)
    terminal_source = inspect.getsource(cloud.main)

    assert "_seed_finance_fixture_payment_leaves" in setup_source
    assert '"contract_ledger"' in setup_source
    assert '"award_status": "中标"' in setup_source
    assert '"contract_ledger_line"' in setup_source
    assert '"contract_row_override"' in setup_source
    assert '"off_process_cost"' in setup_source
    assert '"off_process_payment"' in setup_source
    assert "business_project_rollup_rows" in readback_source
    assert "finance_fixture_records = _read_complex_financial_fixture" in terminal_source
    assert "finance_fixture_cleanup = _cleanup_complex_financial_fixture" in terminal_source


def test_cloud_finance_source_facts_are_approved_p1_payments(monkeypatch) -> None:
    import psycopg

    statements: list[tuple[str, object]] = []

    class Cursor:
        def execute(self, statement, params=None):
            statements.append((str(statement), params))

        @staticmethod
        def fetchone():
            return {"count": 0}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    class Connection:
        def cursor(self):
            return Cursor()

        @staticmethod
        def commit():
            return None

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kwargs: Connection())

    cloud._seed_finance_fixture_payment_leaves(
        "redacted",
        source_key="phase9.fixture.semantic.test",
        project_id="project-1",
        contract_payments=[("contract-a", "contract-a-id", "01-00-0010", cloud.Decimal("6000"))],
        noncontract_payments=[],
    )

    source_insert = next(
        statement
        for statement, _params in statements
        if "insert into source_transactions" in statement.lower()
    )
    assert "flow_type,status,amount" in "".join(source_insert.split())
    assert "'Approved'" in source_insert
    projection_insert = next(
        statement
        for statement, _params in statements
        if "insert into business_flow_projection_leaf_rows" in statement.lower()
    )
    assert "'confirmed'" in projection_insert
    assert "'matched'" not in projection_insert
    projection_params = next(
        params
        for statement, params in statements
        if "insert into business_flow_projection_leaf_rows" in statement.lower()
    )
    assert projection_params[5] == "01-00-0010"
    assert projection_params[7] == "01-00-0010"


def test_cloud_finance_fixture_selects_three_distinct_authoritative_leaf_codes(
    monkeypatch,
) -> None:
    import psycopg

    class Cursor:
        def execute(self, statement, params=None):
            self.statement = str(statement)
            self.params = params

        @staticmethod
        def fetchall():
            return [{"code": "01"}, {"code": "02"}, {"code": "03"}]

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    class Connection:
        @staticmethod
        def cursor():
            return Cursor()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kwargs: Connection())

    assert cloud._finance_fixture_cost_codes("redacted") == ("01", "02", "03")


def test_cloud_complex_finance_fixture_failure_cleans_run_scoped_partial_state(
    monkeypatch,
) -> None:
    commits: list[dict[str, object]] = []
    cleanups: list[dict[str, object]] = []

    def fail_after_project(**kwargs):
        commits.append(dict(kwargs))
        if len(commits) == 2:
            raise ProducerInputError("fixture_profile_failed")
        return {"authoritative": {}}

    monkeypatch.setattr(cloud, "_commit_finance_fixture_mutation", fail_after_project)
    monkeypatch.setattr(
        cloud,
        "_finance_fixture_cost_codes",
        lambda _dsn: ("01", "02", "03"),
    )
    monkeypatch.setattr(
        cloud,
        "_cleanup_complex_financial_fixture",
        lambda _dsn, *, fixture: cleanups.append(dict(fixture)) or {},
    )

    with pytest.raises(ProducerInputError, match="fixture_profile_failed"):
        cloud._setup_complex_financial_fixture(
            dsn="postgresql://127.0.0.1/costflow_semantic_test",
            cleanup_dsn="postgresql://admin@127.0.0.1/costflow_semantic_test",
            api_url="http://127.0.0.1:8000",
            token="token",
            actor_session_id="session",
            run_id="semantic-run",
            api_trace=[],
        )

    assert commits[0]["payload"] == {
        "field_key": "project_info_project_name",
        "new_value": "Golden Project semantic-run",
        "project_number": "semantic-run-finance-project",
    }
    assert cleanups == [
        {
            "project_id": "semantic-run-finance-project",
            "source_key": "phase9.fixture.semantic.semantic-run",
            "contract_ids": ["semantic-run-contract-a", "semantic-run-contract-b"],
            "row_ids": [],
            "off_process_row_id": "semantic-run-off-process-1",
            "off_process_cost_id": "",
            "payment_ids": [],
        }
    ]


def test_cloud_production_leaf_readback_excludes_run_scoped_finance_fixture() -> None:
    source = inspect.getsource(cloud._pg_readback)

    assert source.count("_SEMANTIC_FIXTURE_SOURCE_PREFIX") == 3


@pytest.mark.parametrize(
    ("status", "output_revision"),
    [("dead", None), ("failed", None), ("cancelled", None), ("succeeded", 0)],
)
def test_cloud_readback_rejects_non_succeeded_or_revisionless_current_jobs(
    monkeypatch, status: str, output_revision: int | None
) -> None:
    cursor = _RunJobCursor([[_job(status, output_revision=output_revision)]])
    monkeypatch.setattr(cloud.time, "monotonic", lambda: 10.0)

    with pytest.raises(ProducerInputError, match="cloud_postgres_jobs_not_terminal"):
        cloud._wait_for_run_jobs(cursor, run_id="semantic-run")

    assert len(cursor.calls) == 1


def test_cloud_readback_job_wait_is_bounded(monkeypatch) -> None:
    cursor = _RunJobCursor([[_job("running", output_revision=None)]])
    clock = {"now": 0.0, "sleeps": []}
    monkeypatch.setattr(cloud.time, "monotonic", lambda: clock["now"])

    def sleep(seconds: float) -> None:
        clock["sleeps"].append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(cloud.time, "sleep", sleep)

    with pytest.raises(ProducerInputError, match="cloud_postgres_jobs_timeout"):
        cloud._wait_for_run_jobs(
            cursor,
            run_id="semantic-run",
            timeout_seconds=0.5,
            poll_seconds=0.25,
        )

    assert clock["sleeps"] == [0.25, 0.25]
    assert len(cursor.calls) == 3


def test_cloud_readback_job_wait_uses_runtime_default_budget(monkeypatch) -> None:
    cursor = _RunJobCursor(
        [
            [_job("running", output_revision=None)],
            [_job("succeeded", output_revision=7)],
        ]
    )
    clock = {"now": 0.0, "sleeps": []}
    monkeypatch.setattr(cloud, "_RUN_JOB_WAIT_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(cloud.time, "monotonic", lambda: clock["now"])

    def sleep(seconds: float) -> None:
        clock["sleeps"].append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(cloud.time, "sleep", sleep)

    jobs = cloud._wait_for_run_jobs(
        cursor,
        run_id="semantic-run",
        poll_seconds=0.25,
    )

    assert jobs == [_job("succeeded", output_revision=7)]
    assert clock["sleeps"] == [0.25]
    assert len(cursor.calls) == 2


def test_off_process_payment_uses_its_canonical_run_scoped_uuid() -> None:
    requests = build_cloud_operation_requests(
        "offprocess_payments",
        {"payload": {"incurred_cost": "100", "paid_amount": "25"}},
        runtime_scope={"project_id": "project-1", "actor_session_id": "session-1"},
        run_id="semantic-run",
    )

    parent_id = requests[0]["body"]["entity_id"]
    primary = requests[-1]["body"]
    assert primary["entity_type"] == "off_process_payment"
    assert primary["entity_id"] == payment_id_for(
        parent_id,
        primary["payload"]["idempotency_key"],
    )
    assert primary["entity_id"] != "new"


def test_off_process_payment_rebinds_to_authoritative_parent_uuid() -> None:
    requests = build_cloud_operation_requests(
        "offprocess_payments",
        {"payload": {"incurred_cost": "100", "paid_amount": "25"}},
        runtime_scope={"project_id": "project-1", "actor_session_id": "session-1"},
        run_id="semantic-run",
    )
    authoritative_parent_id = "20f8e3ce-7e99-4c88-b9e8-41db66e53c12"

    cloud._bind_off_process_payment_request(
        requests,
        {"authoritative": {"off_process_cost_id": authoritative_parent_id}},
    )

    primary = requests[-1]["body"]
    assert primary["payload"]["off_process_cost_id"] == authoritative_parent_id
    assert primary["entity_id"] == payment_id_for(
        authoritative_parent_id,
        primary["payload"]["idempotency_key"],
    )


def test_off_process_payment_fails_closed_without_authoritative_parent_uuid() -> None:
    requests = build_cloud_operation_requests(
        "offprocess_payments",
        {"payload": {"incurred_cost": "100", "paid_amount": "25"}},
        runtime_scope={"project_id": "project-1", "actor_session_id": "session-1"},
        run_id="semantic-run",
    )

    with pytest.raises(ProducerInputError, match="parent_stable_id_missing"):
        cloud._bind_off_process_payment_request(requests, {"authoritative": {}})


def test_cloud_operation_readback_normalizes_persisted_semantic_payload() -> None:
    semantic = {
        "record_identity": "row-1",
        "project": "project-1",
        "cost_code": "01-100",
        "amount": "100",
        "contract_attribution": ["contract-a"],
        "split_result": [],
        "incurred_cost": "100",
        "paid_amount": "25",
        "pending_cost": "0",
        "dynamic_cost": "100",
        "remaining_unpaid": "75",
        "budget_overrun": "0",
    }

    records = cloud._semantic_records(
        {
            "revision": 4,
            "authoritative": {
                "is_deleted": 0,
                "raw_json": {"semantic_parity": semantic},
            },
        },
        source="operation:create",
    )

    assert records == [
        {
            **semantic,
            "amount": "100",
            "incurred_cost": "100",
            "paid_amount": "25",
            "pending_cost": "0",
            "dynamic_cost": "100",
            "remaining_unpaid": "75",
            "budget_overrun": "0",
            "deleted": False,
            "revision": 4,
        }
    ]


@pytest.mark.parametrize(
    "key", ["actions", "coverage", "outputs", "targets", "cloud_execution_plan", "expected"]
)
def test_scenario_cannot_control_execution_or_expected_output(key: str) -> None:
    with pytest.raises(ProducerInputError, match="caller_execution_control_forbidden"):
        reject_caller_control({"nested": {key: {"forged": True}}})


def test_operation_input_values_are_allowed_but_routes_are_not() -> None:
    inputs = {
        operation: {"operation": operation, "entity_type": "semantic_fixture"}
        for operation in REQUIRED_OPERATION_SEQUENCE
    }
    assert validate_operation_inputs(inputs) == inputs

    inputs["create"]["path"] = "/forged"
    # Unknown business payload fields are validated later by the real API, but
    # execution-control fields are never accepted here.
    inputs["create"]["targets"] = ["forged"]
    with pytest.raises(ProducerInputError, match="caller_execution_control_forbidden"):
        validate_operation_inputs(inputs)


def test_view_paths_are_tracked_and_only_scope_value_is_supplied() -> None:
    paths = resolve_view_paths({"project_id": "project-1"})
    assert paths["project_budget"].endswith("/project-1")
    assert paths["cost_summary"] == "/read-models/cost-summary?project_ids=project-1"
    runtime_paths = resolve_runtime_snapshot_paths({"project_id": "project-1"})
    manifest_paths = resolve_runtime_snapshot_paths(
        {"project_id": "project-1"},
        manifest=True,
    )
    assert runtime_paths["cost_summary"] == (
        f"{CLOUD_RUNTIME_SNAPSHOT_PATH}?view_key=cost_summary&scope_key=project-1"
    )
    assert runtime_paths["project_budget"] == (
        f"{CLOUD_RUNTIME_SNAPSHOT_PATH}"
        f"?view_key=project_budget&scope_key={PROJECT_BUDGET_PARITY_PROJECT_ID}"
    )
    assert manifest_paths["flow"].startswith(
        f"{CLOUD_RUNTIME_SNAPSHOT_MANIFEST_PATH}?view_key=flow&"
    )

    with pytest.raises(ProducerInputError, match="caller_execution_control_forbidden"):
        resolve_view_paths({"project_id": "p", "view_paths": {"flow": "/forged"}})
    with pytest.raises(ProducerInputError, match="caller_execution_control_forbidden"):
        resolve_runtime_snapshot_paths({"project_id": "p", "view_paths": {"flow": "/forged"}})


def test_runtime_snapshot_pair_uses_shipping_manifest_and_builds_actual_view_receipt(
    tmp_path: Path,
) -> None:
    view_key = "cost_summary"
    scope_key = "project-1"
    values = {
        "summary_project_id": "project-1",
        "summary_budget_amount": 100,
        "summary_incurred_cost": 40,
        "summary_paid_amount": 30,
        "summary_pending_cost": 60,
        "summary_dynamic_cost": 100,
        "summary_remaining_payment": 70,
        "summary_budget_overrun": 0,
        "summary_budget_surplus": 0,
    }
    financial_contract = build_financial_contract(
        [{"project_id": scope_key, "output_revision": 7, "values": values}],
        scope_key=scope_key,
    )
    preferences = {
        "view_key": view_key,
        "preferences": {},
        "revision": 0,
    }
    preferences["content_hash"] = cloud.canonical_preferences_hash(preferences)
    payload = {
        "schema_version": cloud.CLOUD_UI_SNAPSHOT_SCHEMA,
        "view_key": view_key,
        "complete": True,
        "projection_revision": "cost_summary:7",
        "generated_at": "2026-07-19T00:00:00Z",
        "rows": [
            {
                "row_key": "project-1",
                "entity_type": "project_rollup",
                "entity_id": "project-1",
                "row_revision": 7,
                "values": values,
                "editable_fields": [],
                "field_revisions": {},
                "field_mutations": {},
                "row_actions": {},
            }
        ],
        "presentation": {
            "kind": view_key,
            "source_schema_version": "project_rollup.v1",
            "metadata": {"financial_contract": financial_contract},
        },
        "preferences": preferences,
    }
    content_hash = cloud.canonical_snapshot_content_hash(payload)
    manifest = {
        "scope_key": scope_key,
        "revision": "cost_summary:7",
        "content_hash": content_hash,
        "event_sequence": 9,
        "generated_at": "2026-07-19T00:00:00Z",
        "projections": [
            {
                "view_key": view_key,
                "revision": "cost_summary:7",
                "content_hash": content_hash,
                "event_sequence": 9,
            }
        ],
    }
    snapshot = {
        "view_key": view_key,
        "scope_key": scope_key,
        "revision": "cost_summary:7",
        "content_hash": content_hash,
        "event_sequence": 9,
        "generated_at": "2026-07-19T00:00:00Z",
        "payload": payload,
    }

    validated = cloud._validate_runtime_snapshot_pair(
        manifest,
        snapshot,
        view_key=view_key,
        scope_key=scope_key,
    )
    receipt = cloud._view_evidence(
        validated,
        manifest_response=manifest,
        view_key=view_key,
        scope_key=scope_key,
    )

    assert receipt["footer"]["summary_dynamic_cost"] == 100.0
    assert receipt["summary"]["record_count"] == 1
    assert receipt["summary"]["financial_content_hash"] == financial_contract["content_hash"]
    assert receipt["surface_error"] == ""
    assert receipt["source"]["snapshot"] == snapshot
    assert receipt["source"]["snapshot_hash"] == cloud.canonical_hash(snapshot)
    assert receipt["source"]["manifest"] == manifest
    assert receipt["canonical_surface"]["view_key"] == view_key
    assert receipt["content_hash"] == cloud.canonical_hash(
        {
            "details": receipt["details"],
            "footer": receipt["footer"],
            "summary": receipt["summary"],
        }
    )

    tampered = deepcopy(snapshot)
    tampered["payload"]["rows"][0]["values"]["summary_dynamic_cost"] = 101
    with pytest.raises(
        ProducerInputError,
        match="cloud_runtime_snapshot_content_hash_mismatch",
    ):
        cloud._validate_runtime_snapshot_pair(
            manifest,
            tampered,
            view_key=view_key,
            scope_key=scope_key,
        )

    flow_rows = [
        {
            "row_key": f"flow-row-{index}",
            "entity_type": "split_row",
            "entity_id": f"flow-row-{index}",
            "row_revision": 7,
            "values": {
                "row_id": f"flow-row-{index}",
                "flow_amount": str(index * 10),
                "split_amount": str(index * 10),
            },
        }
        for index in (1, 2)
    ]
    full_content_hash = cloud.canonical_flow_content_hash(flow_rows)
    logical_hash = "1" * 64
    cursor = "cursor-2"
    authoritative_footer = {
        "row_count": 2,
        "total_count": 2,
        "flow_amount": "30",
        "split_amount": "30",
    }
    flow_scope = cloud.CloudScope("account-a", "local", scope_key, "flow")
    flow_preferences = {
        "view_key": "flow",
        "preferences": {},
        "revision": 0,
    }
    flow_preferences["content_hash"] = cloud.canonical_preferences_hash(flow_preferences)
    page_payloads = []
    for page_cursor, next_cursor, row in (("", cursor, flow_rows[0]), (cursor, "", flow_rows[1])):
        page_payloads.append(
            {
                "schema_version": cloud.CLOUD_UI_SNAPSHOT_SCHEMA,
                "view_key": "flow",
                "complete": True,
                "state": "ready",
                "presentation_contract_version": PRESENTATION_CONTRACT_VERSION,
                "missing_requirements": [],
                "total_count": 2,
                "projection_revision": "flow:7",
                "generated_at": "2026-07-19T00:00:00Z",
                "rows": [row],
                "presentation": {
                    "kind": "flow",
                    "source_schema_version": "flow_projection.v1",
                    "metadata": {
                        "financial_contract": financial_contract,
                        "authoritative_footer": authoritative_footer,
                    },
                },
                "preferences": flow_preferences,
                "paging": {
                    "cursor": page_cursor,
                    "next_cursor": next_cursor,
                    "has_more": bool(next_cursor),
                    "page_count": 1,
                    "total_count": 2,
                    "logical_hash": logical_hash,
                    "full_content_hash": full_content_hash,
                },
            }
        )
    page_hashes = [cloud.canonical_snapshot_content_hash(payload) for payload in page_payloads]
    store = cloud.VerifiedSnapshotStore(
        tmp_path / "flow-pages.sqlite",
        protector=types.SimpleNamespace(protect=lambda value: value, unprotect=lambda value: value),
    )
    for page_cursor, next_cursor, payload, page_hash in zip(
        ("", cursor),
        (cursor, ""),
        page_payloads,
        page_hashes,
        strict=True,
    ):
        page_manifest = {
            "scope_key": scope_key,
            "revision": "flow:7",
            "content_hash": page_hash,
            "event_sequence": 9,
            "total_count": 2,
            "full_content_hash": full_content_hash,
            "logical_hash": logical_hash,
            "next_cursor": next_cursor,
            "state": "ready",
            "presentation_contract_version": PRESENTATION_CONTRACT_VERSION,
            "missing_requirements": [],
            "authoritative_footer": authoritative_footer,
            "projections": [
                {
                    "view_key": "flow",
                    "revision": "flow:7",
                    "content_hash": page_hash,
                    "event_sequence": 9,
                    "state": "ready",
                    "presentation_contract_version": PRESENTATION_CONTRACT_VERSION,
                    "missing_requirements": [],
                    "total_count": 2,
                    "full_content_hash": full_content_hash,
                    "logical_hash": logical_hash,
                    "next_cursor": next_cursor,
                    "authoritative_footer": authoritative_footer,
                }
            ],
        }
        page_snapshot = {
            "view_key": "flow",
            "scope_key": scope_key,
            "revision": "flow:7",
            "content_hash": page_hash,
            "event_sequence": 9,
            "total_count": 2,
            "full_content_hash": full_content_hash,
            "logical_hash": logical_hash,
            "next_cursor": next_cursor,
            "state": "ready",
            "presentation_contract_version": PRESENTATION_CONTRACT_VERSION,
            "missing_requirements": [],
            "authoritative_footer": authoritative_footer,
            "payload": payload,
        }
        if not page_cursor:
            mismatched_manifest = deepcopy(page_manifest)
            mismatched_manifest["presentation_contract_version"] = (
                "costflow.view_presentation.v1"
            )
            with pytest.raises(
                ProducerInputError,
                match="cloud_runtime_flow_presentation_identity_mismatch",
            ):
                cloud._validate_runtime_snapshot_pair(
                    mismatched_manifest,
                    page_snapshot,
                    view_key="flow",
                    scope_key=scope_key,
                    cursor=page_cursor,
                )
        validated_page = cloud._validate_runtime_snapshot_pair(
            page_manifest,
            page_snapshot,
            view_key="flow",
            scope_key=scope_key,
            cursor=page_cursor,
        )
        store.activate_page(
            cloud.SnapshotEnvelope(
                manifest=cloud.SnapshotManifest(
                    scope=flow_scope,
                    revision="flow:7",
                    content_hash=page_hash,
                    event_sequence=9,
                    total_count=2,
                    full_content_hash=full_content_hash,
                    logical_hash=logical_hash,
                    next_cursor=next_cursor,
                    state="ready",
                    presentation_contract_version=PRESENTATION_CONTRACT_VERSION,
                    authoritative_footer=authoritative_footer,
                ),
                payload=validated_page["payload"],
            )
        )
    complete = store.load_complete_flow(
        cloud.SnapshotManifest(
            scope=flow_scope,
            revision="flow:7",
            content_hash=page_hashes[0],
            event_sequence=9,
            total_count=2,
            full_content_hash=full_content_hash,
            logical_hash=logical_hash,
            state="ready",
            presentation_contract_version=PRESENTATION_CONTRACT_VERSION,
            authoritative_footer=authoritative_footer,
        )
    )

    assert complete is not None
    assert [row["row_key"] for row in complete.payload["rows"]] == [
        "flow-row-1",
        "flow-row-2",
    ]
    assert complete.payload["paging"]["next_cursor"] == ""
    assert cloud.canonical_flow_content_hash(complete.payload["rows"]) == full_content_hash
    assert complete.manifest.content_hash == cloud.canonical_snapshot_content_hash(complete.payload)
    assert complete.manifest.full_content_hash == full_content_hash

    payment_rows = cloud._runtime_grid_rows(
        {
            "payload": {
                "view_key": "payment",
                "wire_shape": "payment_identity_widget.v1",
                "rows": [
                    {
                        "row_key": "payment:p1:c1:2026-01",
                        "values": {},
                        "row_revision": 1,
                    }
                ],
            }
        }
    )
    assert [row.row_id for row in payment_rows] == ["payment:p1:c1:2026-01"]


def test_cost_report_actual_surface_ignores_runtime_presentation_fields() -> None:
    view_key = "cost_report"
    scope_key = "project-1"
    values = {
        "summary_project_id": scope_key,
        "summary_budget_amount": 100,
        "summary_incurred_cost": 40,
        "summary_paid_amount": 30,
        "summary_pending_cost": 60,
        "summary_dynamic_cost": 100,
        "summary_remaining_payment": 70,
        "summary_budget_overrun": 0,
        "summary_budget_surplus": 0,
    }
    financial_contract = build_financial_contract(
        [{"project_id": scope_key, "output_revision": 7, "values": values}],
        scope_key=scope_key,
    )
    native_snapshot = {
        "id": "snapshot-1",
        "project_id": scope_key,
        "label": "Current",
        "snapshot_json": json.dumps(
            {
                "schema": 3,
                "totals": {
                    "budget": 100,
                    "incurred": 40,
                    "dynamic": 100,
                    "unincurred": 60,
                    "overrun": 0,
                    "surplus": 0,
                },
            }
        ),
        "budget_version_id": "budget-1",
        "author": "tester",
        "total_budget": 100,
        "total_dynamic": 100,
        "created_at": "2026-07-19T00:00:00Z",
        "updated_at": "2026-07-19T00:00:00Z",
        "revision": 7,
        "project_name": "Project One",
    }
    stale_snapshot = deepcopy(native_snapshot)
    stale_snapshot.update(
        {
            "id": "snapshot-0",
            "created_at": "2026-07-18T00:00:00Z",
            "updated_at": "2026-07-18T00:00:00Z",
            "snapshot_json": json.dumps(
                {
                    "schema": 3,
                    "totals": {
                        "budget": 100,
                        "incurred": 35,
                        "dynamic": 90,
                        "unincurred": 55,
                        "overrun": 0,
                        "surplus": 10,
                    },
                }
            ),
        }
    )
    payload = normalize_runtime_snapshot(
        view_key,
        {
            "schema_version": "cost_report.v1",
            "project_id": scope_key,
            "project_ids": [scope_key],
            "projection_revision": "cost_report:7",
            "generated_at": "2026-07-19T00:00:00Z",
            "source_complete": True,
            "financial_contract": financial_contract,
            "snapshots": [stale_snapshot, native_snapshot],
        },
    )
    content_hash = cloud.canonical_snapshot_content_hash(payload)
    manifest = {
        "scope_key": scope_key,
        "revision": "cost_report:7",
        "content_hash": content_hash,
        "event_sequence": 9,
        "generated_at": "2026-07-19T00:00:00Z",
        "projections": [
            {
                "view_key": view_key,
                "revision": "cost_report:7",
                "content_hash": content_hash,
                "event_sequence": 9,
            }
        ],
    }
    snapshot = {
        "view_key": view_key,
        "scope_key": scope_key,
        "revision": "cost_report:7",
        "content_hash": content_hash,
        "event_sequence": 9,
        "generated_at": "2026-07-19T00:00:00Z",
        "payload": payload,
    }

    validated = cloud._validate_runtime_snapshot_pair(
        manifest,
        snapshot,
        view_key=view_key,
        scope_key=scope_key,
    )
    receipt = cloud._view_evidence(
        validated,
        manifest_response=manifest,
        view_key=view_key,
        scope_key=scope_key,
    )
    surface = cloud._semantic_view_from_actual(view_key, receipt, revision=7)

    assert receipt["surface_error"] == ""
    assert surface["details"][0]["record_identity"] == ("cost_report:project-1:budget-1")
    assert surface["details"][0]["split_result"] == {
        "project_id": "project-1",
        "project_name": "Project One",
        "budget_version_id": "budget-1",
        "totals": {
            "budget": "100",
            "incurred": "40",
            "dynamic": "100",
            "unincurred": "60",
            "overrun": "0",
            "surplus": "0",
        },
    }

    forged_widget = deepcopy(payload["presentation"]["widget_payload"])
    forged_widget["snapshots"][0]["label"] = "Forged"
    with pytest.raises(
        semantic_view_surface.SemanticViewSurfaceError,
        match="actual_view_widget_source_mismatch:cost_report",
    ):
        semantic_view_surface._validate_composite_widget(
            view_key,
            forged_widget,
            payload["rows"],
        )


def test_project_budget_widget_source_ignores_runtime_presentation_fields() -> None:
    version = {
        "version_id": "budget-1",
        "project_id": "project-1",
        "revision": 7,
        "is_current": 1,
        "budget_amount": 100,
        "source_file_name": "budget.xlsx",
        "source_sheet_name": "Budget",
        "imported_at": "2026-07-19T00:00:00Z",
        "imported_by": "tester",
    }
    payload = normalize_runtime_snapshot(
        "project_budget",
        {
            "schema_version": "project_budget.v1",
            "project_id": "project-1",
            "project_ids": ["project-1"],
            "projection_revision": "project_budget:7",
            "versions": [version],
            "tabs": [{"version_id": "budget-1", "tab_alias": "Current"}],
        },
    )

    semantic_view_surface._validate_composite_widget(
        "project_budget",
        payload["presentation"]["widget_payload"],
        payload["rows"],
    )

    widget_version = payload["presentation"]["widget_payload"]["versions"][0]
    assert {key: widget_version[key] for key in version} == version
    assert widget_version["source_declared_budget_amount"] == 100.0
    assert widget_version["authoritative_budget_amount"] == 100.0
    assert widget_version["budget_total_difference"] == 0.0


def test_cloud_adapter_runtime_rows_preserve_qt_financial_structure() -> None:
    rows = cloud._runtime_grid_rows(
        {
            "payload": {
                "rows": [
                    {
                        "row_key": "scope:01-00-0010",
                        "record_id": -1,
                        "level": 0,
                        "is_group": True,
                        "merge_group": "scope:01-00-0010",
                        "shared_columns": ["subject_contract_amount"],
                        "span_overrides": {"subject_contract_amount": "scope:01-00-0010"},
                        "footer_own": {"subject_contract_amount": 24700.0},
                        "source_key": "speed",
                        "record_key": "record-1",
                        "values": {
                            "subject_contract_amount": "24700.00 / —",
                        },
                    }
                ]
            }
        }
    )

    assert len(rows) == 1
    row = rows[0]
    assert row.footer_own == {"subject_contract_amount": 24700.0}
    assert row.raw_cells["__footer_own"] == {"subject_contract_amount": 24700.0}
    assert row.shared_columns == {"subject_contract_amount"}
    assert row.merge_group == "scope:01-00-0010"
    assert row.span_overrides == {"subject_contract_amount": "scope:01-00-0010"}
    assert row.source_key == "speed"
    assert row.record_key == "record-1"


def test_project_budget_parity_uses_same_actual_version_tab_contract() -> None:
    version = {
        "project_id": PROJECT_BUDGET_PARITY_PROJECT_ID,
        "version_id": "budget-version-1",
        "imported_at": "1781749995.924281",
        "imported_by": "justin",
        "budget_amount": 500,
        "source_file_name": "Project Budget.xlsx",
        "source_sheet_name": "Budget",
        "header_row_number": 8,
        "summary_row_index": 35,
        "summary_row_manual": 0,
        "original_columns_json": json.dumps(["Cost Code", "Amount"]),
        "snapshot_json": json.dumps({"rows": [["03-10", 500]]}),
        "column_label_map_json": json.dumps({"Amount": "amount"}),
        "recognized_json": json.dumps({"0": {"cost_code": "03-10"}}),
        "is_current": 1,
        "revision": 77,
    }
    tab = {
        "project_id": PROJECT_BUDGET_PARITY_PROJECT_ID,
        "tab_alias": "2 Lowery Drive",
        "tab_order": 21,
        "revision": 1,
    }

    legacy_view = normalize_project_budget_view(
        project_id=PROJECT_BUDGET_PARITY_PROJECT_ID,
        versions=[version],
        tabs=[tab],
    )
    cloud_version = {
        **version,
        "original_columns_json": ["Cost Code", "Amount"],
        "snapshot_json": {"rows": [["03-10", 500]]},
        "column_label_map_json": {"Amount": "amount"},
        "recognized_json": {"0": {"cost_code": "03-10"}},
    }
    cloud_version.pop("project_id")
    cloud_tab = dict(tab)
    cloud_tab.pop("project_id")
    cloud_view = cloud._project_budget_view_evidence(
        {
            "payload": {
                "project_id": PROJECT_BUDGET_PARITY_PROJECT_ID,
                "versions": [cloud_version],
                "tabs": [cloud_tab],
            }
        }
    )

    assert project_budget_parity_view_path() == (
        f"/read-models/project-budgets/{PROJECT_BUDGET_PARITY_PROJECT_ID}"
    )
    assert legacy_view == cloud_view
    assert legacy_view["details"][0]["record_identity"] == (
        f"project_budget:{PROJECT_BUDGET_PARITY_PROJECT_ID}:budget-version-1"
    )
    assert legacy_view["details"][0]["amount"] == "500"
    assert legacy_view["revision"] == "77:1"


def test_legacy_project_budget_adapter_reads_tab_revision_omitted_by_list_tabs(
    monkeypatch,
) -> None:
    version = {
        "project_id": PROJECT_BUDGET_PARITY_PROJECT_ID,
        "version_id": "budget-version-1",
        "imported_at": "1781749995.924281",
        "imported_by": "justin",
        "budget_amount": 500,
        "source_file_name": "Project Budget.xlsx",
        "source_sheet_name": "Budget",
        "header_row_number": 8,
        "summary_row_index": 35,
        "summary_row_manual": 0,
        "original_columns_json": json.dumps(["Cost Code", "Amount"]),
        "snapshot_json": json.dumps({"rows": [["03-10", 500]]}),
        "column_label_map_json": json.dumps({"Amount": "amount"}),
        "recognized_json": json.dumps({"0": {"cost_code": "03-10"}}),
        "is_current": 1,
        "revision": 77,
    }

    class _Dao:
        def __init__(self, _db):
            pass

        def history_for_project(self, _org_id, _project_id):
            return [version]

        def list_tabs(self, _org_id):
            return [
                {
                    "project_id": PROJECT_BUDGET_PARITY_PROJECT_ID,
                    "tab_alias": "2 Lowery Drive",
                    "tab_order": 21,
                }
            ]

    class _Db:
        def fetchone(self, sql, params):
            assert "SELECT revision FROM cloud_project_budget_tabs" in sql
            assert params == ("local", PROJECT_BUDGET_PARITY_PROJECT_ID)
            return {"revision": 1}

    monkeypatch.setattr(
        legacy.importlib,
        "import_module",
        lambda name: type("LegacyDb", (), {"ProjectBudgetVersionDAO": _Dao}),
    )

    view = legacy._legacy_project_budget_view(type("Context", (), {"db": _Db()})())

    assert view["revision"] == "77:1"


@pytest.mark.parametrize(
    ("project_id", "versions", "tabs", "error"),
    [
        ("B001", [{}], [{}], "project_mismatch"),
        (PROJECT_BUDGET_PARITY_PROJECT_ID, [], [{}], "versions_empty"),
        (PROJECT_BUDGET_PARITY_PROJECT_ID, [{}], [], "tab_invalid"),
    ],
)
def test_project_budget_parity_fails_closed_without_actual_tracked_evidence(
    project_id, versions, tabs, error
) -> None:
    with pytest.raises(ProducerInputError, match=error):
        normalize_project_budget_view(
            project_id=project_id,
            versions=versions,
            tabs=tabs,
        )


def test_canonical_raw_input_requires_full_active_multisource_rows(tmp_path) -> None:
    rows = []
    for source, count in legacy.SOURCE_COUNTS.items():
        for index in range(count):
            row = {
                "source_key": source,
                "record_key": f"{source}:{index}",
                "revision": index,
                "is_deleted": False,
                "canonical_fields": {"amount": index},
            }
            if source == "ramp":
                parent = hashlib.sha256(f"link:{index}".encode()).hexdigest()
                fingerprint = hashlib.sha256(f"fingerprint:{index}".encode()).hexdigest()
                form_key = "other_ramp" if index < 3_100 else "construction_ramp"
                row.update(
                    {
                        "record_key": (f"ramp:txn:{parent}:line:{fingerprint}:occ:1"),
                        "source_form_key": form_key,
                        "identity_version": "ramp.identity.v2",
                        "transaction_parent_hash": parent,
                        "canonical_fingerprint": fingerprint,
                        "occurrence_ordinal": 1,
                        "raw_row_hash": hashlib.sha256(f"raw:{index}".encode()).hexdigest(),
                        "canonical_content_hash": hashlib.sha256(
                            f"content:{index}".encode()
                        ).hexdigest(),
                        "flow_fields": _ramp_oracle_flow_fields(
                            amount=str(index),
                            flow_split_amount=str(index),
                            sw_split_amount=str(index),
                        ),
                        "provenance": {"logical_row": index + 1},
                    }
                )
                row["canonical_fields"]["currency"] = "USD"
            rows.append(row)
    path = tmp_path / "canonical.json"
    path.write_text(
        json.dumps({"schema_version": "costflow.canonical_raw.v1", "records": rows}),
        encoding="utf-8",
    )
    digest = legacy._sha256(path)

    assert len(legacy.load_canonical_input(path, digest)["records"]) == 30_685

    rows[0]["is_deleted"] = True
    path.write_text(
        json.dumps({"schema_version": "costflow.canonical_raw.v1", "records": rows}),
        encoding="utf-8",
    )
    with pytest.raises(ProducerInputError, match="identity_invalid"):
        legacy.load_canonical_input(path, legacy._sha256(path))


def test_canonical_raw_input_rejects_incomplete_ramp_v2_identity(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(legacy, "SOURCE_COUNTS", {"ramp": 1})
    monkeypatch.setattr(legacy, "SOURCE_TOTAL", 1)
    monkeypatch.setattr(legacy, "RAMP_FORM_COUNTS", {"other_ramp": 1})
    parent = "a" * 64
    fingerprint = "b" * 64
    row = {
        "source_key": "ramp",
        "record_key": f"ramp:txn:{parent}:line:{fingerprint}:occ:1",
        "revision": 1,
        "is_deleted": False,
        "canonical_fields": {"amount": "10", "currency": "USD"},
        "source_form_key": "other_ramp",
        "identity_version": "ramp.identity.v2",
        "transaction_parent_hash": parent,
        "canonical_fingerprint": fingerprint,
        "occurrence_ordinal": 1,
        "raw_row_hash": "c" * 64,
        "canonical_content_hash": "d" * 64,
        "flow_fields": _ramp_oracle_flow_fields(
            amount="10",
            flow_split_amount="10",
            sw_split_amount="10",
        ),
        "provenance": {"logical_row": 1},
    }
    path = tmp_path / "canonical.json"
    payload = {"schema_version": "costflow.canonical_raw.v1", "records": [row]}
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert legacy.load_canonical_input(path, legacy._sha256(path))["records"] == [row]

    del row["canonical_fingerprint"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ProducerInputError, match="ramp_identity_metadata_invalid"):
        legacy.load_canonical_input(path, legacy._sha256(path))


def test_canonical_raw_input_requires_ramp_transformer_flow_fields(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(legacy, "SOURCE_COUNTS", {"ramp": 1})
    monkeypatch.setattr(legacy, "SOURCE_TOTAL", 1)
    monkeypatch.setattr(legacy, "RAMP_FORM_COUNTS", {"other_ramp": 1})
    parent = "a" * 64
    fingerprint = "b" * 64
    row = {
        "source_key": "ramp",
        "record_key": f"ramp:txn:{parent}:line:{fingerprint}:occ:1",
        "revision": 1,
        "is_deleted": False,
        "canonical_fields": {"amount": "10", "currency": "USD"},
        "source_form_key": "other_ramp",
        "identity_version": "ramp.identity.v2",
        "transaction_parent_hash": parent,
        "canonical_fingerprint": fingerprint,
        "occurrence_ordinal": 1,
        "raw_row_hash": "c" * 64,
        "canonical_content_hash": "d" * 64,
        "provenance": {"logical_row": 1},
    }
    path = tmp_path / "canonical.json"
    payload = {"schema_version": "costflow.canonical_raw.v1", "records": [row]}
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ProducerInputError, match="canonical_raw_flow_fields_missing"):
        legacy.load_canonical_input(path, legacy._sha256(path))


def test_legacy_ramp_migration_plan_reuses_approved_identity_contract(
    monkeypatch,
) -> None:
    monkeypatch.setattr(legacy, "RAMP_FORM_COUNTS", {"other_ramp": 2})
    monkeypatch.setattr(
        legacy,
        "RAMP_LEGACY_MIGRATION_COUNTS",
        {"legacy": 1, "migrated": 1, "new": 1, "retired": 0},
    )

    def _ramp_row(link, fingerprint, amount, logical_row):
        parent = hashlib.sha256(link.encode()).hexdigest()
        return {
            "source_key": "ramp",
            "record_key": f"ramp:txn:{parent}:line:{fingerprint}:occ:1",
            "canonical_fields": {
                "amount": amount,
                "currency": "USD",
                "receipts_link": link,
                "url": link,
            },
            "source_form_key": "other_ramp",
            "identity_version": "ramp.identity.v2",
            "transaction_parent_hash": parent,
            "canonical_fingerprint": fingerprint,
            "occurrence_ordinal": 1,
            "raw_row_hash": hashlib.sha256(f"raw:{link}".encode()).hexdigest(),
            "canonical_content_hash": hashlib.sha256(
                f"content:{link}:{amount}".encode()
            ).hexdigest(),
            "flow_fields": _ramp_oracle_flow_fields(
                amount=amount,
                flow_split_amount=amount,
                sw_split_amount=amount,
            ),
            "provenance": {"logical_row": logical_row},
        }

    incoming = [
        _ramp_row("https://ramp.test/a", "1" * 64, "10", 1),
        _ramp_row("https://ramp.test/b", "2" * 64, "20", 2),
    ]
    old_record = types.SimpleNamespace(
        record_id=17,
        record_key="legacy-ramp-a",
        raw={
            "amount": "10",
            "url": "https://ramp.test/a",
            "desc_project": "",
            "payee": "",
            "payer": "",
            "desc_reason": "",
            "desc_details": "",
            "desc_cost_code": "",
        },
    )

    class _Db:
        @staticmethod
        def fetchall(sql, params=()):
            if "from flow_transactions" in sql:
                assert params == ("ramp",)
                return [{"record_key": "legacy-ramp-a"}]
            assert params == (17,)
            return []

    plan, ordered = legacy._legacy_ramp_migration_plan(
        types.SimpleNamespace(records=[old_record], db=_Db()),
        {"records": incoming},
    )

    assert plan["confirm_allowed"] is True
    assert plan["migrated_count"] == 1
    assert plan["new_count"] == 1
    assert plan["retire_count"] == 0
    assert plan["mappings"][0]["legacy_record_key"] == "legacy-ramp-a"
    assert plan["mappings"][0]["record_key"] == incoming[0]["record_key"]
    assert [row["record_key"] for row in ordered] == [
        incoming[0]["record_key"],
        incoming[1]["record_key"],
    ]


def test_legacy_ramp_manual_tree_rebinds_row_prefix_to_canonical_record_id() -> None:
    old_id = 8273881776982169491
    new_id = 6513336515338566693
    rows = [
        types.SimpleNamespace(
            row_id=f"{old_id}-L1",
            parent_row_id=None,
            record_id=old_id,
        ),
        types.SimpleNamespace(
            row_id=f"{old_id}-L3-1",
            parent_row_id=f"{old_id}-L1",
            record_id=old_id,
        ),
    ]

    legacy._rebind_ramp_split_row_identities(rows, new_record_id=new_id)

    assert [row.row_id for row in rows] == [
        f"{new_id}-L1",
        f"{new_id}-L3-1",
    ]
    assert rows[1].parent_row_id == f"{new_id}-L1"
    assert all(row.record_id == new_id for row in rows)


def test_legacy_oracle_records_are_hydrated_from_canonical_with_cell_overrides(
    monkeypatch,
) -> None:
    monkeypatch.setattr(legacy, "SOURCE_COUNTS", {"speed_lark": 2})

    class _Record:
        def __init__(self, record_id, record_key):
            self.record_id = record_id
            self.record_key = record_key
            self.raw = {"amount": "stale"}
            self.effective = {"amount": "stale"}

    records = [_Record(1, "one"), _Record(2, "two")]

    class _Db:
        @staticmethod
        def fetchall(_sql, params):
            assert params == ("local", 1, 2)
            return [{"record_id": 1, "column": "amount", "value": "manual"}]

    context = types.SimpleNamespace(records=records, db=_Db())
    artifact = {
        "records": [
            {"record_key": "one", "canonical_fields": {"amount": "10", "memo": "A"}},
            {"record_key": "two", "canonical_fields": {"amount": "20", "memo": "B"}},
        ]
    }

    legacy._hydrate_records_from_canonical(context, artifact)

    assert records[0].raw == {"amount": "10", "memo": "A"}
    assert records[0].effective == {"amount": "manual", "memo": "A"}
    assert records[1].raw == records[1].effective == {"amount": "20", "memo": "B"}


def test_sqlite_oracle_triplet_is_bound_copied_and_tamper_closed(tmp_path) -> None:
    db = tmp_path / "costflow.db"
    db.write_bytes(b"database-generation")
    Path(f"{db}-wal").write_bytes(b"wal-generation")
    Path(f"{db}-shm").write_bytes(b"shm-generation")
    binding = _load_script("phase9_semantic_parity_evidence.py")._sqlite_triplet_binding(db)

    copied_db = legacy.copy_bound_sqlite_triplet(binding, tmp_path / "snapshot")

    assert copied_db.read_bytes() == b"database-generation"
    assert Path(f"{copied_db}-wal").read_bytes() == b"wal-generation"
    assert Path(f"{copied_db}-shm").read_bytes() == b"shm-generation"

    Path(f"{db}-wal").write_bytes(b"tampered-wal")
    with pytest.raises(ProducerInputError, match="legacy_oracle_wal_binding_mismatch"):
        legacy.copy_bound_sqlite_triplet(binding, tmp_path / "tampered-snapshot")


def test_sqlite_oracle_binding_requires_both_sidecars(tmp_path) -> None:
    evidence = _load_script("phase9_semantic_parity_evidence.py")
    db = tmp_path / "costflow.db"
    db.write_bytes(b"database-generation")
    Path(f"{db}-wal").write_bytes(b"wal-generation")

    with pytest.raises(evidence.EvidenceInputError, match="legacy_oracle_shm_missing"):
        evidence._sqlite_triplet_binding(db)


def test_evidence_runner_persists_legacy_before_cloud_adapter() -> None:
    evidence = _load_script("phase9_semantic_parity_evidence.py")
    source = inspect.getsource(evidence.main)

    legacy_write = source.index("_write_new(args.legacy_out, legacy)")
    runtime_start = source.index("with managed_semantic_loopback_runtime(")
    cloud_run = source.index("cloud = run_adapter(")

    assert legacy_write < runtime_start < cloud_run
    assert source.count("_write_new(args.legacy_out, legacy)") == 1
    assert 'parser.add_argument("--cloud-runtime-contract", required=True, type=Path)' in source
    assert "env=cloud_runtime_env" in source


def test_cloud_rule_evidence_rejects_empty_actual_result() -> None:
    with pytest.raises(ProducerInputError, match="tracked_rule_evidence_empty"):
        cloud._resolve_fixed_evidence(("operation", "create"), {"operation": {"create": []}})


def test_cloud_leaf_evidence_uses_bound_parent_amount_and_authoritative_usd() -> None:
    row = {
        "source_key": "ramp",
        "record_key": "r-1",
        "record_id": 17,
        "row_id": "leaf-1",
        "sort_order": 2,
        "recognized_project_id": "p-1",
        "recognized_project_name": "Project 1",
        "project_name": "",
        "recognized_cost_code": "03-10",
        "cost_code": "",
        "recognized_cost_code_desc": "Concrete",
        "split_amount": 10,
        "raw_json": {"费用金额": "999.00", "项目名称": "中文源表头"},
        "contract_ids_json": '["c-1"]',
        "vendor_id": "v-1",
        "vendor_name": "Vendor 1",
        "vendor_state": "confirmed",
        "source_is_deleted": 0,
        "include_in_dynamic": "yes",
        "is_user_modified": True,
        "recognized_project_state": "confirmed",
        "recognized_cost_code_state": "confirmed",
        "split_basis": "manual",
        "warning_flags": '["manual"]',
        "output_revision": 7,
        "level": 1,
        "is_leaf": True,
    }

    bound_amount = cloud._bound_parent_amount(
        {"ramp:r-1": "10.25"}, source_key="ramp", record_key="r-1"
    )
    leaf = cloud._leaf_evidence(row, rounding_delta=float(bound_amount) - row["split_amount"])

    assert bound_amount == "10.25"
    assert leaf["currency"] == BASE_CURRENCY == "USD"
    assert leaf["contract_attribution"] == ["c-1"]
    assert leaf["vendor_attribution"] == {
        "vendor_id": "v-1",
        "vendor_name": "Vendor 1",
        "vendor_state": "confirmed",
    }
    assert leaf["manual_override_state"]["warning_flags"] == ["manual"]
    assert leaf["other_attribution"] == {"record_id": 17, "source_key": "ramp"}
    assert leaf["deleted"] is False
    assert leaf["effective"] is True
    assert leaf["rounding_delta"] == "0.25"


def test_cloud_postgres_readback_selects_authoritative_vendor_state() -> None:
    source = inspect.getsource(cloud._pg_readback)

    assert "vendor.recognized_vendor_state" in source
    assert "as vendor_state" in source


def test_cost_code_correctness_identity_uses_stable_runtime_row_key() -> None:
    assert (
        semantic_view_surface._correctness_identity(
            "cost_code",
            {"row_key": "source-record-L1"},
            {"scope_cost_code": "", "cost_code": ""},
        )
        == "source-record-L1"
    )

    structure = {
        "row_kind": "detail",
        "source_key": "source-a",
        "record_key": "record-a",
        "row_id": "42-L1",
        "record_id": 42,
        "level": 1,
        "is_group": False,
        "cost_code_level": 1,
        "parent_row_key": "scope:01-00-0000",
        "merge_group": "",
        "shared_columns": [],
        "span_overrides": {},
        "default_collapsed": False,
        "footer_own": {},
    }
    sparse_rows = [
        {
            "row_key": "scope:01-00-0000",
            "entity_type": "cost_code_group",
            "entity_id": "scope:01-00-0000",
            "row_revision": 7,
            **{
                **structure,
                "row_kind": "group",
                "source_key": "",
                "record_key": "",
                "row_id": "cc-01-00-0000",
                "record_id": -1,
                "level": 0,
                "is_group": True,
                "parent_row_key": "",
            },
            "values": {"cc_code": "01-00-0000"},
        },
        {
            "row_key": "display-parent",
            "entity_type": "split_row",
            "entity_id": "42-L1",
            "row_revision": 7,
            **structure,
            "values": {"split_amount": "4020180.47"},
        },
        {
            "row_key": "display-child",
            "entity_type": "split_row",
            "entity_id": "42-L2-1",
            "row_revision": 7,
            **{**structure, "row_id": "42-L2-1", "level": 2},
            "values": {"split_amount": "4020180.47"},
        },
    ]
    expanded = semantic_view_surface.expand_cost_code_sparse_rows(sparse_rows)

    assert expanded[0]["values"]["scope_cost_code"] == "01-00-0000"
    assert expanded[1]["values"]["scope_cost_code"] == "01-00-0000"
    assert expanded[1]["values"]["bg_amount"] == ""
    grid_rows = cloud._runtime_grid_rows(
        {
            "payload": {
                "view_key": "cost_code",
                "wire_shape": "cost_code_sparse_display.v1",
                "rows": sparse_rows,
            }
        }
    )
    assert [row.source_row_id for row in grid_rows[1:]] == ["42-L1", "42-L2-1"]
    financial_contract = build_financial_contract(
        [
            {
                "project_id": "project-1",
                "output_revision": 7,
                "values": {
                    "summary_project_id": "project-1",
                    "summary_budget_amount": 0,
                    "summary_incurred_cost": 0,
                    "summary_paid_amount": 0,
                    "summary_pending_cost": 0,
                    "summary_dynamic_cost": 0,
                    "summary_remaining_payment": 0,
                    "summary_budget_overrun": 0,
                    "summary_budget_surplus": 0,
                },
            }
        ],
        scope_key="project-1",
    )
    display = cloud.build_cloud_financial_display(
        rows=grid_rows,
        columns=cloud.visible_columns(cloud.ViewMode.COST_CODE, set()),
        view_key="cost_code",
        scope_key="project-1",
        snapshot_revision="cost_code:7",
        financial_contract=financial_contract,
    )

    assert display.footer_raw_cells["split_amount"] == 4020180.47


def test_legacy_contract_ids_read_mapping_values_not_mapping_keys() -> None:
    assert legacy._contract_ids(
        [
            {
                "contract_id": "contract-a",
                "amount": 100,
                "cost_code": "01-100",
            }
        ]
    ) == ["contract-a"]

    assert legacy._contract_ids(
        {
            "contract_id": "contract-b",
            "amount": 200,
            "cost_code": "02-200",
        }
    ) == ["contract-b"]


def test_legacy_effective_override_uses_authoritative_cell_state() -> None:
    database = types.SimpleNamespace(
        fetchall=lambda _sql: [
            {"record_id": 17, "value": "否"},
            {"record_id": 18, "value": "yes"},
        ]
    )

    assert legacy._include_in_dynamic_overrides(types.SimpleNamespace(db=database)) == {
        17: "否",
        18: "yes",
    }


def test_legacy_leaf_rows_use_actual_tree_leaves_not_level_numbers() -> None:
    rows = [
        types.SimpleNamespace(
            row_id="parent",
            parent_row_id=None,
            level=1,
            is_off_process=False,
        ),
        types.SimpleNamespace(
            row_id="level-two-leaf",
            parent_row_id="parent",
            level=2,
            is_off_process=False,
        ),
        types.SimpleNamespace(
            row_id="level-three-parent",
            parent_row_id="parent",
            level=3,
            is_off_process=False,
        ),
        types.SimpleNamespace(
            row_id="nested-leaf",
            parent_row_id="level-three-parent",
            level=3,
            is_off_process=False,
        ),
    ]
    engine = types.SimpleNamespace(all_rows={row.row_id: row for row in rows})

    assert [row.row_id for row in legacy._legacy_leaf_rows(engine)] == [
        "level-two-leaf",
        "nested-leaf",
    ]


def test_legacy_rebuild_recomputes_automatic_rows_and_preserves_manual_tree() -> None:
    manual_parent = types.SimpleNamespace(row_id="manual-parent", record_id=17)
    manual_leaf = types.SimpleNamespace(row_id="manual-leaf", record_id=17)
    stale_automatic = types.SimpleNamespace(row_id="stale-auto", record_id=18)
    automatic_record = types.SimpleNamespace(record_id=18)
    manual_record = types.SimpleNamespace(record_id=17)

    class Engine:
        def __init__(self) -> None:
            self.all_rows = {
                row.row_id: row for row in (manual_parent, manual_leaf, stale_automatic)
            }
            self.auto_split_calls: list[int] = []

        def auto_split(self, record) -> None:
            self.auto_split_calls.append(record.record_id)
            row = types.SimpleNamespace(row_id="fresh-auto", record_id=record.record_id)
            self.all_rows[row.row_id] = row

    engine = Engine()
    database = types.SimpleNamespace(fetchall=lambda _sql: [{"record_id": manual_record.record_id}])
    context = types.SimpleNamespace(
        db=database,
        engine=engine,
        records=[manual_record, automatic_record],
        project_resolver=object(),
        contracts_by_row={"stale": object()},
    )
    rebuilt_contracts = {"fresh-auto": ["contract-a"]}
    oracle = types.SimpleNamespace(
        _build_contracts_by_row=lambda db, records, actual_engine, resolver: (
            rebuilt_contracts
            if (db, records, actual_engine, resolver)
            == (database, context.records, engine, context.project_resolver)
            else None
        )
    )

    legacy._rebuild_automatic_legacy_splits(context, oracle=oracle)

    assert engine.auto_split_calls == [18]
    assert list(engine.all_rows) == ["manual-parent", "manual-leaf", "fresh-auto"]
    assert engine.all_rows["manual-parent"] is manual_parent
    assert engine.all_rows["manual-leaf"] is manual_leaf
    assert context.contracts_by_row == rebuilt_contracts


def test_contract_cleanup_removes_only_run_created_fixture_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    class FakeCursor:
        rowcount = 0

        def __init__(self) -> None:
            self.calls = []
            self._rowcounts = iter((2, 1, 2, 2, 3))

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def execute(self, statement, params=None) -> None:
            self.calls.append((str(statement), params))
            if str(statement).lstrip().lower().startswith("delete"):
                self.rowcount = next(self._rowcounts)

        @staticmethod
        def fetchone():
            return {
                "override_rows": 0,
                "contract_line_rows": 0,
                "contract_rows": 0,
                "revision_rows": 0,
            }

    class FakeConnection:
        def __init__(self) -> None:
            self.cursor_value = FakeCursor()
            self.commits = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def cursor(self):
            return self.cursor_value

        def commit(self) -> None:
            self.commits += 1

    connection = FakeConnection()
    monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kwargs: connection)

    result = cloud._cleanup_contract_operation_fixture(
        "redacted",
        contract_row_id="leaf-1",
        contract_ids=["contract-a", "contract-b"],
    )

    assert result == {
        "attribution_rows": 2,
        "override_rows": 1,
        "contract_line_rows": 2,
        "contract_rows": 2,
        "revision_rows": 3,
    }
    assert connection.commits == 1
    statements = [statement for statement, _params in connection.cursor_value.calls]
    assert "business_contract_attribution_rows" in statements[0]
    assert all("source_window" in statement for statement in statements[1:3])
    assert all("::jsonb" in statement for statement in statements[:4])
    assert "contract_name=id" in statements[3]
    assert "raw_json" in statements[3]
    assert "business_revisions" in statements[4]
    assert "contract_ledger:semantic-" in statements[4]
    assert statements[5].lstrip().lower().startswith("select")


def test_contract_cleanup_accepts_idempotent_zero_delete_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    class Cursor:
        rowcount = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def execute(self, _statement, _params=None) -> None:
            self.rowcount = 0

        @staticmethod
        def fetchone():
            return {
                "override_rows": 0,
                "contract_line_rows": 0,
                "contract_rows": 0,
                "revision_rows": 0,
            }

    class Connection:
        def __init__(self) -> None:
            self.cursor_value = Cursor()

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def cursor(self):
            return self.cursor_value

        def commit(self) -> None:
            return None

    monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kwargs: Connection())

    result = cloud._cleanup_contract_operation_fixture(
        "redacted",
        contract_row_id="leaf-1",
        contract_ids=["contract-a", "contract-b"],
    )

    assert result == {
        "attribution_rows": 0,
        "override_rows": 0,
        "contract_line_rows": 0,
        "contract_rows": 0,
        "revision_rows": 0,
    }


def test_cost_code_cleanup_removes_only_exact_run_created_fixture_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    class FakeCursor:
        rowcount = 0

        def __init__(self) -> None:
            self.calls = []
            self._rows = [{"code": "SEM-AAA"}, {"code": "SEM-BBB"}]
            self._rowcounts = iter((2, 2))

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def execute(self, statement, params=None) -> None:
            self.calls.append((str(statement), params))
            if str(statement).lstrip().lower().startswith("delete"):
                self.rowcount = next(self._rowcounts)

        def fetchall(self):
            return list(self._rows)

    class FakeConnection:
        def __init__(self) -> None:
            self.cursor_value = FakeCursor()
            self.commits = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def cursor(self):
            return self.cursor_value

        def commit(self) -> None:
            self.commits += 1

    connection = FakeConnection()
    monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kwargs: connection)

    result = cloud._cleanup_cost_code_operation_fixtures(
        "redacted",
        codes=["SEM-BBB", "SEM-AAA", "SEM-BBB"],
    )

    assert result == {"cost_code_rows": 2, "revision_rows": 2}
    assert connection.commits == 1
    statements = [statement for statement, _params in connection.cursor_value.calls]
    assert "source='semantic_parity'" in statements[0]
    assert "source='semantic_parity'" in statements[1]
    assert "business_revisions" in statements[2]
    assert connection.cursor_value.calls[0][1] == (["SEM-AAA", "SEM-BBB"],)


def test_cloud_source_amount_binding_fails_closed_on_contaminated_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def execute(self, _statement, _params=None) -> None:
            return None

        def fetchall(self):
            return [
                {
                    "source_key": "payment_lark",
                    "record_key": "request:202602130135",
                    "amount": "0",
                }
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def cursor(self):
            return FakeCursor()

    monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kwargs: FakeConnection())

    with pytest.raises(ProducerInputError, match="cloud_source_amount_binding_mismatch"):
        cloud._validate_staging_parent_amounts(
            "redacted",
            parent_amounts={"payment_lark:request:202602130135": "11280.50"},
        )


def test_cloud_rounding_delta_uses_decimal_arithmetic() -> None:
    parent = cloud._decimal_value("21974.32", error_code="invalid")
    parts = sum(
        (cloud._decimal_value(value, error_code="invalid") for value in ("1000.11", "20974.22")),
        cloud.Decimal(),
    )

    assert format(parent - parts, "f") == "-0.01"


def test_contract_target_readback_joins_authoritative_attribution_projection() -> None:
    source = inspect.getsource(cloud._read_contract_target)

    assert "business_contract_attribution_rows attribution" in source
    assert "attribution.contract_ids_json" in source


@pytest.mark.parametrize("value", ["not-json", "{}", 1])
def test_cloud_leaf_evidence_rejects_invalid_warning_flags(value) -> None:
    row = {
        "source_key": "ramp",
        "record_key": "r-1",
        "record_id": 17,
        "row_id": "leaf-1",
        "sort_order": 1,
        "recognized_project_id": "",
        "recognized_project_name": "",
        "project_name": "",
        "recognized_cost_code": "",
        "cost_code": "",
        "recognized_cost_code_desc": "",
        "split_amount": 1,
        "contract_ids_json": "[]",
        "source_is_deleted": 0,
        "include_in_dynamic": "yes",
        "is_user_modified": False,
        "recognized_project_state": "",
        "recognized_cost_code_state": "",
        "split_basis": "",
        "warning_flags": value,
        "is_leaf": True,
    }

    with pytest.raises(ProducerInputError, match="cloud_leaf_warning_flags_invalid"):
        cloud._leaf_evidence(row, rounding_delta=0)


@pytest.mark.parametrize("parent_amounts", [{}, {"ramp:r-1": "not-an-amount"}])
def test_cloud_parent_amount_binding_fails_closed(parent_amounts) -> None:
    with pytest.raises(ProducerInputError, match="cloud_parent_amount_binding_"):
        cloud._bound_parent_amount(parent_amounts, source_key="ramp", record_key="r-1")


@pytest.mark.parametrize("value", [0, "false", "NO", "\u5426"])
def test_bilingual_include_in_dynamic_false_values_are_not_effective(value) -> None:
    assert is_effective_in_dynamic_cost(value) is False


def test_cloud_and_legacy_adapters_both_reject_chinese_false_value() -> None:
    row = {"include_in_dynamic": "否"}

    assert cloud._include_in_dynamic_is_effective(row) is False
    assert legacy._include_in_dynamic_is_effective(row) is False


def test_cloud_loopback_boundary_rejects_remote_api_and_database() -> None:
    with pytest.raises(ProducerInputError, match="not_disposable_loopback"):
        cloud._loopback_url("https://api.costflowx.com", schemes={"http", "https"})
    with pytest.raises(ProducerInputError, match="not_disposable_loopback"):
        cloud._loopback_url(
            "postgresql://user@localhost:5432/postgres",
            schemes={"postgresql"},
            database_prefix="costflow_semantic_",
        )


def test_cloud_cleanup_dsn_binds_same_database_and_delete_privileges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    observed: dict[str, object] = {}

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def execute(self, statement, params=None) -> None:
            observed["statement"] = str(statement)
            observed["params"] = params

        @staticmethod
        def fetchone():
            return ("costflow_semantic_test", True)

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        @staticmethod
        def cursor():
            return Cursor()

    cleanup_dsn = "postgresql://admin:cleanup-secret@127.0.0.1/costflow_semantic_test"
    monkeypatch.setenv(cloud.SEMANTIC_CLEANUP_DSN_ENV, cleanup_dsn)
    monkeypatch.setattr(psycopg, "connect", lambda value: Connection())

    assert (
        cloud._semantic_cleanup_dsn(
            "postgresql://runtime:runtime-secret@127.0.0.1/costflow_semantic_test"
        )
        == cleanup_dsn
    )
    assert "has_table_privilege" in str(observed["statement"])
    assert observed["params"] == (list(cloud._SEMANTIC_CLEANUP_TABLES),)


@pytest.mark.parametrize(
    ("cleanup_dsn", "preflight_row", "error_code"),
    [
        ("", None, "cloud_cleanup_dsn_missing"),
        (
            "postgresql://admin@db.example.com/costflow_semantic_test",
            None,
            "cloud_runtime_not_disposable_loopback",
        ),
        (
            "postgresql://admin@127.0.0.1/costflow_semantic_other",
            None,
            "cloud_cleanup_database_mismatch",
        ),
        (
            "postgresql://admin@127.0.0.1/costflow_semantic_test",
            ("costflow_semantic_test", False),
            "cloud_cleanup_dsn_privileges_missing",
        ),
    ],
)
def test_cloud_cleanup_dsn_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    cleanup_dsn: str,
    preflight_row: tuple[str, bool] | None,
    error_code: str,
) -> None:
    import psycopg

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        @staticmethod
        def execute(_statement, _params=None) -> None:
            return None

        @staticmethod
        def fetchone():
            return preflight_row

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        @staticmethod
        def cursor():
            return Cursor()

    monkeypatch.setenv(cloud.SEMANTIC_CLEANUP_DSN_ENV, cleanup_dsn)
    monkeypatch.setattr(psycopg, "connect", lambda _value: Connection())

    with pytest.raises(ProducerInputError, match=error_code):
        cloud._semantic_cleanup_dsn("postgresql://runtime@127.0.0.1/costflow_semantic_test")


def _semantic_loopback_contract() -> dict:
    return {
        "schema": cloud.SEMANTIC_LOOPBACK_RUNTIME_SCHEMA,
        "formal_terminal": True,
        "release_identity": {
            "release_version": "2.2.2",
            "commit": "a" * 40,
            "tree": "b" * 40,
            "source_archive_path": "C:/tmp/source.tar",
            "source_archive_sha256": "d" * 64,
            "migration_ledger_hash": "e" * 64,
            "canonical_snapshot_sha256": "f" * 64,
            "canonical_snapshot_row_count": 30_685,
            "fixture_manifest_sha256": "1" * 64,
            "runtime_manifest_sha256": "2" * 64,
            "oracle_profile_hash": "3" * 64,
            "database_fingerprint": "c" * 64,
        },
        "api_url": "http://127.0.0.1:8765",
        "dsn_env": "COSTFLOW_SEMANTIC_CLOUD_DSN",
        "database_fingerprint": "c" * 64,
        "org_id": "local",
        "project_id": "S0014",
        "identities": {
            "account_a": {
                "user_id": "11111111-1111-4111-8111-111111111111",
                "role": "super_admin",
                "token_env": "COSTFLOW_SEMANTIC_ACCOUNT_A_TOKEN",
                "session_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            },
            "account_b": {
                "user_id": "22222222-2222-4222-8222-222222222222",
                "role": "editor",
                "token_env": "COSTFLOW_SEMANTIC_ACCOUNT_B_TOKEN",
                "session_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            },
        },
    }


def test_semantic_loopback_contract_binds_formal_local_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "semantic-loopback.json"
    path.write_text(json.dumps(_semantic_loopback_contract()), encoding="utf-8")

    contract = cloud._semantic_runtime_contract(path)

    assert contract["formal_terminal"] is True
    assert contract["api_url"] == "http://127.0.0.1:8765"
    assert contract["identities"]["account_a"]["role"] == "super_admin"
    assert contract["identities"]["account_b"]["role"] == "editor"
    loop = cloud.semantic_loopback_selector_loop_factory()
    try:
        assert isinstance(loop, cloud.asyncio.SelectorEventLoop)
    finally:
        loop.close()

    observed: dict[str, object] = {}
    monkeypatch.setenv(cloud.SEMANTIC_LOOPBACK_RUNTIME_ENV, str(path))
    monkeypatch.setenv("COSTFLOW_SEMANTIC_LOOPBACK_WORKERS", "2")
    monkeypatch.setitem(
        sys.modules,
        "uvicorn",
        types.SimpleNamespace(run=lambda *args, **kwargs: observed.update(kwargs)),
    )
    assert cloud._serve_semantic_loopback_runtime() == 0
    assert observed["workers"] == 2
    assert observed["factory"] is True
    monkeypatch.setenv("COSTFLOW_SEMANTIC_LOOPBACK_WORKERS", "5")
    with pytest.raises(cloud.ProducerInputError, match="worker_count_invalid"):
        cloud._serve_semantic_loopback_runtime()


def test_semantic_loopback_runtime_persists_sanitized_child_outcome_before_raise(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import phase9_semantic_parity_evidence as evidence

    payload = _semantic_loopback_contract()
    contract_path = tmp_path / "semantic-loopback.json"
    contract_path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv(
        "COSTFLOW_SEMANTIC_CLOUD_DSN",
        "postgresql://user:dsn-secret@127.0.0.1/costflow_semantic_test",
    )
    monkeypatch.setenv(
        cloud.SEMANTIC_CLEANUP_DSN_ENV,
        "postgresql://admin:cleanup-secret@127.0.0.1/costflow_semantic_test",
    )
    monkeypatch.setenv("COSTFLOW_SEMANTIC_ACCOUNT_A_TOKEN", "account-a-secret")
    monkeypatch.setenv("COSTFLOW_SEMANTIC_ACCOUNT_B_TOKEN", "account-b-secret")
    recorded: list[dict] = []

    class FailedProcess:
        def poll(self):
            return 7

        def communicate(self):
            return "token account-a-secret", "password=dsn-secret"

    def popen(_command, **kwargs):
        assert kwargs["stdout"] is evidence.subprocess.PIPE
        assert kwargs["stderr"] is evidence.subprocess.PIPE
        return FailedProcess()

    with pytest.raises(
        evidence.EvidenceRuntimeError,
        match="semantic_loopback_start_failed",
    ) as caught:
        with evidence.managed_semantic_loopback_runtime(
            contract_path,
            release_identity=payload["release_identity"],
            database_fingerprint="c" * 64,
            dsn_env="COSTFLOW_SEMANTIC_CLOUD_DSN",
            popen=popen,
            failure_recorder=lambda outcome: recorded.append(dict(outcome)),
        ):
            pass

    assert recorded == [caught.value.child_outcome]
    assert recorded[0]["stage"] == "runtime_health"
    assert recorded[0]["returncode"] == 7
    assert "account-a-secret" not in json.dumps(recorded)
    assert "dsn-secret" not in json.dumps(recorded)


def test_semantic_loopback_contract_rejects_remote_or_caller_role(
    tmp_path: Path,
) -> None:
    payload = _semantic_loopback_contract()
    payload["api_url"] = "https://api.costflowx.com"
    path = tmp_path / "remote.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ProducerInputError, match="not_disposable_loopback"):
        cloud._semantic_runtime_contract(path)

    payload = _semantic_loopback_contract()
    payload["identities"]["account_b"]["role"] = "super_admin"
    path = tmp_path / "role.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ProducerInputError, match="contract_invalid"):
        cloud._semantic_runtime_contract(path)

    payload = _semantic_loopback_contract()
    payload["release_identity"].pop("canonical_snapshot_row_count")
    path = tmp_path / "missing-row-count.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ProducerInputError, match="contract_invalid"):
        cloud._semantic_runtime_contract(path)


def test_semantic_loopback_auth_backend_accepts_only_bound_tokens() -> None:
    context_a = object()
    context_b = object()
    backend = cloud._SemanticLoopbackAuthBackend(
        {
            "account_a": {"token": "token-a", "context": context_a},
            "account_b": {"token": "token-b", "context": context_b},
        }
    )

    assert asyncio.run(backend.user_from_bearer("token-a")) is context_a
    assert asyncio.run(backend.user_from_bearer("token-b")) is context_b
    with pytest.raises(Exception, match="semantic_loopback_bearer_token_rejected"):
        asyncio.run(backend.user_from_bearer("wrong"))


def test_cloud_adapter_sends_current_version_and_registered_session(monkeypatch) -> None:
    seen = {}

    class Response:
        status = 200
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        @staticmethod
        def read() -> bytes:
            return b"{}"

    def version_gate(request, *, timeout):
        assert timeout == 30
        headers = {key.lower(): value for key, value in request.header_items()}
        seen.update(headers)
        if headers.get("x-costflow-client-version") != __version__:
            raise urllib.error.HTTPError(request.full_url, 426, "required", {}, None)
        if headers.get("x-costflow-actor-session-id") != "session-actual":
            raise urllib.error.HTTPError(request.full_url, 401, "session required", {}, None)
        return Response()

    monkeypatch.setattr(cloud.urllib.request, "urlopen", version_gate)

    status, payload, _headers = cloud._http_json(
        "http://127.0.0.1:51823",
        method="GET",
        path="/read-models/flow",
        token="fake-terminal-token",
        actor_session_id="session-actual",
        operation_id="semantic-version-gate",
    )

    assert status == 200
    assert payload == {}
    assert seen["x-costflow-client-version"] == __version__
    assert seen["x-costflow-actor-session-id"] == "session-actual"


def test_cloud_adapter_preserves_only_sanitized_http_failure_status(monkeypatch) -> None:
    def reject(request, *, timeout):
        raise urllib.error.HTTPError(request.full_url, 409, "conflict", {}, None)

    monkeypatch.setattr(cloud.urllib.request, "urlopen", reject)

    with pytest.raises(ProducerInputError, match="^cloud_api_request_failed_http_409$"):
        cloud._http_json(
            "http://127.0.0.1:51823",
            method="POST",
            path="/mutations",
            token="fake-terminal-token",
            actor_session_id="session-actual",
            operation_id="semantic-http-error",
            body={"safe": True},
        )


def test_fixed_operation_oracle_applies_delete_restore_and_idempotent_retry() -> None:
    inputs = {
        operation: {
            "operation": operation,
            "entity_type": "semantic_fixture",
            "entity_id": "row-1",
            "payload": {"record_key": "row-1", "amount": 10},
        }
        for operation in REQUIRED_OPERATION_SEQUENCE
    }
    inputs["concurrent_edit"]["expected_revision"] = 999

    output = apply_reference_operations(inputs)

    assert output["delete"][0]["deleted"] is True
    assert output["restore"][0]["deleted"] is False
    assert output["create"][0]["revision"] == 1
    assert output["edit"][0]["revision"] == 2
    assert output["delete"][0]["revision"] == 3
    assert output["restore"][0]["revision"] == 4
    assert all(
        output[operation][0]["revision"] == 1
        for operation in (
            "reimport",
            "dict_revision",
            "contract_attribution",
            "offprocess_payments",
            "job_retry",
            "concurrent_edit",
        )
    )
    assert set(output) == set(REQUIRED_OPERATION_SEQUENCE)


def test_cloud_view_page_collector_preserves_one_revision_and_all_rows() -> None:
    calls = []
    responses = {
        "": {
            "snapshot_version": "view-r7",
            "payload": {"rows": [{"row_key": "a"}], "next_cursor": "cursor-1"},
        },
        "cursor-1": {
            "snapshot_version": "view-r7",
            "payload": {"rows": [{"row_key": "b"}], "next_cursor": ""},
        },
    }

    def fetch(path: str):
        calls.append(path)
        cursor = "cursor-1" if "cursor=cursor-1" in path else ""
        return responses[cursor]

    response = cloud._collect_paginated_view_response(
        "/read-models/analysis/supplier?project_ids=B001",
        fetch,
    )

    assert [row["row_key"] for row in response["payload"]["rows"]] == ["a", "b"]
    assert response["payload"]["next_cursor"] == ""
    assert calls == [
        "/read-models/analysis/supplier?project_ids=B001",
        "/read-models/analysis/supplier?project_ids=B001&cursor=cursor-1",
    ]


def test_cloud_master_fixture_reads_use_authenticated_scope_not_oversized_query() -> None:
    assert cloud._MASTER_FIXTURE_VIEW_PATHS == {
        "contract_ledger": "/read-models/contract-ledger",
        "supplier": "/read-models/analysis/supplier",
        "off_process_cost": "/read-models/off-process-costs",
    }
    assert all("?" not in path for path in cloud._MASTER_FIXTURE_VIEW_PATHS.values())


def test_cloud_pg_readback_normalizes_legacy_text_warning_flags_to_jsonb() -> None:
    source = inspect.getsource(cloud._pg_readback).replace(" ", "").replace("\n", "")

    assert "nullif(manual.warning_flags,'')::jsonb" in source


def test_contract_operation_reports_all_missing_rollup_fields_at_once() -> None:
    pg = {
        "leaf_rows": [
            {
                "parent_stable_identity": "speed_lark:record-1",
                "leaf_identity": "speed_lark:record-1:leaf-1",
            }
        ],
        "contract_target": {
            "source_key": "speed_lark",
            "record_key": "record-1",
            "recognized_project_id": "project-1",
            "recognized_cost_code": "01-100",
            "bound_parent_amount": "125.00",
            "contract_ids_json": "[]",
            "contract_revision": 1,
            "rollup_values": {"summary_incurred_cost": "125.00"},
        },
    }

    with pytest.raises(ProducerInputError) as caught:
        cloud._contract_operation_records(
            pg,
            {"revision": 1},
            abstract_payload={"record_identity": "semantic-parity-record"},
        )

    message = str(caught.value)
    assert message.startswith("cloud_leaf_source_field_missing:")
    assert '"missing_total": 5' in message
    for field in (
        "budget_overrun",
        "dynamic_cost",
        "paid_amount",
        "pending_cost",
        "remaining_unpaid",
    ):
        assert f'"field": "{field}"' in message
    assert '"source_key": "speed_lark"' in message
    assert '"first_record_keys": ["record-1"]' in message


def test_cloud_leaf_source_gap_report_collects_every_category_and_first_keys() -> None:
    rows = [
        {
            "source_key": "ramp",
            "record_key": "r-1",
            "raw_json": {"amount": 10},
        },
        {
            "source_key": "ramp",
            "record_key": "r-2",
            "raw_json": {"project": "P1"},
        },
        {
            "source_key": "speed_lark",
            "record_key": "s-1",
            "raw_json": {},
        },
    ]

    report = cloud._cloud_leaf_source_field_report(
        rows,
        required_aliases={
            "amount": ("amount", "费用金额"),
            "project": ("project", "项目"),
        },
    )

    assert report["ready"] is False
    assert report["missing_total"] == 4
    assert report["categories"] == [
        {
            "field": "amount",
            "source_key": "ramp",
            "count": 1,
            "first_record_keys": ["r-2"],
        },
        {
            "field": "amount",
            "source_key": "speed_lark",
            "count": 1,
            "first_record_keys": ["s-1"],
        },
        {
            "field": "project",
            "source_key": "ramp",
            "count": 1,
            "first_record_keys": ["r-1"],
        },
        {
            "field": "project",
            "source_key": "speed_lark",
            "count": 1,
            "first_record_keys": ["s-1"],
        },
    ]


def test_cloud_master_fixtures_remove_run_rows_and_preserve_legacy_shape() -> None:
    view_responses = {
        "project_info": {
            "payload": {
                "rows": [
                    {
                        "row_key": "project-child",
                        "profile_revision": 3,
                        "values": {"project_id": "project-child", "is_sub_row": ""},
                    }
                ]
            }
        },
        "cost_code_dict": {
            "payload": {
                "rows": [
                    {"row_key": "03-10", "code": "03-10", "source": "legacy", "revision": 1},
                    {
                        "row_key": "semantic-code",
                        "code": "semantic-code",
                        "source": "semantic_parity",
                        "revision": 1,
                    },
                ]
            }
        },
        "worker_roster": {
            "payload": {
                "rows": [
                    {
                        "row_key": "worker-1",
                        "id": "worker-1",
                        "worker_name": "Worker",
                        "scope_cost_code": "03-10",
                        "recognized_name": None,
                        "wk_applied_amount": 42.5,
                        "revision": 1,
                    }
                ]
            }
        },
        "contract_ledger": {
            "payload": {
                "contracts": [
                    {"id": "contract-1", "project_id": "project-child", "revision": 1},
                    {"id": "semantic-contract", "project_id": "project-child", "revision": 1},
                ],
                "lines": [],
            }
        },
        "off_process_cost": {
            "payload": {
                "rows": [
                    {"off_process_cost_id": "off-1", "amount": 10, "revision": 1},
                    {"off_process_cost_id": "semantic-off", "amount": 20, "revision": 1},
                ]
            }
        },
        "supplier": {
            "payload": {
                "rows": [
                    {
                        "group_key": "master:vendor-1",
                        "values": {
                            "vendor_id": "vendor-1",
                            "vendor_name": "Vendor",
                            "flow_count": 1,
                            "split_amount": 10,
                        },
                    },
                    {
                        "group_key": "master:golden-222-vendor",
                        "values": {"vendor_id": "golden-222-vendor"},
                    },
                ]
            }
        },
    }

    fixtures = cloud._cloud_master_fixture_records(
        view_responses=view_responses,
        project_response={
            "payload": [
                {
                    "project_uid": "project-child",
                    "project_name": "Child",
                    "explicit_parent_uid": "project-parent",
                    "revision": 2,
                }
            ]
        },
        vendor_response={
            "payload": [
                {
                    "vendor_uid": "vendor-1",
                    "vendor_name": "Vendor",
                    "revision": 4,
                }
            ]
        },
        leaf_rows=[
            {
                "leaf_identity": "leaf-1",
                "occurrence": 1,
                "project_id": "project-child",
                "amount": "10.005",
                "effective": True,
                "recognition_rule": {"project": "confirmed"},
                "vendor_attribution": {
                    "vendor_id": "vendor-1",
                    "vendor_name": "Vendor",
                },
                "other_attribution": {"record_id": 1},
            },
            {
                "leaf_identity": "leaf-2",
                "occurrence": 2,
                "project_id": "project-child",
                "amount": "19.995",
                "effective": False,
                "recognition_rule": {"project": "confirmed"},
                "vendor_attribution": {
                    "vendor_id": "vendor-1",
                    "vendor_name": "Vendor",
                },
                "other_attribution": {"record_id": 2},
            },
        ],
        active_project_ids=["project-child"],
        excluded_off_process_ids=("semantic-off",),
        excluded_vendor_ids=("golden-222-vendor",),
    )

    assert [row["record_identity"] for row in fixtures["import.cost_code_dict.v1"]] == ["03-10"]
    assert [row["record_identity"] for row in fixtures["import.contract_ledger.v1"]] == [
        "contract-1",
        "semantic-contract",
    ]
    assert [row["record_identity"] for row in fixtures["import.off_process_cost.v1"]] == ["off-1"]
    assert fixtures["import.project_master.v1"][0]["split_result"]["is_sub_row"]
    assert fixtures["import.worker_roster.v1"][0]["split_result"]["recognized_name"] == ""
    assert fixtures["import.worker_roster.v1"][0]["paid_amount"] == "42.5"
    vendor_recognition = fixtures["recognition.vendor.v1"]
    assert len(vendor_recognition) == 1
    assert vendor_recognition[0]["record_identity"] == "vendor-1"
    assert vendor_recognition[0]["amount"] == "30.00"
    assert vendor_recognition[0]["split_result"]["flow_count"] == 2

    scope_key = "project-1"
    financial_values = {
        "summary_project_id": scope_key,
        "summary_budget_amount": 0,
        "summary_incurred_cost": 0,
        "summary_paid_amount": 0,
        "summary_pending_cost": 0,
        "summary_dynamic_cost": 0,
        "summary_remaining_payment": 0,
        "summary_budget_overrun": 0,
        "summary_budget_surplus": 0,
    }
    financial_contract = build_financial_contract(
        [{"project_id": scope_key, "output_revision": 4, "values": financial_values}],
        scope_key=scope_key,
    )
    preferences = {"view_key": "supplier", "preferences": {}, "revision": 0}
    preferences["content_hash"] = cloud.canonical_preferences_hash(preferences)
    supplier_source_row = view_responses["supplier"]["payload"]["rows"][0]
    payload = {
        "schema_version": cloud.CLOUD_UI_SNAPSHOT_SCHEMA,
        "view_key": "supplier",
        "complete": True,
        "projection_revision": "supplier:4",
        "generated_at": "2026-07-19T00:00:00Z",
        "rows": [
            {
                "row_key": supplier_source_row["group_key"],
                "entity_type": "supplier_rollup",
                "entity_id": "vendor-1",
                "row_revision": 4,
                "values": supplier_source_row["values"],
                "editable_fields": [],
                "field_revisions": {},
                "field_mutations": {},
                "row_actions": {},
            }
        ],
        "presentation": {
            "kind": "supplier",
            "source_schema_version": "supplier_rollup.v1",
            "metadata": {"financial_contract": financial_contract},
        },
        "preferences": preferences,
    }
    content_hash = cloud.canonical_snapshot_content_hash(payload)
    manifest = {
        "scope_key": scope_key,
        "revision": "supplier:4",
        "content_hash": content_hash,
        "event_sequence": 4,
        "generated_at": "2026-07-19T00:00:00Z",
        "projections": [
            {
                "view_key": "supplier",
                "revision": "supplier:4",
                "content_hash": content_hash,
                "event_sequence": 4,
            }
        ],
    }
    snapshot = {
        "view_key": "supplier",
        "scope_key": scope_key,
        "revision": "supplier:4",
        "content_hash": content_hash,
        "event_sequence": 4,
        "generated_at": "2026-07-19T00:00:00Z",
        "payload": payload,
    }
    validated = cloud._validate_runtime_snapshot_pair(
        manifest,
        snapshot,
        view_key="supplier",
        scope_key=scope_key,
    )
    supplier_actual = cloud._view_evidence(
        validated,
        manifest_response=manifest,
        view_key="supplier",
        scope_key=scope_key,
    )
    actual_record = next(
        row
        for row in supplier_actual["canonical_surface"]["details"]
        if row["record_identity"] == "supplier-vendor-1:split_amount"
    )
    assert actual_record["amount"] == "10"
    assert actual_record["amount"] != vendor_recognition[0]["amount"]


def test_legacy_supplier_cells_use_exact_presenter_and_keep_zero_amount_masters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ViewMode:
        SUPPLIER = "supplier"

    rows = [
        types.SimpleNamespace(
            row_id="supplier-v1",
            cells={"split_amount": "12.50"},
            raw_cells={"vendor_id": "v1"},
        ),
        types.SimpleNamespace(
            row_id="supplier-v2",
            cells={"split_amount": ""},
            raw_cells={"vendor_id": "v2"},
        ),
        types.SimpleNamespace(
            row_id="supplier-",
            cells={"split_amount": ""},
            raw_cells={"is_blank_add": True},
        ),
    ]
    footer = types.SimpleNamespace(
        row_id="__totals__",
        cells={"split_amount": "12.50"},
    )
    calls = {}

    class Presenter:
        @staticmethod
        def build_rows(records, engine, cost_codes, **kwargs):
            calls["build"] = (records, engine, cost_codes, kwargs)
            return rows

        @staticmethod
        def build_footer_row(actual_rows, columns, view_mode):
            calls["footer"] = (actual_rows, columns, view_mode)
            return footer

    class ProjectMap:
        class VendorResolver:
            def __init__(self, vendors):
                self.vendors = vendors

    modules = {
        "costflow.views.grid_columns": types.SimpleNamespace(
            ViewMode=ViewMode,
            visible_columns=lambda view_mode: [f"columns:{view_mode}"],
        ),
        "costflow.views.presenter": Presenter,
        "costflow.project_map": ProjectMap,
    }
    monkeypatch.setattr(
        legacy.importlib,
        "import_module",
        lambda name: modules[name],
    )
    monkeypatch.setattr(
        legacy,
        "_records_for_project",
        lambda context, project_id: [f"record:{project_id}"],
    )
    context = types.SimpleNamespace(
        engine="engine",
        cost_codes="cost-codes",
        project_resolver="project-resolver",
        vendors=["vendor"],
        contracts_by_row={"row": "contract"},
    )

    cells = legacy._legacy_supplier_view_amount_cells(
        context,
        project_id="S0014",
    )

    assert cells == [
        {"row_id": "supplier-v1", "metric": "split_amount", "value": "12.50"},
        {"row_id": "supplier-v2", "metric": "split_amount", "value": ""},
        {"row_id": "__totals__", "metric": "split_amount", "value": "12.50"},
    ]
    assert calls["build"][3]["vendor_resolver"].vendors == ["vendor"]
    assert calls["footer"] == (rows, ["columns:supplier"], "supplier")


def test_legacy_worker_amounts_use_exact_presenter_and_exclude_blank_add_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ViewMode:
        WORKER_ROSTER = "worker_roster"

    presenter = types.SimpleNamespace(
        build_rows=lambda *_args, **_kwargs: [
            types.SimpleNamespace(
                cells={"wk_applied_amount": "1,025.00"},
                raw_cells={"worker_id": "worker-1"},
            ),
            types.SimpleNamespace(
                cells={"wk_applied_amount": ""},
                raw_cells={"worker_id": "worker-2"},
            ),
            types.SimpleNamespace(cells={}, raw_cells={"worker_id": ""}),
        ]
    )
    modules = {
        "costflow.views.grid_columns": types.SimpleNamespace(ViewMode=ViewMode),
        "costflow.views.presenter": presenter,
    }
    monkeypatch.setattr(
        legacy.importlib,
        "import_module",
        lambda name: modules[name],
    )
    context = types.SimpleNamespace(
        records=["record"],
        engine="engine",
        cost_codes="cost-codes",
    )

    amounts = legacy._legacy_worker_presenter_amounts(
        context,
        worker_rows=[
            {"id": "worker-1", "worker_name": "Alpha", "labor_trade": ""},
            {"id": "worker-2", "worker_name": "Beta", "labor_trade": ""},
        ],
    )

    assert amounts == {"worker-1": "1025.00", "worker-2": ""}


def test_legacy_worker_amounts_follow_exact_presenter_hidden_blank_trade_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ViewMode:
        WORKER_ROSTER = "worker_roster"

    presenter = types.SimpleNamespace(
        build_rows=lambda *_args, **_kwargs: [
            types.SimpleNamespace(
                cells={"wk_applied_amount": "25.00"},
                raw_cells={"worker_id": "worker-trade"},
            ),
            types.SimpleNamespace(cells={}, raw_cells={"worker_id": ""}),
        ]
    )
    modules = {
        "costflow.views.grid_columns": types.SimpleNamespace(ViewMode=ViewMode),
        "costflow.views.presenter": presenter,
    }
    monkeypatch.setattr(
        legacy.importlib,
        "import_module",
        lambda name: modules[name],
    )
    context = types.SimpleNamespace(
        records=["record"],
        engine="engine",
        cost_codes="cost-codes",
    )

    amounts = legacy._legacy_worker_presenter_amounts(
        context,
        worker_rows=[
            {
                "id": "worker-empty",
                "worker_name": "Alpha",
                "labor_trade": "",
            },
            {
                "id": "worker-trade",
                "worker_name": "Alpha",
                "labor_trade": "Carpentry",
            },
        ],
    )

    assert amounts == {"worker-trade": "25.00"}


def test_legacy_view_scope_uses_only_project_bound_source_records() -> None:
    context = types.SimpleNamespace(
        records=[
            types.SimpleNamespace(record_id=1),
            types.SimpleNamespace(record_id=2),
            types.SimpleNamespace(record_id=3),
        ],
        engine=types.SimpleNamespace(
            all_rows={
                "one": types.SimpleNamespace(
                    row_id="one",
                    parent_row_id=None,
                    record_id=1,
                    level=0,
                    is_off_process=False,
                    recognized_project_id="project-1",
                ),
                "two": types.SimpleNamespace(
                    row_id="two",
                    parent_row_id=None,
                    record_id=2,
                    level=0,
                    is_off_process=False,
                    recognized_project_id="project-2",
                ),
                "three": types.SimpleNamespace(
                    row_id="three",
                    parent_row_id=None,
                    record_id=3,
                    level=3,
                    is_off_process=True,
                    recognized_project_id="project-1",
                ),
            }
        ),
    )

    records = legacy._records_for_project(context, project_id="project-1")

    assert [record.record_id for record in records] == [1]


def test_shared_canonical_view_projector_is_fixed_fourteen_view_contract() -> None:
    record = {
        "record_identity": "row-1",
        "project": "p-1",
        "cost_code": "03-10",
        "amount": "10",
        "contract_attribution": [],
        "split_result": [],
        "incurred_cost": "8",
        "paid_amount": "5",
        "pending_cost": "2",
        "dynamic_cost": "10",
        "remaining_unpaid": "5",
        "budget_overrun": "0",
        "deleted": False,
        "revision": 4,
    }

    views = build_reference_views([record], revision=4)

    assert set(views) == set(REQUIRED_VIEW_KEYS)
    assert all(payload["details"] == [record] for payload in views.values())
    assert all(payload["revision"] == "4" for payload in views.values())
    assert len({id(payload["details"]) for payload in views.values()}) == 1
    assert len({id(payload["summary"]) for payload in views.values()}) == 1


def test_cloud_view_oracle_installs_pg_results_without_current_resolver() -> None:
    source = inspect.getsource(legacy._cloud_view_worker) + inspect.getsource(
        legacy._install_cloud_projection_rows
    )

    assert "_apply_approved_name_authority" not in source
    assert "ProjectResolver" not in source
    assert 'recognized_project_id=str(raw.get("recognized_project_id")' in source
    assert "oracle.view_snapshot" in source


def test_cloud_view_worker_prepares_contract_index_before_projection_install(
    monkeypatch,
    tmp_path: Path,
) -> None:
    events: list[str] = []
    context = types.SimpleNamespace(
        db=types.SimpleNamespace(close=lambda: None),
        records=[],
    )
    oracle = types.SimpleNamespace(
        load_headless=lambda *_args, **_kwargs: context,
        view_snapshot=lambda *_args, **_kwargs: types.SimpleNamespace(
            cells={view: {} for view in ("flow", "cost_code", "supplier", "fee_category")}
        ),
    )
    artifact_path = tmp_path / "canonical.json"
    artifact_path.write_text('{"records":[]}', encoding="utf-8")
    projection_path = tmp_path / "projection.json"
    projection_path.write_text('{"rows":[{"row_id":"row-1"}]}', encoding="utf-8")
    output_path = tmp_path / "view-cells.json"

    monkeypatch.setattr(legacy, "_load_legacy_correctness_oracle", lambda _root: oracle)

    def reconcile(bound_context, _artifact):
        bound_context.ramp_identity_reconciled = True
        events.append("reconcile")

    def hydrate(bound_context, _artifact):
        if not getattr(bound_context, "ramp_identity_reconciled", False):
            raise ProducerInputError("legacy_canonical_record_key_set_mismatch")
        events.append("hydrate")

    def attach_contract_index(*_args, **_kwargs):
        events.append("attach_contract_index")

    def install_projection(*_args, **_kwargs):
        events.append("install_projection")

    monkeypatch.setattr(legacy, "_reconcile_legacy_ramp_snapshot", reconcile)
    monkeypatch.setattr(legacy, "_hydrate_records_from_canonical", hydrate)
    monkeypatch.setattr(legacy, "_attach_contract_alignment_index", attach_contract_index)
    monkeypatch.setattr(legacy, "_install_cloud_projection_rows", install_projection)
    monkeypatch.setattr(legacy, "_records_for_project", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        legacy,
        "_legacy_supplier_view_amount_cells",
        lambda *_args, **_kwargs: [{"row_id": "supplier-1", "metric": "split_amount", "value": 1}],
    )
    monkeypatch.setattr(
        legacy,
        "_legacy_widget_oracles",
        lambda *_args, **_kwargs: {"project_budget": {"schema_version": "fixture"}},
    )
    monkeypatch.setattr(
        legacy,
        "_legacy_cost_code_display_oracle",
        lambda *_args, **_kwargs: {"schema_version": "fixture"},
    )

    assert (
        legacy._cloud_view_worker(
            artifact_path=artifact_path,
            db_path=tmp_path / "oracle.sqlite",
            projection_path=projection_path,
            output=output_path,
            oracle_root=tmp_path,
            project_id="project-1",
        )
        == 0
    )
    assert events == [
        "reconcile",
        "hydrate",
        "attach_contract_index",
        "install_projection",
    ]
    assert json.loads(output_path.read_text(encoding="utf-8")) == {
        "view_amount_cells": {
            "cost_code": [],
            "fee_category": [],
            "flow": [],
            "supplier": [{"metric": "split_amount", "row_id": "supplier-1", "value": 1}],
        },
        "widget_oracles": {"project_budget": {"schema_version": "fixture"}},
        "cost_code_display_oracle": {"schema_version": "fixture"},
    }


def test_cloud_view_oracle_rejects_a_non_list_calculation_view(
    monkeypatch,
    tmp_path: Path,
) -> None:
    artifact_path = tmp_path / "canonical.json"
    artifact_path.write_text('{"records":[]}', encoding="utf-8")
    calculation_views = {view: [] for view in cloud._CALCULATION_VIEW_KEYS}
    calculation_views["flow"] = {"row_id": "malformed"}
    projection_rows = [
        {"row_id": "row-1", "split_amount": "1.25"},
        {"row_id": "row-2", "split_amount": "2.50"},
    ]

    def run(argv, **_kwargs):
        projection_path = Path(argv[argv.index("--projection") + 1])
        assert json.loads(projection_path.read_text(encoding="utf-8")) == {"rows": projection_rows}
        output_path = Path(argv[argv.index("--output") + 1])
        output_path.write_text(
            '{"view_amount_cells":{"cost_code":[],"fee_category":[],'
            '"flow":{"row_id":"malformed"},"supplier":[]},'
            '"widget_oracles":{},"cost_code_display_oracle":{}}',
            encoding="utf-8",
        )
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(
        cloud,
        "_bound_oracle_root",
        lambda *_args, **_kwargs: (
            tmp_path,
            {"profile_id": "calculation_2_2_0_p1"},
        ),
    )
    monkeypatch.setattr(cloud, "load_canonical_input", lambda *_args: None)
    monkeypatch.setattr(
        cloud,
        "copy_bound_sqlite_triplet",
        lambda _database, target: target.with_suffix(".sqlite"),
    )
    monkeypatch.setattr(cloud.subprocess, "run", run)
    monkeypatch.setattr(
        cloud.json,
        "dumps",
        lambda *_args, **_kwargs: pytest.fail("projection input must stream to disk"),
    )

    with pytest.raises(
        ProducerInputError,
        match="cloud_view_oracle_output_invalid",
    ):
        cloud._cloud_view_oracle_cells(
            producer={
                "canonical_raw": {
                    "path": str(artifact_path),
                    "sha256": hashlib.sha256(artifact_path.read_bytes()).hexdigest(),
                },
                "legacy_oracle_db": {"path": "unused"},
            },
            projection_rows=projection_rows,
            project_id="project-1",
        )


def test_cloud_semantic_view_cells_preserve_amount_metric_meaning() -> None:
    details = cloud._semantic_view_records(
        [
            {"row_id": "row-1", "metric": "subject_incurred_dynamic_cost", "value": 8},
            {"row_id": "row-1", "metric": "subject_dynamic_cost", "value": 10},
        ],
        revision=4,
    )

    assert details[0]["record_identity"] == "row-1:subject_incurred_dynamic_cost"
    assert details[0]["incurred_cost"] == "8"
    assert details[1]["dynamic_cost"] == "10"
    assert all(set(row) == set(SEMANTIC_COMPARISON_FIELDS) for row in details)


def test_cloud_ramp_projection_identity_rebinds_leaf_and_parent_to_record_id() -> None:
    record_key = "ramp:txn:canonical"
    record_id = record_id_for_key(record_key)
    rows = [
        {
            "source_key": "ramp",
            "record_key": record_key,
            "record_id": record_id,
            "row_id": "8996688038396347949-L1",
            "parent_row_id": None,
        },
        {
            "source_key": "ramp",
            "record_key": record_key,
            "record_id": record_id,
            "row_id": "8996688038396347949-L3-1",
            "parent_row_id": "8996688038396347949-L1",
        },
    ]

    rebound = cloud._rebind_ramp_projection_identities(rows)

    assert [row["row_id"] for row in rebound] == [
        f"{record_id}-L1",
        f"{record_id}-L3-1",
    ]
    assert rebound[1]["parent_row_id"] == f"{record_id}-L1"
    assert all(row["record_id"] == record_id for row in rebound)

    downstream = cloud._semantic_view_records(
        [
            {
                "row_id": rebound[1]["row_id"],
                "metric": "split_amount",
                "value": "90.51",
            }
        ],
        revision=2,
    )
    assert downstream[0]["record_identity"] == f"{record_id}-L3-1:split_amount"

    mismatched = [dict(rows[0], record_id=record_id + 1)]
    with pytest.raises(
        ProducerInputError,
        match="cloud_ramp_projection_record_identity_mismatch",
    ):
        cloud._rebind_ramp_projection_identities(mismatched)


def test_cloud_semantic_view_footer_uses_canonical_semantic_records() -> None:
    footer = cloud._semantic_view_footer(
        [
            {"row_id": "__totals__", "metric": "flow_amount", "value": "4,543,328.62"},
            {"row_id": "__totals__", "metric": "split_amount", "value": "4,542,043.10"},
        ],
        revision=2,
    )

    assert [row["record_identity"] for row in footer] == [
        "__totals__:flow_amount",
        "__totals__:split_amount",
    ]
    assert [row["amount"] for row in footer] == ["4543328.62", "4542043.1"]
    assert all(set(row) == set(SEMANTIC_COMPARISON_FIELDS) for row in footer)


def test_cloud_semantic_views_bind_2_2_0_finance_baseline_and_actual_contracts(
    monkeypatch,
) -> None:
    source_record = {
        "record_identity": "source:row-1",
        "project": ["project-1"],
        "cost_code": ["03-10"],
        "amount": "10",
        "contract_attribution": [],
        "split_result": [],
        "incurred_cost": "0",
        "paid_amount": "0",
        "pending_cost": "0",
        "dynamic_cost": "0",
        "remaining_unpaid": "0",
        "budget_overrun": "0",
        "deleted": False,
        "revision": 4,
    }
    financial_contract = {
        "schema_version": "financial_contract.v1",
        "currency": "USD",
        "scope": {
            "scope_key": "project-1",
            "project_ids": ["project-1"],
        },
        "project_count": 1,
        "project_revisions": {"project-1": 4},
        "metrics": {
            "budget_amount": 20_000.0,
            "dynamic_cost": 20_000.0,
            "incurred_cost": 17_500.0,
            "paid_amount": 14_000.0,
            "pending_cost": 2_500.0,
            "budget_overrun": 0.0,
            "budget_surplus": 0.0,
            "remaining_unpaid": 6_000.0,
        },
    }
    financial_identity = {
        key: financial_contract[key]
        for key in (
            "schema_version",
            "currency",
            "scope",
            "project_count",
            "project_revisions",
            "metrics",
        )
    }
    financial_contract["content_hash"] = cloud.canonical_hash(financial_identity)
    financial_contract["revision"] = (
        "financial:" + cloud.canonical_hash(financial_contract["project_revisions"])[:24]
    )
    cost_summary_response = {
        "payload": {
            "rows": [
                {
                    "row_key": "project-1",
                    "values": {
                        "summary_project_id": "project-1",
                        "summary_incurred_cost": 17_500,
                        "summary_paid_amount": 14_000,
                        "summary_pending_cost": 2_500,
                        "summary_dynamic_cost": 20_000,
                        "summary_remaining_payment": 6_000,
                        "summary_budget_overrun": 0,
                    },
                }
            ],
            "presentation": {
                "kind": "cost_summary",
                "metadata": {"financial_contract": financial_contract},
            },
        }
    }
    monkeypatch.setattr(
        cloud,
        "_semantic_records_from_cloud_pg",
        lambda _pg: [source_record],
    )
    monkeypatch.setattr(
        cloud,
        "_project_budget_view_evidence",
        lambda _response: {
            "details": [source_record],
            "summary": {"record_count": 1},
            "revision": "4",
            "content_hash": "project-budget-hash",
        },
    )
    monkeypatch.setattr(
        cloud,
        "_bind_widget_oracles",
        lambda views, _receipts, **_kwargs: views["metrics"].update(
            {"widget_oracle": {"bound": True}}
        ),
    )
    monkeypatch.setattr(
        cloud,
        "_bind_cost_code_display_oracle",
        lambda view, _receipt, **_kwargs: view.update({"display_oracle": {"bound": True}}),
    )
    native_details = {
        "supplier": [
            {
                **source_record,
                "record_identity": "supplier-V-1:split_amount",
                "amount": "10",
            }
        ],
        "payment": [
            {
                **source_record,
                "record_identity": "payment:project-1\x1f01-00-0000\x1f2026-07-01",
                "amount": "25",
                "paid_amount": "25",
                "split_result": {"payment_amount": 25},
            }
        ],
        "metrics": [
            {
                **source_record,
                "record_identity": "metrics:project-1",
                "amount": "20000",
                "dynamic_cost": "20000",
                "split_result": {"budget_unit_metric": 100},
            }
        ],
        "cost_report": [
            {
                **source_record,
                "record_identity": "cost_report:snapshot-1",
                "amount": "20000",
                "dynamic_cost": "20000",
                "split_result": {"id": "snapshot-1"},
            }
        ],
        "off_process_cost": [
            {
                **source_record,
                "record_identity": "off-process-1",
                "amount": "300",
                "paid_amount": "125",
                "split_result": {"cost_item": "Permit"},
            }
        ],
    }

    def rebuild_native(view_key, _actual_view):
        details = native_details[view_key]
        footer = (
            {"amount": "300", "paid_amount": "125"}
            if view_key == "off_process_cost"
            else dict(financial_contract["metrics"])
        )
        return {
            "details": details,
            "footer": footer,
            "summary": {"record_count": len(details), **footer},
            "widget": {},
        }

    monkeypatch.setattr(cloud, "rebuild_actual_view_surface", rebuild_native)
    oracle_cells = {
        view: [
            {"row_id": f"{view}-1", "metric": "split_amount", "value": 10},
            {"row_id": "__totals__", "metric": "split_amount", "value": 10},
        ]
        for view in cloud._CALCULATION_VIEW_KEYS
    }
    master_fixture_records = {
        "import.project_master.v1": [
            cloud.semantic_record_from_input(
                {
                    "record_identity": "project-master-1",
                    "project": "project-master-1",
                    "split_result": {"project_name": "Master Project"},
                },
                revision=4,
            )
        ],
        "import.cost_code_dict.v1": [
            cloud.semantic_record_from_input(
                {
                    "record_identity": "03-10",
                    "cost_code": "03-10",
                    "split_result": {"description": "Concrete"},
                },
                revision=4,
            )
        ],
        "import.contract_ledger.v1": [
            cloud.semantic_record_from_input(
                {
                    "record_identity": "contract-1",
                    "amount": 15,
                    "project": "project-1",
                    "contract_attribution": ["contract-1"],
                    "split_result": {"contract": {"id": "contract-1"}, "lines": []},
                },
                revision=4,
            ),
            cloud.semantic_record_from_input(
                {
                    "record_identity": "contract-other-project",
                    "amount": 20,
                    "project": "project-2",
                    "contract_attribution": ["contract-other-project"],
                    "split_result": {
                        "contract": {"id": "contract-other-project"},
                        "lines": [],
                    },
                },
                revision=4,
            ),
        ],
        "import.worker_roster.v1": [
            cloud.semantic_record_from_input(
                {
                    "record_identity": "worker-1",
                    "split_result": {"worker_name": "Worker"},
                },
                revision=4,
            )
        ],
    }

    views = cloud._semantic_cloud_views(
        pg={},
        raw_views={
            "project_budget": {},
        },
        runtime_views={
            **{view: cost_summary_response for view in cloud._FINANCE_VIEW_KEYS},
        },
        actual_views={
            view: {"native_view": view}
            for view in (
                "supplier",
                "payment",
                "metrics",
                "cost_report",
                "off_process_cost",
            )
        },
        oracle_bundle={
            "view_amount_cells": oracle_cells,
            "widget_oracles": {"fixture": True},
            "cost_code_display_oracle": {"fixture": True},
            "calculation_identity": {
                "profile_id": "calculation_2_2_0_p1",
                "commit": "2" * 40,
                "tree": "3" * 40,
            },
            "calculation_root": str(Path(__file__).resolve().parents[1]),
        },
        master_fixture_records=master_fixture_records,
        project_id="project-1",
    )

    assert set(views) == set(REQUIRED_VIEW_KEYS)
    assert all(
        set(views[view]["details"][0]) == set(SEMANTIC_COMPARISON_FIELDS)
        for view in cloud._CALCULATION_VIEW_KEYS
    )
    assert views["cost_summary"]["details"][0]["record_identity"] == ("cost_summary:project-1")
    assert views["payment"]["details"][0]["record_identity"] == (
        "payment:project-1\x1f01-00-0000\x1f2026-07-01"
    )
    assert views["metrics"]["details"][0]["record_identity"] == "metrics:project-1"
    assert views["cost_report"]["details"][0]["record_identity"] == ("cost_report:snapshot-1")
    assert views["off_process_cost"]["details"][0]["record_identity"] == ("off-process-1")
    assert views["project_info"]["details"][0]["record_identity"] == "project-master-1"
    assert views["cost_code_dict"]["details"][0]["record_identity"] == "03-10"
    assert views["contract_ledger"]["details"][0]["record_identity"] == "contract-1"
    assert views["contract_ledger"]["footer"] == {"amount": "15"}
    assert views["worker_roster"]["details"][0]["record_identity"] == "worker-1"
    assert views["metrics"]["widget_oracle"] == {"bound": True}
    assert views["cost_code"]["display_oracle"] == {"bound": True}
    assert len({views[view]["content_hash"] for view in cloud._FINANCE_VIEW_KEYS}) == len(
        cloud._FINANCE_VIEW_KEYS
    )


def test_legacy_contract_ledger_view_uses_the_runtime_project_scope() -> None:
    records = {
        "import.contract_ledger.v1": [
            {"record_identity": "contract-a", "project": "S0014"},
            {"record_identity": "contract-b", "project": "S0015"},
        ],
        "import.project_master.v1": [
            {"record_identity": "S0014", "project": "S0014"},
            {"record_identity": "S0015", "project": "S0015"},
        ],
    }

    assert legacy._fixture_view_records_for_runtime_scope(
        records,
        fixture_id="import.contract_ledger.v1",
        view_key="contract_ledger",
        project_id="S0014",
    ) == [{"record_identity": "contract-a", "project": "S0014"}]
    assert (
        legacy._fixture_view_records_for_runtime_scope(
            records,
            fixture_id="import.project_master.v1",
            view_key="project_info",
            project_id="S0014",
        )
        == records["import.project_master.v1"]
    )


def test_legacy_cost_report_runtime_semantics_uses_native_snapshot_identity() -> None:
    snapshot = {
        "row_key": "snapshot-1",
        "id": "snapshot-1",
        "project_id": "project-1",
        "label": "July",
        "snapshot_json": '{"rows":[]}',
        "budget_version_id": "budget-1",
        "author": "tester",
        "total_budget": 100,
        "total_dynamic": 75,
        "created_at": "2026-07-19T00:00:00Z",
        "updated_at": "2026-07-19T00:00:00Z",
        "revision": 9,
        "project_name": "Project",
    }

    rows = legacy._legacy_cost_report_runtime_semantics(
        {"payload": {"snapshots": [snapshot]}},
        project_id="project-1",
    )

    assert rows == [
        {
            "record_identity": "cost_report:snapshot-1",
            "project": "project-1",
            "amount": 75,
            "dynamic_cost": 75,
            "split_result": {
                key: snapshot[key]
                for key in (
                    "id",
                    "project_id",
                    "label",
                    "snapshot_json",
                    "budget_version_id",
                    "author",
                    "total_budget",
                    "total_dynamic",
                    "created_at",
                    "updated_at",
                    "revision",
                    "project_name",
                )
            },
        }
    ]


def test_cost_report_oracle_fixture_uses_exact_builder_and_stable_identity(
    monkeypatch,
) -> None:
    calls = []

    class _SnapshotDao:
        def __init__(self, _db):
            pass

        @staticmethod
        def list_snapshots(_org_id, *, project_id):
            assert project_id == "project-1"
            return []

    class _BudgetDao:
        def __init__(self, _db):
            pass

        @staticmethod
        def current_for_project(_org_id, project_id):
            assert project_id == "project-1"
            return {"version_id": "budget-1"}

    class _Db:
        @staticmethod
        def execute(sql, params):
            calls.append((sql, params))

    def build_cost_snapshot(*args):
        assert args[0] == "project-1"
        assert args[1] == "Project"
        assert args[2] == {"01-00-0000": {"dynamic": 75}}
        assert args[4:] == (
            "budget-1",
            "semantic-parity-oracle",
            "costflow.semantic_parity.cost_report.v1",
        )
        return {
            "project_id": "project-1",
            "totals": {"budget": 100, "dynamic": 75},
        }

    modules = {
        "costflow.db": types.SimpleNamespace(
            CostSnapshotDAO=_SnapshotDao,
            ProjectBudgetVersionDAO=_BudgetDao,
        ),
        "costflow.services.cost_snapshot": types.SimpleNamespace(
            build_cost_snapshot=build_cost_snapshot
        ),
    }
    monkeypatch.setattr(
        legacy.importlib,
        "import_module",
        lambda name: modules[name],
    )

    legacy._materialize_cost_report_oracle_fixture(
        types.SimpleNamespace(db=_Db()),
        project_id="project-1",
        project_row={"project_name": "Project"},
        subject_amounts={"01-00-0000": {"dynamic": 75}},
    )

    assert len(calls) == 1
    params = calls[0][1]
    assert (
        params[0]
        == hashlib.sha256(
            b"costflow.semantic_parity.cost_report.v1\0"
            b"project-1\0"
            b'{"project_id":"project-1","totals":{"budget":100,"dynamic":75}}'
        ).hexdigest()[:32]
    )
    assert params[1:4] == ("local", "project-1", "")
    assert params[7:9] == (100, 75)


def test_contract_display_accepts_exact_2_2_0_multiline_scope_metadata() -> None:
    result = legacy._display_contract_lines(
        scope_text="Contract A　　合同金额 100.00\n供应商 Vendor A　承包方式 Fixed",
        amount_text="100.00 / 25.00",
    )

    assert result["scope_lines"] == [
        "Contract A　　合同金额 100.00",
        "供应商 Vendor A　承包方式 Fixed",
    ]
    assert result["amount_lines"] == [
        {
            "ordinal": 1,
            "contract_amount": "100.00",
            "paid_amount": "25.00",
            "display": "100.00 / 25.00",
        }
    ]


def test_exact_2_2_0_off_process_fixture_allows_absent_later_payment_table() -> None:
    class _Db:
        @staticmethod
        def fetchall(sql, params=()):
            assert sql == "pragma table_info(cloud_off_process_payments)"
            assert params == ()
            return []

    assert legacy._legacy_off_process_paid_by_parent(_Db()) == {}


def test_rule_oracle_sources_record_baseline_and_approved_overrides() -> None:
    assert legacy._oracle_source("finance.six_metrics") == "approved_2_2_2_override"
    assert legacy._oracle_source("ai.result_writeback") == "calculation_2_2_0_p1"
    assert legacy._oracle_source("recognition.project") == "recognition_2_1_27"


def test_fixture_oracle_sources_follow_their_actual_reference_path() -> None:
    view_sources = {
        "supplier": {"details": {"oracle_profile": "calculation_2_2_0_p1"}},
        "off_process_cost": {"details": {"oracle_profile": "approved_2_2_2_override"}},
    }

    assert (
        legacy._fixture_oracle_source(
            "recognition.vendor.v1",
            ("view_details", "supplier"),
            view_sources,
        )
        == "recognition_2_1_27"
    )
    assert (
        legacy._fixture_oracle_source(
            "import.vendor_master.v1",
            ("view_details", "supplier"),
            view_sources,
        )
        == "calculation_2_2_0_p1"
    )
    assert (
        legacy._fixture_oracle_source(
            "finance.off_process_parent_child.v1",
            ("view_details", "off_process_cost"),
            view_sources,
        )
        == "approved_2_2_2_override"
    )
    assert (
        legacy._fixture_oracle_source(
            "contract.attribution.v1",
            ("operation", "contract_attribution"),
            view_sources,
        )
        == "calculation_2_2_0_p1"
    )
