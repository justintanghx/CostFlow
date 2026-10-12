"""Disabled, independently approved CurrentUser Root scope for native QA checks.

Store ownership/AUTO_RESYNC/persisted readback follow MachinePublicStores at
CostFlow a9d0cf3b10c86f466676bbe721cb0afcd4f15289. This isolated adapter adds
only the exact public Root, holds its original native context, and never opens
TrustedPublisher or a machine store. No installer or private key is accepted.
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import re
import sys
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from scripts import cloud_wrapper_checkpoint as wrapper
from scripts import release_signing_preflight as gate

ROOT = Path(__file__).resolve().parents[1]
MODULE = "scripts/cloud_qa_verification_trust.py"
TEMPLATE = "scripts/cloud_qa_verification_approval.disabled.json"
PUBLIC_ROOT_SHA256 = gate.SIGNER["root_sha256"]
LIMITS = {"seconds": 1200, "cleanup_reserve_seconds": 30, "store": "CurrentUser/Root",
    "max_ca_bytes": 16384, "max_verifier_processes": 32}


def require(condition, code):
    gate._require(condition, "QA verification trust rejected", "QA_TRUST_" + code)


def approval_path(environ=None):
    root = Path((os.environ if environ is None else environ).get("RUNNER_TEMP", ""))
    require(root.is_absolute() and ".." not in root.parts and not root.is_relative_to(ROOT), "APPROVAL_LOCATION")
    return root / "costflow-derived-qa-approval/approval.json"


def account_sid():
    """Read this process's Windows account only, with a closed query token."""
    require(sys.platform == "win32", "WINDOWS")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    native = ctypes.WinDLL("advapi32", use_last_error=True, winmode=0x800)
    native.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    native.OpenProcessToken.restype = ctypes.c_int32
    native.GetTokenInformation.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
    native.GetTokenInformation.restype = ctypes.c_int32
    native.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    native.ConvertSidToStringSidW.restype = ctypes.c_int32
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int32
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    token, text = ctypes.c_void_p(), ctypes.c_void_p()
    require(bool(native.OpenProcessToken(ctypes.c_void_p(-1), 8, ctypes.byref(token))) and token.value, "ACCOUNT_TOKEN")
    try:
        size = ctypes.c_uint32()
        native.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
        require(0 < size.value <= 4096, "ACCOUNT_SIZE")
        buffer = ctypes.create_string_buffer(size.value)
        require(bool(native.GetTokenInformation(token, 1, buffer, size, ctypes.byref(size))), "ACCOUNT_IDENTITY")
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p)).contents
        require(bool(native.ConvertSidToStringSidW(sid, ctypes.byref(text))) and text.value, "ACCOUNT_IDENTITY")
        value = ctypes.wstring_at(text.value)
        require(value.startswith("S-1-") and len(value) <= 184, "ACCOUNT_IDENTITY")
        return value
    finally:
        freed = not text.value or not kernel.LocalFree(text)
        closed = bool(kernel.CloseHandle(token))
        require(freed and closed, "ACCOUNT_CLOSE")


# Frozen prior consent and separately authenticated runtime evidence. No grant authoring.
SCOPE_LIMITS = {"max_qa_runs": 1, "max_issuer_runs": 1, "max_attempts": 1,
                "challenge_seconds": 60, "work_seconds": 1170, "job_seconds": 1200,
                "process_cleanup_until_seconds": 1190, "cleanup_until_seconds": 1195}
CONTEXT_KEYS = {"repository", "event", "workflow_sha", "ref", "run_id", "actor",
                "triggering_actor", "attempt", "account_sid"}
PIN_KEYS = {"repository", "commit", "ref", "workflow_path", "workflow_sha256", "job_name", "workflow_id", "run_number"}
SCOPE_KEYS = {"repository", "event", "workflow_sha", "ref", "actor", "triggering_actor",
              "attempt", "account_policy"}
