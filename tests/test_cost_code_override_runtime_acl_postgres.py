"""The restricted API role must reach the real history-read and write path."""

import asyncio
import os
from pathlib import Path

import pytest
from psycopg import AsyncConnection
from psycopg.errors import InsufficientPrivilege
from psycopg.rows import dict_row

from tests.test_business_api_cloud_authority_real_postgres import _scoped_admin_dsn
from tests.test_business_api_postgres_roundtrip import _assert_postgres_blank_pending_cost_zero_lock
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


def test_cost_code_override_role_can_lock_and_write_only_local_rows(postgres_dsn):
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario():
        conn = await AsyncConnection.connect(_scoped_admin_dsn(postgres_dsn), row_factory=dict_row)
        try:
            async with conn.cursor() as cur:
                await cur.execute("select current_schema() as schema")
                schema = (await cur.fetchone())["schema"]
                assert schema != "public"
                await cur.execute(
                    f'revoke insert, update, delete on "{schema}".cloud_cost_code_overrides '
                    'from costflow_business'
                )
                # Reproduce the 2.4.7 production ACL: even an empty
                # SELECT FOR UPDATE fails before a cost-code write starts.
                await cur.execute("savepoint before_rejected_lock")
                await cur.execute("set local role costflow_business")
                with pytest.raises(InsufficientPrivilege):
                    await cur.execute(
                        """select * from cloud_cost_code_overrides
                           where org_id='local' and project_id='acl-test'
                           for update"""
                    )
                await cur.execute("rollback to savepoint before_rejected_lock")
                migration = Path(
                    "business_api/sql/089_cost_code_override_runtime_write.sql"
                ).read_text(encoding="utf-8")
                await cur.execute(migration.replace("public.", f'"{schema}".'))
                await cur.execute(
                    """select
                      has_table_privilege('costflow_business','cloud_cost_code_overrides','SELECT') as can_read,
                      has_table_privilege('costflow_business','cloud_cost_code_overrides','INSERT') as can_insert,
                      has_table_privilege('costflow_business','cloud_cost_code_overrides','UPDATE') as can_update,
                      has_table_privilege('costflow_business','cloud_cost_code_overrides','DELETE') as can_delete"""
                )
                assert dict(await cur.fetchone()) == {
                    "can_read": True,
                    "can_insert": True,
                    "can_update": True,
                    "can_delete": False,
                }
                await cur.execute(
                    """select policyname,cmd,roles,qual,with_check from pg_policies
                       where schemaname=current_schema()
                         and tablename='cloud_cost_code_overrides'
                         and policyname like 'costflow_business_cost_code_override_%'
                       order by policyname"""
                )
                policies = [dict(row) for row in await cur.fetchall()]
                assert [(row["cmd"], row["roles"]) for row in policies] == [
                    ("INSERT", ["costflow_business"]),
                    ("UPDATE", ["costflow_business"]),
                ]
                assert all("org_id = 'local'" in row["with_check"] for row in policies)
                assert "org_id = 'local'" in policies[1]["qual"]

                # This is the exact first operation in read_effects(lock=True).
                # A SELECT-only grant still fails on an empty FOR UPDATE read.
                await cur.execute("set local role costflow_business")
                await cur.execute(
                    """select * from cloud_cost_code_overrides
                       where org_id='local' and project_id='acl-test'
                         and cost_code='01-00-0000' and field_key='unincurred'
                       for update"""
                )
                assert await cur.fetchone() is None
                await cur.execute(
                    """insert into cloud_cost_code_overrides
                       (org_id,project_id,cost_code,field_key,override_value)
                       values('local','acl-test','01-00-0000','unincurred','600')"""
                )
                await cur.execute(
                    """update cloud_cost_code_overrides set override_value='0'
                       where org_id='local' and project_id='acl-test'
                         and cost_code='01-00-0000' and field_key='unincurred'"""
                )
                assert cur.rowcount == 1
                await cur.execute("savepoint before_cross_org")
                with pytest.raises(InsufficientPrivilege):
                    await cur.execute(
                        """insert into cloud_cost_code_overrides
                           (org_id,project_id,cost_code,field_key,override_value)
                           values('other','acl-test','01-00-0000','unincurred','600')"""
                    )
                await cur.execute("rollback to savepoint before_cross_org")
                await cur.execute("reset role")
        finally:
            await conn.close()

        # Exercise the actual typed mutation repository using the restricted
        # role: 600 -> blank must persist an active zero, not revert on read.
        await _assert_postgres_blank_pending_cost_zero_lock(postgres_dsn, "unincurred")

    asyncio.run(scenario())
