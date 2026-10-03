"""Offline approval/disabled-workflow contracts and compiler checks, no crypto."""
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import release_signing_preflight as signing

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "scripts/Invoke-SigningNativeRehearsal.ps1"


@pytest.fixture
def bound_approval(tmp_path):
    approval = json.loads((ROOT / "scripts/cloud_signing_native_approval.json").read_text())
    approval["enabled"] = True
    approval["implementation"] = {"commit": "1" * 40, "tree": "2" * 40}
    approval["phases"] = dict.fromkeys(("control_flow", "process_local", "persisted"), True)
    approval["zero_spend"] = {"approved": True, "evidence_sha256": "3" * 64}
    for name in signing.NATIVE_REHEARSAL_FILES:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"OFFLINE public source fixture: " + name.encode())
        approval["files"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
    context = {
        "repository": signing.REPOSITORY, "event": "push", "actor": "justintanghx",
        "triggering_actor": "justintanghx", "attempt": 1, "job": "native_ownership_rehearsal",
        "ref": "refs/heads/cloud/signing-native-ownership-activation-v4", "workflow_sha": "4" * 40,
        "activation_sha": "4" * 40, "hosted": "github-hosted", "os": "Windows",
        "push": {"created": True, "deleted": False, "forced": False, "before": "0" * 40, "after": "4" * 40},
        "implementation": copy.deepcopy(approval["implementation"]),
    }
    return approval, context, tmp_path


def test_consistency_does_not_authenticate_spend_or_qualify_signing(bound_approval):
    result = signing.verify_native_rehearsal(*bound_approval)
    assert result["native_rehearsal_approval_consistent"] is True
    assert result["external_spend_evidence_authenticated"] is False
    for name, value in signing._disabled().items():
        assert result[name] is value


@pytest.mark.parametrize(("name", "value"), [
    ("enabled", False), ("enabled", 1), ("repository", "owner/signing"), ("owner", "someone"),
    ("job", "sign"), ("runner", "windows-latest"), ("runner", "self-hosted"),
    ("max_minutes", 16), ("max_minutes", True), ("schema", "costflow.signing_approval.v1"),
    ("implementation", {"commit": "1" * 40, "tree": ""}), ("implementation", {}),
    ("files", {}), ("phases", {"control_flow": True, "process_local": True, "persisted": False}),
    ("phases", {"control_flow": True, "process_local": True, "persisted": 1}),
    ("zero_spend", {"approved": False, "evidence_sha256": "3" * 64}),
    ("zero_spend", {"approved": True, "evidence_sha256": ""}),
    ("zero_spend", {"approved": True, "evidence_sha256": "3" * 64, "extra": True}),
])
def test_approval_requires_exact_bounded_action(bound_approval, name, value):
    approval, context, root = bound_approval
    approval[name] = value
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


@pytest.mark.parametrize(("name", "value"), [
    ("repository", "attacker/CostFlow"), ("event", "pull_request"), ("event", "workflow_dispatch"),
    ("actor", "someone"), ("triggering_actor", "someone"), ("attempt", 2), ("attempt", True),
    ("job", "other"), ("ref", "refs/heads/main"), ("workflow_sha", "5" * 40),
    ("activation_sha", "5" * 40), ("workflow_sha", ""), ("hosted", "self-hosted"),
    ("os", "Linux"), ("implementation", {"commit": "5" * 40, "tree": "2" * 40}),
])
def test_context_rejects_local_untrusted_rerun_or_unapproved_code(bound_approval, name, value):
    approval, context, root = bound_approval
    context[name] = value
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


@pytest.mark.parametrize(("name", "value"), [
    ("created", False), ("created", 1), ("deleted", True), ("deleted", 0),
    ("forced", True), ("forced", 0), ("before", "1" * 40), ("before", ""),
    ("after", "5" * 40), ("after", ""),
])
def test_activation_accepts_only_first_nonforce_branch_push(bound_approval, name, value):
    approval, context, root = bound_approval
    context["push"][name] = value
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


@pytest.mark.parametrize(("name", "value"), [
    ("event", "workflow_dispatch"), ("ref", "refs/heads/main"), ("new_branch_only", False),
    ("max_runs", 2), ("max_runs", True), ("max_attempts", 2),
    ("allow_ref_recreation", True), ("main_change", True),
])
def test_owner_scope_forbids_main_changes_repeat_runs_and_ref_recreation(bound_approval, name, value):
    approval, context, root = bound_approval
    approval["activation"][name] = value
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


@pytest.mark.parametrize("ref", ["refs/heads/prep/signing-native-rehearsal",
                                "refs/heads/prep/signing-native-activation-packet",
                                "refs/heads/prep/signing-native-activation-v2",
                                "refs/heads/prep/signing-native-activation-v3",
                                "refs/heads/cloud/signing-native-ownership-activation-v2",
                                "refs/heads/cloud/signing-native-ownership-activation-v3",
                                "refs/heads/cloud/signing-native-ownership-activation", "refs/tags/test"])
def test_ordinary_prep_refs_and_tags_never_authorize_native_mutation(bound_approval, ref):
    approval, context, root = bound_approval
    context["ref"] = ref
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


@pytest.mark.parametrize(("name", "value"), [
    ("provider", "hardware"), ("store", "LocalMachine/Root"), ("rsa_bits", 4096),
    ("validity_hours", 2), ("validity_hours", True), ("max_simultaneous_named_keys", 3),
    ("max_simultaneous_my_leaves", 3), ("containers", ["user-existing-key"]),
    ("leaves", ["CN=CostFlow Code Signing"]), ("cleanup", "lookup deletion"),
])
def test_exact_test_objects_and_cleanup_scope(bound_approval, name, value):
    approval, context, root = bound_approval
    approval["objects"][name] = value
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


@pytest.mark.parametrize("name", sorted(signing.NATIVE_REHEARSAL_FILES))
def test_every_executable_source_is_hash_bound(bound_approval, name):
    approval, context, root = bound_approval
    (root / name).write_bytes(b"changed public source")
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


def test_link_source_and_extra_unapproved_file_rejected(bound_approval):
    approval, context, root = bound_approval
    name = "scripts/Invoke-SigningNativeRehearsal.ps1"
    path = root / name
    target = root / "public-reference.txt"
    path.rename(target)
    path.symlink_to(target)
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)
    approval["files"]["scripts/other.ps1"] = "1" * 64
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


