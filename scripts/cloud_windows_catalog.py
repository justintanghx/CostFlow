"""Read-only, cache-only native catalog/member verification for OS baseline owners.

The caller must independently bind the current process birth/PID/window to the
exact eligible image under the caller's measured native OS roots. This helper proves catalog membership and
publisher, not a benign window role or product release acceptance. It never
adds catalogs, imports certificates, downloads content, or changes trust.

Primary API contracts:
https://learn.microsoft.com/en-us/windows/win32/api/mscat/nf-mscat-cryptcatadminacquirecontext2
https://learn.microsoft.com/en-us/windows/win32/api/mscat/nf-mscat-cryptcatadmincalchashfromfilehandle2
https://learn.microsoft.com/en-us/windows/win32/api/mscat/nf-mscat-cryptcatadminenumcatalogfromhash
https://learn.microsoft.com/en-us/windows/win32/api/wintrust/ns-wintrust-wintrust_catalog_info
https://learn.microsoft.com/en-us/windows/win32/api/wintrust/ns-wintrust-wintrust_data
"""

from __future__ import annotations

import ctypes
import hashlib
import ntpath
import os
import re
import time
import uuid

U32, PTR, WCHAR = ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint16
MAX_FILE_BYTES = 256 * 1024 * 1024
SCHEMA = "costflow.windows_catalog_binding.v1"
CODES = frozenset("catalog." + item for item in (
    "arguments", "platform", "abi", "deadline", "native_unavailable", "path",
    "reparse", "open", "final_path", "stamp", "read", "seek", "member_changed",
    "acquire", "hash_size", "hash_fill", "enumerate", "catalog_path", "missing",
    "verify", "state_close", "leaf", "organization", "publisher", "untrusted",
    "catalog_changed", "release_catalog", "release_context", "file_close", "receipt",
))


class CatalogFailure(RuntimeError):
    """Fixed first cause with bounded private evidence and separate cleanup codes."""

    def __init__(self, code, evidence=None):
        if code not in CODES:
            raise ValueError("Unknown catalog failure code")
        super().__init__(code)
        self.code = code
        self.evidence = evidence if evidence is not None else {}
        self.cleanup = []


class CatalogInfo(ctypes.Structure):
    # WCHAR is always 16 bits, including synthetic ABI checks on Linux.
    _fields_ = [("size", U32), ("path", WCHAR * 260)]


class WintrustCatalogInfo(ctypes.Structure):
    _fields_ = [("size", U32), ("version", U32), ("catalog_path", ctypes.c_wchar_p),
                ("member_tag", ctypes.c_wchar_p), ("member_path", ctypes.c_wchar_p),
                ("member_handle", PTR), ("hash", PTR), ("hash_bytes", U32),
                ("catalog_context", PTR), ("admin_context", PTR)]


class TrustData(ctypes.Structure):
    _fields_ = [("size", U32), ("policy", PTR), ("sip", PTR), ("ui", U32),
                ("revocation", U32), ("choice", U32),
                ("catalog", ctypes.POINTER(WintrustCatalogInfo)), ("action", U32),
                ("state", PTR), ("url", PTR), ("flags", U32), ("context", U32),
                ("signature", PTR)]


class FileTime(ctypes.Structure):
    _fields_ = [("low", U32), ("high", U32)]


class FileInformation(ctypes.Structure):
    _fields_ = [("attributes", U32), ("creation", FileTime), ("access", FileTime),
                ("write", FileTime), ("volume", U32), ("size_high", U32),
                ("size_low", U32), ("links", U32), ("index_high", U32),
                ("index_low", U32)]


class Cert(ctypes.Structure):
    _fields_ = [("encoding", U32), ("encoded", PTR), ("length", U32),
                ("info", PTR), ("store", PTR)]


