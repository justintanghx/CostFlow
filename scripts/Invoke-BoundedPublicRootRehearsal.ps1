<# Public-only rehearsal supervisor. Every fixed stage has a 60-second cap,
   total child time 180 seconds; the one hosted job remains capped at ten minutes.
   Timeout stops this owned process, preserves a negative receipt and blocks
   qualification. It cannot prove store cleanup after abrupt termination.
   No warning/consent automation, key operation, alternate trust store or retry. #>
[CmdletBinding()]
param([string]$Approval,[string]$ApprovalSha256,[string]$PublicRoot,[string]$ResultPath)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
function Wait-PublicRootChild([Diagnostics.Process]$Child,[int]$StageSeconds=60,[int]$TotalSeconds=180) {
    $clock=[Diagnostics.Stopwatch]::StartNew();$stageAt=0L;$updates=0;$stage='child startup'
    $allowed=@('preflight begin','preflight complete','compile adapter begin','compile adapter complete',
        'open CurrentUser Root begin','open CurrentUser Root complete','snapshot begin','snapshot complete',
        'add exact public root begin','add exact public root returned','delete captured context begin',
        'delete captured context returned','close store begin','close store returned')
    $line=$Child.StandardOutput.ReadLineAsync();$stderr=$Child.StandardError.ReadToEndAsync()
    $timedOut=$false
    while($true) {
        if ($clock.ElapsedMilliseconds -ge $TotalSeconds*1000 -or
            $clock.ElapsedMilliseconds-$stageAt -ge $StageSeconds*1000) {
            $timedOut=$true;break
        }
        if ($line.IsCompleted) {
            $raw=$line.GetAwaiter().GetResult()
            if ($null -ne $raw) {
                if ($raw.StartsWith('Public root stage: ',[StringComparison]::Ordinal)) {
                    $next=$raw.Substring('Public root stage: '.Length)
                    if ($next -cnotin $allowed -or $updates -ge 32) {throw 'PUBLIC_STAGE_PROTOCOL_REJECTED'}
                    $stage=$next;$stageAt=$clock.ElapsedMilliseconds;$updates++
                    [Console]::WriteLine('Public root observed stage: '+$stage)
                }
                $line=$Child.StandardOutput.ReadLineAsync()
                continue
            }
            if ($Child.HasExited) {break}
        }
        Start-Sleep -Milliseconds 50
    }
    if ($timedOut) {
        [Console]::WriteLine('Public root timeout at observed stage: '+$stage)
        $Child.Kill($true)
    }
    if (-not $Child.WaitForExit(5000)) {throw 'PUBLIC_CHILD_TERMINATION_UNCONFIRMED'}
    [void]$stderr.GetAwaiter().GetResult()
    return @{timed_out=$timedOut;exit_code=$Child.ExitCode;stage=$stage}
}
function Write-UnqualifiedRootResult {
    $receipt=@{schema='costflow.current_user_root_result.v1';passed=$false;approval_sha256=$ApprovalSha256;
        root_sha256='5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9';scope='CurrentUser/Root';mode='Rehearse';
        preexisting=$false;created=$false;mutation_known=$false;introduced_absent=$false;baseline_preserved=$false;
        store_closed=$false;cleanup_confirmed=$false;native_codes=@{add=$null;add_error=$null;delete=$false;delete_error=$null};
        core_exit_code=-1;abrupt_termination_proved=$false;release_qualified=$false;promotion_allowed=$false}
    if (Test-Path -LiteralPath $ResultPath) {
        $item=Get-Item -LiteralPath $ResultPath
        if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {throw 'PUBLIC_RESULT_TYPE_CHANGED'}
    }
    $stream=[IO.File]::Open($ResultPath,[IO.FileMode]::Create,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try {$bytes=[Text.Encoding]::UTF8.GetBytes(($receipt|ConvertTo-Json -Depth 5 -Compress));$stream.Write($bytes,0,$bytes.Length);$stream.Flush($true)}
    finally {$stream.Dispose()}
}
$child=$null;$started=$false;$ownedResultPath=$false;$passed=$false
try {
    if ($env:RUNNER_OS -cne 'Windows' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or
        $env:GITHUB_JOB -cne 'root_rehearsal' -or $ApprovalSha256 -cnotmatch '^[0-9a-f]{64}$') {throw 'PUBLIC_HOSTED_REHEARSAL_ONLY'}
    foreach($name in @('COSTFLOW_SIGNING_LEAF_PFX_B64','COSTFLOW_SIGNING_LEAF_PFX_PASSWORD')) {
        if (Test-Path "env:$name") {throw 'PUBLIC_ONLY_CHILD_REQUIRED'}
    }
    $expected=[IO.Path]::GetFullPath((Join-Path $env:RUNNER_TEMP 'costflow-root-rehearsal.json'))
    if ([IO.Path]::GetFullPath($ResultPath) -cne $expected -or (Test-Path -LiteralPath $ResultPath)) {throw 'FRESH_EXACT_RESULT_CHILD_REQUIRED'}
    $ownedResultPath=$true
    $start=[Diagnostics.ProcessStartInfo]::new()
    $start.FileName=Join-Path $PSHOME 'pwsh.exe';$start.UseShellExecute=$false
    $start.RedirectStandardInput=$true;$start.RedirectStandardOutput=$true;$start.RedirectStandardError=$true
    foreach($argument in @('-NoLogo','-NoProfile','-NonInteractive','-File',(Join-Path $PSScriptRoot 'Invoke-CostFlowCurrentUserRoot.ps1'),
        '-Mode','Rehearse','-Approval',$Approval,'-ApprovalSha256',$ApprovalSha256,'-PublicRoot',$PublicRoot,'-ResultPath',$ResultPath)) {
        $start.ArgumentList.Add($argument)
    }
    $child=[Diagnostics.Process]::new();$child.StartInfo=$start
    if (-not $child.Start()) {throw 'PUBLIC_CHILD_START_FAILED'}
    $started=$true
    $child.StandardInput.Close()
    $result=Wait-PublicRootChild $child
    if ($result.timed_out -or $result.exit_code -ne 0) {throw 'PUBLIC_CHILD_NOT_QUALIFIED'}
    $receipt=Get-Content -LiteralPath $ResultPath -Raw|ConvertFrom-Json
    if ($receipt.schema -cne 'costflow.current_user_root_result.v1' -or $receipt.passed -ne $true -or
        $receipt.approval_sha256 -cne $ApprovalSha256 -or $receipt.cleanup_confirmed -ne $true -or
        $receipt.mode -cne 'Rehearse') {throw 'PUBLIC_CHILD_RESULT_UNQUALIFIED'}
    $passed=$true
} catch {
    [Console]::WriteLine('Public root rehearsal failed; native cleanup remains unqualified')
} finally {
    if ($null -ne $child) {
        if ($started -and -not $child.HasExited) {$child.Kill($true);[void]$child.WaitForExit(5000)}
        $child.Dispose()
    }
    if (-not $passed -and $ownedResultPath) {Write-UnqualifiedRootResult}
}
if (-not $passed) {exit 2}
[Console]::WriteLine('Public root child completed with positive owned cleanup; release remains unqualified')
