"""Synthetic transport binding tests; not production container qualification."""
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from contract_transition_identity import ContractTransitionIdentity
from contract_transition_transport import CandidateAPI


class IO:
    def __init__(self):
        self.calls = []
        self.contract_publication_mode = "eager"
        self.deadline = datetime.now(UTC) + timedelta(minutes=5)
        self.clock = lambda: datetime.now(UTC)
        self.plan = {"candidate_image": "candidate"}
        self.cfg = {"managed_names": ["api", "worker"], "gateway_name": "kong"}
        network = {"private": {"NetworkID": "network", "Aliases": ["auth"], "IPAddress": "172.18.0.4"}}
        self.items = {
            "api": {"Id": "a" * 64, "Image": "candidate", "State": {"Running": True},
                "Config": {"Env": ["BUSINESS_API_GOTRUE_INTERNAL_URL=http://172.18.0.4:9999"]},
                "HostConfig": {"NetworkMode": "private", "ExtraHosts": None, "Dns": [], "DnsOptions": [], "DnsSearch": []},
                "NetworkSettings": {"Networks": {"private": {"NetworkID": "network", "IPAddress": "172.18.0.5"}}}},
            "auth": {"Id": "b" * 64, "Name": "/auth", "Image": "auth-image", "State": {"Running": True},
                "NetworkSettings": {"Networks": network}},
            "worker": {"State": {"Running": False}}, "kong": {"State": {"Running": False}},
        }
        self.contract_admission = SimpleNamespace(guard=lambda *_: None, qualification={
            "transition_readback": {"manual_source_amounts_enabled": False},
            "authentication_transport": {"origin": "http://172.18.0.4:9999", "container": "auth",
                "container_id": "b" * 64, "image": "auth-image", "networks": network, "port": 9999}})
        self.fail = False

    def guard(self, *_):
        pass

    def inspect(self, name):
        return self.items[name]

    def run(self, args, *, input, timeout):
        assert "private-bearer" not in repr(args)
        self.calls.append(json.loads(input))
        if self.fail:
            raise RuntimeError("private-bearer reflected by unsafe upstream")
        body = {"user_id": "owner", "org_id": "local", "role": "admin", "force_password_change": False, "project_ids": ["S0047"], "display_name": "Owner"}
        return json.dumps({"status": 200, "body": body}).encode()


def api():
    identity = ContractTransitionIdentity("private-bearer", "session", "owner", "local",
        "00000000-0000-0000-0000-000000000001", "private-preview", 2, "c" * 64)
    io = IO()
    return io, CandidateAPI(io, object(), identity)


def test_private_input_and_fixed_candidate_destination():
    io, client = api()
    client.authenticate()
    client.confirm()
    assert [c["path"] for c in io.calls] == ["/auth/me", "/imports/files/00000000-0000-0000-0000-000000000001/confirm"]
    assert io.calls[1]["body"] == {"preview_token": "private-preview", "base_revision": 2}


@pytest.mark.parametrize("target", ["kong", "worker"])
def test_public_ingress_and_worker_must_remain_drained(target):
    io, client = api()
    io.items[target]["State"]["Running"] = True
    with pytest.raises(ValueError):
        client.confirm()
    assert not io.calls


@pytest.mark.parametrize("alter", ["candidate", "auth", "origin", "foreign_origin"])
def test_changed_identity_or_unbound_auth_destination_rejected(alter):
    io, client = api()
    if alter == "candidate":
        io.items["api"]["Image"] = "foreign"
    elif alter == "auth":
        io.items["auth"]["Id"] = "d" * 64
    elif alter == "origin":
        io.items["api"]["Config"]["Env"] = ["BUSINESS_API_GOTRUE_INTERNAL_URL=http://evil:9999"]
    else:
        io.items["api"]["Config"]["Env"] = ["BUSINESS_API_GOTRUE_INTERNAL_URL=http://evil:9999"]
        io.contract_admission.qualification["authentication_transport"]["origin"] = "http://evil:9999"
    with pytest.raises(ValueError):
        client.authenticate()
    assert not io.calls


def test_unknown_mutation_is_not_replayed_or_leaked():
    io, client = api()
    io.fail = True
    with pytest.raises(RuntimeError) as caught:
        client.confirm()
    assert "private" not in str(caught.value)
    with pytest.raises(ValueError):
        client.confirm()
    assert len(io.calls) == 1


