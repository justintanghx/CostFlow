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
function Get-SourceJson([string]$Suffix) {
    Invoke-RestMethod -Uri ('https://api.github.com/repos/justintanghx/CostFlow/'+$Suffix) -Headers $sourceHeaders -TimeoutSec 30 -MaximumRedirection 0
}
function Get-GitFile([string]$Path,[string]$Commit) {
    if($Commit -cnotmatch '^[0-9a-f]{40}$' -or $Path -cnotmatch '^(\.github/workflows/[A-Za-z0-9_-]+\.ya?ml|\.python-version|costflow/__init__\.py|requirements/cloud-locks\.json|CostFlow\.spec|scripts/cloud_dev\.py)$') {throw 'Fixed Git data path required'}
    $file=Get-SourceJson ('contents/'+$Path+'?ref='+$Commit)
    @{path=$file.path;type=$file.type;encoding=$file.encoding;size=$file.size;sha=$file.sha;content=$file.content}
}
function Get-SourceProof($Request,$Run,$Policy,$Authority) {
    $commit=Get-SourceJson ('git/commits/'+$Request.source_commit)
    $files=@(foreach($path in @('.python-version','costflow/__init__.py','requirements/cloud-locks.json','CostFlow.spec','scripts/cloud_dev.py')) {Get-GitFile $path $Request.source_commit})
    $producer=Get-GitFile $Run.path $Run.head_sha
    $checks=@()
    # The exact legacy tuple is verified again by the pure source contract.
    # It has no historical source CI; only its explicit owner acceptance uses
    # an empty CI proof. All future source requests require actual CI data.
    $legacy=$Authority.execution_scope.mode -ceq 'acceptance-only' -and
        @($Authority.execution_scope.artifacts).Count -eq 1 -and $Authority.execution_scope.artifacts[0] -ceq '11285802911' -and
        $Request.artifact_id -ceq '11285802911' -and $Request.build_run_id -ceq '37156911118' -and
        $Request.artifact_sha256 -ceq '05a78616430b876c7d94528705d18a95a352dce34d5e7d2142845aa9657775d0' -and
        $Request.source_commit -ceq '550d14fbfb4d90867b66c639fff75237c456020d' -and
        $Run.head_sha -ceq '09d0102fc618858f22056721b1a2ae3ac2055b41' -and $Run.path -ceq '.github/workflows/cloud-unsigned-product.yml'
    if(-not $legacy) {
        foreach($rule in $Policy.required_ci) {
            if($rule.workflow_path -cnotmatch '^\.github/workflows/[A-Za-z0-9_-]+\.ya?ml$'){throw 'Fixed CI data path required'}
            $name=$rule.workflow_path.Substring('.github/workflows/'.Length)
            $ci=Get-SourceJson ('actions/workflows/'+$name+'/runs?head_sha='+$Request.source_commit+'&per_page=100&page=1')
            if([int]$ci.total_count -le 0 -or @($ci.workflow_runs).Count -le 0){throw 'Required source CI unavailable'}
            # API ordering is newest first: never substitute an older success
            # for a newer failed, skipped, forked or rerun execution.
            $ciRun=@($ci.workflow_runs)[0]
            if($ciRun.id -isnot [long] -and $ciRun.id -isnot [int]){throw 'Canonical CI run identifier required'}
            $jobs=[Collections.Generic.List[object]]::new();$total=-1
            for($page=1;$page -le 10;$page++) {
                $response=Get-SourceJson ('actions/runs/'+$ciRun.id+'/attempts/1/jobs?per_page=100&page='+$page)
                if($total -eq -1){$total=[int]$response.total_count}
                if($total -le 0 -or $total -gt 1000 -or [int]$response.total_count -ne $total){throw 'Bounded stable CI jobs required'}
                foreach($row in @($response.jobs)){$jobs.Add($row)}
                if($jobs.Count -ge $total){break}
                if(@($response.jobs).Count -ne 100){throw 'Incomplete CI jobs'}
            }
            if($jobs.Count -ne $total){throw 'Incomplete CI jobs'}
            $item=@{run=$ciRun;workflow=(Get-GitFile $rule.workflow_path $ciRun.head_sha);jobs=@{attempt=1;total_count=$total;jobs=@($jobs.ToArray())}}
            if($rule.ContainsKey('source_route')) {
                if($rule.source_route -cne 'main-or-owner-product-pr-v1'){throw 'Fixed CI source route required'}
                $item.pull_request=$null
                if($ciRun.event -ceq 'pull_request') {
                    $summaries=@($ciRun.pull_requests)
                    if($summaries.Count -ne 1 -or -not ($summaries[0].PSObject.Properties.Name -contains 'number' -or ($summaries[0] -is [Collections.IDictionary] -and $summaries[0].Contains('number')))){throw 'Single current source PR required'}
                    $number=$summaries[0].number
                    if(($number -isnot [long] -and $number -isnot [int]) -or $number -le 0 -or [decimal]$number -gt [decimal]9223372036854775807){throw 'Canonical source PR identifier required'}
                    # Only a literal repository endpoint, never the summary URL.
                    $item.pull_request=Get-SourceJson ('pulls/'+$number)
                }
            }
            $checks+=@{workflow_path=$rule.workflow_path;runs=@($item)}
        }
    }
    @{schema='costflow.fixed_source_proof.v1';source_commit=@{sha=$commit.sha;tree=@{sha=$commit.tree.sha}};source_files=$files;producer_workflow=$producer;required_ci=$checks}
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
    } else {
        $request=Get-Content -LiteralPath (Join-Path $api 'request.json') -Raw|ConvertFrom-Json -AsHashtable
        & python scripts/cloud_fixed_signing.py dispatch-plan --request (Join-Path $api 'request.json') --policy scripts/cloud_fixed_signing_policy.json
        if($LASTEXITCODE -ne 0){throw 'Closed request rejected'}
        & python scripts/cloud_fixed_signing_runtime.py authority
        if($LASTEXITCODE -ne 0){throw 'Fixed request authority rejected'}
    }
    if($request.source_commit -cnotmatch '^[0-9a-f]{40}$'){throw 'Canonical source commit required'}
    foreach($name in @('build_run_id','artifact_id')) {
        if($request[$name] -cnotmatch '^[1-9][0-9]{0,18}$' -or [decimal]$request[$name] -gt [decimal]9223372036854775807){throw 'Canonical input identifier required'}
    }
    $sourceHeaders=@{Authorization=('Bearer '+$sourceToken);Accept='application/vnd.github+json';'X-GitHub-Api-Version'='2026-03-10'}
    $run=Invoke-RestMethod -Uri ('https://api.github.com/repos/justintanghx/CostFlow/actions/runs/'+$request.build_run_id) -Headers $sourceHeaders -TimeoutSec 30 -MaximumRedirection 0
    $artifact=Invoke-RestMethod -Uri ('https://api.github.com/repos/justintanghx/CostFlow/actions/artifacts/'+$request.artifact_id) -Headers $sourceHeaders -TimeoutSec 30 -MaximumRedirection 0
    $policy=Get-Content -LiteralPath scripts/cloud_fixed_signing_policy.json -Raw|ConvertFrom-Json -AsHashtable
    $authority=Get-Content -LiteralPath (Join-Path $api 'authority.json') -Raw|ConvertFrom-Json -AsHashtable
    $proof=Get-SourceProof $request $run $policy $authority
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
        Save-FixedJson (Join-Path $api 'source-proof.json') $proof
        Save-FixedJson (Join-Path $nativeApi 'run.json') $run
        Save-FixedJson (Join-Path $nativeApi 'artifact.json') $artifact
        & python scripts/cloud_fixed_signing_runtime.py history --history (Join-Path $api 'history.json')
        if($LASTEXITCODE -ne 0){throw 'Retained history duplicate check rejected'}
    } else {
        Save-FixedJson (Join-Path $api 'publication-run.json') $run
        Save-FixedJson (Join-Path $api 'publication-artifact.json') $artifact
        Save-FixedJson (Join-Path $api 'publication-history.json') $history
        Save-FixedJson (Join-Path $api 'publication-source-proof.json') $proof
    }
    Write-Host 'Fixed public API metadata captured; no signing/release authority inferred'
} catch { Write-Host 'Fixed API readback failed; output blocked'; exit 2 }
finally {$sourceToken=$null;$sourceHeaders=$null;$headers=$null;$historyToken=$null}
