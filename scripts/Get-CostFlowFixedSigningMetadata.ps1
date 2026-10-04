<# Fixed read-only API paths. No redirect credential forwarding, repository writes,
   source checkout/entry selection from inputs, dispatch, cancellation or deletion. #>
[CmdletBinding()]
param([ValidateSet('Intake','Publication')][string]$Phase='Intake')
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$sourceToken=$env:COSTFLOW_FIXED_SOURCE_READ_TOKEN; $historyToken=$env:GITHUB_TOKEN
$env:COSTFLOW_FIXED_SOURCE_READ_TOKEN=$null; $env:GITHUB_TOKEN=$null
function Save-FixedJson([string]$Path,$Value) {
    $stream=[IO.File]::Open($Path,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try { $raw=[Text.Encoding]::UTF8.GetBytes(($Value|ConvertTo-Json -Depth 30 -Compress)); $stream.Write($raw) }
    finally {$stream.Dispose()}
}
try {
    if($env:GITHUB_ACTIONS -cne 'true' -or $env:GITHUB_REPOSITORY -cne 'justintanghx/CostFlow-Signing' -or
        $env:GITHUB_EVENT_NAME -cne 'workflow_dispatch' -or $env:GITHUB_ACTOR -cne 'justintanghx' -or
        $env:GITHUB_TRIGGERING_ACTOR -cne 'justintanghx' -or $env:GITHUB_RUN_ATTEMPT -cne '1' -or
        $env:GITHUB_JOB -cne 'sign' -or $env:GITHUB_REF -cne 'refs/tags/costflow-signing-fixed-v1' -or
        $env:GITHUB_WORKFLOW_SHA -cnotmatch '^[0-9a-f]{40}$' -or
        $env:GITHUB_WORKFLOW_SHA -cne $env:APPROVED_WORKFLOW_SHA -or -not $sourceToken -or -not $historyToken) {
        throw 'Fixed owner dispatch authority unavailable'
    }
    $api=Join-Path $env:RUNNER_TEMP 'costflow-fixed-api'
    $nativeApi=Join-Path $env:RUNNER_TEMP 'costflow-signing-api'
    if($Phase -ceq 'Intake') {
        if((Test-Path -LiteralPath $api) -or (Test-Path -LiteralPath $nativeApi)){throw 'Fresh metadata directories required'}
        [void][IO.Directory]::CreateDirectory($api); [void][IO.Directory]::CreateDirectory($nativeApi)
        $request=@{build_run_id=$env:BUILD_RUN_ID;artifact_id=$env:ARTIFACT_ID;source_commit=$env:SOURCE_COMMIT;
            artifact_sha256=$env:ARTIFACT_SHA256;manifest_sha256=$env:MANIFEST_SHA256;inventory_sha256=$env:INVENTORY_SHA256}
        Save-FixedJson (Join-Path $api 'request.json') $request
        # Public standing approval lives outside the code commit it pins: this
        # avoids a self-referential Git hash. Owner-controlled variables are not
        # dispatch inputs; the adapter rechecks the separately pinned SHA.
        if($env:FIXED_AUTHORITY_JSON.Length -le 0 -or $env:FIXED_AUTHORITY_JSON.Length -gt 8192 -or
            $env:APPROVED_FIXED_AUTHORITY_SHA256 -cnotmatch '^[0-9a-f]{64}$'){throw 'Standing approval unavailable'}
        $authorityPath=Join-Path $api 'authority.json'
        $authorityStream=[IO.File]::Open($authorityPath,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
        try {$authorityBytes=[Text.Encoding]::UTF8.GetBytes($env:FIXED_AUTHORITY_JSON);$authorityStream.Write($authorityBytes)}
        finally {$authorityStream.Dispose()}
        if((Get-FileHash -LiteralPath $authorityPath -Algorithm SHA256).Hash.ToLowerInvariant() -cne $env:APPROVED_FIXED_AUTHORITY_SHA256){throw 'Standing approval hash differs'}
        # This child has no PAT or PFX. Validate every input before URL assembly.
        & python scripts/cloud_fixed_signing.py dispatch-plan --request (Join-Path $api 'request.json') --policy scripts/cloud_fixed_signing_policy.json
        if($LASTEXITCODE -ne 0){throw 'Closed request rejected'}
        & python scripts/cloud_fixed_signing_runtime.py authority
        if($LASTEXITCODE -ne 0){throw 'Fixed request authority rejected'}
    } else { $request=Get-Content -LiteralPath (Join-Path $api 'request.json') -Raw|ConvertFrom-Json -AsHashtable }
    foreach($name in @('build_run_id','artifact_id')) {
        if($request[$name] -cnotmatch '^[1-9][0-9]{0,18}$' -or [decimal]$request[$name] -gt [decimal]9223372036854775807){throw 'Canonical input identifier required'}
    }
    $sourceHeaders=@{Authorization=('Bearer '+$sourceToken);Accept='application/vnd.github+json';'X-GitHub-Api-Version'='2026-03-10'}
    $run=Invoke-RestMethod -Uri ('https://api.github.com/repos/justintanghx/CostFlow/actions/runs/'+$request.build_run_id) -Headers $sourceHeaders -TimeoutSec 30 -MaximumRedirection 0
    $artifact=Invoke-RestMethod -Uri ('https://api.github.com/repos/justintanghx/CostFlow/actions/artifacts/'+$request.artifact_id) -Headers $sourceHeaders -TimeoutSec 30 -MaximumRedirection 0
    $sourceHeaders=$null; $sourceToken=$null
    $headers=@{Authorization=('Bearer '+$historyToken);Accept='application/vnd.github+json';'X-GitHub-Api-Version'='2026-03-10'}
    $rows=[Collections.Generic.List[object]]::new(); $total=-1
    for($page=1;$page -le 10;$page++) {
        $response=Invoke-RestMethod -Uri "https://api.github.com/repos/justintanghx/CostFlow-Signing/actions/workflows/cloud-signing-fixed.yml/runs?per_page=100&page=$page" -Headers $headers -TimeoutSec 30 -MaximumRedirection 0
        if($total -eq -1){$total=[int]$response.total_count}
        if($total -le 0 -or $total -gt 1000 -or [int]$response.total_count -ne $total){throw 'Bounded stable retained history required'}
        foreach($row in @($response.workflow_runs)){$rows.Add($row)}
        if($rows.Count -ge $total){break}
        if(@($response.workflow_runs).Count -ne 100){throw 'Incomplete retained history'}
    }
    $history=@{pages_complete=($rows.Count -eq $total);total_count=$total;workflow_runs=@($rows.ToArray())}
    if($Phase -ceq 'Intake') {
        Save-FixedJson (Join-Path $api 'run.json') $run
        Save-FixedJson (Join-Path $api 'artifact.json') $artifact
        Save-FixedJson (Join-Path $api 'history.json') $history
        Save-FixedJson (Join-Path $nativeApi 'run.json') $run
        Save-FixedJson (Join-Path $nativeApi 'artifact.json') $artifact
        & python scripts/cloud_fixed_signing_runtime.py history --history (Join-Path $api 'history.json')
        if($LASTEXITCODE -ne 0){throw 'Retained history duplicate check rejected'}
    } else {
        Save-FixedJson (Join-Path $api 'publication-run.json') $run
        Save-FixedJson (Join-Path $api 'publication-artifact.json') $artifact
        Save-FixedJson (Join-Path $api 'publication-history.json') $history
    }
    Write-Host 'Fixed public API metadata captured; no signing/release authority inferred'
} catch { Write-Host 'Fixed API readback failed; output blocked'; exit 2 }
finally {$sourceToken=$null;$sourceHeaders=$null;$headers=$null;$historyToken=$null}