def test_cli_consistency_readback_and_disabled_template(bound_approval, capsys):
    approval, context, root = bound_approval
    approval_path, context_path = root / "approval.json", root / "context.json"
    approval_path.write_text(json.dumps(approval))
    context_path.write_text(json.dumps(context))
    args = ["native-rehearsal", "--approval", str(approval_path), "--approval-sha256",
            signing._sha256(approval_path), "--context", str(context_path), "--artifact-root", str(root)]
    assert signing.main(args) == 0
    assert json.loads(capsys.readouterr().out)["native_verification_performed"] is False
    approval_path.write_text((ROOT / "scripts/cloud_signing_native_approval.json").read_text())
    args[4] = signing._sha256(approval_path)
    assert signing.main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["native_verification_performed"] is False
    assert result["signing_allowed"] is False


def test_duplicate_and_malformed_approval_fail_closed(bound_approval, capsys):
    _, context, root = bound_approval
    approval_path, context_path = root / "approval.json", root / "context.json"
    context_path.write_text(json.dumps(context))
    for raw in ('{"enabled":true,"enabled":false}', '{"implementation":null}', '{broken'):
        approval_path.write_text(raw)
        assert signing.main(["native-rehearsal", "--approval", str(approval_path), "--approval-sha256",
            signing._sha256(approval_path), "--context", str(context_path), "--artifact-root", str(root)]) == 2
        assert json.loads(capsys.readouterr().out)["native_verification_performed"] is False


def native_cli_inputs(bound_approval):
    approval, context, root = bound_approval
    path = root / "authorization/scripts/cloud_signing_native_approval.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(approval), encoding="utf-8")
    context_path = root / "context.json"
    context_path.write_text(json.dumps(context), encoding="utf-8")
    return path, context_path, ["native-rehearsal", "--approval", str(path), "--approval-sha256",
        signing._sha256(path), "--context", str(context_path), "--artifact-root", str(root)]


@pytest.mark.parametrize(("field", "value", "code"), [
    ("implementation", None, "NATIVE_IMPLEMENTATION_FIELDS"),
    ("implementation", ["commit", "tree"], "NATIVE_IMPLEMENTATION_FIELDS"),
    ("files", None, "NATIVE_SOURCE_FIELDS"),
    ("files", sorted(signing.NATIVE_REHEARSAL_FILES), "NATIVE_SOURCE_FIELDS"),
    ("zero_spend", None, "NATIVE_ZERO_SPEND_FIELDS"),
    ("zero_spend", ["approved", "evidence_sha256"], "NATIVE_ZERO_SPEND_FIELDS"),
    ("activation", None, "NATIVE_ACTIVATION_FIELDS"),
    ("objects", None, "NATIVE_OBJECTS"), ("phases", None, "NATIVE_PHASES"),
    ("enabled", 1, "NATIVE_APPROVAL_ENABLED"), ("max_minutes", 15.0, "NATIVE_APPROVAL_MAX_MINUTES"),
])
def test_nested_shapes_and_scalar_types_have_fixed_predicate_codes(bound_approval, field, value, code):
    approval, context, root = bound_approval
    approval[field] = value
    with pytest.raises(signing.PreparationError) as rejected:
        signing.verify_native_rehearsal(approval, context, root)
    assert rejected.value.code == code


