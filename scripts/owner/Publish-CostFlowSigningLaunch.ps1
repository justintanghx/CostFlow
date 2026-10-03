<# Owner-local public metadata only. Default Check performs no network write.
 PublishAndDispatch is used only with the parent's reviewed exact bundle/hash.
 Existing cached owner gh credential; no login, new token, secret/PFX operation,
 source main update, release, retry, or permission change. #>
[CmdletBinding()]
param(
    [ValidateSet('Check','PublishAndDispatch')][string]$Mode = 'Check',
    [Parameter(Mandatory=$true)][string]$Bundle,
    [Parameter(Mandatory=$true)][string]$ApprovedBundleSha256,
    [Parameter(Mandatory=$true)][string]$ApprovedWorkflowSha
)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$destination='justintanghx/CostFlow-Signing'
$locked=$null; $mutationAttempted=$false; $dispatched=$false
function Hash-OwnerBytes([byte[]]$Bytes) {
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($hasher.ComputeHash($Bytes)).Replace('-', '').ToLowerInvariant() }
    finally { $hasher.Dispose() }
}
function Invoke-OwnerGh([string[]]$Arguments, [string]$PublicInput = $null) {
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = $script:ghPath
    $start.UseShellExecute = $false
    $start.EnvironmentVariables['GH_HOST'] = 'github.com'
    $start.RedirectStandardOutput = $true; $start.RedirectStandardError = $true
    $start.RedirectStandardInput = $true
    # All arguments below are fixed names or validated public hexadecimal pins.
    $start.Arguments = $Arguments -join ' '
    $child = New-Object Diagnostics.Process
    $child.StartInfo = $start
    try {
        if (-not $child.Start()) { throw 'GH_START_FAILED' }
        $stdout = $child.StandardOutput.ReadToEndAsync(); $stderr = $child.StandardError.ReadToEndAsync()
        # Exact UTF-8 bytes, no BOM/newline/clipboard/argv value, including on
        # Windows PowerShell 5.1 with a non-UTF-8 console code page.
        $writer = [IO.StreamWriter]::new($child.StandardInput.BaseStream, [Text.UTF8Encoding]::new($false), 4096, $true)
        try { if ($null -ne $PublicInput) { $writer.Write($PublicInput) }; $writer.Flush() }
        finally { $writer.Dispose(); $child.StandardInput.Close() }
        if (-not $child.WaitForExit(45000)) { $child.Kill(); throw 'GH_RESPONSE_UNCERTAIN' }
        $reply = $stdout.GetAwaiter().GetResult(); [void]$stderr.GetAwaiter().GetResult()
        if ($child.ExitCode -ne 0) { throw 'GH_RESPONSE_UNCERTAIN' }
        return $reply
    } finally { $child.Dispose() }
}
function Assert-DisabledOwnerBootstrap {
    # These five public bytes were uploaded by the owner and inspected before
    # custody approval. This is a storage-only boundary, not signing readiness.
    $bootstrap = '6896550fc696b6c18fe79f9dafa8c51c4a973396'
    $pins = @{
        '.gitattributes' = @(177,'e3e1a5b95bb024014f821acb85dcb17e9c56ccd3fa7421ca57c05eb39b4b74a7')
        '.github/workflows/cloud-signing-prepared.yml' = @(1453,'cc18372d4474944fd08500fc245868d5f26ab7679c9d6ff53054f1423b1e9695')
        'README.md' = @(2627,'28d3051142cadc4f12754cac80819016a669b7e9b94eceaa41b85ca419224053')
        'scripts/cloud_signing_approval.json' = @(2539,'d958958e314292cd61551ea38ded3a3a9363268109e32f8dbfabfb006d07fa99')
        'scripts/cloud_signing_policy.json' = @(1792,'99d5cbb9c9dc19cde58fb6f0e9c5d388ddd0560dcd711e8d4eb13f9fe5fe754b')
    }
    $ref = (Invoke-OwnerGh @('api',"repos/$destination/git/ref/heads/main",'--jq','.object.sha')).Trim()
    if ($ref -cne $bootstrap) { throw 'DISABLED_BOOTSTRAP_REF_CHANGED' }
    $branches = @(Invoke-OwnerGh @('api',"repos/$destination/branches?per_page=100") | ConvertFrom-Json)
    if ($branches.Count -ne 1 -or $branches[0].name -cne 'main') { throw 'UNREVIEWED_SIGNING_BRANCH_PRESENT' }
    $tree = Invoke-OwnerGh @('api',"repos/$destination/git/trees/$bootstrap`?recursive=1") | ConvertFrom-Json
    $blobs = @($tree.tree | Where-Object { $_.type -eq 'blob' })
    if ($tree.truncated -ne $false -or $blobs.Count -ne 5 -or
        @($tree.tree | Where-Object { $_.type -notin @('tree','blob') }).Count -ne 0 -or
        @($blobs | Where-Object { $_.mode -cne '100644' -or -not $pins.ContainsKey($_.path) }).Count -ne 0) { throw 'DISABLED_BOOTSTRAP_INVENTORY_CHANGED' }
    foreach ($name in $pins.Keys) {
        $content = (Invoke-OwnerGh @('api',"repos/$destination/contents/$name`?ref=$bootstrap",'--jq','.content')).Trim()
        $publicBytes = [Convert]::FromBase64String($content)
        if ($publicBytes.Length -ne $pins[$name][0] -or (Hash-OwnerBytes $publicBytes) -cne $pins[$name][1]) { throw 'DISABLED_BOOTSTRAP_BYTES_CHANGED' }
    }
    $runs = Invoke-OwnerGh @('api',"repos/$destination/actions/runs?per_page=1") | ConvertFrom-Json
    if ($runs.total_count -ne 0) { throw 'UNEXPECTED_SIGNING_RUN_PRESENT' }
}
function Assert-PublicLaunchBundle([object]$Value) {
    $paths=@('.gitattributes','README.md','.github/workflows/cloud-signing-prepared.yml',
        'scripts/cloud_signing_policy.json','scripts/cloud_signing_approval.json','scripts/public/costflow_ca.cer')
    $fields=@('schema','repository','expected_bootstrap','owner','activation_ref','workflow_path','registration',
        'activation','approval_sha256','policy_sha256','source','implementation','build','private_material_present',
        'release_allowed','production_allowed','requires_owner_cached_cli','requires_exact_parent_review','automatic_retry')
    if (@($Value.PSObject.Properties).Count -ne $fields.Count -or
        @($Value.PSObject.Properties | Where-Object {$_.Name -cnotin $fields}).Count -ne 0 -or
        $Value.schema -cne 'costflow.owner_signer_public_launch.v1' -or $Value.repository -cne $destination -or
        $Value.expected_bootstrap -cne '6896550fc696b6c18fe79f9dafa8c51c4a973396' -or $Value.owner -cne 'justintanghx' -or
        $Value.activation_ref -cne 'refs/heads/cloud/signing-owner-activation' -or
        $Value.workflow_path -cne '.github/workflows/cloud-signing-prepared.yml' -or
        $Value.activation.sha -cne $ApprovedWorkflowSha) { throw 'PUBLIC_LAUNCH_IDENTITY_REJECTED' }
    foreach($name in @('private_material_present','release_allowed','production_allowed','automatic_retry')) {
        if ($Value.$name -isnot [bool] -or $Value.$name) { throw 'PUBLIC_LAUNCH_AUTHORITY_REJECTED' }
    }
    foreach($name in @('requires_owner_cached_cli','requires_exact_parent_review')) {
        if ($Value.$name -isnot [bool] -or -not $Value.$name) { throw 'PUBLIC_LAUNCH_AUTHORITY_REJECTED' }
    }
    if ($Value.registration.parent -cne $Value.expected_bootstrap -or
        $Value.activation.parent -cne $Value.registration.sha) { throw 'PUBLIC_LAUNCH_PARENTS_REJECTED' }
    foreach($stage in @('registration','activation')) {
        $record=$Value.$stage
        if ($record.sha -cnotmatch '^[0-9a-f]{40}$' -or $record.tree -cnotmatch '^[0-9a-f]{40}$' -or
            @($record.files).Count -ne 6 -or @($record.files.path | Select-Object -Unique).Count -ne 6) { throw 'PUBLIC_LAUNCH_INVENTORY_REJECTED' }
        foreach($file in $record.files) {
            if ($file.path -cnotin $paths -or $file.mode -cne '100644' -or $file.type -cne 'blob' -or
                $file.sha -cnotmatch '^[0-9a-f]{40}$' -or $file.sha256 -cnotmatch '^[0-9a-f]{64}$' -or
                $file.bytes -isnot [long] -and $file.bytes -isnot [int] -or $file.bytes -le 0 -or $file.bytes -gt 131072) { throw 'PUBLIC_LAUNCH_BLOB_REJECTED' }
            $raw=[Convert]::FromBase64String($file.content_base64)
            if ($raw.Length -ne $file.bytes -or (Hash-OwnerBytes $raw) -cne $file.sha256) { throw 'PUBLIC_LAUNCH_BYTES_REJECTED' }
            if ($file.path -ceq 'scripts/public/costflow_ca.cer' -and
                $file.sha256 -cne '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9') { throw 'PUBLIC_LAUNCH_CA_REJECTED' }
            if ($file.path -ceq 'scripts/cloud_signing_approval.json') {
                $approved=[Text.Encoding]::UTF8.GetString($raw)|ConvertFrom-Json
                if ($approved.schema -cne 'costflow.prepared_signing_approval.v3' -or
                    $approved.enabled -isnot [bool] -or $approved.enabled -ne ($stage -eq 'activation') -or
                    $approved.repository -cne $destination -or $approved.promotion_allowed -ne $false -or
                    $approved.custody.pfx_sha256 -cne '1aba17552ac6b47c8e141e95ca2f07f2038ef426804b1bd2df70aaa6b0aa9f69' -or
                    $approved.custody.pfx_bytes -ne 4540 -or
                    $approved.signing.trust.mode -cne 'disposable-current-user-root-internal-test-v1' -or
                    $approved.signing.trust.publisher_revocation_qualified -ne $false -or
                    $approved.signing.trust.timestamp_authority_revocation -cne 'online' -or
                    $approved.signing.trust.public_release_allowed -ne $false) { throw 'PUBLIC_LAUNCH_APPROVAL_REJECTED' }
            }
        }
    }
}
function Invoke-PublicApi([string]$Method,[string]$Endpoint,[object]$Body=$null) {
    $args=@('api',"repos/$destination/$Endpoint",'--method',$Method,'-H','X-GitHub-Api-Version:2022-11-28')
    $inputJson=$null
    if ($null -ne $Body) {$args+=@('--input','-');$inputJson=$Body|ConvertTo-Json -Depth 30 -Compress}
    return (Invoke-OwnerGh $args $inputJson)|ConvertFrom-Json
}
function New-PublicCommit([object]$Record) {
    foreach($file in $Record.files) {
        $blob=Invoke-PublicApi 'POST' 'git/blobs' @{content=$file.content_base64;encoding='base64'}
        if ($blob.sha -cne $file.sha) { throw 'PUBLIC_BLOB_READBACK_CHANGED' }
    }
    $rows=@($Record.files|ForEach-Object{@{path=$_.path;mode='100644';type='blob';sha=$_.sha}})
    # No base_tree: exactly six ordinary public files, no inherited extra code.
    $tree=Invoke-PublicApi 'POST' 'git/trees' @{tree=$rows}
    if ($tree.sha -cne $Record.tree) { throw 'PUBLIC_TREE_READBACK_CHANGED' }
    $commit=Invoke-PublicApi 'POST' 'git/commits' @{message=($Record.message+"`n");tree=$Record.tree;
        parents=@($Record.parent);author=$Record.author;committer=$Record.committer}
    if ($commit.sha -cne $Record.sha) { throw 'PUBLIC_COMMIT_READBACK_CHANGED' }
}
function Assert-PublicCommit([object]$Record,[string]$RefEndpoint) {
    $head=Invoke-PublicApi 'GET' $RefEndpoint
    if ($head.object.sha -cne $Record.sha) { throw 'PUBLIC_REF_READBACK_CHANGED' }
    $tree=Invoke-PublicApi 'GET' "git/trees/$($Record.tree)?recursive=1"
    $blobs=@($tree.tree|Where-Object{$_.type -ceq 'blob'})
    if ($tree.truncated -ne $false -or $blobs.Count -ne 6 -or
        @($tree.tree|Where-Object{$_.type -cnotin @('tree','blob')}).Count -ne 0) { throw 'PUBLIC_TREE_INVENTORY_CHANGED' }
    foreach($file in $Record.files) {
        $rows=@($blobs|Where-Object{$_.path -ceq $file.path -and $_.sha -ceq $file.sha -and $_.mode -ceq '100644'})
        if ($rows.Count -ne 1) { throw 'PUBLIC_TREE_BYTES_CHANGED' }
    }
}
function Publish-ReviewedOwnerLaunch([object]$Value) {
    $identity=(Invoke-OwnerGh @('api','user','--jq','.login')).Trim()
    $repo=Invoke-PublicApi 'GET' ''
    if ($identity -cne 'justintanghx' -or $repo.full_name -cne $destination -or
        $repo.private -ne $true -or $repo.default_branch -cne 'main' -or $repo.permissions.admin -ne $true) { throw 'PRIVATE_OWNER_DESTINATION_REQUIRED' }
    Assert-DisabledOwnerBootstrap
    $secrets=@(Invoke-OwnerGh @('secret','list','--repo',$destination,'--app','actions','--json','name')|ConvertFrom-Json|ForEach-Object{$_.name})
    $expected=@('COSTFLOW_BUILD_READ_TOKEN','COSTFLOW_SIGNING_LEAF_PFX_B64','COSTFLOW_SIGNING_LEAF_PFX_PASSWORD')
    if ($secrets.Count -ne 3 -or @($secrets|Where-Object{$_ -cnotin $expected}).Count -ne 0) { throw 'BATCH_SECRET_NAMES_CHANGED' }
    $script:mutationAttempted=$true
    New-PublicCommit $Value.registration
    New-PublicCommit $Value.activation
    # Recheck the untouched bootstrap immediately before the first ref update.
    Assert-DisabledOwnerBootstrap
    $updated=Invoke-PublicApi 'PATCH' 'git/refs/heads/main' @{sha=$Value.registration.sha;force=$false}
    if ($updated.object.sha -cne $Value.registration.sha) { throw 'DISABLED_REGISTRATION_UNCERTAIN' }
    Assert-PublicCommit $Value.registration 'git/ref/heads/main'
    $created=Invoke-PublicApi 'POST' 'git/refs' @{ref=$Value.activation_ref;sha=$Value.activation.sha}
    if ($created.object.sha -cne $Value.activation.sha) { throw 'ACTIVATION_REF_UNCERTAIN' }
    Assert-PublicCommit $Value.activation 'git/ref/heads/cloud/signing-owner-activation'
    $runs=Invoke-PublicApi 'GET' 'actions/runs?per_page=1'
    if ($runs.total_count -ne 0) { throw 'UNEXPECTED_SIGNING_RUN_PRESENT' }
    # Exactly one dispatch call; an uncertain response never authorizes retry.
    [void](Invoke-OwnerGh @('workflow','run','cloud-signing-prepared.yml','--repo',$destination,
        '--ref','cloud/signing-owner-activation','--field',"approved_workflow_sha=$ApprovedWorkflowSha"))
    $script:dispatched=$true
}
try {
    if ($ApprovedBundleSha256 -cnotmatch '^[0-9a-f]{64}$' -or $ApprovedWorkflowSha -cnotmatch '^[0-9a-f]{40}$') { throw 'REVIEWED_PUBLIC_PINS_REQUIRED' }
    $item=Get-Item -LiteralPath $Bundle
    $parent=Get-Item -LiteralPath (Split-Path -Parent ([IO.Path]::GetFullPath($Bundle)))
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Length -le 0 -or $item.Length -gt 1048576) { throw 'PUBLIC_BUNDLE_PATH_REJECTED' }
    $locked=[IO.File]::Open($Bundle,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
    $raw=New-Object byte[] ([int]$locked.Length);$offset=0
    while($offset -lt $raw.Length){$count=$locked.Read($raw,$offset,$raw.Length-$offset);if($count -eq 0){throw 'PUBLIC_BUNDLE_TRUNCATED'};$offset+=$count}
    if ((Hash-OwnerBytes $raw) -cne $ApprovedBundleSha256) { throw 'PUBLIC_BUNDLE_HASH_CHANGED' }
    $value=[Text.Encoding]::UTF8.GetString($raw)|ConvertFrom-Json
    Assert-PublicLaunchBundle $value
    if ($Mode -eq 'PublishAndDispatch') {
        $remote=Get-Variable -Name PSSenderInfo -ErrorAction SilentlyContinue
        if ($env:OS -cne 'Windows_NT' -or $Host.Name -cne 'ConsoleHost' -or
            ($null -ne $remote -and $null -ne $remote.Value)) { throw 'OWNER_LOCAL_WINDOWS_CONSOLE_REQUIRED' }
        foreach($name in @('GH_TOKEN','GITHUB_TOKEN','GH_DEBUG','COSTFLOW_SIGNING_LEAF_PFX_B64','COSTFLOW_SIGNING_LEAF_PFX_PASSWORD')) {
            if (Test-Path "env:$name") { throw 'CACHED_OWNER_CLI_ONLY' }
        }
        if ($env:GH_HOST -and $env:GH_HOST -cne 'github.com') { throw 'EXACT_GITHUB_HOST_REQUIRED' }
        $command=Get-Command gh.exe -CommandType Application -ErrorAction Stop
        $script:ghPath=$command.Source
        Publish-ReviewedOwnerLaunch $value
    }
    @{schema='costflow.owner_signer_launch_result.v1';passed=$true;public_bundle_validated=$true;
        bundle_sha256=$ApprovedBundleSha256;activation_sha=$ApprovedWorkflowSha;dispatch_requested=$dispatched;
        dispatch_completed=$false;private_values_read=$false;release_qualified=$false;promotion_allowed=$false;
        automatic_retry=$false}|ConvertTo-Json -Compress
} catch {
    @{schema='costflow.owner_signer_launch_result.v1';passed=$false;dispatch_requested=$dispatched;
        external_state_requires_readback=$mutationAttempted;private_values_read=$false;
        release_qualified=$false;promotion_allowed=$false;automatic_retry=$false}|ConvertTo-Json -Compress
    exit 2
} finally {if($null -ne $locked){$locked.Dispose()}}
