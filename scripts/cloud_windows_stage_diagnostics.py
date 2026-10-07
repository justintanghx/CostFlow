"""Fixed public metadata for payload QA stages; no exception text or I/O."""
import subprocess

STAGES = (
    "pack_readback", "candidate_first_install", "baseline_for_setup", "ordinary_setup_upgrade",
    "baseline_for_shipping", "login_update_preflight", "shipping_update_now", "updater_progress",
    "automatic_restart", "second_cold_gui", "profile_preserved", "cleanup",
)
SETUP_STAGES = frozenset(STAGES[1:5])
PE_ROLES = frozenset({"baseline-setup", "baseline-image", "baseline-updater", "candidate-setup",
                      "candidate-stub", "candidate-updater"})
NATIVE_CHECKPOINTS = frozenset({"native-call", "native-policy", "cms", "final-file-readback"})
COMMON = frozenset({"stage-entry", "work-budget", "process-binding", "process-discovery", "window-snapshot",
    "window-policy", "login-binding", "profile-probe", "profile-readback", "gui-witness", "gui-close"})
PREPARATION = frozenset({"native-preparation", "pack-output", "template-extraction", "baseline-proof",
    "profile-preparation", "profile-seed", "initial-window", "loopback"}) | NATIVE_CHECKPOINTS
INSTALLATION = frozenset({"setup-file-readback", "setup-launch", "setup-binding", "setup-wait", "setup-exit",
    "installed-inventory", "installed-version", "gui-launch"})
