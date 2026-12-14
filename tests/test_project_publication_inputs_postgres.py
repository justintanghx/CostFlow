"""Real input identity, candidate absence and scope revalidation for fact demand."""

import asyncio
from copy import deepcopy
from dataclasses import replace

import pytest
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from business_api import project_publication_inputs as inputs
from business_api.change_events import canonical_content_hash
from business_api.dependency_scopes import DependencyScope, _expand_scope, acquire_scope
from business_api.read_models import ReadModelUnavailable
from business_api.repository import MutationRejected
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _show_fixture_projects_in_cost_summary

postgres_dsn = _postgres_dsn


def test_v2_unique_a_edit_keeps_shared_graph_as_reads_only(monkeypatch):
    from collections import defaultdict

    from business_api.dependency_scopes import _explicit_projection_scope

    r0, r1, r2 = (("speed", key) for key in ("r0", "r1", "r2"))
    graph = (defaultdict(set, {"A": {r0, r1}, "B": {r1, r2}, "C": {r2}}),
        defaultdict(set, {r0: {"A"}, r1: {"A", "B"}, r2: {"B", "C"}}),
        {r0: "N0", r1: "N1", r2: "N2"}, defaultdict(set), set(), defaultdict(set))

    async def scope_inputs(_cur, _org, *, projects=None):
        assert projects == ("A",)
        return graph

    monkeypatch.setattr(inputs, "_scope_inputs", scope_inputs)
    legacy = inputs._combined_scope(inputs._batch_scopes(
        graph, "local", ("A",), expand_projects=True).values(), "local")
    assert legacy.project_ids == ("A", "B", "C")
    job = {"project_ids": ["A"], "request_scope": {"scope_version": 2,
        "scope_kind": "projects", "write_project_ids": ["A"],
        "comparison_project_ids": [], "global_reason": None}}
    captured = {}
    scope = asyncio.run(inputs._requested_scope(None, "local", ("A",), (), True,
        exact_write=True, captured_scopes=captured))
    scope = _explicit_projection_scope(scope, job)
    assert scope.write_keys == ("project:A",)
    assert "project:B" in scope.keys
    assert set(captured) == {"A"}
    assert r2 not in scope.source_records


def test_retired_inferred_raw_owner_keeps_read_fence_without_financial_write(postgres_dsn):
    async def check():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn, conn.cursor() as cur:
            await _seed(cur)
            await cur.execute("""update split_rows set recognized_project_id='', recognized_project_name='old owner'
                where row_id='manual-old-owner'""")
            for selected in (("A",), ("A", "raw:old owner")):
                scope = await inputs._snapshot_scope(cur, {"project_ids": selected}, org_id="local",
                                                     selected=selected, write=True, global_write=False)
                assert "project:raw:old owner" in scope.keys
                assert "comparison:A" in scope.write_keys
                assert ("project:raw:old owner" in scope.write_keys) == ("raw:old owner" in selected)
            await conn.rollback()

    _run_async(check())


async def _seed(cur):
    for project in ("A", "B", "C", "D", "L1", "L2", "R"):
        await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local',%s,%s)",
                          (project, project))
    for index, (source, record, number, project) in enumerate((
        ("speed", "same-record", "NUMBER-A", "A"),
        ("speed", "other-record", "NUMBER-B", "C"),
        ("ramp", "ramp-record", "", "R"),
    ), 1):
        await cur.execute("insert into source_transactions(source_key,record_key,request_no,amount) values(%s,%s,%s,10)",
                          (source, record, number))
        await cur.execute("""insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,
            record_id,row_id,level,sort_order,is_leaf,recognized_project_id,split_amount,output_revision)
            values('local',%s,%s,%s,%s,0,0,true,%s,10,1)""", (source, record, index, record, project))
    # A tombstoned manual sibling is still old ownership used by the original
    # lock resolver; excluding it would make the new proof narrower.
    await cur.execute("""insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,
        recognized_project_id,is_deleted) values('local','manual-old-owner',1,'same-record',3,1,'B',1)""")
    for project, lines in (("L1", [{"flow_no": "NUMBER-A"}, {"flow_no": "ABSENT"}]),
                           ("L2", [{"flow_no": "ABSENT"}, {"flow_no": "NUMBER-B"}]),
                           ("R", [{"ledger_type": "Ramp"}])):
        await cur.execute("""insert into business_financial_ledgers(org_id,project_id,version_id,rule_version,
            ledger_lines,flow_content_hash,updated_by) values('local',%s,'v','rules',%s,'hash','test')""",
                          (project, Jsonb(lines)))


