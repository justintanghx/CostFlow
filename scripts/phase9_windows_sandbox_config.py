"""Generate a Windows Sandbox config for Phase 9 clean-machine acceptance."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import zipfile
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PLAN_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover"
DEFAULT_ARTIFACT_DIR = DEFAULT_PLAN_DIR / "artifacts"
DEFAULT_SANDBOX_RELEASE_DIR = r"C:\Users\WDAGUtilityAccount\Desktop\CostFlowPhase9Release"
DEFAULT_SANDBOX_EVIDENCE_DIR = r"C:\Users\WDAGUtilityAccount\Desktop\CostFlowPhase9Evidence"
DEFAULT_BUSINESS_API_HEALTH_URL = "https://api.costflowx.com/business-api/health"
PRODUCTION_FEED_URL = (
    "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/"
    "costflow/velopack/releases.win.json"
)
SIGNED_BUILD_SCHEMA = "costflow.signed_build.v1"
RELEASE_VERSION = "2.2.2"
_HEX40 = re.compile(r"^[0-9a-fA-F]{40}$")
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")


@dataclass(frozen=True)
class SandboxMappedFolder:
    host_folder: Path
    sandbox_folder: str
    read_only: bool = True


@dataclass(frozen=True)
class SignedBuildBinding:
    manifest_path: Path
    manifest_sha256: str
    commit: str
    tree: str
    source_archive_sha256: str
    signer_thumbprint: str
    artifacts: dict[str, dict[str, str]]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolved_child(root: Path, value: str, *, label: str) -> Path:
    raw = Path(str(value or ""))
    if raw.is_absolute():
        raise ValueError(f"{label} path must be relative to the release directory")
    resolved = (root / raw).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"{label} path escapes the release directory") from exc
    return resolved


def _load_signed_build_manifest(path: Path, *, release_dir: Path) -> SignedBuildBinding:
    manifest_path = path.resolve()
    root = release_dir.resolve()
    try:
        manifest_path.relative_to(root)
    except ValueError as exc:
        raise ValueError("signed build manifest must be inside the release directory") from exc
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"signed build manifest is unreadable: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema") != SIGNED_BUILD_SCHEMA:
        raise ValueError(f"signed build manifest schema must equal {SIGNED_BUILD_SCHEMA}")
    if payload.get("release_version") != RELEASE_VERSION:
        raise ValueError(f"signed build release_version must equal {RELEASE_VERSION}")
    if payload.get("production_feed_url") != PRODUCTION_FEED_URL:
        raise ValueError("signed build manifest must bind the production feed")

    binding = payload.get("binding")
    binding = binding if isinstance(binding, dict) else {}
    commit = str(binding.get("commit") or "").strip().lower()
    tree = str(binding.get("tree") or "").strip().lower()
    archive = str(binding.get("source_archive_sha256") or "").strip().lower()
    signer = str(payload.get("signer_thumbprint") or "").strip().upper()
    if not _HEX40.fullmatch(commit):
        raise ValueError("signed build commit must be 40 hexadecimal characters")
    if not _HEX40.fullmatch(tree):
        raise ValueError("signed build tree must be 40 hexadecimal characters")
    if not _HEX64.fullmatch(archive):
        raise ValueError("signed build source archive SHA-256 is invalid")
    if not _HEX40.fullmatch(signer):
        raise ValueError("signed build signer thumbprint is invalid")

    raw_artifacts = payload.get("artifacts")
    if not isinstance(raw_artifacts, list):
        raise ValueError("signed build manifest artifacts must be an array")
    artifacts: dict[str, dict[str, str]] = {}
    for raw in raw_artifacts:
        if not isinstance(raw, dict):
            raise ValueError("signed build artifact must be an object")
        label = str(raw.get("label") or "").strip()
        if not label or label in artifacts:
            raise ValueError("signed build artifact labels must be unique and non-empty")
        expected = str(raw.get("sha256") or "").strip().lower()
        if not _HEX64.fullmatch(expected):
            raise ValueError(f"{label} SHA-256 is invalid")
        artifact_ref = str(raw.get("path") or "").strip()
        if label == "portable_exe":
            archive_ref, separator, member = artifact_ref.partition("::")
            if separator != "::" or member.replace("\\", "/") != "current/CostFlow.exe":
                raise ValueError("portable_exe must bind current/CostFlow.exe inside the portable ZIP")
            archive_path = _resolved_child(root, archive_ref, label=label)
            if not archive_path.is_file():
                raise ValueError(f"{label} archive is missing: {archive_path}")
            try:
                with zipfile.ZipFile(archive_path) as portable_zip:
                    actual = hashlib.sha256(portable_zip.read(member.replace("\\", "/"))).hexdigest()
            except (OSError, KeyError, zipfile.BadZipFile) as exc:
                raise ValueError(f"portable_exe is unreadable: {exc}") from exc
        else:
            artifact_path = _resolved_child(root, artifact_ref, label=label)
            if not artifact_path.is_file():
                raise ValueError(f"{label} artifact is missing: {artifact_path}")
            actual = _sha256_file(artifact_path)
        if actual != expected:
            raise ValueError(f"{label} SHA-256 mismatch")
        artifacts[label] = {"path": artifact_ref, "sha256": expected}

    required = {"setup", "portable_zip", "portable_exe", "full_nupkg", "feed"}
    missing = sorted(required - set(artifacts))
    if missing:
        raise ValueError(f"signed build manifest is missing artifacts: {missing}")
    if artifacts["setup"]["path"] != "CostFlow-win-Setup.exe":
        raise ValueError("setup artifact must be CostFlow-win-Setup.exe")
    if artifacts["portable_zip"]["path"] != "CostFlow-win-Portable.zip":
        raise ValueError("portable artifact must be CostFlow-win-Portable.zip")
    if artifacts["feed"]["path"] != "releases.win.json":
        raise ValueError("feed artifact must be releases.win.json")

    feed_payload = json.loads((root / "releases.win.json").read_text(encoding="utf-8-sig"))
    feed_assets = feed_payload.get("Assets") if isinstance(feed_payload, dict) else None
    if not isinstance(feed_assets, list) or not feed_assets or any(
        str(item.get("Version") or "") != RELEASE_VERSION
        for item in feed_assets
        if isinstance(item, dict)
    ):
        raise ValueError("production feed metadata is not bound to 2.2.2")
    return SignedBuildBinding(
        manifest_path=manifest_path,
        manifest_sha256=_sha256_file(manifest_path),
        commit=commit,
        tree=tree,
        source_archive_sha256=archive,
        signer_thumbprint=signer,
        artifacts=artifacts,
    )


def render_wsb_config(
    *,
    mapped_folders: list[Path | SandboxMappedFolder],
    logon_command: str,
) -> str:
    folder_xml: list[str] = []
    for folder in mapped_folders:
        if isinstance(folder, SandboxMappedFolder):
            host_folder = folder.host_folder
            sandbox_folder = folder.sandbox_folder
            read_only = folder.read_only
        else:
            host_folder = folder
            sandbox_folder = str(folder)
            read_only = True
        folder_xml.extend(
            [
                "    <MappedFolder>",
                f"      <HostFolder>{html.escape(str(host_folder))}</HostFolder>",
                f"      <SandboxFolder>{html.escape(sandbox_folder)}</SandboxFolder>",
                f"      <ReadOnly>{str(read_only).lower()}</ReadOnly>",
                "    </MappedFolder>",
            ]
        )
    return "\n".join(
        [
            "<Configuration>",
            "  <VGpu>Enable</VGpu>",
            "  <Networking>Enable</Networking>",
            "  <MappedFolders>",
            *folder_xml,
            "  </MappedFolders>",
            "  <LogonCommand>",
            f"    <Command>{html.escape(logon_command)}</Command>",
            "  </LogonCommand>",
            "</Configuration>",
            "",
        ]
    )


def write_wsb_config(
    *,
    output_path: Path,
    repo_root: Path = ROOT,
    release_dir: Path | None = None,
    evidence_dir: Path | None = None,
    signed_build_manifest: Path,
    business_api_health_url: str = DEFAULT_BUSINESS_API_HEALTH_URL,
) -> Path:
    release_dir = release_dir or (repo_root / "release_out")
    evidence_dir = evidence_dir or (DEFAULT_ARTIFACT_DIR / "sandbox_evidence")
    release_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    release_dir = release_dir.resolve()
    evidence_dir = evidence_dir.resolve()
    signed_build = _load_signed_build_manifest(
        signed_build_manifest,
        release_dir=release_dir,
    )
    write_sandbox_acceptance_script(
        release_dir=release_dir,
        signed_build=signed_build,
        business_api_health_url=business_api_health_url,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    script_path = DEFAULT_SANDBOX_RELEASE_DIR + r"\Phase9-Sandbox-Acceptance.ps1"
    command = rf"powershell -NoProfile -ExecutionPolicy Bypass -File {script_path}"
    text = render_wsb_config(
        mapped_folders=[
            SandboxMappedFolder(
                host_folder=release_dir,
                sandbox_folder=DEFAULT_SANDBOX_RELEASE_DIR,
                read_only=True,
            ),
            SandboxMappedFolder(
                host_folder=evidence_dir,
                sandbox_folder=DEFAULT_SANDBOX_EVIDENCE_DIR,
                read_only=False,
            ),
        ],
        logon_command=command,
    )
    output_path.write_text(text, encoding="utf-8")
    return output_path


def write_sandbox_acceptance_script(
    *,
    release_dir: Path,
    signed_build: SignedBuildBinding,
    business_api_health_url: str = DEFAULT_BUSINESS_API_HEALTH_URL,
) -> Path:
    business_api_health_url = str(business_api_health_url or "").strip()
    parsed_health_url = urlsplit(business_api_health_url)
    if parsed_health_url.scheme != "https" or not parsed_health_url.hostname:
        raise ValueError("business API health URL must use HTTPS with a hostname")
    try:
        ip_address(parsed_health_url.hostname)
    except ValueError:
        pass
    else:
        raise ValueError("business API health URL must not use an IP literal")
    quoted_health_url = business_api_health_url.replace("'", "''")
    manifest_name = signed_build.manifest_path.name.replace("'", "''")
    manifest_sha256 = signed_build.manifest_sha256.upper()
    signer = signed_build.signer_thumbprint.upper()
    commit = signed_build.commit
    tree = signed_build.tree
    archive_sha256 = signed_build.source_archive_sha256
    script_path = release_dir / "Phase9-Sandbox-Acceptance.ps1"
    text = rf"""$ErrorActionPreference = 'Stop'
