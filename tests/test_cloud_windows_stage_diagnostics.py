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


@pytest.mark.parametrize(
    "variant,primitive",
    [
        ("approved", None),
        ("trust-booleans", "passive.role.contract03.p02"),
        ("foreground-helper", "passive.role.contract10.p03"),
        ("baseline-metadata-absent", "passive.role.contract01.p02"),
    ],
)
def test_background_four_fixtures_distinguish_normal_log_summary_and_stdout(
    readback_entry, monkeypatch, variant, primitive
):
    from test_cloud_windows_passive import scoped_fixture

    before = scoped_fixture()
    current = copy.deepcopy(before)
    if variant == "trust-booleans":
        for value in (before, current):
            del value["passive"]["signers"]["10"]
    elif variant == "foreground-helper":
        for value in (before, current):
            value["passive"]["windows"]["350"]["foreground"] = True
    elif variant == "baseline-metadata-absent":
        del before["windows"]["350"]
        del before["passive"]["windows"]["350"]
    monkeypatch.setattr(packer, "pack_verified_payload", lambda *_a, **_k: {})

    def flow(_context, _packed, _root, _source, _started, stages, _readings, **kwargs):
        progress = kwargs["stage_diagnostics"]
        progress.infrastructure_error_type = historical.InfrastructureFailure
        progress.enter("baseline_for_shipping", "window-policy")
        try:
            qa.functional_window_policy(
                current, before, {}, historical.Path("CostFlow.exe"), {}, {}
            )
        except Exception as error:
            stages["baseline_for_shipping"] = "blocked"
            progress.failed(error)
            raise
        stages["baseline_for_shipping"] = "passed"

    monkeypatch.setattr(qa, "functional_native_flow", flow)
    result, summary = readback_entry.run(allow_historical_logs=True)
    row = summary["stage_diagnostics"]["baseline_for_shipping"]
    assert row == result["stage_diagnostics"]["baseline_for_shipping"]
    failures = [item for item in readback_entry.public_logs if item["state"] == "failed"]
    if primitive is None:
        assert row == stage_api.row("completed") and not failures
    else:
        assert row["failure_code"] == "historical-guard.new_owner"
        assert row["observer_failure"]["observer_primitive"] == primitive
        assert failures[-1]["observer_failure"] == row["observer_failure"]
        assert row["observer_failure"]["conditions"]["owner_tracked"] is False
        assert "pid" not in row["observer_failure"]["conditions"]


@pytest.mark.parametrize("stage", stage_api.STAGES)
@pytest.mark.parametrize(
    "kind", ["infrastructure-child", "observer", "passive", "pack", "pe", "cms"]
)
def test_all_stages_keep_existing_nested_fixed_reason_in_real_entry(
    readback_entry, monkeypatch, stage, kind
):
    signatures = historical.signatures
    errors = {
        "infrastructure-child": historical.InfrastructureFailure(
            "guard.observe",
            {},
            historical.HistoricalChildFailure(
                "child.observation_failed",
                {
                    "observer_primitive": "snapshot.window.owner",
                    "observer_stage": "snapshot-first",
                    "exception_kind": "PermissionError",
                    "os_error": 5,
                    "exit_code": 1,
                    "worker_image_path": READBACK_SECRET,
                },
            ),
        ),
        "observer": historical.ObserverPrimitiveFailure("owned.handle.close"),
        "passive": historical.passive.PassivePredicateFailure(
            "passive.role.contract03.p02", READBACK_SECRET
        ),
        "pack": packer.signing.PreparationError(READBACK_SECRET, "FIXTURE_COMMAND_EXIT_REJECTED"),
        "pe": signatures.SignatureFormatError("pe.format", READBACK_SECRET),
        "cms": signatures.SignatureDiagnosticError(
            "cms.child_exit", {"exit_code": 23, "stderr": READBACK_SECRET}
        ),
    }
    error = errors[kind]
    expected = stage_api.safe_observer_failure(error)
    error.api_body = error.raw_receipt = READBACK_SECRET

    def pack(*_a, **_k):
        if stage == "pack_readback":
            raise error
        return {}

    monkeypatch.setattr(packer, "pack_verified_payload", pack)

    def flow(_context, _packed, _root, _source, _started, stages, _readings, **kwargs):
        progress = kwargs["stage_diagnostics"]
        progress.infrastructure_error_type = historical.InfrastructureFailure
        progress.enter(stage, "cleanup-discovery" if stage == "cleanup" else "window-policy")
        stages[stage] = "failed" if stage == "cleanup" else "blocked"
        progress.failed(error)
        if stage != "cleanup":
            raise error

    monkeypatch.setattr(qa, "functional_native_flow", flow)
    result, summary = readback_entry.run()
    assert result["stage_diagnostics"][stage]["observer_failure"] == expected
    assert summary["stage_diagnostics"][stage]["observer_failure"] == expected
    if kind == "infrastructure-child":
        child = expected["child_process"]
        assert child["observer_primitive"] == "snapshot.window.owner"
        assert child["os_error"] == 5 and child["exception_kind"] == "PermissionError"


