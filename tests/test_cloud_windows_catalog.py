"""Synthetic catalog binding, ABI and native-state lifetimes; no Windows qualification."""

import copy
import ctypes
import hashlib
import time
from types import SimpleNamespace

import pytest

from scripts import cloud_windows_catalog as catalog

WINDOWS = r"C:\Windows"
MEMBER = WINDOWS + r"\System32\SystemPropertiesPerformance.exe"
CATALOG = WINDOWS + r"\System32\CatRoot\{F750E6C3-38EE-11D1-85E5-00C04FC295EE}\synthetic.cat"
SHA = hashlib.sha256(b"synthetic member").hexdigest()
LEAF = hashlib.sha256(b"synthetic certificate").hexdigest()
PROGRAM_FILES = r"C:\Program Files"
TERMINAL_PACKAGE = PROGRAM_FILES + r"\WindowsApps\Microsoft.WindowsTerminal_1.23.12811.0_x64__8wekyb3d8bbwe"
BASELINE_MEMBERS = (WINDOWS + r"\Explorer.EXE", TERMINAL_PACKAGE + r"\WindowsTerminal.exe",
                    TERMINAL_PACKAGE + r"\OpenConsole.exe")


class FakeNative:
    def __init__(self, *, fail=None, missing=(), trusted=True, microsoft=True, change=None, member_path=MEMBER):
        self.fail, self.missing, self.trusted, self.microsoft, self.change = fail, missing, trusted, microsoft, change
        self.member_path = member_path
        self.events, self.live, self.proofs = [], set(), {}

    def event(self, name, *values):
        self.events.append((name, *values))
        if self.fail == name:
            raise RuntimeError("private raw exception must never escape")

    def open_file(self, path):
        name = "member" if path == self.member_path else "catalog"
        self.event("open_" + name, path)
        self.live.add(name)
        return name

    def proof(self, handle, path, deadline):
        assert handle in self.live
        self.event("proof_" + handle)
        count = self.proofs.get(handle, 0) + 1
        self.proofs[handle] = count
        digest = SHA if handle == "member" else "b" * 64
        if self.change == handle and count > 1:
            digest = "c" * 64
        return {"final_path": path, "sha256": digest,
                "stamp": {"attributes": 32, "volume": 1, "file_index": 2,
                          "bytes": 16, "creation": 3, "last_write": 4}}

    def acquire(self, algorithm):
        self.event("acquire", algorithm)
        self.live.add(algorithm)
        return algorithm

    def member_hash(self, context, member, size):
        assert context in self.live and member in self.live
        self.event("hash", context, size)
        return b"H" * size

    def first_catalog(self, context, digest):
        self.event("enumerate", context)
        if context in self.missing:
            return None
        self.live.add("HCATINFO")
        return "HCATINFO"

    def catalog_path(self, context):
        assert context in self.live
        self.event("catalog_path")
        return CATALOG

    def verify_catalog(self, path, member_path, member, digest, context):
        assert {member, "catalog", "HCATINFO", context} <= self.live
        self.event("verify", context)
        return {"trusted": self.trusted, "microsoft_leaf": self.microsoft,
                "leaf_sha256": LEAF if self.trusted else None, "state_closed": True,
                "policy": "cache-only-no-revocation", "status": "0x00000000" if self.trusted else "0x800b0100"}

    def release_catalog(self, context, handle):
        assert context in self.live and handle in self.live
        self.event("release_catalog")
        self.live.remove(handle)

    def release_context(self, context):
        self.event("release_context")
        self.live.remove(context)

    def close(self, handle):
        self.event("close_" + handle)
        self.live.remove(handle)


def invoke(monkeypatch, fake, **arguments):
    monkeypatch.setattr(catalog, "_Native", lambda: fake)
    values = dict(path=MEMBER, expected_sha256=SHA, windows_directory=WINDOWS, deadline=time.monotonic() + 10)
    values.update(arguments)
    return catalog.catalog_trust(**values)


