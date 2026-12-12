"""Real contract OCC triggers, cascade restoration and individual ownership."""

import asyncio
import uuid
from io import BytesIO

import pytest

from business_api.models import MutationBatchRequest, MutationDryRunRequest, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected, RevisionConflict
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move
from tests.test_master_edit_history_postgres import _commit

postgres_dsn = _postgres_dsn


async def _fixture(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update cloud_project_master set project_name='History project' where project_id='project-1'")
                await cur.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_no,contract_name,contract_amount,raw_json) "
                                  "values('contract-1','local','project-1','C001','Demolition',51000,'{\"source\":\"retained\"}')")
                await cur.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,split_amount,is_deleted) "
                                  "values('line-1','local','contract-1','project-1',30000,0),"
                                  "('line-2','local','contract-1','project-1',21000,1)")
        return repository, user
    except BaseException:
        await repository._pool.close()
        raise


async def _state(repository):
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select id,is_deleted,revision from cloud_contract_ledger_lines order by id")
            return [dict(row) for row in await cur.fetchall()]


def test_ordinary_contract_file_preserves_source_lines_and_manual_changes(postgres_dsn):
    _run_async(_ordinary_contract_file(postgres_dsn))


def test_undo_restores_legacy_award_evidence(postgres_dsn):
    _run_async(_undo_legacy_award(postgres_dsn))


async def _undo_legacy_award(dsn):
    repository, user = await _fixture(dsn)
    provider = PostgresReadModelProvider(dsn)
    try:
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """update cloud_contract_ledger set award_status='won',
                        raw_json='{"award_status":"won","raw":{"award_status":"Not awarded"}}',
                        revision=revision+1
                       where id='contract-1'""",
                )
        before = await asyncio.to_thread(provider.contract_ledger, project_ids=("project-1",))
        assert before["contracts"][0]["effective_award_status"] == "lost"
        await _commit(repository, user, "contract_ledger", "contract-1", revision=before["contracts"][0]["revision"],
                      payload={"project_id": "project-1", "field_key": "award_status", "new_value": "won"})
        confirmed = await asyncio.to_thread(provider.contract_ledger, project_ids=("project-1",))
        assert confirmed["contracts"][0]["effective_award_status"] == "won"
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"],
                    revision=history["revision"])
        reverted = await asyncio.to_thread(provider.contract_ledger, project_ids=("project-1",))
        assert reverted["contracts"][0]["effective_award_status"] == "lost"
    finally:
        provider.close()
        await repository._pool.close()


