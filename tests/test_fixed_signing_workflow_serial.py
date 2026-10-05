"""Execute the fixed YAML run bodies serially with explicit OS/API dependencies.

Git pins, source reconstruction, request policy, all Python CLIs, receipt gates,
ZIP compression/extraction and diagnostic code are real. API/download/upload,
Windows SDK, PFX/native signing/TSA/Root/observer observations are offline models.
No credentials or original artifact bytes; these models cannot qualify native.
"""

import base64
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
if __name__ != "__main__":
    from scripts import build_fixed_signing_installation as carrier
    from scripts import install_fixed_signing_entry as installer

SOURCE = "550d14fbfb4d90867b66c639fff75237c456020d"
PRODUCER = "4100ed969bd00b59d5f8d3408226103486334bc4"
REF = "costflow-signing-fixed-v2"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
        env={**os.environ, "GIT_AUTHOR_DATE": "2026-10-04T00:00:00Z",
             "GIT_COMMITTER_DATE": "2026-10-04T00:00:00Z"}, timeout=30,
    ).decode().strip()


def blob(path, commit):
    raw = subprocess.check_output(["git", "-C", str(ROOT), "show", commit + ":" + path])
    return {"path": path, "type": "file", "encoding": "base64", "size": len(raw),
            "sha": installer.object_id("blob", raw), "content": base64.b64encode(raw).decode()}


def ledger(stage, **values):
    with Path(os.environ["SIM_LEDGER"]).open("a") as stream:
        stream.write(json.dumps({"stage": stage, **values}, sort_keys=True) + "\n")


def sdk_observation(signing):
    return {"schema": "costflow.signing_sdk_observation.v1", "path": signing["signtool_path"],
            "bytes": 1234, "sha256_before": signing["signtool_sha256"],
            "sha256_after": signing["signtool_sha256"], "status": "Valid",
            "signature_type": "Authenticode", "subject": "O=Microsoft Corporation",
            "issuer": "Microsoft", "thumbprint": "A" * 40, "certificate_sha256": "b" * 64,
            "code_signing_eku": True, "file_version": "4.00", "product_version": "10.0.26100.1",
            "machine": "x64", "image_os": "Windows", "image_version": "MODEL",
            "subject_der_hex": (b"\x30\x20\x31\x1e\x30\x1c\x06\x03\x55\x04\x0a\x0c\x15Microsoft Corporation").hex(),
            "organization": "Microsoft Corporation", "organization_count": 1}


