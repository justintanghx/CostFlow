#!/usr/bin/env python3
"""Fixed phases inside an inspected synthetic-only, loopback-sharing sidecar."""
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import sys
import time
from urllib.parse import quote

import dump_restore_steps as steps

ROOT = Path(__file__).resolve().parent
BUDGETS = {'fixture': 85, 'generate': 125, 'target': 120, 'stage': 30}


def verify_driver():
    binding = json.loads((ROOT / 'code-manifest.json').read_bytes())
    for name, digest in binding['execution_files'].items():
        if Path(name).name != name or steps.file_sha(ROOT / name) != digest:
            raise ValueError('driver_binding')
    for relative, expected in binding['runtime_files'].items():
        parts = relative.split('/', 1)
        root = {'official-musl-runtime': '/runtime', 'python-dependencies': '/deps', 'worker-identity': '/etc'}.get(parts[0])
        if root is not None:
            path = Path(root) / parts[1]
            if path.is_symlink() or path.stat().st_size != expected['bytes'] or steps.file_sha(path) != expected['sha256']:
                raise ValueError('runtime_binding')


def target_directory(phase):
    return Path('/target-artifacts' if phase == 'target' else '/artifacts')


def phase_complete(phase, value):
    if phase in ('fixture', 'stage'):
        return type(value.get('exit')) is int and value['exit'] == 0 and value.get('complete') is True
    if phase == 'generate':
        return type(value.get('generation_exit')) is int and value['generation_exit'] == 0 and value.get('same_exporter_dump_and_oracle') is True
    return value.get('full_manifest_equal') is True and value.get('active_sources') == 30685


@contextlib.contextmanager
def observe_generator_exceptions(capture, diagnostic):
    """Read only exception type/line events of the exact pinned generator frame."""
    if sys.gettrace() is not None:
        raise ValueError('existing_trace_observer')
    target = capture._generate_dump_capture.__code__

    def observe(frame, event, arg):
        if frame.f_code is not target:
            return None
        if event == 'exception':
            kind = arg[0]  # Never read exception value, args, traceback or locals.
            category = ('CaptureInputError' if issubclass(kind, capture.CaptureInputError) else
                        'CaptureRuntimeError' if issubclass(kind, capture.CaptureRuntimeError) else
                        'Timeout' if issubclass(kind, TimeoutError) else
                        'OSError' if issubclass(kind, OSError) else
                        'Interrupted' if issubclass(kind, (KeyboardInterrupt, SystemExit)) else
                        'ValueError' if issubclass(kind, ValueError) else 'OtherError')
            line = frame.f_lineno  # Line ranges are bound to the exact 12282 source hash.
            if 1692 <= line <= 1714:
                item = {'stage': 'generator_cleanup_deadline_entry' if line == 1692 else 'generator_cleanup_operation',
                        'exception_class': category}
                if len(diagnostic['cleanup_exceptions']) < 8:
                    diagnostic['cleanup_exceptions'].append(item)
            elif 1590 <= line <= 1687 and diagnostic['initial_exception'] is None:
                diagnostic['initial_exception'] = {
                    'stage': 'generator_work_deadline_entry' if line == 1590 else 'generator_work',
                    'exception_class': category}
        return observe

    sys.settrace(observe)
    try:
        yield
    finally:
        sys.settrace(None)


def run_phase(phase, output, diagnostic_result):
    verify_driver()
    capture, _ = steps.load_originals()
    directory = steps.private_directory(target_directory(phase))
    if phase == 'stage':
        import component_materials
        receipt = json.loads((directory / 'target-dump-staging.json').read_bytes())
        return component_materials.seal_target_dump_staging(directory / 'target-dump-staging', receipt)
    if phase == 'fixture':
        import ddl_fixture
        code = ddl_fixture.apply(database='postgres')
        return {'exit': code, 'complete': code == 0}
    password = Path('/synthetic-password').read_text().strip()
    if not password or len(password) > 128:
        raise ValueError('synthetic_password_file')
    role = 'postgres' if phase == 'generate' else 'supabase_admin'
    database = 'postgres' if phase == 'generate' else 'costflow_restore_business'
    dsn = 'postgresql://' + role + ':' + quote(password, safe='') + '@127.0.0.1:5432/' + database
    if phase == 'generate':
        diagnostic = {'initial_exception': None, 'cleanup_exceptions': []}
        diagnostic_result['generator_diagnostics'] = diagnostic
        with observe_generator_exceptions(capture, diagnostic):
            return steps.generate_fresh_primary(source_dsn=dsn, source_archive=Path('/source-archive.tar'),
                                                directory=directory, capture=capture, output=output)
    return steps.compare_target_manifest(capture=capture, target_dsn=dsn,
                                         expected_path=Path('/artifacts/expected.json'), directory=directory)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] not in BUDGETS:
        return 2
    phase = args[0]
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    clock = time.monotonic()
    out, err = io.StringIO(), io.StringIO()
    result = {'phase': phase, 'utc_start': started, 'complete': False, 'exit': 1}

    def expired(_signum, _frame):
        raise TimeoutError

    # The original generator owns its 120s work + 5s cleanup ITIMER_REAL.
    # Its guard rejects nested timers. The unchanged outer controller still
    # bounds this entire phase (including preparation) to 125s.
    phase_timer = phase != 'generate'
    old = signal.signal(signal.SIGALRM, expired) if phase_timer else None
    if phase_timer:
        signal.setitimer(signal.ITIMER_REAL, BUDGETS[phase])
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result['result'] = run_phase(phase, out, result)
        if not phase_complete(phase, result['result']):
            raise ValueError('phase_rejected')
        result.update(complete=True, exit=0)
    except BaseException as error:
        result['exception_class'] = ('Timeout' if isinstance(error, TimeoutError) else
                                     'OSError' if isinstance(error, OSError) else 'BoundaryError')
        result['phase_exception'] = {'stage': 'phase_body', 'exception_class': result['exception_class']}
    finally:
        if phase_timer:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old)
        result.update(utc_end=dt.datetime.now(dt.timezone.utc).isoformat(), elapsed_seconds=time.monotonic()-clock)
        # Synthetic DB artifacts stay private. No exception prose or DSN is printed.
        try:
            directory = steps.private_directory(target_directory(phase))
            for name, raw in (('stdout', out.getvalue().encode()), ('stderr', err.getvalue().encode())):
                if len(raw) > 2 * 1024**2:
                    raise ValueError('phase_output_budget')
                result[name] = steps.save_exact(directory, phase + '.' + name + '.raw', raw)
            steps.save_exact(directory, phase + '-phase-receipt.json',
                             (json.dumps(result, indent=2) + '\n').encode())
        except (OSError, ValueError) as error:
            result['persistence_exception'] = {'stage': 'phase_result_persist',
                                               'exception_class': 'OSError' if isinstance(error, OSError) else 'BoundaryError'}
            result.update(complete=False, exit=1, persistence_complete=False)
    print(json.dumps(result))
    return result['exit']


if __name__ == '__main__':
    raise SystemExit(main())
