"""Owned command timing controls; PATH Docker shim, no daemon or cloud mutation."""
import copy
import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from scripts import real_auth_stack as owners
from scripts import ten_service_cloud_ci as mod


@pytest.fixture
def delayed_image(monkeypatch, tmp_path):
    run_id, baseline, owned = 'e' * 32, 'sha256:' + 'a' * 64, 'sha256:' + 'b' * 64
    marker = tmp_path / 'owned-image-present'
    marker.touch()
    binary = tmp_path / 'docker'
    binary.write_text('#!' + sys.executable + '\n'
        'import pathlib,sys,time\n'
        f'assert sys.argv[1:5] == ["--config", {str(tmp_path)!r}, "--host", "unix:///var/run/docker.sock"]\n'
        f'assert sys.argv[5:] == ["image", "rm", "--no-prune", {owned!r}]\n'
        'time.sleep(6)\n'
        f'pathlib.Path({str(marker)!r}).unlink()\n')
    binary.chmod(0o755)
    clean = owners.clean_env()
    monkeypatch.setattr(owners, 'clean_env', lambda: clean | {'PATH': str(tmp_path) + os.pathsep + clean['PATH']})
    native_popen = subprocess.Popen
    def shim(argv, **kwargs):
        assert argv[0] == 'docker'
        # Bind the actual interpreter argv so the retained process-ownership
        # and cleanup checks still run exactly against the real child.
        return native_popen([sys.executable, str(binary), *argv[1:]], **kwargs)
    monkeypatch.setattr(mod.subprocess, 'Popen', shim)
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.run_id, owner.phase, owner.deadline = run_id, None, time.monotonic() + 90
    owner.owners, owner.docker_config, owner.observations = owners, tmp_path, {}
    owner.owner = owners.OwnedStack({})
    owner.owner.run_id, owner.owner.cleanup_mode = run_id, True
    owner.baseline_images, owner.pulls, owner.journal = {baseline}, [], lambda: None
    rows = {baseline: {'Id': baseline, 'Parent': '', 'RepoTags': ['retained:baseline'], 'RepoDigests': [],
        'Config': {'Labels': {}}}, owned: {'Id': owned, 'Parent': '', 'RepoTags': [], 'RepoDigests': [],
        'Config': {'Labels': {mod.LABEL: run_id}}}}
    calls = []
    model = SimpleNamespace(owner=owner, marker=marker, baseline=baseline, owned=owned,
        rows=rows, calls=calls, forced_timeout=None)
    def metadata(identity, *, absent=False):
        if identity == owned and not marker.exists():
            assert absent
            return None
        return copy.deepcopy(rows[identity])
    def docker(*args, seconds=30, absent=False):
        if args == ('image', 'ls', '-aq', '--no-trunc'):
            return '\n'.join((baseline, owned))
        if args == ('container', 'ls', '-aq', '--no-trunc'):
            return ''
        assert args == ('image', 'rm', '--no-prune', owned)
        seconds = seconds if model.forced_timeout is None else model.forced_timeout
        calls.append({'args': args, 'seconds': seconds})
        return mod.Acquisition.docker(owner, *args, seconds=seconds, absent=absent)
    owner.image_metadata, owner.docker = metadata, docker
    return model


def test_owned_image_cleanup_waits_for_slow_command_and_keeps_baseline(delayed_image, request):
    m = delayed_image
    started = time.monotonic()
    try:
        result = m.owner.cleanup_images()
    except mod.Blocked as error:
        request.node.user_properties.append(('owned_command_control', json.dumps({
            'status': 'blocked', 'reason': str(error), 'elapsed_seconds': time.monotonic() - started,
            'requested_seconds': m.calls[-1]['seconds'], 'owned_marker_present': m.marker.exists(),
            'processes_absent': all(p.poll() is not None for p, _ in m.owner.owner.processes),
            'daemon_calls': 0, 'production_calls': 0})))
        raise
    assert result['errors'] == [] and result['removed_count'] == result['baseline_preserved_count'] == 1
    assert result['protected_shared_count'] == 0 and not m.marker.exists()
    assert m.owner.image_metadata(m.baseline)['Id'] == m.baseline
    assert m.calls == [{'args': ('image', 'rm', '--no-prune', m.owned), 'seconds': 30}]
    assert all(p.poll() is not None for p, _ in m.owner.owner.processes)
    request.node.user_properties.append(('owned_command_control', json.dumps({
        'status': 'passed', 'elapsed_seconds': time.monotonic() - started, 'requested_seconds': 30,
        'owned_marker_absent': True, 'baseline_preserved': True, 'processes_absent': True,
        'daemon_calls': 0, 'production_calls': 0})))


def test_prior_five_second_bound_still_reproduces_without_deletion(delayed_image, request):
    m = delayed_image
    m.forced_timeout = 5
    started = time.monotonic()
    with pytest.raises(mod.Blocked, match='^cleanup_command_timeout$'):
        m.owner.cleanup_images()
    assert m.marker.exists() and m.owner.image_metadata(m.baseline)['Id'] == m.baseline
    assert all(p.poll() is not None for p, _ in m.owner.owner.processes)
    request.node.user_properties.append(('owned_command_control', json.dumps({
        'status': 'expected_rejection', 'elapsed_seconds': time.monotonic() - started,
        'requested_seconds': 5, 'owned_marker_preserved': True, 'processes_absent': True,
        'daemon_calls': 0, 'production_calls': 0})))


def test_slower_command_cannot_outlive_absolute_cleanup_budget(delayed_image):
    m = delayed_image
    m.owner.deadline = time.monotonic() + 8  # Existing four-second finalization reserve wins over30.
    with pytest.raises(mod.Blocked, match='^cleanup_command_timeout$'):
        m.owner.cleanup_images()
    assert m.calls[-1]['seconds'] == 30 and m.marker.exists()
    assert all(p.poll() is not None for p, _ in m.owner.owner.processes)


def test_shared_image_reference_is_protected_without_a_command(delayed_image):
    m = delayed_image
    m.rows[m.owned]['RepoTags'] = ['foreign:reference']
    result = m.owner.cleanup_images()
    assert result['errors'] == ['owned_images_shared_reference'] and result['protected_shared_count'] == 1
    assert result['removed_count'] == 0 and not m.calls and m.marker.exists()


def test_reference_drift_blocks_before_image_deletion(delayed_image):
    m = delayed_image
    original, reads = m.owner.image_metadata, 0
    def metadata(identity, *, absent=False):
        nonlocal reads
        result = original(identity, absent=absent)
        if identity == m.owned:
            reads += 1
            if reads == 2:
                result['RepoTags'] = ['foreign:reference']
        return result
    m.owner.image_metadata = metadata
    with pytest.raises(mod.Blocked, match='^image_owner_or_reference_changed$'):
        m.owner.cleanup_images()
    assert not m.calls and m.marker.exists()


def test_nonzero_removal_result_is_not_retried_or_marked_absent(delayed_image, monkeypatch):
    m = delayed_image
    called = []
    def failed(argv, **kwargs):
        called.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 1, '', 'modeled foreign container conflict')
    monkeypatch.setattr(m.owner, 'command', failed)
    with pytest.raises(mod.Blocked, match='^docker_image_failed$'):
        m.owner.cleanup_images()
    assert len(called) == 1 and m.marker.exists() and m.owner.image_metadata(m.baseline)['Id'] == m.baseline