def test_exact_member_catalog_and_reverse_lifetime(monkeypatch):
    fake = FakeNative()
    result = invoke(monkeypatch, fake)
    assert result["trust"]["trusted"] and result["trust"]["microsoft_leaf"]
    evidence = result["evidence"]
    assert evidence["member_before"] == evidence["member_after"]
    assert evidence["attempts"][0]["native_member_hash"] == (b"H" * 32).hex()
    assert evidence["binding_stable"] and evidence["cleanup"]["member_closed"]
    assert evidence["cleanup"] == {"member_closed": True, "catalog_files_closed": 1,
                                   "catalogs_released": 1, "contexts_released": 1, "errors": []}
    assert [item[0] for item in fake.events][-5:] == ["close_catalog", "release_catalog", "release_context", "proof_member", "close_member"]
    assert not fake.live


def test_sha1_membership_fallback_keeps_native_verification_and_same_admin(monkeypatch):
    fake = FakeNative(missing=("SHA256",))
    result = invoke(monkeypatch, fake)
    assert [item["algorithm"] for item in result["evidence"]["attempts"]] == ["SHA256", "SHA1"]
    assert ("verify", "SHA1") in fake.events
    assert result["trust"]["policy"] == "cache-only-no-revocation"
    assert not fake.live


@pytest.mark.parametrize("missing,expected", [(('SHA256', 'SHA1'), 'catalog.missing'), ((), 'catalog.untrusted')])
def test_absence_or_untrusted_catalog_never_qualifies(monkeypatch, missing, expected):
    fake = FakeNative(missing=missing, trusted=False)
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake)
    assert caught.value.code == expected
    assert len(caught.value.evidence["attempts"]) == 2
    assert not fake.live


@pytest.mark.parametrize("fail,code", [
    ("open_member", "catalog.open"), ("proof_member", "catalog.stamp"),
    ("acquire", "catalog.acquire"), ("hash", "catalog.hash_fill"),
    ("enumerate", "catalog.enumerate"), ("catalog_path", "catalog.catalog_path"),
    ("open_catalog", "catalog.open"), ("proof_catalog", "catalog.stamp"),
    ("verify", "catalog.verify"),
])
def test_primitive_failures_sanitized_and_all_acquired_resources_closed(monkeypatch, fail, code):
    fake = FakeNative(fail=fail)
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake)
    assert caught.value.code == code
    assert "private raw" not in str(caught.value)
    assert not fake.live


@pytest.mark.parametrize("failure", ["close_catalog", "release_catalog", "release_context", "close_member"])
def test_cleanup_failure_invalidates_trusted_result_but_attempts_remaining_cleanup(monkeypatch, failure):
    fake = FakeNative(fail=failure)
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake)
    assert caught.value.code in {"catalog.file_close", "catalog.release_catalog", "catalog.release_context"}
    assert caught.value.evidence["cleanup"]["errors"]
    assert any(item[0] == "close_member" for item in fake.events)
    assert any(item[0] == "release_context" for item in fake.events)


def test_first_cause_kept_when_cleanup_also_fails(monkeypatch):
    fake = FakeNative(fail="verify")
    original = fake.close

    def close(handle):
        if handle == "catalog":
            raise RuntimeError("second private error")
        original(handle)

    fake.close = close
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake)
    assert caught.value.code == "catalog.verify"
    assert caught.value.cleanup == ["catalog.file_close"]
    assert caught.value.evidence["cleanup"]["member_closed"]


@pytest.mark.parametrize("change,code", [("member", "catalog.member_changed"), ("catalog", "catalog.catalog_changed")])
def test_replaced_or_mutated_file_proof_fails_closed(monkeypatch, change, code):
    fake = FakeNative(change=change)
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake)
    assert caught.value.code == code
    assert not fake.live


def test_wrong_raw_hash_rejects_before_catalog_lookup(monkeypatch):
    fake = FakeNative()
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake, expected_sha256="a" * 64)
    assert caught.value.code == "catalog.member_changed"
    assert not any(item[0] == "acquire" for item in fake.events)
    assert not fake.live


def test_non_microsoft_leaf_does_not_fallback_or_allow(monkeypatch):
    fake = FakeNative(microsoft=False)
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake)
    assert caught.value.code == "catalog.publisher"
    assert len(caught.value.evidence["attempts"]) == 1
    assert not fake.live


