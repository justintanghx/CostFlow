"""Fixed public metadata for payload QA stages; no exception text or I/O."""
import json
import re
import subprocess

# Fixed codes from the pack/native inventory callable closure; no authority/approval entrypoints.
PACK_CODES = frozenset({
    'FILE_HARDLINK_REFUSED',
    'FILE_LINK_REFUSED',
    'FILE_NOT_REGULAR',
    'FIXTURE_ARCHIVE_HASH_REJECTED',
    'FIXTURE_ARCHIVE_LENGTH_REJECTED',
    'FIXTURE_COMMAND_EXIT_REJECTED',
    'FIXTURE_COMMAND_LOG_CAP',
    'FIXTURE_CONTENT_TYPES_COVERAGE_REJECTED',
    'FIXTURE_CONTENT_TYPES_DESCRIPTOR_REJECTED',
    'FIXTURE_CONTENT_TYPES_ROOT_REJECTED',
    'FIXTURE_CONTENT_TYPES_VALUE_REJECTED',
    'FIXTURE_CONTENT_TYPES_XML_REJECTED',
    'FIXTURE_DEPENDENCIES_JSON_REJECTED',
    'FIXTURE_DEPENDENCIES_SIZE_REJECTED',
    'FIXTURE_DOWNLOAD_BYTE_CAP',
    'FIXTURE_DOWNLOAD_CONTENT_LENGTH_REJECTED',
    'FIXTURE_DOWNLOAD_DEADLINE',
    'FIXTURE_DOWNLOAD_HASH_REJECTED',
    'FIXTURE_DOWNLOAD_HTTP_STATUS',
    'FIXTURE_DOWNLOAD_LENGTH_REJECTED',
    'FIXTURE_DOWNLOAD_URL_REJECTED',
    'FIXTURE_EXTRACTED_MEMBER_HASH_REJECTED',
    'FIXTURE_EXTRACTED_MEMBER_LENGTH_REJECTED',
    'FIXTURE_EXTRACTION_MEMBER_CAP',
    'FIXTURE_EXTRACTION_TOTAL_CAP',
    'FIXTURE_FULL_COVERAGE_REJECTED',
    'FIXTURE_LOCK_MEMBERS_REJECTED',
    'FIXTURE_LOCK_MEMBER_PIN_REJECTED',
    'FIXTURE_LOCK_PACKAGE_REJECTED',
    'FIXTURE_LOCK_SCHEMA_REJECTED',
    'FIXTURE_METADATA_BYTES_CAP',
    'FIXTURE_NUSPEC_SIZE_REJECTED',
    'FIXTURE_NUSPEC_XML_REJECTED',
    'FIXTURE_PACKAGE_ARCH_REJECTED',
    'FIXTURE_PACKAGE_ID_REJECTED',
    'FIXTURE_PACKAGE_MAIN_REJECTED',
    'FIXTURE_PACKAGE_METADATA_MISSING',
    'FIXTURE_PACKAGE_NUSPEC_BYTES_DIFFER',
    'FIXTURE_PACKAGE_NUSPEC_SIZE_REJECTED',
    'FIXTURE_PACKAGE_NUSPEC_XML_REJECTED',
    'FIXTURE_PACKAGE_OS_REJECTED',
    'FIXTURE_PACKAGE_RID_REJECTED',
    'FIXTURE_PACKAGE_VERSION_REJECTED',
    'FIXTURE_RELATIONSHIPS_MANIFEST_REJECTED',
    'FIXTURE_RELATIONSHIPS_ROOT_REJECTED',
    'FIXTURE_RELATIONSHIPS_XML_REJECTED',
    'FIXTURE_RUNTIME_JSON_REJECTED',
    'FIXTURE_TIMEOUT',
    'FIXTURE_TOOL_DEPENDENCIES_REJECTED',
    'FIXTURE_TOOL_LAYOUT_MISSING',
    'FIXTURE_TOOL_RUNTIME_REJECTED',
    'FIXTURE_TOOL_SOURCE_REJECTED',
    'FIXTURE_TOOL_VERSION_REJECTED',
    'FIXTURE_UPDATER_BYTES_DIFFER',
    'INVENTORY_BYTES_CAP',
    'INVENTORY_COUNT_CAP',
    'INVENTORY_COUNT_REJECTED',
    'INVENTORY_DESCRIPTOR_REJECTED',
    'INVENTORY_DEVICE_PATH_REJECTED',
    'INVENTORY_FILE_HASH_DIFFER',
    'INVENTORY_FILE_LENGTH_DIFFER',
    'INVENTORY_FILE_MISSING',
    'INVENTORY_FILE_UNAPPROVED',
    'INVENTORY_HASH_REJECTED',
    'INVENTORY_LINK_REJECTED',
    'INVENTORY_PATH_COLLISION',
    'INVENTORY_PATH_REJECTED',
    'INVENTORY_ROOT_REJECTED',
    'INVENTORY_SIZE_REJECTED',
    'JSON_DUPLICATE_FIELD',
    'JSON_HASH_FORMAT',
    'JSON_NONFINITE_NUMBER',
    'JSON_OBJECT_REQUIRED',
    'JSON_SHA256_MISMATCH',
    'JSON_SIZE_LIMIT',
    'PACKAGED_ADDITION_OVERLAP',
    'PACKAGED_ADDITION_PRIVATE_OR_EXECUTABLE',
    'PACKAGED_BYTES_CAP',
    'PACKAGED_GENERATED_PAYLOAD_MISSING',
    'PACKAGED_LAYOUT_REJECTED',
    'PACKAGED_MAIN_EXE_REJECTED',
    'PACKAGED_MEMBER_BYTES',
    'PACKAGED_MEMBER_LENGTH',
    'PACKAGED_METADATA_PATH_REJECTED',
    'PACKAGED_PORTABLE_MARKER_REJECTED',
    'PACKAGED_RECEIPT_REJECTED',
    'PACKAGED_TREE_PATH_COVERAGE',
    'PACKAGE_CHANGED_DURING_READBACK',
    'PAYLOAD_PACK_BAKED_VERSION',
    'PAYLOAD_PACK_DOTNET',
    'PAYLOAD_PACK_FEED',
    'PAYLOAD_PACK_FEED_IDENTITY',
    'PAYLOAD_PACK_HOST',
    'PAYLOAD_PACK_INVENTORY',
    'PAYLOAD_PACK_MUTATED_INPUT',
    'PAYLOAD_PACK_OUTPUT',
    'PAYLOAD_PACK_PACKAGE_CAP',
    'PAYLOAD_PACK_READBACK_DRIFT',
    'PAYLOAD_PACK_ROOT',
    'PAYLOAD_PACK_RUNTIME',
    'PAYLOAD_PACK_TOOL_DRIFT',
    'PAYLOAD_PACK_VERSION',
    'PREPARATION_REJECTED',
    'PRIVATE_MATERIAL_REFUSED',
    'PUBLIC_CA_BYTES_CAP',
    'PUBLIC_CA_CONTENT_REJECTED',
    'PUBLIC_CA_DECODE_REJECTED',
    'VELOPACK_SETUP_BOUNDS_REJECTED',
    'VELOPACK_SETUP_BYTES_DIFFER',
    'VELOPACK_SETUP_HASH_CHANGED',
    'VELOPACK_SETUP_HEADER_REJECTED',
    'VELOPACK_SETUP_INPUT_REJECTED',
    'VELOPACK_SETUP_LENGTH_REJECTED',
    'VELOPACK_SETUP_OFFSET_REJECTED',
    'VELOPACK_SETUP_PACKAGE_HASH_CHANGED',
    'VELOPACK_SETUP_PE_HEADER_REJECTED',
})
NUMBER_CONDITIONS = frozenset({"win32_error", "needed_bytes", "buffer_bytes", "session_error",
    "window_count", "ancestry_depth", "security_count", "consent_count", "smartscreen_count",
    "securityhealthhost_count", "logonui_count", "tracked_count", "timeout_seconds", "exit_code",
    "match_count", "attempts", "payload_bytes", "app_count", "value_reads", "http_errors",
    "depth", "element_count", "process_count"})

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
FIELDS = {"checkpoint", "failure_code", "role", "setup_exit_code", "observer_failure", "secondary_observer_failures"}
HISTORICAL_CHECKPOINTS = COMMON | frozenset({"initial-window", "loopback", "profile-seed", "setup-binding",
    "update-readiness", "update-controls", "update-rebind", "update-invoke", "cleanup-discovery",
    "cleanup-process", "cleanup-loopback", "cleanup-handle", "cleanup-launcher"})