@pytest.mark.parametrize(
    "change",
    [
        "enum",
        "number",
        "bool-number",
        "float",
        "extra",
        "missing",
        "child-path",
        "condition-type",
        "condition-key",
        "structured-text",
        "observed-contradiction",
    ],
)
def test_observer_projection_strict_public_negative(observed_receipt, change):
    path, source = observed_receipt
    value = json.loads(path.read_bytes())
    error = historical.InfrastructureFailure(
        "guard.new_owner",
        {"owner_tracked": False},
        historical.ObserverPrimitiveFailure("passive.role.contract03.p02"),
    )
    observer = stage_api.safe_observer_failure(error)
    value["stages"]["baseline_for_shipping"] = "blocked"
    item = stage_api.row("window-policy", "historical-guard.new_owner", observer_failure=observer)
    value["stage_diagnostics"]["baseline_for_shipping"] = item
    if change == "enum":
        observer["observer_primitive"] = READBACK_SECRET
    elif change == "number":
        observer["os_error"] = 2**32
    elif change == "bool-number":
        observer["os_error"] = True
    elif change == "float":
        observer["os_error"] = 5.0
    elif change == "extra":
        observer["api_body"] = READBACK_SECRET
    elif change == "missing":
        del observer["exception_kind"]
    elif change == "child-path":
        observer["child_process"] = {"worker_image_path": READBACK_SECRET}
    elif change == "condition-type":
        observer["conditions"]["owner_tracked"] = 1
    elif change == "condition-key":
        observer["conditions"][READBACK_SECRET] = True
    elif change == "structured-text":
        observer["target_root_facts"] = {"title": READBACK_SECRET}
    else:
        value["stages"]["baseline_for_shipping"] = "passed"
        value["stage_diagnostics"]["baseline_for_shipping"] = stage_api.row("completed")
        value["stage_diagnostics"]["updater_progress"]["observer_failure"] = observer
    path.write_text(json.dumps(value))
    with pytest.raises(RuntimeError):
        qa.check_safe_functional_summary(path, qa.digest(path), source)
    with pytest.raises(RuntimeError):
        qa.check_shipping_observed_summary(path, qa.digest(path), source, 1)


def test_fixed_projection_unknown_sensitive_alias_and_later_mutation():
    error = historical.InfrastructureFailure(
        "guard.new_owner",
        {"owner_tracked": False},
        historical.ObserverPrimitiveFailure("passive.role.contract03.p02"),
    )
    error.receipt.update(
        observer_primitive=READBACK_SECRET,
        exception_kind=READBACK_SECRET,
        os_error=True,
        title=READBACK_SECRET,
        path=READBACK_SECRET,
        command_line=READBACK_SECRET,
        SID=READBACK_SECRET,
        api_body=READBACK_SECRET,
        check_states={"guard.new_owner": {"state": "failed", "attempts": 1}},
    )
    public = stage_api.safe_observer_failure(error)
    assert public["observer_primitive"] == public["exception_kind"] == "unknown"
    assert public["os_error"] is None
    error.receipt["check_states"]["guard.new_owner"]["state"] = READBACK_SECRET
    assert public["check_states"]["guard.new_owner"]["state"] == "failed"
    assert READBACK_SECRET not in json.dumps(public)

    class Alias(historical.InfrastructureFailure):
        pass

    assert stage_api.safe_observer_failure(Alias("guard.new_owner", {})) is None
    assert stage_api.safe_observer_failure(RuntimeError(READBACK_SECRET)) is None
    assert stage_api.public_observer_failure(public) == public


def test_first_observer_and_secondary_cleanup_reasons_are_distinct():
    progress = stage_api.FunctionalStageDiagnostics()
    progress.infrastructure_error_type = historical.InfrastructureFailure
    progress.enter("cleanup", "cleanup-process")
    first = historical.ObserverPrimitiveFailure("owned.handle.image")
    second = historical.ObserverPrimitiveFailure("owned.handle.close")
    progress.failed(first)
    progress.failed(second)
    progress.failed(second)
    row = progress.public({"cleanup": "failed"})["cleanup"]
    assert row["observer_failure"]["observer_primitive"] == "owned.handle.image"
    assert [v["observer_primitive"] for v in row["secondary_observer_failures"]] == [
        "owned.handle.close"
    ]


def test_every_existing_primitive_is_finite_projected_enum():
    for code in historical.OBSERVER_PRIMITIVES:
        public = stage_api.safe_observer_failure(historical.ObserverPrimitiveFailure(code))
        assert public["observer_primitive"] == code
        assert stage_api.public_observer_failure(public) == public