STAGE_CHECKPOINTS = {
    "pack_readback": frozenset({"stage-entry", "pack-call", "work-budget"}),
    **{stage: COMMON | INSTALLATION | (PREPARATION if stage in {"candidate_first_install", "baseline_for_shipping"} else frozenset())
       for stage in SETUP_STAGES},
    "login_update_preflight": COMMON | frozenset({"installed-inventory", "installed-version", "update-readiness", "update-controls", "update-rebind"}),
    "shipping_update_now": COMMON | frozenset({"update-readiness", "update-controls", "update-rebind", "update-invoke", "update-deadline"}),
    "updater_progress": COMMON | frozenset({"update-invoke", "update-deadline", "updater-binding"}),
    "automatic_restart": COMMON | frozenset({"old-gui-exit", "updater-binding", "candidate-inventory",
        "installed-inventory", "installed-version", "restart-provenance", "updater-exit", "update-deadline"}),
    "second_cold_gui": COMMON | frozenset({"gui-launch", "update-deadline"}),
    "profile_preserved": COMMON,
    "cleanup": frozenset({"stage-entry", "process-binding", "process-discovery", "work-budget",
        "cleanup-discovery", "cleanup-watcher", "cleanup-loopback", "cleanup-process", "cleanup-handle",
        "cleanup-launcher", "cleanup-source", "cleanup-deadline", "cleanup-forced-stop"}),
}
GUARD_CHECKPOINTS = {'native-flow-nf01-rejected': 'work-budget',
 'native-flow-nf02-rejected': 'pack-output',
 'native-flow-nf03-rejected': 'baseline-proof',
 'native-flow-nf04-rejected': 'profile-preparation',
 'native-flow-nf05-rejected': 'profile-probe',
 'native-flow-nf06-rejected': 'profile-probe',
 'native-flow-nf07-rejected': 'process-binding',
 'native-flow-nf08-rejected': 'process-binding',
 'native-flow-nf09-rejected': 'process-binding',
 'native-flow-nf10-rejected': 'process-binding',
 'native-flow-nf11-rejected': 'process-discovery',
 'native-flow-nf12-rejected': 'process-discovery',
 'native-flow-nf13-rejected': 'process-discovery',
 'native-flow-nf14-rejected': 'process-discovery',
 'native-flow-nf15-rejected': 'process-discovery',
 'native-flow-nf16-rejected': 'process-discovery',
 'native-flow-nf17-rejected': 'window-snapshot',
 'native-flow-nf18-rejected': 'login-binding',
 'native-flow-nf19-rejected': 'login-binding',
 'native-flow-nf20-rejected': 'process-binding',
 'native-flow-nf21-rejected': 'update-deadline',
 'native-flow-nf22-rejected': 'process-discovery',
 'native-flow-nf23-rejected': 'login-binding',
 'native-flow-nf24-rejected': 'login-binding',
 'native-flow-nf25-rejected': 'login-binding',
 'native-flow-nf26-rejected': 'login-binding',
 'native-flow-nf27-rejected': 'login-binding',
 'native-flow-nf28-rejected': 'installed-inventory',
 'native-flow-nf29-rejected': 'installed-version',
 'native-flow-nf30-rejected': 'profile-readback',
 'native-flow-nf31-rejected': 'gui-witness',
 'native-flow-nf32-rejected': 'gui-witness',
 'native-flow-nf33-rejected': 'gui-close',
 'native-flow-nf34-rejected': 'gui-close',
 'native-flow-nf35-rejected': 'gui-close',
 'native-flow-nf36-rejected': 'gui-close',
 'native-flow-nf37-rejected': 'gui-close',
 'native-flow-nf38-rejected': 'setup-wait',
 'native-flow-nf39-rejected': 'setup-exit',
 'native-flow-nf40-rejected': 'update-readiness',
 'native-flow-nf41-rejected': 'old-gui-exit',
 'native-flow-nf42-rejected': 'old-gui-exit',
 'native-flow-nf43-rejected': 'updater-binding',
 'native-flow-nf44-rejected': 'candidate-inventory',
 'native-flow-nf45-rejected': 'restart-provenance',
 'native-flow-nf46-rejected': 'restart-provenance',
 'native-flow-nf47-rejected': 'updater-exit',
 'native-flow-nf48-rejected': 'updater-exit',
 'native-flow-nf49-rejected': 'profile-readback',
 'native-flow-nf50-rejected': 'cleanup-process',
 'native-flow-nf51-rejected': 'cleanup-process',
 'native-flow-nf52-rejected': 'cleanup-process',
 'native-flow-nf53-rejected': 'cleanup-process',
 'native-flow-nf54-rejected': 'cleanup-process',
 'native-flow-nf55-rejected': 'cleanup-process',
 'native-flow-nf56-rejected': 'cleanup-process',
 'wp-01-rejected': 'window-policy',
 'wp-02-rejected': 'window-policy',
 'wp-03-rejected': 'window-policy',
 'wp-04-rejected': 'window-policy',
 'wp-05-rejected': 'window-policy',
 'wp-06-rejected': 'window-policy',
 'wp-07-rejected': 'window-policy',
 'wp-08-rejected': 'window-policy',
 'wp-09-rejected': 'window-policy',
 'wp-10-rejected': 'window-policy',
 'wp-11-rejected': 'window-policy',
 'ui-01-rejected': 'update-readiness',
 'ui-02-rejected': 'update-readiness',
 'ui-03-rejected': 'update-readiness',
 'ui-04-rejected': 'update-readiness',
 'ui-05-rejected': 'update-readiness',
 'ui-06-rejected': 'update-readiness',
 'ui-07-rejected': 'update-readiness',
 'ui-08-rejected': 'update-readiness',
 'ui-09-rejected': 'update-readiness',
 'ui-10-rejected': 'update-readiness',
 'ui-11-rejected': 'update-readiness',
 'ui-12-rejected': 'update-readiness',
 'ui-13-rejected': 'update-readiness',
 'ui-14-rejected': 'update-invoke'}
FAILURE_PAIRS = {(cp, code) for code, cp in GUARD_CHECKPOINTS.items()} | {
    ("native-call", "native-call-rejected"), ("native-policy", "native-policy-blocked"),
    ("cms", "cms-rejected"), ("final-file-readback", "final-file-readback-rejected"),
    ("window-policy", "updater-window-observed"), ("cleanup-forced-stop", "owned-forced-stop"),
    ("cleanup-watcher", "watcher-not-stopped"),
}
FIELDS = {"checkpoint", "failure_code", "role", "setup_exit_code"}
HISTORICAL_CHECKPOINTS = COMMON | frozenset({"initial-window", "loopback", "profile-seed", "setup-binding",
    "update-readiness", "update-controls", "update-rebind", "update-invoke", "cleanup-discovery",
    "cleanup-process", "cleanup-loopback", "cleanup-handle", "cleanup-launcher"})