COMMAND_CHECKPOINTS = frozenset({"pack-call", "native-call", "cms", "initial-window", "window-snapshot",
    "gui-close", "profile-seed", "profile-probe", "profile-readback", "login-binding", "update-readiness",
    "update-controls", "update-rebind", "update-invoke"})


def _historical_specs():
    from scripts import cloud_windows_historical_diagnostic as h
    from scripts import cloud_windows_signature as signatures
    enums = {"infrastructure_code": h.INFRA_CODES, "diagnostic_code": h.CHILD_CODES,
        **{key: h.OBSERVER_PRIMITIVES for key in ("observer_primitive", "observer_cleanup_primitive",
             "output_measurement_primitive", "barrier_cleanup_primitive")},
        "observer_stage": h.OBSERVER_STAGES, "exception_kind": h.PROBE_EXCEPTION_KINDS,
        "role": {"probe", "uia", "observation"}, "operation": h.UIA_OPERATIONS,
        "uia_error_code": h.UIA_ERROR_CODES, "probe_phase": h.PROBE_PHASES,
        "signature_code": signatures.PE_ERROR_CODES | signatures.CMS_ERROR_CODES,
        "preparation_code": PACK_CODES, "powershell_phase": signatures.CMS_PHASES,
        "cms_exception_kind": signatures.CMS_EXCEPTION_KINDS,
        "inventory_reason": {"name_type_or_length", "absolute_drive_stream_or_separator",
            "empty_or_traversal_component", "trailing_dot_or_space", "windows_reserved_character",
            "windows_device_name", "nonnegative_integer_bytes_required", "empty_native_binary"}}
    numbers = {"os_error": (0, 2**32 - 1), "exit_code": (-(2**31), 2**32 - 1),
        "timeout_seconds": (1, 120), "stdout_bytes": (0, 2**63 - 1), "stderr_bytes": (0, 2**63 - 1)}
    numbers.update({key: (0, signatures.MAX_FILE_BYTES) for key in ("file_bytes", "pe_offset", "section_count",
        "optional_header_bytes", "certificate_offset", "certificate_table_bytes", "certificate_record_bytes",
        "cms_payload_bytes", "der_envelope_bytes")})
    numbers.update(elapsed_ms=(0, 2**63 - 1), actual_bytes=(0, 2**63 - 1))
    booleans = {"available", "timed_out", "direct_worker", "worker_reaped", "worker_terminated",
        "output_measured", "worker_ready", "image_same", "hash_same", "parent_same", "argv0_path_same",
        "argv_tail_same", "birth_stable", "argv_executable_path_equal", "argv_executable_literal_equal",
        "argv_arguments_equal"}
    conditions = h.INFRA_FIELDS - {"pid", "hwnd", "session_id", "expected_hwnd", "writer_pid", "reader_pid"}
    return h, enums, numbers, booleans, conditions


