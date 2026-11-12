"""Concrete fixed-pair executor for owned isolated rehearsals, never a CLI.

Connections are supplied by the existing owner. This opens no connection, uses
no DSN, switches no role, creates no ledger and discovers no new migration.
Production admission and recovery-image qualification are deliberately absent.
"""
from __future__ import annotations

import copy

from contract_schema_metadata import metadata_sql, validate_metadata_shape
from phase9_shadow_gate import discover_migrations

from business_api import source_contract_schema as schema

LEDGER = ('select migration_version,filename,sha256 from public.phase9_shadow_migrations '
          'order by migration_version')
BASELINE_ABSENT = """select to_regclass('public.business_source_contract_rebuilds') is null
    and not exists(select 1 from pg_attribute where
        (attrelid=to_regclass('public.business_flow_projection_leaf_rows') and attname='contract_allocation'
         or attrelid=to_regclass('public.business_contract_attribution_rows') and attname='allocations_json')
        and not attisdropped) as absent"""


def bind_existing_baseline(rows, root):
    """Admit only existing catalog checksums, then pin the full observed ledger."""
    catalog = discover_migrations(root)
    if tuple(m.version for m in catalog) != tuple(f'{n:03d}' for n in range(13, 87)) + ('090',):
        raise ValueError('Unexpected baseline catalog')
    observed = {r['migration_version']: r for r in rows}
    if len(observed) != len(rows) or set(observed) != {m.version for m in catalog}:
        raise ValueError('Complete unique baseline ledger required')
    result = []
    for migration in catalog:
        row = observed[migration.version]
        if row['filename'] != migration.filename or not migration.accepts_checksum(row['sha256']):
            raise ValueError('Baseline filename or checksum is not in the existing catalog')
        result.append(dict(version=migration.version, filename=migration.filename, ledger_sha256=row['sha256']))
    return tuple(result)


RECLAIMED_ROLE_SQL = ("select oid::text as oid,rolname as name from pg_roles "
                      "where rolname in ('anon','authenticated','service_role') order by rolname")


def safe_creator_defaults(metadata, reclaimed_roles=()):
    roles = {row['name']: row for row in metadata['roles']}
    creator = str(roles[metadata['session']['current_user']]['oid'])
    runtime = str(roles['costflow_business']['oid'])
    # Revised, checksum-pinned 092 explicitly removes these inherited grants on
    # the new journal before commit. They are not permitted in its final ACL.
    reclaimed = set()
    if reclaimed_roles:
        if (len(reclaimed_roles) != 3
                or {r['name'] for r in reclaimed_roles} != {'anon', 'authenticated', 'service_role'}
                or any(not str(r['oid']).isascii() or not str(r['oid']).isdigit() for r in reclaimed_roles)):
            raise ValueError('Current named grantee identities are incomplete')
        reclaimed = {str(r['oid']) for r in reclaimed_roles}
        if len(reclaimed) != 3:
            raise ValueError('Current named grantee identities are ambiguous')
    if creator == runtime:
        raise ValueError('Runtime role cannot create contract schema')
    for default in metadata['creator_defaults']:
        if default['object_type'] != 'r':
            continue
        entries = default.get('entries')
        if entries is None and default.get('acl') == '{}':
            entries = []  # Exactly observed empty ACL, not missing evidence.
        if str(default['creator']) != creator or not isinstance(entries, list):
            raise ValueError('Creator default ACL facts are incomplete')
        for acl in entries:
            if str(acl['grantee']) not in {creator, *reclaimed} and not (
                str(acl['grantee']) == runtime and acl['privilege'] in {'SELECT', 'INSERT', 'UPDATE'}
                and acl['grantable'] is False
            ):
                raise ValueError('Creator defaults exceed the fixed journal ACL contract')