async def _seal_input_vectors(cur):
    """Persist real captured vectors; numerical financial behavior is tested separately."""
    await _show_fixture_projects_in_cost_summary(cur)
    guard = await acquire_scope(cur, DependencyScope(global_write=True))
    projects = [row["project_id"] for row in await (await cur.execute(
        "select project_id from cloud_project_master where org_id='local' order by project_id")).fetchall()]
    captured = await inputs.capture_project_input_proofs(cur, org_id="local", project_ids=projects, guard=guard)
    rows = [{"project_id": project, "values": {}} for project in projects]
    await cur.execute("""insert into business_project_rollup_outputs(output_revision,job_id,job_type,
        project_ids,row_count,content_hash) values(1,'input-test-seal','recalculate_project_rollups',%s,%s,%s)""",
        (Jsonb(projects), len(projects), canonical_content_hash(rows)))
    for project in projects:
        proof = {**captured[project]["proof"], "publication": {"included_terminal_jobs": []}}
        await cur.execute("""insert into business_project_rollup_snapshot_rows(
            output_revision,org_id,project_id,values,input_proof,input_hash)
            values(1,'local',%s,'{}',%s,%s)""", (project, Jsonb(proof), canonical_content_hash(proof)))


def test_v2_publication_guard_does_not_advance_foreign_dependency_versions(postgres_dsn):
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            async with connection.cursor() as cur:
                await _seed(cur)
                await _seal_input_vectors(cur)
            await connection.commit()
            job = {"project_ids": ["A"], "request_scope": {"scope_version": 2,
                "scope_kind": "projects", "write_project_ids": ["A"],
                "comparison_project_ids": [], "source_records": [], "global_reason": None}}
            async with connection.cursor() as cur:
                snapshot = await inputs.capture_project_publication_snapshot(cur, job, write=True)
                assert snapshot.financial_project_ids == ("A",)
                assert "B" in snapshot.scope.project_ids
            await connection.commit()
            async with connection.cursor() as cur:
                guard = await inputs.lock_project_publication_snapshot(cur, job, snapshot)
                assert guard.scope.write_keys == ("project:A",)
                assert job["project_ids"] == ["A"]
                before = dict(snapshot.versions)
                after = dict(guard.versions)
                assert after["project:A"] == before["project:A"] + 1
                assert all(after[key] == value for key, value in before.items() if key != "project:A")
            await connection.rollback()
    _run_async(scenario())


def test_batched_input_closure_matches_original_reader_and_retains_absence(postgres_dsn):
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            async with connection.cursor() as cur:
                await _seed(cur)
                graph = await inputs._scope_inputs(cur, "local")
                for project in ("A", "B", "C", "D", "L1", "R"):
                    actual = inputs._project_scope(graph, "local", project)
                    scoped = await inputs._scope_inputs(cur, "local", projects=(project,))
                    assert inputs._project_scope(scoped, "local", project) == actual
                    # All co-owners and absent-flow ledger dependencies survive;
                    # unrelated source records never cross the SQL boundary.
                    assert set(scoped[2]) == set(graph[0][project])
                    original = await _expand_scope(cur, org_id="local", projects=(project,),
                        records=tuple(graph[0][project]), expand_ledgers=True, expand_project_candidates=True)
                    assert actual == original
                scope = inputs._project_scope(graph, "local", "A")
                assert scope.project_ids == ("A", "B", "L1", "L2")
                assert scope.source_records == (("speed", "same-record"),)
                assert scope.flow_numbers == ("ABSENT", "NUMBER-A", "NUMBER-B")
                assert inputs._project_scope(graph, "local", "R").ramp
                assert inputs._project_scope(graph, "local", "D").keys == ("comparison:D", "project:D")
                empty = await inputs._scope_inputs(cur, "local", projects=())
                assert not empty[0] and not empty[1] and not empty[2]
            await connection.rollback()
    _run_async(scenario())