$releaseRoot = '{DEFAULT_SANDBOX_RELEASE_DIR}'
$evidenceRoot = '{DEFAULT_SANDBOX_EVIDENCE_DIR}'
$resultPath = Join-Path $evidenceRoot 'phase9_sandbox_manifest.json'
$inputManifestPath = Join-Path $releaseRoot '{manifest_name}'
$expectedManifestSha256 = '{manifest_sha256}'
$expectedSignerThumbprint = '{signer}'
$expectedCommit = '{commit}'
$expectedTree = '{tree}'
$expectedSourceArchiveSha256 = '{archive_sha256}'
$expectedAumid = 'Appid: velopack.CostFlow'
$installLog = Join-Path $evidenceRoot 'phase9_setup_install.log'
$launchLog = Join-Path $evidenceRoot 'phase9_launch.log'
$screenshot = Join-Path $evidenceRoot 'phase9_desktop_after_launch.png'
New-Item -ItemType Directory -Force -Path $evidenceRoot | Out-Null
Set-Content -LiteralPath (Join-Path $evidenceRoot 'phase9_sandbox_script_started.txt') -Value (Get-Date).ToString('o') -Encoding UTF8

function Assert-FileHash($Path, $Expected, $Label) {{
  if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {{ throw "$Label is missing: $Path" }}
  $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash
  if ($actual -ne $Expected) {{ throw "$Label SHA-256 mismatch" }}
}}

