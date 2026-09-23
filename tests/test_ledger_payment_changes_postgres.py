import json
import uuid
from copy import deepcopy
from dataclasses import asdict

import httpx
import pytest

from costflow.services.financial_ledger import PaymentLine
from costflow.services.financial_ledger_decisions import make_decision, refresh_candidates
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_ledger_decision_accounting_postgres import _preview_commit
from tests.test_ledger_source_readiness_postgres import _start

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_corrected_payment_is_published_with_original_and_cannot_be_overwritten_by_reimport(postgres_dsn, monkeypatch):
    async def scenario():
        repository, app, headers, request, *_ = await _start(postgres_dsn)
        try:
            original = PaymentLine(**request["lines"][0])
            request.update(payment_edit_protocol=1, base_ledger_revision=0, payment_changes=[{
                "change_id": uuid.uuid4().hex, "line_id": original.line_id, "action": "correct",
                "source_signature": original.content_signature(), "values": {"raw_amount": "-120"}}])
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                async def decide(payload):
                    response = await client.post("/financial-ledgers/candidates", headers=headers, json=payload)
                    assert response.status_code == 200, response.text
                    draft = refresh_candidates(payload, response.json())
                    leaf = response.json()["rows"][0]["row_id"]
                    decision = make_decision(draft, line_ids=[original.line_id], leaf_ids=[leaf],
                        allocations=[{"leaf_id": leaf, "project_id": "project-1", "amount": "120"}],
                        decision_id=(payload.get("match_decisions") or [{}])[0].get("decision_id"))
                    return {**payload, "decision_protocol": "ledger_decisions.v1", "match_decisions": [decision],
                        "candidate_revision": response.json()["candidate_revision"]}

                payload = await decide(request)
                from business_api import postgres_mutations
                from business_api.repository import MutationRejected
                from tests.test_ledger_source_readiness_postgres import _TABLES, _command
                from tests.test_projection_replay_postgres import _business_hashes
                tables = (*_TABLES, "split_rows", "business_compute_jobs", "business_edit_history", "cloud_off_process_payments")
                before = await _business_hashes(repository, tables)
                preview_response = await client.post("/financial-ledgers/preview", headers=headers, json=payload)
                assert preview_response.status_code == 200 and not preview_response.json()["blocked"], preview_response.text
                assert await _business_hashes(repository, tables) == before
                command = _command(preview_response.json())
                commit_headers = {**headers, "Idempotency-Key": command["client_mutation_id"]}
                original_mutate = postgres_mutations.apply_split_row_mutation
                async def fail_after_write(cur, body, user):
                    await original_mutate(cur, body, user)
                    raise MutationRejected(409, "injected_payment_failure", "after real leaf write")
                with monkeypatch.context() as patch:
                    patch.setattr(postgres_mutations, "apply_split_row_mutation", fail_after_write)
                    rejected = await client.post("/financial-ledgers/commit", headers=commit_headers, json=command)
                    assert rejected.status_code == 409 and rejected.json()["code"] == "injected_payment_failure", rejected.text
                assert await _business_hashes(repository, tables) == before
                response = await client.post("/financial-ledgers/commit", headers=commit_headers, json=command)
                assert response.status_code == 200, response.text
                receipt = response.json()
                after = await _business_hashes(repository, tables)
                replay = await client.post("/financial-ledgers/commit", headers=commit_headers, json=command)
                assert replay.status_code == 200 and replay.json() == receipt
                assert await _business_hashes(repository, tables) == after
                authority = receipt["authoritative"]
                saved = authority["import_context"]
                assert saved["original_lines"] == json.loads(json.dumps([asdict(original)]))
                assert authority["ledger_lines"][0]["raw_amount"] == "-120"
                assert saved["payment_adjustments"][original.line_id]["values"]["raw_amount"] == "-120"
                assert saved["adjustment_log"][0]["user_id"]
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed, jobs.model_dump()
                incoming = deepcopy(asdict(original))
                incoming.update(line_id=uuid.uuid4().hex, raw_amount="-200")
                reimport = {**request, "lines": [incoming], "payment_changes": [], "base_ledger_revision": receipt["revision"],
                    "previous_lines": saved["original_lines"], "published_adjustments": saved["payment_adjustments"],
                    "prior_links": {incoming["line_id"]: original.line_id}, "decision_protocol": "ledger_decisions.v1",
                    "match_decisions": saved["match_decisions"]}
                rejected = await client.post("/financial-ledgers/preview", headers=headers, json=reimport)
                assert rejected.status_code == 409 and "ledger_payment_review_required" in rejected.text, rejected.text
                reimport["payment_changes"] = [{"change_id": uuid.uuid4().hex, "line_id": original.line_id,
                    "action": "keep", "values": {}, "source_signature": PaymentLine(**incoming).content_signature()}]
                reimport = await decide(reimport)
                _, second = await _preview_commit(client, headers, reimport)
                assert second["authoritative"]["ledger_lines"][0]["raw_amount"] == "-120"
                assert second["authoritative"]["import_context"]["original_lines"][0]["raw_amount"] == "-200"
                stale = await client.post("/financial-ledgers/preview", headers=headers, json=reimport)
                assert stale.status_code == 409 and "ledger_version_stale" in stale.text, stale.text
                saved = second["authoritative"]["import_context"]
                originals = saved["original_lines"]
                delete = {**request, "lines": originals, "previous_lines": originals,
                    "prior_links": {original.line_id: original.line_id}, "base_ledger_revision": second["revision"],
                    "decision_protocol": "ledger_decisions.v1", "match_decisions": [],
                    "published_adjustments": saved["payment_adjustments"], "payment_changes": [{
                        "change_id": uuid.uuid4().hex, "line_id": original.line_id, "action": "delete", "values": {},
                        "source_signature": PaymentLine(**originals[0]).content_signature()}]}
                _, deleted = await _preview_commit(client, headers, delete)
                assert deleted["authoritative"]["ledger_lines"] == []
                assert deleted["authoritative"]["import_context"]["original_lines"] == originals
                assert deleted["authoritative"]["import_context"]["payment_adjustments"][original.line_id]["deleted"]
        finally:
            await repository._pool.close()
    _run_async(scenario())
