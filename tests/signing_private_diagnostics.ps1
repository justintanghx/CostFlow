<# Execute the actual private-validation slice with fresh synthetic certificates.
   No CostFlow PFX, environment secret, native named key, store mutation or signing. #>
param([string]$Helper,[string]$Scratch)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$source=[IO.File]::ReadAllText($Helper)
$tokens=$null;$errors=$null
$ast=[Management.Automation.Language.Parser]::ParseInput($source,[ref]$tokens,[ref]$errors)
if($errors.Count){throw 'Synthetic helper parse rejected'}
foreach($name in @('Hash-Bytes','Set-SigningDiagnosticStep','Get-SigningExceptionType','Save-SigningPrimaryFailure',
    'Add-SigningCleanupFailure','Check-Leaf','Set-NativeChainPolicy','Check-NativeChain','Write-NewJson')) {
    $function=$ast.Find({param($node)$node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -ceq $name},$true)
    . ([scriptblock]::Create($function.Extent.Text))
}
$nativeChain=(Get-Command Check-NativeChain).ScriptBlock
$begin=$source.IndexOf("    `$stage = 'private-validation'")
$end=$source.IndexOf('    # Store availability is checked before any persisted import.', $begin)
$privateBlock=[scriptblock]::Create($source.Substring($begin,$end-$begin))
$proofBegin=$source.IndexOf("    Set-SigningDiagnosticStep 'rsa-challenge'",$begin)
$proofBlock=[scriptblock]::Create($source.Substring($proofBegin,$end-$proofBegin))
$providerBegin=$source.IndexOf("    Set-SigningDiagnosticStep 'rsa-provider'",$begin)
$providerBlock=[scriptblock]::Create($source.Substring($providerBegin,$proofBegin-$providerBegin))
$mainTry=$ast.Find({param($node)$node -is [Management.Automation.Language.TryStatementAst] -and
    $node.Finally -and $node.Finally.Extent.Text.Contains('if ($nativePrivateBlob)')},$true)
