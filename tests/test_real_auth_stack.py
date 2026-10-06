"""Adapter contracts: fake Docker/HTTP/SQL, never provider acceptance.

Owned native fixtures test POSIX process/socket cleanup and raw TCP forwarding
without starting an API or provider. Container/image operations use the fake below.
"""
import errno
import hashlib
import json
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from scripts import real_auth_rehearsal as contract
from scripts import real_auth_stack as adapter


def approved_manifest():
    value = json.loads(contract.MANIFEST.read_text())
    for name, image in value['images'].items():
        if name != 'postgres':
            image['digest'] = 'sha256:' + hashlib.sha256(name.encode()).hexdigest()
    value['approved_image_digests'] = {name: image['digest'] for name, image in value['images'].items()}
    value['approved_runtime_source'] = {'commit': 'a' * 40, 'tree': 'b' * 40,
                                       'lock_manifest_sha256': adapter.LOCK_MANIFEST_SHA}
    value['images']['postgres']['auth_stack_compatibility'] = 'verified'
    return value


def test_digest_approval_and_compatibility_gates():
    value = approved_manifest()
    assert adapter.manifest_blockers(value) == []
    value['images']['postgres']['auth_stack_compatibility'] = 'unverified'
    assert adapter.manifest_blockers(value) == ['postgres:auth_stack_compatibility']
    assert adapter.manifest_blockers(value, compatibility_probe=True) == ['postgres:compatibility_probe_approval']
    value['compatibility_probe_approved'] = True
    assert adapter.manifest_blockers(value, compatibility_probe=True) == []
    value['approved_image_digests'].pop('kong')
    assert 'kong:digest_approval' in adapter.manifest_blockers(value, compatibility_probe=True)


@pytest.mark.parametrize('field,value,blocker', [
    ('platform', 'linux/arm64', 'platform'),
    ('approved_runtime_source', {}, 'source:exact_reviewed_identity'),
    ('runtime_adapter', 'unreviewed', 'runtime_adapter:version'),
])
def test_fail_closed_authority(field, value, blocker):
    manifest = approved_manifest()
    manifest[field] = value
    assert blocker in adapter.manifest_blockers(manifest)


def test_pg_exact_identity_cannot_be_substituted():
    value = approved_manifest()
    value['images']['postgres']['local_image_id'] = 'sha256:' + '0' * 64
    assert 'postgres:exact_identity' in adapter.manifest_blockers(value)