@pytest.mark.parametrize(("field", "value", "code"), [
    ("push", None, "NATIVE_PUSH_FIELDS"), ("push", [], "NATIVE_PUSH_FIELDS"),
    ("implementation", ["commit", "tree"], "NATIVE_IMPLEMENTATION_BINDING"),
    ("attempt", 1.0, "NATIVE_CONTEXT_ATTEMPT"), ("actor", "PRIVATE_SENTINEL", "NATIVE_CONTEXT_ACTOR"),
])
def test_context_rejections_are_identifiable_without_exposing_values(bound_approval, capsys, field, value, code):
    bound_approval[1][field] = value
    _, _, args = native_cli_inputs(bound_approval)
    assert signing.main(args) == 2
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result["reason_code"] == code and result["validation_stage"] == "approval_and_context"
    assert "PRIVATE_SENTINEL" not in output
    assert all(result[name] is False for name in signing._disabled())


@pytest.mark.parametrize(("raw", "code"), [
    (b'{"enabled":true,"enabled":false}', "JSON_DUPLICATE_FIELD"),
    (b'{"x":NaN}', "JSON_NONFINITE_NUMBER"), (b'{"x":Infinity}', "JSON_NONFINITE_NUMBER"),
    (b'{"x":-Infinity}', "JSON_NONFINITE_NUMBER"), (b'{broken PRIVATE_SENTINEL', "JSON_SYNTAX"),
    (b'{"x":"\xff"}', "JSON_ENCODING"), (b'[]', "JSON_OBJECT_REQUIRED"),
])
def test_json_failures_are_sanitized_with_exact_reason(bound_approval, capsys, raw, code):
    path, _, args = native_cli_inputs(bound_approval)
    path.write_bytes(raw)
    args[4] = signing._sha256(path)
    assert signing.main(args) == 2
    output = capsys.readouterr().out
    assert "PRIVATE_SENTINEL" not in output and "Traceback" not in output
    result = json.loads(output)
    assert result["reason_code"] == code and result["validation_stage"] == "approval_file"
    assert result["native_rehearsal_approval_consistent"] is False
    assert result["native_preflight_approval_consistent"] is False


