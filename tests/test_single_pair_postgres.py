"""Real local PostgreSQL migration, audit, rollback and recovery rehearsal."""

import hashlib
import json
import sys
from pathlib import Path

import pytest

# The launcher's cwd supplies SQL migrations; this overlay must supply code.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if __package__:
    from .test_single_pair_plan import history
else:
    from test_single_pair_plan import history


@pytest.fixture
def postgres_dsn(request):
    from tests.test_business_api_postgres_roundtrip import postgres_dsn as fixture

    yield from fixture.__wrapped__(request)


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_actual_postgres_single_pair_atomicity_idempotency_restore(
    postgres_dsn, monkeypatch
):
    from psycopg import sql

    import business_api.single_pair_repair as single
    import business_api.split_edit_inputs as inputs
    from business_api.dependency_scopes import DependencyScope, acquire_scope
    from business_api.postgres_repository import PostgresBusinessRepository
    from business_api.repository import MutationRejected
    from tests.test_business_api_postgres_roundtrip import _run_async

    assert (
        Path(inputs.__file__)
        .resolve()
        .is_relative_to(Path(__file__).resolve().parents[1])
    )
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        persisted, previous, replacement = history()
        scope = DependencyScope(
            project_ids=("P",),
            source_records=(("speed_lark", "fixture"),),
            candidate_write=True,
            write_project_ids=("P",),
            comparison_project_ids=(),
        )
        try:
            async with repository._pool.connection() as conn:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        "select current_database() db,current_user as role"
                    )
                    assert dict(await cur.fetchone()) == {
                        "db": "costflow_shadow",
                        "role": "costflow_business",
                    }
                    await cur.execute(
                        "insert into source_transactions(source_key,record_key,amount) values('speed_lark','fixture','100')"
                    )
                    await cur.execute(
                        "insert into cloud_cost_code_dict(org_id,code,description,level) values('local','01-00-0000','General Conditions',3)"
                    )
                    await cur.execute(
                        "insert into cloud_project_master(org_id,project_id,project_number,project_name) values('local','P','1','Manual')"
                    )
                    for source in persisted:
                        row = dict(source)
                        for key in (
                            "has_manual_contract_override",
                            "is_synthetic",
                            "split_dim",
                            "is_off_process",
                        ):
                            row.pop(key, None)
                        row["is_user_modified"] = int(row["is_user_modified"])
                        for key in ("raw_json", "leaf_overrides_json", "warning_flags"):
                            row[key] = json.dumps(row[key])
                        await cur.execute(
                            sql.SQL("insert into split_rows ({}) values ({})").format(
                                sql.SQL(",").join(map(sql.Identifier, row)),
                                sql.SQL(",").join(sql.Placeholder() for _ in row),
                            ),
                            tuple(row.values()),
                        )
                async with conn.transaction(), conn.cursor() as cur:
                    before = await inputs._read_source_code_repair_rows(
                        cur, org_id="local", record_id=1
                    )
                    await cur.execute(
                        "select * from source_transactions where source_key='speed_lark' and record_key='fixture'"
                    )
                    sh = digest(dict(await cur.fetchone()))
                    await cur.execute(
                        "select code,description,desc_zh,scope_en,scope_zh,level,sort_index from cloud_cost_code_dict where org_id='local' and coalesce(is_deleted,0)=0 order by code"
                    )
                    dh = digest([dict(row) for row in await cur.fetchall()])
                    await cur.execute(
                        "select project_id,project_number,project_name from cloud_project_master where org_id='local' and coalesce(is_deleted,0)=0 order by project_id"
                    )
                    ph = digest([dict(row) for row in await cur.fetchall()])

                async def commit(cur):
                    return await inputs.commit_source_code_display_repair(
                        cur,
                        scope=scope,
                        before=before,
                        previous=previous,
                        replacement=replacement,
                        source_hash=sh,
                        dictionary_hash=dh,
                        project_dictionary_hash=ph,
                    )

                async def counts(cur):
                    result = {}
                    for table in (
                        "business_mutations",
                        "business_compute_jobs",
                        "business_revisions",
                        "business_dependency_revisions",
                    ):
                        await cur.execute("select count(*) n from " + table)
                        result[table] = (await cur.fetchone())["n"]
                    return result

                async with conn.transaction(), conn.cursor() as cur:
                    baseline_counts = await counts(cur)
                # Failure after a real row update must undo rows AND scope revisions.
                original_update = single.update

                async def fail_after_update(*args, **kwargs):
                    await original_update(*args, **kwargs)
                    raise RuntimeError("injected partial PostgreSQL write")

                monkeypatch.setattr(single, "update", fail_after_update)
                with pytest.raises(RuntimeError, match="partial PostgreSQL"):
                    async with conn.transaction(), conn.cursor() as cur:
                        await commit(cur)
                monkeypatch.setattr(single, "update", original_update)
                # Failure after actual audit + job enqueue must undo the entire commit.
                with pytest.raises(RuntimeError, match="after real enqueue"):
                    async with conn.transaction(), conn.cursor() as cur:
                        await commit(cur)
                        raise RuntimeError("injected after real enqueue")
                async with conn.transaction(), conn.cursor() as cur:
                    assert (
                        await inputs._read_source_code_repair_rows(
                            cur, org_id="local", record_id=1
                        )
                        == before
                    )
                    assert await counts(cur) == baseline_counts
                async with conn.transaction(), conn.cursor() as cur:
                    receipt = await commit(cur)
                after = receipt["after"]
                active = [row for row in after if not row["is_deleted"]]
                assert (
                    len(active) == 1
                    and active[0]["level"] == 0
                    and active[0]["split_amount"] == 100
                )
                assert (
                    active[0]["recognized_project_id"] == "P"
                    and active[0]["recognized_project_state"] == "user"
                )
                assert all(row["parent_row_id"] is None for row in after)
                assert len(receipt["queued_jobs"]) > 0
                async with conn.transaction(), conn.cursor() as cur:
                    after_counts = await counts(cur)
                    assert await commit(cur) == receipt
                    assert await counts(cur) == after_counts
                with pytest.raises(MutationRejected):
                    async with conn.transaction(), conn.cursor() as cur:
                        guard = await acquire_scope(cur, scope)
                        await inputs.apply_source_code_display_repair(
                            cur,
                            guard=guard,
                            before=before,
                            previous=previous,
                            replacement=replacement,
                            source_hash=sh,
                            dictionary_hash=dh,
                            project_dictionary_hash=ph,
                        )

                async def restore(cur):
                    guard = await acquire_scope(cur, scope)
                    return await inputs.restore_source_code_display_repair(
                        cur,
                        guard=guard,
                        before=before,
                        after=after,
                        source_hash=sh,
                        dictionary_hash=dh,
                        project_dictionary_hash=ph,
                    )

                # Real later edits, source/dictionary drift and cell overrides survive rejection.
                for change in (
                    "update split_rows set recognized_project_name='Later',revision=revision+1 where row_id='1-L1'",
                    "update source_transactions set amount='101',revision=revision+1 where record_key='fixture'",
                    "update cloud_cost_code_dict set description='Changed',revision=revision+1 where code='01-00-0000'",
                    "update cloud_project_master set project_name='Changed',revision=revision+1 where project_id='P'",
                ):
                    with pytest.raises(RuntimeError, match="revert synthetic drift"):
                        async with conn.transaction(), conn.cursor() as cur:
                            await cur.execute(change)
                            with pytest.raises(MutationRejected):
                                async with conn.transaction():
                                    await restore(cur)
                            raise RuntimeError("revert synthetic drift")
                monkeypatch.setattr(single, "update", fail_after_update)
                with pytest.raises(RuntimeError, match="partial PostgreSQL"):
                    async with conn.transaction(), conn.cursor() as cur:
                        await restore(cur)
                monkeypatch.setattr(single, "update", original_update)
                async with conn.transaction(), conn.cursor() as cur:
                    assert (
                        await inputs._read_source_code_repair_rows(
                            cur, org_id="local", record_id=1
                        )
                        == after
                    )
                    restored = await restore(cur)
                for old, row in zip(before, restored, strict=True):
                    assert {
                        k: v
                        for k, v in old.items()
                        if k not in {"revision", "updated_at"}
                    } == {
                        k: v
                        for k, v in row.items()
                        if k not in {"revision", "updated_at"}
                    }
                    assert row["revision"] == old["revision"] + 2
        finally:
            await repository._pool.close()

    _run_async(scenario())
