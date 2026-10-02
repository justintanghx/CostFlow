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
import struct
import subprocess
import uuid
from pathlib import Path

SIGNER = "91BBE2E6D18AB05DBF80BC02DDE18C358D58E896"
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_CERTIFICATE_BYTES = 1024 * 1024
SCHEMA = "costflow.windows_signature_diagnostic.v1"

# All certificate material stays in this child process's memory/stdin; no store
# API, certificate import/export, private key, network, or Get-AuthenticodeSignature.
ASSESS_CMS = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    Add-Type -AssemblyName System.Security.Cryptography.Pkcs
    $inputData = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $cms = [System.Security.Cryptography.Pkcs.SignedCms]::new()
    $cms.Decode([Convert]::FromBase64String($inputData.cms))
    if ($cms.Detached -or $cms.ContentInfo.ContentType.Value -ne '1.3.6.1.4.1.311.2.1.4' -or
        $cms.SignerInfos.Count -ne 1) { throw 'unsupported-cms' }
    $cms.CheckSignature($true)
    $cert = $cms.SignerInfos[0].Certificate
    if ($null -eq $cert) { throw 'missing-certificate' }
    $thumb = $cert.Thumbprint.ToUpperInvariant()
    $eku = $false
    foreach ($extension in $cert.Extensions) {
        if ($extension.Oid.Value -eq '2.5.29.37') {
            foreach ($oid in $extension.EnhancedKeyUsages) {
                if ($oid.Value -eq '1.3.6.1.5.5.7.3.3') { $eku = $true }
            }
        }
    }
    $chainResult = 'not-assessed'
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
    @{cms_signature=$true; signer_thumbprint=$thumb; code_signing_eku=$eku;
      custom_chain=$chainResult} | ConvertTo-Json -Compress
} catch {
    [Console]::Out.Write('{"cms_signature":false,"signer_thumbprint":"","code_signing_eku":false,"custom_chain":"not-assessed"}')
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
    with path.open("rb") as stream:
        def read_at(offset: int, length: int) -> bytes:
            if offset < 0 or length < 0 or offset + length > size:
                raise RuntimeError("Truncated PE signature structure")
            stream.seek(offset)
            value = stream.read(length)
            if len(value) != length:
                raise RuntimeError("Truncated PE signature structure")
            return value

        dos = read_at(0, 64)
        if dos[:2] != b"MZ":
            raise RuntimeError("Unsupported signature file format")
        offset = struct.unpack_from("<I", dos, 60)[0]
        if not 64 <= offset <= 1024 * 1024:
            raise RuntimeError("Unsupported PE header offset")
        coff = read_at(offset, 24)
        if coff[:4] != b"PE\0\0":
            raise RuntimeError("Invalid PE signature header")
        sections, optional_size = struct.unpack_from("<H", coff, 6)[0], struct.unpack_from("<H", coff, 20)[0]
        if not 1 <= sections <= 96 or not 136 <= optional_size <= 4096:
            raise RuntimeError("Unsupported PE optional header")
        optional = read_at(offset + 24, optional_size)
        magic = struct.unpack_from("<H", optional)[0]
        directories = {0x10B: 96, 0x20B: 112}.get(magic)
        if directories is None or len(optional) < directories + 40:
            raise RuntimeError("Unsupported PE optional header")
        if struct.unpack_from("<I", optional, directories - 4)[0] < 5:
            raise RuntimeError("Embedded signature directory missing")
        certificate_offset, certificate_size = struct.unpack_from("<II", optional, directories + 32)
        minimum_offset = offset + 24 + optional_size + sections * 40
        if (certificate_offset < minimum_offset or certificate_offset % 8
                or not 8 < certificate_size <= MAX_CERTIFICATE_BYTES
                or certificate_offset + certificate_size != size):
            raise RuntimeError("Unsupported bounded PE certificate table")
        table = read_at(certificate_offset, certificate_size)
    length, revision, certificate_type = struct.unpack_from("<IHH", table)
    if (length < 10 or (length + 7) & ~7 != certificate_size
            or length > len(table) or revision != 0x0200 or certificate_type != 0x0002
            or any(table[length:])):
        raise RuntimeError("Unsupported single PKCS7 certificate record")
    payload = table[8:length]
    # Strict DER outer length prevents SignedCms from silently ignoring a suffix.
    if payload[0] != 0x30:
        raise RuntimeError("Invalid PKCS7 DER envelope")
    first = payload[1]
    if first < 0x80:
        header, content = 2, first
    else:
        count = first & 0x7F
        if not 1 <= count <= 4 or len(payload) < 2 + count or payload[2] == 0:
            raise RuntimeError("Unsupported PKCS7 DER length")
        header, content = 2 + count, int.from_bytes(payload[2:2 + count], "big")
        if content < 128:
            raise RuntimeError("Noncanonical PKCS7 DER length")
    if header + content != len(payload):
        raise RuntimeError("Invalid PKCS7 DER envelope length")
    return payload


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


def _cms_assessment(payload: bytes) -> dict:
    # Deliberately exclude tokens/secrets from the inspection child environment.
    allowed = {"path", "systemroot", "windir", "pathext", "temp", "tmp", "userprofile",
               "appdata", "localappdata", "comspec", "programfiles", "programfiles(x86)", "programw6432"}
    environment = {key: value for key, value in os.environ.items() if key.casefold() in allowed}
    request = json.dumps({"cms": base64.b64encode(payload).decode("ascii"), "signer": SIGNER})
    try:
        result = subprocess.run(["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", ASSESS_CMS],
                                input=request, text=True, encoding="utf-8", capture_output=True,
                                timeout=30, check=False, env=environment)
        if result.returncode != 0 or len(result.stdout.encode("utf-8")) > 4096:
            raise RuntimeError("Process-local CMS assessment unavailable or invalid")
        value = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise RuntimeError("Process-local CMS assessment unavailable or invalid") from None
    required = {"cms_signature", "signer_thumbprint", "code_signing_eku", "custom_chain"}
    if (not isinstance(value, dict) or set(value) != required
            or type(value["cms_signature"]) is not bool or type(value["code_signing_eku"]) is not bool
            or not isinstance(value["signer_thumbprint"], str)
            or re.fullmatch(r"[0-9A-F]{40}", value["signer_thumbprint"]) is None
            or not isinstance(value["custom_chain"], str)
            or value["custom_chain"] not in {"not-assessed", "unsupported-non-self-issued-anchor",
                                             "valid-current-time-no-revocation", "invalid"}):
        raise RuntimeError("Invalid process-local CMS assessment receipt")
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