def test_extreme_json_depth_and_missing_arguments_fail_closed(bound_approval, capsys):
    path, _, args = native_cli_inputs(bound_approval)
    path.write_bytes(b'[' * 10000 + b'0' + b']' * 10000)
    args[4] = signing._sha256(path)
    assert signing.main(args) == 2
    assert json.loads(capsys.readouterr().out)["reason_code"] == "JSON_DEPTH_LIMIT"
    assert signing.main(["native-preflight", "--artifact-root", str(bound_approval[2])]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["reason_code"] == "NATIVE_ARGUMENTS"
    assert all(row["expected_sha256"] is None for row in result["public_files"])


def test_crlf_approval_and_source_diagnostics_never_normalize_or_authorize(bound_approval, capsys):
    path, _, args = native_cli_inputs(bound_approval)
    hashes = bound_approval[0]["files"]
    args += ["--diagnostic-source-sha256", json.dumps(hashes)]
    raw = path.read_bytes() + b'\n'
    path.write_bytes(raw)
    args[4] = signing._sha256(path)
    path.write_bytes(raw.replace(b'\n', b'\r\n'))
    assert signing.main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["reason_code"] == "JSON_SHA256_MISMATCH"
    assert len(result["public_files"]) == 5
    approval_row = result["public_files"][0]
    assert approval_row["line_endings"] == "CRLF" and approval_row["sha256_matches"] is False
    assert approval_row["expected_sha256"] == args[4]
    assert approval_row["actual_sha256"] == signing._sha256(path)
    assert all(row["expected_source"] == "workflow argument; authentication external"
               and row["sha256_matches"] is True for row in result["public_files"][1:])
    assert result["diagnostic_expectations_authenticated"] is False
    assert all(result[name] is False for name in signing._disabled())
    assert signing.main(args[:-2]) == 2
    rows = json.loads(capsys.readouterr().out)["public_files"][1:]
    assert all(row["expected_sha256"] is None for row in rows)


@pytest.mark.parametrize(("raw", "ending"), [(b'public\nsource\n', "LF"),
    (b'public\r\nsource\r\n', "CRLF"), (b'public\rsource\r', "CR"),
    (b'public\r\nsource\n', "mixed"), (b'public source', "none")])
def test_read_only_public_line_ending_categories(bound_approval, capsys, raw, ending):
    path, _, args = native_cli_inputs(bound_approval)
    approval_bytes = path.read_bytes()
    name = sorted(signing.NATIVE_REHEARSAL_FILES)[0]
    (bound_approval[2] / name).write_bytes(raw)
    assert signing.main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["reason_code"] == "NATIVE_SOURCE_SHA256"
    row = next(row for row in result["public_files"] if row["file"] == name)
    assert row["line_endings"] == ending and row["sha256_matches"] is False
    assert row["expected_source"] == "hash-checked approval"
    assert path.read_bytes() == approval_bytes and (bound_approval[2] / name).read_bytes() == raw


@pytest.mark.parametrize("case", ["missing", "directory", "symlink", "hardlink", "oversized"])
def test_source_metadata_failures_have_public_codes(bound_approval, capsys, case):
    _, _, args = native_cli_inputs(bound_approval)
    path = bound_approval[2] / sorted(signing.NATIVE_REHEARSAL_FILES)[0]
    original = path.read_bytes()
    path.unlink()
    if case == "directory":
        path.mkdir()
    elif case == "symlink":
        path.symlink_to(bound_approval[2] / "PRIVATE_SENTINEL")
    elif case == "hardlink":
        other = bound_approval[2] / "public-fixture.txt"
        other.write_bytes(original)
        os.link(other, path)
    elif case == "oversized":
        with path.open("wb") as stream:
            stream.truncate(signing.MAX_JSON + 1)
    assert signing.main(args) == 2
    output = capsys.readouterr().out
    assert "PRIVATE_SENTINEL" not in output
    expected = {"missing": "FILE_MISSING", "directory": "FILE_NOT_REGULAR", "symlink": "FILE_LINK_REFUSED",
                "hardlink": "FILE_HARDLINK_REFUSED", "oversized": "NATIVE_SOURCE_SIZE_LIMIT"}[case]
    result = json.loads(output)
    assert result["reason_code"] == expected
    row = next(row for row in result["public_files"] if row["file"] == path.relative_to(bound_approval[2]).as_posix())
    assert row["actual_sha256"] is None and row["line_endings"] is None


def test_diagnostics_never_read_extra_paths_or_echo_invalid_hash_values(bound_approval, capsys, monkeypatch):
    bound_approval[0]["files"]["../PRIVATE_SENTINEL"] = "a" * 64
    _, _, args = native_cli_inputs(bound_approval)
    original_open = Path.open

    def guarded_open(path, *values, **options):
        assert "PRIVATE_SENTINEL" not in path.as_posix()
        return original_open(path, *values, **options)

    monkeypatch.setattr(Path, "open", guarded_open)
    assert signing.main(args) == 2
    output = capsys.readouterr().out
    assert json.loads(output)["reason_code"] == "NATIVE_SOURCE_FIELDS" and "PRIVATE_SENTINEL" not in output
    args += ["--diagnostic-source-sha256", '{"PRIVATE_SENTINEL":"secret"}']
    assert signing.main(args) == 2
    output = capsys.readouterr().out
    assert json.loads(output)["reason_code"] == "NATIVE_DIAGNOSTIC_HASHES"
    assert "PRIVATE_SENTINEL" not in output and "secret" not in output


@pytest.mark.parametrize("case", ["private", "symlink", "oversized"])
def test_context_is_refused_before_hash_or_read(bound_approval, capsys, monkeypatch, case):
    _, path, args = native_cli_inputs(bound_approval)
    if case == "private":
        private = path.with_suffix(".pfx")
        path.rename(private)
        path = private
        args[6] = str(path)
    elif case == "symlink":
        path.unlink()
        path.symlink_to(bound_approval[2] / "PRIVATE_SENTINEL")
    else:
        with path.open("wb") as stream:
            stream.truncate(signing.MAX_JSON + 1)
    original_open = Path.open

    def no_context_open(candidate, *values, **options):
        assert candidate != path
        return original_open(candidate, *values, **options)

    monkeypatch.setattr(Path, "open", no_context_open)
    assert signing.main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["reason_code"] == {"private": "PRIVATE_MATERIAL_REFUSED", "symlink": "FILE_LINK_REFUSED",
                                     "oversized": "JSON_SIZE_LIMIT"}[case]
    assert result["validation_stage"] == "context_file"


def test_preflight_only_success_is_separate_and_cannot_qualify_native_calls(bound_approval, capsys, monkeypatch):
    approval, context, _ = bound_approval
    approval.update(schema="costflow.native_signing_preflight_approval.v1", job="native_approval_preflight",
                    max_minutes=5, activation=copy.deepcopy(signing.NATIVE_PREFLIGHT_ACTIVATION),
                    phases=dict.fromkeys(("control_flow", "process_local", "persisted"), False))
    context.update(job="native_approval_preflight", ref=signing.NATIVE_PREFLIGHT_ACTIVATION["ref"])
    _, _, args = native_cli_inputs(bound_approval)
    args[0] = "native-preflight"
    original_import = __import__

    def no_native_import(name, *values, **options):
        assert name not in {"ssl", "ctypes", "cryptography", "cloud_windows_signature"}
        return original_import(name, *values, **options)

    monkeypatch.setattr("builtins.__import__", no_native_import)
    assert signing.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["reason_code"] == "OK" and result["native_preflight_approval_consistent"] is True
    assert result["native_rehearsal_approval_consistent"] is False
    assert all(result[name] is False for name in signing._disabled())
    args[0] = "native-rehearsal"
    assert signing.main(args) == 2
    assert json.loads(capsys.readouterr().out)["reason_code"] == "NATIVE_APPROVAL_SCHEMA"


def test_native_approval_cannot_be_reused_for_preflight_route(bound_approval, capsys):
    _, _, args = native_cli_inputs(bound_approval)
    args[0] = "native-preflight"
    assert signing.main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["reason_code"] == "NATIVE_APPROVAL_SCHEMA"
    assert all(result[name] is False for name in signing._disabled())


@pytest.mark.parametrize("phases", [{"control_flow": True, "process_local": False, "persisted": False},
                                   {"control_flow": False, "process_local": True, "persisted": False},
                                   {"control_flow": False, "process_local": False, "persisted": True}])
def test_preflight_scope_refuses_any_mock_or_native_phase(bound_approval, phases):
    approval, context, root = bound_approval
    approval.update(schema="costflow.native_signing_preflight_approval.v1", job="native_approval_preflight",
                    max_minutes=5, activation=copy.deepcopy(signing.NATIVE_PREFLIGHT_ACTIVATION), phases=phases)
    context.update(job="native_approval_preflight", ref=signing.NATIVE_PREFLIGHT_ACTIVATION["ref"])
    with pytest.raises(signing.PreparationError) as rejected:
        signing.verify_native_rehearsal(approval, context, root, preflight_only=True)
    assert rejected.value.code == "NATIVE_PHASES"


def test_preflight_proposal_contains_only_a_pure_read_only_job():
    path = ROOT / "docs/signing-native-approval/preflight.workflow.proposed.yml.txt"
    source = path.read_text()
    workflow = yaml.safe_load(source)
    assert workflow["on"] == {"push": {"branches": ["cloud/signing-native-preflight-activation"]}}
    assert set(workflow["jobs"]) == {"native_approval_preflight"}
    job = workflow["jobs"]["native_approval_preflight"]
    assert job["runs-on"] == "windows-2025" and job["timeout-minutes"] == 5
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["concurrency"]["cancel-in-progress"] is False
    assert "secrets." not in source and "environment:" not in source and "workflow_dispatch" not in source
    assert "upload-artifact" not in source and "download-artifact" not in source and "cache:" not in source
    for guard in ("github.event.created == true", "github.event.deleted == false", "github.event.forced == false",
                  "github.actor == 'justintanghx'", "github.triggering_actor == 'justintanghx'",
                  "github.run_attempt == 1", "github.workflow_sha == github.sha", "github.event.after == github.sha",
                  "github.event.before == '" + "0" * 40 + "'", signing.NATIVE_PREFLIGHT_ACTIVATION["ref"]):
        assert guard in job["if"]
    runs = "\n".join(step.get("run", "") for step in job["steps"])
    assert "python -I -B -X utf8 ./scripts/release_signing_preflight.py native-preflight" in runs
    assert "GITHUB_JOB" in runs and "GITHUB_REF" in runs and "--diagnostic-source-sha256" in runs
    for forbidden in ("Add-Type", "Invoke-SigningNativeRehearsal.ps1", "Invoke-PreparedSigning.ps1",
                      "prepared_signing_ownership.ps1", "CngKey", "X509", "Cert:", "Import-Module",
                      "Invoke-Expression", "signtool", "-ValidateOnly", "-Confirmation"):
        assert forbidden not in runs
    for step in job["steps"]:
        if "uses" in step:
            assert re.fullmatch(r"actions/(checkout|setup-python)@[0-9a-f]{40}", step["uses"])
        if step.get("uses", "").startswith("actions/checkout"):
            assert step["with"]["persist-credentials"] is False
    sparse = job["steps"][1]["with"]["sparse-checkout"].splitlines()
    assert ".gitattributes" in sparse and "scripts/cloud_signing_native_approval.json" in sparse


@pytest.mark.parametrize(("workflow_path", "job_name"), [
    ("docs/signing-native-approval/preflight.workflow.proposed.yml.txt", "native_approval_preflight"),
    (".github/workflows/cloud-signing-native-rehearsal.yml", "native_ownership_rehearsal"),
])
def test_workflow_public_powershell_blocks_parse_without_execution(tmp_path, workflow_path, job_name):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell required for parser-only checks")
    workflow = yaml.safe_load((ROOT / workflow_path).read_text())
    blocks = []
    for index, step in enumerate(workflow["jobs"][job_name]["steps"]):
        if "run" in step:
            path = tmp_path / f"public-block-{index}.ps1"
            path.write_text(re.sub(r"\$\{\{.*?\}\}", "PUBLIC_LITERAL", step["run"]))
            blocks.append(path)
    parser = tmp_path / "parse-only.ps1"
    parser.write_text("""param([Parameter(ValueFromRemainingArguments=$true)][string[]]$Paths)
$ErrorActionPreference='Stop'
foreach($path in $Paths) {
  $tokens=$null; $errors=$null
  $null=[Management.Automation.Language.Parser]::ParseFile($path,[ref]$tokens,[ref]$errors)
  if($errors.Count) { throw 'PUBLIC_WORKFLOW_AST_REJECTED' }
}
Write-Output 'parsed only; no workflow block executed'
""")
    env = os.environ.copy()
    for name in ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD"):
        env.pop(name, None)
    for name, child in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data")):
        env[name] = str(tmp_path / child)
    result = subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(parser),
                             *map(str, blocks)], capture_output=True, text=True, timeout=30, env=env, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "parsed only; no workflow block executed" in result.stdout


