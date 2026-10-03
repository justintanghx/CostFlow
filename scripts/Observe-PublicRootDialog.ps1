<# Independent bounded observer; only public CA dialogs on the accessible
   desktop. No consent/input, desktop switching, ACL, policy, key or store call. #>
[CmdletBinding()]
param([string]$PublicRoot,[string]$Directory)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
function Test-ExactPublicRootDialog([string[]]$Texts,[string]$Sha1,[string]$Sha256,
    [string]$CandidateSid,[string]$ObserverSid,[int]$CandidateSession,[int]$ObserverSession) {
    if (-not $CandidateSid -or $CandidateSid -cne $ObserverSid -or $CandidateSession -ne $ObserverSession) {return $false}
    $subject=$false;$fingerprint=$false
    foreach($text in $Texts) {
        if ($text.Contains('CostFlowInternalCA',[StringComparison]::Ordinal)) {$subject=$true}
        $hex=$text.ToUpperInvariant() -replace '[^0-9A-F]',''
        if ($hex.Contains($Sha1,[StringComparison]::Ordinal) -or $hex.Contains($Sha256,[StringComparison]::Ordinal)) {$fingerprint=$true}
    }
    return $subject -and $fingerprint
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
    if(Test-Path -LiteralPath $path){return @{name=$name;captured=$true}}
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
try {
    if($env:RUNNER_OS -cne 'Windows' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or $env:GITHUB_JOB -cne 'root_rehearsal'){throw 'PUBLIC_OBSERVER_HOST_REQUIRED'}
    if([IO.Path]::GetFullPath($Directory) -cne [IO.Path]::GetFullPath((Join-Path $env:RUNNER_TEMP 'costflow-root-diagnostics'))){throw 'PUBLIC_OBSERVER_DIRECTORY_REQUIRED'}
    $raw=[IO.File]::ReadAllBytes($PublicRoot)
    $rootHash=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($raw)).ToLowerInvariant()
    if($rootHash -cne '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9'){throw 'EXACT_PUBLIC_ROOT_REQUIRED'}
    $root=[Security.Cryptography.X509Certificates.X509Certificate2]::new($raw)
    $sha1=$root.GetCertHashString();$root.Dispose()
    Add-Type -Path (Join-Path $PSScriptRoot 'CostFlowPublicRootObserver.cs')
    Add-Type -AssemblyName System.Drawing
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent();$sid=$identity.User.Value;$identity.Dispose()
    $session=[Diagnostics.Process]::GetCurrentProcess().SessionId;$inputError=0
    $state=@{schema='costflow.public_root_ui_observation.v1';readonly=$true;root_sha256=$rootHash;
        observer=@{pid=$PID;tid=[CostFlow.PublicRootObservation.Native]::GetCurrentThreadId();sid=$sid;session=$session;
            window_station=[CostFlow.PublicRootObservation.Native]::WindowStation();
            thread_desktop=[CostFlow.PublicRootObservation.Native]::ThreadDesktop([CostFlow.PublicRootObservation.Native]::GetCurrentThreadId());
            input_desktop=[CostFlow.PublicRootObservation.Native]::InputDesktop([ref]$inputError);input_desktop_error=$inputError};
        latest=$null;importer_reported_context=$null;candidates=@();completed=$false;empty_observation_proves_no_dialog=$false;consent_sent=$false;
        cleanup_qualified=$false;release_qualified=$false}
    Write-Observation $state
    [IO.File]::WriteAllText((Join-Path $Directory 'observer-ready.txt'),'ready')
    $clock=[Diagnostics.Stopwatch]::StartNew();$seen=@{};$sample=0
    while($clock.Elapsed.TotalSeconds -lt 220) {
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
            $windows=@();$dialogReads=0
            foreach($window in [CostFlow.PublicRootObservation.Native]::Windows([IntPtr]::Zero)) {
                if(-not [CostFlow.PublicRootObservation.Native]::Visible($window)){continue}
                $windowPid=[CostFlow.PublicRootObservation.Native]::ProcessId($window)
                $class=[CostFlow.PublicRootObservation.Native]::ClassName($window);$owner=[CostFlow.PublicRootObservation.Native]::Owner($window)
                $row=@{hwnd=$window.ToInt64();pid=$windowPid;tid=[CostFlow.PublicRootObservation.Native]::ThreadId($window);class=$class;owner=$owner.ToInt64()}
                if($windows.Count -lt 16){$windows+=,$row}
                if($class -cne '#32770' -or $dialogReads -ge 4){continue};$dialogReads++
                $controls=@();$controlWindows=@([CostFlow.PublicRootObservation.Native]::Windows($window));$textBytes=0
                $safeControls=$controlWindows.Count -lt 32;$textCapReached=$false
                foreach($controlWindow in $controlWindows) {
                    $controlClass=[CostFlow.PublicRootObservation.Native]::ClassName($controlWindow)
                    $readable=$controlClass -cin @('Static','Button','SysLink') -or
                        ($controlClass -cin @('Edit','RichEdit20W','RICHEDIT50W') -and [CostFlow.PublicRootObservation.Native]::ReadOnlyEdit($controlWindow))
                    if(-not $readable){$safeControls=$false;continue}
                    $text=[CostFlow.PublicRootObservation.Native]::Text($controlWindow);$textBytes+=[Text.Encoding]::UTF8.GetByteCount($text)
                    if($textBytes -gt 8192){$textCapReached=$true;$safeControls=$false;continue}
                    if($controls.Count -lt 16){$controls+=,@{class=$controlClass;text=$text}}
                }
                $candidateSid=[CostFlow.PublicRootObservation.Native]::ProcessSid($windowPid);$candidateSession=-1
                try{$p=[Diagnostics.Process]::GetProcessById($windowPid);$candidateSession=$p.SessionId;$p.Dispose()}catch{}
                if(-not (Test-ExactPublicRootDialog @($controls|ForEach-Object {$_.text}) $sha1 $rootHash $candidateSid $sid $candidateSession $session)){continue}
                $ownerIds=@();$owned=$windowPid -eq $targetPid
                for($index=0;$index -lt 4 -and $owner -ne [IntPtr]::Zero;$index++){
                    $ownerPid=[CostFlow.PublicRootObservation.Native]::ProcessId($owner);$ownerIds+=,$ownerPid
                    if($ownerPid -eq $targetPid){$owned=$true};$owner=[CostFlow.PublicRootObservation.Native]::Owner($owner)
                }
                $kind=$(if($stage.StartsWith('delete captured context')){'delete'}else{'add'})
                if(-not $seen.ContainsKey($kind) -and $state.candidates.Count -lt 2){
                    $candidate=@{at=[DateTime]::UtcNow.ToString('o');stage=$stage;window=$row;title=[CostFlow.PublicRootObservation.Native]::Text($window);sid=$candidateSid;session=$candidateSession;
                        owner_pids=$ownerIds;importer_owner_proved=$owned;controls=$controls;control_text_cap_reached=$textCapReached;public_ca_fingerprint_matched=$true;
                        screenshot=@{captured=$false;reason=$(if($safeControls){'pending_capture'}else{'unsupported_controls'})}}
                    $state.candidates+=,$candidate;$seen[$kind]=$true
                    Write-Observation $state # Persist text/structure before a potentially blocked screenshot.
                    if($safeControls){$candidate.screenshot=Save-PublicDialogImage $window $stage}
                }
            }
            $tid=[uint32]$control.native_thread_id
            $state.latest=@{at=[DateTime]::UtcNow.ToString('o');stage=$stage;sample=$sample;importer=@{pid=$targetPid;tid=$tid;sid=$targetSid;session=$targetSession;
                thread_desktop=$(if($tid){[CostFlow.PublicRootObservation.Native]::ThreadDesktop($tid)}else{$null});threads=$threads};windows=$windows;window_limit=16;dialog_read_limit=4}
            $sample++;Write-Observation $state
        }
        Start-Sleep -Milliseconds 1000
    }
} catch {if($state){$state.observer_failed=$true}}
finally {if($state){Write-Observation $state}}
