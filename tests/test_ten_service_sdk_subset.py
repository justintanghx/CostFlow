"""Owned SDK subset fixtures, modelled host capacity; no hosted/prod qualification."""
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from test_ten_service_cloud_ci import root_device_fixture as root_device_fixture

from scripts import ten_service_cloud_ci as mod


def historical_shape(base, monkeypatch, *, large=False):
    sdk = base / 'android/sdk'
    sdk.mkdir(parents=True)
    counts = {'.temp': 1, 'build-tools': 1184, 'cmake': 7854, 'cmdline-tools': 295,
        'extras': 20073, 'licenses': 2, 'ndk': 28582, 'platform-tools': 15, 'platforms': 253339}
    for name, count in counts.items():
        directory = sdk / name
        directory.mkdir()
        for index in range((count if large else 3) - 1):
            (directory / f'leaf{index:06}').touch()
    for name in ('.knownPackages', 'packages-list.txt'):
        (sdk / name).touch()
    for name, blocks in (('ndk', 6), ('build-tools', 1), ('extras', 1)):
        (sdk / name / 'leaf000000').write_bytes(b'x' * (blocks * 4096))
    originals = {child.name: mod.storage.literal_stat('', child.lstat()) for child in sdk.iterdir()}
    credits = {name: (sdk / name / 'leaf000000').stat().st_blocks * 512 for name in ('ndk', 'build-tools', 'extras')}
    monkeypatch.setattr(mod, 'SDK_ROOT', sdk)
    monkeypatch.setenv('GITHUB_RUN_ID', '123')
    cap = {'schema': 'costflow.ten_cloud_sdk_capacity.v2'}
    monkeypatch.setattr(mod.shutil, 'disk_usage', lambda _: SimpleNamespace(free=mod.CAPACITY_TARGET - sum(credits.values())
        + sum(credits.get(row['name'], 0) for row in cap.get('candidates', []) if row['status'] == 'removed')))
    return sdk, cap, originals, credits


def refuse_platform_enumeration(sdk, monkeypatch):
    """Cold-platform delay is an injected trap: no unselected FD/enumeration allowed."""
    inode = (sdk / 'platforms').stat().st_ino
    counts = {'platform_open': 0, 'platform_scan': 0, 'platform_metadata': 0}
    original_open, original_scandir, original_metadata = mod.os.open, mod.os.scandir, mod.sdk_tree_metadata
    def guarded_open(*args, **kwargs):
        descriptor = original_open(*args, **kwargs)
        if os.fstat(descriptor).st_ino == inode:
            counts['platform_open'] += 1
            os.close(descriptor)
            pytest.fail('unselected platforms FD opened')
        return descriptor
    def guarded_scandir(path):
        info = os.fstat(path) if isinstance(path, int) else os.stat(path, follow_symlinks=False)
        if info.st_ino == inode:
            counts['platform_scan'] += 1
            pytest.fail('unselected cold platforms enumeration')
        return original_scandir(path)
    def guarded_metadata(path, *args):
        if Path(path).name == 'platforms':
            counts['platform_metadata'] += 1
            raise TimeoutError('injected cold44s platforms scan must never be reached')
        return original_metadata(path, *args)
    monkeypatch.setattr(mod.os, 'open', guarded_open)
    monkeypatch.setattr(mod.os, 'scandir', guarded_scandir)
    monkeypatch.setattr(mod, 'sdk_tree_metadata', guarded_metadata)
    return counts


def test_historical311347_native_shape_selects_fresh49839_and_never_scans_platforms(root_device_fixture, monkeypatch, request):
    sdk, cap, originals, credits = historical_shape(root_device_fixture, monkeypatch, large=True)
    counts = refuse_platform_enumeration(sdk, monkeypatch)
    started = time.monotonic()
    mod.reclaim_sdk_contents(cap, started + 110, (), lambda: None)
    assert cap['selected'] == ['ndk', 'build-tools', 'extras']
    assert cap['entries'] == 49839 and cap['conservative_reclaim_bytes'] == sum(credits.values())
    assert cap['removed_children'] == 3 and cap['capture_removed'] and cap['remaining_namespace_verified']
    assert counts == {'platform_open': 0, 'platform_scan': 0, 'platform_metadata': 0}
    remaining = set(originals) - set(cap['selected'])
    assert set(os.listdir(sdk)) == remaining and len(remaining) == 8
    assert all(mod.storage.literal_stat('', (sdk / name).lstat())[:7] == originals[name][:7] for name in remaining)
    assert all(row['status'] == 'observed' and 'entries' not in row for row in cap['candidates'] if row['name'] in remaining)
    request.node.user_properties.append(('native_sdk_subset', json.dumps({'historical_total_entries': 311347,
        'fresh_selected_entries': cap['entries'], 'selected': cap['selected'], 'removed': 3,
        'unselected_direct_identities_preserved': True, 'unselected_subtree_open_enumeration': 0,
        'elapsed_seconds': time.monotonic() - started, 'host_capacity_is_model': True,
        'native_ten_service_qualified': False, 'production_calls': 0}, sort_keys=True)))


