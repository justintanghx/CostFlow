"""Run the actual C# owner with fake APIs; never touch keys/certificate stores."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CASES = (
    "success", "key_collision", "key_collision_handle", "key_failure", "key_failure_handle",
    "key_success_null", "key_partial_throw", "policy_failure", "policy_cancellation",
    "finalize_failure", "finalize_cancellation", "after_import_cancellation", "borrow_failure",
    "store_collision", "store_collision_handle", "store_failure", "store_failure_handle",
    "store_partial_failure", "store_partial_throw", "store_success_null", "after_add_cancellation",
    "identity_failure", "certificate_delete_failure", "certificate_delete_throw",
    "key_delete_failure", "key_delete_throw", "key_free_throw", "repeat_acquisition",
    "abrupt_cancellation", "powershell_stop_after_import", "powershell_stop_after_add",
    "existing_file_collision", "repeated_file_write",
    "blob_failure", "blob_cancellation", "key_free_failure", "provider_free_failure",
    "provider_free_throw", "borrow_unfinalized", "add_unfinalized",
    "rsa_blob_format", "rsa_blob_bounds", "rsa_parameter_clear_success", "rsa_parameter_clear_failure",
    "native_collision_unexpected_success_stopped", "native_collision_expected_rejection_preserves_fixture",
    "actual_private_buffers_clear_success", "actual_private_buffers_clear_dispose_failure",
    "provider_failure_collision", "missing_create_collision", "inconsistent_create_success",
    "native_collision_provider_error_rejected", "native_collision_missing_create_rejected",
)


@pytest.fixture(scope="module")
def ownership_results(tmp_path_factory):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell 7 required for offline production-owner compilation/test")
    scratch = tmp_path_factory.mktemp("signing-ownership")
    env = os.environ.copy()
    # Never pass any inherited signing secret to even the offline test process.
    for name in ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD"):
        env.pop(name, None)
    for name, child in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data")):
        env[name] = str(scratch / child)
    result = subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
        str(ROOT / "tests/prepared_signing_ownership.ps1"), "-Helper",
        str(ROOT / "scripts/Invoke-PreparedSigning.ps1"), "-Scratch", str(scratch)],
        text=True, capture_output=True, timeout=60, env=env, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    rows = json.loads(result.stdout)
    assert set(rows) == set(CASES)
    return rows


@pytest.mark.parametrize("case", CASES)
def test_production_owner_preserves_foreign_material_and_never_certifies_unknown_cleanup(ownership_results, case):
    assert ownership_results[case] is True
