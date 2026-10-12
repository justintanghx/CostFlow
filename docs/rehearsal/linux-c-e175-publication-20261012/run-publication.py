import json
import os
import pathlib
import subprocess
import time

root = pathlib.Path('/workspace/CostFlow-linux-c-e1753a97')
out = pathlib.Path('/workspace/costflow-linux-c-e175-preflight-kl7zqlw1')
shadow = json.loads((out / 'shadow-ready.json').read_text())
assert shadow['status'] == 'prepared' and shadow['postgres_version_num'] == 150008
python = pathlib.Path('/workspace/CostFlow-Recovery-venv-95fda64d/bin/python')
env = {k: os.environ[k] for k in ('LANG', 'LC_ALL', 'TZ', 'HOME', 'LD_LIBRARY_PATH') if k in os.environ}
env.update(PATH=str(python.parent)+':/usr/local/bin:/usr/bin:/bin', PYTHONDONTWRITEBYTECODE='1',
           QT_QPA_PLATFORM='offscreen', PYTHONFAULTHANDLER='1', COSTFLOW_TEST_POSTGRES_TARGET='shadow',
           COSTFLOW_TEST_POSTGRES_DSN=shadow['runtime_dsn'], COSTFLOW_TEST_POSTGRES_ADMIN_DSN=shadow['admin_dsn'],
           COSTFLOW_TEST_APPLICATION_PYTHON=str(python), COSTFLOW_CI_SOURCE_COMMIT=shadow['source_commit'],
           DOCKER_HOST='unix:///var/run/docker.sock', DOCKER_CONFIG=str(out/'docker-client'),
           PGPASSFILE=str(out/'empty-pgpass'))
args = [str(python), '-B', 'scripts/ci_postgres_partition.py', '--platform', 'linux', '--lane', 'c',
        '--partition', 'publication', '--output', str(out/'publication')]
started = time.monotonic()
with (out/'publication-driver.stdout.txt').open('wb') as stdout, (out/'publication-driver.stderr.txt').open('wb') as stderr:
    result = subprocess.run(args, cwd=root, env=env, stdout=stdout, stderr=stderr, timeout=35*60, check=False)
value = {'source_commit': shadow['source_commit'], 'partition': 'publication', 'driver_exit': result.returncode,
         'elapsed_seconds': time.monotonic()-started, 'production_route_or_credentials': False,
         'GitHub_Actions_started': False, 'hard_timeout_seconds': 35*60}
(out/'publication-driver.json').write_text(json.dumps(value, indent=2)+'\n')
print(json.dumps(value))
raise SystemExit(result.returncode)
