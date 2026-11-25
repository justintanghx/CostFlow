"""Concrete fixed-pair executor for owned isolated rehearsals, never a CLI.

Connections are supplied by the existing owner. This opens no connection, uses
no DSN, switches no role, creates no ledger and discovers no new migration.
Production admission and recovery-image qualification are deliberately absent.
"""
from __future__ import annotations

import copy
import hashlib

from contract_schema_metadata import metadata_sql, validate_metadata_shape
from phase9_shadow_gate import discover_migrations

from business_api import source_contract_schema as schema
from business_api.contract_maintenance_acl import maintenance_default_grantee

SCHEDULE_FILE = '093_source_schedule_persistence.sql'
SCHEDULE_SHA256 = '2ff4760407dd71f849b53b45ae609fb35e035a3794a103e1b6941082ed5c3113'
SCHEDULE_TABLES = tuple('public.business_api_source_schedule_' + suffix for suffix in ('configs', 'heads', 'slots'))
SCHEDULE_OWNER = """select current_database()='postgres' and current_user='postgres'
    and session_user='postgres' as maintenance,
    (select count(*)=3 and bool_and(pg_get_userbyid(c.relowner)=current_user and c.relkind='r')
       from pg_class c join pg_namespace n on n.oid=c.relnamespace where n.nspname='public'
       and c.relname in ('business_api_source_schedule_configs','business_api_source_schedule_heads',
                         'business_api_source_schedule_slots')) as original_tables,
    has_table_privilege('public.phase9_shadow_migrations','INSERT') and
    has_table_privilege('public.phase9_shadow_migrations','SELECT') as ledger,
    has_language_privilege('plpgsql','USAGE') as language,
    (select count(*)=4 from pg_roles where rolname in
       ('anon','authenticated','service_role','costflow_business')) as grant_targets"""
SCHEDULE_LOCK = 'lock table ' + ','.join(SCHEDULE_TABLES) + ' in access exclusive mode'
SCHEDULE_RECORD = ("insert into public.phase9_shadow_migrations(migration_version,filename,sha256) "
                   f"values ('093','{SCHEDULE_FILE}','{SCHEDULE_SHA256}')")
SCHEDULE_ROWS = " union all ".join(
    f"select '{name}'::regclass::oid::text as relation_oid,count(*) as rows,"
    "encode(sha256(convert_to(coalesce(string_agg((to_jsonb(t)-'progress')::text,E'\\n' "
    f"order by {order}),''),'UTF8')),'hex') as digest from {name} t"
    for name, order in zip(SCHEDULE_TABLES, ('org_id,source_id','org_id,source_id','org_id,source_id,run_id'), strict=True)
)


def fixed_schedule_sql(root):
    """Accept only the frozen 093 source, including on a CRLF workstation."""
    sql = (root / 'business_api' / 'sql' / SCHEDULE_FILE).read_bytes().decode('utf-8').replace('\r\n', '\n')
    if hashlib.sha256(sql.encode()).hexdigest() != SCHEDULE_SHA256:
        raise ValueError('Scheduled source migration checksum changed')
    return sql


def schedule_ledger_applied(rows, root):
    """Require the original complete 092 chain, optionally plus exact 093."""
    prefix = [row for row in rows if row['migration_version'] not in {'091','092','093'}]
    baseline = bind_existing_baseline(prefix, root)
    schema.validate_ledger([row for row in rows if row['migration_version'] != '093'], baseline, applied=True)
    extension = [row for row in rows if row['migration_version'] == '093']
    if extension and extension != [dict(migration_version='093', filename=SCHEDULE_FILE, sha256=SCHEDULE_SHA256)]:
        raise ValueError('Unexpected scheduled source migration ledger identity')
    return bool(extension)