COMMAND_CHECKPOINTS = frozenset({"pack-call", "native-call", "cms", "initial-window", "window-snapshot",
    "gui-close", "profile-seed", "profile-probe", "profile-readback", "login-binding", "update-readiness",
    "update-controls", "update-rebind", "update-invoke"})


def allowed_failure(checkpoint, code):
    if (checkpoint, code) in FAILURE_PAIRS:
        return True
    if code in {"command-nonzero-exit", "command-timeout"}:
        return checkpoint in COMMAND_CHECKPOINTS
    if checkpoint in HISTORICAL_CHECKPOINTS and code.startswith("historical-"):
        from scripts.cloud_windows_historical_diagnostic import INFRA_CODES
        return code.removeprefix("historical-") in INFRA_CODES
    return False


class FunctionalStageError(RuntimeError):
    """A fixed local guard refusal; the message remains private to the runner."""

    def __init__(self, checkpoint, failure_code, message):
        if (type(checkpoint) is not str or type(failure_code) is not str
                or failure_code != "operation-failed" and not allowed_failure(checkpoint, failure_code)):
            raise RuntimeError("Unknown functional stage refusal")
        super().__init__(message)
        self.checkpoint, self.failure_code = checkpoint, failure_code


def safe_failure(error, checkpoint, *, payload_error_type=None, infrastructure_error_type=None):
    # Exact local exception types/plain attributes only. Never expose args/text or exception attributes.
    if checkpoint in COMMAND_CHECKPOINTS:
        if type(error) is subprocess.TimeoutExpired:
            return "command-timeout"
        if type(error) is subprocess.CalledProcessError:
            attributes = error.__dict__
            value = attributes.get("returncode") if type(attributes) is dict else None
            if type(value) is int and -(2**31) <= value <= 2**32 - 1 and value != 0:
                return "command-nonzero-exit"
    attrs = error.__dict__ if type(error) in (FunctionalStageError, payload_error_type, infrastructure_error_type) else None
    attrs = attrs if type(attrs) is dict else {}
    if type(error) is infrastructure_error_type:
        receipt = attrs.get("receipt")
        receipt = receipt if type(receipt) is dict else {}
        code = receipt.get("infrastructure_code")
        if type(code) is str and allowed_failure(checkpoint, "historical-" + code):
            return "historical-" + code
        return "operation-failed"
    cp, code = attrs.get("checkpoint"), attrs.get("failure_code")
    if (type(cp) is str and cp == checkpoint and type(code) is str
            and allowed_failure(cp, code)):
        return code
    return "operation-failed"


def row(checkpoint="not-executed", failure_code=None, role=None, setup_exit_code=None):
    return {"checkpoint": checkpoint, "failure_code": failure_code, "role": role, "setup_exit_code": setup_exit_code}