GRANT_KEYS = {"schema", "delivery_approved", "qualification_bridge_only", "unattended_allowed",
              "mechanical_binding_allowed", "signing_allowed", "production_allowed", "scope_id",
              "controller_source", "product_source", "delivery_code_sha256", "issuer_pin", "qa_pin",
              "allocation", "qa_scope", "input_hashes", "approval_hashes", "owner_batch_sha256",
              "approved_utc", "expires_utc", "limits"}
QA_SCOPE_KEYS = {"schema", "enabled", "temporary_current_user_root_approved", "windows_rehearsal_qualified",
                 "signing_allowed", "installer_execution_allowed", "machine_trust_allowed", "trusted_publisher_allowed",
                 "source", "implementation", "profile_sha256", "root", "qa_scope", "scope_id", "approved_utc",
                 "public_root", "limits", "pending"}


def scoped_utc(value):
    from datetime import datetime

    require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", value), "UTC")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        require(False, "UTC")


def validate_scoped_grant(value, controller, code_sha, now):
    require(type(value) is dict and set(value) == GRANT_KEYS
            and value["schema"] == "costflow.qa_exact_run_delivery_authorization.v3", "SCOPE_SCHEMA")
    require(all(value[k] is True for k in ("delivery_approved", "qualification_bridge_only", "mechanical_binding_allowed"))
            and all(value[k] is False for k in ("unattended_allowed", "signing_allowed", "production_allowed"))
            and value["limits"] == SCOPE_LIMITS, "SCOPE_AUTHORITY")
    require(type(controller) is dict and set(controller) == {"commit", "tree"}
            and all(gate._hex(v, 40) for v in controller.values())
            and value["controller_source"] == controller
            and gate._hex(code_sha) and value["delivery_code_sha256"] == code_sha
            and gate._hex(value["scope_id"]) and gate._hex(value["owner_batch_sha256"]), "SCOPE_SOURCE")
    for role, path in (("qa", ".github/workflows/cloud-signing-prepared.yml"),
                       ("issuer", ".github/workflows/cloud-qa-exact-run-approval-owner.disabled.yml")):
        pin = value[role + "_pin"]
        require(type(pin) is dict and set(pin) == PIN_KEYS
                and pin["repository"] == "justintanghx/CostFlow-Signing" and pin["workflow_path"] == path
                and gate._hex(pin["commit"], 40) and gate._hex(pin["workflow_sha256"])
                and isinstance(pin["ref"], str) and re.fullmatch(r"refs/tags/[A-Za-z0-9_.-]{1,100}", pin["ref"])
                and isinstance(pin["job_name"], str) and re.fullmatch(r"[A-Za-z0-9_. -]{1,100}", pin["job_name"])
                and all(type(pin[k]) is int and 0 < pin[k] <= 2**63 - 1 for k in ("workflow_id", "run_number")), "SCOPE_PIN")
    allocation = value["allocation"]
    require(type(allocation) is dict and set(allocation) == {"qa", "issuer"}, "ALLOCATION")
    for role, slot in allocation.items():
        require(type(slot) is dict and set(slot) == {"workflow_id", "run_number"}
                and all(type(v) is int and 0 < v <= 2**63 - 1 for v in slot.values())
                and slot == {k: value[role + "_pin"][k] for k in ("workflow_id", "run_number")}, "ALLOCATION")
    require(allocation["qa"]["workflow_id"] != allocation["issuer"]["workflow_id"], "ALLOCATION")
    scope = value["qa_scope"]
    require(type(scope) is dict and set(scope) == SCOPE_KEYS and type(scope.get("attempt")) is int
            and scope == {"repository": "justintanghx/CostFlow-Signing", "event": "workflow_dispatch",
            "workflow_sha": value["qa_pin"]["commit"], "ref": value["qa_pin"]["ref"],
            "actor": "justintanghx", "triggering_actor": "justintanghx", "attempt": 1,
            "account_policy": "actual-account-of-pinned-hosted-job"}, "QA_SCOPE")
    for key, names in (("input_hashes", {"current", "profile"}), ("approval_hashes", {"qa", "outer"})):
        hashes = value[key]
        require(type(hashes) is dict and set(hashes) == names and all(gate._hex(h) for h in hashes.values()), "SCOPE_HASHES")
    app = value["product_source"]
    require(type(app) is dict and set(app) == {"commit", "tree", "release_version", "python", "lock_manifest_sha256"}
            and gate._hex(app["commit"], 40) and gate._hex(app["tree"], 40)
            and app["python"] == "3.13.7" and gate._hex(app["lock_manifest_sha256"])
            and isinstance(app["release_version"], str)
            and re.fullmatch(r"\d+\.\d+\.\d+(?:-rc\.[1-9][0-9]*)?", app["release_version"]), "PRODUCT_SCOPE")
    require(scoped_utc(value["approved_utc"]) <= now < scoped_utc(value["expires_utc"]), "SCOPE_TIME")
    return value