def test_retained_rr_closures_seal_the_actual_post_write_vector(postgres_dsn, monkeypatch):
    from business_api.project_analysis_outputs import _serialized_preparation_bytes

    validations = []
    original_validate = inputs.validate_projection_scope

    async def observed_validate(*args, **kwargs):
        validations.append(1)
        return await original_validate(*args, **kwargs)

    monkeypatch.setattr(inputs, "validate_projection_scope", observed_validate)

    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            async with connection.cursor() as cur:
                await _seed(cur)
                await _seal_input_vectors(cur)
                await connection.commit()
                await cur.execute("set transaction isolation level repeatable read read only")
                job = {"job_type": "recalculate_project_rollups", "project_ids": ["A"], "request_scope": {}}
                snapshot = await inputs.capture_project_publication_snapshot(cur, job, write=True)
                retained_inputs = snapshot.retained_inputs()
                assert retained_inputs["scope"]["_keys"] == snapshot.scope.keys
                for project, scope in snapshot.project_scopes.items():
                    assert retained_inputs["project_scopes"][project]["_keys"] == scope.keys
                    assert retained_inputs["project_scopes"][project]["_write_keys"] == scope.write_keys
                without_cache = {**retained_inputs,
                    "scope": {key: value for key, value in retained_inputs["scope"].items() if not key.startswith("_")},
                    "project_scopes": {project: {key: value for key, value in scope.items() if not key.startswith("_")}
                        for project, scope in retained_inputs["project_scopes"].items()}}
                assert _serialized_preparation_bytes(retained_inputs) > _serialized_preparation_bytes(without_cache)
                before = dict(snapshot.versions)
                await connection.rollback()
                guard = await inputs.lock_project_publication_snapshot(cur, job, snapshot)
                projects = tuple(snapshot.project_scopes)
                validations.clear()
                retained = await inputs.capture_project_input_proofs(cur, org_id="local", project_ids=projects,
                                                                   guard=guard, snapshot=snapshot)
                assert len(validations) == 1
                validations.clear()
                fresh = await inputs.capture_project_input_proofs(cur, org_id="local", project_ids=projects, guard=guard)
                assert len(validations) == 2, "fresh membership/version reads retain both full-vector boundaries"
                assert retained == fresh

                def unexpected_base_hash(_proof):
                    raise AssertionError("publication metadata will change this base proof immediately")

                with monkeypatch.context() as patch:
                    patch.setattr(inputs, "canonical_content_hash", unexpected_base_hash)
                    unhashed = await inputs.capture_project_input_proofs(cur, org_id="local", project_ids=projects,
                        guard=guard, snapshot=snapshot, include_hash=False)
                assert unhashed == {project: {"proof": result["proof"]} for project, result in retained.items()}
                actual = dict(guard.versions)
                for project, result in retained.items():
                    expected_keys = ("global", *snapshot.project_scopes[project].keys)
                    assert result["proof"]["inputs"]["versions"] == {key: actual[key] for key in expected_keys}
                    assert result["hash"] == canonical_content_hash(result["proof"])
                assert actual["project:A"] == before["project:A"] + 1
                assert actual["comparison:A"] == before["comparison:A"] + 1
                assert actual["flow:ABSENT"] == before["flow:ABSENT"]
                with pytest.raises(ReadModelUnavailable, match="do not match"):
                    await inputs.capture_project_input_proofs(cur, org_id="local", project_ids=projects,
                        guard=guard, snapshot=replace(snapshot, project_scopes={}))
            await connection.rollback()

    _run_async(scenario())