Assert-FileHash $inputManifestPath $expectedManifestSha256 'signed build manifest'
$signedBuild = Get-Content -LiteralPath $inputManifestPath -Raw | ConvertFrom-Json
if ($signedBuild.schema -ne '{SIGNED_BUILD_SCHEMA}' -or $signedBuild.release_version -ne '{RELEASE_VERSION}') {{ throw 'signed build identity mismatch' }}
if ($signedBuild.binding.commit -ne $expectedCommit -or $signedBuild.binding.tree -ne $expectedTree -or $signedBuild.binding.source_archive_sha256 -ne $expectedSourceArchiveSha256) {{ throw 'signed build source binding mismatch' }}
if ($signedBuild.signer_thumbprint -ne $expectedSignerThumbprint) {{ throw 'signed build signer mismatch' }}
if ($signedBuild.production_feed_url -ne '{PRODUCTION_FEED_URL}') {{ throw 'production feed mismatch' }}

$byLabel = @{{}}
foreach ($artifact in $signedBuild.artifacts) {{ $byLabel[$artifact.label] = $artifact }}
foreach ($label in @('setup','portable_zip','full_nupkg','feed')) {{
  $artifact = $byLabel[$label]
  if ($null -eq $artifact) {{ throw "signed build artifact is missing: $label" }}
  Assert-FileHash (Join-Path $releaseRoot $artifact.path) $artifact.sha256.ToUpper() $label
}}
$setup = Join-Path $releaseRoot $byLabel['setup'].path
$portableZip = Join-Path $releaseRoot $byLabel['portable_zip'].path
$portableRoot = Join-Path $env:TEMP 'CostFlow-2.2.2-Portable'
Remove-Item -LiteralPath $portableRoot -Recurse -Force -ErrorAction SilentlyContinue
Expand-Archive -LiteralPath $portableZip -DestinationPath $portableRoot -Force
$portableExe = Join-Path $portableRoot 'current\CostFlow.exe'
Assert-FileHash $portableExe $byLabel['portable_exe'].sha256.ToUpper() 'portable_exe'
foreach ($signedExe in @($setup, $portableExe)) {{
  $signature = Get-AuthenticodeSignature -LiteralPath $signedExe
  if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Thumbprint -ne $expectedSignerThumbprint) {{ throw "Authenticode mismatch: $signedExe" }}
}}