@pytest.mark.parametrize("path", [r"\\server\share\image.exe", r"C:\Windows\System32\..\image.exe",
                                  r"C:\Windows\System32\image.exe:stream", r"C:\Temp\image.exe",
                                  r"C:\Windows\System32\image.exe.", r"C:/Windows/System32/image.exe"])
def test_unc_mutable_noncanonical_and_stream_paths_rejected_before_native(monkeypatch, path):
    fake = FakeNative()
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake, path=path)
    assert caught.value.code == "catalog.path" and not fake.events


def test_catalog_outside_native_catroot_rejected_before_open(monkeypatch):
    fake = FakeNative()
    fake.catalog_path = lambda unused: r"C:\Temp\synthetic.cat"
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake)
    assert caught.value.code == "catalog.catalog_path"
    assert ("open_catalog", r"C:\Temp\synthetic.cat") not in fake.events
    assert not fake.live


def test_linux_is_not_native_qualification():
    if catalog.os.name == "nt":
        pytest.skip("Linux-only refusal")
    with pytest.raises(catalog.CatalogFailure) as caught:
        catalog.catalog_trust(MEMBER, SHA, WINDOWS, time.monotonic() + 10)
    assert caught.value.code == "catalog.platform"


def test_expired_deadline_stops_before_acquisition(monkeypatch):
    fake = FakeNative()
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake, deadline=time.monotonic() - 1)
    assert caught.value.code == "catalog.arguments" and not fake.events


def test_modern_x64_structures_and_offsets_match_windows_abi():
    assert ctypes.sizeof(catalog.CatalogInfo) == 524
    assert ctypes.sizeof(catalog.WintrustCatalogInfo) == 72
    assert ctypes.sizeof(catalog.TrustData) == 88
    assert catalog.WintrustCatalogInfo.member_handle.offset == 32
    assert catalog.WintrustCatalogInfo.hash_bytes.offset == 48
    assert catalog.WintrustCatalogInfo.admin_context.offset == 64
    assert catalog.TrustData.catalog.offset == 40
    assert ctypes.sizeof(catalog.FileInformation) == 52


@pytest.mark.parametrize("status,leaf_error,close_status", [(0, False, 0), (0x800b0100, False, 0),
                                                          (0, True, 0), (0, False, 1),
                                                          (0, True, 1)])
def test_native_catalog_struct_binding_verify_leaf_close(monkeypatch, status, leaf_error, close_status):
    native = object.__new__(catalog._Native)
    events = []
    digest = bytes(range(32))

    def verify(hwnd, action, argument):
        data = ctypes.cast(argument, ctypes.POINTER(catalog.TrustData)).contents
        events.append(data.action)
        assert hwnd.value == ctypes.c_void_p(-1).value
        assert bytes(action) == bytes.fromhex("6bc5aa0044cdd0118cc200c04fc295ee")
        assert (data.ui, data.choice, data.flags, data.revocation) == (2, 2, 0x1010, 0)
        info = data.catalog.contents
        assert info.size == 72 and info.catalog_path == CATALOG and info.member_path == MEMBER
        assert info.member_handle == 100 and info.admin_context == 200
        assert info.member_tag == digest.hex().upper() and info.hash_bytes == 32
        assert ctypes.string_at(info.hash, info.hash_bytes) == digest
        if data.action == 1:
            data.state = 300
            return status
        assert data.action == 2
        return close_status

    def leaf(state):
        events.append("leaf")
        assert state == 300 and events[-2] == 1
        if leaf_error:
            raise catalog.CatalogFailure("catalog.leaf")
        return {"microsoft_leaf": True, "leaf_sha256": LEAF}

    native.lib, native.leaf = SimpleNamespace(WinVerifyTrust=verify), leaf
    if leaf_error or close_status:
        with pytest.raises(catalog.CatalogFailure) as caught:
            native.verify_catalog(CATALOG, MEMBER, 100, digest, 200)
        assert caught.value.code == ("catalog.leaf" if leaf_error else "catalog.state_close")
        assert caught.value.evidence["trust"]["state_closed"] == (close_status == 0)
        if leaf_error and close_status:
            assert caught.value.cleanup == ["catalog.state_close"]
    else:
        result = native.verify_catalog(CATALOG, MEMBER, 100, digest, 200)
        assert result["trusted"] == (status == 0) and result["state_closed"]
    assert events == ([1, "leaf", 2] if status == 0 else [1, 2])