def test_unresolved_execution_never_touches_tools(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail('unresolved runtime invoked local or external tools')
    monkeypatch.setattr(adapter, 'verify_source', forbidden)
    monkeypatch.setattr(adapter, 'local_images', forbidden)
    with pytest.raises(contract.RehearsalBlocked, match='manifest:unresolved_or_unapproved'):
        adapter.execute(json.loads(contract.MANIFEST.read_text()), tmp_path / 'not-created')
    assert not (tmp_path / 'not-created').exists()


class FakeDocker:
    def __init__(self, ids):
        self.ids = ids
        self.networks = {}
        self.containers = {}
        self.commands = []
        self.fail_create = None
        self.ambiguous_absence = False
        self.realize_internal_publication = False

    def __call__(self, command, **kwargs):
        assert command[:3] == ['docker', '--host', 'unix:///var/run/docker.sock']
        assert kwargs['env'] == adapter.clean_env()
        args = command[3:]
        self.commands.append(args)
        assert args[0] not in ('pull', 'build', 'login')
        if args[0] in ('network', 'container') and args[1] == 'inspect':
            target = self.networks if args[0] == 'network' else self.containers
            if args[2] not in target:
                return SimpleNamespace(returncode=1, stdout='', stderr=(
                    'daemon endpoint not found' if self.ambiguous_absence else 'Error: No such object: ' + args[2]))
            return SimpleNamespace(returncode=0, stdout=json.dumps([target[args[2]]]), stderr='')
        if args[:2] == ['network', 'create']:
            name = args[-1]
            self.networks[name] = {'Id': 'c' * 64, 'Internal': '--internal' in args, 'Driver': 'bridge',
                'IPAM': {'Config': [{'Subnet': '172.30.0.0/24', 'Gateway': '172.30.0.1'}]},
                'Labels': dict([args[args.index('--label') + 1].split('=', 1)]), 'Containers': {}}
            if self.fail_create == 'network':
                raise subprocess.TimeoutExpired(command, 20)
        elif args[0] == 'create':
            def option(name):
                return args[args.index(name) + 1]
            name, network, service = option('--name'), option('--network'), option('--network-alias')
            env = Path(option('--env-file')).read_text().splitlines()
            bindings = {}
            if '--publish' in args:
                port = option('--publish').split('::')[1]
                bindings[port + '/tcp'] = [{'HostIp': '127.0.0.1', 'HostPort': ''}]
            container_id = hashlib.sha256(name.encode()).hexdigest()
            endpoint_id = hashlib.sha256((name + '-endpoint').encode()).hexdigest()
            ip = '172.30.0.' + str(len(self.networks[network]['Containers']) + 2)
            self.containers[name] = {'Id': hashlib.sha256(name.encode()).hexdigest(), 'Image': self.ids[service],
                'Config': {'User': option('--user'), 'Env': env,
                           'Labels': dict([option('--label').split('=', 1)])},
                'HostConfig': {'NetworkMode': network, 'Privileged': False, 'ReadonlyRootfs': True,
                    'CapDrop': ['ALL'], 'CapAdd': [], 'SecurityOpt': ['no-new-privileges'],
                    'Memory': (768 if service == 'postgres' else 384) * 1024 * 1024,
                    'MemorySwap': (768 if service == 'postgres' else 384) * 1024 * 1024,
                    'NanoCpus': 1_000_000_000, 'PidsLimit': 128, 'PortBindings': bindings,
                    'Tmpfs': dict(args[i + 1].split(':', 1)
                                  for i, arg in enumerate(args) if arg == '--tmpfs')},
                'Mounts': [], 'State': {'Running': False},
                'NetworkSettings': {'Ports': {}, 'Networks': {network: {
                    'NetworkID': self.networks[network]['Id'], 'EndpointID': endpoint_id,
                    'IPAddress': ip, 'IPPrefixLen': 24}}}}
            self.networks[network]['Containers'][container_id] = {
                'EndpointID': endpoint_id, 'IPv4Address': ip + '/24'}
            assert '--pull=never' in args and option('--platform') == 'linux/amd64'
            assert option('--restart') == 'no' and option('--log-driver') == 'none'
            if self.fail_create == 'container':
                raise subprocess.TimeoutExpired(command, 20)
        elif args[0] == 'start':
            info = self.containers[args[1]]
            info['State']['Running'] = True
            if self.realize_internal_publication:
                info['NetworkSettings']['Ports'] = {key: [{'HostIp': row['HostIp'], 'HostPort': '15432'}
                    for row in rows] for key, rows in info['HostConfig']['PortBindings'].items()}
        elif args[0] == 'rm':
            assert args[1:3] == ['--force', '--volumes']
            target = next(name for name, value in self.containers.items() if value['Id'] == args[-1])
            info = self.containers.pop(target)
            self.networks[info['HostConfig']['NetworkMode']]['Containers'].pop(info['Id'])
        elif args[:2] == ['network', 'rm']:
            target = next(name for name, value in self.networks.items() if value['Id'] == args[2])
            self.networks.pop(target)
        else:
            pytest.fail('unexpected fake Docker operation: ' + args[0])
        return SimpleNamespace(returncode=0, stdout='fake-local-result', stderr='')


def fake_stack(monkeypatch):
    ids = {name: 'sha256:' + hashlib.sha256(name.encode()).hexdigest() for name in contract.TAGS}
    docker = FakeDocker(ids)
    stack = adapter.OwnedStack(ids, runner=docker)
    monkeypatch.setattr(adapter, 'port_closed', lambda port: True)
    monkeypatch.setattr(adapter, 'deferred_signals', nullcontext)
    return stack, docker


def test_owned_container_limits_and_cleanup(monkeypatch):
    stack, docker = fake_stack(monkeypatch)
    docker.realize_internal_publication = True
    stack.create_network()
    assert stack.create('postgres', adapter.image_reference('postgres', approved_manifest()['images']['postgres']), {'POSTGRES_PASSWORD': 'private-synthetic'}, publish=5432) == 15432
    env_path = stack.files[0]
    result = stack.cleanup()
    assert result['complete'] and not docker.containers and not docker.networks
    assert result['resources']['containers'][0]['absent'] is True
    assert result['resources']['network']['absent'] is True
    assert result['resources']['ports'][0]['closed'] is True
    assert not env_path.exists() and not stack.private.exists()
    assert 'private-synthetic' not in json.dumps(result)


def test_internal_requested_mapping_without_realized_port_is_still_rejected(monkeypatch):
    stack, docker = fake_stack(monkeypatch)
    stack.create_network()
    with pytest.raises(contract.RehearsalBlocked, match='postgres:port_binding'):
        stack.create('postgres', adapter.image_reference('postgres', approved_manifest()['images']['postgres']),
                     {}, publish=5432)
    info = docker.containers[stack.containers[0][0]]
    assert info['HostConfig']['PortBindings'] == {'5432/tcp': [{'HostIp': '127.0.0.1', 'HostPort': ''}]}
    assert info['NetworkSettings']['Ports'] == {}
    assert stack.cleanup()['complete'] and not docker.containers and not docker.networks


@pytest.mark.parametrize('host', ['0.0.0.0', '::', '192.0.2.1'])
def test_realized_nonloopback_mapping_never_becomes_a_fallback(monkeypatch, host):
    stack, docker = fake_stack(monkeypatch)
    stack.create_network()
    original = stack.inspect
    def inspect(kind, name, **kwargs):
        info = original(kind, name, **kwargs)
        if kind == 'container' and info and info['State']['Running']:
            info['NetworkSettings']['Ports'] = {'5432/tcp': [{'HostIp': host, 'HostPort': '15432'}]}
        return info
    monkeypatch.setattr(stack, 'inspect', inspect)
    with pytest.raises(contract.RehearsalBlocked, match='postgres:port_binding'):
        stack.create('postgres', adapter.image_reference('postgres', approved_manifest()['images']['postgres']),
                     {}, publish=5432)
    assert stack.cleanup()['complete']


@pytest.mark.parametrize('drift', ['foreign_member', 'external', 'driver', 'network_id', 'endpoint',
    'gateway', 'public_ip', 'prefix', 'configured_publication', 'realized_publication', 'foreign_label'])
def test_owned_relay_endpoint_refuses_identity_or_publication_drift(monkeypatch, drift):
    stack, docker = fake_stack(monkeypatch)
    stack.create_network()
    stack.create('postgres', adapter.image_reference('postgres', approved_manifest()['images']['postgres']), {})
    network = docker.networks[stack.network]
    info = docker.containers[stack.containers[0][0]]
    attachment = info['NetworkSettings']['Networks'][stack.network]
    if drift == 'foreign_member':
        network['Containers']['d' * 64] = {}
    elif drift == 'external':
        network['Internal'] = False
    elif drift == 'driver':
        network['Driver'] = 'host'
    elif drift == 'network_id':
        attachment['NetworkID'] = 'd' * 64
    elif drift == 'endpoint':
        network['Containers'][info['Id']]['EndpointID'] = 'foreign'
    elif drift == 'gateway':
        attachment['IPAddress'] = '172.30.0.1'
    elif drift == 'public_ip':
        attachment['IPAddress'] = '8.8.8.8'
    elif drift == 'prefix':
        attachment['IPPrefixLen'] = 16
    elif drift == 'configured_publication':
        info['HostConfig']['PortBindings'] = {'5432/tcp': [{'HostIp': '127.0.0.1', 'HostPort': ''}]}
    elif drift == 'realized_publication':
        info['NetworkSettings']['Ports'] = {'5432/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '15432'}]}
    else:
        info['Config']['Labels'][adapter.LABEL] = 'foreign'
    with pytest.raises(contract.RehearsalBlocked):
        stack.owned_endpoint('postgres')
    assert not any(command[0] == 'pull' for command in docker.commands)
    if drift == 'foreign_label':
        info['Config']['Labels'][adapter.LABEL] = stack.run_id
    if drift == 'foreign_member':
        del network['Containers']['d' * 64]
    if drift == 'external':
        network['Internal'] = True
    assert stack.cleanup()['complete']


def test_relay_endpoint_tracks_complete_owned_membership_as_services_join(monkeypatch):
    stack, docker = fake_stack(monkeypatch)
    stack.create_network()
    for service in ('postgres', 'kong', 'gotrue', 'postgrest'):
        stack.create(service, adapter.image_reference(service, approved_manifest()['images'][service]), {})
    assert stack.owned_endpoint('postgres')['ip'] == '172.30.0.2'
    assert stack.owned_endpoint('kong')['ip'] == '172.30.0.3'
    assert len(docker.networks[stack.network]['Containers']) == 4
    assert all('--publish' not in command for command in docker.commands if command[0] == 'create')
    assert stack.cleanup()['complete']


@pytest.mark.skipif(sys.platform != 'linux', reason='Owned POSIX relay fixture; no provider qualification')
def test_owned_tcp_relay_preserves_raw_bytes_half_close_and_cleanup(monkeypatch):
    real_closed, real_signals = adapter.port_closed, adapter.deferred_signals
    stack, _ = fake_stack(monkeypatch)
    monkeypatch.setattr(adapter, 'port_closed', real_closed)
    monkeypatch.setattr(adapter, 'deferred_signals', real_signals)
    upstream = socket.socket()
    upstream.bind(('127.0.0.1', 0))
    upstream.listen(1)
    upstream.settimeout(5)
    errors = []
    def echo():
        try:
            connection, _ = upstream.accept()
            with connection:
                connection.settimeout(5)
                while chunk := connection.recv(16384):
                    connection.sendall(chunk)
                connection.shutdown(socket.SHUT_WR)
        except Exception as error:
            errors.append(type(error).__name__)
    worker = threading.Thread(target=echo)
    worker.start()
    # Only the verified container destination is substituted by a local byte
    # fixture. The actual production relay child, ownership and cleanup run.
    destination = {'service': 'postgres', 'container_id': 'a' * 64,
                   'network_id': 'b' * 64, 'endpoint_id': 'c' * 64, 'ip': '127.0.0.1'}
    monkeypatch.setattr(stack, 'owned_endpoint', lambda service: dict(destination))
    original_popen = adapter.subprocess.Popen
    def fixture_popen(*args, **kwargs):
        kwargs['env'] = kwargs['env'] | {'COSTFLOW_RELAY_PORT': str(upstream.getsockname()[1])}
        return original_popen(*args, **kwargs)
    monkeypatch.setattr(adapter.subprocess, 'Popen', fixture_popen)
    try:
        port = stack.owned_loopback_port('postgres', 5432)
        payload = bytes(range(256)) * 1024
        with socket.create_connection(('127.0.0.1', port), timeout=5) as client:
            client.sendall(payload)
            client.shutdown(socket.SHUT_WR)
            received = bytearray()
            while chunk := client.recv(65536):
                received.extend(chunk)
        assert bytes(received) == payload
        worker.join(timeout=5)
        assert not worker.is_alive() and not errors
        stack.verify_relays()
        destination['endpoint_id'] = 'changed'
        with pytest.raises(contract.RehearsalBlocked, match='relay:destination_drift'):
            stack.verify_relays()
        destination['endpoint_id'] = 'c' * 64
        owned = stack.snapshot()['loopback_relays'][0]
        assert owned['port'] == port and owned['destination'] == destination
        result = stack.cleanup()
        assert result['complete'] and not psutil.pid_exists(owned['pid']) and real_closed(port)
        assert all(row['absent'] for row in result['resources']['processes'])
        assert all(row['closed'] for row in result['resources']['ports'])
    finally:
        stack.cleanup()
        upstream.close()
        worker.join(timeout=5)


def test_relay_cannot_target_an_unlisted_service_port(monkeypatch):
    stack, _ = fake_stack(monkeypatch)
    monkeypatch.setattr(stack, 'owned_endpoint', lambda service: pytest.fail('invalid relay looked up endpoint'))
    with pytest.raises(contract.RehearsalBlocked, match='relay:service_port'):
        stack.owned_loopback_port('gotrue', 9999)
    assert stack.cleanup()['complete']


@pytest.mark.skipif(sys.platform != "linux", reason="Owned POSIX TLS relay fixture")
def test_owned_tls_relay_forwards_to_same_endpoint_and_reaps(monkeypatch):
    import ssl

    from scripts import real_auth_recovery as recovery
    stack = adapter.OwnedStack({})
    destination = {"container_id": "b" * 64, "endpoint_id": "c" * 64, "network_id": "d" * 64,
                   "ip": "127.0.0.1", "service": "postgres"}
    monkeypatch.setattr(stack, "owned_endpoint", lambda service: dict(destination))
    upstream = socket.socket()
    upstream.bind(("127.0.0.1", 0))
    upstream.listen(8)
    upstream.settimeout(0.1)
    stop = threading.Event()
    def http_fixture():
        while not stop.is_set():
            try:
                connection, _ = upstream.accept()
            except TimeoutError:
                continue
            with connection:
                connection.settimeout(2)
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                if data:
                    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
    worker = threading.Thread(target=http_fixture)
    worker.start()
    stack.relay_endpoints = {("postgres", upstream.getsockname()[1])}
    try:
        cert, key = recovery.tls_material(stack)
        port = stack.owned_loopback_port("postgres", upstream.getsockname()[1], tls=(cert, key))
        until = time.monotonic() + 5
        for version in (ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3):
            while True:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1) as plain:
                        with recovery.verified_context(cert, version).wrap_socket(plain, server_hostname="127.0.0.1") as client:
                            client.sendall(b"GET /current-container HTTP/1.1\r\nHost: fixture\r\nConnection: close\r\n\r\n")
                            assert b"200 OK" in client.recv(4096)
                    break
                except (OSError, ssl.SSLError):
                    assert time.monotonic() < until
                    time.sleep(0.05)
        stack.verify_relays()
        owned = stack.snapshot()["loopback_relays"][0]
        assert owned["destination"] == destination
        result = stack.cleanup()
        assert result["complete"] and not psutil.pid_exists(owned["pid"]) and adapter.port_closed(port)
        assert not cert.exists() and not key.exists()
    finally:
        stack.cleanup()
        stop.set()
        worker.join(timeout=3)
        upstream.close()
@pytest.mark.parametrize('partial', ['network', 'container'])
def test_partial_creation_cleanup(monkeypatch, partial):
    stack, docker = fake_stack(monkeypatch)
    docker.fail_create = partial
    with pytest.raises(contract.RehearsalBlocked):
        stack.create_network()
        stack.create('postgres', adapter.image_reference('postgres', approved_manifest()['images']['postgres']), {})
    assert stack.cleanup()['complete']
    assert not docker.containers and not docker.networks


def test_ambiguous_absence_is_not_green(monkeypatch):
    stack, docker = fake_stack(monkeypatch)
    stack.network_pending = True
    docker.ambiguous_absence = True
    assert stack.cleanup()['complete'] is False
    assert not any(cmd[:2] == ['network', 'rm'] for cmd in docker.commands)


def test_foreign_resource_is_preserved(monkeypatch):
    stack, docker = fake_stack(monkeypatch)
    stack.create_network()
    stack.create('postgres', adapter.image_reference('postgres', approved_manifest()['images']['postgres']), {})
    name = stack.containers[0][0]
    docker.containers[name]['Config']['Labels'][adapter.LABEL] = 'foreign'
    result = stack.cleanup()
    assert result['complete'] is False and name in docker.containers
    assert not any(cmd[0] == 'rm' for cmd in docker.commands)


def test_partial_secret_file_cleanup(monkeypatch):
    stack, _ = fake_stack(monkeypatch)
    def failed_chmod(path, mode):
        raise OSError('simulated-chmod-failure')
    monkeypatch.setattr(Path, 'chmod', failed_chmod)
    with pytest.raises(OSError):
        stack.private_file('secret.env', 'synthetic-private')
    assert stack.files[0].exists()
    assert stack.cleanup()['complete'] and not stack.private.exists()


def test_late_interruption_cannot_be_acceptance(monkeypatch, tmp_path):
    class FakeOwned:
        run_id = 'fake-offline-contract'
        private = None
        def __init__(self, ids):
            pass
        def snapshot(self):
            return {'run_id': self.run_id}
        def cleanup(self):
            return {'complete': True}
    async def fake_protocol(*args, **kwargs):
        initial = json.loads((tmp_path / 'evidence/result.json').read_text())
        assert initial['status'] == 'running' and initial['real_auth_accepted'] is False
        assert initial['owned_resource_plan']['network'] == 'cf-auth-fake-offline-contract'
        assert (tmp_path / 'evidence/owned-resources.json').exists()
        return {'protocol_checks': ['offline-contract-only']}
    @contextmanager
    def interrupted_after_cleanup():
        yield
        raise contract.RehearsalBlocked('runtime:interrupted')
    monkeypatch.setattr(adapter, 'verify_source', lambda manifest: {})
    monkeypatch.setattr(adapter, 'local_images', lambda manifest: {})
    monkeypatch.setattr(adapter, 'OwnedStack', FakeOwned)
    monkeypatch.setattr(adapter, 'exercise_stack', fake_protocol)
    monkeypatch.setattr(adapter, 'bounded_signals', interrupted_after_cleanup)
    result = adapter.execute(approved_manifest(), tmp_path / 'evidence')
    assert result['status'] == 'failed' and result['real_auth_accepted'] is False
    assert result['cleanup']['complete'] is True


@pytest.mark.skipif(sys.platform != "linux", reason="Linux-only native fixture; no Windows qualification")
def test_native_fixture_signal_and_port_cleanup(monkeypatch):
    # Real POSIX lifecycle fixture only, not Uvicorn/API/provider execution.
    child = adapter.NATIVE_CHILD.split("import uvicorn")[0] + "\nimport time;time.sleep(30)"
    monkeypatch.setattr(adapter, 'NATIVE_CHILD', child)
    stack = adapter.OwnedStack({})
    try:
        stack.start_native('fixture', {})
        process, created = stack.processes[0]
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and psutil.Process(process.pid).status() != psutil.STATUS_SLEEPING:
            time.sleep(0.01)
    finally:
        result = stack.cleanup()
    assert result['complete']
    assert process.returncode == -signal.SIGTERM
    assert result['resources']['processes'][0]['create_time'] == created
    assert result['resources']['processes'][0]['absent'] is True
    assert result['resources']['ports'][0]['closed'] is True


def test_kong_wiring_uses_only_synthetic_keys_and_internal_providers():
    config = json.loads(adapter.kong_config('synthetic-anon', 'synthetic-service'))
    assert {s['url'] for s in config['services']} == {'http://gotrue:9999/', 'http://postgrest:3000/'}
    assert all(s['routes'][0]['strip_path'] is True and s['plugins'][0]['name'] == 'key-auth'
               for s in config['services'])
    assert {s['routes'][0]['paths'][0] for s in config['services']} == {'/auth/v1/', '/rest/v1/'}


@pytest.mark.parametrize('error,closed', [
    pytest.param(0, False, id='connected'),
    pytest.param(errno.ECONNREFUSED, True, id='connection-refused'),
    pytest.param(errno.EACCES, False, id='access-denied'),
    pytest.param(errno.ETIMEDOUT, False, id='timed-out'),
])
def test_port_absence_requires_positive_refusal(monkeypatch, error, closed):
    class Probe:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def settimeout(self, timeout):
            pass
        def connect_ex(self, target):
            assert target == ('127.0.0.1', 54321)
            return error
    monkeypatch.setattr(adapter.socket, 'socket', Probe)
    assert adapter.port_closed(54321) is closed


@pytest.mark.parametrize('drift', ['platform', 'digest', 'id', 'volume'])
def test_local_image_readback_rejects_drift(monkeypatch, drift):
    manifest = approved_manifest()
    class Inspector:
        def __init__(self, ids):
            pass
        def inspect(self, kind, reference):
            assert kind == 'image'
            name = next(n for n, image in manifest['images'].items()
                        if adapter.image_reference(n, image) == reference)
            result = {'Os': 'linux', 'Architecture': 'amd64', 'RepoDigests': [reference],
                      'Id': adapter.PG_ID if name == 'postgres' else 'sha256:' + 'f' * 64,
                      'Config': {'Volumes': {}}}
            if name == 'postgres':
                if drift == 'platform':
                    result['Architecture'] = 'arm64'
                elif drift == 'digest':
                    result['RepoDigests'] = []
                elif drift == 'id':
                    result['Id'] = 'sha256:' + '0' * 64
                else:
                    result['Config']['Volumes'] = {'/unapproved-persistent': {}}
            return result
    monkeypatch.setattr(adapter, 'OwnedStack', Inspector)
    with pytest.raises(contract.RehearsalBlocked):
        adapter.local_images(manifest)


@pytest.mark.parametrize('drift', ['privilege', 'user', 'public_port', 'socket_mount'])
def test_runtime_constraint_readback_fails_before_start_and_cleans(monkeypatch, drift):
    stack, docker = fake_stack(monkeypatch)
    stack.create_network()
    original = stack.inspect
    def inspect(kind, name, **kwargs):
        info = original(kind, name, **kwargs)
        if info and kind == 'container' and not info['State']['Running']:
            if drift == 'privilege':
                info['HostConfig']['Privileged'] = True
            elif drift == 'user':
                info['Config']['User'] = '0:0'
            elif drift == 'public_port':
                info['HostConfig']['PortBindings'] = {'5432/tcp': [{'HostIp': '0.0.0.0'}]}
            else:
                info['Mounts'] = [{'Type': 'bind', 'Source': '/var/run/docker.sock',
                                   'Destination': '/var/run/docker.sock', 'RW': True}]
        return info
    monkeypatch.setattr(stack, 'inspect', inspect)
    with pytest.raises(contract.RehearsalBlocked):
        stack.create('postgres', adapter.image_reference('postgres', approved_manifest()['images']['postgres']), {})
    assert not any(cmd[0] == 'start' for cmd in docker.commands)
    assert stack.cleanup()['complete'] and not docker.containers


@pytest.mark.skipif(sys.platform != 'linux', reason='Live adapter source guard is Linux-only')
def test_exact_source_commit_tree_rejects_arbitrary_descendant(monkeypatch):
    manifest = approved_manifest()
    def git(command, **kwargs):
        if command[1:3] == ['status', '--porcelain']:
            return ''
        return ('c' * 40) + '\n'
    monkeypatch.setattr(adapter.subprocess, 'check_output', git)
    monkeypatch.setattr(adapter.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(returncode=0))
    monkeypatch.chdir(adapter.ROOT)
    with pytest.raises(contract.RehearsalBlocked, match='source:exact_reviewed_identity'):
        adapter.verify_source(manifest)


def test_scrubbed_path_resolves_standard_local_tools_without_caller_environment(monkeypatch):
    monkeypatch.setenv("PATH", "/untrusted-task-bin")
    monkeypatch.setenv("DOCKER_HOST", "tcp://untrusted.invalid:2375")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "SENTINEL_SECRET")
    clean = adapter.clean_env()
    assert clean["PATH"].split(adapter.os.pathsep) == ["/usr/local/bin", *adapter.os.defpath.split(adapter.os.pathsep)]
    assert set(clean) == {"PATH", "LANG", "PYTHONDONTWRITEBYTECODE"}
    assert "SENTINEL_SECRET" not in str(clean)
    assert "untrusted" not in str(clean)


