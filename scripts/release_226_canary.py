"""Fail-closed Windows update canary for the CostFlow 2.4.6 release.

The canary never reuses the user's installed CostFlow root.  Its concrete
runner stages immutable inputs into a new repository-external directory and
runs the 2.4.5 -> 2.4.6 Velopack transition inside Windows Sandbox.  The
sandbox is the isolation boundary for shortcuts, registry entries, application
data, processes, and the single-instance mutex.

Dry-run is the default.  The sandbox is launched only after the exact apply
confirmation is supplied.  An injected runner may be used by tests, but its
evidence is held to the same strict contract as the Windows Sandbox runner.
The immutable baseline Setup and application must retain the candidate's
selected signer; a different valid Authenticode signer does not qualify.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import ntpath
import re
import shlex
import shutil
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

try:
    from scripts import release_226_tail
except ImportError:  # Direct ``python scripts/release_226_canary.py`` execution.
    import release_226_tail  # type: ignore[no-redef]


ROOT = Path(__file__).resolve().parents[1]
RELEASE_VERSION = release_226_tail.RELEASE_VERSION
PREVIOUS_VERSION = release_226_tail.PREVIOUS_VERSION
PLAN_SCHEMA = "costflow.product_recovery_canary_plan.v1"
RUNNER_SCHEMA = "costflow.product_recovery_canary_runner.v1"
CANARY_SCHEMA = "costflow.product_recovery_canary.v1"
APPLY_CONFIRMATION = f"RUN COSTFLOW {PREVIOUS_VERSION} TO {RELEASE_VERSION} WINDOWS SANDBOX CANARY"
DEFAULT_SANDBOX_EXE = Path(r"C:\Windows\System32\WindowsSandbox.exe")
DEFAULT_CA_CERTIFICATE = Path(r"C:\CostFlowSigningCerts\costflow_ca.cer")
BASELINE_SETUP_NAME = f"CostFlow-win-Setup-{PREVIOUS_VERSION}.exe"
BASELINE_SETUP_BYTES = 184104448
BASELINE_SETUP_SHA256 = "93668959de068b78ea93143ae84fec8eecd05a8b8162fd7438e892dbbbd1d200"
BASELINE_FULL_BYTES = 179634551
BASELINE_FULL_SHA256 = "ab542df82b50007afa03dc59eeecf8ad8d6a41a8e127f3091574ab098c326048"
_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_SAFE_PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.nupkg", re.IGNORECASE)


class CanaryError(RuntimeError):
    """A sanitized, observable release-canary failure."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _require_hex(value: object, length: int, *, field: str) -> str:
    clean = str(value or "").strip().lower()
    matcher = _HEX40 if length == 40 else _HEX64
    if matcher.fullmatch(clean) is None:
        raise CanaryError(f"{field} must be a {length}-character hexadecimal value")
    return clean