class ProviderCert(ctypes.Structure):
    _fields_ = [("size", U32), ("cert", ctypes.POINTER(Cert)),
                *((name, ctypes.c_int32) for name in ("commercial", "root", "self", "test")),
                *((name, U32) for name in ("revoked", "confidence", "error")),
                ("trust_list", PTR), ("list_signer", ctypes.c_int32), ("ctl", PTR),
                ("ctl_error", U32), ("cyclic", ctypes.c_int32), ("chain", PTR)]


def _call(code, operation, deadline=None):
    if deadline is not None and time.monotonic() >= deadline:
        raise CatalogFailure("catalog.deadline")
    try:
        return operation()
    except CatalogFailure:
        raise
    except Exception:
        raise CatalogFailure(code) from None


def _path(value):
    if (type(value) is not str or not 3 <= len(value) < 260 or "\x00" in value
            or not re.fullmatch(r"[A-Za-z]:\\[^:]*", value)
            or "/" in value or ntpath.normpath(value) != value
            or any(part.rstrip(" .") != part for part in value.split("\\")[1:])):
        raise CatalogFailure("catalog.path")
    return value


def _same_path(left, right):
    return _path(left).casefold() == _path(right).casefold()


def _member_path(path, windows_directory, program_files=None):
    """Select bounded measurement targets; eligibility is never publisher/role trust."""
    path, windows_directory = _path(str(path)), _path(str(windows_directory))
    if program_files is not None:
        program_files = _path(str(program_files))
    if (_same_path(ntpath.dirname(path), ntpath.join(windows_directory, "System32"))
            and ntpath.basename(path).casefold().endswith(".exe")):
        return path
    if _same_path(path, ntpath.join(windows_directory, "Explorer.EXE")):
        return path
    if program_files is not None:
        root = ntpath.join(program_files, "WindowsApps") + "\\"
        if path.casefold().startswith(root.casefold()):
            tail = path[len(root):]
            matched = re.fullmatch(
                r"Microsoft\.WindowsTerminal_([0-9]{1,5}(?:\.[0-9]{1,5}){3})_x64__8wekyb3d8bbwe\\"
                r"(?:WindowsTerminal|OpenConsole)\.exe", tail, re.IGNORECASE)
            if matched and all(int(part) <= 65535 and str(int(part)) == part for part in matched[1].split(".")):
                return path
    raise CatalogFailure("catalog.path")


def _catalog_path(value, windows_directory):
    _path(value)
    root = ntpath.join(windows_directory, "System32", "CatRoot") + "\\"
    tail = value[len(root):] if value.casefold().startswith(root.casefold()) else ""
    parts = tail.split("\\")
    if (len(parts) != 2 or re.fullmatch(r"\{[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\}", parts[0]) is None
            or not parts[1].casefold().endswith(".cat") or len(parts[1]) < 5):
        raise CatalogFailure("catalog.catalog_path")
    return value


def _utf16(array):
    raw = bytes(array)
    end = next((i for i in range(0, len(raw), 2) if raw[i:i + 2] == b"\x00\x00"), None)
    if end is None:
        raise CatalogFailure("catalog.catalog_path")
    try:
        return raw[:end].decode("utf-16-le", errors="strict")
    except UnicodeError:
        raise CatalogFailure("catalog.catalog_path") from None


