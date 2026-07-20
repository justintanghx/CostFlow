from __future__ import annotations

import ast
import json
import os
import sqlite3
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from business_api.file_imports import (
    SOURCE_IMPORT_TYPES,
    configured_source_import_types,
    parse_import_path,
)
from costflow.services.cloud_runtime import (
    CLOUD_UI_VIEW_KEYS,
    JobStatus,
    MutationResult,
    SessionReady,
    SnapshotEnvelope,
    SnapshotManifest,
)
from scripts.phase9_golden_business_scenario import (
    GoldenScenarioConfig,
    GoldenScenarioError,
    ScenarioContext,
    _job_status_from_http_payload,
    _payment_workbook_bytes,
    _ramp_zip_bytes,
    _wait_for_job,
    run_golden_scenario,
)


def _rows(view_key: str, config: GoldenScenarioConfig) -> list[dict[str, object]]:
    values: dict[str, object] = {"marker": view_key}
    if view_key == "project_info":
        values.update(project_id=config.project_id, project_name=config.project_name)
    elif view_key == "supplier":
        values.update(vendor_id=config.vendor_id, supplier_name=config.vendor_name)
    elif view_key == "contract_ledger":
        return [
            {
                "row_key": config.contract_id,
                "values": {
                    **values,
                    "contract_id": config.contract_id,
                    "led_contract_amount": str(config.contract_amount),
                },
            },
            {
                "row_key": config.contract_line_id,
                "values": {
                    **values,
                    "contract_line_id": config.contract_line_id,
                    "contract_id": config.contract_id,
                    "split_amount": str(config.contract_line_amount),
                },
            },
        ]
    elif view_key == "project_budget":
        values.update(version_id=config.budget_version_id, budget_amount=str(config.budget_amount))
    elif view_key == "off_process_cost":
        values.update(row_id=config.off_process_id, op_amount=str(config.off_process_amount))
    elif view_key == "flow":
        values.update(source_key=config.ramp_source_key, amount=str(config.flow_amount))
    elif view_key == "payment":
        values.update(
            project_id=config.project_id,
            cost_code=config.cost_code,
            payment_amount=str(config.flow_amount),
        )
    elif view_key == "cost_summary":
        values.update(
            summary_project_id=config.project_id,
            summary_budget_amount="1000",
            summary_incurred_cost="300",
            summary_dynamic_cost="425",
            summary_pending_cost="700",
            summary_remaining_payment="125",
            summary_budget_overrun="0",
            summary_paid_dynamic_ratio=str(Decimal(300) / Decimal(425)),
        )
    return [{"row_key": f"{view_key}-row", "values": values}]


class FakeAdapter:
    def __init__(self, config: GoldenScenarioConfig) -> None:
        self.config = config
        self.mutations = []
        self.jobs = []
        self.hash_override: dict[tuple[str, str], str] = {}
        self.payload_override: dict[str, dict[str, object]] = {}

    def ensure_session_ready(self, context):
        return SessionReady(context.account_id, context.session_id, True)

    def submit_mutation(self, context, command):
        self.mutations.append(command)
        sequence = len(self.mutations)
        return MutationResult(f"m{sequence}", f"mh{sequence}", sequence, command.payload)

    def import_representative_flow(self, context, config):
        return {
            "run_id": "golden-import",
            "status": "applied",
            "imported_rows": 1,
            "payment_run_id": "golden-payment-import",
            "payment_rows_imported": 1,
        }

    def start_job(self, context, command):
        self.jobs.append(command)
        return JobStatus(command.client_job_id, "queued")

    def observe_job(self, context, job_id):
        return JobStatus(job_id, "succeeded", 1.0, f"revision-{job_id}", "diag-golden")

    def load_snapshot(self, context, scope):
        payload = self.payload_override.get(
            scope.view_key,
            {
                "schema_version": "cloud_ui_snapshot.v1",
                "view_key": scope.view_key,
                "complete": True,
                "rows": _rows(scope.view_key, self.config),
                "presentation": {},
            },
        )
        content_hash = self.hash_override.get(
            (context.label, scope.view_key), f"hash-{scope.view_key}"
        )
        return SnapshotEnvelope(SnapshotManifest(scope, "revision-42", content_hash, 42), payload)


def _contexts():
    return (
        ScenarioContext("host", "account-a", "token-a", "session-a"),
        ScenarioContext("sandbox", "account-b", "token-b", "session-b"),
    )


