from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from business_api.authority_mutation_scenarios import (
    FORBIDDEN_RESULT_FIELDS,
    mutation_scenario_manifest,
    mutation_scenarios,
)
from business_api.models import MutationDryRunRequest
from business_api.postgres_mutations import MUTATION_HANDLERS
from scripts import phase9_authority_mutation_scenarios as mutation_terminal
from scripts import phase9_authority_mutation_setup as mutation_setup
from scripts.phase9_authority_mutation_scenarios import (
    PREPARE_RECEIPT_SCHEMA,
    RealFixturePreparer,
    TerminalExecutionError,
    TerminalInputError,
    _setup_driver,
    run_mutation_terminal,
)
from scripts.phase9_authority_mutation_setup import fixture_for
from scripts.phase9_full_cloud_authority_terminal import (
    Scenario,
    local_compute_probe_contract,
)


def _keys(rows: tuple[dict[str, object], ...]) -> set[tuple[str, str]]:
    return {(str(row["operation"]), str(row["entity_type"])) for row in rows}


def _assert_no_result_claims(value: object) -> None:
    if isinstance(value, dict):
        assert not (set(value) & FORBIDDEN_RESULT_FIELDS)
        for nested in value.values():
            _assert_no_result_claims(nested)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            _assert_no_result_claims(nested)


def _scenario() -> Scenario:
    return Scenario(
        binding={
            "commit": "a" * 40,
            "tree": "b" * 40,
            "source_archive_sha256": "c" * 64,
        },
        api_url="http://127.0.0.1:8765",
        dsn="postgresql://u:p@127.0.0.1/costflow_staging_mutations",
        token_a="token-a",
        token_b="token-b",
        token_denied="token-denied",
        session_a="session-a",
        session_b="session-b",
        session_denied="session-denied",
        project_id="authority-project",
        ui_account_env=(),
        imports=[],
        mutations=[],
        jobs=[],
        ui_driver_binding={},
        ramp_staging_contract={},
        ramp_receipts={},
        runtime_contract_path=Path(),
        runtime_dsn_env="COSTFLOW_TEST_RUNTIME_DSN",
    )


def _authority_trace() -> list[dict]:
    probe_contract = local_compute_probe_contract()
    local_compute_probe = {
        **probe_contract,
        "instrumented_ids": list(probe_contract["expected_ids"]),
        "uncovered_ids": [],
        "covered_categories": sorted(probe_contract["required_categories"]),
        "call_counts": {probe_id: 0 for probe_id in probe_contract["expected_ids"]},
        "category_call_counts": {category: 0 for category in probe_contract["required_categories"]},
    }
    content_hash = "d" * 64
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
                "sync_engine_calls": 0,
                "local_compute_calls": 0,
                "offline_old_data_displayed": 0,
                "offline_edit_enabled": False,
                "sqlite_write_guard": True,
                "local_compute_probe": local_compute_probe,
            },
        },
        {
            "event": "client_snapshot",
            "context": "host",
            "account_id": "account-a",
            "cache_id": "cache-a",
            "scope": "authority-project",
            "revision": "revision-1",
            "content_hash": content_hash,
        },
        {
            "event": "client_snapshot",
            "context": "windows_sandbox",
            "account_id": "account-b",
            "cache_id": "cache-b",
            "scope": "authority-project",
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
            "stale_hash": "e" * 64,
            "authoritative_hash": content_hash,
            "recovered_hash": content_hash,
        },
        {"event": "authority_trace_finished"},
    ]


def test_manifest_owns_every_resolved_shipping_request_without_results() -> None:
    rows = mutation_scenarios()

    assert len(rows) == len(MUTATION_HANDLERS)
    assert _keys(rows) == set(MUTATION_HANDLERS)
    assert all(row["classification"] == "RESOLVED" for row in rows)
    assert all(row["setup_dependencies"] for row in rows)
    for row in rows:
        request = MutationDryRunRequest.model_validate(row["request"])
        assert (request.operation, request.entity_type) == (
            row["operation"],
            row["entity_type"],
        )
        assert request.idempotency_key == request.client_mutation_id

    manifest = mutation_scenario_manifest()
    assert manifest["schema"] == "costflow.authority_mutation_scenarios.v1"
    assert manifest["cardinality"] == {"mutations": len(MUTATION_HANDLERS)}
    assert manifest["unresolved"] == []
    assert manifest["ready"] is False
    _assert_no_result_claims(manifest)


