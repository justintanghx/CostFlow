import json
import os
import pathlib
import socket
import subprocess
import time
import uuid

import psycopg

root = pathlib.Path('/workspace/CostFlow-linux-c-e1753a97')
out = pathlib.Path('/workspace/costflow-linux-c-e175-preflight-kl7zqlw1')
image = 'postgres@sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809'
token = uuid.uuid4().hex[:12]
name = 'costflow-linux-c-e175-' + token
docker = ['docker', '--config', str(out / 'docker-client'), '--host', 'unix:///var/run/docker.sock']
env = {k: os.environ[k] for k in ('PATH', 'LANG', 'LC_ALL', 'TZ', 'HOME', 'LD_LIBRARY_PATH') if k in os.environ}
env.update(PYTHONDONTWRITEBYTECODE='1', QT_QPA_PLATFORM='offscreen', COSTFLOW_TEST_POSTGRES_TARGET='shadow',
           DOCKER_HOST='unix:///var/run/docker.sock', DOCKER_CONFIG=str(out / 'docker-client'))
pgpass = out / 'empty-pgpass'
fd = os.open(pgpass, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
os.close(fd)
env['PGPASSFILE'] = str(pgpass)
os.environ['PGPASSFILE'] = str(pgpass)
with socket.socket() as lease:
    lease.bind(('127.0.0.1', 0))
    port = lease.getsockname()[1]
cmd = docker + ['run', '--detach', '--name', name, '--label', 'costflow.task=linux-c-e175',
                '--label', 'costflow.run-id=' + token, '--cpus', '1', '--memory', '2g', '--memory-swap', '2g',
                '--pids-limit', '256', '--publish', f'127.0.0.1:{port}:5432',
                '--env', 'POSTGRES_DB=costflow_shadow', '--env', 'POSTGRES_HOST_AUTH_METHOD=trust', image]
created = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=45, check=True)
cid = created.stdout.decode().strip()
receipt = {'source_commit': 'e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d', 'container_id': cid,
           'container_name': name, 'run_id': token, 'image': image, 'port': port, 'database': 'costflow_shadow',
           'production_connected': False, 'status': 'created_not_prepared'}
(out / 'shadow-created.json').write_text(json.dumps(receipt, indent=2) + '\n')
admin = f'postgresql://postgres@127.0.0.1:{port}/costflow_shadow'
runtime = f'postgresql://costflow_business@127.0.0.1:{port}/costflow_shadow'
identity_raw = subprocess.check_output(docker + ['inspect', '--format', '{{json .}}', cid], env=env, timeout=15)
identity = json.loads(identity_raw)
assert identity['Name'] == '/' + name and identity['Config']['Labels']['costflow.run-id'] == token
bindings = identity['HostConfig']['PortBindings']['5432/tcp']
assert bindings == [{'HostIp': '127.0.0.1', 'HostPort': str(port)}]
deadline = time.monotonic() + 30
while True:
    try:
        connection = psycopg.connect(admin, connect_timeout=2, password='')
        break
    except psycopg.OperationalError:
        if time.monotonic() >= deadline:
            raise RuntimeError('New shadow PostgreSQL did not become ready') from None
        time.sleep(0.5)
with connection:
    version = int(connection.execute('show server_version_num').fetchone()[0])
    assert version == 150008, f'Exact retained version required; observed {version}'
    connection.execute((root / '.devcontainer/init-test-db.sql').read_text())
env.update(COSTFLOW_TEST_POSTGRES_DSN=runtime, COSTFLOW_TEST_POSTGRES_ADMIN_DSN=admin,
           COSTFLOW_CI_SOURCE_COMMIT='e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d')
with (out / 'shadow-prepare.stdout.txt').open('wb') as stdout, (out / 'shadow-prepare.stderr.txt').open('wb') as stderr:
    prepared = subprocess.run(['/workspace/CostFlow-Recovery-venv-95fda64d/bin/python', '-B',
                               'scripts/prepare_ci_postgres.py'], cwd=root, env=env,
                              stdout=stdout, stderr=stderr, timeout=180, check=False)
receipt.update(status='prepared' if prepared.returncode == 0 else 'baseline_failed', postgres_version_num=version,
               baseline_exit_code=prepared.returncode, container_image_id=identity['Image'],
               runtime_dsn=runtime, admin_dsn=admin)
(out / 'shadow-ready.json').write_text(json.dumps(receipt, indent=2) + '\n')
print(json.dumps({'status': receipt['status'], 'version': version, 'port': port,
                  'baseline_exit': prepared.returncode, 'container_id': cid}))
raise SystemExit(prepared.returncode)
