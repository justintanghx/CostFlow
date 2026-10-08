"""Synthetic retained failure evidence; no native observation, interaction or admission."""

import copy
from pathlib import PureWindowsPath

import pytest
from test_cloud_windows_paging_ack import SOURCE, Backend, approval, disappeared, notice

from scripts import cloud_windows_paging_ack as a


@pytest.fixture(autouse=True)
def windows_fixture_path_semantics(monkeypatch):
    monkeypatch.setattr(a.diagnostic, "Path", PureWindowsPath)


def failed_packet(monkeypatch, tmp_path):
    snapshot = notice(monkeypatch)
    context = {}
    result = a.execute_once(
        Backend(snapshot, failure="prepare"),
        approval(),
        SOURCE,
        tmp_path / "once.json",
        failure_context=context,
    )
    return {
        "schema": a.FAILURE_OBSERVATION_SCHEMA,
        "source": SOURCE,
        "action_result": result,
        "failure_context": context,
        "observation_validated": True,
        "observer_checks": {},
        "last_observation": {
            "schema": a.diagnostic.WINDOW_OBSERVATION_SCHEMA,
            "source": SOURCE,
            "snapshots": [snapshot, copy.deepcopy(snapshot)],
        },
    }


@pytest.mark.parametrize("has_notice", [False, True])
def test_ordinary_rejection_retains_existing_predicate_without_action(
    monkeypatch, tmp_path, has_notice
):
    snapshot = notice(monkeypatch)
    if not has_notice:
        snapshot = disappeared(snapshot)
    snapshot["passive"]["signers"]["10"]["trusted"] = False
    backend, context = Backend(snapshot), {}
    result = a.execute_once(
        backend, approval(), SOURCE, tmp_path / "once.json", failure_context=context
    )
    assert result["failure"] == "paging.post_warning_or_unknown"
    assert result["invokes"] == 0 and result["attempt_consumed"] is False
    assert "prepare" not in backend.events and "invoke" not in backend.events
    assert context["phase"] == "select_before"
    rejection = context["ordinary_rejection"]
    assert rejection["owner_pid"] == 10
    assert rejection["notice_owner_excluded"] is has_notice
    assert rejection["diagnostics"]["predicate"] == "passive.role.contract03.p02"
    observation = {
        "schema": a.diagnostic.WINDOW_OBSERVATION_SCHEMA,
        "source": SOURCE,
        "snapshots": [snapshot, copy.deepcopy(snapshot)],
    }
    path = tmp_path / "once.failure.json"
    a.write_failure_observation(path, SOURCE, result, context, observation)
    saved = a.read_failure_observation(path, SOURCE, result)
    assert saved["last_observation"] == observation and saved["failure_context"] == context
    assert not (tmp_path / "once.json").exists()


@pytest.mark.parametrize("mutation", ["source", "phase", "predicate", "root", "pair", "result"])
def test_private_failure_witness_rejects_forged_bindings(monkeypatch, tmp_path, mutation):
    packet = failed_packet(monkeypatch, tmp_path)
    if mutation == "source":
        packet["source"] = {**SOURCE, "commit": "d" * 40}
    elif mutation == "phase":
        packet["failure_context"]["phase"] = "unmeasured private caption"
    elif mutation in {"predicate", "root"}:
        packet["failure_context"]["ordinary_rejection"] = {
            "window_hwnd": 700 if mutation == "predicate" else 999,
            "owner_pid": 50,
            "notice_owner_excluded": False,
            "diagnostics": {"predicate": "unmeasured caption"} if mutation == "predicate" else {},
        }
    elif mutation == "pair":
        packet["last_observation"]["snapshots"] = packet["last_observation"]["snapshots"][:1]
    else:
        packet["action_result"]["may_enter_ordinary_historical_gates"] = True
    with pytest.raises((a.PagingFailure, a.diagnostic.ObserverPrimitiveFailure)):
        a.validate_failure_observation(packet, SOURCE)


