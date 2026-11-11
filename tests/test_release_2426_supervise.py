import io
import sys

import pytest

from scripts.release_2426_supervise import run_process


def test_exact_order_and_eof(tmp_path):
    result = run_process([sys.executable, '-c', 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())'],
                         [(io.BytesIO(b'recovery'), 8), (io.BytesIO(b'candidate'), 9)], tmp_path / 'run', 10)
    assert result['outcome'] == 'completed'
    assert result['transport_status'] == 'success'
    assert result['bytes_written_to_pipe'] == 17
    assert (tmp_path / 'run' / 'stdout').read_bytes() == b'recoverycandidate'


@pytest.mark.parametrize('code,outcome', [(1, 'uncertain'), (255, 'uncertain')])
def test_exit_semantics(tmp_path, code, outcome):
    result = run_process([sys.executable, '-c', f'import sys; sys.stdin.buffer.read(); sys.exit({code})'],
                         [], tmp_path / 'run', 10)
    assert result['outcome'] == outcome
    assert result['transport_status'] == ('failed' if code == 1 else 'unknown')
    assert result['readback_required']


def test_timeout_requires_readback(tmp_path):
    result = run_process([sys.executable, '-c', 'import time; time.sleep(5)'], [], tmp_path / 'run', .1)
    assert result['outcome'] == 'uncertain'
    assert result['readback_required'] is True
    assert result['transport_status'] == 'unknown'


def test_truncated_source_is_uncertain(tmp_path):
    result = run_process([sys.executable, '-c', 'import sys; sys.stdin.buffer.read()'],
                         [(io.BytesIO(b'x'), 2)], tmp_path / 'run', 10)
    assert result['outcome'] == 'uncertain'


def test_output_cannot_overwrite(tmp_path):
    with pytest.raises(FileExistsError):
        run_process([], [], tmp_path, 10)


def test_launch_failure_preserved(tmp_path):
    result = run_process([str(tmp_path / 'no-such-command')], [], tmp_path / 'run', 10)
    assert result['outcome'] == 'not_started'
    assert result['exit_code'] is None
    assert not result['readback_required']


def test_broken_pipe_requires_readback(tmp_path):
    result = run_process([sys.executable, '-c', 'pass'],
                         [(io.BytesIO(b'x' * 2000000), 2000000)], tmp_path / 'run', 10)
    assert result['outcome'] == 'uncertain'
    assert result['readback_required']


@pytest.fixture
def real_inputs(tmp_path):
    import hashlib
    import json
    import os
    from datetime import datetime, timedelta, timezone
    from pathlib import Path

    from scripts import release_2426_supervise as supervisor
    root = os.environ.get('COSTFLOW_SUPERVISOR_TEST_INPUT_ROOT')
    if not root:
        pytest.skip('Set the actual inactive preparation root to run schema tests')
    plan = json.loads((Path(root) / 'plan.pending.json').read_bytes())
    review = json.loads((Path(root) / 'review.pending.json').read_bytes())
    # Test-only copies. No original evidence is changed, no subprocess is launched.
    plan['transaction_deadline'] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()  # noqa: UP017 - Python 3.10 compatibility
    review.update(kind='independently-reviewed-real-rehearsal', result='passed',
                  application_candidate=supervisor.SOURCE[0], target_local_input_root='/test-only-never-executed')
    def save():
        pp = tmp_path / 'test-plan.json'
        rp = tmp_path / 'test-review.json'
        pp.write_text(json.dumps(plan))
        ph = hashlib.sha256(pp.read_bytes()).hexdigest()
        review['plan_sha256'] = ph
        rp.write_text(json.dumps(review))
        return pp, ph, rp, hashlib.sha256(rp.read_bytes()).hexdigest()
    return plan, review, save


def test_actual_plan_archive_shape_rejects_wrong_bytes(real_inputs, tmp_path):
    from scripts.release_2426_supervise import supervise
    plan, review, save = real_inputs
    assert 'bytes' in plan['io']['artifacts']['recovery']
    assert 'archive_bytes' not in plan['io']['artifacts']['recovery']
    archive = tmp_path / 'wrong.tar'
    archive.write_bytes(b'not an archive')
    with pytest.raises(ValueError, match='Archive identity'):
        supervise(*save(), archive, archive, tmp_path / 'never-created', 5400)
    assert not (tmp_path / 'never-created').exists()


