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
$locked=$null; $mutationAttempted=$false; $dispatched=$false; $completed=$false; $readback=$null; $summaryBytes=$null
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
    $internal=$Value.schema -ceq 'costflow.owner_internal_signer_public_launch.v1'
    $expectedRef=$(if($internal){'refs/heads/cloud/signing-owner-internal-v5'}else{'refs/heads/cloud/signing-owner-activation'})
    $expectedSchema=$(if($internal){'costflow.owner_internal_signer_public_launch.v1'}else{'costflow.owner_signer_public_launch.v1'})
    $paths=@('.gitattributes','README.md','.github/workflows/cloud-signing-prepared.yml',
        'scripts/cloud_signing_policy.json','scripts/cloud_signing_approval.json','scripts/public/costflow_ca.cer')
    $fields=@('schema','repository','expected_bootstrap','owner','activation_ref','workflow_path','registration',
        'activation','approval_sha256','policy_sha256','source','implementation','build','private_material_present',
        'release_allowed','production_allowed','requires_owner_cached_cli','requires_exact_parent_review','automatic_retry')
    if($internal){$fields+=@('execution_ready');if($Value.execution_ready -isnot [bool]){throw 'PUBLIC_LAUNCH_AUTHORITY_REJECTED'}}
    if (@($Value.PSObject.Properties).Count -ne $fields.Count -or
        @($Value.PSObject.Properties | Where-Object {$_.Name -cnotin $fields}).Count -ne 0 -or
        $Value.schema -cne $expectedSchema -or $Value.repository -cne $destination -or
        $Value.expected_bootstrap -cne '6896550fc696b6c18fe79f9dafa8c51c4a973396' -or $Value.owner -cne 'justintanghx' -or
        $Value.activation_ref -cne $expectedRef -or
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
                ($file.bytes -isnot [long] -and $file.bytes -isnot [int]) -or $file.bytes -le 0 -or $file.bytes -gt 131072) { throw 'PUBLIC_LAUNCH_BLOB_REJECTED' }
            $raw=[Convert]::FromBase64String($file.content_base64)
            if ($raw.Length -ne $file.bytes -or (Hash-OwnerBytes $raw) -cne $file.sha256) { throw 'PUBLIC_LAUNCH_BYTES_REJECTED' }
            if ($file.path -ceq 'scripts/public/costflow_ca.cer' -and
                $file.sha256 -cne '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9') { throw 'PUBLIC_LAUNCH_CA_REJECTED' }
            if ($file.path -ceq 'scripts/cloud_signing_approval.json') {
                $approved=[Text.Encoding]::UTF8.GetString($raw)|ConvertFrom-Json
                $approvalSchema=$(if($internal){'costflow.internal_test_signing_approval.v1'}else{'costflow.prepared_signing_approval.v3'})
                $enabled=$stage -eq 'activation' -and (-not $internal -or $Value.execution_ready)
                if ($approved.schema -cne $approvalSchema -or
                    $approved.enabled -isnot [bool] -or $approved.enabled -ne $enabled -or
                    $approved.repository -cne $destination -or $approved.promotion_allowed -ne $false -or
                    $approved.custody.pfx_sha256 -cne '1aba17552ac6b47c8e141e95ca2f07f2038ef426804b1bd2df70aaa6b0aa9f69' -or
                    $approved.custody.pfx_bytes -ne 4540 -or
                    $approved.signing.trust.mode -cne 'disposable-current-user-root-internal-test-v1' -or
                    $approved.signing.trust.publisher_revocation_qualified -ne $false -or
                    $approved.signing.trust.timestamp_authority_revocation -cne 'online' -or
                    $approved.signing.trust.public_release_allowed -ne $false) { throw 'PUBLIC_LAUNCH_APPROVAL_REJECTED' }
                if($internal) {
                    if($approved.inspection_receipt_sha256 -cne '6852f940d5952db6be27a4a3dd1427725f6fc07493e429fcb1384c8d96011985' -or
                        $approved.internal_manifest_sha256 -cne '4c562993496059716cda6509005f8564efab500f110c77335b3d4b664a606fd6' -or
                        $approved.payload_inventory_sha256 -cne 'c8263059026a048f91061c5cfd647668f84860023ab0b4d28036a350243739f7' -or
                        $approved.signing.signtool_sha256 -cne 'e7b517a6a2828af2d1fba3da60ae1e322a95141bfae192622725329630caa2b3' -or
                        $approved.limits.job_minutes -ne 30 -or $approved.limits.max_weighted_minutes -ne 60 -or
                        $approved.limits.max_jobs -ne 1 -or $approved.limits.max_attempts -ne 1 -or
                        $approved.limits.max_incremental_usd -ne 0 -or $approved.limits.machine_trust_allowed -ne $false -or
                        $approved.qualification.product_acceptance_qualified -ne $false -or
                        $approved.qualification.release_qualified -ne $false){throw 'PUBLIC_INTERNAL_IDENTITY_REJECTED'}
                    if($Value.execution_ready -and ($approved.custody.approved -ne $true -or $approved.signing.approved -ne $true -or
                        $approved.confirmation.approved -ne $true -or $approved.signing.zero_spend_sha256 -cnotmatch '^[0-9a-f]{64}$')){throw 'PUBLIC_INTERNAL_AUTHORITY_REQUIRED'}
                }
            }
        }
    }
}
function Invoke-PublicApi([string]$Method,[string]$Endpoint,[object]$Body=$null) {
    $endpointPath="repos/$destination"
    if ($Endpoint) {$endpointPath+="/$Endpoint"}
    $args=@('api',$endpointPath,'--method',$Method,'-H','X-GitHub-Api-Version:2022-11-28')
    $inputJson=$null
    if ($null -ne $Body) {$args+=@('--input','-');$inputJson=$Body|ConvertTo-Json -Depth 30 -Compress}
    return (Invoke-OwnerGh $args $inputJson)|ConvertFrom-Json
}
function Read-BoundedPublicSummary([object]$Artifact) {
    if($Artifact.id -notmatch '^[1-9][0-9]{0,19}$' -or $Artifact.expired -isnot [bool] -or $Artifact.expired -or
        ($Artifact.size_in_bytes -isnot [int] -and $Artifact.size_in_bytes -isnot [long]) -or
        $Artifact.size_in_bytes -le 0 -or $Artifact.size_in_bytes -gt 131072 -or
        $Artifact.digest -cnotmatch '^sha256:[0-9a-f]{64}$'){throw 'PUBLIC_SUMMARY_ARTIFACT_REJECTED'}
    $start=[Diagnostics.ProcessStartInfo]::new();$start.FileName=$script:ghPath;$start.UseShellExecute=$false
    $start.EnvironmentVariables['GH_HOST']='github.com'
    $start.Arguments="api repos/$destination/actions/artifacts/$($Artifact.id)/zip"
    $start.RedirectStandardOutput=$true;$start.RedirectStandardError=$true
    $child=[Diagnostics.Process]::new();$child.StartInfo=$start;$memory=[IO.MemoryStream]::new()
    $started=$false
    try {
        if(-not $child.Start()){throw 'PUBLIC_SUMMARY_DOWNLOAD_UNCERTAIN'}
        $started=$true
        $errors=$child.StandardError.ReadToEndAsync();$buffer=New-Object byte[] 16384
        while($true){
            $pending=$child.StandardOutput.BaseStream.ReadAsync($buffer,0,$buffer.Length)
            if(-not $pending.Wait(45000)){throw 'PUBLIC_SUMMARY_DOWNLOAD_UNCERTAIN'}
            $count=$pending.Result;if($count -eq 0){break}
            if($memory.Length+$count -gt 131072){throw 'PUBLIC_SUMMARY_DOWNLOAD_CAP'}
            $memory.Write($buffer,0,$count)
        }
        if(-not $child.WaitForExit(45000) -or $child.ExitCode -ne 0){throw 'PUBLIC_SUMMARY_DOWNLOAD_UNCERTAIN'}
        [void]$errors.GetAwaiter().GetResult();$raw=$memory.ToArray()
        if($raw.Length -ne $Artifact.size_in_bytes -or (Hash-OwnerBytes $raw) -cne $Artifact.digest.Substring(7)){throw 'PUBLIC_SUMMARY_DOWNLOAD_CHANGED'}
        $memory.Position=0
        Add-Type -AssemblyName System.IO.Compression
        # One regular unencrypted member; central CRC is checked against the
        # actual bounded bytes, in addition to the authenticated whole-ZIP hash.
        $end=$raw.Length-22
        if($end -lt 0 -or [BitConverter]::ToUInt32($raw,$end) -ne 0x06054b50 -or
            [BitConverter]::ToUInt16($raw,$end+4) -ne 0 -or [BitConverter]::ToUInt16($raw,$end+6) -ne 0 -or
            [BitConverter]::ToUInt16($raw,$end+8) -ne 1 -or [BitConverter]::ToUInt16($raw,$end+10) -ne 1 -or
            [BitConverter]::ToUInt16($raw,$end+20) -ne 0){throw 'PUBLIC_SUMMARY_ZIP_STRUCTURE'}
        $central=[int][BitConverter]::ToUInt32($raw,$end+16)
        if($central -lt 30 -or $central+46 -gt $end -or [BitConverter]::ToUInt32($raw,$central) -ne 0x02014b50 -or
            $central+[BitConverter]::ToUInt32($raw,$end+12) -ne $end -or
            $central+46+[BitConverter]::ToUInt16($raw,$central+28)+[BitConverter]::ToUInt16($raw,$central+30)+[BitConverter]::ToUInt16($raw,$central+32) -ne $end -or
            ([BitConverter]::ToUInt16($raw,$central+8) -band (-bnot 0x808)) -ne 0 -or
            [BitConverter]::ToUInt16($raw,$central+10) -notin @(0,8) -or
            [BitConverter]::ToUInt16($raw,$central+34) -ne 0 -or
            ([BitConverter]::ToUInt32($raw,$central+38) -band 0x10) -ne 0 -or
            (([BitConverter]::ToUInt32($raw,$central+38) -shr 16) -band 0xf000) -notin @(0,0x8000)){throw 'PUBLIC_SUMMARY_ZIP_TYPE'}
        $zip=[IO.Compression.ZipArchive]::new($memory,[IO.Compression.ZipArchiveMode]::Read,$true)
        try {
            if($zip.Entries.Count -ne 1 -or $zip.Entries[0].FullName -cne 'internal-signing-summary.json' -or
                $zip.Entries[0].Length -le 0 -or $zip.Entries[0].Length -gt 65536){throw 'PUBLIC_SUMMARY_MEMBER_REJECTED'}
            $source=$zip.Entries[0].Open();$plain=[IO.MemoryStream]::new()
            try {
                while(($count=$source.Read($buffer,0,$buffer.Length)) -gt 0){
                    if($plain.Length+$count -gt 65536){throw 'PUBLIC_SUMMARY_MEMBER_CAP'}
                    $plain.Write($buffer,0,$count)
                }
                if($plain.Length -ne $zip.Entries[0].Length){throw 'PUBLIC_SUMMARY_MEMBER_LENGTH'}
                if(-not ('CostFlowOwnerPublicCrc' -as [type])){Add-Type -TypeDefinition @'
public static class CostFlowOwnerPublicCrc {
 public static uint Compute(byte[] bytes) {
  uint crc=0xffffffff; foreach(byte b in bytes) {
   crc^=b; for(int n=0;n<8;n++) crc=(crc&1)!=0 ? (crc>>1)^0xedb88320 : crc>>1;
  } return crc^0xffffffff;
 }
}
'@}
                $bytes=$plain.ToArray()
                if([CostFlowOwnerPublicCrc]::Compute($bytes) -ne [BitConverter]::ToUInt32($raw,$central+16)){throw 'PUBLIC_SUMMARY_MEMBER_CRC'}
                $script:summaryBytes=$bytes
                return [Text.UTF8Encoding]::new($false,$true).GetString($bytes)|ConvertFrom-Json
            }finally{$source.Dispose();$plain.Dispose()}
        }finally{$zip.Dispose()}
    }finally{if($started -and -not $child.HasExited){$child.Kill()};$child.Dispose();$memory.Dispose()}
}
function Assert-OwnerPublicFields([object]$Object,[string[]]$Fields) {
    if(@($Object.PSObject.Properties).Count -ne $Fields.Count -or
        @($Object.PSObject.Properties|Where-Object{$_.Name -cnotin $Fields}).Count -ne 0){throw 'PUBLIC_SUMMARY_FIELDS_REJECTED'}
}
function Assert-InternalBatchSummary([object]$Summary,[object]$Value,[object]$Run) {
    Assert-OwnerPublicFields $Summary @('schema','passed','repository','run_id','attempt','workflow_sha','implementation','approval_sha256','source',
        'inspection_receipt_sha256','internal_manifest_sha256','payload_inventory_sha256','sdk_sha256','signed_payload_files',
        'native_result','root_cleanup','signatures','handoff','prior_inspection_qualification','key_operations_performed',
        'trust_store_changed','machine_trust_allowed','application_executed','installer_executed')
    Assert-OwnerPublicFields $Summary.implementation @('commit','tree')
    foreach($name in @('run_id','attempt','signed_payload_files')){
        if($Summary.$name -isnot [int] -and $Summary.$name -isnot [long]){throw 'PUBLIC_SUMMARY_INTEGER_REQUIRED'}
    }
    if($Summary.schema -cne 'costflow.internal_test_signing_summary.v1' -or $Summary.passed -isnot [bool] -or -not $Summary.passed -or
        $Summary.repository -cne $destination -or $Summary.run_id -ne $Run.id -or $Summary.attempt -ne 1 -or
        $Summary.workflow_sha -cne $Value.activation.sha -or $Summary.approval_sha256 -cne $Value.approval_sha256 -or
        $Summary.implementation.commit -cne $Value.implementation.commit -or $Summary.implementation.tree -cne $Value.implementation.tree -or
        $Summary.source.commit -cne $Value.source.commit -or $Summary.source.tree -cne $Value.source.tree -or
        $Summary.inspection_receipt_sha256 -cne '6852f940d5952db6be27a4a3dd1427725f6fc07493e429fcb1384c8d96011985' -or
        $Summary.internal_manifest_sha256 -cne '4c562993496059716cda6509005f8564efab500f110c77335b3d4b664a606fd6' -or
        $Summary.payload_inventory_sha256 -cne 'c8263059026a048f91061c5cfd647668f84860023ab0b4d28036a350243739f7' -or
        $Summary.sdk_sha256 -cne 'e7b517a6a2828af2d1fba3da60ae1e322a95141bfae192622725329630caa2b3' -or
        $Summary.signed_payload_files -ne 3106){throw 'PUBLIC_SUMMARY_IDENTITY_REJECTED'}
    foreach($name in @('machine_trust_allowed','application_executed','installer_executed')){
        if($Summary.$name -isnot [bool] -or $Summary.$name){throw 'PUBLIC_SUMMARY_SCOPE_REJECTED'}
    }
    $qualifications=@('product_acceptance_qualified','release_qualified','promotion_allowed','key_operations_performed',
        'trust_store_changed','signing_qualified','timestamp_qualified','cleanup_qualified','input_application_executed')
    if(@($Summary.prior_inspection_qualification.PSObject.Properties).Count -ne 9 -or
        @($Summary.prior_inspection_qualification.PSObject.Properties|Where-Object{$_.Name -cnotin $qualifications -or $_.Value -isnot [bool] -or $_.Value}).Count -ne 0){throw 'PUBLIC_SUMMARY_QUALIFICATION_REJECTED'}
    $native=$Summary.native_result;$root=$Summary.root_cleanup
    Assert-OwnerPublicFields $native @('schema','stage','succeeded','source','approval_sha256','unsigned_manifest_sha256','readback_sha256',
        'attempts','cleanup','native_codes','release_qualified','promotion_allowed')
    Assert-OwnerPublicFields $root @('schema','passed','approval_sha256','root_sha256','scope','mode','preexisting','created','mutation_known',
        'introduced_absent','baseline_preserved','store_closed','cleanup_confirmed','native_codes','core_exit_code','abrupt_termination_proved',
        'release_qualified','promotion_allowed')
    foreach($source in @($Summary.source,$native.source,$Summary.handoff.source)){
        Assert-OwnerPublicFields $source @('commit','tree','release_version','python','lock_manifest_sha256')
        foreach($name in @('commit','tree','release_version','python','lock_manifest_sha256')){
            if($source.$name -isnot [string] -or $source.$name -cne $Value.source.$name){throw 'PUBLIC_SUMMARY_SOURCE_REJECTED'}
        }
    }
    if($native.schema -cne 'costflow.internal_test_signing_result.v1' -or $native.succeeded -ne $true -or
        $native.approval_sha256 -cne $Value.approval_sha256 -or $native.unsigned_manifest_sha256 -cne $Summary.internal_manifest_sha256 -or
        $root.passed -isnot [bool] -or -not $root.passed -or $root.mode -cne 'Sign' -or $root.scope -cne 'CurrentUser/Root' -or
        $root.approval_sha256 -cne $Value.approval_sha256 -or $root.root_sha256 -cne '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9') {throw 'PUBLIC_SUMMARY_NATIVE_REJECTED'}
    foreach($name in @('certificate_absent','key_container_absent','mutation_outcome_known','key_creation_confirmed','certificate_creation_confirmed',
        'ownership_identity_verified','key_handle_delete_succeeded','certificate_context_delete_succeeded','provider_release_succeeded','key_finalized','buffer_clear_attempted','secret_references_released')){
        if($native.cleanup.$name -isnot [bool] -or -not $native.cleanup.$name){throw 'PUBLIC_SUMMARY_KEY_CLEANUP_REJECTED'}
    }
    foreach($name in @('mutation_known','introduced_absent','baseline_preserved','store_closed','cleanup_confirmed')){
        if($root.$name -isnot [bool] -or -not $root.$name){throw 'PUBLIC_SUMMARY_ROOT_CLEANUP_REJECTED'}
    }
    foreach($pair in @(@($native,'release_qualified'),@($native,'promotion_allowed'),@($native.cleanup,'script_private_blob_file_created'),
        @($native.cleanup,'abrupt_termination_proved'),@($root,'abrupt_termination_proved'),@($root,'release_qualified'),@($root,'promotion_allowed'))){
        if($pair[0].($pair[1]) -isnot [bool] -or $pair[0].($pair[1])){throw 'PUBLIC_SUMMARY_NATIVE_FALSE_SCOPE'}
    }
    $codes=$native.native_codes
    Assert-OwnerPublicFields $native.cleanup @('certificate_absent','key_container_absent','mutation_outcome_known','key_creation_confirmed',
        'certificate_creation_confirmed','ownership_identity_verified','key_handle_delete_succeeded','certificate_context_delete_succeeded',
        'provider_release_succeeded','key_finalized','script_private_blob_file_created','buffer_clear_attempted','secret_references_released','abrupt_termination_proved')
    Assert-OwnerPublicFields $codes @('ProviderOpen','Create','NativeCreate','LoadPrivateBlob','ExportPolicy','Finalize','KeyDelete','KeyFree',
        'ProviderFree','CertificateAdd','CertificateAddError','CertificateDelete','CertificateDeleteError','ExceptionOperations')
    Assert-OwnerPublicFields $root.native_codes @('add','add_error','delete','delete_error')
    foreach($name in @('ProviderOpen','Create','NativeCreate','LoadPrivateBlob','ExportPolicy','Finalize','KeyDelete','ProviderFree','CertificateAddError','CertificateDeleteError')){
        if($codes.$name -cne '0x00000000'){throw 'PUBLIC_SUMMARY_NATIVE_CODE'}
    }
    if(@($native.cleanup.PSObject.Properties).Count -ne 14 -or @($codes.PSObject.Properties).Count -ne 14 -or
        $null -ne $codes.KeyFree -or $codes.CertificateAdd -isnot [bool] -or -not $codes.CertificateAdd -or
        $codes.CertificateDelete -isnot [bool] -or -not $codes.CertificateDelete -or $codes.ExceptionOperations -isnot [array] -or @($codes.ExceptionOperations).Count -ne 0 -or
        $native.stage -cne 'complete' -or $native.succeeded -isnot [bool] -or -not $native.succeeded -or
        $native.source.commit -cne $Value.source.commit -or $native.source.tree -cne $Value.source.tree -or
        $root.schema -cne 'costflow.current_user_root_result.v1' -or ($root.core_exit_code -isnot [long] -and $root.core_exit_code -isnot [int]) -or
        $root.core_exit_code -ne 0 -or $root.preexisting -isnot [bool] -or $root.created -isnot [bool] -or
        $root.preexisting -eq $root.created -or @($root.native_codes.PSObject.Properties).Count -ne 4){throw 'PUBLIC_SUMMARY_NATIVE_CONTRACT'}
    if($root.preexisting){
        if($null -ne $root.native_codes.add -or $null -ne $root.native_codes.add_error -or
            $root.native_codes.delete -isnot [bool] -or $root.native_codes.delete -or $null -ne $root.native_codes.delete_error){throw 'PUBLIC_SUMMARY_ROOT_OWNERSHIP'}
    }elseif($root.native_codes.add -isnot [bool] -or -not $root.native_codes.add -or $root.native_codes.delete -isnot [bool] -or
        -not $root.native_codes.delete -or ($root.native_codes.add_error -isnot [int] -and $root.native_codes.add_error -isnot [long]) -or
        ($root.native_codes.delete_error -isnot [int] -and $root.native_codes.delete_error -isnot [long]) -or
        $root.native_codes.add_error -ne 0 -or $root.native_codes.delete_error -ne 0){throw 'PUBLIC_SUMMARY_ROOT_OWNERSHIP'}
    if($native.attempts -isnot [array] -or $Summary.signatures -isnot [array]){throw 'PUBLIC_SUMMARY_ARRAY_REQUIRED'}
    $attempts=@($native.attempts);$servers=@('http://timestamp.digicert.com','http://timestamp.sectigo.com','http://time.certum.pl')
    if($attempts.Count -lt 1 -or $attempts.Count -gt 3){throw 'PUBLIC_SUMMARY_TIMESTAMP_ATTEMPTS'}
    for($index=0;$index -lt $attempts.Count;$index++){
        $attempt=$attempts[$index]
        if(@($attempt.PSObject.Properties).Count -ne 3 -or $attempt.path -cne 'CostFlow.exe' -or $attempt.endpoint -cne $servers[$index] -or
            ($attempt.exit_code -isnot [long] -and $attempt.exit_code -isnot [int]) -or $attempt.exit_code -lt 0 -or
            ($index -eq $attempts.Count-1 -and $attempt.exit_code -ne 0) -or
            ($index -lt $attempts.Count-1 -and $attempt.exit_code -eq 0)){throw 'PUBLIC_SUMMARY_TIMESTAMP_ATTEMPTS'}
    }
    if($Summary.handoff.schema -cne 'costflow.internal_test_signed_transport.v1' -or
        $Summary.handoff.transport.all_members_reopened -ne $true -or $Summary.handoff.transport.bytes -gt 249561088 -or
        $Summary.handoff.transport.sha256 -cnotmatch '^[0-9a-f]{64}$' -or @($Summary.signatures).Count -ne 1 -or
        $Summary.signatures[0].path -cne 'CostFlow.exe' -or $Summary.signatures[0].authenticode -cne 'Valid' -or
        $Summary.signatures[0].signer.thumbprint -cne '91BBE2E6D18AB05DBF80BC02DDE18C358D58E896' -or
        $Summary.signatures[0].internal_verification.timestamp_authority_revocation_qualified -ne $true -or
        $Summary.signatures[0].internal_verification.public_smartscreen_reputation_qualified -ne $false){throw 'PUBLIC_SUMMARY_SIGNED_READBACK_REJECTED'}
    $signature=$Summary.signatures[0];$verification=$signature.internal_verification;$stamp=$signature.timestamp;$handoff=$Summary.handoff
    Assert-OwnerPublicFields $signature @('path','sha256','signer','code_signing_eku','authenticode','native_trust','signtool_exit_code','timestamp','internal_verification')
    Assert-OwnerPublicFields $signature.signer @('subject','issuer','thumbprint','certificate_sha256','root_sha256')
    Assert-OwnerPublicFields $stamp @('protocol','digest','verified','authority_certificate_sha256','utc')
    Assert-OwnerPublicFields $handoff @('schema','transport','approval_sha256','source','readback_sha256','trust_sha256','release_qualified','promotion_allowed','installer_executed')
    Assert-OwnerPublicFields $handoff.transport @('bytes','sha256','files','all_members_reopened')
    Assert-OwnerPublicFields $verification @('mode','publisher_revocation','publisher_revocation_qualified','timestamp_authority_revocation',
        'public_release_allowed','system_revocation_settings_changed','publisher_chain_valid','leaf_identity_valid','code_signing_eku_valid',
        'certificate_constraints_valid','current_validity_valid','cms_signature_valid','pe_content_digest_valid','authenticode','signtool_exit_code',
        'rfc3161_sha256_imprint_valid','timestamp_signature_valid','timestamp_eku_valid','timestamp_chain_valid','timestamp_time_binding_valid',
        'timestamp_authority_revocation_qualified','public_smartscreen_reputation_qualified')
    if(($signature.signtool_exit_code -isnot [int] -and $signature.signtool_exit_code -isnot [long]) -or
        ($verification.signtool_exit_code -isnot [int] -and $verification.signtool_exit_code -isnot [long]) -or
        ($handoff.transport.bytes -isnot [int] -and $handoff.transport.bytes -isnot [long]) -or
        ($handoff.transport.files -isnot [int] -and $handoff.transport.files -isnot [long])){throw 'PUBLIC_SUMMARY_SIGNATURE_INTEGER_REQUIRED'}
    $stampUtc=$stamp.utc
    # PowerShell 7.5 JSON converts RFC3339 strings to DateTime by default;
    # Windows PowerShell 5.1 retains the exact string. Both bind the same ZIP.
    if($stampUtc -is [DateTime]){$stampUtc=$stampUtc.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffffff'Z'")}
    if($stampUtc -isnot [string]){throw 'PUBLIC_SUMMARY_TIMESTAMP_TYPE'}
    [void][DateTimeOffset]::Parse($stampUtc,[Globalization.CultureInfo]::InvariantCulture)
    if(@($signature.PSObject.Properties).Count -ne 9 -or @($signature.signer.PSObject.Properties).Count -ne 5 -or
        $signature.signer.subject -cne 'CN=CostFlow Code Signing' -or $signature.signer.issuer -cne 'CN=CostFlow Internal CA' -or
        $signature.signer.certificate_sha256 -cne '7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e' -or
        $signature.signer.root_sha256 -cne $root.root_sha256 -or $signature.sha256 -cnotmatch '^[0-9a-f]{64}$' -or
        $signature.signtool_exit_code -ne 0 -or $stamp.protocol -cne 'RFC3161' -or $stamp.digest -cne 'sha256' -or
        $stamp.authority_certificate_sha256 -cnotmatch '^[0-9a-f]{64}$' -or
        $stampUtc -cnotmatch '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,7})?Z$' -or
        @($stamp.PSObject.Properties).Count -ne 5 -or $verification.mode -cne 'internal-disposable-test-v1' -or
        $verification.publisher_revocation -cne 'not-checked' -or $verification.timestamp_authority_revocation -cne 'online' -or
        $verification.authenticode -cne 'Valid' -or $verification.signtool_exit_code -ne 0 -or
        $handoff.approval_sha256 -cne $Value.approval_sha256 -or $handoff.source.commit -cne $Value.source.commit -or
        $handoff.source.tree -cne $Value.source.tree -or $handoff.readback_sha256 -cne $native.readback_sha256 -or
        $native.readback_sha256 -cnotmatch '^[0-9a-f]{64}$' -or $handoff.trust_sha256 -cnotmatch '^[0-9a-f]{64}$' -or
        $handoff.transport.files -ne 3113 -or $handoff.transport.bytes -le 0 -or
        $Summary.key_operations_performed -isnot [bool] -or -not $Summary.key_operations_performed -or
        $Summary.trust_store_changed -isnot [bool] -or $Summary.trust_store_changed -ne $root.created){throw 'PUBLIC_SUMMARY_SIGNATURE_BINDING'}
    foreach($pair in @(@($signature,'code_signing_eku'),@($signature,'native_trust'),@($stamp,'verified'),@($handoff.transport,'all_members_reopened'))){
        if($pair[0].($pair[1]) -isnot [bool] -or -not $pair[0].($pair[1])){throw 'PUBLIC_SUMMARY_SIGNATURE_TYPED_FLAGS'}
    }
    foreach($name in @('publisher_chain_valid','leaf_identity_valid','code_signing_eku_valid','certificate_constraints_valid',
        'current_validity_valid','cms_signature_valid','pe_content_digest_valid','rfc3161_sha256_imprint_valid','timestamp_signature_valid',
        'timestamp_eku_valid','timestamp_chain_valid','timestamp_time_binding_valid','timestamp_authority_revocation_qualified')){
        if($verification.$name -isnot [bool] -or -not $verification.$name){throw 'PUBLIC_SUMMARY_SIGNATURE_VERIFICATION'}
    }
    foreach($name in @('publisher_revocation_qualified','public_release_allowed','system_revocation_settings_changed','public_smartscreen_reputation_qualified')){
        if($verification.$name -isnot [bool] -or $verification.$name){throw 'PUBLIC_SUMMARY_PUBLIC_AUTHORITY'}
    }
    foreach($name in @('release_qualified','promotion_allowed','installer_executed')){
        if($handoff.$name -isnot [bool] -or $handoff.$name){throw 'PUBLIC_SUMMARY_HANDOFF_AUTHORITY'}
    }
}
function Read-InternalBatchOutcome([object]$Value) {
    $deadline=[DateTime]::UtcNow.AddMinutes(45);$branch=$Value.activation_ref.Substring(11)
    do {
        $history=Invoke-PublicApi 'GET' "actions/runs?branch=$branch&event=workflow_dispatch&per_page=100"
        if($history.total_count -gt 1){throw 'PUBLIC_BATCH_HISTORY_REJECTED'}
        if($history.total_count -eq 1){
            $run=$history.workflow_runs[0]
            if($run.head_sha -cne $Value.activation.sha -or $run.run_attempt -ne 1 -or $run.head_branch -cne $branch -or
                $run.event -cne 'workflow_dispatch' -or $run.path -cne $Value.workflow_path -or
                $run.actor.login -cne $Value.owner -or $run.triggering_actor.login -cne $Value.owner){throw 'PUBLIC_BATCH_IDENTITY_REJECTED'}
            if($run.status -ceq 'completed'){break}
        }
        if([DateTime]::UtcNow -ge $deadline){throw 'PUBLIC_BATCH_READBACK_TIMEOUT'}
        Start-Sleep -Seconds 15
    }while($true)
    $jobs=Invoke-PublicApi 'GET' "actions/runs/$($run.id)/attempts/1/jobs?per_page=100"
    if($run.conclusion -cne 'success' -or $jobs.total_count -ne 1 -or $jobs.jobs[0].conclusion -cne 'success' -or
        'windows-2025' -cnotin @($jobs.jobs[0].labels) -or
        @($jobs.jobs[0].steps|Where-Object{$_.conclusion -cnotin @('success','skipped')}).Count -ne 0 -or
        @($jobs.jobs[0].steps|Where-Object{$_.name -ceq 'Sign prepared bytes within owned CurrentUser Root scope and verify cleanup' -and $_.conclusion -ceq 'success'}).Count -ne 1 -or
        @($jobs.jobs[0].steps|Where-Object{$_.name -ceq 'Require readback and cleanup before upload' -and $_.conclusion -ceq 'success'}).Count -ne 1){throw 'PUBLIC_BATCH_FAILED_CLEANUP_REQUIRES_READBACK'}
    $artifacts=Invoke-PublicApi 'GET' "actions/runs/$($run.id)/artifacts?per_page=100"
    $small=@($artifacts.artifacts|Where-Object{$_.name -ceq "costflow-internal-signing-result-$($run.id)-attempt1"})
    $large=@($artifacts.artifacts|Where-Object{$_.name -ceq "costflow-prepared-signed-$($run.id)-attempt1"})
    if($artifacts.total_count -ne 2 -or $small.Count -ne 1 -or $large.Count -ne 1 -or $large[0].expired -ne $false -or
        $large[0].size_in_bytes -le 0 -or $large[0].size_in_bytes -gt 251658240 -or $large[0].digest -cnotmatch '^sha256:[0-9a-f]{64}$' -or
        $small[0].size_in_bytes+$large[0].size_in_bytes -gt 251658240 -or
        $small[0].workflow_run.id -ne $run.id -or $large[0].workflow_run.id -ne $run.id -or
        $small[0].workflow_run.head_sha -cne $run.head_sha -or $large[0].workflow_run.head_sha -cne $run.head_sha){throw 'PUBLIC_BATCH_ARTIFACTS_REJECTED'}
    $summary=Read-BoundedPublicSummary $small[0];Assert-InternalBatchSummary $summary $Value $run
    # Preserve the original bounded public JSON for parent readback without
    # another gh command or a large download. Never overwrite an existing file.
    $summaryPath=$null
    if($null -ne (Get-Variable -Name resultDirectory -Scope Script -ErrorAction SilentlyContinue)){
        $summaryPath=Join-Path $script:resultDirectory "internal-signing-result-$($run.id).json"
        $file=[IO.File]::Open($summaryPath,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
        try{$file.Write($script:summaryBytes,0,$script:summaryBytes.Length);$file.Flush($true)}finally{$file.Dispose()}
    }
    $script:completed=$true
    return @{run_id=$run.id;summary_artifact_id=$small[0].id;summary_sha256=$small[0].digest;
        signed_artifact_id=$large[0].id;signed_artifact_sha256=$large[0].digest;native_cleanup_verified=$true;
        root_cleanup_verified=$true;signed_transport_sha256=$summary.handoff.transport.sha256;public_result_path=$summaryPath}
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
    $internal=$Value.schema -ceq 'costflow.owner_internal_signer_public_launch.v1'
    if($internal -and -not $Value.execution_ready){throw 'PUBLIC_INTERNAL_APPROVAL_PENDING'}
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
    $activationBranch=$Value.activation_ref.Substring('refs/heads/'.Length)
    Assert-PublicCommit $Value.activation ('git/ref/heads/'+$activationBranch)
    $runs=Invoke-PublicApi 'GET' 'actions/runs?per_page=1'
    if ($runs.total_count -ne 0) { throw 'UNEXPECTED_SIGNING_RUN_PRESENT' }
    # Exactly one dispatch call; an uncertain response never authorizes retry.
    $dispatch=@('workflow','run','cloud-signing-prepared.yml','--repo',$destination,
        '--ref',$activationBranch,'--field',"approved_workflow_sha=$ApprovedWorkflowSha")
    if($internal){$dispatch+=@('--field','signing_scope=internal-test')}
    [void](Invoke-OwnerGh $dispatch)
    $script:dispatched=$true
}
try {
    if ($ApprovedBundleSha256 -cnotmatch '^[0-9a-f]{64}$' -or $ApprovedWorkflowSha -cnotmatch '^[0-9a-f]{40}$') { throw 'REVIEWED_PUBLIC_PINS_REQUIRED' }
    $item=Get-Item -LiteralPath $Bundle
    $parent=Get-Item -LiteralPath (Split-Path -Parent ([IO.Path]::GetFullPath($Bundle)))
    $script:resultDirectory=$parent.FullName
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Length -le 0 -or $item.Length -gt 1048576) { throw 'PUBLIC_BUNDLE_PATH_REJECTED' }
    $locked=[IO.File]::Open($Bundle,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
    $raw=New-Object byte[] ([int]$locked.Length);$offset=0
    while($offset -lt $raw.Length){$count=$locked.Read($raw,$offset,$raw.Length-$offset);if($count -eq 0){throw 'PUBLIC_BUNDLE_TRUNCATED'};$offset+=$count}
    if ((Hash-OwnerBytes $raw) -cne $ApprovedBundleSha256) { throw 'PUBLIC_BUNDLE_HASH_CHANGED' }
    $value=[Text.Encoding]::UTF8.GetString($raw)|ConvertFrom-Json
    Assert-PublicLaunchBundle $value
    if ($Mode -eq 'PublishAndDispatch') {
        if($value.schema -ceq 'costflow.owner_internal_signer_public_launch.v1' -and -not $value.execution_ready){throw 'PUBLIC_INTERNAL_APPROVAL_PENDING'}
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
        if($value.schema -ceq 'costflow.owner_internal_signer_public_launch.v1'){$script:readback=Read-InternalBatchOutcome $value}
    }
    @{schema='costflow.owner_signer_launch_result.v1';passed=$true;public_bundle_validated=$true;
        bundle_sha256=$ApprovedBundleSha256;activation_sha=$ApprovedWorkflowSha;dispatch_requested=$dispatched;
        dispatch_completed=$completed;readback=$readback;private_values_read=$false;release_qualified=$false;promotion_allowed=$false;
        automatic_retry=$false}|ConvertTo-Json -Compress
} catch {
    @{schema='costflow.owner_signer_launch_result.v1';passed=$false;dispatch_requested=$dispatched;
        external_state_requires_readback=$mutationAttempted;private_values_read=$false;
        release_qualified=$false;promotion_allowed=$false;automatic_retry=$false}|ConvertTo-Json -Compress
    exit 2
} finally {if($null -ne $locked){$locked.Dispose()}}