def test_checksum_bound_files_keep_raw_bytes_under_both_git_checkout_modes(tmp_path):
    index = tmp_path / "index"
    index.mkdir()
    names = [".gitattributes", "scripts/cloud_signing_native_approval.json", *sorted(signing.NATIVE_REHEARSAL_FILES)]
    for name in names:
        path = index / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((ROOT / name).read_bytes())
    subprocess.run(["git", "init", "--quiet", str(index)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(index), "-c", "core.autocrlf=false", "add", "--", *names], check=True)
    for mode in ("false", "true"):
        checkout = tmp_path / mode
        checkout.mkdir()
        subprocess.run(["git", "-C", str(index), "-c", "core.autocrlf=" + mode, "checkout-index", "--all",
                        "--prefix=" + str(checkout) + "/"], check=True)
        for name in names[1:]:
            assert (checkout / name).read_bytes() == (ROOT / name).read_bytes()
            assert b'\r\n' not in (checkout / name).read_bytes()


def test_workflow_is_one_disabled_initial_push_standard_hosted_job():
    path = ROOT / ".github/workflows/cloud-signing-native-rehearsal.yml"
    source = path.read_text()
    workflow = yaml.safe_load(source)
    assert workflow["on"] == {"push": {"branches": ["cloud/signing-native-ownership-activation-v4"]}}
    assert "workflow_dispatch" not in source and "inputs." not in source
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["jobs"]) == {"native_ownership_rehearsal"}
    job = workflow["jobs"]["native_ownership_rehearsal"]
    assert job["if"].startswith("false &&")
    for guard in ("github.event.created == true", "github.event.deleted == false",
                  "github.event.forced == false", "github.run_attempt == 1",
                  "github.workflow_sha == github.sha", "github.event.after == github.sha",
                  "github.event.before == '" + "0" * 40 + "'"):
        assert guard in job["if"]
    assert job["runs-on"] == "windows-2025" and job["timeout-minutes"] == 15
    assert all(job["env"][name] == "" for name in (
        "FROZEN_PROBE_SHA", "FROZEN_PROBE_TREE", "FROZEN_APPROVAL_SHA256"))
    assert "secrets." not in source and "environment:" not in source
    assert "upload-artifact" not in source and "download-artifact" not in source
    assert "pull_request" not in source and "costflow-signing-native-mocks" in source
    for step in job["steps"]:
        if "uses" in step:
            assert re.fullmatch(r"actions/(checkout|setup-python)@[0-9a-f]{40}", step["uses"])
        if step.get("uses", "").startswith("actions/checkout"):
            assert step["with"]["persist-credentials"] is False
    runs = [step.get("run", "") for step in job["steps"]]
    assert "-ValidateOnly" in runs[4] and "prepared_signing_ownership.ps1" in runs[5]
    assert "-Confirmation 'REHEARSE ONLY TWO SYNTHETIC CURRENTUSER TEST IDENTITIES'" in runs[6]
    assert job["steps"][1]["with"]["sparse-checkout"].splitlines() == [
        ".gitattributes", "scripts/cloud_signing_native_approval.json"]
    assert job["steps"][7]["if"] == "always()"
    for field in ("COSTFLOW_NATIVE_PUBLIC_RECEIPT:", "preflight_absence_confirmed",
                  "final_absence_confirmed", "preexisting_public_store_preserved",
                  "live_session_cleanup_unverified", "KeyDeleteSucceeded", "LeafDeleteSucceeded",
                  "KeyAbsent", "LeafAbsent", "BorrowedViewsDisposed", "KeyDeleteCalls", "LeafDeleteCalls"):
        assert field in runs[7]
    assert "Select-Object" in runs[7] and "PrivateBlob" not in runs[7]