def test_proofs_batch_check_only_inputs_and_reject_foreign_or_incomplete_guard(postgres_dsn):
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            async with connection.cursor() as cur:
                await _seed(cur)
                await _seal_input_vectors(cur)
                await connection.commit()
                job = {"job_type": "recalculate_project_rollups", "project_ids": ["A"],
                       "request_scope": {"candidate_change": False}}
                guard = await inputs.lock_project_publication_inputs(cur, job, write=True)
                assert set(job["project_ids"]) == {"A", "B", "L1", "L2"}
                proofs = await inputs.capture_project_input_proofs(cur, org_id="local", project_ids=job["project_ids"], guard=guard)
                assert set(proofs) == set(job["project_ids"])
                financial = await inputs.capture_project_input_proofs(cur, org_id="local", project_ids=("A",),
                                                                      guard=guard, financial_only=True)
                financial_proof = financial["A"]["proof"]
                assert set(financial_proof["inputs"]["versions"]) == {"global", "project:A"}
                assert "B" in financial_proof["inputs"]["scope"]["project_ids"]
                assert financial_proof["inputs"]["rules"] == "costflow.project-financial-inputs.v3"
                assert guard.scope.comparison_write
                versions = (await cur.execute("select scope_key,revision from business_dependency_revisions where org_id='local'"))
                rows = await versions.fetchall()
                queries = []

                def fetchall(sql, params):
                    queries.append((sql, params))
                    wanted = set(params[1])
                    return [row for row in rows if row["scope_key"] in wanted]

                # Recorded publication metadata and terminal jobs are checked
                # by the status owner, never turned into a moving input key.
                by_project = {project: {**item["proof"], "publication": {"included_terminal_jobs": ["old-job"]}}
                              for project, item in proofs.items()}
                assert inputs.project_input_proofs_are_current(fetchall, org_id="local", proofs_by_project=by_project) == dict.fromkeys(by_project, True)
                assert len(queries) == 1 and "business_dependency_revisions" in queries[0][0]
                rows.append({"scope_key": "project:D", "revision": 77})
                assert inputs.project_input_proof_is_current(fetchall, org_id="local", project_id="A", proof=by_project["A"])
                rows.append({"scope_key": "flow:ABSENT", "revision": 1})
                assert not inputs.project_input_proof_is_current(fetchall, org_id="local", project_id="A", proof=by_project["A"])
                malformed = deepcopy(by_project["A"])
                del malformed["inputs"]["versions"]["flow:ABSENT"]
                with pytest.raises(ReadModelUnavailable, match="malformed"):
                    inputs.project_input_proof_is_current(fetchall, org_id="local", project_id="A", proof=malformed)
                with pytest.raises(ReadModelUnavailable, match="malformed"):
                    inputs.project_input_proof_is_current(fetchall, org_id="another", project_id="A", proof=by_project["A"])
                # A comparison-only key cannot invalidate the financial seal;
                # the own-project and shared-rule keys must still invalidate it.
                assert inputs.project_input_proof_is_current(fetchall, org_id="local", project_id="A", proof=financial_proof)
                for changed_key in ("project:A", "global"):
                    changed = deepcopy(financial_proof)
                    changed["inputs"]["versions"][changed_key] += 1
                    assert not inputs.project_input_proof_is_current(fetchall, org_id="local", project_id="A", proof=changed)
                malformed = deepcopy(financial_proof)
                del malformed["inputs"]["versions"]["project:A"]
                with pytest.raises(ReadModelUnavailable, match="malformed"):
                    inputs.project_input_proof_is_current(fetchall, org_id="local", project_id="A", proof=malformed)
            await connection.rollback()
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            async with connection.cursor() as cur:
                narrow = await acquire_scope(cur, DependencyScope(project_ids=("A",)))
                with pytest.raises(MutationRejected, match="scope changed"):
                    await inputs.capture_project_input_proofs(cur, org_id="local", project_ids=("A",), guard=narrow)
            await connection.rollback()
    _run_async(scenario())


def test_materialization_read_guard_blocks_missing_candidate_until_release(postgres_dsn):
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as setup:
            async with setup.cursor() as cur:
                await _seed(cur)
        ready, release, attempted, written = (asyncio.Event() for _ in range(4))

        async def reader():
            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
                async with connection.cursor() as cur:
                    job = {"job_type": "materialize_project_facts", "project_ids": ["A"],
                           "request_scope": {"org_id": "local"}}
                    guard = await inputs.lock_project_publication_inputs(cur, job)
                    assert job["project_ids"] == ["A"]
                    assert "flow:ABSENT" in guard.scope.keys
                    ready.set()
                    await release.wait()

        async def writer():
            await ready.wait()
            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
                async with connection.cursor() as cur:
                    attempted.set()
                    await acquire_scope(cur, DependencyScope(project_ids=("D",), flow_numbers=("ABSENT",), candidate_write=True))
                    written.set()

        tasks = [asyncio.create_task(reader()), asyncio.create_task(writer())]
        try:
            await asyncio.wait_for(attempted.wait(), 3)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(written.wait(), 0.1)
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(*tasks), 5)
        assert written.is_set()
    _run_async(scenario())


