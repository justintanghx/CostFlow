"""Real transaction boundaries for project work and ledger candidate absence."""

import asyncio
import threading
import uuid
from dataclasses import asdict, replace

import pytest

from business_api.dependency_scopes import (
    DependencyScope,
    acquire_scope,
    lock_projection_scope,
    validate_projection_scope,
)
from business_api.impact import ImpactGraph
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from costflow.services.financial_ledger import RULE_VERSION, PaymentLine
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("by_project", [False, True])
def test_scope_membership_keeps_project_and_record_branches_exact(postgres_dsn, by_project):
    async def scenario():
        from business_api.dependency_scopes import _expand_scope

        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    for index, (record, project) in enumerate((("moved", "A"), ("peer", "B"), ("unrelated", "C"))):
                        await cur.execute("insert into source_transactions(source_key,record_key,request_no) "
                                          "values('speed',%s,%s)", (record, record.upper()))
                        await cur.execute("""insert into business_flow_projection_leaf_rows(
                            org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
                            recognized_project_id,output_revision)
                            values('local','speed',%s,%s,%s,0,0,true,%s,1)""",
                            (record, 9800 + index, record, project))
                    # A pending manual move must retain both ownership fences, even
                    # for a tombstoned split. B's unrelated record must not recurse to C.
                    await cur.execute("""insert into split_rows(row_id,record_id,record_key,level,
                        sort_order,recognized_project_id,is_deleted) values
                        ('manual-moved',9800,'moved',0,0,'B',1),
                        ('manual-peer',9801,'peer',0,0,'C',0),
                        ('manual-only',9802,'unrelated',0,0,'A',0)""")
                    from scripts.phase9_projection_performance_collect import _RunSqlObserver

                    observed = _RunSqlObserver(cur)
                    scope = await _expand_scope(observed, projects=("A",) if by_project else (),
                        records=() if by_project else (("speed", "moved"),),
                        expand_project_candidates=True)
                    # Project selection reads A's memberships; record selection
                    # reads every old/manual owner of that exact source record.
                    assert scope.project_ids == (("A",) if by_project else ("A", "B"))
                    assert scope.flow_numbers == (("MOVED", "UNRELATED") if by_project else ("MOVED",))
                    assert scope.source_records == (() if by_project else (("speed", "moved"),))
                    # Membership and explicit source absence share one read;
                    # candidate ledger lookup is the second statement.
                    assert observed.statement_count == 2
                    class OwnershipOnlyCursor:
                        def __init__(self):
                            self.calls = 0
                        async def execute(self, sql, params):
                            self.calls += 1
                            assert "business_financial_ledgers" not in sql
                            return await cur.execute(sql, params)
                        async def fetchall(self):
                            return await cur.fetchall()
                    ownership_cursor = OwnershipOnlyCursor()
                    ownership = await _expand_scope(ownership_cursor, projects=("A",) if by_project else (),
                        records=() if by_project else (("speed", "moved"),), candidate_dependencies=False)
                    assert ownership_cursor.calls == 1
                    assert ownership.project_ids == scope.project_ids
                    assert ownership.source_records == scope.source_records
                    assert not ownership.flow_numbers and not ownership.ramp
                    empty = await _expand_scope(cur)
                    assert not empty.project_ids and not empty.flow_numbers and not empty.global_write
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_explicit_write_scope_preserves_read_fences_without_writing_foreign_projects():
    scope = DependencyScope(project_ids=("A", "B", "C"),
        source_records=(("speed", "shared"),), flow_numbers=("FLOW",),
        write_project_ids=("A",), comparison_project_ids=("B",))
    assert "project:C" in scope.keys
    assert "record:speed:shared" in scope.keys
    assert scope.write_keys == ("comparison:B", "project:A")
    assert replace(scope, write_project_ids=(), comparison_project_ids=()).write_keys == ()
    with pytest.raises(ValueError, match="fence"):
        replace(scope, write_project_ids=("outside",))