def run_fixed_schedule_migration(maintenance, runtime, root, guard):
    """Use the release owner's original connections. Reconcile a retry without rerunning DDL."""
    from phase9_shadow_gate import MIGRATION_LOCK_KEY

    from business_api import source_schedule_schema

    migration = fixed_schedule_sql(root)
    guard()
    with maintenance.transaction():
        maintenance.execute("set local lock_timeout='2s'")
        maintenance.execute("set local statement_timeout='30s'")
        maintenance.execute(f'select pg_advisory_xact_lock({MIGRATION_LOCK_KEY}) as migration_lock')
        owner = maintenance.execute(SCHEDULE_OWNER).fetchone()
        if not owner or not all(value is True for value in owner.values()):
            raise ValueError('093 requires the existing postgres owner, three original tables and ledger access')
        guarded = schedule_ledger_applied(maintenance.execute(LEDGER).fetchall(), root)
        if not guarded:
            maintenance.execute(SCHEDULE_LOCK)
            original = maintenance.execute(SCHEDULE_ROWS).fetchall()
            guard()
            maintenance.execute(migration)
            observed = maintenance.execute(SCHEDULE_ROWS).fetchall()
            if sorted(original, key=lambda row: row['relation_oid']) != sorted(observed, key=lambda row: row['relation_oid']):
                raise ValueError('Existing scheduler relation identity or row content changed')
            maintenance.execute(SCHEDULE_RECORD)
            if not schedule_ledger_applied(maintenance.execute(LEDGER).fetchall(), root):
                raise ValueError('093 ledger readback failed')
        guard()
    # The old runtime may continue with the additive schema after commit. Use
    # its separate restricted identity for row-security and effective grants.
    with runtime.transaction():
        runtime.execute('set transaction read only')
        source_schedule_schema.validate_schema_readback(runtime.execute(source_schedule_schema.schema_readback_sql()).fetchone())
    guard()
    return 'already_applied_verified' if guarded else 'applied_verified'

LEDGER = ('select migration_version,filename,sha256 from public.phase9_shadow_migrations '
          'order by migration_version')
BASELINE_ABSENT = """select to_regclass('public.business_source_contract_rebuilds') is null
    and not exists(select 1 from pg_attribute where
        (attrelid=to_regclass('public.business_flow_projection_leaf_rows') and attname='contract_allocation'
         or attrelid=to_regclass('public.business_contract_attribution_rows') and attname='allocations_json')
        and not attisdropped) as absent"""

# These are the two ALTER targets and the CREATE/GRANT/ledger dependencies
# of the checksum-pinned 091/092 pair. Run before taking down the incumbent.
FIXED_DDL_PRIVILEGES = """select (select count(*)=2 and bool_and(pg_has_role(relowner,'USAGE'))
       from pg_class where oid in ('public.business_flow_projection_leaf_rows'::regclass,
                                   'public.business_contract_attribution_rows'::regclass)
       and relkind in ('r','p')) as alter_targets,
    has_schema_privilege('public','USAGE') and has_schema_privilege('public','CREATE') as create_objects,
    has_language_privilege('plpgsql','USAGE') as create_function,
    to_regprocedure('public.protect_source_contract_recovery()') is null as trigger_function_available,
    has_table_privilege('public.phase9_shadow_migrations','INSERT')
        and has_table_privilege('public.phase9_shadow_migrations','SELECT') as record_versions,
    (select count(*)=4 from pg_roles where rolname in
        ('anon','authenticated','service_role','costflow_business')) as grant_targets"""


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
    maintenance_grantee = maintenance_default_grantee(metadata)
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
            if str(acl['grantee']) not in {creator, *reclaimed} and str(acl['grantee']) != maintenance_grantee and not (
                str(acl['grantee']) == runtime and acl['privilege'] in {'SELECT', 'INSERT', 'UPDATE'}
                and acl['grantable'] is False
            ):
                raise ValueError('Creator defaults exceed the fixed journal ACL contract')


