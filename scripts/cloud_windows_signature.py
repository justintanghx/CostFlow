"""Read-only signature diagnostics; never substitutes for the native acceptance gate.

Microsoft's SignedCms.CheckSignature(true) verifies CMS signatures, not the PE
image digest. CustomRootTrust validates a process-local certificate chain, not
system trust. Until a separately reviewed PE/SIP binding implementation is
validated on Windows, process_local.qualified is always false.

Primary references:
https://learn.microsoft.com/en-us/windows/win32/api/wintrust/nf-wintrust-winverifytrust
https://learn.microsoft.com/en-us/windows/win32/api/wintrust/ns-wintrust-wintrust_data
https://learn.microsoft.com/en-us/windows/win32/debug/pe-format
https://learn.microsoft.com/en-us/dotnet/api/system.security.cryptography.pkcs.signedcms.checksignature
https://learn.microsoft.com/en-us/dotnet/api/system.security.cryptography.x509certificates.x509chainpolicy.trustmode
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

SIGNER = "91BBE2E6D18AB05DBF80BC02DDE18C358D58E896"
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_CERTIFICATE_BYTES = 1024 * 1024
SCHEMA = "costflow.windows_signature_diagnostic.v1"
CMS_TIMEOUT_SECONDS = 30
CMS_PHASES = {"assembly", "decode", "content", "signature", "certificate", "eku", "custom_chain", "output"}
CMS_EXCEPTION_KINDS = {"CryptographicException", "FormatException", "FileNotFoundException",
                       "InvalidOperationException", "ArgumentException", "PlatformNotSupportedException", "other"}
CMS_ERROR_CODES = {"cms.executable_missing", "cms.timeout", "cms.start_failed", "cms.child_exit",
                   "cms.output_limit", "cms.json_invalid", "cms.receipt_invalid"}
CMS_ERROR_CODES.update("cms.ps." + phase for phase in CMS_PHASES)
PE_ERROR_CODES = {"pe.truncated", "pe.format", "pe.header_offset", "pe.header_signature", "pe.optional_header",
                  "pe.directory_missing", "pe.certificate_table", "pe.certificate_record", "cms.der_tag",
                  "cms.der_length_unsupported", "cms.der_length_noncanonical", "cms.der_length_mismatch"}


class SignatureFormatError(RuntimeError):
    def __init__(self, code: str, message: str, metadata: dict | None = None):
        if code not in PE_ERROR_CODES:
            raise ValueError("Unknown PE diagnostic code")
        super().__init__(message)
        self.code = code
        allowed = {"file_bytes", "pe_offset", "section_count", "optional_header_bytes", "certificate_offset",
                   "certificate_table_bytes", "certificate_record_bytes", "cms_payload_bytes", "der_envelope_bytes"}
        self.metadata = {key: value for key, value in (metadata or {}).items()
                         if key in allowed and type(value) is int and 0 <= value <= MAX_FILE_BYTES}


class SignatureDiagnosticError(RuntimeError):
    """Fixed codes and bounded process metadata; never child text or exception messages."""

    def __init__(self, code: str, process: dict):
        if code not in CMS_ERROR_CODES:
            raise ValueError("Unknown signature diagnostic code")
        super().__init__(f"Process-local CMS assessment blocked: {code}")
        self.code = code
        self.process = {}
        for key, value in process.items():
            valid = ((key == "executable" and value == "pwsh")
                     or (key in {"available", "timed_out"} and type(value) is bool)
                     or (key == "exit_code" and (value is None or type(value) is int and -(2 ** 31) <= value < 2 ** 32))
                     or (key in {"elapsed_ms", "stdout_bytes", "stderr_bytes"} and type(value) is int and 0 <= value < 2 ** 63)
                     or (key == "timeout_seconds" and type(value) in {int, float} and 0 < value <= 600)
                     or (key == "powershell_phase" and isinstance(value, str) and value in CMS_PHASES)
                     or (key == "exception_kind" and isinstance(value, str) and value in CMS_EXCEPTION_KINDS)
                     or (key == "hresult" and isinstance(value, str) and re.fullmatch(r"0x[0-9A-F]{8}", value)))
            if valid:
                self.process[key] = value

# Public CMS input uses a transient regular-file stdin; certificate objects stay
# process-local. No store API, import/export, private key, network, or Get-AuthenticodeSignature.
ASSESS_CMS = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$stage = 'assembly'
try {
    Add-Type -AssemblyName System.Security.Cryptography.Pkcs
    $stage = 'decode'
    $inputData = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $cms = [System.Security.Cryptography.Pkcs.SignedCms]::new()
    $cms.Decode([Convert]::FromBase64String($inputData.cms))
    $stage = 'content'
    if ($cms.Detached -or $cms.ContentInfo.ContentType.Value -ne '1.3.6.1.4.1.311.2.1.4' -or
        $cms.SignerInfos.Count -ne 1) { throw 'unsupported-cms' }
    $stage = 'signature'
    $cms.CheckSignature($true)
    $stage = 'certificate'
    $cert = $cms.SignerInfos[0].Certificate
    if ($null -eq $cert) { throw 'missing-certificate' }
    $thumb = $cert.Thumbprint.ToUpperInvariant()
    $stage = 'eku'
    $eku = $false
    foreach ($extension in $cert.Extensions) {
        if ($extension.Oid.Value -eq '2.5.29.37') {
            foreach ($oid in $extension.EnhancedKeyUsages) {
                if ($oid.Value -eq '1.3.6.1.5.5.7.3.3') { $eku = $true }
            }
        }
    }
    $chainResult = 'not-assessed'
    $stage = 'custom_chain'
    if ($thumb -eq $inputData.signer -and $eku) {
        $subject = [Convert]::ToBase64String($cert.SubjectName.RawData)
        $issuer = [Convert]::ToBase64String($cert.IssuerName.RawData)
        if ($subject -ne $issuer) {
            $chainResult = 'unsupported-non-self-issued-anchor'
        } else {
            $chain = [System.Security.Cryptography.X509Certificates.X509Chain]::new()
            try {
                $chain.ChainPolicy.TrustMode = [System.Security.Cryptography.X509Certificates.X509ChainTrustMode]::CustomRootTrust
                [void]$chain.ChainPolicy.CustomTrustStore.Add($cert)
                $chain.ChainPolicy.DisableCertificateDownloads = $true
                $chain.ChainPolicy.RevocationMode = [System.Security.Cryptography.X509Certificates.X509RevocationMode]::NoCheck
                $chain.ChainPolicy.VerificationFlags = [System.Security.Cryptography.X509Certificates.X509VerificationFlags]::NoFlag
                $chain.ChainPolicy.VerificationTime = [DateTime]::UtcNow
                [void]$chain.ChainPolicy.ApplicationPolicy.Add([System.Security.Cryptography.Oid]::new('1.3.6.1.5.5.7.3.3'))
                $chainResult = if ($chain.Build($cert)) { 'valid-current-time-no-revocation' } else { 'invalid' }
            } finally { $chain.Dispose() }
        }
    }
    $stage = 'output'
    @{cms_signature=$true; signer_thumbprint=$thumb; code_signing_eku=$eku;
      custom_chain=$chainResult} | ConvertTo-Json -Compress
} catch {
    $caught = $_.Exception.GetBaseException()
    $kind = $caught.GetType().Name
    if ($kind -notin @('CryptographicException', 'FormatException', 'FileNotFoundException',
                      'InvalidOperationException', 'ArgumentException', 'PlatformNotSupportedException')) { $kind = 'other' }
    $status = [BitConverter]::ToUInt32([BitConverter]::GetBytes([int]$caught.HResult), 0).ToString('X8')
    @{diagnostic_code=('cms.ps.' + $stage); exception_kind=$kind; hresult=('0x' + $status)} | ConvertTo-Json -Compress
    exit 1
}
"""


