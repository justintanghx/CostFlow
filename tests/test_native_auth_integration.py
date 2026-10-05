from __future__ import annotations

import sys

import pytest

if sys.platform != "linux":
    pytest.skip("pinned native auth artifacts and process owner target Linux", allow_module_level=True)

from scripts import native_auth_integration as mod  # noqa: E402 -- Linux-only owner APIs


def test_wrong_binary_is_rejected_before_execution(tmp_path, monkeypatch):
    binary = tmp_path / 'binary'
    binary.write_bytes(b'unverified')
    monkeypatch.setattr(mod.subprocess, 'run', lambda *a, **k: pytest.fail('must not execute'))
    with pytest.raises(mod.retained.contract.RehearsalBlocked, match='artifact:binary_hash'):
        mod.artifact(binary, mod.REST_SHA, ['--version'], 'PostgREST 14.12')


class Stack:
    run_id = 'synthetic'
    network = 'owned'
    containers = [('container', mod.retained.PG_ID)]

    def __init__(self):
        self.container = {'Id': 'a'*64, 'HostConfig': {'PortBindings': {}},
            'NetworkSettings': {'Ports': {}, 'Networks': {'owned': {'NetworkID': 'b'*64,
                'IPAddress': '172.30.0.2', 'IPPrefixLen': 24, 'EndpointID': 'endpoint'}}}}
        self.network_info = {'Id': 'b'*64, 'Internal': True, 'Driver': 'bridge',
            'Labels': {mod.retained.LABEL: 'synthetic'},
            'Containers': {'a'*64: {'EndpointID': 'endpoint', 'IPv4Address': '172.30.0.2/24'}},
            'IPAM': {'Config': [{'Subnet': '172.30.0.0/24', 'Gateway': '172.30.0.1'}]}}

    def inspect(self, kind, name):
        return self.container if kind == 'container' else self.network_info

    def require_container(self, info, service):
        assert info is self.container and service == 'postgres'


@pytest.mark.parametrize('mutation', ['shared_network', 'external_network', 'wrong_endpoint',
    'public_port', 'gateway_ip', 'wrong_network_id'])
def test_private_transport_rejects_unowned_or_published_endpoints(mutation):
    stack = Stack()
    if mutation == 'shared_network':
        stack.network_info['Containers']['c'*64] = {}
    elif mutation == 'external_network':
        stack.network_info['Internal'] = False
    elif mutation == 'wrong_endpoint':
        stack.network_info['Containers']['a'*64]['EndpointID'] = 'unowned'
    elif mutation == 'public_port':
        stack.container['HostConfig']['PortBindings'] = {'5432/tcp': [{'HostIp':'0.0.0.0'}]}
    elif mutation == 'gateway_ip':
        stack.container['NetworkSettings']['Networks']['owned']['IPAddress'] = '172.30.0.1'
    elif mutation == 'wrong_network_id':
        stack.container['NetworkSettings']['Networks']['owned']['NetworkID'] = 'c'*64
    with pytest.raises(mod.retained.contract.RehearsalBlocked):
        mod.owned_pg_ip(stack)


def test_exact_owned_private_transport_passes():
    assert mod.owned_pg_ip(Stack()) == '172.30.0.2'


def test_binary_symlinks_are_refused_before_execution(tmp_path, monkeypatch):
    binary = tmp_path / 'binary'
    binary.write_bytes(b'candidate')
    link = tmp_path / 'link'
    link.symlink_to(binary)
    monkeypatch.setattr(mod.subprocess, 'run', lambda *a, **k: pytest.fail('must not execute'))
    with pytest.raises(mod.retained.contract.RehearsalBlocked, match='artifact:regular_file'):
        mod.artifact(link, mod.REST_SHA, ['--version'], 'PostgREST 14.12')
