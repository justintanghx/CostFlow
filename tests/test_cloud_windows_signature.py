"""Synthetic parser/policy contracts; no keys, signing, native calls, or certificates."""

import ctypes
import hashlib
import json
import struct
from types import SimpleNamespace

import pytest

from scripts import cloud_windows_signature as signature


def pe_fixture(tmp_path, *, magic=0x20B, payload=None, padding_in_length=False):
    payload = b"\x30\x03abc" if payload is None else payload  # Not an actual signed CMS message.
    data = bytearray(512)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 64)
    data[64:68] = b"PE\0\0"
    struct.pack_into("<H", data, 70, 1)
    struct.pack_into("<H", data, 84, 240)
    struct.pack_into("<H", data, 88, magic)
    directories = 112 if magic == 0x20B else 96
    struct.pack_into("<I", data, 88 + directories - 4, 16)
    unpadded = 8 + len(payload)
    table_bytes = (unpadded + 7) & ~7
    struct.pack_into("<II", data, 88 + directories + 32, 512, table_bytes)
    length = table_bytes if padding_in_length else unpadded
    data += struct.pack("<IHH", length, 0x200, 2) + payload + b"\0" * (table_bytes - unpadded)
    path = tmp_path / "synthetic.exe"
    path.write_bytes(data)
    return path, payload


def identity(path):
    return {"expected_bytes": path.stat().st_size,
            "expected_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


@pytest.mark.parametrize("magic", [0x10B, 0x20B])
def test_extracts_bounded_single_embedded_message_without_asserting_signature(tmp_path, magic):
    path, payload = pe_fixture(tmp_path, magic=magic)
    assert signature._cms_payload(path) == payload


@pytest.mark.parametrize("content_bytes", range(1, 9))
@pytest.mark.parametrize("padding_in_length", [False, True])
def test_exact_der_with_each_required_quadword_padding_count(tmp_path, content_bytes, padding_in_length):
    payload = b"\x30" + bytes([content_bytes]) + b"x" * content_bytes
    path, _ = pe_fixture(tmp_path, payload=payload, padding_in_length=padding_in_length)
    assert signature._cms_payload(path) == payload


def test_observed_8315_der_in_8328_finalized_record_geometry(tmp_path):
    # Synthetic bytes reproduce run37063618553's numeric PE layout, not its CMS/signature.
    payload = b"\x30\x82" + (8311).to_bytes(2, "big") + b"x" * 8311
    data = bytearray(32185808)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 264)
    data[264:268] = b"PE\0\0"
    struct.pack_into("<H", data, 270, 7)
    struct.pack_into("<H", data, 284, 240)
    struct.pack_into("<H", data, 288, 0x20B)
    struct.pack_into("<I", data, 396, 16)
    struct.pack_into("<II", data, 432, 32185808, 8328)
    data += struct.pack("<IHH", 8328, 0x200, 2) + payload + b"\0" * 5
    assert len(data) == 32194136
    path = tmp_path / "observed-layout-synthetic.exe"
    path.write_bytes(data)
    assert signature._cms_payload(path) == payload


@pytest.mark.parametrize("mutation", ["nonzero", "extra-quadword", "partial-padding", "second-der", "truncated"])
def test_der_padding_never_accepts_ambiguous_extra_or_truncated_bytes(tmp_path, mutation):
    path, _ = pe_fixture(tmp_path, padding_in_length=True)
    data = bytearray(path.read_bytes())
    if mutation == "nonzero":
        data[-1] = 1
    elif mutation == "extra-quadword":
        data += b"\0" * 8
        struct.pack_into("<I", data, 236, 24)
        struct.pack_into("<I", data, 512, 24)
    elif mutation == "partial-padding":
        struct.pack_into("<I", data, 512, 14)
    elif mutation == "second-der":
        data[-3:] = b"\x30\x01X"
    else:
        data[521] = 8  # DER claims more bytes than its bounded certificate record.
    path.write_bytes(data)
    with pytest.raises(signature.SignatureFormatError, match="envelope length") as caught:
        signature._cms_payload(path)
    assert caught.value.code == "cms.der_length_mismatch"


@pytest.mark.parametrize("offset,replacement", [
    (0, b"ZZ"), (60, struct.pack("<I", 0)), (64, b"bad!"),
    (70, struct.pack("<H", 97)), (84, struct.pack("<H", 100)),
    (88, struct.pack("<H", 0)), (196, struct.pack("<I", 4)),
    (232, struct.pack("<I", 513)), (236, struct.pack("<I", 1024 * 1024 + 1)),
    (512, struct.pack("<I", 33)), (516, struct.pack("<H", 0)),
    (518, struct.pack("<H", 1)), (520, b"\x31"), (521, b"\x80"), (527, b"X"),
])
def test_rejects_malformed_or_unsupported_embedded_structures(tmp_path, offset, replacement):
    path, _ = pe_fixture(tmp_path)
    data = bytearray(path.read_bytes())
    data[offset:offset + len(replacement)] = replacement
    path.write_bytes(data)
    with pytest.raises(RuntimeError):
        signature._cms_payload(path)


