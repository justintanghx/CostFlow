"""Offline stage failures and strict public projection; no native children/API."""
import copy
import json
import socket
import subprocess

import pytest
from test_cloud_windows_payload_functional import READBACK_SECRET

from scripts import cloud_velopack_fixture as packer
from scripts import cloud_windows_acceptance as qa
from scripts import cloud_windows_historical_diagnostic as historical
from scripts import cloud_windows_stage_diagnostics as stage_api

pytest_plugins = ["test_cloud_windows_payload_functional"]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("Stage tests cannot connect"))


@pytest.mark.parametrize("stage", stage_api.STAGES)
@pytest.mark.parametrize("known", [False, True])
def test_each_stage_failure_reaches_real_main_safe_summary_and_stdout(readback_entry, monkeypatch, stage, known):
    entry = readback_entry
    # The real immutable intake/CMS fixture reaches pack; only the OS flow is fake.
    cp = "pack-call" if stage == "pack_readback" else "cleanup-source" if stage == "cleanup" else "window-policy"
    code = "updater-window-observed" if stage == "updater_progress" else "operation-failed"
    error = (stage_api.FunctionalStageError(cp, code, READBACK_SECRET) if known else
             type("PRIVATE_EXCEPTION_NAME", (Exception,), {})(READBACK_SECRET))
    error.returncode = error.api_body = error.raw_receipt = READBACK_SECRET
    def pack(*_a, **_k):
        if stage == "pack_readback":
            raise error
        return {"synthetic": True}
    monkeypatch.setattr(packer, "pack_verified_payload", pack)
    def flow(_context, _packed, _root, _source, _started, stages, _readings, **kwargs):
        progress = kwargs["stage_diagnostics"]
        progress.enter(stage, cp)
        if stage == "cleanup":
            stages["cleanup"] = "failed"
            progress.failed(error)
            kwargs["diagnostic"]["cleanup_failures"] = 1
            return
        stages[stage] = "blocked"
        progress.failed(error)
        raise error
    monkeypatch.setattr(qa, "functional_native_flow", flow)
    result, report = entry.run()
    assert report["stages"]["payload_readback"] == "passed"
    assert result["stage_diagnostics"] == report["stage_diagnostics"]
    assert report["stage_diagnostics"][stage] == stage_api.row(cp, code if known else "operation-failed")
    assert report["stages"][stage] in {"blocked", "failed"}
    assert report["functional_passed"] is False
    with pytest.raises(RuntimeError):
        qa.check_shipping_observed_summary(entry.output / "reports/summary.json",
            result["summary"]["sha256"], {"commit": "a" * 40, "tree": "b" * 40}, 1)


@pytest.mark.parametrize("code,checkpoint", sorted(stage_api.GUARD_CHECKPOINTS.items()))
def test_all_fixed_native_guard_codes_match_only_their_checkpoint(code, checkpoint):
    progress = stage_api.FunctionalStageDiagnostics()
    stage = next(s for s in stage_api.STAGES if checkpoint in stage_api.STAGE_CHECKPOINTS[s])
    progress.enter(stage, checkpoint)
    error = stage_api.FunctionalStageError(checkpoint, code, READBACK_SECRET)
    error.raw_receipt = READBACK_SECRET
    progress.failed(error)
    states = {stage: "blocked"}
    assert progress.public(states)[stage]["failure_code"] == code
    assert READBACK_SECRET not in json.dumps(progress.public(states))
    other = "stage-entry"
    assert stage_api.safe_failure(error, other) == "operation-failed"


@pytest.mark.parametrize("stage", stage_api.STAGES)
@pytest.mark.parametrize("change", ["missing-row", "extra-row", "extra-field", "missing-field", "checkpoint", "code",
    "role", "wrong-cp-code", "completed-failure", "not-executed-failure", "boolean-exit", "float-exit",
    "string-exit", "huge-exit", "non-setup-exit"])
