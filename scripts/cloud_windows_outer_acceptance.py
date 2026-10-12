"""Disabled signed FullSetup continuation; public trust and held process cleanup.

No workflow, signer, credential reader, elevation fallback or UI consent sender.
The caller supplies the live current-source intake and pack, never JSON-restored
acceptance. Native execution requires a separately installed owner approval.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import sys
import time
from collections import Counter
from pathlib import Path

from scripts import cloud_dev
from scripts import cloud_release_assets as acquisition
from scripts import cloud_windows_acceptance as qa
from scripts import release_signing_preflight as gate

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_ROOT_SHA256 = gate.SIGNER["root_sha256"]
STORES = ("Root", "TrustedPublisher")
RUNTIME_IMAGES = ("inno_runtime", "powershell", "certutil", "cmd", "taskkill", "icacls")
OLD_UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{8F3C2A14-9B7E-4D2A-AE6F-1A2B3C4D5E6F}_is1"
CODE = ("scripts/cloud_windows_outer_acceptance.py", "scripts/cloud_windows_acceptance.py",
        "scripts/cloud_windows_historical_diagnostic.py", "scripts/cloud_windows_signature.py",
        "installer/CostFlow-Full-Setup.iss", "velopack_poc/InstallCert.ps1")
LIMITS = {"max_jobs": 1, "max_attempts": 1, "job_seconds": 1200, "work_seconds": 1170,
          "process_cleanup_until_seconds": 1190, "cleanup_until_seconds": 1195,
          "report_bytes": 65536, "retention_days": 1}
CONFIRMATION = "RUN ONE OWNER-APPROVED SIGNED OUTER INSTALLER REHEARSAL"


class OuterRejected(RuntimeError):
    def __init__(self, code):
        super().__init__("Outer acceptance blocked: " + code)
        self.code = code


def require(condition, code):
    if not condition:
        raise OuterRejected(code)


def identity(path):
    gate._ordinary(path)
    return {"bytes": path.stat().st_size, "sha256": gate._sha256(path)}


def literal(path):
    path = Path(path)
    require(path.is_absolute() and ".." not in path.parts
            and not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)), "LITERAL_PATH")
    return path


def approval(path, sha256, context, source, current_input):
    value = gate._json(Path(path), sha256)
    require(set(value) == {"schema", "enabled", "installer_execution_allowed", "machine_public_trust_mutation_allowed",
        "owner_elevation_approved", "owner_interaction_approved", "signing_allowed", "production_allowed",
        "source", "controller_source", "code", "public_root_sha256", "limits", "runtime_images", "installer_temp_root"}
        and value["schema"] == "costflow.outer_installation_approval.v1", "APPROVAL_SCHEMA")
    require(all(value[key] is True for key in ("enabled", "installer_execution_allowed",
        "machine_public_trust_mutation_allowed", "owner_elevation_approved", "owner_interaction_approved")), "DISABLED")
    require(value["signing_allowed"] is False and value["production_allowed"] is False, "AUTHORITY_SCOPE")
    require(value["limits"] == LIMITS and value["public_root_sha256"] == PUBLIC_ROOT_SHA256, "LIMITS")
    require(current_input is not None and current_input["input"]["controller_source"] == source
            and current_input["input"]["binding"] == context["binding"]
            and value["source"] == context["binding"]["source"] and value["controller_source"] == source
            and context["bindings"] == qa.payload_input_bindings(context["binding"], current_input)
            and len(qa.payload_receipt_index(current_input)) == 13, "CURRENT_SOURCE")
    require(set(value["code"]) == set(CODE)
            and all(gate._hex(sha) and gate._sha256(ROOT / name) == sha for name, sha in value["code"].items()), "CODE_DRIFT")
    require(set(value["runtime_images"]) == set(RUNTIME_IMAGES), "RUNTIME_SCOPE")
    for row in value["runtime_images"].values():
        require(set(row) == {"bytes", "sha256"} and type(row["bytes"]) is int
                and 0 < row["bytes"] <= 32 * 1024 * 1024 and gate._hex(row["sha256"]), "RUNTIME_PINS")
    literal(value["installer_temp_root"])
    return value


def preinstall_host():
    """Read only: the existing installer must have no old uninstaller or app to stop."""
    import winreg

    import psutil

    rows = list(psutil.process_iter(["name"]))
    require(len(rows) <= 512 and not any((p.info["name"] or "").casefold()
        in {"costflow.exe", "costflow_executionstub.exe"} for p in rows), "PREINSTALL_COSTFLOW_PROCESS")
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                handle = winreg.OpenKey(hive, OLD_UNINSTALL_KEY, 0, winreg.KEY_READ | view)
            except FileNotFoundError:
                continue
            with handle:
                raise OuterRejected("PREEXISTING_UNINSTALLER")


class MachinePublicStores:
    """Only this run's new exact public CA contexts; never add or replace one.

    The signed installer performs its own existing public import. Preexisting
    identical roots block that installer before execution, so certutil's force
    mode cannot replace user contexts. Held new contexts are refreshed after
    each owned install and only those native objects can be deleted.
    """
    class Context(ctypes.Structure):
        _fields_ = [("encoding", ctypes.c_uint32), ("encoded", ctypes.c_void_p),
                    ("length", ctypes.c_uint32), ("info", ctypes.c_void_p), ("store", ctypes.c_void_p)]

    def __init__(self, policy, packed, root, deadline):
        self.policy, self.packed, self.root = policy, packed, root
        self.deadline, self.closed, self.started = deadline, False, False
        self._cleanup_result = None
        self.handles, self.baseline, self.owned = {}, {}, {}
        self.installs = 0
        self.temp = literal(policy["installer_temp_root"])
        require(self.temp.is_dir(), "INSTALLER_TEMP")
        entries = list(self.temp.iterdir())
        require(len(entries) <= 1024, "TEMP_INVENTORY_CAP")
        self.preexisting_temp = {p.name for p in entries}
        self.outer = (packed["completed_package"]["full_setup_path"] if "completed_package" in packed
                      else root / "pack/full-setup/signed" / f"CostFlow-Full-Setup-{packed['version']}.exe")
        self.system = literal(Path(os.environ["SystemRoot"])) / "System32"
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
        }
        for name, (args, result) in signatures.items():
            function = getattr(self.api, name)
            function.argtypes, function.restype = args, result
        try:
            for name in STORES:
                self.budget()
                handle = self.api.CertOpenStore(10, 0, None, 0x00020000 | 0x00004000, name)
                require(bool(handle), "STORE_OPEN")
                self.handles[name] = handle
                rows, retained = self.scan(name)
                require(not retained and rows[PUBLIC_ROOT_SHA256] == 0, "PREEXISTING_PUBLIC_CA")
                self.baseline[name] = rows
        except BaseException as error:
            try:
                self.close()
            except Exception:
                error.cleanup_failure_code = "STORE_CLOSE"
            raise

    def budget(self):
        require(not self.closed and time.monotonic() < self.deadline, "TRUST_DEADLINE")

    def scan(self, name, *, retain=False):
        self.budget()
        # AUTO_RESYNC=4 checks persisted changes at the first NULL enumeration.
        # Unchanged caches retain their held contexts; no COMMIT/force write.
        require(bool(self.api.CertControlStore(self.handles[name], 0, 4, None)), "STORE_RESYNC")
        return self.enumerate(self.handles[name], retain=retain)

    def enumerate(self, handle, *, retain=False):
        context, held, rows = None, [], Counter()
        try:
            for _ in range(4097):
                self.budget()
                ctypes.set_last_error(0)
                context = self.api.CertEnumCertificatesInStore(handle, context)
                if not context:
                    require(ctypes.get_last_error() & 0xffffffff == 0x80092004, "STORE_ENUMERATION")
                    return rows, held
                item = ctypes.cast(context, ctypes.POINTER(self.Context)).contents
                require(item.encoded and 0 < item.length <= 16384, "CERTIFICATE_SIZE")
                sha = hashlib.sha256(ctypes.string_at(item.encoded, item.length)).hexdigest()
                rows[sha] += 1
                require(sum(rows.values()) <= 4096, "STORE_ENUMERATION_CAP")
                if sha == PUBLIC_ROOT_SHA256 and retain:
                    for prop in (1, 2, 5, 78):  # No key handle/provider on this public context.
                        size = ctypes.c_uint32()
                        ctypes.set_last_error(0)
                        found = self.api.CertGetCertificateContextProperty(context, prop, None, ctypes.byref(size))
                        require(not found and ctypes.get_last_error() & 0xffffffff == 0x80092004, "PUBLIC_CONTEXT_HAS_KEY")
                    duplicate = self.api.CertDuplicateCertificateContext(context)
                    require(bool(duplicate), "CONTEXT_HOLD")
                    held.append(duplicate)
            raise OuterRejected("STORE_ENUMERATION_CAP")
        except BaseException:
            for captured in held:
                self.api.CertFreeCertificateContext(captured)
            raise
        finally:
            if context:
                require(bool(self.api.CertFreeCertificateContext(context)), "ENUMERATION_CLOSE")

    def persisted(self, name):
        """Independent new readonly LocalMachine view, never a deletion context."""
        self.budget()
        handle = self.api.CertOpenStore(10, 0, None, 0x00020000 | 0x00004000 | 0x00008000, name)
        require(bool(handle), "PERSISTED_STORE_OPEN")
        try:
            # Explicit RESYNC=1 on the independent readonly view; no held
            # deletion identity is refreshed from this new handle.
            require(bool(self.api.CertControlStore(handle, 0, 1, None)), "STORE_RESYNC")
            return self.enumerate(handle)[0]
        finally:
            require(bool(self.api.CertCloseStore(handle, 0)), "PERSISTED_STORE_CLOSE")

    def before_install(self):
        preinstall_host()
        for name in STORES:
            rows, _ = self.scan(name)
            expected = self.baseline[name] + (Counter({PUBLIC_ROOT_SHA256: 1}) if name in self.owned else Counter())
            require(rows == expected, "PREINSTALL_STORE_DRIFT")

    def install_started(self):
        self.started = True

    def capture(self, *, complete):
        for name in STORES:
            if not complete and name in self.owned:
                continue  # Never replace a held owned context with a later foreign one during cleanup.
            rows, held = self.scan(name, retain=self.started)
            try:
                require(len(held) <= 1, "AMBIGUOUS_PUBLIC_CONTEXT")
                if complete:
                    require(rows == self.baseline[name] + Counter({PUBLIC_ROOT_SHA256: 1}) and len(held) == 1,
                            "POSTINSTALL_STORE_DRIFT")
                if held:
                    old = self.owned.get(name)
                    if old:
                        require(bool(self.api.CertFreeCertificateContext(old)), "OLD_CONTEXT_CLOSE")
                    self.owned[name] = held.pop()
            finally:
                for captured in held:
                    require(bool(self.api.CertFreeCertificateContext(captured)), "CONTEXT_CLOSE")

    def after_install(self):
        self.capture(complete=True)
        self.installs += 1

    def temporary(self, path):
        path = literal(path)
        require(path.parent.parent == self.temp and path.parent.name not in self.preexisting_temp
                and path.parent.name.startswith("is-") and path.parent.is_dir(), "OWNED_INSTALLER_TEMP")
        return path

    def child_proof(self, path, argv, parent, install):
        """Finite source-defined installer descendants; no arbitrary shell or hash list."""
        path, parent = literal(path), literal(parent)
        require(type(argv) is list and argv and argv[0] in {str(path), path.name}, "CHILD_ARGUMENTS")
        runtime = self.policy["runtime_images"]
        if path == self.system / "WindowsPowerShell/v1.0/powershell.exe":
            require(parent.suffix.casefold() == ".tmp" and len(argv) == 8
                    and argv[1:5] == ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"], "CERTIFICATE_SCRIPT_SCOPE")
            script, ca = self.temporary(Path(argv[5])), self.temporary(Path(argv[6]))
            require(script.name == "InstallCert.ps1" and ca.name == "costflow_ca.cer" and script.parent == ca.parent
                    and identity(script)["sha256"] == self.policy["code"]["velopack_poc/InstallCert.ps1"]
                    and identity(ca)["sha256"] == PUBLIC_ROOT_SHA256
                    and argv[7] == str(Path(os.environ["APPDATA"]) / "CostFlow/install-cert.log"), "CERTIFICATE_SCRIPT_INPUT")
            expected = runtime["powershell"]
        elif path == self.system / "certutil.exe":
            require(parent == self.system / "WindowsPowerShell/v1.0/powershell.exe"
                    and len(argv) == 5 and argv[1:3] == ["-addstore", "-f"] and argv[3] in STORES
                    and identity(self.temporary(Path(argv[4])))["sha256"] == PUBLIC_ROOT_SHA256, "CERTUTIL_SCOPE")
            expected = runtime["certutil"]
        elif path.name == "CostFlow-Setup.exe":
            self.temporary(path)
            require(parent.suffix.casefold() == ".tmp" and argv == [str(path), "--silent", "--installto", str(install)],
                    "INNER_INSTALLER_SCOPE")
            expected = self.packed["wrapper_import"]["setup"]
        elif path == literal(install) / "CostFlow.exe":
            require(install in {self.root / "first", self.root / "ordinary"}
                    and argv == [str(path)], "ROOT_STUB_SCOPE")
            if parent != self.outer:
                self.temporary(parent)
                require(parent.suffix.casefold() == ".tmp"
                        and identity(parent) == runtime["inno_runtime"], "ROOT_STUB_PARENT")
            require(self.packed["wrapper_import"]["signature_import_verified"] is True, "ROOT_STUB_SIGNED_SOURCE")
            if "completed_package" in self.packed:
                qa.verify_completed_package(self.packed)
                source = self.packed["completed_package"]["signed_stub_identity"]
            else:
                rows = [row for row in self.packed["readback"]["fixture_files"]
                        if row["path"] == "CostFlow_ExecutionStub.exe"]
                require(len(rows) == 1, "ROOT_STUB_SOURCE_DRIFT")
                source = {key: rows[0][key] for key in ("bytes", "sha256")}
            expected = identity(self.root / "candidate-template/CostFlow_ExecutionStub.exe")
            require(expected == source
                    and expected["sha256"] == self.packed["readback"]["generated_stub_sha256"], "ROOT_STUB_SOURCE_DRIFT")
        elif path == self.system / "cmd.exe":
            require(parent.suffix.casefold() == ".tmp", "INSTALLER_COMMAND_PARENT")
            self.temporary(parent)
            stop = ["taskkill", "/IM", "CostFlow.exe", "/F", "/T", ">nul", "2>nul"]
            acl = ["icacls", str(install), "/grant", "*S-1-5-32-545:(OI)(CI)M", "/T", "/C", "/Q"]
            fixed = ('taskkill /IM CostFlow.exe /F /T >nul 2>nul',
                     f'icacls "{install}" /grant "*S-1-5-32-545:(OI)(CI)M" /T /C /Q')
            require(argv[1:] in (["/c", *stop], ["/c", *acl], ["/c", fixed[0]], ["/c", fixed[1]]),
                    "INSTALLER_COMMAND_SCOPE")
            expected = runtime["cmd"]
        elif path in (self.system / "taskkill.exe", self.system / "icacls.exe"):
            require(parent == self.system / "cmd.exe", "INSTALLER_COMMAND_PARENT")
            tail = (["/IM", "CostFlow.exe", "/F", "/T"] if path.name == "taskkill.exe" else
                    [str(install), "/grant", "*S-1-5-32-545:(OI)(CI)M", "/T", "/C", "/Q"])
            require(argv[1:] == tail, "INSTALLER_COMMAND_SCOPE")
            expected = runtime[path.stem]
        elif path.suffix.casefold() == ".tmp":
            self.temporary(path)
            require(parent == self.outer, "INNO_RUNTIME_PARENT")
            expected = runtime["inno_runtime"]
        else:
            raise OuterRejected("UNKNOWN_INSTALLER_CHILD")
        require(identity(path) == expected, "CHILD_IMAGE_DRIFT")
        return expected

    def close(self):
        failed = False
        for captured in self.owned.values():
            failed |= not bool(self.api.CertFreeCertificateContext(captured))
        self.owned.clear()
        for handle in self.handles.values():
            failed |= not bool(self.api.CertCloseStore(handle, 0))
        self.handles.clear()
        self.closed = True
        require(not failed, "STORE_CLOSE")

    def cleanup(self, *, processes_closed):
        if self.closed:
            return dict(self._cleanup_result or {"confirmed": False, "failure_code": "ALREADY_CLOSED"})
        result = {"confirmed": False, "baseline_preserved": False, "introduced_absent": False,
                  "stores_closed": False, "deleted_contexts": 0}
        try:
            require(processes_closed, "PROCESS_CLEANUP_FIRST")
            if self.started:
                self.capture(complete=False)  # Also captures a partial failed install.
            for name in STORES:
                self.budget()
                captured = self.owned.get(name)
                if captured:
                    rows, held = self.scan(name, retain=True)
                    try:
                        require(rows[PUBLIC_ROOT_SHA256] == 1 and held == [captured], "OWNED_CONTEXT_REPLACED")
                    finally:
                        for reference in held:
                            require(bool(self.api.CertFreeCertificateContext(reference)), "CONTEXT_CLOSE")
                    self.owned.pop(name)
                    require(bool(self.api.CertDeleteCertificateFromStore(captured)), "CONTEXT_DELETE")
                    result["deleted_contexts"] += 1  # Native delete consumes this held context.
            after = {name: self.persisted(name) for name in STORES}
            result["introduced_absent"] = all(rows[PUBLIC_ROOT_SHA256] == 0 for rows in after.values())
            result["baseline_preserved"] = after == self.baseline
            require(result["introduced_absent"] and result["baseline_preserved"], "STORE_CLEANUP_READBACK")
        except BaseException as error:
            result["failure_code"] = getattr(error, "code", "TRUST_CLEANUP_REJECTED")
        finally:
            try:
                self.close()
                result["stores_closed"] = True
            except Exception:
                result["failure_code"] = "STORE_CLOSE"
        result["confirmed"] = not result.get("failure_code") and result["stores_closed"]
        self._cleanup_result = dict(result)
        return result


def write_receipt(path, value):
    raw = (json.dumps(value, sort_keys=True, allow_nan=False) + "\n").encode()
    require(len(raw) <= LIMITS["report_bytes"] and not path.is_symlink(), "REPORT_BOUNDARY")
    with path.open("r+b") as outgoing:
        outgoing.seek(0)
        outgoing.truncate()
        outgoing.write(raw)
        outgoing.flush()
        os.fsync(outgoing.fileno())


def run_outer_functional(context, packed, root, source, started, policy_path, policy_sha256,
                         current_input, confirmation):
    """Continue the existing owned native flow, then remove only new public trust.

    An owner-elevated disposable QA controller is required. ERROR_ELEVATION_REQUIRED
    or a UAC/unknown-dialog boundary is a handoff/failure, never a runas retry.
    Hosted administrator execution cannot qualify consumer UAC interaction.
    """
    policy = approval(policy_path, policy_sha256, context, source, current_input)
    require(confirmation == CONFIRMATION and sys.platform == "win32", "OWNER_NATIVE_HANDOFF")
    if "completed_package" in packed:
        acquisition.payload_qa_host(source, os.environ, True)
    else:
        acquisition.payload_qa_host(source, os.environ)
    require(ctypes.windll.shell32.IsUserAnAdmin() != 0, "OWNER_ELEVATION_REQUIRED")
    require(not any("PFX" in key.upper() or key.upper().startswith("SIGNING_") for key in os.environ), "PUBLIC_ONLY")
    require(type(started) in (int, float) and math.isfinite(started), "ORIGINAL_JOB_CLOCK")
    if "completed_package" in packed:
        from scripts import cloud_qa_verification_trust as qa_trust

        started = min(started, qa_trust.native_started(os.environ.get("BATCH_STARTED_UTC", "")))
    require(0 < qa.functional_time_remaining(started) <= 1200,
            "ORIGINAL_JOB_CLOCK")
    qa.clear_functional_download_credentials()
    cloud_dev.check_source(**source)
    root = literal(root)
    require(root.is_relative_to(literal(Path(os.environ["RUNNER_TEMP"])))
            and root != Path(os.environ["RUNNER_TEMP"]), "OWNED_ROOT")
    manifest = qa.payload_pack_manifest(context, packed, source)
    require(manifest["wrapper_signed"] and manifest["full_setup_signature_import_verified"], "SIGNED_CHAIN")
    report = root / "reports/outer-installation.json"
    require(report.parent.is_dir() and not report.exists(), "REPORT_REPLAY")
    stages = dict.fromkeys(("candidate_first_install", "baseline_for_setup", "ordinary_setup_upgrade", "baseline_for_shipping",
        "shipping_update_now", "login_update_preflight", "updater_progress", "automatic_restart", "second_cold_gui",
        "profile_preserved", "old_version_reinstall"), "not-executed")
    stages["cleanup"] = "passed"
    result = {"schema": "costflow.outer_installation_readback.v1", "passed": False, "source": source,
        "application_source": context["binding"]["source"], "policy_sha256": policy_sha256, "stages": stages,
        "uac": "owner-handoff-required-not-automated", "consumer_uac_qualified": False,
        "recovery_kind": "original-2.4.6-reinstall-fresh-owned-root", "in_place_downgrade_qualified": False,
        "trust_cleanup": {"confirmed": False}, "full_setup_installer_executed": False,
        "installer_completed_count": 0,
        "complete_installer_chain_qualified": False, "release_qualified": False,
        "product_acceptance_qualified": False, "production_changed": False, "retention_days": 1}
    report.open("xb").close()
    write_receipt(report, result)  # A durable negative receipt precedes machine-store calls.
    trust = None
    process_diagnostic = qa.diagnostic_state()
    try:
        trust = MachinePublicStores(policy, packed, root, started + 1195)
        qa.functional_native_flow(context, packed, root, source, started, stages, [],
            outer_trust=trust, recovery=True, diagnostic=process_diagnostic)
    except BaseException as error:
        result["failure_code"] = "OWNER_ELEVATION_REQUIRED" if getattr(error, "winerror", None) == 740 else getattr(error, "code", "OUTER_FLOW_REJECTED")
    finally:
        if trust is not None:
            closed = (not trust.started or process_diagnostic["owned_cleanup_completed"] is True
                      and process_diagnostic["cleanup_failures"] == 0)
            result["trust_cleanup"] = trust.cleanup(processes_closed=closed)
            result["full_setup_installer_executed"] = trust.started
            result["installer_completed_count"] = trust.installs
        result["owned_process_cleanup"] = process_diagnostic
        try:
            cloud_dev.check_source(**source)
        except Exception:
            stages["cleanup"] = "failed"
        result["passed"] = (not result.get("failure_code") and result["installer_completed_count"] == 2
            and all(value == "passed" for key, value in stages.items()
            if key != "updater_progress") and result["trust_cleanup"]["confirmed"])
        write_receipt(report, result)
    return result