def test_identity_sensitive_requests_are_stable_and_source_owned() -> None:
    rows = {(row["operation"], row["entity_type"]): row["request"] for row in mutation_scenarios()}

    payment = rows[("upsert", "off_process_payment")]
    assert payment["entity_id"] == "new"
    assert payment["payload"]["off_process_cost_id"] == ("22222222-2222-5222-8222-222222222222")
    assert payment["payload"]["idempotency_key"] == payment["idempotency_key"]

    split = rows[("insert", "split_row")]
    assert split["payload"]["record_id"] == 920001
    assert split["payload"]["row_id"] == "920001-L3-authority"

    rename = rows[("rename", "project_budget_version")]
    assert rename["payload"]["new_project_id"] == "authority-project-renamed"
    assert rename["guard_revisions"] == {"project_budget_version:authority-project-renamed": 0}

    flow_vendor = rows[("upsert", "vendor_resolution_override")]
    assert flow_vendor["payload"] == {
        "record_id": 920001,
        "source_key": "authority-source",
        "record_key": "authority-record-920001",
        "project_id": "authority-project",
        "project_ids": ["authority-project"],
        "field_key": "recognized_vendor_name",
        "new_value": "Authority Vendor",
    }

    contract_vendor = rows[("upsert", "contract_vendor_resolution_override")]
    assert contract_vendor["entity_id"] == "authority-contract"
    assert contract_vendor["payload"] == {
        "contract_id": "authority-contract",
        "project_id": "authority-project",
        "project_ids": ["authority-project"],
        "field_key": "recognized_vendor_name",
        "new_value": "Authority Vendor",
    }

    flow_amount = rows[("upsert", "flow_amount_override")]
    assert flow_amount["payload"] == {
        "record_id": 920001,
        "source_key": "authority-source",
        "record_key": "authority-record-920001",
        "project_id": "authority-project",
        "project_ids": ["authority-project"],
        "field_key": "amount",
        "new_value": "125.00",
    }

    cost_code_override = rows[("upsert", "cost_code_override")]
    assert cost_code_override["entity_id"] == (
        "authority-project:01-10-0000:unincurred"
    )
    assert cost_code_override["revision_scope"] == "row"
    assert cost_code_override["field_key"] == "unincurred"
    assert cost_code_override["payload"] == {
        "project_id": "authority-project",
        "cost_code": "01-10-0000",
        "field_key": "unincurred",
        "cost_code_level": 2,
        "new_value": "250.00",
        "default_value_at_edit": "0",
        "reason": "authority fixture",
    }


def test_setup_driver_rejects_caller_command_and_uses_tracked_driver() -> None:
    with pytest.raises(TerminalInputError, match="caller_mutation_setup_driver_forbidden"):
        _setup_driver({"mutation_setup_driver": ["python", "Z:/missing/setup-driver.py"]})

    command = _setup_driver({})
    assert Path(command[1]).name == "phase9_authority_mutation_setup.py"
    assert Path(command[1]).is_file()


def test_setup_manifest_fails_closed_on_dependency_drift() -> None:
    fixture = mutation_scenarios()[0]
    assert (
        fixture_for(
            str(fixture["operation"]),
            str(fixture["entity_type"]),
            list(fixture["setup_dependencies"]),
        )
        == fixture
    )
    with pytest.raises(RuntimeError, match="mutation_setup_manifest_mismatch"):
        fixture_for(
            str(fixture["operation"]),
            str(fixture["entity_type"]),
            ["changed:dependency"],
        )


def test_project_mapping_bind_seeds_its_declared_project_dependency(monkeypatch) -> None:
    projects: list[str] = []

    class Cursor:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def execute(self, sql, _params=()) -> None:
            self.calls.append(" ".join(sql.split()).lower())

    monkeypatch.setattr(
        mutation_setup,
        "_project",
        lambda _cur: projects.append("authority-project"),
    )
    cursor = Cursor()

    mutation_setup._domain(
        cursor,
        {"operation": "bind", "entity_type": "project_mapping"},
        "authority-user",
    )

    assert projects == ["authority-project"]
    assert not any("insert into cloud_project_mapping" in sql for sql in cursor.calls)


def test_contract_vendor_setup_seeds_authorities_and_clears_only_override(
    monkeypatch,
) -> None:
    contracts: list[str] = []

    class Cursor:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def execute(self, sql, _params=()) -> None:
            self.calls.append(" ".join(sql.split()).lower())

    monkeypatch.setattr(
        mutation_setup,
        "_contract",
        lambda _cur: contracts.append("authority-contract"),
    )
    cursor = Cursor()

    mutation_setup._domain(
        cursor,
        {
            "operation": "upsert",
            "entity_type": "contract_vendor_resolution_override",
        },
        "authority-user",
    )

    assert contracts == ["authority-contract"]
    assert any("insert into cloud_vendor_master" in sql for sql in cursor.calls)
    assert any(
        "delete from cloud_contract_ledger_lines" in sql
        and "contract_id='authority-contract'" in sql
        for sql in cursor.calls
    )
    assert any(
        "delete from cloud_custom_cell_values" in sql
        and "column_key='recognized_vendor_id'" in sql
        for sql in cursor.calls
    )
    assert not any("delete from cloud_contract_ledger " in sql for sql in cursor.calls)


