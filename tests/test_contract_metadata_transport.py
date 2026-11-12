"""Compile/render only: never SSH, Docker or PostgreSQL."""
from scripts.contract_metadata_transport import TRANSPORT, remote_script


def test_transport_preserves_verified_route_and_compiles_without_executing():
    assert TRANSPORT == ('ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15',
                         'costflow-prod', 'sudo -n python3 -I -B -')
    source = remote_script()
    compile(source, '<frozen-readonly-remote>', 'exec')
    assert 'BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY' in source
    assert 'pg_control_system()' in source
    assert 'metadata,identity=map(json.loads,lines)' in source
    assert "expected[0]['container_id']" in source
    assert 'StrictHostKeyChecking' not in source
    assert 'set role' not in source.lower()
    assert 'password' not in source.lower()
