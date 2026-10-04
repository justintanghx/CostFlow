"""Owner gh transport contract: all subprocesses and waits are injected, offline."""

import datetime as dt
import json
import subprocess

import pytest

from scripts import install_fixed_signing_entry as installer

PRIVATE = b"TEST_ONLY_PRIVATE_BODY_HEADER_STDERR_DO_NOT_PRINT"
NETWORK = b'Get "https://api.github.com/repos/justintanghx/CostFlow-Signing": read tcp 127.0.0.1:443: connection reset by peer'
VARIABLE = "/actions/variables/COSTFLOW_FIXED_AUTHORITY_JSON"


def reply(status=200, payload=b"{}", *, code=None, headers=(), stderr=b""):
    raw = (f"HTTP/2.0 {status} Response\n".encode()
           + b"Content-Type: application/json\r\nX-Private: " + PRIVATE + b"\r\n"
           + b"".join(name + b": " + value + b"\r\n" for name, value in headers)
           + b"\r\n" + payload)
    return subprocess.CompletedProcess([], int(status >= 300) if code is None else code, raw, stderr)


@pytest.fixture
def transport(monkeypatch):
    class Fake:
        def __init__(self):
            self.queue = []
            self.calls = []
            self.waits = []

        def run(self, args, **kwargs):
            assert args[:7] == ["gh", "api", "--hostname", "github.com", "--method", args[5], "--include"]
            assert kwargs["capture_output"] and not kwargs["check"] and kwargs["timeout"] == 45
            assert "GH_DEBUG" not in kwargs["env"]
            self.calls.append({"method": args[5], "endpoint": args[11], "stdin": kwargs["input"]})
            value = self.queue.pop(0)
            if isinstance(value, BaseException):
                raise value
            return value
    fake = Fake()
    monkeypatch.setenv("GH_DEBUG", "api")
    monkeypatch.setattr(installer.subprocess, "run", fake.run)
    monkeypatch.setattr(installer.time, "sleep", fake.waits.append)
    return fake


@pytest.mark.parametrize("status", [400, 401, 403, 404, 408, 409, 422, 301])
@pytest.mark.parametrize("method", ["GET", "POST", "PATCH"])
def test_terminal_http_never_retries(transport, capsys, status, method):
    transport.queue = [reply(status, PRIVATE, stderr=PRIVATE)]
    with pytest.raises(installer.GhError) as caught:
        installer.Gh("Install").call(method, VARIABLE)
    assert len(transport.calls) == 1 and transport.waits == []
    assert caught.value.diagnostic["http_status"] == status
    assert caught.value.diagnostic["category"] == "http-error"
    assert PRIVATE.decode() not in json.dumps(caught.value.diagnostic) + str(caught.value) + capsys.readouterr().err


@pytest.mark.parametrize("framing", ["headers", "legacy-stderr"])
def test_expected_missing_variable_is_not_failure(transport, framing):
    transport.queue = [reply(404, PRIVATE) if framing == "headers" else
                       subprocess.CompletedProcess([], 1, b'{"message":"Not Found"}', PRIVATE + b" (HTTP 404)")]
    api = installer.Gh()
    assert api.call("GET", VARIABLE, missing=True) is None
    assert len(transport.calls) == 1 and transport.waits == []
    assert api.last_api["category"] == "expected-missing" and api.last_api["http_status"] == 404


def test_optional404_ignores_irrelevant_retry_schedule(transport):
    transport.queue = [reply(404, PRIVATE, headers=((b"Retry-After", PRIVATE), (b"retry-after", b"2")))]
    assert installer.Gh().call("GET", VARIABLE, missing=True) is None
    assert len(transport.calls) == 1 and transport.waits == []


@pytest.mark.parametrize("raw", [b"HTTP/1.1 200 OK\r\n\r\n{}", b"HTTP/2.0 200 OK\n\r\n{}"])
def test_headerless_http_framing_is_valid(transport, raw):
    transport.queue = [subprocess.CompletedProcess([], 0, raw, b"")]
    assert installer.Gh().call("GET", VARIABLE) == {}


@pytest.mark.parametrize("status", [500, 502, 503, 504, 505, 599])
def test_transient_http_has_exactly_two_backoffs(transport, capsys, status):
    transport.queue = [reply(status, PRIVATE), reply(status, PRIVATE), reply(200, b'{"value":"present"}')]
    assert installer.Gh().call("GET", VARIABLE) == {"value": "present"}
    assert len(transport.calls) == 3 and transport.waits == [1, 2]
    events = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [row["api"]["attempt"] for row in events] == [1, 2]
    assert [row["api"]["http_status"] for row in events] == [status, status]
    assert PRIVATE.decode() not in json.dumps(events)