def test_golden_scenario_proves_all_views_jobs_and_zero_local_authority():
    config = GoldenScenarioConfig()
    adapter = FakeAdapter(config)

    evidence = run_golden_scenario(adapter, config=config, contexts=_contexts())

    assert evidence["schema"] == "costflow.phase9.golden_business_scenario.v1"
    assert evidence["ready"] is True
    assert set(evidence["views"]) == set(CLOUD_UI_VIEW_KEYS)
    assert all(item["converged"] for item in evidence["views"].values())
    assert all(item["status"] == "succeeded" for item in evidence["jobs"])
    assert all(command.scope.project_id == config.project_id for command in adapter.jobs)
    assert all(command.client_job_id.startswith("golden-222-fixture-") for command in adapter.jobs)
    rebuild = next(command for command in adapter.jobs if command.job_type == "rebuild_split_rows")
    assert rebuild.payload == {
        "project_id": config.project_id,
        "source_key": config.ramp_source_key,
    }
    assert config.ramp_source_key.startswith("phase9.fixture.golden.")
    assert config.payment_source_key.startswith("phase9.fixture.golden.")
    assert {config.ramp_source_key, config.payment_source_key}.isdisjoint(
        {"speed_lark", "ramp", "payment_lark"}
    )
    assert evidence["fixtures"] == {
        "source_keys": [config.ramp_source_key, config.payment_source_key],
        "production_parity_excluded": True,
        "cleanup_required": True,
    }
    assert evidence["local_authority"] == {"reads": 0, "writes": 0, "fallbacks": 0}
    assert evidence["local_authority_proof"] == {
        "desktop_adapter": "FakeAdapter",
        "desktop_dao_write_guard": "MasterDataMirrorDAO",
        "sqlite_write_guard": True,
        "sqlite_connection_probe": True,
        "sqlite_connection_attempts": 0,
    }
    assert evidence["calculations"]["cost_summary"] == "pass"
    assert {command.entity_type for command in adapter.mutations} >= {
        "project_master",
        "vendor_master",
        "contract_ledger",
        "contract_ledger_line",
        "project_budget_version",
        "off_process_cost",
    }
    budget = next(
        command for command in adapter.mutations if command.entity_type == "project_budget_version"
    )
    assert budget.entity_id == config.project_id
    assert budget.payload["version"]["version_id"] == config.budget_version_id


def test_golden_file_import_types_resolve_to_fixture_sources_only_when_staging_enabled(
    monkeypatch,
):
    config = GoldenScenarioConfig()
    monkeypatch.delenv("COSTFLOW_PHASE9_FIXTURE_IMPORTS", raising=False)
    assert "phase9_fixture_source_ramp" not in configured_source_import_types()
    assert "phase9_fixture_source_payment_lark" not in configured_source_import_types()

    monkeypatch.setenv("COSTFLOW_PHASE9_FIXTURE_IMPORTS", "1")
    configured = configured_source_import_types()
    assert configured["phase9_fixture_source_ramp"] == config.ramp_source_key
    assert configured["phase9_fixture_source_payment_lark"] == config.payment_source_key
    assert configured["source_ramp"] == "ramp"
    assert configured["source_payment_lark"] == "payment_lark"


def test_production_import_manifest_excludes_phase9_fixture_types_until_preimport_flag(
    monkeypatch,
) -> None:
    expected_production = {
        "source_speed_lark": "speed_lark",
        "source_payment_lark": "payment_lark",
        "source_ramp": "ramp",
    }
    assert SOURCE_IMPORT_TYPES == expected_production

    script = (
        "import json; "
        "from business_api.file_imports import SOURCE_IMPORT_TYPES; "
        "from business_api.secure_file_imports import IMPORT_MANIFEST; "
        "print(json.dumps({"
        "'sources': SOURCE_IMPORT_TYPES, "
        "'fixture_manifest': sorted(k for k in IMPORT_MANIFEST if k.startswith('phase9_'))"
        "}, sort_keys=True))"
    )
    production_env = os.environ.copy()
    production_env.pop("COSTFLOW_PHASE9_FIXTURE_IMPORTS", None)
    production = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=production_env,
    )
    assert json.loads(production.stdout) == {
        "fixture_manifest": [],
        "sources": expected_production,
    }

    staging_env = dict(production_env, COSTFLOW_PHASE9_FIXTURE_IMPORTS="1")
    staging = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=staging_env,
    )
    staging_payload = json.loads(staging.stdout)
    assert staging_payload["fixture_manifest"] == [
        "phase9_fixture_source_payment_lark",
        "phase9_fixture_source_ramp",
    ]
    assert staging_payload["sources"] == {
        **expected_production,
        "phase9_fixture_source_payment_lark": "phase9.fixture.golden.payment_lark",
        "phase9_fixture_source_ramp": "phase9.fixture.golden.ramp",
    }


