"""Actual apply/restore SQL in SQLite transactions; PostgreSQL locking is not emulated."""

import asyncio
import hashlib
import json
import sqlite3
from contextlib import contextmanager

import pytest

from business_api.dependency_scopes import DependencyScope, ScopeGuard
from business_api.repository import MutationRejected
from business_api.split_edit_inputs import (
    _read_source_code_repair_rows,
    apply_source_code_display_repair,
    commit_source_code_display_repair,
    restore_source_code_display_repair,
)

if __package__:
    from .test_single_pair_plan import history
else:
    from test_single_pair_plan import history


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()


class Cursor:
    def __init__(self, db):
        self.db = db
        self.result = None
        self.writes = 0
        self.fail_write = 0

    async def execute(self, sql, args=()):
        if sql.startswith("select pg_advisory_xact_lock"):
            sql = "select 1"
            args = ()
        sql = sql.replace(" for share", "").replace(" for update of selected", "")
        sql = sql.replace("extract(epoch from now())", "1000").replace("%s", "?")
        args = tuple(
            json.dumps(v.obj) if type(v).__name__ == "Jsonb" else v for v in args
        )
        self.result = self.db.execute(sql, args)
        if sql.startswith("update split_rows"):
            self.writes += 1
            if self.writes == self.fail_write:
                raise RuntimeError("injected after row write")

    def row(self, value):
        if value is None:
            return None
        result = dict(value)
        if "has_manual_contract_override" in result:
            result["has_manual_contract_override"] = bool(
                result["has_manual_contract_override"]
            )
        for field in ("payload", "authoritative_result"):
            if result.get(field):
                result[field] = json.loads(result[field])
        return result

    async def fetchone(self):
        return self.row(self.result.fetchone())

    async def fetchall(self):
        return [self.row(row) for row in self.result.fetchall()]


@contextmanager
def transaction(db):
    db.execute("begin")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


@pytest.fixture
def environment(monkeypatch):
    import business_api.dependency_scopes as scopes
    import business_api.file_imports as imports
    import business_api.split_structure as structure

    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")
    before, previous, replacement = history()
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    columns = [k for k in before[0] if k != "has_manual_contract_override"]
    # All product fields are retained; SQLite differs only in parameter/clock syntax.
    types = {
        k: "INTEGER"
        if isinstance(before[0][k], (int, bool))
        else "REAL"
        if isinstance(before[0][k], float)
        else "TEXT"
        for k in columns
    }
    db.execute(
        "create table split_rows(" + ",".join(k + " " + types[k] for k in columns) + ")"
    )
    for row in before:
        values = [
            json.dumps(row[k]) if isinstance(row[k], (dict, list, tuple)) else row[k]
            for k in columns
        ]
        db.execute(
            "insert into split_rows values(" + ",".join("?" for _ in columns) + ")",
            values,
        )
    db.execute(
        "create table source_transactions(org_id,source_key,record_key,amount,revision,is_deleted)"
    )
    db.execute(
        "insert into source_transactions values('local','speed_lark','fixture','100',5,0)"
    )
    db.execute(
        "create table cloud_cost_code_dict(org_id,code,description,desc_zh,scope_en,scope_zh,level,sort_index,is_deleted)"
    )
    db.execute(
        "insert into cloud_cost_code_dict values('local','01-00-0000','General Conditions','','','',3,0,0)"
    )
    db.execute(
        "create table cloud_project_master(org_id,project_id,project_number,project_name,is_deleted)"
    )
    db.execute("insert into cloud_project_master values('local','P','1','Manual',0)")
    db.execute("create table cell_state(org_id,record_id,is_deleted)")
    db.execute("create table cloud_contract_row_overrides(org_id,row_id,is_deleted)")
    db.execute("create table publication_events(kind)")
    db.execute("create table queued_jobs(job_id)")
    db.execute("""create table business_mutations(audit_id,operation_id,diagnostics_id,user_id,
        entity_key,idempotency_key,operation,entity_type,entity_id,base_revision,revision,
        payload,impact,authoritative_result)""")
    controls = {"fail": "", "validations": 0}

    async def validate(cur, guard):
        controls["validations"] += 1
        if controls["fail"] == "final_scope" and controls["validations"] % 2 == 0:
            raise MutationRejected(409, "scope_changed", "scope drift")

    async def publish(cur, rows, root_id):
        cur.db.execute("insert into publication_events values('children')")
        if controls["fail"] == "publish":
            raise RuntimeError("injected publication")

    async def advance(cur, record_id, org_id):
        cur.db.execute("insert into publication_events values('structure')")
        if controls["fail"] == "advance":
            raise RuntimeError("injected structure")

    monkeypatch.setattr(scopes, "validate_projection_scope", validate)
    monkeypatch.setattr(structure, "publish_split_child_revisions", publish)
    monkeypatch.setattr(structure, "advance_split_structure", advance)
    cur = Cursor(db)

    async def frames():
        before = await _read_source_code_repair_rows(cur, org_id="local", record_id=1)
        source = dict(db.execute("select * from source_transactions").fetchone())
        codes = [
            dict(r)
            for r in db.execute(
                "select code,description,desc_zh,scope_en,scope_zh,level,sort_index from cloud_cost_code_dict order by code"
            )
        ]
        return before, digest(source), digest(codes)

    before, sh, dh = asyncio.run(frames())
    scope = DependencyScope(
        project_ids=("P",),
        source_records=(("speed_lark", "fixture"),),
        candidate_write=True,
        write_project_ids=("P",),
        comparison_project_ids=(),
    )
    guard = ScopeGuard(scope, (), 0, db)

    async def acquire(cur, requested):
        assert requested == scope
        return guard

    async def queue(cur, impact, **kwargs):
        cur.db.execute("insert into queued_jobs values('scoped-publication')")
        if controls["fail"] == "enqueue":
            raise RuntimeError("injected enqueue")
        return []

    monkeypatch.setattr(scopes, "acquire_scope", acquire)
    monkeypatch.setattr(imports, "_queue_jobs", queue)
    ph = digest(
        [
            dict(r)
            for r in db.execute(
                "select project_id,project_number,project_name from cloud_project_master order by project_id"
            )
        ]
    )
    kwargs = dict(
        guard=guard,
        before=before,
        previous=previous,
        replacement=replacement,
        source_hash=sh,
        dictionary_hash=dh,
        project_dictionary_hash=ph,
    )
    yield db, cur, kwargs, controls
    db.close()


