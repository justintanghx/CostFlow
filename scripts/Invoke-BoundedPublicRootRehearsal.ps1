<# Public-only rehearsal supervisor. Every fixed stage has a 60-second cap,
   total child time 180 seconds; the one hosted job remains capped at ten minutes.
   HistoricalUpgrade allows a 480-second fixed body, 660-second importer and
   680-second observer. These limits do not grant execution authority.
   Timeout stops this owned process, preserves a negative receipt and blocks
   qualification. It cannot prove store cleanup after abrupt termination.
   Only separately hash-approved exact public-CA targeted consent is allowed.
   No key operation, alternate trust store, global input or retry. #>
[CmdletBinding()]
param([string]$Approval,[string]$ApprovalSha256,[string]$PublicRoot,[string]$ResultPath,
    [ValidateSet('Rehearse','HistoricalUpgrade')][string]$Mode='Rehearse')
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$historical=$Mode -ceq 'HistoricalUpgrade'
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
    [Diagnostics.Process]$Observer=$null,[bool]$HistoricalUpgrade=$false) {
    $clock=[Diagnostics.Stopwatch]::StartNew();$stageAt=0L;$updates=0;$stage='child startup'
    $allowed=@('preflight begin','preflight complete','compile adapter begin','compile adapter complete',
        'open CurrentUser Root begin','open CurrentUser Root complete','snapshot begin','snapshot complete',
        'add exact public root begin','add exact public root returned','delete captured context begin',
        'delete captured context returned','close store begin','close store returned')
    if($HistoricalUpgrade){$allowed+=@('functional upgrade begin','functional upgrade complete')}
    $functionalStarted=$false; $functionalCompleted=$false
    $line=$Child.StandardOutput.ReadLineAsync();$stderr=$Child.StandardError.ReadToEndAsync()
    $timedOut=$false;$nativeTid=0;$nativeContext=$null;$ownedCleanup=$false;$ownershipSeen=$false
    $startedTicks=0L
    if($DiagnosticDirectory){$startedTicks=$Child.StartTime.ToUniversalTime().Ticks}
    while($true) {
        if($Observer -and $Observer.HasExited){throw 'PUBLIC_CONFIRMATION_OBSERVER_STOPPED'}
        $currentStageSeconds=$(if($HistoricalUpgrade -and $stage -ceq 'functional upgrade begin'){480}else{$StageSeconds})
        if ($clock.ElapsedMilliseconds -ge $TotalSeconds*1000 -or
            $clock.ElapsedMilliseconds-$stageAt -ge $currentStageSeconds*1000) {
            $timedOut=$true;break
        }
        if ($line.IsCompleted) {
            $raw=$line.GetAwaiter().GetResult()
            if ($null -ne $raw) {
                if ($raw.StartsWith('Public root stage: ',[StringComparison]::Ordinal)) {
                    $next=$raw.Substring('Public root stage: '.Length)
                    if ($next -cnotin $allowed -or $updates -ge 32) {throw 'PUBLIC_STAGE_PROTOCOL_REJECTED'}
                    if($next -ceq 'functional upgrade begin') {
                        if($functionalStarted){throw 'PUBLIC_FUNCTIONAL_STAGE_REPEATED'}
                        $functionalStarted=$true
                    }
                    if($next -ceq 'functional upgrade complete') {
                        if(-not $functionalStarted -or $functionalCompleted){throw 'PUBLIC_FUNCTIONAL_STAGE_ORDER_REJECTED'}
                        $functionalCompleted=$true
                    }
                    $stage=$next;$stageAt=$clock.ElapsedMilliseconds;$updates++
                    [Console]::WriteLine('Public root observed stage: '+$stage)
                    if($DiagnosticDirectory){Write-PublicRootControl $DiagnosticDirectory $Child.Id $nativeTid $stage -Context $nativeContext -StartedTicks $startedTicks -OwnedCleanup $ownedCleanup}
                } elseif($raw.StartsWith('Public root native context: ',[StringComparison]::Ordinal)) {
                    $context=$raw.Substring('Public root native context: '.Length)
                    $nativeContext=Read-PublicRootContext $context $Child.Id
                    $nativeTid=[uint32]$nativeContext.tid
                    if($DiagnosticDirectory){Write-PublicRootControl $DiagnosticDirectory $Child.Id $nativeTid $stage -Context $nativeContext -StartedTicks $startedTicks -OwnedCleanup $ownedCleanup}
                } elseif($raw.StartsWith('Public root owned cleanup: ',[StringComparison]::Ordinal)) {
                    $ownedStages=@('snapshot complete','add exact public root returned')
                    if($HistoricalUpgrade){$ownedStages+=@('functional upgrade complete')}
                    if($ownershipSeen -or $stage -cnotin $ownedStages){throw 'PUBLIC_OWNED_CLEANUP_STAGE_REJECTED'}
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
    $result=@{timed_out=$timedOut;exit_code=$Child.ExitCode;stage=$stage;native_tid=$nativeTid;
        child_pid=$Child.Id;importer_started_ticks=$startedTicks;owned_cleanup=$ownedCleanup;reported_context=$nativeContext;elapsed_ms=$clock.ElapsedMilliseconds;stage_updates=$updates;
        kill_issued=$timedOut;termination_confirmed=$true;stage_seconds=$StageSeconds;total_seconds=$TotalSeconds}
    if($HistoricalUpgrade){$result.functional_stage_seconds=480;$result.functional_started=$functionalStarted;$result.functional_completed=$functionalCompleted}
    return $result
}
function Write-UnqualifiedRootResult([int]$ObservedExit=-1) {
    $receipt=@{schema='costflow.current_user_root_result.v1';passed=$false;approval_sha256=$ApprovalSha256;
        root_sha256='5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9';scope='CurrentUser/Root';mode=$Mode;
        preexisting=$false;created=$false;mutation_known=$false;introduced_absent=$false;baseline_preserved=$false;
        store_closed=$false;cleanup_confirmed=$false;native_codes=@{add=$null;add_error=$null;delete=$false;delete_error=$null};
        core_exit_code=$ObservedExit;abrupt_termination_proved=$false;release_qualified=$false;promotion_allowed=$false}
    if($historical){$receipt.combined_functional_upgrade_qualified=$false;$receipt.formal_qualification=$false;$receipt.signature_policy='cache-only-no-revocation';
        $receipt.revocation_qualified=$false;$receipt.timestamp_qualified=$false}
    if (Test-Path -LiteralPath $ResultPath) {
        $item=Get-Item -LiteralPath $ResultPath
        if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {throw 'PUBLIC_RESULT_TYPE_CHANGED'}
    }
    $stream=[IO.File]::Open($ResultPath,[IO.FileMode]::Create,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try {$bytes=[Text.Encoding]::UTF8.GetBytes(($receipt|ConvertTo-Json -Depth 5 -Compress));$stream.Write($bytes,0,$bytes.Length);$stream.Flush($true)}
    finally {$stream.Dispose()}
}
function Read-PublicRootPartialReceipt {
    try {
        $item=Get-Item -LiteralPath $ResultPath
        if($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Length -le 0 -or $item.Length -gt 8192){return $null}
        $value=[IO.File]::ReadAllText($ResultPath)|ConvertFrom-Json
        if($value.schema -cne 'costflow.current_user_root_result.v1' -or $value.mode -cne $Mode -or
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
function Assert-PublicExactBool($Value,[bool]$Expected) {
    if($Value -isnot [bool] -or $Value -ne $Expected){throw 'PUBLIC_COMBINED_BOOLEAN_REQUIRED'}
}
function Assert-HistoricalNativeAssessment($Value) {
    if($Value -isnot [hashtable] -or $Value.sha256 -isnot [string] -or $Value.sha256 -cnotmatch '^[0-9a-f]{64}$' -or
        $Value.bytes -isnot [long] -or $Value.bytes -le 0 -or
        $Value.pe_image_binding -cne 'windows-authenticode-policy' -or
        $Value.timestamp_imprint_signature -cne 'not-separately-qualified' -or
        $Value.native_os_trust -isnot [hashtable] -or $Value.native_os_trust.status -cne '0x00000000' -or
        $Value.native_os_trust.policy -cne 'cache-only-no-revocation'){throw 'PUBLIC_COMBINED_NATIVE_ASSESSMENT_REQUIRED'}
    Assert-PublicExactBool $Value.cms_signature_rechecked $true
    Assert-PublicExactBool $Value.release_gate_satisfied $false
    Assert-PublicExactBool $Value.native_os_trust.trusted $true
    Assert-PublicExactBool $Value.native_os_trust.state_closed $true
}
function Seal-HistoricalCombinedResult {
    # This supervisor alone seals qualification after body, Root cleanup and
    # terminal observation. The Python functional measurement is never rewritten.
    $path=Join-Path $env:RUNNER_TEMP 'costflow-historical-diagnostic/evidence/receipt.json'
    $item=Get-Item -LiteralPath $path
    if($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $item.Length -le 0 -or $item.Length -gt 1048576){throw 'PUBLIC_COMBINED_BODY_RECEIPT_CAP_OR_TYPE'}
    $body=Get-Content -LiteralPath $path -Raw|ConvertFrom-Json -AsHashtable
    if($body -isnot [hashtable] -or $body.schema -cne 'costflow.historical_windows_inplace_upgrade.v1' -or
        $body.diagnostic_mode -cne 'historical-244-to-246-inplace' -or $body.source -isnot [hashtable] -or
        (($body.source.Keys|Sort-Object) -join ',') -cne 'commit,tree' -or
        $body.source.commit -cne $env:FROZEN_SOURCE_SHA -or $body.source.tree -cne $env:FROZEN_SOURCE_TREE -or
        $body.freeze_sha256 -cne $env:FROZEN_MANIFEST_SHA256 -or $body.baseline_freeze_sha256 -cne $env:FROZEN_BASELINE_MANIFEST_SHA256 -or
        $body.signature_policy -cne 'native-success-required' -or $body.failure -ne $null -or
        $body.product_source -cne '095e488d85ac9c5540d8383992054922af42d2c0' -or
        $body.baseline_product_source -cne 'fe1c1d3d5046abc653b5dee7af5b77a6c87ea2bc' -or
        $body.root_scope_finalization -cne 'pending-supervisor' -or $body.upgrade_entry -cne 'ordinary-setup-same-install-directory' -or
        $body.run_attempt -ne 1 -or $body.infrastructure_checks['source.after'].state -cne 'complete') {
        throw 'PUBLIC_COMBINED_BODY_BINDING_REQUIRED'
    }
    Assert-PublicExactBool $body.passed $true
    Assert-PublicExactBool $body.native_functional_body_passed $true
    foreach($name in @('functional_inplace_upgrade_qualified','current_candidate_qualified','release_qualified',
        'exact_245_baseline_qualified','upgrade_qualified','business_qualified','consumer_smartscreen_qualified',
        'trust_store_changed','private_key_used','interactive_flow_qualified','shipping_update_now_executed')) {
        Assert-PublicExactBool $body[$name] $false
    }
    if($body.ContainsKey('forced_cleanup')){Assert-PublicExactBool $body.forced_cleanup $false}
    if($body.owned_process_bindings -isnot [array] -or $body.owned_process_bindings.Count -lt 1) {
        throw 'PUBLIC_COMBINED_PROCESS_BINDINGS_REQUIRED'
    }
    foreach($binding in $body.owned_process_bindings){Assert-PublicExactBool $binding.handle_closed $true}
    foreach($version in @('2.4.4','2.4.6')) {
        $provenance=$body.version_provenance[$version].steps.public_provenance
        if($provenance.signature_policy -cne 'native-success-required' -or
            $provenance.member_identity_origin -cne 'sha256-bound-original-full-package'){throw 'PUBLIC_COMBINED_PROVENANCE_REQUIRED'}
        foreach($name in @('timestamp_separately_qualified','revocation_qualified','consumer_smartscreen_qualified')) {
            Assert-PublicExactBool $provenance[$name] $false
        }
        foreach($role in @('setup','image','updater')){Assert-HistoricalNativeAssessment $provenance[$role]}
    }
    foreach($name in @('baseline_setup_install','upgrade_setup_install','baseline_exit_before_upgrade','upgrade_loopback_switch')) {
        Assert-PublicExactBool $body.steps[$name].completed $true
    }
    foreach($name in @('baseline_setup_install','upgrade_setup_install')) {
        $installed=$body.steps[$name];$version=$(if($name -ceq 'baseline_setup_install'){'2.4.4'}else{'2.4.6'})
        Assert-PublicExactBool $installed.started $true
        if($installed.exit_code -ne 0 -or $installed.installed_version -cne $version){throw 'PUBLIC_COMBINED_INSTALL_REQUIRED'}
    }
    Assert-PublicExactBool $body.steps.baseline_exit_before_upgrade.all_baseline_owned_objects_exited $true
    Assert-PublicExactBool $body.steps.baseline_exit_before_upgrade.same_install_directory $true
    Assert-PublicExactBool $body.steps.baseline_exit_before_upgrade.profile_reseeded $false
    if($body.steps.upgrade_loopback_switch.version -cne '2.4.6'){throw 'PUBLIC_COMBINED_LOOPBACK_REQUIRED'}
    foreach($name in @('baseline_installed_native_trust','upgrade_installed_native_trust')) {
        $assessment=$body.steps[$name]
        if($assessment.policy -cne 'cache-only-no-revocation'){throw 'PUBLIC_COMBINED_INSTALLED_TRUST_REQUIRED'}
        Assert-PublicExactBool $assessment.temporary_root_scope $true
        Assert-PublicExactBool $assessment.outside_runner_trust_qualified $false
        foreach($role in @('image','updater')){Assert-HistoricalNativeAssessment $assessment.files[$role]}
    }
    $writer=$body.steps.dpapi_cold_persistence.writer;$reader=$body.steps.dpapi_cold_persistence.reader
    if($writer.cache_canonical_hash -cnotmatch '^[0-9a-f]{64}$' -or $reader.cache_canonical_hash -cne $writer.cache_canonical_hash) {
        throw 'PUBLIC_COMBINED_PROFILE_BINDING_REQUIRED'
    }
    foreach($profile in @($writer,$reader)) {
        Assert-PublicExactBool $profile.settings_preserved $true
        if($profile.sqlite_integrity -cne 'ok'){throw 'PUBLIC_COMBINED_PROFILE_INTEGRITY_REQUIRED'}
    }
    foreach($name in @('baseline_cold_native_launch','post_upgrade_cold_native_launches')) {
        $launches=$body.steps[$name];$expectedCount=$(if($name -ceq 'baseline_cold_native_launch'){1}else{2})
        if($launches -isnot [array] -or $launches.Count -ne $expectedCount){throw 'PUBLIC_COMBINED_COLD_LAUNCH_COUNT_REQUIRED'}
        foreach($launch in $launches) {
            Assert-PublicExactBool $launch.completed $true
            Assert-PublicExactBool $launch.visible_property_verified $true
            Assert-PublicExactBool $launch.profile.settings_preserved $true
            if($launch.profile.sqlite_integrity -cne 'ok' -or $launch.profile.cache_canonical_hash -cne $writer.cache_canonical_hash) {
                throw 'PUBLIC_COMBINED_COLD_PROFILE_REQUIRED'
            }
        }
    }
    $rootItem=Get-Item -LiteralPath $ResultPath
    if($rootItem.PSIsContainer -or ($rootItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $rootItem.Length -le 0 -or $rootItem.Length -gt 8192){throw 'PUBLIC_COMBINED_ROOT_RECEIPT_TYPE_REQUIRED'}
    $receipt=Get-Content -LiteralPath $ResultPath -Raw|ConvertFrom-Json -AsHashtable
    if($receipt.mode -cne 'HistoricalUpgrade' -or $receipt.core_exit_code -ne 0 -or
        $receipt.approval_sha256 -cne $ApprovalSha256 -or
        $receipt.root_sha256 -cne '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9' -or
        -not $passed -or -not $supervisor.observer_stopped -or $supervisor.observer_exit_code -ne 0) {
        throw 'PUBLIC_COMBINED_LEASE_UNQUALIFIED'
    }
    Assert-PublicExactBool $receipt.passed $true
    Assert-PublicExactBool $receipt.cleanup_confirmed $true
    Assert-PublicExactBool $receipt.combined_functional_upgrade_qualified $false
    Assert-PublicExactBool $observation.completed $true
    Assert-PublicExactBool $observation.confirmation_blocked $false
    $receipt.combined_functional_upgrade_qualified=$true
    $receipt.functional_body_receipt_sha256=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    $receipt.functional_source=@{commit=$env:FROZEN_SOURCE_SHA;tree=$env:FROZEN_SOURCE_TREE}
    $stream=[IO.File]::Open($ResultPath,[IO.FileMode]::Create,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try {$bytes=[Text.Encoding]::UTF8.GetBytes(($receipt|ConvertTo-Json -Depth 8 -Compress));$stream.Write($bytes,0,$bytes.Length);$stream.Flush($true)}
    finally {$stream.Dispose()}
}
function Write-PublicRootDiagnosticZip([string]$Directory) {
    $members=@{'costflow-root-rehearsal.json'=$ResultPath;'supervisor.json'=(Join-Path $Directory 'supervisor.json')}
    foreach($name in @('observation.json','dialog-add.png','dialog-delete.png')) {
        $path=Join-Path $Directory $name
        if(Test-Path -LiteralPath $path){$members[$name]=$path}
    }
    $rawMembers=@{}
    foreach($name in $members.Keys) {
        $item=Get-Item -LiteralPath $members[$name]
        $cap=$(if($name -eq 'costflow-root-rehearsal.json'){8192}elseif($name -eq 'supervisor.json'){4096}else{32768})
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
$child=$null;$observer=$null;$started=$false;$observerStarted=$false;$observerOut=$null;$observerError=$null
$ownedResultPath=$false;$ownedDiagnosticDirectory=$false;$passed=$false;$result=$null;$diagnosticDirectory=$null
$supervisor=@{schema='costflow.public_root_supervisor_result.v1';observer_ready=$false;observer_stopped=$false;
    importer=$null;wrapper_exit_code=2;consent_sent=$false;cleanup_qualified=$false;release_qualified=$false}
if($historical){$supervisor.mode=$Mode;$supervisor.formal_qualification=$false}
. (Join-Path $PSScriptRoot 'PublicRootConfirmation.ps1')
try {
    if ($env:RUNNER_OS -cne 'Windows' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or
        $env:GITHUB_JOB -cne $(if($historical){'historical'}else{'root_rehearsal'}) -or
        $ApprovalSha256 -cnotmatch '^[0-9a-f]{64}$') {throw 'PUBLIC_HOSTED_REHEARSAL_ONLY'}
    foreach($name in @('COSTFLOW_SIGNING_LEAF_PFX_B64','COSTFLOW_SIGNING_LEAF_PFX_PASSWORD')) {
        if (Test-Path "env:$name") {throw 'PUBLIC_ONLY_CHILD_REQUIRED'}
    }
    [void](Read-PublicRootConfirmationApproval $Approval $ApprovalSha256 -Mode $Mode)
    $expected=[IO.Path]::GetFullPath((Join-Path $env:RUNNER_TEMP 'costflow-root-rehearsal.json'))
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
    $child=[Diagnostics.Process]::new();$child.StartInfo=$start
    if (-not $child.Start()) {throw 'PUBLIC_CHILD_START_FAILED'}
    $started=$true
    $child.StandardInput.Close()
    Write-PublicRootControl $diagnosticDirectory $child.Id 0 'child startup'
    if($historical) {
        $result=Wait-PublicRootChild $child -StageSeconds 60 -TotalSeconds 660 -HistoricalUpgrade $true -DiagnosticDirectory $diagnosticDirectory -Observer $observer
    } else {$result=Wait-PublicRootChild $child -DiagnosticDirectory $diagnosticDirectory -Observer $observer}
    $supervisor.importer=$result
    if ($result.timed_out -or $result.exit_code -ne 0) {throw 'PUBLIC_CHILD_NOT_QUALIFIED'}
    $receipt=Get-Content -LiteralPath $ResultPath -Raw|ConvertFrom-Json
    if ($receipt.schema -cne 'costflow.current_user_root_result.v1' -or $receipt.passed -ne $true -or
        $receipt.approval_sha256 -cne $ApprovalSha256 -or $receipt.cleanup_confirmed -ne $true -or
        $receipt.mode -cne $Mode) {throw 'PUBLIC_CHILD_RESULT_UNQUALIFIED'}
    if($historical -and ($receipt.core_exit_code -ne 0 -or $receipt.formal_qualification -ne $false -or
        $receipt.release_qualified -ne $false -or $receipt.promotion_allowed -ne $false -or
        $receipt.revocation_qualified -ne $false -or $receipt.timestamp_qualified -ne $false -or
        $receipt.signature_policy -cne 'cache-only-no-revocation' -or
        -not $result.functional_started -or -not $result.functional_completed)) {throw 'PUBLIC_FUNCTIONAL_RESULT_UNQUALIFIED'}
    $passed=$true
} catch {
    [Console]::WriteLine('Public root rehearsal failed; native cleanup remains unqualified')
} finally {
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
            if($historical -and $observation.completed -ne $true){throw 'PUBLIC_CONFIRMATION_TERMINAL_REQUIRED'}
        } catch {$passed=$false;$supervisor.confirmation_readback_failed=$true}
    }
    if($passed -and $historical) {
        try {Seal-HistoricalCombinedResult}
        catch {$passed=$false;$supervisor.combined_functional_readback_failed=$true}
    }
    if($passed){$supervisor.wrapper_exit_code=0;$supervisor.cleanup_qualified=$true}
    if (-not $passed -and $ownedResultPath) {
        $supervisor.native_receipt_before_override=Read-PublicRootPartialReceipt
        Write-UnqualifiedRootResult $(if($supervisor.ContainsKey('actual_importer_exit_code')){$supervisor.actual_importer_exit_code}else{-1})
    }
    if($ownedDiagnosticDirectory -and $ownedResultPath){[IO.File]::WriteAllText((Join-Path $diagnosticDirectory 'supervisor.json'),($supervisor|ConvertTo-Json -Depth 8 -Compress));Write-PublicRootDiagnosticZip $diagnosticDirectory}
}
if (-not $passed) {exit 2}
[Console]::WriteLine('Public root child completed with positive owned cleanup; release remains unqualified')
