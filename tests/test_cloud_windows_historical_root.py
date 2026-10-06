"""Headless preparation contracts; never invoke PowerShell, Windows or trust APIs.

These lock the reviewed native bytes and inspect the authority/process/receipt
boundaries. They do not qualify PowerShell syntax, native Root mutation, consent,
installed Authenticode, DPAPI, functional upgrade or abrupt-loss cleanup.
"""

import hashlib
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
ROOT_SHA256 = "5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9"
ROOT_SHA1 = "87734B6EF04C407D3DC2E14906C8ECBEEAEB8EC4"
NATIVE_HASHES = {
    "CostFlowCurrentUserRoot.cs": "afcab80085ebffbaf316b05becb7179072ab761c59737a5af03d19fce050b0c9",
    "CostFlowPublicRootObserver.cs": "aa2f6547253a2c77e0497b4fe18818302fc7c3a434e2221810ccd1ab5bc10f2b",
    "CostFlowPublicRootConfirmation.cs": "a944fdd21bfa27a11e6c47655e150041812ad218ee7a60c0393c56b06a455c63",
}


def source(name):
    return (SCRIPTS / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name,digest", NATIVE_HASHES.items())
def test_reviewed_308e_native_classes_are_byte_identical(name, digest):
    assert hashlib.sha256((SCRIPTS / name).read_bytes()).hexdigest() == digest


def test_approval_remains_disabled_even_after_source_and_fixture_binding():
    value = json.loads(source("cloud_windows_historical_upgrade_approval.json"))
    assert value["schema"] == "costflow.historical_windows_upgrade_approval.v1"
    assert set(value) == {"schema", "enabled", "repository", "implementation", "inputs", "trust",
                          "limits", "zero_spend", "confirmation"}
    assert value["enabled"] is False
    assert value["zero_spend"] == {"approved": False, "evidence_sha256": ""}
    assert value["confirmation"]["approved"] is False
    assert set(value["implementation"]) == {"commit", "tree"}
    assert all(v == "" or re.fullmatch(r"[0-9a-f]{40}", v) for v in value["implementation"].values())
    assert set(value["inputs"]) == {"manifest_sha256", "baseline_manifest_sha256", "acquisition_sha256"}
    assert all(v == "" or re.fullmatch(r"[0-9a-f]{64}", v) for v in value["inputs"].values())


def test_approval_scope_has_no_online_or_release_authority():
    value = json.loads(source("cloud_windows_historical_upgrade_approval.json"))
    assert value["trust"] == {
        "mode": "disposable-current-user-root-historical-upgrade-v1", "root_sha256": ROOT_SHA256,
        "root_sha1": ROOT_SHA1, "repository": "justintanghx/CostFlow", "runner": "windows-2025",
        "location": "CurrentUser", "store": "Root", "max_jobs": 1, "max_attempts": 1,
        "remove_only_new_exact_context": True, "policy": "cache-only-no-revocation",
        "revocation_qualified": False, "timestamp_qualified": False, "public_release_allowed": False,
        "system_revocation_settings_changed": False,
    }
    assert value["limits"] == {"root_stage_seconds": 60, "functional_stage_seconds": 480,
                                "importer_total_seconds": 660, "observer_total_seconds": 680}
    assert value["confirmation"] == {
        "mode": "single-targeted-public-ca-yes-v1", "approved": False,
        "root_sha256": ROOT_SHA256, "root_sha1": ROOT_SHA1, "max_add_attempts": 1,
        "max_owned_delete_attempts": 1, "unknown_dialogs_stop": True, "preserve_windows_protection": True,
    }


def test_legacy_approval_and_targeted_decisions_remain_reviewed_bytes():
    text = source("PublicRootConfirmation.ps1")
    start = text.index("function Get-PublicRootConfirmationDecision")
    legacy = text[text.index("$trust=@{mode='disposable-current-user-root-v1'"):start]
    assert hashlib.sha256(legacy.encode()).hexdigest() == "16f5a2c8e6aa6c4073a27cb8a4da83f25f6914998d7deaf65a6969f3539fb26b"
    assert hashlib.sha256(text[start:].encode()).hexdigest() == "7da9c6ec4a27a6426bd850c9c947d9c9e776cb77673dca623d3bd56655c640d2"


def test_historical_authority_requires_typed_exact_scope_and_all_five_pins():
    text = source("PublicRootConfirmation.ps1").split("$trust=@{mode='disposable-current-user-root-v1'")[0]
    assert "$value[$section][$key].GetType() -ne $expected[$key].GetType()" in text
    assert "(($value[$section].Keys|Sort-Object) -join ',') -cne (($expected.Keys|Sort-Object) -join ',')" in text
    assert "$value.enabled -isnot [bool]" in text
    assert "$value.zero_spend.approved -isnot [bool]" in text
    for pin in ("FROZEN_SOURCE_SHA", "FROZEN_SOURCE_TREE", "FROZEN_MANIFEST_SHA256",
                "FROZEN_BASELINE_MANIFEST_SHA256", "FROZEN_ACQUISITION_SHA256"):
        assert "$env:" + pin in text
    for predicate in ("$event.created -isnot [bool]", "$event.before -cne ('0'*40)",
                      "$env:GITHUB_RUN_ATTEMPT -cne '1'", "$env:GITHUB_JOB -cne 'historical'",
                      "refs/heads/cloud/windows-native-upgrade-activation-20261004"):
        assert predicate in text


def test_one_run_history_and_clean_source_precede_store_acquisition():
    text = source("Invoke-CostFlowCurrentUserRoot.ps1")
    assert text.index("Immutable clean trust implementation required") < text.index("$owner.Acquire()")
    assert text.index("$history = Invoke-RestMethod") < text.index("$owner.Acquire()")
    assert "$history.total_count -ne 1 -or $runs.Count -ne 1" in text
    assert ".github/workflows/cloud-windows-native-upgrade.yml" in text
    assert "-TimeoutSec 30 -MaximumRedirection 0" in text
    assert text.index("$apiToken = $null; $headers = $null") < text.index("$body.Start()")
    assert text.index("$env:GITHUB_TOKEN = $null") < text.index("$owner.Acquire()")


def test_fixed_child_arguments_and_secret_stripped_environment():
    text = source("Invoke-CostFlowCurrentUserRoot.ps1")
    body = text[text.index("$start=[Diagnostics.ProcessStartInfo]::new()"):text.index("$historicalCompleted=$true")]
    assert "$start.FileName=$historicalPython; $start.UseShellExecute=$false" in body
    assert "$start.Environment.Clear()" in body
    for forbidden in ("GITHUB_TOKEN", "COSTFLOW_SIGNING", "PYTHONPATH", "PYTHONHOME", "QT_QPA_PLATFORM"):
        assert forbidden not in body
    for required in ("'-I','-B'", "'cloud_windows_historical_diagnostic.py'", "'--native-trust-required'",
                     "'--observe-preexisting-paging-notice'", "'--apply'", "'--confirm'",
                     "RUN ONE HISTORICAL COSTFLOW WINDOWS INFRASTRUCTURE DIAGNOSTIC"):
        assert required in body
    for fixed in ("costflow-historical-input", "costflow-historical-assets", "costflow-historical-diagnostic",
                  "costflow-historical-venv", "Scripts/python.exe"):
        assert fixed in text
    assert text.index("$owner.Acquire()") < text.index("$body.Start()") < text.index("$owner.Cleanup()")


def test_bound_manifest_preflight_precedes_native_mutation():
    text = source("Invoke-CostFlowCurrentUserRoot.ps1")
    for member in ("freeze.json", "baseline-freeze.json", "acquisition.json"):
        assert text.index(member) < text.index("$owner.Acquire()")
    assert "$item.Length -gt 65536 -or (Hash-PublicFile $row.path) -cne $row.hash" in text
    assert "Fresh historical output required" in text


def test_historical_time_budget_does_not_reuse_short_rehearsal_abort():
    text = source("Invoke-BoundedPublicRootRehearsal.ps1")
    assert "[int]$TotalSeconds=180" in text  # Retained Rehearse default.
    assert "$stage -ceq 'functional upgrade begin'){480}else{$StageSeconds}" in text
    assert "-StageSeconds 60 -TotalSeconds 660 -HistoricalUpgrade $true" in text
    assert "$observerSeconds=$(if($historical){680}else{220})" in source("Observe-PublicRootDialog.ps1")
    assert "$Child.Kill($true)" in text
    assert "abrupt_termination_proved=$false" in text


def test_body_failure_can_emit_owned_cleanup_without_claiming_success():
    text = source("Invoke-CostFlowCurrentUserRoot.ps1")
    assert "if($coreExit -ne 0) {throw 'Historical upgrade body failed'}" in text
    finally_text = text[text.index("if($historicalStarted -and -not $historicalCompleted)"):]
    assert finally_text.index("functional upgrade complete") < finally_text.index("Public root owned cleanup: ")
    assert finally_text.index("Public root owned cleanup: ") < finally_text.index("$owner.Cleanup()")
    supervisor = source("Invoke-BoundedPublicRootRehearsal.ps1")
    assert "if($functionalStarted){throw 'PUBLIC_FUNCTIONAL_STAGE_REPEATED'}" in supervisor
    assert "if(-not $functionalStarted -or $functionalCompleted)" in supervisor
    assert "$ownedStages+=@('functional upgrade complete')" in supervisor


def test_only_supervisor_can_seal_combined_qualification_after_observer():
    importer = source("Invoke-CostFlowCurrentUserRoot.ps1")
    supervisor = source("Invoke-BoundedPublicRootRehearsal.ps1")
    assert "combined_functional_upgrade_qualified=$true" not in importer
    assert "combined_functional_upgrade_qualified=$false" in importer
    assert "combined_functional_upgrade_qualified=$false" in supervisor
    assert supervisor.count("$receipt.combined_functional_upgrade_qualified=$true") == 1
    final = supervisor[supervisor.index("if($ownedDiagnosticDirectory) {"):]
    assert final.index("$observation.completed -ne $true") < final.index("try {Seal-HistoricalCombinedResult}")
    assert final.index("try {Seal-HistoricalCombinedResult}") < final.index("Write-PublicRootDiagnosticZip $diagnosticDirectory")
    assert "catch {$passed=$false;$supervisor.combined_functional_readback_failed=$true}" in final


def test_seal_requires_exact_body_source_native_success_and_all_ten_pe_rows():
    text = source("Invoke-BoundedPublicRootRehearsal.ps1")
    seal = text[text.index("function Seal-HistoricalCombinedResult"):text.index("function Write-PublicRootDiagnosticZip")]
    for predicate in ("$item.Length -gt 1048576", "$body.source.commit -cne $env:FROZEN_SOURCE_SHA",
                      "$body.source.tree -cne $env:FROZEN_SOURCE_TREE", "$body.native_functional_body_passed $true",
                      "pending-supervisor", "historical-244-to-246-inplace", "'2.4.4','2.4.6'",
                      "'setup','image','updater'", "'baseline_installed_native_trust','upgrade_installed_native_trust'",
                      "'image','updater'", "Assert-HistoricalNativeAssessment", "source.after",
                      "all_baseline_owned_objects_exited", "profile_reseeded $false", "handle_closed $true"):
        assert predicate in seal
    native = text[text.index("function Assert-HistoricalNativeAssessment"):text.index("function Seal-HistoricalCombinedResult")]
    for predicate in ("0x00000000", "windows-authenticode-policy", "cache-only-no-revocation",
                      "not-separately-qualified", ".trusted $true", ".state_closed $true"):
        assert predicate in native


def test_receipts_and_archives_stay_bounded_and_public_only():
    text = source("Invoke-BoundedPublicRootRehearsal.ps1")
    assert "$stream.Length -gt 131072" in text
    assert "'costflow-root-rehearsal.json'=$ResultPath" in text
    assert "functional_body_receipt_sha256=" in text
    assert "functional_source=@{commit=$env:FROZEN_SOURCE_SHA;tree=$env:FROZEN_SOURCE_TREE}" in text
    assert "release_qualified=$false" in text
    assert "formal_qualification=$false" in text
    assert "revocation_qualified=$false" in text and "timestamp_qualified=$false" in text