async def _ordinary_contract_file(dsn):
    from openpyxl import Workbook

    from business_api.file_imports import apply_business_file_import, parse_import_file
    from business_api.impact import ImpactGraph

    repository, user = await _fixture(dsn)
    provider = PostgresReadModelProvider(dsn)
    try:
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """insert into cloud_vendor_master(org_id,vendor_id,vendor_name,recognition_aliases)
                    values('local','VEN-FILE','Acme Framing LLC','["Alpha Crew"]')""",
                )
                await cur.execute(
                    """insert into cloud_cost_code_dict(org_id,code,description,level)
                    values('local','06-11-0010','Rough Framing',3),
                          ('local','09-24-0010','Cement Stucco',3)""",
                )

        def workbook(second_amount, *, duplicate_alias=False):
            book = Workbook()
            sheet = book.active
            sheet.append(["Project", "Scope", "Vendor", "Contract Amount", "Award Status",
                          "Contract Split Cost Code", "Contract Amount Split by Project & Cost Code", "Line Description"])
            sheet.append(["History project", "Exterior", "Alpha Crew", 100, "Awarded",
                          "06-11-0010", 60, "Cement Stucco"])
            owner = ["History project", "Exterior", "Acme Framing LLC", 100, "Awarded"] if duplicate_alias else [None] * 5
            sheet.append([*owner, "99-99-9999", second_amount, "Cement Stucco"])
            sheet.append(["History project", "Bid", "Acme Framing North", 70, False, "06-11-0010", 70])
            stream = BytesIO()
            book.save(stream)
            stream.seek(0)
            return parse_import_file(import_type="contract_ledger", filename="ordinary.xlsx", stream=stream)

        async def import_file(second_amount, *, duplicate_alias=False):
            result = await apply_business_file_import(
                repository, workbook(second_amount, duplicate_alias=duplicate_alias), user=user,
                impact=ImpactGraph().resolve("import", "contract_ledger"),
                operation_id=uuid.uuid4().hex, diagnostics_id=uuid.uuid4().hex,
                idempotency_key=uuid.uuid4().hex,
            )
            assert result["rows_imported"] == 2

        await import_file(40)
        surface = await asyncio.to_thread(provider.contract_ledger, project_ids=("project-1",))
        exterior = next(row for row in surface["contracts"] if row["contract_name"] == "Exterior")
        bid = next(row for row in surface["contracts"] if row["contract_name"] == "Bid")
        assert (exterior["vendor_name"], exterior["vendor_id"], exterior["effective_award_status"]) == (
            "Alpha Crew", "VEN-FILE", "won",
        )
        assert (bid["vendor_name"], bid["vendor_id"], bid["effective_award_status"]) == (
            "Acme Framing North", "", "lost",
        )
        split = [row for row in surface["lines"] if row["contract_id"] == exterior["id"]]
        assert sorted((row["scope_cost_code"], row["split_amount"]) for row in split) == [
            ("", 40), ("06-11-0010", 60),
        ]
        pending = next(row for row in split if not row["scope_cost_code"])
        assert pending["file_cost_code_pending"] == {"raw": "99-99-9999", "suggested": "09-24-0010"}
        assert sum(row["split_amount"] for row in split) == exterior["contract_amount"] == 100
        with pytest.raises(MutationRejected, match="detail ownership"):
            await import_file(40, duplicate_alias=True)

        await _commit(repository, user, "contract_ledger_line", pending["id"], revision=pending["revision"],
                      payload={"contract_id": exterior["id"], "project_id": "project-1",
                               "field_key": "scope_cost_code", "new_value": "09-24-0010"})
        await _commit(repository, user, "contract_ledger", exterior["id"], revision=exterior["revision"],
                      payload={"project_id": "project-1", "field_key": "award_status", "new_value": "未中标"})
        current = await asyncio.to_thread(provider.contract_ledger, project_ids=("project-1",))
        head = next(row for row in current["contracts"] if row["id"] == exterior["id"])
        await _commit(repository, user, "contract_ledger", exterior["id"], revision=head["revision"],
                      payload={"project_id": "project-1", "field_key": "remark", "new_value": "Owner verified"})
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update cloud_vendor_master set recognition_aliases='[]',revision=revision+1 "
                                  "where vendor_id='VEN-FILE'")
        await import_file(75)
        updated = await asyncio.to_thread(provider.contract_ledger, project_ids=("project-1",))
        assert [row["id"] for row in updated["contracts"] if row["contract_name"] == "Exterior"] == [exterior["id"]]
        head = next(row for row in updated["contracts"] if row["id"] == exterior["id"])
        assert head["effective_award_status"] == "lost"
        assert head["remark"] == "Owner verified" and head["file_details_pending"] == "existing_lines"
        assert sorted((row["scope_cost_code"], row["split_amount"]) for row in updated["lines"]
                      if row["contract_id"] == exterior["id"]) == [("06-11-0010", 60), ("09-24-0010", 40)]
    finally:
        provider.close()
        await repository._pool.close()


def test_contract_delete_restores_prior_line_tombstones_and_continues_undo(postgres_dsn):
    _run_async(_cascade(postgres_dsn))