def test_exhausted_transient_read_retains_exact_last_context(transport):
    transport.queue = [reply(503)] * 3
    with pytest.raises(installer.GhError) as caught:
        installer.Gh().call("GET", VARIABLE)
    assert len(transport.calls) == 3 and transport.waits == [1, 2]
    row = caught.value.diagnostic
    assert row == {"stage": "Check.fixed-variable", "method": "GET", "endpoint": installer.PREFIX + VARIABLE,
                   "sequence": 1, "attempt": 3, "http_status": 503, "exit_code": 1, "category": "http-error"}


@pytest.mark.parametrize("message", [
    b"read tcp 127.0.0.1:443: connection reset by peer", b"dial tcp 127.0.0.1:443: i/o timeout",
    b"read tcp 127.0.0.1:443: wsarecv: An existing connection was forcibly closed by the remote host.",
    b"EOF", b"unexpected EOF", b"net/http: TLS handshake timeout", b"context deadline exceeded",
    b"context deadline exceeded (Client.Timeout exceeded while awaiting headers)",
])
def test_only_explicit_transient_network_read_retries(transport, message):
    stderr = b'Get "https://api.github.com/repos/justintanghx/CostFlow-Signing": ' + message
    transport.queue = [subprocess.CompletedProcess([], 1, b"", stderr), reply(404)]
    assert installer.Gh().call("GET", VARIABLE, missing=True) is None
    assert len(transport.calls) == 2 and transport.waits == [1]


@pytest.mark.parametrize("stderr", [b"", PRIVATE, b"connection reset by peer", b"unexpected EOF", b"gh auth login",
                                     b'Get "https://other.example/path": EOF',
                                     b'Get "https://api.github.com/path": tls: failed to verify certificate',
                                     b'Get "https://api.github.com/path": dial tcp: lookup api.github.com: no such host'])
def test_unknown_or_nontransient_no_status_does_not_guess(transport, stderr):
    transport.queue = [subprocess.CompletedProcess([], 1, PRIVATE, stderr)]
    with pytest.raises(installer.GhError) as caught:
        installer.Gh().call("GET", VARIABLE, missing=True)
    assert len(transport.calls) == 1 and transport.waits == []
    assert caught.value.diagnostic["http_status"] is None
    assert PRIVATE.decode() not in str(caught.value) + json.dumps(caught.value.diagnostic)


@pytest.mark.parametrize("status", [401, 403, 404])
def test_terminal_http_has_priority_over_network_words(transport, status):
    transport.queue = [reply(status, PRIVATE, stderr=NETWORK)]
    with pytest.raises(installer.GhError):
        installer.Gh().call("GET", VARIABLE)
    assert len(transport.calls) == 1 and transport.waits == []


@pytest.mark.parametrize("code", [2, 3, 4])
def test_other_cli_exit_codes_do_not_become_network_retry(transport, code):
    transport.queue = [subprocess.CompletedProcess([], code, b"", NETWORK)]
    with pytest.raises(installer.GhError):
        installer.Gh().call("GET", VARIABLE)
    assert len(transport.calls) == 1 and transport.waits == []


def test_retry_wait_failure_does_not_issue_another_api(transport, monkeypatch):
    transport.queue = [reply(503)]
    def interrupted(_delay):
        raise OSError(PRIVATE.decode())
    monkeypatch.setattr(installer.time, "sleep", interrupted)
    with pytest.raises(installer.GhError, match="INSTALL_API_RETRY_WAIT_INTERRUPTED") as caught:
        installer.Gh().call("GET", VARIABLE)
    assert len(transport.calls) == 1 and caught.value.diagnostic["http_status"] == 503
    assert PRIVATE.decode() not in str(caught.value) + json.dumps(caught.value.diagnostic)


@pytest.mark.parametrize("method", ["POST", "PATCH"])
@pytest.mark.parametrize("fault", ["http503", "http429", "network", "timeout", "bad-json", "spawn", "subprocess"])
def test_every_write_failure_has_one_attempt(transport, method, fault):
    transport.queue = [{
        "http503": reply(503, PRIVATE), "http429": reply(429, PRIVATE, headers=((b"Retry-After", b"1"),)),
        "network": subprocess.CompletedProcess([], 1, b"", NETWORK),
        "timeout": subprocess.TimeoutExpired([], 45, output=PRIVATE, stderr=PRIVATE),
        "bad-json": reply(201, PRIVATE), "spawn": OSError(PRIVATE.decode()),
        "subprocess": subprocess.SubprocessError(PRIVATE.decode()),
    }[fault]]
    with pytest.raises(installer.GhError) as caught:
        installer.Gh("Install").call(method, "/git/blobs", {"private_fixture": PRIVATE.decode()})
    assert len(transport.calls) == 1 and transport.waits == []
    assert caught.value.diagnostic["attempt"] == 1 and caught.value.diagnostic["method"] == method
    assert PRIVATE.decode() not in str(caught.value) + json.dumps(caught.value.diagnostic)