def test_probe_preserves_phase_ownership_and_never_signs_an_artifact():
    source = PROBE.read_text()
    assert source.index("native-rehearsal `") < source.index("Add-Type -TypeDefinition")
    assert source.index("if ($ValidateOnly)") < source.index("Add-Type -TypeDefinition")
    assert "--artifact-root $root" in source and "--root $root" not in source
    assert "HEAD^{tree}" in source and "status --porcelain --untracked-files=all" in source
    assert "$env:GITHUB_EVENT_PATH" in source and "push = $push" in source
    assert "APPROVED_WORKFLOW_SHA" not in source
    assert "OpenExistingOnly" in source and "PublicSnapshot($store, $true)" in source
    assert "CertSaveStore" not in source and "signtool" not in source.lower()
    assert "LocalMachine" not in source and "TrustedPublisher" not in source
    assert "Remove-Item" not in source and "File.Delete" not in source
    assert "CryptographicOperations.ZeroMemory(PrivateBlob)" in source
    assert "CngKey.Create(CngAlgorithm.Rsa,null,parameters)" in source
    assert "key=output" in source and "certificate=output" in source
    assert "handle=store; store=IntPtr.Zero; try { clean=CertCloseStore(handle,2)" in source
    assert "mode==\"policy_failure\" ? 7" in source and "mode==\"finalize_failure\" ? 7" in source
    assert "AddScript({" in source and "$pipeline.Stop()" in source
    assert "abrupt_termination_proved = $false" in source and "release_qualified = $false" in source


