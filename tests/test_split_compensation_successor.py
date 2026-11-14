"""Bound-successor regressions on the existing exact compensation boundary."""

import asyncio
import copy

import pytest
from pydantic import ValidationError

from business_api.models import ComputeJobStartRequest
from business_api.repository import MutationRejected
from business_api.split_compensation import validate_split_compensation
from tests.test_business_api_runtime_events import (
    _split_compensation_body,
    _SplitCompensationCursor,
    _start_split_compensation,
)
from tests.test_business_api_runtime_events import (
    split_permissions as _base_permissions,
)


@pytest.fixture
def split_permissions(monkeypatch):
    return _base_permissions.__wrapped__(monkeypatch)


class _SuccessorCursor(_SplitCompensationCursor):
    def __init__(self):
        super().__init__()
        self.prior = []
        self.latest = {"record-1": 7, "record-2": 7}
        second = copy.deepcopy(self.sources[0])
        second["record_key"] = "record-2"
        self.sources.append(second)
        self.old["request_scope"]["source_records"].append(
            {"source_key": "payment_lark", "record_key": "record-2"}
        )

    async def execute(self, sql, params=()):
        text = " ".join(sql.split())
        if "split_compensation_target" in text and params[0] != self.old["job_id"]:
            self.queries.append((text, params))
            self.result = [row for row in self.prior if row["job_id"] == params[0]]
        elif "request_scope->'split_compensation'" in text:
            self.queries.append((text, params))
            self.result = [*self.prior, *([self.saved] if self.saved else [])]
        elif "split_compensation_sources" in text:
            self.queries.append((text, params))
            selected = set(zip(params[2], params[3], strict=True))
            self.result = [
                dict(
                    row,
                    stale_count=int(
                        params[0] is not None and self.latest[row["record_key"]] != params[0]
                    ),
                )
                for row in self.sources
                if (row["source_key"], row["record_key"]) in selected
            ]
        else:
            await super().execute(sql, params)


def _completed_predecessor(cur):
    body = _split_compensation_body()
    body["split_compensation"]["source_records"] = copy.deepcopy(
        cur.old["request_scope"]["source_records"]
    )
    asyncio.run(_start_split_compensation(cur, body))
    prior = copy.deepcopy(cur.saved)
    prior.update(
        status="succeeded",
        output_revision=9,
        owner_user_id="u1",
        cancel_requested_at=None,
        output_source_key="",
        output_source_batch_id="",
    )
    cur.prior.append(prior)
    cur.saved = cur.mutation = None
    cur.latest = dict.fromkeys(cur.latest, 9)
    body = _split_compensation_body()
    body["idempotency_key"] = "successor-one"
    body["split_compensation"].update(
        predecessor_job_id=prior["job_id"], expected_predecessor_output_revision=9
    )
    return body


def _global_native_queue(cur):
    for job in (cur.old, *cur.downstream):
        job["project_ids"] = []
        job["request_scope"].update(scope_kind="global", global_reason="explicit_repair",
                                   write_project_ids=[], comparison_project_ids=[])
        if job["job_type"] not in {"rebuild_split_rows", "rebuild_vendor_resolution"}:
            job["request_scope"].pop("source_records", None)


@pytest.mark.parametrize(
    "change",
    [
        {"predecessor_job_id": "prior"},
        {"expected_predecessor_output_revision": 9},
        {"predecessor_job_id": "", "expected_predecessor_output_revision": 9},
        {"predecessor_job_id": "old-split", "expected_predecessor_output_revision": 9},
        {"predecessor_job_id": "prior", "expected_predecessor_output_revision": True},
        {"predecessor_job_id": "prior", "expected_predecessor_output_revision": "9"},
        {"predecessor_job_id": "prior", "expected_predecessor_output_revision": 0},
    ],
)
def test_split_compensation_successor_requires_paired_strict_identity(change):
    body = _split_compensation_body()
    body["split_compensation"].update(change)
    with pytest.raises(ValidationError):
        ComputeJobStartRequest(**body)


