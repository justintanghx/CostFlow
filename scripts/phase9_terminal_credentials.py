#!/usr/bin/env python3
"""Secret-safe credential boundary for disposable Phase 9 terminals.

Only loopback disposable PostgreSQL targets are accepted.  Passwords may be
delivered in a controlled environment variable or through a Windows DPAPI file
whose path is itself supplied by environment.  No public object representation
contains the DSN or decoded password.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import traceback
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SAFE_ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,127}")
_DPAPI_HEX = re.compile(r"[0-9a-fA-F]+")
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x00000001
_DACL_SECURITY_INFORMATION = 0x00000004
_SE_DACL_PROTECTED = 0x1000
_SECRET_ARG = re.compile(
    r"(?:postgres(?:ql)?://[^\s]+:[^\s]+@|(?:password|secret|token|dsn)=)",
    re.IGNORECASE,
)
_SAFE_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,127}")
_SECRET_ENV_MARKERS = (
    "TOKEN",
    "PASSWORD",
    "SECRET",
    "API_KEY",
    "DSN",
    "AUTH",
    "COOKIE",
    "PRIVATE_KEY",
)
_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(?:Bearer|Basic)\s+\S+"),
    re.compile(r"(?i)(postgres(?:ql)?://[^:/\s]+:)[^@/\s]+@"),
    re.compile(
        r"(?i)\b(?:password|passwd|secret|token|api[_-]?key|authorization|cookie|dsn)"
        r"\s*[:=]\s*[^\s,;]+"
    ),
    re.compile(r"(?i)([?&](?:access_token|token|api_key|key)=)[^&#\s]+"),
    re.compile(
        r"-----BEGIN [^-]*(?:PRIVATE KEY|SECRET)[^-]*-----.*?"
        r"-----END [^-]*(?:PRIVATE KEY|SECRET)[^-]*-----",
        re.DOTALL,
    ),
)


class TerminalCredentialError(RuntimeError):
    """A stable credential-boundary failure safe for logs and evidence."""

    def __init__(self, code: str) -> None:
        self.code = str(code or "terminal_credential_error")
        super().__init__(self.code)


@dataclass(frozen=True)
class SafeDatabaseTarget:
    """Non-secret PostgreSQL identity allowed in terminal evidence."""

    host: str
    port: int
    database: str

    def as_dict(self) -> dict[str, str | int]:
        return {"host": self.host, "port": self.port, "database": self.database}


@dataclass(frozen=True, repr=False)
class TerminalDsn:
    """In-memory DSN with a deliberately secret-free representation."""

    _value: str
    target: SafeDatabaseTarget

    def value(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return (
            "TerminalDsn(host="
            f"{self.target.host!r}, port={self.target.port!r}, "
            f"database={self.target.database!r})"
        )


class _Blob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _windows_unprotect(ciphertext: bytes) -> bytes:
    if os.name != "nt":
        raise TerminalCredentialError("credential_dpapi_platform_unsupported")
    source = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    blob_in = _Blob(len(ciphertext), ctypes.cast(source, ctypes.POINTER(ctypes.c_char)))
    blob_out = _Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    ):
        raise TerminalCredentialError("credential_dpapi_decode_failed")
    try:
        return ctypes.string_at(blob_out.pbData, int(blob_out.cbData))
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def _windows_acl_is_protected(path: Path) -> bool:
    if os.name != "nt":
        return False
    owner = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    descriptor = ctypes.c_void_p()
    status = ctypes.windll.advapi32.GetNamedSecurityInfoW(
        str(path),
        _SE_FILE_OBJECT,
        _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
        ctypes.byref(owner),
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    if status != 0 or not descriptor.value:
        return False
    try:
        control = wintypes.WORD()
        revision = wintypes.DWORD()
        if not ctypes.windll.advapi32.GetSecurityDescriptorControl(
            descriptor,
            ctypes.byref(control),
            ctypes.byref(revision),
        ):
            return False
        return bool(control.value & _SE_DACL_PROTECTED)
    finally:
        ctypes.windll.kernel32.LocalFree(descriptor)


def load_dpapi_password(
    path: Path,
    *,
    unprotect: Callable[[bytes], bytes] = _windows_unprotect,
    acl_checker: Callable[[Path], bool] = _windows_acl_is_protected,
) -> str:
    """Decode one PowerShell ``ConvertFrom-SecureString`` DPAPI hex file."""
    try:
        if not acl_checker(path):
            raise TerminalCredentialError("credential_dpapi_acl_unprotected")
        text = path.read_text(encoding="ascii").strip()
        if not text or len(text) > 32768 or len(text) % 2 or not _DPAPI_HEX.fullmatch(text):
            raise TerminalCredentialError("credential_dpapi_file_invalid")
        decoded = unprotect(bytes.fromhex(text))
        password = decoded.decode("utf-16-le").rstrip("\x00")
        if not password:
            raise TerminalCredentialError("credential_dpapi_value_empty")
        return password
    except TerminalCredentialError:
        raise
    except (OSError, UnicodeError, ValueError):
        raise TerminalCredentialError("credential_dpapi_decode_failed") from None
    except Exception:
        # The decoder may raise an exception containing decrypted material.
        raise TerminalCredentialError("credential_dpapi_decode_failed") from None


def _safe_env_value(environment: Mapping[str, str], name: str, *, missing_code: str) -> str:
    if not _SAFE_ENV_NAME.fullmatch(str(name or "")):
        raise TerminalCredentialError("credential_env_name_invalid")
    value = str(environment.get(name) or "").strip()
    if not value:
        raise TerminalCredentialError(missing_code)
    return value


def load_terminal_dsn(
    *,
    dsn_env: str,
    password_file_env: str = "",
    database_prefix: str,
    environment: Mapping[str, str] | None = None,
    unprotect: Callable[[bytes], bytes] = _windows_unprotect,
    acl_checker: Callable[[Path], bool] = _windows_acl_is_protected,
) -> TerminalDsn:
    """Load and validate a secret DSN without accepting it on the command line."""
    env = os.environ if environment is None else environment
    raw = _safe_env_value(env, dsn_env, missing_code="staging_dsn_env_missing")
    password = ""
    if password_file_env:
        path_value = _safe_env_value(
            env,
            password_file_env,
            missing_code="credential_dpapi_file_env_missing",
        )
        password = load_dpapi_password(
            Path(path_value),
            unprotect=unprotect,
            acl_checker=acl_checker,
        )
    try:
        parsed = urllib.parse.urlsplit(raw)
        host = str(parsed.hostname or "").lower()
        database = urllib.parse.unquote(parsed.path).lstrip("/")
        port = parsed.port or 5432
    except (TypeError, ValueError):
        raise TerminalCredentialError("staging_dsn_invalid") from None
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or not parsed.username
        or host not in _LOOPBACK
        or not database.startswith(str(database_prefix or ""))
    ):
        raise TerminalCredentialError("staging_target_not_disposable_loopback")
    if password_file_env and parsed.password is not None:
        raise TerminalCredentialError("staging_dsn_embedded_password_forbidden")
    if password_file_env:
        username = urllib.parse.quote(urllib.parse.unquote(parsed.username), safe="")
        escaped = urllib.parse.quote(password, safe="")
        bracketed_host = f"[{host}]" if ":" in host else host
        netloc = f"{username}:{escaped}@{bracketed_host}:{port}"
        raw = urllib.parse.urlunsplit(
            (parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)
        )
    return TerminalDsn(
        raw.rstrip("/"),
        SafeDatabaseTarget(host=host, port=int(port), database=database),
    )


def safe_error_payload(
    error: BaseException,
    *,
    target: SafeDatabaseTarget | None = None,
) -> dict[str, object]:
    """Return only a stable code and optional non-secret target identity."""
    code = error.code if isinstance(error, TerminalCredentialError) else "terminal_execution_failed"
    payload: dict[str, object] = {"ready": False, "error_code": str(code)}
    if target is not None:
        payload["target"] = target.as_dict()
    return payload


def sanitize_exception_message(
    error: BaseException | str,
    *,
    environment: Mapping[str, str] | None = None,
) -> tuple[str, bool]:
    """Return a bounded message only after removing every known secret form."""

    raw = str(error or "").strip()
    sanitized = raw
    env = os.environ if environment is None else environment
    known_secrets: list[str] = []
    for name, value in env.items():
        upper = str(name or "").upper()
        secret = str(value or "")
        if any(marker in upper for marker in _SECRET_ENV_MARKERS) and len(secret) >= 4:
            known_secrets.append(secret)
            sanitized = sanitized.replace(secret, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        sanitized = pattern.sub(
            lambda match: (
                f"{match.group(1)}[REDACTED]"
                if match.lastindex
                else "[REDACTED]"
            ),
            sanitized,
        )
    unsafe = any(secret in sanitized for secret in known_secrets) or any(
        pattern.search(sanitized) for pattern in _SECRET_PATTERNS
    )
    if unsafe:
        return "[REDACTED]", True
    bounded = sanitized[:500]
    return bounded, bounded != raw


def safe_exception_evidence(
    item_id: str,
    error: BaseException,
    *,
    stable_error_code: str | None = None,
    environment: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Serialize an exception without persisting its unredacted message."""

    raw_code = (
        stable_error_code
        or getattr(error, "code", "")
        or str(error).split(":", 1)[0]
        or "terminal_execution_failed"
    )
    candidate = str(raw_code).strip()
    code = candidate if _SAFE_ERROR_CODE.fullmatch(candidate) else "terminal_execution_failed"
    message_source = getattr(error, "original_error_message", "") or error
    message, redacted = sanitize_exception_message(message_source, environment=environment)
    evidence: dict[str, object] = {
        "id": str(item_id),
        "stable_error_code": code,
        "error_type": str(
            getattr(error, "original_error_type", "") or type(error).__name__
        ),
        "sanitized_error_message": message,
        "message_redacted": redacted,
    }
    diagnostic = getattr(error, "diagnostic", None)
    if isinstance(diagnostic, Mapping) and diagnostic:
        evidence["diagnostic"] = safe_evidence_value(
            diagnostic,
            environment=environment,
        )
    first_location = str(
        getattr(error, "first_failure_code_location", "") or ""
    ).strip()
    if first_location:
        evidence["first_failure_code_location"] = first_location
    return evidence