def test_strict_projection_refuses_sensitive_missing_types_and_aliases(observed_receipt, stage, change):
    path, source = observed_receipt
    value = json.loads(path.read_bytes())
    item = value["stage_diagnostics"][stage]
    if change == "missing-row":
        del value["stage_diagnostics"][stage]
    elif change == "extra-row":
        value["stage_diagnostics"][READBACK_SECRET] = copy.deepcopy(item)
    elif change == "extra-field":
        item["api_body"] = READBACK_SECRET
    elif change == "missing-field":
        del item["checkpoint"]
    elif change == "checkpoint":
        item["checkpoint"] = READBACK_SECRET
    elif change == "code":
        item["failure_code"] = READBACK_SECRET
    elif change == "role":
        item["role"] = READBACK_SECRET
    elif change == "wrong-cp-code":
        item.update(checkpoint="stage-entry", failure_code="native-flow-nf39-rejected")
    elif change == "completed-failure":
        item.update(checkpoint="completed", failure_code="operation-failed")
    elif change == "not-executed-failure":
        item.update(checkpoint="not-executed", failure_code="operation-failed")
    elif change == "non-setup-exit":
        # Even Setup stages are prohibited from borrowing a different stage's fact.
        target = "cleanup" if stage in stage_api.SETUP_STAGES else stage
        value["stage_diagnostics"][target]["setup_exit_code"] = 0
    else:
        item["setup_exit_code"] = {"boolean-exit": False, "float-exit": 0.0, "string-exit": READBACK_SECRET,
                                  "huge-exit": 2**64}[change]
    path.write_text(json.dumps(value))
    for checker in (qa.check_safe_functional_summary,
                    lambda p, h, s: qa.check_shipping_observed_summary(p, h, s, 1)):
        with pytest.raises((RuntimeError, ValueError, KeyError)):
            checker(path, qa.digest(path), source)


@pytest.mark.parametrize("change", ["missing", "null", "list", "duplicate", "cross-stage", "wrong-role", "unknown-updater"])
def test_stage_object_and_observed_stop_remain_strict(observed_receipt, change):
    path, source = observed_receipt
    value = json.loads(path.read_bytes())
    if change == "missing":
        del value["stage_diagnostics"]
    elif change in {"null", "list"}:
        value["stage_diagnostics"] = None if change == "null" else []
    elif change == "cross-stage":
        value["stage_diagnostics"]["updater_progress"] = stage_api.row("setup-exit", "native-flow-nf39-rejected")
    elif change == "wrong-role":
        value["stages"]["ordinary_setup_upgrade"] = "blocked"
        value["stage_diagnostics"]["ordinary_setup_upgrade"] = stage_api.row("setup-launch", "operation-failed", "baseline-setup")
    elif change == "unknown-updater":
        value["stage_diagnostics"]["updater_progress"]["failure_code"] = "operation-failed"
    raw = json.dumps(value)
    if change == "duplicate":
        raw = raw.replace('"stage_diagnostics": {', '"stage_diagnostics": null, "stage_diagnostics": {')
    path.write_text(raw)
    if change == "unknown-updater":
        assert qa.check_safe_functional_summary(path, qa.digest(path), source)["safe_public_summary"]
    else:
        with pytest.raises((RuntimeError, ValueError, KeyError)):
            qa.check_safe_functional_summary(path, qa.digest(path), source)
    with pytest.raises((RuntimeError, ValueError, KeyError)):
        qa.check_shipping_observed_summary(path, qa.digest(path), source, 1)


@pytest.mark.parametrize("units", [None, False, 0.0, READBACK_SECRET, -(2**31)-1, 2**32])
def test_setup_terminal_does_not_read_exception_values_or_non_int(units):
    progress = stage_api.FunctionalStageDiagnostics()
    progress.enter("baseline_for_shipping", "setup-exit")
    progress.setup_returncode(units)
    assert progress.rows["baseline_for_shipping"]["setup_exit_code"] is None