def _plain(value, depth=0):
    if depth > 8:
        return False
    if type(value) is dict:
        return all(type(k) is str and _plain(v, depth + 1) for k, v in value.items())
    if type(value) is list:
        return len(value) <= 9 and all(_plain(v, depth + 1) for v in value)
    return type(value) in (str, int, bool, type(None))


def _fixed_dict(value):
    # Iterate only exact dicts; no Mapping callbacks or hostile key equality on fixed lookups.
    return {key: item for key, item in value.items() if type(key) is str} if type(value) is dict else {}


def _background_fields(value):
    from scripts import cloud_windows_passive as p
    value = _fixed_dict(value)

    def error_fields(error):
        error = _fixed_dict(error)
        predicate, hresult, cleanup = (error.get(key) for key in ("predicate", "hresult", "cleanup_reported"))
        return {"predicate": predicate if type(predicate) is str and predicate in p.PREDICATES else "unknown",
                "hresult": hresult if type(hresult) is str and len(hresult) == 10
                and re.fullmatch(r"0x[0-9A-Fa-f]{8}", hresult) else None,
                "cleanup_reported": cleanup if type(cleanup) is bool else None}

    candidate, component = value.get("background_candidate"), value.get("failed_component")
    errors, root_error = value.get("background_property_errors"), value.get("background_error")
    result = {"background_candidate": candidate if type(candidate) is str
              and candidate in p.BACKGROUND_CANDIDATES else "unknown",
              "failed_component": None if component is None else component if type(component) is str
              and component in p.BACKGROUND_COMPONENTS | p.PREDICATES else "unknown",
              "background_property_errors": [],
              "background_error": error_fields(root_error) if type(root_error) is dict else None}
    if type(errors) is list:
        by_property = {}
        for item in errors[:9]:
            item = _fixed_dict(item)
            prop = item.get("property")
            if type(prop) is str and prop in p.PROPERTIES and prop not in by_property:
                by_property[prop] = {"property": prop, **error_fields(item)}
        result["background_property_errors"] = [by_property[prop] for prop in p.PROPERTIES if prop in by_property]
    return result