def test_native_verify_exception_still_closes_state():
    native = object.__new__(catalog._Native)
    events = []

    def verify(hwnd, action, argument):
        data = ctypes.cast(argument, ctypes.POINTER(catalog.TrustData)).contents
        events.append(data.action)
        if data.action == 1:
            raise RuntimeError("do not expose native details")
        return 0

    native.lib = SimpleNamespace(WinVerifyTrust=verify)
    with pytest.raises(catalog.CatalogFailure) as caught:
        native.verify_catalog(CATALOG, MEMBER, 100, b"H" * 32, 200)
    assert caught.value.code == "catalog.verify" and events == [1, 2]


@pytest.mark.parametrize("failure", [None, "size", "fill", "wrong_size", "changed_size"])
def test_native_hash_two_passes_share_context_and_held_file(failure):
    native = object.__new__(catalog._Native)
    calls = []
    native.kernel = SimpleNamespace(SetFilePointerEx=lambda *args: 1)

    def hash_file(context, handle, length_ptr, buffer, flags):
        length = ctypes.cast(length_ptr, ctypes.POINTER(catalog.U32)).contents
        calls.append((context, handle, buffer is None, flags))
        if buffer is None:
            length.value = 20 if failure == "wrong_size" else 32
            return failure != "size"
        ctypes.memmove(buffer, b"H" * 32, 32)
        if failure == "changed_size":
            length.value = 20
        return failure != "fill"

    native.lib = SimpleNamespace(CryptCATAdminCalcHashFromFileHandle2=hash_file)
    if failure:
        with pytest.raises(catalog.CatalogFailure) as caught:
            native.member_hash(200, 100, 32)
        assert caught.value.code == ("catalog.hash_size" if failure in {"size", "wrong_size"} else "catalog.hash_fill")
    else:
        assert native.member_hash(200, 100, 32) == b"H" * 32
    assert calls[0] == (200, 100, True, 0)
    if len(calls) == 2:
        assert calls[1] == (200, 100, False, 0)


def test_native_open_uses_read_only_shared_read_and_rejects_reparse():
    native = object.__new__(catalog._Native)
    calls = []
    native.kernel = SimpleNamespace(GetFileAttributesW=lambda path: 32,
                                    CreateFileW=lambda *args: calls.append(args) or 100)
    assert native.open_file(MEMBER) == 100
    assert calls[0] == (MEMBER, 0x80000000, 1, None, 3, 0x00200000, None)
    native.kernel.GetFileAttributesW = lambda path: 0x400
    with pytest.raises(catalog.CatalogFailure) as caught:
        native.open_file(MEMBER)
    assert caught.value.code == "catalog.reparse" and len(calls) == 1


def test_parent_validator_accepts_bound_positive_and_bounded_failure(monkeypatch):
    result = invoke(monkeypatch, FakeNative())
    assert catalog.validate_result(result, MEMBER, SHA, WINDOWS) is result
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, FakeNative(fail="hash"))
    failed = {"trust": None, "evidence": caught.value.evidence}
    assert catalog.validate_result(failed, MEMBER, SHA, WINDOWS, failed=True) is failed
    with pytest.raises(catalog.CatalogFailure):
        catalog.validate_result(failed, MEMBER, SHA, WINDOWS)


@pytest.mark.parametrize("mutation", ["trust", "cleanup", "hash", "member", "catalog", "extra", "stamp", "attempts", "false_closed", "native_hash"])
def test_parent_validator_rejects_forged_or_unbounded_positive(monkeypatch, mutation):
    result = copy.deepcopy(invoke(monkeypatch, FakeNative()))
    evidence = result["evidence"]
    if mutation == "trust":
        result["trust"]["trusted"] = False
    elif mutation == "cleanup":
        evidence["cleanup"]["member_closed"] = False
    elif mutation == "hash":
        evidence["member_before"]["sha256"] = "a" * 64
        evidence["member_after"]["sha256"] = "a" * 64
    elif mutation == "member":
        evidence["member_before"]["final_path"] = r"C:\Temp\foreign.exe"
    elif mutation == "catalog":
        evidence["attempts"][0]["catalog_path"] = r"C:\Temp\foreign.cat"
    elif mutation == "extra":
        evidence["private_error"] = "not allowed"
    elif mutation == "stamp":
        evidence["member_before"]["stamp"]["bytes"] = 2 ** 90
    elif mutation == "attempts":
        evidence["attempts"] *= 3
    elif mutation == "false_closed":
        evidence["attempts"][0]["trust"]["state_closed"] = False
    else:
        evidence["attempts"][0]["native_member_hash"] = "f" * 512
    with pytest.raises(catalog.CatalogFailure) as caught:
        catalog.validate_result(result, MEMBER, SHA, WINDOWS)
    assert caught.value.code == "catalog.receipt"