@pytest.mark.parametrize("code", [0, 1, 1603, -(2**31), 2**32 - 1])
def test_setup_terminal_is_stage_local_and_keeps_first_failure(code):
    progress = stage_api.FunctionalStageDiagnostics()
    progress.enter("baseline_for_shipping", "setup-exit")
    progress.setup_returncode(code)
    progress.failed(stage_api.FunctionalStageError("setup-exit", "native-flow-nf39-rejected", READBACK_SECRET))
    first = copy.deepcopy(progress.rows["baseline_for_shipping"])
    progress.advance("gui-witness")
    progress.setup_returncode(code + 1)
    progress.failed(Exception(READBACK_SECRET))
    progress.enter("cleanup", "cleanup-source")
    progress.failed(Exception(READBACK_SECRET))
    assert progress.rows["baseline_for_shipping"] == first
    assert progress.rows["cleanup"]["setup_exit_code"] is None
    progress.enter("ordinary_setup_upgrade", "setup-launch")
    assert progress.rows["ordinary_setup_upgrade"]["setup_exit_code"] is None


@pytest.mark.parametrize("tamper", ["subclass", "unknown-code", "alias-code", "wrong-checkpoint", "str-trap"])
def test_unknown_or_forged_error_never_reads_message_or_class_name(tamper):
    class StringTrap:
        def __eq__(self, _):
            pytest.fail("Must type-check before equality")
        def __str__(self):
            pytest.fail("Never stringify private value")
    error = stage_api.FunctionalStageError("setup-exit", "native-flow-nf39-rejected", READBACK_SECRET)
    if tamper == "subclass":
        error = type("PRIVATE_EXCEPTION_NAME", (stage_api.FunctionalStageError,), {})("setup-exit", "native-flow-nf39-rejected", READBACK_SECRET)
    elif tamper == "unknown-code":
        error.failure_code = READBACK_SECRET
    elif tamper == "alias-code":
        error.failure_code = StringTrap()
    elif tamper == "wrong-checkpoint":
        error.checkpoint = StringTrap()
    else:
        class PRIVATE_EXCEPTION_NAME(Exception):
            def __str__(self):
                pytest.fail("Never stringify an unknown error")
        error = PRIVATE_EXCEPTION_NAME(READBACK_SECRET)
    assert stage_api.safe_failure(error, "setup-exit") == "operation-failed"


@pytest.mark.parametrize("stage", sorted(stage_api.SETUP_STAGES))
def test_real_fake_native_setup_nonzero_is_coded_without_changing_block(native_flow_simulation, monkeypatch, stage):
    sim = native_flow_simulation
    original = sim.Process.poll
    def poll(process):
        if "Setup.exe" in process.path.name and sim.progress.stage == stage and process.returncode is None:
            process.exit(1603)
        return original(process)
    monkeypatch.setattr(sim.Process, "poll", poll)
    with pytest.raises(RuntimeError, match="Setup failed"):
        sim.run()
    facts = sim.progress.public(sim.stages)
    assert sim.stages[stage] == "blocked"
    assert facts[stage] == stage_api.row("setup-exit", "native-flow-nf39-rejected",
                                       "candidate-setup" if stage in {"candidate_first_install", "ordinary_setup_upgrade"} else "baseline-setup", 1603)
    assert sim.stages["cleanup"] == "failed"


def test_real_fake_native_setup_timeout_leaves_natural_exit_null(native_flow_simulation, monkeypatch):
    sim = native_flow_simulation
    original = sim.Process.poll
    monkeypatch.setattr(sim.Process, "poll", lambda process:
        None if "Setup.exe" in process.path.name and process.returncode is None else original(process))
    with pytest.raises(RuntimeError, match="Setup timeout"):
        sim.run(scope="shipping-observation")
    facts = sim.progress.public(sim.stages)
    assert facts["baseline_for_shipping"]["checkpoint"] == "setup-wait"
    assert facts["baseline_for_shipping"]["failure_code"] == "native-flow-nf38-rejected"
    assert facts["baseline_for_shipping"]["setup_exit_code"] is None
    assert sim.stages["cleanup"] == "failed"