def dependency(mode):
    """Only the declared unavailable dependencies, never a replacement gate."""
    root = Path(os.environ["RUNNER_TEMP"])
    sys.path.insert(0, os.getcwd())
    from scripts import cloud_fixed_signing_runtime as runtime

    if mode == "profile":
        ledger("synthetic Windows profile MODEL", native_qualified=False)
        print(json.dumps({"passed": True, "windows_synthetic_qualified": True,
                          "real_private_values_used": False, "os_store_mutated": False}))
        return
    runtime.load(root / "costflow-fixed-api/authority.json")
    assert mode == "native"
    api, source = root / "costflow-fixed-api", root / "costflow-prepared-input"
    approval = runtime.load(api / "approval.json", os.environ["FROZEN_APPROVAL_SHA256"])
    policy = runtime.load(api / "request-policy.json", os.environ["FROZEN_POLICY_SHA256"])
    unsigned = runtime.load(source / "internal-input.json", os.environ["FROZEN_UNSIGNED_MANIFEST_SHA256"])
    ledger("private/PFX and native Root/key/signing/TSA/cleanup MODEL", native_qualified=False,
           source_version=policy["source"]["release_version"], policy_sha256=os.environ["FROZEN_POLICY_SHA256"])
    # Run the private signer's exact adapter authorization/input/history calls
    # before fabricating native observations. No validator is mocked.
    commands = [
        ["approval", "--policy", str(api / "request-policy.json"), "--policy-sha256", os.environ["FROZEN_POLICY_SHA256"],
         "--manifest", str(source / "internal-input.json"), "--manifest-sha256", os.environ["FROZEN_UNSIGNED_MANIFEST_SHA256"],
         "--artifact-root", str(source), "--approval", str(api / "approval.json"),
         "--approval-sha256", os.environ["FROZEN_APPROVAL_SHA256"], "--context", str(root / "costflow-signing-api/context.json"),
         "--run", str(root / "costflow-signing-api/run.json"), "--artifact", str(root / "costflow-signing-api/artifact.json")],
        ["input", "--policy", str(api / "request-policy.json"), "--policy-sha256", os.environ["FROZEN_POLICY_SHA256"],
         "--manifest", str(source / "internal-input.json"), "--manifest-sha256", os.environ["FROZEN_UNSIGNED_MANIFEST_SHA256"],
         "--artifact-root", str(source / "payload"), "--source-archive", str(source / "source.zip")],
        ["history", "--history", str(api / "history.json")],
    ]
    for args in commands:
        result = subprocess.run([sys.executable, "-B", "scripts/fixed_signing_runtime/cloud_internal_signing.py", *args],
                                capture_output=True, text=True, timeout=60)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        ledger("actual private adapter " + args[0], exit_code=result.returncode)
    output = root / "costflow-prepared-signing"
    assert not output.exists()
    shutil.copytree(source / "payload", output / "payload")
    with (output / "payload/CostFlow.exe").open("ab") as stream:
        stream.write(b"EXPLICIT SYNTHETIC SIGNATURE MODEL; NOT AUTHENTICODE")
    files = runtime.gate.inventory_rows(output / "payload")
    verification = {"mode": "internal-disposable-test-v1", **runtime.trust.INTERNAL_VERIFICATION,
                    **{k: True for k in ("publisher_chain_valid", "leaf_identity_valid", "code_signing_eku_valid",
                        "certificate_constraints_valid", "current_validity_valid", "cms_signature_valid", "pe_content_digest_valid",
                        "rfc3161_sha256_imprint_valid", "timestamp_signature_valid", "timestamp_eku_valid", "timestamp_chain_valid",
                        "timestamp_time_binding_valid", "timestamp_authority_revocation_qualified")},
                    "authenticode": "Valid", "signtool_exit_code": 0, "public_smartscreen_reputation_qualified": False}
    readback = {"schema": runtime.READBACK, "source": policy["source"], "unsigned_manifest_sha256": os.environ["FROZEN_UNSIGNED_MANIFEST_SHA256"],
                "files": files, "verification_policy": "internal-disposable-test-v1", "signatures": [{"path": "CostFlow.exe",
                "sha256": runtime.gate._sha256(output / "payload/CostFlow.exe"), "signer": policy["signer"], "code_signing_eku": True,
                "authenticode": "Valid", "native_trust": True, "signtool_exit_code": 0, "internal_verification": verification,
                "timestamp": {"protocol": "RFC3161", "digest": "sha256", "verified": True, "authority_certificate_sha256": "c" * 64,
                              "utc": "2026-10-04T00:00:00Z"}}]}
    readback_sha = runtime.write_new(output / "readback.json", readback)
    cleanup = dict.fromkeys(runtime.diagnostics.KEY_FLAGS, True)
    cleanup.update(script_private_blob_file_created=False, abrupt_termination_proved=False)
    codes = dict.fromkeys(runtime.diagnostics.NATIVE_CODES, "0x00000000")
    codes.update(KeyFree=None, CertificateAdd=True, CertificateDelete=True, ExceptionOperations=[])
    result = {"schema": runtime.RESULT, "stage": "complete", "succeeded": True, "source": policy["source"],
              "approval_sha256": os.environ["FROZEN_APPROVAL_SHA256"], "unsigned_manifest_sha256": os.environ["FROZEN_UNSIGNED_MANIFEST_SHA256"],
              "readback_sha256": readback_sha, "attempts": [{"path": "CostFlow.exe", "endpoint": policy["timestamp"]["servers"][0], "exit_code": 0}],
              "cleanup": cleanup, "native_codes": codes, "release_qualified": False, "promotion_allowed": False}
    if os.environ.get("SIM_FAILURE") == "key-cleanup":
        result["cleanup"]["key_container_absent"] = False
    runtime.write_new(output / "result.json", result)
    runtime.write_new(output / "diagnostic.json", {"schema": "costflow.signing_private_diagnostic.v1", "primary_failure": None,
                      "cleanup_errors": [], "cleanup_errors_truncated": False})
    root_result = {"schema": "costflow.current_user_root_result.v1", "passed": True,
                   "approval_sha256": os.environ["FROZEN_APPROVAL_SHA256"], "root_sha256": runtime.trust.ROOT_SHA256,
                   "scope": "CurrentUser/Root", "mode": "Sign", "preexisting": False, "created": True,
                   **dict.fromkeys(("mutation_known", "introduced_absent", "baseline_preserved", "store_closed", "cleanup_confirmed"), True),
                   "native_codes": {"add": True, "add_error": 0, "delete": True, "delete_error": 0}, "core_exit_code": 0,
                   "abrupt_termination_proved": False, "release_qualified": False, "promotion_allowed": False}
    if os.environ.get("SIM_FAILURE") == "root-cleanup":
        root_result["introduced_absent"] = False
    runtime.write_new(root / "costflow-root-result.json", root_result)
    diagnostics = root / "costflow-root-diagnostics"
    diagnostics.mkdir()
    runtime.write_new(diagnostics / "supervisor.json", {"wrapper_exit_code": 0, "cleanup_qualified": True,
                      "observer_ready": True, "observer_stopped": True, "observer_exit_code": 0, "importer_stopped": True,
                      "actual_importer_exit_code": 0, "release_qualified": False})
    assert approval["source"] == unsigned["source"] == policy["source"]