class _Native:
    def __init__(self):
        if os.name != "nt":
            raise CatalogFailure("catalog.platform")
        if (ctypes.sizeof(PTR) != 8 or ctypes.sizeof(ctypes.c_wchar) != 2
                or ctypes.sizeof(WintrustCatalogInfo) != 72 or ctypes.sizeof(CatalogInfo) != 524
                or ctypes.sizeof(TrustData) != 88):
            raise CatalogFailure("catalog.abi")
        self.kernel = ctypes.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        self.lib = ctypes.WinDLL("wintrust.dll", winmode=0x800, use_last_error=True)
        self.crypto = ctypes.WinDLL("crypt32.dll", winmode=0x800, use_last_error=True)
        declarations = (
            (self.kernel, "CreateFileW", [ctypes.c_wchar_p, U32, U32, PTR, U32, U32, PTR], PTR),
            (self.kernel, "CloseHandle", [PTR], ctypes.c_int32),
            (self.kernel, "GetFileAttributesW", [ctypes.c_wchar_p], U32),
            (self.kernel, "GetFileInformationByHandle", [PTR, ctypes.POINTER(FileInformation)], ctypes.c_int32),
            (self.kernel, "GetFinalPathNameByHandleW", [PTR, PTR, U32, U32], U32),
            (self.kernel, "SetFilePointerEx", [PTR, ctypes.c_int64, PTR, U32], ctypes.c_int32),
            (self.kernel, "ReadFile", [PTR, PTR, U32, ctypes.POINTER(U32), PTR], ctypes.c_int32),
            (self.lib, "CryptCATAdminAcquireContext2", [ctypes.POINTER(PTR), PTR, ctypes.c_wchar_p, PTR, U32], ctypes.c_int32),
            (self.lib, "CryptCATAdminCalcHashFromFileHandle2", [PTR, PTR, ctypes.POINTER(U32), PTR, U32], ctypes.c_int32),
            (self.lib, "CryptCATAdminEnumCatalogFromHash", [PTR, PTR, U32, U32, PTR], PTR),
            (self.lib, "CryptCATCatalogInfoFromContext", [PTR, ctypes.POINTER(CatalogInfo), U32], ctypes.c_int32),
            (self.lib, "CryptCATAdminReleaseCatalogContext", [PTR, PTR, U32], ctypes.c_int32),
            (self.lib, "CryptCATAdminReleaseContext", [PTR, U32], ctypes.c_int32),
            (self.lib, "WinVerifyTrust", [PTR, PTR, ctypes.POINTER(TrustData)], ctypes.c_int32),
            (self.lib, "WTHelperProvDataFromStateData", [PTR], PTR),
            (self.lib, "WTHelperGetProvSignerFromChain", [PTR, U32, ctypes.c_int32, U32], PTR),
            (self.lib, "WTHelperGetProvCertFromChain", [PTR, U32], ctypes.POINTER(ProviderCert)),
            (self.crypto, "CertGetNameStringW", [ctypes.POINTER(Cert), U32, U32, PTR, PTR, U32], U32),
        )
        for library, name, arguments, result in declarations:
            function = getattr(library, name)
            function.argtypes, function.restype = arguments, result

    def open_file(self, path):
        # READ sharing only: concurrent writes, deletes and pathname replacement
        # cannot acquire compatible opens while this member/catalog handle lives.
        drive, tail = ntpath.splitdrive(path)
        current = drive + "\\"
        for part in tail.lstrip("\\").split("\\"):
            current = ntpath.join(current, part)
            attributes = int(self.kernel.GetFileAttributesW(current))
            if attributes == 0xffffffff or attributes & 0x400:
                raise CatalogFailure("catalog.reparse")
        handle = self.kernel.CreateFileW(path, 0x80000000, 1, None, 3, 0x00200000, None)
        if not handle or handle == PTR(-1).value:
            raise CatalogFailure("catalog.open")
        return handle

    def _stamp(self, handle):
        info = FileInformation()
        if not self.kernel.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise CatalogFailure("catalog.stamp")
        size = (info.size_high << 32) | info.size_low
        if info.attributes & (0x400 | 0x10) or not 0 < size <= MAX_FILE_BYTES:
            raise CatalogFailure("catalog.stamp")
        return {"attributes": int(info.attributes), "volume": int(info.volume),
                "file_index": (info.index_high << 32) | info.index_low, "bytes": size,
                "creation": (info.creation.high << 32) | info.creation.low,
                "last_write": (info.write.high << 32) | info.write.low}

    def _seek(self, handle):
        if not self.kernel.SetFilePointerEx(handle, 0, None, 0):
            raise CatalogFailure("catalog.seek")

    def proof(self, handle, path, deadline):
        before = self._stamp(handle)
        text = (WCHAR * 261)()
        count = int(self.kernel.GetFinalPathNameByHandleW(handle, text, len(text), 0))
        if not 4 < count < len(text):
            raise CatalogFailure("catalog.final_path")
        final = _utf16(text)
        if not final.startswith("\\\\?\\") or not _same_path(final[4:], path):
            raise CatalogFailure("catalog.final_path")
        self._seek(handle)
        digest, total = hashlib.sha256(), 0
        buffer = ctypes.create_string_buffer(1024 * 1024)
        while True:
            if time.monotonic() >= deadline:
                raise CatalogFailure("catalog.deadline")
            read = U32()
            if not self.kernel.ReadFile(handle, buffer, len(buffer), ctypes.byref(read), None):
                raise CatalogFailure("catalog.read")
            if read.value > len(buffer) or total + read.value > before["bytes"]:
                raise CatalogFailure("catalog.read")
            if read.value == 0:
                break
            total += read.value
            digest.update(buffer.raw[:read.value])
        self._seek(handle)
        if total != before["bytes"] or self._stamp(handle) != before:
            raise CatalogFailure("catalog.member_changed")
        return {"final_path": final[4:], "sha256": digest.hexdigest(), "stamp": before}

    def acquire(self, algorithm):
        context = PTR()
        subsystem = (ctypes.c_ubyte * 16).from_buffer_copy(
            uuid.UUID("f750e6c3-38ee-11d1-85e5-00c04fc295ee").bytes_le)
        # No custom weak-signature policy; native verification uses default policy.
        if not self.lib.CryptCATAdminAcquireContext2(ctypes.byref(context), subsystem, algorithm, None, 0):
            raise CatalogFailure("catalog.acquire")
        if not context.value:
            raise CatalogFailure("catalog.acquire")
        return context.value

    def member_hash(self, context, member, expected_bytes):
        self._seek(member)
        length = U32()
        if (not self.lib.CryptCATAdminCalcHashFromFileHandle2(context, member, ctypes.byref(length), None, 0)
                or length.value != expected_bytes):
            raise CatalogFailure("catalog.hash_size")
        buffer = (ctypes.c_ubyte * expected_bytes)()
        self._seek(member)
        if (not self.lib.CryptCATAdminCalcHashFromFileHandle2(context, member, ctypes.byref(length), buffer, 0)
                or length.value != expected_bytes):
            raise CatalogFailure("catalog.hash_fill")
        self._seek(member)
        return bytes(buffer)

    def first_catalog(self, context, digest):
        buffer = (ctypes.c_ubyte * len(digest)).from_buffer_copy(digest)
        # First only, then explicit release. Never continue with a consumed
        # previous enumeration context, and never confuse it with CryptCATOpen.
        ctypes.set_last_error(0)
        result = self.lib.CryptCATAdminEnumCatalogFromHash(context, buffer, len(digest), 0, None)
        if not result and ctypes.get_last_error() not in (0, 1168):
            raise CatalogFailure("catalog.enumerate")
        return result or None

    def catalog_path(self, catalog):
        info = CatalogInfo()
        info.size = ctypes.sizeof(info)
        if not self.lib.CryptCATCatalogInfoFromContext(catalog, ctypes.byref(info), 0):
            raise CatalogFailure("catalog.catalog_path")
        return _utf16(info.path)

    def leaf(self, state):
        provider = self.lib.WTHelperProvDataFromStateData(state)
        signer = self.lib.WTHelperGetProvSignerFromChain(provider, 0, 0, 0) if provider else None
        leaf = self.lib.WTHelperGetProvCertFromChain(signer, 0) if signer else None
        if not leaf or leaf.contents.size < ctypes.sizeof(ProviderCert) or not leaf.contents.cert:
            raise CatalogFailure("catalog.leaf")
        cert = leaf.contents.cert
        if not cert.contents.encoded or not 0 < cert.contents.length <= 65536:
            raise CatalogFailure("catalog.leaf")
        name, oid = (WCHAR * 256)(), ctypes.create_string_buffer(b"2.5.4.10")
        count = int(self.crypto.CertGetNameStringW(cert, 3, 0, ctypes.cast(oid, PTR), name, len(name)))
        if not 1 < count < len(name):
            raise CatalogFailure("catalog.organization")
        organization = _utf16(name)
        if len(organization.encode("utf-16-le")) // 2 != count - 1:
            raise CatalogFailure("catalog.organization")
        return {"microsoft_leaf": organization == "Microsoft Corporation",
                "leaf_sha256": hashlib.sha256(ctypes.string_at(cert.contents.encoded, cert.contents.length)).hexdigest()}

    def verify_catalog(self, catalog_path, member_path, member, digest, context):
        buffer = (ctypes.c_ubyte * len(digest)).from_buffer_copy(digest)
        info = WintrustCatalogInfo(ctypes.sizeof(WintrustCatalogInfo), 0, catalog_path,
                                   digest.hex().upper(), member_path, member,
                                   ctypes.cast(buffer, PTR), len(digest), None, context)
        data = TrustData()
        data.size, data.ui, data.choice = ctypes.sizeof(data), 2, 2
        data.catalog, data.action, data.flags = ctypes.pointer(info), 1, 0x1010
        action = (ctypes.c_ubyte * 16).from_buffer_copy(
            uuid.UUID("00aac56b-cd44-11d0-8cc2-00c04fc295ee").bytes_le)
        result = {"trusted": False, "microsoft_leaf": False, "leaf_sha256": None,
                  "state_closed": False, "policy": "cache-only-no-revocation", "status": "0xffffffff"}
        primary = None
        try:
            status = _call("catalog.verify", lambda: self.lib.WinVerifyTrust(PTR(-1), action, ctypes.byref(data)))
            result["status"] = f"0x{status & 0xffffffff:08x}"
            result["trusted"] = status == 0
            if status == 0:
                if not data.state:
                    raise CatalogFailure("catalog.leaf")
                result.update(_call("catalog.leaf", lambda: self.leaf(data.state)))
        except CatalogFailure as exc:
            primary = exc
        finally:
            data.action = 2
            try:
                closed = _call("catalog.state_close", lambda: self.lib.WinVerifyTrust(PTR(-1), action, ctypes.byref(data)))
                result["state_closed"] = closed == 0
                if closed != 0:
                    raise CatalogFailure("catalog.state_close")
            except CatalogFailure as exc:
                if primary is None:
                    primary = exc
                else:
                    primary.cleanup.append(exc.code)
        if primary is not None:
            primary.evidence = {"trust": result}
            raise primary
        return result

    def release_catalog(self, context, catalog):
        if not self.lib.CryptCATAdminReleaseCatalogContext(context, catalog, 0):
            raise CatalogFailure("catalog.release_catalog")

    def release_context(self, context):
        if not self.lib.CryptCATAdminReleaseContext(context, 0):
            raise CatalogFailure("catalog.release_context")

    def close(self, handle):
        if not self.kernel.CloseHandle(handle):
            raise CatalogFailure("catalog.file_close")


