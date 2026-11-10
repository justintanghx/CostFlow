"""Pure delayed-ready/permanent-failure checks; no HTTP, Docker or sleep."""

import ast
import importlib.util
import io
import subprocess
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

PATH = Path(__file__).resolve().parent / "release_controller_fixture" / "readiness_probe.py"
SPEC = importlib.util.spec_from_file_location("fixture_readiness_for_test", PATH)
PROBE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROBE)


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class Response:
    def __init__(self, status=200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def test_delayed_start_retries_refusal_timeout_503_then_requires_200():
    clock = Clock()
    sequence = [ConnectionRefusedError(), TimeoutError(), "503", 200]
    timeouts = []

    def opener(url, *, timeout):
        timeouts.append(timeout)
        clock.now += 0.1
        step = sequence.pop(0)
        if isinstance(step, BaseException):
            raise step
        if step == "503":
            raise HTTPError(url, 503, "synthetic not ready", {}, io.BytesIO(b""))
        return Response(step)

    PROBE.wait_for_http200(
        "http://127.0.0.1/",
        total_seconds=2,
        opener=opener,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    assert not sequence
    assert len(timeouts) == 4
    assert all(0 < value <= 2 for value in timeouts)
    assert clock.now < 2


@pytest.mark.parametrize("failure", ["503", "refused", "timeout", "non-200-response"])
def test_permanent_failure_is_bounded_and_never_passes(failure):
    clock = Clock()
    attempts = []

    def opener(url, *, timeout):
        attempts.append(timeout)
        clock.now += min(0.1, timeout)
        if failure == "503":
            raise HTTPError(url, 503, "synthetic permanent failure", {}, io.BytesIO(b""))
        if failure == "refused":
            raise ConnectionRefusedError()
        if failure == "timeout":
            raise TimeoutError()
        return Response(204)

    with pytest.raises(RuntimeError, match="without HTTP 200"):
        PROBE.wait_for_http200(
            "http://127.0.0.1/",
            total_seconds=1,
            opener=opener,
            clock=clock.time,
            sleeper=clock.sleep,
        )
    assert clock.now <= 1.0000001
    assert 1 <= len(attempts) <= 5


def test_late_http200_does_not_bypass_total_deadline():
    clock = Clock()

    def opener(_url, *, timeout):
        assert timeout == 1
        clock.now = 1.1
        return Response()

    with pytest.raises(RuntimeError, match="deadline"):
        PROBE.wait_for_http200(
            "http://127.0.0.1/",
            total_seconds=1,
            opener=opener,
            clock=clock.time,
            sleeper=clock.sleep,
        )


@pytest.mark.parametrize("seconds", [0, -1, True, float("inf"), float("nan"), 31])
def test_unbounded_or_invalid_interval_refuses_before_request(seconds):
    with pytest.raises(ValueError, match="bounded"):
        PROBE.wait_for_http200(
            "http://127.0.0.1/",
            total_seconds=seconds,
            opener=lambda *_args, **_kwargs: pytest.fail("No request allowed"),
        )


def test_generated_internal_and_external_programs_use_identical_wait_body(monkeypatch, capsys):
    external = PROBE.build_readiness_program("http://127.0.0.1:54321/")
    internal = PROBE.build_readiness_program(
        "http://127.0.0.1:8080/", container_name="costflow-2426-rehearsal-synthetic-api"
    )
    commands = []

    def run(argv, **kwargs):
        assert argv[:2] == ["docker", "exec"]
        assert kwargs == {"check": True, "capture_output": True, "timeout": 35}
        commands.append(argv)
        return SimpleNamespace(stdout=b"PASS\n")

    monkeypatch.setattr(subprocess, "run", run)
    exec(compile(internal, "fixture internal probe", "exec"), {})
    assert capsys.readouterr().out == "PASS\n"
    inner = commands[0][-1]

    def get_body(code):
        return next(node for node in ast.parse(code).body if isinstance(node, ast.FunctionDef))

    assert ast.dump(get_body(inner)) == ast.dump(get_body(external))
    assert "http://127.0.0.1:8080/" in inner
    assert "http://127.0.0.1:54321/" in external


@pytest.mark.parametrize("failure", ["exit", "timeout"])
def test_generated_internal_failure_cannot_print_pass(monkeypatch, capsys, failure):
    code = PROBE.build_readiness_program("http://127.0.0.1/", container_name="synthetic-api")

    def run(argv, **_kwargs):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(argv, 35)
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises((subprocess.TimeoutExpired, subprocess.CalledProcessError)):
        exec(compile(code, "fixture internal probe", "exec"), {})
    assert capsys.readouterr().out == ""