async def _cascade(dsn):
    repository, user = await _fixture(dsn)
    try:
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """update cloud_contract_ledger_lines
                    set raw_json='{"_contract_file_line":{"cost_code":"06-11-0010"}}',revision=revision+1
                    where id='line-2'""",
                )
        await _commit(repository, user, "contract_ledger_line", "line-1", revision=1,
                      payload={"project_id": "project-1", "field_key": "split_amount", "new_value": 31000})
        await _commit(repository, user, "contract_ledger", "contract-1", operation="delete", revision=1,
                      payload={"project_id": "project-1"})
        history = await repository.edit_history(user=user)
        target = history["undo"][0]["action_id"]
        assert "C001" in history["undo"][0]["description"]["zh"]
        for _ in range(2):
            await _move(repository, user, direction="undo", target=target, revision=history["revision"])
            assert [row["is_deleted"] for row in await _state(repository)] == [0, 1]
            history = await repository.edit_history(user=user)
            await _move(repository, user, direction="redo", target=target, revision=history["revision"])
            assert [row["is_deleted"] for row in await _state(repository)] == [1, 1]
            history = await repository.edit_history(user=user)
        await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select split_amount from cloud_contract_ledger_lines where id='line-1'")
                assert (await cur.fetchone())["split_amount"] == 30000
                await cur.execute("select raw_json::jsonb ? 'user_edited' as manually_changed "
                                  "from cloud_contract_ledger_lines where id='line-2'")
                assert (await cur.fetchone())["manually_changed"] is False
        assert [row["is_deleted"] for row in await _state(repository)] == [0, 1]
        provider = PostgresReadModelProvider(dsn)
        try:
            surface = await asyncio.to_thread(provider.contract_ledger, project_ids=("project-1",))
        finally:
            provider.close()
        line = next(row for row in surface["lines"] if row["id"] == "line-1")
        with pytest.raises(RevisionConflict):
            await _commit(repository, user, "contract_ledger_line", "line-1", revision=2,
                          payload={"project_id": "project-1", "field_key": "split_amount", "new_value": 31001})
        await _commit(repository, user, "contract_ledger_line", "line-1", revision=line["revision"],
                      payload={"project_id": "project-1", "field_key": "split_amount", "new_value": 31001})
    finally:
        await repository._pool.close()


def test_contract_cascade_conflicts_with_a_later_child_edit(postgres_dsn):
    _run_async(_conflict(postgres_dsn))


async def _conflict(dsn):
    repository, user = await _fixture(dsn)
    try:
        await _commit(repository, user, "contract_ledger", "contract-1", operation="delete", revision=1,
                      payload={"project_id": "project-1"})
        # A server import or another writer changes a retained child while deleted.
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update cloud_contract_ledger_lines set split_amount=32000,revision=revision+1 where id='line-1'")
        history = await repository.edit_history(user=user)
        with pytest.raises(MutationRejected, match="changed"):
            await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        assert await repository.edit_history(user=user) == history
        assert all(row["is_deleted"] for row in await _state(repository))
    finally:
        await repository._pool.close()


def test_contract_and_line_creation_are_one_replayable_batch(postgres_dsn):
    _run_async(_creation(postgres_dsn))


async def _creation(dsn):
    repository, user = await _fixture(dsn)
    try:
        batch = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[
            MutationDryRunRequest(operation="upsert", entity_type="contract_ledger", entity_id="new-contract", expected_revision=0,
                                  client_mutation_id=uuid.uuid4().hex, payload={"project_id": "project-1", "contract_name": "Build",
                                                                              "contract_no": "C002", "raw_json": {"source": "manual"}}),
            MutationDryRunRequest(operation="upsert", entity_type="contract_ledger_line", entity_id="new-line", expected_revision=0,
                                  client_mutation_id=uuid.uuid4().hex, payload={"project_id": "project-1", "contract_id": "new-contract",
                                                                              "split_amount": 2000}),
        ])
        result = await repository.commit_mutation_batch(batch, user=user, operation_id="create-contract", diagnostics_id="test")
        history = result["history"]
        target = history["undo"][0]["action_id"]
        assert len(history["undo"]) == 1 and history["undo"][0]["edit_count"] == 2
        for _ in range(2):
            await _move(repository, user, direction="undo", target=target, revision=history["revision"])
            history = await repository.edit_history(user=user)
            await _move(repository, user, direction="redo", target=target, revision=history["revision"])
            history = await repository.edit_history(user=user)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select is_deleted,raw_json from cloud_contract_ledger where id='new-contract'")
                    row = await cur.fetchone()
                    assert row["is_deleted"] == 0 and "manual" in row["raw_json"]
                    await cur.execute("select is_deleted,split_amount from cloud_contract_ledger_lines where id='new-line'")
                    assert dict(await cur.fetchone()) == {"is_deleted": 0, "split_amount": 2000}
    finally:
        await repository._pool.close()


