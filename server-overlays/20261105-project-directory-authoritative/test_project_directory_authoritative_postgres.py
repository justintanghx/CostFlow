"""Original publisher/writer against the retained disposable PostgreSQL fixture."""
import asyncio
import inspect
import json
import os
import subprocess
import textwrap
import uuid
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from psycopg import conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from test_project_directory_authoritative_acceptance import (
    ApiProjectDirectoryPublication, BASE, WORKSPACE, digest, member,
)
from tests.test_business_api_postgres_roundtrip import postgres_dsn as original_fixture
from tests.test_source_generation_lease_postgres import _refresh_test_admin


@pytest.fixture
def directory_dsn():
    original = original_fixture.__wrapped__(SimpleNamespace(param="086_production_occ"))
    dsn = next(original)
    try:
        sql_root = WORKSPACE / "source-first/project-directory-candidate/business_api/sql"
        with _refresh_test_admin(dsn) as c:
            schema = c.execute("select current_schema()").fetchone()[0]
            c.execute("create table business_api_schedules(org_id text primary key)")
            for name in ("092_api_atomic_batches.sql", "100_api_source_set_ownership.sql",
                         "103_api_business_source_origins.sql", "107_legacy_project_owners.sql"):
                c.execute((sql_root / name).read_text(encoding="utf-8").replace("public.", f'"{schema}".'))
            for name in ("020_secure_file_import_runs.sql", "023_import_lifecycle.sql",
                         "024_import_lifecycle_payload.sql"):
                c.execute((BASE / "business_api/sql" / name).read_text(encoding="utf-8").replace("public.", f'"{schema}".'))
            c.execute(f'grant select,insert,update on "{schema}".file_import_runs to costflow_business')
            c.execute("alter table cloud_project_master add column if not exists source text default ''")
            c.execute("alter table cloud_project_master add column if not exists created_at timestamptz")
        yield dsn
    finally:
        original.close()


def run(coro):
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        return runner.run(coro)


