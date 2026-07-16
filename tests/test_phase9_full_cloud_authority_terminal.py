from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from business_api.jobs import KNOWN_JOB_TYPES
from business_api.postgres_mutations import MUTATION_HANDLERS
from business_api.semantic_parity_producers import CLOUD_VIEW_PATHS
from costflow.services.business_api_source_imports import (
    BUSINESS_FILE_IMPORT_TYPES,
    SOURCE_FILE_IMPORT_TYPES,
)
from scripts import phase9_full_cloud_authority_terminal as authority
from scripts.phase9_full_cloud_authority_terminal import (
    JOB_RECEIPT_SCHEMA,
    RECEIPT_SCHEMA,
    SCHEMA,
    RealPostgres,
    RealUiDriver,
    TerminalExecutionError,
    TerminalInputError,
    _job_rows_from_actual_receipts,
    _scope_off_process_payload,
    _validate_authority_trace,
    _view_receipts,
    load_scenario,
    run_terminal,
    source_contract,
    unresolved_contract,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _scenario(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict]:
    fixture = tmp_path / "fixture.csv"
    fixture.write_text("id,amount\n1,1\n", encoding="utf-8")
    archive = tmp_path / "source.tar"
    archive.write_bytes(b"bound-source")
    contract = source_contract()
    raw = {
        "schema": SCHEMA,
        "binding": {
            "commit": "a" * 40,
            "tree": "b" * 40,
            "source_archive": str(archive),
            "source_archive_sha256": _sha256(archive),
        },
        "runtime": {
            "api_url": "http://127.0.0.1:8765",
            "dsn_env": "AUTHORITY_TEST_DSN",
            "token_a_env": "AUTHORITY_TOKEN_A",
            "token_b_env": "AUTHORITY_TOKEN_B",
            "token_denied_env": "AUTHORITY_TOKEN_DENIED",
            "sessions": {"a": "session-a", "b": "session-b", "denied": "session-denied"},
            "project_id": "project-1",
        },
        "imports": [
            {"import_type": identity, "file": str(fixture), "sha256": _sha256(fixture)}
            for identity in contract["imports"]
        ],
        "mutations": [
            {**identity, "request": dict(identity)} for identity in contract["mutations"]
        ],
        "jobs": [
            {"job_type": identity, "request": {"job_type": identity}}
            for identity in contract["jobs"]
        ],
        "ui_driver": ["python", "driver.py"],
    }
    monkeypatch.setenv("AUTHORITY_TEST_DSN", "postgresql://u:p@127.0.0.1/costflow_staging_gate")
    monkeypatch.setenv("AUTHORITY_TOKEN_A", "token-a")
    monkeypatch.setenv("AUTHORITY_TOKEN_B", "token-b")
    monkeypatch.setenv("AUTHORITY_TOKEN_DENIED", "token-denied")
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path, raw


def test_source_contract_is_derived_from_shipping_registries() -> None:
    contract = source_contract()

    assert contract["imports"] == sorted(
        set(SOURCE_FILE_IMPORT_TYPES.values()) | BUSINESS_FILE_IMPORT_TYPES
    )
    assert contract["mutations"] == [
        {"operation": operation, "entity_type": entity_type}
        for operation, entity_type in sorted(MUTATION_HANDLERS)
    ]
    assert contract["jobs"] == sorted(KNOWN_JOB_TYPES)
    assert contract["views"] == sorted(CLOUD_VIEW_PATHS)
    assert contract["cardinality"] == {"imports": 11, "mutations": 63, "jobs": 10, "views": 14}
    assert contract["currency_authority"] == "USD"


def test_project_bearing_terminal_views_bind_the_same_project_scope_as_direct_pg() -> None:
    project_scoped = {
        "contract_ledger",
        "cost_code",
        "cost_report",
        "cost_summary",
        "fee_category",
        "flow",
        "metrics",
        "off_process_cost",
        "payment",
        "supplier",
    }

    assert all("project_ids={project_id}" in CLOUD_VIEW_PATHS[key] for key in project_scoped)


def test_unresolved_contract_covers_every_identity_without_claiming_pass() -> None:
    payload = unresolved_contract(reason="payload_semantics_unavailable")

    assert payload["ready"] is False
    assert payload["terminal_status"] == "unresolved"
    assert {row["import_type"] for row in payload["receipts"]["imports"]} == set(
        source_contract()["imports"]
    )
    assert len(payload["receipts"]["mutations"]) == 63
    assert len(payload["receipts"]["jobs"]) == 10
    assert len(payload["receipts"]["views"]) == 14
    assert all(
        row["classification"] == "UNRESOLVED"
        for rows in payload["receipts"].values()
        for row in rows
    )


def test_scenario_requires_exact_matrix_and_loopback_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, raw = _scenario(tmp_path, monkeypatch)
    assert len(load_scenario(path).mutations) == 63

    raw["runtime"]["api_url"] = "https://api.costflowx.com"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(TerminalInputError, match="authority_target_not_loopback"):
        load_scenario(path)


def test_real_postgres_accepts_terminal_disposable_prefixes_and_redacts_rejections() -> None:
    semantic = RealPostgres(
        "postgresql://runner:canary-view-dsn-secret@127.0.0.1:55432/costflow_semantic_exact_h"
    )
    assert semantic.dsn.endswith("/costflow_semantic_exact_h")

    with pytest.raises(TerminalInputError) as captured:
        RealPostgres("postgresql://runner:canary-view-dsn-secret@127.0.0.1:55432/production")
    assert str(captured.value) == "authority_database_not_disposable_staging"
    assert "canary-view-dsn-secret" not in str(captured.value)


def test_full_terminal_scenario_accepts_isolated_semantic_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _ = _scenario(tmp_path, monkeypatch)
    monkeypatch.setenv(
        "AUTHORITY_TEST_DSN",
        "postgresql://runner:canary-semantic-secret@127.0.0.1:55432/costflow_semantic_exact_h",
    )

    scenario = load_scenario(path)

    assert scenario.dsn.endswith("/costflow_semantic_exact_h")
    assert "canary-semantic-secret" not in repr(scenario.binding)


def test_scenario_fails_closed_when_one_source_contract_identity_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, raw = _scenario(tmp_path, monkeypatch)
    raw["jobs"].pop()
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(TerminalInputError, match="job_fixture_matrix_mismatch"):
        load_scenario(path)


@pytest.mark.parametrize(
    "self_reported_key",
    ["passed", "postgres_roundtrip", "same_revision", "retry_verified"],
)
def test_scenario_rejects_caller_self_reported_results(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    self_reported_key: str,
) -> None:
    path, raw = _scenario(tmp_path, monkeypatch)
    raw["mutations"][0][self_reported_key] = True
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(TerminalInputError, match="caller_result_field_forbidden"):
        load_scenario(path)


def test_real_ui_driver_dispatches_exact_action_and_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = tmp_path / "scenario.json"
    scenario.write_text("{}", encoding="utf-8")
    captured: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        captured.append(command)
        output = Path(command[command.index("--output") + 1])
        output.write_text(
            json.dumps(
                {
                    "schema": RECEIPT_SCHEMA,
                    "import_type": "source_ramp",
                    "events": [
                        {"event": "preview_ready"},
                        {"event": "confirm_submitted"},
                        {"event": "confirmed"},
                    ],
                    "run_id": "run-1",
                    "source_batch_id": "batch-1",
                    "source_key": "ramp",
                    "operation_id": "operation-1",
                    "revision": 1,
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    driver = RealUiDriver(("python", "driver.py"), scenario_path=scenario, work_dir=tmp_path)

    receipt = driver.import_file({"import_type": "source_ramp"})

    assert receipt["source_batch_id"] == "batch-1"
    assert captured == [
        [
            "python",
            "driver.py",
            "--action",
            "import",
            "--identity",
            "source_ramp",
            "--scenario",
            str(scenario),
            "--output",
            str(tmp_path / "ui-import-66558a59a09fa1d5.json"),
        ]
    ]


def test_real_postgres_verifies_business_import_by_audit_identity(monkeypatch) -> None:
    postgres = object.__new__(RealPostgres)
    captured = {}

    def one(query, params):
        captured["query"] = query
        captured["params"] = params
        return {
            "audit_id": "audit-1",
            "operation_id": "operation-1",
            "entity_type": "vendor_master",
            "entity_id": "vendor_master",
            "revision": 3,
        }

    monkeypatch.setattr(postgres, "_one", one)
    receipt = {
        "import_type": "vendor_master",
        "audit_id": "audit-1",
        "operation_id": "operation-1",
        "entity_type": "vendor_master",
        "revision": 3,
    }

    assert postgres.verify_import(receipt)["audit_id"] == "audit-1"
    assert "business_mutations" in captured["query"]
    assert captured["params"] == ("audit-1",)


def test_real_postgres_verifies_source_import_against_collection_revision(monkeypatch) -> None:
    postgres = object.__new__(RealPostgres)
    captured = {}

    def one(query, params):
        captured["query"] = query
        captured["params"] = params
        return {
            "source_batch_id": "batch-1",
            "source_key": "ramp",
            "rows_imported": 2,
            "batch_revision": 1,
            "source_revision": 3,
        }

    monkeypatch.setattr(postgres, "_one", one)
    receipt = {
        "import_type": "source_ramp",
        "source_batch_id": "batch-1",
        "source_key": "ramp",
        "revision": 3,
    }

    assert postgres.verify_import(receipt)["source_revision"] == 3
    assert "business_revisions" in captured["query"]
    assert "source_rows:" in captured["query"]
    assert captured["params"] == ("batch-1",)


def test_off_process_direct_readback_uses_same_explicit_project_scope_as_api() -> None:
    payload = {
        "rows": [
            {"off_process_cost_id": "in-scope", "project_id": "project-1"},
            {"off_process_cost_id": "other", "project_id": "project-2"},
            {"off_process_cost_id": "unassigned", "project_id": ""},
        ]
    }

    assert _scope_off_process_payload(payload, project_id="project-1") == {
        "rows": [{"off_process_cost_id": "in-scope", "project_id": "project-1"}]
    }
    assert len(payload["rows"]) == 3


def _authority_trace() -> list[dict]:
    content_hash = "c" * 64
    return [
        {"event": "authority_trace_started"},
        {
            "event": "authority_counter_snapshot",
            "counters": {
                "shared_business_reads": 0,
                "shared_business_writes": 0,
                "fallbacks": 0,
                "outbox_rows": 0,
                "shared_compute": 0,
                "offline_old_data_displayed": 0,
                "offline_edit_enabled": False,
                "sqlite_write_guard": True,
            },
        },
        {
            "event": "client_snapshot",
            "context": "host",
            "account_id": "account-a",
            "cache_id": "cache-a",
            "scope": "project-1",
            "revision": "revision-1",
            "content_hash": content_hash,
        },
        {
            "event": "client_snapshot",
            "context": "windows_sandbox",
            "account_id": "account-b",
            "cache_id": "cache-b",
            "scope": "project-1",
            "revision": "revision-1",
            "content_hash": content_hash,
        },
        {
            "event": "sse_delivery",
            "event_id": "event-1",
            "source_revision": "revision-1",
            "target_revision": "revision-1",
            "source_hash": content_hash,
            "target_hash": content_hash,
        },
        {
            "event": "last_event_id_reconnect",
            "requested_last_event_id": "event-1",
            "first_replayed_event_id": "event-2",
        },
        {
            "event": "missed_event_recovery",
            "stale_hash": "d" * 64,
            "authoritative_hash": content_hash,
            "recovered_hash": content_hash,
        },
        {"event": "authority_trace_finished"},
    ]


def test_authority_trace_requires_explicit_zero_counter_schema() -> None:
    trace = _authority_trace()
    dual, local = _validate_authority_trace(trace)
    assert dual["same_revision"] is True
    assert local["shared_business_reads"] == 0

    trace_without_counters = [
        row for row in trace if row.get("event") != "authority_counter_snapshot"
    ]
    with pytest.raises(TerminalExecutionError, match="authority_trace_event_count"):
        _validate_authority_trace(trace_without_counters)

    forged = _authority_trace()
    forged[1]["counters"]["shared_business_reads"] = 1
    with pytest.raises(TerminalExecutionError, match="local_authority_counter_nonzero"):
        _validate_authority_trace(forged)


def test_view_matrix_rejects_api_revision_not_bound_to_postgres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario_path, _ = _scenario(tmp_path, monkeypatch)
    scenario = load_scenario(scenario_path)

    class Http:
        def request(self, *args: object, **kwargs: object) -> tuple[int, dict]:
            return 200, {
                "read_model": "cost_summary",
                "snapshot_version": "api-revision",
                "generated_at": "2026-01-01T00:00:00Z",
                "scope": {},
                "payload": {"rows": []},
            }

    class Postgres:
        def verify_view(self, **kwargs: object) -> dict:
            return {"snapshot_version": "pg-revision", "content_hash": "e" * 64}

    with pytest.raises(TerminalExecutionError, match="view_revision_hash_missing"):
        _view_receipts(Http(), Postgres(), scenario)  # type: ignore[arg-type]


def _actual_job_receipt(job_type: str) -> dict[str, object]:
    return {
        "job_type": job_type,
        "passed": True,
        "success": {
            "job_id": f"success-{job_type}",
            "status": "succeeded",
            "attempts": 1,
            "output_revision": 7,
            "lease_verified": True,
            "audit_verified": True,
        },
        "fault_probe": {
            "job_id": f"fault-{job_type}",
            "attempts": 3,
            "max_attempts": 3,
            "retry_verified": True,
            "dead_letter_verified": True,
            "lease_receipts": [
                {"attempt": attempt, "status": "running", "lease_verified": True}
                for attempt in range(1, 4)
            ],
            "durable_states": [
                {"attempt": 1, "status": "failed", "last_error_verified": True},
                {"attempt": 2, "status": "failed", "last_error_verified": True},
                {"attempt": 3, "status": "dead", "last_error_verified": True},
            ],
        },
    }


def _actual_job_payload(*, binding: dict[str, str]) -> dict[str, object]:
    from scripts.phase9_authority_job_receipts import verify_job_matrix

    rows = [_actual_job_receipt(job_type) for job_type in sorted(KNOWN_JOB_TYPES)]
    return {
        "schema": JOB_RECEIPT_SCHEMA,
        "binding": binding,
        "summary": verify_job_matrix(rows),
        "receipts": rows,
    }


def test_terminal_consumes_all_ten_real_job_receipts_without_synthetic_unresolved() -> None:
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_sha256": "c" * 64,
    }

    rows = _job_rows_from_actual_receipts(
        _actual_job_payload(binding=binding),
        binding=binding,
        expected_jobs=sorted(KNOWN_JOB_TYPES),
    )

    assert len(rows) == 10
    assert {row["job_type"] for row in rows} == set(KNOWN_JOB_TYPES)
    assert all(
        row["passed"]
        and row["matrix_ready"]
        and row["postgres_roundtrip"]
        and row["lease"]
        and row["retry_verified"]
        and row["dead_letter_verified"]
        and row["output_revision"]
        for row in rows
    )
    assert "UNRESOLVED" not in json.dumps(rows, sort_keys=True)


def test_full_terminal_uses_real_job_collector_without_changing_import_or_mutation_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario_path, _ = _scenario(tmp_path, monkeypatch)
    scenario = load_scenario(scenario_path)
    job_payload = _actual_job_payload(binding=scenario.binding)
    calls: list[str] = []

    def collect(actual_scenario, _http, *, run_id):
        assert actual_scenario is scenario
        calls.append(run_id)
        return job_payload

    def mutations(actual_scenario, _http, *, authority_trace, run_id):
        assert actual_scenario is scenario
        assert authority_trace == _authority_trace()
        return {
            "mutations": [
                {
                    "operation": fixture["operation"],
                    "entity_type": fixture["entity_type"],
                    "status": "passed",
                    "receipt": {
                        "audit_id": f"audit-{fixture['operation']}-{fixture['entity_type']}",
                        "operation_id": run_id,
                        "revision": 1,
                        "content_hash": "a" * 64,
                    },
                }
                for fixture in scenario.mutations
            ]
        }

    class Postgres:
        def verify_import(self, receipt):
            return {"revision": receipt["revision"]}

        def verify_mutation(self, receipt):
            return {"authoritative_result": {"revision": receipt["revision"]}}

        def verify_job(self, _receipt):
            raise AssertionError("success-only terminal job path must not run")

    class Ui:
        def import_file(self, row):
            return {
                "import_type": row["import_type"],
                "revision": 1,
                "second_client_revision": 1,
            }

        def authority_trace(self):
            return _authority_trace()

    monkeypatch.setattr(authority, "_collect_real_job_receipts", collect)
    monkeypatch.setattr(authority, "_collect_real_mutation_receipts", mutations)
    monkeypatch.setattr(
        authority,
        "_view_receipts",
        lambda *_args: [
            {"view_key": view_key, "passed": True} for view_key in sorted(CLOUD_VIEW_PATHS)
        ],
    )

    result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal",
        http=object(),
        postgres=Postgres(),
        ui=Ui(),
    )

    section = result["sections"]["typed_mutations_jobs"]
    assert result["ready"] is True
    assert len(result["sections"]["imports"]["matrix"]) == 11
    assert len(section["mutations"]) == 63
    assert len(section["jobs"]) == 10
    assert all(row["passed"] for row in section["jobs"])
    assert len(calls) == 1


def test_full_terminal_preserves_complete_mutation_red_batch_and_runs_other_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario_path, _ = _scenario(tmp_path, monkeypatch)
    scenario = load_scenario(scenario_path)
    job_payload = _actual_job_payload(binding=scenario.binding)
    mutation_rows = [
        {
            "operation": fixture["operation"],
            "entity_type": fixture["entity_type"],
            "status": "passed",
        }
        for fixture in scenario.mutations
    ]
    mutation_rows[0].update(status="failed", error="first_root")
    mutation_rows[-1].update(status="failed", error="last_root")

    class Postgres:
        def verify_import(self, receipt):
            return {"revision": receipt["revision"]}

    class Ui:
        def import_file(self, row):
            return {
                "import_type": row["import_type"],
                "revision": 1,
                "second_client_revision": 1,
            }

        def authority_trace(self):
            return _authority_trace()

    monkeypatch.setattr(
        authority,
        "_collect_real_mutation_receipts",
        lambda *_args, **_kwargs: {"mutations": mutation_rows},
    )
    monkeypatch.setattr(
        authority,
        "_collect_real_job_receipts",
        lambda *_args, **_kwargs: job_payload,
    )
    monkeypatch.setattr(
        authority,
        "_view_receipts",
        lambda *_args: [
            {"view_key": view_key, "passed": True} for view_key in sorted(CLOUD_VIEW_PATHS)
        ],
    )

    result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal-red",
        http=object(),
        postgres=Postgres(),
        ui=Ui(),
    )

    assert result["ready"] is False
    assert result["sections"]["imports"]["passed"] is True
    typed = result["sections"]["typed_mutations_jobs"]
    assert len(typed["mutations"]) == 63
    assert sum(not row["passed"] for row in typed["mutations"]) == 2
    assert len(typed["jobs"]) == 10
    assert result["sections"]["views"]["passed"] is True
    assert any("first_root" in failure for failure in result["blocking_failures"])
    assert any("last_root" in failure for failure in result["blocking_failures"])


def test_terminal_job_receipts_fail_closed_without_losing_the_complete_batch() -> None:
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_sha256": "c" * 64,
    }
    payload = _actual_job_payload(binding=binding)
    failed = payload["receipts"][0]
    failed["fault_probe"]["attempts"] = 2
    from scripts.phase9_authority_job_receipts import verify_job_matrix

    payload["summary"] = verify_job_matrix(payload["receipts"])

    rows = _job_rows_from_actual_receipts(
        payload,
        binding=binding,
        expected_jobs=sorted(KNOWN_JOB_TYPES),
    )

    assert len(rows) == 10
    assert sum(row["passed"] is False for row in rows) == 1
    assert all(row["matrix_ready"] is False for row in rows)
    red = next(row for row in rows if not row["passed"])
    assert red["classification"] == "AUTHORITY_VIOLATION"
    assert red["dead_letter"] is True
    assert red["attempts"] == 2
    assert red["max_attempts"] == 3