def _historical_fields(value):
    h, enums, numbers, booleans, _ = _historical_specs()
    value = _fixed_dict(value)
    result = {key: value[key] if type(value.get(key)) is str and value[key] in choices else "unknown"
              for key, choices in enums.items()}
    result.update({key: value[key] if type(value.get(key)) is int and low <= value[key] <= high else None
                   for key, (low, high) in numbers.items()})
    result.update({key: value[key] if type(value.get(key)) is bool else None for key in booleans})
    hresult = value.get("hresult")
    result["hresult"] = hresult if type(hresult) is str and re.fullmatch(r"0x[0-9A-Fa-f]{8}", hresult) else None
    result.update(_background_fields(value))
    # These existing contracts contain only fixed enum keys/values, booleans and bounded numbers.
    for key, valid in (("name_scan", h.valid_name_scan), ("check_states", h.valid_check_states),
                      ("target_root_facts", h.valid_target_root_facts),
                      ("target_nonmodal_diagnostics", h.valid_target_nonmodal_diagnostics)):
        item = value.get(key)
        result[key] = json.loads(json.dumps(item)) if _plain(item) and valid(item) else None
    return result


def safe_historical_receipt(receipt):
    """One allowlist shared by normal logs, stage summary and its strict validator."""
    receipt = _fixed_dict(receipt)
    result = _historical_fields(receipt)
    _, _, _, _, allowed = _historical_specs()
    conditions = receipt.get("conditions")
    result["conditions"] = {}
    if type(conditions) is dict:
        for key, value in conditions.items():
            if type(key) is not str or key not in allowed:
                continue
            low, high = (-(2**31), 2**32 - 1) if key == "exit_code" else (0, 2**63 - 1)
            valid = (type(value) is int and low <= value <= high) if key in NUMBER_CONDITIONS else type(value) is bool
            result["conditions"][key] = value if valid else None
    child = receipt.get("child_process")
    result["child_process"] = _historical_fields(child) if type(child) is dict else None
    return result


def public_observer_failure(value):
    if value is None:
        return None
    if not _plain(value) or safe_historical_receipt(value) != value:
        raise RuntimeError("Exact safe observer projection required")
    return safe_historical_receipt(value)


def safe_observer_failure(error):
    from scripts import cloud_windows_historical_diagnostic as h
    from scripts import cloud_windows_signature as signatures
    from scripts import release_signing_preflight as signing
    if type(error) in (h.InfrastructureFailure, h.ObserverPrimitiveFailure, h.HistoricalChildFailure):
        attrs = _fixed_dict(error.__dict__)
        return safe_historical_receipt(attrs.get("receipt"))
    if type(error) is h.passive.PassivePredicateFailure:
        attrs = _fixed_dict(error.__dict__)
        cleanup = attrs.get("cleanup")
        return safe_historical_receipt({"observer_primitive": attrs.get("code"),
            "observer_cleanup_primitive": cleanup[0] if type(cleanup) is list and cleanup else None})
    if type(error) in (signatures.SignatureFormatError, signatures.SignatureDiagnosticError):
        attrs = _fixed_dict(error.__dict__)
        process = _fixed_dict(attrs.get("process"))
        if type(error) is signatures.SignatureFormatError:
            process = _fixed_dict(attrs.get("metadata"))
        return safe_historical_receipt({**process, "signature_code": attrs.get("code"),
                                       "cms_exception_kind": process.get("exception_kind")})
    if type(error) is signing.PreparationError:
        attrs = _fixed_dict(error.__dict__)
        inventory = _fixed_dict(attrs.get("public_inventory_diagnostic"))
        return safe_historical_receipt({"preparation_code": attrs.get("code"),
            "inventory_reason": inventory.get("reason"), "actual_bytes": inventory.get("actual_bytes")})
    if type(error) is FunctionalStageError:
        attrs = _fixed_dict(error.__dict__)
        value = attrs.get("observer_failure")
        try:
            return public_observer_failure(value)
        except RuntimeError:
            return safe_historical_receipt({})
    return None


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

    def __init__(self, checkpoint, failure_code, message, *, observer_failure=None):
        if (type(checkpoint) is not str or type(failure_code) is not str
                or failure_code != "operation-failed" and not allowed_failure(checkpoint, failure_code)):
            raise RuntimeError("Unknown functional stage refusal")
        super().__init__(message)
        self.checkpoint, self.failure_code = checkpoint, failure_code
        self.observer_failure = public_observer_failure(observer_failure)


