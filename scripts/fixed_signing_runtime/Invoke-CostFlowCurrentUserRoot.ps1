<# One hosted Windows job/attempt. Public CurrentUser Root only, exact-context
   cleanup. Sign delegates to the existing prepared signer; it does not build,
   package, execute candidates or relax chain/revocation. Rehearse never uses keys.
   This script is preparation; enabled hash-bound approval and native rehearsal
   are required before the owner-controlled signing workflow can run it. #>
[CmdletBinding()]
param(
    [ValidateSet('Rehearse','Sign')][string]$Mode,
    [string]$Approval, [string]$ApprovalSha256, [string]$PublicRoot,
    [string]$ResultPath, [string]$Version, [string]$PolicySha256,
    [string]$InputRoot, [string]$OutputRoot
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$rootHash = '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9'
$owner = $null; $native = $null; $root = $null; $output = $null; $passed = $false; $coreExit = -1; $ownershipReported=$false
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
    $raw = [Text.Encoding]::UTF8.GetBytes(($receipt | ConvertTo-Json -Depth 8 -Compress))
    $output.Position = 0; $output.SetLength(0); $output.Write($raw,0,$raw.Length); $output.Flush($true)
}
function Write-PublicOwnedRootContext($CurrentOwner) {
    # Typed public proof only; the native owner already verified captured DER.
    $owned=$CurrentOwner.Created -and -not $CurrentOwner.Preexisting -and $CurrentOwner.MutationKnown -and
        $CurrentOwner.AddSucceeded -eq $true -and $CurrentOwner.AddError -eq 0
    [Console]::WriteLine('Public root owned cleanup: '+(@{owned=$owned;root_sha256=$rootHash}|ConvertTo-Json -Compress))
}
[Console]::WriteLine('Public root stage: preflight begin')
try {
    if ($ApprovalSha256 -cnotmatch '^[0-9a-f]{64}$' -or (Hash-PublicFile $Approval) -cne $ApprovalSha256) { throw 'Approval hash differs' }
    $approved = Get-Content -LiteralPath $Approval -Raw | ConvertFrom-Json
    $signing = $Mode -eq 'Sign'
    $internalInput = $signing -and $approved.schema -ceq 'costflow.internal_test_signing_approval.v1'
    $repository = $(if ($signing) {'justintanghx/CostFlow-Signing'} else {'justintanghx/CostFlow'})
    $ref = $(if ($signing) {'refs/heads/cloud/signing-owner-activation'} else {'refs/heads/cloud/signing-root-rehearsal-activation-v7'})
    if (-not $internalInput -or $Mode -cne 'Sign') { throw 'Fixed internal signing route only' }
    $ref = 'refs/tags/costflow-signing-fixed-v1'
    $eventName = $(if ($signing) {'workflow_dispatch'} else {'push'})
    $job = $(if ($signing) {'sign'} else {'root_rehearsal'})
    if ($env:GITHUB_ACTIONS -cne 'true' -or $env:GITHUB_REPOSITORY -cne $repository -or
        $env:GITHUB_EVENT_NAME -cne $eventName -or $env:GITHUB_ACTOR -cne 'justintanghx' -or
        $env:GITHUB_TRIGGERING_ACTOR -cne 'justintanghx' -or $env:GITHUB_RUN_ATTEMPT -cne '1' -or
        $env:GITHUB_REF -cne $ref -or $env:GITHUB_JOB -cne $job -or $env:RUNNER_OS -cne 'Windows' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or
        $env:GITHUB_WORKFLOW_SHA -cnotmatch '^[0-9a-f]{40}$' -or $env:GITHUB_WORKFLOW_SHA -cne $env:APPROVED_WORKFLOW_SHA) { throw 'Hosted owner-only single attempt required' }
    if ($approved.enabled -ne $true -or $approved.repository -cne $repository) { throw 'Enabled exact repository approval required' }
    if ($signing) {
        if ($approved.schema -cnotin @('costflow.prepared_signing_approval.v3','costflow.internal_test_signing_approval.v1') -or $approved.signing.approved -ne $true) { throw 'Signing approval required' }
        $scope = $approved.signing.trust
        if ($scope.native_rehearsal_sha256 -cnotmatch '^[0-9a-f]{64}$' -or -not $encoded -or -not $password) { throw 'Rehearsal and bounded leaf handoff required' }
    } else {
        if ($encoded -or $password -or $approved.schema -cne 'costflow.current_user_root_rehearsal_approval.v1' -or
            $approved.zero_spend.approved -ne $true -or $approved.zero_spend.evidence_sha256 -cnotmatch '^[0-9a-f]{64}$') { throw 'Public-only rehearsal allocation required' }
        $scope = $approved.trust
        $event = Get-Content -LiteralPath $env:GITHUB_EVENT_PATH -Raw | ConvertFrom-Json
        if ($event.created -ne $true -or $event.deleted -ne $false -or $event.forced -ne $false -or
            $event.before -cne ('0'*40) -or $event.after -cne $env:GITHUB_WORKFLOW_SHA -or $event.ref -cne $ref) { throw 'Fresh non-forced rehearsal activation only' }
    }
    $internalTest = $signing -and $scope.mode -ceq 'disposable-current-user-root-internal-test-v1'
    $expectedMode = $(if ($internalTest) {'disposable-current-user-root-internal-test-v1'} else {'disposable-current-user-root-v1'})
    if ($scope.mode -cne $expectedMode -or $scope.root_sha256 -cne $rootHash -or $scope.repository -cne $repository -or
        $scope.runner -cne 'windows-2025' -or $scope.location -cne 'CurrentUser' -or $scope.store -cne 'Root' -or
        $scope.max_jobs -ne 1 -or $scope.max_attempts -ne 1 -or $scope.remove_only_new_exact_context -ne $true -or
        ($internalTest -and ($scope.publisher_revocation -cne 'not-checked' -or $scope.publisher_revocation_qualified -ne $false -or
            $scope.timestamp_authority_revocation -cne 'online' -or $scope.public_release_allowed -ne $false -or $scope.system_revocation_settings_changed -ne $false)) -or
        (-not $internalTest -and $scope.strict_online_revocation -ne $true)) { throw 'Exact approved public trust scope required' }
    $commit = (& git -C (Split-Path -Parent $PSScriptRoot) rev-parse HEAD).Trim()
    $tree = (& git -C (Split-Path -Parent $PSScriptRoot) rev-parse 'HEAD^{tree}').Trim()
    if ($LASTEXITCODE -ne 0 -or $commit -cne $approved.implementation.commit -or $tree -cne $approved.implementation.tree -or
        @(& git -C (Split-Path -Parent $PSScriptRoot) status --porcelain).Count -ne 0) { throw 'Immutable clean trust implementation required' }
    if ($internalInput) {
        # Revalidate this explicit internal input before any Root mutation. The
        # captured Secrets are absent from the Python child's environment.
        & python (Join-Path $PSScriptRoot 'cloud_internal_signing.py') approval `
            --policy (Join-Path $env:RUNNER_TEMP 'costflow-fixed-api/request-policy.json') --policy-sha256 $PolicySha256 `
            --manifest (Join-Path $InputRoot 'internal-input.json') --manifest-sha256 $env:FROZEN_UNSIGNED_MANIFEST_SHA256 `
            --artifact-root $InputRoot --approval $Approval --approval-sha256 $ApprovalSha256 `
            --context (Join-Path $env:RUNNER_TEMP 'costflow-signing-api/context.json') `
            --run (Join-Path $env:RUNNER_TEMP 'costflow-signing-api/run.json') `
            --artifact (Join-Path $env:RUNNER_TEMP 'costflow-signing-api/artifact.json')
        if ($LASTEXITCODE -ne 0) { throw 'Exact internal input rejected before Root mutation' }
    }
    if (-not $apiToken) { throw 'Ephemeral read-only run-history token required' }
    $headers = @{Authorization=('Bearer ' + $apiToken); Accept='application/vnd.github+json'; 'X-GitHub-Api-Version'='2022-11-28'}
    # Re-query this fixed workflow's complete retained history immediately before
    # Root mutation. Other artifacts may have runs; this artifact must have only
    # its current first attempt. No source-read token enters native children.
    $rows = [Collections.Generic.List[object]]::new(); $total = -1
    for ($page=1; $page -le 10; $page++) {
        $history = Invoke-RestMethod -Uri "https://api.github.com/repos/$repository/actions/workflows/cloud-signing-fixed.yml/runs?per_page=100&page=$page" -Headers $headers -TimeoutSec 30 -MaximumRedirection 0
        if ($total -eq -1) { $total=[int]$history.total_count }
        if ($total -le 0 -or $total -gt 1000 -or [int]$history.total_count -ne $total) { throw 'Bounded stable history required' }
        foreach ($row in @($history.workflow_runs)) { $rows.Add($row) }
        if ($rows.Count -ge $total) { break }
        if (@($history.workflow_runs).Count -ne 100) { throw 'Incomplete retained history' }
    }
    $fresh=Join-Path $env:RUNNER_TEMP 'costflow-fixed-api/root-history.json'
    $stream=[IO.File]::Open($fresh,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try { $raw=[Text.Encoding]::UTF8.GetBytes((@{pages_complete=($rows.Count -eq $total);total_count=$total;workflow_runs=@($rows.ToArray())}|ConvertTo-Json -Depth 20 -Compress)); $stream.Write($raw) } finally { $stream.Dispose() }
    & python (Join-Path $PSScriptRoot 'cloud_internal_signing.py') history --history $fresh
    if ($LASTEXITCODE -ne 0) { throw 'Artifact already consumed or fixed workflow identity differs' }
    $apiToken = $null; $headers = $null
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
    Add-Type -LiteralPath (Join-Path (Split-Path -Parent $PSScriptRoot) 'CostFlowCurrentUserRoot.cs')
    Add-Type -LiteralPath (Join-Path (Split-Path -Parent $PSScriptRoot) 'CostFlowPublicRootObserver.cs')
    $nativeTid=[CostFlow.PublicRootObservation.Native]::GetCurrentThreadId()
    $nativeContext=@{pid=$PID;tid=$nativeTid;sid=[CostFlow.PublicRootObservation.Native]::ProcessSid($PID);
        session=[Diagnostics.Process]::GetCurrentProcess().SessionId;
        window_station=[CostFlow.PublicRootObservation.Native]::WindowStation();
        thread_desktop=[CostFlow.PublicRootObservation.Native]::ThreadDesktop($nativeTid)}
    [Console]::WriteLine('Public root native context: '+($nativeContext|ConvertTo-Json -Compress))
    [Console]::WriteLine('Public root stage: compile adapter complete')
    $native = [CostFlow.SigningTrust.WindowsCurrentUserRoot]::new()
    $owner = [CostFlow.SigningTrust.OwnedRoot]::new($native,[CostFlow.SigningTrust.RootRow]::FromDer($rootBytes),$rootBytes)
    $owner.Acquire()
    if ($signing) {
        Write-PublicOwnedRootContext $owner; $ownershipReported=$true
        # The existing signer immediately captures and clears both variables
        # before its first subprocess. No child receives the source-read token.
        $env:COSTFLOW_SIGNING_LEAF_PFX_B64 = $encoded
        $env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD = $password
        $encoded = $null; $password = $null
        [Console]::WriteLine('Public root stage: prepared signing begin')
        & (Join-Path $PSScriptRoot 'Invoke-PreparedSigning.ps1') -Version $Version `
            -Approval $Approval -ApprovalSha256 $ApprovalSha256 -PolicySha256 $PolicySha256 `
            -InputRoot $InputRoot -OutputRoot $OutputRoot -Confirmation 'SIGN ONLY THE APPROVED CURRENT COSTFLOW ARTIFACT'
        $coreExit = $LASTEXITCODE
        [Console]::WriteLine('Public root stage: prepared signing returned')
        if ($coreExit -ne 0) { throw 'Prepared signer failed' }
    } else { $coreExit = 0 }
    $passed = $true
} catch { $passed = $false }
finally {
    $env:COSTFLOW_SIGNING_LEAF_PFX_B64 = $null; $env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD = $null
    $encoded = $null; $password = $null; $apiToken = $null; $headers = $null
    if ($null -ne $owner) {
        if(-not $ownershipReported){try{Write-PublicOwnedRootContext $owner; $ownershipReported=$true}catch{}}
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
