"""Synthetic only: fixed SQL and existing collector connection bindings."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from backup_collector import BackupCollector, CollectionError
from contract_schema_metadata import metadata_sql, readonly_packet


def facts():
    return dict(session=dict(current_user='maintenance', session_user='maintenance',
                             database='fixture', server_version='15.8', row_security='on'),
                roles=[], memberships=[], creator_defaults=[], journal=None, ledger=[],
                runtime_rls_proven=False, migration_authorized=False)


def test_fixed_readonly_metadata_uses_same_target_and_no_role_switch():
    class Runner:
        def run(self, argv, **kwargs):
            self.argv, self.sql = argv, kwargs['input'].decode()
            return json.dumps(facts()).encode()
    runner = Runner()
    collector = BackupCollector(dict(container='owned-fixture', user='maintenance', database='fixture'), runner)
    assert collector.read_contract_schema_metadata() == facts()
    assert runner.argv[runner.argv.index('-U') + 1] == 'maintenance'
    assert runner.argv[runner.argv.index('-d') + 1] == 'fixture'
    assert runner.sql.startswith('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;')
    assert runner.sql.endswith('ROLLBACK;')
    assert 'set role' not in runner.sql.lower()
    assert 'rolpassword' not in runner.sql and 'pg_authid' not in runner.sql
    assert 'd.defaclrole=(select oid from pg_roles where rolname=current_user)' in metadata_sql()
    assert 'd.defaclnamespace in (0,' in metadata_sql()


def test_metadata_failure_does_not_leak_runner_details():
    class Runner:
        def run(self, *args, **kwargs):
            raise RuntimeError('private connection detail')
    collector = BackupCollector(dict(container='owned-fixture', user='maintenance', database='fixture'), Runner())
    with pytest.raises(CollectionError, match='^contract_schema_metadata_read_failed$'):
        collector.read_contract_schema_metadata()


def test_standalone_packet_is_bounded_readonly_and_has_no_initialization():
    packet = readonly_packet().lower()
    assert packet.startswith('begin isolation level repeatable read read only;')
    assert packet.endswith('rollback;\n')
    assert "statement_timeout='10s'" in packet
    for forbidden in ('set role', 'create table', 'insert into', 'alter table', 'grant ', 'dsn', 'password'):
        assert forbidden not in packet