def write_utf16(buffer, text):
    raw = (text + "\x00").encode("utf-16-le")
    ctypes.memmove(buffer, raw, len(raw))


@pytest.mark.parametrize("failure", [None, "redirect", "reparse", "write_stamp", "read", "overread", "short_read", "deadline"])
def test_native_held_handle_raw_sha_stamp_finalpath_binding(failure):
    native = object.__new__(catalog._Native)
    content = b"synthetic member"
    position, stamp_calls = 0, 0

    def stamp(handle, argument):
        nonlocal stamp_calls
        assert handle == 100
        stamp_calls += 1
        info = ctypes.cast(argument, ctypes.POINTER(catalog.FileInformation)).contents
        info.attributes = 0x400 if failure == "reparse" else 32
        info.volume, info.index_low, info.size_low = 1, 2, len(content)
        info.creation.low = 3
        info.write.low = 5 if failure == "write_stamp" and stamp_calls > 1 else 4
        return 1

    def final_path(handle, buffer, units, flags):
        assert handle == 100 and flags == 0 and units == 261
        value = "\\\\?\\" + (r"C:\Temp\foreign.exe" if failure == "redirect" else MEMBER)
        write_utf16(buffer, value)
        return len(value)

    def seek(handle, offset, result, mode):
        nonlocal position
        assert handle == 100 and offset == 0 and mode == 0
        position = 0
        return 1

    def read(handle, buffer, size, count_ptr, overlapped):
        nonlocal position
        assert handle == 100 and overlapped is None
        count = ctypes.cast(count_ptr, ctypes.POINTER(catalog.U32)).contents
        block = content[position:]
        if failure == "short_read":
            block = b""
        count.value = size + 1 if failure == "overread" else len(block)
        if block:
            ctypes.memmove(buffer, block, len(block))
        position += len(block)
        return failure != "read"

    native.kernel = SimpleNamespace(GetFileInformationByHandle=stamp, GetFinalPathNameByHandleW=final_path,
                                    SetFilePointerEx=seek, ReadFile=read)
    if failure:
        with pytest.raises(catalog.CatalogFailure) as caught:
            native.proof(100, MEMBER, time.monotonic() + (-1 if failure == "deadline" else 10))
        assert caught.value.code == {
            "redirect": "catalog.final_path", "reparse": "catalog.stamp", "write_stamp": "catalog.member_changed",
            "read": "catalog.read", "overread": "catalog.read", "short_read": "catalog.member_changed",
            "deadline": "catalog.deadline",
        }[failure]
    else:
        value = native.proof(100, MEMBER, time.monotonic() + 10)
        assert value["sha256"] == hashlib.sha256(content).hexdigest()
        assert value["final_path"] == MEMBER and value["stamp"]["bytes"] == len(content)


