<# Shared Root observer supervisor. Rehearse uses public material only; Sign
   delegates to the existing signer child using its already-authorized Secrets.
   Root stages remain capped at 60 seconds. Sign has a 900-second signing stage
   and a 1,200-second child total within the existing 30-minute hosted job.
   Timeout stops only owned processes, retains negative evidence and blocks
   upload. Abrupt termination does not prove Root or private-key cleanup.
   Only hash-approved exact public-CA targeted consent is allowed; no other
   trust store, global input, lookup-based cleanup or automatic retry. #>
[CmdletBinding()]
param([string]$Approval,[string]$ApprovalSha256,[string]$PublicRoot,[string]$ResultPath,
    [ValidateSet('Rehearse','Sign')][string]$Mode='Rehearse',
    [string]$Version,[string]$PolicySha256,[string]$InputRoot,[string]$OutputRoot)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
function Read-PublicRootContext([string]$Raw,[int]$ImporterPid) {
    if($Raw.Length -gt 1024){throw 'PUBLIC_NATIVE_CONTEXT_CAP'}
    $value=$Raw|ConvertFrom-Json
    $keys=@($value.PSObject.Properties.Name|Sort-Object)
    if(($keys -join ',') -cne 'pid,session,sid,thread_desktop,tid,window_station' -or
        $value.pid -ne $ImporterPid -or $value.tid -lt 1 -or $value.tid -gt [uint32]::MaxValue -or
        $value.session -lt 0 -or $value.session -gt 65535 -or
        ($null -ne $value.sid -and $value.sid -cnotmatch '^S-1-[0-9-]{1,128}$')){throw 'PUBLIC_NATIVE_CONTEXT_REJECTED'}
    foreach($name in @('window_station','thread_desktop')) {
        if($null -ne $value.$name -and ($value.$name -isnot [string] -or $value.$name.Length -gt 128 -or $value.$name -match '[\x00-\x1f\x7f]')){throw 'PUBLIC_NATIVE_CONTEXT_REJECTED'}
    }
    return $value
}
function Read-PublicRootOwnedCleanup([string]$Raw) {
    if($Raw.Length -gt 256){throw 'PUBLIC_OWNED_CLEANUP_CAP'}
    $value=$Raw|ConvertFrom-Json
    if((@($value.PSObject.Properties.Name|Sort-Object) -join ',') -cne 'owned,root_sha256' -or
        $value.owned -isnot [bool] -or $value.root_sha256 -cne '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9'){throw 'PUBLIC_OWNED_CLEANUP_REJECTED'}
    return $value.owned
}
function Write-PublicRootControl([string]$Directory,[int]$ImporterPid,[uint32]$NativeTid,[string]$Stage,[bool]$Stop=$false,$Context=$null,
    [long]$StartedTicks=0,[bool]$OwnedCleanup=$false) {
    $raw=@{importer_pid=$ImporterPid;native_thread_id=$NativeTid;stage=$Stage;stop=$Stop;reported_context=$Context;
        importer_started_ticks=$StartedTicks;owned_cleanup=$OwnedCleanup}|ConvertTo-Json -Depth 4 -Compress
    $next=Join-Path $Directory 'control.next';[IO.File]::WriteAllText($next,$raw)
    [IO.File]::Move($next,(Join-Path $Directory 'control.json'),$true)
}
function Wait-PublicRootChild([Diagnostics.Process]$Child,[int]$StageSeconds=60,[int]$TotalSeconds=180,[string]$DiagnosticDirectory='',
    [Diagnostics.Process]$Observer=$null,[ValidateRange(0,900)][int]$SigningSeconds=0) {
    $clock=[Diagnostics.Stopwatch]::StartNew();$stageAt=0L;$updates=0;$stage='child startup'
    $allowed=@('preflight begin','preflight complete','compile adapter begin','compile adapter complete',
        'open CurrentUser Root begin','open CurrentUser Root complete','snapshot begin','snapshot complete',
        'add exact public root begin','add exact public root returned','delete captured context begin',
        'delete captured context returned','close store begin','close store returned')
    if($SigningSeconds -gt 0){$allowed+=@('prepared signing begin','prepared signing returned')}
    $line=$Child.StandardOutput.ReadLineAsync();$stderr=$Child.StandardError.ReadToEndAsync()
    $timedOut=$false;$nativeTid=0;$nativeContext=$null;$ownedCleanup=$false;$ownershipSeen=$false
    $startedTicks=0L
    if($DiagnosticDirectory){$startedTicks=$Child.StartTime.ToUniversalTime().Ticks}
    while($true) {
        if($Observer -and $Observer.HasExited){throw 'PUBLIC_CONFIRMATION_OBSERVER_STOPPED'}
        if ($clock.ElapsedMilliseconds -ge $TotalSeconds*1000 -or
            $clock.ElapsedMilliseconds-$stageAt -ge $(if($stage -ceq 'prepared signing begin' -and $SigningSeconds -gt 0){$SigningSeconds}else{$StageSeconds})*1000) {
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
                    if($DiagnosticDirectory){Write-PublicRootControl $DiagnosticDirectory $Child.Id $nativeTid $stage -Context $nativeContext -StartedTicks $startedTicks -OwnedCleanup $ownedCleanup}
                } elseif($raw.StartsWith('Public root native context: ',[StringComparison]::Ordinal)) {
                    $context=$raw.Substring('Public root native context: '.Length)
                    $nativeContext=Read-PublicRootContext $context $Child.Id
                    $nativeTid=[uint32]$nativeContext.tid
                    if($DiagnosticDirectory){Write-PublicRootControl $DiagnosticDirectory $Child.Id $nativeTid $stage -Context $nativeContext -StartedTicks $startedTicks -OwnedCleanup $ownedCleanup}
                } elseif($raw.StartsWith('Public root owned cleanup: ',[StringComparison]::Ordinal)) {
                    if($ownershipSeen -or $stage -cnotin @('snapshot complete','add exact public root returned')){throw 'PUBLIC_OWNED_CLEANUP_STAGE_REJECTED'}
                    $ownedCleanup=Read-PublicRootOwnedCleanup $raw.Substring('Public root owned cleanup: '.Length)
                    $ownershipSeen=$true
                    if($DiagnosticDirectory){Write-PublicRootControl $DiagnosticDirectory $Child.Id $nativeTid $stage -Context $nativeContext -StartedTicks $startedTicks -OwnedCleanup $ownedCleanup}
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
    return @{timed_out=$timedOut;exit_code=$Child.ExitCode;stage=$stage;native_tid=$nativeTid;
        child_pid=$Child.Id;importer_started_ticks=$startedTicks;owned_cleanup=$ownedCleanup;reported_context=$nativeContext;elapsed_ms=$clock.ElapsedMilliseconds;stage_updates=$updates;
        kill_issued=$timedOut;termination_confirmed=$true;stage_seconds=$StageSeconds;total_seconds=$TotalSeconds}
}
function Write-UnqualifiedRootResult([int]$ObservedExit=-1,[ValidateSet('Rehearse','Sign')][string]$ResultMode='Rehearse') {
    $receipt=@{schema='costflow.current_user_root_result.v1';passed=$false;approval_sha256=$ApprovalSha256;
        root_sha256='5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9';scope='CurrentUser/Root';mode=$ResultMode;
        preexisting=$false;created=$false;mutation_known=$false;introduced_absent=$false;baseline_preserved=$false;
        store_closed=$false;cleanup_confirmed=$false;native_codes=@{add=$null;add_error=$null;delete=$false;delete_error=$null};
        core_exit_code=$ObservedExit;abrupt_termination_proved=$false;release_qualified=$false;promotion_allowed=$false}
    if (Test-Path -LiteralPath $ResultPath) {
        $item=Get-Item -LiteralPath $ResultPath
        if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {throw 'PUBLIC_RESULT_TYPE_CHANGED'}
    }
    $stream=[IO.File]::Open($ResultPath,[IO.FileMode]::Create,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try {$bytes=[Text.Encoding]::UTF8.GetBytes(($receipt|ConvertTo-Json -Depth 5 -Compress));$stream.Write($bytes,0,$bytes.Length);$stream.Flush($true)}
    finally {$stream.Dispose()}
}
function Read-PublicRootPartialReceipt([ValidateSet('Rehearse','Sign')][string]$ResultMode='Rehearse') {
    try {
        $item=Get-Item -LiteralPath $ResultPath
        if($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Length -le 0 -or $item.Length -gt 8192){return $null}
        $value=[IO.File]::ReadAllText($ResultPath)|ConvertFrom-Json
        if($value.schema -cne 'costflow.current_user_root_result.v1' -or $value.mode -cne $ResultMode -or
            $value.scope -cne 'CurrentUser/Root' -or $value.approval_sha256 -cne $ApprovalSha256 -or
            $value.root_sha256 -cne '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9'){return $null}
        $public=@{}
        foreach($name in @('passed','preexisting','created','mutation_known','introduced_absent','baseline_preserved','store_closed','cleanup_confirmed')) {
            if($value.$name -isnot [bool]){return $null};$public[$name]=$value.$name
        }
        $codes=@{}
        foreach($name in @('add','delete')){if($null -ne $value.native_codes.$name -and $value.native_codes.$name -isnot [bool]){return $null};$codes[$name]=$value.native_codes.$name}
        foreach($name in @('add_error','delete_error')){
            $number=$value.native_codes.$name
            if($null -ne $number -and (($number -isnot [long] -and $number -isnot [int]) -or $number -lt [int]::MinValue -or $number -gt [uint32]::MaxValue)){return $null}
            $codes[$name]=$number
        }
        $public.native_codes=$codes
        if($value.core_exit_code -isnot [long] -and $value.core_exit_code -isnot [int]){return $null}
        $public.core_exit_code=$value.core_exit_code
        return $public
    } catch {return $null}
}
function Write-PublicRootDiagnosticZip([string]$Directory,[ValidateSet('costflow-root-rehearsal.json','costflow-root-result.json')][string]$ResultName='costflow-root-rehearsal.json') {
    $members=@{$ResultName=$ResultPath;'supervisor.json'=(Join-Path $Directory 'supervisor.json')}
    foreach($name in @('observation.json','dialog-add.png','dialog-delete.png')) {
        $path=Join-Path $Directory $name
        if(Test-Path -LiteralPath $path){$members[$name]=$path}
    }
    $rawMembers=@{}
    foreach($name in $members.Keys) {
        $item=Get-Item -LiteralPath $members[$name]
        $cap=$(if($name -eq $ResultName){8192}elseif($name -eq 'supervisor.json'){4096}else{32768})
        if($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Length -gt $cap){throw 'PUBLIC_DIAGNOSTIC_MEMBER_CAP_OR_TYPE'}
        $rawMembers[$name]=[IO.File]::ReadAllBytes($members[$name])
    }
    $path=Join-Path $Directory 'evidence.zip'
    $stream=[IO.File]::Open($path,[IO.FileMode]::CreateNew,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
    try {
        $zip=[IO.Compression.ZipArchive]::new($stream,[IO.Compression.ZipArchiveMode]::Create,$true)
        try {foreach($name in @($rawMembers.Keys|Sort-Object)){$entry=$zip.CreateEntry($name,[IO.Compression.CompressionLevel]::NoCompression);$entryStream=$entry.Open();try{$raw=$rawMembers[$name];$entryStream.Write($raw,0,$raw.Length)}finally{$entryStream.Dispose()}}}
        finally {$zip.Dispose()}
        if($stream.Length -gt 131072){throw 'PUBLIC_DIAGNOSTIC_ARCHIVE_CAP'}
        $stream.Position=0;$zip=[IO.Compression.ZipArchive]::new($stream,[IO.Compression.ZipArchiveMode]::Read,$true)
        try {
            if($zip.Entries.Count -ne $rawMembers.Count){throw 'PUBLIC_DIAGNOSTIC_COVERAGE'}
            foreach($entry in $zip.Entries){$entryStream=$entry.Open();$buffer=[IO.MemoryStream]::new();try{$entryStream.CopyTo($buffer);$raw=$buffer.ToArray();if($entry.Length -ne $rawMembers[$entry.FullName].Length -or [Convert]::ToBase64String($raw) -cne [Convert]::ToBase64String($rawMembers[$entry.FullName])){throw 'PUBLIC_DIAGNOSTIC_MEMBER_READBACK'}}finally{$entryStream.Dispose();$buffer.Dispose()}}
        } finally {$zip.Dispose()}
    } finally {$stream.Dispose()}
}
# Capture then clear before constructing any subprocess. Only the fixed signer child
# receives these existing runner Secrets; the public observer receives neither.
$encoded=$env:COSTFLOW_SIGNING_LEAF_PFX_B64;$password=$env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD
$env:COSTFLOW_SIGNING_LEAF_PFX_B64=$null;$env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD=$null
$child=$null;$observer=$null;$started=$false;$observerStarted=$false;$observerOut=$null;$observerError=$null
$ownedResultPath=$false;$ownedDiagnosticDirectory=$false;$passed=$false;$result=$null;$diagnosticDirectory=$null
$supervisor=@{schema='costflow.public_root_supervisor_result.v1';observer_ready=$false;observer_stopped=$false;
    importer=$null;wrapper_exit_code=2;consent_sent=$false;cleanup_qualified=$false;release_qualified=$false}
. (Join-Path $PSScriptRoot 'PublicRootConfirmation.ps1')
try {
    if ($env:RUNNER_OS -cne 'Windows' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or
        $env:GITHUB_JOB -cne $(if($Mode -ceq 'Sign'){'sign'}else{'root_rehearsal'}) -or $ApprovalSha256 -cnotmatch '^[0-9a-f]{64}$') {throw 'PUBLIC_HOSTED_REHEARSAL_ONLY'}
    if($Mode -ceq 'Rehearse' -and ($encoded -or $password)){throw 'PUBLIC_ONLY_CHILD_REQUIRED'}
    if($Mode -ceq 'Sign' -and (-not $encoded -or -not $password -or $PolicySha256 -cnotmatch '^[0-9a-f]{64}$')){throw 'EXACT_SIGNING_CHILD_SCOPE_REQUIRED'}
    [void](Read-PublicRootConfirmationApproval $Approval $ApprovalSha256)
    $resultName=$(if($Mode -ceq 'Sign'){'costflow-root-result.json'}else{'costflow-root-rehearsal.json'})
    $expected=[IO.Path]::GetFullPath((Join-Path $env:RUNNER_TEMP $resultName))
    if ([IO.Path]::GetFullPath($ResultPath) -cne $expected -or (Test-Path -LiteralPath $ResultPath)) {throw 'FRESH_EXACT_RESULT_CHILD_REQUIRED'}
    $ownedResultPath=$true
    $diagnosticDirectory=Join-Path $env:RUNNER_TEMP 'costflow-root-diagnostics'
    if(Test-Path -LiteralPath $diagnosticDirectory){throw 'FRESH_DIAGNOSTIC_DIRECTORY_REQUIRED'}
    [void][IO.Directory]::CreateDirectory($diagnosticDirectory)
    $ownedDiagnosticDirectory=$true
    Write-PublicRootControl $diagnosticDirectory 0 0 'observer startup'
    $observeStart=[Diagnostics.ProcessStartInfo]::new();$observeStart.FileName=Join-Path $PSHOME 'pwsh.exe';$observeStart.UseShellExecute=$false
    $observeStart.RedirectStandardInput=$true;$observeStart.RedirectStandardOutput=$true;$observeStart.RedirectStandardError=$true
    [void]$observeStart.Environment.Remove('GITHUB_TOKEN')
    foreach($argument in @('-NoLogo','-NoProfile','-NonInteractive','-File',(Join-Path $PSScriptRoot 'Observe-PublicRootDialog.ps1'),'-PublicRoot',$PublicRoot,'-Directory',$diagnosticDirectory,
        '-Approval',$Approval,'-ApprovalSha256',$ApprovalSha256,'-Mode',$Mode)){$observeStart.ArgumentList.Add($argument)}
    $observer=[Diagnostics.Process]::new();$observer.StartInfo=$observeStart
    if(-not $observer.Start()){throw 'PUBLIC_OBSERVER_START_FAILED'}
    $observerStarted=$true
    $observer.StandardInput.Close();$observerOut=$observer.StandardOutput.ReadToEndAsync();$observerError=$observer.StandardError.ReadToEndAsync()
    $readyClock=[Diagnostics.Stopwatch]::StartNew()
    while(-not (Test-Path -LiteralPath (Join-Path $diagnosticDirectory 'observer-ready.txt')) -and -not $observer.HasExited -and $readyClock.Elapsed.TotalSeconds -lt 15){Start-Sleep -Milliseconds 50}
    if($observer.HasExited -or -not (Test-Path -LiteralPath (Join-Path $diagnosticDirectory 'observer-ready.txt'))){throw 'PUBLIC_OBSERVER_NOT_READY'}
    $supervisor.observer_ready=$true
    $start=[Diagnostics.ProcessStartInfo]::new()
    $start.FileName=Join-Path $PSHOME 'pwsh.exe';$start.UseShellExecute=$false
    $start.RedirectStandardInput=$true;$start.RedirectStandardOutput=$true;$start.RedirectStandardError=$true
    foreach($argument in @('-NoLogo','-NoProfile','-NonInteractive','-File',(Join-Path $PSScriptRoot 'Invoke-CostFlowCurrentUserRoot.ps1'),
        '-Mode',$Mode,'-Approval',$Approval,'-ApprovalSha256',$ApprovalSha256,'-PublicRoot',$PublicRoot,'-ResultPath',$ResultPath)) {
        $start.ArgumentList.Add($argument)
    }
    if($Mode -ceq 'Sign') {
        foreach($argument in @('-Version',$Version,'-PolicySha256',$PolicySha256,'-InputRoot',$InputRoot,'-OutputRoot',$OutputRoot)){$start.ArgumentList.Add($argument)}
        $start.Environment['COSTFLOW_SIGNING_LEAF_PFX_B64']=$encoded
        $start.Environment['COSTFLOW_SIGNING_LEAF_PFX_PASSWORD']=$password
    }
    $encoded=$null;$password=$null
    $child=[Diagnostics.Process]::new();$child.StartInfo=$start
    try {if (-not $child.Start()) {throw 'PUBLIC_CHILD_START_FAILED'}}
    finally {
        [void]$start.Environment.Remove('COSTFLOW_SIGNING_LEAF_PFX_B64')
        [void]$start.Environment.Remove('COSTFLOW_SIGNING_LEAF_PFX_PASSWORD')
    }
    $started=$true
    $child.StandardInput.Close()
    Write-PublicRootControl $diagnosticDirectory $child.Id 0 'child startup'
    $result=Wait-PublicRootChild $child -DiagnosticDirectory $diagnosticDirectory -Observer $observer -TotalSeconds $(if($Mode -ceq 'Sign'){1200}else{180}) -SigningSeconds $(if($Mode -ceq 'Sign'){900}else{0})
    $supervisor.importer=$result
    if ($result.timed_out -or $result.exit_code -ne 0) {throw 'PUBLIC_CHILD_NOT_QUALIFIED'}
    $receipt=Get-Content -LiteralPath $ResultPath -Raw|ConvertFrom-Json
    if ($receipt.schema -cne 'costflow.current_user_root_result.v1' -or $receipt.passed -ne $true -or
        $receipt.approval_sha256 -cne $ApprovalSha256 -or $receipt.cleanup_confirmed -ne $true -or
        $receipt.mode -cne $Mode) {throw 'PUBLIC_CHILD_RESULT_UNQUALIFIED'}
    $passed=$true
} catch {
    [Console]::WriteLine('Public root rehearsal failed; native cleanup remains unqualified')
} finally {
    $encoded=$null;$password=$null
    if ($null -ne $child) {
        try {
            if ($started -and -not $child.HasExited) {$child.Kill($true);[void]$child.WaitForExit(5000)}
            if($started){$supervisor.importer_stopped=$child.HasExited}
            if($started -and $child.HasExited){$supervisor.actual_importer_exit_code=$child.ExitCode}
        } catch {$supervisor.importer_stop_failed=$true} finally {$child.Dispose()}
    }
    if ($null -ne $observer) {
        try {
            if($observerStarted){
                if($ownedDiagnosticDirectory){Write-PublicRootControl $diagnosticDirectory 0 0 'supervisor complete' $true}
                if(-not $observer.WaitForExit(5000)){$observer.Kill($true);$supervisor.observer_killed=$true}
                $supervisor.observer_stopped=$observer.WaitForExit(5000)
                if($supervisor.observer_stopped){$supervisor.observer_exit_code=$observer.ExitCode;[void]$observerOut.GetAwaiter().GetResult();[void]$observerError.GetAwaiter().GetResult()}
            }
        } catch {$supervisor.observer_stop_failed=$true} finally {$observer.Dispose()}
    }
    if($ownedDiagnosticDirectory) {
        try {
            $observationPath=Join-Path $diagnosticDirectory 'observation.json';$item=Get-Item -LiteralPath $observationPath
            if($item.Length -gt 32768 -or $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'PUBLIC_CONFIRMATION_RECEIPT_TYPE'}
            $observation=Get-Content -LiteralPath $observationPath -Raw|ConvertFrom-Json
            if($observation.schema -cne 'costflow.public_root_ui_observation.v3' -or $observation.consent_sent -isnot [bool]){throw 'PUBLIC_CONFIRMATION_RECEIPT_REQUIRED'}
            $supervisor.consent_sent=$observation.consent_sent
            $supervisor.confirmation_count=@($observation.confirmations).Count
            if($observation.confirmation_blocked -ne $false -or $observation.PSObject.Properties.Name -contains 'observer_failed' -or
                -not $supervisor.observer_stopped -or $supervisor.observer_exit_code -ne 0){throw 'PUBLIC_CONFIRMATION_STOPPED_UNQUALIFIED'}
        } catch {$passed=$false;$supervisor.confirmation_readback_failed=$true}
    }
    if($passed){$supervisor.wrapper_exit_code=0;$supervisor.cleanup_qualified=$true}
    if (-not $passed -and $ownedResultPath) {
        $supervisor.native_receipt_before_override=Read-PublicRootPartialReceipt -ResultMode $Mode
        Write-UnqualifiedRootResult -ResultMode $Mode -ObservedExit $(if($supervisor.ContainsKey('actual_importer_exit_code')){$supervisor.actual_importer_exit_code}else{-1})
    }
    if($ownedDiagnosticDirectory -and $ownedResultPath){[IO.File]::WriteAllText((Join-Path $diagnosticDirectory 'supervisor.json'),($supervisor|ConvertTo-Json -Depth 8 -Compress));Write-PublicRootDiagnosticZip $diagnosticDirectory -ResultName $resultName}
}
if (-not $passed) {exit 2}
[Console]::WriteLine('Public root child completed with positive owned cleanup; release remains unqualified')