def test_golden_ramp_artifact_parses_rows_into_fixed_fixture_namespace(
    monkeypatch, tmp_path: Path
) -> None:
    config = GoldenScenarioConfig()
    artifact = tmp_path / "golden-ramp.zip"
    artifact.write_bytes(_ramp_zip_bytes(config))
    monkeypatch.setenv("COSTFLOW_PHASE9_FIXTURE_IMPORTS", "1")

    parsed = parse_import_path(
        import_type="phase9_fixture_source_ramp",
        filename=artifact.name,
        upload_path=str(artifact),
        import_mode="snapshot",
        form_key="other_ramp",
        snapshot_mode="complete_form",
        identity_version="ramp.identity.v2",
    )

    assert parsed.source_key == config.ramp_source_key
    assert len(parsed.rows) == 1
    assert parsed.rows[0]["source_key"] == config.ramp_source_key
    assert str(parsed.rows[0]["record_key"]).startswith(
        config.ramp_source_key + ":provisional:"
    )
    assert parsed.rows[0]["record_key_provisional"] is True


def test_golden_payment_artifact_parses_rows_into_fixed_fixture_namespace(
    monkeypatch, tmp_path: Path
) -> None:
    config = GoldenScenarioConfig()
    artifact = tmp_path / "golden-payment.xlsx"
    artifact.write_bytes(_payment_workbook_bytes(config))
    monkeypatch.setenv("COSTFLOW_PHASE9_FIXTURE_IMPORTS", "1")

    parsed = parse_import_path(
        import_type="phase9_fixture_source_payment_lark",
        filename=artifact.name,
        upload_path=str(artifact),
    )

    assert parsed.source_key == config.payment_source_key
    assert len(parsed.rows) == 1
    assert parsed.rows[0]["source_key"] == config.payment_source_key
    record_key = str(parsed.rows[0]["record_key"])
    assert record_key.startswith(config.payment_source_key + ":")
    assert record_key != "payment_lark:request:202602130135"


def test_golden_scenario_fails_closed_on_cross_client_hash_mismatch():
    config = GoldenScenarioConfig()
    adapter = FakeAdapter(config)
    adapter.hash_override[("sandbox", "flow")] = "different"

    with pytest.raises(GoldenScenarioError, match="flow.*content hash"):
        run_golden_scenario(adapter, config=config, contexts=_contexts())


def test_golden_scenario_fails_closed_on_bad_financial_result():
    config = GoldenScenarioConfig()
    adapter = FakeAdapter(config)
    payload = {
        "schema_version": "cloud_ui_snapshot.v1",
        "view_key": "cost_summary",
        "complete": True,
        "rows": _rows("cost_summary", config),
        "presentation": {},
    }
    payload["rows"][0]["values"]["summary_remaining_payment"] = "999"
    adapter.payload_override["cost_summary"] = payload

    with pytest.raises(GoldenScenarioError, match="remaining"):
        run_golden_scenario(adapter, config=config, contexts=_contexts())


def test_golden_scenario_compares_summary_to_fixed_seed_facts_not_internal_identities():
    config = GoldenScenarioConfig()
    adapter = FakeAdapter(config)
    payload = {
        "schema_version": "cloud_ui_snapshot.v1",
        "view_key": "cost_summary",
        "complete": True,
        "rows": _rows("cost_summary", config),
        "presentation": {},
    }
    values = payload["rows"][0]["values"]
    values.update(
        summary_budget_amount="2000",
        summary_incurred_cost="600",
        summary_dynamic_cost="850",
        summary_pending_cost="1400",
        summary_remaining_payment="250",
        summary_budget_overrun="0",
        summary_paid_dynamic_ratio=str(Decimal(600) / Decimal(850)),
    )
    adapter.payload_override["cost_summary"] = payload

    with pytest.raises(GoldenScenarioError, match="seed budget"):
        run_golden_scenario(adapter, config=config, contexts=_contexts())


def test_golden_scenario_cross_checks_contract_line_seed_fact():
    config = GoldenScenarioConfig()
    adapter = FakeAdapter(config)
    rows = _rows("contract_ledger", config)
    rows[1]["values"]["split_amount"] = "499"
    adapter.payload_override["contract_ledger"] = {
        "schema_version": "cloud_ui_snapshot.v1",
        "view_key": "contract_ledger",
        "complete": True,
        "rows": rows,
        "presentation": {},
    }

    with pytest.raises(GoldenScenarioError, match="contract line"):
        run_golden_scenario(adapter, config=config, contexts=_contexts())