@pytest.mark.parametrize("failure", [None, "no_provider", "no_signer", "no_leaf", "small_struct", "empty_der", "oversized_der", "bad_name", "non_ms"])
def test_native_provider_leaf_exact_organization_and_bounded_der(failure):
    native = object.__new__(catalog._Native)
    encoded = ctypes.create_string_buffer(b"synthetic certificate")
    cert = catalog.Cert()
    cert.encoded, cert.length = ctypes.cast(encoded, catalog.PTR), len(encoded.value)
    if failure == "empty_der":
        cert.encoded = None
    if failure == "oversized_der":
        cert.length = 65537
    leaf = catalog.ProviderCert()
    leaf.size, leaf.cert = ctypes.sizeof(leaf), ctypes.pointer(cert)
    if failure == "small_struct":
        leaf.size = 1
    native.lib = SimpleNamespace(
        WTHelperProvDataFromStateData=lambda state: None if failure == "no_provider" else 1,
        WTHelperGetProvSignerFromChain=lambda *args: None if failure == "no_signer" else 2,
        WTHelperGetProvCertFromChain=lambda *args: None if failure == "no_leaf" else ctypes.pointer(leaf),
    )

    def name(cert_ptr, kind, flags, oid, buffer, units):
        assert kind == 3 and flags == 0 and ctypes.string_at(oid) == b"2.5.4.10"
        value = "Other Publisher" if failure == "non_ms" else "Microsoft Corporation"
        write_utf16(buffer, value)
        return 256 if failure == "bad_name" else len(value) + 1

    native.crypto = SimpleNamespace(CertGetNameStringW=name)
    if failure not in (None, "non_ms"):
        with pytest.raises(catalog.CatalogFailure) as caught:
            native.leaf(300)
        assert caught.value.code == ("catalog.organization" if failure == "bad_name" else "catalog.leaf")
    else:
        result = native.leaf(300)
        assert result["microsoft_leaf"] == (failure is None)
        assert result["leaf_sha256"] == LEAF


def test_native_context_subsystem_algorithm_and_explicit_catalog_release(monkeypatch):
    native = object.__new__(catalog._Native)
    events = []
    monkeypatch.setattr(ctypes, "set_last_error", lambda value: events.append(("set_error", value)), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 0, raising=False)

    def acquire(out, subsystem, algorithm, strong_policy, flags):
        assert bytes(subsystem) == bytes.fromhex("c3e650f7ee38d11185e500c04fc295ee")
        assert algorithm == "SHA256" and strong_policy is None and flags == 0
        ctypes.cast(out, ctypes.POINTER(catalog.PTR)).contents.value = 200
        return 1

    def enumerate_first(context, digest, size, flags, previous):
        assert context == 200 and size == 32 and flags == 0 and previous is None
        assert ctypes.string_at(digest, size) == b"H" * 32
        events.append(("enum_first",))
        return 300

    def query_catalog(handle, info_ptr, flags):
        info = ctypes.cast(info_ptr, ctypes.POINTER(catalog.CatalogInfo)).contents
        assert handle == 300 and info.size == 524 and flags == 0
        write_utf16(info.path, CATALOG)
        return 1

    native.lib = SimpleNamespace(CryptCATAdminAcquireContext2=acquire,
                                CryptCATAdminEnumCatalogFromHash=enumerate_first,
                                CryptCATCatalogInfoFromContext=query_catalog,
                                CryptCATAdminReleaseCatalogContext=lambda *args: events.append(("release_catalog", *args)) or 1,
                                CryptCATAdminReleaseContext=lambda *args: events.append(("release_context", *args)) or 1)
    context = native.acquire("SHA256")
    handle = native.first_catalog(context, b"H" * 32)
    assert native.catalog_path(handle) == CATALOG
    native.release_catalog(context, handle)
    native.release_context(context)
    assert events[-2:] == [("release_catalog", 200, 300, 0), ("release_context", 200, 0)]


@pytest.mark.parametrize("failure", ["open", "proof_member", "acquire", "hash", "enumerate", "catalog_path", "proof_catalog", "verify"])
def test_failed_parent_schema_stays_bounded_and_never_promotes(monkeypatch, failure):
    fake = FakeNative(fail="open_member" if failure == "open" else failure)
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake)
    receipt = {"trust": None, "evidence": caught.value.evidence}
    catalog.validate_result(receipt, MEMBER, SHA, WINDOWS, failed=True)