@pytest.mark.parametrize("parent_level", [0, 1, 2])
@pytest.mark.parametrize("children_deleted", [False, True])
def test_original_name_scope_uses_real_leaves_and_retains_deleted_owners(
    postgres_dsn, parent_level, children_deleted
):
    """A joined parent caption must not become a phantom financial project."""
    from business_api.dependency_scopes import _expand_scope
    from business_api.flow_leaf_projection import _manual_projection_rows

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn, conn.cursor() as cur:
                await cur.execute("insert into source_transactions(source_key,record_key,request_no) "
                                  "values('speed_lark','shared','SHARED')")
                await cur.execute("""insert into business_flow_projection_leaf_rows(
                    org_id,source_key,record_key,record_id,row_id,parent_row_id,level,sort_order,
                    is_leaf,project_name,recognized_project_id,output_revision) values
                    ('local','speed_lark','shared',9800,'auto-parent',null,1,0,false,'A | Old own','',1),
                    ('local','speed_lark','shared',9800,'standard-a','auto-parent',3,1,true,'A','A',1),
                    ('local','speed_lark','shared',9800,'raw-old','auto-parent',3,2,true,'Old own','',1),
                    ('local','speed_lark','shared',9800,'standard-auto-parent',null,1,3,false,'Auto parent','AUTO-PARENT',1),
                    ('local','speed_lark','shared',9800,'standard-auto-child','standard-auto-parent',3,4,true,'A','A',1)""")
                if children_deleted:
                    await cur.execute("delete from business_flow_projection_leaf_rows where row_id='standard-auto-child'")
                await cur.execute("""insert into split_rows(org_id,row_id,record_id,record_key,parent_row_id,
                    level,sort_order,project_name,recognized_project_id,recognized_project_state,is_deleted) values
                    ('local','manual-parent',9800,'shared',null,%s,0,'Manual parent','','user',0),
                    ('local','manual-raw',9800,'shared','manual-parent',3,1,'Manual own','','user',%s),
                    ('local','manual-b',9800,'shared','manual-parent',3,2,'B','B','user',%s),
                    ('local','ignored',9800,'shared',null,0,3,'Ignored','','ignored',0),
                    ('local','standard-manual-parent',9800,'shared',null,1,4,'Manual standard parent','MANUAL-PARENT','user',0),
                    ('local','standard-manual-child',9800,'shared','standard-manual-parent',3,5,'B','B','user',%s)""",
                    (parent_level, int(children_deleted), int(children_deleted), int(children_deleted)))
                await cur.execute("update business_flow_projection_leaf_rows set recognized_project_name='Old own' "
                                  "where row_id='raw-old'")
                await cur.execute("update split_rows set recognized_project_name=project_name "
                                  "where row_id in ('manual-parent','manual-raw')")
                await cur.execute("select * from split_rows where record_key='shared' order by row_id")
                manual_before = await cur.fetchall()
                produced = _manual_projection_rows({"source_key": "speed_lark", "record_key": "shared"},
                    record_id=9800, manual_rows=manual_before, output_revision=1)
                root_is_leaf = next(row.is_leaf for row in produced if row.row_id == 'manual-parent')
                assert root_is_leaf == (parent_level == 0 and children_deleted)
                assert not next(row.is_leaf for row in produced if row.row_id == 'standard-manual-parent')
                # These standard identities exist only on non-leaf parents.
                # A blanket is_leaf filter would silently lose both locks.
                expected = {"A", "B", "AUTO-PARENT", "MANUAL-PARENT", "raw:Old own", "raw:Manual own"}
                if root_is_leaf:
                    expected.add("raw:Manual parent")
                scope = await _expand_scope(cur, records=(("speed_lark", "shared"),))
                assert set(scope.project_ids) == expected
                assert not scope.global_write
                assert scope.source_records == (("speed_lark", "shared"),)
                assert scope.flow_numbers == ("SHARED",)
                # Exercise the independent project-selector branches as well.
                for project in ("raw:Old own", "raw:Manual own", "AUTO-PARENT", "MANUAL-PARENT"):
                    selected = await _expand_scope(cur, projects=(project,), expand_project_candidates=True)
                    assert selected.project_ids == (project,)
                    assert selected.flow_numbers == ("SHARED",)
                phantom = await _expand_scope(cur, projects=("raw:A | Old own",), expand_project_candidates=True)
                assert not phantom.flow_numbers  # An explicit unknown request is not silently erased.
                assert phantom.project_ids == ("raw:A | Old own",)
                parent = await _expand_scope(cur, projects=("raw:Manual parent",), expand_project_candidates=True)
                assert parent.flow_numbers == (("SHARED",) if root_is_leaf else ())
                # The pending deleted child's true old owner remains fenced even
                # once the FLOW producer has removed the old projected raw leaf.
                await cur.execute("delete from business_flow_projection_leaf_rows where row_id='raw-old'")
                after = await _expand_scope(cur, records=(("speed_lark", "shared"),))
                assert set(after.project_ids) == expected - {"raw:Old own"}
                await cur.execute("select * from split_rows where record_key='shared' order by row_id")
                assert await cur.fetchall() == manual_before
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_publication_read_expansion_preserves_exact_record_writes():
    mutation = DependencyScope(project_ids=("A",), source_records=(("speed", "edited"),),
        flow_numbers=("EDITED",), candidate_write=True, write_project_ids=("A",),
        comparison_project_ids=("A",))
    reads = DependencyScope(project_ids=("A", "B"),
        source_records=(("speed", "peer"),), flow_numbers=("PEER",), ramp=True)
    expanded = mutation.with_read_dependencies(reads)
    assert set(expanded.keys) == set(mutation.keys) | set(reads.keys)
    assert expanded.write_keys == mutation.write_keys
    assert expanded.with_read_dependencies(reads) == expanded
    for key in ("record:speed:missing", "project:B"):
        with pytest.raises(ValueError, match="candidate fence"):
            replace(expanded, write_dependency_keys=(key,))
    with pytest.raises(ValueError, match="same-organization"):
        mutation.with_read_dependencies(replace(reads, org_id="foreign"))