def public_stage_diagnostics(value, stages):
    if type(value) is not dict or set(value) != set(STAGES):
        raise RuntimeError("Exact functional stage diagnostics required")
    result = {}
    for stage in STAGES:
        item, state = value[stage], stages.get(stage, "not-executed")
        if (type(item) is not dict or set(item) != FIELDS or type(item["checkpoint"]) is not str
                or type(state) is not str or state not in {"passed", "blocked", "failed", "not-executed"}):
            raise RuntimeError("Functional stage diagnostic fields invalid")
        cp, code, role, exit_code = (item[key] for key in ("checkpoint", "failure_code", "role", "setup_exit_code"))
        setup_role = "candidate-setup" if stage in {"candidate_first_install", "ordinary_setup_upgrade"} else "baseline-setup"
        if (code is not None and type(code) is not str
                or role is not None and (type(role) is not str or role not in PE_ROLES
                or stage not in SETUP_STAGES or cp not in NATIVE_CHECKPOINTS | {"setup-file-readback", "setup-launch", "setup-wait", "setup-exit"})
                or exit_code is not None and (stage not in SETUP_STAGES or type(exit_code) is not int
                    or not -(2**31) <= exit_code <= 2**32 - 1)
                or state == "passed" and (cp != "completed" or code is not None or role is not None or exit_code not in {None, 0})
                or state == "not-executed" and item != row()
                or state in {"blocked", "failed"} and (cp not in STAGE_CHECKPOINTS[stage] or type(code) is not str
                    or code != "operation-failed" and not allowed_failure(cp, code))
                or code == "updater-window-observed" and stage != "updater_progress"):
            raise RuntimeError("Functional stage diagnostic outcome invalid")
        if role is not None and cp.startswith("setup-") and role != setup_role:
            raise RuntimeError("Functional Setup role differs")
        result[stage] = dict(item)
    return result


def default_stage_diagnostics(stages):
    return {stage: row("completed") if stages.get(stage) == "passed" else
            row("stage-entry", "operation-failed") if stages.get(stage) in {"blocked", "failed"} else row()
            for stage in STAGES}


class FunctionalStageDiagnostics:
    """Per-stage progress and immutable first failure, separate from cleanup."""

    def __init__(self, *, payload_error_type=None):
        self.rows = {stage: row() for stage in STAGES}
        self.stage = "pack_readback"
        self.payload_error_type = payload_error_type
        self.infrastructure_error_type = None

    def enter(self, stage, checkpoint="stage-entry", role=None):
        if type(stage) is not str or stage not in STAGE_CHECKPOINTS:
            raise RuntimeError("Unknown functional stage")
        self.stage = stage
        self.advance(checkpoint, role=role)

    def advance(self, checkpoint, *, role=None):
        if type(checkpoint) is not str or checkpoint not in STAGE_CHECKPOINTS[self.stage]:
            raise RuntimeError("Unknown functional checkpoint")
        if role is not None and (type(role) is not str or role not in PE_ROLES):
            raise RuntimeError("Unknown functional PE role")
        if self.rows[self.stage]["failure_code"] is None:
            self.rows[self.stage].update(checkpoint=checkpoint, role=role)

    def setup_returncode(self, value):
        if (self.stage in SETUP_STAGES and self.rows[self.stage]["failure_code"] is None
                and type(value) is int and -(2**31) <= value <= 2**32 - 1):
            self.rows[self.stage]["setup_exit_code"] = value

    def failed(self, error, *, stage=None):
        stage = self.stage if stage is None else stage
        if self.rows[stage]["failure_code"] is None:
            if self.rows[stage]["checkpoint"] == "not-executed":
                self.rows[stage]["checkpoint"] = "stage-entry"
            self.rows[stage]["failure_code"] = safe_failure(error, self.rows[stage]["checkpoint"],
                payload_error_type=self.payload_error_type, infrastructure_error_type=self.infrastructure_error_type)

    def public(self, stages):
        values = {}
        for stage, item in self.rows.items():
            state = stages.get(stage, "not-executed")
            if item["failure_code"] is not None and state in {"passed", "not-executed"}:
                raise RuntimeError("Functional failure cannot project a successful or absent stage")
            if state == "passed":
                values[stage] = row("completed", setup_exit_code=item["setup_exit_code"])
            elif state == "not-executed":
                values[stage] = row()
            else:
                values[stage] = dict(item)
                if values[stage]["failure_code"] is None:
                    values[stage]["failure_code"] = "operation-failed"
                if values[stage]["checkpoint"] == "not-executed":
                    values[stage]["checkpoint"] = "stage-entry"
        return public_stage_diagnostics(values, stages)

    def pe_progress(self, role):
        owner = self
        class PEProgress:
            def advance(self, checkpoint):
                owner.advance(checkpoint, role=role)
        return PEProgress()
