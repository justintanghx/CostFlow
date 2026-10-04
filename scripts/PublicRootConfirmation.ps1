<# Shared exact authority/decision helpers. Dot-sourcing performs no operation. #>
function Read-PublicRootConfirmationApproval([string]$Path,[string]$Sha256) {
    $item=Get-Item -LiteralPath $Path
    if($Sha256 -cnotmatch '^[0-9a-f]{64}$' -or $item.PSIsContainer -or
        ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Length -gt 8192 -or
        (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() -cne $Sha256){throw 'EXACT_CONFIRMATION_APPROVAL_REQUIRED'}
    $value=Get-Content -LiteralPath $Path -Raw|ConvertFrom-Json -AsHashtable
    $fixed=@{mode='single-targeted-public-ca-yes-v1';approved=$true;
        root_sha256='5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9';
        root_sha1='87734B6EF04C407D3DC2E14906C8ECBEEAEB8EC4';max_add_attempts=[long]1;max_owned_delete_attempts=[long]1;
        unknown_dialogs_stop=$true;preserve_windows_protection=$true}
    $trust=@{mode='disposable-current-user-root-v1';root_sha256=$fixed.root_sha256;repository='justintanghx/CostFlow';
        runner='windows-2025';location='CurrentUser';store='Root';max_jobs=[long]1;max_attempts=[long]1;
        remove_only_new_exact_context=$true;strict_online_revocation=$true}
    $signing=$value.schema -cin @('costflow.prepared_signing_approval.v3','costflow.internal_test_signing_approval.v1')
    $scope=$(if($signing){$value.signing.trust}else{$value.trust})
    if($signing) {
        $scope=$value.signing.trust
        $trust=@{mode='disposable-current-user-root-internal-test-v1';root_sha256=$fixed.root_sha256;
            repository='justintanghx/CostFlow-Signing';runner='windows-2025';location='CurrentUser';store='Root';
            max_jobs=[long]1;max_attempts=[long]1;remove_only_new_exact_context=$true;
            publisher_revocation='not-checked';publisher_revocation_qualified=$false;timestamp_authority_revocation='online';
            public_release_allowed=$false;system_revocation_settings_changed=$false;
            native_rehearsal_sha256=$scope.native_rehearsal_sha256}
        if($value.repository -cne 'justintanghx/CostFlow-Signing' -or $value.signing.approved -ne $true -or
            $value.signing.zero_spend_sha256 -cnotmatch '^[0-9a-f]{64}$' -or
            $scope.native_rehearsal_sha256 -cnotmatch '^[0-9a-f]{64}$' -or $value.promotion_allowed -ne $false){throw 'EXACT_PUBLIC_CONFIRMATION_SCOPE_REQUIRED'}
    } elseif($value.schema -cne 'costflow.current_user_root_rehearsal_approval.v1' -or
        $value.repository -cne 'justintanghx/CostFlow' -or $value.zero_spend.approved -ne $true -or
        $value.zero_spend.evidence_sha256 -cnotmatch '^[0-9a-f]{64}$'){throw 'EXACT_PUBLIC_CONFIRMATION_SCOPE_REQUIRED'}
    if($value.enabled -isnot [bool] -or $value.enabled -ne $true -or
        $value.confirmation -isnot [hashtable] -or
        (($value.confirmation.Keys|Sort-Object) -join ',') -cne (($fixed.Keys|Sort-Object) -join ',')){throw 'EXACT_PUBLIC_CONFIRMATION_SCOPE_REQUIRED'}
    if((($scope.Keys|Sort-Object) -join ',') -cne (($trust.Keys|Sort-Object) -join ',')){throw 'EXACT_PUBLIC_CONFIRMATION_SCOPE_REQUIRED'}
    foreach($key in $trust.Keys) {
        if($scope[$key].GetType() -ne $trust[$key].GetType() -or $scope[$key] -cne $trust[$key]){throw 'EXACT_PUBLIC_CONFIRMATION_SCOPE_REQUIRED'}
    }
    foreach($key in $fixed.Keys) {
        if($value.confirmation[$key].GetType() -ne $fixed[$key].GetType() -or $value.confirmation[$key] -cne $fixed[$key]){throw 'EXACT_PUBLIC_CONFIRMATION_SCOPE_REQUIRED'}
    }
    return $value
}
function Get-PublicRootConfirmationDecision([hashtable]$Candidate,$Control,[hashtable]$Importer,
    [string]$ObserverSid,[int]$ObserverSession,[hashtable]$Identity) {
    $operation=$(if($Control.stage -ceq 'add exact public root begin'){'add'}elseif($Control.stage -ceq 'delete captured context begin'){'delete'}else{''})
    $buttons=@($Candidate.control_observation.controls|Where-Object {$_.class -ceq 'Button'})
    $yes=@($buttons|Where-Object {$_.text -cin @('Yes','&Yes')});$no=@($buttons|Where-Object {$_.text -cin @('No','&No')})
    $text=(@($Candidate.control_observation.controls|Where-Object {$_.class -ceq 'Static'}|ForEach-Object {$_.text}) -join "`n")
    $question=$(if($operation -ceq 'add'){'Do you want to install this certificate?'}else{'Do you want to DELETE the following certificate from the Root Store?'})
    $predicates=@{operation=[bool]$operation;public_der=$Identity.sha256 -ceq '5D4E6BA6D3BB0AC2A39E270874F3EA6A9AFA3239C05CB9D706583B0CBD44E5A9';
        displayed_sha1=$Candidate.public_ca_match.sha1;exact_ca=$Candidate.public_ca_match.exact_public_ca;
        fresh_scope=$Candidate.observation_scope.allowed;safe_controls=$Candidate.control_observation.screenshot_safe;
        strict_control_classes=@($Candidate.control_observation.structure|Where-Object {$_.class -cnotin @('Static','Button')}).Count -eq 0;
        unique_yes_no=$buttons.Count -eq 2 -and $yes.Count -eq 1 -and $no.Count -eq 1;
        exact_operation_question=$text.Contains($question,[StringComparison]::Ordinal);
        current_stage=$Candidate.stage -ceq $Control.stage;
        live_importer=$Importer.alive -eq $true;pid=$Importer.pid -eq $Control.importer_pid -and $Candidate.window.pid -eq $Control.importer_pid;
        tid=$Control.native_thread_id -gt 0 -and $Candidate.window.tid -eq $Control.native_thread_id;
        process_start=$Control.importer_started_ticks -gt 0 -and $Importer.started_ticks -eq $Control.importer_started_ticks;
        user=[bool]$Importer.sid -and $Importer.sid -ceq $ObserverSid;
        session=$Importer.session -ge 0 -and $Importer.session -eq $ObserverSession;
        owned_delete=$operation -cne 'delete' -or $Control.owned_cleanup -eq $true;
        desktop=$Importer.window_station -ceq 'WinSta0' -and $Importer.thread_desktop -ceq 'Default'}
    if($Candidate.ContainsKey('preserved_prior_safe_text') -and $Candidate.preserved_prior_safe_text){$predicates.fresh_scope=$false}
    $reasons=@($predicates.Keys|Sort-Object|Where-Object {-not $predicates[$_]}|ForEach-Object {$_+'_not_proved'})
    return @{allowed=$reasons.Count -eq 0;operation=$operation;predicates=$predicates;reasons=$reasons}
}
function Get-PublicRootTargetWindows($Control,[string]$ObserverSid,[int]$ObserverSession) {
    return [CostFlow.PublicRootConfirmation.Consent]::FindTargetWindows([uint32]$Control.importer_pid,
        [uint32]$Control.native_thread_id,$ObserverSid,$ObserverSession,[long]$Control.importer_started_ticks)
}
function Invoke-PublicRootTargetedConfirmation([IntPtr]$Window,[string]$ControlPath,[string]$ObserverSid,
    [int]$ObserverSession,[hashtable]$Identity,[byte[]]$PublicDer,[hashtable]$State,[hashtable]$Ledger) {
    $controlRaw=[IO.File]::ReadAllText($ControlPath)
    if($controlRaw.Length -gt 2048){throw 'PUBLIC_CONFIRMATION_CONTROL_CAP'}
    $control=$controlRaw|ConvertFrom-Json
    $operation=$(if($control.stage -ceq 'add exact public root begin'){'add'}elseif($control.stage -ceq 'delete captured context begin'){'delete'}else{''})
    if(-not $operation -or $Ledger.ContainsKey($operation)){return}
    $targetPid=[uint32]$control.importer_pid;$tid=[uint32]$control.native_thread_id
    $importer=@{alive=$false;pid=$targetPid;started_ticks=0L;sid=$null;session=-1;window_station=$null;thread_desktop=$null}
    $process=$null
    try {
        $process=[Diagnostics.Process]::GetProcessById($targetPid)
        $importer.alive=-not $process.HasExited;$importer.started_ticks=$process.StartTime.ToUniversalTime().Ticks
        $importer.session=$process.SessionId;$importer.sid=[CostFlow.PublicRootObservation.Native]::ProcessSid($targetPid)
        $importer.window_station=[CostFlow.PublicRootObservation.Native]::WindowStation()
        $importer.thread_desktop=[CostFlow.PublicRootObservation.Native]::ThreadDesktop($tid)
        $row=@{hwnd=$Window.ToInt64();pid=[CostFlow.PublicRootObservation.Native]::ProcessId($Window);
            tid=[CostFlow.PublicRootObservation.Native]::ThreadId($Window);class=[CostFlow.PublicRootObservation.Native]::ClassName($Window)}
        # Fresh controls only. Never pass the retained/mixed historical candidate.
        $fresh=New-PublicRootDialogObservation $Window $row $targetPid $tid $importer.sid $ObserverSid $importer.session $ObserverSession ([string]$control.stage) $Identity ([bool]$control.owned_cleanup)
        $decision=Get-PublicRootConfirmationDecision $fresh $control $importer $ObserverSid $ObserverSession $Identity
        if([IO.File]::ReadAllText($ControlPath) -cne $controlRaw -or $process.HasExited){$decision.allowed=$false;$decision.reasons+='authority_changed_before_send'}
        $record=@{at=[DateTime]::UtcNow.ToString('o');operation=$operation;window=$row;
            importer_started_ticks=$importer.started_ticks;decision=$decision;attempt_reserved=$false;
            message_attempted=$false;message_completed=$false;native_error=$null;native_reason='not_sent'}
        if($State.confirmations.Count -ge 2){throw 'PUBLIC_CONFIRMATION_EVIDENCE_CAP'}
        $State.confirmations+=,$record
        if(-not $decision.allowed){$State.confirmation_blocked=$true;Write-Observation $State;throw 'PUBLIC_CONFIRMATION_BINDING_NOT_PROVED'}
        $Ledger[$operation]=$true;$record.attempt_reserved=$true
        Write-Observation $State # Durable one-operation reservation before input; never retry uncertainty.
        $outcome=[CostFlow.PublicRootConfirmation.Consent]::TryConfirm($Window,$targetPid,$tid,$ObserverSid,$ObserverSession,
            $importer.started_ticks,[string]$control.stage,[bool]$control.owned_cleanup,$PublicDer)
        $record.message_attempted=$outcome.Attempted;$record.message_completed=$outcome.MessageCompleted
        $record.native_error=$outcome.Error;$record.native_reason=$outcome.Reason
        $State.consent_sent=$State.consent_sent -or $outcome.Attempted
        if(-not $outcome.Attempted -or -not $outcome.MessageCompleted){$State.confirmation_blocked=$true}
        Write-Observation $State
        if($State.confirmation_blocked){throw 'PUBLIC_CONFIRMATION_NOT_QUALIFIED'}
    } finally {if($process){$process.Dispose()}}
}
