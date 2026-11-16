"""Contract-only pre-stage ordering and unchanged image-only stream boundary."""
import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_release_io import bare_io, make_archive
from tests.test_single_lock_release import FakeBackend


@pytest.mark.parametrize('failed', [False, True])
def test_contract_preflight_precedes_all_staging_and_loads(failed):
    backend = FakeBackend()
    backend.plan['operation'] = 'contract-091092'
    wire = backend.release_io
    wire.preflight_contract_transition = lambda owner: wire.event('protocol-preflight', owner)
    wire.install_contract_phase = lambda owner: wire.event('sessions', owner)
    wire.close_contract_sessions = lambda owner: wire.event('close', owner)
    if failed:
        backend.fail = 'protocol-preflight'
        with pytest.raises(RuntimeError):
            backend.execute()
        assert backend.calls == ['acquire', 'before_stage', 'protocol-preflight', 'close', 'release']
    else:
        backend.execute()
        assert backend.calls.index('protocol-preflight') < backend.calls.index('stage')
        assert backend.calls.index('stage') < backend.calls.index('load-recovery') < backend.calls.index('sessions')


def test_contract_staging_keeps_exact_export_suffix(tmp_path):
    obj, owner = bare_io(tmp_path)
    obj.plan['operation'] = 'contract-091092'
    obj.contract_input_phase = 'archives'
    chunks = []
    for role in ('recovery', 'candidate'):
        path = tmp_path / (role + '.source')
        obj.descriptors[role] = make_archive(path, role.encode())
        obj.cfg['artifacts'][role] = {}
        chunks.append(path.read_bytes())
    suffix = b'EXACT-EXPORT-FRAME'
    obj.input_stream = io.BytesIO(b''.join(chunks) + suffix)
    obj.stage_and_verify(owner)
    assert obj.contract_input_phase == 'export'
    assert obj.input_stream.read(len(suffix)) == suffix
    obj.finish_contract_input(owner)
    assert obj.contract_input_phase == 'complete'
    with pytest.raises(RuntimeError, match='phase'):
        obj.finish_contract_input(owner)


def test_contract_missing_preflight_writes_nothing(tmp_path):
    obj, owner = bare_io(tmp_path)
    obj.plan['operation'] = 'contract-091092'
    with pytest.raises(RuntimeError, match='preflight'):
        obj.stage_and_verify(owner)
    assert not Path(obj.cfg['stage_directory']).exists()


def test_contract_rejects_trailing_export_bytes(tmp_path):
    obj, owner = bare_io(tmp_path)
    obj.plan['operation'] = 'contract-091092'
    obj.contract_input_phase = 'export'
    obj.input_stream = io.BytesIO(b'extra')
    with pytest.raises(RuntimeError, match='Extra bytes'):
        obj.finish_contract_input(owner)
    assert obj.contract_input_phase == 'export'


def test_failed_actual_preflight_never_opens_archive_phase(tmp_path, monkeypatch):
    import contract_transition_callback as callback
    import contract_transition_identity as identity
    obj, owner = bare_io(tmp_path)
    obj.plan['operation'] = 'contract-091092'
    obj.input_stream = io.BytesIO(b'not-used')
    obj.contract_admission = SimpleNamespace(bind=lambda actual, lock: None)
    monkeypatch.setattr(identity, 'read_contract_identity_frame', lambda pipe: object())
    def reject(*args):
        raise ValueError('incomplete bridge')
    monkeypatch.setattr(callback, 'preflight_before_changes', reject)
    with pytest.raises(ValueError, match='incomplete'):
        obj.preflight_contract_transition(owner)
    assert obj.contract_input_phase == 'preflight'
    assert not Path(obj.cfg['stage_directory']).exists()
    with pytest.raises(RuntimeError, match='replayed'):
        obj.preflight_contract_transition(owner)
