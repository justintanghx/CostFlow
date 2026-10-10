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


def approval_path():
    root = Path(os.environ.get("RUNNER_TEMP", ""))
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


def approve(value, identities, deadline):
    from scripts import cloud_derived_package_owner as owner

    wrapper.budget(deadline)
    sha = os.environ.get("COSTFLOW_QA_TRUST_APPROVAL_SHA256")
    path = approval_path() if sha else ROOT / TEMPLATE
    selected = gate._json(path, sha or gate._sha256(path))
    require(all(selected.get(key) is True for key in
        ("enabled", "temporary_current_user_root_approved", "windows_rehearsal_qualified")), "DISABLED")
    require(set(selected) == {"schema", "enabled", "temporary_current_user_root_approved", "windows_rehearsal_qualified",
        "signing_allowed", "installer_execution_allowed", "machine_trust_allowed", "trusted_publisher_allowed",
        "source", "implementation", "profile_sha256", "root", "qa_context", "public_root", "limits", "pending"}
        and selected["schema"] == "costflow.qa_verification_trust_approval.v1"
        and selected["limits"] == LIMITS and selected["pending"] == []
        and all(selected[key] is False for key in
            ("signing_allowed", "installer_execution_allowed", "machine_trust_allowed", "trusted_publisher_allowed")), "AUTHORITY")
    require(gate._same(selected["source"], value["source"]) and gate._same(selected["implementation"], value["implementation"])
        and selected["profile_sha256"] == owner.profile_descriptor(value)["sha256"]
        and gate._same(selected["root"], identities), "PROVENANCE")
    context = {"repository": os.environ.get("GITHUB_REPOSITORY"), "event": os.environ.get("GITHUB_EVENT_NAME"),
        "workflow_sha": os.environ.get("GITHUB_WORKFLOW_SHA"), "ref": os.environ.get("GITHUB_REF"),
        "run_id": os.environ.get("GITHUB_RUN_ID"), "actor": os.environ.get("GITHUB_ACTOR"),
        "triggering_actor": os.environ.get("GITHUB_TRIGGERING_ACTOR"), "attempt": 1,
        "account_sid": selected["qa_context"].get("account_sid")}
    require(os.environ.get("GITHUB_RUN_ATTEMPT") == "1" and gate._same(selected["qa_context"], context)
        and context["repository"] == owner.SIGNING_REPOSITORY and context["event"] == "workflow_dispatch"
        and context["actor"] == context["triggering_actor"] == "justintanghx"
        and gate._hex(context["workflow_sha"], 40) and isinstance(context["ref"], str)
        and re.fullmatch(r"refs/tags/[A-Za-z0-9_.-]{1,100}", context["ref"])
        and isinstance(context["run_id"], str) and re.fullmatch(r"[1-9][0-9]{0,19}", context["run_id"]), "QA_CONTEXT")
    require(context["account_sid"] == account_sid(), "ACCOUNT")
    ca = wrapper.bound(selected["public_root"])
    require(0 < ca.stat().st_size <= LIMITS["max_ca_bytes"]
        and selected["public_root"]["sha256"] == PUBLIC_ROOT_SHA256, "PUBLIC_CA")
    wrapper.budget(deadline)
    return selected, {"path": str(path), **wrapper.identity(path)}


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
    selected, descriptor = approve(value, identities, work_deadline)
    stores = CurrentUserPublicRoot(selected, deadline)
    try:
        yield stores
        wrapper.budget(work_deadline)
        require(0 < len(processes) <= LIMITS["max_verifier_processes"]
            and all(row.get("tree_cleanup_complete") is True for row in processes), "PROCESSES_FIRST")
    finally:
        result = stores.cleanup(processes_closed=all(row.get("tree_cleanup_complete") is True for row in processes))
        result.update(approval=descriptor, account_sid=selected["qa_context"]["account_sid"],
            qa_run_id=selected["qa_context"]["run_id"], verifier_processes=len(processes))
        require(result["confirmed"], "CLEANUP")
        stores.cleanup_result = result
