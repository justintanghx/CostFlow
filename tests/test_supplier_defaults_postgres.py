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
pytestmark = pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)


async def _seed(repository):
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values"
                              "('local','22-00-0000','Plumbing',1),('local','26-00-0000','Electrical',1)")
            await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                              "values('local','trade-supplier','Trade supplier')")


def test_bound_vendor_directory_preview_validation_and_apply_share_identity(postgres_dsn, tmp_path):
    _run_async(_bound_directory(postgres_dsn, tmp_path))


async def _bound_directory(dsn, tmp_path):
    from types import SimpleNamespace

    from openpyxl import Workbook

    from business_api.api_source_nightly_worker import _check_original_master_rows
    from business_api.file_imports import _apply_rows
    from business_api.secure_file_imports import ImportRequest, SecureImportService

    repository = PostgresBusinessRepository(dsn)
    try:
        await _seed(repository)
        async with repository._pool.connection() as conn:
            await conn.execute("update cloud_vendor_master set source='manual', revision=revision+1 "
                               "where vendor_id='trade-supplier'")
        path = tmp_path / "master.xlsx"
        book = Workbook()
        book.active.append(["Vendor ID", "Vendor Name"])
        book.active.append(["VEN999", "Other sheet"])
        tab = book.create_sheet("Suppliers")
        tab.append(["Vendor ID", "Vendor Name"])
        tab.append(["VEN101", "Trade supplier"])
        tab.append(["VEN102", "Trade supplier Inc."])
        book.save(path)
        request = ImportRequest("vendor_master", path.name, "local", source_binding={"worksheet_title": tab.title})
        parsed = SecureImportService._parse_staged(SimpleNamespace(_repository=repository), request, str(path))
        rows = parsed.rows
        assert [row["vendor_id"] for row in rows] == ["VEN101", "VEN102"]
        await repository.validate_supplier_import(rows, trusted_master_source=True)
        with pytest.raises(ValueError, match="supplier_source_identifier_required"):
            await repository.validate_supplier_import([{"vendor_name": "Unbound"}], trusted_master_source=True)
        async with repository._pool.connection() as conn, conn.cursor() as cur:
            for expected in (2, 0):
                assert await _check_original_master_rows(cur, parsed, {})
                changes = []
                await _apply_rows(cur, parsed, user=None, changed_master_rows=changes, trusted_master_source=True)
                assert len(set(changes)) == expected
            await cur.execute("select vendor_id,source from cloud_vendor_master "
                              "where vendor_number in ('VEN101','VEN102') order by vendor_number")
            original, other = await cur.fetchall()
            assert original == {"vendor_id": "trade-supplier", "source": "manual"}
            assert other["vendor_id"] != original["vendor_id"]
            assert other["source"] == "file_import"
    finally:
        await repository._pool.close()


async def _row(repository):
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            # Match the product read model's edit token, not its internal mirror version.
            await cur.execute("select v.*,coalesce(r.revision,v.revision) as revision from cloud_vendor_master v "
                              "left join business_revisions r on r.entity_key='vendor_master:'||v.vendor_id "
                              "where v.vendor_id='trade-supplier'")
            return await cur.fetchone()


def test_scope_suggestions_manual_edit_undo_redo_and_validation(postgres_dsn):
    _run_async(_edits(postgres_dsn))