def safe_stream_evidence(
    value: str | bytes | None,
    *,
    environment: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Hash a child stream and retain only its bounded sanitized text."""

    raw = (
        b""
        if value is None
        else value
        if isinstance(value, bytes)
        else str(value).encode("utf-8", errors="replace")
    )
    text = raw.decode("utf-8", errors="replace")
    sanitized, redacted = sanitize_exception_message(text, environment=environment)
    return {
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "sanitized_text": sanitized,
        "text_redacted": redacted,
    }


def safe_evidence_value(
    value: Any,
    *,
    environment: Mapping[str, str] | None = None,
    key: str = "",
) -> Any:
    """Recursively redact secret-bearing values in child/HTTP evidence."""

    upper_key = str(key or "").upper()
    if any(marker in upper_key for marker in _SECRET_ENV_MARKERS):
        return "[REDACTED]"
    if isinstance(value, Mapping):
        return {
            str(item_key): safe_evidence_value(
                item_value,
                environment=environment,
                key=str(item_key),
            )
            for item_key, item_value in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [
            safe_evidence_value(item, environment=environment)
            for item in value
        ]
    if isinstance(value, str):
        sanitized, _redacted = sanitize_exception_message(
            value,
            environment=environment,
        )
        return sanitized
    if value is None or isinstance(value, (bool, int, float)):
        return value
    sanitized, _redacted = sanitize_exception_message(
        str(value),
        environment=environment,
    )
    return sanitized


def safe_subprocess_evidence(
    item_id: str,
    *,
    stage: str,
    returncode: int | None,
    stdout: str | bytes | None,
    stderr: str | bytes | None,
    error: BaseException | None = None,
    environment: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Build one secret-safe child-process outcome for durable propagation."""

    payload: dict[str, object] = {
        "id": str(item_id),
        "stage": str(stage),
        "returncode": None if returncode is None else int(returncode),
        "stdout": safe_stream_evidence(stdout, environment=environment),
        "stderr": safe_stream_evidence(stderr, environment=environment),
    }
    if error is not None:
        payload["exception"] = safe_exception_evidence(
            item_id,
            error,
            environment=environment,
        )
    return payload


def complete_red_evidence(
    item_id: str,
    error: BaseException,
    *,
    field: str,
    expected: Any,
    actual: Any | None = None,
    provenance: Any,
    blocked_by: Sequence[str] = (),
    child_outcome: Mapping[str, Any] | None = None,
    first_failure_code_location: str = "",
    classification: str = "EVIDENCE_METHOD_RED",
    stable_error_code: str | None = None,
    environment: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Build one mechanically complete, secret-safe RED evidence record."""

    evidence = safe_exception_evidence(
        item_id,
        error,
        stable_error_code=stable_error_code,
        environment=environment,
    )
    if not str(evidence.get("sanitized_error_message") or ""):
        evidence["sanitized_error_message"] = "[empty exception message]"
    diagnostic = evidence.get("diagnostic")
    if not isinstance(diagnostic, Mapping):
        diagnostic = {
            "item": str(item_id),
            "field": str(field),
            "expected": expected,
            "actual": actual,
            "provenance": provenance,
            "blocked_by": [str(item) for item in blocked_by],
        }
    evidence["diagnostic"] = safe_evidence_value(
        diagnostic,
        environment=environment,
    )
    location = str(
        evidence.get("first_failure_code_location")
        or ""
    ).strip()
    if not location and error.__traceback__ is not None:
        frame = traceback.extract_tb(error.__traceback__)[-1]
        location = f"{frame.filename}:{frame.lineno}:{frame.name}"
    if not location:
        location = str(first_failure_code_location or "").strip()
    evidence["first_failure_code_location"] = location
    resolved_child = child_outcome
    if resolved_child is None:
        candidate = getattr(error, "child_outcome", None)
        if isinstance(candidate, Mapping):
            resolved_child = candidate
    evidence["child_outcome"] = safe_evidence_value(
        resolved_child
        if resolved_child is not None
        else {
            "applicable": False,
            "returncode": None,
            "stdout": safe_stream_evidence(None, environment=environment),
            "stderr": safe_stream_evidence(None, environment=environment),
        },
        environment=environment,
    )
    evidence["classification"] = str(classification)
    return enforce_red_evidence_completeness(evidence)


def enforce_red_evidence_completeness(
    evidence: Mapping[str, Any],
) -> dict[str, object]:
    """Mark incomplete RED evidence fail-closed as EVIDENCE_METHOD_RED."""

    normalized = dict(evidence)
    missing: list[str] = []
    diagnostic = normalized.get("diagnostic")
    if not isinstance(diagnostic, Mapping):
        missing.append("diagnostic")
    else:
        for key in ("item", "field", "expected", "actual", "provenance", "blocked_by"):
            if key not in diagnostic:
                missing.append(f"diagnostic.{key}")
        for key in ("item", "field", "expected", "actual", "provenance"):
            if key in diagnostic and diagnostic.get(key) in (None, ""):
                missing.append(f"diagnostic.{key}")
    for key in (
        "stable_error_code",
        "error_type",
        "sanitized_error_message",
        "first_failure_code_location",
    ):
        value = normalized.get(key)
        if (
            key not in normalized
            or value in (None, "")
            or (
                key == "first_failure_code_location"
                and str(value).strip().casefold() == "unknown"
            )
            or (
                key == "sanitized_error_message"
                and str(value).strip() == "[empty exception message]"
            )
        ):
            missing.append(key)
    child = normalized.get("child_outcome")
    if not isinstance(child, Mapping):
        missing.append("child_outcome")
    else:
        for key in ("returncode", "stdout", "stderr"):
            if key not in child:
                missing.append(f"child_outcome.{key}")
    complete = not missing
    normalized["diagnostic_completeness"] = {
        "complete": complete,
        "missing": missing,
    }
    if not complete:
        normalized["classification"] = "EVIDENCE_METHOD_RED"
    return normalized


def assert_secret_free_command(command: Sequence[str]) -> None:
    """Reject accidental password/DSN/token delivery through process argv."""
    if any(_SECRET_ARG.search(str(argument or "")) for argument in command):
        raise TerminalCredentialError("subprocess_command_contains_secret")
