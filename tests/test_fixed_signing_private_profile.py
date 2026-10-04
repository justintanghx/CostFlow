"""Actual pinned public leaf and RAM-only PFX profiles at the .NET boundary."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "scripts/fixed_signing_runtime/synthetic"
VALID_PFX = (
    "plain_cert",
    "encrypted_cert",
    "ksp_property",
    "legacy_csp_property",
    "iterations_10000",
    "explicit_false",
)


def run_profile(script, scratch):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell 7 required for actual .NET synthetic profiles")
    env = os.environ.copy()
    for name in (
        "COSTFLOW_SIGNING_LEAF_PFX_B64",
        "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD",
        "GH_TOKEN",
        "GITHUB_TOKEN",
    ):
        env.pop(name, None)
    for name, child in (
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_DATA_HOME", "data"),
    ):
        env[name] = str(scratch / child)
    result = subprocess.run(
        [
            pwsh,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(script),
            "-Helper",
            str(ROOT / "scripts/fixed_signing_runtime/Invoke-PreparedSigning.ps1"),
            "-OwnerHelper",
            str(FIXTURE / "owner-format.ps1"),
            "-Leaf",
            str(FIXTURE / "costflow_signer_leaf.public.cer"),
            "-Root",
            str(ROOT / "scripts/public/costflow_ca.cer"),
            "-LegacyLeafCheck",
            str(FIXTURE / "legacy-leaf-check.ps1"),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    return result


@pytest.fixture(scope="module")
def profile(tmp_path_factory):
    scratch = tmp_path_factory.mktemp("same-format-private-profile")
    result = run_profile(
        ROOT / "scripts/fixed_signing_runtime/Test-PrivateLeafProfile.ps1", scratch
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SYNTHETIC_ONLY" not in result.stdout + result.stderr
    assert len(result.stdout.encode()) <= 32768
    value = json.loads(result.stdout)
    (scratch / "public-result.json").write_text(result.stdout)
    return value


def test_standalone_matrix_failed_row_returns_exit_two_and_safe_public_result(tmp_path):
    source = (ROOT / "scripts/fixed_signing_runtime/Test-PrivateLeafProfile.ps1").read_text()
    marker = "    $matrixPassed=$rows.public_leaf_current.passed"
    assert source.count(marker) == 1
    probe = tmp_path / "synthetic-failed-row.ps1"
    probe.write_text(
        source.replace(
            marker, "    $rows.pfx_plain_cert.native_ram_blob_valid=$false\n" + marker, 1
        )
    )
    result = run_profile(probe, tmp_path)
    assert result.returncode == 2 and result.stderr == ""
    assert "SYNTHETIC_ONLY" not in result.stdout and len(result.stdout.encode()) <= 32768
    row = json.loads(result.stdout)
    assert row["passed"] is row["windows_synthetic_qualified"] is False
    assert row["rows"]["pfx_plain_cert"]["native_ram_blob_valid"] is False


def test_public_fixture_is_the_original_immutable_leaf_and_legacy_function():
    proof = json.loads((FIXTURE / "provenance.json").read_text())
    leaf = (FIXTURE / "costflow_signer_leaf.public.cer").read_bytes()
    assert len(leaf) == proof["public_leaf_bytes"] == 1396
    assert (
        hashlib.sha256(leaf).hexdigest()
        == proof["public_leaf_sha256"]
        == "7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e"
    )
    assert (
        hashlib.sha1(leaf).hexdigest().upper()
        == proof["public_leaf_sha1"]
        == "91BBE2E6D18AB05DBF80BC02DDE18C358D58E896"
    )
    assert (
        hashlib.sha256((FIXTURE / "legacy-leaf-check.ps1").read_bytes()).hexdigest()
        == proof["legacy_function_sha256"]
    )
    assert proof["contains_private_values"] is proof["trust_mutation"] is False


def test_exact_public_leaf_reproduces_legacy_conflict_and_passes_fixed_check(profile):
    rows = profile["rows"]
    assert rows["public_leaf_legacy"] == {
        "passed": False,
        "operation": "leaf-constraints",
        "reject_code": "LEAF_CONSTRAINTS_REJECTED",
    }
    assert rows["public_leaf_current"]["passed"] is True
    assert rows["leaf_same_shape"]["passed"] is rows["leaf_explicit_false"]["passed"] is True


@pytest.mark.parametrize(
    "kind",
    (
        "keycertsign",
        "no_digital",
        "no_usage",
        "ca_true",
        "malformed_constraints",
        "malformed_usage",
    ),
)
def test_leaf_rejects_ca_authority_missing_signing_or_malformed_constraints(profile, kind):
    assert profile["rows"]["leaf_" + kind] == {
        "passed": False,
        "operation": "leaf-constraints",
        "reject_code": "LEAF_CONSTRAINTS_REJECTED",
    }


@pytest.mark.parametrize("kind", ("constraints", "usage", "eku"))
def test_ambiguous_extension_views_fail_the_actual_count_guards(profile, kind):
    expected = "LEAF_EKU_REJECTED" if kind == "eku" else "LEAF_CONSTRAINTS_REJECTED"
    assert profile["rows"]["duplicate_" + kind]["passed"] is False
    assert profile["rows"]["duplicate_" + kind]["reject_code"] == expected


def test_expired_leaf_remains_rejected(profile):
    assert profile["rows"]["leaf_expired"] == {
        "passed": False,
        "operation": "leaf-validity",
        "reject_code": "LEAF_VALIDITY_REJECTED",
    }


def test_actual_native_chain_needs_trust_and_accepts_pinned_two_certificate_structure(profile):
    assert profile["rows"]["public_chain_custom_root"]["passed"] is True
    assert profile["rows"]["public_chain_missing_root"] == {
        "passed": False,
        "operation": "publisher-chain-build",
        "reject_code": "NATIVE_CHAIN_BUILD_REJECTED",
    }
    assert profile["rows"]["public_chain_wrong_root_pin"] == {
        "passed": False,
        "operation": "publisher-chain-binding",
        "reject_code": "PUBLISHER_CHAIN_BINDING_REJECTED",
    }
    assert profile["system_trust_qualified"] is profile["os_store_mutated"] is False


@pytest.mark.parametrize("name", VALID_PFX)
def test_actual_pbes2_leaf_only_profiles_reach_real_rsa_proof_and_blob(profile, name):
    row = profile["rows"]["pfx_" + name]
    assert (
        row["format_accepted"]
        is row["rsa_proof_passed"]
        is row["native_ram_blob_valid"]
        is row["buffers_cleared"]
        is True
    )
    assert row["encryption"] == "PBES2-AES256-CBC-PBKDF2-HMACSHA256" and row["mac"] == "SHA256"
    if profile["platform"] == "Windows":
        assert row["private_slice_passed"] is row["windows_ephemeral_software_ksp"] is True
        assert row["primary"] is None and row["provider"] == "RSACng"
    else:
        assert row["private_slice_passed"] is False and row["provider"] == "RSAOpenSsl"
        assert row["primary"]["operation"] == "rsa-provider"
        assert row["primary"]["reject_code"] == "RSA_PROVIDER_REJECTED"


@pytest.mark.parametrize(
    ("name", "operation", "code"),
    [
        ("root_included", "pfx-collection", "PFX_LEAF_ONLY_PRIVATE_KEY_REQUIRED"),
        ("no_key", "pfx-collection", "PFX_LEAF_ONLY_PRIVATE_KEY_REQUIRED"),
        ("keycertsign", "leaf-constraints", "LEAF_CONSTRAINTS_REJECTED"),
        ("no_digital", "leaf-constraints", "LEAF_CONSTRAINTS_REJECTED"),
        ("no_usage", "leaf-constraints", "LEAF_CONSTRAINTS_REJECTED"),
        ("ca_true", "leaf-constraints", "LEAF_CONSTRAINTS_REJECTED"),
        ("malformed_constraints", "leaf-constraints", "LEAF_CONSTRAINTS_REJECTED"),
        ("malformed_usage", "leaf-constraints", "LEAF_CONSTRAINTS_REJECTED"),
        ("corrupt_mac_integrity", "pfx-import", "PFX_IMPORT_REJECTED"),
        ("expired", "leaf-validity", "LEAF_VALIDITY_REJECTED"),
    ],
)
def test_same_format_negative_pfx_profiles_preserve_early_rejection(profile, name, operation, code):
    row = profile["rows"]["pfx_" + name]
    assert (
        row["private_slice_passed"]
        is row["rsa_proof_passed"]
        is row["native_ram_blob_valid"]
        is False
    )
    assert row["buffers_cleared"] is True
    assert row["primary"]["operation"] == operation and row["primary"]["reject_code"] == code
    if name == "corrupt_mac_integrity":
        assert row["format_accepted"] is row["mac_kdf_tampered"] is True


def test_no_real_private_material_or_platform_qualification_is_inferred(profile):
    assert profile["passed"] is True
    assert (
        profile["real_private_values_used"]
        is profile["real_key_qualified"]
        is profile["automatic_retry"]
        is False
    )
    assert (
        profile["actual_pfx_iterations_known"]
        is profile["actual_pfx_provider_attributes_known"]
        is False
    )
    script = (ROOT / "scripts/fixed_signing_runtime/Test-PrivateLeafProfile.ps1").read_text()
    assert (
        "X509Store" not in script
        and "Import-PfxCertificate" not in script
        and "Export-PfxCertificate" not in script
    )
    assert "-RequireWindows" in script and "SECRET_FREE_SYNTHETIC_PROCESS_REQUIRED" in script