def test_scope_change_while_waiting_requires_a_new_complete_attempt(postgres_dsn, monkeypatch):
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as setup:
            async with setup.cursor() as cur:
                await _seed(cur)
        observed = asyncio.Event()
        original = inputs._scope_inputs

        async def observed_inputs(cur, org_id, **kwargs):
            result = await original(cur, org_id, **kwargs)
            observed.set()
            return result

        monkeypatch.setattr(inputs, "_scope_inputs", observed_inputs)

        async def reader():
            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
                async with connection.cursor() as cur:
                    with pytest.raises(MutationRejected, match="Project inputs changed"):
                        await inputs.lock_project_publication_inputs(cur, {
                            "job_type": "materialize_project_facts", "project_ids": ["A"]})

        writer = await AsyncConnection.connect(postgres_dsn, row_factory=dict_row)
        task = None
        try:
            async with writer.cursor() as cur:
                await acquire_scope(cur, DependencyScope(global_write=True))
                await cur.execute("update split_rows set recognized_project_id='D' where row_id='manual-old-owner'")
            task = asyncio.create_task(reader())
            await asyncio.wait_for(observed.wait(), 3)
        finally:
            await writer.commit()
            await writer.close()
            if task is not None:
                await asyncio.wait_for(task, 5)
    _run_async(scenario())


def test_materializer_rejects_disagreeing_organization_before_query():
    async def scenario():
        with pytest.raises(ReadModelUnavailable, match="organization is inconsistent"):
            await inputs.lock_project_publication_inputs(None, {
                "org_id": "local", "project_ids": ["A"], "request_scope": {"org_id": "another"}})
    _run_async(scenario())


@pytest.mark.parametrize("number,expected_projects", [("UNREFERENCED", ()), ("NUMBER-A", ("L1", "L2"))])
def test_zero_project_record_keeps_exact_copy_forward_or_foreign_ledger_scope(postgres_dsn, number, expected_projects):
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            async with connection.cursor() as cur:
                await _seed(cur)
                await cur.execute("insert into source_transactions(source_key,record_key,request_no,amount) "
                                  "values('speed','unassigned',%s,1)", (number,))
                await _seal_input_vectors(cur)
                await connection.commit()
                job = {"job_type": "recalculate_project_rollups", "project_ids": [],
                       "request_scope": {"source_records": [{"source_key": "speed", "record_key": "unassigned"}]}}
                guard = await inputs.lock_project_publication_inputs(cur, job, write=True)
                assert not guard.scope.global_write
                assert guard.project_ids == expected_projects
                assert ("speed", "unassigned") in guard.scope.source_records
                assert number in guard.scope.flow_numbers
                assert job["project_ids"] == list(expected_projects)
                captured = await inputs.capture_project_input_proofs(cur, org_id="local", project_ids=expected_projects, guard=guard)
                assert set(captured) == set(expected_projects)
            await connection.rollback()
    _run_async(scenario())


@pytest.mark.parametrize("legacy", [False, True])
def test_global_or_legacy_input_drift_repairs_all_projects_before_scoped_lock(postgres_dsn, legacy):
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
            async with connection.cursor() as cur:
                await _seed(cur)
                if legacy:
                    await _show_fixture_projects_in_cost_summary(cur)
                    await cur.execute("""insert into business_project_rollup_outputs(output_revision,job_id,job_type)
                        values(1,'legacy','recalculate_project_rollups')""")
                else:
                    await _seal_input_vectors(cur)
                await connection.commit()
                if not legacy:
                    # A preceding global input worker advanced G; its F tail
                    # still declares one project and must reseal the others.
                    await acquire_scope(cur, DependencyScope(global_write=True))
                    await connection.commit()
                assert await inputs._global_repair_required(cur, "local")
                job = {"job_type": "recalculate_project_rollups", "project_ids": ["A"],
                       "request_scope": {"source_records": [{"source_key": "speed", "record_key": "same-record"}]}}
                guard = await inputs.lock_project_publication_inputs(cur, job, write=True)
                assert guard.scope.global_write
            await connection.rollback()
    _run_async(scenario())


