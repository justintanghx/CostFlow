#!/usr/local/bin/python
"""Actual os.defpath executable: fixed musl pg_dump, original runner remains outer owner."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import sys
import time
from urllib.parse import quote, unquote_to_bytes

LOADER = '/runtime/lib/ld-musl-x86_64.so.1'
LIBRARIES = '/runtime/usr/local/lib:/runtime/usr/lib:/runtime/lib'
PROGRAM = '/runtime/usr/local/bin/pg_dump'


def native_environment(environment):
    """Translate only the fixed source URI produced by phase_worker.generate.

    PGDATABASE as an environment default isn't an explicit expandable dbname
    argument to pg_dump. Preserve its complete restricted transport in memory;
    never put a URI/password in argv or diagnostics. No extra PG overrides.
    """
    pg_keys = {'PGDATABASE', 'PGPASSFILE', 'PGCONNECT_TIMEOUT'}
    if ({key for key in environment if key.startswith('PG')} != pg_keys
            or environment.get('PATH') != os.defpath
            or environment.get('LANG') != 'C' or environment.get('LC_ALL') != 'C'
            or environment.get('PGPASSFILE') != '/dev/null'
            or re.fullmatch(r'[1-9][0-9]{0,2}', environment.get('PGCONNECT_TIMEOUT', '')) is None
            or int(environment['PGCONNECT_TIMEOUT']) > 120):
        raise ValueError('dump_environment')
    dsn = environment.get('PGDATABASE')
    if not isinstance(dsn, str) or len(dsn) > 2048:
        raise ValueError('dump_transport')
    match = re.fullmatch(r'postgresql://postgres:((?:[A-Za-z0-9_.~-]|%[0-9A-Fa-f]{2})+)@127\.0\.0\.1:5432/postgres', dsn)
    if match is None:
        raise ValueError('dump_transport')
    try:
        password = unquote_to_bytes(match[1]).decode('utf-8', errors='strict')
    except UnicodeError:
        raise ValueError('dump_transport') from None
    if (not 1 <= len(password) <= 128 or '\x00' in password
            or password != password.strip() or quote(password, safe='') != match[1]):
        raise ValueError('dump_transport')
    return {'PATH': os.defpath, 'LANG': 'C', 'LC_ALL': 'C',
            'PGPASSFILE': '/dev/null', 'PGCONNECT_TIMEOUT': environment['PGCONNECT_TIMEOUT'],
            'PGHOST': '127.0.0.1', 'PGPORT': '5432', 'PGUSER': 'postgres',
            'PGDATABASE': 'postgres', 'PGPASSWORD': password}


def exact_argv(args):
    if (len(args) != 6 or args[:3] != ['--format=custom', '--compress=0', '--no-password']
            or re.fullmatch(r'--snapshot=[0-9A-Fa-f-]{1,128}', args[3]) is None
            or re.fullmatch(r'--file=/artifacts/\.costflow-dump-[A-Za-z0-9_-]+/database\.dump', args[4]) is None
            or re.fullmatch(r'--lock-wait-timeout=[1-9][0-9]{0,5}', args[5]) is None
            or int(args[5].split('=')[1]) > 120000):
        raise ValueError('dump_argv')
    return [LOADER, '--library-path', LIBRARIES, PROGRAM, *args]


def save(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw); stream.flush(); os.fsync(stream.fileno())


def main(args=None):
    args = sys.argv[1:] if args is None else args
    directory = Path('/artifacts')
    started = dt.datetime.now(dt.timezone.utc).isoformat(); clock = time.monotonic()
    result = {'stage': 'pg_dump_entry', 'utc_start': started, 'complete': False, 'child_exit': None}
    child = None
    streams = {'stdout': bytearray(), 'stderr': bytearray()}
    def interrupted(_signum, _frame):
        raise InterruptedError
    previous = {n: signal.signal(n, interrupted) for n in (signal.SIGTERM, signal.SIGINT)}
    try:
        argv = exact_argv(args)
        result['stage'] = 'pg_dump_environment'
        child_environment = native_environment(os.environ)
        resolved = shutil.which('pg_dump', path=os.defpath)
        if resolved not in ('/bin/pg_dump', '/usr/bin/pg_dump') or not os.path.samefile(resolved, __file__):
            raise ValueError('os_defpath_binding')
        result.update(safe_argv=argv, os_defpath=os.defpath, resolved_pg_dump=resolved)
        save(directory / 'pg-dump.request.json', (json.dumps(result, indent=2)+'\n').encode())
        child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 env=child_environment)
        result['stage'] = 'pg_dump_native'
        with selectors.DefaultSelector() as poll:
            for name in streams:
                stream = getattr(child, name); os.set_blocking(stream.fileno(), False)
                poll.register(stream, selectors.EVENT_READ, name)
            while poll.get_map():
                if time.monotonic()-clock > 120:
                    raise TimeoutError
                for key, _ in poll.select(.1):
                    raw = os.read(key.fileobj.fileno(), 4096)
                    if not raw:
                        poll.unregister(key.fileobj); key.fileobj.close(); continue
                    streams[key.data].extend(raw)
                    if len(streams[key.data]) >= 65536:
                        raise ValueError('dump_output_limit')
                    os.write(1 if key.data == 'stdout' else 2, raw)
        result['child_exit'] = child.wait(timeout=1)
        result['complete'] = True
    except BaseException as error:
        result['exception_class'] = 'Timeout' if isinstance(error, TimeoutError) else 'OSError' if isinstance(error, OSError) else 'BoundaryError'
    finally:
        if child is not None and child.poll() is None:
            child.terminate()
            try: child.wait(timeout=2)
            except subprocess.TimeoutExpired: child.kill(); child.wait(timeout=1)
        if child is not None:
            result['child_exit'] = child.returncode
        result.update(utc_end=dt.datetime.now(dt.timezone.utc).isoformat(), elapsed_seconds=time.monotonic()-clock)
        try:
            for name, raw in streams.items():
                save(directory / ('pg-dump.'+name+'.raw'), bytes(raw))
                result[name] = {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
            save(directory / 'pg-dump.result.json', (json.dumps(result, indent=2)+'\n').encode())
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try: os.fsync(fd)
            finally: os.close(fd)
        except (OSError, ValueError):
            result['complete'] = False
        for number, handler in previous.items():
            signal.signal(number, handler)
    return result['child_exit'] if result['complete'] and type(result['child_exit']) is int and 0 <= result['child_exit'] <= 255 else 1


if __name__ == '__main__':
    raise SystemExit(main())