@pytest.mark.parametrize("mutation", ["hash", "bytes", "bool", "over-cap", "symlink"])
def test_frozen_file_validation_precedes_native_or_subprocess_calls(tmp_path, monkeypatch, mutation):
    path, _ = pe_fixture(tmp_path)
    bounds = identity(path)
    if mutation == "hash":
        bounds["expected_sha256"] = "0" * 64
    elif mutation == "bytes":
        bounds["expected_bytes"] += 1
    elif mutation == "bool":
        bounds["expected_bytes"] = True
    elif mutation == "over-cap":
        bounds["expected_bytes"] = signature.MAX_FILE_BYTES + 1
    else:
        alias = tmp_path / "alias.exe"
        alias.symlink_to(path)
        path = alias
    monkeypatch.setattr(signature, "_native_trust", lambda *_: pytest.fail("native called"))
    monkeypatch.setattr(signature.subprocess, "run", lambda *_: pytest.fail("child called"))
    with pytest.raises(RuntimeError, match="exact frozen"):
        signature.inspect(path, **bounds)


def test_non_windows_does_not_attempt_any_native_inspection(tmp_path, monkeypatch):
    path, _ = pe_fixture(tmp_path)
    monkeypatch.setattr(signature.platform, "system", lambda: "Linux")
    monkeypatch.setattr(signature, "_native_trust", lambda *_: pytest.fail("native called"))
    with pytest.raises(RuntimeError, match="native execution unavailable"):
        signature.inspect(path, **identity(path))


def assessment(**changes):
    return {"cms_signature": True, "signer_thumbprint": signature.SIGNER,
            "code_signing_eku": True, "custom_chain": "valid-current-time-no-revocation", **changes}


@pytest.mark.parametrize("native_trusted", [True, False])
def test_custom_cms_chain_never_qualifies_pe_or_replaces_native_gate(tmp_path, monkeypatch, native_trusted):
    path, _ = pe_fixture(tmp_path)
    monkeypatch.setattr(signature.platform, "system", lambda: "Windows")
    monkeypatch.setattr(signature, "_native_trust", lambda _: {"trusted": native_trusted})
    monkeypatch.setattr(signature, "_cms_assessment", lambda _: assessment())
    monkeypatch.setattr(signature, "_self_signature", lambda *_: True)
    result = signature.inspect(path, **identity(path))
    assert result["native_os_trust"]["trusted"] is native_trusted
    assert result["process_local"]["cms_signature"] is True
    assert result["process_local"]["self_signature"] is True
    assert result["process_local"]["qualified"] is False
    assert result["process_local"]["pe_image_binding"] == "unsupported-not-verified"
    assert result["process_local"]["timestamp_policy"] == "not-qualified"
    assert result["native_acceptance_gate_replaced"] is False
    assert result["trust_store_changed"] is False
    assert result["private_key_used"] is False
    assert "abc" not in json.dumps(result)


def test_wrong_publisher_is_distinct_from_valid_cms(tmp_path, monkeypatch):
    path, _ = pe_fixture(tmp_path)
    monkeypatch.setattr(signature.platform, "system", lambda: "Windows")
    monkeypatch.setattr(signature, "_native_trust", lambda _: {"trusted": False})
    monkeypatch.setattr(signature, "_cms_assessment", lambda _: assessment(signer_thumbprint="A" * 40))
    monkeypatch.setattr(signature, "_self_signature", lambda *_: pytest.fail("wrong publisher assessed"))
    result = signature.inspect(path, **identity(path))
    assert result["process_local"]["cms_signature"] is True
    assert result["process_local"]["pinned_publisher"] is False
    assert result["process_local"]["self_signature"] is False


def test_inspection_rechecks_original_bytes(tmp_path, monkeypatch):
    path, _ = pe_fixture(tmp_path)
    monkeypatch.setattr(signature.platform, "system", lambda: "Windows")
    monkeypatch.setattr(signature, "_native_trust", lambda _: {"trusted": True})

    def changed(_):
        path.write_bytes(path.read_bytes() + b"changed")
        return assessment()

    monkeypatch.setattr(signature, "_cms_assessment", changed)
    monkeypatch.setattr(signature, "_self_signature", lambda *_: True)
    with pytest.raises(RuntimeError, match="exact frozen"):
        signature.inspect(path, **identity(path))


def test_child_excludes_tokens_and_uses_stdin_not_command_interpolation(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "never-in-child")
    monkeypatch.setenv("SECRET_OTHER", "never-in-child")
    monkeypatch.setenv("PATH", "existing-path")
    monkeypatch.setattr(signature.shutil, "which", lambda *_, **__: "pwsh")

    def child(args, **kwargs):
        assert args == ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", signature.ASSESS_CMS]
        assert "GITHUB_TOKEN" not in kwargs["env"]
        assert "SECRET_OTHER" not in kwargs["env"]
        assert kwargs["env"]["PATH"] == "existing-path"
        assert kwargs["timeout"] == 30
        assert json.loads(kwargs["stdin"].read())["cms"] == "MHN5bnRoZXRpYw=="
        kwargs["stdout"].write(json.dumps(assessment()).encode())
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(signature.subprocess, "run", child)
    assert signature._cms_assessment(b"0synthetic") == assessment()


