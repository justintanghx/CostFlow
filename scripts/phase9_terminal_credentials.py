#!/usr/bin/env python3
"""Secret-safe credential boundary for disposable Phase 9 terminals.

Only loopback disposable PostgreSQL targets are accepted.  Passwords may be
delivered in a controlled environment variable or through a Windows DPAPI file
whose path is itself supplied by environment.  No public object representation
contains the DSN or decoded password.
"""

from __future__ import annotations

import ctypes
import os
import re
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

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


def assert_secret_free_command(command: Sequence[str]) -> None:
    """Reject accidental password/DSN/token delivery through process argv."""
    if any(_SECRET_ARG.search(str(argument or "")) for argument in command):
        raise TerminalCredentialError("subprocess_command_contains_secret")