def test_bounded_exclusive_failure_write_never_consumes_action(monkeypatch, tmp_path):
    packet = failed_packet(monkeypatch, tmp_path)
    path = tmp_path / "once.failure.json"

    def write():
        a.write_failure_observation(
            path,
            SOURCE,
            packet["action_result"],
            packet["failure_context"],
            packet["last_observation"],
        )

    monkeypatch.setattr(a, "FAILURE_OBSERVATION_BYTES", 10)
    with pytest.raises(a.PagingFailure):
        write()
    assert not path.exists() and not (tmp_path / "once.json").exists()
    monkeypatch.setattr(a, "FAILURE_OBSERVATION_BYTES", 256 * 1024)
    write()
    original = path.read_bytes()
    with pytest.raises(FileExistsError):
        write()
    assert path.read_bytes() == original and not (tmp_path / "once.json").exists()


def test_first_invoke_failure_phase_survives_post_capture_and_close(monkeypatch, tmp_path):
    backend, context = Backend(notice(monkeypatch), failure="timeout"), {}
    result = a.execute_once(
        backend, approval(), SOURCE, tmp_path / "once.json", failure_context=context
    )
    assert result["invokes"] == 1 and result["attempt_consumed"] is True
    assert context == {"phase": "invoke", "ordinary_rejection": None}
    assert backend.captures == 3 and backend.events[-1] == "close"


def test_native_capture_retains_two_actual_calls_without_extra_reads(monkeypatch):
    snapshot = notice(monkeypatch)
    observations, calls = [snapshot, copy.deepcopy(snapshot)], []
    monkeypatch.setattr(a.diagnostic, "selfcheck_source", lambda *_: None)

    def capture(*_):
        calls.append("read")
        return observations[len(calls) - 1]

    monkeypatch.setattr(a.diagnostic, "native_window_observation", capture)
    backend = a.NativeBackend(SOURCE)
    backend.capture()
    assert calls == ["read", "read"]
    assert backend.last_observation["snapshots"][0] is observations[0]
    assert backend.last_observation["snapshots"][1] is observations[1]
    assert observations[0] is not observations[1]
    assert backend.observation_validated is True


def test_partial_capture_keeps_actual_first_read_and_checks_without_complete_claim(
    monkeypatch, tmp_path
):
    packet = failed_packet(monkeypatch, tmp_path)
    first = packet["last_observation"]["snapshots"][0]
    monkeypatch.setattr(a.diagnostic, "selfcheck_source", lambda *_: None)
    calls = []

    def capture(checks, _):
        calls.append("read")
        checks["guard.session"] = {"status": "observed"}
        if len(calls) == 2:
            raise a.diagnostic.ObserverPrimitiveFailure(
                "snapshot.desktop.close", OSError(5, "private")
            )
        return first

    monkeypatch.setattr(a.diagnostic, "native_window_observation", capture)
    backend = a.NativeBackend(SOURCE)
    context = {}
    result = a.execute_once(
        backend, approval(), SOURCE, tmp_path / "once.json", failure_context=context
    )
    assert result["failure"] == "paging.snapshot" and result["invokes"] == 0
    assert backend.last_observation["snapshots"] == [first]
    assert backend.observation_validated is False and calls == ["read", "read"]
    path = tmp_path / "once.failure.json"
    a.write_failure_observation(
        path,
        SOURCE,
        result,
        context,
        backend.last_observation,
        observation_validated=False,
        observer_checks=backend.checks,
    )
    saved = a.read_failure_observation(path, SOURCE, result)
    assert saved["observation_validated"] is False
    assert saved["observer_checks"] == backend.checks
    assert saved["last_observation"]["snapshots"] == [first]