@pytest.fixture
def serial_job(tmp_path, request, binding_packet=None):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    assert pwsh, "PowerShell7 is required for the actual workflow command bodies"
    job, entry, runner = tmp_path / "job", tmp_path / "job/entry-code", tmp_path / "runner"
    entry.mkdir(parents=True)
    runner.mkdir()
    files = {name: (ROOT / name).read_bytes() for name in carrier.FILES}
    files[carrier.WORKFLOW] = (ROOT / "scripts/fixed_signing_installation/cloud-signing-fixed.enabled.yml").read_bytes()
    if binding_packet is not None:
        with zipfile.ZipFile(binding_packet["archive"]) as zipped:
            files = {name: zipped.read(name) for name in carrier.FILES}
    if request.node.name == "test_old_workflow_reproduces_sdk_success_without_preparation":
        files = {name: subprocess.check_output(["git", "-C", str(ROOT), "show", "f22a498f:" + name])
                 for name in carrier.FILES}
        files[carrier.WORKFLOW] = subprocess.check_output(["git", "-C", str(ROOT), "show",
            "f22a498f:scripts/fixed_signing_installation/cloud-signing-fixed.enabled.yml"])
    if request.node.name == "test_old_publication_raw_upload_gate_rejects_full_serial_scale":
        files["scripts/cloud_fixed_signing_runtime.py"] = subprocess.check_output([
            "git", "-C", str(ROOT), "show", "f22a498f:scripts/cloud_fixed_signing_runtime.py"])
    for name in (carrier.WORKFLOW, "scripts/Get-CostFlowFixedSigningMetadata.ps1",
                 "scripts/fixed_signing_runtime/Invoke-CostFlowCurrentUserRoot.ps1"):
        files[name] = files[name].replace(b"refs/tags/costflow-signing-fixed-v1", ("refs/tags/" + REF).encode())
    files["scripts/cloud_fixed_signing.py"] = files["scripts/cloud_fixed_signing.py"].replace(
        b'REF = "costflow-signing-fixed-v1"', ('REF = "' + REF + '"').encode())
    policy = json.loads(files["scripts/cloud_fixed_signing_policy.json"])
    policy.update(execution_enabled=True, ref=REF)
    policy["authorizations"] = dict.fromkeys(policy["authorizations"], True)
    files["scripts/cloud_fixed_signing_policy.json"] = installer.encoded(policy)
    if binding_packet is None:
        source_map = json.loads(files["scripts/fixed_signing_runtime/source-map.json"])
        adapted = source_map["files"]["Invoke-CostFlowCurrentUserRoot.ps1"]
        adapted.update(adapted_sha256=sha(files["scripts/fixed_signing_runtime/Invoke-CostFlowCurrentUserRoot.ps1"]),
                       policy_path_only_since_a471=False, reviewed_fixed_v2_ref_substitution=True)
        files["scripts/fixed_signing_runtime/source-map.json"] = (json.dumps(source_map, indent=2) + "\n").encode()
    previous = json.loads((ROOT / "docs/signing-owner-approval/fixed-result-v2-update-complete-20261004/proposed-complete-overlay-manifest.json").read_bytes())
    expected = {row["path"]: row for row in (previous["candidate_files"] if binding_packet is None
                                             else binding_packet["manifest"]["signing"]["files"])}
    assert set(files) == set(expected) and len(files) == 37
    changed = {name for name, data in files.items() if sha(data) != expected[name]["sha256"]}
    assert changed <= ({carrier.WORKFLOW, "scripts/cloud_fixed_signing_runtime.py"} if binding_packet is None else set())
    for name, data in files.items():
        path = entry / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    git(entry, "init", "-q")
    git(entry, "add", "--all")
    git(entry, "-c", "user.name=Offline serial fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "complete serial fixture")
    identity = {"commit": git(entry, "rev-parse", "HEAD"), "tree": git(entry, "rev-parse", "HEAD^{tree}")}
    for name, code in (("signer-code", policy["signer"]), ("intake-code", policy["intake"])):
        path = job / name
        path.mkdir()
        git(path, "init", "-q")
        objects = Path(git(ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "objects"
        (path / ".git/objects/info/alternates").write_text(str(objects) + "\n")
        git(path, "checkout", "-q", "--detach", code["commit"])
        assert git(path, "rev-parse", "HEAD^{tree}") == code["tree"] and not git(path, "status", "--porcelain")
    # Build authentic source metadata as inert data, with a synthetic PE/payload.
    source_files = [blob(path, SOURCE) for path in sorted(__import__(
        "scripts.fixed_signing_runtime.source_contract", fromlist=["SOURCE_PATHS"]).SOURCE_PATHS)]
    source_zip = io.BytesIO()
    with zipfile.ZipFile(source_zip, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.comment = SOURCE.encode()
        for file in source_files:
            z.writestr(file["path"], base64.b64decode(file["content"]))
    pe = bytearray(328)
    pe[:2] = b"MZ"
    struct.pack_into("<I", pe, 60, 64)
    pe[64:68] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", pe, 68, 0x8664, 1, 0, 0, 0, 240, 2)
    struct.pack_into("<H", pe, 88, 0x20B)
    struct.pack_into("<I", pe, 196, 16)
    scale = (os.environ.get("COSTFLOW_SERIAL_SCALE") == "1" and request.node.name in {
                 "test_actual_complete_workflow_serial_success", "test_complete_rebind_workflow_serial_success"}
             or request.node.name == "test_old_publication_raw_upload_gate_rejects_full_serial_scale")
    count, total = (3106, 421692477) if scale else (3, 2048)
    payload = {"CostFlow.exe": bytes(pe), "_internal/empty/py.typed": b""}
    size, remainder = divmod(total - len(pe), count - 2)
    for index in range(count - 2):
        payload[f"_internal/model-resource/{index:04d}.dat"] = b"SYNTHETIC_RESOURCE_" * ((size + 30) // 19)
        payload[f"_internal/model-resource/{index:04d}.dat"] = payload[f"_internal/model-resource/{index:04d}.dat"][:size + (index < remainder)]
    rows = [{"path": name, "bytes": len(data), "sha256": sha(data)} for name, data in sorted(payload.items())]
    source_tree = git(ROOT, "rev-parse", SOURCE + "^{tree}")
    selftest = b"SELFTEST_OK\n"
    metadata = {"source.zip": source_zip.getvalue(), "experiment.json": b'{}', "policy.json": b'{}',
                "evidence/identity.json": installer.encoded({"head": SOURCE, "tree": source_tree, "dirty": False,
                    "command": "build-unsigned", "python": "3.13.7"}),
                "evidence/unsigned-build.json": installer.encoded({"schema": "costflow.unsigned_build.v1", "source": {"commit": SOURCE, "tree": source_tree},
                    "release_qualified": False, "executable": {"name": "CostFlow.exe", "bytes": len(pe), "sha256": sha(pe)}, "self_test_sha256": sha(selftest)}),
                "evidence/self-test.txt": selftest, "package-metadata/[Content_Types].xml": b"<Types/>"}
    normalized = {"schema": "costflow.fixed_signing_inventory.v1", "source": {"commit": SOURCE, "tree": source_tree},
                  "files": rows, "sign_targets": ["CostFlow.exe"], "transport_metadata": [
                      {"path": name, "bytes": len(data), "sha256": sha(data)} for name, data in sorted(metadata.items())]}
    transport = io.BytesIO()
    with zipfile.ZipFile(transport, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in payload.items():
            z.writestr("payload/" + name, data)
        for name, data in metadata.items():
            z.writestr(name, data)
    outer = tmp_path / "original-outer.zip"
    with zipfile.ZipFile(outer, "w", compression=zipfile.ZIP_STORED) as z:
        z.writestr("unsigned-product.zip", transport.getvalue())
    del payload
    from scripts import cloud_fixed_signing as fixed
    request = {"build_run_id": "100", "artifact_id": "200", "source_commit": SOURCE,
               "artifact_sha256": sha(outer.read_bytes()), "manifest_sha256": sha(fixed.encoded(normalized)),
               "inventory_sha256": sha(fixed.encoded(rows))}
    authority, permission, budget, variables = installer.authority(files, identity, "6" * 64, "200", "7" * 64, 70)
    run = {"id": 100, "run_attempt": 1, "event": "workflow_dispatch", "status": "completed", "conclusion": "success",
           "head_sha": PRODUCER, "head_branch": policy["producer_policy"]["branches"][0], "path": policy["producer_policy"]["workflow_path"],
           "actor": {"login": "justintanghx"}, "triggering_actor": {"login": "justintanghx"},
           "repository": {"full_name": fixed.SOURCE, "fork": False}, "head_repository": {"full_name": fixed.SOURCE, "fork": False}}
    artifact = {"id": 200, "expired": False, "name": "costflow-unsigned-product", "size_in_bytes": outer.stat().st_size,
                "digest": "sha256:" + request["artifact_sha256"], "workflow_run": {"id": 100, "head_sha": PRODUCER, "head_branch": run["head_branch"]}}
    current = {**run, "id": 300, "path": ".github/workflows/cloud-signing-fixed.yml", "head_sha": identity["commit"], "head_branch": REF,
               "status": "in_progress", "conclusion": None, "display_title": fixed.run_title(request, "6" * 64),
               "repository": {"full_name": fixed.DESTINATION, "fork": False}, "head_repository": {"full_name": fixed.DESTINATION, "fork": False}}
    ci = {**run, "id": 400, "head_sha": SOURCE, "head_branch": "main", "event": "push", "path": ".github/workflows/ci.yml", "pull_requests": []}
    if binding_packet is not None:
        branch = "cloud/generic-product/acceptance-48cf9d3f-d7a3afb348bc"
        base_sha = git(ROOT, "rev-parse", "aadf87b20354c3908d648c0765de8c90a7372094")
        ci.update(event="pull_request", head_branch=branch, head_commit={"id": SOURCE},
                  pull_requests=[{"number": 3, "head": {"ref": branch, "sha": SOURCE},
                                  "base": {"ref": "main", "sha": base_sha}}])
    responses = {
        "https://api.github.com/repos/" + fixed.SOURCE + "/actions/runs/100": run,
        "https://api.github.com/repos/" + fixed.SOURCE + "/actions/artifacts/200": artifact,
        "https://api.github.com/repos/" + fixed.SOURCE + "/git/commits/" + SOURCE: {"sha": SOURCE, "tree": {"sha": source_tree}},
        "https://api.github.com/repos/" + fixed.SOURCE + "/actions/workflows/ci.yml/runs?head_sha=" + SOURCE + "&per_page=100&page=1": {"total_count": 1, "workflow_runs": [ci]},
        "https://api.github.com/repos/" + fixed.SOURCE + "/actions/runs/400/attempts/1/jobs?per_page=100&page=1": {"total_count": len(policy["required_ci"][0]["required_job_names"]), "jobs": [
            {"id": 401 + i, "run_id": 400, "run_attempt": 1, "head_sha": SOURCE, "name": name, "status": "completed", "conclusion": "success"}
            for i, name in enumerate(policy["required_ci"][0]["required_job_names"])]},
        "https://api.github.com/repos/" + fixed.DESTINATION + "/actions/workflows/cloud-signing-fixed.yml/runs?per_page=100&page=1": {"total_count": 1, "workflow_runs": [current]},
    }
    if binding_packet is not None:
        responses["https://api.github.com/repos/" + fixed.SOURCE + "/pulls/3"] = {
            "number": 3, "state": "open", "merged": False, "user": {"login": "justintanghx"},
            "head": {"ref": branch, "sha": SOURCE, "repo": {"full_name": fixed.SOURCE, "fork": False}},
            "base": {"ref": "main", "sha": base_sha, "repo": {"full_name": fixed.SOURCE, "fork": False}}}
    for file, commit in [(file, SOURCE) for file in source_files] + [(blob(run["path"], PRODUCER), PRODUCER), (blob(ci["path"], SOURCE), SOURCE)]:
        responses["https://api.github.com/repos/" + fixed.SOURCE + "/contents/" + file["path"] + "?ref=" + commit] = file
    (tmp_path / "responses.json").write_text(json.dumps(responses))
    support = tmp_path / "support"
    support.mkdir()
    network = support / "network.ps1"
    network.write_text(r'''$global:mockResponses=Get-Content -LiteralPath $env:SIM_RESPONSES -Raw|ConvertFrom-Json -AsHashtable
function Invoke-RestMethod {param($Uri,$Headers,$TimeoutSec,$MaximumRedirection)
 if($TimeoutSec -ne 30 -or $MaximumRedirection -ne 0 -or -not $global:mockResponses.ContainsKey([string]$Uri)){throw 'UNMOCKED_NETWORK_REFUSED'}
 [IO.File]::AppendAllText($env:SIM_LEDGER,((@{stage='API MODEL GET';url=[string]$Uri}|ConvertTo-Json -Compress)+"`n"))
 # Native REST produces PSCustomObject rows; preserve those types too.
 $global:mockResponses[[string]$Uri]|ConvertTo-Json -Depth 40 -Compress|ConvertFrom-Json
}
''')
    child = support / "metadata-child.ps1"
    child.write_text("param($Target,$Phase)\n$env:PATH=$env:SIM_EXEC_PATH\n. $env:SIM_NETWORK\n& $Target -Phase $Phase\nexit $LASTEXITCODE\n")
    fakebin = support / "bin"
    fakebin.mkdir()
    (fakebin / "python").write_text("#!" + sys.executable + "\nimport json,os,subprocess,sys\na=sys.argv[1:];f=os.environ.get('SIM_FAILURE')\n"
        "if 'prepare' in a and f in ('prepare-no-output','prepare-bad-hash','diagnostic-process'):\n"
        " if f=='prepare-bad-hash':\n"
        "  p=subprocess.run([sys.executable,*a],capture_output=True,text=True);v=json.loads(p.stdout);v['policy_sha256']='0'*64\n"
        " else: v={'input_consistent':True,'policy_sha256':'0'*64,'approval_sha256':'0'*64,'unsigned_manifest_sha256':'0'*64}\n"
        " print(json.dumps(v));raise SystemExit(0)\n"
        "if f=='diagnostic-process' and any(x.endswith('cloud_signing_diagnostics.py') for x in a):\n"
        " print('{\"schema\":\"explicit_diagnostic_process_fault\"}');raise SystemExit(2)\n"
        "os.execv(sys.executable,[sys.executable,*a])\n")
    (fakebin / "python").chmod(0o755)
    wrapper = fakebin / "pwsh"
    wrapper.write_text("#!" + sys.executable + "\nimport os,subprocess,sys\na=sys.argv[1:]\n"
                       "if '-File' in a and a[a.index('-File')+1].endswith('Test-PrivateLeafProfile.ps1'):\n"
                       " os.execv(sys.executable,[sys.executable,os.environ['SIM_DEPENDENCY'],'--dependency','profile'])\n"
                       "elif '-File' in a and a[a.index('-File')+1].endswith('Get-CostFlowFixedSigningMetadata.ps1'):\n"
                       " p=subprocess.run([os.environ['SIM_REAL_PWSH'],'-NoLogo','-NoProfile','-NonInteractive','-File',os.environ['SIM_METADATA_CHILD'],'-Target',a[a.index('-File')+1],'-Phase',a[a.index('-Phase')+1]],capture_output=True,text=True)\n"
                       " open(os.path.join(os.environ['RUNNER_TEMP'],'metadata-model-output.txt'),'w').write(p.stdout+p.stderr)\n"
                       " print(p.stdout,end='');print(p.stderr,end='',file=sys.stderr);raise SystemExit(p.returncode)\n"
                       "elif '-File' in a and a[a.index('-File')+1].endswith('Measure-CostFlowSigningSdk.ps1'):\n"
                       " os.execv(os.environ['SIM_REAL_PWSH'],[os.environ['SIM_REAL_PWSH'],'-NoLogo','-NoProfile','-NonInteractive','-File',os.environ['SIM_SDK_PS'],'-Output',a[a.index('-Output')+1]])\n"
                       "else: raise SystemExit('UNMOCKED_PWSH_DEPENDENCY_REFUSED')\n")
    wrapper.chmod(0o755)
    sdk = support / "sdk-model.ps1"
    sdk_json = support / "sdk-model.json"
    sdk_json.write_bytes(installer.encoded({"passed": True, "cleanup_diagnostic": None,
                         "tool": sdk_observation(authority["approval_template"]["signing"])}))
    sdk.write_text(r'''param($Output)
$ErrorActionPreference='Stop'
$bytes=[IO.File]::ReadAllBytes($env:SIM_SDK_JSON)
$stream=[IO.File]::Open($Output,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
try{$stream.Write($bytes)}finally{$stream.Dispose()}
[IO.File]::AppendAllText($env:SIM_LEDGER,((@{stage='Windows SDK observation MODEL';output=$Output}|ConvertTo-Json -Compress)+"`n"))
if($env:SIM_FAILURE -ceq 'sdk-failure'){exit 1}
# Model the production helper's success: it returns without an explicit exit.
''')
    native = support / "native-model.ps1"
    probe = support / "native-binding-probe.ps1"
    probe.write_text(r'''param($Target,$Bindings)
$b=Get-Content -LiteralPath $Bindings -Raw|ConvertFrom-Json -AsHashtable
& $Target @b
exit $LASTEXITCODE
''')
    native.write_text(r'''param($Mode,$Version,$Approval,$ApprovalSha256,$PolicySha256,$PublicRoot,$ResultPath,$InputRoot,$OutputRoot)
$ErrorActionPreference='Stop'
if($Mode -cne 'Sign' -or $InputRoot -cne "$env:RUNNER_TEMP/costflow-prepared-input" -or
 $OutputRoot -cne "$env:RUNNER_TEMP/costflow-prepared-signing" -or $ResultPath -cne "$env:RUNNER_TEMP/costflow-root-result.json"){throw 'MODEL_BINDING_REJECTED'}
# Invoke the full original parameter binding at the unavailable native boundary.
$real=Join-Path $env:GITHUB_WORKSPACE 'entry-code/scripts/fixed_signing_runtime/Invoke-BoundedPublicRootRehearsal.ps1'
$bindings=Join-Path $env:RUNNER_TEMP 'model-native-arguments.json'
[IO.File]::WriteAllText($bindings,($PSBoundParameters|ConvertTo-Json -Depth 4 -Compress))
$reply=& $env:SIM_REAL_PWSH -NoLogo -NoProfile -NonInteractive -File $env:SIM_NATIVE_PROBE -Target $real -Bindings $bindings
[IO.File]::WriteAllText((Join-Path $env:RUNNER_TEMP 'model-binding-probe.json'),(@{exit_code=$LASTEXITCODE;output=@($reply)}|ConvertTo-Json -Compress))
if($LASTEXITCODE -ne 2 -or $reply -cnotcontains 'Public root rehearsal failed; native cleanup remains unqualified' -or
 (Test-Path -LiteralPath $ResultPath) -or (Test-Path -LiteralPath (Join-Path $env:RUNNER_TEMP 'costflow-root-diagnostics'))){throw 'SECRET_FREE_NATIVE_BOUNDARY_NOT_PROVED'}
& python $env:SIM_DEPENDENCY --dependency native
exit $LASTEXITCODE
''')
    env = {k: v for k, v in os.environ.items() if not re.search(r"TOKEN|COSTFLOW_SIGNING_LEAF", k)}
    env.update(PATH=str(fakebin) + os.pathsep + env["PATH"], GITHUB_ACTIONS="true", RUNNER_OS="Windows",
               PYTHONDONTWRITEBYTECODE="1",
               RUNNER_ENVIRONMENT="github-hosted", GITHUB_JOB="sign", GITHUB_REPOSITORY=fixed.DESTINATION,
               GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_ACTOR="justintanghx", GITHUB_TRIGGERING_ACTOR="justintanghx",
               GITHUB_RUN_ATTEMPT="1", GITHUB_RUN_ID="300", GITHUB_WORKFLOW_SHA=identity["commit"],
               APPROVED_WORKFLOW_SHA=identity["commit"], GITHUB_REF="refs/tags/" + REF, RUNNER_TEMP=str(runner),
               GITHUB_WORKSPACE=str(job), GITHUB_ENV=str(tmp_path / "github-env"), GITHUB_OUTPUT=str(tmp_path / "github-output"),
               APPROVED_FIXED_AUTHORIZATION_BATCH="6" * 64, APPROVED_FIXED_AUTHORITY_SHA256=variables[installer.VARIABLES[2]],
               SIM_DEPENDENCY=str(Path(__file__).resolve()), SIM_RESPONSES=str(tmp_path / "responses.json"),
               SIM_LEDGER=str(tmp_path / "ledger.jsonl"), SIM_NETWORK=str(network), SIM_NATIVE_PS=str(native),
               SIM_REAL_PWSH=str(pwsh), SIM_METADATA_CHILD=str(child),
               SIM_SDK_PS=str(sdk), SIM_SDK_JSON=str(sdk_json), SIM_NATIVE_PROBE=str(probe),
               FIXED_AUTHORITY_JSON=installer.encoded(authority).decode())
    for key, value in request.items():
        env[key.upper()] = value
    for name in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        env[name] = str(tmp_path / name)
    env["SIM_EXEC_PATH"] = env["PATH"]
    return {"root": tmp_path, "entry": entry, "runner": runner, "outer": outer, "env": env, "pwsh": pwsh,
            "authority": authority, "request": request, "permission": permission, "budget": budget, "identity": identity,
            "payload_count": count, "payload_bytes": sum(row["bytes"] for row in rows),
            "changed_files_from_previous_v2": sorted(changed),
            "files": [{"path": p, "bytes": len(b), "sha256": sha(b), "git_blob": installer.object_id("blob", b), "mode": "100644"}
                      for p, b in sorted(files.items())]}


def run_workflow(job, failure=None):
    env = job["env"].copy()
    if failure:
        env["SIM_FAILURE"] = failure
    workflow = yaml.safe_load((job["entry"] / carrier.WORKFLOW).read_bytes())
    steps, trace, failed = workflow["jobs"]["sign"]["steps"], [], False
    for index, step in enumerate(steps):
        always = "always()" in str(step.get("if", ""))
        if failed and not always:
            trace.append({"name": step.get("name", step.get("uses")), "skipped": True})
            continue
        if "uses" in step:
            name = step["uses"].split("@")[0]
            if name == "actions/download-artifact":
                download = job["runner"] / "costflow-fixed-download"
                download.mkdir()
                shutil.copyfile(job["outer"], download / "artifact.zip")
                trace.append({"name": name, "dependency": "original artifact download MODEL", "exit_code": 0})
            elif name == "actions/upload-artifact":
                diagnostic = "diagnostic" in step["with"]["name"]
                ready = Path(env["GITHUB_OUTPUT"]).is_file() and "ready=true" in Path(env["GITHUB_OUTPUT"]).read_text()
                if diagnostic and (not failed or not ready):
                    trace.append({"name": name, "skipped": True})
                    continue
                names = ["costflow-signing-diagnostic.zip", "costflow-fixed-request-rejection.json", "costflow-signing-diagnostic-failure.json"] if diagnostic else ["costflow-fixed-result.zip"]
                members = [job["runner"] / name for name in names if (job["runner"] / name).is_file()]
                assert members, "Upload has no required archive or bounded failure JSON"
                raw = io.BytesIO()
                with zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=0) as z:
                    for path in members:
                        z.write(path, path.name)
                assert len(raw.getvalue()) + 131072 <= 251658240
                (job["root"] / ("diagnostic-upload.zip" if diagnostic else "result-upload.zip")).write_bytes(raw.getvalue())
                trace.append({"name": name, "dependency": "Actions upload wrapper MODEL", "members": [path.name for path in members],
                              "actual_archive_bytes": sum(path.stat().st_size for path in members), "actual_uploaded_bytes": len(raw.getvalue()), "exit_code": 0})
            else:
                assert name in {"actions/checkout", "actions/setup-python"}
                trace.append({"name": name, "dependency": "local exact Git checkout / interpreter", "exit_code": 0})
            continue
        code = step["run"]
        substitutions = []
        sdk = '& ../intake-code/scripts/Measure-CostFlowSigningSdk.ps1 -Output "$env:RUNNER_TEMP/costflow-signing-api/sdk.json"'
        if sdk in code:
            code = code.replace(sdk, '& $env:SIM_SDK_PS -Output "$env:RUNNER_TEMP/costflow-signing-api/sdk.json"')
            substitutions.append({"command": sdk, "dependency": "Windows SDK observation MODEL; exact output path"})
        native = "./scripts/fixed_signing_runtime/Invoke-BoundedPublicRootRehearsal.ps1"
        if native in code:
            code = code.replace(native, "& $env:SIM_NATIVE_PS")
            substitutions.append({"command": native, "dependency": "PFX/native Root/key/signing/TSA/cleanup MODEL; same parameters"})
        step_env = env.copy()
        if "GITHUB_TOKEN" in step.get("env", {}):
            step_env["GITHUB_TOKEN"] = "OFFLINE_INERT_HISTORY"
        if "COSTFLOW_FIXED_SOURCE_READ_TOKEN" in step.get("env", {}):
            step_env["COSTFLOW_FIXED_SOURCE_READ_TOKEN"] = "OFFLINE_INERT_SOURCE"
        path = job["root"] / f"step-{index:02d}.ps1"
        path.write_text("$ErrorActionPreference='Stop'\n$env:PATH=$env:SIM_EXEC_PATH\n. $env:SIM_NETWORK\n" + code)
        cwd = job["entry"] if "working-directory" not in step else job["entry"].parent
        result = subprocess.run([job["pwsh"], "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(path)],
                                env=step_env, cwd=cwd, capture_output=True, text=True, timeout=120)
        row = {"name": step["name"], "cwd": str(cwd), "command_sha256": sha(step["run"].encode()),
               "substitutions": substitutions, "exit_code": result.returncode, "stdout": result.stdout, "stderr": result.stderr}
        trace.append(row)
        (job["root"] / f"step-{index:02d}-result.json").write_text(json.dumps(row, indent=2) + "\n")
        failed |= result.returncode != 0
        if Path(env["GITHUB_ENV"]).exists():
            for line in Path(env["GITHUB_ENV"]).read_text().splitlines():
                key, value = line.split("=", 1)
                env[key] = value
    receipt = {"schema": "costflow.fixed_workflow_serial_simulation.v1", "candidate": job["identity"],
               "workflow_sha256": sha((job["entry"] / carrier.WORKFLOW).read_bytes()),
               "candidate_files": job["files"], "payload_files": job["payload_count"], "unsigned_payload_bytes": job["payload_bytes"],
               "changed_files_from_previous_v2": job["changed_files_from_previous_v2"],
               "original_artifact_bytes_verified": False, "native_qualified": False, "real_credentials_used": False,
               "real_network_calls": 0, "real_github_actions_runs": 0, "failed": failed, "injected_failure": failure, "steps": trace}
    (job["root"] / "serial-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt


def test_old_workflow_reproduces_sdk_success_without_preparation(serial_job):
    receipt = run_workflow(serial_job)
    prepare = next(row for row in receipt["steps"] if row.get("name", "").startswith("Reconstruct and approve"))
    assert prepare["exit_code"] == 0
    assert json.loads((serial_job["runner"] / "costflow-signing-api/sdk.json").read_bytes())["passed"] is True
    assert not (serial_job["runner"] / "costflow-fixed-api/request-policy.json").exists()
    signing = next(row for row in receipt["steps"] if row.get("name", "").startswith("Sign within owned"))
    assert signing["exit_code"] != 0 and "request-policy.json" in signing["stderr"]
    assert not (serial_job["runner"] / "costflow-prepared-signing").exists()
    assert not (serial_job["root"] / "result-upload.zip").exists()
    assert not (serial_job["root"] / "diagnostic-upload.zip").exists()


def test_old_publication_raw_upload_gate_rejects_full_serial_scale(serial_job):
    receipt = run_workflow(serial_job)
    assert receipt["unsigned_payload_bytes"] == 421692477 and receipt["payload_files"] == 3106
    publication = next(row for row in receipt["steps"] if row.get("name", "").startswith("Validate every signed byte"))
    assert publication["exit_code"] == 2 and "FIXED_SIGNED_UPLOAD_CAP" in publication["stdout"]
    assert not (serial_job["root"] / "result-upload.zip").exists()
    assert (serial_job["root"] / "diagnostic-upload.zip").is_file()


def test_actual_complete_workflow_serial_success(serial_job):
    receipt = run_workflow(serial_job)
    assert receipt["failed"] is False, json.dumps(receipt, indent=2)
    from scripts import cloud_fixed_signing_controller as controller
    upload = serial_job["root"] / "result-upload.zip"
    accepted = controller.checked_zip(upload.read_bytes(), serial_job["root"] / "accepted", result_archive=True)
    # The real final owner controller uses every hash/native cleanup contract.
    companion = serial_job["root"] / "controller-companion.py"
    companion.write_bytes((ROOT / "scripts/cloud_fixed_signing_controller.py").read_bytes())
    code = '''import importlib.util,json,sys
from pathlib import Path
spec=importlib.util.spec_from_file_location('controller_companion',sys.argv[1])
controller=importlib.util.module_from_spec(spec);sys.modules[spec.name]=controller;spec.loader.exec_module(controller)
root=Path(sys.argv[2]);request=json.loads((root/'request.json').read_bytes());authority=json.loads((root/'authority.json').read_bytes())
print(json.dumps(controller.positive(root,request,authority,'300')))
'''
    actual = subprocess.run([sys.executable, "-B", "-c", code, str(companion), str(accepted)],
                            cwd=serial_job["entry"], env=serial_job["env"], capture_output=True, text=True, timeout=120)
    assert actual.returncode == 0, actual.stdout + actual.stderr
    assert json.loads(actual.stdout)["owned_cleanup_positive"] is True
    receipt["actual_controller_positive_passed"] = True
    (serial_job["root"] / "serial-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")


@pytest.mark.parametrize("failure", ["key-cleanup", "root-cleanup"])
def test_actual_serial_native_negative_cleanup_blocks_result_upload(serial_job, failure):
    receipt = run_workflow(serial_job, failure)
    assert receipt["failed"] is True
    assert not (serial_job["root"] / "result-upload.zip").exists()
    assert (serial_job["root"] / "diagnostic-upload.zip").is_file()
    publication = next(row for row in receipt["steps"] if row.get("name", "").startswith("Validate every signed byte"))
    assert publication["exit_code"] == 2


@pytest.mark.parametrize("failure", ["sdk-failure", "prepare-no-output", "prepare-bad-hash", "diagnostic-process"])
def test_actual_serial_handoff_faults_stop_before_private_scope_and_keep_diagnostics(serial_job, failure):
    receipt = run_workflow(serial_job, failure)
    assert receipt["failed"] is True
    assert not (serial_job["runner"] / "costflow-prepared-signing").exists()
    assert not (serial_job["root"] / "result-upload.zip").exists()
    assert (serial_job["root"] / "diagnostic-upload.zip").is_file()
    if failure == "diagnostic-process":
        fallback = serial_job["runner"] / "costflow-signing-diagnostic-failure.json"
        value = json.loads(fallback.read_bytes())
        assert len(fallback.read_bytes()) <= 8192
        assert value["reject_code"] == "PUBLIC_DIAGNOSTIC_PROCESS_FAILED"
        assert value["release_qualified"] is value["promotion_allowed"] is False
        assert "OFFLINE_INERT" not in fallback.read_text()


@pytest.mark.parametrize("old_exit", [None, 9])
def test_actual_pwsh_sdk_success_preserves_old_exit_and_child_process_corrects_it(tmp_path, old_exit):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    assert pwsh
    env = {k: v for k, v in os.environ.items() if not re.search(r"TOKEN|COSTFLOW_SIGNING_LEAF", k)}
    for key in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        env[key] = str(tmp_path / key)
    helper = tmp_path / "successful-sdk-control-model.ps1"
    helper.write_text("param($Output)\n[IO.File]::WriteAllText($Output,'{\"passed\":true}')\n")
    results = []
    for kind in ("old-direct", "fixed-child"):
        output, prepared = tmp_path / (kind + "-sdk.json"), tmp_path / (kind + "-prepared")
        script = tmp_path / (kind + ".ps1")
        call = "& $Helper -Output $Output" if kind == "old-direct" else "& $Pwsh -NoLogo -NoProfile -NonInteractive -File $Helper -Output $Output"
        script.write_text("param($Helper,$Output,$Prepared,$Pwsh)\n$ErrorActionPreference='Stop'\n"
                          + "$global:LASTEXITCODE=" + ("$null" if old_exit is None else str(old_exit)) + "\n"
                          + call + "\nif($LASTEXITCODE -ne 0){exit $LASTEXITCODE}\n[IO.File]::WriteAllText($Prepared,'prepare reached')\nexit 0\n")
        result = subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(script),
                                 "-Helper", str(helper), "-Output", str(output), "-Prepared", str(prepared), "-Pwsh", pwsh],
                                env=env, capture_output=True, text=True, timeout=30)
        assert output.exists()
        assert prepared.exists() == (kind == "fixed-child")
        assert result.returncode == (0 if kind == "fixed-child" or old_exit is None else old_exit)
        results.append({"caller": kind, "sdk_succeeded": True, "exit_code": result.returncode, "prepare_reached": prepared.exists()})
    (tmp_path / "sdk-exit-reproduction.json").write_text(json.dumps({"initial_exit": old_exit, "actual_pwsh": True,
        "sdk_control_flow_is_model": True, "native_sdk_observation_performed": False, "results": results}, indent=2) + "\n")


if __name__ == "__main__":
    assert sys.argv[1] == "--dependency"
    dependency(sys.argv[2])