def read_rows(db):
    return [
        dict(r)
        for r in db.execute("select * from split_rows order by sort_order,row_id")
    ]


def test_sql_apply_exact_restore_and_stale_apply(environment):
    db, cur, kw, controls = environment
    baseline = read_rows(db)
    with transaction(db):
        receipt = asyncio.run(apply_source_code_display_repair(cur, **kw))
    assert sum(not r["is_deleted"] for r in read_rows(db)) == 1
    assert read_rows(db)[0]["level"] == 0
    with pytest.raises(MutationRejected), transaction(db):
        asyncio.run(apply_source_code_display_repair(cur, **kw))
    with transaction(db):
        restored = asyncio.run(
            restore_source_code_display_repair(
                cur,
                guard=kw["guard"],
                before=kw["before"],
                after=receipt["after"],
                source_hash=kw["source_hash"],
                dictionary_hash=kw["dictionary_hash"],
                project_dictionary_hash=kw["project_dictionary_hash"],
            )
        )
    assert len(restored) == 3
    for old, new in zip(baseline, read_rows(db), strict=True):
        assert {
            k: v for k, v in old.items() if k not in {"revision", "updated_at"}
        } == {k: v for k, v in new.items() if k not in {"revision", "updated_at"}}
        assert new["revision"] == old["revision"] + 2


@pytest.mark.parametrize("stage", [1, 2, 3, "publish", "advance", "final_scope"])
def test_partial_apply_failure_rolls_back_rows_and_publication(environment, stage):
    db, cur, kw, controls = environment
    baseline = read_rows(db)
    if isinstance(stage, int):
        cur.fail_write = stage
    else:
        controls["fail"] = stage
    with pytest.raises((RuntimeError, MutationRejected)), transaction(db):
        asyncio.run(apply_source_code_display_repair(cur, **kw))
    assert read_rows(db) == baseline
    assert db.execute("select count(*) from publication_events").fetchone()[0] == 0