Add-Type @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class CostFlowWindowProbe {{
  public delegate bool EnumWindowsProc(IntPtr window, IntPtr parameter);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc callback, IntPtr parameter);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr window);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr window);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr window, int command);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr window);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr window, uint command);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr window, StringBuilder text, int count);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetClassName(IntPtr window, StringBuilder text, int count);
  [DllImport("user32.dll", EntryPoint="GetWindowLongPtrW")] static extern IntPtr GetWindowLongPtr64(IntPtr window, int index);
  [DllImport("user32.dll", EntryPoint="GetWindowLongW")] static extern IntPtr GetWindowLongPtr32(IntPtr window, int index);
  static long ExStyle(IntPtr window) {{ return (IntPtr.Size == 8 ? GetWindowLongPtr64(window, -20) : GetWindowLongPtr32(window, -20)).ToInt64(); }}
  public static long FindMainWindow(int[] processIds) {{
    var wanted = new HashSet<int>(processIds); IntPtr found = IntPtr.Zero;
    EnumWindows((window, parameter) => {{ uint pid; GetWindowThreadProcessId(window, out pid); var title = new StringBuilder(512); GetWindowText(window, title, title.Capacity); if (wanted.Contains((int)pid) && IsWindowVisible(window) && title.ToString().Trim() == "CostFlow_X" && GetWindow(window, 4) == IntPtr.Zero) {{ found = window; return false; }} return true; }}, IntPtr.Zero);
    return found.ToInt64();
  }}
  public static bool HasWindowClass(int[] processIds, string wantedClass) {{
    var wanted = new HashSet<int>(processIds); bool found = false;
    EnumWindows((window, parameter) => {{ uint pid; GetWindowThreadProcessId(window, out pid); var name = new StringBuilder(256); GetClassName(window, name, name.Capacity); if (wanted.Contains((int)pid) && IsWindowVisible(window) && name.ToString() == wantedClass) {{ found = true; return false; }} return true; }}, IntPtr.Zero); return found;
  }}
  public static bool IsTaskbarEligible(long value) {{ var window = new IntPtr(value); return window != IntPtr.Zero && IsWindowVisible(window) && GetWindow(window, 4) == IntPtr.Zero && (ExStyle(window) & 0x80) == 0; }}
  public static bool MinimizeRestore(long value) {{ var window = new IntPtr(value); ShowWindow(window, 6); bool minimized = IsIconic(window); ShowWindow(window, 9); SetForegroundWindow(window); return minimized && !IsIconic(window) && GetForegroundWindow() == window; }}
  public static bool Foreground(long value) {{ var window = new IntPtr(value); ShowWindow(window, 9); SetForegroundWindow(window); return GetForegroundWindow() == window; }}
  public static string[] VisibleTextAll() {{ var results = new List<string>(); EnumWindows((window, parameter) => {{ if (IsWindowVisible(window)) {{ var text = new StringBuilder(1024); GetWindowText(window, text, text.Capacity); if (text.Length > 0) results.Add(text.ToString().Trim()); }} return true; }}, IntPtr.Zero); return results.ToArray(); }}
}}
'@