@pytest.mark.parametrize("member", BASELINE_MEMBERS)
def test_existing_os_baseline_image_catalog_binding_has_unchanged_native_requirements(monkeypatch, member):
    fake = FakeNative(member_path=member)
    result = invoke(monkeypatch, fake, path=member, program_files=PROGRAM_FILES)
    catalog.validate_result(result, member, SHA, WINDOWS, program_files=PROGRAM_FILES)
    assert result["trust"]["trusted"] and result["trust"]["microsoft_leaf"]
    assert result["evidence"]["member_before"] == result["evidence"]["member_after"]
    assert result["evidence"]["member_path"] == member
    assert result["evidence"]["attempts"][0]["catalog_path"] == CATALOG
    assert result["evidence"]["attempts"][0]["native_member_hash"] == (b"H" * 32).hex()
    assert result["evidence"]["cleanup"] == {"member_closed": True, "catalog_files_closed": 1,
                                             "catalogs_released": 1, "contexts_released": 1, "errors": []}
    assert not fake.live


def test_explorer_needs_only_actual_windows_root_and_old_system32_call_still_works(monkeypatch):
    explorer = WINDOWS + r"\Explorer.EXE"
    result = invoke(monkeypatch, FakeNative(member_path=explorer), path=explorer)
    catalog.validate_result(result, explorer, SHA, WINDOWS)
    result = invoke(monkeypatch, FakeNative())
    catalog.validate_result(result, MEMBER, SHA, WINDOWS)


@pytest.mark.parametrize("member", BASELINE_MEMBERS)
@pytest.mark.parametrize("failure", ["acquire", "hash", "enumerate", "catalog_path", "proof_catalog", "verify", "close_catalog", "release_catalog", "release_context", "close_member"])
def test_expanded_baseline_members_keep_bounded_native_failure_and_cleanup_receipts(monkeypatch, member, failure):
    fake = FakeNative(member_path=member, fail=failure)
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake, path=member, program_files=PROGRAM_FILES)
    catalog.validate_result({"trust": None, "evidence": caught.value.evidence}, member, SHA, WINDOWS,
                            failed=True, program_files=PROGRAM_FILES)
    assert caught.value.code in catalog.CODES
    assert len(caught.value.evidence["attempts"]) <= 2
    assert "private raw" not in str(caught.value)


@pytest.mark.parametrize("member", BASELINE_MEMBERS)
@pytest.mark.parametrize("condition,expected", [("publisher", "catalog.publisher"), ("member_changed", "catalog.member_changed"),
                                                ("catalog_changed", "catalog.catalog_changed"), ("missing", "catalog.missing")])
def test_extended_eligibility_never_substitutes_for_signer_or_file_binding(monkeypatch, member, condition, expected):
    fake = FakeNative(member_path=member, microsoft=condition != "publisher",
                      change="member" if condition == "member_changed" else "catalog" if condition == "catalog_changed" else None,
                      missing=("SHA256", "SHA1") if condition == "missing" else ())
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake, path=member, program_files=PROGRAM_FILES)
    assert caught.value.code == expected and not fake.live
    catalog.validate_result({"trust": None, "evidence": caught.value.evidence}, member, SHA, WINDOWS,
                            failed=True, program_files=PROGRAM_FILES)


@pytest.mark.parametrize("tail", [
    r"Microsoft.WindowsTerminalPreview_1.23.12811.0_x64__8wekyb3d8bbwe\WindowsTerminal.exe",
    r"Microsoft.WindowsTerminal_1.23.12811.0_x86__8wekyb3d8bbwe\WindowsTerminal.exe",
    r"Microsoft.WindowsTerminal_1.23.12811.0_x64__otherpublisher\WindowsTerminal.exe",
    r"Microsoft.WindowsTerminal_1.23.0_x64__8wekyb3d8bbwe\WindowsTerminal.exe",
    r"Microsoft.WindowsTerminal_1.23.12811.0.1_x64__8wekyb3d8bbwe\WindowsTerminal.exe",
    r"Microsoft.WindowsTerminal_65536.23.12811.0_x64__8wekyb3d8bbwe\WindowsTerminal.exe",
    r"Microsoft.WindowsTerminal_01.23.12811.0_x64__8wekyb3d8bbwe\WindowsTerminal.exe",
    r"Microsoft.WindowsTerminal_1.23.12811.0_x64__8wekyb3d8bbwe\other.exe",
    r"Microsoft.WindowsTerminal_1.23.12811.0_x64__8wekyb3d8bbwe\nested\OpenConsole.exe",
    r"Microsoft.WindowsTerminal_1.23.12811.0_x64__8wekyb3d8bbwe\..\WindowsTerminal.exe",
    r"Microsoft.WindowsTerminal_1.23.12811.0_x64__8wekyb3d8bbwe\OpenConsole.exe:stream",
])
def test_wrong_package_version_architecture_publisher_or_member_rejected_before_measurement(monkeypatch, tail):
    member = PROGRAM_FILES + "\\WindowsApps\\" + tail
    fake = FakeNative(member_path=member)
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake, path=member, program_files=PROGRAM_FILES)
    assert caught.value.code == "catalog.path" and not fake.events
    failed = {"trust": None, "evidence": caught.value.evidence}
    catalog.validate_result(failed, member, SHA, WINDOWS, failed=True, program_files=PROGRAM_FILES)
    assert failed["evidence"]["member_path"] is None and failed["evidence"]["attempts"] == []
    with pytest.raises(catalog.CatalogFailure):
        catalog.validate_result(failed, member, SHA, WINDOWS, program_files=PROGRAM_FILES)


