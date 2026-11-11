from datetime import timezone

import pytest

from scripts import release_2426_envelope as envelope


def test_clock_order():
    a = envelope.clock_sample()
    b = envelope.clock_sample()
    envelope.validate_clock_interval(a, b)
    with pytest.raises(ValueError):
        envelope.validate_clock_interval(b, a)

def test_create_only(tmp_path):
    target = tmp_path / 'receipt.json'
    envelope.write_new(target, {'v': 1})
    with pytest.raises(FileExistsError):
        envelope.write_new(target, {'v': 2})
    assert '1' in target.read_text()

def test_real_rejects_directory(tmp_path):
    with pytest.raises(ValueError):
        envelope.real(tmp_path)

@pytest.fixture
def launch(tmp_path, monkeypatch):
    import hashlib
    import json
    from datetime import datetime, timedelta
    root = tmp_path / 'root'
    root.mkdir()
    (root / 'scripts').mkdir()
    monkeypatch.setattr(envelope, 'MODULES', {})
    monkeypatch.setattr(envelope, 'read_boot_id', lambda: '11111111-1111-1111-1111-111111111111')
    script = root / 'scripts/release_2426_observe.py'
    script.write_bytes(b'observer test only')
    monkeypatch.setattr(envelope, 'OBSERVER', hashlib.sha256(script.read_bytes()).hexdigest())
    plan = dict(source=envelope.SOURCE, io=dict(scope='production', daemon_id='test'), receipt_directory=str(root / 'receipts'), candidate_image=envelope.CANDIDATE, recovery_image=envelope.RECOVERY, recovery_source='test', operation='deployment', migration_free=True, transaction_deadline=(datetime.now(timezone.utc)+timedelta(hours=3)).isoformat())  # noqa: UP017 - Python 3.10 compatibility
    calls = []
    class Child:
        pid = 123
        code = 0
        error = None
        def wait(self, timeout):
            if self.error:
                raise self.error
            return self.code
    child = Child()
    monkeypatch.setattr(envelope.subprocess, 'Popen', lambda *a, **kw: (calls.append((a, kw)) or child))
    def invoke(role='observer', **overrides):
        (root / 'plan.json').write_text(json.dumps(plan))
        ph = envelope.descriptor(root / 'plan.json')['sha256']
        rh = None
        if role == 'controller':
            monkeypatch.setattr(envelope, 'MODULES', {'image_only_controller.py': 'test'})
            # Verify exact frozen-module gate against test-only bytes.
            (root / 'scripts/image_only_controller.py').write_bytes(b'test')
            envelope.MODULES['image_only_controller.py'] = envelope.descriptor(root / 'scripts/image_only_controller.py')['sha256']
            review = dict(plan_sha256=ph, operational_commit=envelope.OPERATIONAL, target_local_input_root=str(root), result='passed', kind='independently-reviewed-real-rehearsal', application_candidate=envelope.SOURCE[0], operational_modules=envelope.MODULES, controller_sha256=envelope.MODULES['image_only_controller.py'], **{k:plan[k] for k in ('candidate_image','recovery_image','recovery_source')})
            (root / 'review.json').write_text(json.dumps(review))
            rh = envelope.descriptor(root / 'review.json')['sha256']
        args = dict(role=role, root=root, plan_sha256=ph, review_sha256=rh, output_dir=root / 'process-envelopes/run', phase='before_deploy' if role == 'observer' else None, observation_output=root / 'observations/before.json' if role == 'observer' else None, expected_helper_sha256=envelope.descriptor(envelope.Path(envelope.__file__))['sha256'])
        args.update(overrides)
        return envelope.run(**args)
    return invoke, plan, calls, child, root

def test_controller_exact_argv_and_inherited_streams(launch):
    invoke, plan, calls, child, root = launch
    result = invoke('controller')
    assert calls == [((result['argv'],), {})]
    assert result['argv'] == ['python3', '-B', str(root / 'scripts/image_only_controller.py'), '--plan', str(root / 'plan.json'), '--plan-sha256', result['plan_sha256'], '--rehearsal', str(root / 'review.json'), '--rehearsal-sha256', result['review_sha256'], '--apply']
    assert not (root / 'receipts').exists()

def test_minimal_observer(launch):
    invoke, plan, calls, child, root = launch
    for key in list(plan):
        if key not in ('source', 'io'):
            del plan[key]
    result = invoke()
    assert result['review_sha256'] is None
    assert result['argv'][:3] == ['python3', '-I', '-B']
    assert len(calls) == 1

@pytest.mark.parametrize('code', [0, 7, -15])
def test_child_exact_exit(launch, code):
    invoke, plan, calls, child, root = launch
    child.code = code
    result = invoke()
    assert result['exit_code'] == code
    assert result['outcome'] == ('completed' if code == 0 else 'failed')

@pytest.mark.parametrize('error', [KeyboardInterrupt(), envelope.subprocess.TimeoutExpired('test', 1)])
def test_interrupted_unknown_no_retry(launch, error):
    invoke, plan, calls, child, root = launch
    child.error = error
    result = invoke()
    assert result['outcome'] == 'unknown'
    assert result['readback_required']
    assert len(calls) == 1

@pytest.mark.parametrize('overrides', [{'role':'arbitrary'}, {'expected_helper_sha256':'bad'}, {'phase':'arbitrary'}])
def test_reject_before_child(launch, overrides):
    invoke, plan, calls, child, root = launch
    with pytest.raises(ValueError):
        invoke(**overrides)
    assert not calls

def test_receipt_overlap(launch):
    invoke, plan, calls, child, root = launch
    plan['receipt_directory'] = str(root / 'process-envelopes')
    with pytest.raises(ValueError, match='overlaps'):
        invoke('controller')
    assert not calls

def test_duplicate_output_no_retry(launch):
    invoke, plan, calls, child, root = launch
    invoke()
    with pytest.raises(FileExistsError):
        invoke()
    assert len(calls) == 1

def test_clock_reversal_unknown(launch, monkeypatch):
    invoke, plan, calls, child, root = launch
    samples = iter([dict(utc='2026-11-11T12:00:00+00:00', monotonic_before_ns=1000, monotonic_after_ns=1100), dict(utc='2026-11-11T11:00:00+00:00', monotonic_before_ns=2000, monotonic_after_ns=2100)])
    monkeypatch.setattr(envelope, 'clock_sample', lambda: next(samples))
    result = invoke()
    assert result['outcome'] == 'unknown'
    assert result['exit_code'] == 0

def test_server_deadline_blocks_launch(launch):
    invoke, plan, calls, child, root = launch
    plan['transaction_deadline'] = '2000-01-01T00:00:00+00:00'
    with pytest.raises(ValueError, match='server transaction window'):
        invoke('controller')
    assert not calls

def test_quantization_bound_is_one_microsecond():
    a = dict(utc='2026-11-11T00:00:00+00:00', monotonic_before_ns=0, monotonic_after_ns=0)
    b = dict(utc='2026-11-11T00:00:00.000001+00:00', monotonic_before_ns=0, monotonic_after_ns=0)
    envelope.validate_clock_interval(a, b)
    b['utc'] = '2026-11-11T00:00:00.000002+00:00'
    with pytest.raises(ValueError, match='disagree'):
        envelope.validate_clock_interval(a, b)
