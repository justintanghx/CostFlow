# Disabled fixed stage. The existing native signer executes in this same pwsh;
# public Python, vpk, compiler and verifier children never inherit PFX values.
[CmdletBinding()]
param([string]$PolicyPath, [string]$PolicySha256, [string]$RootRunId, [long]$RootArtifactId, [string]$RootArtifactSha256)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$repo = Split-Path -Parent $PSScriptRoot
$resolvedPolicyPath = Join-Path $PSScriptRoot 'cloud_derived_package_policy.disabled.json'
if ($PolicyPath) {
    $expectedProfile = Join-Path $env:RUNNER_TEMP 'costflow-derived-approval/profile.json'
    if (-not [IO.Path]::IsPathFullyQualified($PolicyPath) -or $PolicyPath -cne $expectedProfile -or
        $PolicyPath.StartsWith($repo + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Derived external approval location differs'
    }
    $resolvedPolicyPath = $PolicyPath
}
$profileItem = Get-Item -LiteralPath $resolvedPolicyPath
if ($profileItem.PSIsContainer -or $profileItem.Length -le 0 -or $profileItem.Length -gt 4194304) { throw 'Derived bounded approval required' }
$profileCursor = $profileItem
while ($profileCursor) {
    if (($profileCursor.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Derived approval link refused' }
    if ($profileCursor -is [IO.FileInfo]) { $profileCursor = $profileCursor.Directory } else { $profileCursor = $profileCursor.Parent }
}
function Hash-File([string]$Path) { return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
if ($PolicySha256 -cnotmatch '^[0-9a-f]{64}$' -or (Hash-File $resolvedPolicyPath) -cne $PolicySha256) { throw 'Derived immutable profile unavailable' }
$policy = Get-Content -LiteralPath $resolvedPolicyPath -Raw | ConvertFrom-Json
foreach ($flag in @('enabled','signing_allowed','key_handoff_approved','package_assembly_approved',
    'fixed_stage_approved','windows_rehearsal_qualified','temporary_root_approved')) {
    if ($policy.$flag -ne $true) { throw 'Derived package stage disabled' }
}
if (@($policy.pending).Count -ne 0 -or $policy.promotion_allowed -ne $false -or
    $RootRunId -cnotmatch '^[1-9][0-9]{0,19}$' -or $RootArtifactId -le 0 -or
    $RootArtifactSha256 -cnotmatch '^[0-9a-f]{64}$') { throw 'Derived fixed stage pending' }
# No credential reads or output creation occurred before these activation guards.
function Check-File($Descriptor) {
    if (-not [IO.Path]::IsPathFullyQualified($Descriptor.path) -or $Descriptor.path -match '(^|[\\/])\.\.([\\/]|$)') { throw 'Tool path rejected' }
    $item = Get-Item -LiteralPath $Descriptor.path
    if ($item.PSIsContainer -or $item.Length -ne $Descriptor.bytes -or (Hash-File $Descriptor.path) -cne $Descriptor.sha256) { throw 'Tool bytes differ' }
    $cursor = $item
    while ($cursor) {
        if (($cursor.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Tool link refused' }
        if ($cursor -is [IO.FileInfo]) { $cursor = $cursor.Directory } else { $cursor = $cursor.Parent }
    }
}
foreach ($tool in @($policy.verification_tools.python,$policy.verification_tools.pwsh,$policy.verification_tools.signtool,$policy.assembly.ca)) { Check-File $tool }
$codeNames = @('scripts/Invoke-PreparedSigning.ps1','scripts/cloud_wrapper_checkpoint.py',
    'scripts/Verify-CostFlowWrapperSignature.ps1','scripts/release_signing_preflight.py',
    'scripts/cloud_windows_signature.py','scripts/cloud_velopack_fixture.py',
    'scripts/cloud_derived_package_owner.py','scripts/Invoke-DerivedPackageOwner.ps1',
    'scripts/cloud_signed_package_intake.py','scripts/cloud_wrapper_live_owner.py',
    'scripts/cloud_full_setup.py','scripts/build_full_setup.py','scripts/read_inno_payload.py',
    'scripts/cloud_release_assets.py','scripts/cloud_signing_trust.py',
    'scripts/cloud_inno_compiler_lock.json','scripts/cloud_inno_extract_windows_lock.json',
    'scripts/cloud_velopack_tool_lock.json','installer/CostFlow-Full-Setup.iss',
    'velopack_poc/InstallCert.ps1','scripts/CostFlowCurrentUserRoot.cs',
    'scripts/cloud_wrapper_signing.py','scripts/cloud_windows_acceptance.py',
    'scripts/cloud_qa_verification_trust.py','scripts/cloud_qa_verification_approval.disabled.json')
if (@($policy.implementation.code.PSObject.Properties).Count -ne $codeNames.Count) { throw 'Derived code scope differs' }
foreach ($name in $codeNames) {
    $pin = $policy.implementation.code.PSObject.Properties[$name].Value
    if ($pin -cnotmatch '^[0-9a-f]{64}$' -or (Hash-File (Join-Path $repo $name)) -cne $pin) { throw 'Derived code bytes differ' }
}
if (-not $IsWindows -or $PSVersionTable.PSVersion.Major -lt 7 -or
    (Get-Process -Id $PID).Path -cne $policy.verification_tools.pwsh.path) { throw 'Pinned Windows owner required' }
$deadline = ([Diagnostics.Stopwatch]::GetTimestamp() / [double][Diagnostics.Stopwatch]::Frequency) + 1200
function RemainingMs {
    $left = $deadline - ([Diagnostics.Stopwatch]::GetTimestamp() / [double][Diagnostics.Stopwatch]::Frequency)
    if ($left -le 0) { throw 'Derived deadline exhausted' }
    return [int][Math]::Floor([Math]::Min($left,30) * 1000)
}
function New-PublicStart([string[]]$Arguments, [bool]$ReadOnlyToken) {
    $start = [Diagnostics.ProcessStartInfo]::new($policy.verification_tools.python.path)
    $start.UseShellExecute = $false; $start.WorkingDirectory = $repo
    $start.RedirectStandardInput = $true; $start.RedirectStandardOutput = $true; $start.RedirectStandardError = $true
    $start.Environment.Clear()
    foreach ($name in @('SystemRoot','WINDIR','SystemDrive','PATH','COMSPEC','TEMP','TMP',
        'USERPROFILE','APPDATA','LOCALAPPDATA','ProgramFiles','ProgramFiles(x86)',
        'GITHUB_ACTIONS','RUNNER_OS','RUNNER_ENVIRONMENT','RUNNER_TEMP','GITHUB_REPOSITORY','GITHUB_EVENT_NAME',
        'GITHUB_ACTOR','GITHUB_TRIGGERING_ACTOR','GITHUB_RUN_ATTEMPT','GITHUB_RUN_ID','GITHUB_REF',
        'GITHUB_WORKFLOW_SHA','APPROVED_WORKFLOW_SHA')) {
        $value = [Environment]::GetEnvironmentVariable($name)
        if ($value) { $start.Environment[$name] = $value }
    }
    $start.Environment['PYTHONDONTWRITEBYTECODE'] = '1'
    if ($ReadOnlyToken) {
        if ($githubRead) { $start.Environment['GITHUB_TOKEN'] = $githubRead }
        if ($sourceRead) { $start.Environment['COSTFLOW_SOURCE_READ_TOKEN'] = $sourceRead }
    }
    foreach ($arg in (@('-I','-B',(Join-Path $PSScriptRoot 'cloud_derived_package_owner.py')) + $Arguments +
        @('--policy',$resolvedPolicyPath,'--policy-sha256',$PolicySha256))) { $start.ArgumentList.Add($arg) }
    return $start
}
function Invoke-Public([string[]]$Arguments, [bool]$ReadOnlyToken) {
    $process = [Diagnostics.Process]::new(); $process.StartInfo = New-PublicStart $Arguments $ReadOnlyToken
    try {
        if (-not $process.Start()) { throw 'Derived public read start failed' }
        $process.StandardInput.Close()
        $stdout = $process.StandardOutput.ReadToEndAsync(); $stderr = $process.StandardError.ReadToEndAsync()
        while (-not $process.WaitForExit((RemainingMs))) { [void](RemainingMs) }
        $text = $stdout.GetAwaiter().GetResult(); [void]$stderr.GetAwaiter().GetResult()
        if ($process.ExitCode -ne 0 -or $text.Length -gt 32768) { throw 'Derived public contract rejected' }
        return ($text | ConvertFrom-Json)
    } finally {
        if ($process.Id -gt 0 -and -not $process.HasExited) {
            $process.Kill($true)
            if (-not $process.WaitForExit(3000)) { throw 'Derived public cleanup incomplete' }
        }
        $process.Dispose()
    }
}
$githubRead = $null; $sourceRead = $null
[void](Invoke-Public @('controller-preflight') $false)
# Existing custody only; no new lookup, secret, certificate or permission setup.
$privateEncoded = $null; $privatePassword = $null
$githubRead = $env:GITHUB_TOKEN; $sourceRead = $env:COSTFLOW_SOURCE_READ_TOKEN
$env:GITHUB_TOKEN = $null; $env:COSTFLOW_SOURCE_READ_TOKEN = $null; $env:GH_TOKEN = $null
$worker = $null; $job = $null; $root = $null; $success = $false; $stopped = $false
$jobEmpty = $false; $jobClosed = $false; $privateReleased = $false
$workerId = 0; $birth = 0; $workerExit = -1; $roles = @(); $cancelled = $false; $timedOut = $false
$directory = Join-Path $env:RUNNER_TEMP 'costflow-derived-owner'
try {
    Add-Type -Path (Join-Path $PSScriptRoot 'CostFlowCurrentUserRoot.cs')
    $der = [IO.File]::ReadAllBytes($policy.assembly.ca.path)
    if ((Hash-File $policy.assembly.ca.path) -cne $policy.signer.root_sha256) { throw 'Fixed public root differs' }
    Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices; using System.Threading;
public sealed class CostFlowDerivedPublicJob : IDisposable {
 [StructLayout(LayoutKind.Sequential)] struct Basic { public long User,Job; public uint Flags; public UIntPtr Min,Max; public uint Active; public UIntPtr Affinity; public uint Priority,Schedule; }
 [StructLayout(LayoutKind.Sequential)] struct IO { public ulong R,W,O,RB,WB,OB; }
 [StructLayout(LayoutKind.Sequential)] struct Extended { public Basic Basic; public IO IO; public UIntPtr P,J,PP,PJ; }
 [StructLayout(LayoutKind.Sequential)] struct Accounting { public long U,K,PU,PK; public uint Faults,Total,Active,Terminated; }
 [DllImport("kernel32.dll",SetLastError=true)] static extern IntPtr CreateJobObject(IntPtr attributes,string name);
 [DllImport("kernel32.dll",SetLastError=true)] static extern bool SetInformationJobObject(IntPtr job,int kind,ref Extended data,int bytes);
 [DllImport("kernel32.dll",SetLastError=true)] static extern bool AssignProcessToJobObject(IntPtr job,IntPtr process);
 [DllImport("kernel32.dll",SetLastError=true)] static extern bool QueryInformationJobObject(IntPtr job,int kind,out Accounting data,int bytes,IntPtr returned);
 [DllImport("kernel32.dll",SetLastError=true)] static extern bool TerminateJobObject(IntPtr job,uint exit);
 [DllImport("kernel32.dll",SetLastError=true)] static extern bool CloseHandle(IntPtr handle);
 IntPtr handle; public bool Empty,Closed;
 public CostFlowDerivedPublicJob() { handle=CreateJobObject(IntPtr.Zero,null); if(handle==IntPtr.Zero) throw new InvalidOperationException();
  var info=new Extended(); info.Basic.Flags=0x2000; if(!SetInformationJobObject(handle,9,ref info,Marshal.SizeOf(info))) {CloseHandle(handle); handle=IntPtr.Zero; throw new InvalidOperationException();} }
 public void Assign(IntPtr process) { if(!AssignProcessToJobObject(handle,process)) throw new InvalidOperationException(); }
 public void Dispose() { if(handle==IntPtr.Zero) return; try {
  if(!TerminateJobObject(handle,2)) throw new InvalidOperationException();
  for(int i=0;i<300;i++) { Accounting row; if(!QueryInformationJobObject(handle,1,out row,Marshal.SizeOf<Accounting>(),IntPtr.Zero)) throw new InvalidOperationException();
   if(row.Active==0) {Empty=true; break;} Thread.Sleep(10); }
  if(!Empty) throw new InvalidOperationException();
 } finally { Closed=CloseHandle(handle); handle=IntPtr.Zero; } if(!Closed) throw new InvalidOperationException(); }
}
'@
    $job = [CostFlowDerivedPublicJob]::new()
    $worker = [Diagnostics.Process]::new()
    $worker.StartInfo = New-PublicStart @('worker','--directory',$directory,'--root-run',$RootRunId,
        '--root-artifact',[string]$RootArtifactId,'--root-sha256',$RootArtifactSha256,'--deadline',
        $deadline.ToString('R',[Globalization.CultureInfo]::InvariantCulture)) $true
    if (-not $worker.Start()) { throw 'Derived worker start failed' }
    $workerId = $worker.Id; $birth = $worker.StartTime.ToUniversalTime().Ticks
    $job.Assign($worker.Handle)
    $worker.StandardInput.WriteLine('COSTFLOW_DERIVED_WORKER_OWNED'); $worker.StandardInput.Flush()
    $stderr = $worker.StandardError.ReadToEndAsync()
    while ($true) {
        $line = $worker.StandardOutput.ReadLineAsync()
        while (-not $line.Wait((RemainingMs))) { [void](RemainingMs) }
        $text = $line.GetAwaiter().GetResult()
        if (-not $text -or $text.Length -gt 4096 -or $worker.HasExited -or
            $worker.StartTime.ToUniversalTime().Ticks -ne $birth) { throw 'Derived owned worker lost' }
        $request = $text | ConvertFrom-Json
        if ($request.op -ceq 'root-ready') {
            $expected = Join-Path $directory 'input/acquisition.json'
            if ($root -or $roles.Count -ne 0 -or @($request.PSObject.Properties).Count -ne 2 -or
                $request.acquisition.path -cne $expected -or (Hash-File $expected) -cne $request.acquisition.sha256 -or
                (Get-Item -LiteralPath $expected).Length -ne $request.acquisition.bytes) { throw 'Derived original root request rejected' }
            $ready = Invoke-Public @('root-preflight','--directory',$directory,'--root-run',$RootRunId,
                '--root-artifact',[string]$RootArtifactId,'--root-sha256',$RootArtifactSha256,'--deadline',
                $deadline.ToString('R',[Globalization.CultureInfo]::InvariantCulture)) $true
            if ($ready.root_ready -ne $true -or $ready.acquisition_sha256 -cne $request.acquisition.sha256) { throw 'Derived authenticated root unavailable' }
            # Actual APIs and original root bytes passed before the only private
            # capture and temporary CurrentUser Root acquisition.
            $privateEncoded = $env:COSTFLOW_SIGNING_LEAF_PFX_B64
            $privatePassword = $env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD
            $env:COSTFLOW_SIGNING_LEAF_PFX_B64 = $null; $env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD = $null
            if (-not $privateEncoded -or -not $privatePassword) { throw 'Existing approved custody unavailable' }
            $root = [CostFlow.SigningTrust.OwnedRoot]::new([CostFlow.SigningTrust.WindowsCurrentUserRoot]::new(),
                [CostFlow.SigningTrust.RootRow]::FromDer($der),$der)
            $root.Acquire()
            $worker.StandardInput.WriteLine('COSTFLOW_DERIVED_AUTHENTICATED_ROOT_READY'); $worker.StandardInput.Flush()
            continue
        }
        if (-not $root) { throw 'Derived root phase required' }
        if ($request.op -ceq 'complete') {
            if (@($request.PSObject.Properties).Count -ne 1 -or ($roles -join ',') -cne 'stub,setup,full_setup') { throw 'Derived completion order rejected' }
            $privateEncoded = $null; $privatePassword = $null; $privateReleased = $true
            $worker.StandardInput.WriteLine('COSTFLOW_DERIVED_PRIVATE_REFS_RELEASED'); $worker.StandardInput.Close()
            while (-not $worker.WaitForExit((RemainingMs))) { [void](RemainingMs) }
            [void]$stderr.GetAwaiter().GetResult(); $workerExit = $worker.ExitCode; $stopped = $worker.HasExited
            if ($workerExit -ne 0) { throw 'Derived worker terminal rejected' }
            $success = $true; break
        }
        $next = @('stub','setup','full_setup')[$roles.Count]
        $expected = Join-Path $directory "pack/owner-results/$next/request.json"
        if (@($request.PSObject.Properties).Count -ne 3 -or $request.op -cne 'role' -or $request.role -cne $next -or
            $request.request.path -cne $expected -or (Hash-File $expected) -cne $request.request.sha256 -or
            (Get-Item -LiteralPath $expected).Length -ne $request.request.bytes) { throw 'Derived closed role request rejected' }
        $admitted = Invoke-Public @('admit-role','--directory',$directory,'--role',$next,
            '--request-sha256',$request.request.sha256,'--deadline',
            $deadline.ToString('R',[Globalization.CultureInfo]::InvariantCulture)) $true
        $env:FROZEN_UNSIGNED_MANIFEST_SHA256 = $admitted.manifest_sha256
        $env:COSTFLOW_SIGNING_LEAF_PFX_B64 = $privateEncoded; $env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD = $privatePassword
        try {
            & (Join-Path $PSScriptRoot 'Invoke-PreparedSigning.ps1') -DerivedWrapperMode `
                -Version $policy.source.release_version -Approval $admitted.approval.path `
                -ApprovalSha256 $admitted.approval.sha256 -PolicySha256 $PolicySha256 -InputRoot $admitted.input `
                -DerivedDeadline $admitted.deadline `
                -DerivedPolicyPath $resolvedPolicyPath `
                -OutputRoot (Join-Path $env:RUNNER_TEMP 'costflow-prepared-signing') `
                -Confirmation 'SIGN ONLY THE APPROVED CURRENT COSTFLOW ARTIFACT' *> $null
            $nativeExit = $LASTEXITCODE
        } finally {
            $env:COSTFLOW_SIGNING_LEAF_PFX_B64 = $null; $env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD = $null
            $env:FROZEN_UNSIGNED_MANIFEST_SHA256 = $null
        }
        [void](RemainingMs)
        if ($nativeExit -ne 0) { throw 'Derived native role or cleanup rejected' }
        $roles += $next
        $reply = @{op='signed';role=$next;request_sha256=$request.request.sha256;native_exit_code=$nativeExit}
        $worker.StandardInput.WriteLine(($reply | ConvertTo-Json -Compress)); $worker.StandardInput.Flush()
    }
} catch {
    $cancelled = $true; $success = $false
    $timedOut = ($deadline - ([Diagnostics.Stopwatch]::GetTimestamp() / [double][Diagnostics.Stopwatch]::Frequency)) -le 0
} finally {
    $privateEncoded = $null; $privatePassword = $null; $privateReleased = $true
    $env:COSTFLOW_SIGNING_LEAF_PFX_B64 = $null; $env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD = $null
    try { if ($job) { $job.Dispose(); $jobEmpty=$job.Empty; $jobClosed=$job.Closed } } catch { $success=$false }
    try {
        if ($worker -and $workerId -gt 0) {
            if (-not $worker.HasExited) { $worker.Kill($true) }
            if (-not $worker.WaitForExit(3000)) { throw 'Owned worker cleanup incomplete' }
            $stopped=$worker.HasExited; $workerExit=$worker.ExitCode
        }
    } catch { $success=$false }
    if ($worker) { $worker.Dispose() }
    try { if ($root) { $root.Cleanup() } } catch { $success=$false }
}
$rootCleanup = @{confirmed=($root -and $root.CleanupConfirmed);mutation_known=($root -and $root.MutationKnown);
    introduced_absent=($root -and $root.IntroducedAbsent);baseline_preserved=($root -and $root.BaselinePreserved);
    store_closed=($root -and $root.Closed);preexisting=($root -and $root.Preexisting);created=($root -and $root.Created);
    add=$(if($root){$root.AddSucceeded}else{$null});add_error=$(if($root){$root.AddError}else{$null});
    delete=($root -and $root.DeleteSucceeded);delete_error=$(if($root){$root.DeleteError}else{$null})}
$success = $success -and $stopped -and $jobEmpty -and $jobClosed -and $privateReleased -and $rootCleanup.confirmed
if (Test-Path -LiteralPath $directory -PathType Container) {
    $receipt = @{schema='costflow.derived_supervisor.v1';worker_pid=$workerId;worker_start_ticks=$birth;
        worker_exit_code=$workerExit;worker_stopped=$stopped;job_empty=$jobEmpty;job_closed=$jobClosed;roles=$roles;
        private_references_released=$privateReleased;root_cleanup=$rootCleanup;cancelled=$cancelled;timed_out=$timedOut;succeeded=$success}
    $bytes = [Text.Encoding]::UTF8.GetBytes(($receipt | ConvertTo-Json -Depth 8 -Compress))
    $stream = [IO.File]::Open((Join-Path $directory 'supervisor.json'),[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try { $stream.Write($bytes,0,$bytes.Length) } finally { $stream.Dispose() }
}
if (-not $success) { $githubRead=$null; $sourceRead=$null; Write-Host 'Derived stage failed or cleanup unverified; package withheld'; exit 2 }
try { [void](Invoke-Public @('publish','--directory',$directory,'--deadline',
    $deadline.ToString('R',[Globalization.CultureInfo]::InvariantCulture)) $true) }
finally { $githubRead=$null; $sourceRead=$null }
Write-Host 'Derived package completed; activation and installation qualification remain pending'
exit 0