def test_startup_codes_never_export_private_output():
    raw = (b'Error: /etc/kong/rehearsal.json: Permission denied\n'
           b'password=sentinel-password token=eyJsecret DSN=postgres://private\n'
           b'/unapproved/private-path: read-only file system\n')
    assert adapter.startup_codes(raw) == ['path:declarative_file', 'permission_denied', 'read_only_filesystem']
    assert adapter.startup_codes(b'sentinel unknown output') == ['unclassified_output']
    assert adapter.startup_codes(b'') == ['unclassified_output']


@pytest.mark.parametrize('error,expected', [
    ('OCI runtime create failed: error mounting /private: not a directory',
     {'oci_runtime_create_failed', 'mount_failed', 'mount_type_mismatch'}),
    ('unable to apply cgroup configuration: permission denied (os error 13)',
     {'cgroup_failed', 'permission_denied'}),
    ('failed to bind host port: port is already allocated',
     {'port_binding_failed', 'port_allocation_failed'}),
    ('no space left on device: disk quota exceeded: input/output error',
     {'no_space', 'storage_quota_exceeded', 'storage_io_failed'}),
    ('failed to create shim task: unable to start container process: exec format error',
     {'runtime_shim_failed', 'container_process_start_failed', 'executable_format_invalid'}),
    ('executable file not found: unable to find user: operation not permitted',
     {'executable_not_found', 'container_user_not_found', 'operation_not_permitted'}),
    ('unknown or invalid runtime name: error loading seccomp filter: cannot allocate memory',
     {'runtime_unavailable', 'seccomp_failed', 'resource_allocation_failed'}),
    ('failed to start shim: unsupported shim version (3): not implemented',
     {'runtime_shim_start_failed', 'runtime_shim_version_unsupported', 'runtime_not_implemented'}),
    ('failed to resolve runtime path: unknown flag: no address for task',
     {'runtime_path_resolution_failed', 'runtime_flag_invalid', 'runtime_task_address_missing'}),
])
def test_original_docker_error_classifications_are_fixed_and_private_text_is_discarded(error, expected):
    result = adapter.docker_error_diagnostic('Authorization: Bearer private-token',
        error + ' password=private-secret postgresql://u:private-secret@host/db')
    assert set(result['codes']) == expected
    assert result['os_error_numbers'] == ([13] if 'os error 13' in error else [])
    assert not result['classification_truncated']
    assert 'private' not in json.dumps(result) and 'Authorization' not in json.dumps(result)