@pytest.mark.parametrize("stage", sorted(stage_api.SETUP_STAGES))
def test_real_fake_native_inventory_failure_retains_setup_zero(native_flow_simulation, monkeypatch, stage):
    sim = native_flow_simulation
    inventory = packer.signing.inventory_rows
    def drift(path):
        rows = inventory(path)
        if sim.progress.stage == stage and path.name == "current":
            return rows[:-1]
        return rows
    monkeypatch.setattr(packer.signing, "inventory_rows", drift)
    with pytest.raises(RuntimeError, match="inventory differs"):
        sim.run()
    facts = sim.progress.public(sim.stages)
    assert facts[stage] == stage_api.row("installed-inventory", "native-flow-nf28-rejected", setup_exit_code=0)


@pytest.mark.parametrize("mode,stage,checkpoint,code", [
    ("ui_preflight", "login_update_preflight", "update-readiness", "operation-failed"),
    ("ui_preflight_expiry", "shipping_update_now", "update-readiness", "native-flow-nf40-rejected"),
    ("missing_restart", "automatic_restart", "gui-witness", "native-flow-nf32-rejected"),
    ("progress", "updater_progress", "window-policy", "updater-window-observed"),
])
def test_real_fake_native_update_failures_keep_original_no_fallback(native_flow_simulation, mode, stage, checkpoint, code):
    sim = native_flow_simulation
    with pytest.raises(RuntimeError):
        sim.run(mode, scope="shipping-observation")
    facts = sim.progress.public(sim.stages)
    assert facts[stage]["checkpoint"] == checkpoint and facts[stage]["failure_code"] == code
    assert sim.stages["profile_preserved"] == "not-executed"
    assert all(sim.stages[s] == "not-executed" for s in ("candidate_first_install", "baseline_for_setup", "ordinary_setup_upgrade"))


def test_unknown_native_window_failure_keeps_setup_zero_and_sensitive_body_private(native_flow_simulation, monkeypatch):
    sim = native_flow_simulation
    observe = historical.observe_windows
    def fail(*args, **kwargs):
        if sim.launches:
            raise ValueError(READBACK_SECRET)
        return observe(*args, **kwargs)
    monkeypatch.setattr(historical, "observe_windows", fail)
    with pytest.raises(ValueError):
        sim.run(scope="shipping-observation")
    facts = sim.progress.public(sim.stages)
    assert facts["baseline_for_shipping"] == stage_api.row("window-snapshot", "operation-failed", setup_exit_code=0)
    assert READBACK_SECRET not in json.dumps(facts)


@pytest.mark.parametrize("code", sorted(historical.INFRA_CODES))
def test_existing_fixed_infrastructure_code_is_projected_without_receipt_body(code):
    error = historical.InfrastructureFailure(code, {})
    error.receipt["conditions"] = error.receipt["exception_kind"] = READBACK_SECRET
    assert stage_api.safe_failure(error, "window-policy", infrastructure_error_type=historical.InfrastructureFailure) == "historical-" + code
    assert stage_api.safe_failure(error, "pack-call", infrastructure_error_type=historical.InfrastructureFailure) == "operation-failed"
    error.receipt["infrastructure_code"] = READBACK_SECRET
    assert stage_api.safe_failure(error, "window-policy", infrastructure_error_type=historical.InfrastructureFailure) == "operation-failed"


@pytest.mark.parametrize("kind,expected", [("exit", "command-nonzero-exit"), ("timeout", "command-timeout"),
    ("zero", "operation-failed"), ("bool", "operation-failed"), ("alias", "operation-failed")])
def test_command_failure_code_never_projects_command_arguments_or_body(kind, expected):
    error = subprocess.TimeoutExpired([READBACK_SECRET], 1, output=READBACK_SECRET, stderr=READBACK_SECRET) if kind == "timeout" else subprocess.CalledProcessError(
        {"exit": 23, "zero": 0, "bool": True, "alias": READBACK_SECRET}.get(kind, 23), [READBACK_SECRET], output=READBACK_SECRET, stderr=READBACK_SECRET)
    assert stage_api.safe_failure(error, "pack-call") == expected
    assert stage_api.safe_failure(error, "setup-exit") == "operation-failed"