@pytest.mark.parametrize("case", ["stop_terminal_throw", "dispose_throw", "cleanup_throw",
                                 "stop_live_throw", "receipt_throw", "live_shared_inputs"])
def test_actual_finally_blocks_with_only_powershell_doubles(tmp_path, case):
    """Execute extracted finally blocks; never execute probe body/native types."""
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell required for offline finally-block checks")
    script = tmp_path / "finally-only.ps1"
    script.write_text("""param([string]$Probe,[string]$Case)
$ErrorActionPreference='Stop'
$tokens=$null; $errors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile($Probe,[ref]$tokens,[ref]$errors)
if($errors.Count){ throw 'AST rejected' }
$script:counts=@{cleanup=0; dispose=0; fixture=0; store=0}
$script:mode=$Case
$pipelineFailure=$false; $terminationConfirmed=$true; $unconfirmedLiveSession=$false
$session=[pscustomobject]@{}
$session | Add-Member ScriptMethod Cleanup {
    $script:counts.cleanup++
    if($script:mode -ceq 'cleanup_throw' -and $script:counts.cleanup -eq 1){ throw 'synthetic cleanup error' }
}
$state=if($Case -ceq 'stop_live_throw'){ [Management.Automation.PSInvocationState]::Running } else { [Management.Automation.PSInvocationState]::Stopped }
$pipeline=[pscustomobject]@{InvocationStateInfo=[pscustomobject]@{State=$state}}
$pipeline | Add-Member ScriptMethod Stop { if($script:mode.StartsWith('stop_')){ throw 'synthetic stop error' } }
$pipeline | Add-Member ScriptMethod Dispose { $script:counts.dispose++; if($script:mode -ceq 'dispose_throw'){ throw 'synthetic dispose error' } }
$receipt=@{stage='cleanup_readback'; preflight_absence_confirmed=$false; live_session_cleanup_unverified=$false; persisted_cases=@()}
if($Case -cin @('receipt_throw','live_shared_inputs')) {
    $collision=$session
    $collision | Add-Member ScriptMethod Receipt { param($a,$b,$c,$d) throw 'synthetic receipt error' }
    $fixtures=[pscustomobject]@{}
    $fixtures | Add-Member ScriptMethod Dispose { $script:counts.fixture++ }
    $store=[pscustomobject]@{}
    $store | Add-Member ScriptMethod Dispose { $script:counts.store++ }
    $unconfirmedLiveSession=$Case -ceq 'live_shared_inputs'
    $node=$ast.Find({param($n) $n -is [Management.Automation.Language.TryStatementAst] -and $n.Finally -and $n.Finally.Extent.Text.Contains('$receipt.live_session_cleanup_unverified')},$true).Finally
} else {
    $node=$ast.Find({param($n) $n -is [Management.Automation.Language.TryStatementAst] -and $n.Finally -and $n.Finally.Extent.Text.Contains('$terminationConfirmed') -and $n.Finally.Extent.Text.Contains('$session.Cleanup()')},$true).Finally
}
if(-not $node){ throw 'Actual finally block missing' }
$text=$node.Extent.Text
$failed=$false
try { . ([scriptblock]::Create($text.Substring(1,$text.Length-2))) } catch { $failed=$true }
@{counts=$script:counts; failed=$failed; pipeline_failure=$pipelineFailure; terminal=$terminationConfirmed;
  live=$unconfirmedLiveSession; receipt=$receipt} | ConvertTo-Json -Depth 6 -Compress
""")
    env = os.environ.copy()
    for name in ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD"):
        env.pop(name, None)
    for name, child in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data")):
        env[name] = str(tmp_path / child)
    reply = subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
        str(script), "-Probe", str(PROBE), "-Case", case],
        capture_output=True, text=True, timeout=60, env=env, check=False)
    assert reply.returncode == 0, reply.stdout + reply.stderr
    result = json.loads(reply.stdout)
    if case == "stop_live_throw":
        assert result["live"] and not result["terminal"] and result["pipeline_failure"]
        assert result["counts"]["cleanup"] == result["counts"]["dispose"] == 0
    elif case == "live_shared_inputs":
        assert result["counts"] == dict.fromkeys(("cleanup", "dispose", "fixture", "store"), 0)
        assert result["receipt"]["live_session_cleanup_unverified"] is True
        assert result["receipt"]["stage"] == "failed_live_session_cleanup_unverified"
    elif case == "receipt_throw":
        assert result["counts"]["cleanup"] == 2
        assert result["counts"]["fixture"] == result["counts"]["store"] == 1
        assert result["receipt"]["stage"] == "failed_fixture_cleanup"
    else:
        assert result["counts"]["cleanup"] == 2 and result["counts"]["dispose"] == 1
        assert result["failed"] == (case == "cleanup_throw")
        assert result["pipeline_failure"] == (case != "cleanup_throw")


