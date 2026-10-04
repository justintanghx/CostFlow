<# Public DER + fresh RAM-only synthetic RSA/PFX. No real PFX, secret, store
   import, named key, trust mutation, PE signing, timestamp or external request.
   -RequireWindows is for a separately approved, secret-free native rehearsal. #>
[CmdletBinding()]
param([string]$Helper,[string]$OwnerHelper,[string]$Leaf,[string]$Root,[string]$LegacyLeafCheck,[switch]$RequireWindows)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
if($RequireWindows -and -not $IsWindows){throw 'WINDOWS_SYNTHETIC_REHEARSAL_REQUIRED'}
foreach($name in @('COSTFLOW_SIGNING_LEAF_PFX_B64','COSTFLOW_SIGNING_LEAF_PFX_PASSWORD','GH_TOKEN','GITHUB_TOKEN')) {
    if([Environment]::GetEnvironmentVariable($name)){throw 'SECRET_FREE_SYNTHETIC_PROCESS_REQUIRED'}
}
Add-Type -AssemblyName System.Security.Cryptography.Pkcs
$source=[IO.File]::ReadAllText($Helper)
$tokens=$null;$errors=$null
$ast=[Management.Automation.Language.Parser]::ParseInput($source,[ref]$tokens,[ref]$errors)
if($errors.Count){throw 'SYNTHETIC_HELPER_PARSE_REJECTED'}
foreach($name in @('Hash-Bytes','Set-SigningDiagnosticStep','Get-SigningExceptionType','Save-SigningPrimaryFailure',
    'Add-SigningCleanupFailure','Check-Leaf','Set-NativeChainPolicy','Check-NativeChain')) {
    $function=$ast.Find({param($node)$node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -ceq $name},$true)
    if($null -eq $function){throw 'SYNTHETIC_HELPER_FUNCTION_MISSING'}
    . ([scriptblock]::Create($function.Extent.Text))
}
$currentLeafCheck=$ast.Find({param($node)$node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -ceq 'Check-Leaf'},$true).Extent.Text
$actualChainPolicy=(Get-Command Set-NativeChainPolicy).ScriptBlock
$begin=$source.IndexOf("    `$stage = 'private-validation'")
$end=$source.IndexOf('    # Store availability is checked before any persisted import.', $begin)
if($begin -lt 0 -or $end -le $begin){throw 'SYNTHETIC_PRIVATE_SLICE_MISSING'}
$privateBlock=[scriptblock]::Create($source.Substring($begin,$end-$begin))
$proofBegin=$source.IndexOf("    Set-SigningDiagnosticStep 'rsa-challenge'",$begin)
$proofBlock=[scriptblock]::Create($source.Substring($proofBegin,$end-$proofBegin))
$nativeSource=$source.Split("`$namedKeyCode = @'",2)[1].Split("'@",2)[0]
Add-Type -TypeDefinition $nativeSource
$ownerSource=[IO.File]::ReadAllText($OwnerHelper)
$formatSource=$ownerSource.Split("`$formatSource = @'",2)[1].Split("'@",2)[0]
Add-Type -TypeDefinition $formatSource
function Read-PinnedPublicDer([string]$Path,[int]$Size,[string]$Sha256) {
    $item=[IO.FileInfo]::new($Path)
    if(-not $item.Exists -or $item.Length -ne $Size -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {throw 'PUBLIC_FIXTURE_PATH_REJECTED'}
    $bytes=[IO.File]::ReadAllBytes($item.FullName)
    if($bytes.Length -ne $Size -or (Hash-Bytes $bytes) -cne $Sha256) {throw 'PUBLIC_FIXTURE_IDENTITY_REJECTED'}
    # Hash before any auto-detecting X509 constructor: a mistaken PFX path must
    # never reach a constructor capable of private-key import.
    if([Security.Cryptography.X509Certificates.X509Certificate2]::GetCertContentType($bytes) -ne 'Cert') {throw 'PUBLIC_FIXTURE_DER_REQUIRED'}
    return ,$bytes
}
$leafDer=Read-PinnedPublicDer $Leaf 1396 '7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e'
$rootDer=Read-PinnedPublicDer $Root 1382 '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9'
$publicLeaf=[Security.Cryptography.X509Certificates.X509Certificate2]::new($leafDer)
$publicRoot=[Security.Cryptography.X509Certificates.X509Certificate2]::new($rootDer)
if($publicLeaf.HasPrivateKey -or $publicRoot.HasPrivateKey){throw 'PUBLIC_FIXTURE_PRIVATE_KEY_REFUSED'}
$stage='private-validation';$internalTest=$true
function Reset-Diagnostic {
    $script:diagnosticState=@{operation='';reject_code='';primary_failure=$null;cleanup_errors=@();cleanup_errors_truncated=$false}
}
function Set-FixturePolicy($Certificate,$Ca) {
    $script:policy=@{signer=@{thumbprint=$Certificate.Thumbprint;certificate_sha256=(Hash-Bytes $Certificate.RawData);
        root_sha256=(Hash-Bytes $Ca.RawData);
        subject=('CN='+$Certificate.GetNameInfo('SimpleName',$false));issuer=('CN='+$Certificate.GetNameInfo('SimpleName',$true))}}
}
function Test-LeafCheck($Certificate) {
    Reset-Diagnostic
    try{Check-Leaf $Certificate;return @{passed=$true;operation=$null;reject_code=$null}}
    catch{return @{passed=$false;operation=$diagnosticState.operation;reject_code=$diagnosticState.reject_code}}
}
function Set-NativeChainPolicy($Chain,[string]$Purpose,[DateTime]$At) {
    & $actualChainPolicy $Chain $Purpose $At
    # Test-only process-local trust model; the production function remains System.
    $Chain.ChainPolicy.TrustMode='CustomRootTrust'
    if($script:modelRoot){
        [void]$Chain.ChainPolicy.CustomTrustStore.Add($script:modelRoot)
    }
}
function Test-Chain($Certificate,$Ca,[bool]$Trusted) {
    Reset-Diagnostic;$script:modelRoot=$(if($Trusted){$Ca}else{$null})
    try{Check-NativeChain $Certificate '1.3.6.1.5.5.7.3.3' ([DateTime]::UtcNow);return @{passed=$true;operation=$null;reject_code=$null}}
    catch{return @{passed=$false;operation=$diagnosticState.operation;reject_code=$diagnosticState.reject_code}}
    finally{$script:modelRoot=$null}
}
function Add-ProfileAttribute($Bag,[string]$Oid,[byte[]]$Der) {
    $id=[Security.Cryptography.Oid]::new($Oid)
    $values=[Security.Cryptography.AsnEncodedDataCollection]::new([Security.Cryptography.AsnEncodedData]::new($id,$Der))
    [void]$Bag.Attributes.Add([Security.Cryptography.CryptographicAttributeObject]::new($id,$values))
}
function New-ProfilePfx($Certificate,$Key,[string]$Password,[bool]$EncryptedCertificates,[int]$Iterations,
    [string]$Provider,[bool]$IncludeRoot,[bool]$NoKey) {
    $parameters=[Security.Cryptography.PbeParameters]::new([Security.Cryptography.PbeEncryptionAlgorithm]::Aes256Cbc,
        [Security.Cryptography.HashAlgorithmName]::SHA256,$Iterations)
    $keys=[Security.Cryptography.Pkcs.Pkcs12SafeContents]::new()
    $certs=[Security.Cryptography.Pkcs.Pkcs12SafeContents]::new()
    $certBag=$certs.AddCertificate($Certificate)
    $keyBag=$null
    if(-not $NoKey){$keyBag=$keys.AddShroudedKey($Key,[string]$Password,$parameters)}
    # Real Windows exports may carry provider/friendly/local-key-id properties.
    $id=[Formats.Asn1.AsnWriter]::new([Formats.Asn1.AsnEncodingRules]::DER)
    $id.WriteOctetString([byte[]](1..20))
    Add-ProfileAttribute $certBag '1.2.840.113549.1.9.21' $id.Encode()
    if($keyBag){Add-ProfileAttribute $keyBag '1.2.840.113549.1.9.21' $id.Encode()}
    if($Provider -and $keyBag){
        $writer=[Formats.Asn1.AsnWriter]::new([Formats.Asn1.AsnEncodingRules]::DER)
        $writer.WriteCharacterString([Formats.Asn1.UniversalTagNumber]::BMPString,$Provider)
        Add-ProfileAttribute $keyBag '1.3.6.1.4.1.311.17.1' $writer.Encode()
    }
    if($IncludeRoot){[void]$certs.AddCertificate($syntheticRoot)}
    $builder=[Security.Cryptography.Pkcs.Pkcs12Builder]::new()
    if(-not $NoKey){$builder.AddSafeContentsUnencrypted($keys)}
    if($EncryptedCertificates){$builder.AddSafeContentsEncrypted($certs,[string]$Password,$parameters)}
    else{$builder.AddSafeContentsUnencrypted($certs)}
    $builder.SealWithMac([string]$Password,[Security.Cryptography.HashAlgorithmName]::SHA256,$Iterations)
    return ,$builder.Encode()
}
function New-SyntheticLeaf([string]$Kind) {
    $request=[Security.Cryptography.X509Certificates.CertificateRequest]::new($publicLeaf.SubjectName,$leafKey,
        [Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)
    $usage=[Security.Cryptography.X509Certificates.X509KeyUsageFlags]::DigitalSignature
    if($Kind -ceq 'keycertsign'){$usage=$usage -bor [Security.Cryptography.X509Certificates.X509KeyUsageFlags]::KeyCertSign}
    if($Kind -ceq 'no_digital'){$usage=[Security.Cryptography.X509Certificates.X509KeyUsageFlags]::KeyEncipherment}
    if($Kind -ceq 'malformed_usage'){$request.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509Extension]::new('2.5.29.15',[byte[]]@(1,1,255),$true))}
    elseif($Kind -cne 'no_usage'){$request.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509KeyUsageExtension]::new($usage,$true))}
    if($Kind -ceq 'ca_true'){$request.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509BasicConstraintsExtension]::new($true,$false,0,$true))}
    if($Kind -ceq 'explicit_false'){$request.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509BasicConstraintsExtension]::new($false,$false,0,$true))}
    if($Kind -ceq 'malformed_constraints'){$request.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509Extension]::new('2.5.29.19',[byte[]]@(1,1,255),$true))}
    foreach($extension in $publicLeaf.Extensions){
        if($extension.Oid.Value -ceq '2.5.29.37'){$request.CertificateExtensions.Add($extension)}
    }
    $request.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509Extension]::new('2.5.29.35',
        [byte[]](@(48,22,128,20)+$rootSkiBytes),$false))
    $request.CertificateExtensions.Add([Security.Cryptography.X509Certificates.X509SubjectKeyIdentifierExtension]::new($request.PublicKey,$false))
    $after=$(if($Kind -ceq 'expired'){[DateTimeOffset]::UtcNow.AddDays(-1)}else{[DateTimeOffset]$publicRoot.NotAfter.ToUniversalTime()})
    $unsigned=$request.Create($syntheticRoot,[DateTimeOffset]$publicLeaf.NotBefore.ToUniversalTime(),$after,
        [Security.Cryptography.RandomNumberGenerator]::GetBytes(16))
    try{return [Security.Cryptography.X509Certificates.RSACertificateExtensions]::CopyWithPrivateKey($unsigned,$leafKey)}
    finally{$unsigned.Dispose()}
}
$rootKey=$null;$leafKey=$null;$syntheticRoot=$null;$syntheticLeaves=@{}
$rows=@{}
try {
    # Real DER is checked against the production policy, not self-derived pins.
    $policy=Get-Content -LiteralPath (Join-Path (Split-Path -Parent $Helper) 'cloud_signing_policy.json') -Raw|ConvertFrom-Json
    . ([scriptblock]::Create([IO.File]::ReadAllText($LegacyLeafCheck)))
    $rows.public_leaf_legacy=Test-LeafCheck $publicLeaf
    . ([scriptblock]::Create($currentLeafCheck))
    $rows.public_leaf_current=Test-LeafCheck $publicLeaf
    $rows.public_chain_custom_root=Test-Chain $publicLeaf $publicRoot $true
    $rows.public_chain_missing_root=Test-Chain $publicLeaf $publicRoot $false
    $rootKey=[Security.Cryptography.RSA]::Create(4096);$leafKey=[Security.Cryptography.RSA]::Create(4096)
    $rootRequest=[Security.Cryptography.X509Certificates.CertificateRequest]::new($publicRoot.SubjectName,$rootKey,
        [Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)
    foreach($extension in $publicRoot.Extensions){if($extension.Oid.Value -cne '2.5.29.14'){$rootRequest.CertificateExtensions.Add($extension)}}
    $rootSki=[Security.Cryptography.X509Certificates.X509SubjectKeyIdentifierExtension]::new($rootRequest.PublicKey,$false)
    $rootRequest.CertificateExtensions.Add($rootSki);$rootSkiBytes=[Convert]::FromHexString($rootSki.SubjectKeyIdentifier)
    $syntheticRoot=$rootRequest.CreateSelfSigned([DateTimeOffset]$publicRoot.NotBefore.ToUniversalTime(),[DateTimeOffset]$publicRoot.NotAfter.ToUniversalTime())
    foreach($kind in @('same_shape','explicit_false','keycertsign','no_digital','no_usage','ca_true','expired','malformed_constraints','malformed_usage')){
        $syntheticLeaves[$kind]=New-SyntheticLeaf $kind
        Set-FixturePolicy $syntheticLeaves[$kind] $syntheticRoot
        $rows['leaf_'+$kind]=Test-LeafCheck $syntheticLeaves[$kind]
    }
    # Count guards use duplicate extension views of an actual synthetic leaf;
    # CertificateRequest itself refuses constructing duplicate OIDs.
    foreach($pair in @(@('constraints','2.5.29.19','explicit_false'),@('usage','2.5.29.15','same_shape'),@('eku','2.5.29.37','same_shape'))) {
        $certificate=$syntheticLeaves[$pair[2]];Set-FixturePolicy $certificate $syntheticRoot
        $duplicates=@($certificate.Extensions)+@($certificate.Extensions|Where-Object{$_.Oid.Value -ceq $pair[1]})
        $view=[pscustomobject]@{Source=$certificate;Extensions=$duplicates;Thumbprint=$certificate.Thumbprint;RawData=$certificate.RawData;
            NotBefore=$certificate.NotBefore;NotAfter=$certificate.NotAfter}
        $view|Add-Member ScriptMethod GetNameInfo {param($Type,$Issuer)return $this.Source.GetNameInfo($Type,$Issuer)}
        $rows['duplicate_'+$pair[0]]=Test-LeafCheck $view
    }
    Set-FixturePolicy $publicLeaf $publicRoot;$policy.signer.root_sha256='0'*64
    $rows.public_chain_wrong_root_pin=Test-Chain $publicLeaf $publicRoot $true
    $cases=@(
        @{name='plain_cert';encrypted=$false;iterations=2048;provider='';kind='same_shape'},
        @{name='encrypted_cert';encrypted=$true;iterations=2048;provider='';kind='same_shape'},
        @{name='ksp_property';encrypted=$true;iterations=2048;provider='Microsoft Software Key Storage Provider';kind='same_shape'},
        @{name='legacy_csp_property';encrypted=$true;iterations=2048;provider='Microsoft Enhanced RSA and AES Cryptographic Provider';kind='same_shape'},
        @{name='iterations_10000';encrypted=$true;iterations=10000;provider='';kind='same_shape'},
        @{name='explicit_false';encrypted=$true;iterations=2048;provider='';kind='explicit_false'},
        @{name='root_included';encrypted=$true;iterations=2048;provider='';kind='same_shape';root=$true},
        @{name='no_key';encrypted=$true;iterations=2048;provider='';kind='same_shape';no_key=$true},
        @{name='keycertsign';encrypted=$true;iterations=2048;provider='';kind='keycertsign'},
        @{name='no_digital';encrypted=$true;iterations=2048;provider='';kind='no_digital'},
        @{name='no_usage';encrypted=$true;iterations=2048;provider='';kind='no_usage'},
        @{name='ca_true';encrypted=$true;iterations=2048;provider='';kind='ca_true'},
        @{name='expired';encrypted=$true;iterations=2048;provider='';kind='expired'},
        @{name='malformed_constraints';encrypted=$true;iterations=2048;provider='';kind='malformed_constraints'},
        @{name='malformed_usage';encrypted=$true;iterations=2048;provider='';kind='malformed_usage'},
        @{name='corrupt_mac_integrity';encrypted=$true;iterations=2048;provider='';kind='same_shape';corrupt_mac=$true}
    )
    foreach($case in $cases) {
        Reset-Diagnostic
        $certificate=$syntheticLeaves[$case.kind]
        Set-FixturePolicy $certificate $syntheticRoot
        $syntheticPassword='SYNTHETIC_ONLY_中文_61ca'
        $sample=New-ProfilePfx $certificate $leafKey $syntheticPassword $case.encrypted $case.iterations $case.provider ($case.ContainsKey('root')) ($case.ContainsKey('no_key'))
        if($case.ContainsKey('corrupt_mac')){$sample[$sample.Length-1]=$sample[$sample.Length-1] -bxor 1} # MacData KDF iteration changed without recomputing MAC.
        $formatAccepted=$false
        try{$formatAccepted=[CostFlow.OwnerHandoff.PfxFormat]::Check($sample)}catch{}
        $encoded=[Convert]::ToBase64String($sample);$password=$syntheticPassword
        $approved=@{custody=@{pfx_bytes=$sample.Length;pfx_sha256=(Hash-Bytes $sample)}}
        $collection=$null;$rsa=$null;$privateBytes=$null;$nativePrivateBlob=$null;$script:modelRoot=$syntheticRoot
        $success=$false;$ramProof=$false;$blobValid=$false;$ephemeral=$false;$providerLabel='unavailable'
        try {
            try{. $privateBlock;$success=$true}
            catch{Save-SigningPrimaryFailure $stage $_.Exception}
            if($collection -and $collection.Count -eq 1 -and $collection[0].HasPrivateKey -and
               ($success -or $diagnosticState.operation -ceq 'rsa-provider')) {
                # Linux can prove the actual RSA slice, but cannot qualify CNG.
                $providerLabel=$(if($rsa -is [Security.Cryptography.RSACng]){'RSACng'}elseif($rsa -is [Security.Cryptography.RSAOpenSsl]){'RSAOpenSsl'}else{'OtherRSA'})
                if($IsWindows -and $rsa -is [Security.Cryptography.RSACng]){$ephemeral=$rsa.Key.IsEphemeral -and -not $rsa.Key.IsMachineKey -and $rsa.Key.Provider.Provider -ceq 'Microsoft Software Key Storage Provider'}
                try{
                    . $proofBlock;$ramProof=$true
                    $nativePrivateBlob=[CostFlowRsaPrivateBlob]::Export($rsa)
                    $blobValid=$nativePrivateBlob.Length -le 16384 -and [BitConverter]::ToUInt32($nativePrivateBlob,0) -eq 0x32415352 -and
                        [BitConverter]::ToUInt32($nativePrivateBlob,4) -eq 4096 -and
                        $nativePrivateBlob.Length -eq (24+[BitConverter]::ToUInt32($nativePrivateBlob,8)+[BitConverter]::ToUInt32($nativePrivateBlob,12)+
                            [BitConverter]::ToUInt32($nativePrivateBlob,16)+[BitConverter]::ToUInt32($nativePrivateBlob,20))
                }catch{Save-SigningPrimaryFailure $stage $_.Exception}
            }
        } finally {
            if($rsa){$rsa.Dispose();$rsa=$null}
            if($collection){foreach($item in $collection){$item.Dispose()};$collection=$null}
            foreach($buffer in @($sample,$privateBytes,$nativePrivateBlob)){if($buffer){[Array]::Clear($buffer,0,$buffer.Length)}}
            $sample=$null;$privateBytes=$null;$nativePrivateBlob=$null;$encoded=$null;$password=$null;$syntheticPassword=$null;$script:modelRoot=$null
        }
        $rows['pfx_'+$case.name]=@{format_accepted=$formatAccepted;private_slice_passed=$success;primary=$diagnosticState.primary_failure;
            rsa_proof_passed=$ramProof;native_ram_blob_valid=$blobValid;provider=$providerLabel;windows_ephemeral_software_ksp=$ephemeral;
            buffers_cleared=($null -eq $sample -and $null -eq $privateBytes -and $null -eq $nativePrivateBlob -and $null -eq $encoded -and $null -eq $password);
            encryption='PBES2-AES256-CBC-PBKDF2-HMACSHA256';mac='SHA256';synthetic_iterations=$case.iterations;mac_kdf_tampered=$case.ContainsKey('corrupt_mac')}
    }
    $matrixPassed=$rows.public_leaf_current.passed -and -not $rows.public_leaf_legacy.passed -and
        $rows.public_chain_custom_root.passed -and -not $rows.public_chain_missing_root.passed -and
        -not $rows.public_chain_wrong_root_pin.passed -and $rows.public_chain_wrong_root_pin.reject_code -ceq 'PUBLISHER_CHAIN_BINDING_REJECTED'
    foreach($kind in @('keycertsign','no_digital','no_usage','ca_true','malformed_constraints','malformed_usage')) {
        $matrixPassed=$matrixPassed -and -not $rows['leaf_'+$kind].passed -and $rows['leaf_'+$kind].reject_code -ceq 'LEAF_CONSTRAINTS_REJECTED'
    }
    foreach($kind in @('constraints','usage','eku')) {
        $expected=$(if($kind -ceq 'eku'){'LEAF_EKU_REJECTED'}else{'LEAF_CONSTRAINTS_REJECTED'})
        $matrixPassed=$matrixPassed -and -not $rows['duplicate_'+$kind].passed -and $rows['duplicate_'+$kind].reject_code -ceq $expected
    }
    foreach($name in @('plain_cert','encrypted_cert','ksp_property','legacy_csp_property','iterations_10000','explicit_false')) {
        $row=$rows['pfx_'+$name]
        $matrixPassed=$matrixPassed -and $row.format_accepted -and $row.rsa_proof_passed -and $row.native_ram_blob_valid -and $row.buffers_cleared
        if($IsWindows){$matrixPassed=$matrixPassed -and $row.private_slice_passed -and $row.windows_ephemeral_software_ksp -and $null -eq $row.primary}
        else{$matrixPassed=$matrixPassed -and -not $row.private_slice_passed -and $row.primary.reject_code -ceq 'RSA_PROVIDER_REJECTED'}
    }
    foreach($name in @('root_included','no_key','keycertsign','no_digital','no_usage','ca_true','expired','malformed_constraints','malformed_usage','corrupt_mac_integrity')) {
        $row=$rows['pfx_'+$name]
        $expected=$(if($name -cin @('root_included','no_key')){'PFX_LEAF_ONLY_PRIVATE_KEY_REQUIRED'}elseif($name -ceq 'expired'){'LEAF_VALIDITY_REJECTED'}elseif($name -ceq 'corrupt_mac_integrity'){'PFX_IMPORT_REJECTED'}else{'LEAF_CONSTRAINTS_REJECTED'})
        $matrixPassed=$matrixPassed -and -not $row.private_slice_passed -and $row.buffers_cleared -and $row.primary.reject_code -ceq $expected
    }
    $result=@{schema='costflow.synthetic_private_profile.v1';passed=[bool]$matrixPassed;platform=$(if($IsWindows){'Windows'}else{'Linux'});
        powershell=$PSVersionTable.PSVersion.ToString();dotnet=[Environment]::Version.ToString();rows=$rows;
        public_leaf=@{bytes=$leafDer.Length;sha256=(Hash-Bytes $leafDer);thumbprint=$publicLeaf.Thumbprint;
            basic_constraints_count=@($publicLeaf.Extensions|Where-Object{$_.Oid.Value -ceq '2.5.29.19'}).Count;
            extension_oids=@($publicLeaf.Extensions|ForEach-Object{$_.Oid.Value})};
        test_trust_scope='process-local-CustomRootTrust';production_chain_policy_changed=$false;
        windows_synthetic_qualified=($IsWindows -and $matrixPassed);
        real_private_values_used=$false;os_store_mutated=$false;system_trust_qualified=$false;real_key_qualified=$false;
        actual_pfx_iterations_known=$false;actual_pfx_provider_attributes_known=$false;automatic_retry=$false}
    $json=$result|ConvertTo-Json -Depth 10 -Compress
    if([Text.Encoding]::UTF8.GetByteCount($json) -gt 32768){throw 'SYNTHETIC_PUBLIC_RESULT_CAP_EXCEEDED'}
    $json
    if(-not $matrixPassed){exit 2}
} finally {
    foreach($item in $syntheticLeaves.Values){$item.Dispose()}
    foreach($item in @($syntheticRoot,$rootKey,$leafKey,$publicLeaf,$publicRoot)){if($item){$item.Dispose()}}
}
