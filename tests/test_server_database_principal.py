"""Real restricted-login checks for the internal contract registration actor.

Only this test's random schema is changed. No database roles are created or
altered, and PostgreSQL identity/ACL queries are never mocked.
"""

from __future__ import annotations

import os
import re
from copy import deepcopy

import pytest
from psycopg import AsyncConnection, Connection, conninfo, sql
from psycopg.rows import dict_row

from business_api.models import UserContext
from business_api.reviewed_contract_import import parse_reviewed_contract_manifest
from business_api.server_database_principal import (
    authenticate_server_database_principal,
    verify_server_database_principal,
)
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_reviewed_contract_import import registration_manifest
from tests.test_reviewed_contract_import_postgres import reviewed_dsn as _reviewed_dsn

postgres_dsn = _postgres_dsn
reviewed_dsn = _reviewed_dsn
pytestmark = [pytest.mark.gate_c, pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)]


def _rows():
    manifest = registration_manifest()
    linked = manifest["rows"][0]
    linked.update(project_id="principal-project", project_name="123 Test Street", project_revision=2)
    linked["source_record"]["fields"]["PROJECT"] = "123 Test Street"
    unassigned = deepcopy(linked)
    unassigned.update(project_id="", project_name="Lot 2 and Lot 3", project_revision=None)
    unassigned["source_identity"][-1] = "recPrincipalUnassigned"
    unassigned["source_record"]["record_id"] = "recPrincipalUnassigned"
    unassigned["source_record"]["fields"]["PROJECT"] = "Lot 2 and Lot 3"
    manifest["rows"].append(unassigned)
    return parse_reviewed_contract_manifest(manifest)


def _admin_dsn(dsn):
    options = conninfo.conninfo_to_dict(dsn)["options"]
    assert re.fullmatch(r"-c search_path=costflow_lane_a_[0-9a-f]+", options)
    return conninfo.make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"], options=options)


@pytest.fixture
def principal_dsn(reviewed_dsn):
    # The compact fixture creates these legacy cloud tables without their
    # original RLS flags. Migration 032 already installs the real restricted-role
    # policies; enable them only in this fixture's disposable random schema.
    with Connection.connect(_admin_dsn(reviewed_dsn)) as admin:
        schema = admin.execute("select current_schema()").fetchone()[0]
        assert re.fullmatch(r"costflow_lane_a_[0-9a-f]+", schema)
        for table in ("cloud_contract_ledger", "cloud_contract_ledger_lines", "cloud_contract_row_overrides"):
            qualified = sql.Identifier(schema, table)
            assert admin.execute("select count(*) from pg_policy where polrelid=to_regclass(%s)",
                                 (f"{schema}.{table}",)).fetchone()[0] > 0
            admin.execute(sql.SQL("alter table {} enable row level security").format(qualified))
    return reviewed_dsn


def test_real_database_principal_keeps_scope_and_rejects_changed_manifest_or_web_user(principal_dsn):
    async def check():
        rows = _rows()
        async with await AsyncConnection.connect(principal_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                principal = await authenticate_server_database_principal(cur, rows)
                await cur.execute("select current_user as role, session_user as session_role, "
                                  "pg_backend_pid() as pid, txid_current() as txid")
                actual = await cur.fetchone()
                assert actual["role"] == actual["session_role"] == principal.role == "costflow_business"
                assert principal.user_id == "postgres-role:costflow_business"
                assert principal.org_id == "local"
                assert principal.project_ids == ("principal-project",)
                assert principal.backend_pid == actual["pid"]
                assert principal.transaction_id == actual["txid"]
                assert principal.audit_identity["actor_kind"] == "postgres_role"
                await verify_server_database_principal(cur, principal, rows)

                changed = deepcopy(rows)
                changed[0]["contract_name"] += " changed after authentication"
                with pytest.raises(ValueError, match="server_database_principal_manifest_changed"):
                    await verify_server_database_principal(cur, principal, changed)
                web_user = UserContext(user_id=principal.user_id, role="super_admin", org_id="local")
                with pytest.raises(ValueError, match="server_database_principal_internal_identity_required"):
                    await verify_server_database_principal(cur, web_user, rows)

    _run_async(check())


@pytest.mark.parametrize("boundary", ["transaction", "connection", "database_role"])
def test_database_principal_cannot_cross_transaction_connection_or_login(principal_dsn, boundary):
    async def check():
        rows = _rows()
        async with await AsyncConnection.connect(principal_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                principal = await authenticate_server_database_principal(cur, rows)
                if boundary == "transaction":
                    await conn.commit()
                    with pytest.raises(ValueError, match="server_database_principal_transaction_identity_changed"):
                        await verify_server_database_principal(cur, principal, rows)
                else:
                    other_dsn = _admin_dsn(principal_dsn) if boundary == "database_role" else principal_dsn
                    async with await AsyncConnection.connect(other_dsn, row_factory=dict_row) as other:
                        async with other.cursor() as other_cur:
                            if boundary == "database_role":
                                await other_cur.execute("select current_user as role")
                                assert (await other_cur.fetchone())["role"] != "costflow_business"
                                with pytest.raises(ValueError, match="server_database_principal_restricted_login_required"):
                                    await authenticate_server_database_principal(other_cur, rows)
                            with pytest.raises(ValueError, match="server_database_principal_connection_changed"):
                                await verify_server_database_principal(other_cur, principal, rows)

    _run_async(check())


def test_database_principal_rechecks_revoked_insert_grant_in_isolated_schema(principal_dsn):
    async def check():
        rows = _rows()
        async with await AsyncConnection.connect(principal_dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                principal = await authenticate_server_database_principal(cur, rows)
                await cur.execute("select current_schema() as schema")
                schema = (await cur.fetchone())["schema"]
                assert re.fullmatch(r"costflow_lane_a_[0-9a-f]+", schema)
                # The existing fixture owns and drops this random schema. This
                # withdrawal cannot change another test's table or login role.
                with Connection.connect(_admin_dsn(principal_dsn)) as admin:
                    admin.execute("set lock_timeout='2s'")
                    admin.execute("set statement_timeout='5s'")
                    admin.execute(sql.SQL("revoke insert on {}.business_api_entity_bindings from costflow_business")
                                  .format(sql.Identifier(schema)))
                for operation in (
                    lambda: verify_server_database_principal(cur, principal, rows),
                    lambda: authenticate_server_database_principal(cur, rows),
                ):
                    with pytest.raises(ValueError, match=(
                        "server_database_principal_grant_missing:business_api_entity_bindings:INSERT"
                    )):
                        await operation()

    _run_async(check())