def test_owned_launcher_retains_failure_snapshot_in_existing_private_receipt(monkeypatch, tmp_path):
    packet = failed_packet(monkeypatch, tmp_path)
    ledger = tmp_path / "once.json"
    monkeypatch.setattr(a, "hosted_contract", lambda *_: None)
    monkeypatch.setattr(a, "native_ledger", lambda: ledger)
    monkeypatch.setattr(a.diagnostic, "selfcheck_source", lambda *_: None)
    monkeypatch.setattr(
        a.diagnostic, "observation_command", lambda _: tuple(str(i) for i in range(13))
    )

    def worker(args, metadata, outgoing, errors):
        a.write_failure_observation(
            ledger.with_suffix(".failure.json"),
            SOURCE,
            packet["action_result"],
            packet["failure_context"],
            packet["last_observation"],
        )
        outgoing.write(a.canonical(packet["action_result"]))
        outgoing.flush()
        metadata.update(exit_code=0, timed_out=False, worker_terminated=False)
        for key in (
            "worker_reaped",
            "direct_worker",
            "worker_ready",
            "image_same",
            "hash_same",
            "parent_same",
            "birth_stable",
            "argv0_path_same",
            "argv_tail_same",
        ):
            metadata[key] = True

    monkeypatch.setattr(a.diagnostic, "observation_process", worker)
    result = a.launch(approval(), SOURCE)
    assert result["private_failure_observation"] == packet
    assert result["action"]["failure"] == "paging.pattern"
    assert result["ledger"]["consumed_or_uncertain"] is False
    assert result["worker_runtime"]["worker_reaped"] is True


@pytest.mark.parametrize("peer", ["missing", "malformed", "oversize", "wrong_result", "permission"])
def test_peer_evidence_failure_keeps_validated_primary_action(monkeypatch, tmp_path, peer):
    packet = failed_packet(monkeypatch, tmp_path)
    ledger = tmp_path / "once.json"
    monkeypatch.setattr(a, "hosted_contract", lambda *_: None)
    monkeypatch.setattr(a, "native_ledger", lambda: ledger)
    monkeypatch.setattr(a.diagnostic, "selfcheck_source", lambda *_: None)
    monkeypatch.setattr(
        a.diagnostic, "observation_command", lambda _: tuple(str(i) for i in range(13))
    )

    def worker(args, metadata, outgoing, errors):
        path = ledger.with_suffix(".failure.json")
        if peer == "malformed":
            path.write_bytes(b"partial")
        elif peer == "oversize":
            path.write_bytes(b"x" * (a.FAILURE_OBSERVATION_BYTES + 1))
        elif peer == "wrong_result":
            changed = copy.deepcopy(packet)
            changed["action_result"]["failure"] = "paging.body"
            path.write_bytes(a.canonical(changed))
        outgoing.write(a.canonical(packet["action_result"]))
        outgoing.flush()
        metadata.update(exit_code=0, timed_out=False, worker_terminated=False)
        for key in (
            "worker_reaped",
            "direct_worker",
            "worker_ready",
            "image_same",
            "hash_same",
            "parent_same",
            "birth_stable",
            "argv0_path_same",
            "argv_tail_same",
        ):
            metadata[key] = True

    monkeypatch.setattr(a.diagnostic, "observation_process", worker)
    if peer == "permission":
        original_is_file = a.Path.is_file

        def is_file(path):
            if str(path).endswith((".proof.json", ".failure.json")):
                raise PermissionError(5, "private filesystem detail")
            return original_is_file(path)

        monkeypatch.setattr(a.Path, "is_file", is_file)
    with pytest.raises(a.PagingFailure) as caught:
        a.launch(approval(), SOURCE)
    assert caught.value.code == "paging.pattern"
    evidence = caught.value.evidence
    assert evidence["action"] == packet["action_result"]
    assert evidence["first_detail"] == packet["action_result"]["failure_detail"]
    assert evidence["evidence_debt"] is not None
    assert evidence["dispatch_uncertain"] is True
    if peer in {"malformed", "oversize", "wrong_result", "permission"}:
        assert evidence.get("private_failure_observation") is None


def test_final_ledger_read_failure_records_its_own_phase(monkeypatch, tmp_path):
    snapshot = disappeared(notice(monkeypatch))
    context = {}

    class Ledger:
        calls = 0

        def exists(self):
            self.calls += 1
            if self.calls == 2:
                raise OSError(5, "private")
            return False

    result = a.execute_once(
        Backend(snapshot), approval(), SOURCE, Ledger(), failure_context=context
    )
    assert result["failure"] == "paging.attempt" and result["attempt_consumed"] is True
    assert result["outcome"] == "blocked" and result["may_enter_ordinary_historical_gates"] is False
    assert context == {"phase": "ledger_readback", "ordinary_rejection": None}