@pytest.mark.parametrize('deficit', ['ndk_only', 'all_three', 'insufficient'])
def test_subset_stops_on_current_deficit_or_refuses_before_mutation(root_device_fixture, monkeypatch, deficit):
    sdk, cap, originals, credits = historical_shape(root_device_fixture, monkeypatch)
    if deficit == 'ndk_only':
        monkeypatch.setattr(mod.shutil, 'disk_usage', lambda _: SimpleNamespace(free=mod.CAPACITY_TARGET - credits['ndk']
            + (credits['ndk'] if cap.get('removed_children') else 0)))
    elif deficit == 'insufficient':
        monkeypatch.setattr(mod.shutil, 'disk_usage', lambda _: SimpleNamespace(free=8 * mod.GIB))
    if deficit != 'insufficient':
        counts = refuse_platform_enumeration(sdk, monkeypatch)
        mod.reclaim_sdk_contents(cap, time.monotonic() + 110, (), lambda: None)
        assert cap['selected'] == (['ndk'] if deficit == 'ndk_only' else ['ndk', 'build-tools', 'extras'])
        assert all(value == 0 for value in counts.values()) and cap['capture_removed']
    else:
        with pytest.raises(mod.Blocked, match='^unused_sdk_capacity_insufficient$'):
            mod.reclaim_sdk_contents(cap, time.monotonic() + 110, (), lambda: None)
        assert cap['preflight_complete'] and cap['removed_children'] == 0 and 'capture_name' not in cap
        assert all(mod.storage.literal_stat('', (sdk / name).lstat())[:7] == info[:7] for name, info in originals.items())


def test_late_namespace_growth_is_bounded_in_predelete_and_readonly_report(root_device_fixture, monkeypatch):
    sdk, cap, _, _ = historical_shape(root_device_fixture, monkeypatch)
    actual_scandir = mod.os.scandir
    sdk_inode = sdk.stat().st_ino
    applied, samples = False, []
    class CountedScan:
        def __init__(self, iterator):
            self.iterator, self.count = iterator, 0
        def __iter__(self):
            for entry in self.iterator:
                self.count += 1
                yield entry
        def __enter__(self):
            self.iterator.__enter__()
            return self
        def __exit__(self, *args):
            samples.append(self.count)
            return self.iterator.__exit__(*args)
    def scandir(path):
        iterator = actual_scandir(path)
        return CountedScan(iterator) if applied and isinstance(path, int) and os.fstat(path).st_ino == sdk_inode else iterator
    monkeypatch.setattr(mod.os, 'scandir', scandir)
    def checkpoint():
        nonlocal applied
        if not applied and cap.get('operation') == 'planned':
            for index in range(200):
                (sdk / f'unexpected{index:03}').touch()
            applied = True
    with pytest.raises(mod.Blocked, match='^sdk_child_list_changed$'):
        mod.reclaim_sdk_contents(cap, time.monotonic() + 110, (), checkpoint)
    assert samples == [mod.SDK_TOP_ENTRIES + 2] and cap['removed_children'] == 0 and 'capture_name' not in cap
    public = root_device_fixture / 'public'
    public.mkdir()
    (public / 'summary.json').write_text(json.dumps({'status': 'failed', 'capacity_preparation': cap,
        'cleanup': {'complete': True, 'status': 'complete'}}))
    mod.capacity_evidence(root_device_fixture / 'private', public)
    assert samples == [mod.SDK_TOP_ENTRIES + 2] * 2
    assert json.loads((public / 'summary.json').read_text())['cleanup']['complete'] is False
    assert (sdk / 'ndk/leaf000000').exists()