@pytest.mark.parametrize("fail_after_write", [False, True])
def test_original_native_publisher_preserves_manual_uid_and_rolls_back(directory_dsn, fail_after_write):
    from business_api.file_imports import ParsedImportFile

    old = member("old", "Old Source Avenue")
    new = member("new", "2 Euclid Ave, Atherton, CA 94027")
    for row in (old, new):
        row["values"]["project_number"] = ""
    manual = {"manual_owner": "old-uid", "manual_amount": "120.50", "manual_cost_code": "01-00-0010"}
    with psycopg.connect(directory_dsn) as c:
        c.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name,raw_json,"
                  "revision,is_deleted,source) values('local','old-uid','B001','Human Project Name',%s,7,0,'manual')",
                  (Jsonb(manual),))
        c.execute("insert into business_api_entity_bindings(org_id,entity_type,provider_key,provider_identity,"
                  "entity_id,source_values,effective_values,manual_values,aliases,api_created) "
                  "values('local','project_master',%s,%s,'old-uid',%s,%s,%s,%s,false)",
                  (digest(old["identity"]), Jsonb(old["identity"]), Jsonb(old["values"]),
                   Jsonb({"project_name": "Human Project Name", "project_number": "B001"}),
                   Jsonb({"project_name": "Human Project Name"}),
                   Jsonb(["Old Source Avenue", "Human Project Name"])))
    parsed = ParsedImportFile(import_type="project_master", entity_type="project_master",
        source_kind="project_directory_json", source_key="project_master", source_detail="synthetic",
        source_columns=[], matched_columns={"source_version": "a" * 64},
        rows=[dict(r["values"], _source_identity=r["identity"], _parent_source_id=r["parent_source_id"])
              for r in (old, new)])

    async def scenario():
        c = await psycopg.AsyncConnection.connect(directory_dsn, row_factory=dict_row)
        try:
            async def read_state():
                async with c.cursor() as q:
                    await q.execute("select project_id,project_name,project_number,raw_json,revision,source "
                                    "from cloud_project_master order by project_id")
                    masters = await q.fetchall()
                    await q.execute("select provider_key,provider_identity,entity_id,source_values,effective_values,"
                                    "manual_values,aliases,revision from business_api_entity_bindings order by provider_key")
                    return masters, await q.fetchall()
            before = await read_state()
            await c.commit()
            publisher = ApiProjectDirectoryPublication(None)
            if fail_after_write:
                rolled_back = False
                try:
                    async with c.transaction():
                        async with c.cursor() as q:
                            await publisher.apply_native(q, user=SimpleNamespace(org_id="local"),
                                parsed=parsed, changed_rows=[], run_id=str(uuid.uuid4()))
                            raise RuntimeError("injected_after_original_writes")
                except RuntimeError as error:
                    assert str(error) == "injected_after_original_writes"
                    rolled_back = True
                assert rolled_back
                assert await read_state() == before
            else:
                async with c.transaction():
                    async with c.cursor() as q:
                        count, result = await publisher.apply_native(q, user=SimpleNamespace(org_id="local"),
                            parsed=parsed, changed_rows=[], run_id=str(uuid.uuid4()))
                        assert count == 2 and result["pending_count"] == 0
                        assert result["source_owner_count"] == 0
                masters, bindings = await read_state()
                assert len(masters) == len(before[0]) + 1
                assert len(bindings) == len(before[1]) + 1
                untouched = {r["project_id"]: r for r in before[0] if r["project_id"] != "old-uid"}
                assert {r["project_id"]: r for r in masters if r["project_id"] in untouched} == untouched
                retained = next(r for r in masters if r["project_id"] == "old-uid")
                assert retained["project_name"] == "Human Project Name"
                assert retained["project_number"] == "B001" and retained["source"] == "manual"
                assert all(retained["raw_json"][k] == v for k, v in manual.items())
                new_key = digest(new["identity"])
                proposed = str(uuid.uuid5(uuid.NAMESPACE_URL, f"costflow:local:project_master:{new_key}"))
                assert next(r for r in bindings if r["provider_key"] == new_key)["entity_id"] == proposed
                assert next(r for r in masters if r["project_id"] == proposed)["project_name"] == new["values"]["project_name"]
                assert next(r for r in bindings if r["provider_key"] == digest(old["identity"]))["entity_id"] == "old-uid"
                # A cold selection sees the persisted bindings; it does not
                # rediscover a historical name or propose another new member.
                async with c.cursor() as q:
                    await q.execute("select * from cloud_project_master")
                    by_id = {r["project_id"]: r for r in await q.fetchall()}
                    accepted, plan, pending = await ApiProjectDirectoryPublication(None)._directory_selection(
                        q, user=SimpleNamespace(org_id="local"), payload={"source_version": "a" * 64},
                        rows=[old, new], masters=by_id, head=None)
                    assert len(accepted) == 2 and not pending and not plan["entries"]
        finally:
            await c.rollback()
            await c.close()
    image = os.environ.get("PROJECT_DIRECTORY_TEST_IMAGE")
    if not image:
        run(scenario())
        return
    # Reuse the same approved shadow instance through its observed local Docker
    # address. No production configuration, user session or credentials enter
    # this container. The candidate image contains the complete current runtime.
    with psycopg.connect(directory_dsn) as c:
        address, port, database = c.execute(
            "select host(inet_server_addr()),inet_server_port(),current_database()"
        ).fetchone()
    assert database == "costflow_shadow" and address == "172.17.0.3" and port == 5432
    native_dsn = conninfo.make_conninfo(directory_dsn, host=address, hostaddr=address,
                                      port=port, connect_timeout=5)
    assert "password" not in conninfo.conninfo_to_dict(native_dsn)
    data = {"old": old, "new": new, "manual": manual,
            "parsed": {k: getattr(parsed, k) for k in (
                "import_type", "entity_type", "source_kind", "source_key", "source_detail",
                "source_columns", "matched_columns", "rows")},
            "fail_after_write": fail_after_write}
    prefix = """
import asyncio,hashlib,json,os,uuid
from pathlib import Path
from types import SimpleNamespace
import psycopg
from psycopg.rows import dict_row
from business_api.api_project_directory_publication import ApiProjectDirectoryPublication
from business_api.file_imports import ParsedImportFile
from business_api.api_source_staging import digest
import business_api.api_project_directory_publication as target
assert hashlib.sha256(Path(target.__file__).read_bytes()).hexdigest() == 'b3d29e5a7d444145e7678ba01f008dee31638ad1dcc433562e6fa8c8c8b178b8'
data=json.loads(os.environ['COSTFLOW_DIRECTORY_SYNTHETIC_INPUT'])
directory_dsn=os.environ['COSTFLOW_DIRECTORY_TEST_DSN']
old,new,manual,fail_after_write=(data[k] for k in ['old','new','manual','fail_after_write'])
parsed=ParsedImportFile(**data['parsed'])
"""
    script = textwrap.dedent(prefix) + textwrap.dedent(inspect.getsource(scenario))
    script += "\nasyncio.run(scenario())\nprint('NATIVE_DIRECTORY_ACCEPTANCE_OK', flush=True)\n"
    environment = dict(os.environ, COSTFLOW_DIRECTORY_TEST_DSN=native_dsn,
                       COSTFLOW_DIRECTORY_SYNTHETIC_INPUT=json.dumps(data))
    result = subprocess.run(["docker", "run", "--rm", "-i", "--read-only", "--network", "bridge",
        "-e", "COSTFLOW_DIRECTORY_TEST_DSN", "-e", "COSTFLOW_DIRECTORY_SYNTHETIC_INPUT",
        "--entrypoint", "python", image, "-B", "-"], input=script, text=True,
        capture_output=True, env=environment)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "NATIVE_DIRECTORY_ACCEPTANCE_OK" in result.stdout