def test_cost_code_override_setup_seeds_level_two_dictionary_authority(
    monkeypatch,
) -> None:
    projects: list[str] = []

    class Cursor:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def execute(self, sql, _params=()) -> None:
            self.calls.append(" ".join(sql.split()).lower())

    monkeypatch.setattr(
        mutation_setup,
        "_project",
        lambda _cur: projects.append("authority-project"),
    )
    cursor = Cursor()

    mutation_setup._domain(
        cursor,
        {"operation": "upsert", "entity_type": "cost_code_override"},
        "authority-user",
    )

    assert projects == ["authority-project"]
    assert any(
        "insert into cloud_cost_code_dict" in sql
        and "'01-10-0000','authority framing group',2" in sql
        for sql in cursor.calls
    )
    assert any(
        "delete from cloud_cost_code_overrides" in sql
        and "field_key='unincurred'" in sql
        for sql in cursor.calls
    )


def test_flow_fixture_setup_replaces_the_exact_record_leaf_set(monkeypatch) -> None:
    projects: list[str] = []

    class Cursor:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def execute(self, sql, _params=()) -> None:
            self.calls.append(" ".join(sql.split()).lower())

    monkeypatch.setattr(
        mutation_setup,
        "_project",
        lambda _cur: projects.append("authority-project"),
    )
    cursor = Cursor()

    mutation_setup._flow_leaf(cursor)

    assert projects == ["authority-project"]
    delete_index = next(
        index
        for index, sql in enumerate(cursor.calls)
        if "delete from business_flow_projection_leaf_rows" in sql
    )
    insert_index = next(
        index
        for index, sql in enumerate(cursor.calls)
        if "insert into business_flow_projection_leaf_rows" in sql
    )
    assert "record_id=920001" in cursor.calls[delete_index]
    assert delete_index < insert_index


def test_driver_executes_every_request_and_captures_api_postgres_and_zero_local_trace() -> None:
    class Preparer:
        def __init__(self) -> None:
            self.identities: list[tuple[str, str]] = []

        def prepare(self, fixture: dict[str, object]) -> None:
            self.identities.append((str(fixture["operation"]), str(fixture["entity_type"])))

    class Http:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str, str, str]] = []
            self.receipts: dict[str, dict] = {}
            self.sequence = 0

        def request(
            self,
            method: str,
            path: str,
            *,
            token: str,
            session_id: str,
            body: dict | None = None,
            idempotency_key: str = "",
        ) -> tuple[int, dict]:
            assert method == "POST"
            assert body is not None
            self.calls.append((path, token, session_id, idempotency_key))
            if path == "/financial-ledgers/preview":
                return 200, {"blocked": [], "revision": 0, "request": body, "preview_hash": "verified-preview"}
            if path == "/mutations/validate":
                return 200, {"accepted": True}
            assert body["idempotency_key"] == idempotency_key
            assert body["client_mutation_id"] == idempotency_key
            if token == "token-denied":
                return 403, {"detail": {"code": "business_permission_denied"}}
            if idempotency_key.endswith(":stale"):
                return 409, {"detail": {"code": "revision_conflict"}}
            if idempotency_key not in self.receipts:
                self.sequence += 1
                self.receipts[idempotency_key] = {
                    "audit_id": f"audit-{self.sequence}",
                    "operation_id": f"operation-{self.sequence}",
                    "revision": 2,
                    "event_sequence": self.sequence,
                    "content_hash": f"{self.sequence:064x}",
                    "authoritative": {"entity_id": body["entity_id"]},
                }
            return 200, dict(self.receipts[idempotency_key])

    class Postgres:
        def __init__(self) -> None:
            self.identities: list[tuple[str, str]] = []

        def capture(
            self,
            fixture: dict[str, object],
            receipt: dict[str, object],
            *,
            idempotency_key: str,
        ) -> dict[str, object]:
            identity = (str(fixture["operation"]), str(fixture["entity_type"]))
            self.identities.append(identity)
            assert str(receipt["audit_id"]).startswith("audit-")
            assert idempotency_key.startswith("test-run:mutation:")
            return {
                "audit_id": receipt["audit_id"],
                "revision": receipt["revision"],
                "mutation_count": 1,
                "event_count": 1,
            }

    preparer = Preparer()
    http = Http()
    postgres = Postgres()
    result = run_mutation_terminal(
        _scenario(),
        http=http,
        postgres=postgres,
        preparer=preparer,
        authority_trace=_authority_trace(),
        run_id="test-run",
    )

    assert result["ready"] is True, result["missing"]
    assert result["implemented"] == result["expected"] == len(MUTATION_HANDLERS)
    assert result["missing"] == []
    assert result["local_authority"]["shared_business_reads"] == 0
    assert result["local_authority"]["shared_business_writes"] == 0
    assert set(preparer.identities) == set(MUTATION_HANDLERS)
    assert set(postgres.identities) == set(MUTATION_HANDLERS)
    assert len(http.calls) == len(MUTATION_HANDLERS) * 5 + 1