class FixedContractDatabase:
    def __init__(self, maintenance, runtime, *, root, scope, reviewed_metadata, owner, release_io):
        if scope != 'isolated-rehearsal':
            raise ValueError('Fixed executor is not admitted on production')
        if maintenance is runtime:
            raise ValueError('Actual independent runtime connection required')
        # Compare in memory only. Never print host, connection strings or errors.
        for key in ('host', 'port', 'dbname'):
            if getattr(maintenance.info, key) != getattr(runtime.info, key):
                raise ValueError('Maintenance and runtime database targets differ')
        self.maintenance, self.runtime, self.root, self.owner = maintenance, runtime, root, owner
        self.release_io = release_io
        self.target = release_io.contract_database_target(owner)
        for connection in (maintenance, runtime):
            if (connection.info.host != self.target['host'] or connection.info.port != self.target['port']
                    or connection.info.dbname != self.target['database']):
                raise ValueError('Connection is not bound to the reviewed isolated database')
        self.expected_metadata = copy.deepcopy(validate_metadata_shape(reviewed_metadata))
        self.baseline = bind_existing_baseline([
            dict(migration_version=r['version'], filename=r['filename'], sha256=r['sha256'])
            for r in self.expected_metadata['ledger']], root)
        self.attempted = False

    def _verify_connection_target(self, connection, *, maintenance):
        if self.release_io.contract_database_target(self.owner) != self.target:
            raise ValueError('Isolated database target changed')
        row = connection.execute("select current_database() as database,host(inet_server_addr()) as host,"
                                 "inet_server_port() as port").fetchone()
        if any(row[key] != self.target[key] for key in ('database', 'host', 'port')):
            raise ValueError('Actual connection server is not the isolated target')
        if maintenance:
            system = connection.execute('select system_identifier::text from pg_control_system()').fetchone()
            if system['system_identifier'] != self.target['system_identifier']:
                raise ValueError('Actual database system identifier differs')
        else:
            role = connection.execute("select current_user as role,rolsuper,rolbypassrls from pg_roles "
                                      "where rolname=current_user").fetchone()
            if role != {'role': 'costflow_business', 'rolsuper': False, 'rolbypassrls': False}:
                raise ValueError('Actual runtime identity is not restricted')

    def _guard(self, connection=None):
        self.owner.assert_owned()
        if connection is not None and connection.info.transaction_status != 0:
            raise ValueError('An idle connection is required; nested transactions are forbidden')

    def read_ledger(self):
        self._guard(self.maintenance)
        with self.maintenance.transaction():
            self.maintenance.execute('set transaction read only')
            self._verify_connection_target(self.maintenance, maintenance=True)
            return self.maintenance.execute(LEDGER).fetchall()

    def read_baseline_schema_absent(self):
        self._guard(self.maintenance)
        with self.maintenance.transaction():
            self.maintenance.execute('set transaction read only')
            self._verify_connection_target(self.maintenance, maintenance=True)
            return self.maintenance.execute(BASELINE_ABSENT).fetchone()['absent'] is True

    def apply_fixed_091_092(self, contracts):
        self._guard(self.maintenance)
        if self.attempted:
            raise ValueError('Fixed migration invocation cannot be retried')
        if contracts != schema.migration_contracts(self.root):
            raise ValueError('Only the pinned SQL pair may execute')
        self.attempted = True
        self._guard(self.runtime)
        with self.runtime.transaction():
            self.runtime.execute('set transaction read only')
            self.runtime.execute("set local statement_timeout='10s'")
            self._verify_connection_target(self.runtime, maintenance=False)
        # The metadata and SQL use the SAME transaction and effective creator.
        # The outer deployment owner stays held throughout; no second file lock.
        with self.maintenance.transaction():
            self.maintenance.execute("set local lock_timeout='2s'")
            self.maintenance.execute("set local statement_timeout='30s'")
            self._verify_connection_target(self.maintenance, maintenance=True)
            actual = self.maintenance.execute(metadata_sql()).fetchone()['json_build_object']
            validate_metadata_shape(actual)
            # The frozen metadata role closure need not include nonmember ACL
            # grantees. Resolve only the three fixed revoke targets in this same
            # maintenance transaction; never infer OIDs from old receipts.
            reclaimed = self.maintenance.execute(RECLAIMED_ROLE_SQL).fetchall()
            safe_creator_defaults(actual, reclaimed)
            if actual != self.expected_metadata:
                raise ValueError('Reviewed session/creator/default ACL metadata changed')
            schema.validate_ledger(self.maintenance.execute(LEDGER).fetchall(), self.baseline, applied=False)
            if self.maintenance.execute(BASELINE_ABSENT).fetchone()['absent'] is not True:
                raise ValueError('Contract schema already exists outside baseline')
            for item in contracts:
                self._guard()
                self.maintenance.execute(item['sql'])
                self.maintenance.execute('insert into public.phase9_shadow_migrations '
                    '(migration_version,filename,sha256) values (%s,%s,%s)',
                    (item['version'], item['filename'], item['ledger_sha256']))
            schema.validate_ledger(self.maintenance.execute(LEDGER).fetchall(), self.baseline, applied=True)
            # Prove final catalog protections before committing. Maintenance
            # identity is explicitly expected to fail the two runtime checks;
            # this must not be presented as proof of actual runtime RLS.
            checks = self.maintenance.execute(schema.schema_readback_sql()).fetchone()
            runtime_only = {'restricted_role', 'journal_runtime_rls_active'}
            if set(checks) != set(schema.schema_checks()) or any(
                value is not (False if name in runtime_only else True) for name, value in checks.items()
            ):
                raise ValueError('New journal catalog protections differ before commit')
            body = self.maintenance.execute("select prosrc from pg_proc where oid="
                "to_regprocedure('public.protect_source_contract_recovery()')").fetchone()['prosrc']
            expected_body = contracts[1]['sql'].split('language plpgsql as $$', 1)[1].split('$$;', 1)[0]
            if body.replace('\r\n', '\n') != expected_body:
                raise ValueError('New journal trigger protection differs before commit')
            self._guard()

    def read_runtime_schema(self):
        self._guard(self.runtime)
        with self.runtime.transaction():
            self.runtime.execute('set transaction read only')
            self._verify_connection_target(self.runtime, maintenance=False)
            checks = self.runtime.execute(schema.schema_readback_sql()).fetchone()
            body = self.runtime.execute("select prosrc from pg_proc where oid="
                "to_regprocedure('public.protect_source_contract_recovery()')").fetchone()
            return {'checks': checks, 'body': (body or {}).get('prosrc', '')}