@pytest.mark.parametrize("status", [201, 204])
def test_write_empty_success_keeps_original_semantics(transport, status):
    transport.queue = [reply(status, b"")]
    assert installer.Gh("Install").call("POST", "/actions/variables", {"name": "fixture", "value": "fixture"}) == {}
    assert len(transport.calls) == 1 and transport.waits == []


@pytest.mark.parametrize("payload,code", [(b"", "INSTALL_API_EMPTY_RESPONSE"), (b"[]", "INSTALLATION_JSON_OBJECT"),
                                         (b'{"a":1,"a":2}', "INSTALLATION_JSON_DUPLICATE"),
                                         (b'{"a":NaN}', "INSTALLATION_JSON_NONFINITE"),
                                         (b'{"a":"\xff"}', "INSTALL_API_JSON_RESPONSE"),
                                         (PRIVATE, "INSTALL_API_JSON_RESPONSE")])
def test_json_and_empty_read_failures_have_endpoint_without_retry(transport, payload, code):
    transport.queue = [reply(200, payload, stderr=PRIVATE)]
    with pytest.raises(installer.GhError, match=code) as caught:
        installer.Gh().call("GET", VARIABLE)
    assert len(transport.calls) == 1 and transport.waits == []
    assert caught.value.diagnostic["http_status"] == 200
    assert caught.value.diagnostic["endpoint"] == installer.PREFIX + VARIABLE
    assert PRIVATE.decode() not in str(caught.value) + json.dumps(caught.value.diagnostic)


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("value,delay", [(b"0", 1), (b"2", 2), (b"60", 60)])
def test_retry_after_seconds_are_honored(transport, status, value, delay):
    transport.queue = [reply(status, headers=((b"Retry-After", value),)), reply()]
    assert installer.Gh().call("GET", VARIABLE) == {}
    assert transport.waits == [delay] and len(transport.calls) == 2


def test_retry_after_http_date_and_rate_reset_both_apply(transport, monkeypatch):
    now = dt.datetime(2026, 10, 4, 12, 0, 0, tzinfo=dt.UTC).timestamp()
    monkeypatch.setattr(installer.time, "time", lambda: now)
    transport.queue = [reply(429, headers=((b"Retry-After", b"Sun, 04 Oct 2026 12:00:05 GMT"),
                                           (b"X-RateLimit-Remaining", b"0"),
                                           (b"X-RateLimit-Reset", str(int(now + 9)).encode()))), reply()]
    assert installer.Gh().call("GET", VARIABLE) == {}
    assert transport.waits == [9]


@pytest.mark.parametrize("headers,code", [
    (((b"Retry-After", b"61"),), "INSTALL_API_RETRY_WAIT_LIMIT"),
    (((b"Retry-After", PRIVATE),), "INSTALL_API_RETRY_SCHEDULE"),
    (((b"Retry-After", b"-1"),), "INSTALL_API_RETRY_SCHEDULE"),
    (((b"Retry-After", b"2"), (b"retry-after", b"3")), "INSTALL_API_RETRY_SCHEDULE"),
    (((b"X-RateLimit-Remaining", b"0"),), "INSTALL_API_RETRY_SCHEDULE"),
])
def test_invalid_or_too_long_schedule_stops_before_retry(transport, headers, code):
    transport.queue = [reply(429, headers=headers)]
    with pytest.raises(installer.GhError, match=code) as caught:
        installer.Gh().call("GET", VARIABLE)
    assert len(transport.calls) == 1 and transport.waits == []
    assert caught.value.diagnostic["http_status"] == 429
    assert PRIVATE.decode() not in str(caught.value) + json.dumps(caught.value.diagnostic)


def test_429_without_schedule_waits_one_minute_then_stops_at_bound(transport):
    transport.queue = [reply(429), reply(429)]
    with pytest.raises(installer.GhError, match="INSTALL_API_RETRY_WAIT_LIMIT"):
        installer.Gh().call("GET", VARIABLE)
    assert transport.waits == [60] and len(transport.calls) == 2


