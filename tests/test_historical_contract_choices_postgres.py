"""Original recovery entry releasing reviewed choices without replacing the ledger."""

import json

import pytest

from business_api import historical_contract_choices as choices
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.sessions import PostgresSessionChecker
from business_api.source_contract_import import digest
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_source_contract_recovery_entry import Auth, app_with_repository, request
from tests.test_source_contract_recovery_entry_postgres import HEADERS, prepare

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_release_exact_choice_set_and_recover(postgres_dsn, monkeypatch):
    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="user-1", role="admin")
        sessions = PostgresSessionChecker(postgres_dsn, connection_pool=repo._pool)
        app = app_with_repository(repo, auth=Auth(user), sessions=sessions)
        try:
            async with repo._pool.connection() as conn:
                for i in range(13):
                    rid = f"choice-{i}"
                    ids = json.dumps(["old"] if i < 12 else [])
                    cells = json.dumps(
                        {"attributed_contract": "old", "split_amount": "40"}
                        if i < 12
                        else {"attributed_contract": ""}
                    )
                    await conn.execute(
                        """insert into source_transactions(record_key,source_key,amount,raw_json)
                        values(%s,'speed_lark','40','{}')""",
                        (rid,),
                    )
                    await conn.execute(
                        """insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,
                        recognized_project_id,recognized_cost_code,recognized_cost_code_state,split_amount,
                        is_user_modified,leaf_overrides_json) values('local',%s,%s,%s,1,1,'S0047','06-11-0030',
                        'user',40,1,%s)""",
                        (rid, 5000 + i, rid, cells),
                    )
                    await conn.execute(
                        """insert into cloud_contract_row_overrides
                        (org_id,row_id,contract_ids_json,raw_json,revision) values('local',%s,%s,'{}',7)""",
                        (rid, ids),
                    )
            rebuild = await prepare(repo, user)
            monkeypatch.setattr(choices, "REBUILD_ID", rebuild)
            async with repo._pool.connection() as conn:
                saved = await (
                    await conn.execute(
                        "select before_snapshot,after_snapshot "
                        "from business_source_contract_rebuilds where rebuild_id=%s",
                        (rebuild,),
                    )
                ).fetchone()
                before, after = saved["before_snapshot"], saved["after_snapshot"]
                b, a, s = (
                    {r["row_id"]: r for r in snap[tab]}
                    for snap, tab in (
                        (before, "cloud_contract_row_overrides"),
                        (after, "cloud_contract_row_overrides"),
                        (after, "split_rows"),
                    )
                )
                monkeypatch.setattr(
                    choices,
                    "_REVIEWED",
                    frozenset(
                        digest([b[k], a[k], s[k]]) for k in [f"choice-{i}" for i in range(12)]
                    ),
                )
            path = f"/imports/contracts/rebuilds/{rebuild}"

            async def release():
                return await request(
                    app,
                    path=path + "/prior-choices/release",
                    headers=HEADERS,
                    body={"base_revision": 7},
                )

            async with repo._pool.connection() as conn:
                await conn.execute(
                    "update split_rows set revision=revision+1 where row_id='choice-6'"
                )
            assert (await release()).status_code == 409
            async with repo._pool.connection() as conn:
                assert (
                    await (
                        await conn.execute(
                            "select count(*) n from cloud_contract_row_overrides where is_deleted=1"
                        )
                    ).fetchone()
                )["n"] == 0
                await conn.execute(
                    "update split_rows set revision=revision-1 where row_id='choice-6'"
                )
            res = await release()
            assert res.status_code == 200, res.text
            data = res.json()
            assert data["queued_job_count"] == 5 and not data["reused_job_ids"]
            assert (await release()).json()["replayed"] is True
            async with repo._pool.connection() as conn:
                rows = await (
                    await conn.execute("""select s.row_id,s.leaf_overrides_json,s.recognized_cost_code_state,
                    s.split_amount,s.raw_json,a.is_deleted from split_rows s join cloud_contract_row_overrides a
                    using(org_id,row_id) where s.row_id like 'choice-%'""")
                ).fetchall()
                assert len(rows) == 13
                for row in rows:
                    cells = json.loads(row["leaf_overrides_json"])
                    if row["row_id"] == "choice-12":
                        assert cells == {"attributed_contract": ""} and not row["is_deleted"]
                    else:
                        assert cells == {"split_amount": "40"} and row["is_deleted"] == 1
                        assert (
                            json.loads(row["raw_json"])["contract_attribution_origin"]
                            == "automatic"
                        )
                        assert (
                            row["recognized_cost_code_state"] == "user"
                            and float(row["split_amount"]) == 40
                        )
                jobs = await (
                    await conn.execute(
                        "select project_ids,request_scope from business_compute_jobs "
                        "where audit_id=%s",
                        (data["audit_id"],),
                    )
                ).fetchall()
                assert len(jobs) == 5 and all(j["project_ids"] == ["S0047"] for j in jobs)
                assert all(len(j["request_scope"]["source_records"]) == 12 for j in jobs)
            assert (
                await request(app, method="GET", path=path + "/prior-choices", headers=HEADERS)
            ).json()["recovery"]["audit_id"] == data["audit_id"]
            undo = await request(
                app,
                path=path + "/restore",
                headers={**HEADERS, "Idempotency-Key": "exact-rollback"},
                body={"base_revision": 8},
            )
            assert undo.status_code == 200, undo.text
        finally:
            await repo._pool.close()

    _run_async(work())


def test_only_queued_original_jobs_covering_all_records_are_reused():
    from unittest.mock import AsyncMock

    records = (("speed_lark", "a"), ("speed_lark", "b"))
    scoped = {"source_records": [{"source_key": s, "record_key": r} for s, r in records]}
    jobs = [
        {
            "job_type": kind,
            "job_id": kind,
            "status": "queued",
            "request_scope": scoped if kind.startswith("rebuild") else {"scope_kind": "global"},
        }
        for kind in (
            "rebuild_split_rows",
            "rebuild_vendor_resolution",
            "recalculate_contract_rollups",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        )
    ]

    async def work():
        cur = AsyncMock()
        cur.fetchall.return_value = jobs
        assert set(await choices.pending_original_jobs(cur, records)) == {
            job["job_id"] for job in jobs
        }
        jobs[0]["status"] = "leased"
        assert await choices.pending_original_jobs(cur, records) == []
        jobs[0]["status"] = "queued"
        assert await choices.pending_original_jobs(cur, (*records, ("speed_lark", "c"))) == []
        jobs[-1]["status"] = "succeeded"
        assert await choices.pending_original_jobs(cur, records) == []

    _run_async(work())