def test_global_generation_change_while_waiting_retries_without_lock_upgrade(postgres_dsn, monkeypatch):
    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as setup:
            async with setup.cursor() as cur:
                await _seed(cur)
                await _seal_input_vectors(cur)
        observed = asyncio.Event()
        original = inputs._scope_inputs
        lock_modes = []

        async def observed_inputs(cur, org_id, **kwargs):
            result = await original(cur, org_id, **kwargs)
            observed.set()
            return result

        async def recorded_lock(cur, scope, **kwargs):
            lock_modes.append(scope.global_write)
            return await acquire_scope(cur, scope, **kwargs)

        monkeypatch.setattr(inputs, "_scope_inputs", observed_inputs)
        monkeypatch.setattr(inputs, "acquire_scope", recorded_lock)

        async def reader():
            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as connection:
                async with connection.cursor() as cur:
                    with pytest.raises(MutationRejected, match="Project inputs changed"):
                        await inputs.lock_project_publication_inputs(cur, {
                            "job_type": "recalculate_project_rollups", "project_ids": ["A"]}, write=True)

        writer = await AsyncConnection.connect(postgres_dsn, row_factory=dict_row)
        task = None
        try:
            async with writer.cursor() as cur:
                await acquire_scope(cur, DependencyScope(global_write=True))
            task = asyncio.create_task(reader())
            await asyncio.wait_for(observed.wait(), 3)
        finally:
            await writer.commit()
            await writer.close()
            if task is not None:
                await asyncio.wait_for(task, 5)
        assert lock_modes == [False]
    _run_async(scenario())


