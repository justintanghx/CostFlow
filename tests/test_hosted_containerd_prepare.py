"""The image-store switch cannot target a desktop, self-hosted runner or busy daemon."""

import json
from types import SimpleNamespace

import pytest

from scripts import prepare_hosted_containerd as setup


def hosted_env(tmp_path):
    return {
        "GITHUB_ACTIONS": "true",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Linux",
        "GITHUB_REPOSITORY": "justintanghx/CostFlow",
        "RUNNER_TEMP": str(tmp_path),
    }


@pytest.mark.parametrize(
    "defect", ["desktop", "self-hosted", "not-actions", "other-repo", "not-root", "no-temp"]
)
def test_non_hosted_or_unprivileged_context_is_refused(tmp_path, defect):
    env, platform, uid = hosted_env(tmp_path), "linux", 0
    if defect == "desktop":
        platform = "win32"
    elif defect == "self-hosted":
        env["RUNNER_ENVIRONMENT"] = "self-hosted"
    elif defect == "not-actions":
        env["GITHUB_ACTIONS"] = "false"
    elif defect == "other-repo":
        env["GITHUB_REPOSITORY"] = "other/repo"
    elif defect == "not-root":
        uid = 1001
    else:
        env.pop("RUNNER_TEMP")
    with pytest.raises(RuntimeError):
        setup.hosted_guard(env, platform, uid)


def test_feature_change_preserves_other_configuration():
    before = {
        "hosts": ["unix:///var/run/docker.sock"],
        "tlsverify": True,
        "features": {"buildkit": False},
        "debug": False,
    }
    after = setup.enable_feature(before)
    assert after == {**before, "features": {"buildkit": False, "containerd-snapshotter": True}}
    assert before["features"] == {"buildkit": False}


@pytest.mark.parametrize("resource", ["container", "volume", "network"])
def test_existing_resources_block_preparation(monkeypatch, resource):
    def docker(*args):
        if args[0] == resource:
            return "retained-resource"
        return "bridge\nhost\nnone" if args[0] == "network" else ""

    monkeypatch.setattr(setup, "docker", docker)
    with pytest.raises(RuntimeError):
        setup.empty_runner()


def test_already_active_store_never_rewrites_or_restarts(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "hosted_guard", lambda *args: None)
    monkeypatch.setattr(setup, "empty_runner", lambda: None)
    monkeypatch.setattr(setup, "containerd_store", lambda: True)
    calls = []
    monkeypatch.setattr(setup, "command", lambda *args: calls.append(args))
    monkeypatch.setattr(setup, "CONFIG", tmp_path / "must-not-exist.json")
    assert setup.prepare() == {"verified": True, "changed": False, "socket": setup.SOCKET}
    assert not calls and not setup.CONFIG.exists()


def test_empty_hosted_runner_changes_only_feature_then_verifies(tmp_path, monkeypatch):
    path = tmp_path / "daemon.json"
    original = {"debug": False, "features": {"buildkit": True}, "iptables": True}
    path.write_text(json.dumps(original))
    monkeypatch.setattr(setup, "CONFIG", path)
    monkeypatch.setattr(setup.os, "listxattr", lambda path: [], raising=False)
    monkeypatch.setattr(setup, "hosted_guard", lambda *args: None)
    checks = []
    monkeypatch.setattr(setup, "empty_runner", lambda: checks.append(True))
    states = iter([False, True])
    monkeypatch.setattr(setup, "containerd_store", lambda: next(states))
    calls = []
    monkeypatch.setattr(setup, "command", lambda command: calls.append(command))
    result = setup.prepare()
    assert result["verified"] and result["changed"]
    assert len(checks) == 3
    assert calls == [["systemctl", "restart", "docker"]]
    assert json.loads(path.read_text()) == setup.enable_feature(original)
    assert result["changed_setting"] == "features.containerd-snapshotter"


def test_extended_permissions_refuse_configuration_replacement(tmp_path, monkeypatch):
    path = tmp_path / "daemon.json"
    path.write_text("{}")
    monkeypatch.setattr(setup, "CONFIG", path)
    monkeypatch.setattr(setup, "hosted_guard", lambda *args: None)
    monkeypatch.setattr(setup, "empty_runner", lambda: None)
    monkeypatch.setattr(setup, "containerd_store", lambda: False)
    monkeypatch.setattr(
        setup.os, "listxattr", lambda path: ["system.posix_acl_access"], raising=False
    )
    calls = []
    monkeypatch.setattr(setup, "command", lambda *args: calls.append(args))
    with pytest.raises(RuntimeError, match="extended attributes"):
        setup.prepare()
    assert path.read_text() == "{}" and not calls


def test_guard_runs_before_any_daemon_access(monkeypatch):
    monkeypatch.setattr(setup, "sys", SimpleNamespace(platform="win32"))
    calls = []
    monkeypatch.setattr(setup, "empty_runner", lambda: calls.append(True))
    with pytest.raises(RuntimeError):
        setup.prepare()
    assert not calls
