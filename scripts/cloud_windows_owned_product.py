"""Target-only adapter for the existing product matrix; no acquisition or run CLI."""

import ctypes
import hashlib
import importlib.metadata
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from scripts import cloud_windows_acceptance as qa
from scripts import cloud_windows_historical_diagnostic as native
from scripts import cloud_windows_uia_capability as capability

PRODUCT_SOURCE = {"commit": "90d14165ca0aafc156b0bcae61abe34287daea6b",
                  "tree": "8cdbb2e4ddd1a68805b6fed635939a63f0b4f6c7"}
PRODUCT_VERSION = "2.4.7-rc.1"
INPUT_SCHEMA = "costflow.immutable_signed_directory_payload_qa_binding.v1"
VELOPACK_SOURCE = "f2edcbcafb81da5b3c884aaea330e225ad91d8b6"
XDIALOG_SOURCE = "06a82f95bfdbee7aa9dfc05c0afbd8aa75d86539"
XDIALOG_CRATE_SHA256 = "2941029663fdd04046475aa22e0ab611c58453429e12927a8432f2a87b303b3b"
CONTROLS_WORKFLOW = ".github/workflows/native-windows-capability.yml"
INPUT_PATH = "scripts/cloud_windows_owned_product_input.json"
UPDATER_PROOF_PATH = "scripts/cloud_windows_owned_updater_source.json"