def catalog_trust(path, expected_sha256, windows_directory, deadline, *, program_files=None):
    """Bind one OS member to a locally registered catalog; all failures close resources.

At most the first catalog for SHA256, then the first for SHA1 compatibility,
is considered. SHA1 here selects catalog membership, not weaker signature policy.
The result's trust witness retains the existing six-field native schema.
"""
    evidence = {"schema": SCHEMA, "member_path": None, "expected_sha256": None,
                "member_before": None, "member_after": None, "attempts": [],
                "binding_stable": False, "cleanup": {"member_closed": False,
                "catalog_files_closed": 0, "catalogs_released": 0, "contexts_released": 0, "errors": []}}
    native, member, primary, trust = None, None, None, None
    try:
        if (type(deadline) not in (int, float) or not time.monotonic() < deadline < float("inf")
                or type(expected_sha256) is not str or re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is None):
            raise CatalogFailure("catalog.arguments")
        path = _member_path(path, windows_directory, program_files)
        windows_directory = _path(str(windows_directory))
        evidence.update(member_path=path, expected_sha256=expected_sha256)
        native = _call("catalog.native_unavailable", _Native, deadline)
        member = _call("catalog.open", lambda: native.open_file(path), deadline)
        before = _call("catalog.stamp", lambda: native.proof(member, path, deadline), deadline)
        evidence["member_before"] = before
        if before["sha256"] != expected_sha256:
            raise CatalogFailure("catalog.member_changed")
        for algorithm, size in (("SHA256", 32), ("SHA1", 20)):
            context, catalog, catalog_file = None, None, None
            attempt = {"algorithm": algorithm, "native_member_hash": None, "catalog_path": None,
                       "catalog_before": None, "catalog_after": None, "trust": None}
            evidence["attempts"].append(attempt)
            try:
                context = _call("catalog.acquire", lambda algorithm=algorithm: native.acquire(algorithm), deadline)
                digest = _call("catalog.hash_fill", lambda context=context, size=size: native.member_hash(context, member, size), deadline)
                if type(digest) is not bytes or len(digest) != size:
                    raise CatalogFailure("catalog.hash_fill")
                attempt["native_member_hash"] = digest.hex()
                catalog = _call("catalog.enumerate", lambda context=context, digest=digest: native.first_catalog(context, digest), deadline)
                if catalog:
                    catalog_path = _catalog_path(_call("catalog.catalog_path", lambda catalog=catalog: native.catalog_path(catalog), deadline), windows_directory)
                    attempt["catalog_path"] = catalog_path
                    catalog_file = _call("catalog.open", lambda catalog_path=catalog_path: native.open_file(catalog_path), deadline)
                    attempt["catalog_before"] = _call("catalog.stamp", lambda catalog_file=catalog_file, catalog_path=catalog_path: native.proof(catalog_file, catalog_path, deadline), deadline)
                    try:
                        attempt["trust"] = _call("catalog.verify", lambda catalog_path=catalog_path, digest=digest, context=context: native.verify_catalog(catalog_path, path, member, digest, context), deadline)
                    except CatalogFailure as exc:
                        attempt["trust"] = exc.evidence.get("trust")
                        raise
                    attempt["catalog_after"] = _call("catalog.stamp", lambda catalog_file=catalog_file, catalog_path=catalog_path: native.proof(catalog_file, catalog_path, deadline), deadline)
                    if attempt["catalog_after"] != attempt["catalog_before"]:
                        raise CatalogFailure("catalog.catalog_changed")
                    result = attempt["trust"]
                    if not result["state_closed"]:
                        raise CatalogFailure("catalog.state_close")
                    if result["trusted"]:
                        if not result["microsoft_leaf"] or not result["leaf_sha256"]:
                            raise CatalogFailure("catalog.publisher")
                        trust = result
            except CatalogFailure as exc:
                primary = exc
            finally:
                for resource, code, key, operation in (
                    (catalog_file, "catalog.file_close", "catalog_files_closed", lambda catalog_file=catalog_file: native.close(catalog_file)),
                    (catalog, "catalog.release_catalog", "catalogs_released", lambda context=context, catalog=catalog: native.release_catalog(context, catalog)),
                    (context, "catalog.release_context", "contexts_released", lambda context=context: native.release_context(context)),
                ):
                    if resource is not None:
                        try:
                            _call(code, operation)
                            evidence["cleanup"][key] += 1
                        except CatalogFailure as exc:
                            evidence["cleanup"]["errors"].append(exc.code)
                            if primary is None:
                                primary = exc
                            else:
                                primary.cleanup.append(exc.code)
            if primary is not None or trust is not None:
                break
        if primary is not None:
            raise primary
        evidence["member_after"] = _call("catalog.stamp", lambda: native.proof(member, path, deadline), deadline)
        if evidence["member_after"] != before:
            raise CatalogFailure("catalog.member_changed")
        evidence["binding_stable"] = True
        if trust is None:
            raise CatalogFailure("catalog.untrusted" if any(item["catalog_path"] for item in evidence["attempts"]) else "catalog.missing")
    except CatalogFailure as exc:
        primary = exc
    except Exception:
        primary = CatalogFailure("catalog.verify")
    finally:
        if member is not None:
            try:
                _call("catalog.file_close", lambda: native.close(member))
                evidence["cleanup"]["member_closed"] = True
            except CatalogFailure as exc:
                evidence["cleanup"]["errors"].append(exc.code)
                if primary is None:
                    primary = exc
                else:
                    primary.cleanup.append(exc.code)
    if primary is not None:
        for code in primary.cleanup:
            if code not in evidence["cleanup"]["errors"]:
                evidence["cleanup"]["errors"].append(code)
        if primary.code == "catalog.state_close" and primary.code not in evidence["cleanup"]["errors"]:
            evidence["cleanup"]["errors"].append(primary.code)
        primary.evidence = evidence
        raise primary
    return {"trust": trust, "evidence": evidence}


