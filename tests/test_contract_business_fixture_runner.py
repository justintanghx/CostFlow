"""No Docker calls: target rejection and retained cleanup failure contracts."""

import copy
import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from scripts import contract_business_fixture_runner as runner


def target(name=runner.CLIENT):
    return {
        "Id": name + "-cid",
        "Name": "/" + name,
        "Image": runner.CLIENT_IMAGE,
        "Config": {"Labels": {"costflow.test.owner": runner.OWNER}},
        "HostConfig": {
            "Memory": 256 * runner.MIB,
            "MemorySwap": 256 * runner.MIB,
            "NanoCpus": 500000000,
            "NetworkMode": runner.NETWORK,
            "ReadonlyRootfs": True,
        },
        "NetworkSettings": {"Networks": {"fixed": {"NetworkID": runner.NETWORK}}},
        "State": {"Running": True, "Pid": 123, "OOMKilled": False},
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("Binds", ["/host:/work"]),
        ("PortBindings", {"5432/tcp": [{}]}),
        ("Privileged", True),
        ("Memory", 0),
        ("MemorySwap", -1),
        ("NanoCpus", 0),
        ("NetworkMode", "host"),
        ("ReadonlyRootfs", False),
        ("PidMode", "host"),
        ("CapAdd", ["ALL"]),
    ],
)
def test_reject_resource_or_host_escape(field, value):
    item = target()
    item["HostConfig"][field] = value
    with pytest.raises(ValueError):
        runner.validate_container(
            item, runner.CLIENT, runner.CLIENT_IMAGE, 256 * runner.MIB, 500000000
        )


def test_exact_target_and_network():
    item = target()
    runner.validate_container(item, runner.CLIENT, runner.CLIENT_IMAGE, 256 * runner.MIB, 500000000)
    item["Config"]["Labels"]["costflow.test.owner"] = "archive"
    with pytest.raises(ValueError):
        runner.validate_container(
            item, runner.CLIENT, runner.CLIENT_IMAGE, 256 * runner.MIB, 500000000
        )
    net = {
        "Id": runner.NETWORK,
        "Internal": True,
        "IPAM": {"Config": [{"Subnet": "10.254.92.0/28", "Gateway": "10.254.92.1"}]},
    }
    runner.validate_network(net)
    net["Internal"] = False
    with pytest.raises(ValueError):
        runner.validate_network(net)


def fake_docker(items, *, timeout_stop=False):
    calls = []

    def call(argv, **kwargs):
        assert argv[1] == "--config" and argv[3] == "--host"
        assert argv[4] == "npipe:////./pipe/dockerDesktopLinuxEngine"
        argv = ["docker", *argv[5:]]
        calls.append(argv)
        if argv[1] == "stop":
            if timeout_stop:
                raise subprocess.TimeoutExpired(argv, 1)
            item = next(v for v in items.values() if v["Id"] == argv[-1])
            item["State"].update(Running=False, Pid=0)
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        item = items.get(argv[-1]) or next((v for v in items.values() if v["Id"] == argv[-1]), None)
        if item is None:
            return SimpleNamespace(
                returncode=1, stdout=b"", stderr=b"no such object: " + argv[-1].encode()
            )
        return SimpleNamespace(returncode=0, stdout=json.dumps([item]).encode(), stderr=b"")

    return call, calls


def test_success_and_already_stopped_retained(tmp_path):
    items = {runner.CLIENT: target(), runner.DB: target(runner.DB)}
    items[runner.DB]["State"].update(Running=False, Pid=0)
    call, calls = fake_docker(items)
    report = runner.stop_retained(tmp_path, time.monotonic() + 30, call)
    assert report["confirmed"] and report["deleted"] is False
    assert len([a for a in calls if a[1] == "stop"]) == 1
    assert not any(a[1] in ("rm", "prune", "kill") for a in calls)


def test_uncertain_stop_not_reissued_across_outer_cleanup(tmp_path):
    items = {runner.CLIENT: target(), runner.DB: target(runner.DB)}
    call, calls = fake_docker(items, timeout_stop=True)
    assert not runner.stop_retained(tmp_path, time.monotonic() + 30, call)["confirmed"]
    initial = len(calls)
    assert not runner.stop_retained(tmp_path, time.monotonic() + 30, call)["confirmed"]
    assert not any(a[1] == "stop" for a in calls[initial:])


def test_cleanup_continues_after_one_wrong_owner(tmp_path):
    items = {runner.CLIENT: target(), runner.DB: target(runner.DB)}
    items[runner.CLIENT]["Config"]["Labels"]["costflow.test.owner"] = "someone-else"
    call, calls = fake_docker(items)
    report = runner.stop_retained(tmp_path, time.monotonic() + 30, call)
    assert not report["confirmed"] and report["targets"][1]["confirmed"]
    assert [a[-1] for a in calls if a[1] == "stop"] == [items[runner.DB]["Id"]]


def test_client_driver_compile_bounded_argv_and_exact_role_checks():
    manifest = {"bundle_files": {f"file{i}": "a" * 64 for i in range(2000)}}
    source = runner.client_source(copy.deepcopy(manifest), "10.254.92.3", "12345")
    compile(source, "client", "exec")
    assert len(source) < 12000
    assert "costflow_business" in source and "pg_control_system()" in source
    assert "COSTFLOW_TEST_RETAIN_SCHEMAS']='1'" in source
    assert "drop schema" not in source.lower()
    assert "tests.contract_captured_business_work" in source


def test_client_fixture_url_contract():
    import ast
    from urllib.parse import urlparse

    source = runner.client_source({}, "10.254.92.3", "12345")
    tree = ast.parse(source)
    values = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if (
                isinstance(target, ast.Subscript)
                and isinstance(target.slice, ast.Constant)
                and target.slice.value
                in ("COSTFLOW_TEST_POSTGRES_DSN", "COSTFLOW_TEST_POSTGRES_ADMIN_DSN")
            ):
                values[target.slice.value] = eval(
                    compile(ast.Expression(node.value), "url", "eval"), {"host": "10.254.92.3"}
                )
    assert len(values) == 2
    for value in values.values():
        parsed = urlparse(value)
        assert (
            parsed.scheme == "postgresql"
            and parsed.hostname == "10.254.92.3"
            and parsed.path == "/costflow_shadow"
        )
        assert parsed.port == 5432 and parsed.username in ("postgres", "costflow_business")


@pytest.mark.parametrize("fault", [None, "missing", "corrupt", "invalid_json"])
def test_native_artifact_export_is_required_and_verified(tmp_path, fault):
    import base64
    import hashlib

    raw = b'{"metrics":{"amount":123}}' if fault != "invalid_json" else b"not-json"
    item = {
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "base64": base64.b64encode(raw).decode(),
    }
    report = {
        "artifacts": {
            name: dict(item)
            for name in ("selected-975-facts.json", "selected-975-native-views.json")
        }
    }
    if fault == "missing":
        report["artifacts"].pop("selected-975-facts.json")
    if fault == "corrupt":
        report["artifacts"]["selected-975-facts.json"]["sha256"] = "0" * 64
    if fault:
        with pytest.raises(ValueError):
            runner.export_artifacts(report, tmp_path)
    else:
        receipt = runner.export_artifacts(report, tmp_path)
        assert len(receipt) == 2 and (tmp_path / "selected-975-facts.json").read_bytes() == raw