def test_independent_financial_version_schema_preserves_history_and_ownership(postgres_dsn):
    from psycopg.errors import ForeignKeyViolation, InsufficientPrivilege

    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            for project, revision, amount in (("A", 1, 100), ("B", 1, 200), ("A", 2, 120)):
                values = {"dynamic_cost": amount}
                await conn.execute("insert into business_project_financial_versions "
                    "(org_id,project_id,financial_revision,values,content_hash) values('local',%s,%s,%s,%s)",
                    (project, revision, Jsonb(values), canonical_content_hash(values)))
            await conn.execute("insert into business_project_financial_heads values('local','A',2),('local','B',1)")
            await conn.execute("insert into business_project_financial_publications(org_id,output_revision,project_id,financial_revision) values "
                "('local',1,'A',1),('local',1,'B',1),('local',2,'A',2),('local',2,'B',1)")
            history = await (await conn.execute("select publication.output_revision,publication.project_id,version.values "
                "from business_project_financial_publications publication join business_project_financial_versions version "
                "using(org_id,project_id,financial_revision) order by output_revision,project_id")).fetchall()
            assert [(row["output_revision"], row["project_id"], row["values"]["dynamic_cost"]) for row in history] == [
                (1, "A", 100), (1, "B", 200), (2, "A", 120), (2, "B", 200)]
            assert (await (await conn.execute("select count(*) as n from business_project_financial_versions "
                                             "where project_id='B'")).fetchone())["n"] == 1
            await conn.execute("insert into business_project_rollup_outputs "
                "(output_revision,job_id,job_type,row_count,storage_schema) values "
                "(1,'v1','recalculate_project_rollups',2,'project_versions.v1'),"
                "(2,'v2','recalculate_project_rollups',2,'project_versions.v1')")
            await conn.execute("insert into business_project_rollup_snapshot_rows "
                "(output_revision,org_id,project_id,values) values(42,'local','A','{\"dynamic_cost\":90}'::jsonb)")
            current = await (await conn.execute("select project_id,values from business_project_financial_current_read "
                                              "order by project_id")).fetchall()
            assert [(row["project_id"], row["values"]["dynamic_cost"]) for row in current] == [("A", 120), ("B", 200)]
            class BaselineCursor:
                def __init__(self, cursor):
                    self.cursor, self.calls, self.rows = cursor, 0, []
                async def execute(self, *args):
                    self.calls += 1
                    return await self.cursor.execute(*args)
                async def fetchall(self):
                    self.rows = await self.cursor.fetchall()
                    return self.rows
            async with conn.cursor() as cur:
                probe = BaselineCursor(cur)
                revision, baseline = await inputs._financial_baseline(probe, "local", ("A",))
                assert probe.calls == 1 and revision == 2 and baseline["A"]["values"]["dynamic_cost"] == 120
                snapshot = inputs.ProjectPublicationInputSnapshot(DependencyScope(project_ids=("A",)),
                    (), ("A",), revision, baseline, True, {})
                observed, retained = await inputs._financial_baseline(probe, "local", ("A",), snapshot=snapshot)
                assert probe.calls == 2 and observed == revision and retained is baseline
                assert len(probe.rows) == 1 and probe.rows[0]["project_id"] is None
                assert probe.rows[0]["values"] is None, "unchanged baseline must not transfer financial bodies"
                stale = replace(snapshot, financial_revision=1, financial_baseline={})
                observed, refreshed = await inputs._financial_baseline(probe, "local", ("A",), snapshot=stale)
                assert probe.calls == 3 and observed == 2 and refreshed == baseline
                observed, empty = await inputs._financial_baseline(probe, "local", ())
                assert probe.calls == 4 and observed == 2 and empty == {}
            historical = await (await conn.execute("select values from business_project_financial_snapshot_read "
                "where output_revision=42 and project_id='A'")).fetchone()
            assert historical["values"]["dynamic_cost"] == 90
            assert (await (await conn.execute("select values from business_project_financial_snapshot_read "
                "where output_revision=1 and project_id='A'")).fetchone())["values"]["dynamic_cost"] == 100
            for query in (
                "update business_project_financial_versions set values='{}'::jsonb",
                "delete from business_project_financial_versions",
                "update business_project_financial_publications set financial_revision=2",
                "update business_project_financial_presentations set values='{}'::jsonb",
                "delete from business_project_financial_presentations",
                "insert into business_project_financial_presentations values('foreign',repeat('a',64),'{}'::jsonb)",
                "insert into business_project_financial_heads values('foreign','A',1)",
            ):
                with pytest.raises(InsufficientPrivilege):
                    async with conn.transaction():
                        await conn.execute(query)
            with pytest.raises(ForeignKeyViolation):
                async with conn.transaction():
                    await conn.execute("update business_project_financial_heads set financial_revision=2 where project_id='B'")
            with pytest.raises(ForeignKeyViolation):
                async with conn.transaction():
                    await conn.execute("insert into business_project_financial_publications "
                        "(org_id,output_revision,project_id,financial_revision,presentation_hash) "
                        "values('local',3,'A',2,repeat('a',64))")
            assert (await (await conn.execute("select financial_revision from business_project_financial_heads "
                                             "where project_id='B'")).fetchone())["financial_revision"] == 1

    _run_async(scenario())

def test_retired_raw_bootstrap_requires_the_system_admission(postgres_dsn):
    from business_api.compute_projection_jobs import _enqueue_projection_bootstrap
    from business_api.project_financial_versions import _admitted_raw_financial_groups

    async def scenario():
        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            async with conn.transaction(force_rollback=True), conn.cursor() as cur:
                project, target = "raw:Previous spelling", "4" * 64
                await _enqueue_projection_bootstrap(cur, repair_sources=[],
                    global_job_types=["recalculate_project_rollups"], project_ids=[project],
                    policy_upgrade=False, target=target, targets=[target], scoped=True,
                    financial_targets={project: target})
                await cur.execute("select job_id from business_compute_jobs where operation_id=%s",
                                  ("projection-bootstrap-" + target,))
                job_id = (await cur.fetchone())["job_id"]
                assert await _admitted_raw_financial_groups(cur, job_id, [project, "raw:Unknown"]) == {project}
                await cur.execute("update business_mutations set user_id='user' where operation_id=%s",
                                  ("projection-bootstrap-" + target,))
                assert not await _admitted_raw_financial_groups(cur, job_id, [project])

    _run_async(scenario())
