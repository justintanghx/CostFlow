<# One hosted Windows job/attempt. Public CurrentUser Root only, exact-context
   cleanup. Sign delegates to the existing prepared signer; it does not build,
   package, execute candidates or relax chain/revocation. Rehearse never uses keys.
   This script is preparation; enabled hash-bound approval and native rehearsal
   are required before the owner-controlled signing workflow can run it. #>
[CmdletBinding()]
param(
    [ValidateSet('Rehearse','Sign','HistoricalUpgrade')][string]$Mode,
    [string]$Approval, [string]$ApprovalSha256, [string]$PublicRoot,
    [string]$ResultPath, [string]$Version, [string]$PolicySha256,
    [string]$InputRoot, [string]$OutputRoot
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$rootHash = '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9'
$historical = $Mode -ceq 'HistoricalUpgrade'
$historicalStarted = $false; $historicalCompleted = $false
$owner = $null; $native = $null; $root = $null; $output = $null; $passed = $false; $coreExit = -1
$encoded = $env:COSTFLOW_SIGNING_LEAF_PFX_B64
$password = $env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD
$env:COSTFLOW_SIGNING_LEAF_PFX_B64 = $null
$env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD = $null
$apiToken = $env:GITHUB_TOKEN; $env:GITHUB_TOKEN = $null
function Hash-PublicFile([string]$Path) { return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
function Write-PublicRootReceipt {
    # Persist a negative receipt before the first native store call. Cancellation
    # cannot turn a zero-byte placeholder into apparent readback evidence.
    $confirmed = $null -ne $owner -and $owner.CleanupConfirmed
    $receipt = @{schema='costflow.current_user_root_result.v1'; passed=($passed -and $confirmed);
        approval_sha256=$ApprovalSha256; root_sha256=$rootHash; scope='CurrentUser/Root'; mode=$Mode;
        preexisting=($null -ne $owner -and $owner.Preexisting); created=($null -ne $owner -and $owner.Created);
        mutation_known=($null -ne $owner -and $owner.MutationKnown); introduced_absent=($null -ne $owner -and $owner.IntroducedAbsent);
        baseline_preserved=($null -ne $owner -and $owner.BaselinePreserved); store_closed=($null -ne $owner -and $owner.Closed);
        cleanup_confirmed=$confirmed; native_codes=@{add=$(if($owner){$owner.AddSucceeded}else{$null});
            add_error=$(if($owner){$owner.AddError}else{$null}); delete=($null -ne $owner -and $owner.DeleteSucceeded);
            delete_error=$(if($owner){$owner.DeleteError}else{$null})}; core_exit_code=$coreExit;
        abrupt_termination_proved=$false; release_qualified=$false; promotion_allowed=$false}
    if($historical) {
        $receipt.combined_functional_upgrade_qualified=$false
        $receipt.formal_qualification=$false
        $receipt.signature_policy='cache-only-no-revocation'
        $receipt.revocation_qualified=$false; $receipt.timestamp_qualified=$false
    }
    $raw = [Text.Encoding]::UTF8.GetBytes(($receipt | ConvertTo-Json -Depth 8 -Compress))
    $output.Position = 0; $output.SetLength(0); $output.Write($raw,0,$raw.Length); $output.Flush($true)
}
[Console]::WriteLine('Public root stage: preflight begin')
try {
    if ($ApprovalSha256 -cnotmatch '^[0-9a-f]{64}$' -or (Hash-PublicFile $Approval) -cne $ApprovalSha256) { throw 'Approval hash differs' }
    $approved = Get-Content -LiteralPath $Approval -Raw | ConvertFrom-Json
    $signing = $Mode -eq 'Sign'
    $repository = $(if ($signing) {'justintanghx/CostFlow-Signing'} else {'justintanghx/CostFlow'})
    $ref = $(if ($signing) {'refs/heads/cloud/signing-owner-activation'} elseif($historical) {'refs/heads/cloud/windows-native-upgrade-activation-20261004'} else {'refs/heads/cloud/signing-root-rehearsal-activation-v7'})
    $eventName = $(if ($signing) {'workflow_dispatch'} else {'push'})
    $job = $(if ($signing) {'sign'} elseif($historical) {'historical'} else {'root_rehearsal'})
    if ($env:GITHUB_ACTIONS -cne 'true' -or $env:GITHUB_REPOSITORY -cne $repository -or
        $env:GITHUB_EVENT_NAME -cne $eventName -or $env:GITHUB_ACTOR -cne 'justintanghx' -or
        $env:GITHUB_TRIGGERING_ACTOR -cne 'justintanghx' -or $env:GITHUB_RUN_ATTEMPT -cne '1' -or
        $env:GITHUB_REF -cne $ref -or $env:GITHUB_JOB -cne $job -or $env:RUNNER_OS -cne 'Windows' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or
        $env:GITHUB_WORKFLOW_SHA -cnotmatch '^[0-9a-f]{40}$' -or $env:GITHUB_WORKFLOW_SHA -cne $env:APPROVED_WORKFLOW_SHA) { throw 'Hosted owner-only single attempt required' }
    if ($approved.enabled -ne $true -or $approved.repository -cne $repository) { throw 'Enabled exact repository approval required' }
    if ($signing) {
        if ($approved.schema -cne 'costflow.prepared_signing_approval.v3' -or $approved.signing.approved -ne $true) { throw 'Signing approval required' }
        $scope = $approved.signing.trust
        if ($scope.native_rehearsal_sha256 -cnotmatch '^[0-9a-f]{64}$' -or -not $encoded -or -not $password) { throw 'Rehearsal and bounded leaf handoff required' }
    } elseif($historical) {
        if($encoded -or $password) {throw 'Public-only historical upgrade required'}
        . (Join-Path $PSScriptRoot 'PublicRootConfirmation.ps1')
        $approved=Read-PublicRootConfirmationApproval $Approval $ApprovalSha256 -Mode HistoricalUpgrade
        $scope=$approved.trust
    } else {
        if ($encoded -or $password -or $approved.schema -cne 'costflow.current_user_root_rehearsal_approval.v1' -or
            $approved.zero_spend.approved -ne $true -or $approved.zero_spend.evidence_sha256 -cnotmatch '^[0-9a-f]{64}$') { throw 'Public-only rehearsal allocation required' }
        $scope = $approved.trust
        $event = Get-Content -LiteralPath $env:GITHUB_EVENT_PATH -Raw | ConvertFrom-Json
        if ($event.created -ne $true -or $event.deleted -ne $false -or $event.forced -ne $false -or
            $event.before -cne ('0'*40) -or $event.after -cne $env:GITHUB_WORKFLOW_SHA -or $event.ref -cne $ref) { throw 'Fresh non-forced rehearsal activation only' }
    }
    $internalTest = $signing -and $scope.mode -ceq 'disposable-current-user-root-internal-test-v1'
    $expectedMode = $(if ($internalTest) {'disposable-current-user-root-internal-test-v1'} elseif($historical) {'disposable-current-user-root-historical-upgrade-v1'} else {'disposable-current-user-root-v1'})
    if ($scope.mode -cne $expectedMode -or $scope.root_sha256 -cne $rootHash -or $scope.repository -cne $repository -or
        $scope.runner -cne 'windows-2025' -or $scope.location -cne 'CurrentUser' -or $scope.store -cne 'Root' -or
        $scope.max_jobs -ne 1 -or $scope.max_attempts -ne 1 -or $scope.remove_only_new_exact_context -ne $true -or
        ($internalTest -and ($scope.publisher_revocation -cne 'not-checked' -or $scope.publisher_revocation_qualified -ne $false -or
            $scope.timestamp_authority_revocation -cne 'online' -or $scope.public_release_allowed -ne $false -or $scope.system_revocation_settings_changed -ne $false)) -or
        (-not $internalTest -and -not $historical -and $scope.strict_online_revocation -ne $true)) { throw 'Exact approved public trust scope required' }
    $commit = (& git -C (Split-Path -Parent $PSScriptRoot) rev-parse HEAD).Trim()
    $tree = (& git -C (Split-Path -Parent $PSScriptRoot) rev-parse 'HEAD^{tree}').Trim()
    if ($LASTEXITCODE -ne 0 -or $commit -cne $approved.implementation.commit -or $tree -cne $approved.implementation.tree -or
        @(& git -C (Split-Path -Parent $PSScriptRoot) status --porcelain).Count -ne 0) { throw 'Immutable clean trust implementation required' }
    if (-not $apiToken) { throw 'Ephemeral read-only run-history token required' }
    $headers = @{Authorization=('Bearer ' + $apiToken); Accept='application/vnd.github+json'; 'X-GitHub-Api-Version'='2022-11-28'}
    $branch = [Uri]::EscapeDataString($ref.Substring(11))
    $history = Invoke-RestMethod -Uri "https://api.github.com/repos/$repository/actions/runs?branch=$branch&per_page=2" -Headers $headers -TimeoutSec 30 -MaximumRedirection 0
    $runs = @($history.workflow_runs)
    if ($history.total_count -ne 1 -or $runs.Count -ne 1 -or [string]$runs[0].id -cne $env:GITHUB_RUN_ID -or
        $runs[0].run_attempt -ne 1 -or $runs[0].event -cne $eventName -or
        $runs[0].head_branch -cne $ref.Substring(11) -or
        $runs[0].path -cne $(if($signing){'.github/workflows/cloud-signing-prepared.yml'}elseif($historical){'.github/workflows/cloud-windows-native-upgrade.yml'}else{'.github/workflows/cloud-signing-root-rehearsal.yml'}) -or
        $runs[0].head_sha -cne $env:GITHUB_WORKFLOW_SHA -or $runs[0].actor.login -cne 'justintanghx' -or
        $runs[0].triggering_actor.login -cne 'justintanghx') { throw 'One run only; recreation and retries forbidden' }
    $apiToken = $null; $headers = $null
    if($historical) {
        # The fixed input/venv paths and the five manifest/source pins come from
        # the exact authorization checkout, never arbitrary executable arguments.
        $historicalInputs=Join-Path $env:RUNNER_TEMP 'costflow-historical-input'
        $historicalAssets=Join-Path $env:RUNNER_TEMP 'costflow-historical-assets'
        $historicalOutput=Join-Path $env:RUNNER_TEMP 'costflow-historical-diagnostic'
        $historicalVenv=Join-Path $env:RUNNER_TEMP 'costflow-historical-venv'
        $historicalPython=Join-Path $historicalVenv 'Scripts/python.exe'
        foreach($path in @($historicalInputs,$historicalAssets,$historicalVenv,(Join-Path $historicalVenv 'Scripts'),$historicalPython)) {
            $item=Get-Item -LiteralPath $path
            if(($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                ($path -ceq $historicalPython -and ($item.PSIsContainer -or $item.Length -le 0)) -or
                ($path -cne $historicalPython -and -not $item.PSIsContainer)) {throw 'Literal historical input and locked venv required'}
        }
        if(Test-Path -LiteralPath $historicalOutput) {throw 'Fresh historical output required'}
        foreach($row in @(
            @{path=(Join-Path $historicalInputs 'freeze.json');hash=$approved.inputs.manifest_sha256},
            @{path=(Join-Path $historicalInputs 'baseline-freeze.json');hash=$approved.inputs.baseline_manifest_sha256},
            @{path=(Join-Path $historicalInputs 'acquisition.json');hash=$approved.inputs.acquisition_sha256})) {
            $item=Get-Item -LiteralPath $row.path
            if($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                $item.Length -le 0 -or $item.Length -gt 65536 -or (Hash-PublicFile $row.path) -cne $row.hash) {
                throw 'Exact historical source-bound input required'
            }
        }
    }
    $inputItem = Get-Item -LiteralPath $PublicRoot
    if ($inputItem.PSIsContainer -or ($inputItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $inputItem.Length -le 0 -or $inputItem.Length -gt 16384 -or (Hash-PublicFile $PublicRoot) -cne $rootHash) { throw 'Exact bounded public root DER required' }
    $rootBytes = [IO.File]::ReadAllBytes($PublicRoot)
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { $actualHash = [BitConverter]::ToString($hasher.ComputeHash($rootBytes)).Replace('-', '').ToLowerInvariant() } finally { $hasher.Dispose() }
    if ($actualHash -cne $rootHash) { throw 'Public root changed' }
    $root = [Security.Cryptography.X509Certificates.X509Certificate2]::new($rootBytes)
    $constraints = @($root.Extensions | Where-Object {$_.Oid.Value -eq '2.5.29.19'})
    if ($root.HasPrivateKey -or $constraints.Count -ne 1 -or -not $constraints[0].CertificateAuthority -or
        [Convert]::ToBase64String($root.SubjectName.RawData) -cne [Convert]::ToBase64String($root.IssuerName.RawData) -or
        $root.NotBefore.ToUniversalTime() -gt [DateTime]::UtcNow -or $root.NotAfter.ToUniversalTime() -le [DateTime]::UtcNow) { throw 'Valid public root only' }
    $expectedParent = [IO.Path]::GetFullPath($env:RUNNER_TEMP).TrimEnd('\','/')
    $actualParent = [IO.Path]::GetFullPath((Split-Path -Parent $ResultPath)).TrimEnd('\','/')
    $expectedName = $(if ($signing) {'costflow-root-result.json'} else {'costflow-root-rehearsal.json'})
    if ($actualParent -cne $expectedParent -or [IO.Path]::GetFileName($ResultPath) -cne $expectedName) { throw 'Exact public result child required' }
    $output = [IO.File]::Open($ResultPath,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    Write-PublicRootReceipt
    [Console]::WriteLine('Public root stage: preflight complete')
    [Console]::WriteLine('Public root stage: compile adapter begin')
    Add-Type -LiteralPath (Join-Path $PSScriptRoot 'CostFlowCurrentUserRoot.cs')
    if (-not $signing) {
        Add-Type -LiteralPath (Join-Path $PSScriptRoot 'CostFlowPublicRootObserver.cs')
        $nativeTid=[CostFlow.PublicRootObservation.Native]::GetCurrentThreadId()
        $nativeContext=@{pid=$PID;tid=$nativeTid;sid=[CostFlow.PublicRootObservation.Native]::ProcessSid($PID);
            session=[Diagnostics.Process]::GetCurrentProcess().SessionId;
            window_station=[CostFlow.PublicRootObservation.Native]::WindowStation();
            thread_desktop=[CostFlow.PublicRootObservation.Native]::ThreadDesktop($nativeTid)}
        [Console]::WriteLine('Public root native context: '+($nativeContext|ConvertTo-Json -Compress))
    }
    [Console]::WriteLine('Public root stage: compile adapter complete')
    $native = [CostFlow.SigningTrust.WindowsCurrentUserRoot]::new()
    $owner = [CostFlow.SigningTrust.OwnedRoot]::new($native,[CostFlow.SigningTrust.RootRow]::FromDer($rootBytes),$rootBytes)
    $owner.Acquire()
    if ($signing) {
        # The existing signer immediately captures and clears both variables
        # before its first subprocess. No child receives the source-read token.
        $env:COSTFLOW_SIGNING_LEAF_PFX_B64 = $encoded
        $env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD = $password
        $encoded = $null; $password = $null
        & (Join-Path $PSScriptRoot 'release.ps1') -Version $Version -ReleasePhase SignPrepared `
            -SigningApproval $Approval -SigningApprovalSha256 $ApprovalSha256 -SigningPolicySha256 $PolicySha256 `
            -SigningInput $InputRoot -SigningOutput $OutputRoot -SigningConfirmation 'SIGN ONLY THE APPROVED CURRENT COSTFLOW ARTIFACT'
        $coreExit = $LASTEXITCODE
        if ($coreExit -ne 0) { throw 'Prepared signer failed' }
    } elseif($historical) {
        $historicalStarted=$true
        [Console]::WriteLine('Public root stage: functional upgrade begin')
        $start=[Diagnostics.ProcessStartInfo]::new()
        $start.FileName=$historicalPython; $start.UseShellExecute=$false
        $start.WorkingDirectory=Split-Path -Parent $PSScriptRoot
        $start.Environment.Clear()
        $bodyEnvironment=@('PATH','SystemRoot','windir','PATHEXT','TEMP','TMP','USERPROFILE','APPDATA','LOCALAPPDATA',
            'COMSPEC','ProgramFiles','ProgramFiles(x86)','ProgramW6432','GITHUB_ACTIONS','GITHUB_REPOSITORY',
            'GITHUB_ACTOR','GITHUB_TRIGGERING_ACTOR','GITHUB_EVENT_NAME','GITHUB_RUN_ATTEMPT','GITHUB_RUN_ID',
            'GITHUB_REF','GITHUB_SHA','GITHUB_WORKSPACE','RUNNER_OS','RUNNER_ENVIRONMENT','RUNNER_TEMP')
        foreach($name in $bodyEnvironment) {
            $value=[Environment]::GetEnvironmentVariable($name)
            if($null -ne $value) {$start.Environment[$name]=$value}
        }
        $start.Environment['PYTHONUTF8']='1'; $start.Environment['PYTHONDONTWRITEBYTECODE']='1'
        $start.Environment['WINAPP_CLI_UPDATE_CHECK']='0'
        foreach($argument in @('-I','-B',(Join-Path $PSScriptRoot 'cloud_windows_historical_diagnostic.py'),
            '--freeze',(Join-Path $historicalInputs 'freeze.json'),'--freeze-sha256',$approved.inputs.manifest_sha256,
            '--baseline-freeze',(Join-Path $historicalInputs 'baseline-freeze.json'),
            '--baseline-freeze-sha256',$approved.inputs.baseline_manifest_sha256,'--acquired',$historicalAssets,
            '--output',$historicalOutput,'--native-trust-required','--observe-preexisting-paging-notice','--apply',
            '--confirm','RUN ONE HISTORICAL COSTFLOW WINDOWS INFRASTRUCTURE DIAGNOSTIC')) {
            $start.ArgumentList.Add($argument)
        }
        $body=[Diagnostics.Process]::new(); $body.StartInfo=$start
        try {
            if(-not $body.Start()) {throw 'Historical upgrade child start failed'}
            $body.WaitForExit(); $coreExit=$body.ExitCode
        } finally {$body.Dispose()}
        $historicalCompleted=$true
        [Console]::WriteLine('Public root stage: functional upgrade complete')
        if($coreExit -ne 0) {throw 'Historical upgrade body failed'}
    } else { $coreExit = 0 }
    $passed = $true
} catch { $passed = $false }
finally {
    $env:COSTFLOW_SIGNING_LEAF_PFX_B64 = $null; $env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD = $null
    $encoded = $null; $password = $null; $apiToken = $null; $headers = $null
    if ($null -ne $owner) {
        if($historicalStarted -and -not $historicalCompleted) {
            # A caught failure still allows the captured-context cleanup marker.
            [Console]::WriteLine('Public root stage: functional upgrade complete')
        }
        if($Mode -ceq 'Rehearse' -or $historical) {
            # This ownership proof is emitted only by the exact trusted importer,
            # after Acquire has verified the returned captured context DER.
            $ownedCleanup=$owner.Created -and -not $owner.Preexisting -and $owner.MutationKnown -and
                $owner.AddSucceeded -eq $true -and $owner.AddError -eq 0
            [Console]::WriteLine('Public root owned cleanup: '+(@{owned=$ownedCleanup;root_sha256=$rootHash}|ConvertTo-Json -Compress))
        }
        $owner.Cleanup()
    }
    elseif ($null -ne $native) { [void]$native.Close() }
    if ($null -ne $root) { $root.Dispose() }
    if ($null -ne $output) {
        try { Write-PublicRootReceipt }
        finally { $output.Dispose() }
    }
}
if (-not $passed -or $null -eq $owner -or -not $owner.CleanupConfirmed) {
    Write-Host 'Temporary CurrentUser Root or cleanup failed; output blocked'; exit 2
}
Write-Host 'Temporary public root readback and cleanup complete; release remains unqualified'; exit 0