$catchBlock=[scriptblock]::Create($mainTry.CatchClauses[0].Body.Extent.Text.Trim().Substring(1,$mainTry.CatchClauses[0].Body.Extent.Text.Trim().Length-2))
$finallyBlock=[scriptblock]::Create($mainTry.Finally.Extent.Text.Trim().Substring(1,$mainTry.Finally.Extent.Text.Trim().Length-2))
$marker='SYNTHETIC_PRIVATE_MARKER_7c24'
$syntheticPassword='SYNTHETIC_PASSWORD_MARKER_22f1'
function New-SyntheticLeaf([bool]$Ca=$false,[bool]$CodeEku=$true,[bool]$Expired=$false) {
    $key=[Security.Cryptography.RSA]::Create(2048)
    $request=[Security.Cryptography.X509Certificates.CertificateRequest]::new('CN=Offline Synthetic',$key,
        [Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)
    $request.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509BasicConstraintsExtension]::new($Ca,$false,0,$true))
    $request.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509KeyUsageExtension]::new(
        [Security.Cryptography.X509Certificates.X509KeyUsageFlags]::DigitalSignature,$true))
    $oids=[Security.Cryptography.OidCollection]::new()
    [void]$oids.Add([Security.Cryptography.Oid]::new($(if($CodeEku){'1.3.6.1.5.5.7.3.3'}else{'1.3.6.1.5.5.7.3.2'})))
    $request.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]::new($oids,$false))
    $certificate=$request.CreateSelfSigned([DateTimeOffset]::UtcNow.AddDays(-5),$(if($Expired){[DateTimeOffset]::UtcNow.AddDays(-1)}else{[DateTimeOffset]::UtcNow.AddDays(1)}))
    return @{certificate=$certificate;key=$key}
}
$fixtures=@{ordinary=(New-SyntheticLeaf);ca=(New-SyntheticLeaf -Ca $true);eku=(New-SyntheticLeaf -CodeEku $false);expired=(New-SyntheticLeaf -Expired $true)}
$results=@{}
try {
    foreach($case in @('valid_pfx_missing_chain','missing_handoff','oversized_handoff','bad_base64','byte_mismatch','hash_mismatch',
        'invalid_pfx','import_exception','no_private_key','multiple_certificates','leaf_identity','leaf_name','leaf_constraints',
        'leaf_eku','leaf_validity','provider_difference','rsa_proof_valid','rsa_sign_failure','rsa_verify_failure','first_failure_cleanup',
        'buffer_clear_failure','result_write_failure')) {
        $fixture=$fixtures[$(switch($case){'leaf_constraints'{'ca'}'leaf_eku'{'eku'}'leaf_validity'{'expired'}default{'ordinary'}})]
        $certificate=$fixture.certificate
        $sample=$certificate.Export([Security.Cryptography.X509Certificates.X509ContentType]::Pfx,$syntheticPassword)
        $plain=$null
        if($case -ceq 'no_private_key') {
            $plain=[Security.Cryptography.X509Certificates.X509Certificate2]::new($certificate.RawData)
            $sample=$plain.Export([Security.Cryptography.X509Certificates.X509ContentType]::Pfx,$syntheticPassword)
        }
        if($case -ceq 'multiple_certificates') {
            $multi=[Security.Cryptography.X509Certificates.X509Certificate2Collection]::new()
            [void]$multi.Add($certificate);[void]$multi.Add($fixtures.ca.certificate)
            $sample=$multi.Export([Security.Cryptography.X509Certificates.X509ContentType]::Pfx,$syntheticPassword)
        }
        if($case -ceq 'invalid_pfx'){$sample=[Text.Encoding]::UTF8.GetBytes($marker)}
        $encoded=[Convert]::ToBase64String($sample);$password=$syntheticPassword
        $approved=@{custody=@{pfx_bytes=$sample.Length;pfx_sha256=(Hash-Bytes $sample)}}
        $policy=@{signer=@{thumbprint=$certificate.Thumbprint;certificate_sha256=(Hash-Bytes $certificate.RawData);
            subject='CN=Offline Synthetic';issuer='CN=Offline Synthetic';root_sha256=('0'*64)}}
        switch($case) {
            'missing_handoff'{$encoded=$null}
            'oversized_handoff'{$encoded='A'*49153}
            'bad_base64'{$encoded=$marker}
            'byte_mismatch'{$approved.custody.pfx_bytes++}
            'hash_mismatch'{$approved.custody.pfx_sha256='0'*64}
            'import_exception'{$password=$marker}
            'leaf_identity'{$policy.signer.thumbprint='0'*40}
            'leaf_name'{$policy.signer.subject='CN=Expected Different'}
        }
        $stage='private-validation';$success=$false;$privateBytes=$null;$nativePrivateBlob=$null
        $ownership=$null;$store=$null;$leaf=$null;$rsa=$null;$ownedKey=$null;$collection=$null
        $outputOwned=$false;$identityVerified=$false;$keyAbsent=$false;$storeAbsent=$false;$internalTest=$true
        $diagnosticState=@{schema='costflow.signing_private_diagnostic.v1';operation='authorization';reject_code='UNEXPECTED_EXCEPTION';primary_failure=$null;
            cleanup_errors=@();cleanup_errors_truncated=$false}
        function Check-NativeChain {param($Certificate,[string]$Purpose,[DateTime]$At) & $nativeChain $Certificate $Purpose $At}
        if($case -ceq 'provider_difference') {
            # Only the chain boundary is mocked; the actual provider/type rejection executes.
            function Check-NativeChain {param($Certificate,[string]$Purpose,[DateTime]$At)}
        }
        $privateAlias=$null
        try {
            if($case -cin @('buffer_clear_failure','result_write_failure')) {
                $diagnosticState.operation='pfx-import';$diagnosticState.reject_code='PFX_IMPORT_REJECTED'
                Save-SigningPrimaryFailure $stage ([Security.Cryptography.CryptographicException]::new($marker))
                if($case -ceq 'buffer_clear_failure'){$privateBytes=$marker}
                else {
                    $output=Join-Path $Scratch 'writer-collision';[void][IO.Directory]::CreateDirectory($output)
                    [IO.File]::WriteAllText((Join-Path $output 'result.json'),$marker)
                    $outputOwned=$true;$internalInput=$true;$readbackHash='';$attempts=@()
                    $policy.source=@{};$ApprovalSha256='a'*64;$env:FROZEN_UNSIGNED_MANIFEST_SHA256='b'*64
                }
                throw [InvalidOperationException]::new($marker)
            } elseif($case -ceq 'provider_difference') {
                $rsa=[pscustomobject]@{Key=@{Provider=@{Provider=$marker}}}
                $rsa|Add-Member ScriptMethod Dispose {}
                . $providerBlock
            } elseif($case -cin @('rsa_proof_valid','rsa_sign_failure','rsa_verify_failure','first_failure_cleanup')) {
                $collection=[Security.Cryptography.X509Certificates.X509Certificate2Collection]::new();[void]$collection.Add($certificate)
                $rsa=$fixture.key
                if($case -ceq 'rsa_sign_failure') {
                    $rsa=[pscustomobject]@{Marker=$marker}
                    $rsa|Add-Member ScriptMethod SignData {param($Data,$Algorithm,$Padding)throw [Security.Cryptography.CryptographicException]::new($this.Marker)}
                    $rsa|Add-Member ScriptMethod Dispose {}
                } elseif($case -ceq 'rsa_verify_failure') {
                    $rsa=[pscustomobject]@{}
                    $rsa|Add-Member ScriptMethod SignData {param($Data,$Algorithm,$Padding)return [byte[]]::new(256)}
                    $rsa|Add-Member ScriptMethod Dispose {}
                }
                if($case -ceq 'first_failure_cleanup') {
                    $diagnosticState.operation='pfx-import';$diagnosticState.reject_code='PFX_IMPORT_REJECTED'
                    Save-SigningPrimaryFailure $stage ([Security.Cryptography.CryptographicException]::new($marker))
                    $rsa=[pscustomobject]@{Marker=$marker}
                    $rsa|Add-Member ScriptMethod Dispose {throw [InvalidOperationException]::new($this.Marker)}
                    $privateBytes=[byte[]]@(1,2,3);$privateAlias=$privateBytes
                    throw [FormatException]::new($marker)
                }
                . $proofBlock
            } else {. $privateBlock}
            $success=$true
        } catch {. $catchBlock}
        finally {
            if($case -cin @('rsa_proof_valid','rsa_verify_failure')){$rsa=$null}
            if($case -cin @('rsa_proof_valid','rsa_sign_failure','rsa_verify_failure','first_failure_cleanup')){$collection=$null} # shared synthetic fixture remains owned by outer finally
            . $finallyBlock
        }
        $results[$case]=@{succeeded=$success;primary=$diagnosticState.primary_failure;cleanup=$diagnosticState.cleanup_errors;
            private_buffers_cleared=($null -eq $privateBytes -and $null -eq $nativePrivateBlob -and $null -eq $encoded -and $null -eq $password);
            alias_cleared=($null -eq $privateAlias -or @($privateAlias|Where-Object{$_ -ne 0}).Count -eq 0)}
        if($case -ceq 'result_write_failure') {
            $results[$case].result_preserved=[IO.File]::ReadAllText((Join-Path $output 'result.json')) -ceq $marker
            $results[$case].diagnostic_saved=([IO.File]::ReadAllText((Join-Path $output 'diagnostic.json'))|ConvertFrom-Json).primary_failure.reject_code -ceq 'PFX_IMPORT_REJECTED'
        }
        if($plain){$plain.Dispose()}
    }
} finally {foreach($fixture in $fixtures.Values){$fixture.certificate.Dispose();$fixture.key.Dispose()}}
$diagnosticState=@{cleanup_errors=@();cleanup_errors_truncated=$false}
foreach($unused in 1..17){Add-SigningCleanupFailure 'rsa-dispose' 'OBJECT_DISPOSE_FAILED' ([Exception]::new($marker))}
$results.cleanup_bound=@{count=$diagnosticState.cleanup_errors.Count;truncated=$diagnosticState.cleanup_errors_truncated;
    types=@($diagnosticState.cleanup_errors|ForEach-Object{$_.exception_type}|Sort-Object -Unique)}
$results|ConvertTo-Json -Depth 8 -Compress