def test_powershell_ast_and_embedded_native_probe_compile_only(tmp_path):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell required for AST/C# compiler-only check")
    helper = (ROOT / "scripts/Invoke-PreparedSigning.ps1").read_text()
    probe = PROBE.read_text()
    owner_code = re.search(r"\$namedKeyCode = @'\r?\n(.*?)\r?\n'@", helper, re.S).group(1)
    probe_code = re.search(r"\$probeCode = @'\r?\n(.*?)\r?\n'@", probe, re.S).group(1)
    csharp = tmp_path / "public-compiler-input.cs"
    csharp.write_text(owner_code + "\nnamespace CostFlowNativeRehearsal {\n" + probe_code + "\n}")
    script = tmp_path / "compiler-only.ps1"
    script.write_text("""param([string]$Probe,[string]$Code)
$ErrorActionPreference='Stop'
$tokens=$null; $errors=$null
$null=[Management.Automation.Language.Parser]::ParseFile($Probe,[ref]$tokens,[ref]$errors)
if($errors.Count){ throw 'PowerShell AST rejected' }
Add-Type -TypeDefinition ([IO.File]::ReadAllText($Code))
Write-Output 'compiled only; no constructor or native method invoked'
""")
    env = os.environ.copy()
    for name in ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD"):
        env.pop(name, None)
    for name, child in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data")):
        env[name] = str(tmp_path / child)
    result = subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
        str(script), "-Probe", str(PROBE), "-Code", str(csharp)],
        capture_output=True, text=True, timeout=60, env=env, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "compiled only; no constructor or native method invoked"