def test_global_scope_does_not_rederive_leaf_membership():
    from business_api.dependency_scopes import _expand_scope

    class NoReads:
        async def execute(self, *_args, **_kwargs):
            pytest.fail("global work must retain its existing organization fence")

    scope = asyncio.run(_expand_scope(NoReads(), global_write=True,
        projects=("A", "raw:Manual own"), records=(("speed_lark", "shared"),)))
    assert scope == DependencyScope(global_write=True, project_ids=("A", "raw:Manual own"))


@pytest.mark.parametrize("projects", [[], ["A"]])
def test_v2_batch_identity_never_grants_global_write(projects):
    from business_api.dependency_scopes import projection_global_write, projection_write_projects

    job = {"project_ids": projects, "source_batch_id": "import-batch", "request_scope": {
        "scope_version": 2, "scope_kind": "records", "source_records": [],
        "write_project_ids": projects, "comparison_project_ids": [], "global_reason": None}}
    assert projection_write_projects(job) == tuple(projects)
    assert not projection_global_write(job)
    job["request_scope"]["scope_kind"] = "global"
    with pytest.raises(ValueError, match="reason"):
        projection_global_write(job)
    job["request_scope"]["global_reason"] = "shared_rule_change"
    assert projection_global_write(job)


def test_legacy_batch_scope_is_not_reinterpreted():
    from business_api.dependency_scopes import projection_global_write

    assert projection_global_write({"project_ids": ["A"], "source_batch_id": "legacy"})


