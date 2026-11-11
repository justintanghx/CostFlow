"""Single-child, server-clock evidence wrapper for the frozen release operations."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

SIZES = {'recovery': 115509248, 'candidate': 113578496}
SOURCE = ['36f55ef607eb120d8b7337203f5581efa480f212', '261a42fe5cce3d27679cd60ba6aa86eaa31de266', '13c4bcdaf5854f31128a7a6eef566bf1dd0186967bf495c707c95e6746c0c6af']
CANDIDATE = 'sha256:c1d55f1818e3c65d2ea4ae2462b1b34845199006f655dce573a77eded70ffc06'
RECOVERY = 'sha256:611961328f949190c6f9aee6d8556077fadafdf34b5a2d54c790f8a43c3fd69d'
MODULES = {'image_only_controller.py': 'a8fc2b96a128acc104d927d17c66f0566165af5c5f6c1e5bb5ef4be1da42ceab', 'single_lock_release.py': 'b756cbd317c30ccbaabb7e77009517e94f4992e61ce88e15a642c046d0f8e923', 'release_io.py': '0a0db4d06ec0d5710a2d7506413d1e63b0db1902993f597358f262fbf4a828aa', 'production_deploy_gate.py': 'a53a597508b09d1604fcdb80d5b93fef842b7ef8c510cdb49c81f4d315eea7b0', 'artifact_identity.py': 'db85bf4cd0ef9f5566a4d2edc50fc6ab7fa412c73c47e4019033fc556e925d4b', 'backup_collector.py': '14194614ab069474f088a434213776bc237e495b000e5b775c3f4322770b74d4', 'copy_extract.py': '19625b650bb3d7b7a939660e9dc0b5490905bd00f8e6fa37ec15ef3fd7a06b6d', 'rehearsal_entry.py': '94d03265d1ccdbcc2def45ad5ecc75d531d9d27c395ee2db3ff3f0d77454b585'}
OPERATIONAL = 'd17983cd5cc0e7a81b308faf931fd822a700b2dd'


def digest(handle):
    h = hashlib.sha256()
    size = 0
    while chunk := handle.read(1024 * 1024):
        h.update(chunk)
        size += len(chunk)
    handle.seek(0)
    return h.hexdigest(), size


def descriptor(path):
    with path.open('rb') as f:
        sha, size = digest(f)
    return {'path': str(path.resolve()), 'sha256': sha, 'bytes': size}


def load(path, sha):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError('Input digest mismatch')
    return json.loads(raw)


OBSERVER = 'af03fabf764bbbdc402fa0a9940a467bfb30313ec46e957773ddea32c48e6d41'
PHASES = ('before_deploy', 'after_deploy', 'after_canary')

def clock_sample():
    before = time.monotonic_ns()
    utc = datetime.now(timezone.utc).isoformat()  # noqa: UP017 - Python 3.10 compatibility
    return dict(utc=utc, monotonic_before_ns=before, monotonic_after_ns=time.monotonic_ns())

def validate_clock_interval(start, finish):
    for sample in (start, finish):
        if (type(sample['monotonic_before_ns']) is not int or type(sample['monotonic_after_ns']) is not int
                or not 0 <= sample['monotonic_before_ns'] <= sample['monotonic_after_ns']):
            raise ValueError('Invalid monotonic clock sample')
        if datetime.fromisoformat(sample['utc']).utcoffset() is None:
            raise ValueError('Clock sample requires timezone')
    if start['monotonic_after_ns'] > finish['monotonic_before_ns']:
        raise ValueError('Monotonic interval reversed')
    delta = datetime.fromisoformat(finish['utc']) - datetime.fromisoformat(start['utc'])
    if delta.days < 0:
        raise ValueError('UTC interval reversed')
    elapsed = ((delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds) * 1000
    lower = finish['monotonic_before_ns'] - start['monotonic_after_ns']
    upper = finish['monotonic_after_ns'] - start['monotonic_before_ns']
    if not lower - 1000 <= elapsed <= upper + 1000:
        raise ValueError('UTC and monotonic interval disagree')

def read_boot_id():
    import uuid
    return str(uuid.UUID(Path('/proc/sys/kernel/random/boot_id').read_text().strip()))

def real(path):
    path = Path(path)
    if any(p.is_symlink() for p in (path, *path.parents)) or not path.is_file():
        raise ValueError('Expected real regular file')
    return path

def write_new(path, value):
    with path.open('x', encoding='utf-8') as handle:
        json.dump(value, handle, indent=2)
        handle.flush()
        os.fsync(handle.fileno())

def run(role, root, plan_sha256, review_sha256, output_dir, phase=None, observation_output=None, timeout=5400, expected_helper_sha256=None):
    helper_sha = descriptor(real(Path(__file__)))["sha256"]
    if expected_helper_sha256 != helper_sha:
        raise ValueError("Helper digest mismatch")
    root, output_dir = Path(root), Path(output_dir)
    if not root.is_absolute() or root.resolve() != root or any(p.is_symlink() for p in (root, *root.parents)):
        raise ValueError('Invalid root')
    plan = load(real(root / 'plan.json'), plan_sha256)
    if plan['source'] != SOURCE or plan['io']['scope'] != 'production':
        raise ValueError('Invalid production plan')
    if role == 'controller' or review_sha256 is not None:
        review = load(real(root / 'review.json'), review_sha256)
        if (plan['source'] != SOURCE or plan['io']['scope'] != 'production'
                or plan['candidate_image'] != CANDIDATE or plan['recovery_image'] != RECOVERY
                or plan['operation'] != 'deployment' or plan['migration_free'] is not True
                or review['plan_sha256'] != plan_sha256 or review['operational_commit'] != OPERATIONAL
                or review['target_local_input_root'] != str(root) or review['result'] != 'passed'
                or review['kind'] != 'independently-reviewed-real-rehearsal'
                or review['application_candidate'] != SOURCE[0]
                or review['operational_modules'] != MODULES
                or review['controller_sha256'] != MODULES['image_only_controller.py']
                or any(review[k] != plan[k] for k in ('candidate_image','recovery_image','recovery_source'))):
            raise ValueError('Unreviewed production inputs')
        for name, sha in MODULES.items():
            if descriptor(real(root / 'scripts' / name))['sha256'] != sha:
                raise ValueError('Frozen module mismatch')
    if output_dir.parent != root / 'process-envelopes' or output_dir.resolve() != output_dir:
        raise ValueError('Invalid envelope output')
    receipt_root = Path(plan.get('receipt_directory', str(root / 'receipts')))
    if output_dir == receipt_root or receipt_root in output_dir.parents or output_dir in receipt_root.parents:
        raise ValueError('Envelope overlaps receipts')
    argv = ['python3', '-B', str(root / 'scripts/image_only_controller.py'), '--plan', str(root / 'plan.json'), '--plan-sha256', plan_sha256, '--rehearsal', str(root / 'review.json'), '--rehearsal-sha256', review_sha256, '--apply']
    if role == 'observer':
        observation_output = Path(observation_output)
        if phase not in PHASES or observation_output.parent != root / 'observations' or observation_output.resolve() != observation_output or observation_output.exists():
            raise ValueError('Invalid observation output/phase')
        if descriptor(real(root / 'scripts/release_2426_observe.py'))['sha256'] != OBSERVER:
            raise ValueError('Frozen observer mismatch')
        argv = ['python3', '-I', '-B', str(root / 'scripts/release_2426_observe.py'), '--plan', str(root / 'plan.json'), '--plan-sha256', plan_sha256, '--phase', phase, '--output', str(observation_output)]
    elif role != 'controller' or phase is not None or observation_output is not None:
        raise ValueError('Invalid role arguments')
    started = clock_sample()
    if not 0 < timeout <= 5400:
        raise ValueError('Invalid timeout')
    if role == 'controller':
        deadline = datetime.fromisoformat(plan['transaction_deadline'].replace('Z', '+00:00'))
        if deadline.utcoffset() is None or not 0 < timeout <= 5400 or timeout > (deadline - datetime.fromisoformat(started['utc'])).total_seconds():
            raise ValueError('Timeout exceeds server transaction window')
    common = dict(timeout_seconds=float(timeout), output_dir=str(output_dir), scope='production', role=role, phase=phase, target_root=str(root), daemon_id=plan['io']['daemon_id'], plan_sha256=plan_sha256, review_sha256=review_sha256, source=SOURCE, operational_commit=OPERATIONAL, producer_sha256=descriptor(real(Path(__file__)))['sha256'], argv=argv, started_clock=started, boot_id=read_boot_id(), envelope_pid=os.getpid())
    output_dir.parent.mkdir(exist_ok=True)
    output_dir.mkdir(exist_ok=False)
    write_new(output_dir / 'reserved.json', common)
    if descriptor(real(Path(__file__)))["sha256"] != helper_sha:
        raise ValueError("Helper changed before launch")
    child = subprocess.Popen(argv)  # inherit raw stdin and both output streams unchanged
    common['child_pid'] = child.pid
    write_new(output_dir / 'started.json', dict(common, schema='costflow.server_process_started.v1'))
    code = None
    outcome = 'unknown'
    try:
        code = child.wait(timeout=timeout)
        outcome = 'completed' if code == 0 else 'failed'
    except (Exception, KeyboardInterrupt):
        pass  # Never retry or infer non-execution; actual state needs readback.
    final = dict(common, schema='costflow.server_process_final.v1', started_sha256=descriptor(output_dir / 'started.json')['sha256'], finished_clock=clock_sample(), exit_code=code, outcome=outcome, readback_required=outcome != 'completed')
    try:
        validate_clock_interval(started, final['finished_clock'])
    except ValueError:
        final.update(outcome='unknown', readback_required=True)
    write_new(output_dir / 'final.json', final)
    return final

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--role', choices=('controller','observer'), required=True)
    for flag in ('root','plan-sha256','output-dir'):
        parser.add_argument('--' + flag, required=True)
    parser.add_argument('--expected-helper-sha256', required=True)
    parser.add_argument('--review-sha256')
    parser.add_argument('--phase', choices=PHASES)
    parser.add_argument('--observation-output')
    parser.add_argument('--timeout', type=float, default=5400)
    args = vars(parser.parse_args())
    result = run(**args)
    if result['outcome'] == 'unknown':
        raise SystemExit(1)
    raise SystemExit(result['exit_code'] if result['exit_code'] is not None and result['exit_code'] >= 0 else 1)

if __name__ == '__main__':
    main()
