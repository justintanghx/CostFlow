"""Concrete hosted Linux prerequisites for the retained 71 native nodes.

No dependency downloads, PostgreSQL builds, production DSNs or new mounts. CLI
execution belongs to a separately approved CI attempt, not source preparation.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PG_BIN = Path('/usr/lib/postgresql/16/bin')
PG_SHARE = Path('/usr/share/postgresql/16')
PG_TOOLS = ('initdb', 'postgres', 'psql', 'pg_ctl', 'pg_dump', 'pg_restore',
            'pg_isready', 'createdb', 'pg_dumpall')
IMAGE = 'supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b'
TOOL_PATH = '/usr/local/bin:/usr/bin:/bin'
REPORT_BYTES = 16 * 1024
PROBE_SECONDS = 120
CLEANUP_RESERVE_SECONDS = 30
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
    return {'commit': commit, 'tree': tree, 'attempt': 1,
            'run_id': os.environ['GITHUB_RUN_ID']}


def clean_env():
    return {'PATH': TOOL_PATH, 'LANG': 'C', 'LC_ALL': 'C',
            'PYTHONDONTWRITEBYTECODE': '1', 'QT_QPA_PLATFORM': 'offscreen'}


def host_checks():
    require(sys.platform == 'linux' and os.geteuid() != 0
            and sys.version_info[:3] == (3, 13, 7), 'CF_HOST_IDENTITY')
    tools = {name: shutil.which(name, path=TOOL_PATH)
             for name in ('gcc', 'pwsh', 'zstd', 'docker', 'timeout', 'sudo')}
    require(all(tools.values()), 'CF_HOST_TOOLS')
    require(all((PG_BIN / name).is_file() and os.access(PG_BIN / name, os.X_OK)
                for name in PG_TOOLS),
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


def write_report(path, record, *, deadline=None):
    require(deadline is None or time.monotonic() < deadline, 'CF_REPORT_TIMEOUT')
    raw = (json.dumps(record, sort_keys=True) + '\n').encode()
    require(len(raw) <= REPORT_BYTES, 'CF_REPORT_LIMIT')
    require(not path.is_symlink(), 'CF_REPORT_PATH')
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.new')
    with temporary.open('xb') as output:
        output.write(raw)
    require(deadline is None or time.monotonic() < deadline, 'CF_REPORT_TIMEOUT')
    temporary.replace(path)
    require(deadline is None or time.monotonic() <= deadline, 'CF_REPORT_TIMEOUT')


def owned_directory(resource, task, nonce):
    resource.update(state='created', path=str(task), nonce=nonce)
    info = task.lstat()
    resource.update(uid=info.st_uid, gid=info.st_gid, device=info.st_dev, inode=info.st_ino)


def probe_resource(commands, name):
    if not hasattr(commands, 'native_resources'):
        commands.native_resources = {}
    return commands.native_resources.setdefault(name, {'state': 'not_created'})


def resource_absent(resource):
    return resource['state'] == 'not_created' or resource.get('absent') is True


def process_evidence(commands):
    resource = probe_resource(commands, 'processes')
    registered = [{'pid': proc.pid, 'stage': stage,
                   'start_ticks': commands.birth.get(proc.pid)}
                  for proc, stage in getattr(commands, 'processes', [])]
    detached = [{'pid': pid, 'start_ticks': ticks}
                for pid, ticks in sorted(getattr(commands, 'descendants', {}).items())]
    uncertain = getattr(commands, 'spawn_uncertain', False)
    resource.update(registered=registered, detached=detached, spawn_uncertain=uncertain)
    if registered or detached or uncertain:
        resource['state'] = 'created' if not uncertain else 'creation_uncertain'
    receipt = commands.receipt
    keys = ('owned_processes_absent', 'owned_process_groups_absent',
            'owned_detached_processes_absent')
    resource.update({key: receipt.get(key) is True for key in keys})
    resource['absent'] = not uncertain and all(resource[key] for key in keys)
    if resource['absent'] and resource['state'] != 'not_created':
        resource['state'] = 'absent'


def cleanup_task(task, nonce, commands):
    # Reuse the independently reviewed cancellation/process and literal-file
    # cleanup boundaries, without acquiring or building PostgreSQL sources.
    from scripts import private_postgres_source as pg
    resources = getattr(commands, 'native_resources', None)
    try:
        commands.cleanup_processes()
    finally:
        if resources is not None:
            process_evidence(commands)
    if resources is not None:
        # Keep the task's owner and command evidence if any external resource
        # remains unproven. Its only identity record must survive write failure.
        require(all(resource_absent(resources[name]) for name in ('docker', 'other_device')),
                'CF_CLEANUP_INCOMPLETE')
    for key in ('owned_processes_absent', 'owned_process_groups_absent',
                'owned_detached_processes_absent'):
        require(commands.receipt.get(key) is True, 'CF_CLEANUP_INCOMPLETE')
    result = pg.cleanup_owned(task, nonce, deadline=commands.deadline)
    for key in ('owned_processes_absent', 'owned_process_groups_absent',
                'owned_detached_processes_absent'):
        result[key] = True
    return result


@contextlib.contextmanager
def cleanup_budget(commands):
    """Registered PG/container teardown uses the existing total deadline."""
    from scripts import private_postgres_source as pg
    previous = commands.work_deadline
    with pg.defer_cancellation():
        commands.work_deadline = commands.deadline
        try:
            require(time.monotonic() < commands.deadline, 'CF_CLEANUP_TIMEOUT')
            yield
        finally:
            commands.work_deadline = previous


def pg_probe(commands):
    versions = [commands.run('version_' + name, [str(PG_BIN / name), '--version'],
                            timeout=3, env=clean_env())
                for name in PG_TOOLS]
    parsed = [re.search(r'\b(16\.[0-9]+)\b', value) for value in versions]
    require(all(parsed) and len({match.group(1) for match in parsed}) == 1,
            'CF_PG_LOCAL_VERSION')
    data, socket = commands.task / 'data', commands.task / 'socket'
    socket.mkdir(mode=0o700)
    commands.run('initdb', [str(PG_BIN / 'initdb'), '-D', str(data), '-L', str(PG_SHARE),
                 '-U', 'postgres', '--no-locale', '--encoding=UTF8', '--auth=trust'],
                 timeout=25, env=clean_env())
    # Existing fixture is Unix-socket-only. No hosted service or supplied DSN.
    try:
        commands.run('pg_start', [str(PG_BIN / 'pg_ctl'), '-D', str(data), '-l',
            str(commands.task / 'postgres.log'), '-o', f'-h "" -k {socket} -p 55439 '
            '-c shared_buffers=16MB -c max_connections=8', '-w', '-t', '10', 'start'],
            timeout=15, env=clean_env())
        result = commands.run('pg_sql', [str(PG_BIN / 'psql'), '-h', str(socket),
            '-p', '55439', '-U', 'postgres', '-d', 'postgres', '-AtX', '-v',
            'ON_ERROR_STOP=1', '-c', "CREATE EXTENSION hstore; CREATE TABLE cf_native_probe(id integer); INSERT INTO cf_native_probe VALUES (1); SELECT current_setting('server_version_num'), current_setting('listen_addresses');"],
            timeout=5, env=clean_env())
        require(any(re.fullmatch(r'16[0-9]{4}\|', line) for line in result.splitlines()),
                'CF_PG_LOCAL_PROBE')
        dump = commands.task / 'probe.dump'
        commands.run('pg_dump', [str(PG_BIN / 'pg_dump'), '-h', str(socket), '-p', '55439',
                     '-U', 'postgres', '-d', 'postgres', '-Fc', '-f', str(dump)],
                     timeout=5, env=clean_env())
        require(dump.is_file() and dump.stat().st_size <= 1024 * 1024,
                'CF_PG_DUMP_LIST')
        with dump.open('rb') as archive:
            require(archive.read(5) == b'PGDMP', 'CF_PG_DUMP_LIST')
        listing = commands.run('pg_list', [str(PG_BIN / 'pg_restore'), '--list', str(dump)],
                               timeout=5, env=clean_env())
        require(' TABLE public cf_native_probe postgres' in listing, 'CF_PG_DUMP_LIST')
    finally:
        with cleanup_budget(commands):
            commands.run('pg_stop', [str(PG_BIN / 'pg_ctl'), '-D', str(data), '-m', 'fast',
                         '-w', '-t', '10', 'stop'], timeout=15, env=clean_env())
    require(not (data / 'postmaster.pid').exists(), 'CF_PG_LOCAL_CLEANUP')
    return {'version': parsed[0].group(1), 'dump_list_smoke_passed': True,
            'supabase_pg15_image_qualified': False,
            'oci_isolation_qualified': False, 'production_data_used': False}


def compose_config_probe(commands, docker, environment):
    """Keep syntax inspection separate from resolved, raw env-file rendering."""
    raw_env = commands.task / 'compose.raw.env'
    raw_env.write_text("CF_RAW='$CF_MUST_STAY_LITERAL'\n")
    compose = commands.task / 'compose.json'
    compose.write_text(json.dumps({'services': {'probe': {'image': IMAGE,
        'env_file': [{'path': str(raw_env), 'required': True, 'format': 'raw'}],
        'command': ['/bin/true']}}}))
    base = [docker, 'compose', '--env-file', '/dev/null', '-f', str(compose),
            '--profile', '*', 'config', '--format', 'json']
    evidence = {}
    for stage, flags in (('compose_parser', ['--no-interpolate', '--no-env-resolution']),
                         ('compose_raw', [])):
        output = commands.task / (stage + '-' + uuid4().hex + '.json')
        diagnostic = {'probe': 'compose', 'substage': stage, 'returncode': None,
                      'timeout': None, 'exception_type': None, 'bytes': 0, 'sha256': None,
                      'has_environment': False, 'has_CF_RAW': False, 'sentinel_match': False}
        code = 'CF_COMPOSE_CONFIG_FILE'
        try:
            output.touch(mode=0o600, exist_ok=False)
            code = 'CF_COMPOSE_CONFIG_COMMAND'
            # Commands merges stdout/stderr. Compose's dedicated output file
            # keeps warnings out of the JSON without changing other callers.
            commands.run(stage, [*base, *flags, '--output', str(output)], timeout=5, env=environment)
            diagnostic.update(returncode=0, timeout=False)
            code = 'CF_COMPOSE_CONFIG_FILE'
            info = output.lstat()
            diagnostic['bytes'] = info.st_size
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                    and info.st_size <= REPORT_BYTES, code)
            with output.open('rb') as stream:
                raw = stream.read(REPORT_BYTES + 1)
            require(len(raw) <= REPORT_BYTES, code)
            diagnostic.update(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
            code = 'CF_COMPOSE_CONFIG_JSON'
            model = json.loads(raw)
            services = model.get('services', {}) if isinstance(model, dict) else {}
            probe = services.get('probe', {}) if isinstance(services, dict) else {}
            require(isinstance(probe, dict), code)
            values = probe.get('environment')
            diagnostic['has_environment'] = isinstance(values, dict)
            diagnostic['has_CF_RAW'] = isinstance(values, dict) and 'CF_RAW' in values
            # v2.38.2 config escapes each literal dollar for rendered Compose
            # output. Compare this fixed sentinel exactly; never normalize it.
            diagnostic['sentinel_match'] = (isinstance(values, dict)
                and values.get('CF_RAW') == "'$$CF_MUST_STAY_LITERAL'")
            if stage == 'compose_parser':
                code = 'CF_COMPOSE_PARSER'
                files = probe.get('env_file')
                require(isinstance(files, list) and len(files) == 1
                        and isinstance(files[0], dict) and files[0].get('format') == 'raw', code)
            else:
                code = 'CF_COMPOSE_RAW_ENV'
                require(diagnostic['sentinel_match'], code)
        except BaseException as error:
            diagnostic.update(code=code, exception_type=safe_exception_type(error))
            if isinstance(error, subprocess.TimeoutExpired):
                diagnostic['timeout'] = True
            receipt = getattr(commands, 'receipt', {})
            for row in reversed(receipt.get('commands', [])):
                if row.get('stage') == stage and type(row.get('returncode')) is int:
                    diagnostic['returncode'] = row['returncode']
                    break
            for proc, name in reversed(getattr(commands, 'processes', [])):
                if name == stage and type(proc.returncode) is int:
                    diagnostic['returncode'] = proc.returncode
                    break
            # The shared executor intentionally combines timeout/interruption.
            # Keep that status unknown rather than inventing a timeout result.
            if diagnostic['returncode'] is not None and str(error) == stage + ':command_failed':
                diagnostic['timeout'] = False
            commands.native_diagnostic = diagnostic
            if hasattr(commands, 'record_native_failure'):
                commands.record_native_failure(error)
            raise
        evidence[stage] = diagnostic
    return evidence


def safe_exception_type(error):
    name = type(error).__name__
    return name if name in {'Blocked', 'JSONDecodeError', 'OSError', 'FileNotFoundError',
        'PermissionError', 'TimeoutExpired', 'KeyboardInterrupt', 'RuntimeError',
        'ValueError', 'TypeError', 'KeyError'} else 'OtherError'


def compose_probe(commands, docker):
    config = commands.task / 'docker-config'
    config.mkdir(mode=0o700)
    environment = {**clean_env(), 'DOCKER_HOST': 'unix:///var/run/docker.sock',
                   'DOCKER_CONFIG': str(config)}
    identity = json.loads(commands.run('image_inspect', [docker, 'image', 'inspect', IMAGE],
                                      timeout=5, env=environment))
    require(len(identity) == 1 and identity[0].get('Architecture') == 'amd64'
            and identity[0].get('Os') == 'linux' and IMAGE in identity[0].get('RepoDigests', [])
            and re.fullmatch(r'sha256:[0-9a-f]{64}', identity[0].get('Id', '')),
            'CF_COMPOSE_CACHE')
    commands.run('compose_version', [docker, 'compose', 'version'], timeout=5, env=environment)
    config_evidence = compose_config_probe(commands, docker, environment)
    name = 'costflow-ci-tool-probe-' + uuid4().hex
    query = [docker, 'container', 'ls', '--all', '--filter', 'name=^/' + name + '$',
             '--format', '{{.ID}}']
    require(not commands.run('container_before', query, timeout=5, env=environment),
            'CF_COMPOSE_OWNERSHIP')
    resource = probe_resource(commands, 'docker')
    resource.update(state='creation_attempted', name=name, image_id=identity[0]['Id'],
                    before_absent=True)
    if hasattr(commands, 'persist_native_resources'):
        commands.persist_native_resources()
    created = False
    failure = None
    try:
        commands.run('image_tools', [docker, 'run', '--name', name, '--pull', 'never',
            '--network', 'none', '--read-only', '--cap-drop', 'ALL', '--security-opt',
            'no-new-privileges', '--memory', '64m', '--memory-swap', '64m', '--cpus', '.25',
            '--pids-limit', '16', '--user', f'{os.geteuid()}:{os.getegid()}',
            '--entrypoint', '/usr/bin/timeout', IMAGE, '--signal=TERM', '--kill-after=2s',
            '10s', '/bin/sh', '-c', 'set -eu; /usr/bin/timeout --version; '
            '/usr/bin/test 1 = 1; /bin/true; command -v sleep touch mkdir chmod cat'],
            timeout=15, env=environment)
        created = True
        resource['state'] = 'created'
    except BaseException as error:
        failure = error
        resource['probe_code'] = 'CF_COMPOSE_TOOLS'
        if hasattr(commands, 'record_native_failure'):
            commands.record_native_failure(error)
        raise
    finally:
        # The exact name was proved absent before our attempted creation. Even
        # a failed/timeout docker run must inspect and remove only this name.
        try:
            with cleanup_budget(commands):
                ids = commands.run('container_owned', query, timeout=5, env=environment).splitlines()
                require(len(ids) <= 1, 'CF_COMPOSE_OWNERSHIP')
                if ids:
                    resource.update(state='created', id=ids[0])
                    info = json.loads(commands.run('container_identity', [docker, 'inspect', ids[0]],
                                                  timeout=5, env=environment))[0]
                    require(info['Name'] == '/' + name and info['Image'] == identity[0]['Id'],
                            'CF_COMPOSE_OWNERSHIP')
                    resource['identity_verified'] = True
                    if hasattr(commands, 'persist_native_resources'):
                        commands.persist_native_resources()
                    commands.run('container_remove', [docker, 'rm', '--force', ids[0]],
                                 timeout=5, env=environment)
                    resource['remove_succeeded'] = True
                require(not commands.run('container_after', query, timeout=5, env=environment),
                        'CF_COMPOSE_CLEANUP')
                resource.update(state='absent', absent=True)
        except BaseException:
            resource['cleanup_code'] = 'CF_COMPOSE_CLEANUP'
            if failure is None:
                raise
    require(created, 'CF_COMPOSE_TOOLS')
    return {'image': IMAGE, 'image_id': identity[0]['Id'], 'owned_container_absent': True,
            'parser_flags_and_raw_env_passed': True, 'config': config_evidence}


def kernel_and_shim_probe(commands, tools):
    commands.run('kernel', [sys.executable, '-I', '-B', '-c',
        'import os,fcntl; fd=os.memfd_create("cf-native",os.MFD_ALLOW_SEALING); '
        'os.write(fd,b"probe"); seals=fcntl.F_SEAL_SEAL|fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_GROW|fcntl.F_SEAL_WRITE; '
        'fcntl.fcntl(fd,fcntl.F_ADD_SEALS,seals); assert fcntl.fcntl(fd,fcntl.F_GET_SEALS)==seals; '
        'os.lseek(fd,0,0); assert os.read(fd,5)==b"probe"; '
        'cpus=sorted(os.sched_getaffinity(0)); os.sched_setaffinity(0,cpus[:1]); '
        'assert os.sched_getaffinity(0)==set(cpus[:1]); os.close(fd)'], timeout=5, env=clean_env())
    source_file = commands.task / 'shim.c'
    source_file.write_text('int costflow_fixture(void){return 1;}\n')
    commands.run('gcc', [tools['gcc'], '-shared', '-fPIC', '-Wall', '-Werror',
                        str(source_file), '-o', str(commands.task / 'shim.so')],
                 timeout=10, env=clean_env())
    library = str(commands.task / 'shim.so')
    require(not any(char in library for char in "'\n\r"), 'CF_SHIM_PATH')
    code = 'using System.Runtime.InteropServices; public class CostFlowProbe { '
    code += f'[DllImport({json.dumps(library)}, EntryPoint="costflow_fixture")] '
    code += 'public static extern int Value(); }'
    commands.run('pwsh', [tools['pwsh'], '-NoLogo', '-NoProfile', '-NonInteractive',
        '-Command', "Add-Type -TypeDefinition '" + code + "'; "
        'if ([CostFlowProbe]::Value() -ne 1) {exit 2}'], timeout=15, env=clean_env())
    commands.run('zstd', [tools['zstd'], '--version'], timeout=3, env=clean_env())
    payload = commands.task / 'zstd.payload'
    compressed, restored = commands.task / 'zstd.payload.zst', commands.task / 'zstd.restored'
    payload.write_bytes(b'bounded CostFlow native roundtrip\n' * 4)
    commands.run('zstd_compress', [tools['zstd'], '-q', str(payload), '-o', str(compressed)],
                 timeout=3, env=clean_env())
    commands.run('zstd_decompress', [tools['zstd'], '-dq', str(compressed), '-o', str(restored)],
                 timeout=3, env=clean_env())
    require(restored.is_file() and restored.stat().st_size == payload.stat().st_size
            and restored.read_bytes() == payload.read_bytes(), 'CF_ZSTD_ROUNDTRIP')
    return {'shim_loaded_in_pwsh': True, 'memfd_seal_readback': True,
            'child_affinity_set_readback': True, 'zstd_roundtrip': True}


def new_other_fixture(*, resource=None, persist=None):
    require(os.geteuid() != 0 and Path('/dev/shm').stat().st_dev != Path('/').stat().st_dev,
            'CF_OTHER_DEVICE')
    task = Path('/dev/shm') / ('costflow-ci-other-' + uuid4().hex)
    nonce = uuid4().hex
    task.mkdir(mode=0o700)
    if resource is not None:
        owned_directory(resource, task, nonce)
    if persist is not None:
        persist()
    (task / '.owner').write_text(nonce)
    return task, nonce


def other_device_probe(commands):
    from scripts import private_postgres_source as pg
    resource = probe_resource(commands, 'other_device')
    task, nonce = new_other_fixture(resource=resource,
                                    persist=getattr(commands, 'persist_native_resources', None))
    failure = None
    try:
        payload = task / 'payload'
        with payload.open('xb') as output:
            output.write(b'actual other-device fixture')
        require(payload.read_bytes() == b'actual other-device fixture'
                and payload.stat().st_dev != Path('/').stat().st_dev, 'CF_OTHER_DEVICE')
        return {'device': payload.stat().st_dev, 'root_device': Path('/').stat().st_dev}
    except BaseException as error:
        failure = error
        resource['probe_code'] = 'CF_OTHER_DEVICE'
        if hasattr(commands, 'record_native_failure'):
            commands.record_native_failure(error)
        raise
    finally:
        try:
            with cleanup_budget(commands):
                result = pg.cleanup_owned(task, nonce, deadline=min(commands.deadline, time.monotonic() + 5))
                resource['evidence'] = result
                require(result.get('complete') is True and result.get('task_absent') is True,
                        'CF_OTHER_DEVICE_CLEANUP')
                resource.update(state='absent', absent=True)
        except BaseException:
            resource['cleanup_code'] = 'CF_OTHER_DEVICE_CLEANUP'
            if failure is None:
                raise


def prepare(report, *, commands_factory=None, probes=None):
    deadline = time.monotonic() + PROBE_SECONDS
    identity, facts = source(), host_checks()
    require(report.parent == Path(os.environ['RUNNER_TEMP']).resolve()
            and report.name == 'linux-native-prerequisites.json', 'CF_REPORT_PATH')
    from scripts import private_postgres_source as pg
    task = report.parent / ('costflow-native-probe-' + uuid4().hex)
    nonce = uuid4().hex
    resources = {name: {'state': 'not_created'}
                 for name in ('task', 'processes', 'docker', 'other_device')}
    record = {'schema': 'costflow.ci_native_prerequisites.v1', 'source': identity,
              'passed': False, 'uid': facts['uid'], 'gid': facts['gid'],
              'cancellation': {'requested': False, 'signals': []},
              'cleanup': {'complete': False, 'resources': resources}}
    commands = (commands_factory or pg.Commands)(task, {})
    commands.native_resources = resources
    commands.deadline = deadline
    commands.work_deadline = commands.deadline - CLEANUP_RESERVE_SECONDS
    persisted = False
    stage = 'work'
    active_probe = 'controlled' if probes is not None else 'work'
    pending = report.with_suffix('.pending')
    # Match the existing receipt write-ahead guard: an earlier green snapshot
    # cannot qualify if a late write/deadline/cancellation prevents completion.
    try:
        pending.touch(mode=0o600, exist_ok=False)
    except OSError:
        failure = Blocked('CF_FINALIZATION_INCOMPLETE')
        failure.recorded_report = report
        raise failure from None

    def persist_resources():
        # The same failure report is the durable identity record before any
        # external deletion can remove that resource's local owner evidence.
        process_evidence(commands)
        write_report(report, record, deadline=commands.deadline)
    commands.persist_native_resources = persist_resources

    def failed(error):
        code = str(error) if isinstance(error, Blocked) else 'CF_NATIVE_PROBE'
        if isinstance(error, pg.Blocked) and str(error) in ('runtime:deadline', 'runtime:interrupted'):
            code = 'CF_PREFLIGHT_TIMEOUT' if str(error) == 'runtime:deadline' else 'CF_CANCELLED'
            record['cancellation']['requested'] = True
            record['cancellation'].setdefault('stage', stage)
        record.setdefault('code', code)
        record.setdefault('failure_diagnostic', getattr(commands, 'native_diagnostic', None) or {
            'probe': active_probe, 'substage': stage, 'code': code,
            'exception_type': safe_exception_type(error), 'returncode': None,
            'timeout': True if code == 'CF_PREFLIGHT_TIMEOUT' else None})
        record['passed'] = False
    commands.record_native_failure = failed

    def cancelled(signum):
        cancellation = record['cancellation']
        name = signal.Signals(signum).name
        changed = name not in cancellation['signals']
        if changed:
            cancellation['signals'].append(name)
        cancellation.setdefault('stage', stage)
        cancellation['requested'] = True
        record.setdefault('code', 'CF_PREFLIGHT_TIMEOUT' if signum == signal.SIGALRM else 'CF_CANCELLED')
        record['passed'] = False
        # The observer runs before delivery, including signals received during
        # report writing. Save that late failure without repeating cleanup.
        if persisted and changed:
            write_report(report, record, deadline=commands.deadline)

    def execute():
        nonlocal active_probe
        record['checks'] = {}
        for name, probe in (('pg', pg_probe),
                            ('compose', lambda c: compose_probe(c, facts['tools']['docker'])),
                            ('kernel_shim', lambda c: kernel_and_shim_probe(c, facts['tools'])),
                            ('other_device', other_device_probe)):
            active_probe = name
            record['checks'][name] = probe(commands)

    try:
        # Keep the handlers installed until final evidence has been saved.
        with pg.bounded_execution(commands.work_deadline):
            interrupt = signal.getsignal(signal.SIGTERM)
            def interrupted(signum, frame):
                cancelled(signum)
                interrupt(signum, frame)
            for sig in pg.CANCEL_SIGNALS:
                signal.signal(sig, interrupted)
            try:
                with pg.bounded_resources():
                    task.mkdir(mode=0o700)
                    owned_directory(resources['task'], task, nonce)
                    (task / '.owner').write_text(nonce)
                    if probes is None:
                        execute()
                    else:
                        record['checks'] = probes(commands)
            except BaseException as error:
                failed(error)
            finally:
                # One absolute finalization budget includes process/file
                # cleanup, cancellation evidence and atomic report writes.
                with pg.defer_cancellation(on_cancel=cancelled):
                    signal.setitimer(signal.ITIMER_REAL, 0)
                    while signal.sigtimedwait({signal.SIGALRM}, 0) is not None:
                        record.setdefault('code', 'CF_PREFLIGHT_TIMEOUT')
                    remaining = commands.deadline - time.monotonic()
                    if remaining > 0:
                        signal.setitimer(signal.ITIMER_REAL, remaining)
                    stage = 'cleanup'
                    try:
                        result = cleanup_task(task, nonce, commands)
                        resources['task']['evidence'] = result
                        require(result.get('complete') is True and result.get('task_absent') is True,
                                'CF_CLEANUP_INCOMPLETE')
                        resources['task'].update(state='absent', absent=True)
                    except BaseException:
                        record.setdefault('code', 'CF_CLEANUP_INCOMPLETE')
                        record['cleanup_code'] = 'CF_CLEANUP_INCOMPLETE'
                        resources['task']['preserved'] = True
                    record['cleanup']['complete'] = all(resource_absent(value) for value in resources.values())
                    if time.monotonic() >= commands.deadline:
                        record.setdefault('code', 'CF_PREFLIGHT_TIMEOUT')
                        record['deadline_exceeded'] = True
                    for sig in sorted(signal.sigpending().intersection(pg.CANCEL_SIGNALS)):
                        cancelled(sig)
                    record['passed'] = 'code' not in record and record['cleanup']['complete']
                    stage = 'report'
                    write_report(report, record, deadline=commands.deadline)
                    persisted = True
    except BaseException as error:
        # Expected deferred cancellation already has its full failed report.
        # Never let main replace it with its preflight-only fallback.
        failed(error)
        if not persisted:
            record.setdefault('report_code', 'CF_REPORT_WRITE')
        failure = Blocked(record.get('code', 'CF_NATIVE_PROBE'))
        failure.recorded_report = report
        raise failure from None
    if not record['passed']:
        error = Blocked(record.get('code', 'CF_NATIVE_PROBE'))
        error.recorded_report = report
        raise error
    try:
        require(time.monotonic() < commands.deadline, 'CF_PREFLIGHT_TIMEOUT')
        pending.unlink()
    except BaseException as error:
        failure = Blocked(str(error) if isinstance(error, Blocked) else 'CF_FINALIZATION_INCOMPLETE')
        failure.recorded_report = report
        raise failure from None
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


def root_command(output):
    """Only the fixed root11 entrypoint, serial and intrinsically bounded."""
    env = clean_env()
    for name in ('GITHUB_ACTIONS', 'GITHUB_REPOSITORY', 'GITHUB_RUN_ID',
                 'GITHUB_RUN_ATTEMPT', 'COSTFLOW_CI_SOURCE_COMMIT', 'RUNNER_TEMP'):
        env[name] = os.environ[name]
    app = Path(os.environ['COSTFLOW_TEST_APPLICATION_PYTHON'])
    require(app == Path(os.environ['RUNNER_TEMP']) / 'costflow-ci-app/bin/python'
            and app.is_file(), 'CF_ROOT_APPLICATION')
    return ['/usr/bin/sudo', '-n', '--', '/usr/bin/timeout', '--signal=TERM',
            '--kill-after=5s', str(ROOT_SECONDS) + 's', '/usr/bin/env', '-i',
            *[name + '=' + value for name, value in sorted(env.items())], str(app),
            '-I', '-B', str(ROOT / 'scripts/ci_native_prerequisites.py'),
            '--root-run', '--output', str(output)]


def new_root_fixture():
    require(os.geteuid() == 0 and os.getegid() == 0, 'CF_ROOT_IDENTITY')
    task = Path('/opt') / ('costflow-ci-' + os.environ['GITHUB_RUN_ID'] + '-1-' + uuid4().hex)
    task.mkdir(mode=0o700)
    fixture_parent(task)
    nonce = uuid4().hex
    (task / '.owner').write_text(nonce)
    return task, nonce


def root_pytest(output, task, selected):
    # This is already one fresh, serial root process. No xdist, SDK, DSNs,
    # Docker, PostgreSQL or credential environment reaches these eleven tests.
    import tempfile

    import pytest
    tempfile.tempdir = str(task)
    os.environ['COSTFLOW_TEST_NATIVE_FIXTURE_PARENT'] = str(task)
    selection = output / 'root-selected-nodeids.txt'
    selection.write_text('\n'.join(selected) + '\n')
    with (output / 'root.pytest.stdout.txt').open('x') as stdout, (
            output / 'root.pytest.stderr.txt').open('x') as stderr:
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            return int(pytest.main(['-q', '--strict-markers', '-o', 'addopts=',
                '-p', 'no:cacheprovider', '-m', 'gate_a and not performance_experiment',
                '@' + str(selection), '--basetemp=' + str(task / 'pytest'),
                '--junitxml=' + str(output / 'root.junit.xml')]))


def root_run(output):
    from scripts import private_postgres_source as pg
    identity = source()
    require(output == output.resolve()
            and output.relative_to(Path(os.environ['RUNNER_TEMP']).resolve()).parts
                == ('costflow-lane-a-linux', 'lane-a')
            and output.is_dir() and output.stat().st_uid != 0, 'CF_ROOT_OUTPUT')
    caller = (output.stat().st_uid, output.stat().st_gid)
    selected = sorted(groups()['root4'] + groups()['filesystem7'])
    result = {'source': identity, 'selected_nodeids': selected, 'passed': False,
              'exit_code': 2, 'cleanup': {'complete': False}, 'uid': os.geteuid()}
    task, nonce = new_root_fixture()
    commands = pg.Commands(task, {})
    commands.deadline = time.monotonic() + ROOT_SECONDS
    commands.work_deadline = commands.deadline - 30
    try:
        with pg.bounded_execution(commands.work_deadline), pg.bounded_resources():
            result['exit_code'] = root_pytest(output, task, selected)
    except BaseException:
        result['code'] = 'CF_ROOT_EXECUTION'
    finally:
        try:
            result['cleanup'] = cleanup_task(task, nonce, commands)
        except BaseException:
            result['code'] = 'CF_ROOT_CLEANUP'
        result['passed'] = result['exit_code'] == 0 and 'code' not in result and (
            result['cleanup'].get('complete') is True and time.monotonic() <= commands.deadline)
        write_report(output / 'root-execution.json', result)
        # Only the exact files created by this entrypoint change ownership.
        for name in ('root-selected-nodeids.txt', 'root.pytest.stdout.txt',
                     'root.pytest.stderr.txt', 'root.junit.xml', 'root-execution.json'):
            path = output / name
            if path.exists():
                require(path.is_file() and not path.is_symlink(), 'CF_ROOT_OUTPUT')
                os.chown(path, *caller)
    return result


def prepared():
    identity = source()
    path = Path(os.environ['RUNNER_TEMP']).resolve() / 'linux-native-prerequisites.json'
    pending = path.with_suffix('.pending')
    require(not pending.exists() and not pending.is_symlink()
            and path.is_file() and not path.is_symlink() and path.stat().st_size <= REPORT_BYTES,
            'CF_PREFLIGHT_REQUIRED')
    report = json.loads(path.read_text())
    require(report.get('passed') is True and report.get('source') == identity
            and report.get('uid') == os.geteuid() != 0
            and report.get('cleanup', {}).get('complete') is True
            and not pending.exists() and not pending.is_symlink(), 'CF_PREFLIGHT_REQUIRED')
    return identity


def run_slices(repo, output, selected, pytest_args, *, execute):
    """Three concrete contexts, still one original exact Linux A receipt."""
    from scripts import private_postgres_source as pg
    manifest = groups()
    root = sorted(manifest['root4'] + manifest['filesystem7'])
    other = manifest['other_device1']
    mandatory = {node for nodes in manifest.values() for node in nodes}
    require(mandatory <= set(selected) and len(selected) == len(set(selected)), 'CF_NODE_UNION')
    identity = prepared()
    ordinary = sorted(set(selected) - set(root) - set(other))
    require(ordinary and len(ordinary) + len(other) + len(root) == len(selected), 'CF_NODE_UNION')
    shards, stdout, stderr, commands, junits = [], [], [], [], []
    cleanup_complete = True
    for label, nodes in (('ordinary', ordinary), ('other-device', other), ('root', root)):
        junit = output / (label + '.junit.xml')
        task = nonce = None
        command = []
        try:
            if label == 'root':
                command = root_command(output)
                completed = execute(command, repo, timeout=ROOT_SECONDS + 15, env=clean_env())
                execution = json.loads((output / 'root-execution.json').read_text())
                require(execution.get('source') == identity and execution.get('uid') == 0
                        and execution.get('selected_nodeids') == root, 'CF_ROOT_RECEIPT')
                cleanup_complete &= execution.get('cleanup', {}).get('complete') is True
                if execution.get('passed') is not True and completed.returncode == 0:
                    completed = subprocess.CompletedProcess(command, 2, '', 'CF_ROOT_RECEIPT')
                junit = output / 'root.junit.xml'
                stdout.append((output / 'root.pytest.stdout.txt').read_text())
                stderr.append((output / 'root.pytest.stderr.txt').read_text())
            else:
                selection = output / (label + '-selected-nodeids.txt')
                selection.write_text('\n'.join(nodes) + '\n')
                arguments = list(pytest_args)
                if label == 'other-device':
                    task, nonce = new_other_fixture()
                    arguments = ['--strict-markers', '-m', 'gate_a and not performance_experiment',
                                 '--basetemp=' + str(task / 'pytest')]
                command = [sys.executable, '-m', 'pytest', '-q', *arguments,
                           '@' + str(selection), '--junitxml=' + str(junit)]
                if label == 'other-device':
                    command = ['/usr/bin/timeout', '--signal=TERM', '--kill-after=5s', '120s', *command]
                completed = execute(command, repo, **({'timeout': 135} if task else {}))
        except BaseException:
            completed = subprocess.CompletedProcess(command, 2, '', 'CF_SLICE_EXECUTION')
            if label == 'root':
                cleanup_complete = False
        finally:
            if task is not None:
                try:
                    pg.cleanup_owned(task, nonce, deadline=time.monotonic() + 5)
                except BaseException:
                    cleanup_complete = False
        commands.append(command)
        stdout.append(completed.stdout)
        stderr.append(completed.stderr)
        shards.append({'context': label, 'exit_code': completed.returncode,
                       'selected_parent_nodes': len(nodes)})
        if junit.is_file() and not junit.is_symlink():
            junits.append(junit)
        if completed.returncode or not cleanup_complete:
            break
    return {'commands': commands, 'shards': shards, 'stdout': stdout, 'stderr': stderr,
            'junits': junits, 'cleanup_complete': cleanup_complete,
            'exit_code': next((s['exit_code'] for s in shards if s['exit_code']),
                              0 if cleanup_complete and len(junits) == 3 else 2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', action='store_true')
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--root-run', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.root_run and not args.host and not args.prepare:
            return 0 if root_run(args.output)['passed'] else 2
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
        if getattr(error, 'recorded_report', None) == args.output:
            return 2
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