def _hash(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            result.update(block)
    return result.hexdigest()


def _bound_file(path: Path, expected_bytes: int, expected_sha256: str) -> Path:
    if (type(expected_bytes) is not int or not 0 < expected_bytes <= MAX_FILE_BYTES
            or not isinstance(expected_sha256, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is None
            or path.is_symlink() or not path.is_file()
            or path.stat().st_size != expected_bytes or _hash(path) != expected_sha256):
        raise RuntimeError("Signature diagnostic requires an exact frozen file identity")
    return path.resolve(strict=True)


def _cms_payload(path: Path) -> bytes:
    """Extract one bounded embedded PKCS#7 record; this does not hash the PE image."""
    size = path.stat().st_size
    metadata = {"file_bytes": size}

    def invalid(code, message):
        raise SignatureFormatError(code, message, metadata)

    with path.open("rb") as stream:
        def read_at(offset: int, length: int) -> bytes:
            if offset < 0 or length < 0 or offset + length > size:
                invalid("pe.truncated", "Truncated PE signature structure")
            stream.seek(offset)
            value = stream.read(length)
            if len(value) != length:
                invalid("pe.truncated", "Truncated PE signature structure")
            return value

        dos = read_at(0, 64)
        if dos[:2] != b"MZ":
            invalid("pe.format", "Unsupported signature file format")
        offset = struct.unpack_from("<I", dos, 60)[0]
        metadata["pe_offset"] = offset
        if not 64 <= offset <= 1024 * 1024:
            invalid("pe.header_offset", "Unsupported PE header offset")
        coff = read_at(offset, 24)
        if coff[:4] != b"PE\0\0":
            invalid("pe.header_signature", "Invalid PE signature header")
        sections, optional_size = struct.unpack_from("<H", coff, 6)[0], struct.unpack_from("<H", coff, 20)[0]
        metadata.update(section_count=sections, optional_header_bytes=optional_size)
        if not 1 <= sections <= 96 or not 136 <= optional_size <= 4096:
            invalid("pe.optional_header", "Unsupported PE optional header")
        optional = read_at(offset + 24, optional_size)
        magic = struct.unpack_from("<H", optional)[0]
        directories = {0x10B: 96, 0x20B: 112}.get(magic)
        if directories is None or len(optional) < directories + 40:
            invalid("pe.optional_header", "Unsupported PE optional header")
        if struct.unpack_from("<I", optional, directories - 4)[0] < 5:
            invalid("pe.directory_missing", "Embedded signature directory missing")
        certificate_offset, certificate_size = struct.unpack_from("<II", optional, directories + 32)
        metadata.update(certificate_offset=certificate_offset, certificate_table_bytes=certificate_size)
        minimum_offset = offset + 24 + optional_size + sections * 40
        if (certificate_offset < minimum_offset or certificate_offset % 8
                or not 8 < certificate_size <= MAX_CERTIFICATE_BYTES
                or certificate_offset + certificate_size != size):
            invalid("pe.certificate_table", "Unsupported bounded PE certificate table")
        table = read_at(certificate_offset, certificate_size)
    length, revision, certificate_type = struct.unpack_from("<IHH", table)
    metadata["certificate_record_bytes"] = length
    if (length < 10 or (length + 7) & ~7 != certificate_size
            or length > len(table) or revision != 0x0200 or certificate_type != 0x0002
            or any(table[length:])):
        invalid("pe.certificate_record", "Unsupported single PKCS7 certificate record")
    payload = table[8:length]
    metadata["cms_payload_bytes"] = len(payload)
    # Parse the strict DER envelope before removing only WIN_CERTIFICATE's
    # required zero padding. PE Format permits dwLength to include that padding.
    if payload[0] != 0x30:
        invalid("cms.der_tag", "Invalid PKCS7 DER envelope")
    first = payload[1]
    if first < 0x80:
        header, content = 2, first
    else:
        count = first & 0x7F
        if not 1 <= count <= 4 or len(payload) < 2 + count or payload[2] == 0:
            invalid("cms.der_length_unsupported", "Unsupported PKCS7 DER length")
        header, content = 2 + count, int.from_bytes(payload[2:2 + count], "big")
        if content < 128:
            invalid("cms.der_length_noncanonical", "Noncanonical PKCS7 DER length")
    metadata["der_envelope_bytes"] = header + content
    der_bytes = header + content
    # Accept either the previously supported unpadded dwLength or the finalized
    # quadword-aligned dwLength. Partial padding, another record, nonzero bytes,
    # and extra quadwords remain rejected; SignedCms receives exactly one DER.
    if (der_bytes > len(payload) or length not in {8 + der_bytes, certificate_size}
            or (8 + der_bytes + 7) & ~7 != certificate_size
            or any(table[8 + der_bytes:])):
        invalid("cms.der_length_mismatch", "Invalid PKCS7 DER envelope length")
    return payload[:der_bytes]


def _native_trust(path: Path) -> dict:
    """Invoke the native Authenticode provider offline; zero alone means trusted."""
    class Guid(ctypes.Structure):
        _fields_ = [("data", ctypes.c_ubyte * 16)]

    class FileInfo(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("path", ctypes.c_wchar_p),
                    ("handle", ctypes.c_void_p), ("subject", ctypes.POINTER(Guid))]

    class TrustData(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("policy", ctypes.c_void_p),
                    ("sip", ctypes.c_void_p), ("ui", ctypes.c_uint32),
                    ("revocation", ctypes.c_uint32), ("choice", ctypes.c_uint32),
                    ("file", ctypes.POINTER(FileInfo)), ("action", ctypes.c_uint32),
                    ("state", ctypes.c_void_p), ("url", ctypes.c_wchar_p),
                    ("flags", ctypes.c_uint32), ("context", ctypes.c_uint32),
                    ("signature", ctypes.c_void_p)]

    # LOAD_LIBRARY_SEARCH_SYSTEM32 avoids a DLL search through the current directory.
    library = ctypes.WinDLL("wintrust.dll", winmode=0x800)
    verify = library.WinVerifyTrust
    verify.argtypes = [ctypes.c_void_p, ctypes.POINTER(Guid), ctypes.POINTER(TrustData)]
    verify.restype = ctypes.c_int32
    action = Guid((ctypes.c_ubyte * 16).from_buffer_copy(
        uuid.UUID("00aac56b-cd44-11d0-8cc2-00c04fc295ee").bytes_le))
    file = FileInfo(ctypes.sizeof(FileInfo), str(path), None, None)
    data = TrustData()
    data.size = ctypes.sizeof(TrustData)
    data.ui = 2  # WTD_UI_NONE
    data.choice = 1  # WTD_CHOICE_FILE
    data.file = ctypes.pointer(file)
    data.action = 1  # WTD_STATEACTION_VERIFY
    data.flags = 0x1000 | 0x10  # CACHE_ONLY_URL_RETRIEVAL | REVOCATION_CHECK_NONE
    try:
        status = int(verify(ctypes.c_void_p(-1), ctypes.byref(action), ctypes.byref(data)))
    finally:
        data.action = 2  # WTD_STATEACTION_CLOSE must follow every VERIFY.
        closed = int(verify(ctypes.c_void_p(-1), ctypes.byref(action), ctypes.byref(data)))
    return {"status": f"0x{status & 0xFFFFFFFF:08x}", "trusted": status == 0,
            "state_closed": closed == 0, "policy": "cache-only-no-revocation",
            "acceptance_gate": "not-evaluated"}


def _cms_assessment(payload: bytes, *, diagnostics: dict | None = None) -> dict:
    # Deliberately exclude tokens/secrets from the inspection child environment.
    allowed = {"path", "systemroot", "windir", "pathext", "temp", "tmp", "userprofile",
               "appdata", "localappdata", "comspec", "programfiles", "programfiles(x86)", "programw6432"}
    environment = {key: value for key, value in os.environ.items() if key.casefold() in allowed}
    request = json.dumps({"cms": base64.b64encode(payload).decode("ascii"), "signer": SIGNER})
    executable = shutil.which("pwsh", path=environment.get("PATH", environment.get("Path")))
    process = {"executable": "pwsh", "available": executable is not None, "timeout_seconds": CMS_TIMEOUT_SECONDS,
               "timed_out": False, "exit_code": None, "elapsed_ms": 0,
               "stdout_bytes": 0, "stderr_bytes": 0}
    started = time.monotonic()

    def blocked(code):
        process["elapsed_ms"] = min(2147483647, max(0, round((time.monotonic() - started) * 1000)))
        if diagnostics is not None:
            diagnostics.update(process)
        raise SignatureDiagnosticError(code, dict(process)) from None

    if executable is None:
        blocked("cms.executable_missing")
    # Regular files prevent inherited stdout/stderr pipes extending a timeout.
    with tempfile.TemporaryFile() as incoming, tempfile.TemporaryFile() as outgoing, tempfile.TemporaryFile() as errors:
        incoming.write(request.encode("utf-8"))
        incoming.seek(0)
        try:
            result = subprocess.run([executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", ASSESS_CMS],
                                    stdin=incoming, stdout=outgoing, stderr=errors,
                                    timeout=CMS_TIMEOUT_SECONDS, check=False, env=environment)
        except subprocess.TimeoutExpired:
            process["timed_out"] = True
            process["stdout_bytes"] = os.fstat(outgoing.fileno()).st_size
            process["stderr_bytes"] = os.fstat(errors.fileno()).st_size
            blocked("cms.timeout")
        except OSError:
            blocked("cms.start_failed")
        process["exit_code"] = result.returncode
        process["stdout_bytes"] = os.fstat(outgoing.fileno()).st_size
        process["stderr_bytes"] = os.fstat(errors.fileno()).st_size
        outgoing.seek(0)
        raw = outgoing.read(4097)
    process["elapsed_ms"] = min(2147483647, max(0, round((time.monotonic() - started) * 1000)))
    if len(raw) > 4096:
        blocked("cms.output_limit")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        blocked("cms.child_exit" if result.returncode else "cms.json_invalid")
    if result.returncode:
        if (isinstance(value, dict) and set(value) == {"diagnostic_code", "exception_kind", "hresult"}
                and isinstance(value.get("diagnostic_code"), str)
                and value["diagnostic_code"] in {"cms.ps." + phase for phase in CMS_PHASES}
                and isinstance(value.get("exception_kind"), str) and value["exception_kind"] in CMS_EXCEPTION_KINDS
                and isinstance(value.get("hresult"), str) and re.fullmatch(r"0x[0-9A-F]{8}", value["hresult"])):
            process.update(powershell_phase=value["diagnostic_code"].removeprefix("cms.ps."),
                           exception_kind=value["exception_kind"], hresult=value["hresult"])
            blocked(value["diagnostic_code"])
        blocked("cms.child_exit")
    required = {"cms_signature", "signer_thumbprint", "code_signing_eku", "custom_chain"}
    if (not isinstance(value, dict) or set(value) != required
            or type(value["cms_signature"]) is not bool or type(value["code_signing_eku"]) is not bool
            or not isinstance(value["signer_thumbprint"], str)
            or re.fullmatch(r"[0-9A-F]{40}", value["signer_thumbprint"]) is None
            or not isinstance(value["custom_chain"], str)
            or value["custom_chain"] not in {"not-assessed", "unsupported-non-self-issued-anchor",
                                             "valid-current-time-no-revocation", "invalid"}):
        blocked("cms.receipt_invalid")
    if diagnostics is not None:
        diagnostics.update(process)
    return value


def _self_signature(payload: bytes, thumbprint: str) -> bool:
    """A custom root is not automatically evidence that its self-signature is valid."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.serialization import pkcs7

    try:
        matches = [cert for cert in pkcs7.load_der_pkcs7_certificates(payload)
                   if cert.fingerprint(hashes.SHA1()).hex().upper() == thumbprint]
        if len(matches) != 1 or matches[0].issuer != matches[0].subject:
            return False
        matches[0].verify_directly_issued_by(matches[0])
    except Exception:
        # The outcome stays diagnostic; no exception text or certificate is emitted.
        return False
    return True


def inspect(path: Path, *, expected_bytes: int, expected_sha256: str) -> dict:
    """Assess a frozen file without executing it or altering trust; Windows only.

    Native policy is reported exactly and does not assert online revocation or
    the existing acceptance.signature() gate. Process-local qualification never
    passes until PE image digest binding is implemented and independently tested.
    """
    path = _bound_file(path, expected_bytes, expected_sha256)
    if platform.system() != "Windows":
        raise RuntimeError("Windows signature diagnostic prepared; native execution unavailable")
    payload = _cms_payload(path)
    native = _native_trust(path)
    cms = _cms_assessment(payload)
    publisher = cms["signer_thumbprint"] == SIGNER
    self_signature = publisher and _self_signature(payload, SIGNER)
    # Re-read the immutable bytes after both native and subprocess inspection.
    _bound_file(path, expected_bytes, expected_sha256)
    return {"schema": SCHEMA, "file_sha256": expected_sha256, "file_bytes": expected_bytes,
            "native_os_trust": native,
            "process_local": {"cms_signature": cms["cms_signature"], "pinned_publisher": publisher,
                              "code_signing_eku": cms["code_signing_eku"],
                              "self_signature": self_signature, "custom_chain": cms["custom_chain"],
                              "pe_image_binding": "unsupported-not-verified", "qualified": False,
                              "revocation": "not-checked", "timestamp_policy": "not-qualified"},
            "trust_store_changed": False, "private_key_used": False,
            "native_acceptance_gate_replaced": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--bytes", required=True, type=int)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        result = inspect(args.file, expected_bytes=args.bytes, expected_sha256=args.sha256)
    except (RuntimeError, OSError):
        print(json.dumps({"schema": SCHEMA, "status": "blocked",
                          "process_local_qualified": False, "native_acceptance_gate_replaced": False}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
