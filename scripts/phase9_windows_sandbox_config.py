"""Generate a Windows Sandbox config for Phase 9 clean-machine acceptance."""

from __future__ import annotations

import argparse
import html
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


@dataclass(frozen=True)
class SandboxMappedFolder:
    host_folder: Path
    sandbox_folder: str
    read_only: bool = True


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
    business_api_health_url: str = DEFAULT_BUSINESS_API_HEALTH_URL,
) -> Path:
    release_dir = release_dir or (repo_root / "release_out")
    evidence_dir = evidence_dir or (DEFAULT_ARTIFACT_DIR / "sandbox_evidence")
    release_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    release_dir = release_dir.resolve()
    evidence_dir = evidence_dir.resolve()
    write_sandbox_acceptance_script(
        release_dir=release_dir,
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
    script_path = release_dir / "Phase9-Sandbox-Acceptance.ps1"
    text = rf"""$ErrorActionPreference = 'Stop'
$releaseRoot = '{DEFAULT_SANDBOX_RELEASE_DIR}'
$evidenceRoot = '{DEFAULT_SANDBOX_EVIDENCE_DIR}'
New-Item -ItemType Directory -Force -Path $evidenceRoot | Out-Null
$manifest = Join-Path $evidenceRoot 'phase9_sandbox_manifest.json'
$installLog = Join-Path $evidenceRoot 'phase9_full_setup_install.log'
$installCertLog = Join-Path $env:APPDATA 'CostFlow\install-cert.log'
$installCertEvidenceLog = Join-Path $evidenceRoot 'install-cert.log'
$launchLog = Join-Path $evidenceRoot 'phase9_launch.log'
$appLogEvidenceRoot = Join-Path $evidenceRoot 'app_logs'
$screenshot = Join-Path $evidenceRoot 'phase9_desktop_after_launch.png'
Set-Content -LiteralPath (Join-Path $evidenceRoot 'phase9_sandbox_script_started.txt') -Value (Get-Date).ToString('o') -Encoding UTF8

Add-Type @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class CostFlowWindowProbe {{
  public delegate bool EnumWindowsProc(IntPtr window, IntPtr parameter);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc callback, IntPtr parameter);
  [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr window, EnumWindowsProc callback, IntPtr parameter);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr window);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr window, StringBuilder text, int count);
  public static string[] VisibleTextFor(int[] processIds) {{
    var wanted = new HashSet<int>(processIds);
    var results = new List<string>();
    EnumWindows((window, parameter) => {{
      uint processId;
      GetWindowThreadProcessId(window, out processId);
      if (!wanted.Contains((int)processId) || !IsWindowVisible(window)) return true;
      AddText(window, (int)processId, results);
      EnumChildWindows(window, (child, childParameter) => {{ AddText(child, (int)processId, results); return true; }}, IntPtr.Zero);
      return true;
    }}, IntPtr.Zero);
    return results.ToArray();
  }}
  private static void AddText(IntPtr window, int processId, List<string> results) {{
    var text = new StringBuilder(1024);
    GetWindowText(window, text, text.Capacity);
    if (text.Length > 0) results.Add(processId + ":" + text.ToString().Trim());
  }}
}}
'@

function Get-CostFlowLaunchHealth($ProcessIds) {{
  $texts = @()
  if (@($ProcessIds).Count -gt 0) {{
    $texts = @([CostFlowWindowProbe]::VisibleTextFor([int[]]$ProcessIds))
  }}
  $failureTexts = @($texts | Where-Object {{ $_ -match '(?i)Unhandled exception in script|numpy|_multiarray_umath' }})
  $mainWindowTexts = @($texts | Where-Object {{ $_ -match ':CostFlow_X$' }})
  [ordered]@{{
    main_window_visible = ($mainWindowTexts.Count -gt 0)
    failure_dialog_detected = ($failureTexts.Count -gt 0)
    window_text_count = $texts.Count
  }}
}}

function Invoke-ProbeUrl($Name, $Url) {{
  $attempts = @()
  foreach ($attempt in 1..2) {{
    $job = Start-Job -ScriptBlock {{
      param($ProbeUrl)
      try {{
        $response = Invoke-WebRequest -Uri $ProbeUrl -UseBasicParsing -TimeoutSec 20 -MaximumRedirection 5
        [ordered]@{{ ok = $true; status_code = [int]$response.StatusCode; error = $null }}
      }} catch {{
        $statusCode = $null
        if ($_.Exception.Response -and $_.Exception.Response.StatusCode) {{
          $statusCode = [int]$_.Exception.Response.StatusCode
        }}
        [ordered]@{{ ok = ($statusCode -ge 200 -and $statusCode -lt 500); status_code = $statusCode; error = $_.Exception.Message }}
      }}
    }} -ArgumentList $Url
    if (Wait-Job $job -Timeout 45) {{
      $result = Receive-Job $job
      Remove-Job $job -Force
      $attempts += [ordered]@{{ tool = 'Invoke-WebRequest'; attempt = $attempt; timed_out = $false; status_code = $result.status_code; error = $result.error }}
      if ($result.ok) {{
        return [ordered]@{{ name = $Name; url = $Url; ok = $true; status_code = $result.status_code; error = $null; attempts = @($attempts) }}
      }}
    }} else {{
      Stop-Job $job -ErrorAction SilentlyContinue
      Remove-Job $job -Force
      $attempts += [ordered]@{{ tool = 'Invoke-WebRequest'; attempt = $attempt; timed_out = $true; status_code = $null; error = 'probe timed out after 45 seconds' }}
    }}
    Start-Sleep -Seconds 3
  }}
  [ordered]@{{ name = $Name; url = $Url; ok = $false; status_code = $null; error = 'all probe attempts failed or timed out'; attempts = @($attempts) }}
}}

function Save-ScreenShot($Path) {{
  try {{
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
    $bitmap = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    $graphics.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
    $bitmap.Save($Path, [System.Drawing.Imaging.ImageFormat]::Png)
    $graphics.Dispose()
    $bitmap.Dispose()
    return $true
  }} catch {{
    Set-Content -LiteralPath (Join-Path $evidenceRoot 'phase9_screenshot_error.txt') -Value $_.Exception.Message -Encoding UTF8
    return $false
  }}
}}

$items = Get-ChildItem -LiteralPath $releaseRoot -File | Sort-Object Name | ForEach-Object {{
  $sig = if ($_.Extension -ieq '.exe') {{ Get-AuthenticodeSignature -LiteralPath $_.FullName }} else {{ $null }}
  [ordered]@{{
    name = $_.Name
    length = $_.Length
    sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash
    signature_status = if ($sig) {{ [string]$sig.Status }} else {{ $null }}
    signer_subject = if ($sig -and $sig.SignerCertificate) {{ $sig.SignerCertificate.Subject }} else {{ $null }}
  }}
}}
$setup = Join-Path $releaseRoot 'CostFlow-Full-Setup-2.2.0.exe'
$setupExitCode = $null
$setupTimedOut = $false
$installRoot = Join-Path $env:LOCALAPPDATA 'CostFlow'
$appExe = Join-Path $installRoot 'CostFlow.exe'
$bundleRoot = Join-Path $env:APPDATA 'CostFlow\bundles'
$translationModel = Join-Path $bundleRoot 'translation_model'
$ollamaRuntime = Join-Path $bundleRoot 'ollama_runtime'

if (Test-Path -LiteralPath $setup) {{
  $arguments = '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG="' + $installLog + '"'
  Set-Content -LiteralPath (Join-Path $evidenceRoot 'phase9_sandbox_setup_started.txt') -Value (Get-Date).ToString('o') -Encoding UTF8
  $process = Start-Process -FilePath $setup -ArgumentList $arguments -PassThru
  if ($process.WaitForExit(600000)) {{
    $setupExitCode = $process.ExitCode
  }} else {{
    $setupTimedOut = $true
    Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
  }}
}}

if (Test-Path -LiteralPath $installCertLog) {{
  Copy-Item -LiteralPath $installCertLog -Destination $installCertEvidenceLog -Force
}}

$launched = $false
$runningProcessIds = @()
$startedByScript = $false
$launchHealth = [ordered]@{{ main_window_visible = $false; failure_dialog_detected = $false; window_text_count = 0 }}
if (Test-Path -LiteralPath $appExe) {{
  try {{
    $existingProcesses = @(Get-Process -Name CostFlow -ErrorAction SilentlyContinue)
    if ($existingProcesses.Count -eq 0) {{
      $rootProcess = Start-Process -FilePath $appExe -PassThru
      $startedByScript = $true
      $rootProcessId = $rootProcess.Id
    }} else {{
      $rootProcessId = $null
    }}
    Start-Sleep -Seconds 90
    $runningProcesses = @(Get-Process -Name CostFlow -ErrorAction SilentlyContinue)
    $runningProcessIds = @($runningProcesses | ForEach-Object {{ $_.Id }})
    $launchHealth = Get-CostFlowLaunchHealth $runningProcessIds
    $launched = ($runningProcessIds.Count -gt 0) -and $launchHealth.main_window_visible -and (-not $launchHealth.failure_dialog_detected)
    "CostFlow started_by_script=$startedByScript; root_process_id=$rootProcessId; running_process_ids=$($runningProcessIds -join ','); main_window_visible=$($launchHealth.main_window_visible); failure_dialog_detected=$($launchHealth.failure_dialog_detected); ready=$launched" | Set-Content -LiteralPath $launchLog -Encoding UTF8
  }} catch {{
    "launch failed: $($_.Exception.Message)" | Set-Content -LiteralPath $launchLog -Encoding UTF8
  }}
}}

if (Test-Path -LiteralPath (Join-Path $env:APPDATA 'CostFlow\logs')) {{
  Copy-Item -LiteralPath (Join-Path $env:APPDATA 'CostFlow\logs') -Destination $appLogEvidenceRoot -Recurse -Force
}}

$screenshotOk = Save-ScreenShot $screenshot
$probes = @(
  (Invoke-ProbeUrl -Name 'business_api_health' -Url '{quoted_health_url}'),
  (Invoke-ProbeUrl -Name 'staging_releases_win_json' -Url 'https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/phase9-staging/velopack/releases.win.json')
)
[ordered]@{{
  generated_at = (Get-Date).ToString('o')
  release_root = $releaseRoot
  evidence_root = $evidenceRoot
  files = @($items)
  full_setup = [ordered]@{{
    path = $setup
    exists = (Test-Path -LiteralPath $setup)
    exit_code = $setupExitCode
    timed_out = $setupTimedOut
    log_path = $installLog
    install_cert_log_path = $installCertLog
    install_cert_evidence_log_path = $installCertEvidenceLog
    install_cert_log_copied = (Test-Path -LiteralPath $installCertEvidenceLog)
  }}
  install_checks = [ordered]@{{
    install_root = $installRoot
    app_exe_exists = (Test-Path -LiteralPath $appExe)
    translation_model_exists = (Test-Path -LiteralPath $translationModel)
    ollama_runtime_exists = (Test-Path -LiteralPath $ollamaRuntime)
  }}
  launch = [ordered]@{{
    attempted = (Test-Path -LiteralPath $appExe)
    started_by_script = $startedByScript
    running_after_20s = $launched
    wait_seconds = 90
    running_process_ids = @($runningProcessIds)
    main_window_visible = $launchHealth.main_window_visible
    failure_dialog_detected = $launchHealth.failure_dialog_detected
    window_text_count = $launchHealth.window_text_count
    log_path = $launchLog
    app_log_evidence_root = $appLogEvidenceRoot
  }}
  probes = @($probes)
  screenshot = [ordered]@{{
    path = $screenshot
    saved = $screenshotOk
  }}
  ready = (
    (Test-Path -LiteralPath $setup) -and
    ($setupExitCode -eq 0) -and
    (-not $setupTimedOut) -and
    (Test-Path -LiteralPath $appExe) -and
    (Test-Path -LiteralPath $translationModel) -and
    (Test-Path -LiteralPath $ollamaRuntime) -and
    $launched -and
    ($probes | Where-Object {{ -not $_.ok }}).Count -eq 0
  )
  checklist = @(
    'Full Setup exits with code 0',
    'CostFlow.exe exists under LOCALAPPDATA install root',
    'translation_model and ollama_runtime exist under APPDATA bundles',
    'first launch shows the CostFlow main window and no unhandled-exception or NumPy import dialog',
    'business API TLS health probe succeeds',
    'staging update feed releases.win.json is reachable',
    'desktop screenshot is saved in the evidence folder'
  )
}} | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $manifest -Encoding UTF8
Start-Process explorer.exe $evidenceRoot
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
        "--business-api-health-url",
        default=DEFAULT_BUSINESS_API_HEALTH_URL,
        help="Public HTTPS Business API health endpoint used by Sandbox acceptance.",
    )
    args = parser.parse_args()
    output = write_wsb_config(
        output_path=Path(args.output),
        release_dir=Path(args.release_dir),
        evidence_dir=Path(args.evidence_dir),
        business_api_health_url=args.business_api_health_url,
    )
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