def test_sibling_splits_have_independent_contracts_and_atomic_history(postgres_dsn):
    _run_async(_assignments(postgres_dsn))


async def _assignments(dsn):
    repository, user = await _fixture(dsn)
    try:
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_no,contract_name) "
                                  "values('contract-2','local','project-1','C002','Electrical')")
                await cur.execute("insert into source_transactions(source_key,record_key,request_no,payee,amount) "
                                  "values('speed','contract-flow','F001','Recipient',200)")
                for index in range(2):
                    await cur.execute("""insert into business_flow_projection_leaf_rows(
                    org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
                    recognized_project_id,split_amount,output_revision)
                    values('local','speed','contract-flow',910,%s,0,%s,true,'project-1',100,1)""",
                                      (f"assignment-{index}", index))
        commands = [MutationDryRunRequest(operation="upsert", entity_type="contract_row_override", entity_id=f"assignment-{index}",
            expected_revision=0, client_mutation_id=uuid.uuid4().hex,
            payload={"project_id": "project-1", "field_key": "contract_ids", "new_value": [f"contract-{index + 1}"]})
            for index in range(2)]
        result = await repository.commit_mutation_batch(MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=commands),
                                                        user=user, operation_id="assign-contracts", diagnostics_id="test")
        history = result["history"]
        target = history["undo"][0]["action_id"]
        assert "Demolition" in history["undo"][0]["description"]["en"]
        assert "Electrical" in history["undo"][0]["description"]["en"]
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select contract_ids_json from cloud_contract_row_overrides order by row_id")
                assert [row["contract_ids_json"] for row in await cur.fetchall()] == ['["contract-1"]', '["contract-2"]']
        await _move(repository, user, direction="undo", target=target, revision=history["revision"])
        history = await repository.edit_history(user=user)
        await _commit(repository, user.model_copy(update={"user_id": "bob"}), "contract_ledger", "contract-2",
                      operation="delete", revision=1, payload={"project_id": "project-1"})
        with pytest.raises(MutationRejected, match="active contracts"):
            await _move(repository, user, direction="redo", target=target, revision=history["revision"])
        assert await repository.edit_history(user=user) == history
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select is_deleted from cloud_contract_row_overrides")
                assert all(row["is_deleted"] for row in await cur.fetchall())
    finally:
        await repository._pool.close()


def test_contract_project_change_recomputes_and_notifies_both_projects(postgres_dsn):
    _run_async(_project_change(postgres_dsn))


async def _project_change(dsn):
    repository, user = await _fixture(dsn)
    try:
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','New project')")
        result = await _commit(repository, user, "contract_ledger_line", "line-1", revision=1,
                               payload={"project_id": "project-1", "field_key": "project_id", "new_value": "New project"})
        assert all(set(job.project_ids) == {"project-1", "project-2"} for job in result.queued_jobs)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select scope_key,authoritative_result from business_change_events where audit_id=%s order by scope_key", (result.audit_id,))
                events = await cur.fetchall()
                assert [event["scope_key"] for event in events] == ["project-1", "project-2"]
                for event in events:
                    assert set(event["authoritative_result"]) == {"id", "revision", "is_deleted", "invalidation"}
                    assert event["authoritative_result"]["invalidation"] == {
                        "global": False, "project_ids": [event["scope_key"]]}
        history = await repository.edit_history(user=user)
        assert history["undo"][0]["project_ids"] == ["project-1", "project-2"]
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select project_id from cloud_contract_ledger_lines where id='line-1'")
                assert (await cur.fetchone())["project_id"] == "project-1"
    finally:
        await repository._pool.close()


