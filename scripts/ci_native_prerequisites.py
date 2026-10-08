"""Concrete hosted Linux prerequisites for the retained 71 native nodes.

No downloads, builds, production DSNs, daemon configuration or mounts. CLI
execution belongs to a separately approved CI attempt, not source preparation.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
PG_BIN = Path('/usr/lib/postgresql/16/bin')
PG_SHARE = Path('/usr/share/postgresql/16')
IMAGE = 'supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b'
TOOL_PATH = '/usr/local/bin:/usr/bin:/bin'
REPORT_BYTES = 16 * 1024
PROBE_SECONDS = 120
ROOT_SECONDS = 120
GROUP_COUNTS = {'root4': 4, 'filesystem7': 7, 'pg9': 9, 'compose7': 7,
                'ordinary_docker2': 2, 'other_device1': 1, 'public_root41': 41}


class Blocked(ValueError):
    """Fixed diagnostics only; never exception/environment/command contents."""


def require(value, code):
    if not value:
        raise Blocked(code)


def groups():
    data = json.loads((ROOT / 'scripts/ci_native_nodeids.json').read_text())
    require({key: len(value) for key, value in data.items()} == GROUP_COUNTS,
            'CF_NODE_MANIFEST')
    nodes = [node for values in data.values() for node in values]
    require(len(nodes) == len(set(nodes)) == 71 and all(
        isinstance(node, str) and node.startswith('tests/') and '\n' not in node
        and '\r' not in node and '\x00' not in node for node in nodes), 'CF_NODE_MANIFEST')
    return data


def source():
    def git(*args):
        return subprocess.check_output(['git', '-c', f'safe.directory={ROOT}',
            *args], cwd=ROOT, text=True, timeout=5).strip()
    require(os.environ.get('GITHUB_ACTIONS') == 'true'
            and os.environ.get('GITHUB_REPOSITORY') == 'justintanghx/CostFlow'
            and os.environ.get('GITHUB_RUN_ATTEMPT') == '1'
            and re.fullmatch('[0-9]+', os.environ.get('GITHUB_RUN_ID', '')),
            'CF_ATTEMPT_REFUSED')
    commit, tree = git('rev-parse', 'HEAD'), git('rev-parse', 'HEAD^{tree}')
    require(commit == os.environ.get('COSTFLOW_CI_SOURCE_COMMIT')
            and not git('status', '--porcelain'), 'CF_SOURCE_BINDING')
    require(not os.environ.get('PYTEST_ADDOPTS', '').strip(), 'CF_NODE_FILTER')
    return {'commit': commit, 'tree': tree, 'attempt': 1}


def clean_env():
    return {'PATH': TOOL_PATH, 'LANG': 'C', 'LC_ALL': 'C',
            'PYTHONDONTWRITEBYTECODE': '1', 'QT_QPA_PLATFORM': 'offscreen'}


def host_checks():
    require(sys.platform == 'linux' and os.geteuid() != 0, 'CF_HOST_IDENTITY')
    tools = {name: shutil.which(name, path=TOOL_PATH)
             for name in ('gcc', 'pwsh', 'zstd', 'docker', 'timeout', 'sudo')}
    require(all(tools.values()), 'CF_HOST_TOOLS')
    require(all((PG_BIN / name).is_file() and os.access(PG_BIN / name, os.X_OK)
                for name in ('initdb', 'postgres', 'psql', 'pg_ctl', 'pg_dump', 'pg_restore')),
            'CF_PG_LOCAL_TOOLS')
    require((PG_SHARE / 'postgres.bki').is_file()
            and (PG_SHARE / 'extension/hstore.control').is_file()
            and (PG_BIN.parent / 'lib/hstore.so').is_file(), 'CF_PG_LOCAL_SHARE')
    require(Path('/proc/self/stat').is_file() and Path('/proc/self/fd').is_dir()
            and hasattr(os, 'memfd_create') and hasattr(os, 'pidfd_open')
            and hasattr(os, 'sched_getaffinity') and os.sched_getaffinity(0),
            'CF_HOST_KERNEL')
    shm = Path('/dev/shm')
    require(shm.is_dir() and not shm.is_symlink()
            and shm.stat().st_dev != Path('/').stat().st_dev
            and os.access(shm, os.W_OK | os.X_OK), 'CF_OTHER_DEVICE')
    require(Path('/var/run/docker.sock').is_socket(), 'CF_DOCKER_ORDINARY')
    return {'uid': os.geteuid(), 'gid': os.getegid(), 'tools': tools,
            'root_device': Path('/').stat().st_dev, 'other_device': shm.stat().st_dev}


def write_report(path, record):
    raw = (json.dumps(record, sort_keys=True) + '\n').encode()
    require(len(raw) <= REPORT_BYTES, 'CF_REPORT_LIMIT')
    require(not path.is_symlink(), 'CF_REPORT_PATH')
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.new')
    with temporary.open('xb') as output:
        output.write(raw)
    temporary.replace(path)


def cleanup_task(task, nonce, commands):
    # Reuse the independently reviewed cancellation/process and literal-file
    # cleanup boundaries, without acquiring or building PostgreSQL sources.
    from scripts import private_postgres_source as pg
    commands.cleanup_processes()
    return pg.cleanup_owned(task, nonce, deadline=commands.deadline)


def pg_probe(commands):
    versions = [commands.run('version_' + name, [str(PG_BIN / name), '--version'],
                            timeout=3, env=clean_env())
                for name in ('postgres', 'psql', 'initdb', 'pg_dump', 'pg_restore')]
    parsed = [re.search(r'\b(16\.[0-9]+)\b', value) for value in versions]
    require(all(parsed) and len({match.group(1) for match in parsed}) == 1,
            'CF_PG_LOCAL_VERSION')
    data, socket = commands.task / 'data', commands.task / 'socket'
    socket.mkdir(mode=0o700)
    commands.run('initdb', [str(PG_BIN / 'initdb'), '-D', str(data), '-L', str(PG_SHARE),
                 '-U', 'postgres', '--no-locale', '--encoding=UTF8', '--auth=trust'],
                 timeout=25, env=clean_env())
    # Existing fixture is Unix-socket-only. No hosted service or supplied DSN.
    commands.run('pg_start', [str(PG_BIN / 'pg_ctl'), '-D', str(data), '-l',
        str(commands.task / 'postgres.log'), '-o', f'-h "" -k {socket} -p 55439 '
        '-c shared_buffers=16MB -c max_connections=8', '-w', '-t', '10', 'start'],
        timeout=15, env=clean_env())
    try:
        result = commands.run('pg_sql', [str(PG_BIN / 'psql'), '-h', str(socket),
            '-p', '55439', '-U', 'postgres', '-d', 'postgres', '-AtX', '-v',
            'ON_ERROR_STOP=1', '-c', "CREATE EXTENSION hstore; SELECT current_setting('server_version_num'), current_setting('listen_addresses');"],
            timeout=5, env=clean_env())
        require(any(re.fullmatch(r'16[0-9]{4}\|', line) for line in result.splitlines()),
                'CF_PG_LOCAL_PROBE')
    finally:
        commands.run('pg_stop', [str(PG_BIN / 'pg_ctl'), '-D', str(data), '-m', 'fast',
                     '-w', '-t', '10', 'stop'], timeout=15, env=clean_env())
    require(not (data / 'postmaster.pid').exists(), 'CF_PG_LOCAL_CLEANUP')
    return {'version': parsed[0].group(1), 'supabase_pg15_image_qualified': False,
            'oci_isolation_qualified': False, 'production_data_used': False}


def compose_probe(commands, docker):
    identity = json.loads(commands.run('image_inspect', [docker, 'image', 'inspect', IMAGE],
                                      timeout=5, env=clean_env()))
    require(len(identity) == 1 and identity[0].get('Architecture') == 'amd64'
            and identity[0].get('Os') == 'linux' and IMAGE in identity[0].get('RepoDigests', [])
            and re.fullmatch(r'sha256:[0-9a-f]{64}', identity[0].get('Id', '')),
            'CF_COMPOSE_CACHE')
    commands.run('compose_version', [docker, 'compose', 'version'], timeout=5, env=clean_env())
    name = 'costflow-ci-tool-probe-' + uuid4().hex
    query = [docker, 'container', 'ls', '--all', '--filter', 'name=^/' + name + '$',
             '--format', '{{.ID}}']
    require(not commands.run('container_before', query, timeout=5, env=clean_env()),
            'CF_COMPOSE_OWNERSHIP')
    created = False
    try:
        commands.run('image_tools', [docker, 'run', '--name', name, '--pull', 'never',
            '--network', 'none', '--read-only', '--cap-drop', 'ALL', '--security-opt',
            'no-new-privileges', '--memory', '64m', '--memory-swap', '64m', '--cpus', '.25',
            '--pids-limit', '16', '--user', f'{os.geteuid()}:{os.getegid()}',
            '--entrypoint', '/usr/bin/timeout', IMAGE, '--signal=TERM', '--kill-after=2s',
            '10s', '/bin/sh', '-c', 'set -eu; /usr/bin/timeout --version; '
            '/usr/bin/test 1 = 1; /bin/true; command -v sleep touch mkdir chmod cat'],
            timeout=15, env=clean_env())
        created = True
    finally:
        # The exact name was proved absent before our attempted creation. Even
        # a failed/timeout docker run must inspect and remove only this name.
        ids = commands.run('container_owned', query, timeout=5, env=clean_env()).splitlines()
        require(len(ids) <= 1, 'CF_COMPOSE_OWNERSHIP')
        if ids:
            info = json.loads(commands.run('container_identity', [docker, 'inspect', ids[0]],
                                          timeout=5, env=clean_env()))[0]
            require(info['Name'] == '/' + name and info['Image'] == identity[0]['Id'],
                    'CF_COMPOSE_OWNERSHIP')
            commands.run('container_remove', [docker, 'rm', '--force', ids[0]],
                         timeout=5, env=clean_env())
        require(not commands.run('container_after', query, timeout=5, env=clean_env()),
                'CF_COMPOSE_CLEANUP')
    require(created, 'CF_COMPOSE_TOOLS')
    return {'image': IMAGE, 'image_id': identity[0]['Id'], 'owned_container_absent': True}


def kernel_and_shim_probe(commands, tools):
    commands.run('kernel', [sys.executable, '-I', '-B', '-c',
        'import os,fcntl; fd=os.memfd_create("cf-native",os.MFD_ALLOW_SEALING); '
        'os.write(fd,b"probe"); seals=fcntl.F_SEAL_SEAL|fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_GROW|fcntl.F_SEAL_WRITE; '
        'fcntl.fcntl(fd,fcntl.F_ADD_SEALS,seals); assert fcntl.fcntl(fd,fcntl.F_GET_SEALS)==seals; '
        'assert os.sched_getaffinity(0); os.close(fd)'], timeout=5, env=clean_env())
    source_file = commands.task / 'shim.c'
    source_file.write_text('int costflow_fixture(void){return 1;}\n')
    commands.run('gcc', [tools['gcc'], '-shared', '-fPIC', '-Wall', '-Werror',
                        str(source_file), '-o', str(commands.task / 'shim.so')],
                 timeout=10, env=clean_env())
    commands.run('pwsh', [tools['pwsh'], '-NoLogo', '-NoProfile', '-NonInteractive',
        '-Command', 'Add-Type "public class CostFlowProbe { public static int Value() {return 1;} }"; '
        'if ([CostFlowProbe]::Value() -ne 1) {exit 2}'], timeout=15, env=clean_env())
    commands.run('zstd', [tools['zstd'], '--version'], timeout=3, env=clean_env())


def prepare(report, *, commands_factory=None, probes=None):
    identity, facts = source(), host_checks()
    require(report.parent == Path(os.environ['RUNNER_TEMP']).resolve()
            and report.name == 'linux-native-prerequisites.json', 'CF_REPORT_PATH')
    from scripts import private_postgres_source as pg
    task = report.parent / ('costflow-native-probe-' + uuid4().hex)
    task.mkdir(mode=0o700)
    nonce = uuid4().hex
    (task / '.owner').write_text(nonce)
    record = {'schema': 'costflow.ci_native_prerequisites.v1', 'source': identity,
              'passed': False, 'uid': facts['uid'], 'gid': facts['gid'], 'cleanup': {'complete': False}}
    commands = (commands_factory or pg.Commands)(task, {})
    commands.deadline = time.monotonic() + PROBE_SECONDS
    commands.work_deadline = commands.deadline - 30
    execute = probes or (lambda c: {
        'pg': pg_probe(c), 'compose': compose_probe(c, facts['tools']['docker']),
        'kernel_shim': kernel_and_shim_probe(c, facts['tools'])})
    try:
        with pg.bounded_execution(commands.work_deadline), pg.bounded_resources():
            record['checks'] = execute(commands)
    except BaseException as error:
        record['code'] = str(error) if isinstance(error, Blocked) else 'CF_NATIVE_PROBE'
    finally:
        try:
            record['cleanup'] = cleanup_task(task, nonce, commands)
        except BaseException:
            record['code'] = 'CF_CLEANUP_INCOMPLETE'
        if time.monotonic() > commands.deadline:
            record['code'] = 'CF_PREFLIGHT_TIMEOUT'
        record['passed'] = 'code' not in record and record['cleanup'].get('complete') is True
        write_report(report, record)
    require(record['passed'], record.get('code', 'CF_NATIVE_PROBE'))
    return record


def fixture_parent(path):
    """External root fixture parent only; production ancestor rules unchanged."""
    require(path.is_absolute() and path == path.resolve() and path.parent == Path('/opt')
            and re.fullmatch(r'costflow-ci-[0-9]+-1-[0-9a-f]{32}', path.name), 'CF_ROOT_FIXTURE')
    for parent in (path, *path.parents):
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0
                and not info.st_mode & 0o022, 'CF_ROOT_FIXTURE')
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', action='store_true')
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        require(args.output.parent == Path(os.environ['RUNNER_TEMP']).resolve()
                and args.output.name == 'linux-native-prerequisites.json', 'CF_REPORT_PATH')
        if args.host and not args.prepare:
            identity, facts = source(), host_checks()
            write_report(args.output, {'schema': 'costflow.ci_native_prerequisites.v1',
                'source': identity, 'passed': False, 'host_checked': True,
                'uid': facts['uid'], 'gid': facts['gid']})
        elif args.prepare and not args.host:
            prepare(args.output)
        else:
            raise Blocked('CF_COMMAND')
        return 0
    except BaseException as error:
        code = str(error) if isinstance(error, Blocked) else 'CF_NATIVE_PREFLIGHT'
        print(code, file=sys.stderr)
        try:
            require(args.output.parent == Path(os.environ['RUNNER_TEMP']).resolve()
                    and args.output.name == 'linux-native-prerequisites.json', 'CF_REPORT_PATH')
            write_report(args.output, {'schema': 'costflow.ci_native_prerequisites.v1',
                'passed': False, 'code': code, 'cleanup': {'complete': False}})
        except BaseException:
            pass
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
