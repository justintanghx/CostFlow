"""Real Linux/Windows PS children with dummy sentinels; no native signing body."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/Invoke-PreparedSigning.ps1"
PRIVATE_NAMES = ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD")


@pytest.mark.skipif(
    os.name == "nt",
    reason="Linux shebang child fixtures; equivalent native Windows child test pending",
)
@pytest.mark.parametrize(
    "failure", ("none", "git-commit", "git-tree", "git-status", "input", "approval", "signtool")
)
def test_all_wrapper_children_exclude_dummy_private_values_on_success_and_rejection(
    tmp_path, failure
):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell 7 required for real process environment isolation")
    events = tmp_path / "public-events.jsonl"
    child = f"""import json,os,sys
args=sys.argv[1:]
operation=('git-commit' if args[-1:] == ['HEAD'] else 'git-tree' if args[-1:] == ['HEAD^{{tree}}'] else 'git-status') if sys.argv[0].endswith('/git') else args[0]
row={{'operation':operation,'private_present':{{name: name in os.environ for name in {PRIVATE_NAMES!r}}}}}
with open({str(events)!r},'a') as stream:stream.write(json.dumps(row)+'\\n')
if operation=={failure!r}:sys.exit(23)
if operation=='git-commit': print('1'*40)
elif operation=='git-tree': print('2'*40)
elif operation!='git-status': print('public fixture reply')
"""
    # Three external tool boundaries are inert Python programs. Production
    # ProcessStartInfo/environment functions are extracted and actually run.
    tools = tmp_path / "tools"
    tools.mkdir()
    python_exe = str(Path(sys.executable).resolve())
    for name in ("git", "signtool"):
        path = tools / name
        path.write_text("#!" + python_exe + "\n" + child)
        path.chmod(0o700)
    checker = tmp_path / "public-checker.py"
    checker.write_text(child)
    script = tmp_path / "public-functions-only.ps1"
    script.write_text(r"""param([string]$Helper,[string]$Repo,[string]$Python,[string]$Checker,[string]$Tools)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$tokens=$null; $errors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile($Helper,[ref]$tokens,[ref]$errors)
if($errors.Count){throw 'Actual helper AST rejected'}
foreach($name in @('Set-PublicChildEnvironment','Owner-WaitMs','Hash-File','Read-PublicGit','Check-Python','Invoke-SignTool')) {
    $node=$ast.Find({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -ceq $name},$true)
    if(-not $node){throw 'Actual public child function missing'}
    . ([scriptblock]::Create($node.Extent.Text))
}
# Assert every application-context git query delegates through the real helper.
$commands=$ast.FindAll({param($n) $n -is [Management.Automation.Language.CommandAst] -and $n.GetCommandName() -ceq 'Read-PublicGit'},$true)
if($commands.Count -ne 3){throw 'Uncovered context child command'}
$rawGit=$ast.FindAll({param($n) $n -is [Management.Automation.Language.CommandAst] -and $n.GetCommandName() -ceq 'git'},$true)
if($rawGit.Count -ne 1 -or -not $rawGit[0].Extent.Text.Contains('@Arguments')){throw 'Raw git context child uncovered'}
$repo=$Repo; $checker=$Checker; $WrapperMode=$true; $DerivedWrapperMode=$false
$code=[ordered]@{}
foreach($name in @('scripts/cloud_wrapper_signing.py','scripts/Invoke-PreparedSigning.ps1',
    'scripts/cloud_wrapper_signing_policy.disabled.json','scripts/cloud_wrapper_checkpoint.py',
    'scripts/Verify-CostFlowWrapperSignature.ps1','scripts/release_signing_preflight.py',
    'scripts/cloud_windows_signature.py','scripts/cloud_velopack_fixture.py')) {
    $code[$name]=Hash-File (Join-Path $repo $name)
}
$approved=[pscustomobject]@{implementation=[pscustomobject]@{code=([pscustomobject]$code)};
    verification_tools=[pscustomobject]@{python=[pscustomobject]@{path=$Python;bytes=(Get-Item -LiteralPath $Python).Length;sha256=(Hash-File $Python)}};
    signing=[pscustomobject]@{signtool_path=(Join-Path $Tools 'signtool');signtool_sha256=(Hash-File (Join-Path $Tools 'signtool'))}}