@pytest.mark.parametrize('error', [TimeoutError, PermissionError, OSError])
def test_partial_delete_has_scoped_incomplete_cleanup_and_report_never_resumes(root_device_fixture, monkeypatch, error):
    sdk, cap, originals, _ = historical_shape(root_device_fixture, monkeypatch)
    original_delete = mod.shutil.rmtree
    calls = []
    def partial_delete(name, *, dir_fd):
        calls.append(name)
        if name == 'build-tools':
            descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
            try:
                os.unlink('leaf000000', dir_fd=descriptor)
            finally:
                os.close(descriptor)
            raise error('owned injected partial deletion')
        return original_delete(name, dir_fd=dir_fd)
    partial_delete.avoids_symlink_attacks = True
    monkeypatch.setattr(mod.shutil, 'rmtree', partial_delete)
    with pytest.raises(error):
        mod.reclaim_sdk_contents(cap, time.monotonic() + 110, (), lambda: None)
    assert calls == ['ndk', 'build-tools'] and cap['removed_children'] == 1
    assert cap['operation'] == 'delete' and cap['active_candidate'] == 'build-tools'
    assert (sdk / 'extras/leaf000000').exists() and (sdk / 'platforms').lstat().st_ino == originals['platforms'][3]
    public = root_device_fixture / 'public'
    public.mkdir()
    record = {'status': 'failed', 'native_ten_service_qualified': False, 'capacity_preparation': cap,
        'cleanup': {'complete': True, 'status': 'complete', 'scope': 'no image or container mutation admitted'}}
    (public / 'summary.json').write_text(json.dumps(record))
    mod.capacity_evidence(root_device_fixture / 'private', public)
    after = json.loads((public / 'summary.json').read_text())
    assert after['cleanup']['complete'] is False and after['cleanup']['stages']['images_containers']['complete'] is True
    assert after['cleanup']['stages']['sdk']['complete'] is False and cap['capture_name'] in os.listdir(sdk)
    assert after['capacity_preparation']['pending_children'] == 1 and after['capacity_preparation']['root_preserved']
    assert not after['capacity_preparation']['sdk_cleanup']['capture_absent']
    mod.public_receipt(public / 'summary.json', {'status': 'passed', 'native_ten_service_qualified': True,
        'cleanup': {'complete': True, 'status': 'complete'}})
    masked = json.loads((public / 'summary.json').read_text())
    assert masked['status'] == 'failed' and not masked['native_ten_service_qualified'] and not masked['cleanup']['complete']
    mod.capacity_evidence(root_device_fixture / 'private', public)
    assert calls == ['ndk', 'build-tools'] and (sdk / 'extras/leaf000000').exists()


@pytest.mark.parametrize('change', ['inode', 'symlink', 'mode', 'hardlink', 'mount'])
@pytest.mark.parametrize('phase', ['planned', 'delete'])
def test_unselected_identity_namespace_and_mount_changes_refuse_without_unverified_deletion(root_device_fixture, monkeypatch, change, phase):
    sdk, cap, originals, _ = historical_shape(root_device_fixture, monkeypatch)
    applied = False
    protected = root_device_fixture / 'protected-original'
    def checkpoint():
        nonlocal applied
        if applied or cap.get('operation') != phase:
            return
        if change in {'inode', 'symlink'}:
            (sdk / 'platforms').rename(protected)
            if change == 'inode':
                (sdk / 'platforms').mkdir()
            else:
                (sdk / 'platforms').symlink_to(protected, target_is_directory=True)
        elif change == 'mode':
            (sdk / 'platforms').chmod(0o555)
        elif change == 'hardlink':
            os.link(sdk / 'packages-list.txt', protected)
        else:
            monkeypatch.setattr(mod.storage, 'literal_mounts', lambda: [sdk / 'platforms'])
        applied = True
    try:
        with pytest.raises(mod.Blocked, match='^sdk_(child_identity_changed|mount_rejected)$'):
            mod.reclaim_sdk_contents(cap, time.monotonic() + 110, (), checkpoint)
        assert applied and cap['removed_children'] == 0
        assert (sdk / 'extras/leaf000000').exists() and (sdk / 'build-tools/leaf000000').exists()
        if change in {'inode', 'symlink'}:
            assert protected.stat().st_ino == originals['platforms'][3]
    finally:
        if change == 'mode':
            (sdk / 'platforms').chmod(0o755)


@pytest.mark.parametrize('fault', ['sdk_incomplete', 'pending', 'capture_present', 'wrong_run', 'disk'])
def test_workflow_rejects_unqualified_capacity_before_any_ten_service_invocation(tmp_path, monkeypatch, fault):
    workflow = yaml.safe_load((Path(mod.__file__).resolve().parents[1] / '.github/workflows/ten-service-cloud-rehearsal.yml').read_text())
    step = next(step for step in workflow['jobs']['postgres-linux']['steps'] if step.get('id') == 'rehearsal')
    gate = step['run'].split("<<'PY'\n", 1)[1].split('\nPY', 1)[0]
    cap = {'sdk_cleanup': {'complete': True, 'capture_absent': True}, 'pending_children': 0,
        'root_after_bytes': mod.CAPACITY_TARGET, 'reclamation_required': True, 'root_preserved': True, 'capture_removed': True}
    record = {'status': 'prepared', 'github_run_id': '123', 'capacity_preparation': cap}
    if fault == 'sdk_incomplete':
        cap['sdk_cleanup']['complete'] = False
    elif fault == 'pending':
        cap['pending_children'] = 1
    elif fault == 'capture_present':
        cap['sdk_cleanup']['capture_absent'] = False
    elif fault == 'wrong_run':
        record['github_run_id'] = '456'
    else:
        cap['root_after_bytes'] -= 1
    (tmp_path / 'summary.json').write_text(json.dumps(record))
    monkeypatch.setenv('CF_PUBLIC_DIR', str(tmp_path))
    monkeypatch.setenv('GITHUB_RUN_ID', '123')
    with pytest.raises(AssertionError):
        exec(compile(gate, 'existing_workflow_capacity_gate', 'exec'), {})