@pytest.mark.parametrize(
    "drift",
    [
        "source",
        "dictionary",
        "project_dictionary",
        "revision",
        "manual_note",
        "contract",
        "cell",
        "mode",
    ],
)
def test_current_inputs_drift_block_without_writes(environment, drift, monkeypatch):
    db, cur, kw, _ = environment
    if drift == "source":
        db.execute("update source_transactions set revision=revision+1")
    elif drift == "dictionary":
        db.execute("update cloud_cost_code_dict set description='changed'")
    elif drift == "project_dictionary":
        db.execute("update cloud_project_master set project_name='changed'")
    elif drift == "revision":
        db.execute("update split_rows set revision=revision+1 where row_id='1-L3-0'")
    elif drift == "manual_note":
        db.execute(
            """update split_rows set leaf_overrides_json='{"__amount_origin_v1":"auto","remark":"later"}' where row_id='1-L3-0'"""
        )
    elif drift == "contract":
        db.execute("insert into cloud_contract_row_overrides values('local','1-L1',0)")
    elif drift == "cell":
        db.execute("insert into cell_state values('local',1,0)")
    else:
        monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "0")
    baseline = read_rows(db)
    with pytest.raises(MutationRejected), transaction(db):
        asyncio.run(apply_source_code_display_repair(cur, **kw))
    assert read_rows(db) == baseline and cur.writes == 0


def test_later_project_edit_survives_rejected_restore(environment):
    db, cur, kw, _ = environment
    with transaction(db):
        receipt = asyncio.run(apply_source_code_display_repair(cur, **kw))
    db.execute(
        "update split_rows set recognized_project_name='Later',revision=revision+1 where row_id='1-L1'"
    )
    baseline = read_rows(db)
    with pytest.raises(MutationRejected), transaction(db):
        asyncio.run(
            restore_source_code_display_repair(
                cur,
                guard=kw["guard"],
                before=kw["before"],
                after=receipt["after"],
                source_hash=kw["source_hash"],
                dictionary_hash=kw["dictionary_hash"],
                project_dictionary_hash=kw["project_dictionary_hash"],
            )
        )
    assert read_rows(db) == baseline


@pytest.mark.parametrize("stage", [1, 2, 3, "publish", "advance"])
def test_partial_restore_failure_rolls_back_to_exact_after(environment, stage):
    db, cur, kw, controls = environment
    with transaction(db):
        receipt = asyncio.run(apply_source_code_display_repair(cur, **kw))
    baseline = read_rows(db)
    event_count = db.execute("select count(*) from publication_events").fetchone()[0]
    cur.writes = 0
    if isinstance(stage, int):
        cur.fail_write = stage
    else:
        controls["fail"] = stage
    with pytest.raises(RuntimeError), transaction(db):
        asyncio.run(
            restore_source_code_display_repair(
                cur,
                guard=kw["guard"],
                before=kw["before"],
                after=receipt["after"],
                source_hash=kw["source_hash"],
                dictionary_hash=kw["dictionary_hash"],
                project_dictionary_hash=kw["project_dictionary_hash"],
            )
        )
    assert read_rows(db) == baseline
    assert (
        db.execute("select count(*) from publication_events").fetchone()[0]
        == event_count
    )


def test_audited_commit_is_idempotent_and_binds_single_pair_helper(environment):
    db, cur, kw, _ = environment
    commit_kw = {k: v for k, v in kw.items() if k != "guard"}
    commit_kw["scope"] = kw["guard"].scope
    with transaction(db):
        receipt = asyncio.run(commit_source_code_display_repair(cur, **commit_kw))
    rows = read_rows(db)
    events = db.execute("select count(*) from publication_events").fetchone()[0]
    with transaction(db):
        assert (
            asyncio.run(commit_source_code_display_repair(cur, **commit_kw)) == receipt
        )
    assert read_rows(db) == rows
    assert db.execute("select count(*) from publication_events").fetchone()[0] == events
    assert db.execute("select count(*) from business_mutations").fetchone()[0] == 1
    assert db.execute("select count(*) from queued_jobs").fetchone()[0] == 1
    manifest = json.loads(
        db.execute("select payload from business_mutations").fetchone()[0]
    )
    assert manifest["single_pair_helper_hash"]
    assert manifest["previous_automatic"] and manifest["replacement_automatic"]
    assert manifest["project_dictionary_hash"] == kw["project_dictionary_hash"]


@pytest.mark.parametrize("stage", ["enqueue", "after_commit_helper"])
def test_audit_enqueue_or_outer_commit_failure_rolls_back_everything(
    environment, stage
):
    db, cur, kw, controls = environment
    baseline = read_rows(db)
    commit_kw = {k: v for k, v in kw.items() if k != "guard"}
    commit_kw["scope"] = kw["guard"].scope
    if stage == "enqueue":
        controls["fail"] = stage
    with pytest.raises(RuntimeError), transaction(db):
        asyncio.run(commit_source_code_display_repair(cur, **commit_kw))
        raise RuntimeError("injected outer transaction failure")
    assert read_rows(db) == baseline
    for table in ("business_mutations", "queued_jobs", "publication_events"):
        assert db.execute("select count(*) from " + table).fetchone()[0] == 0