def _mapping(value: object, *, field: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise CanaryError(f"{field} must be an object")
    return dict(value)


def _load_json(path: Path, *, label: str) -> dict[str, Any]:
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise CanaryError(f"{label} is missing: {resolved}")
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CanaryError(f"{label} is unreadable: {resolved}") from exc
    return _mapping(payload, field=label)


def _descriptor(path: Path) -> dict[str, Any]:
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise CanaryError(f"bound file is missing: {resolved}")
    return {
        "path": str(resolved),
        "bytes": resolved.stat().st_size,
        "sha256": _sha256(resolved),
    }


def _validated_descriptor(value: object, *, label: str) -> dict[str, Any]:
    raw = _mapping(value, field=label)
    path = Path(str(raw.get("path") or "")).resolve()
    actual = _descriptor(path)
    try:
        declared_bytes = int(raw.get("bytes"))
    except (TypeError, ValueError) as exc:
        raise CanaryError(f"{label}.bytes is invalid") from exc
    declared_sha = _require_hex(raw.get("sha256"), 64, field=f"{label}.sha256")
    if declared_bytes != actual["bytes"] or declared_sha != actual["sha256"]:
        raise CanaryError(f"{label} changed after it was bound")
    result = {**raw, **actual}
    if "name" in raw:
        name = str(raw.get("name") or "").strip()
        if name != path.name:
            raise CanaryError(f"{label}.name does not match its path")
        result["name"] = name
    return result


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True


def _validate_test_root(path: Path) -> Path:
    resolved = Path(path).resolve()
    if _is_within(resolved, ROOT):
        raise ValueError("canary test root must be outside the repository")
    if resolved == resolved.anchor or len(resolved.parts) < 3:
        raise ValueError("canary test root is too broad")
    if resolved.exists():
        raise ValueError("canary test root must not already exist")
    return resolved


def _public_feed_url(destination: Mapping[str, Any]) -> str:
    if destination.get("provider") != "tencent-cos":
        raise CanaryError("prepared destination is not Tencent COS")
    if destination.get("environment") != "production":
        raise CanaryError("canary requires the production destination")
    bucket = str(destination.get("bucket") or "").strip()
    region = str(destination.get("region") or "").strip()
    prefix = str(destination.get("prefix") or "").strip("/")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", bucket):
        raise CanaryError("prepared COS bucket is invalid")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", region):
        raise CanaryError("prepared COS region is invalid")
    if "\\" in prefix or (
        prefix and any(part in {"", ".", ".."} for part in prefix.split("/"))
    ):
        raise CanaryError("prepared COS prefix is invalid")
    base = f"https://{bucket}.cos.{region}.myqcloud.com"
    if prefix:
        base += "/" + "/".join(quote(part, safe="") for part in prefix.split("/"))
    return base + "/releases.win.json"


def build_canary_context(
    *,
    signed_build_path: Path,
    prepared_manifest_path: Path,
    feed_readback_path: Path,
    test_root: Path,
    updater_path: Path,
    baseline_setup_path: Path,
    ca_certificate_path: Path | None = None,
) -> dict[str, Any]:
    """Revalidate every pre-canary input and return a serializable context."""

    if (
        release_226_tail.RELEASE_VERSION != RELEASE_VERSION
        or release_226_tail.PREVIOUS_VERSION != PREVIOUS_VERSION
    ):
        raise CanaryError("release-tail version constants do not match the canary")
    prepared_path = Path(prepared_manifest_path).resolve()
    prepared = release_226_tail.load_prepared_manifest(prepared_path)
    release_226_tail._validate_feed_readback(
        Path(feed_readback_path),
        prepared_path=prepared_path,
        prepared=prepared,
    )

    signed = _validated_descriptor(prepared.get("signed_build"), label="signed build")
    if Path(signed_build_path).resolve() != Path(signed["path"]):
        raise CanaryError("signed build path does not match the prepared manifest")
    feed_readback = _descriptor(Path(feed_readback_path))
    prepared_descriptor = _descriptor(prepared_path)
    baseline = _validated_descriptor(prepared.get("baseline"), label="2.4.5 baseline")
    baseline_setup = _baseline_setup_descriptor(baseline_setup_path)
    if baseline.get("label") != "baseline_full_nupkg":
        raise CanaryError("prepared baseline is not the 2.4.5 Full package")

    package_rows: dict[str, dict[str, Any]] = {}
    for raw in prepared.get("assets") or []:
        row = _mapping(raw, field="prepared asset")
        label = str(row.get("label") or "")
        if label not in {"full_nupkg", "delta_nupkg", "feed"}:
            continue
        package_rows[label] = _validated_descriptor(row, label=f"prepared {label}")
    if set(package_rows) != {"full_nupkg", "delta_nupkg", "feed"}:
        raise CanaryError("prepared update package/feed set is incomplete")
    for label in ("full_nupkg", "delta_nupkg"):
        name = str(package_rows[label].get("name") or "")
        if _SAFE_PACKAGE.fullmatch(name) is None:
            raise CanaryError(f"prepared {label} name is unsafe")
    full_package = package_rows["full_nupkg"]
    expected_image = _package_executable(full_package)
    expected_baseline_image = _package_executable(baseline)
    feed = package_rows["feed"]
    if feed.get("name") != "releases.win.json" or prepared.get("feed") != next(
        raw for raw in prepared["assets"] if raw.get("label") == "feed"
    ):
        raise CanaryError("prepared feed identity is inconsistent")

    destination = _mapping(prepared.get("destination"), field="prepared destination")
    feed_url = _public_feed_url(destination)
    resolved_updater = Path(updater_path).resolve()
    updater = _descriptor(resolved_updater)
    if resolved_updater.name.casefold() != "update.exe":
        raise CanaryError("Velopack updater must be named Update.exe")

    root = _validate_test_root(test_root)
    updater_install_root = resolved_updater.parent
    source_is_live_install = (
        (updater_install_root / "current").is_dir()
        and (updater_install_root / "packages").is_dir()
    )
    if _is_within(resolved_updater, root) or (
        source_is_live_install and _is_within(root, updater_install_root)
    ):
        raise CanaryError("canary test root overlaps the source updater")
    ca: dict[str, Any] | None = None
    if ca_certificate_path is not None:
        ca = _descriptor(Path(ca_certificate_path))
        if Path(ca["path"]).suffix.casefold() not in {".cer", ".crt"}:
            raise CanaryError("canary CA certificate must be a .cer or .crt file")

    context: dict[str, Any] = {
        "schema": PLAN_SCHEMA,
        "release_version": RELEASE_VERSION,
        "previous_release_version": PREVIOUS_VERSION,
        "binding": dict(prepared["binding"]),
        "asset_set_sha256": _require_hex(
            prepared.get("asset_set_sha256"),
            64,
            field="prepared.asset_set_sha256",
        ),
        "signer_thumbprint": _require_hex(
            prepared.get("signer_thumbprint"),
            40,
            field="prepared.signer_thumbprint",
        ).upper(),
        "signed_build": signed,
        "prepared_manifest": prepared_descriptor,
        "feed_readback": feed_readback,
        "destination": destination,
        "feed_url": feed_url,
        "feed": feed,
        "baseline": baseline,
        "baseline_setup": baseline_setup,
        "packages": {
            "full_nupkg": package_rows["full_nupkg"],
            "delta_nupkg": package_rows["delta_nupkg"],
        },
        "expected_installed_image": expected_image,
        "expected_baseline_image": expected_baseline_image,
        "updater": updater,
        "ca_certificate": ca,
        "test_root": str(root),
        "execution_boundary": "windows-sandbox",
        "operator_steps": [
            "In Windows Sandbox, sign in to the verified 2.4.5 CostFlow client.",
            "Use Check for updates and accept Download/Install, or accept the update prompt.",
            "Allow the shipping updater to restart 2.4.6; sign in again if requested.",
            "Do not run Update.exe or copy packages manually; logs and exact bytes decide acceptance.",
        ],
        "remote_writes": False,
    }
    context["context_sha256"] = _canonical_sha256(context)
    return context


def plan_prepared_upgrade(assembly: dict[str, Any]) -> dict[str, Any]:
    """Plan a future current-source fixture; no staging, store or process calls.

    The historical 2.4.5 canary remains frozen. Use the actually retained 2.4.6
    installer/full package for a greater-version candidate, never a substitute
    for the unavailable original 2.4.5 installer.
    """
    try:
        from scripts import release_signing_preflight as signing
        from scripts.cloud_release_assets import known_asset
        from scripts.release_226_feed import release_versions
    except ImportError:
        import release_signing_preflight as signing
        from cloud_release_assets import known_asset
        from release_226_feed import release_versions
    from costflow.services.package_content import package_content_digest

    signing._require(assembly.get("schema") == "costflow.prepared_assembly_readback.v1"
                     and assembly.get("assembly_bindings_match") is True
                     and assembly.get("previous_version") == "2.4.6"
                     and all(assembly.get(key) is False for key in signing._disabled()),
                     "Disabled assembly readback required")
    version, previous = release_versions(assembly["source"]["release_version"], "2.4.6")
    assets = {row["label"]: row for row in assembly["assets"]}
    signing._require(len(assembly["assets"]) == 7 and set(assets) == release_226_tail._REQUIRED_ASSET_LABELS,
                     "Complete assembly assets required")
    for row in assets.values():
        signing._bound_public_file(row)
    baseline = assets["baseline_full_nupkg"]
    retained_full, retained_setup = known_asset(598034912), known_asset(598034903)
    signing._require(baseline["bytes"] == retained_full["bytes"]
                     and baseline["sha256"] == retained_full["sha256"],
                     "Fixture baseline must equal retained immutable v2.4.6 full package")
    baseline_content = package_content_digest(Path(baseline["path"]))
    try:
        baseline_image = _package_executable(baseline)
        target_image = _package_executable(assets["full_nupkg"])
    except CanaryError:
        raise ValueError("Fixture package image readback failed") from None
    signing._require(target_image != baseline_image, "Upgrade fixture requires changed target image")
    return {"schema": "costflow.prepared_upgrade_fixture_plan.v1", "ready": False,
            "source": assembly["source"], "from_version": previous, "to_version": version,
            "asset_set_sha256": assembly["asset_set_sha256"],
            "required_baseline_setup": retained_setup, "retained_baseline_full": retained_full,
            "baseline_content_digest": baseline_content, "baseline_image": baseline_image,
            "target_content_digest": assembly["full_nupkg"]["content_digest"], "target_image": target_image,
            "rollback_inputs": {"setup": retained_setup, "full_nupkg": baseline,
                                "previous_feed": assembly["previous_feed"],
                                "user_state": "synthetic fixture backup before candidate launch"},
            "required_approvals": [
                "exact disposable Windows target and internal-CA trust scope",
                "native run/cost cap with zero added spend confirmed before activation"],
            "cases": [
                {"id": "native_signatures", "check": "Exact selected signer and revocation-valid chain on every application target, Setup and FullSetup; SignTool /pa /all /tw exit 0 and verified RFC3161 SHA-256 timestamps."},
                {"id": "fresh_setup", "check": "Run the actual candidate Velopack Setup in a fresh isolated target; installed all-member content, image and baked version equal the bound full package."},
                {"id": "fresh_full_setup", "check": "Run actual FullSetup in a second fresh isolated target; verify its bundled Setup/public CA identity and installed target. Machine Root/TrustedPublisher writes require the explicit trust approval."},
                {"id": "gui_delta_upgrade", "check": "Install retained 2.4.6 Setup, seed synthetic user state, then use the shipping update UI with a private fixture feed. Observe delta path, target restart/version/content and unchanged user state; manual patch/apply is insufficient."},
                {"id": "gui_full_fallback", "check": "Reset a separate baseline fixture, make delta unavailable, use the same shipping UI and observe verified full-package fallback. Require target content and unchanged user state."},
                {"id": "tampered_rejection", "check": "Reset a baseline fixture; offer wrong hashes, truncated packages and wrong target content. Require visible rejection or independently verified full fallback, no unverified apply, and no user-state drift."},
                {"id": "rollback", "check": "Restore original synthetic user-state backup and original 2.4.6 code using retained genuine Setup/full package in the disposable target. Read back baseline image/content/version and user state. Feed restoration alone is insufficient; production database downgrade compatibility stays open."}],
            "network_executed": False, "files_staged": False, "processes_launched": False,
            "trust_store_changed": False, "production_writes": False,
            "native_install_upgrade_rollback_qualified": False, **signing._disabled()}


def _baseline_setup_descriptor(path: Path) -> dict[str, Any]:
    """Bind the immutable published v2.4.5 installer, never a rebuilt setup."""

    descriptor = _descriptor(Path(path))
    if (Path(descriptor["path"]).name != BASELINE_SETUP_NAME
            or descriptor["bytes"] != BASELINE_SETUP_BYTES
            or descriptor["sha256"] != BASELINE_SETUP_SHA256):
        raise CanaryError("baseline Setup differs from the immutable v2.4.5 signed asset")
    return {**descriptor, "name": BASELINE_SETUP_NAME}


def _package_executable(package: Mapping[str, Any]) -> dict[str, Any]:
    """Read the executable identity without changing either signed package."""

    full_package_path = Path(package["path"])
    try:
        with zipfile.ZipFile(full_package_path) as archive:
            entries = [
                entry for entry in archive.infolist()
                if entry.filename == "lib/app/CostFlow.exe" and not entry.is_dir()
            ]
            if len(entries) != 1 or entries[0].file_size <= 0:
                raise CanaryError("signed full package must contain one nonempty CostFlow.exe")
            digest = hashlib.sha256()
            image_bytes = 0
            with archive.open(entries[0]) as executable:
                while chunk := executable.read(1024 * 1024):
                    digest.update(chunk)
                    image_bytes += len(chunk)
            expected_image = {"bytes": image_bytes, "sha256": digest.hexdigest()}
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise CanaryError("signed full package executable is unreadable") from exc
    if _sha256(full_package_path) != package["sha256"]:
        raise CanaryError("signed full package changed while reading its executable")
    return expected_image


_SANDBOX_POWERSHELL = r"""$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$inputRoot = 'C:\CostFlowCanaryInput'
$evidenceRoot = 'C:\CostFlowCanaryEvidence'
$workRoot = 'C:\CostFlowCanary'
$installRoot = Join-Path $workRoot 'install'
$packageDir = Join-Path $installRoot 'packages'
$downloadDir = Join-Path $workRoot 'downloads'
$inputPath = Join-Path $inputRoot 'canary-input.json'
$resultPath = Join-Path $evidenceRoot 'runner-evidence.json'
$failedStep = 'bootstrap'
$first = $null
$second = $null
$baselineProcess = $null
$canaryObservations = [ordered]@{ powershell_version=$PSVersionTable.PSVersion.ToString() }
$utf8 = New-Object System.Text.UTF8Encoding($false)

function Write-JsonAtomic($Payload) {
  New-Item -ItemType Directory -Force -Path $evidenceRoot | Out-Null
  $temporary = Join-Path $evidenceRoot 'runner-evidence.json.part'
  [System.IO.File]::WriteAllText($temporary, ($Payload | ConvertTo-Json -Depth 30), $utf8)
  Move-Item -LiteralPath $temporary -Destination $resultPath
}
function Assert-Hash($Path, $Expected, $Label) {
  $present = Test-Path -LiteralPath $Path -PathType Leaf
  $observation = [ordered]@{ exists=$present; expected_sha256=([string]$Expected).ToLowerInvariant() }
  $script:canaryObservations[($script:failedStep + ':' + $Label)] = $observation
  if (-not $present) { throw "$Label missing" }
  $actual = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
  $observation.actual_sha256 = $actual
  if ($actual -ne ([string]$Expected).ToLowerInvariant()) { throw "$Label hash mismatch" }
}
function Get-Version($Root) {
  $path = Join-Path $Root 'current\sq.version'
  $present = Test-Path -LiteralPath $path -PathType Leaf
  $script:canaryObservations.version_file_exists = $present
  if (-not $present) { return '' }
  if ($script:failedStep -in @('baseline_version','shipping_update_readback')) {
    $name = if ($script:failedStep -eq 'baseline_version') { 'baseline.sq.version' } else { 'candidate.sq.version' }
    $script:canaryObservations[$name] = Save-ClientLog $path $name
  }
  [xml]$xml = Get-Content -LiteralPath $path -Raw -Encoding UTF8
  return [string]$xml.package.metadata.version
}
function Get-InstalledProcesses($Executable) {
  @(Get-Process -Name CostFlow -ErrorAction SilentlyContinue | Where-Object {
    try { ([System.IO.Path]::GetFullPath($_.Path)).Equals([System.IO.Path]::GetFullPath($Executable), [System.StringComparison]::OrdinalIgnoreCase) } catch { $false }
  })
}
function Get-PackageDescriptor($Path, $Expected) {
  Assert-Hash $Path $Expected.sha256 'shipping client package'
  $size = (Get-Item -LiteralPath $Path).Length
  if ($size -ne [int64]$Expected.bytes) { throw 'shipping client package size mismatch' }
  [ordered]@{ name=[System.IO.Path]::GetFileName($Path); bytes=$size; sha256=(Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
}
function Save-ClientLog($Source, $Name) {
  if (-not (Test-Path -LiteralPath $Source -PathType Leaf) -or (Get-Item -LiteralPath $Source).Length -le 0) { throw 'shipping client log missing' }
  $destination = Join-Path $evidenceRoot $Name
  if (Test-Path -LiteralPath $destination) { throw 'shipping client log evidence already exists' }
  Copy-Item -LiteralPath $Source -Destination $destination
  [ordered]@{ path=(Join-Path (Join-Path ([string]$canaryInput.host_test_root) 'evidence') $Name); bytes=(Get-Item -LiteralPath $destination).Length; sha256=(Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash.ToLowerInvariant() }
}
function Save-PublicFeed($Uri, $Destination) {
  # One request using system TLS/proxy policy. Never retry, redirect or replace
  # the shipping application's own later feed/package download.
  $request = [System.Net.HttpWebRequest]::Create($Uri)
  $request.AllowAutoRedirect = $false
  $request.Timeout = 60000
  $request.ReadWriteTimeout = 60000
  $request.Headers['Cache-Control'] = 'no-cache, no-store'
  $response = $null; $inputStream = $null; $outputStream = $null
  try {
    $response = $request.GetResponse()
    if ([int]$response.StatusCode -ne 200) { throw 'feed HTTP status invalid' }
    $inputStream = $response.GetResponseStream()
    $outputStream = [System.IO.File]::Open($Destination, [System.IO.FileMode]::CreateNew)
    $inputStream.CopyTo($outputStream)
  } finally {
    if ($outputStream) { $outputStream.Dispose() }
    if ($inputStream) { $inputStream.Dispose() }
    if ($response) { $response.Close() }
  }
}
function Initialize-SandboxNetwork {
  if ($env:USERNAME -ne 'WDAGUtilityAccount') { throw 'network setup requires Windows Sandbox guest' }
  $settingsPath = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
  $settings = Get-ItemProperty -LiteralPath $settingsPath
  $script:canaryObservations.guest_loopback_proxy_disabled = $false
  # A host loopback listener is unreachable from the disposable guest. Keep
  # real remote proxies and all host configuration unchanged.
  if ($settings.ProxyEnable -eq 1 -and [string]$settings.ProxyServer -match '^(127\.0\.0\.1|localhost):[0-9]+$') {
    Set-ItemProperty -LiteralPath $settingsPath -Name ProxyEnable -Value 0
    if ((Get-ItemProperty -LiteralPath $settingsPath).ProxyEnable -ne 0) { throw 'guest proxy readback failed' }
    [System.Net.WebRequest]::DefaultWebProxy = New-Object System.Net.WebProxy
    $script:canaryObservations.guest_loopback_proxy_disabled = $true
  }
}

Add-Type @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class CostFlowCanaryWindowProbe {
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
  public static long FindMainWindow(int[] processIds) {
    var wanted = new HashSet<int>(processIds); IntPtr found = IntPtr.Zero;
    EnumWindows((window, parameter) => { uint pid; GetWindowThreadProcessId(window, out pid); var title = new StringBuilder(512); GetWindowText(window, title, title.Capacity); if (wanted.Contains((int)pid) && IsWindowVisible(window) && title.ToString().Trim() == "CostFlow_X" && GetWindow(window, 4) == IntPtr.Zero) { found = window; return false; } return true; }, IntPtr.Zero);
    return found.ToInt64();
  }
  public static int ProcessId(long value) { uint pid; GetWindowThreadProcessId(new IntPtr(value), out pid); return (int)pid; }
  public static bool Minimize(long value) { var window = new IntPtr(value); ShowWindow(window, 6); return IsIconic(window); }
  public static bool IsRestoredAndForeground(long value) { var window = new IntPtr(value); return !IsIconic(window) && GetForegroundWindow() == window; }
}
'@

$result = [ordered]@{
  schema = 'costflow.product_recovery_canary_runner.v1'
  terminal_status = 'failed'
  execution_boundary = 'windows-sandbox'
  failed_step = $failedStep
  verified_at = [DateTime]::UtcNow.ToString('o')
}
try {
  $failedStep = 'sandbox_network_setup'
  Initialize-SandboxNetwork
  $failedStep = 'input_validation'
  $canaryInput = Get-Content -LiteralPath $inputPath -Raw | ConvertFrom-Json
  $result.context_sha256 = [string]$canaryInput.context_sha256
  $result.test_root = [string]$canaryInput.host_test_root
  $updater = Join-Path $inputRoot 'Update.exe'
  $baseline = Join-Path $inputRoot 'CostFlow-2.4.5-full.nupkg'
  $baselineSetup = Join-Path $inputRoot ([string]$canaryInput.baseline_setup.name)
  Assert-Hash $updater $canaryInput.updater.sha256 'updater'
  Assert-Hash $baseline $canaryInput.baseline.sha256 'baseline'
  Assert-Hash $baselineSetup $canaryInput.baseline_setup.sha256 'baseline Setup'
  if ((Get-Item -LiteralPath $baselineSetup).Length -ne [int64]$canaryInput.baseline_setup.bytes) { throw 'baseline Setup size mismatch' }
  if ($null -eq $canaryInput.ca_certificate) { throw 'trusted CA input missing' }
  $caPath = Join-Path $inputRoot 'costflow-ca.cer'
  Assert-Hash $caPath $canaryInput.ca_certificate.sha256 'CA certificate'
  & certutil.exe -addstore -f Root $caPath | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'root CA import failed' }
  & certutil.exe -addstore -f TrustedPublisher $caPath | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'publisher CA import failed' }
  $updaterSignature = Get-AuthenticodeSignature -LiteralPath $updater
  if ($updaterSignature.Status -ne 'Valid') { throw 'updater Authenticode invalid' }
  $setupSignature = Get-AuthenticodeSignature -LiteralPath $baselineSetup
  $canaryObservations.baseline_setup_signature = [string]$setupSignature.Status
  $canaryObservations.baseline_setup_signature_message = [string]$setupSignature.StatusMessage
  $canaryObservations.baseline_setup_signer = [string]$setupSignature.SignerCertificate.Thumbprint
  if ($setupSignature.Status -ne 'Valid') { throw 'baseline Setup Authenticode invalid' }
  if (-not $canaryInput.baseline_only -and $setupSignature.SignerCertificate.Thumbprint -ne [string]$canaryInput.signer_thumbprint) { throw 'baseline Setup signer continuity mismatch' }
  $clientLogRoot = Join-Path $env:APPDATA 'CostFlow'
  $clientUpdateLog = Join-Path $clientLogRoot 'update.log'
  $clientNativeLog = Join-Path $clientLogRoot 'velopack.log'
  if ((Test-Path -LiteralPath $clientUpdateLog) -or (Test-Path -LiteralPath $clientNativeLog)) { throw 'shipping updater logs are not fresh' }

  $failedStep = 'baseline_install'
  if (Test-Path -LiteralPath $installRoot) { throw 'baseline install root already exists' }
  New-Item -ItemType Directory -Force -Path $downloadDir,$evidenceRoot | Out-Null
  $setupLog = Join-Path $evidenceRoot 'baseline.setup.log'
  $setupProcess = Start-Process -FilePath $baselineSetup -ArgumentList @('--silent','--installto',$installRoot,'--log',$setupLog) -WindowStyle Hidden -PassThru
  $setupHandle = $setupProcess.Handle
  $failedStep = 'baseline_setup_wait'
  $setupWaited = $setupProcess.WaitForExit(600000)
  $canaryObservations.setup_pid = $setupProcess.Id
  $canaryObservations.setup_waited = $setupWaited
  if (-not $setupWaited) { Stop-Process -Id $setupProcess.Id -Force -ErrorAction SilentlyContinue; throw 'baseline Setup timeout' }
  $failedStep = 'baseline_setup_exit'
  $setupExitCode = $setupProcess.ExitCode
  $canaryObservations.setup_exit_code = $setupExitCode
  if ($null -eq $setupExitCode -or $setupExitCode -ne 0) { throw 'baseline Setup exit code is missing or failed' }
  $failedStep = 'baseline_version'
  $baselineVersion = Get-Version $installRoot
  $canaryObservations.baseline_version = $baselineVersion
  $canaryObservations.expected_baseline_version = [string]$canaryInput.previous_release_version
  if ($baselineVersion -ne [string]$canaryInput.previous_release_version) { throw 'baseline version mismatch' }
  $failedStep = 'baseline_updater_hash'
  $installedUpdater = Join-Path $installRoot 'Update.exe'
  $installedUpdaterSignature = Get-AuthenticodeSignature -LiteralPath $installedUpdater
  $canaryObservations.baseline_updater_signature = [string]$installedUpdaterSignature.Status
  if ($installedUpdaterSignature.Status -ne 'Valid') { throw 'installed baseline updater Authenticode invalid' }
  $canaryObservations.baseline_native_updater = Save-ClientLog $installedUpdater 'baseline.native-updater.exe'
  Assert-Hash $installedUpdater $canaryInput.updater.sha256 'installed updater'
  $failedStep = 'baseline_package_hash'
  $seededBaseline = Join-Path $packageDir 'CostFlow-2.4.5-full.nupkg'
  Assert-Hash $seededBaseline $canaryInput.baseline.sha256 'seeded 2.4.5 package'
  $failedStep = 'baseline_exe_hash'
  $appExe = Join-Path $installRoot 'current\CostFlow.exe'
  Assert-Hash $appExe $canaryInput.expected_baseline_image.sha256 'baseline signed executable'
  $canaryObservations.baseline_exe_bytes = (Get-Item -LiteralPath $appExe).Length
  $canaryObservations.expected_baseline_exe_bytes = [int64]$canaryInput.expected_baseline_image.bytes
  if ((Get-Item -LiteralPath $appExe).Length -ne [int64]$canaryInput.expected_baseline_image.bytes) { throw 'baseline executable size mismatch' }
  $failedStep = 'baseline_exe_signature'
  $baselineSignature = Get-AuthenticodeSignature -LiteralPath $appExe
  $canaryObservations.baseline_exe_signature = [string]$baselineSignature.Status
  $canaryObservations.baseline_exe_signer = [string]$baselineSignature.SignerCertificate.Thumbprint
  if ($baselineSignature.Status -ne 'Valid') { throw 'baseline executable Authenticode invalid' }
  if ($baselineSignature.SignerCertificate.Thumbprint -ne $setupSignature.SignerCertificate.Thumbprint) { throw 'baseline executable signer continuity mismatch' }
  $baselineImage = [ordered]@{ path=$appExe; bytes=(Get-Item -LiteralPath $appExe).Length; sha256=(Get-FileHash -LiteralPath $appExe -Algorithm SHA256).Hash.ToLowerInvariant(); authenticode_status=[string]$baselineSignature.Status; signer_thumbprint=[string]$baselineSignature.SignerCertificate.Thumbprint }
  $baselineSetupWitness = [ordered]@{ name=[string]$canaryInput.baseline_setup.name; bytes=[int64]$canaryInput.baseline_setup.bytes; sha256=[string]$canaryInput.baseline_setup.sha256; source_sha256_after=(Get-FileHash -LiteralPath $baselineSetup -Algorithm SHA256).Hash.ToLowerInvariant(); authenticode_status=[string]$setupSignature.Status; signer_thumbprint=[string]$setupSignature.SignerCertificate.Thumbprint }

  if ($canaryInput.baseline_only) {
    $result = [ordered]@{
      schema='costflow.baseline_install_rehearsal.v1'; terminal_status='passed'; execution_boundary='windows-sandbox'
      test_root=[string]$canaryInput.host_test_root; context_sha256=[string]$canaryInput.context_sha256
      baseline_installed_version=$baselineVersion; baseline_image=$baselineImage; baseline_setup=$baselineSetupWitness
      baseline_package=Get-PackageDescriptor $seededBaseline $canaryInput.baseline
      updater=[ordered]@{ source_sha256=[string]$canaryInput.updater.sha256; source_sha256_after=(Get-FileHash -LiteralPath $updater -Algorithm SHA256).Hash.ToLowerInvariant(); authenticode_status=[string]$updaterSignature.Status; signer_thumbprint=[string]$updaterSignature.SignerCertificate.Thumbprint }
      candidate_downloaded=$false; gui_started=$false; production_writes=$false
    }
  } else {
  $failedStep = 'feed_check'
  $challenge = [Guid]::NewGuid().ToString('N')
  $feedDownload = Join-Path $downloadDir 'releases.win.json'
  $feedUri = [string]$canaryInput.feed_url + '?costflow_canary=' + $challenge
  Save-PublicFeed $feedUri $feedDownload
  Assert-Hash $feedDownload $canaryInput.feed.sha256 'production feed'
  if ((Get-Item -LiteralPath $feedDownload).Length -ne [int64]$canaryInput.feed.bytes) { throw 'feed size mismatch' }
  $feed = Get-Content -LiteralPath $feedDownload -Raw | ConvertFrom-Json
  $rows = @($feed.Assets)
  $candidateRows = @($rows | Where-Object { $_.PackageId -eq 'CostFlow' -and $_.Version -eq [string]$canaryInput.release_version })
  if ($candidateRows.Count -ne 2) { throw 'candidate feed row count invalid' }
  foreach ($label in @('full_nupkg','delta_nupkg')) {
    $expected = $canaryInput.packages.$label
    $expectedType = if ($label -eq 'full_nupkg') { 'Full' } else { 'Delta' }
    $matches = @($candidateRows | Where-Object {
      $_.Type -eq $expectedType -and $_.FileName -eq $expected.name -and
      [int64]$_.Size -eq [int64]$expected.bytes -and
      ([string]$_.SHA256).ToLowerInvariant() -eq ([string]$expected.sha256).ToLowerInvariant()
    })
    if ($matches.Count -ne 1) { throw "$label feed binding mismatch" }
  }
  $prior = @($rows | Where-Object { $_.PackageId -eq 'CostFlow' -and $_.Version -eq [string]$canaryInput.previous_release_version -and $_.Type -eq 'Full' })
  if ($prior.Count -ne 1) { throw 'previous Full feed row invalid' }

  $failedStep = 'attended_baseline_gui'
  $env:COSTFLOW_MANIFEST_URL = ([string]$canaryInput.feed_url).Substring(0, ([string]$canaryInput.feed_url).LastIndexOf('/'))
  $instructionsPath = Join-Path $workRoot 'ATTENDED-CANARY.txt'
  [System.IO.File]::WriteAllText($instructionsPath, (($canaryInput.operator_steps -join "`r`n") + "`r`nTimeout: 15 minutes. Only use this isolated Sandbox client."), $utf8)
  $canaryObservations.operator_instructions = [ordered]@{
    mode='written-file-and-attended-operator'
    sha256=(Get-FileHash -LiteralPath $instructionsPath -Algorithm SHA256).Hash.ToLowerInvariant()
  }
  $baselineProcess = Start-Process -FilePath $appExe -PassThru
  $deadline = [DateTime]::UtcNow.AddSeconds(900)
  $baselineHwnd = 0
  while ([DateTime]::UtcNow -lt $deadline -and $baselineHwnd -eq 0) {
    if ((Get-Version $installRoot) -ne [string]$canaryInput.previous_release_version) { throw 'baseline GUI was not witnessed before update' }
    $ids = @(Get-InstalledProcesses $appExe | ForEach-Object { $_.Id })
    if ($ids.Count -gt 0) { $baselineHwnd = [CostFlowCanaryWindowProbe]::FindMainWindow([int[]]$ids) }
    Start-Sleep -Milliseconds 200
  }
  if ($baselineHwnd -eq 0) { throw 'attended 2.4.5 login/main GUI timed out' }
  $baselinePid = [CostFlowCanaryWindowProbe]::ProcessId($baselineHwnd)
  $baselineProcess = Get-Process -Id $baselinePid -ErrorAction Stop
  $failedStep = 'attended_shipping_update'
  $applyPids = New-Object 'System.Collections.Generic.HashSet[int]'
  $mainHwnd = 0
  while ([DateTime]::UtcNow -lt $deadline -and $mainHwnd -eq 0) {
    foreach ($updateProcess in @(Get-Process -Name Update -ErrorAction SilentlyContinue)) {
      if ($updateProcess.Path -and ([System.IO.Path]::GetFullPath($updateProcess.Path)).Equals($installedUpdater, [System.StringComparison]::OrdinalIgnoreCase)) {
        $updateInfo = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $updateProcess.Id) -ErrorAction SilentlyContinue
        if ($updateInfo -and [int]$updateInfo.ParentProcessId -eq $baselinePid -and [string]$updateInfo.CommandLine -match '\bapply\b' -and [string]$updateInfo.CommandLine -match ('--waitPid\s+' + $baselinePid + '(?:\s|$)')) { $null = $applyPids.Add($updateProcess.Id) }
      }
    }
    if ((Get-Version $installRoot) -eq [string]$canaryInput.release_version -and -not (Get-Process -Id $baselinePid -ErrorAction SilentlyContinue)) {
      $ids = @(Get-InstalledProcesses $appExe | ForEach-Object { $_.Id })
      if ($ids.Count -gt 0) { $mainHwnd = [CostFlowCanaryWindowProbe]::FindMainWindow([int[]]$ids) }
    }
    Start-Sleep -Milliseconds 200
  }
  if ($mainHwnd -eq 0) { throw 'shipping updater did not restart the candidate GUI before timeout' }
  $mainPid = [CostFlowCanaryWindowProbe]::ProcessId($mainHwnd)
  $first = Get-Process -Id $mainPid -ErrorAction Stop
  if ($mainPid -eq $baselinePid) { throw 'shipping updater did not replace the baseline process' }
  $candidateProcessInfo = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $mainPid)
  $candidateParentPid = [int]$candidateProcessInfo.ParentProcessId
  if (-not $applyPids.Contains($candidateParentPid)) { throw 'candidate GUI was not auto-restarted by the observed shipping apply process' }
  $failedStep = 'shipping_update_readback'
  $updateText = Get-Content -LiteralPath $clientUpdateLog -Raw -Encoding UTF8
  $startPattern = '(?m)^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2} pid=' + [regex]::Escape([string]$baselinePid) + ' vp_download START url=\S+ out=(.+) prefer_delta=True\r?$'
  $starts = [regex]::Matches($updateText, $startPattern)
  if ($starts.Count -ne 1) { throw 'shipping client download witness is missing or repeated' }
  $clientDownloadDir = [System.IO.Path]::GetFullPath($starts[0].Groups[1].Value)
  $temporaryPrefix = [System.IO.Path]::GetFullPath($env:TEMP).TrimEnd('\') + '\'
  if (-not $clientDownloadDir.StartsWith($temporaryPrefix, [System.StringComparison]::OrdinalIgnoreCase)) { throw 'shipping client download directory escaped Sandbox temp' }
  $reconstructedName = 'CostFlow-' + [string]$canaryInput.release_version + '-full.nupkg'
  $reconstructedApplied = Join-Path $packageDir $reconstructedName
  $directApplied = Join-Path $packageDir ([string]$canaryInput.packages.full_nupkg.name)
  if ((Test-Path -LiteralPath $reconstructedApplied) -eq (Test-Path -LiteralPath $directApplied)) { throw 'shipping apply package is missing or ambiguous' }
  if (Test-Path -LiteralPath $reconstructedApplied) {
    # Recompression changes ZIP bytes. The host revalidates every member against
    # the immutable signed full package before accepting this copied witness.
    $appliedPackage = Save-ClientLog $reconstructedApplied $reconstructedName
    $appliedPackage.name = $reconstructedName
    $downloadedPackage = Get-PackageDescriptor (Join-Path $clientDownloadDir ([string]$canaryInput.packages.delta_nupkg.name)) $canaryInput.packages.delta_nupkg
  } else {
    $appliedPackage = Get-PackageDescriptor $directApplied $canaryInput.packages.full_nupkg
    $downloadedPackage = Get-PackageDescriptor (Join-Path $clientDownloadDir ([string]$canaryInput.packages.full_nupkg.name)) $canaryInput.packages.full_nupkg
  }
  $updateLogDescriptor = Save-ClientLog $clientUpdateLog 'client-update.log'
  $nativeLogDescriptor = Save-ClientLog $clientNativeLog 'client-velopack.log'
  $installedVersion = Get-Version $installRoot
  if ($installedVersion -ne [string]$canaryInput.release_version) { throw 'installed version mismatch' }
  $appExe = Join-Path $installRoot 'current\CostFlow.exe'
  if (-not (Test-Path -LiteralPath $appExe -PathType Leaf)) { throw 'installed CostFlow.exe missing' }
  $installedHash = (Get-FileHash -LiteralPath $appExe -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($installedHash -ne [string]$canaryInput.expected_installed_image.sha256 -or (Get-Item -LiteralPath $appExe).Length -ne [int64]$canaryInput.expected_installed_image.bytes) { throw 'installed image differs from signed full package' }
  $installedSignature = Get-AuthenticodeSignature -LiteralPath $appExe
  $installedSigner = [string]$installedSignature.SignerCertificate.Thumbprint
  if ($installedSignature.Status -ne 'Valid') { throw 'installed image Authenticode invalid' }
  if ($installedSigner -ne [string]$canaryInput.signer_thumbprint) { throw 'installed image signer mismatch' }

  $failedStep = 'self_test'
  $selfReceipt = Join-Path $evidenceRoot 'self-test.txt'
  $selfStdout = Join-Path $evidenceRoot 'self-test.stdout.txt'
  $selfStderr = Join-Path $evidenceRoot 'self-test.stderr.txt'
  $self = Start-Process -FilePath $appExe -ArgumentList @('--self-test',$selfReceipt) -PassThru -RedirectStandardOutput $selfStdout -RedirectStandardError $selfStderr
  $selfHandle = $self.Handle
  if (-not $self.WaitForExit(180000)) { Stop-Process -Id $self.Id -Force -ErrorAction SilentlyContinue; throw 'self-test timeout' }
  $selfText = ((Get-Content -LiteralPath $selfReceipt -Raw -ErrorAction SilentlyContinue) + "`n" + (Get-Content -LiteralPath $selfStdout -Raw -ErrorAction SilentlyContinue) + "`n" + (Get-Content -LiteralPath $selfStderr -Raw -ErrorAction SilentlyContinue))
  $selfExitCode = $self.ExitCode
  $canaryObservations.self_test_exit_code = $selfExitCode
  if ($null -eq $selfExitCode -or $selfExitCode -ne 0 -or $selfText -notmatch 'SELFTEST_OK') { throw 'self-test failed' }

  $failedStep = 'second_launch_activation'
  if (-not [CostFlowCanaryWindowProbe]::Minimize($mainHwnd)) { throw 'first GUI did not minimize' }
  $preconditionDeadline = [DateTime]::UtcNow.AddSeconds(5)
  while ([DateTime]::UtcNow -lt $preconditionDeadline -and [CostFlowCanaryWindowProbe]::GetForegroundWindow().ToInt64() -eq $mainHwnd) {
    Start-Sleep -Milliseconds 100
  }
  if (-not [CostFlowCanaryWindowProbe]::IsIconic([IntPtr]$mainHwnd) -or [CostFlowCanaryWindowProbe]::GetForegroundWindow().ToInt64() -eq $mainHwnd) {
    throw 'first GUI must remain minimized and not foreground before second launch'
  }
  $canaryObservations.second_launch_precondition = [ordered]@{main_window_minimized=$true; foreground_is_not_main=$true}
  $second = Start-Process -FilePath $appExe -PassThru
  $secondHandle = $second.Handle
  $secondExited = $second.WaitForExit(20000)
  $secondExitCode = $second.ExitCode
  $canaryObservations.second_launch_exit_code = $secondExitCode
  if (-not $secondExited -or $null -eq $secondExitCode -or $secondExitCode -ne 0) { throw 'second launch did not exit cleanly' }
  $activationDeadline = [DateTime]::UtcNow.AddSeconds(10)
  $secondLaunchOk = $false
  while ([DateTime]::UtcNow -lt $activationDeadline -and -not $secondLaunchOk) {
    $secondLaunchOk = [CostFlowCanaryWindowProbe]::IsRestoredAndForeground($mainHwnd)
    Start-Sleep -Milliseconds 100
  }
  if (-not $secondLaunchOk) { throw 'second launch did not foreground the first window' }

  $result = [ordered]@{
    schema = 'costflow.product_recovery_canary_runner.v1'
    terminal_status = 'passed'
    execution_boundary = 'windows-sandbox'
    context_sha256 = [string]$canaryInput.context_sha256
    test_root = [string]$canaryInput.host_test_root
    isolated_root = $true
    baseline_installed_version = $baselineVersion
    feed_sha256 = (Get-FileHash -LiteralPath $feedDownload -Algorithm SHA256).Hash.ToLowerInvariant()
    cache_bypassed = $true
    downloaded_package = $downloadedPackage
    baseline_setup = $baselineSetupWitness
    shipping_update = [ordered]@{ entry='signed_installed_client_gui'; logs_absent_before_baseline_install=$true; baseline_process_exited=$true; candidate_auto_restarted=$true; baseline_pid=$baselinePid; apply_pid=$candidateParentPid; candidate_parent_pid=$candidateParentPid; candidate_pid=$mainPid; baseline_image=$baselineImage; applied_package=$appliedPackage; update_log=$updateLogDescriptor; velopack_log=$nativeLogDescriptor }
    update_applied = $true
    installed_release_version = $installedVersion
    installed_image = [ordered]@{ path=[System.IO.Path]::GetFullPath($appExe); process_id=$mainPid; bytes=(Get-Item -LiteralPath $appExe).Length; sha256=$installedHash; authenticode_status=[string]$installedSignature.Status; signer_thumbprint=$installedSigner }
    updater = [ordered]@{ source_sha256=[string]$canaryInput.updater.sha256; source_sha256_after=(Get-FileHash -LiteralPath $updater -Algorithm SHA256).Hash.ToLowerInvariant(); authenticode_status=[string]$updaterSignature.Status; signer_thumbprint=[string]$updaterSignature.SignerCertificate.Thumbprint }
    self_test_ok = $true
    gui_started = $true
    second_launch_ok = $true
    processes_terminated = $true
    verified_at = [DateTime]::UtcNow.ToString('o')
  }
  }
}
catch {
  $result.failed_step = $failedStep
  $result.error_type = $_.Exception.GetType().Name
  $result.script_line = [int]$_.InvocationInfo.ScriptLineNumber
  $errorTypes = New-Object 'System.Collections.Generic.List[string]'
  $inner = $_.Exception
  while ($null -ne $inner) {
    $errorTypes.Add($inner.GetType().Name)
    if ($inner -is [System.Xml.XmlException]) {
      $canaryObservations.xml_error_line = $inner.LineNumber
      $canaryObservations.xml_error_position = $inner.LinePosition
    }
    if ($inner -is [System.Net.WebException]) {
      $canaryObservations.web_error_status = $inner.Status.ToString()
    }
    if ($inner -is [System.Net.Sockets.SocketException]) {
      $canaryObservations.socket_error_code = $inner.SocketErrorCode.ToString()
    }
    $inner = $inner.InnerException
  }
  $result.error_chain = @($errorTypes)
}
finally {
  $cleanupOk = $true
  foreach ($process in @($second,$first,$baselineProcess)) {
    if ($null -ne $process) { Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue }
  }
  if ($appExe) {
    foreach ($process in @(Get-InstalledProcesses $appExe)) { Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue }
  }
  Start-Sleep -Milliseconds 500
  foreach ($process in @($second,$first,$baselineProcess)) {
    if ($null -ne $process -and (Get-Process -Id $process.Id -ErrorAction SilentlyContinue)) { $cleanupOk = $false }
  }
  if ($appExe -and @(Get-InstalledProcesses $appExe).Count -gt 0) { $cleanupOk = $false }
  $result.processes_terminated = $cleanupOk
  if ($result.terminal_status -eq 'passed' -and -not $cleanupOk) {
    $result.terminal_status = 'failed'
    $result.failed_step = 'process_cleanup'
  }
  $result.verified_at = [DateTime]::UtcNow.ToString('o')
  $result.observations = $canaryObservations
  Write-JsonAtomic $result
  Start-Process -FilePath shutdown.exe -ArgumentList @('/s','/t','0') -WindowStyle Hidden
}
"""


def _write_json_create_only(path: Path, payload: Mapping[str, Any]) -> None:
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
    except FileExistsError as exc:
        raise CanaryError(f"output already exists: {target}") from exc
    except OSError as exc:
        raise CanaryError(f"output could not be created: {target}") from exc


def stage_windows_sandbox(context: Mapping[str, Any]) -> dict[str, Path]:
    """Stage one new, auditable Windows Sandbox run without launching it."""

    root = Path(str(context["test_root"])).resolve()
    _validate_test_root(root)
    input_dir = root / "input"
    evidence_dir = root / "evidence"
    root.mkdir(parents=True, exist_ok=False)
    input_dir.mkdir()
    evidence_dir.mkdir()

    updater_source = Path(str(_mapping(context["updater"], field="updater")["path"]))
    baseline_source = Path(str(_mapping(context["baseline"], field="baseline")["path"]))
    baseline_setup_source = Path(str(_mapping(context["baseline_setup"], field="baseline Setup")["path"]))
    shutil.copyfile(updater_source, input_dir / "Update.exe")
    shutil.copyfile(baseline_source, input_dir / "CostFlow-2.4.5-full.nupkg")
    shutil.copyfile(baseline_setup_source, input_dir / BASELINE_SETUP_NAME)
    ca_raw = context.get("ca_certificate")
    if ca_raw is not None:
        ca = _mapping(ca_raw, field="CA certificate")
        shutil.copyfile(Path(str(ca["path"])), input_dir / "costflow-ca.cer")

    sandbox_input = {
        "schema": PLAN_SCHEMA,
        "baseline_only": context.get("baseline_only", False),
        "previous_release_version": context["previous_release_version"],
        "context_sha256": context["context_sha256"],
        "host_test_root": str(root),
        "baseline": {
            key: context["baseline"][key] for key in ("name", "bytes", "sha256")
        },
        "baseline_setup": {
            key: context["baseline_setup"][key] for key in ("name", "bytes", "sha256")
        },
        "expected_baseline_image": dict(context["expected_baseline_image"]),
        "updater": {
            key: context["updater"][key] for key in ("bytes", "sha256")
        },
        "ca_certificate": (
            None
            if ca_raw is None
            else {key: ca_raw[key] for key in ("bytes", "sha256")}
        ),
    }
    if not context.get("baseline_only"):
        sandbox_input.update({
            "release_version": context["release_version"], "binding": context["binding"],
            "asset_set_sha256": context["asset_set_sha256"], "signer_thumbprint": context["signer_thumbprint"],
            "feed_url": context["feed_url"],
            "feed": {key: context["feed"][key] for key in ("name", "bytes", "sha256")},
            "packages": {
                label: {key: context["packages"][label][key] for key in ("name", "bytes", "sha256")}
                for label in ("full_nupkg", "delta_nupkg")
            },
            "expected_installed_image": dict(context["expected_installed_image"]),
            "operator_steps": list(context["operator_steps"]),
        })
    input_path = input_dir / "canary-input.json"
    input_path.write_text(
        json.dumps(sandbox_input, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    script_path = input_dir / "run-canary.ps1"
    script_path.write_text(_SANDBOX_POWERSHELL, encoding="utf-8", newline="\n")

    config_name = "CostFlow-2.4.5-baseline-rehearsal.wsb" if context.get("baseline_only") else "CostFlow-2.4.6-canary.wsb"
    config_path = root / config_name
    networking = "Disable" if context.get("baseline_only") else "Enable"
    config = f"""<Configuration>
  <Networking>{networking}</Networking>
  <ClipboardRedirection>Disable</ClipboardRedirection>
  <PrinterRedirection>Disable</PrinterRedirection>
  <MappedFolders>
    <MappedFolder>
      <HostFolder>{html.escape(str(input_dir))}</HostFolder>
      <SandboxFolder>C:\\CostFlowCanaryInput</SandboxFolder>
      <ReadOnly>true</ReadOnly>
    </MappedFolder>
    <MappedFolder>
      <HostFolder>{html.escape(str(evidence_dir))}</HostFolder>
      <SandboxFolder>C:\\CostFlowCanaryEvidence</SandboxFolder>
      <ReadOnly>false</ReadOnly>
    </MappedFolder>
  </MappedFolders>
  <LogonCommand>
    <Command>powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File C:\\CostFlowCanaryInput\\run-canary.ps1</Command>
  </LogonCommand>
</Configuration>
"""
    config_path.write_text(config, encoding="utf-8", newline="\n")
    return {
        "root": root,
        "input_path": input_path,
        "script_path": script_path,
        "config_path": config_path,
        "evidence_path": evidence_dir / "runner-evidence.json",
    }


def stage_baseline_install_rehearsal(
    *, test_root: Path, baseline_setup_path: Path, baseline_path: Path,
    updater_path: Path, ca_certificate_path: Path,
) -> dict[str, Path]:
    """Stage (never launch) the same genuine 2.4.5 installation, with no network."""

    root = _validate_test_root(test_root)
    setup = _baseline_setup_descriptor(baseline_setup_path)
    baseline = _descriptor(Path(baseline_path))
    if baseline["sha256"] != BASELINE_FULL_SHA256 or baseline["bytes"] != BASELINE_FULL_BYTES:
        raise CanaryError("baseline rehearsal package differs from the immutable 2.4.5 Full")
    updater = _descriptor(Path(updater_path))
    updater_source = Path(updater["path"])
    source_is_live_install = (
        (updater_source.parent / "current").is_dir()
        and (updater_source.parent / "packages").is_dir()
    )
    if (updater_source.name.casefold() != "update.exe" or _is_within(updater_source, root)
            or (source_is_live_install and _is_within(root, updater_source.parent))):
        raise CanaryError("baseline rehearsal must not overlap the source updater installation")
    ca = _descriptor(Path(ca_certificate_path))
    if Path(ca["path"]).suffix.casefold() not in {".cer", ".crt"}:
        raise CanaryError("canary CA certificate must be a .cer or .crt file")
    context = {
        "baseline_only": True, "previous_release_version": PREVIOUS_VERSION,
        "baseline": {**baseline, "name": Path(baseline["path"]).name},
        "baseline_setup": setup, "updater": updater, "ca_certificate": ca,
        "expected_baseline_image": _package_executable(baseline), "test_root": str(root),
        "execution_boundary": "windows-sandbox", "remote_writes": False,
    }
    context["context_sha256"] = _canonical_sha256(context)
    return stage_windows_sandbox(context)


def _sandbox_process_inventory() -> list[dict[str, Any]]:
    """Read native launcher / APPX session identities without opening any UI."""

    command = (
        "$ErrorActionPreference='Stop';[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false);"
        "Import-Module (Join-Path $PSHOME 'Modules\\CimCmdlets\\CimCmdlets.psd1');"
        "$rows=@(Get-CimInstance Win32_Process -Filter \"Name='WindowsSandboxRemoteSession.exe' OR Name='WindowsSandbox.exe'\" | "
        "ForEach-Object { [PSCustomObject]@{pid=[int]$_.ProcessId;created_at=$_.CreationDate.ToUniversalTime().ToString('o');"
        "executable=[string]$_.ExecutablePath;command_line=[string]$_.CommandLine} });"
        "ConvertTo-Json -InputObject $rows -Compress"
    )
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, encoding="utf-8", timeout=30, check=False)
    if result.returncode != 0:
        raise CanaryError("Windows Sandbox process identity readback failed")
    try:
        rows = json.loads(result.stdout)
    except (TypeError, ValueError) as exc:
        raise CanaryError("Windows Sandbox process identity readback is invalid") from exc
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise CanaryError("Windows Sandbox process identity readback is invalid")
    return rows


def _sandbox_session_matches(identity: Mapping[str, Any], config_path: Path) -> bool:
    executable = str(identity.get("executable") or "")
    if ntpath.basename(executable).casefold() not in {"windowssandbox.exe", "windowssandboxremotesession.exe"}:
        return False
    if not isinstance(identity.get("pid"), int) or identity["pid"] <= 0 or not identity.get("created_at"):
        return False
    try:
        arguments = shlex.split(str(identity.get("command_line") or ""), posix=False)
    except ValueError:
        return False
    target = ntpath.normcase(ntpath.normpath(str(config_path.resolve())))
    return any(ntpath.normcase(ntpath.normpath(argument.strip('"'))) == target for argument in arguments[1:])


def _stop_sandbox_session(identity: Mapping[str, Any]) -> None:
    """Close only the same PID, creation time, executable and command line."""

    def literal(value: object) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    command = (
        "$ErrorActionPreference='Stop';"
        "Import-Module (Join-Path $PSHOME 'Modules\\CimCmdlets\\CimCmdlets.psd1');"
        f"$native=Get-Process -Id {int(identity['pid'])} -ErrorAction SilentlyContinue;"
        "if($native){$heldHandle=$native.Handle;"
        f"$row=Get-CimInstance Win32_Process -Filter 'ProcessId={int(identity['pid'])}';"
        "if($row -and "
        f"$row.CreationDate.ToUniversalTime().ToString('o') -ceq {literal(identity['created_at'])} -and "
        f"[string]$row.ExecutablePath -ceq {literal(identity['executable'])} -and "
        f"[string]$row.CommandLine -ceq {literal(identity['command_line'])})"
        "{Stop-Process -InputObject $native -Force}}"
    )
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=30, check=False)
    if result.returncode != 0:
        raise CanaryError("Windows Sandbox identity-bound session cleanup failed")


class WindowsSandboxRunner:
    """Run one staged canary in Windows Sandbox and return its raw witness."""

    def __init__(
        self, *, timeout_seconds: int = 1200,
        process_inventory: Callable[[], Sequence[Mapping[str, Any]]] | None = None,
        stop_session: Callable[[Mapping[str, Any]], None] | None = None,
    ) -> None:
        self.timeout_seconds = int(timeout_seconds)
        self.process_inventory = process_inventory or _sandbox_process_inventory
        self.stop_session = stop_session or _stop_sandbox_session
        if self.timeout_seconds < 60:
            raise ValueError("Windows Sandbox timeout must be at least 60 seconds")

    def __call__(self, context: dict[str, Any]) -> dict[str, Any]:
        if sys.platform != "win32" or not DEFAULT_SANDBOX_EXE.is_file():
            raise CanaryError(
                "Windows Sandbox is the required isolation boundary and is unavailable"
            )
        if context.get("ca_certificate") is None:
            raise CanaryError(
                "Windows Sandbox canary requires the public CostFlow CA certificate"
            )
        updater_path = Path(str(context["updater"]["path"])).resolve()
        before_sha = _sha256(updater_path)
        staged = stage_windows_sandbox(context)
        try:
            process = subprocess.Popen(
                [str(DEFAULT_SANDBOX_EXE), str(staged["config_path"])],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except OSError as exc:
            raise CanaryError("Windows Sandbox could not be launched") from exc

        launched_at = time.monotonic()
        deadline = launched_at + self.timeout_seconds
        evidence_path = staged["evidence_path"]
        session_seen = False

        def owned_sessions() -> list[dict[str, Any]]:
            return [dict(row) for row in self.process_inventory()
                    if _sandbox_session_matches(row, staged["config_path"])]

        try:
            while time.monotonic() < deadline:
                if evidence_path.is_file():
                    break
                sessions = owned_sessions()
                session_seen = session_seen or bool(sessions)
                if process.poll() is not None and not sessions and (session_seen or time.monotonic() - launched_at >= 30):
                    raise CanaryError("Windows Sandbox exited without a canary receipt")
                time.sleep(1)
            else:
                raise CanaryError("Windows Sandbox canary timed out")
            payload = _load_json(evidence_path, label="Windows Sandbox canary evidence")
        finally:
            # Windows 11's APPX launcher exits early; its config-bound session UI
            # can remain after guest shutdown. Never kill another Sandbox by name.
            for session in owned_sessions():
                self.stop_session(session)
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired as exc:
                raise CanaryError("Windows Sandbox launcher cleanup timed out") from exc
            cleanup_deadline = time.monotonic() + 10
            while owned_sessions():
                if time.monotonic() >= cleanup_deadline:
                    raise CanaryError("Windows Sandbox config-bound session did not close")
                time.sleep(0.1)
        after_sha = _sha256(updater_path)
        if before_sha != after_sha or before_sha != context["updater"]["sha256"]:
            raise CanaryError("source updater changed during the sandbox canary")
        if payload.get("terminal_status") != "passed":
            return payload  # Keep the original failure; early failures have no updater witness.
        updater = _mapping(payload.get("updater"), field="runner updater")
        updater["source_sha256"] = before_sha
        updater["source_sha256_after"] = after_sha
        payload["updater"] = updater
        return payload


def _validate_shipping_update(
    evidence: Mapping[str, Any], *, context: Mapping[str, Any]
) -> dict[str, Any]:
    """Require the old signed GUI's ordered, file-backed download/apply witness."""

    setup = _mapping(evidence.get("baseline_setup"), field="shipping client baseline Setup")
    if (setup.get("name") != BASELINE_SETUP_NAME
            or setup.get("bytes") != BASELINE_SETUP_BYTES
            or setup.get("sha256") != BASELINE_SETUP_SHA256
            or setup.get("source_sha256_after") != BASELINE_SETUP_SHA256
            or setup.get("authenticode_status") != "Valid"):
        raise CanaryError("shipping client baseline Setup is not the immutable signed v2.4.5 asset")
    expected_signer = _require_hex(
        context.get("signer_thumbprint"), 40, field="selected release signer"
    )
    setup_signer = _require_hex(setup.get("signer_thumbprint"), 40, field="baseline Setup signer")
    if setup_signer != expected_signer:
        raise CanaryError("baseline Setup signer continuity mismatch")
    witness = _mapping(evidence.get("shipping_update"), field="shipping client update")
    if (
        witness.get("entry") != "signed_installed_client_gui"
        or witness.get("logs_absent_before_baseline_install") is not True
        or witness.get("baseline_process_exited") is not True
        or witness.get("candidate_auto_restarted") is not True
    ):
        raise CanaryError("shipping client update did not prove a fresh GUI transition")
    baseline = _mapping(witness.get("baseline_image"), field="shipping client baseline image")
    if (
        baseline.get("authenticode_status") != "Valid"
        or any(
            baseline.get(field) != context["expected_baseline_image"][field]
            for field in ("bytes", "sha256")
        )
    ):
        raise CanaryError("shipping client baseline image does not match the signed 2.4.5 package")
    baseline_signer = _require_hex(baseline.get("signer_thumbprint"), 40, field="baseline image signer")
    if baseline_signer != expected_signer:
        raise CanaryError("baseline image signer continuity mismatch")
    baseline_pid = witness.get("baseline_pid")
    candidate_pid = witness.get("candidate_pid")
    apply_pid = witness.get("apply_pid")
    if (
        type(baseline_pid) is not int or baseline_pid <= 0
        or type(candidate_pid) is not int or candidate_pid <= 0
        or baseline_pid == candidate_pid
        or type(apply_pid) is not int or apply_pid <= 0
        or apply_pid in {baseline_pid, candidate_pid}
        or witness.get("candidate_parent_pid") != apply_pid
        or evidence.get("installed_image", {}).get("process_id") != candidate_pid
    ):
        raise CanaryError("shipping client update process identities are invalid")
    logs: dict[str, dict[str, Any]] = {}
    for label, filename in (("update_log", "client-update.log"), ("velopack_log", "client-velopack.log")):
        descriptor = _validated_descriptor(witness.get(label), label=f"shipping client {label}")
        expected_path = Path(context["test_root"]) / "evidence" / filename
        if Path(descriptor["path"]) != expected_path.resolve() or descriptor["bytes"] <= 0:
            raise CanaryError("shipping client update logs are outside the fresh Sandbox evidence")
        logs[label] = descriptor
    try:
        raw_log = Path(logs["update_log"]["path"]).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise CanaryError("shipping client update log is unreadable") from exc
    fallback_markers = (
        "vp_download delta patch SHA256 mismatch",
        "vp_download delta patch FAILED",
        "vp_download delta attempt failed",
    )
    messages: list[str] = []
    continuation_allowed = False
    for line in raw_log.splitlines():
        match = re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2} pid=(\d+) (.+)", line)
        if match is None:
            if continuation_allowed and "pid=" not in line and not line.startswith("[rotated"):
                continue  # Native patch/httpx exception details may span several lines.
            raise CanaryError("shipping client update log has malformed or rotated evidence")
        continuation_allowed = match.group(2).startswith(fallback_markers)
        if int(match.group(1)) == baseline_pid:
            messages.append(match.group(2))
    start_indices = [index for index, message in enumerate(messages) if message.startswith("vp_download START ")]
    if len(start_indices) != 1:
        raise CanaryError("shipping client update requires one fresh download attempt")
    start = start_indices[0]
    url = str(context["feed_url"]).rsplit("/", 1)[0]
    if re.fullmatch(rf"vp_download START url={re.escape(url)} out=.+ prefer_delta=True", messages[start]) is None:
        raise CanaryError("shipping client update did not use the production feed with prefer_delta=True")
    full = context["packages"]["full_nupkg"]
    delta = context["packages"]["delta_nupkg"]
    applied = _mapping(witness.get("applied_package"), field="shipping client applied package")
    reconstructed_name = f"CostFlow-{RELEASE_VERSION}-full.nupkg"
    if any(applied.get(field) != full[field] for field in ("bytes", "sha256")):
        if applied.get("name") != reconstructed_name:
            raise CanaryError("shipping client applied package does not match the signed full package")
        descriptor = _validated_descriptor(applied, label="reconstructed signed full package")
        expected_path = Path(context["test_root"]) / "evidence" / reconstructed_name
        if Path(descriptor["path"]) != expected_path.resolve():
            raise CanaryError("reconstructed signed full package escaped fresh evidence")
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from costflow.services.package_content import package_content_digest

        trusted = _validated_descriptor(full, label="signed full package")
        try:
            if package_content_digest(descriptor["path"]) != package_content_digest(trusted["path"]):
                raise CanaryError("reconstructed content differs from signed full package")
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            raise CanaryError("reconstructed signed full package is invalid") from exc
    cursor = start

    def require_after(message: str) -> None:
        nonlocal cursor
        try:
            cursor = messages.index(message, cursor + 1)
        except ValueError as exc:
            raise CanaryError(f"shipping client update chain is missing or out of order: {message}") from exc

    if applied.get("name") == reconstructed_name:
        route = "delta"
        if any(message.startswith((*fallback_markers, "vp_download direct full asset")) for message in messages[start:]):
            raise CanaryError("shipping client delta witness contains a fallback")
        require_after(f"vp_download delta got {delta['name']}; patch base={PREVIOUS_VERSION} → reconstruct full")
        done = f"vp_download DONE (verified delta→full) {reconstructed_name} size={applied['bytes']} base={PREVIOUS_VERSION}"
        if done not in messages[cursor + 1:]:
            done = f"vp_download DONE (delta→recon full) {reconstructed_name} size={applied['bytes']} base={PREVIOUS_VERSION}"
        require_after(done)
        expected_download = delta
    elif applied.get("name") == full["name"]:
        route = "full_fallback"
        fallback = next((index for index in range(start + 1, len(messages)) if messages[index].startswith(fallback_markers)), None)
        if fallback is None:
            raise CanaryError("shipping client full fallback has no explicit delta failure")
        cursor = fallback
        full_message = f"vp_download direct full asset {full['name']}"
        if full_message + " before vpk fallback" in messages[cursor + 1:]:
            full_message += " before vpk fallback"
        require_after(full_message)
        expected_download = full
    else:
        raise CanaryError("shipping client applied package name is outside the update chain")
    install_modes = [mode for mode in ("manual", "forced") if f"on_finished installing_shown ({mode})" in messages[cursor + 1:]]
    login_entry = not any(message.startswith("on_finished ") for message in messages[start:])
    if not login_entry and len(install_modes) != 1:
        raise CanaryError("shipping client update did not reach one GUI install callback")
    mode = "login" if login_entry else install_modes[0]
    if not login_entry:
        require_after(f"on_finished installing_shown ({mode})")
        require_after(f"on_finished sync_done ({mode})")
    require_after(f"vp_spawn_apply Popen waitPid={baseline_pid} silent=False norestart=False elevated=False pkg={applied['name']}")
    if login_entry:
        # The signed login panel has no main-window on_finished log callbacks.
        # Require independent native updater completion/restart evidence instead,
        # bound to the apply PID already observed as the old GUI's child.
        native = Path(logs["velopack_log"]["path"]).read_text(encoding="utf-8-sig")
        native_rows = [line for line in native.splitlines() if line.startswith(f"[update:{apply_pid}] ")]
        native_cursor = -1
        for marker in (f"Package version {RELEASE_VERSION} applied successfully.",
                       "Setting environment variable: VELOPACK_RESTART=true", "About to launch:"):
            native_cursor = next((i for i in range(native_cursor + 1, len(native_rows))
                                  if marker in native_rows[i]), -1)
            if native_cursor < 0:
                raise CanaryError("shipping client login update lacks native completion/restart evidence")
        if "CostFlow.exe" not in native_rows[native_cursor] or "--veloapp-" in native_rows[native_cursor]:
            raise CanaryError("shipping client login update did not restart the application")
    else:
        require_after(f"on_finished apply_spawned ({mode})")
        require_after(f"on_finished os_exit ({mode})")
    downloaded = _mapping(evidence.get("downloaded_package"), field="shipping client downloaded package")
    if any(downloaded.get(field) != expected_download[field] for field in ("name", "bytes", "sha256")):
        raise CanaryError("shipping client downloaded package does not match its witnessed route")
    return {**witness, **logs, "route": route, "gui_install_mode": mode}


def validate_shipping_canary_receipt(
    payload: Mapping[str, Any], *, prepared: Mapping[str, Any]
) -> dict[str, Any]:
    """Revalidate stored GUI/log proof before a floor or finalization write."""

    try:
        evidence = _mapping(payload.get("runner_evidence"), field="shipping client runner evidence")
        if (
            payload.get("execution_boundary") != "windows-sandbox"
            or evidence.get("schema") != RUNNER_SCHEMA
            or evidence.get("terminal_status") != "passed"
            or evidence.get("execution_boundary") != "windows-sandbox"
            or evidence.get("test_root") != payload.get("test_root")
            or evidence.get("baseline_installed_version") != PREVIOUS_VERSION
            or evidence.get("installed_release_version") != RELEASE_VERSION
            or evidence.get("feed_sha256") != prepared["feed"]["sha256"]
            or any(evidence.get(field) is not True for field in (
                "isolated_root", "cache_bypassed", "update_applied", "self_test_ok",
                "gui_started", "second_launch_ok", "processes_terminated",
            ))
        ):
            raise CanaryError("shipping client canary execution evidence is incomplete")
        root = Path(str(payload.get("test_root") or ""))
        if not root.is_absolute() or _is_within(root.resolve(), ROOT) or root.resolve() == Path(root.anchor):
            raise CanaryError("shipping client canary root is outside the approved boundary")
        packages = {
            item["label"]: _validated_descriptor(item, label=f"shipping client {item['label']}")
            for item in prepared["assets"] if item["label"] in {"full_nupkg", "delta_nupkg"}
        }
        baseline = _validated_descriptor(prepared["baseline"], label="shipping client baseline")
        expected_image = _package_executable(packages["full_nupkg"])
        image = _mapping(evidence.get("installed_image"), field="shipping client installed image")
        if (
            image.get("authenticode_status") != "Valid"
            or str(image.get("signer_thumbprint") or "").upper() != str(prepared["signer_thumbprint"]).upper()
            or any(image.get(field) != expected_image[field] for field in ("bytes", "sha256"))
        ):
            raise CanaryError("shipping client installed image differs from the signed full package")
        downloaded = _mapping(evidence.get("downloaded_package"), field="shipping client downloaded package")
        if downloaded.get("sha256") != payload.get("downloaded_package_sha256"):
            raise CanaryError("shipping client downloaded package differs from the outer canary")
        return _validate_shipping_update(evidence, context={
            "test_root": str(root.resolve()),
            "expected_baseline_image": _package_executable(baseline),
            "packages": packages,
            "signer_thumbprint": prepared["signer_thumbprint"],
            "feed_url": _public_feed_url(prepared["destination"]),
        })
    except (CanaryError, KeyError, TypeError) as exc:
        raise ValueError(f"shipping client canary evidence is invalid: {exc}") from exc


def _validate_runner_evidence(
    value: object, *, context: Mapping[str, Any]
) -> dict[str, Any]:
    evidence = _mapping(value, field="canary runner evidence")
    if evidence.get("schema") != RUNNER_SCHEMA or evidence.get("terminal_status") != "passed":
        failed_step = str(evidence.get("failed_step") or "unknown")
        raise CanaryError(f"Windows Sandbox canary failed at {failed_step}")
    if evidence.get("execution_boundary") != "windows-sandbox":
        raise CanaryError("canary evidence must come from windows-sandbox")
    if evidence.get("context_sha256") != context["context_sha256"]:
        raise CanaryError("canary runner context binding mismatch")
    if evidence.get("test_root") != context["test_root"] or evidence.get("isolated_root") is not True:
        raise CanaryError("canary runner did not use the isolated test root")
    if evidence.get("baseline_installed_version") != PREVIOUS_VERSION:
        raise CanaryError("canary baseline was not installed as 2.4.5")
    if evidence.get("feed_sha256") != context["feed"]["sha256"]:
        raise CanaryError("canary production feed hash drifted")
    if evidence.get("cache_bypassed") is not True:
        raise CanaryError("canary feed/package fetch did not bypass cache")

    downloaded = _mapping(evidence.get("downloaded_package"), field="downloaded package")
    expected_packages = {
        row["sha256"]: row for row in context["packages"].values()
    }
    downloaded_sha = _require_hex(
        downloaded.get("sha256"), 64, field="downloaded package.sha256"
    )
    expected_package = expected_packages.get(downloaded_sha)
    if expected_package is None:
        raise CanaryError("downloaded package is outside the signed asset set")
    if (
        downloaded.get("name") != expected_package["name"]
        or downloaded.get("bytes") != expected_package["bytes"]
    ):
        raise CanaryError("downloaded package descriptor drifted")
    if evidence.get("update_applied") is not True:
        raise CanaryError("Velopack update was not applied")
    if evidence.get("installed_release_version") != RELEASE_VERSION:
        raise CanaryError("installed release version is not 2.4.6")

    image = _mapping(evidence.get("installed_image"), field="installed image")
    if image.get("authenticode_status") != "Valid":
        raise CanaryError("installed image Authenticode is not Valid")
    signer = _require_hex(
        image.get("signer_thumbprint"), 40, field="installed image signer"
    ).upper()
    if signer != context["signer_thumbprint"]:
        raise CanaryError("installed image signer does not match the signed build")
    _require_hex(image.get("sha256"), 64, field="installed image.sha256")
    if not isinstance(image.get("bytes"), int) or image["bytes"] <= 0:
        raise CanaryError("installed image size is invalid")
    expected_image = context["expected_installed_image"]
    if any(image[field] != expected_image[field] for field in ("bytes", "sha256")):
        raise CanaryError("installed image does not match the signed full package")

    updater = _mapping(evidence.get("updater"), field="runner updater")
    if updater.get("authenticode_status") != "Valid":
        raise CanaryError("Velopack updater Authenticode is not Valid")
    expected_updater_sha = context["updater"]["sha256"]
    if (
        updater.get("source_sha256") != expected_updater_sha
        or updater.get("source_sha256_after") != expected_updater_sha
    ):
        raise CanaryError("source updater changed during canary execution")
    if evidence.get("self_test_ok") is not True:
        raise CanaryError("installed image self-test did not pass")
    if evidence.get("gui_started") is not True:
        raise CanaryError("installed GUI did not start")
    if evidence.get("second_launch_ok") is not True:
        raise CanaryError("second launch did not activate the first window")
    if evidence.get("processes_terminated") is not True:
        raise CanaryError("canary process cleanup is incomplete")
    shipping_update = _validate_shipping_update(evidence, context=context)
    verified_at = str(evidence.get("verified_at") or "").strip()
    if not verified_at:
        raise CanaryError("canary verification timestamp is missing")
    return {
        **evidence,
        "downloaded_package": downloaded,
        "installed_image": image,
        "updater": updater,
        "shipping_update": shipping_update,
        "verified_at": verified_at,
    }


def run_canary(
    *,
    signed_build_path: Path,
    prepared_manifest_path: Path,
    feed_readback_path: Path,
    test_root: Path,
    updater_path: Path,
    baseline_setup_path: Path,
    ca_certificate_path: Path | None = None,
    output_path: Path | None = None,
    apply: bool = False,
    confirmation: str | None = None,
    runner: Callable[[dict[str, Any]], Mapping[str, Any]] | None = None,
    timeout_seconds: int = 1200,
) -> dict[str, Any]:
    """Plan or execute one exact 2.4.5 -> 2.4.6 Windows update canary."""

    if output_path is not None and Path(output_path).resolve().exists():
        raise CanaryError(f"output already exists: {Path(output_path).resolve()}")
    if apply and confirmation != APPLY_CONFIRMATION:
        raise ValueError(f"canary apply requires exact confirmation: {APPLY_CONFIRMATION}")
    context = build_canary_context(
        signed_build_path=signed_build_path,
        prepared_manifest_path=prepared_manifest_path,
        feed_readback_path=feed_readback_path,
        test_root=test_root,
        updater_path=updater_path,
        baseline_setup_path=baseline_setup_path,
        ca_certificate_path=ca_certificate_path,
    )
    if not apply:
        plan = {
            **context,
            "ready": True,
            "mode": "dry-run",
            "apply_confirmation": APPLY_CONFIRMATION,
            "remote_writes": False,
        }
        if output_path is not None:
            _write_json_create_only(output_path, plan)
        return plan

    selected_runner = runner or WindowsSandboxRunner(timeout_seconds=timeout_seconds)
    raw_evidence = selected_runner(dict(context))
    evidence = _validate_runner_evidence(raw_evidence, context=context)
    receipt = {
        "schema": CANARY_SCHEMA,
        "ready": True,
        "terminal_status": "passed",
        "release_version": RELEASE_VERSION,
        "previous_release_version": PREVIOUS_VERSION,
        "installed_release_version": RELEASE_VERSION,
        "binding": dict(context["binding"]),
        "asset_set_sha256": context["asset_set_sha256"],
        "feed_sha256": context["feed"]["sha256"],
        "downloaded_package_sha256": evidence["downloaded_package"]["sha256"],
        "update_applied": True,
        "self_test_ok": True,
        "second_launch_ok": True,
        "cache_bypassed": True,
        "verified_at": evidence["verified_at"],
        "execution_boundary": "windows-sandbox",
        "test_root": context["test_root"],
        "runner_evidence": evidence,
        "remote_writes": False,
    }
    if output_path is not None:
        _write_json_create_only(output_path, receipt)
    return receipt


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signed-build", type=Path, required=True)
    parser.add_argument("--prepared-manifest", type=Path, required=True)
    parser.add_argument("--feed-readback", type=Path, required=True)
    parser.add_argument("--test-root", type=Path, required=True)
    parser.add_argument("--update-exe", type=Path, required=True)
    parser.add_argument("--baseline-setup", type=Path, required=True)
    parser.add_argument("--ca-certificate", type=Path, default=DEFAULT_CA_CERTIFICATE)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm")
    parser.add_argument("--timeout-seconds", type=int, default=1200)
    return parser


def run_cli(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run_canary(
            signed_build_path=args.signed_build,
            prepared_manifest_path=args.prepared_manifest,
            feed_readback_path=args.feed_readback,
            test_root=args.test_root,
            updater_path=args.update_exe,
            baseline_setup_path=args.baseline_setup,
            ca_certificate_path=args.ca_certificate,
            output_path=args.output,
            apply=args.apply,
            confirmation=args.confirm,
            timeout_seconds=args.timeout_seconds,
        )
    except (CanaryError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli())