def test_same_job_never_replayed_after_unknown_outcome():
    io, client = api()
    io.fail = True
    with pytest.raises(RuntimeError):
        client.run_job("original-job")
    with pytest.raises(ValueError):
        client.run_job("original-job")
    assert len(io.calls) == 1


def test_manual_amount_policy_must_match_actual_candidate_environment():
    io, client = api()
    io.items["api"]["Config"]["Env"].append("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED=1")
    with pytest.raises(ValueError):
        client.authenticate()
    assert not io.calls
    io.contract_admission.qualification["transition_readback"]["manual_source_amounts_enabled"] = True
    client.authenticate()
    assert io.contract_manual_source_amounts_enabled is True


def set_origin(io, origin):
    io.items["api"]["Config"]["Env"] = ["BUSINESS_API_GOTRUE_INTERNAL_URL=" + origin]
    io.contract_admission.qualification["authentication_transport"]["origin"] = origin


@pytest.mark.parametrize("origin", ["http://auth:9999", "http://172.19.0.4:9999"])
def test_origin_must_be_literal_address_on_shared_network(origin):
    io, client = api()
    # Auth also has an address and alias on a network the candidate cannot use.
    io.items["auth"]["NetworkSettings"]["Networks"]["other"] = {
        "NetworkID": "other-network", "IPAddress": "172.19.0.4", "Aliases": ["auth"]}
    set_origin(io, origin)
    with pytest.raises(ValueError):
        client.authenticate()
    assert not io.calls


@pytest.mark.parametrize("key,value", [
    ("ExtraHosts", ["auth:192.0.2.5"]), ("Dns", ["192.0.2.53"]),
    ("DnsOptions", ["ndots:0"]), ("DnsSearch", ["example.test"]),
    ("NetworkMode", "host"), ("NetworkMode", "container:another"),
])
def test_candidate_name_resolution_overrides_rejected(key, value):
    io, client = api()
    io.items["api"]["HostConfig"][key] = value
    with pytest.raises(ValueError):
        client.authenticate()
    assert not io.calls


def test_equal_network_name_with_different_identity_rejected():
    io, client = api()
    io.items["api"]["NetworkSettings"]["Networks"]["private"]["NetworkID"] = "foreign"
    with pytest.raises(ValueError):
        client.authenticate()
    assert not io.calls


def test_ipv6_literal_on_shared_network_accepted():
    io, client = api()
    io.items["auth"]["NetworkSettings"]["Networks"]["private"]["GlobalIPv6Address"] = "fd00::4"
    set_origin(io, "http://[fd00::4]:9999")
    client.authenticate()
    assert len(io.calls) == 1


def test_changed_shared_network_after_first_request_rejected_before_next_send():
    io, client = api()
    client.authenticate()
    io.items["api"]["NetworkSettings"]["Networks"] = {}
    with pytest.raises(ValueError):
        client.confirm()
    assert len(io.calls) == 1


@pytest.mark.parametrize("name", ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"])
def test_proxy_override_rejected_even_with_no_proxy(name):
    io, client = api()
    io.items["api"]["Config"]["Env"] += [name + "=http://192.0.2.5:3128", "NO_PROXY=*"]
    with pytest.raises(ValueError):
        client.authenticate()
    assert not io.calls


@pytest.mark.parametrize("mode", ["eager", "deferred_v1"])
def test_candidate_mode_bound_before_confirm_and_reader_must_match(monkeypatch, mode):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", mode)
    io, client = api()
    io.contract_publication_mode = mode
    io.items["api"]["Config"]["Env"].append("BUSINESS_PROJECT_PUBLICATION_MODE=" + mode)
    client.authenticate()
    io.items["api"]["Config"]["Env"][-1] = "BUSINESS_PROJECT_PUBLICATION_MODE=" + ("eager" if mode == "deferred_v1" else "deferred_v1")
    with pytest.raises(ValueError):
        client.confirm()
    assert len(io.calls) == 1


def test_candidate_mode_requires_original_preflight_binding(monkeypatch):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "eager")
    io, client = api()
    del io.contract_publication_mode
    with pytest.raises(ValueError):
        client.authenticate()
    assert not io.calls