def test_terminal_job_receipts_reject_forged_summary_or_binding() -> None:
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_sha256": "c" * 64,
    }
    payload = _actual_job_payload(binding=binding)
    payload["summary"] = {**payload["summary"], "ready": False}
    with pytest.raises(TerminalExecutionError, match="job_receipt_summary_invalid"):
        _job_rows_from_actual_receipts(
            payload,
            binding=binding,
            expected_jobs=sorted(KNOWN_JOB_TYPES),
        )

    payload = _actual_job_payload(binding=binding)
    with pytest.raises(TerminalExecutionError, match="job_receipt_binding_invalid"):
        _job_rows_from_actual_receipts(
            payload,
            binding={**binding, "commit": "d" * 40},
            expected_jobs=sorted(KNOWN_JOB_TYPES),
        )


def test_terminal_job_receipts_reject_malformed_numeric_fields_with_stable_red() -> None:
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_sha256": "c" * 64,
    }
    payload = _actual_job_payload(binding=binding)
    payload["receipts"][0]["fault_probe"]["max_attempts"] = {"invalid": True}

    with pytest.raises(TerminalExecutionError, match="^job_receipt_matrix_invalid$"):
        _job_rows_from_actual_receipts(
            payload,
            binding=binding,
            expected_jobs=sorted(KNOWN_JOB_TYPES),
        )
