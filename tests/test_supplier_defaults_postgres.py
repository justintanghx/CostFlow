"""Supplier defaults survive typed edits, personal history and imported refreshes."""

import pytest

from business_api.file_imports import _apply_vendor_master
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn


async def _seed(repository):
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values"
                              "('local','22-00-0000','Plumbing',1),('local','26-00-0000','Electrical',1)")
            await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                              "values('local','trade-supplier','Trade supplier')")


async def _row(repository):
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select * from cloud_vendor_master where vendor_id='trade-supplier'")
            return await cur.fetchone()


def test_scope_suggestions_manual_edit_undo_redo_and_validation(postgres_dsn):
    _run_async(_edits(postgres_dsn))


async def _edits(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="supplier-editor", role="super_admin")
    await _seed(repository)
    await _commit(repository, user, "vendor_master", "trade-supplier", revision=0,
                  payload={"field_key": "vendor_scope_of_work", "new_value": "Plumbing; Electrical"})
    row = await _row(repository)
    assert row["scope_cost_codes"] == "22-00-0000; 26-00-0000"
    assert not row["scope_codes_manual"]
    # The asynchronous cache stamp must not make the user's retained edit stale.
    from business_api.supplier_scope_codes import refresh_automatic_supplier_codes

    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await refresh_automatic_supplier_codes(cur)
    await _commit(repository, user, "vendor_master", "trade-supplier", revision=row["revision"],
                  payload={"field_key": "vendor_scope_cost_codes", "new_value": "26–00–0000"})
    row = await _row(repository)
    assert row["scope_cost_codes"] == "26-00-0000" and row["scope_codes_manual"]
    history = await repository.edit_history(user=user)
    edit_id = history["undo"][0]["action_id"]
    await _move(repository, user, direction="undo", target=edit_id, revision=history["revision"])
    row = await _row(repository)
    assert row["scope_cost_codes"] == "22-00-0000; 26-00-0000" and not row["scope_codes_manual"]
    history = await repository.edit_history(user=user)
    await _move(repository, user, direction="redo", target=edit_id, revision=history["revision"])
    row = await _row(repository)
    assert row["scope_cost_codes"] == "26-00-0000" and row["scope_codes_manual"]
    await _commit(repository, user, "vendor_master", "trade-supplier", revision=row["revision"],
                  payload={"field_key": "vendor_scope_of_work", "new_value": "Plumbing"})
    row = await _row(repository)
    assert row["scope_cost_codes"] == "26-00-0000" and row["scope_codes_manual"]
    history = await repository.edit_history(user=user)
    with pytest.raises(MutationRejected, match="cost_code_not_in_dictionary"):
        await _commit(repository, user, "vendor_master", "trade-supplier", revision=row["revision"],
                      payload={"field_key": "vendor_scope_cost_codes", "new_value": "22-00-9999"})
    assert await _row(repository) == row
    assert await repository.edit_history(user=user) == history


def test_unchanged_supplier_scope_is_not_recognized_again(postgres_dsn, monkeypatch):
    _run_async(_cache(postgres_dsn, monkeypatch))


async def _cache(dsn, monkeypatch):
    from business_api import supplier_scope_codes as module

    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    observed = []
    original = module.suggest_supplier_codes

    def recognize(scope, index):
        observed.append(scope)
        return original(scope, index)

    monkeypatch.setattr(module, "suggest_supplier_codes", recognize)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("update cloud_vendor_master set scope_of_work='Plumbing' where vendor_id='trade-supplier'")
            await module.refresh_automatic_supplier_codes(cur)
            first_count = len(observed)
            assert first_count > 0
            await module.refresh_automatic_supplier_codes(cur)
            assert len(observed) == first_count
            await cur.execute("select scope_cost_codes,scope_codes_manual from cloud_vendor_master where vendor_id='trade-supplier'")
            assert await cur.fetchone() == {"scope_cost_codes": "22-00-0000", "scope_codes_manual": False}


def test_supplier_import_preserves_manual_defaults_and_rejects_batch_before_writes(postgres_dsn):
    _run_async(_imports(postgres_dsn))


async def _imports(dsn):
    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    with pytest.raises(ValueError, match="supplier_import_row_9"):
        await repository.validate_supplier_import([{"vendor_name": "Invalid supplier", "scope_cost_codes": "22-00-9999", "source_row": 9}])
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await _apply_vendor_master(cur, [{"vendor_id": "trade-supplier", "vendor_name": "Trade supplier",
                                             "scope_of_work": "Plumbing", "scope_cost_codes": "26-00-0000;22-00-0000"}])
            await _apply_vendor_master(cur, [{"vendor_id": "trade-supplier", "vendor_name": "Trade supplier",
                                             "scope_of_work": "Electrical"}])
            await cur.execute("select scope_cost_codes,scope_codes_manual from cloud_vendor_master where vendor_id='trade-supplier'")
            assert await cur.fetchone() == {"scope_cost_codes": "26-00-0000; 22-00-0000", "scope_codes_manual": True}
            with pytest.raises(ValueError, match="supplier_import_row_9"):
                await _apply_vendor_master(cur, [
                    {"vendor_id": "new-valid", "vendor_name": "Valid supplier", "scope_of_work": "Plumbing"},
                    {"vendor_id": "new-invalid", "vendor_name": "Invalid supplier", "scope_cost_codes": "22-00-9999", "source_row": 9},
                ])
            await cur.execute("select count(*) as n from cloud_vendor_master where vendor_id in ('new-valid','new-invalid')")
            assert (await cur.fetchone())["n"] == 0
