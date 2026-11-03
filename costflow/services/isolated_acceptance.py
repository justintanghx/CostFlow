"""Explicit desktop-only R2 acceptance binding after normal login/MFA.

No default endpoint, authentication or credential-storage changes. Opt-in must
name the reviewed R2 client files; only verified bytes are executed.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from costflow.paths import logs_dir

from .isolated_forward import ForwardIdentityError, verify_installed_forward

ENABLED = "COSTFLOW_FIXED8_CLIENT_ENABLED"
BASE = "http://127.0.0.1:18089"
EXPECTED_COMMIT = "2c36a6aecc4bbb948bd8c8e059098c89e9c9b05a"
PINS = {
    "fixed8_failure_diagnostics": "21c84c2c173a64a582160a432dbcf8b343cce91a028ad46fe4d2739300990dce",
    "fixed8_submit_common": "e334c632cf2272e5b3258f763f895ae5f67a4c8fc6deb62df93caab05cf520bd",
    "fixed8_binding": "c8c63a1404dcaa44e620feb4ecf2c714eb3e749ef82ed2e0935e2c4e33d3d293",
    "fixed8_endpoint": "3b9602427920278a1f927d6fe18e9a91e1608daa5c0caa69250bcd6ee7de7298",
}


class IsolatedDesktopError(RuntimeError):
    pass


class IsolatedAdminLoginRequired(IsolatedDesktopError):
    code = "isolated_admin_login_required"


def prepare_login_form(form):
    """This fixed administrative verification requires an existing admin login.

    Normal product Lark sign-in is untouched. No role or session is changed.
    """
    if os.environ.get(ENABLED, "0") != "1":
        return
    from .i18n import t

    message = t("login.isolated_admin_required.message")
    form.btn_lark.setEnabled(False)
    form.btn_lark.setToolTip(message)
    form.lbl_sub.setText(message)


def _record_stage(stage, *, error=None, status=None, matches=None, phase="postlogin"):
    """Persist only fixed stage names, safe classes/status and match booleans.

    Never serialize exceptions, HTTP content/headers, principals or credentials.
    Diagnostics are written before the caller closes its private transport.
    """
    allowed = {"forward_identity", "health", "auth_me", "principal_match",
               "target_http", "target_match", "client_files", "active_login"}
    if stage not in allowed:
        return
    record = {"time": datetime.now(UTC).isoformat(), "stage": stage, "pid": os.getpid(),
              "phase": phase if phase in {"prelogin", "postlogin"} else "unknown"}
    classes = {"ForwardIdentityError", "IsolatedDesktopError", "IsolatedAdminLoginRequired", "ConnectError",
               "ReadTimeout", "ConnectTimeout", "BusinessApiAuthError",
               "BusinessApiUnavailable", "BusinessApiError", "ValueError"}
    if error is not None:
        name = type(error).__name__
        record["error_class"] = name if name in classes else "OtherError"
        record["code"] = "isolated_verification_failed"
        code = getattr(error, "code", None)
        if type(code) is str and code in {
            "session_unknown", "session_not_ready", "invalid_token", "token_expired",
            "authentication_failed", "permission_denied", "client_version_unsupported",
            "isolated_admin_login_required",
        }:
            record["code"] = code
    if type(error) is ForwardIdentityError:
        detail = error.diagnostics()
        if detail.get("code") in ForwardIdentityError.CODES:
            record["code"] = detail["code"]
        if detail.get("error_class") in ForwardIdentityError.ERROR_CLASSES:
            record["cause_class"] = detail["error_class"]
        elapsed = detail.get("elapsed_ms")
        if type(elapsed) is int and 0 <= elapsed <= 60000:
            record["elapsed_ms"] = elapsed
        record["forward_matches"] = {
            key: value for key, value in detail.get("matches", {}).items()
            if key in ForwardIdentityError.FIELDS and type(value) is bool
        }
    if type(status) is int and 100 <= status <= 599:
        record["http_status"] = status
    fields = {"user_id", "org_id", "role", "database", "unix_socket", "source_commit", "role_consistent", "role_privileged", "same_client", "session_ready", "active", "session_present", "session_match"}
    if matches is not None:
        record["matches"] = {k: v for k, v in matches.items()
                             if k in fields and type(v) is bool}
    try:
        with (Path(logs_dir()) / "isolated_verification.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(record, sort_keys=True) + "\n")
    except OSError:
        pass  # Logging failure cannot authorize an unverified entry.


def verify_before_login():
    """Check the same native forward before the user starts authentication."""
    if os.environ.get(ENABLED, "0") != "1":
        return
    try:
        verify_installed_forward()
    except Exception as error:
        _record_stage("forward_identity", error=error, phase="prelogin")
        raise
    _record_stage("forward_identity", phase="prelogin")


def _binder():
    root = Path(os.environ.get("COSTFLOW_FIXED8_BINDING_ROOT", ""))
    if not root.is_absolute() or not root.is_dir() or root.resolve() != root:
        raise IsolatedDesktopError("reviewed_isolated_client_files_required")
    for name, expected in PINS.items():
        path = root / (name + ".py")
        if path.is_symlink() or not path.is_file():
            raise IsolatedDesktopError("isolated_client_file_changed")
        body = path.read_bytes()
        if hashlib.sha256(body).hexdigest() != expected:
            raise IsolatedDesktopError("isolated_client_file_changed")
        loaded = sys.modules.get(name)
        if loaded is not None:
            if Path(getattr(loaded, "__file__", "")).resolve() != path.resolve():
                raise IsolatedDesktopError("isolated_client_module_conflict")
            continue
        module = types.ModuleType(name)
        module.__file__ = str(path)
        exec(compile(body, str(path), "exec"), module.__dict__)
        sys.modules[name] = module
    return sys.modules["fixed8_endpoint"].bind_real_cloud_client


def detach(window):
    binding = window.__dict__.pop("_costflow_isolated_cloud_binding", None)
    if binding is not None:
        cloud, original = binding
        for name, (present, value) in original.items():
            if present:
                setattr(cloud, name, value)
            else:
                cloud.__dict__.pop(name, None)
    transport = window.__dict__.pop("_costflow_isolated_http", None)
    window.__dict__.pop("_costflow_isolated_client", None)
    window.__dict__.pop("_costflow_isolated_verified", None)
    original = window.__dict__.pop("_costflow_isolated_original_title", None)
    if transport is not None:
        transport.close()
    if original is not None and callable(getattr(window, "setWindowTitle", None)):
        try:
            window.setWindowTitle(original)
        except RuntimeError:
            pass  # Qt may already have destroyed the native window.


def attach_after_login(window, cloud, login_result):
    """Called by the real login gate only after password/TOTP/session gates."""
    detach(window)
    if os.environ.get(ENABLED, "0") != "1":
        return None
    login_matches = {
        "same_client": getattr(window, "_costflow_cloud", None) is cloud,
        "session_ready": bool(cloud.is_session_ready),
        "active": login_result.get("active") is True,
        "org_id": login_result.get("org_id") == "local",
        "user_id": login_result.get("user_id") == cloud.current_user_id(),
        "session_present": bool(login_result.get("session_id")),
        "session_match": login_result.get("session_id") == cloud.session_id(),
    }
    if not all(login_matches.values()):
        error = IsolatedDesktopError("isolated_active_login_required")
        _record_stage("active_login", error=error, matches=login_matches)
        raise error
    _record_stage("active_login", matches=login_matches)
    binder = None
    http = httpx.Client(trust_env=False, follow_redirects=False, timeout=10)

    stage = "client_files"
    last_status = None
    matches = None

    def transport(method, url, headers, body):
        nonlocal stage, last_status
        if not url.startswith(BASE + "/"):
            raise IsolatedDesktopError("isolated_request_target_changed")
        stage = "forward_identity"
        verify_installed_forward()
        stage = "auth_me" if url.endswith("/auth/me") else "target_http"
        last_status = None
        response = http.request(method, url, headers=headers, content=body)
        last_status = response.status_code
        _record_stage(stage, status=last_status)
        return response.status_code, response.text, dict(response.headers)

    def private_health():
        nonlocal stage, last_status
        # Only an unauthenticated health GET precedes the real identity proof.
        stage = "forward_identity"
        verify_installed_forward()
        _record_stage(stage)
        stage = "health"
        response = http.get(BASE + "/health")
        last_status = response.status_code
        _record_stage(stage, status=last_status)
        if response.status_code != 200:
            raise IsolatedDesktopError("isolated_api_not_available")

    try:
        binder = _binder()
        client = binder(
            cloud, verified_base_url=BASE, transport=transport, verify_private_entry=private_health
        )
        stage = "auth_me"
        last_status = None
        principal = client.auth_me()

        def role(value):
            return "super_admin" if value == "admin" else value

        stage = "principal_match"
        matches = {
            "user_id": principal.get("user_id") == login_result["user_id"],
            "org_id": principal.get("org_id") == "local",
            "role": role(principal.get("role")) == "super_admin"
                    and role(principal.get("role")) == role(login_result.get("role")),
            "role_consistent": role(principal.get("role")) == role(login_result.get("role")),
            "role_privileged": role(principal.get("role")) == "super_admin",
        }
        _record_stage(stage, matches=matches)
        if not all(matches.values()):
            if (matches["user_id"] and matches["org_id"] and matches["role_consistent"]
                    and not matches["role_privileged"]
                    and principal.get("role") in {"guest", "editor", "special_editor"}):
                raise IsolatedAdminLoginRequired("isolated_admin_login_required")
            raise IsolatedDesktopError("isolated_identity_scope_changed")
        matches = None
        stage = "target_http"
        last_status = None
        target = client._request("GET", "/api-sources/verification/target")
        expected = {
            "database": "costflow_api_shadow",
            "role": "costflow_api_shadow_task5",
            "unix_socket": True,
            "org_id": "local",
            "source_commit": EXPECTED_COMMIT,
        }
        stage = "target_match"
        matches = {key: target.get(key) == value for key, value in expected.items()}
        _record_stage(stage, matches=matches)
        if target != expected:
            raise IsolatedDesktopError("isolated_database_target_changed")
    except Exception as error:
        _record_stage(stage, error=error, status=last_status, matches=matches)
        http.close()
        if isinstance(error, IsolatedAdminLoginRequired):
            raise IsolatedAdminLoginRequired("isolated_admin_login_required") from None
        raise IsolatedDesktopError("isolated_login_or_target_verification_failed") from None
    # Memory-only verified binding is already used by both runtime/client builders.
    # Official GoTrue/admin login settings and persisted business URL stay intact.
    original = {
        name: (name in cloud.__dict__, cloud.__dict__.get(name))
        for name in ("_costflow_verified_business_api_url", "_costflow_isolated_entry_verifier")
    }
    binding = (cloud, original)
    window._costflow_isolated_cloud_binding = binding

    def verify_bound_entry():
        if window.__dict__.get("_costflow_isolated_cloud_binding") is not binding:
            raise IsolatedDesktopError("isolated_binding_closed")
        verify_installed_forward()

    cloud._costflow_isolated_entry_verifier = verify_bound_entry
    cloud._costflow_verified_business_api_url = BASE
    window._costflow_isolated_http = http
    window._costflow_isolated_client = client
    window._costflow_isolated_verified = target
    destroyed = getattr(window, "destroyed", None)
    if callable(getattr(destroyed, "connect", None)):
        destroyed.connect(lambda *_: detach(window))
    if callable(getattr(window, "setWindowTitle", None)):
        window._costflow_isolated_original_title = window.windowTitle()
        window.setWindowTitle(window.windowTitle() + " [隔离验收]")
    return client


def guarded_access_token(cloud, verifier=None):
    """Used by both real business factories before sending an isolated bearer."""
    if verifier is not None:
        verifier()
    return cloud._access_token()


def guarded_refresh_access_token(cloud, rejected, verifier=None):
    """Keep the same entry guard for a server-rejected-token retry."""
    if verifier is not None:
        verifier()
    return cloud.refresh_access_token(rejected)


# Fixed task opt-in; this never changes normal product sign-in or permissions.
RUN_VERIFICATION = "COSTFLOW_FIXED8_RUN_ACCEPTANCE"
STANDARD_NAMES_ONLY = "COSTFLOW_STANDARD_NAMES_ONLY"
BRIDGE_MANIFEST_SHA256 = "d6180a6989df84026faf1f371d39358418f244ea173d97551bf5bd9015ca0675"
BRIDGE_CLIENT_MODULES = ("fixed8_failure_diagnostics", "fixed8_real_client_adapter", "fixed8_submit_common", "fixed8_desktop_bridge")


def _verification_bridge():
    root = Path(os.environ.get("COSTFLOW_FIXED8_BRIDGE_ROOT", ""))
    if not root.is_absolute() or not root.is_dir() or root.resolve() != root:
        raise IsolatedDesktopError("isolated_reviewed_bridge_required")
    manifest = root / "bridge-manifest.json"
    if manifest.is_symlink() or not manifest.is_file() or hashlib.sha256(manifest.read_bytes()).hexdigest() != BRIDGE_MANIFEST_SHA256:
        raise IsolatedDesktopError("isolated_reviewed_bridge_changed")
    approved = json.loads(manifest.read_text(encoding="utf-8"))["files"]
    # The original, pinned R2 desktop binding must be loaded first.
    _binder()
    for name in BRIDGE_CLIENT_MODULES:
        path = root / (name + ".py")
        if path.is_symlink() or not path.is_file():
            raise IsolatedDesktopError("isolated_reviewed_bridge_changed")
        body = path.read_bytes()
        if hashlib.sha256(body).hexdigest() != approved.get(name + ".py"):
            raise IsolatedDesktopError("isolated_reviewed_bridge_changed")
        loaded = sys.modules.get(name)
        if loaded is not None:
            if Path(getattr(loaded, "__file__", "")).resolve() != path.resolve():
                raise IsolatedDesktopError("isolated_bridge_module_conflict")
            continue
        module = types.ModuleType(name)
        module.__file__ = str(path)
        sys.modules[name] = module
        try:
            exec(compile(body, str(path), "exec"), module.__dict__)
        except BaseException:
            if sys.modules.get(name) is module:
                sys.modules.pop(name)
            raise
    return sys.modules["fixed8_desktop_bridge"]


def prepare_source_verification_entry():
    """Before login: validate reviewed files and read-only host installation."""
    if os.environ.get(RUN_VERIFICATION, "0") != "1":
        return None
    module = _verification_bridge()
    result = module.FixedHostControl().call("inspect")
    root = Path(os.environ["COSTFLOW_FIXED8_BRIDGE_ROOT"])
    manifest = json.loads((root / "bridge-manifest.json").read_text(encoding="utf-8"))
    expected = dict(manifest["files"])
    expected["fixed8_host_submit.py"] = manifest["host_files"]["fixed8_host_submit.py"]
    if (result.get("status") != "inspection_verified" or result.get("modules") != expected
            or result.get("owner_sha256") != manifest["owner_sha256"]):
        raise IsolatedDesktopError("isolated_host_installation_unverified")
    # Actual worker creation validates the current plan before any reservation or write.
    return result


def _record_verification_result(record):
    statuses = {"scheduled", "running", "not_started", "verified_committed", "unverified",
                "source_published", "financial_pending"}
    codes = {"isolated_verification_scheduled", "isolated_verification_started",
             "isolated_verification_cancelled", "isolated_verification_completed",
             "isolated_verification_outcome_unverified", "isolated_verification_not_started",
             "isolated_project_source_published", "isolated_vendor_source_published",
             "isolated_vendor_financial_pending"}
    if record.get("status") not in statuses or record.get("code") not in codes:
        return
    safe = {"time": datetime.now(UTC).isoformat(), "pid": os.getpid(),
            "status": record["status"], "code": record["code"]}
    if type(record.get("source_count")) is int and 0 <= record["source_count"] <= 8:
        safe["source_count"] = record["source_count"]
    for key in ("source_published", "cleanup_confirmed", "source_reused", "financial_is_current"):
        if type(record.get(key)) is bool:
            safe[key] = record[key]
    classes = {"BindingBlocked", "HostActionBlocked", "CancelledError", "ValueError",
               "BusinessApiAuthError", "BusinessApiUnavailable", "BusinessApiError",
               "ForwardIdentityError", "ReadTimeout", "ConnectTimeout", "ConnectError",
               "PoolTimeout", "RemoteProtocolError", "TimeoutError",
               "ReadModelUnavailable", "InsufficientPrivilege", "LockNotAvailable",
               "QueryCanceled", "OperationalError", "OtherError"}
    if record.get("error_class") in classes:
        safe["error_class"] = record["error_class"]
    if (record.get("cleanup_code") == "isolated_project_clock_cleanup_unverified"
            and record.get("cleanup_error_class") in
            classes):
        safe["cleanup_code"] = record["cleanup_code"]
        safe["cleanup_error_class"] = record["cleanup_error_class"]
    if record.get("host_action") in {"preflight", "check", "reserve", "freeze", "submit",
                                     "terminal", "uncertain", "finish", "inspect"}:
        safe["host_action"] = record["host_action"]
    if record.get("host_error_class") in {"TimeoutExpired", "OSError", "ValueError",
                                          "JSONDecodeError", "CalledProcessError"}:
        safe["host_error_class"] = record["host_error_class"]
    if record.get("safe_code") in {"api_vendor_retained_payment_unready",
            "api_vendor_retained_payment_outcome_unknown", "api_vendor_retained_payment_output_missing",
            "api_atomic_prior_inputs_pending"}:
        safe["safe_code"] = record["safe_code"]
    if record.get("sqlstate") in {"42501", "23505", "40001", "40P01", "57014", "55P03",
            "42P01", "42703", "23502", "23503", "23514", "25006", "57P01", "08006", "08001", "53300"}:
        safe["sqlstate"] = record["sqlstate"]
    try:
        with (Path(logs_dir()) / "isolated_source_verification.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(safe, sort_keys=True) + "\n")
    except OSError:
        pass  # The independently verified host ledger is authoritative.


def queue_source_verification(window):
    """Schedule exactly one owned worker only after genuine gate success."""
    if os.environ.get(RUN_VERIFICATION, "0") != "1":
        return False
    if window.__dict__.get("_costflow_isolated_verification_scheduled"):
        return False
    standard_names_only = os.environ.get(STANDARD_NAMES_ONLY, "0") == "1"
    from PyQt6 import sip
    from PyQt6.QtCore import QTimer

    from costflow.services.i18n import t
    from costflow.workers.isolated_source_verification import (
        CLEANUP_AT,
        TARGET,
        TEST_PLAN_SHA256,
        start_verification,
        verification_plan_for_bridge,
    )

    try:
        if getattr(window, "_costflow_isolated_verified", None) != TARGET:
            raise IsolatedDesktopError("isolated_verified_target_required")
        module = _verification_bridge()
    except Exception:
        _record_verification_result({"status": "not_started", "code": "isolated_verification_not_started"})
        if callable(getattr(window, "statusBar", None)):
            window.statusBar().showMessage(t("isolated.verification.not_started"))
        return False

    def begin():
        if sip.isdeleted(window):
            _record_verification_result({"status": "not_started", "code": "isolated_verification_cancelled"})
            return
        try:
            if standard_names_only:
                start_verification(window, module, _record_verification_result,
                                   standard_names_only=True)
                return
            now = datetime.now(UTC)
            try:
                verification_plan_for_bridge(module, now)
            except ValueError:
                if getattr(module, "PLAN_SHA256", None) == TEST_PLAN_SHA256:
                    raise  # Immutable test slots never wait for another daily date.
                # Keep a genuine login intact. Admit the task on the next real
                # UTC date only when all eight daily clocks fit before cleanup.
                next_start = (now + timedelta(days=1)).replace(hour=0, minute=0, second=1, microsecond=0)
                if now.hour != 23 or next_start + timedelta(hours=1) >= CLEANUP_AT:
                    raise
                delay_ms = max(1, int((next_start - now).total_seconds() * 1000))
                _record_verification_result({"status": "scheduled", "code": "isolated_verification_scheduled"})
                QTimer.singleShot(delay_ms, begin)
                return
            start_verification(window, module, _record_verification_result)
        except Exception:
            _record_verification_result({"status": "not_started", "code": "isolated_verification_not_started"})
            window.statusBar().showMessage(t("isolated.verification.not_started"))

    window._costflow_isolated_verification_scheduled = True
    _record_verification_result({"status": "scheduled", "code": "isolated_verification_scheduled"})
    QTimer.singleShot(0, begin)
    return True
