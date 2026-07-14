from __future__ import annotations

from decimal import Decimal

import pytest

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
    run_golden_scenario,
)


def _rows(view_key: str, config: GoldenScenarioConfig) -> list[dict[str, object]]:
    values: dict[str, object] = {"marker": view_key}
    if view_key == "project_info":
        values.update(project_id=config.project_id, project_name=config.project_name)
    elif view_key == "supplier":
        values.update(vendor_id=config.vendor_id, supplier_name=config.vendor_name)
    elif view_key == "contract_ledger":
        values.update(
            contract_id=config.contract_id,
            led_contract_amount=str(config.contract_amount),
        )
    elif view_key == "project_budget":
        values.update(version_id=config.budget_version_id, budget_amount=str(config.budget_amount))
    elif view_key == "off_process_cost":
        values.update(row_id=config.off_process_id, op_amount=str(config.off_process_amount))
    elif view_key == "flow":
        values.update(source_key="ramp", amount=str(config.flow_amount))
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
        self.local_counts = {"reads": 0, "writes": 0, "fallbacks": 0}
        self.hash_override: dict[tuple[str, str], str] = {}
        self.payload_override: dict[str, dict[str, object]] = {}

    def ensure_session_ready(self, context):
        return SessionReady(context.account_id, context.session_id, True)

    def submit_mutation(self, context, command):
        self.mutations.append(command)
        sequence = len(self.mutations)
        return MutationResult(f"m{sequence}", f"mh{sequence}", sequence, command.payload)

    def import_representative_flow(self, context, config):
        return {"run_id": "golden-import", "status": "applied", "imported_rows": 1}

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

    def local_authority_counts(self):
        return dict(self.local_counts)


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
    assert evidence["local_authority"] == {"reads": 0, "writes": 0, "fallbacks": 0}
    assert evidence["calculations"]["cost_summary"] == "pass"
    assert {command.entity_type for command in adapter.mutations} >= {
        "project_master",
        "vendor_master",
        "contract_ledger",
        "contract_ledger_line",
        "project_budget_version",
        "off_process_cost",
    }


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


def test_golden_scenario_rejects_any_local_business_path():
    config = GoldenScenarioConfig()
    adapter = FakeAdapter(config)
    adapter.local_counts["writes"] = 1

    with pytest.raises(GoldenScenarioError, match="local shared-business"):
        run_golden_scenario(adapter, config=config, contexts=_contexts())