def test_golden_scenario_does_not_mix_facts_from_different_rows():
    config = GoldenScenarioConfig()
    adapter = FakeAdapter(config)
    adapter.payload_override["project_info"] = {
        "schema_version": "cloud_ui_snapshot.v1",
        "view_key": "project_info",
        "complete": True,
        "rows": [
            {"row_key": config.project_id, "values": {"project_id": config.project_id}},
            {"row_key": "other", "values": {"project_name": config.project_name}},
        ],
        "presentation": {},
    }

    with pytest.raises(GoldenScenarioError, match="project_info.*golden fact"):
        run_golden_scenario(adapter, config=config, contexts=_contexts())


def test_golden_scenario_requires_representative_payment_projection():
    config = GoldenScenarioConfig()
    adapter = FakeAdapter(config)
    adapter.payload_override["payment"] = {
        "schema_version": "cloud_ui_snapshot.v1",
        "view_key": "payment",
        "complete": True,
        "rows": [],
        "presentation": {},
    }

    with pytest.raises(GoldenScenarioError, match="payment.*golden row"):
        run_golden_scenario(adapter, config=config, contexts=_contexts())


def test_http_job_payload_normalizes_the_real_integer_revision_contract():
    queued = _job_status_from_http_payload(
        {"job_id": "job-1", "status": "queued", "output_revision": None}
    )
    succeeded = _job_status_from_http_payload(
        {"job_id": "job-1", "status": "succeeded", "output_revision": 19}
    )

    assert queued.progress == 0.0
    assert queued.output_revision == ""
    assert succeeded.progress == 1.0
    assert succeeded.output_revision == "19"


def test_job_wait_observes_authority_once_at_the_exact_timeout_boundary(monkeypatch):
    config = GoldenScenarioConfig()
    adapter = FakeAdapter(config)
    observed: list[str] = []

    def observe_job(context, job_id):
        observed.append(job_id)
        return JobStatus(job_id, "succeeded", 1.0, "revision-at-boundary")

    adapter.observe_job = observe_job
    clock = iter((10.0, 11.0))
    monkeypatch.setattr(
        "scripts.phase9_golden_business_scenario.time.monotonic",
        lambda: next(clock),
    )

    status = _wait_for_job(
        adapter,
        _contexts()[0],
        JobStatus("job-at-boundary", "running"),
        timeout_seconds=1.0,
        poll_seconds=0.0,
    )

    assert status.status == "succeeded"
    assert observed == ["job-at-boundary"]


def test_job_wait_still_fails_when_boundary_observation_is_not_terminal(monkeypatch):
    config = GoldenScenarioConfig()
    adapter = FakeAdapter(config)
    observed: list[str] = []

    def observe_job(context, job_id):
        observed.append(job_id)
        return JobStatus(job_id, "running")

    adapter.observe_job = observe_job
    clock = iter((10.0, 11.0))
    monkeypatch.setattr(
        "scripts.phase9_golden_business_scenario.time.monotonic",
        lambda: next(clock),
    )

    with pytest.raises(GoldenScenarioError, match="did not reach a terminal state"):
        _wait_for_job(
            adapter,
            _contexts()[0],
            JobStatus("job-still-running", "running"),
            timeout_seconds=1.0,
            poll_seconds=0.0,
        )

    assert observed == ["job-still-running"]


def test_golden_scenario_rejects_real_sqlite_fallback_despite_valid_cloud_payloads():
    config = GoldenScenarioConfig()

    class SQLiteFallbackAdapter(FakeAdapter):
        def load_snapshot(self, context, scope):
            connection = sqlite3.connect(":memory:")
            connection.close()
            return super().load_snapshot(context, scope)

    adapter = SQLiteFallbackAdapter(config)

    with pytest.raises(GoldenScenarioError, match="local SQLite"):
        run_golden_scenario(adapter, config=config, contexts=_contexts())


def test_real_postgres_gate_contains_no_skip_or_xfail_escape_hatch():
    path = Path(__file__).with_name("test_business_api_cloud_authority_real_postgres.py")
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    forbidden = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "pytestmark":
            forbidden.append((node.lineno, "pytestmark"))
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        owner = node.func.value
        if (
            isinstance(owner, ast.Name)
            and owner.id == "pytest"
            and node.func.attr in {"skip", "skipif", "xfail"}
        ):
            forbidden.append((node.lineno, f"pytest.{node.func.attr}"))

    assert forbidden == []