def safe_failure(error, checkpoint, *, payload_error_type=None, infrastructure_error_type=None):
    # Exact local exception types/plain attributes only. Never expose args/text or exception attributes.
    if checkpoint in COMMAND_CHECKPOINTS:
        if type(error) is subprocess.TimeoutExpired:
            return "command-timeout"
        if type(error) is subprocess.CalledProcessError:
            attributes = _fixed_dict(error.__dict__)
            value = attributes.get("returncode")
            if type(value) is int and -(2**31) <= value <= 2**32 - 1 and value != 0:
                return "command-nonzero-exit"
    attrs = _fixed_dict(error.__dict__) if type(error) in (FunctionalStageError, payload_error_type, infrastructure_error_type) else {}
    if type(error) is infrastructure_error_type:
        receipt = _fixed_dict(attrs.get("receipt"))
        code = receipt.get("infrastructure_code")
        if type(code) is str and allowed_failure(checkpoint, "historical-" + code):
            return "historical-" + code
        return "operation-failed"
    cp, code = attrs.get("checkpoint"), attrs.get("failure_code")
    if (type(cp) is str and cp == checkpoint and type(code) is str
            and allowed_failure(cp, code)):
        return code
    return "operation-failed"


def row(checkpoint="not-executed", failure_code=None, role=None, setup_exit_code=None, observer_failure=None):
    return {"checkpoint": checkpoint, "failure_code": failure_code, "role": role,
            "setup_exit_code": setup_exit_code, "observer_failure": observer_failure, "secondary_observer_failures": []}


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
        observer = public_observer_failure(item["observer_failure"])
        secondary = item["secondary_observer_failures"]
        if (type(secondary) is not list or len(secondary) > 64
                or any(value is None or public_observer_failure(value) != value for value in secondary)):
            raise RuntimeError("Bounded secondary observer projection required")
        setup_role = "candidate-setup" if stage in {"candidate_first_install", "ordinary_setup_upgrade"} else "baseline-setup"
        if (code is not None and type(code) is not str
                or role is not None and (type(role) is not str or role not in PE_ROLES
                or stage not in SETUP_STAGES or cp not in NATIVE_CHECKPOINTS | {"setup-file-readback", "setup-launch", "setup-wait", "setup-exit"})
                or exit_code is not None and (stage not in SETUP_STAGES or type(exit_code) is not int
                    or not -(2**31) <= exit_code <= 2**32 - 1)
                or state == "passed" and (cp != "completed" or code is not None or role is not None or exit_code not in {None, 0} or observer is not None or secondary)
                or state == "not-executed" and item != row()
                or state in {"blocked", "failed"} and (cp not in STAGE_CHECKPOINTS[stage] or type(code) is not str
                    or code != "operation-failed" and not allowed_failure(cp, code))
                or code == "updater-window-observed" and (stage != "updater_progress" or observer is not None or secondary)):
            raise RuntimeError("Functional stage diagnostic outcome invalid")
        if role is not None and cp.startswith("setup-") and role != setup_role:
            raise RuntimeError("Functional Setup role differs")
        result[stage] = {**item, "observer_failure": observer,
                         "secondary_observer_failures": [public_observer_failure(v) for v in secondary]}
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
        observer = safe_observer_failure(error)
        if self.rows[stage]["failure_code"] is None:
            if self.rows[stage]["checkpoint"] == "not-executed":
                self.rows[stage]["checkpoint"] = "stage-entry"
            self.rows[stage]["failure_code"] = safe_failure(error, self.rows[stage]["checkpoint"],
                payload_error_type=self.payload_error_type, infrastructure_error_type=self.infrastructure_error_type)
            self.rows[stage]["observer_failure"] = observer
        elif observer is not None and observer != self.rows[stage]["observer_failure"]:
            secondary = self.rows[stage]["secondary_observer_failures"]
            if observer not in secondary and len(secondary) < 64:
                secondary.append(observer)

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
