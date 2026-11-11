"""One-shot SSH controller transport. Never retries; uncertain results require readback."""
from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess
import threading
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

SIZES = {'recovery': 115509248, 'candidate': 113578496}
SOURCE = ['36f55ef607eb120d8b7337203f5581efa480f212', '261a42fe5cce3d27679cd60ba6aa86eaa31de266', '13c4bcdaf5854f31128a7a6eef566bf1dd0186967bf495c707c95e6746c0c6af']
CANDIDATE = 'sha256:c1d55f1818e3c65d2ea4ae2462b1b34845199006f655dce573a77eded70ffc06'
RECOVERY = 'sha256:611961328f949190c6f9aee6d8556077fadafdf34b5a2d54c790f8a43c3fd69d'
MODULES = {'image_only_controller.py': 'a8fc2b96a128acc104d927d17c66f0566165af5c5f6c1e5bb5ef4be1da42ceab', 'single_lock_release.py': 'b756cbd317c30ccbaabb7e77009517e94f4992e61ce88e15a642c046d0f8e923', 'release_io.py': '0a0db4d06ec0d5710a2d7506413d1e63b0db1902993f597358f262fbf4a828aa', 'production_deploy_gate.py': 'a53a597508b09d1604fcdb80d5b93fef842b7ef8c510cdb49c81f4d315eea7b0', 'artifact_identity.py': 'db85bf4cd0ef9f5566a4d2edc50fc6ab7fa412c73c47e4019033fc556e925d4b', 'backup_collector.py': '14194614ab069474f088a434213776bc237e495b000e5b775c3f4322770b74d4', 'copy_extract.py': '19625b650bb3d7b7a939660e9dc0b5490905bd00f8e6fa37ec15ef3fd7a06b6d', 'rehearsal_entry.py': '94d03265d1ccdbcc2def45ad5ecc75d531d9d27c395ee2db3ff3f0d77454b585'}
OPERATIONAL = 'd17983cd5cc0e7a81b308faf931fd822a700b2dd'


def now():
    return datetime.now(timezone.utc).isoformat()  # noqa: UP017 - Python 3.10 compatibility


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


def run_process(argv, handles, output, timeout):
    """Run exactly once; preserve logs even on timeout or broken pipe."""
    output.mkdir(exist_ok=False)
    started = now()
    errors = []
    count = [0]
    timed_out = False
    with (output / 'stdout').open('xb') as out, (output / 'stderr').open('xb') as err:
        try:
            process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=out, stderr=err)
        except OSError as exc:
            return {'started_at': started, 'finished_at': now(), 'exit_code': None,
                    'outcome': 'not_started', 'readback_required': False,
                    'transport_status': 'not_started', 'remote_status': 'not_started',
                    'launch_error': type(exc).__name__, 'bytes_written_to_pipe': 0,
                    'stdout': descriptor(output / 'stdout'), 'stderr': descriptor(output / 'stderr')}
        # This historical event proves only that the local transport launched.
        # It is never proof that the remote controller started or is still alive.
        try:
            with (output / 'started.json').open('x', encoding='utf-8') as event:
                json.dump({'started_at': started, 'local_pid': process.pid,
                           'transport_status': 'running', 'remote_status': 'unknown',
                           'readback_required': True, 'argv': argv}, event, indent=2)
        except OSError as exc:
            errors.append('StartedEvent:' + type(exc).__name__)
        def feed():
            try:
                for handle, expected_size in handles:
                    remaining = expected_size
                    while remaining:
                        chunk = handle.read(min(1024 * 1024, remaining))
                        if not chunk:
                            raise ValueError('Archive truncated during transfer')
                        process.stdin.write(chunk)
                        count[0] += len(chunk)
                        remaining -= len(chunk)
                    if handle.read(1):
                        raise ValueError('Archive grew during transfer')
                process.stdin.close()
            except Exception as exc:
                errors.append(type(exc).__name__)
                try:
                    process.stdin.close()
                except OSError:
                    pass
        thread = threading.Thread(target=feed, daemon=True)
        thread.start()
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            process.kill()
            code = process.wait()
        except (Exception, KeyboardInterrupt) as exc:
            errors.append(type(exc).__name__)
            process.kill()
            code = process.wait()
        thread.join(timeout=5)
        if thread.is_alive():
            errors.append('WriterNotTerminated')
    unknown = timed_out or bool(errors) or code == 255
    uncertain = unknown or code != 0
    status = 'unknown' if unknown else ('success' if code == 0 else 'failed')
    return {'started_at': started, 'finished_at': now(), 'exit_code': code,
            'outcome': 'uncertain' if uncertain else 'completed',
            'transport_status': status, 'remote_status': 'unknown',
            'readback_required': uncertain, 'timeout': timed_out,
            'stream_errors': errors, 'bytes_written_to_pipe': count[0],
            'stdout': descriptor(output / 'stdout'), 'stderr': descriptor(output / 'stderr')}