@pytest.mark.parametrize("fault,status,code", [
    (subprocess.TimeoutExpired([], 45, output=PRIVATE, stderr=PRIVATE), None, "INSTALL_API_PROCESS_TIMEOUT"),
    (subprocess.TimeoutExpired([], 45, output=b"HTTP/2.0 403 Forbidden\n", stderr=PRIVATE), 403, "INSTALL_API_PROCESS_TIMEOUT"),
    (OSError(PRIVATE.decode()), None, "INSTALL_API_PROCESS_START"),
    (subprocess.SubprocessError(PRIVATE.decode()), None, "INSTALL_API_PROCESS_FAILURE"),
])
def test_process_failures_never_become_guessed_transport(transport, fault, status, code):
    transport.queue = [fault]
    with pytest.raises(installer.GhError, match=code) as caught:
        installer.Gh().call("GET", VARIABLE)
    assert len(transport.calls) == 1 and transport.waits == []
    assert caught.value.diagnostic["http_status"] == status
    assert PRIVATE.decode() not in str(caught.value) + json.dumps(caught.value.diagnostic)


@pytest.mark.parametrize("raw,stderr", [(b"{}", b""), (b"HTTP/2.0 200 OK\nNo separator", b""),
                                       (b"HTTP/2.0 200 OK\nX: y\r\n\r\n{}", b"(HTTP 403)")])
def test_bad_or_missing_response_framing_never_retries(transport, raw, stderr):
    transport.queue = [subprocess.CompletedProcess([], 0, raw, stderr)]
    with pytest.raises(installer.GhError, match="INSTALL_API_RESPONSE_HEADERS"):
        installer.Gh().call("GET", VARIABLE)
    assert len(transport.calls) == 1 and transport.waits == []


def test_truncated_http_success_read_can_retry(transport):
    transport.queue = [reply(200, b'{"partial":', code=1, stderr=b"unexpected EOF"), reply()]
    assert installer.Gh().call("GET", VARIABLE) == {}
    assert transport.waits == [1] and len(transport.calls) == 2


@pytest.mark.parametrize("body", [object(), {"bad": float("nan")}])
def test_bad_request_never_starts_process(transport, body):
    with pytest.raises(installer.GhError, match="INSTALL_API_REQUEST_JSON"):
        installer.Gh("Install").call("POST", "/git/blobs", body)
    assert transport.calls == [] and transport.waits == []


def test_debug_disabled_and_existing_owner_auth_preserved(transport, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "TEST_ONLY_OWNER_AUTH")
    original = installer.subprocess.run
    def verify(args, **kwargs):
        assert kwargs["env"].get("GH_TOKEN") == "TEST_ONLY_OWNER_AUTH"
        return original(args, **kwargs)
    monkeypatch.setattr(installer.subprocess, "run", verify)
    transport.queue = [reply()]
    assert installer.Gh().call("GET", "") == {}


def test_public_cli_failure_contains_safe_stage_status_only(transport, monkeypatch, capsys, tmp_path):
    import sys
    monkeypatch.setattr(sys, "argv", ["installer", "--package", str(tmp_path), "--manifest-sha256", "0" * 64,
                                      "--output", str(tmp_path / "never-created"), "--artifact-id", "1",
                                      "--authorization-batch", "0" * 64, "--owner-available-weighted-minutes", "70"])
    monkeypatch.setattr(installer, "check", lambda api, *_args: api.call("GET", VARIABLE))
    transport.queue = [reply(403, PRIVATE, stderr=PRIVATE)]
    assert installer.main() == 2
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["api"]["endpoint"] == installer.PREFIX + VARIABLE and result["api"]["http_status"] == 403
    assert result["api"]["stage"] == "Check.fixed-variable" and result["api"]["attempt"] == 1
    assert PRIVATE.decode() not in captured.out + captured.err


def test_schema_failure_identifies_last_api_as_context(transport, monkeypatch, capsys, tmp_path):
    import sys
    monkeypatch.setattr(sys, "argv", ["installer", "--package", str(tmp_path), "--manifest-sha256", "0" * 64,
                                      "--output", str(tmp_path / "never-created"), "--artifact-id", "1",
                                      "--authorization-batch", "0" * 64, "--owner-available-weighted-minutes", "70"])
    def invalid_schema(api, *_args):
        return api.call("GET", "")["full_name"]
    monkeypatch.setattr(installer, "check", invalid_schema)
    transport.queue = [reply()]
    assert installer.main() == 2
    result = json.loads(capsys.readouterr().out)
    assert result["reason_code"] == "INSTALLATION_CHECK_OR_WRITE_STOP"
    assert result["last_api"]["endpoint"] == installer.PREFIX and result["last_api"]["http_status"] == 200
    assert "api" not in result