def validate_qa_scope(selected, grant):
    require(type(selected) is dict and set(selected) == QA_SCOPE_KEYS
            and selected["schema"] == "costflow.qa_verification_trust_approval.v2"
            and all(selected[k] is True for k in ("enabled", "temporary_current_user_root_approved", "windows_rehearsal_qualified"))
            and all(selected[k] is False for k in ("signing_allowed", "installer_execution_allowed", "machine_trust_allowed", "trusted_publisher_allowed"))
            and selected["limits"] == LIMITS and selected["pending"] == [], "AUTHORITY")
    require(selected["qa_scope"] == grant["qa_scope"] and selected["scope_id"] == grant["scope_id"]
            and selected["approved_utc"] == grant["approved_utc"] and selected["source"] == grant["product_source"]
            and type(selected["implementation"]) is dict
            and {k: selected["implementation"].get(k) for k in ("commit", "tree")} == grant["controller_source"]
            and selected["profile_sha256"] == grant["input_hashes"]["profile"]
            and type(selected["public_root"]) is dict and selected["public_root"].get("sha256") == PUBLIC_ROOT_SHA256,
            "PROVENANCE")


def validate_slot(grant, role, run):
    """One immutable GitHub workflow/counter slot, never a local-directory claim."""
    pin, slot = grant[role + "_pin"], grant["allocation"][role]
    require(type(run) is dict and type(run.get("id")) is int and 0 < run["id"] <= 2**63 - 1
            and type(run.get("workflow_id")) is int and run["workflow_id"] == slot["workflow_id"]
            and type(run.get("run_number")) is int and run["run_number"] == slot["run_number"]
            and type(run.get("run_attempt")) is int and run["run_attempt"] == 1
            and run.get("event") == "workflow_dispatch" and run.get("head_sha") == pin["commit"]
            and run.get("head_branch") == pin["ref"].removeprefix("refs/tags/") and run.get("path") == pin["workflow_path"]
            and run.get("actor", {}).get("login") == run.get("triggering_actor", {}).get("login") == "justintanghx"
            and run.get("repository", {}).get("full_name") == pin["repository"]
            and run.get("head_repository", {}).get("full_name") == pin["repository"]
            and run["head_repository"].get("fork") is False, "ONE_RUN_SLOT")
    return {"workflow_id": run["workflow_id"], "run_number": run["run_number"], "run_id": str(run["id"])}