def git_blob(root, commit, path, deadline):
    """Local immutable bytes only; never lazy-fetch an absent object."""
    environment = {**native.environment(), "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never",
                   "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "", "GIT_PAGER": "cat"}
    with tempfile.TemporaryFile() as outgoing, tempfile.TemporaryFile() as errors:
        result = subprocess.run(["git", "--no-pager", "-c", "credential.helper=", "-c", "core.askPass=",
            "-C", str(root), "show", commit+":"+path], env=environment, stdin=subprocess.DEVNULL,
            stdout=outgoing, stderr=errors, timeout=capability.remaining(deadline), check=False)
        capability.remaining(deadline)
        outgoing.seek(0)
        raw = outgoing.read(128*1024+1)
    require("controls-rejected", result.returncode == 0 and 0 < len(raw) <= 128*1024)
    return raw


def trusted_controls(deadline):
    """Fixed literals in the registered manual workflow's immutable job config.

    The CLI cannot select this provider, workflow, binding hash or source proof.
    Future activation must independently review these literals and make the
    workflow Git object available locally. Current workflow has no such pins.
    """
    env = os.environ
    ref = "refs/heads/cloud/windows-owned-product-acceptance-20261007"
    require("controls-required", env.get("GITHUB_ACTIONS") == "true"
            and env.get("GITHUB_REPOSITORY") == "justintanghx/CostFlow"
            and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and env.get("GITHUB_RUN_ATTEMPT") == "1"
            and env.get("GITHUB_ACTOR") == env.get("GITHUB_TRIGGERING_ACTOR") == "justintanghx"
            and env.get("GITHUB_REF") == ref
            and env.get("GITHUB_WORKFLOW_REF") == "justintanghx/CostFlow/"+CONTROLS_WORKFLOW+"@"+ref
            and re.fullmatch(r"[0-9a-f]{40}", env.get("GITHUB_WORKFLOW_SHA", "")) is not None
            and env.get("GITHUB_WORKFLOW_SHA") == env.get("GITHUB_SHA"))
    import yaml

    workflow = yaml.safe_load(git_blob(qa.cloud_dev.ROOT, env["GITHUB_WORKFLOW_SHA"], CONTROLS_WORKFLOW, deadline))
    require("controls-rejected", type(workflow) is dict
            and set(workflow.get("on", workflow.get(True, {}))) == {"workflow_dispatch"})
    jobs = workflow.get("jobs", {})
    job = jobs.get(env.get("GITHUB_JOB"), {})
    config = job.get("env", {})
    required = {"FROZEN_SOURCE_SHA": 40, "FROZEN_SOURCE_TREE": 40,
                "FROZEN_OWNED_BINDING_SHA256": 64, "FROZEN_OWNED_UPDATER_PROOF_SHA256": 64}
    require("controls-required", all(type(config.get(key)) is str
            and re.fullmatch(r"[0-9a-f]{"+str(size)+"}", config[key]) is not None for key, size in required.items()))
    require("controls-required", type(config.get("FROZEN_OWNED_BINDING_BYTES")) is str
            and re.fullmatch(r"[1-9][0-9]{0,5}", config["FROZEN_OWNED_BINDING_BYTES"]) is not None
            and int(config["FROZEN_OWNED_BINDING_BYTES"]) <= 128*1024)
    return {"source": {"commit": config["FROZEN_SOURCE_SHA"], "tree": config["FROZEN_SOURCE_TREE"]},
            "manifest_sha256": config["FROZEN_OWNED_BINDING_SHA256"],
            "manifest_bytes": int(config["FROZEN_OWNED_BINDING_BYTES"]),
            "updater_proof_sha256": config["FROZEN_OWNED_UPDATER_PROOF_SHA256"]}

INPUT_FAILURE_CODES = {"controls-required", "controls-rejected", "runtime-required", "runtime-rejected", "input-rejected", "updater-source-required",
                       "updater-source-rejected", "timed-out", "operation-failed"}


class InputRefusal(capability.Refusal):
    def __init__(self, code):
        self.code = code if type(code) is str and code in INPUT_FAILURE_CODES else "operation-failed"
        RuntimeError.__init__(self, self.code)


def input_failure_code(error):
    if type(error) not in {InputRefusal, capability.Refusal}:
        return "operation-failed"
    attrs = object.__getattribute__(error, "__dict__")
    if type(attrs) is not dict:
        return "operation-failed"
    code = attrs.get("code")
    return code if type(code) is str and code in INPUT_FAILURE_CODES else "operation-failed"


def failure_codes():
    from scripts.cloud_velopack_fixture import FAILURE_CODES

    return INPUT_FAILURE_CODES | capability.CODES | FAILURE_CODES


def failure_code(error):
    """Known exception classes and fixed enums only; never exception text."""
    from scripts.release_signing_preflight import PreparationError

    if type(error) not in {InputRefusal, capability.Refusal, PreparationError}:
        return "operation-failed"
    attrs = object.__getattribute__(error, "__dict__")
    code = attrs.get("code") if type(attrs) is dict else None
    return code if type(code) is str and code in failure_codes() else "operation-failed"


def record_failure(receipt, checkpoint, error):
    if receipt is not None and receipt["failure_code"] is None:
        receipt.update(checkpoint=checkpoint, failure_code=failure_code(error))


def product_interpreter_preflight(*, timeout=12):
    try:
        _product_interpreter_preflight(timeout=timeout)
    except capability.Refusal:
        raise
    except Exception:
        raise InputRefusal("operation-failed") from None


def _product_interpreter_preflight(*, timeout):
    """Read-only gate after the existing cloud_dev setup; never install here."""
    deadline = time.monotonic() + min(12, qa._functional_timeout(timeout))
    try:
        import yaml

        require("runtime-rejected", yaml.__version__ == importlib.metadata.version("PyYAML") == "6.0.3")
    except (ImportError, importlib.metadata.PackageNotFoundError):
        raise InputRefusal("runtime-required") from None
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        try:
            result = subprocess.run([sys.executable, "-I", "-B", "-m", "pip", "--isolated",
                "--disable-pip-version-check", "check"], env=native.environment(), stdin=subprocess.DEVNULL,
                stdout=output, stderr=errors, timeout=capability.remaining(deadline), check=False)
        except subprocess.TimeoutExpired:
            raise InputRefusal("timed-out") from None
    capability.remaining(deadline)
    require("runtime-rejected", result.returncode == 0)


def read_input_binding(path, expected_sha256, controls_source, *, timeout=30):
    try:
        return _read_input_binding(path, expected_sha256, controls_source, timeout=timeout)
    except capability.Refusal:
        raise
    except Exception:
        raise capability.Refusal("operation-failed") from None


def _read_input_binding(path, expected_sha256, controls_source, *, timeout):
    """A future approved immutable handoff, tracked in the exact clean controls source.

    The approved workflow freezes controls commit/tree; a CLI SHA or arbitrary
    local file never authenticates a handoff. Existing Signing receipt schemas
    and PE verification remain unchanged. This performs no network acquisition.
    """
    from scripts import release_signing_preflight as signing

    require("input-rejected", type(controls_source) is dict and set(controls_source) == {"commit", "tree"})
    deadline = time.monotonic() + min(12, qa._functional_timeout(timeout))
    controls = trusted_controls(deadline)
    require("controls-rejected", controls_source == controls["source"]
            and expected_sha256 == controls["manifest_sha256"])
    capability.bounded_source_check(controls_source["commit"], controls_source["tree"], deadline)
    root = qa.cloud_dev.ROOT.resolve()
    approved = root / INPUT_PATH
    require("input-rejected", isinstance(path, Path) and path.absolute() == approved
            and isinstance(expected_sha256, str) and re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is not None)
    signing._ordinary(path)
    require("input-rejected", 0 < path.stat().st_size == controls["manifest_bytes"] <= 128*1024)
    raw = path.read_bytes()
    frozen = git_blob(root, controls_source["commit"], INPUT_PATH, deadline)
    require("input-rejected", frozen == raw and hashlib.sha256(raw).hexdigest() == expected_sha256)
    value = signing._json(path, expected_sha256)
    fields = {"schema", "source", "artifact", "transport", "receipt_index", "unsigned_build_request", "signed_targets",
              "signed_executable", "payload_file_count", "payload_total_file_bytes", "payload_files_canonical_sha256",
              "success_receipts_count", "success_receipts_total_bytes", "success_receipts_canonical_sha256",
              "promotion_allowed", "release_qualified", "updater_build"}
    source = {**PRODUCT_SOURCE, "release_version": PRODUCT_VERSION, "python": "3.13.7",
              "lock_manifest_sha256": "0cdf6ccf7022ca3345ab4d28c58c3aac7596ae4ec41f69bfc7c65c3523475f01"}
    require("input-rejected", type(value) is dict and set(value) == fields and value["schema"] == INPUT_SCHEMA
            and value["source"] == source and value["signed_targets"] == ["CostFlow.exe"]
            and value["success_receipts_count"] == 13 and type(value["success_receipts_count"]) is int
            and value["promotion_allowed"] is False and value["release_qualified"] is False)
    index = value["receipt_index"]
    require("input-rejected", type(index) is dict and set(index) == set(qa.PAYLOAD_QA_RECEIPTS))
    for name, row in index.items():
        require("input-rejected", type(row) is dict and set(row) == {"bytes", "sha256", "schema"}
                and type(row["bytes"]) is int and 0 < row["bytes"] <= 16 * 1024 * 1024
                and isinstance(row["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) is not None
                and row["schema"] == qa.PAYLOAD_QA_RECEIPTS[name][2])
    artifact = value["artifact"]
    require("input-rejected", type(artifact) is dict and set(artifact) == {"archive_bytes", "verified_download_sha256",
        "artifact_id", "artifact_name", "creation_utc", "expiry_utc", "repository", "run_id", "run_attempt",
        "signing_commit", "signing_tree", "controller_sha256", "workflow_sha256"}
        and artifact["repository"] == "justintanghx/CostFlow-Signing" and artifact["run_attempt"] == 1
        and type(artifact["run_attempt"]) is int)
    for key in ("artifact_id", "run_id", "archive_bytes"):
        require("input-rejected", type(artifact[key]) is int and 0 < artifact[key] <= 2**63-1)
    require("input-rejected", artifact["archive_bytes"] <= 512 * 1024 * 1024
            and isinstance(artifact["artifact_name"], str) and re.fullmatch(r"[A-Za-z0-9._-]{1,160}", artifact["artifact_name"]) is not None)
    for key, length in (("verified_download_sha256", 64), ("signing_commit", 40), ("signing_tree", 40),
                        ("controller_sha256", 64), ("workflow_sha256", 64)):
        require("input-rejected", isinstance(artifact[key], str) and re.fullmatch(r"[0-9a-f]{"+str(length)+"}", artifact[key]) is not None)
    created = datetime.fromisoformat(artifact["creation_utc"].replace("Z", "+00:00"))
    expiry = datetime.fromisoformat(artifact["expiry_utc"].replace("Z", "+00:00"))
    require("input-rejected", created.tzinfo is not None and expiry.tzinfo is not None
            and created <= datetime.now(UTC) < expiry and 0 < (expiry-created).total_seconds() <= 86400)
    require("input-rejected", value["updater_build"] == {"velopack_commit": VELOPACK_SOURCE,
        "xdialog_commit": XDIALOG_SOURCE, "xdialog_crate_sha256": XDIALOG_CRATE_SHA256,
        "baseline_image_sha256": "3efb777551ccb3c9bdfbde6eadee65cfd35e9abaa1cdffd776242f139212ebde"})
    proof_path = root / UPDATER_PROOF_PATH
    require("updater-source-required", proof_path.is_file())
    signing._ordinary(proof_path)
    require("updater-source-rejected", 0 < proof_path.stat().st_size <= 128*1024)
    proof_raw = git_blob(root, controls_source["commit"], UPDATER_PROOF_PATH, deadline)
    require("updater-source-rejected", proof_path.read_bytes() == proof_raw
            and hashlib.sha256(proof_raw).hexdigest() == controls["updater_proof_sha256"])
    updater_source = signing._json(proof_path, controls["updater_proof_sha256"])
    require("updater-source-rejected", type(updater_source) is dict and set(updater_source) == {
        "image", "build", "package_title", "provenance_evidence_sha256"}
        and updater_source["image"] == {"bytes": 3874440, "sha256": value["updater_build"]["baseline_image_sha256"]}
        and updater_source["build"] == value["updater_build"] and updater_source["package_title"] == "CostFlow"
        and type(updater_source["provenance_evidence_sha256"]) is str
        and re.fullmatch(r"[0-9a-f]{64}", updater_source["provenance_evidence_sha256"]) is not None)
    transport = value["transport"]
    require("input-rejected", type(transport) is dict and set(transport) == {"format", "outer_exact_members",
        "inner_archive_bytes", "inner_archive_sha256", "inner_payload_directory", "inner_success_receipt_names"}
        and transport["format"] == "github-outer-zip-with-one-inner-zip" and transport["inner_payload_directory"] == "payload/"
        and transport["outer_exact_members"] == ["costflow-fixed-result.zip"]
        and transport["inner_success_receipt_names"] == sorted(index)
        and type(transport["inner_archive_bytes"]) is int and 0 < transport["inner_archive_bytes"] <= 512*1024*1024)
    request = value["unsigned_build_request"]
    require("input-rejected", type(request) is dict and set(request) == {"artifact_id", "artifact_sha256", "build_run_id",
        "inventory_sha256", "manifest_sha256", "source_commit"} and request["source_commit"] == PRODUCT_SOURCE["commit"]
        and request["manifest_sha256"] == index["normalized-input.json"]["sha256"])
    for key in ("artifact_id", "build_run_id"):
        require("input-rejected", isinstance(request[key], str) and re.fullmatch(r"[1-9][0-9]{0,19}", request[key]) is not None)
    for block, keys in ((transport, ("inner_archive_sha256",)), (request, ("artifact_sha256", "inventory_sha256",)),
                        (value, ("payload_files_canonical_sha256", "success_receipts_canonical_sha256"))):
        for key in keys:
            require("input-rejected", isinstance(block[key], str) and re.fullmatch(r"[0-9a-f]{64}", block[key]) is not None)
    for key, cap in (("payload_file_count",10000), ("payload_total_file_bytes",1024*1024*1024),
                     ("success_receipts_total_bytes",64*1024*1024)):
        require("input-rejected", type(value[key]) is int and 0 < value[key] <= cap)
    signed = signing._declared_inventory([value["signed_executable"]])
    require("input-rejected", set(signed) == {"CostFlow.exe"})
    capability.remaining(deadline)
    return {"binding": value, "path": path, "sha256": expected_sha256, "controls_source": dict(controls_source),
            "updater_source": updater_source}


def validate_context(context, *, timeout):
    material = context["signed_input"]
    verified = read_input_binding(material["path"], material["sha256"], material["controls_source"], timeout=timeout)
    require("input-rejected", material == verified and context["binding"] == verified["binding"]
            and context["product_source"] == PRODUCT_SOURCE and context["input_binding_sha256"] == verified["sha256"]
            and context["valid_until_utc"] == verified["binding"]["artifact"]["expiry_utc"]
            and context["version"] == PRODUCT_VERSION and context["bindings"] == {
                "owner_binding_sha256": verified["sha256"],
                "manifest_sha256": verified["binding"]["receipt_index"]["unsigned-manifest.json"]["sha256"],
                "receipt_aggregate_sha256": verified["binding"]["success_receipts_canonical_sha256"]})
    from scripts import release_signing_preflight as signing

    signing._inventory(context["inventory"], context["payload"])
    require("input-rejected", qa.payload_canonical_sha256(context["inventory"]) == verified["binding"]["payload_files_canonical_sha256"])


def progress_root_facts(hwnd, pid, identity, proof, binding, checks, deadline):
    """Read only the exact updater root. Source-defined text; no UIA class guess."""
    from ctypes import wintypes

    require("target-popup-rejected", identity[1].name == "Update.exe" and proof == {
        "bytes": 3874440, "sha256": "3efb777551ccb3c9bdfbde6eadee65cfd35e9abaa1cdffd776242f139212ebde"})
    before = native.gui_target_native_identity(hwnd, pid, identity, proof, binding, checks)
    api = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    api.GetUserDefaultLocaleName.argtypes = [wintypes.LPWSTR, ctypes.c_int]
    api.GetUserDefaultLocaleName.restype = ctypes.c_int
    locale = ctypes.create_unicode_buffer(85)
    require("target-popup-rejected", api.GetUserDefaultLocaleName(locale, len(locale)) > 0 and locale.value == "en-US")
    metadata = native.passive.native_window(hwnd, deadline=deadline, collect_body=True, operation_scope="read-only", private_root_text=True,
        private_owner_pid=pid, private_binding_check=lambda:
        native.gui_target_native_identity(hwnd, pid, identity, proof, binding, checks) == before)
    ok, button = taskdialog_button_binding(metadata, hwnd, pid, deadline,
        lambda: native.gui_target_native_identity(hwnd, pid, identity, proof, binding, checks) == before)
    require("target-popup-rejected", button["reason"] == "matched")
    taskdialog_metadata_contract(metadata, hwnd, pid, ok, title="CostFlow Update", heading="Installing Update",
                                 content="Updating to version 2.4.7-rc.1, please wait...")
    require("target-popup-rejected", before == native.gui_target_native_identity(hwnd, pid, identity, proof, binding, checks))
    return metadata


def taskdialog_button_binding(metadata, hwnd, pid, deadline, check_binding):
    """Bind the sole already-read UIA button to this retained root; never act on it.

    TaskDialog's logical default OK is not a promise of direct-child Win32 ID 1.
    No desktop scan, focus operation or raw identity enters the public result.
    """
    api = ctypes.WinDLL("user32", use_last_error=True, winmode=0x800)
    for name, args, result in (
        ("GetDlgItem", [ctypes.c_void_p, ctypes.c_int32], ctypes.c_void_p),
        ("GetWindowThreadProcessId", [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)], ctypes.c_uint32),
        ("IsChild", [ctypes.c_void_p, ctypes.c_void_p], ctypes.c_int32),
        ("GetAncestor", [ctypes.c_void_p, ctypes.c_uint32], ctypes.c_void_p),
        ("GetParent", [ctypes.c_void_p], ctypes.c_void_p),
        ("IsWindowVisible", [ctypes.c_void_p], ctypes.c_int32),
        ("IsWindowEnabled", [ctypes.c_void_p], ctypes.c_int32)):
        function = getattr(api, name)
        function.argtypes, function.restype = args, result
    capability.remaining(deadline)
    require("ownership-rejected", check_binding() is True)
    direct = int(api.GetDlgItem(hwnd, 1) or 0)
    rows = metadata.get("uia", {}).get("body", {}).get("rows", [])
    buttons = [row for row in rows if type(row) is dict and row.get("properties", {}).get("control_type_id") == 50000] if type(rows) is list else []
    result = {"present":False,"owner_matches":False,"reason":"missing","direct_lookup_present":direct > 0,
        "candidate_unique":len(buttons) == 1,"child_matches":False,"root_matches":False,
        "visible":False,"enabled":False,"stable":False}
    def finish(candidate):
        require("ownership-rejected", check_binding() is True)
        capability.remaining(deadline)
        return candidate, result
    if len(buttons) != 1:
        result["reason"] = "ambiguous" if buttons else "missing"
        return finish(0)
    row = buttons[0]
    properties, name = row.get("properties", {}), row.get("name", {})
    candidate = properties.get("native_hwnd")
    if (type(candidate) is not int or candidate <= 0 or properties.get("pid") != pid
            or properties.get("enabled") is not True or name.get("state") != "measured"
            or name.get("text") not in {"OK", "&OK"}):
        result["reason"] = "candidate-rejected"
        return finish(0)
    result["present"] = True
    def facts():
        capability.remaining(deadline)
        owner = ctypes.c_uint32()
        tid = int(api.GetWindowThreadProcessId(candidate, ctypes.byref(owner)))
        return (tid, owner.value, bool(api.IsChild(hwnd, candidate)), int(api.GetAncestor(candidate, 2) or 0),
            int(api.GetParent(candidate) or 0), bool(api.IsWindowVisible(candidate)), bool(api.IsWindowEnabled(candidate)))
    before, after = facts(), facts()
    require("ownership-rejected", check_binding() is True)
    capability.remaining(deadline)
    result.update(owner_matches=before[0] > 0 and before[1] == pid, child_matches=before[2],root_matches=before[3] == hwnd,
                  visible=before[5],enabled=before[6],stable=before == after)
    result["reason"] = ("owner-unavailable" if before[0] == 0 else "owner-mismatch" if not result["owner_matches"] else
        "relationship-rejected" if not result["child_matches"] or not result["root_matches"] or before[4] == 0 else
        "state-rejected" if not result["visible"] or not result["enabled"] else "unstable" if not result["stable"] else "matched")
    return finish(candidate if result["reason"] == "matched" else 0)


def taskdialog_metadata_contract(metadata, hwnd, pid, ok, *, title, heading, content):
    """Pure scoped UIA metadata contract, shared with the self-owned fixture.

    This conveys no source, signature, process authority or product permission.
    Production callers must independently establish those facts before/after it.
    """
    require("target-popup-rejected", type(ok) is int and ok > 0)
    uia, body = metadata.get("uia", {}), metadata.get("uia", {}).get("body", {})
    root_errors = uia.get("property_errors", {})
    require("target-popup-rejected", "error" not in metadata and "error" not in uia
            and type(root_errors) is dict and (not root_errors or set(root_errors) == {"offscreen"} and native.passive.canonical_unknown(uia, "offscreen"))
            and metadata.get("root_owner_hwnd") == hwnd and metadata.get("parent_hwnd") == 0
            and uia.get("pid") == pid and uia.get("native_hwnd") == hwnd and uia.get("control_type_id") == 50032
            and uia.get("window_pattern") is True and type(uia.get("is_modal")) is bool and type(uia.get("is_dialog")) is bool
            and uia.get("private_name", {}).get("state") == "measured"
            and uia["private_name"].get("text") == title
            and body.get("complete") is True and body.get("text_complete") is True
            and body.get("input_policy") == "no-global-input" and body.get("warning_text") is False)
    rows = body.get("rows")
    require("target-popup-rejected", type(rows) is list and 0 < len(rows) <= 64)
    names, progress, buttons, titlebars = set(), 0, [], 0
    for row in rows:
        properties, name = row.get("properties", {}), row.get("name", {})
        child = {**properties, "property_errors": row.get("property_errors", {})}
        require("target-popup-rejected", properties.get("pid") == pid
                and name.get("state") == "measured" and type(name.get("text")) is str
                and properties.get("control_type_id") in {50000, 50006, 50012, 50020, 50026, 50033, 50037}
                and native.passive.root_nonmodal(child, allow_unsupported=True, allow_nonwindow_unknown=True)
                and (properties.get("window_pattern") is False or native.passive.canonical_unknown(child, "window_pattern"))
                and (type(properties.get("native_hwnd")) is int or native.passive.canonical_unknown(child, "native_hwnd")))
        kind, text = properties["control_type_id"], name["text"]
        if kind == 50037:
            # Microsoft defines TitleBar as empty, nonfocusable noncontent.
            # Do not guess OS caption-button IDs or admit unmeasured children.
            require("target-popup-rejected", row.get("depth") == 1 and text == ""
                    and properties.get("keyboard_focus") is False)
            titlebars += 1
            require("target-popup-rejected", titlebars == 1)
            continue
        if kind == 50000:
            require("target-popup-rejected", properties.get("native_hwnd") == ok and text.replace("&", "") == "OK")
            buttons.append(ok)
        elif kind == 50012:
            progress += 1  # Value/percentage/marquee and geometry intentionally have no static predicate.
        elif kind != 50006:
            require("target-popup-rejected", text in {"", title, heading, content})
            names.add(text)
    require("target-popup-rejected", progress == 1 and buttons == [ok]
            and {heading, content} <= names)
    for index, row in enumerate(rows):
        if row["properties"]["control_type_id"] == 50037:
            require("target-popup-rejected", index+1 == len(rows) or rows[index+1].get("depth") == 1)
    return metadata


def require(code, condition):
    if not condition:
        raise InputRefusal(code) if code in INPUT_FAILURE_CODES else capability.Refusal(code)


def target_policy(current, owners, tracked):
    """No background exemption: only target-linked roots need a product contract."""
    windows, relations = current["windows"], current["relations"]
    require("security-rejected", set(current["security"]) == native.SECURITY_PROCESSES
            and all(type(rows) is list and not rows for rows in current["security"].values()))
    for hwnd, window in windows.items():
        root, owner, parent, enabled = relations[hwnd]
        require("ownership-rejected", root != 0 and type(window["pid"]) is int and window["pid"] > 0)
        if window["pid"] in tracked:
            require("target-popup-rejected", hwnd in owners and owners[hwnd]["pid"] == window["pid"]
                    and (root, owner, parent) == (hwnd, 0, 0) and enabled is True)
        else:
            require("target-popup-rejected", not ({root, owner, parent} & set(owners))
                    and not (set(current["related_pids"][hwnd]) & set(tracked)))
    require("ownership-rejected", set(owners) <= set(windows))


class OwnedProductUIA:
    def __init__(self, source, environment, budget):
        self.source, self.environment, self.budget = source, environment, budget
        self.targets = {}
        tool = shutil.which("winapp", path=environment.get("PATH", environment.get("Path")))
        require("tool-rejected", tool is not None and Path(tool).suffix.lower() == ".exe")
        self.tool = native.local_image_path(tool).resolve(strict=True)
        self.proof = native.python_image(str(self.tool))
        capability.tool_version_output(qa.command(str(self.tool), "--version", env=environment, timeout=self.timeout()))
        self.check_tool()

    def check_tool(self):
        native.signatures._bound_file(self.tool, self.proof["bytes"], self.proof["sha256"])

    def timeout(self, cap=15):
        return min(cap, qa._functional_timeout(self.budget))

    def uia(self, verb, pid, *arguments, env=None, window=None, timeout=15, **options):
        require("ownership-rejected", type(pid) is int and pid > 0 and type(window) is int and window > 0)
        require("ownership-rejected", (pid, window) in self.targets and self.targets[(pid, window)]["role"] == "login")
        require("invoke-result-rejected", verb in {"inspect", "search", "get-property", "get-value", "invoke"}
                and (verb != "invoke" or len(arguments) == 3 and arguments[1:] == ("--action", "invoke")))
        row = self.targets[(pid, window)]
        def owner():
            return native.gui_target_native_identity(window, pid, row["identity"], row["proof"], row["binding"], {})
        require("ownership-rejected", owner() == row["native"])
        self.check_tool()
        value = qa.uia(verb, pid, *arguments, env=self.environment, window=window,
                       timeout=min(qa._functional_timeout(timeout), self.timeout()), executable=str(self.tool), **options)
        self.timeout()
        self.check_tool()
        held = native.read_owned_handle(row["binding"]["api"], row["binding"]["handle"], include_image=False, exit_times=True)
        require("ownership-rejected", held["pid"] == pid and held["creation"] == row["binding"]["identity"]["creation"])
        # Invoke may intentionally make the old GUI exit. Only the retained
        # original object may explain its absence; a read never admits that.
        require("ownership-rejected", type(held["exited"]) is bool
                and (verb == "invoke" and held["exited"] or held["exited"] is False and owner() == row["native"]))
        if verb == "inspect":
            require("ownership-rejected", len(value["windows"]) == 1
                    and int(str(value["windows"][0].get("hwnd", 0)), 0) == window)
        return value

    def bind(self, hwnd, pid, identity, proof, binding, checks, *, product_role="login", deadline=None):
        # The old direct worker flag carries an exact target request here. No
        # observe_windows(direct_baseline=True) or desktop-body collection occurs.
        def left():
            seconds = self.timeout() if deadline is None else min(self.timeout(), deadline - time.monotonic())
            require("timed-out", seconds > 0)
            return seconds
        left()
        before = native.gui_target_native_identity(hwnd, pid, identity, proof, binding, checks)
        target = {"hwnd": hwnd, "pid": pid, "created": identity[0], "path": str(identity[1]),
                  "bytes": proof["bytes"], "sha256": proof["sha256"],
                  "native_creation_filetime": binding["identity"]["creation"]}
        require("ownership-rejected", native.valid_gui_target(target))
        timeout = int(left())
        require("timed-out", timeout >= 1)
        value = native.run_json(*native.observation_command(self.source, direct_baseline=True),
                                role="observation", timeout=timeout, gui_target=target, product_role=product_role)
        left()
        require("target-popup-rejected", native.valid_product_gui_binding(value, self.source, target, product_role, runtime=True))
        require("ownership-rejected", tuple(value["native_binding"]) == before
                == native.gui_target_native_identity(hwnd, pid, identity, proof, binding, checks))
        left()
        self.targets[(pid, hwnd)] = {"role": product_role, "identity": identity, "proof": proof,
                                    "binding": binding, "native": before}
        return before

    def snapshot(self, checks, tracked):
        """Enumerate scalar owners/links; never read unrelated UIA bodies."""
        from ctypes import wintypes

        import psutil

        native.default_desktop(checks)
        context = native.desktop_context()
        session = context.get("session_id")
        require("security-rejected", all(context.get(key) is True for key in
            ("session_query_succeeded", "station_available", "station_is_winsta0", "thread_desktop_available",
             "thread_desktop_is_default")) and session == native.local_process_session(os.getpid())
            and native.local_session_active(session) is True)
        windows = native.visible_windows(checks)
        deadline = time.monotonic() + self.timeout(12)
        security = native.security_process_names(psutil, deadline, owner_pids=set(windows.values()))
        api = ctypes.WinDLL("user32", use_last_error=True, winmode=0x800)
        for name in ("GetAncestor", "GetWindow"):
            function = getattr(api, name)
            function.argtypes, function.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
        api.GetParent.argtypes, api.GetParent.restype = [wintypes.HWND], wintypes.HWND
        api.IsWindowEnabled.argtypes, api.IsWindowEnabled.restype = [wintypes.HWND], wintypes.BOOL
        api.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        api.GetWindowThreadProcessId.restype = wintypes.DWORD
        relations = {hwnd: (int(api.GetAncestor(hwnd, 3) or 0), int(api.GetWindow(hwnd, 4) or 0),
                            int(api.GetParent(hwnd) or 0), bool(api.IsWindowEnabled(hwnd))) for hwnd in windows}
        related_pids = {}
        for hwnd, links in relations.items():
            related_pids[hwnd] = set()
            for link in links[:3]:
                if link:
                    pid = wintypes.DWORD()
                    require("ownership-rejected", api.GetWindowThreadProcessId(link, ctypes.byref(pid)) != 0 and pid.value != 0)
                    related_pids[hwnd].add(pid.value)
        for pid, row in tracked.items():
            held = native.read_owned_handle(row["binding"]["api"], row["binding"]["handle"], include_image=False, exit_times=True)
            require("ownership-rejected", held["pid"] == pid and held["creation"] == row["binding"]["identity"]["creation"])
            if not held["exited"]:
                require("security-rejected", session == native.local_process_session(pid))
        native.default_desktop(checks)
        require("security-rejected", context == native.desktop_context())
        self.timeout()
        return {"desktop": "WinSta0/Default", "active": True, "session_id": session, "security": security,
                "windows": {hwnd: {"hwnd": hwnd, "pid": pid, "visible": True} for hwnd, pid in windows.items()},
                "relations": relations, "related_pids": related_pids}