@pytest.mark.parametrize("candidate_write,comparison_write", [(False, False), (False, True), (True, False)])
def test_scope_caches_exact_keys_after_freezing_caller_containers(candidate_write, comparison_write):
    projects = ["B", "A", "A"]
    records = [["speed", "二"], ["speed", "one"], ["speed", "one"]]
    numbers = [" MISSING ", "001", "001"]
    scope = DependencyScope(project_ids=projects, source_records=records, flow_numbers=numbers,
        ramp=True, candidate_write=candidate_write, comparison_write=comparison_write)
    expected = DependencyScope(project_ids=("B", "A", "A"),
        source_records=(("speed", "二"), ("speed", "one"), ("speed", "one")),
        flow_numbers=(" MISSING ", "001", "001"), ramp=True,
        candidate_write=candidate_write, comparison_write=comparison_write)
    keys = ("comparison:A", "comparison:B", "flow: MISSING ", "flow:001", "project:A", "project:B",
            "ramp", "record:speed:one", "record:speed:二")
    writes = keys if candidate_write else (
        ("comparison:A", "comparison:B", "project:A", "project:B") if comparison_write else ("project:A", "project:B"))
    prior_hash = hash(scope)
    projects.append("foreign")
    records[0][1] = "changed"
    numbers.clear()
    assert scope == expected and hash(scope) == prior_hash == hash(expected)
    assert scope.keys == keys and scope.write_keys == writes
    assert scope.keys is scope.keys and scope.write_keys is scope.write_keys
    assert ", _keys=" not in repr(scope) and ", _write_keys=" not in repr(scope)