@pytest.mark.parametrize("output,code", [
    ("certificate-body-or-token", 1), ("not json", 0), ("x" * 4097, 0),
    (json.dumps(assessment(extra="certificate-body")), 0),
    (json.dumps(assessment(cms_signature=1)), 0),
    (json.dumps(assessment(signer_thumbprint="certificate-body")), 0),
    (json.dumps(assessment(custom_chain="certificate-body")), 0),
    (json.dumps(assessment(custom_chain=["certificate-body"])), 0),
])
def test_invalid_child_output_never_exposes_raw_body(monkeypatch, output, code):
    monkeypatch.setattr(signature.shutil, "which", lambda *_, **__: "pwsh")

    def child(*_, **kwargs):
        kwargs["stdout"].write(output.encode())
        return SimpleNamespace(returncode=code)

    monkeypatch.setattr(signature.subprocess, "run", child)
    with pytest.raises(RuntimeError) as error:
        signature._cms_assessment(b"synthetic")
    assert "certificate-body" not in str(error.value)
    assert "token" not in str(error.value)


@pytest.mark.parametrize("status", [0, 1, -2146762487, -2146869232])
def test_native_uses_system_dll_zero_only_success_and_closes_every_state(monkeypatch, status):
    calls = []

    class Verify:
        def __call__(self, hwnd, action, data):
            value = data._obj
            calls.append((value.action, value.flags, value.ui, value.choice, value.revocation))
            assert hwnd.value == ctypes.c_void_p(-1).value
            return status if value.action == 1 else 0

    verify = Verify()

    def dll(name, **kwargs):
        assert name == "wintrust.dll" and kwargs == {"winmode": 0x800}
        return SimpleNamespace(WinVerifyTrust=verify)

    monkeypatch.setattr(signature.ctypes, "WinDLL", dll, raising=False)
    result = signature._native_trust("frozen.exe")
    assert calls == [(1, 0x1010, 2, 1, 0), (2, 0x1010, 2, 1, 0)]
    assert verify.restype == ctypes.c_int32
    assert result["trusted"] is (status == 0)
    assert result["status"] == f"0x{status & 0xffffffff:08x}"
    assert result["state_closed"] is True
    assert result["acceptance_gate"] == "not-evaluated"
    assert result["policy"] == "cache-only-no-revocation"


def test_native_closes_state_even_when_verification_raises(monkeypatch):
    actions = []

    class Verify:
        def __call__(self, _, __, data):
            actions.append(data._obj.action)
            if data._obj.action == 1:
                raise OSError("synthetic native failure")
            return 0

    monkeypatch.setattr(signature.ctypes, "WinDLL", lambda *_, **__: SimpleNamespace(WinVerifyTrust=Verify()), raising=False)
    with pytest.raises(OSError):
        signature._native_trust("frozen.exe")
    assert actions == [1, 2]


def test_process_local_chain_policy_is_explicit_and_store_free():
    code = signature.ASSESS_CMS
    for required in ("CustomRootTrust", "CustomTrustStore.Add($cert)", "DisableCertificateDownloads = $true",
                     "X509RevocationMode]::NoCheck", "X509VerificationFlags]::NoFlag", "CheckSignature($true)",
                     "1.3.6.1.5.5.7.3.3", "1.3.6.1.4.1.311.2.1.4", "unsupported-non-self-issued-anchor"):
        assert required in code
    for forbidden in ("X509Store", "Import-Certificate", "Export-", "Get-AuthenticodeSignature", "PrivateKey"):
        assert forbidden not in code


def test_self_signature_requires_one_matching_self_issued_certificate(monkeypatch):
    from cryptography.hazmat.primitives.serialization import pkcs7

    checked = []
    cert = SimpleNamespace(issuer="same", subject="same", fingerprint=lambda _: bytes.fromhex(signature.SIGNER),
                           verify_directly_issued_by=lambda issuer: checked.append(issuer))
    monkeypatch.setattr(pkcs7, "load_der_pkcs7_certificates", lambda _: [cert])
    assert signature._self_signature(b"synthetic", signature.SIGNER) is True
    assert checked == [cert]
    cert.subject = "different"
    assert signature._self_signature(b"synthetic", signature.SIGNER) is False
    cert.subject = "same"
    monkeypatch.setattr(pkcs7, "load_der_pkcs7_certificates", lambda _: [cert, cert])
    assert signature._self_signature(b"synthetic", signature.SIGNER) is False


def test_invalid_self_signature_cannot_be_accepted(monkeypatch):
    from cryptography.hazmat.primitives.serialization import pkcs7

    def invalid():
        raise ValueError("private detail not emitted")

    monkeypatch.setattr(pkcs7, "load_der_pkcs7_certificates", lambda _: invalid())
    assert signature._self_signature(b"synthetic", signature.SIGNER) is False