def test_driver_fails_closed_before_mutations_when_local_authority_trace_is_nonzero() -> None:
    trace = _authority_trace()
    trace[1]["counters"]["shared_business_writes"] = 1

    with pytest.raises(TerminalExecutionError, match="local_authority_counter_nonzero"):
        run_mutation_terminal(
            _scenario(),
            http=object(),  # type: ignore[arg-type]
            postgres=object(),  # type: ignore[arg-type]
            preparer=object(),  # type: ignore[arg-type]
            authority_trace=trace,
            run_id="test-run",
        )


def test_generic_mutation_red_preserves_complete_method_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = mutation_scenarios()[0]
    monkeypatch.setattr(mutation_terminal, "mutation_scenarios", lambda: (fixture,))

    class FailingPreparer:
        def prepare(self, _fixture):
            raise ValueError("safe deterministic setup failure")

    result = run_mutation_terminal(
        _scenario(),
        http=object(),  # type: ignore[arg-type]
        postgres=object(),  # type: ignore[arg-type]
        preparer=FailingPreparer(),
        authority_trace=_authority_trace(),
        run_id="test-run",
    )

    row = result["mutations"][0]
    evidence = row["error_evidence"]
    assert row["classification"] == "EVIDENCE_METHOD_RED"
    assert evidence["diagnostic_completeness"] == {
        "complete": True,
        "missing": [],
    }
    assert evidence["diagnostic"]["item"].startswith("mutation:")
    assert evidence["sanitized_error_message"] == "safe deterministic setup failure"
    assert evidence["child_outcome"]["returncode"] is None


def test_real_preparer_requires_exact_machine_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = mutation_scenarios()[0]
    scenario = tmp_path / "scenario.json"
    scenario.write_text("{}", encoding="utf-8")

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        output = Path(command[command.index("--output") + 1])
        output.write_text(
            json.dumps(
                {
                    "schema": PREPARE_RECEIPT_SCHEMA,
                    "operation": fixture["operation"],
                    "entity_type": fixture["entity_type"],
                    "prepared": True,
                    "setup_dependencies": fixture["setup_dependencies"],
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    preparer = RealFixturePreparer(
        ("python", "prepare.py"),
        scenario_path=scenario,
        work_dir=tmp_path,
    )

    preparer.prepare(fixture)


def test_real_preparer_preserves_failed_child_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = mutation_scenarios()[0]
    scenario = tmp_path / "scenario.json"
    scenario.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=2,
            stdout=json.dumps(
                {
                    "code": "terminal_execution_failed",
                    "error_type": "InsufficientPrivilege",
                    "sanitized_error_message": (
                        'permission denied to set parameter "session_replication_role"'
                    ),
                }
            ),
            stderr="safe child stderr",
        ),
    )
    preparer = RealFixturePreparer(
        ("python", "prepare.py"),
        scenario_path=scenario,
        work_dir=tmp_path,
    )

    with pytest.raises(TerminalExecutionError) as caught:
        preparer.prepare(fixture)

    assert caught.value.child_outcome["returncode"] == 2
    assert caught.value.child_outcome["stdout"]["bytes"] > 0
    assert caught.value.child_outcome["stderr"]["sanitized_text"] == "safe child stderr"
    assert caught.value.child_outcome["child_output"]["error_type"] == ("InsufficientPrivilege")
    assert caught.value.diagnostic["item"] == (
        f"mutation:{fixture['operation']}:{fixture['entity_type']}"
    )
    assert caught.value.diagnostic["field"] == "fixture_setup_receipt"


def test_mutation_setup_uses_matching_owner_dsn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = "costflow_semantic_fixture"
    monkeypatch.setenv(
        "RUNTIME_DSN",
        f"postgresql://costflow_business:runtime@127.0.0.1:5432/{database}",
    )
    monkeypatch.setenv(
        "COSTFLOW_SEMANTIC_CLEANUP_DSN",
        f"postgresql://supabase_admin:owner@127.0.0.1:5432/{database}",
    )

    dsn = mutation_setup._dsn(
        {
            "runtime": {
                "dsn_env": "RUNTIME_DSN",
            }
        }
    )

    assert dsn.startswith("postgresql://supabase_admin:")
