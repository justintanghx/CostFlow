"""Shared terminal-job coverage must stay cheap without weakening publication guards."""

import psycopg
import pytest
from psycopg.rows import dict_row

from business_api.project_analysis_outputs import SCHEMA_VERSION
from business_api.project_runtime_outputs import (
    _published_rows,
    publication_terminal_coverage,
    read_project_generations,
    read_project_runtime,
)
from business_api.read_models import ReadModelUnavailable
from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("view,requested,published,expected", [
    ("cost_summary", (), ("owner",), ("owner", "new")),
    ("cost_summary", (), (), ("alias", "owner", "new")),
    ("cost_summary", ("alias",), ("owner",), ("alias",)),
    ("flow", (), ("owner",), ("alias", "owner", "new")),
])
def test_summary_guard_excludes_only_reviewed_published_aliases(monkeypatch, view, requested, published, expected):
    from business_api import deferred_project_publication, project_runtime_outputs
    from business_api.postgres_read_models import PostgresReadModelProvider

    provider = object.__new__(PostgresReadModelProvider)
    provider._org_id = "local"
    provider.active_project_ids = lambda: ("alias", "owner", "new")
    provider.hidden_financial_projects = lambda selected: set()
    provider._fetchall = lambda sql, params: [{"project_id": "alias", "resolved_project_id": "owner"}]
    provider._project_rollup_snapshot = lambda: {"rows": [{"project_id": p} for p in published]}
    provider._read_consistently = lambda read: read()
    monkeypatch.setattr(deferred_project_publication, "deferred_publication_enabled", lambda: False)
    monkeypatch.setattr(project_runtime_outputs, "read_project_generations",
                        lambda fetch, *, org_id, project_ids: tuple(project_ids))
    assert provider.require_runtime_project_inputs({
        "view_key": view, "scope_key": "__org__", "project_ids": requested,
    }) == expected


def test_publication_coverage_distinguishes_cost_rebuild_from_foreign_directory_copy():
    jobs = [
        ("global", frozenset(), False),
        ("own-cost", frozenset({"A"}), False),
        ("other-cost", frozenset({"B"}), False),
        ("own-directory", frozenset({"A"}), True),
        ("other-directory", frozenset({"B"}), True),
    ]
    assert publication_terminal_coverage(jobs, "A") == ["global", "own-cost", "own-directory", "other-directory"]
    assert publication_terminal_coverage(jobs, "A", ["prior"]) == ["other-directory", "prior"]
    assert publication_terminal_coverage(jobs, "B", []) == ["own-directory"]


def test_generation_guard_ignores_database_collation_but_preserves_membership(monkeypatch):
    from business_api import project_runtime_outputs

    rows = [dict(project_id=p, terminal_blocked=False, pending=False,
                 schema_version=SCHEMA_VERSION, payload={"projection_revision": "1"},
                 content_hash="a" * 64) for p in ("a-id", "B001")]
    monkeypatch.setattr(project_runtime_outputs, "_published_rows", lambda *a, **k: rows)
    result = read_project_generations(None, org_id="local", project_ids=("B001", "a-id"))
    assert tuple(row[0] for row in result) == ("B001", "a-id")
    rows[0]["terminal_blocked"] = True
    with pytest.raises(ReadModelUnavailable, match="failed or cancelled"):
        read_project_generations(None, org_id="local", project_ids=("B001", "a-id"))