function Invoke-ProbeUrl($Name, $Url) {{
  try {{ $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 20 -MaximumRedirection 5; return [ordered]@{{ name=$Name; url=$Url; ok=($response.StatusCode -eq 200); status_code=[int]$response.StatusCode; error=$null }} }}
  catch {{ return [ordered]@{{ name=$Name; url=$Url; ok=$false; status_code=$null; error=$_.Exception.Message }} }}
}}

$setupExitCode = $null; $setupTimedOut = $false
Set-Content -LiteralPath (Join-Path $evidenceRoot 'phase9_sandbox_setup_started.txt') -Value (Get-Date).ToString('o') -Encoding UTF8
$setupProcess = Start-Process -FilePath $setup -ArgumentList '--silent' -PassThru
if ($setupProcess.WaitForExit(600000)) {{ $setupExitCode = $setupProcess.ExitCode }} else {{ $setupTimedOut = $true; Stop-Process -Id $setupProcess.Id -Force -ErrorAction SilentlyContinue }}
Start-Sleep -Seconds 3
Get-Process -Name CostFlow -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
$appExe = Join-Path $env:LOCALAPPDATA 'CostFlow\current\CostFlow.exe'
if (-not (Test-Path -LiteralPath $appExe -PathType Leaf)) {{ throw 'installed current CostFlow.exe is missing' }}

$selfOut = Join-Path $evidenceRoot 'self-test.stdout.txt'; $selfErr = Join-Path $evidenceRoot 'self-test.stderr.txt'
$self = Start-Process -FilePath $portableExe -ArgumentList '--self-test' -PassThru -RedirectStandardOutput $selfOut -RedirectStandardError $selfErr
$selfTimedOut = -not $self.WaitForExit(120000)
if ($selfTimedOut) {{ Stop-Process -Id $self.Id -Force -ErrorAction SilentlyContinue }}
$selfText = ((Get-Content $selfOut -Raw -ErrorAction SilentlyContinue) + "`n" + (Get-Content $selfErr -Raw -ErrorAction SilentlyContinue))
$selfTestOk = (-not $selfTimedOut) -and ($self.ExitCode -eq 0) -and ($selfText -match 'SELFTEST_OK') -and ($selfText -match '(?i)numpy') -and ($selfText -match '(?i)pandas')

$notepad = Start-Process notepad.exe -PassThru
$null = $notepad.WaitForInputIdle(10000); Start-Sleep -Milliseconds 500
[CostFlowWindowProbe]::ShowWindow($notepad.MainWindowHandle, 3) | Out-Null
[CostFlowWindowProbe]::SetForegroundWindow($notepad.MainWindowHandle) | Out-Null
$first = Start-Process -FilePath $appExe -PassThru
$deadline = [DateTime]::UtcNow.AddSeconds(60); $splashObserved = $false; $mainHwnd = 0
while ([DateTime]::UtcNow -lt $deadline -and $mainHwnd -eq 0) {{
  $ids = @(Get-Process -Name CostFlow -ErrorAction SilentlyContinue | ForEach-Object {{ $_.Id }})
  if ($ids.Count -gt 0) {{ $splashObserved = $splashObserved -or [CostFlowWindowProbe]::HasWindowClass([int[]]$ids, 'TkTopLevel'); $mainHwnd = [CostFlowWindowProbe]::FindMainWindow([int[]]$ids) }}
  Start-Sleep -Milliseconds 200
}}
$loginOrMain = $mainHwnd -ne 0
$taskbarEligible = $loginOrMain -and [CostFlowWindowProbe]::IsTaskbarEligible($mainHwnd)
Add-Type -AssemblyName UIAutomationClient
$aumidCondition = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty, $expectedAumid)
$taskbarButton = [System.Windows.Automation.AutomationElement]::RootElement.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $aumidCondition)
$taskbarAumid = ($null -ne $taskbarButton) -and (-not $taskbarButton.Current.IsOffscreen)
$minimizeRestore = $loginOrMain -and [CostFlowWindowProbe]::MinimizeRestore($mainHwnd)