def validate_runtime_binding(grant, receipt, admission, env, now, authorization_sha):
    from datetime import timedelta

    keys = {"schema", "owner_authorization_sha256", "issuer_run_id", "issuer_attempt", "qa_context", "challenge",
            "readiness", "approval_hashes", "approved_utc", "bound_utc", "expires_utc", "allocation",
            "qa_job_started_utc", "batch_started_utc"}
    require(type(receipt) is dict and set(receipt) == keys
            and receipt["schema"] == "costflow.qa_exact_run_delivery_receipt.v4"
            and receipt["owner_authorization_sha256"] == authorization_sha and gate._hex(authorization_sha)
            and receipt["approved_utc"] == grant["approved_utc"]
            and receipt["approval_hashes"] == grant["approval_hashes"]
            and type(receipt["issuer_attempt"]) is int and receipt["issuer_attempt"] == 1,
            "BINDING_SCHEMA")
    context = receipt["qa_context"]
    require(type(context) is dict and set(context) == CONTEXT_KEYS
            and type(context.get("attempt")) is int and context["attempt"] == 1, "QA_CONTEXT")
    scope = {k: v for k, v in grant["qa_scope"].items() if k != "account_policy"}
    require(all(context[k] == v for k, v in scope.items())
            and isinstance(context["run_id"], str) and re.fullmatch(r"[1-9][0-9]{0,19}", context["run_id"])
            and isinstance(context["account_sid"], str) and len(context["account_sid"]) <= 184
            and re.fullmatch(r"S-1-(?:[0-9]+-){1,14}[0-9]+", context["account_sid"]), "QA_CONTEXT")
    allocation = receipt["allocation"]
    require(type(allocation) is dict and set(allocation) == {"qa", "issuer"}, "ALLOCATION")
    for role, slot in allocation.items():
        require(type(slot) is dict and set(slot) == {"workflow_id", "run_number", "run_id"}
                and all(type(slot[k]) is int and 0 < slot[k] <= 2**63 - 1 for k in ("workflow_id", "run_number"))
                and {k: slot[k] for k in ("workflow_id", "run_number")} == grant["allocation"][role]
                and isinstance(slot["run_id"], str) and re.fullmatch(r"[1-9][0-9]{0,19}", slot["run_id"]), "ALLOCATION")
    require(allocation["qa"]["run_id"] == context["run_id"] and allocation["issuer"]["run_id"] == receipt["issuer_run_id"]
            and allocation["qa"]["run_id"] != allocation["issuer"]["run_id"], "ALLOCATION")
    for key, extra in (("challenge", set()), ("readiness", {"issuer_run_id", "issuer_attempt"})):
        row = receipt[key]
        require(type(row) is dict and set(row) == {"artifact_id", "archive_bytes", "archive_sha256", "json_sha256", "created_utc"} | extra
                and type(row["artifact_id"]) is int and row["artifact_id"] > 0
                and type(row["archive_bytes"]) is int and 0 < row["archive_bytes"] <= 16384
                and gate._hex(row["archive_sha256"]) and gate._hex(row["json_sha256"]), "BINDING_DESCRIPTOR")
    require(receipt["readiness"]["issuer_run_id"] == receipt["issuer_run_id"]
            and type(receipt["readiness"]["issuer_attempt"]) is int
            and receipt["readiness"]["issuer_attempt"] == 1, "BINDING_DESCRIPTOR")
    approved, start, batch = (scoped_utc(receipt[k]) for k in ("approved_utc", "qa_job_started_utc", "batch_started_utc"))
    created = scoped_utc(receipt["challenge"]["created_utc"])
    bound, expiry = scoped_utc(receipt["bound_utc"]), scoped_utc(receipt["expires_utc"])
    require(scoped_utc(grant["expires_utc"]) >= start + timedelta(seconds=1200)
            and approved <= start <= batch <= scoped_utc(receipt["readiness"]["created_utc"]) <= created <= bound <= now
            and bound < expiry <= min(created + timedelta(seconds=60), start + timedelta(seconds=1170),
                                      batch + timedelta(seconds=1170), scoped_utc(grant["expires_utc"])), "BINDING_TIME")
    admission_keys = {"schema", "owner_authorization_sha256", "delivery_receipt_sha256", "qa_context", "approved_utc",
                      "bound_utc", "accepted_utc", "challenge_started_utc", "batch_started_utc"}
    require(type(admission) is dict and set(admission) == admission_keys
            and admission["schema"] == "costflow.qa_exact_run_delivery_ready.v2"
            and admission["owner_authorization_sha256"] == authorization_sha
            and gate._hex(admission["delivery_receipt_sha256"])
            and admission["qa_context"] == context and admission["approved_utc"] == receipt["approved_utc"]
            and admission["bound_utc"] == receipt["bound_utc"] and admission["batch_started_utc"] == receipt["batch_started_utc"],
            "ADMISSION_SCHEMA")
    local, accepted = scoped_utc(admission["challenge_started_utc"]), scoped_utc(admission["accepted_utc"])
    require(env.get("BATCH_STARTED_UTC") == admission["batch_started_utc"]
            and env.get("COSTFLOW_QA_CHALLENGE_STARTED_UTC") == admission["challenge_started_utc"]
            and batch <= local <= created <= bound <= accepted < min(local + timedelta(seconds=60), expiry)
            and accepted <= now < min(start + timedelta(seconds=1170), batch + timedelta(seconds=1170),
                                     scoped_utc(grant["expires_utc"])), "ADMISSION_TIME")
    mapping = {"repository": "GITHUB_REPOSITORY", "event": "GITHUB_EVENT_NAME", "workflow_sha": "GITHUB_WORKFLOW_SHA",
               "ref": "GITHUB_REF", "run_id": "GITHUB_RUN_ID", "actor": "GITHUB_ACTOR", "triggering_actor": "GITHUB_TRIGGERING_ACTOR"}
    require(all(context[k] == env.get(v) for k, v in mapping.items())
            and env.get("GITHUB_RUN_ATTEMPT") == "1" and env.get("GITHUB_RUN_NUMBER") == str(allocation["qa"]["run_number"])
            and env.get("GITHUB_SHA") == context["workflow_sha"]
            and env.get("GITHUB_WORKFLOW_REF") == context["repository"] + "/" + grant["qa_pin"]["workflow_path"] + "@" + context["ref"]
            and env.get("GITHUB_ACTIONS") == "true" and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and env.get("RUNNER_OS") == "Windows", "HOST")
    return context


