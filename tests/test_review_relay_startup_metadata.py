"""Startup metadata availability must not relax relay identity or deadline gates."""
from types import SimpleNamespace

import pytest
from test_real_auth_stack import fake_stack

from scripts import real_auth_stack as stack


@pytest.mark.parametrize("states,deadline,expected", [
    (["ready"], None, None),
    (["empty", "ready"], None, None),
    (["empty"], None, "relay:process_identity"),
    (["empty"], 100.03, "relay:process_identity"),
    (["wrong_creation"], None, "relay:process_identity"),
    (["wrong_argv"], None, "relay:process_identity"),
    (["wrong_owner"], None, "relay:process_identity"),
    (["empty_foreign_owner"], None, "relay:process_identity"),
    (["argv_without_owner"], None, "relay:process_identity"),
    (["exited"], None, "relay:process_exited"),
])
def test_new_relay_waits_for_unreadable_metadata_without_accepting_foreign_identity_or_exceeding_deadline(
        monkeypatch, states, deadline, expected):
    owner, _ = fake_stack(monkeypatch)
    owner.deadline = deadline
    endpoint = {"service": "postgres", "ip": "127.0.0.1"}
    monkeypatch.setattr(owner, "owned_endpoint", lambda service: endpoint)
    clock, sleeps, calls = [100.0], [], [0]
    monkeypatch.setattr(stack.time, "monotonic", lambda: clock[0])

    def sleep(seconds):
        assert 0 < seconds <= 0.01
        sleeps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(stack.time, "sleep", sleep)
    child = SimpleNamespace(pid=987654321)
    child.poll = lambda: 1 if states == ["exited"] else None

    def popen(argv, **kwargs):
        child.args = argv
        assert kwargs["env"]["COSTFLOW_AUTH_RUN_ID"] == owner.run_id
        return child

    monkeypatch.setattr(stack.subprocess, "Popen", popen)

    def identity(pid):
        assert pid == child.pid
        index = calls[0]
        calls[0] += 1
        state = "record" if index == 0 else states[min(index - 1, len(states) - 1)]
        argv = [] if state in {"empty", "empty_foreign_owner"} else child.args
        if state == "wrong_argv":
            argv = ["foreign"]
        marker = None if state in {"empty", "argv_without_owner"} else owner.run_id
        if state in {"wrong_owner", "empty_foreign_owner"}:
            marker = "foreign"
        return SimpleNamespace(
            create_time=lambda: 124.0 if state == "wrong_creation" else 123.0,
            cmdline=lambda: argv,
            environ=lambda: {} if marker is None else {"COSTFLOW_AUTH_RUN_ID": marker},
            net_connections=lambda kind: [SimpleNamespace(status="LISTEN", laddr=SimpleNamespace(
                ip="127.0.0.1", port=owner.sockets[-1].getsockname()[1]))],
        )

    monkeypatch.setattr(stack.psutil, "Process", identity)
    try:
        if expected is None:
            port = owner.owned_loopback_port("postgres", 5432)
            assert port == owner.sockets[-1].getsockname()[1]
            owner.verify_relays()  # All retained identity and listener gates run.
        else:
            with pytest.raises(stack.contract.RehearsalBlocked, match=expected):
                owner.owned_loopback_port("postgres", 5432)
        elapsed = clock[0] - 100.0
        if states == ["empty"]:
            limit = 1 if deadline is None else deadline - 100.0
            assert limit <= elapsed <= limit + 0.000001
        elif states == ["empty", "ready"]:
            assert 0 < elapsed < 1
        else:
            assert elapsed == 0 and sleeps == []
    finally:
        # This unit fixture launches no process and owns only its socket.
        for sock in owner.sockets:
            sock.close()
        assert all(sock.fileno() == -1 for sock in owner.sockets)