$second = Start-Process -FilePath $appExe -PassThru
$secondExited = $second.WaitForExit(15000)
$secondExitCode = if ($secondExited) {{ $second.ExitCode }} else {{ $null }}
$secondForeground = $secondExited -and ($secondExitCode -eq 0) -and [CostFlowWindowProbe]::Foreground($mainHwnd)
$visibleTexts = @([CostFlowWindowProbe]::VisibleTextAll())
$errorDialogs = @($visibleTexts | Where-Object {{ $_ -match '(?i)Unsupported 16-Bit|Unhandled exception|Setup error|Unable to import|required dependency numpy|_multiarray_umath|Traceback' }})
$probes = @(
  (Invoke-ProbeUrl -Name 'business_api_health' -Url '{quoted_health_url}'),
  (Invoke-ProbeUrl -Name 'production_releases_win_json' -Url '{PRODUCTION_FEED_URL}')
)
$ready = ($setupExitCode -eq 0) -and (-not $setupTimedOut) -and $selfTestOk -and $splashObserved -and $loginOrMain -and $taskbarEligible -and $taskbarAumid -and $minimizeRestore -and $secondForeground -and ($errorDialogs.Count -eq 0) -and (($probes | Where-Object {{ -not $_.ok }}).Count -eq 0)
$result = [ordered]@{{
  schema = 'costflow.signed_gui_acceptance.v1'; evidence_type = 'signed_gui'; release_version = '{RELEASE_VERSION}'
  terminal_status = if ($ready) {{ 'passed' }} else {{ 'failed' }}; ready = $ready
  binding = [ordered]@{{ commit=$expectedCommit; tree=$expectedTree; source_archive_sha256=$expectedSourceArchiveSha256 }}
  signer_thumbprint = $expectedSignerThumbprint
  input_manifest = [ordered]@{{ path=$inputManifestPath; sha256=$expectedManifestSha256 }}
  checks = [ordered]@{{
    setup_exit_code=$setupExitCode; setup_timed_out=$setupTimedOut; self_test=$selfTestOk
    splash=$splashObserved; login_or_main=$loginOrMain; taskbar=$taskbarEligible; aumid=$taskbarAumid
    minimize_restore=$minimizeRestore
    second_launch=[ordered]@{{ exited=$secondExited; exit_code=$secondExitCode; foregrounded_first=$secondForeground }}
    zero_error_dialogs=($errorDialogs.Count -eq 0); error_dialogs=@($errorDialogs); probes=@($probes)
  }}
}}
$result | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $resultPath -Encoding UTF8
$result | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $launchLog -Encoding UTF8
if (-not $ready) {{ exit 1 }}
"""
    script_path.write_text(text, encoding="utf-8")
    return script_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Phase 9 Windows Sandbox config.")
    parser.add_argument(
        "--output",
        default=str(DEFAULT_ARTIFACT_DIR / "CostFlow-Phase9-Clean.wsb"),
        help="Path to write the .wsb config.",
    )
    parser.add_argument(
        "--release-dir",
        default=str(ROOT / "release_out"),
        help="Host release_out directory to map into the sandbox.",
    )
    parser.add_argument(
        "--evidence-dir",
        default=str(DEFAULT_ARTIFACT_DIR / "sandbox_evidence"),
        help="Host directory to receive Sandbox acceptance evidence.",
    )
    parser.add_argument(
        "--signed-build-manifest",
        type=Path,
        required=True,
        help="Immutable costflow.signed_build.v1 manifest inside --release-dir.",
    )
    parser.add_argument(
        "--business-api-health-url",
        default=DEFAULT_BUSINESS_API_HEALTH_URL,
        help="Public HTTPS Business API health endpoint used by Sandbox acceptance.",
    )
    args = parser.parse_args()
    output = write_wsb_config(
        output_path=Path(args.output),
        release_dir=Path(args.release_dir),
        evidence_dir=Path(args.evidence_dir),
        signed_build_manifest=args.signed_build_manifest,
        business_api_health_url=args.business_api_health_url,
    )
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
