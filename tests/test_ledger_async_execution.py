"""Ledger CPU work must leave the actual async API available and drain on cancel."""

from __future__ import annotations

import asyncio
import threading
import uuid
from dataclasses import asdict

import httpx
import pytest

from business_api import financial_ledger_accounting as accounting
from business_api.app import create_app
from business_api.repository import InMemoryBusinessRepository
from costflow.services.financial_ledger import RULE_VERSION, PaymentLine
from tests.test_business_api_contracts import FakeAuthBackend, FakeSessionChecker, _settings


def _request():
    return {
        "project_id": "project-1",
        "rule_version": RULE_VERSION,
        "currency": "USD",
        "currency_confirmed": True,
        "mode": "complete",
        "lines": [
            asdict(
                PaymentLine(
                    uuid.uuid4().hex,
                    "Ledger",
                    2,
                    "-100",
                    payee="Recipient",
                    payment_date="2026-09-01",
                )
            )
        ],
    }


def _app(monkeypatch):
    from costflow.cost_code import CostCodeIndex

    async def context(*_args, **_kwargs):
        return {
            "rows": [],
            "groups": (),
            "vendors": [],
            "dictionary": [],
            "aliases": {},
            "ledger": {},
            "links": {},
            "flags": {},
            "index": CostCodeIndex([]),
            "flow_hash": "",
            "authority_hash": "",
        }

    monkeypatch.setattr(accounting, "_context", context)

    class Repository(InMemoryBusinessRepository):
        async def preview_financial_ledger(self, payload, *, user):
            public, *_ = await accounting.prepare_accounting(None, payload, user)
            return public

    return create_app(
        _settings(),
        repository=Repository(),
        auth_backend=FakeAuthBackend(),
        session_checker=FakeSessionChecker(),
    )


def test_ledger_preview_leaves_health_responsive_and_rejects_excess_work(monkeypatch):
    async def scenario():
        app = _app(monkeypatch)
        entered, release = threading.Event(), threading.Event()
        original = accounting.compare_ledger
        worker_ids = []
        owner_thread = threading.get_ident()

        def paused_comparison(*args, **kwargs):
            worker_ids.append(threading.get_ident())
            entered.set()
            assert release.wait(2), "ledger CPU preparation blocked the API event loop"
            return original(*args, **kwargs)

        monkeypatch.setattr(accounting, "compare_ledger", paused_comparison)
        headers = {"Authorization": "Bearer admin-token", "X-CostFlow-Client-Version": "2.3.0"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            pending = asyncio.create_task(
                client.post("/financial-ledgers/preview", headers=headers, json=_request())
            )
            try:
                assert await asyncio.to_thread(entered.wait, 1)
                response = await asyncio.wait_for(client.get("/health"), 0.5)
                assert response.status_code == 200
                busy = await asyncio.wait_for(
                    client.post("/financial-ledgers/preview", headers=headers, json=_request()), 0.5
                )
                assert busy.status_code == 503
                assert busy.json()["code"] == "ledger_accounting_busy"
                assert busy.headers["Retry-After"] == "1"
                assert worker_ids == [worker_ids[0]] and worker_ids[0] != owner_thread
            finally:
                release.set()
                result = await pending
            assert result.status_code == 200, result.text
            assert len(result.json()["changes"]) == 1
            assert (
                await client.post("/financial-ledgers/preview", headers=headers, json=_request())
            ).status_code == 200

    asyncio.run(scenario())


def test_ledger_cancel_keeps_worker_slot_until_pure_work_finishes(monkeypatch):
    async def scenario():
        app = _app(monkeypatch)
        entered, release = threading.Event(), threading.Event()
        original = accounting.compare_ledger

        def paused_comparison(*args, **kwargs):
            entered.set()
            assert release.wait(2)
            return original(*args, **kwargs)

        monkeypatch.setattr(accounting, "compare_ledger", paused_comparison)
        headers = {"Authorization": "Bearer admin-token", "X-CostFlow-Client-Version": "2.3.0"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            pending = asyncio.create_task(
                client.post("/financial-ledgers/preview", headers=headers, json=_request())
            )
            try:
                assert await asyncio.to_thread(entered.wait, 1)
                pending.cancel()
                await asyncio.sleep(0)
                assert not pending.done()
                blocked = await client.post(
                    "/financial-ledgers/preview", headers=headers, json=_request()
                )
                assert blocked.status_code == 503
            finally:
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await pending
            assert (
                await client.post("/financial-ledgers/preview", headers=headers, json=_request())
            ).status_code == 200

    asyncio.run(scenario())
