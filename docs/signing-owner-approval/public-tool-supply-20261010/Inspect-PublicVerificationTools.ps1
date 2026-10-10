# Public metadata inspection only; does not approve or rewrite an owner/QA profile.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$OwnerProfilePath,
    [Parameter(Mandatory)][string]$QaProfilePath,
    [Parameter(Mandatory)][string]$ProfileSha256,
    [Parameter(Mandatory)][string]$PythonPath,
    [Parameter(Mandatory)][string]$LayoutPath,
    [Parameter(Mandatory)][string]$LayoutSha256,
    [Parameter(Mandatory)][string]$OutputPath,
    [Parameter(Mandatory)][string[]]$SourceRoots,
    [switch]$PublicInspectionApproved
)
$ErrorActionPreference = 'Stop'
function Reject([string]$Code) { throw ('PUBLIC_TOOL_' + $Code) }
function File-Identity([string]$Path, [switch]$PermitSource) {
    if (-not [IO.Path]::IsPathFullyQualified($Path) -or $Path -match '(^|[\\/])\.\.([\\/]|$)') { Reject 'NATIVE_PATH' }
    $item = Get-Item -LiteralPath $Path
    if ($item.PSIsContainer) { Reject 'NATIVE_FILE' }
    $cursor = $item
    while ($cursor) {
        if (($cursor.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { Reject 'NATIVE_LINK' }
        if ($cursor -is [IO.FileInfo]) { $cursor = $cursor.Directory } else { $cursor = $cursor.Parent }
    }
    foreach ($root in $SourceRoots) {
        if (-not [IO.Path]::IsPathFullyQualified($root)) { Reject 'SOURCE_ROOT' }
        $prefix = [IO.Path]::GetFullPath($root).TrimEnd('\','/') + [IO.Path]::DirectorySeparatorChar
        if (-not $PermitSource -and $item.FullName.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { Reject 'NATIVE_IN_CHECKOUT' }
    }
    return [ordered]@{path=$item.FullName; bytes=$item.Length; sha256=(Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash.ToLowerInvariant()}
}
try {
    if (-not $PublicInspectionApproved) { Reject 'NATIVE_INSPECTION_NOT_APPROVED' }
    if (-not $IsWindows -or $PSVersionTable.PSVersion.Major -lt 7 -or
        $env:GITHUB_ACTIONS -cne 'true' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or
        $env:RUNNER_OS -cne 'Windows' -or $env:GITHUB_RUN_ATTEMPT -cne '1') { Reject 'NATIVE_HOST' }
    if ($ProfileSha256 -cnotmatch '^[0-9a-f]{64}$' -or $LayoutSha256 -cnotmatch '^[0-9a-f]{64}$') { Reject 'NATIVE_INPUT_HASH' }
    $ownerIdentity = File-Identity $OwnerProfilePath
    $qaIdentity = File-Identity $QaProfilePath
    if ($ownerIdentity.sha256 -cne $ProfileSha256 -or $qaIdentity.sha256 -cne $ProfileSha256 -or
        $ownerIdentity.bytes -ne $qaIdentity.bytes) { Reject 'NATIVE_PROFILE_BYTES' }
    $ownerBytes = [IO.File]::ReadAllBytes($OwnerProfilePath)
    $qaBytes = [IO.File]::ReadAllBytes($QaProfilePath)
    if ([Convert]::ToBase64String($ownerBytes) -cne [Convert]::ToBase64String($qaBytes)) { Reject 'NATIVE_PROFILE_BYTES' }
    $profile = [Text.Encoding]::UTF8.GetString($ownerBytes) | ConvertFrom-Json
    foreach ($name in @('enabled','signing_allowed','key_handoff_approved','package_assembly_approved',
        'fixed_stage_approved','windows_rehearsal_qualified','temporary_root_approved','promotion_allowed')) {
        if ($profile.$name -isnot [bool] -or $profile.$name) { Reject 'NATIVE_PROFILE_SCOPE' }
    }
    $layoutIdentity = File-Identity $LayoutPath -PermitSource
    if ($layoutIdentity.sha256 -cne $LayoutSha256) { Reject 'NATIVE_LAYOUT_HASH' }
    $layout = Get-Content -Raw -LiteralPath $LayoutPath | ConvertFrom-Json
    foreach ($name in @('enabled','ready','windows_qualified','signing_allowed','execution_authorized')) {
        if ($layout.$name -isnot [bool] -or $layout.$name) { Reject 'NATIVE_LAYOUT_SCOPE' }
    }
    $python = File-Identity $PythonPath
    $cache = [IO.Path]::GetFullPath($env:RUNNER_TOOL_CACHE).TrimEnd('\','/') + [IO.Path]::DirectorySeparatorChar
    if (-not $python.path.StartsWith($cache, [StringComparison]::OrdinalIgnoreCase) -or
        [IO.Path]::GetFileName($python.path) -cne 'python.exe') { Reject 'NATIVE_PYTHON_SOURCE' }
    $version = [Diagnostics.FileVersionInfo]::GetVersionInfo($python.path).ProductVersion
    if ($version -cne '3.13.7') { Reject 'NATIVE_PYTHON_VERSION' }
    $pwsh = File-Identity (Get-Process -Id $PID).Path
    $signtool = File-Identity $layout.verification_tools.signtool.historical_path
    if ($signtool.sha256 -cne $layout.verification_tools.signtool.historical_sha256) { Reject 'NATIVE_SDK_IDENTITY' }
    $dotnet = Get-Command dotnet.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1
    [void](File-Identity $dotnet.Source)
    $start = [Diagnostics.ProcessStartInfo]::new($dotnet.Source)
    $start.UseShellExecute = $false; $start.RedirectStandardOutput = $true; $start.RedirectStandardError = $true
    $start.Environment.Clear()
    foreach ($name in @('SystemRoot','WINDIR','SystemDrive','PATH','COMSPEC','TEMP','TMP','USERPROFILE','APPDATA','LOCALAPPDATA','ProgramFiles','ProgramFiles(x86)')) {
        $value = [Environment]::GetEnvironmentVariable($name)
        if ($value) { $start.Environment[$name] = $value }
    }
    $start.ArgumentList.Add('--list-runtimes')
    $process = [Diagnostics.Process]::Start($start)
    try {
        $stdout = $process.StandardOutput.ReadToEndAsync(); $stderr = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(10000)) { Reject 'NATIVE_DOTNET_TIMEOUT' }
        $text = $stdout.GetAwaiter().GetResult(); [void]$stderr.GetAwaiter().GetResult()
        if ($process.ExitCode -ne 0 -or $text.Length -gt 65536 -or $text -notmatch '(?m)^Microsoft\.NETCore\.App 8\.0\.') { Reject 'NATIVE_DOTNET8' }
    } finally {
        if (-not $process.HasExited) { $process.Kill($true); if (-not $process.WaitForExit(3000)) { Reject 'NATIVE_PROCESS_CLEANUP' } }
        $process.Dispose()
    }
    $observed = [ordered]@{python=$python; pwsh=$pwsh; signtool=$signtool}
    $mismatches = @()
    foreach ($name in @('python','pwsh','signtool')) {
        foreach ($field in @('path','bytes','sha256')) {
            if ($profile.verification_tools.$name.$field -cne $observed[$name][$field]) { $mismatches += "verification_tools.$name.$field" }
        }
    }
    if ($profile.assembly.compiler_root -cne $layout.compiler_root) { $mismatches += 'assembly.compiler_root' }
    if ($profile.assembly.extractor.path -cne $layout.extractor) { $mismatches += 'assembly.extractor.path' }
    if ($profile.assembly.ca.path -cne $layout.public_ca) { $mismatches += 'assembly.ca.path' }
    if (-not [IO.Path]::IsPathFullyQualified($OutputPath) -or
        $OutputPath -match '(^|[\\/])\.\.([\\/]|$)' -or (Test-Path -LiteralPath $OutputPath)) { Reject 'NATIVE_OUTPUT' }
    $parent = Get-Item -LiteralPath ([IO.Path]::GetDirectoryName($OutputPath))
    if (-not $parent.PSIsContainer) { Reject 'NATIVE_OUTPUT' }
    $cursor = $parent
    while ($cursor) {
        if (($cursor.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { Reject 'NATIVE_LINK' }
        $cursor = $cursor.Parent
    }
    foreach ($root in $SourceRoots) {
        $prefix = [IO.Path]::GetFullPath($root).TrimEnd('\','/') + [IO.Path]::DirectorySeparatorChar
        if ([IO.Path]::GetFullPath($OutputPath).StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { Reject 'NATIVE_IN_CHECKOUT' }
    }
    [void](File-Identity $OwnerProfilePath); [void](File-Identity $QaProfilePath)
    if ((File-Identity $OwnerProfilePath).sha256 -cne $ProfileSha256 -or
        (File-Identity $QaProfilePath).sha256 -cne $ProfileSha256) { Reject 'NATIVE_PROFILE_CHANGED' }
    $report = [ordered]@{schema='costflow.public_verifier_observation.v1'; profile_sha256=$ProfileSha256;
        layout_sha256=$LayoutSha256; verification_tools=$observed; python_product_version=$version;
        pwsh_version=$PSVersionTable.PSVersion.ToString(); dotnet8_present=$true;
        absolute_path_compatibility=($mismatches.Count -eq 0); mismatches=$mismatches;
        enabled=$false; ready=$false; windows_qualified=$false; signing_allowed=$false;
        profile_rewritten=$false; trust_imported=$false; signing_performed=$false;
        python_runtime_executed=$false; signtool_executed=$false; compiler_extractor_qualification_repeated=$false}
    $stream = [IO.File]::Open($OutputPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try { $raw = [Text.Encoding]::UTF8.GetBytes(($report | ConvertTo-Json -Depth 8)); $stream.Write($raw,0,$raw.Length) } finally { $stream.Dispose() }
    if ($mismatches.Count -ne 0) { exit 2 }
    exit 0
} catch {
    $code = [string]$_.Exception.Message
    if ($code -cnotmatch '^PUBLIC_TOOL_[A-Z_]+$') { $code = 'PUBLIC_TOOL_NATIVE_OPERATION' }
    Write-Output ($([ordered]@{public_inspection_passed=$false; reason_code=$code; execution_authorized=$false}) | ConvertTo-Json -Compress)
    exit 2
}
