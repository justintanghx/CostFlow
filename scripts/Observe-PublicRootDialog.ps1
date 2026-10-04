<# Bounded public CA observation and separately hash-approved targeted consent.
   No global input, desktop switching, ACL, policy, key or store call. #>
[CmdletBinding()]
param([string]$PublicRoot,[string]$Directory,[string]$Approval,[string]$ApprovalSha256,
    [ValidateSet('Rehearse','HistoricalUpgrade')][string]$Mode='Rehearse')
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
function Get-PublicRootIdentity([byte[]]$Raw) {
    $hash=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($Raw)).ToLowerInvariant()
    if($hash -cne '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9'){throw 'EXACT_PUBLIC_ROOT_REQUIRED'}
    $certificate=[Security.Cryptography.X509Certificates.X509Certificate2]::new($Raw)
    try {return @{common_name=$certificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName,$false);
        subject=$certificate.Subject;issuer=$certificate.Issuer;sha1=$certificate.GetCertHashString().ToUpperInvariant();sha256=$hash.ToUpperInvariant()}}
    finally {$certificate.Dispose()}
}
function Get-PublicRootDialogMatch([string[]]$Texts,[hashtable]$Identity) {
    $cn=$false;$subject=$false;$sha1=$false;$sha256=$false
    $expectedSha1=$Identity.sha1.ToUpperInvariant();$expectedSha256=$Identity.sha256.ToUpperInvariant()
    if($expectedSha1 -cnotmatch '^[0-9A-F]{40}$' -or $expectedSha256 -cnotmatch '^[0-9A-F]{64}$' -or -not $Identity.common_name){throw 'BOUND_PUBLIC_IDENTITY_REQUIRED'}
    foreach($text in $Texts) {
        if ($text.Contains($Identity.common_name,[StringComparison]::OrdinalIgnoreCase)) {$cn=$true}
        if ($text.Contains($Identity.subject,[StringComparison]::OrdinalIgnoreCase)) {$subject=$true}
        $hex=$text.ToUpperInvariant() -replace '[^0-9A-F]',''
        if ($hex.Contains($expectedSha1,[StringComparison]::Ordinal)) {$sha1=$true}
        if ($hex.Contains($expectedSha256,[StringComparison]::Ordinal)) {$sha256=$true}
    }
    $reasons=@();if(-not $cn){$reasons+='bound_common_name_not_found'}
    if(-not ($sha1 -or $sha256)){$reasons+='bound_fingerprint_not_found'}
    return @{common_name=$cn;full_subject=$subject;sha1=$sha1;sha256=$sha256;
        exact_public_ca=$cn -and ($sha1 -or $sha256);reasons=$reasons}
}
function Get-PublicRootObservationScope([hashtable]$Window,[uint32]$ImporterPid,[uint32]$NativeTid,
    [string]$CandidateSid,[string]$ObserverSid,[int]$CandidateSession,[int]$ObserverSession,[string]$Stage,[bool]$OwnedCleanup=$false) {
    $predicates=@{window_class=$Window.class -ceq '#32770';importer_pid=$Window.pid -eq $ImporterPid;
        native_tid=$NativeTid -gt 0 -and $Window.tid -eq $NativeTid;
        sid=[bool]$CandidateSid -and $CandidateSid -ceq $ObserverSid;
        session=$CandidateSession -ge 0 -and $CandidateSession -eq $ObserverSession;
        public_operation_stage=$Stage -ceq 'add exact public root begin' -or ($Stage -ceq 'delete captured context begin' -and $OwnedCleanup)}
    $reasons=@($predicates.Keys|Sort-Object|Where-Object {-not $predicates[$_]}|ForEach-Object {$_+'_not_proved'})
    return @{allowed=$reasons.Count -eq 0;predicates=$predicates;reasons=$reasons}
}
function Read-PublicRootDialogControls([IntPtr]$Window) {
    $handles=@([CostFlow.PublicRootObservation.Native]::Windows($Window));$structure=@();$policies=@()
    $credential=$false;$unsupported=$false;$incomplete=$handles.Count -ge 32
    # Inspect every bounded control's class/style before any WM_GETTEXT. One
    # writable/password edit blocks all text (including the title) and PNG.
    foreach($handle in $handles) {
        $class=[CostFlow.PublicRootObservation.Native]::ClassName($handle)
        $edit=$class -cin @('Edit','RichEdit20W','RICHEDIT50W')
        $readOnly=$edit -and [CostFlow.PublicRootObservation.Native]::ReadOnlyEdit($handle)
        $password=$edit -and [CostFlow.PublicRootObservation.Native]::PasswordEdit($handle)
        $readable=$class -cin @('Static','Button') -or ($readOnly -and -not $password)
        if($edit -and (-not $readOnly -or $password)){$credential=$true}
        if(-not $readable){$unsupported=$true}
        $structure+=,@{class=$class;readonly_edit=$readOnly;password_edit=$password;readable=$readable}
        $policies+=,@{handle=$handle;class=$class;readable=$readable}
    }
    $reasons=@();if($credential){$reasons+='editable_or_password_control'}
    if($incomplete){$reasons+='control_enumeration_cap'}
    if($unsupported){$reasons+='unsupported_control_class'}
    $controls=@();$textBytes=0;$textCapReached=$false
    if(-not $credential -and -not $incomplete) {
        foreach($policy in $policies) {
            if(-not $policy.readable){continue}
            if($controls.Count -ge 16){$textCapReached=$true;break}
            $read=[CostFlow.PublicRootObservation.Native]::ReadText($policy.handle)
            $bytes=[Text.Encoding]::UTF8.GetByteCount($read.Value)
            if($textBytes+$bytes -gt 2048){$textCapReached=$true;continue}
            $textBytes+=$bytes
            $controls+=,@{class=$policy.class;text=$read.Value;read_succeeded=$read.Success;
                read_error=$read.Error;character_cap_reached=$read.CharacterCapReached}
        }
    }
    if($textCapReached){$reasons+='control_text_cap'}
    if(@($controls|Where-Object {-not $_.read_succeeded}).Count){$reasons+='control_text_read_failed'}
    if(@($controls|Where-Object {$_.character_cap_reached}).Count){$reasons+='control_character_cap'}
    return @{structure=$structure;controls=$controls;text_bytes=$textBytes;text_cap_reached=$textCapReached;
        text_read_allowed=-not $credential -and -not $incomplete;
        screenshot_safe=$reasons.Count -eq 0;reasons=$reasons}
}
function New-PublicRootDialogObservation([IntPtr]$Handle,[hashtable]$Window,[uint32]$ImporterPid,[uint32]$NativeTid,
    [string]$CandidateSid,[string]$ObserverSid,[int]$CandidateSession,[int]$ObserverSession,[string]$Stage,[hashtable]$Identity,[bool]$OwnedCleanup=$false) {
    $scope=Get-PublicRootObservationScope $Window $ImporterPid $NativeTid $CandidateSid $ObserverSid $CandidateSession $ObserverSession $Stage $OwnedCleanup
    $detail=@{structure=@();controls=@();text_bytes=0;text_cap_reached=$false;text_read_allowed=$false;screenshot_safe=$false;reasons=@('observation_scope_not_proved')}
    if($scope.allowed){$detail=Read-PublicRootDialogControls $Handle}
    $match=Get-PublicRootDialogMatch @($detail.controls|Where-Object {$_.read_succeeded}|ForEach-Object {$_.text}) $Identity
    $capture=$scope.allowed -and $detail.screenshot_safe -and $match.exact_public_ca
    return @{at=[DateTime]::UtcNow.ToString('o');stage=$Stage;window=$Window;sid=$CandidateSid;session=$CandidateSession;
        observation_scope=$scope;control_observation=$detail;public_ca_match=$match;
        screenshot=@{captured=$false;eligible=$capture;reason=$(if($capture){'pending_capture'}elseif(-not $scope.allowed){'observation_scope_not_proved'}elseif(-not $detail.screenshot_safe){'unsafe_or_incomplete_controls'}else{'exact_public_ca_not_proved'})}}
}
function Merge-PublicRootObservation($Previous,[hashtable]$Current) {
    $Current.last_read=@{at=$Current.at;observation_scope=$Current.observation_scope;public_ca_match=$Current.public_ca_match;
        control_reasons=$Current.control_observation.reasons;text_read_allowed=$Current.control_observation.text_read_allowed;
        safe_text_count=$Current.control_observation.controls.Count}
    $Current.safe_text_observed_at=$Current.at;$Current.preserved_prior_safe_text=$false
    # A destroyed/blocked window after child termination must not erase an
    # earlier safe observation. Keep its timestamp and the latest failure.
    if($Previous -and $Previous.control_observation.controls.Count -gt 0 -and $Current.control_observation.controls.Count -eq 0) {
        $Current.control_observation=$Previous.control_observation;$Current.public_ca_match=$Previous.public_ca_match
        $Current.safe_text_observed_at=$Previous.safe_text_observed_at;$Current.preserved_prior_safe_text=$true
    }
    return $Current
}
function Write-Observation([hashtable]$Value) {
    $raw=[Text.Encoding]::UTF8.GetBytes(($Value|ConvertTo-Json -Depth 12 -Compress))
    if ($raw.Length -gt 32768) {throw 'PUBLIC_OBSERVATION_CAP'}
    $next=Join-Path $Directory 'observation.next'
    [IO.File]::WriteAllBytes($next,$raw)
    [IO.File]::Move($next,(Join-Path $Directory 'observation.json'),$true)
}
function Save-PublicDialogImage([IntPtr]$Window,[string]$Stage) {
    $name=$(if($Stage.StartsWith('delete captured context')){'dialog-delete.png'}else{'dialog-add.png'})
    $path=Join-Path $Directory $name
    if(Test-Path -LiteralPath $path){return @{name=$name;captured=$false;reason='earlier_public_capture_retained'}}
    $rect=[CostFlow.PublicRootObservation.Native+Rect]::new()
    if(-not [CostFlow.PublicRootObservation.Native]::GetWindowRect($Window,[ref]$rect)){return @{captured=$false;reason='rectangle_unavailable'}}
    $width=$rect.Right-$rect.Left;$height=$rect.Bottom-$rect.Top
    if($width -le 0 -or $height -le 0 -or $width -gt 1200 -or $height -gt 900 -or $width*$height -gt 1048576){return @{captured=$false;reason='pixel_cap'}}
    $bitmap=$null;$graphics=$null;$stream=$null;$dc=[IntPtr]::Zero
    try {
        $bitmap=[Drawing.Bitmap]::new($width,$height);$graphics=[Drawing.Graphics]::FromImage($bitmap);$dc=$graphics.GetHdc()
        # This synchronous read is isolated here; the parent owns a deadline
        # and can terminate the observer without blocking the native child cap.
        $ok=[CostFlow.PublicRootObservation.Native]::PrintWindow($Window,$dc,0)
        $graphics.ReleaseHdc($dc);$dc=[IntPtr]::Zero
        if(-not $ok){return @{captured=$false;reason='print_window_unavailable'}}
        $stream=[IO.MemoryStream]::new();$bitmap.Save($stream,[Drawing.Imaging.ImageFormat]::Png)
        if($stream.Length -gt 32768){return @{captured=$false;reason='png_cap'}}
        $raw=$stream.ToArray();[IO.File]::WriteAllBytes($path,$raw)
        return @{captured=$true;name=$name;bytes=$raw.Length;sha256=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($raw)).ToLowerInvariant()}
    } catch {return @{captured=$false;reason='capture_unavailable'}}
    finally {if($dc -ne [IntPtr]::Zero -and $graphics){$graphics.ReleaseHdc($dc)};if($graphics){$graphics.Dispose()};if($bitmap){$bitmap.Dispose()};if($stream){$stream.Dispose()}}
}
$state=$null
. (Join-Path $PSScriptRoot 'PublicRootConfirmation.ps1')
try {
    $historical=$Mode -ceq 'HistoricalUpgrade'
    if($env:RUNNER_OS -cne 'Windows' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or
        $env:GITHUB_JOB -cne $(if($historical){'historical'}else{'root_rehearsal'})){throw 'PUBLIC_OBSERVER_HOST_REQUIRED'}
    if([IO.Path]::GetFullPath($Directory) -cne [IO.Path]::GetFullPath((Join-Path $env:RUNNER_TEMP 'costflow-root-diagnostics'))){throw 'PUBLIC_OBSERVER_DIRECTORY_REQUIRED'}
    [void](Read-PublicRootConfirmationApproval $Approval $ApprovalSha256 -Mode $Mode)
    $raw=[IO.File]::ReadAllBytes($PublicRoot)
    $publicIdentity=Get-PublicRootIdentity $raw;$rootHash=$publicIdentity.sha256.ToLowerInvariant()
    Add-Type -Path @((Join-Path $PSScriptRoot 'CostFlowPublicRootObserver.cs'),(Join-Path $PSScriptRoot 'CostFlowPublicRootConfirmation.cs'))
    Add-Type -AssemblyName System.Drawing
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent();$sid=$identity.User.Value;$identity.Dispose()
    $session=[Diagnostics.Process]::GetCurrentProcess().SessionId;$inputError=0
    $state=@{schema='costflow.public_root_ui_observation.v3';readonly=$false;root_sha256=$rootHash;public_identity=$publicIdentity;
        observer=@{pid=$PID;tid=[CostFlow.PublicRootObservation.Native]::GetCurrentThreadId();sid=$sid;session=$session;
            window_station=[CostFlow.PublicRootObservation.Native]::WindowStation();
            thread_desktop=[CostFlow.PublicRootObservation.Native]::ThreadDesktop([CostFlow.PublicRootObservation.Native]::GetCurrentThreadId());
            input_desktop=[CostFlow.PublicRootObservation.Native]::InputDesktop([ref]$inputError);input_desktop_error=$inputError};
        latest=$null;importer_reported_context=$null;candidates=@();images=@();completed=$false;empty_observation_proves_no_dialog=$false;consent_sent=$false;
        confirmations=@();confirmation_blocked=$false;cleanup_qualified=$false;release_qualified=$false}
    Write-Observation $state
    [IO.File]::WriteAllText((Join-Path $Directory 'observer-ready.txt'),'ready')
    $clock=[Diagnostics.Stopwatch]::StartNew();$seen=@{};$sample=0;$confirmationLedger=@{}
    $observerSeconds=$(if($historical){680}else{220})
    while($clock.Elapsed.TotalSeconds -lt $observerSeconds) {
        $control=$null
        try{$control=[IO.File]::ReadAllText((Join-Path $Directory 'control.json'))|ConvertFrom-Json}catch{}
        if($control -and $control.stop){$state.completed=$true;break}
        if($control -and $control.importer_pid -gt 0) {
            if($control.reported_context){$state.importer_reported_context=$control.reported_context}
            $targetPid=[uint32]$control.importer_pid;$stage=[string]$control.stage
            $target=$null;$targetSid=$null;$targetSession=-1;$threads=@()
            try {
                $target=[Diagnostics.Process]::GetProcessById($targetPid);$targetSession=$target.SessionId
                $targetSid=[CostFlow.PublicRootObservation.Native]::ProcessSid($targetPid)
                $threads=@($target.Threads|Select-Object -First 16|ForEach-Object {
                    @{tid=$_.Id;state=$_.ThreadState.ToString();wait_reason=$(if($_.ThreadState -eq [Diagnostics.ThreadState]::Wait){$_.WaitReason.ToString()}else{$null})}
                })
            } catch {} finally {if($target){$target.Dispose()}}
            $windows=@();$dialogReads=0;$targetWindows=@();$targetEnumeration=$null
            if($stage -cin @('add exact public root begin','delete captured context begin') -and $control.native_thread_id -gt 0) {
                $found=Get-PublicRootTargetWindows $control $sid $session
                $targetEnumeration=@{complete=$found.Complete;pending=$found.Pending;reason=$found.Reason;error=$found.Error;
                    scoped_windows_scanned=$found.Scanned;visible_dialogs=$found.Windows.Count}
                # Pending waits within this same clock and the supervisor's
                # existing stage deadline; it never reads text or reserves input.
                if(-not $found.Complete -and -not $found.Pending){$state.target_enumeration_failure=$targetEnumeration;Write-Observation $state;throw 'PUBLIC_TARGET_ENUMERATION_NOT_PROVED'}
                $targetWindows=@($found.Windows)
            }
            foreach($window in $targetWindows) {
                if(-not [CostFlow.PublicRootObservation.Native]::Visible($window)){continue}
                $windowPid=[CostFlow.PublicRootObservation.Native]::ProcessId($window)
                $class=[CostFlow.PublicRootObservation.Native]::ClassName($window);$owner=[CostFlow.PublicRootObservation.Native]::Owner($window)
                $row=@{hwnd=$window.ToInt64();pid=$windowPid;tid=[CostFlow.PublicRootObservation.Native]::ThreadId($window);class=$class;owner=$owner.ToInt64()}
                if($windows.Count -lt 16){$windows+=,$row}
                if($class -cne '#32770' -or $windowPid -ne $targetPid -or
                    $stage -cnotin @('add exact public root begin','delete captured context begin') -or $dialogReads -ge 4){continue};$dialogReads++
                $candidateSid=[CostFlow.PublicRootObservation.Native]::ProcessSid($windowPid);$candidateSession=-1
                try{$p=[Diagnostics.Process]::GetProcessById($windowPid);$candidateSession=$p.SessionId;$p.Dispose()}catch{}
                $candidate=New-PublicRootDialogObservation $window $row $targetPid ([uint32]$control.native_thread_id) $candidateSid $sid $candidateSession $session $stage $publicIdentity ([bool]$control.owned_cleanup)
                $key=$window.ToInt64().ToString()
                if($seen.ContainsKey($key)){$candidate=Merge-PublicRootObservation $state.candidates[$seen[$key]] $candidate;$state.candidates[$seen[$key]]=$candidate}
                elseif($state.candidates.Count -lt 2){$candidate=Merge-PublicRootObservation $null $candidate;$seen[$key]=$state.candidates.Count;$state.candidates+=,$candidate}
                else{continue}
                Write-Observation $state # Persist scope, safe text and every predicate even on failed matching.
                if($candidate.screenshot.eligible){
                    $candidate.screenshot=Save-PublicDialogImage $window $stage
                    if($candidate.screenshot.captured -and $state.images.Count -lt 2){
                        $state.images+=,@{at=$candidate.at;window=$row;root_sha256=$rootHash;
                            observation_scope=$candidate.observation_scope;public_ca_match=$candidate.public_ca_match;image=$candidate.screenshot}
                    }
                }
                Invoke-PublicRootTargetedConfirmation $window (Join-Path $Directory 'control.json') $sid $session $publicIdentity $raw $state $confirmationLedger
            }
            $tid=[uint32]$control.native_thread_id
            $state.latest=@{at=[DateTime]::UtcNow.ToString('o');stage=$stage;sample=$sample;importer=@{pid=$targetPid;tid=$tid;sid=$targetSid;session=$targetSession;
                thread_desktop=$(if($tid){[CostFlow.PublicRootObservation.Native]::ThreadDesktop($tid)}else{$null});threads=$threads};windows=$windows;window_limit=16;dialog_read_limit=4;target_enumeration=$targetEnumeration}
            $sample++;Write-Observation $state
        }
        Start-Sleep -Milliseconds 1000
    }
    if(-not $state.completed){$state.observation_deadline_reached=$true;throw 'PUBLIC_OBSERVATION_DEADLINE'}
} catch {if($state){$state.observer_failed=$true}}
finally {if($state){Write-Observation $state}}
if($state -and $state.ContainsKey('observer_failed')){exit 2}