@pytest.mark.parametrize('field', ['source', 'candidate_image', 'recovery_image'])
def test_fixed_plan_identity_rejected(real_inputs, tmp_path, field):
    from scripts.release_2426_supervise import supervise
    plan, review, save = real_inputs
    plan[field] = 'wrong'
    with pytest.raises(ValueError, match='Unreviewed'):
        supervise(*save(), tmp_path / 'missing', tmp_path / 'missing', tmp_path / 'run', 5400)


def test_module_identity_rejected(real_inputs, tmp_path):
    from scripts.release_2426_supervise import supervise
    plan, review, save = real_inputs
    review['operational_modules']['release_io.py'] = '0' * 64
    with pytest.raises(ValueError, match='Unreviewed'):
        supervise(*save(), tmp_path / 'missing', tmp_path / 'missing', tmp_path / 'run', 5400)


def test_local_deadline_not_compared_to_server(real_inputs, tmp_path):
    from datetime import datetime, timedelta, timezone

    from scripts.release_2426_supervise import supervise
    plan, review, save = real_inputs
    plan['transaction_deadline'] = (datetime.now(timezone.utc) + timedelta(seconds=100)).isoformat()  # noqa: UP017 - Python 3.10 compatibility
    with pytest.raises(ValueError, match='Archive must be a regular file'):
        supervise(*save(), tmp_path / 'missing', tmp_path / 'missing', tmp_path / 'run', 5400)


def test_running_event_is_historical_local_only(tmp_path):
    import json
    result = run_process([sys.executable, '-c', 'pass'], [], tmp_path / 'run', 10)
    started = json.loads((tmp_path / 'run' / 'started.json').read_bytes())
    assert started['transport_status'] == 'running'
    assert started['remote_status'] == 'unknown'
    assert started['local_pid'] > 0
    assert started['readback_required']
    assert result['transport_status'] == 'success'


def test_complete_supervise_local_fixture(real_inputs, tmp_path, monkeypatch):
    import hashlib
    import json
    from pathlib import Path

    from scripts import release_2426_supervise as module
    plan, review, save = real_inputs
    paths = []
    blobs = [b'recovery-fixture', b'candidate-fixture']
    sizes = {}
    for role, raw in zip(('recovery', 'candidate'), blobs, strict=True):
        path = tmp_path / (role + '.tar')
        path.write_bytes(raw)
        paths.append(path)
        sizes[role] = len(raw)
        plan['io']['artifacts'][role]['bytes'] = len(raw)
        plan['artifact_sha256'][role] = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(module, 'SIZES', sizes)
    captured = []
    original = module.run_process
    def local_only(argv, handles, output, timeout):
        captured.append(argv)
        return original([sys.executable, '-c',
            'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())'], handles, output, timeout)
    monkeypatch.setattr(module, 'run_process', local_only)
    inputs = save()
    result = module.supervise(*inputs, *paths, tmp_path / 'run', 30)
    assert len(captured) == 1
    assert captured[0][:7] == ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', 'costflow-prod']
    assert result['argv'][0:2] == ['python3', '-B']
    assert result['argv'][-1] == '--apply'
    assert (tmp_path / 'run' / 'stdout').read_bytes() == b''.join(blobs)
    assert result['outcome'] == 'completed'
    assert result['transport_status'] == 'success'
    assert result['plan_sha256'] == inputs[1]
    assert result['supervisor_sha256'] == hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
    assert json.loads((tmp_path / 'run' / 'execution.json').read_bytes()) == result


def test_interrupt_preserves_unknown_without_relaunch(tmp_path, monkeypatch):
    from scripts import release_2426_supervise as module
    original = module.subprocess.Popen
    calls = []
    def popen(*args, **kwargs):
        calls.append(args)
        process = original(*args, **kwargs)
        actual_wait = process.wait
        interrupted = [False]
        def wait(*a, **kw):
            if not interrupted[0]:
                interrupted[0] = True
                raise KeyboardInterrupt
            return actual_wait(*a, **kw)
        process.wait = wait
        return process
    monkeypatch.setattr(module.subprocess, 'Popen', popen)
    result = module.run_process([sys.executable, '-c', 'import time; time.sleep(5)'], [], tmp_path / 'run', 10)
    assert len(calls) == 1
    assert result['transport_status'] == 'unknown'
    assert result['readback_required']
    assert 'KeyboardInterrupt' in result['stream_errors']