def test_baseline_post_install_inventory_failure_is_not_hidden_by_pass(native_flow_simulation, monkeypatch):
    sim = native_flow_simulation
    original = packer.signing.inventory_rows
    def inventory(path):
        if path.name == "current" and sim.stages["baseline_for_shipping"] == "passed":
            return original(path)[:-1]
        return original(path)
    monkeypatch.setattr(packer.signing, "inventory_rows", inventory)
    with pytest.raises(RuntimeError, match="inventory differs"):
        sim.run(scope="shipping-observation")
    facts = sim.progress.public(sim.stages)
    assert sim.stages["baseline_for_shipping"] == "passed"
    assert sim.stages["login_update_preflight"] == "blocked"
    assert facts["baseline_for_shipping"] == stage_api.row("completed", setup_exit_code=0)
    assert facts["login_update_preflight"] == stage_api.row("installed-inventory", "native-flow-nf28-rejected")


def test_restart_close_failure_is_not_hidden_by_pass(native_flow_simulation, monkeypatch):
    sim = native_flow_simulation
    original = qa.native_close
    def close(*args, **kwargs):
        if sim.stages["automatic_restart"] == "passed":
            kwargs["before_close"](kwargs["window"])
            raise ValueError(READBACK_SECRET)
        return original(*args, **kwargs)
    monkeypatch.setattr(qa, "native_close", close)
    with pytest.raises(ValueError):
        sim.run(scope="shipping-observation")
    facts = sim.progress.public(sim.stages)
    assert sim.stages["automatic_restart"] == "passed" and sim.stages["second_cold_gui"] == "blocked"
    assert facts["automatic_restart"] == stage_api.row("completed")
    assert facts["second_cold_gui"] == stage_api.row("gui-close", "operation-failed")


@pytest.mark.parametrize("role", ["baseline-setup", "baseline-image", "baseline-updater", "candidate-setup", "candidate-stub", "candidate-updater"])
@pytest.mark.parametrize("checkpoint", sorted(stage_api.NATIVE_CHECKPOINTS))
def test_pre_setup_pe_failure_keeps_exact_role_without_claiming_setup(native_flow_simulation, monkeypatch, role, checkpoint):
    sim = native_flow_simulation
    original = qa.observe_functional_pe
    def pe(*args, **kwargs):
        progress = kwargs["readback"]
        progress.advance(checkpoint)
        if sim.progress.rows[sim.progress.stage]["role"] == role:
            raise qa.PayloadReadbackError(checkpoint, READBACK_SECRET)
        return original(*args, **kwargs)
    monkeypatch.setattr(qa, "observe_functional_pe", pe)
    with pytest.raises(qa.PayloadReadbackError) as failure:
        sim.run(scope="shipping-observation")
    code = {"native-call": "native-call-rejected", "native-policy": "native-policy-blocked", "cms": "cms-rejected",
            "final-file-readback": "final-file-readback-rejected"}[checkpoint]
    assert not sim.launches
    # Preparation is before native flow's finally. The real outer run records
    # this active-stage refusal; exercise that handoff without an OS entry.
    assert sim.stages["baseline_for_shipping"] == "not-executed"
    sim.progress.failed(failure.value, stage="baseline_for_shipping")
    sim.stages["baseline_for_shipping"] = "blocked"
    assert sim.progress.public(sim.stages)["baseline_for_shipping"] == stage_api.row(checkpoint, code, role)
    assert sim.stages["login_update_preflight"] == "not-executed"
    assert sim.diagnostic["owned_cleanup_completed"] is False


@pytest.mark.parametrize("state", ["passed", "not-executed"])
def test_recorded_first_failure_cannot_project_completed_or_absent(state):
    progress = stage_api.FunctionalStageDiagnostics()
    progress.enter("baseline_for_shipping", "setup-exit")
    progress.failed(ValueError(READBACK_SECRET))
    with pytest.raises(RuntimeError, match="cannot project"):
        progress.public({"baseline_for_shipping": state})


