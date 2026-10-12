import contextlib
import importlib.util
import json
import pathlib
import socket
import sys
import time

root = pathlib.Path('/workspace/CostFlow-linux-c-e1753a97')
out = pathlib.Path('/workspace/costflow-linux-c-e175-preflight-kl7zqlw1')
sys.path.insert(0, str(root))
spec = importlib.util.spec_from_file_location('formal_linux_c_partition', root / 'scripts/ci_postgres_partition.py')
partition = importlib.util.module_from_spec(spec)
spec.loader.exec_module(partition)
denied, failures, skips = [], [], []
def no_network(*_a, **_k):
    denied.append('network_denied_during_collection')
    raise RuntimeError('No network during read-only collection')
socket.socket.connect = no_network
socket.socket.connect_ex = no_network
socket.create_connection = no_network
socket.getaddrinfo = no_network
import pytest
started = time.monotonic()
class Evidence:
    def pytest_collectreport(self, report):
        if report.failed:
            failures.append(report.nodeid)
        if report.skipped:
            skips.append(report.nodeid)
    def pytest_sessionfinish(self, session, exitstatus):
        nodes = [item.nodeid for item in session.items]
        selections = {kind: [n for n in nodes if partition.node_platform(n, 'c') == 'linux'
                            and partition.node_partition(n, 'linux', 'c') == kind]
                      for kind in ('server', 'publication')}
        value = {'source_commit': 'e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d',
                 'source_tree': '8ecb5d37db7643e8ae795536a4a84cde1944d805',
                 'exit_code': int(exitstatus), 'all_c_nodeids': nodes,
                 'linux_selected': selections, 'collection_failures': failures,
                 'collection_skips': skips, 'network_denials': denied,
                 'elapsed_seconds': time.monotonic() - started,
                 'executed': False, 'passed': False,
                 'route': 'dummy reserved loopback port; no database initialized or queried'}
        (out / 'collection.json').write_text(json.dumps(value, indent=2) + '\n')
        for kind, selected in selections.items():
            (out / (kind + '-nodeids.txt')).write_text('\n'.join(selected) + '\n')
with (out / 'collection.stdout.txt').open('w') as stdout, (out / 'collection.stderr.txt').open('w') as stderr:
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        result = pytest.main(['--collect-only', '-q', '--strict-markers', '-m',
                              'gate_c and not performance_experiment', '-p', 'no:cacheprovider',
                              '-o', 'addopts='], plugins=[Evidence()])
print(json.dumps({'collection_exit_code': int(result), 'evidence': str(out / 'collection.json')}))
raise SystemExit(int(result))