@pytest.mark.parametrize("native_global", [False, True])
def test_split_compensation_successor_retains_root_subset_and_mutex(split_permissions, native_global):
    cur = _SuccessorCursor()
    if native_global:
        _global_native_queue(cur)
    body = _completed_predecessor(cur)
    before = copy.deepcopy((cur.old, cur.prior))
    first = asyncio.run(_start_split_compensation(cur, body))
    scope = cur.saved["request_scope"]
    assert scope["scope_kind"] == ("global" if native_global else "records")
    assert scope["source_records"] == body["split_compensation"]["source_records"]
    assert len(scope["source_records"]) == 1
    assert len(cur.prior[0]["request_scope"]["source_records"]) == 2
    assert scope["split_compensation"]["compensates_job_id"] == "old-split"
    assert scope["split_compensation"]["expected_output_revision"] == 7
    assert scope["split_compensation"]["expected_predecessor_output_revision"] == 9
    assert (
        scope["split_compensation"]["input_hash"]
        != cur.prior[0]["request_scope"]["split_compensation"]["input_hash"]
    )
    job = {**cur.saved, "_dependency_guard": object()}
    asyncio.run(validate_split_compensation(cur, job))
    cur.latest["record-1"] = 10
    asyncio.run(validate_split_compensation(cur, job, after_output=True))
    assert asyncio.run(_start_split_compensation(cur, body)).job_id == first.job_id
    assert (cur.old, cur.prior) == before
    assert any(params == ("split-compensation:old-split",) for _, params in cur.queries)
    assert not any(
        params == ("split-compensation:" + cur.prior[0]["job_id"],) for _, params in cur.queries
    )
    assert all(
        params
        == (
            "old-operation",
            list(
                (
                    "rebuild_vendor_resolution",
                    "recalculate_supplier_rollups",
                    "recalculate_contract_rollups",
                    "recalculate_project_rollups",
                )
            ),
        )
        for sql, params in cur.queries
        if "split_compensation_downstream" in sql
    )
    changed = {**body, "idempotency_key": "another-successor"}
    with pytest.raises(MutationRejected, match="already have a compensation"):
        asyncio.run(_start_split_compensation(cur, changed))


@pytest.mark.parametrize("fault", ["reason", "writes", "comparison", "non_native", "owner",
    "vendor_scope", "vendor_records", "terminal_records", "missing_terminal", "consumed", "foreign_record"])
