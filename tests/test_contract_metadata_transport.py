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


def test_packet_binding_covers_reviewed_postgres_closure():
    import hashlib

    from scripts.contract_metadata_transport import PACKET_SHA256
    from scripts.contract_schema_metadata import readonly_packet

    packet = readonly_packet()
    assert "(current_user,session_user,'costflow_business','postgres')" in packet
    assert packet.startswith('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n')
    assert packet.endswith('ROLLBACK;\n')
    assert hashlib.sha256(packet.encode()).hexdigest() == PACKET_SHA256


def test_packet_source_drift_rejected_before_transport(monkeypatch):
    import pytest

    from scripts import contract_metadata_transport as transport
    from scripts.contract_schema_metadata import readonly_packet

    original = readonly_packet()
    variants = (
        original.replace(",'postgres')", ")", 1),
        original.replace('READ ONLY', 'READ WRITE', 1),
        original.replace('ROLLBACK;', 'COMMIT;', 1),
        original + '-- unreviewed change\n',
    )
    for altered in variants:
        assert altered != original
        monkeypatch.setattr(transport, 'readonly_packet', lambda value=altered: value)
        with pytest.raises(ValueError, match='Frozen read-only packet changed'):
            transport.remote_script()