def supervise(plan_path, plan_sha, review_path, review_sha, recovery, candidate, output, timeout):
    supervisor_sha = descriptor(Path(__file__))['sha256']
    plan = load(plan_path, plan_sha)
    review = load(review_path, review_sha)
    if (review['plan_sha256'] != plan_sha or review['operational_commit'] != OPERATIONAL
            or review['result'] != 'passed' or plan['io']['scope'] != 'production'
            or review['kind'] != 'independently-reviewed-real-rehearsal'
            or review['application_candidate'] != SOURCE[0]
            or plan['source'] != SOURCE or plan['candidate_image'] != CANDIDATE
            or plan['recovery_image'] != RECOVERY
            or plan['operation'] != 'deployment' or plan['migration_free'] is not True
            or review['operational_modules'] != MODULES
            or review['controller_sha256'] != MODULES['image_only_controller.py']
            or any(review[key] != plan[key] for key in
                   ('candidate_image', 'recovery_image', 'recovery_source'))):
        raise ValueError('Unreviewed production inputs')
    deadline = datetime.fromisoformat(plan['transaction_deadline'].replace('Z', '+00:00'))
    if deadline.tzinfo is None or deadline <= datetime.now(timezone.utc):  # noqa: UP017 - Python 3.10 compatibility
        raise ValueError('Expired transaction deadline')
    if not 0 < timeout <= 5400 or timeout > (deadline - datetime.now(timezone.utc)).total_seconds():  # noqa: UP017 - Python 3.10 compatibility
        raise ValueError('Timeout exceeds remaining transaction window')
    root = review['target_local_input_root'].rstrip('/')
    if not root.startswith('/') or '..' in root.split('/'):
        raise ValueError('Invalid target root')
    argv = ['python3', '-B', root + '/scripts/image_only_controller.py',
            '--plan', root + '/plan.json', '--plan-sha256', plan_sha,
            '--rehearsal', root + '/review.json', '--rehearsal-sha256', review_sha, '--apply']
    transport = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', 'costflow-prod',
                 shlex.join(['sudo', '-n', *argv])]
    with ExitStack() as stack:
        handles = []
        archives = {}
        for role, path in [('recovery', recovery), ('candidate', candidate)]:
            if path.is_symlink() or not path.is_file():
                raise ValueError('Archive must be a regular file')
            handle = stack.enter_context(path.open('rb'))
            sha, size = digest(handle)
            expected = plan['io']['artifacts'][role]
            if (size != SIZES[role] or size != expected['bytes']
                    or sha != plan['artifact_sha256'][role]
                    or expected.get('source_path')
                    or expected['config_id'] != (RECOVERY if role == 'recovery' else CANDIDATE)):
                raise ValueError('Archive identity/size/source mismatch')
            handles.append((handle, size))
            archives[role] = {'path': str(path.resolve()), 'sha256': sha, 'bytes': size}
        # Recheck the launch boundary after potentially lengthy archive hashing.
        if timeout > (deadline - datetime.now(timezone.utc)).total_seconds():  # noqa: UP017 - Python 3.10 compatibility
            raise ValueError('Timeout exceeds remaining transaction window')
        if descriptor(Path(__file__))['sha256'] != supervisor_sha:
            raise ValueError('Supervisor changed before launch')
        result = run_process(transport, handles, output, timeout)
        try:
            for role, (handle, _) in zip(('recovery', 'candidate'), handles, strict=True):
                handle.seek(0)
                sha, size = digest(handle)
                if sha != archives[role]['sha256'] or size != archives[role]['bytes']:
                    result.update(outcome='uncertain', readback_required=True)
        except Exception as exc:
            result.update(outcome='uncertain', readback_required=True, verification_error=type(exc).__name__)
        result.update(schema='costflow.production_controller_execution.v1', scope='production',
                      producer='actual_process_supervisor', synthetic=False, argv=argv,
                      transport_argv=transport, plan_sha256=plan_sha, review_sha256=review_sha,
                      operational_commit=OPERATIONAL, operational_modules=review['operational_modules'],
                      daemon_id=plan['io']['daemon_id'], archives=archives,
                      supervisor_sha256=supervisor_sha)
        try:
            if descriptor(Path(__file__))['sha256'] != supervisor_sha:
                result.update(outcome='uncertain', readback_required=True, supervisor_changed=True)
        except OSError as exc:
            result.update(outcome='uncertain', readback_required=True, verification_error=type(exc).__name__)
        with (output / 'execution.json').open('x', encoding='utf-8') as f:
            json.dump(result, f, indent=2)
        return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('plan', 'review', 'recovery', 'candidate', 'output'):
        p.add_argument('--' + name, type=Path, required=True)
    for name in ('plan-sha256', 'review-sha256'):
        p.add_argument('--' + name, required=True)
    p.add_argument('--timeout', type=float, default=5400)
    p.add_argument('--apply', action='store_true', required=True)
    a = p.parse_args()
    if not 0 < a.timeout <= 5400:
        p.error('timeout must be positive and at most 5400 seconds')
    result = supervise(a.plan, a.plan_sha256, a.review, a.review_sha256,
                       a.recovery, a.candidate, a.output, a.timeout)
    raise SystemExit(0 if result['outcome'] == 'completed' else 1)


if __name__ == '__main__':
    main()