# Only dummy values are set, after PowerShell starts in an empty secret-free env.
$env:COSTFLOW_SIGNING_LEAF_PFX_B64='DUMMY_ENV_SENTINEL_NOT_A_PFX'
$env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD='DUMMY_ENV_SENTINEL_NOT_A_PASSWORD'
$failed=$false
try {
    [void](Read-PublicGit @('rev-parse','HEAD'))
    [void](Read-PublicGit @('rev-parse','HEAD^{tree}'))
    [void](Read-PublicGit @('status','--porcelain'))
    [void](Check-Python @('input'))
    [void](Check-Python @('approval'))
    # Fake executable only; no sign/verify command or native certificate/key API.
    if((Invoke-SignTool @('signtool')) -ne 0){throw 'Inert tool rejection'}
    [void](Check-Python @('cms'))
    [void](Check-Python @('readback'))
    [void](Check-Python @('export'))
} catch {$failed=$true}
finally {
    $env:COSTFLOW_SIGNING_LEAF_PFX_B64=$null
    $env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD=$null
}
@{failed=$failed;native_body_executed=$false;platform=[Environment]::OSVersion.Platform.ToString()} | ConvertTo-Json -Compress
""")
    env = {
        "PATH": str(tools) + os.pathsep + "/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "POWERSHELL_TELEMETRY_OPTOUT": "1",
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
    }
    result = subprocess.run(
        [
            pwsh,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(script),
            "-Helper",
            str(HELPER),
            "-Repo",
            str(ROOT),
            "-Python",
            python_exe,
            "-Checker",
            str(checker),
            "-Tools",
            str(tools),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    reply = json.loads(result.stdout)
    assert reply["platform"] == "Unix" and reply["native_body_executed"] is False
    assert reply["failed"] is (failure != "none")
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    operations = [
        "git-commit",
        "git-tree",
        "git-status",
        "input",
        "approval",
        "signtool",
        "cms",
        "readback",
        "export",
    ]
    expected = operations if failure == "none" else operations[: operations.index(failure) + 1]
    assert [row["operation"] for row in rows] == expected
    assert all(row["private_present"] == dict.fromkeys(PRIVATE_NAMES, False) for row in rows)


def test_dummy_observer_detects_inheritance_without_environment_sanitizing():
    # Negative control: only explicit dummy values enter this ordinary child.
    env = dict.fromkeys(PRIVATE_NAMES, "DUMMY_NEGATIVE_CONTROL_ONLY")
    reply = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            "import os,json; print(json.dumps({n:n in os.environ for n in "
            + repr(PRIVATE_NAMES)
            + "}))",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(reply.stdout) == dict.fromkeys(PRIVATE_NAMES, True)


def test_actual_default_wrapper_entry_rejects_before_approval_or_any_native_body(tmp_path):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell 7 required for actual disabled entry guard")
    policy = ROOT / "scripts/cloud_wrapper_signing_policy.disabled.json"
    env = {
        "PATH": "/usr/bin:/bin",
        "POWERSHELL_TELEMETRY_OPTOUT": "1",
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        **dict.fromkeys(PRIVATE_NAMES, "DUMMY_DISABLED_GUARD_ONLY"),
    }
    reply = subprocess.run(
        [
            pwsh,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(HELPER),
            "-WrapperMode",
            "-PolicySha256",
            hashlib.sha256(policy.read_bytes()).hexdigest(),
            "-Approval",
            str(tmp_path / "missing-approval.json"),
            "-ApprovalSha256",
            "0" * 64,
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert reply.returncode != 0 and "Wrapper signing disabled" in reply.stderr
    assert "DUMMY_DISABLED_GUARD_ONLY" not in reply.stdout + reply.stderr
    assert not (tmp_path / "missing-approval.json").exists()


def test_native_ownership_and_checked_in_authority_are_preserved():
    baseline = subprocess.check_output(
        [
            "git",
            "show",
            "0626596149ebaeb7a28b4821be11307c66b6560f:scripts/Invoke-PreparedSigning.ps1",
        ],
        cwd=ROOT,
    )
    current = HELPER.read_bytes()
    start, end = b"$namedKeyCode = @'", b"\n'@"
    old_owner = baseline[baseline.index(start) : baseline.index(end, baseline.index(start))]
    new_owner = current[current.index(start) : current.index(end, current.index(start))]
    assert hashlib.sha256(old_owner).digest() == hashlib.sha256(new_owner).digest()
    for path in (
        "scripts/cloud_wrapper_signing_policy.disabled.json",
        "docs/signing-owner-approval/wrapper-signer-implementation-20261009/approval.disabled.template.json",
    ):
        document = json.loads((ROOT / path).read_bytes())
        assert all(
            document[key] is False for key in ("enabled", "signing_allowed", "key_handoff_approved")
        )