def bound_approval(env=None):
    """Read hash-selected original consent plus distinct issuer/receiver evidence."""
    from datetime import UTC, datetime

    env = os.environ if env is None else env
    root = approval_path(env).parent.parent
    files = {"qa": (approval_path(env), "COSTFLOW_QA_TRUST_APPROVAL_SHA256"),
             "scope": (root / "costflow-exact-run-delivery/owner-authorization.json", "OWNER_AUTHORIZATION_SHA256"),
             "receipt": (root / "costflow-exact-run-delivery/delivery-receipt.json", "COSTFLOW_QA_BINDING_SHA256"),
             "admission": (root / "costflow-exact-run-delivery/ready.json", "COSTFLOW_QA_ADMISSION_SHA256")}
    values, proof = {}, {}
    for name, (path, key) in files.items():
        require(gate._hex(env.get(key)), "APPROVAL_HASH")
        gate._ordinary(path)
        require(0 < path.stat().st_size <= 65536, "APPROVAL_SIZE")
        values[name] = gate._json(path, env[key])
        proof[name] = {"path": str(path), "bytes": path.stat().st_size, "sha256": env[key]}
    grant, selected, receipt, admission = (values[k] for k in ("scope", "qa", "receipt", "admission"))
    controller = {"commit": env.get("FROZEN_SOURCE_SHA"), "tree": env.get("FROZEN_SOURCE_TREE")}
    now = datetime.now(UTC)
    validate_scoped_grant(grant, controller, grant.get("delivery_code_sha256"), now)
    validate_qa_scope(selected, grant)
    require(grant["approval_hashes"]["qa"] == env["COSTFLOW_QA_TRUST_APPROVAL_SHA256"]
            and admission["delivery_receipt_sha256"] == env["COSTFLOW_QA_BINDING_SHA256"], "BINDING_HASH")
    context = validate_runtime_binding(grant, receipt, admission, env, now, env["OWNER_AUTHORIZATION_SHA256"])
    require(context["account_sid"] == account_sid(), "ACCOUNT")
    return selected, context, proof