@pytest.mark.parametrize("member,program_files", [
    (BASELINE_MEMBERS[1], None), (BASELINE_MEMBERS[1], r"D:\Native Programs"),
    (r"C:\Temp\Windows\Explorer.EXE", PROGRAM_FILES),
    (r"C:\Windows\Explorer.EXE.", PROGRAM_FILES),
    (r"C:\Windows\System32\synthetic.dll", PROGRAM_FILES),
    (r"C:\Windows\System32\nested\synthetic.exe", PROGRAM_FILES),
    (r"C:\Temp\WindowsApps\Microsoft.WindowsTerminal_1.23.12811.0_x64__8wekyb3d8bbwe\OpenConsole.exe", PROGRAM_FILES),
    (BASELINE_MEMBERS[2], r"\\server\programs"),
])
def test_actual_native_roots_must_be_supplied_without_guessing_or_temp_substitution(monkeypatch, member, program_files):
    fake = FakeNative(member_path=member)
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake, path=member, program_files=program_files)
    assert caught.value.code == "catalog.path" and not fake.events
    catalog.validate_result({"trust": None, "evidence": caught.value.evidence}, member, SHA, WINDOWS,
                            failed=True, program_files=program_files)


def test_pure_member_selector_accepts_measured_nondefault_native_roots_and_windows_case():
    windows, programs = r"Z:\Native Windows", r"D:\Native Programs"
    members = (windows + r"\Explorer.EXE", windows + r"\System32\synthetic.EXE",
               programs + r"\WindowsApps\Microsoft.WindowsTerminal_0.65535.0.1_x64__8wekyb3d8bbwe\WindowsTerminal.exe")
    for member in members:
        assert catalog._member_path(member, windows, programs) == member
        assert catalog._member_path(member.lower(), windows, programs) == member.lower()


@pytest.mark.parametrize("member", BASELINE_MEMBERS)
def test_native_extended_member_reparse_stops_without_open_and_retains_bounded_failure(monkeypatch, member):
    backend = object.__new__(catalog._Native)
    opened = []
    backend.kernel = SimpleNamespace(GetFileAttributesW=lambda path: 0x400 if path == member else 32,
                                    CreateFileW=lambda *args: opened.append(args) or 100)
    fake = FakeNative(member_path=member)
    fake.open_file = backend.open_file
    with pytest.raises(catalog.CatalogFailure) as caught:
        invoke(monkeypatch, fake, path=member, program_files=PROGRAM_FILES)
    assert caught.value.code == "catalog.reparse" and not opened
    catalog.validate_result({"trust": None, "evidence": caught.value.evidence}, member, SHA, WINDOWS,
                            failed=True, program_files=PROGRAM_FILES)


def test_missing_program_files_cannot_validate_measured_terminal_receipt(monkeypatch):
    member = BASELINE_MEMBERS[1]
    result = invoke(monkeypatch, FakeNative(member_path=member), path=member, program_files=PROGRAM_FILES)
    with pytest.raises(catalog.CatalogFailure) as caught:
        catalog.validate_result(result, member, SHA, WINDOWS)
    assert caught.value.code == "catalog.receipt"
    result["trust"] = None
    with pytest.raises(catalog.CatalogFailure):
        catalog.validate_result(result, member, SHA, WINDOWS, failed=True)