def test_org_guard_shares_terminal_coverage_and_preserves_pending_scope(postgres_dsn):
    with psycopg.connect(postgres_dsn, autocommit=True, row_factory=dict_row) as conn:
        conn.execute("set statement_timeout='5s'")
        conn.execute("""insert into cloud_project_master(org_id,project_id,project_name)
          select 'local','project-'||lpad(i::text,3,'0'),'Project '||i
          from generate_series(1,438) i""")
        conn.execute("""insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,
          entity_key,operation,entity_type,base_revision,revision)
          values('global','op','diag','user','project_master:1','upsert','project_master',0,1),
                ('local','op','diag','user','cost_code_override:1','upsert','cost_code_override',0,1)""")
        conn.execute("""insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,
          job_type,status,project_ids) select 'old-'||i,'global','op','diag',
          'recalculate_project_rollups','dead','["project-001"]' from generate_series(1,2219) i""")
        conn.execute("""insert into business_project_terminal_coverage(org_id,content_hash,job_ids)
          select 'local',repeat('a',64),jsonb_agg(job_id order by job_id) from business_compute_jobs""")
        conn.execute("""insert into business_project_analysis_heads(org_id,project_id,revision,schema_version,manifest)
          select org_id,project_id,1,%s,jsonb_build_object('facts',jsonb_build_object('content_hash',repeat('b',64)))
          from cloud_project_master""", (SCHEMA_VERSION,))
        conn.execute("""insert into business_project_runtime_snapshots(org_id,project_id,revision,view_key,
          contract_version,payload,manifest,content_hash,terminal_coverage_hash)
          select org_id,project_id,1,'project_facts',%s,'{}','{"projection_revision":"1"}',
          repeat('b',64),repeat('a',64) from cloud_project_master""", (PRESENTATION_CONTRACT_VERSION,))
        selected = tuple(f"project-{i:03}" for i in range(1, 439))
        observed = []

        def fetch(sql, params):
            observed.append((sql, params))
            return conn.execute(sql, params).fetchall()

        # Same production-sized shared coverage that previously ran once per project.
        assert len(read_project_generations(fetch, org_id="local", project_ids=selected)) == 438
        query, params = observed[-1]
        plan = conn.execute("explain (analyze, format json, timing off) " + query, params).fetchone()["QUERY PLAN"][0]["Plan"]

        def nodes(node):
            yield node
            for child in node.get("Plans", []):
                yield from nodes(child)

        scans = [node for node in nodes(plan) if node.get("Relation Name") == "business_compute_jobs"]
        assert scans and sum(node["Actual Loops"] for node in scans) == 1

        def pending():
            return {row["project_id"] for row in _published_rows(
                fetch, org_id="local", project_ids=selected[:2]) if row["pending"] or row["terminal_blocked"]}

        assert pending() == set()
        for status in ("queued", "leased", "running", "failed", "dead", "cancelled"):
            with conn.transaction(force_rollback=True):
                conn.execute("""insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,
                  job_type,status,project_ids) values('new','local','op','diag',
                  'recalculate_project_rollups',%s,'["project-002"]')""", (status,))
                assert pending() == {"project-002"}
                with pytest.raises(ReadModelUnavailable) as unavailable:
                    read_project_generations(fetch, org_id="local", project_ids=selected[:2])
                expected_code = "runtime_snapshot_pending" if status in {"queued", "leased", "running", "failed"} else ""
                assert getattr(unavailable.value, "code", "") == expected_code
                conn.execute("update business_compute_jobs set audit_id='global' where job_id='new'")
                assert pending() == set(selected[:2])
        with conn.transaction(force_rollback=True):
            # Publication coverage never acknowledges a job that is active again.
            conn.execute("update business_compute_jobs set status='running' where job_id='old-1'")
            assert pending() == set(selected[:2])
        with conn.transaction(force_rollback=True):
            # Preserve verified rollback rows whose coverage is still stored inline.
            conn.execute("""update business_project_runtime_snapshots set terminal_coverage_hash=null,
              included_terminal_jobs=(select job_ids from business_project_terminal_coverage)
              where project_id='project-001'""")
            assert pending() == set()
            conn.execute("""update business_project_runtime_snapshots
              set included_terminal_jobs=included_terminal_jobs-'old-1'
              where project_id='project-001'""")
            assert pending() == {"project-001"}
        with conn.transaction(force_rollback=True):
            conn.execute("update business_project_runtime_snapshots set manifest='{}' where project_id='project-001'")
            # Corruption stays a visible failure even alongside an active rebuild.
            conn.execute("update business_compute_jobs set status='running' where job_id='old-1'")
            for read in (
                lambda: read_project_generations(fetch, org_id="local", project_ids=selected[:2]),
                lambda: read_project_runtime(fetch, org_id="local", project_id=selected[0], view_key="project_facts"),
            ):
                with pytest.raises(ReadModelUnavailable, match="malformed") as invalid:
                    read()
                assert not getattr(invalid.value, "code", "")
        for missing in (False, True):
            with conn.transaction(force_rollback=True):
                # Bootstrap is normal waiting only when durable work covers the gap.
                conn.execute("delete from business_compute_jobs")
                if missing:
                    conn.execute("delete from business_project_analysis_heads where project_id='project-001'")
                else:
                    conn.execute("update business_project_analysis_heads set schema_version=0 where project_id='project-001'")
                readers = (
                    lambda: read_project_generations(fetch, org_id="local", project_ids=selected[:2]),
                    lambda: read_project_runtime(fetch, org_id="local", project_id=selected[0], view_key="project_facts"),
                )
                for status, code in ((None, ""), ("queued", "runtime_snapshot_pending"), ("dead", "")):
                    if status == "queued":
                        conn.execute("""insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,
                          job_type,status,project_ids) values('bootstrap','local','op','diag',
                          'recalculate_project_rollups','queued','["project-001"]')""")
                    elif status:
                        conn.execute("update business_compute_jobs set status=%s where job_id='bootstrap'", (status,))
                    for read in readers:
                        with pytest.raises(ReadModelUnavailable) as unavailable:
                            read()
                        assert getattr(unavailable.value, "code", "") == code