def test_command_error_dictionary_subclass_cannot_supply_exit_value():
    class Trap(dict):
        def get(self, *_):
            pytest.fail("Never read an attribute dictionary subclass")
    error = subprocess.CalledProcessError(23, READBACK_SECRET)
    error.__dict__ = Trap(error.__dict__)
    assert stage_api.safe_failure(error, "pack-call") == "operation-failed"


def test_background_watcher_failure_has_its_own_checkpoint_until_consumed(native_flow_simulation, monkeypatch):
    import psutil

    sim = native_flow_simulation
    identity = [1]
    pending = []
    monkeypatch.setattr(qa.threading, "get_ident", lambda: identity[0])
    original = psutil.process_iter
    class Thread:
        def __init__(self, *, target, **_):
            self.target, self.ident = target, None
        def start(self):
            self.ident = 2
            pending.append(self.target)
        def join(self, **_):
            pass
        def is_alive(self):
            return False
    poll = sim.Process.poll
    def terminal(process):
        if pending:
            before = copy.deepcopy(sim.progress.rows)
            identity[0] = 2
            try:
                pending.pop()()
            finally:
                identity[0] = 1
            assert sim.progress.rows == before
        return poll(process)
    def discovery(*args):
        if identity[0] == 2:
            # The callback runs after scope activates the first owned root.
            return [None] * 513
        return original(*args)
    monkeypatch.setattr(qa.threading, "Thread", Thread)
    monkeypatch.setattr(psutil, "process_iter", discovery)
    monkeypatch.setattr(sim.Process, "poll", terminal)
    with pytest.raises(RuntimeError, match="watcher failed"):
        sim.run(scope="shipping-observation")
    facts = sim.progress.public(sim.stages)
    assert facts["baseline_for_shipping"] == stage_api.row("process-discovery", "native-flow-nf11-rejected", setup_exit_code=0)
    assert sim.stages["cleanup"] == "failed"
    assert READBACK_SECRET not in json.dumps(facts)


@pytest.mark.parametrize("stage", sorted(stage_api.SETUP_STAGES))
@pytest.mark.parametrize("exit_code", [0, 1603])
def test_setup_terminal_fact_reaches_entry_projection_and_stdout(readback_entry, monkeypatch, stage, exit_code):
    entry = readback_entry
    cp = "setup-exit" if exit_code else "installed-inventory"
    code = "native-flow-nf39-rejected" if exit_code else "native-flow-nf28-rejected"
    role = ("candidate-setup" if stage in {"candidate_first_install", "ordinary_setup_upgrade"} else "baseline-setup") if exit_code else None
    monkeypatch.setattr(packer, "pack_verified_payload", lambda *_a, **_k: {})
    def flow(_context, _packed, _root, _source, _started, stages, _readings, **kwargs):
        progress = kwargs["stage_diagnostics"]
        progress.enter(stage, cp, role)
        progress.setup_returncode(exit_code)
        error = stage_api.FunctionalStageError(cp, code, READBACK_SECRET)
        progress.failed(error)
        stages[stage] = "blocked"
        raise error
    monkeypatch.setattr(qa, "functional_native_flow", flow)
    result, report = entry.run()
    fact = stage_api.row(cp, code, role, exit_code)
    assert result["stage_diagnostics"][stage] == report["stage_diagnostics"][stage] == fact
    assert report["functional_passed"] is False


@pytest.mark.parametrize("timeout", [False, True])
def test_pack_command_failure_reaches_entry_projection_without_body(readback_entry, monkeypatch, timeout):
    error = subprocess.TimeoutExpired(READBACK_SECRET, 1, output=READBACK_SECRET, stderr=READBACK_SECRET) if timeout else subprocess.CalledProcessError(
        23, READBACK_SECRET, output=READBACK_SECRET, stderr=READBACK_SECRET)
    def pack(*_a, **_k):
        raise error
    monkeypatch.setattr(packer, "pack_verified_payload", pack)
    result, report = readback_entry.run()
    fact = stage_api.row("pack-call", "command-timeout" if timeout else "command-nonzero-exit")
    assert result["stage_diagnostics"]["pack_readback"] == report["stage_diagnostics"]["pack_readback"] == fact