@pytest.mark.parametrize("global_first", [True, False])
def test_exclusive_gate_fences_scoped_work_without_redundant_physical_locks(postgres_dsn, global_first):
    class GateCursor:
        def __init__(self, cursor):
            self.cursor = cursor
            self.connection = cursor.connection

        async def execute(self, query, *args, **kwargs):
            assert "select case when key=any" not in str(query), "global gate already fences physical locks"
            return await self.cursor.execute(query, *args, **kwargs)

        async def fetchone(self):
            return await self.cursor.fetchone()

        async def fetchall(self):
            return await self.cursor.fetchall()

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        global_scope = DependencyScope(global_write=True, project_ids=("project-1",),
            source_records=(("speed_lark", "missing"),), flow_numbers=("ABSENT",), ramp=True)
        scoped = DependencyScope(project_ids=("unrelated-project",), candidate_write=True)
        entered, release, attempted, acquired = (asyncio.Event() for _ in range(4))

        async def holder():
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    scope = global_scope if global_first else scoped
                    await acquire_scope(GateCursor(cur) if scope.global_write else cur, scope)
                    entered.set()
                    await release.wait()

        async def waiter():
            await entered.wait()
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    scope = scoped if global_first else global_scope
                    attempted.set()
                    guard = await acquire_scope(GateCursor(cur) if scope.global_write else cur, scope)
                    assert tuple(key for key, _ in guard.versions) == ("global", *scope.keys)
                    await validate_projection_scope(cur, guard)
                    acquired.set()

        tasks = [asyncio.create_task(holder()), asyncio.create_task(waiter())]
        try:
            await asyncio.wait_for(attempted.wait(), 3)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(acquired.wait(), 0.1)
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(*tasks), 5)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    guard = await acquire_scope(GateCursor(cur), global_scope, write=False)
                    captured = guard.versions
            async with repository._pool.connection() as conn:
                await conn.execute("insert into business_dependency_revisions(org_id,scope_key,revision) "
                                   "values('local','record:speed_lark:missing',1)")
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    with pytest.raises(MutationRejected, match="Accounting inputs changed"):
                        await acquire_scope(GateCursor(cur), global_scope, expected_versions=captured)
                    await conn.rollback()
                    guard = await acquire_scope(GateCursor(cur), global_scope)
                    assert dict(guard.versions)["record:speed_lark:missing"] == 1
                    assert dict(guard.versions)["global"] == dict(captured)["global"] + 1
                    await validate_projection_scope(cur, guard)
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_five_project_rollups_with_ramp_inputs_do_not_serialize(postgres_dsn):
    async def scenario():
        from psycopg.types.json import Jsonb

        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    for index in range(5):
                        await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local',%s,%s)",
                                          (f"parallel-{index}", f"Parallel {index}"))
                        await cur.execute("insert into source_transactions(source_key,record_key,payee,amount) values('ramp',%s,'Recipient','100')",
                                          (f"parallel-{index}",))
                        await cur.execute("""insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,
                        row_id,level,sort_order,is_leaf,recognized_project_id,split_amount,output_revision)
                        values('local','ramp',%s,%s,%s,0,0,true,%s,100,1)""",
                            (f"parallel-{index}", 9000 + index, f"parallel-{index}", f"parallel-{index}"))
                        await cur.execute("""insert into business_financial_ledgers(org_id,project_id,version_id,rule_version,
                        ledger_lines,flow_content_hash,updated_by) values('local',%s,'test',%s,%s,'test','test')""",
                            (f"parallel-{index}", RULE_VERSION, Jsonb([asdict(PaymentLine(uuid.uuid4().hex,
                                "Payments", 2, "-100", payee="Recipient", ledger_type="Ramp"))])))
            release, entered = asyncio.Event(), [asyncio.Event() for _ in range(5)]

            async def project(index):
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("set local lock_timeout='2s'")
                        guard = await lock_projection_scope(cur, {
                            "job_type": "recalculate_project_rollups", "project_ids": [f"parallel-{index}"],
                            "request_scope": {"source_records": [], "candidate_change": False}})
                        assert guard.scope.write_keys == (f"project:parallel-{index}",)
                        assert guard.scope.ramp  # Real ledger reads share the Ramp candidate domain.
                        entered[index].set()
                        await release.wait()
                        await validate_projection_scope(cur, guard)

            tasks = [asyncio.create_task(project(index)) for index in range(5)]
            try:
                await asyncio.wait_for(asyncio.gather(*(event.wait() for event in entered)), 3)
            finally:
                release.set()
                await asyncio.gather(*tasks)
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("ramp", [False, True])
@pytest.mark.parametrize("has_leaf", [False, True])
def test_changed_candidate_locks_referencing_ledger_project_before_publish(postgres_dsn, ramp, has_leaf):
    async def scenario():
        from psycopg.types.json import Jsonb

        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            source = "ramp" if ramp else "speed_lark"
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','Project 2')")
                    await cur.execute("""insert into source_transactions(source_key,record_key,request_no,payee,amount)
                    values(%s,'foreign','KNOWN-001','Recipient','100')""", (source,))
                    if has_leaf:
                        await cur.execute("""insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,
                        row_id,level,sort_order,is_leaf,recognized_project_id,split_amount,output_revision)
                        values('local',%s,'foreign',901,'foreign',0,0,true,'project-2',100,1)""", (source,))
                    await cur.execute("""insert into business_financial_ledgers(org_id,project_id,version_id,rule_version,
                    ledger_lines,flow_content_hash,updated_by) values('local','project-1','test',%s,%s,'test','test')""",
                        (RULE_VERSION, Jsonb([asdict(PaymentLine(uuid.uuid4().hex, "Payments", 2, "-100",
                            flow_no="" if ramp else "KNOWN-001", payee="Recipient", ledger_type="Ramp" if ramp else "Bank"))])))
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    guard = await lock_projection_scope(cur, {"job_type": "recalculate_project_rollups",
                        "project_ids": ["project-2"], "request_scope": {"candidate_change": True,
                        "source_records": [{"source_key": source, "record_key": "foreign"}]}})
                    assert guard.project_ids == ("project-1", "project-2")
                    assert guard.scope.ramp is ramp
                    await validate_projection_scope(cur, guard)
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_missing_flow_candidate_blocks_same_number_but_not_unrelated_project(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            reader = DependencyScope(project_ids=("project-1",), flow_numbers=("ABSENT-001",), candidate_write=True)
            entered, release, writer_done = asyncio.Event(), asyncio.Event(), asyncio.Event()
            captured = []

            async def read_missing():
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        captured.append(await acquire_scope(cur, reader, write=False))
                        entered.set()
                        await release.wait()

            async def write_candidate():
                await entered.wait()
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await acquire_scope(cur, DependencyScope(project_ids=("project-2",),
                            flow_numbers=("ABSENT-001",), candidate_write=True))
                        writer_done.set()

            reading, writing = asyncio.create_task(read_missing()), asyncio.create_task(write_candidate())
            try:
                await entered.wait()
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("set local lock_timeout='500ms'")
                        await acquire_scope(cur, DependencyScope(project_ids=("project-3",),
                            flow_numbers=("DIFFERENT",), candidate_write=True))
                assert not writer_done.is_set()
            finally:
                release.set()
                await asyncio.gather(reading, writing)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    with pytest.raises(MutationRejected, match="Accounting inputs changed"):
                        await acquire_scope(cur, reader, expected_versions=captured[0].versions)
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_guard_is_not_reused_after_transaction_or_on_another_connection(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            job = {"job_type": "recalculate_project_rollups", "project_ids": ["project-1"]}
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    original = await lock_projection_scope(cur, job)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    with pytest.raises(MutationRejected, match="Inputs changed"):
                        await validate_projection_scope(cur, original)
                    current = await lock_projection_scope(cur, job)
                    assert current.transaction_id != original.transaction_id
                    await validate_projection_scope(cur, current)
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_validation_checks_the_complete_vector_without_transferring_it(postgres_dsn):
    class ValidationCursor:
        def __init__(self, cursor):
            self.cursor = cursor
            self.connection = cursor.connection

        async def execute(self, *args, **kwargs):
            return await self.cursor.execute(*args, **kwargs)

        async def fetchone(self):
            return await self.cursor.fetchone()

        async def fetchall(self):
            raise AssertionError("scope validation must return one full-vector decision")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    scope = DependencyScope(project_ids=("project-1",),
                        source_records=tuple(("speed_lark", f"absent-{index:04d}") for index in range(1000)),
                        flow_numbers=("ABSENT",), ramp=True)
                    guard = await acquire_scope(cur, scope, write=False)
                    bounded = ValidationCursor(cur)
                    await validate_projection_scope(bounded, guard)
                    variants = (guard.versions[:-1], (*guard.versions, guard.versions[-1]),
                                tuple(reversed(guard.versions)),
                                (*guard.versions[:-1], (guard.versions[-1][0], 1)),
                                (*guard.versions[:-1], (guard.versions[-1][0], False)))
                    for versions in variants:
                        with pytest.raises(MutationRejected, match="Inputs changed"):
                            await validate_projection_scope(bounded, replace(guard, versions=versions))
                    with pytest.raises(MutationRejected, match="Inputs changed"):
                        await validate_projection_scope(bounded, replace(guard, connection=guard.connection + 1))
                    # The last previously absent record changes within this TX:
                    # every value must be compared, including missing-row zeros.
                    await cur.execute("insert into business_dependency_revisions(org_id,scope_key,revision) "
                                      "values('local',%s,1)", (guard.versions[-1][0],))
                    with pytest.raises(MutationRejected, match="Inputs changed"):
                        await validate_projection_scope(bounded, guard)
                    await conn.rollback()
                    with pytest.raises(MutationRejected, match="Inputs changed"):
                        await validate_projection_scope(bounded, guard)
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("edited_project", ["project-1", "project-2"])
def test_ledger_pure_prepare_releases_project_transaction_and_rejects_changed_input(postgres_dsn, monkeypatch, edited_project):
    async def scenario():
        import business_api.financial_ledger_accounting as accounting

        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','Project 2')")
            user = UserContext(user_id="scope-ledger", role="super_admin", project_ids=["project-1"])
            request = {"project_id": "project-1", "rule_version": RULE_VERSION, "currency": "USD",
                       "currency_confirmed": True, "mode": "complete", "lines": [asdict(PaymentLine(
                           uuid.uuid4().hex, "Payments", 2, "-100", flow_no="UNKNOWN", payee="Recipient",
                           payment_date="2026-09-01"))]}
            preview = await repository.preview_financial_ledger(request, user=user)
            assert not preview["blocked"]
            body = MutationDryRunRequest(operation="upsert", entity_type="financial_ledger", entity_id="project-1",
                client_mutation_id=uuid.uuid4().hex, payload={**preview["request"], "preview_hash": preview["preview_hash"]})
            entered, release = threading.Event(), threading.Event()
            original = accounting.compare_ledger

            def paused(*args, **kwargs):
                entered.set()
                assert release.wait(5)
                return original(*args, **kwargs)

            monkeypatch.setattr(accounting, "compare_ledger", paused)
            pending = asyncio.create_task(repository.commit_mutation(body, user=user,
                impact=ImpactGraph().resolve("upsert", "financial_ledger"), operation_id="ledger-pending", diagnostics_id="ledger-pending"))
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                edit = MutationDryRunRequest(operation="upsert", entity_type="project_profile", entity_id=edited_project,
                    client_mutation_id=uuid.uuid4().hex, payload={"field_key": "project_type", "new_value": "Residential"})
                response = await asyncio.wait_for(repository.commit_mutation(edit, user=user,
                    impact=ImpactGraph().resolve("upsert", "project_profile"), operation_id="manual-edit", diagnostics_id="manual-edit"), 2)
                assert response.authoritative["invalidation"] == {"global": False, "project_ids": [edited_project]}
            finally:
                release.set()
            if edited_project == "project-1":
                with pytest.raises(MutationRejected) as stale:
                    await pending
                assert stale.value.code == "ledger_preview_stale"
            else:
                assert (await pending).ok
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select count(*) count from business_financial_ledgers")
                    assert (await cur.fetchone())["count"] == int(edited_project == "project-2")
                    await cur.execute("select count(*) count from cloud_off_process_cost")
                    assert (await cur.fetchone())["count"] == int(edited_project == "project-2")
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_large_exact_dependency_set_uses_bounded_postgres_lock_memory(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    scope = DependencyScope(project_ids=("project-1",),
                        source_records=tuple(("speed_lark", f"record-{index}") for index in range(40000)),
                        flow_numbers=tuple(f"FLOW-{index}" for index in range(20000)))
                    guard = await acquire_scope(cur, scope, write=False)
                    assert len(guard.versions) == 60003  # Exact absence tokens remain independent.
                    await cur.execute("select count(*) count from pg_locks where pid=pg_backend_pid() and locktype='advisory'")
                    assert (await cur.fetchone())["count"] <= 515
                    await validate_projection_scope(cur, guard)
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_job_creator_observes_expanded_terminal_scope_without_new_edit_permission(postgres_dsn):
    async def scenario():
        import httpx

        from business_api.app import create_app
        from tests.test_business_api_contracts import FakeSessionChecker, _settings

        class Auth:
            async def user_from_bearer(self, token):
                return UserContext(user_id=token, role="editor", project_ids=["project-1"])

        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            checker = FakeSessionChecker()
            app = create_app(_settings(), auth_backend=Auth(), repository=repository, session_checker=checker)
            headers = {"Authorization": "Bearer creator-b", "X-CostFlow-Client-Version": "2.3.0",
                       "X-CostFlow-Actor-Session-Id": "creator-session"}
            start = {"job_type": "recalculate_project_rollups", "project_ids": ["project-1"],
                     "idempotency_key": "created-on-b"}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                for key, value in (("mutation_entity_type", "project_master"), ("dependency_global", "true"),
                                   ("candidate_change", "true"), ("financial_change", "false"),
                                   ("requires_supplier_rollup", "false")):
                    forged = await client.post("/jobs", headers=headers,
                        json={**start, "idempotency_key": f"forged-{key}", "scope": {key: value}})
                    assert forged.status_code == 400 and forged.json()["code"] == "invalid_compute_scope"
                created = await client.post("/jobs", headers=headers, json=start)
                assert created.status_code == 200, created.text
                job_id = created.json()["job_id"]
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        # Same persisted terminal shape as worker scope expansion.
                        await cur.execute("""update business_compute_jobs set status='succeeded',output_revision=1,
                        project_ids='["project-1","foreign-a"]'::jsonb,
                        request_scope='{"dependency_global":false}'::jsonb where job_id=%s""", (job_id,))
                terminal = await client.get(f"/jobs/{job_id}", headers=headers)
                assert terminal.status_code == 200, terminal.text
                assert terminal.json()["status"] == "succeeded"
                assert terminal.json()["project_ids"] == ["project-1"]
                assert terminal.json()["invalidation"] == {"global": False, "project_ids": ["project-1"]}
                jobs = (await client.get("/jobs", headers=headers)).json()["items"]
                assert next(job for job in jobs if job["job_id"] == job_id)["project_ids"] == ["project-1"]
                replay = await client.post("/jobs", headers=headers, json=start)
                assert replay.status_code == 200 and replay.json()["project_ids"] == ["project-1"]
                stranger = {**headers, "Authorization": "Bearer another-b"}
                assert (await client.get(f"/jobs/{job_id}", headers=stranger)).status_code == 404
                assert (await client.post(f"/jobs/{job_id}/cancel", headers=stranger)).status_code in {403, 404}
                denied = await client.post("/mutations", headers={**headers, "Idempotency-Key": "foreign-edit"}, json={
                    "operation": "upsert", "entity_type": "project_profile", "entity_id": "foreign-a",
                    "client_mutation_id": "foreign-edit", "payload": {"field_key": "project_type", "new_value": "Denied"}})
                assert denied.status_code == 403
                assert ("creator-b", "creator-session") in checker.calls
                checker.revoked = True
                assert (await client.get(f"/jobs/{job_id}", headers=headers)).status_code == 401
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_preheld_mutation_scope_keeps_first_read_and_skips_duplicate(postgres_dsn, monkeypatch):
    import business_api.dependency_scopes as scopes

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="scope-test", role="super_admin")
        reads = []
        original = scopes.mutation_scope
        async def count(*args, **kwargs):
            value = await original(*args, **kwargs)
            reads.append(value)
            return value
        monkeypatch.setattr(scopes, "mutation_scope", count)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    first = await scopes.lock_mutation_scope(cur, (), user, extra_project_ids=("project-1",))
                    assert not first.locks_preheld and len(reads) == 2
                    again = await scopes.lock_mutation_scope(cur, (), user, extra_project_ids=("project-1",))
                    assert again.locks_preheld and len(reads) == 3
                    assert again.transaction_id == first.transaction_id
                    from business_api.recovery_inputs import advance_input_revision

                    await cur.execute("select input_revision from business_dependency_revisions "
                                      "where org_id='local' and scope_key='project:project-1'")
                    input_before = (await cur.fetchone())["input_revision"]
                    await advance_input_revision(cur, first.scope)
                    await advance_input_revision(cur, again.scope)
                    await cur.execute("select input_revision from business_dependency_revisions "
                                      "where org_id='local' and scope_key='project:project-1'")
                    assert (await cur.fetchone())["input_revision"] == input_before + 2
                    assert await scopes._versions(cur, again.scope) == again.versions
                    with pytest.raises(MutationRejected, match="Input scope changed"):
                        await scopes.lock_mutation_scope(cur, (), user, extra_project_ids=("project-1", "unheld-project"))
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    start = len(reads)
                    fresh = await scopes.lock_mutation_scope(cur, (), user, extra_project_ids=("project-1",))
                    assert not fresh.locks_preheld and len(reads) == start + 2
                    assert fresh.transaction_id != first.transaction_id
        finally:
            await repository._pool.close()
    _run_async(scenario())
