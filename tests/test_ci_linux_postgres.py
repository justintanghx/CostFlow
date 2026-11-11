"""Hosted Linux PostgreSQL ownership is tested without Docker or real databases."""

import json
import subprocess

import pytest

from scripts import ci_linux_postgres as fixture


class FakeDocker:
    def __init__(self, output):
        self.output, self.actual, self.calls = output, None, []

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        text, code = "", 0
        if command[1:3] == ["image", "inspect"]:
            text = fixture.PG_ID + "|linux|amd64"
        elif command[1] == "create":
            record = json.loads((self.output / "main.json").read_text())
            self.actual = {
                "id": "b" * 64,
                "name": "/" + record["name"],
                "image": fixture.PG_ID,
                "labels": record["labels"],
                "auto_remove": False,
                "network_mode": "bridge",
                "networks": {},
                "memory": 768 * 1024**2,
                "nano_cpus": 1_000_000_000,
                "bindings": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": ""}]},
                "ports": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "58743"}]},
                "running": False,
                "oom_killed": False,
                "exit_code": 0,
            }
            assert record["state"] == "creating" and record["id"] is None
            assert "POSTGRES_PASSWORD" in command
            assert kwargs["env"]["POSTGRES_PASSWORD"] not in repr(command)
            (self.output / "main.cid").write_text(self.actual["id"])
        elif command[1] == "inspect":
            if self.actual:
                text = json.dumps(self.actual)
            else:
                code = 1
        elif command[1] == "start":
            assert json.loads((self.output / "main.json").read_text())["id"] == self.actual["id"]
            self.actual["running"] = True
            self.actual["networks"] = {"bridge": {"IPAddress": "172.17.0.2"}}
        elif command[1] == "stop":
            assert command[-1] == self.actual["id"]
            self.actual["running"] = False
        elif command[1] != "exec":
            raise AssertionError(command[:2])
        return subprocess.CompletedProcess(
            command, code, text, "No such object: " + command[-1] if code else ""
        )


def start(tmp_path, monkeypatch):
    (tmp_path / "owned-containers").mkdir()
    docker = FakeDocker(tmp_path)
    monkeypatch.setattr(fixture, "run", docker)
    return docker, fixture.create_main(tmp_path, "a" * 40)


def test_owned_main_registers_before_start_and_derives_loopback_ephemeral_binding(
    tmp_path, monkeypatch
):
    docker, env = start(tmp_path, monkeypatch)
    assert env["COSTFLOW_TEST_CONTAINER_PG_ID"] == "b" * 64
    assert "127.0.0.1:58743/costflow_shadow" in env["COSTFLOW_TEST_POSTGRES_DSN"]
    assert env["PGPASSWORD"] not in (tmp_path / "main.json").read_text()
    assert not list(tmp_path.glob("*.env"))
    assert fixture.cleanup(tmp_path)
    assert docker.actual["running"] is False
    assert docker.actual["auto_remove"] is False
    assert not any(command[1] == "rm" for command in docker.calls)


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", "c" * 64),
        ("image", "wrong"),
        ("auto_remove", True),
        ("name", "/other"),
        ("network_mode", "other"),
        ("labels", {}),
        ("memory", 0),
    ],
)
def test_identity_mismatch_refuses_main_stop(tmp_path, monkeypatch, field, value):
    docker, _ = start(tmp_path, monkeypatch)
    docker.actual[field] = value
    assert not fixture.cleanup(tmp_path)
    assert not any(command[1] == "stop" for command in docker.calls)


def test_sidecar_cleanup_error_does_not_skip_main_stop(tmp_path, monkeypatch):
    docker, _ = start(tmp_path, monkeypatch)

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic sidecar failure")

    monkeypatch.setattr(fixture, "cleanup_recorded_containers", fail)
    assert not fixture.cleanup(tmp_path)
    assert docker.actual["running"] is False


def test_uncertain_create_absence_is_not_clean_success(tmp_path, monkeypatch):
    docker, _ = start(tmp_path, monkeypatch)
    record = json.loads((tmp_path / "main.json").read_text())
    record.update(id=None, state="creating")
    (tmp_path / "main.json").write_text(json.dumps(record))
    docker.actual = None
    assert not fixture.cleanup(tmp_path)


def test_source_identity_required_before_any_command(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(fixture, "run", lambda *args, **kwargs: calls.append(args))
    with pytest.raises(RuntimeError, match="source commit"):
        fixture.create_main(tmp_path, "not-a-commit")
    assert not calls


def test_unbound_sidecar_create_cannot_be_reported_clean(tmp_path, monkeypatch):
    docker, _ = start(tmp_path, monkeypatch)
    directory = tmp_path / "owned-containers" / "synthetic"
    directory.mkdir()
    path = directory / "ownership.json"
    path.write_text(json.dumps({"container_id": None, "status": "creating"}))

    def mark_absent(*args, **kwargs):
        path.write_text(json.dumps({"container_id": None, "status": "absent"}))

    monkeypatch.setattr(fixture, "cleanup_recorded_containers", mark_absent)
    assert not fixture.cleanup(tmp_path)
    assert not docker.actual["running"]


def test_cidfile_mismatch_refuses_start(tmp_path, monkeypatch):
    (tmp_path / "owned-containers").mkdir()
    docker = FakeDocker(tmp_path)

    def mismatch(command, **kwargs):
        result = docker(command, **kwargs)
        if command[1] == "create":
            (tmp_path / "main.cid").write_text("c" * 64)
        return result

    monkeypatch.setattr(fixture, "run", mismatch)
    with pytest.raises(RuntimeError, match="cidfile"):
        fixture.create_main(tmp_path, "a" * 40)
    assert not any(command[1] == "start" for command in docker.calls)


def test_malformed_sidecar_record_does_not_skip_other_cleanup(tmp_path, monkeypatch):
    docker, _ = start(tmp_path, monkeypatch)
    directory = tmp_path / "owned-containers" / "synthetic"
    directory.mkdir()
    (directory / "ownership.json").write_text("invalid JSON")
    called = []
    monkeypatch.setattr(
        fixture, "cleanup_recorded_containers", lambda *args, **kwargs: called.append(True)
    )
    assert not fixture.cleanup(tmp_path)
    assert called == [True]
    assert not docker.actual["running"]