def test_native_global_compensation_keeps_exact_scope_and_unconsumed_proofs(split_permissions, fault):
    cur = _SuccessorCursor()
    _global_native_queue(cur)
    body = _split_compensation_body()
    if fault == "reason":
        cur.old["request_scope"]["global_reason"] = "bootstrap"
    elif fault == "writes":
        cur.old["request_scope"]["write_project_ids"] = ["p1"]
    elif fault == "comparison":
        cur.old["request_scope"]["comparison_project_ids"] = ["p1"]
    elif fault == "non_native":
        cur.old["request_scope"]["source_contract_rebuild"] = False
    elif fault == "owner":
        cur.old["owner_user_id"] = "other"
    elif fault == "vendor_scope":
        cur.downstream[0]["request_scope"]["global_reason"] = "shared_rule_change"
    elif fault == "vendor_records":
        cur.downstream[0]["request_scope"]["source_records"] = []
    elif fault == "terminal_records":
        cur.downstream[-1]["request_scope"]["source_records"] = []
    elif fault == "missing_terminal":
        cur.downstream.pop()
    elif fault == "consumed":
        cur.downstream[-1]["attempts"] = 1
    else:
        body["split_compensation"]["source_records"][0]["record_key"] = "foreign-record"
    before = copy.deepcopy((cur.old, cur.downstream))
    with pytest.raises(MutationRejected):
        asyncio.run(_start_split_compensation(cur, body))
    assert (cur.old, cur.downstream) == before
    assert cur.saved is None and cur.mutation is None


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "owner",
        "status",
        "cancelled",
        "revision",
        "output",
        "root",
        "root_revision",
        "proof_owner",
        "scope",
        "chain",
        "latest_leaf",
        "old_leaf",
        "source_drift",
        "sibling_drift",
        "manual_drift",
        "other_overlap",
        "downstream",
    ],
)
def test_split_compensation_successor_rejects_unbound_evidence(split_permissions, fault):
    cur = _SuccessorCursor()
    body = _completed_predecessor(cur)
    prior = cur.prior[0]
    proof = prior["request_scope"]["split_compensation"]
    if fault == "missing":
        body["split_compensation"]["predecessor_job_id"] = "absent"
    if fault == "owner":
        prior["owner_user_id"] = "other"
    if fault == "status":
        prior["status"] = "failed"
    if fault == "cancelled":
        prior["cancel_requested_at"] = "now"
    if fault == "revision":
        prior["output_revision"] = 8
    if fault == "output":
        prior["output_source_batch_id"] = "different"
    if fault == "root":
        proof["compensates_job_id"] = "other-root"
    if fault == "root_revision":
        proof["expected_output_revision"] = 6
    if fault == "proof_owner":
        proof["owner_user_id"] = "other"
    if fault == "scope":
        prior["request_scope"]["source_records"] = []
    if fault == "chain":
        proof["predecessor_job_id"] = "ancestor"
    if fault == "latest_leaf":
        cur.latest["record-1"] = 10
    if fault == "old_leaf":
        cur.latest["record-1"] = 7
    if fault == "source_drift":
        cur.sources[0]["source_input"]["amount"] = 9
    if fault == "sibling_drift":
        cur.sources[1]["source_input"]["amount"] = 9
    if fault == "manual_drift":
        cur.hashes["cell_state"] = "manual-change"
    if fault == "other_overlap":
        cur.prior.append({**copy.deepcopy(prior), "job_id": "other"})
    if fault == "downstream":
        cur.downstream[0]["attempts"] = 1
    with pytest.raises(MutationRejected):
        asyncio.run(_start_split_compensation(cur, body))
    assert cur.saved is None and cur.mutation is None


@pytest.mark.parametrize("after_output", [False, True])
@pytest.mark.parametrize(
    "fault", ["manual", "retained_pin", "source", "sibling", "owner", "overlap", "downstream"]
)
def test_split_compensation_successor_worker_rechecks_before_and_after(
    split_permissions, after_output, fault
):
    cur = _SuccessorCursor()
    body = _completed_predecessor(cur)
    asyncio.run(_start_split_compensation(cur, body))
    job = {**cur.saved, "_dependency_guard": object()}
    if fault == "manual":
        cur.hashes["split_rows"] = "manual-changed"
    if fault == "retained_pin":
        cur.hashes["business_retained_flow_recognition"] = "pin-changed"
    if fault == "source":
        cur.sources[0]["source_input"]["amount"] = 9
    if fault == "sibling":
        cur.sources[1]["source_input"]["amount"] = 9
    if fault == "owner":
        cur.prior[0]["owner_user_id"] = "other"
    if fault == "overlap":
        cur.prior.append({**copy.deepcopy(cur.saved), "job_id": "other"})
    if fault == "downstream":
        cur.downstream[0]["attempts"] = 1
    with pytest.raises(MutationRejected):
        asyncio.run(validate_split_compensation(cur, job, after_output=after_output))


def test_split_compensation_legacy_idempotency_payload_has_no_new_null_fields(split_permissions):
    cur = _SplitCompensationCursor()
    body = _split_compensation_body()
    first = asyncio.run(_start_split_compensation(cur, body))
    assert cur.mutation["payload"]["split_compensation"] == body["split_compensation"]
    body["split_compensation"].update(
        predecessor_job_id=None, expected_predecessor_output_revision=None
    )
    assert asyncio.run(_start_split_compensation(cur, body)).job_id == first.job_id


def test_split_compensation_cannot_rebase_root_to_compensation(split_permissions):
    cur = _SuccessorCursor()
    body = _completed_predecessor(cur)
    body["split_compensation"] = {
        "compensates_job_id": cur.prior[0]["job_id"],
        "expected_output_revision": 9,
        "source_records": body["split_compensation"]["source_records"],
    }
    with pytest.raises(MutationRejected, match="original native root"):
        asyncio.run(_start_split_compensation(cur, body))
    assert cur.saved is None