@pytest.mark.parametrize("contract_first", [True, False])
def test_assignment_and_amount_share_continuous_own_history(postgres_dsn, contract_first):
    from tests.test_edit_history_postgres import _split_history

    async def scenario(repository, user, edit, state):
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name) "
                                  "values('assigned','local','project-1','Assigned contract')")

        async def assign():
            await _commit(repository, user, "contract_row_override", "history-split-0", payload={
                "project_id": "project-1", "field_key": "contract_ids", "new_value": ["assigned"]})

        if contract_first:
            await assign()
            await edit("split_amount", "150", 1)
        else:
            await edit("split_amount", "150", 1)
            await assign()
        for _ in range(2):
            history = await repository.edit_history(user=user)
            await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
            row, _ = await state()
            assert float(row["split_amount"]) == 100
            history = await repository.edit_history(user=user)
            await _move(repository, user, direction="redo", target=history["redo"][-1]["action_id"], revision=history["revision"])
            row, _ = await state()
            assert float(row["split_amount"]) == 150
        await _commit(repository, user.model_copy(update={"user_id": "bob"}), "split_row", "history-split-0",
                      operation="update", revision=row["revision"], payload={"project_id": "project-1",
                      "field_key": "split_amount", "new_value": "160"})
        history = await repository.edit_history(user=user)
        with pytest.raises(MutationRejected, match="changed"):
            await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
        assert await repository.edit_history(user=user) == history
        assert float((await state())[0]["split_amount"]) == 160

    _run_async(_split_history(postgres_dsn, scenario=scenario))


def test_full_contract_undo_restores_empty_links_and_null_inputs(postgres_dsn):
    _run_async(_empty_links(postgres_dsn))


def test_assignment_history_survives_project_projection_publishing_between_edits(postgres_dsn):
    from tests.test_edit_history_postgres import _split_history

    async def scenario(repository, user, edit, state):
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','New project')")
                await cur.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name) "
                                  "values('assigned','local','project-1','Assigned contract')")
        await _commit(repository, user, "contract_row_override", "history-split-0", payload={
            "project_id": "project-1", "field_key": "contract_ids", "new_value": ["assigned"]})
        await edit("recognized_project_name", "New project", 1)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update business_flow_projection_leaf_rows set recognized_project_id='project-2',"
                                  "recognized_project_name='New project',is_user_modified=true,output_revision=2 where row_id='history-split-0'")
        for _ in range(2):
            history = await repository.edit_history(user=user)
            await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
            assert (await state())[0]["recognized_project_id"] == "project-1"
            history = await repository.edit_history(user=user)
            await _move(repository, user, direction="redo", target=history["redo"][-1]["action_id"], revision=history["revision"])
            assert (await state())[0]["recognized_project_id"] == "project-2"

    _run_async(_split_history(postgres_dsn, scenario=scenario))


async def _empty_links(dsn):
    repository, user = await _fixture(dsn)
    try:
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update cloud_contract_ledger set preview_url='',download_url='',revision=revision+1 where id='contract-1'")
        await _commit(repository, user, "contract_ledger", "contract-1", revision=2, payload={
            "project_id": "project-1", "contract_name": "Demolition", "contract_amount": 51000,
            "preview_url": "https://example.invalid/preview", "download_url": "https://example.invalid/download"})
        for _ in range(2):
            history = await repository.edit_history(user=user)
            await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select preview_url,download_url,vendor_name,raw_json from cloud_contract_ledger where id='contract-1'")
                    row = await cur.fetchone()
                    assert row["preview_url"] == row["download_url"] == "" and row["vendor_name"] is None
                    assert "retained" in row["raw_json"]
            history = await repository.edit_history(user=user)
            await _move(repository, user, direction="redo", target=history["redo"][0]["action_id"], revision=history["revision"])
        provider = PostgresReadModelProvider(dsn)
        try:
            surface = await asyncio.to_thread(provider.contract_ledger, project_ids=("project-1",))
        finally:
            provider.close()
        header = next(row for row in surface["contracts"] if row["id"] == "contract-1")
        await _commit(repository, user, "contract_ledger", "contract-1", revision=header["revision"],
                      payload={"project_id": "project-1", "field_key": "remark", "new_value": "Edit after redo"})
    finally:
        await repository._pool.close()