def native_budget_started(grant, receipt, admission, now, clock):
    """Anchor every original offset to the earliest authenticated limit."""
    from datetime import timedelta
    import math

    official = scoped_utc(receipt["qa_job_started_utc"])
    local = scoped_utc(admission["batch_started_utc"])
    require(receipt["batch_started_utc"] == admission["batch_started_utc"]
            and official <= local <= now, "NATIVE_ORIGIN")
    origin = min(official, local, scoped_utc(grant["expires_utc"]) - timedelta(seconds=1200))
    elapsed = (now - origin).total_seconds()
    require(type(clock) in (int, float) and math.isfinite(clock)
            and 0 <= elapsed < SCOPE_LIMITS["work_seconds"], "NATIVE_TIME")
    return clock - elapsed


def native_started(batch_started_utc, env=None):
    """Hash-authenticated original clocks; sampled conservatively without reset."""
    from datetime import UTC, datetime

    env = os.environ if env is None else env
    # Sample monotonic BEFORE reads/UTC so time spent here cannot extend a limit.
    clock = time.monotonic()
    _, _, proof = bound_approval(env)
    values = {key: gate._json(Path(proof[key]["path"]), proof[key]["sha256"])
              for key in ("scope", "receipt", "admission")}
    require(batch_started_utc == values["admission"]["batch_started_utc"], "NATIVE_ORIGIN")
    return native_budget_started(values["scope"], values["receipt"], values["admission"], datetime.now(UTC), clock)


def approve(value, identities, deadline):
    from scripts import cloud_derived_package_owner as owner

    wrapper.budget(deadline)
    selected, context, proof = bound_approval()
    require(gate._same(selected["source"], value["source"]) and gate._same(selected["implementation"], value["implementation"])
        and selected["profile_sha256"] == owner.profile_descriptor(value)["sha256"]
        and gate._same(selected["root"], identities), "PROVENANCE")
    ca = wrapper.bound(selected["public_root"])
    require(0 < ca.stat().st_size <= LIMITS["max_ca_bytes"]
        and selected["public_root"]["sha256"] == PUBLIC_ROOT_SHA256, "PUBLIC_CA")
    wrapper.budget(deadline)
    return selected, context, proof


def public_der(path):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    raw = path.read_bytes()
    require(0 < len(raw) <= LIMITS["max_ca_bytes"] and hashlib.sha256(raw).hexdigest() == PUBLIC_ROOT_SHA256, "PUBLIC_CA")
    certificate = x509.load_der_x509_certificate(raw)
    require(certificate.public_bytes(serialization.Encoding.DER) == raw and certificate.subject == certificate.issuer
        and certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca, "PUBLIC_CA")
    from datetime import UTC, datetime

    require(certificate.not_valid_before_utc <= datetime.now(UTC) < certificate.not_valid_after_utc, "PUBLIC_CA_TIME")
    return raw