def validate_result(result, path, expected_sha256, windows_directory, *, failed=False, program_files=None):
    """Validate exact bounded private receipt shape and positive trust implications.

For a caught CatalogFailure, pass {"trust": None, "evidence": exc.evidence}
with failed=True. Its fixed code/cleanup list are validated by the caller.
This validates data only and never promotes failed evidence to trusted.
"""
    def require(condition):
        if not condition:
            raise CatalogFailure("catalog.receipt")

    def keys(value, expected):
        require(type(value) is dict and set(value) == set(expected))

    def sha(value):
        return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None

    def integer(value, maximum):
        return type(value) is int and 0 <= value <= maximum

    def proof(value, expected_path):
        if value is None:
            require(failed)
            return
        keys(value, ("final_path", "sha256", "stamp"))
        require(type(value["final_path"]) is str and _same_path(value["final_path"], expected_path))
        require(sha(value["sha256"]))
        stamp = value["stamp"]
        keys(stamp, ("attributes", "volume", "file_index", "bytes", "creation", "last_write"))
        require(integer(stamp["attributes"], 0xffffffff) and not stamp["attributes"] & (0x400 | 0x10))
        require(integer(stamp["volume"], 0xffffffff))
        require(all(integer(stamp[key], 2 ** 64 - 1) for key in ("file_index", "creation", "last_write")))
        require(integer(stamp["bytes"], MAX_FILE_BYTES) and stamp["bytes"] > 0)

    def trust(value, *, positive=False):
        if value is None:
            require(not positive)
            return
        keys(value, ("trusted", "microsoft_leaf", "leaf_sha256", "state_closed", "policy", "status"))
        require(all(type(value[key]) is bool for key in ("trusted", "microsoft_leaf", "state_closed")))
        require(value["policy"] == "cache-only-no-revocation")
        require(type(value["status"]) is str and re.fullmatch(r"0x[0-9a-f]{8}", value["status"]) is not None)
        require(value["leaf_sha256"] is None or sha(value["leaf_sha256"]))
        require(value["trusted"] == (value["status"] == "0x00000000"))
        if not value["trusted"]:
            require(value["microsoft_leaf"] is False and value["leaf_sha256"] is None)
        if value["microsoft_leaf"]:
            require(value["trusted"] and sha(value["leaf_sha256"]))
        if positive:
            require(value["trusted"] and value["microsoft_leaf"] and value["state_closed"] and sha(value["leaf_sha256"]))

    try:
        require(type(failed) is bool)
        require(sha(expected_sha256))
        eligible = True
        try:
            path = _member_path(path, windows_directory, program_files)
            windows_directory = _path(str(windows_directory))
        except CatalogFailure:
            require(failed)
            eligible = False
        keys(result, ("trust", "evidence"))
        trust(result["trust"], positive=not failed)
        if failed:
            require(result["trust"] is None)
        evidence = result["evidence"]
        keys(evidence, ("schema", "member_path", "expected_sha256", "member_before", "member_after", "attempts", "binding_stable", "cleanup"))
        if not eligible:
            # A rejected target retains no argument strings or acquired resources.
            # Measured evidence still requires the exact native-root eligibility.
            require(evidence == {"schema": SCHEMA, "member_path": None, "expected_sha256": None,
                    "member_before": None, "member_after": None, "attempts": [], "binding_stable": False,
                    "cleanup": {"member_closed": False, "catalog_files_closed": 0,
                                "catalogs_released": 0, "contexts_released": 0, "errors": []}})
        require(evidence["schema"] == SCHEMA and type(evidence["binding_stable"]) is bool)
        if evidence["member_path"] is None:
            require(failed and evidence["expected_sha256"] is None)
        else:
            require(_same_path(evidence["member_path"], path) and evidence["expected_sha256"] == expected_sha256)
        proof(evidence["member_before"], path)
        proof(evidence["member_after"], path)
        attempts = evidence["attempts"]
        require(type(attempts) is list and len(attempts) <= 2)
        for index, attempt in enumerate(attempts):
            keys(attempt, ("algorithm", "native_member_hash", "catalog_path", "catalog_before", "catalog_after", "trust"))
            require(attempt["algorithm"] == ("SHA256", "SHA1")[index])
            digest = attempt["native_member_hash"]
            require(digest is None or type(digest) is str and re.fullmatch(rf"[0-9a-f]{{{(64, 40)[index]}}}", digest) is not None)
            catalog_path = attempt["catalog_path"]
            if catalog_path is None:
                require(attempt["catalog_before"] is None and attempt["catalog_after"] is None and attempt["trust"] is None)
            else:
                require(digest is not None)
                _catalog_path(catalog_path, windows_directory)
                proof(attempt["catalog_before"], catalog_path)
                proof(attempt["catalog_after"], catalog_path)
                trust(attempt["trust"])
                if not failed:
                    require(attempt["catalog_before"] == attempt["catalog_after"])
                    require(attempt["trust"] is not None and attempt["trust"]["state_closed"])
        cleanup = evidence["cleanup"]
        keys(cleanup, ("member_closed", "catalog_files_closed", "catalogs_released", "contexts_released", "errors"))
        require(type(cleanup["member_closed"]) is bool)
        require(all(integer(cleanup[key], len(attempts)) for key in ("catalog_files_closed", "catalogs_released", "contexts_released")))
        require(type(cleanup["errors"]) is list and len(cleanup["errors"]) <= 8)
        require(all(type(code) is str and code in CODES for code in cleanup["errors"]))
        if evidence["binding_stable"]:
            require(evidence["member_before"] is not None and evidence["member_before"] == evidence["member_after"])
        if not failed:
            require(evidence["binding_stable"] and cleanup["member_closed"] and not cleanup["errors"])
            require(evidence["member_before"]["sha256"] == expected_sha256)
            require(cleanup["contexts_released"] == len(attempts))
            selected = sum(attempt["catalog_path"] is not None for attempt in attempts)
            require(cleanup["catalog_files_closed"] == cleanup["catalogs_released"] == selected)
            require(any(attempt["trust"] == result["trust"] for attempt in attempts))
        return result
    except CatalogFailure:
        raise CatalogFailure("catalog.receipt") from None
    except Exception:
        raise CatalogFailure("catalog.receipt") from None