def test_contract_import_serializes_with_opposite_project_edits_and_invalidates_old_versions(postgres_dsn, monkeypatch):
    _run_async(_import_interleaving(postgres_dsn, monkeypatch))


async def _import_interleaving(dsn, monkeypatch):
    from business_api import financial_ledger_accounting as accounting
    from business_api.file_imports import ParsedImportFile, apply_business_file_import
    from business_api.impact import ImpactGraph

    repository, user = await _fixture(dsn)
    try:
        importer = user.model_copy(update={"user_id": "importer"})
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','New project')")
        rows = [{"project_name": name, "contract_name": "Imported", "contract_amount": 123, "remark": "Import"}
                for name in ("New project", "History project")]

        async def importing():
            return await apply_business_file_import(repository,
                ParsedImportFile(import_type="contract_ledger", entity_type="contract_ledger", rows=rows),
                user=importer, impact=ImpactGraph().resolve("import", "contract_ledger"),
                operation_id=uuid.uuid4().hex, diagnostics_id=uuid.uuid4().hex, idempotency_key=uuid.uuid4().hex)

        assert (await importing())["rows_imported"] == 2
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select id,project_id from cloud_contract_ledger where contract_name='Imported' order by project_id")
                contracts = await cur.fetchall()
        imported_locked, edit_started, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        original = accounting.lock_accounting_mutation_scopes
        pids = {}

        async def interleave(cur, bodies, actor, **kwargs):
            await cur.execute("select pg_backend_pid() as pid")
            pids[actor.user_id] = (await cur.fetchone())["pid"]
            if actor.user_id == user.user_id:
                edit_started.set()
            result = await original(cur, bodies, actor, **kwargs)
            if actor.user_id == importer.user_id:
                imported_locked.set()
                await release.wait()
            return result

        monkeypatch.setattr(accounting, "lock_accounting_mutation_scopes", interleave)
        monkeypatch.setattr("business_api.mutation_batches.lock_accounting_mutation_scopes", interleave)
        commands = [MutationDryRunRequest(operation="upsert", entity_type="contract_ledger", entity_id=contract["id"],
            expected_revision=1, client_mutation_id=uuid.uuid4().hex,
            payload={"field_key": "project_id", "project_id": contract["project_id"],
                     "new_value": "  NEW PROJECT  " if index == 0 else " history PROJECT "})
            for index, contract in enumerate(contracts)]

        async def editing():
            return await repository.commit_mutation_batch(MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=commands),
                user=user, operation_id=uuid.uuid4().hex, diagnostics_id=uuid.uuid4().hex)

        import_task, edit_task = asyncio.create_task(importing()), None
        try:
            async with asyncio.timeout(6):
                await imported_locked.wait()
                edit_task = asyncio.create_task(editing())
                await edit_started.wait()
                async with repository._pool.connection() as observer:
                    async with observer.cursor() as cur:
                        while True:
                            await cur.execute("select pg_blocking_pids(%s) as blockers", (pids[user.user_id],))
                            if pids[importer.user_id] in (await cur.fetchone())["blockers"]:
                                break
                            await asyncio.sleep(0.01)
                release.set()
                assert (await import_task)["rows_imported"] == 2
                with pytest.raises(RevisionConflict):
                    await edit_task
        finally:
            release.set()
            tasks = [task for task in (import_task, edit_task) if task is not None]
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        commands = [command.model_copy(update={"expected_revision": 2}) for command in commands]
        result = await editing()
        assert all(set(job["project_ids"]) == {"project-1", "project-2"} for response in result["mutations"]
                   for job in response["queued_jobs"])
        assert (await repository.edit_history(user=user))["undo"][0]["project_ids"] == ["project-1", "project-2"]
    finally:
        await repository._pool.close()