def test_projection_does_not_execute_mapping_or_hostile_key_callbacks():
    class HostileKey:
        def __hash__(self):
            return hash("observer_primitive")

        def __eq__(self, other):
            pytest.fail("Private key equality executed")

    class PrivateMapping(dict):
        def items(self):
            pytest.fail("Mapping subclass executed")

        def get(self, *args):
            pytest.fail("Mapping subclass executed")

    error = historical.InfrastructureFailure("guard.new_owner", {})
    error.receipt = {HostileKey(): READBACK_SECRET}
    assert stage_api.safe_observer_failure(error)["observer_primitive"] == "unknown"
    assert (
        stage_api.safe_failure(
            error, "window-policy", infrastructure_error_type=historical.InfrastructureFailure
        )
        == "operation-failed"
    )
    error.receipt = PrivateMapping(observer_primitive=READBACK_SECRET)
    assert stage_api.safe_observer_failure(error)["observer_primitive"] == "unknown"
    assert (
        stage_api.safe_failure(
            error, "window-policy", infrastructure_error_type=historical.InfrastructureFailure
        )
        == "operation-failed"
    )


def test_all_existing_pack_and_signature_fixed_codes_are_preserved():
    for code in stage_api.PACK_CODES:
        value = stage_api.safe_observer_failure(
            packer.signing.PreparationError(READBACK_SECRET, code)
        )
        assert value["preparation_code"] == code
        assert stage_api.public_observer_failure(value) == value
    for code in historical.signatures.PE_ERROR_CODES | historical.signatures.CMS_ERROR_CODES:
        error = (
            historical.signatures.SignatureFormatError(code, READBACK_SECRET)
            if code in historical.signatures.PE_ERROR_CODES
            else historical.signatures.SignatureDiagnosticError(code, {"hresult": "0x80070005"})
        )
        assert stage_api.safe_observer_failure(error)["signature_code"] == code
    value = stage_api.safe_observer_failure(
        packer.signing.PreparationError(READBACK_SECRET, READBACK_SECRET)
    )
    assert value["preparation_code"] == "unknown"
    assert READBACK_SECRET not in json.dumps(value)


def test_watcher_retains_observer_failure_without_foreground_mutation(
    native_flow_simulation, monkeypatch
):
    import psutil

    sim = native_flow_simulation
    identity, pending = [1], []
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
            raise historical.ObserverPrimitiveFailure("owned.handle.image")
        return original(*args)

    monkeypatch.setattr(qa.threading, "Thread", Thread)
    monkeypatch.setattr(psutil, "process_iter", discovery)
    monkeypatch.setattr(sim.Process, "poll", terminal)
    with pytest.raises(RuntimeError, match="watcher failed"):
        sim.run(scope="shipping-observation")
    rows = sim.progress.public(sim.stages)
    assert (
        rows["baseline_for_shipping"]["observer_failure"]["observer_primitive"]
        == "owned.handle.image"
    )
    assert rows["cleanup"]["observer_failure"]["observer_primitive"] == "owned.handle.image"


@pytest.mark.parametrize("change", ["primary", "secondary", "different-code"])
def test_expected_forced_stop_cannot_hide_existing_security_or_infrastructure_reason(
    observed_receipt, change
):
    path, source = observed_receipt
    value = json.loads(path.read_bytes())
    value["stages"]["cleanup"] = "failed"
    value["diagnostic"]["forced_owned_stops"] = 1
    item = stage_api.row("cleanup-forced-stop", "owned-forced-stop")
    observer = stage_api.safe_observer_failure(
        historical.InfrastructureFailure("guard.security", {})
    )
    if change == "primary":
        item["observer_failure"] = observer
    elif change == "secondary":
        item["secondary_observer_failures"] = [observer]
    else:
        item = stage_api.row("cleanup-discovery", "historical-guard.security")
    value["stage_diagnostics"]["cleanup"] = item
    path.write_text(json.dumps(value))
    assert qa.check_safe_functional_summary(path, qa.digest(path), source)["safe_public_summary"]
    with pytest.raises(RuntimeError):
        qa.check_shipping_observed_summary(path, qa.digest(path), source, 1)


def test_existing_safe_inventory_reason_and_signature_numbers_without_paths():
    error = packer.signing._inventory_path_error(READBACK_SECRET, "windows_device_name")
    error.public_inventory_diagnostic.update(relative_path=READBACK_SECRET, SID=READBACK_SECRET)
    value = stage_api.safe_observer_failure(error)
    assert value["inventory_reason"] == "windows_device_name" and READBACK_SECRET not in json.dumps(
        value
    )
    error = historical.signatures.SignatureFormatError(
        "pe.format", READBACK_SECRET, {"file_bytes": 32, "path": READBACK_SECRET}
    )
    assert stage_api.safe_observer_failure(error)["file_bytes"] == 32


def test_normal_log_retains_exact_local_class_when_worker_loaded_independently(capsys):
    import runpy

    worker = runpy.run_path(historical.__file__, run_name="costflow_synthetic_worker")

    def reject():
        raise worker["ObserverPrimitiveFailure"]("passive.role.contract03.p02")

    with pytest.raises(worker["InfrastructureFailure"]):
        worker["infrastructure_check"]({}, "guard.new_owner", reject, owner_tracked=False)
    rows = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert rows[-1]["observer_failure"]["observer_primitive"] == "passive.role.contract03.p02"