def test_original_docker_error_classification_is_bounded_and_prioritizes_stderr():
    result = adapter.docker_error_diagnostic('private-token' * 10000,
        'permission denied errno=13 errno: 1 (os error 13) errno=4096 errno=12345')
    assert result['codes'] == ['permission_denied']
    assert result['os_error_numbers'] == [1, 13]
    assert result['classified_bytes'] == result['classification_limit_bytes'] == 16384
    assert result['classification_truncated']
    unicode_result = adapter.docker_error_diagnostic(None, '密' * 10000)
    assert unicode_result['classified_bytes'] == 16384 and unicode_result['classification_truncated']
    assert adapter.docker_error_diagnostic(None, None)['codes'] == ['unclassified_output']
    cut_number = adapter.docker_error_diagnostic(None, 'x' * (16384 - len(' errno=1')) + ' errno=13)')
    assert cut_number['classification_truncated'] and cut_number['os_error_numbers'] == []


@pytest.mark.skipif(sys.platform != 'linux', reason='POSIX observer fixture only')
def test_observer_access_denied_preserves_safe_capture_without_bypassing_ownership(monkeypatch):
    stack, _ = fake_stack(monkeypatch)
    process = subprocess.Popen([sys.executable, '-I', '-B', '-c',
        'import os,time;os.write(1,b"permission denied password=private-secret");time.sleep(30)'],
        env=adapter.clean_env() | {'COSTFLOW_AUTH_RUN_ID': stack.run_id},
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    created = psutil.Process(process.pid).create_time()
    stack.startup_observers.append((process, created))
    original_environ = psutil.Process.environ
    def environ(identity):
        if identity.pid == process.pid:
            raise psutil.AccessDenied(process.pid)
        return original_environ(identity)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(psutil.Process, 'environ', environ)
            with pytest.raises(psutil.AccessDenied) as caught:
                adapter.collect_startup(process, maximum_seconds=0.2,
                    stop=lambda: stack.stop_startup_observer(process, created))
        partial = caught.value.costflow_startup_summary
        assert partial['codes'] == ['permission_denied'] and partial['observer_pid'] == process.pid
        assert partial['capture_limit'] == 'deadline' and partial['captured_bytes'] > 0
        assert 'private-secret' not in json.dumps(partial)
        assert process.poll() is None  # No unverifiable process was killed.
    finally:
        assert stack.cleanup()['complete']
    assert not psutil.pid_exists(process.pid)


@pytest.mark.skipif(sys.platform != 'linux', reason='POSIX observer fixture only')
@pytest.mark.parametrize('child,limit', [
    ('import os;os.write(1,b"permission denied sentinel-password");os.write(2,b" [emerg] ")', None),
    ('import os;os.write(1,b"x"*131072)', 'byte_ceiling'),
    ('import time;time.sleep(30)', 'deadline'),
])
def test_startup_observer_bounds_and_reaps(monkeypatch, child, limit):
    monkeypatch.setattr(adapter, 'STARTUP_SECONDS', 0.3)
    process = subprocess.Popen([sys.executable, '-I', '-B', '-c', child],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    def stop():
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
    record = adapter.collect_startup(process, stop=stop)
    assert record['capture_limit'] == limit
    assert record['captured_bytes'] <= 65536
    assert not psutil.pid_exists(process.pid)
    assert process.stdout.closed and process.stderr.closed
    assert 'sentinel' not in json.dumps(record)
    if limit is None:
        assert record['codes'] == ['nginx_emergency', 'permission_denied']


def test_diagnostic_first_start_uses_exact_owned_id_and_preserves_default_security(monkeypatch):
    stack, docker = fake_stack(monkeypatch)
    stack.create_network()
    calls = []
    class Observer:
        pid = 99999999
        args = []
    observer = Observer()
    def popen(command, **kwargs):
        calls.append((command, kwargs))
        observer.args = command
        info = docker.containers[stack.network + '-kong']
        assert command == ['docker', '--host', 'unix:///var/run/docker.sock', 'start', '--attach', info['Id']]
        assert info['State']['Running'] is False
        info['State'] = {'Running': False, 'ExitCode': 1, 'OOMKilled': False}
        return observer
    monkeypatch.setattr(adapter.subprocess, 'Popen', popen)
    monkeypatch.setattr(adapter.psutil, 'Process', lambda pid: SimpleNamespace(create_time=lambda: 123.0))
    monkeypatch.setattr(adapter, 'collect_startup', lambda process, **kwargs: {
        'codes': ['permission_denied'], 'captured_bytes': 20, 'capture_limit': None, 'observer_returncode': 1})
    original_require = stack.require_container
    def inspect_constraints(info, service):
        # Docker reports EXPOSE ports with null values even without publication.
        info['NetworkSettings']['Ports'] = {'8000/tcp': None, '8443/tcp': None}
        original_require(info, service)
    monkeypatch.setattr(stack, 'require_container', inspect_constraints)
    try:
        stack.create('kong', adapter.image_reference('kong', approved_manifest()['images']['kong']),
                     adapter.kong_environment(), diagnose_startup=True)
        assert len(calls) == 1
        assert not any(command[0] == 'start' for command in docker.commands)
        assert stack.startup_diagnostics[0]['exit_code'] == 1
        assert stack.startup_diagnostics[0]['running'] is False
        assert calls[0][1]['env']['COSTFLOW_AUTH_RUN_ID'] == stack.run_id
        assert calls[0][1]['preexec_fn'] is adapter.clear_child_signals
        create = next(command for command in docker.commands if command[0] == 'create')
        assert '--publish' not in create and create[-1].startswith('kong/kong@sha256:')
        assert create[create.index('--log-driver') + 1] == 'none'
    finally:
        stack.startup_observers.clear()  # Contract double has no real process/pipes.
        assert stack.cleanup()['complete']


def test_startup_diagnostic_requires_explicit_probe_before_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(adapter, 'verify_source', lambda manifest: pytest.fail('tools invoked'))
    with pytest.raises(contract.RehearsalBlocked, match='startup:explicit_probe_required'):
        adapter.execute(approved_manifest(), tmp_path / 'evidence', diagnose_kong_startup=True)
    assert not (tmp_path / 'evidence').exists()


@pytest.mark.parametrize('failure', [False, True])
def test_diagnostic_receipt_and_cleanup_never_accept_auth(monkeypatch, tmp_path, failure):
    cleaned = []
    class FakeOwned:
        run_id = 'fake-offline-contract'
        private = None
        def __init__(self, ids):
            pass
        def snapshot(self):
            return {'run_id': self.run_id}
        def cleanup(self):
            cleaned.append(True)
            return {'complete': True}
    def diagnose(stack, manifest):
        assert json.loads((tmp_path / 'evidence/result.json').read_text())['owned_resource_plan']['containers'] == [
            'cf-auth-fake-offline-contract-kong']
        if failure:
            raise OSError('sentinel private error')
        return {'startup': [{'codes': ['permission_denied'], 'exit_code': 1}]}
    monkeypatch.setattr(adapter, 'verify_source', lambda manifest: {})
    monkeypatch.setattr(adapter, 'local_images', lambda manifest: {})
    monkeypatch.setattr(adapter, 'OwnedStack', FakeOwned)
    monkeypatch.setattr(adapter, 'diagnose_kong', diagnose)
    # This exercises receipt/cleanup logic with fake ownership, not a POSIX
    # process lifetime. Native signal/relay tests retain their Linux boundary.
    monkeypatch.setattr(adapter, 'bounded_signals', nullcontext)
    manifest = approved_manifest()
    manifest['compatibility_probe_approved'] = True
    result = adapter.execute(manifest, tmp_path / 'evidence', compatibility_probe=True,
                             diagnose_kong_startup=True)
    assert cleaned == [True] and result['cleanup']['complete'] is True
    assert result['status'] == ('failed' if failure else 'startup_diagnostic_complete')
    assert result['real_auth_accepted'] is False and 'protocol' not in result
    assert 'sentinel' not in json.dumps(result)


@pytest.mark.skipif(sys.platform != 'linux', reason='POSIX observer fixture only')
def test_observer_cleanup_after_capture_failure_and_foreign_identity(monkeypatch):
    stack = adapter.OwnedStack({})
    command = [sys.executable, '-I', '-B', '-c',
               'import os,time;os.write(1,b"ready");time.sleep(30)']
    process = subprocess.Popen(command, env=adapter.clean_env() | {'COSTFLOW_AUTH_RUN_ID': stack.run_id},
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    created = psutil.Process(process.pid).create_time()
    stack.startup_observers.append((process, created))
    try:
        # A readable pipe proves the owned interpreter is running. Killing it
        # before capture races live-process identity reads with exit/zombie state.
        assert select.select([process.stdout], [], [], 5)[0] == [process.stdout]
        identity = psutil.Process(process.pid)
        assert identity.create_time() == created
        assert identity.environ()['COSTFLOW_AUTH_RUN_ID'] == stack.run_id
        assert identity.cmdline() == command
        with pytest.raises(contract.RehearsalBlocked, match='startup_observer_ownership'):
            stack.stop_startup_observer(process, created + 1)
        assert process.poll() is None
        monkeypatch.setattr(adapter, 'STARTUP_SECONDS', 0.3)
        capture_faults = []
        real_read = adapter.os.read
        capture_fds = {process.stdout.fileno(), process.stderr.fileno()}
        def fail_capture(fd, size):
            if fd not in capture_fds:
                return real_read(fd, size)
            assert process.poll() is None
            capture_faults.append(fd)
            raise OSError('private-sentinel')
        # Fault only the live observer's capture; its real ownership-checked stop
        # must kill/reap it and close both pipes before returning the read error.
        with monkeypatch.context() as capture:
            capture.setattr(adapter.os, 'read', fail_capture)
            with pytest.raises(OSError, match='private-sentinel'):
                adapter.collect_startup(process, stop=lambda: stack.stop_startup_observer(process, created))
        assert len(capture_faults) == 1
        assert process.returncode == -signal.SIGKILL
        assert not psutil.pid_exists(process.pid)
        assert process.stdout.closed and process.stderr.closed
    finally:
        result = stack.cleanup()
        assert result['complete'], result
        assert result['errors'] == []
        assert result['resources']['processes'] == [{'pid': process.pid,
            'create_time': created, 'kind': 'startup_observer', 'absent': True}]


def test_diagnostic_rejects_foreign_container_before_attach(monkeypatch):
    stack, docker = fake_stack(monkeypatch)
    stack.create_network()
    try:
        stack.create('kong', adapter.image_reference('kong', approved_manifest()['images']['kong']), {})
        info = docker.containers[stack.network + '-kong']
        info['State']['Running'] = False
        info['Config']['Labels'][adapter.LABEL] = 'foreign'
        monkeypatch.setattr(adapter.subprocess, 'Popen', lambda *a, **k: pytest.fail('foreign container attached'))
        with pytest.raises(contract.RehearsalBlocked, match='runtime_constraints'):
            stack.capture_startup(info)
        info['Config']['Labels'][adapter.LABEL] = stack.run_id
    finally:
        assert stack.cleanup()['complete']


def test_single_kong_diagnostic_changes_only_private_error_destination():
    calls = []
    class FakeOwned:
        startup_diagnostics = []
        def set_stage(self, stage):
            assert stage == 'kong_startup_diagnostic'
        def create_network(self):
            calls.append('network')
        def private_file(self, name, content, mode):
            assert name == 'kong.json' and mode == 0o444
            config = json.loads(content)
            assert {service['name'] for service in config['services']} == {'auth', 'rest'}
            return Path('/private/kong.json')
        def create(self, service, image, env, **kwargs):
            calls.append(service)
            assert service == 'kong' and kwargs['diagnose_startup'] is True
            assert env == adapter.kong_environment() | {'KONG_PROXY_ERROR_LOG': '/dev/stderr'}
            assert kwargs['mounts'] == [(Path('/private/kong.json'), '/etc/kong/rehearsal.json')]
    diagnostic = adapter.diagnose_kong(FakeOwned(), approved_manifest())
    assert calls == ['network', 'kong']
    assert diagnostic['diagnostic_error_destination'] == 'private_stderr_pipe'
    assert adapter.kong_environment()['KONG_PROXY_ERROR_LOG'] == '/dev/null'


@pytest.mark.parametrize('mutation', ['configured_publication', 'realized_publication', 'already_running'])
def test_startup_capture_rejects_publication_or_restart_before_observer(monkeypatch, mutation):
    stack, docker = fake_stack(monkeypatch)
    stack.create_network()
    try:
        stack.create('kong', adapter.image_reference('kong', approved_manifest()['images']['kong']), {})
        info = docker.containers[stack.network + '-kong']
        info['State']['Running'] = mutation == 'already_running'
        if mutation == 'configured_publication':
            info['HostConfig']['PortBindings'] = {'8000/tcp': [{'HostIp': '127.0.0.1', 'HostPort': ''}]}
        if mutation == 'realized_publication':
            info['NetworkSettings']['Ports'] = {'8000/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '15432'}]}
        monkeypatch.setattr(adapter.subprocess, 'Popen', lambda *a, **k: pytest.fail('unexpected attach'))
        with pytest.raises(contract.RehearsalBlocked, match='owned_unstarted_kong'):
            stack.capture_startup(info)
    finally:
        assert stack.cleanup()['complete']


def test_startup_upstream_resolution_classification_is_fixed():
    assert adapter.startup_codes(b'host not found in upstream "private-sentinel"') == ['upstream_dns_failed']


def test_lua_cause_retains_actionable_message_and_module_but_redacts_private_values():
    secret = 'known-secret-value-0123456789'
    token = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWJrZXkiOiJwcml2YXRlIn0.signaturevalue'
    raw = (f'2026/10/02 [error] init_by_lua error: /usr/local/share/lua/5.1/kong/init.lua:731: '
           f'error parsing declarative config file /etc/kong/rehearsal.json:\n'
           f'in consumers: secret={secret} token={token} password="private password"\n'
           f'key=<prefix>{secret}</prefix> postgres://user:private@host/db /tmp/private-root/file\n'
           'stack traceback:\n'
           '\t/usr/local/share/lua/5.1/kong/db/declarative/init.lua:172: in function parse\n'
           '\t/private/unknown/module.lua:123: in function secret\n').encode()
    result = adapter.startup_cause(raw, redactions=(secret, token))
    value = json.dumps(result)
    for private in (secret, token, 'private password', 'postgres://', '/tmp/private-root', '/private/unknown'):
        assert private not in value
    assert 'error parsing declarative config file /etc/kong/rehearsal.json' in result['message']
    assert result['module_locations'] == [{'module': 'kong/init.lua', 'line': 731},
                                          {'module': 'kong/db/declarative/init.lua', 'line': 172}]
    assert 'stack traceback' not in result['message']


def test_lua_cause_redacts_before_limits_and_capture_boundary():
    secret = 'synthetic-private-secret-' + 'x' * 1500
    raw = ('init_by_lua error: /usr/local/share/lua/5.1/kong/init.lua:731: ' + secret + '\n').encode()
    result = adapter.startup_cause(raw, redactions=(secret,))
    assert secret[:20] not in result['message']
    assert '<redacted>' in result['message'] and result['message_truncated'] is False
    clipped = ('init_by_lua error: error parsing declarative config file ' + secret[:500]).encode()
    result = adapter.startup_cause(clipped, redactions=(secret,), truncated=True)
    assert secret[:20] not in result['message'] and '<redacted>' in result['message']
    result = adapter.startup_cause(b'init_by_lua error: '+b'x'*2000, redactions=())
    assert len(result['message']) == 1024 and result['message_truncated'] is True


def test_lua_cause_ignores_other_logs_and_removes_controls():
    result = adapter.startup_cause(b'private arbitrary logs without a causal header', redactions=())
    assert result['message'] is None and result['module_locations'] == []
    result = adapter.startup_cause(b'init_by_lua error: \x1b[31merror\x1b[0m\x00\r\nstack traceback:', redactions=())
    assert result['message'] == 'error?'
    assert '\x1b' not in json.dumps(result)


@pytest.mark.parametrize('path', ['/home/operator/private/key', '/run/private/credentials', '/var/private/password'])
def test_lua_cause_filters_arbitrary_absolute_paths(path):
    result = adapter.startup_cause(('init_by_lua error: cannot open '+path).encode(), redactions=())
    assert result['message'] == 'cannot open <redacted-path>'


@pytest.mark.parametrize('text', ['secret="first second third', "password='first second third", 'token="first second\nnext'])
def test_lua_cause_filters_unfinished_quoted_credentials(text):
    result = adapter.startup_cause(('init_by_lua error: '+text).encode(), redactions=(), truncated=True)
    assert 'first' not in result['message'] and 'second' not in result['message'] and 'third' not in result['message']


def test_kong_runtime_prefix_preserves_vendor_libraries_and_existing_restrictions(monkeypatch):
    stack, docker = fake_stack(monkeypatch)
    stack.create_network()
    try:
        image = adapter.image_reference('kong', approved_manifest()['images']['kong'])
        stack.create('kong', image, adapter.kong_environment())
        create = next(command for command in docker.commands if command[0] == 'create')
        mounts = [create[i + 1].split(':', 1)[0] for i, arg in enumerate(create) if arg == '--tmpfs']
        assert mounts == ['/tmp', '/var/run/costflow-kong']
        assert '/usr/local/kong' not in mounts
        assert create[-1] == image
        assert create[create.index('--user') + 1] == '1000:1000'
        assert '--read-only' in create and '--publish' not in create
        assert create[create.index('--cap-drop') + 1] == 'ALL'
        assert create[create.index('--security-opt') + 1] == 'no-new-privileges'
        assert create[create.index('--log-driver') + 1] == 'none'
        info = docker.containers[stack.network + '-kong']
        assert 'KONG_PREFIX=/var/run/costflow-kong' in info['Config']['Env']
        assert info['HostConfig']['Tmpfs'][adapter.KONG_RUNTIME_PREFIX] == adapter.KONG_RUNTIME_TMPFS
    finally:
        assert stack.cleanup()['complete']


@pytest.mark.parametrize('target', ['/usr', '/usr/local', '/usr/local/kong', '/usr/local/kong/lib', '/'])
def test_kong_vendor_ancestor_and_descendant_masks_fail_closed(monkeypatch, target):
    stack, docker = fake_stack(monkeypatch)
    stack.create_network()
    try:
        stack.create('kong', adapter.image_reference('kong', approved_manifest()['images']['kong']), {})
        info = docker.containers[stack.network + '-kong']
        info['Mounts'] = [{'Type': 'tmpfs', 'Destination': target}]
        with pytest.raises(contract.RehearsalBlocked, match='kong:vendor_path_masked'):
            stack.require_container(info, 'kong')
        info['Mounts'] = []
    finally:
        assert stack.cleanup()['complete']


@pytest.mark.parametrize('drift', ['old_tmpfs', 'old_prefix', 'missing_prefix', 'missing_tmpfs', 'foreign_options'])
def test_kong_prefix_readback_rejects_mask_or_configuration_drift(monkeypatch, drift):
    stack, docker = fake_stack(monkeypatch)
    stack.create_network()
    try:
        stack.create('kong', adapter.image_reference('kong', approved_manifest()['images']['kong']), {})
        info = docker.containers[stack.network + '-kong']
        if drift == 'old_tmpfs':
            info['HostConfig']['Tmpfs']['/usr/local/kong'] = info['HostConfig']['Tmpfs'].pop(adapter.KONG_RUNTIME_PREFIX)
        elif drift == 'old_prefix':
            info['Config']['Env'] = ['KONG_PREFIX=/usr/local/kong']
        elif drift == 'missing_prefix':
            info['Config']['Env'] = []
        elif drift == 'missing_tmpfs':
            info['HostConfig']['Tmpfs'].pop(adapter.KONG_RUNTIME_PREFIX)
        else:
            info['HostConfig']['Tmpfs'][adapter.KONG_RUNTIME_PREFIX] = 'rw,size=1g,uid=0,gid=0'
        with pytest.raises(contract.RehearsalBlocked, match='kong:runtime_prefix_readback'):
            stack.require_container(info, 'kong')
    finally:
        assert stack.cleanup()['complete']


def test_kong_vendor_declared_volume_rejected_before_creation(monkeypatch):
    manifest = approved_manifest()
    calls = []
    class Inspector:
        def __init__(self, ids):
            pass
        def inspect(self, kind, reference):
            calls.append(kind)
            name = next(n for n, image in manifest['images'].items()
                        if adapter.image_reference(n, image) == reference)
            return {'Os': 'linux', 'Architecture': 'amd64', 'RepoDigests': [reference],
                    'Id': adapter.PG_ID if name == 'postgres' else 'sha256:' + 'f' * 64,
                    'Config': {'Volumes': {'/usr/local/kong': {}} if name == 'kong' else {}}}
    monkeypatch.setattr(adapter, 'OwnedStack', Inspector)
    with pytest.raises(contract.RehearsalBlocked, match='kong:unexpected_declared_volume'):
        adapter.local_images(manifest)
    assert set(calls) == {'image'}