async def _edits(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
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
    finally:
        await repository._pool.close()


def test_unchanged_supplier_scope_is_not_recognized_again(postgres_dsn, monkeypatch):
    _run_async(_cache(postgres_dsn, monkeypatch))


async def _cache(dsn, monkeypatch):
    from business_api import supplier_scope_codes as module

    repository = PostgresBusinessRepository(dsn)
    try:
        await _seed(repository)
        observed = []
        original = module.suggest_supplier_codes

        def recognize(scope, index):
            observed.append(scope)
            return original(scope, index)

        monkeypatch.setattr(module, "suggest_supplier_codes", recognize)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update cloud_vendor_master set scope_of_work='Plumbing',revision=revision+1 where vendor_id='trade-supplier'")
                await module.refresh_automatic_supplier_codes(cur)
                first_count = len(observed)
                assert first_count > 0
                await module.refresh_automatic_supplier_codes(cur)
                assert len(observed) == first_count
                await cur.execute("select scope_cost_codes,scope_codes_manual from cloud_vendor_master where vendor_id='trade-supplier'")
                assert await cur.fetchone() == {"scope_cost_codes": "22-00-0000", "scope_codes_manual": False}
                await cur.execute("select revision from cloud_vendor_master where vendor_id='trade-supplier'")
                assert (await cur.fetchone())["revision"] == 2
                await cur.execute("select revision from business_revisions where entity_key='vendor_master:trade-supplier'")
                assert (await cur.fetchone())["revision"] == 2
                await cur.execute("select count(*) as n from business_mutations where user_id='system:supplier-scope'")
                assert (await cur.fetchone())["n"] == 1
    finally:
        await repository._pool.close()


def test_supplier_import_preserves_manual_defaults_and_rejects_batch_before_writes(postgres_dsn):
    _run_async(_imports(postgres_dsn))


async def _imports(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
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
    finally:
        await repository._pool.close()


def test_supplier_import_keeps_uid_by_name_or_number_and_edit_revision(postgres_dsn):
    _run_async(_identities(postgres_dsn))


async def _identities(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        await _seed(repository)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update cloud_vendor_master set vendor_number='S001',revision=revision+1 where vendor_id='trade-supplier'")
                await _apply_vendor_master(cur, [{"vendor_name": "Trade supplier", "scope_cost_codes": "22-00-0000"}])
                await _apply_vendor_master(cur, [{"vendor_number": "S001", "vendor_name": "Trade supplier revised", "scope_cost_codes": "26-00-0000"}])
                await cur.execute("select vendor_id,vendor_number,vendor_name,scope_cost_codes,revision "
                                  "from cloud_vendor_master where vendor_number='S001'")
                rows = await cur.fetchall()
                assert len(rows) == 1
                row = rows[0]
                assert (row["vendor_id"], row["vendor_name"], row["scope_cost_codes"]) == ("trade-supplier", "Trade supplier revised", "26-00-0000")
                await cur.execute("select revision from business_revisions where entity_key='vendor_master:trade-supplier'")
                assert (await cur.fetchone())["revision"] == row["revision"]
        user = UserContext(user_id="supplier-editor", role="super_admin")
        await _commit(repository, user, "vendor_master", "trade-supplier", revision=row["revision"],
                      payload={"field_key": "vendor_scope_cost_codes", "new_value": "22-00-0000"})
        assert (await _row(repository))["scope_cost_codes"] == "22-00-0000"
    finally:
        await repository._pool.close()


def test_supplier_import_does_not_replace_supplement_uid_with_standard_match(postgres_dsn):
    _run_async(_supplement_identity_import(postgres_dsn))


def test_supplier_import_weak_name_requires_confirmation_before_write(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name) "
                                      "values('local','existing','VEN-1','Cedar Supply East')")
                    await cur.execute("select * from cloud_vendor_master order by vendor_id")
                    before = await cur.fetchall()
                    with pytest.raises(ValueError, match="supplier_name_requires_confirmation"):
                        await _apply_vendor_master(cur, [{"vendor_name": "Cedar Supply"}])
                    await cur.execute("select * from cloud_vendor_master order by vendor_id")
                    assert await cur.fetchall() == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


async def _supplement_identity_import(dsn):
    from business_api.supplier_master import supplier_import_identities

    repository = PostgresBusinessRepository(dsn)
    try:
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name,"
                                  "is_supplemental,scope_of_work,scope_codes_manual) values"
                                  "('local','standard-A','STD-A','Example State Lumber',false,'Standard scope',true),"
                                  "('local','supplement-B','SUP-B','Example State Lumber + Showroom',true,'Manual B scope',true)")
                incoming = [{"vendor_name": "Example State Lumber + Showroom"}]
                await cur.execute("select vendor_id from cloud_vendor_master order by vendor_id")
                identities_before = await cur.fetchall()
                assert await supplier_import_identities(cur, incoming) == [
                    ("supplement-B", "SUP-B", "Example State Lumber + Showroom")]
                await cur.execute("select * from cloud_vendor_master where vendor_id='standard-A'")
                standard_before = dict(await cur.fetchone())
                changed = []
                assert await _apply_vendor_master(cur, incoming, changed_rows=changed) == 1
                assert changed == ["supplement-B"]
                await cur.execute("select * from cloud_vendor_master where vendor_id='standard-A'")
                assert dict(await cur.fetchone()) == standard_before
                await cur.execute("select vendor_id,vendor_number,vendor_name,scope_of_work,scope_codes_manual "
                                  "from cloud_vendor_master where vendor_id='supplement-B'")
                assert dict(await cur.fetchone()) == {
                    "vendor_id": "supplement-B", "vendor_number": "SUP-B",
                    "vendor_name": "Example State Lumber + Showroom", "scope_of_work": "Manual B scope",
                    "scope_codes_manual": True}
                await cur.execute("select vendor_id from cloud_vendor_master order by vendor_id")
                assert await cur.fetchall() == identities_before
    finally:
        await repository._pool.close()


def test_supplier_scope_only_alias_does_not_rename_standard_name(postgres_dsn):
    _run_async(_alias_import(postgres_dsn))


async def _alias_import(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        await _seed(repository)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update cloud_vendor_master set vendor_name='E Rivas Plumbing, Inc.',revision=revision+1 where vendor_id='trade-supplier'")
                await _apply_vendor_master(cur, [{"vendor_name": "E.Rivas plumb", "scope_of_work": "Plumbing"}])
                await cur.execute("select vendor_id,vendor_name,scope_cost_codes,raw_json from cloud_vendor_master where vendor_id='trade-supplier'")
                row = await cur.fetchone()
                assert row["vendor_name"] == "E Rivas Plumbing, Inc."
                assert row["scope_cost_codes"] == "22-00-0000"
                assert row["raw_json"]["vendor_name"] == "E.Rivas plumb"
    finally:
        await repository._pool.close()


def test_refresh_supplements_once_preserves_rename_and_can_restore_deleted_supplier(postgres_dsn):
    _run_async(_supplement(postgres_dsn))


async def _supplement(dsn):
    from business_api.supplier_master import supplement_refresh_suppliers
    from costflow.services.supplier_identity import supplier_resolver
    from tests.test_project_analysis_outputs_postgres import _seed as seed_flows

    repository = PostgresBusinessRepository(dsn)
    try:
        await seed_flows(repository)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update source_transactions set payee='New Plumber' where record_key='published-1'")
                await cur.execute("update source_transactions set payee='New Electrician' where record_key='published-2'")
                changes = await supplement_refresh_suppliers(cur, {"job_id": "refresh-one"}, source_key="ramp")
                assert len(changes) == 2  # One source splits twice; two payees share a flow number.
                assert await supplement_refresh_suppliers(cur, {"job_id": "refresh-two"}, source_key="ramp") == []
                await cur.execute("select * from cloud_vendor_master where vendor_name='New Plumber'")
                supplier = await cur.fetchone()
                assert supplier["is_supplemental"] and not supplier["vendor_number"]
                await cur.execute("select count(*) as n from business_mutations where user_id='system:supplier-refresh'")
                assert (await cur.fetchone())["n"] == 2
                from business_api.vendor_supplier_jobs import (
                    VENDOR_RECOGNITION_SCHEMA_VERSION,
                    rebuild_vendor_resolution,
                )

                result = await rebuild_vendor_resolution(cur, {"job_id": "recognition-upgrade", "request_scope": {"bootstrap": True}})
                assert result.row_count == 2
                await cur.execute("select recognized_vendor_id,recognition_schema_version from business_vendor_resolution_rows")
                resolved = await cur.fetchall()
                assert {row["recognized_vendor_id"] for row in resolved} == set(changes)
                assert {row["recognition_schema_version"] for row in resolved} == {VENDOR_RECOGNITION_SCHEMA_VERSION}
        user = UserContext(user_id="supplier-editor", role="super_admin")
        await _commit(repository, user, "vendor_master", supplier["vendor_id"], revision=1,
                      payload={"field_key": "supplier_name", "new_value": "Canonical Plumbing"})
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                assert await supplement_refresh_suppliers(cur, {"job_id": "refresh-renamed"}, source_key="ramp") == []
                await cur.execute("select * from cloud_vendor_master where vendor_id=%s", (supplier["vendor_id"],))
                renamed = await cur.fetchone()
                assert supplier_resolver([renamed]).resolve("New Plumber").vendor_id == supplier["vendor_id"]
                # Tombstone as the delete writer does; refresh must retain the user's edited name.
                await cur.execute("update cloud_vendor_master set is_deleted=1,revision=revision+1 where vendor_id=%s", (supplier["vendor_id"],))
                restored = await supplement_refresh_suppliers(cur, {"job_id": "refresh-deleted"}, source_key="ramp")
                assert restored == [supplier["vendor_id"]]
                await cur.execute("select vendor_name,is_deleted,revision from cloud_vendor_master where vendor_id=%s", (supplier["vendor_id"],))
                assert await cur.fetchone() == {"vendor_name": "Canonical Plumbing", "is_deleted": 0, "revision": 4}
                await cur.execute("select count(*) as n from cloud_vendor_master where is_supplemental")
                assert (await cur.fetchone())["n"] == 2
    finally:
        await repository._pool.close()


def test_supplier_import_rejects_same_new_number_for_two_names_before_writing(postgres_dsn):
    _run_async(_duplicate_number(postgres_dsn))


async def _duplicate_number(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                with pytest.raises(ValueError, match="supplier_number_ambiguous"):
                    await _apply_vendor_master(cur, [{"vendor_number": "S001", "vendor_name": "New A"},
                                                   {"vendor_number": "S001", "vendor_name": "New B"}])
                await cur.execute("select count(*) as n from cloud_vendor_master where vendor_number='S001'")
                assert (await cur.fetchone())["n"] == 0
    finally:
        await repository._pool.close()


def test_refresh_payee_selection_preserves_leaf_manual_scope_and_supplier_audit(postgres_dsn, monkeypatch):
    """The bounded leaf input retains the old existential/manual semantics."""
    from psycopg import AsyncCursor

    from business_api.change_events import canonical_content_hash
    from business_api.supplier_master import supplement_refresh_suppliers

    # Retain the prior selection as a business differential, including manual
    # checks on each physical leaf before DISTINCT reduces the returned names.
    original_sql = """select distinct btrim(source.payee) as name from source_transactions source
        join business_flow_projection_leaf_rows leaf on leaf.source_key=source.source_key
          and leaf.record_key=source.record_key and leaf.is_leaf=true
        where leaf.org_id=%s and coalesce(source.is_deleted,0)=0 and nullif(btrim(source.payee),'') is not null
          and (%s='' or source.source_key=%s)
          and not exists(select 1 from cell_state manual where manual.org_id=leaf.org_id
            and manual.record_id=leaf.record_id and manual."column" in ('recognized_vendor_id','recognized_vendor_name')
            and coalesce(manual.is_user_modified,0)=1 and coalesce(manual.is_deleted,0)=0)
        order by name"""
    expected_by_source = {
        "speed_lark": ["Acme", "Fern Electric", "Nimbus Painting", "Quartz Paving", "Zebra Roofing"],
        "payment_lark": ["Cobalt Glass", "Orion Masonry"],
        "absent": [],
    }
    expected_by_source[""] = sorted(expected_by_source["speed_lark"] + expected_by_source["payment_lark"])
    comparisons = []
    execute = AsyncCursor.execute

    async def compared_execute(self, query, params=None, **kwargs):
        if "candidate_sources as materialized" in str(query):
            await execute(self, original_sql, params[:3])
            before = await self.fetchall()
            await execute(self, query, params, **kwargs)
            after = await self.fetchall()
            expected = [{"name": name} for name in expected_by_source[params[1]]]
            assert before == expected
            # The new query removes only labels already present in the active
            # master; every other manual/source eligibility result is identical.
            eligible_unknown = [row for row in before if row["name"] not in params[3]]
            assert after == eligible_unknown
            assert canonical_content_hash(eligible_unknown) == canonical_content_hash(after)
            comparisons.append(params[1])
        # Let the real helper consume its own actual cursor result normally.
        return await execute(self, query, params, **kwargs)

    monkeypatch.setattr(AsyncCursor, "execute", compared_execute)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    sources = [
                        ("speed_lark", "shared", "  Zebra Roofing  ", 0),
                        ("payment_lark", "shared", "Orion Masonry", 0),
                        ("speed_lark", "all-manual", "Blocked Fixture Company", 0),
                        ("speed_lark", "deleted-manual", "Fern Electric", 0),
                        ("speed_lark", "not-manual", "Quartz Paving", 0),
                        ("speed_lark", "other-column", "Nimbus Painting", 0),
                        ("speed_lark", "parent-only", "Parent Hidden", 0),
                        ("speed_lark", "deleted-source", "Deleted Hidden", 1),
                        ("speed_lark", "blank", "   ", 0),
                        ("speed_lark", "empty", "", 0),
                        ("speed_lark", "duplicate-payee", "Zebra Roofing", 0),
                        ("speed_lark", "existing-master", "Acme", 0),
                        ("payment_lark", "other-payment", "Cobalt Glass", 0),
                    ]
                    await cur.executemany("insert into source_transactions(source_key,record_key,payee,is_deleted) "
                                          "values(%s,%s,%s,%s)", sources)
                    leaves = []
                    for index, (source_key, record_key, _payee, _deleted) in enumerate(sources, 100):
                        leaves.append((source_key, record_key, index, f"leaf-{index}", record_key != "parent-only"))
                    # Same source identity with a second, differently identified
                    # physical leaf: one manual leaf must not exclude the other.
                    leaves.append(("speed_lark", "shared", 200, "mixed-eligible", True))
                    leaves.append(("speed_lark", "all-manual", 201, "manual-second", True))
                    leaves.append(("speed_lark", "duplicate-payee", 110, "duplicate-second", True))
                    await cur.executemany("insert into business_flow_projection_leaf_rows"
                        "(org_id,source_key,record_key,record_id,row_id,is_leaf,level,sort_order,output_revision) "
                        "values('local',%s,%s,%s,%s,%s,0,0,1)", leaves)
                    await cur.executemany('insert into cell_state(record_id,"column",value,is_user_modified,is_deleted,updated_at) '
                        'values(%s,%s,%s,%s,%s,0)', [
                            (100, "recognized_vendor_id", "", 1, 0),
                            (102, "recognized_vendor_name", None, 1, 0),
                            (201, "recognized_vendor_id", "manual", 1, 0),
                            (103, "recognized_vendor_name", "deleted manual", 1, 1),
                            (104, "recognized_vendor_id", "automatic", 0, 0),
                            (105, "recognized_cost_code", "other field", 1, 0),
                        ])

                    async def raw_inputs():
                        result = []
                        for table, order in (("source_transactions", "source_key,record_key"),
                                             ("business_flow_projection_leaf_rows", "source_key,record_key,row_id"),
                                             ("cell_state", 'record_id,"column"')):
                            await cur.execute(f"select * from {table} order by {order}")
                            result.append(await cur.fetchall())
                        return result

                    before_inputs = await raw_inputs()
                    first = await supplement_refresh_suppliers(cur, {"job_id": "scope-speed"}, source_key="speed_lark")
                    assert len(first) == 4  # Acme is already an active master.
                    assert await supplement_refresh_suppliers(cur, {"job_id": "scope-speed-repeat"}, source_key="speed_lark") == []
                    second = await supplement_refresh_suppliers(cur, {"job_id": "scope-payment"}, source_key="payment_lark")
                    assert len(second) == 2 and not set(first) & set(second)
                    assert await supplement_refresh_suppliers(cur, {"job_id": "scope-global"}) == []
                    assert await supplement_refresh_suppliers(cur, {"job_id": "scope-absent"}, source_key="absent") == []
                    await cur.execute("select vendor_id from cloud_vendor_master where vendor_name='Zebra Roofing'")
                    identity = (await cur.fetchone())["vendor_id"]
                    await cur.execute("update cloud_vendor_master set is_deleted=1,revision=revision+1 where vendor_id=%s", (identity,))
                    assert await supplement_refresh_suppliers(cur, {"job_id": "scope-restore"}, source_key="speed_lark") == [identity]
                    await cur.execute("select revision,is_deleted from cloud_vendor_master where vendor_id=%s", (identity,))
                    assert await cur.fetchone() == {"revision": 3, "is_deleted": 0}
                    await cur.execute("select revision from business_revisions where entity_key=%s", (f"vendor_master:{identity}",))
                    assert (await cur.fetchone())["revision"] == 3
                    await cur.execute("select payload->>'action' as action,count(*) as n from business_mutations "
                                      "where user_id='system:supplier-refresh' group by payload->>'action' order by action")
                    assert await cur.fetchall() == [{"action": "created", "n": 6}, {"action": "restored", "n": 1}]
                    assert await raw_inputs() == before_inputs
                    assert comparisons == ["speed_lark", "speed_lark", "payment_lark", "", "absent", "speed_lark"]
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_refresh_payee_selection_remains_bounded_before_source_statistics(postgres_dsn, monkeypatch, record_property):
    """A fresh source import must not pair every source with every eligible leaf."""
    import os

    from psycopg import AsyncCursor, Connection, conninfo

    from business_api.supplier_master import supplement_refresh_suppliers

    execute = AsyncCursor.execute
    plans = []

    async def observe(cur, sql, params=None, **kwargs):
        if "cross join lateral" in str(sql) and "cell_state manual" in str(sql):
            await execute(cur, "explain (analyze,buffers,format json) " + str(sql), params)
            plans.append((await cur.fetchone())["QUERY PLAN"][0]["Plan"])
        return await execute(cur, sql, params, **kwargs)

    monkeypatch.setattr(AsyncCursor, "execute", observe)

    # Only the existing isolated test schema uses controlled statistics. The
    # runtime still uses its real restricted role and unchanged planner settings.
    admin_dsn = conninfo.make_conninfo(
        os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"],
        options=conninfo.conninfo_to_dict(postgres_dsn)["options"],
    )
    tables = ("source_transactions", "business_flow_projection_leaf_rows")
    prior_options = {}
    with Connection.connect(admin_dsn) as admin:
        for table in tables:
            options = admin.execute("select reloptions from pg_class where oid=%s::regclass", (table,)).fetchone()[0] or []
            prior_options[table] = next((option.split("=", 1)[1] for option in options
                                         if option.startswith("autovacuum_enabled=")), None)
            assert prior_options[table] in {None, "true", "false"}
            admin.execute(f"alter table {table} set (autovacuum_enabled=false)")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("set local statement_timeout='5s'")
                    changed = await supplement_refresh_suppliers(cur, {"job_id": "cold-payee-selection"},
                                                                  source_key="speed_lark")
                    assert len(changed) == 1
                    await cur.execute("select vendor_name,revision,is_deleted from cloud_vendor_master where vendor_id=%s",
                                      (changed[0],))
                    assert await cur.fetchone() == {"vendor_name": "Cold Fixture Roofing", "revision": 1, "is_deleted": 0}
                    await cur.execute("select count(*) as n from business_mutations where user_id='system:supplier-refresh' "
                                      "and payload->>'action'='created'")
                    assert (await cur.fetchone())["n"] == 1
                    await cur.execute("select count(*) as n from source_transactions where source_key='speed_lark' "
                                      "and is_deleted=0 and payee in ('Acme','Cold Fixture Roofing')")
                    assert (await cur.fetchone())["n"] == 30000
                    await cur.execute("select count(*) as n from business_flow_projection_leaf_rows "
                                      "where org_id='local' and source_key='speed_lark' and is_leaf and output_revision=1")
                    assert (await cur.fetchone())["n"] == 40000
                    def nodes(node):
                        yield node
                        for child in node.get("Plans", []):
                            yield from nodes(child)
                    assert len(plans) == 1
                    leaf_rows = sum(node["Actual Rows"] * node["Actual Loops"] for node in nodes(plans[0])
                                    if node.get("Alias") == "leaf" and "Scan" in node["Node Type"])
                    record_property("supplier_candidate_leaf_rows", leaf_rows)
                    assert leaf_rows == 1, "known exact suppliers must not probe every leaf"
        finally:
            await repository._pool.close()

    try:
        with Connection.connect(admin_dsn) as admin:
            admin.execute("insert into source_transactions(source_key,record_key,payee) "
                          "select 'speed_lark','cold-'||n,case when n=30000 then 'Cold Fixture Roofing' else 'Acme' end "
                          "from generate_series(1,30000) n")
            admin.execute("insert into business_flow_projection_leaf_rows"
                          "(org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,output_revision) "
                          "select 'local','speed_lark','cold-'||((n-1)%30000+1),(n-1)%30000+1,"
                          "'cold-leaf-'||n,0,n,true,1 from generate_series(1,40000) n")
            estimates = admin.execute("select reltuples from pg_class where oid=any(%s::regclass[])",
                                       (list(tables),)).fetchall()
            assert len(estimates) == 2 and all(row[0] < 0 for row in estimates), "fresh tables must have no ANALYZE statistics"
        _run_async(scenario())
    finally:
        with Connection.connect(admin_dsn) as admin:
            for table, previous in prior_options.items():
                if previous is None:
                    admin.execute(f"alter table {table} reset (autovacuum_enabled)")
                else:
                    admin.execute(f"alter table {table} set (autovacuum_enabled={previous})")


def test_supplier_refresh_uses_resolved_name_instead_of_vendor_number(postgres_dsn):
    from business_api.supplier_master import supplement_refresh_suppliers
    from business_api.vendor_supplier_jobs import rebuild_vendor_resolution
    from tests.test_project_analysis_outputs_postgres import _seed as seed_flows

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await seed_flows(repository)
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("update source_transactions set payee=case when record_key='published-1' "
                                  "then 'VEN1234 North Star Cabinets' else 'VEN8844 North Star Cabinets' end")
                created = await supplement_refresh_suppliers(cur, {"job_id": "label-refresh"}, source_key="ramp")
                assert len(created) == 1
                assert not await supplement_refresh_suppliers(cur, {"job_id": "label-repeat"}, source_key="ramp")
                await rebuild_vendor_resolution(cur, {"job_id": "label-rebuild", "request_scope": {"bootstrap": True}})
                rows = await (await cur.execute("select raw_payee,recognized_vendor_name,recognized_vendor_id "
                                                "from business_vendor_resolution_rows")).fetchall()
                assert {r["raw_payee"] for r in rows} == {"VEN1234 North Star Cabinets", "VEN8844 North Star Cabinets"}
                assert {(r["recognized_vendor_name"], r["recognized_vendor_id"]) for r in rows} == {
                    ("North Star Cabinets", created[0])
                }
        finally:
            await repository._pool.close()

    _run_async(scenario())