class CurrentUserPublicRoot:
    """One held exact public CA; independent persisted baseline restoration."""
    class Context(ctypes.Structure):
        _fields_ = [("encoding", ctypes.c_uint32), ("encoded", ctypes.c_void_p),
                    ("length", ctypes.c_uint32), ("info", ctypes.c_void_p), ("store", ctypes.c_void_p)]

    def __init__(self, selected, deadline):
        self.deadline, self.closed = deadline, False
        self.work_deadline = deadline - LIMITS["cleanup_reserve_seconds"]
        self.cleaning = False
        self.budget()  # Reserve is inside the original total, before native APIs.
        raw = public_der(wrapper.bound(selected["public_root"]))
        self.handle, self.captured, self.baseline = None, None, None
        self.introduced, self.mutation_known, self.cleanup_result = False, True, None
        self.api = ctypes.WinDLL("crypt32", use_last_error=True, winmode=0x800)
        signatures = {
            "CertOpenStore": ([ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p], ctypes.c_void_p),
            "CertControlStore": ([ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p], ctypes.c_int32),
            "CertEnumCertificatesInStore": ([ctypes.c_void_p, ctypes.c_void_p], ctypes.c_void_p),
            "CertDuplicateCertificateContext": ([ctypes.c_void_p], ctypes.c_void_p),
            "CertFreeCertificateContext": ([ctypes.c_void_p], ctypes.c_int32),
            "CertDeleteCertificateFromStore": ([ctypes.c_void_p], ctypes.c_int32),
            "CertCloseStore": ([ctypes.c_void_p, ctypes.c_uint32], ctypes.c_int32),
            "CertGetCertificateContextProperty": ([ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)], ctypes.c_int32),
            "CertAddEncodedCertificateToStore": ([ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)], ctypes.c_int32),
        }
        for name, (args, result) in signatures.items():
            function = getattr(self.api, name)
            function.argtypes, function.restype = args, result
        self.budget()
        self.handle = self.api.CertOpenStore(10, 0, None, 0x00010000 | 0x00004000, "Root")
        require(bool(self.handle), "STORE_OPEN")
        held = []
        try:
            rows, held = self.scan(retain=True)
            self.baseline = rows
            require(rows[PUBLIC_ROOT_SHA256] <= 1 and len(held) == rows[PUBLIC_ROOT_SHA256], "AMBIGUOUS_CA")
            if held:
                self.captured = held.pop()
            else:
                added = ctypes.c_void_p()
                buffer = ctypes.create_string_buffer(raw)
                try:
                    okay = self.api.CertAddEncodedCertificateToStore(self.handle, 1, buffer, len(raw), 1, ctypes.byref(added))
                except BaseException:
                    self.mutation_known = False
                    raise
                if not okay or not added.value:
                    self.mutation_known = False
                    raise gate.PreparationError("QA exact public root add failed", "QA_TRUST_ADD")
                self.captured, self.introduced = added.value, True
            for context in held:
                require(bool(self.api.CertFreeCertificateContext(context)), "CONTEXT_CLOSE")
            self.guard()
        except BaseException as error:
            for context in held:
                self.api.CertFreeCertificateContext(context)
            result = self.cleanup(processes_closed=True)
            if not result["confirmed"]:
                error.cleanup_failure_code = result.get("failure_code", "QA_TRUST_CLEANUP")
            raise

    def budget(self):
        cutoff = self.deadline if self.cleaning else self.work_deadline
        require(not self.closed and time.monotonic() < cutoff, "DEADLINE")

    def enumerate(self, handle, *, retain=False):
        context, held, rows = None, [], Counter()
        try:
            for _ in range(4097):
                self.budget()
                ctypes.set_last_error(0)
                context = self.api.CertEnumCertificatesInStore(handle, context)
                if not context:
                    require(ctypes.get_last_error() & 0xffffffff == 0x80092004, "ENUMERATION")
                    return rows, held
                item = ctypes.cast(context, ctypes.POINTER(self.Context)).contents
                require(item.encoded and 0 < item.length <= 16384, "CERTIFICATE_SIZE")
                sha = hashlib.sha256(ctypes.string_at(item.encoded, item.length)).hexdigest()
                rows[sha] += 1
                require(sum(rows.values()) <= 4096, "ENUMERATION_CAP")
                if sha == PUBLIC_ROOT_SHA256 and retain:
                    for prop in (1, 2, 5, 78):
                        size = ctypes.c_uint32()
                        ctypes.set_last_error(0)
                        found = self.api.CertGetCertificateContextProperty(context, prop, None, ctypes.byref(size))
                        require(not found and ctypes.get_last_error() & 0xffffffff == 0x80092004, "PUBLIC_CONTEXT_HAS_KEY")
                    duplicate = self.api.CertDuplicateCertificateContext(context)
                    require(bool(duplicate), "CONTEXT_HOLD")
                    held.append(duplicate)
            raise gate.PreparationError("QA root enumeration cap", "QA_TRUST_ENUMERATION_CAP")
        except BaseException:
            for captured in held:
                self.api.CertFreeCertificateContext(captured)
            raise
        finally:
            if context:
                require(bool(self.api.CertFreeCertificateContext(context)), "ENUMERATION_CLOSE")

    def scan(self, *, retain=False):
        self.budget()
        require(bool(self.api.CertControlStore(self.handle, 0, 4, None)), "STORE_RESYNC")
        return self.enumerate(self.handle, retain=retain)

    def persisted(self):
        self.budget()
        handle = self.api.CertOpenStore(10, 0, None, 0x00010000 | 0x00004000 | 0x00008000, "Root")
        require(bool(handle), "PERSISTED_OPEN")
        try:
            require(bool(self.api.CertControlStore(handle, 0, 1, None)), "STORE_RESYNC")
            return self.enumerate(handle)[0]
        finally:
            require(bool(self.api.CertCloseStore(handle, 0)), "PERSISTED_CLOSE")

    def guard(self):
        rows, held = self.scan(retain=True)
        try:
            expected = self.baseline + (Counter({PUBLIC_ROOT_SHA256: 1}) if self.introduced else Counter())
            require(rows == expected and held == [self.captured], "OWNED_CONTEXT_REPLACED")
        finally:
            for context in held:
                require(bool(self.api.CertFreeCertificateContext(context)), "CONTEXT_CLOSE")

    def cleanup(self, *, processes_closed):
        if self.closed:
            return dict(self.cleanup_result)
        result = {"confirmed": False, "baseline_preserved": False, "introduced_absent": False,
            "store_closed": False, "deleted_contexts": 0, "preexisting": not self.introduced}
        self.cleaning = True
        try:
            require(processes_closed, "PROCESSES_FIRST")
            require(self.mutation_known and self.baseline is not None, "MUTATION_UNKNOWN")
            self.guard()  # A foreign identical replacement is never a deletion target.
            if self.introduced:
                captured, self.captured = self.captured, None
                require(bool(self.api.CertDeleteCertificateFromStore(captured)), "CONTEXT_DELETE")
                result["deleted_contexts"] = 1
            after = self.persisted()
            result["introduced_absent"] = not self.introduced or after[PUBLIC_ROOT_SHA256] == 0
            result["baseline_preserved"] = after == self.baseline
            require(result["introduced_absent"] and result["baseline_preserved"], "PERSISTED_BASELINE")
        except BaseException as error:
            result["failure_code"] = getattr(error, "code", "QA_TRUST_CLEANUP")
        finally:
            failed = False
            if self.captured:
                try:
                    failed |= not bool(self.api.CertFreeCertificateContext(self.captured))
                except BaseException:
                    failed = True
                self.captured = None
            if self.handle:
                try:
                    failed |= not bool(self.api.CertCloseStore(self.handle, 0))
                except BaseException:
                    failed = True
                self.handle = None
            self.closed = True
            result["store_closed"] = not failed
            if failed:
                result["failure_code"] = "QA_TRUST_STORE_CLOSE"
        result["confirmed"] = not result.get("failure_code") and result["store_closed"]
        if time.monotonic() >= self.deadline:
            result["confirmed"], result["failure_code"] = False, "QA_TRUST_DEADLINE"
        self.cleanup_result = dict(result)
        return result


@contextmanager
def verification_envelope(value, identities, deadline, processes):
    """The caller authenticates original GitHub provenance before entering."""
    work_deadline = deadline - LIMITS["cleanup_reserve_seconds"]
    wrapper.budget(work_deadline)
    selected, context, proof = approve(value, identities, work_deadline)
    stores = CurrentUserPublicRoot(selected, deadline)
    try:
        yield stores
        wrapper.budget(work_deadline)
        require(0 < len(processes) <= LIMITS["max_verifier_processes"]
            and all(row.get("tree_cleanup_complete") is True for row in processes), "PROCESSES_FIRST")
    finally:
        result = stores.cleanup(processes_closed=all(row.get("tree_cleanup_complete") is True for row in processes))
        result.update(approval=proof["qa"], binding={k: proof[k] for k in ("scope", "receipt", "admission")},
            account_sid=context["account_sid"], qa_run_id=context["run_id"], verifier_processes=len(processes))
        require(result["confirmed"], "CLEANUP")
        stores.cleanup_result = result