class FixedContractDatabase:
    def __init__(self, maintenance, runtime, *, root, scope, reviewed_metadata, owner, release_io,
                 admission=None):
        if scope != 'isolated-rehearsal':
            from contract_production_admission import ContractProductionAdmission
            if scope != 'production' or type(admission) is not ContractProductionAdmission:
                raise ValueError('Fixed executor is not admitted on production')
            admission.guard(release_io, owner)
        elif admission is not None:
            raise ValueError('Production admission cannot be used for an isolated target')
        self.admission = admission
        if maintenance is runtime:
            raise ValueError('Actual independent runtime connection required')
        # Compare in memory only. Never print host, connection strings or errors.
        if admission is None:
            for key in ('host', 'port', 'dbname'):
                if getattr(maintenance.info, key) != getattr(runtime.info, key):
                    raise ValueError('Maintenance and runtime database targets differ')
        self.maintenance, self.runtime, self.root, self.owner = maintenance, runtime, root, owner
        self.release_io = release_io
        self.target = release_io.contract_database_target(owner)
        for index, connection in enumerate((maintenance, runtime)):
            expected = (admission.session_endpoint(maintenance=index == 0) if admission is not None
                        else dict(host=self.target['host'], port=self.target['port'], dbname=self.target['database']))
            if any(getattr(connection.info, key) != expected[key] for key in ('host', 'port', 'dbname')):
                raise ValueError('Connection is not bound to the reviewed isolated database')
        self.expected_metadata = copy.deepcopy(validate_metadata_shape(reviewed_metadata))
        self.baseline = bind_existing_baseline([
            dict(migration_version=r['version'], filename=r['filename'], sha256=r['sha256'])
            for r in self.expected_metadata['ledger']], root)
        self.attempted = False

    def _execute(self, connection, sql, params=None):
        if self.admission is not None:
            self.admission.sql_budget(connection)
            if sql.startswith(('set local statement_timeout=', 'set local lock_timeout=')):
                # Production budget was just capped to the shared deadline;
                # the legacy isolated constants cannot reset that allowance.
                return None
        return connection.execute(sql) if params is None else connection.execute(sql, params)

    def _verify_connection_target(self, connection, *, maintenance):
        if self.release_io.contract_database_target(self.owner) != self.target:
            raise ValueError('Isolated database target changed')
        row = self._execute(connection, "select current_database() as database,host(inet_server_addr()) as host,"
                                 "inet_server_port() as port").fetchone()
        expected_server = (self.admission.server_endpoint(maintenance=maintenance)
                           if self.admission is not None else self.target)
        if any(row[key] != expected_server[key] for key in ('database', 'host', 'port')):
            raise ValueError('Actual connection server is not the isolated target')
        if maintenance:
            system = self._execute(connection, 'select system_identifier::text from pg_control_system()').fetchone()
            if system['system_identifier'] != self.target['system_identifier']:
                raise ValueError('Actual database system identifier differs')
        else:
            role = self._execute(connection, "select current_user as role,rolsuper,rolbypassrls from pg_roles "
                                      "where rolname=current_user").fetchone()
            if role != {'role': 'costflow_business', 'rolsuper': False, 'rolbypassrls': False}:
                raise ValueError('Actual runtime identity is not restricted')
        if self.admission is not None:
            self.admission.verify_session(self, connection, maintenance=maintenance)

    def _guard(self, connection=None):
        self.owner.assert_owned()
        if self.admission is not None:
            self.admission.guard(self.release_io, self.owner)
        if connection is not None and connection.info.transaction_status != 0:
            raise ValueError('An idle connection is required; nested transactions are forbidden')

    def read_ledger(self):
        if self.admission is not None and getattr(self.maintenance, 'unknown', False):
            from contract_production_sessions import open_reconciliation_session
            self.maintenance = open_reconciliation_session(self)
        self._guard(self.maintenance)
        with self.maintenance.transaction():
            self._execute(self.maintenance, 'set transaction read only')
            self._verify_connection_target(self.maintenance, maintenance=True)
            return self._execute(self.maintenance, LEDGER).fetchall()

    def read_baseline_schema_absent(self):
        self._guard(self.maintenance)
        with self.maintenance.transaction():
            self._execute(self.maintenance, 'set transaction read only')
            self._verify_connection_target(self.maintenance, maintenance=True)
            return self._execute(self.maintenance, BASELINE_ABSENT).fetchone()['absent'] is True

    def preflight_fixed_ddl(self):
        self._guard(self.maintenance)
        with self.maintenance.transaction():
            self._execute(self.maintenance, 'set transaction read only')
            self._verify_connection_target(self.maintenance, maintenance=True)
            checks = self._execute(self.maintenance, FIXED_DDL_PRIVILEGES).fetchone()
            for name, allowed in checks.items():
                if allowed is not True:
                    raise ValueError(f'Fixed migration prerequisite failed: {name}')
            metadata = self._execute(self.maintenance, metadata_sql()).fetchone()['json_build_object']
            validate_metadata_shape(metadata)
            safe_creator_defaults(metadata, self._execute(self.maintenance, RECLAIMED_ROLE_SQL).fetchall())
            if metadata != self.expected_metadata:
                raise ValueError('Pre-drain maintenance metadata differs from qualification')
            schema.validate_ledger(self._execute(self.maintenance, LEDGER).fetchall(), self.baseline, applied=False)
            if self._execute(self.maintenance, BASELINE_ABSENT).fetchone()['absent'] is not True:
                raise ValueError('Pre-drain schema differs from original baseline')

    def apply_fixed_091_092(self, contracts):
        self._guard(self.maintenance)
        if self.attempted:
            raise ValueError('Fixed migration invocation cannot be retried')
        if contracts != schema.migration_contracts(self.root):
            raise ValueError('Only the pinned SQL pair may execute')
        self.attempted = True
        self._guard(self.runtime)
        with self.runtime.transaction():
            self._execute(self.runtime, 'set transaction read only')
            self._execute(self.runtime, "set local statement_timeout='10s'")
            self._verify_connection_target(self.runtime, maintenance=False)
        # The metadata and SQL use the SAME transaction and effective creator.
        # The outer deployment owner stays held throughout; no second file lock.
        with self.maintenance.transaction():
            self._execute(self.maintenance, "set local lock_timeout='2s'")
            self._execute(self.maintenance, "set local statement_timeout='30s'")
            self._verify_connection_target(self.maintenance, maintenance=True)
            actual = self._execute(self.maintenance, metadata_sql()).fetchone()['json_build_object']
            validate_metadata_shape(actual)
            # The frozen metadata role closure need not include nonmember ACL
            # grantees. Resolve only the three fixed revoke targets in this same
            # maintenance transaction; never infer OIDs from old receipts.
            reclaimed = self._execute(self.maintenance, RECLAIMED_ROLE_SQL).fetchall()
            safe_creator_defaults(actual, reclaimed)
            if actual != self.expected_metadata:
                raise ValueError('Reviewed session/creator/default ACL metadata changed')
            schema.validate_ledger(self._execute(self.maintenance, LEDGER).fetchall(), self.baseline, applied=False)
            if self._execute(self.maintenance, BASELINE_ABSENT).fetchone()['absent'] is not True:
                raise ValueError('Contract schema already exists outside baseline')
            if self.admission is not None:
                self.admission.latest_fence(self)
            for item in contracts:
                self._guard()
                self._execute(self.maintenance, item['sql'])
                self._execute(self.maintenance, 'insert into public.phase9_shadow_migrations '
                    '(migration_version,filename,sha256) values (%s,%s,%s)',
                    (item['version'], item['filename'], item['ledger_sha256']))
            schema.validate_ledger(self._execute(self.maintenance, LEDGER).fetchall(), self.baseline, applied=True)
            # Prove final catalog protections before committing. Maintenance
            # identity is explicitly expected to fail the two runtime checks;
            # this must not be presented as proof of actual runtime RLS.
            checks = self._execute(self.maintenance, schema.schema_readback_sql()).fetchone()
            runtime_only = {'restricted_role', 'journal_runtime_rls_active'}
            if set(checks) != set(schema.schema_checks()) or any(
                value is not (False if name in runtime_only else True) for name, value in checks.items()
            ):
                raise ValueError('New journal catalog protections differ before commit')
            body = self._execute(self.maintenance, "select prosrc from pg_proc where oid="
                "to_regprocedure('public.protect_source_contract_recovery()')").fetchone()['prosrc']
            expected_body = contracts[1]['sql'].split('language plpgsql as $$', 1)[1].split('$$;', 1)[0]
            if body.replace('\r\n', '\n') != expected_body:
                raise ValueError('New journal trigger protection differs before commit')
            self._guard()
            if self.admission is not None:
                self.admission.sql_budget(self.maintenance)

    def read_runtime_schema(self):
        self._guard(self.runtime)
        with self.runtime.transaction():
            self._execute(self.runtime, 'set transaction read only')
            self._verify_connection_target(self.runtime, maintenance=False)
            checks = self._execute(self.runtime, schema.schema_readback_sql()).fetchone()
            body = self._execute(self.runtime, "select prosrc from pg_proc where oid="
                "to_regprocedure('public.protect_source_contract_recovery()')").fetchone()
            return {'checks': checks, 'body': (body or {}).get('prosrc', '')}
