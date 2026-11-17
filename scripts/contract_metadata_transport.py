"""Render only the reviewed production READ ONLY probe; never starts transport.

Use the existing bounded supervisor for TRANSPORT after independent review.
This module has no CLI or connection/credential discovery.
"""
from __future__ import annotations

import hashlib

from scripts.contract_schema_metadata import readonly_packet

TRANSPORT = ('ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15',
             'costflow-prod', 'sudo -n python3 -I -B -')
PACKET_SHA256 = '4090d499ff4c57e2a8ca280e3b5a5e0ec9044b246f1ee1cda4a18b29792fe93c'


def remote_script() -> str:
    packet = readonly_packet()
    if hashlib.sha256(packet.encode()).hexdigest() != PACKET_SHA256:
        raise ValueError('Frozen read-only packet changed')
    # Add system identity within the SAME read-only psql session, before rollback.
    assert packet.endswith('ROLLBACK;\n')
    sql = packet[:-len('ROLLBACK;\n')] + (
        "SELECT json_build_object('database',current_database(),"
        "'system_identifier',system_identifier::text) FROM pg_control_system();\nROLLBACK;\n")
    source = r'''import hashlib,json,subprocess,sys
from pathlib import Path
from datetime import datetime,timezone
ROOT=Path('/home/ubuntu/costflow-2426-inputs-20261111t0202-d17983cd')
SQL=SQL_LITERAL
def run(argv,stdin=None):
    result=subprocess.run(argv,input=stdin,capture_output=True,timeout=20)
    if result.returncode or len(result.stdout)>1048576:
        raise RuntimeError('bounded_readonly_command_failed')
    return result.stdout
def bound(path,digest):
    if any(p.is_symlink() for p in (path,*path.parents)):
        raise RuntimeError('bound_path_changed')
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=digest:
        raise RuntimeError('bound_source_changed')
    return json.loads(raw)
try:
    plan=bound(ROOT/'plan.json','752e6e13be2f472dc4617fa0b4b88f1a2b2639d14234b3a0e7c534b140055ba3')
    target=bound(ROOT/'evidence/target.json','c697b996f11e35fffeb29b2e857f9c320d6d6c9b8458454cf7085c50e4b7cec8')['target']
    cfg=plan['io']['database']
    if (cfg['container'],cfg['user'],cfg['database'])!=('supabase-db','postgres','postgres'):
        raise RuntimeError('maintenance_binding_changed')
    daemon=run(['docker','info','--format','{{.ID}}']).decode().strip()
    if daemon!=plan['io']['daemon_id'] or daemon!='5c47c637-dbe3-4107-adab-d7ec5bcbcf83':
        raise RuntimeError('daemon_changed')
    expected=[c for c in target['containers'] if c['name']=='supabase-db']
    if len(expected)!=1:
        raise RuntimeError('database_target_missing')
    def inspect():
        values=run(['docker','inspect','--format','{{.Id}}|{{.Image}}|{{.State.Running}}','supabase-db']).decode().strip().split('|')
        if values!=[expected[0]['container_id'],expected[0]['image'],'true']:
            raise RuntimeError('database_container_changed')
        return values
    before=inspect()
    raw=run(['docker','exec','-i','-u','postgres','supabase-db','psql','-X','-qAt','-v','ON_ERROR_STOP=1','-U','postgres','-d','postgres'],SQL.encode())
    lines=raw.decode().splitlines()
    if len(lines)!=2:
        raise RuntimeError('unexpected_result_shape')
    metadata,identity=map(json.loads,lines)
    if identity!={k:target['database'][k] for k in ('database','system_identifier')}:
        raise RuntimeError('database_system_identity_changed')
    if metadata['session']['current_user']!='postgres' or metadata['session']['session_user']!='postgres' or metadata['session']['database']!='postgres':
        raise RuntimeError('maintenance_session_changed')
    if metadata['runtime_rls_proven'] is not False or metadata['migration_authorized'] is not False:
        raise RuntimeError('unexpected_metadata_authority')
    if inspect()!=before:
        raise RuntimeError('database_changed_during_readback')
    print(json.dumps({'scope':'production-readonly-metadata-not-migration-approval',
        'captured_at':datetime.now(timezone.utc).isoformat(),'container':before,
        'database_identity':identity,'metadata':metadata,'sql_sha256':hashlib.sha256(SQL.encode()).hexdigest()}))
except Exception as exc:
    print(json.dumps({'outcome':'failed','error_category':type(exc).__name__}))
    sys.exit(1)
'''
    return source.replace('SQL_LITERAL', repr(sql))
