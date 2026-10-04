<# Observe only the fixed installed SDK. Never launch it, input, or key operations. #>
[CmdletBinding()]
param([string]$Output)
$ErrorActionPreference='Stop'
$stage='arguments';$predicate='SDK_OUTPUT_REQUIRED';$stream=$null;$failure=$null;$cleanup=$null
$tool=[ordered]@{path='C:/Program Files (x86)/Windows Kits/10/bin/10.0.26100.0/x64/signtool.exe'}
function Get-SdkFailure([string]$Stage,[string]$Predicate,$Record) {
    $type=$Record.Exception.GetType().FullName
    if($type -cnotmatch '^[A-Za-z0-9_.+]{1,256}$') {$type='UnknownException'}
    return @{stage=$Stage;predicate=$Predicate;exception_type=$type;hresult=[int]$Record.Exception.HResult;exit_code=1}
}
function Get-SdkOrganization([byte[]]$Der) {
    $reader=[System.Formats.Asn1.AsnReader]::new([ReadOnlyMemory[byte]]::new($Der),[System.Formats.Asn1.AsnEncodingRules]::DER)
    $name=$reader.ReadSequence();$organizations=@()
    while($name.HasData) {
        $rdn=$name.ReadSetOf()
        while($rdn.HasData) {
            $attribute=$rdn.ReadSequence();$oid=$attribute.ReadObjectIdentifier()
            if($oid -ceq '2.5.4.10') {
                $tag=$attribute.PeekTag()
                if($tag.TagClass -ne [System.Formats.Asn1.TagClass]::Universal -or $tag.IsConstructed -or $tag.TagValue -notin @(12,19,20,30)) {throw 'SDK_ORGANIZATION_ENCODING'}
                $organizations+= $attribute.ReadCharacterString([System.Formats.Asn1.UniversalTagNumber]$tag.TagValue)
            } else {[void]$attribute.ReadEncodedValue()}
            $attribute.ThrowIfNotEmpty()
        }
    }
    $reader.ThrowIfNotEmpty()
    return @{organization=$(if($organizations.Count -eq 1){$organizations[0]}else{$null});organization_count=$organizations.Count}
}
function Write-SdkRecord([string]$Path,[byte[]]$Bytes) {
    if([string]::IsNullOrWhiteSpace($Path) -or [IO.Path]::GetExtension($Path) -cne '.json' -or $Bytes.Length -gt 16384) {throw 'SDK_RECEIPT_TARGET_REQUIRED'}
    $parent=Get-Item -LiteralPath ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($Path)))
    while($null -ne $parent) {
        if($parent.Attributes -band [IO.FileAttributes]::ReparsePoint) {throw 'SDK_RECEIPT_LINK_REFUSED'}
        $parent=$parent.Parent
    }
    $out=[IO.File]::Open($Path,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try {$out.Write($Bytes,0,$Bytes.Length)} finally {$out.Dispose()}
}
try {
    if([string]::IsNullOrWhiteSpace($Output)) {throw 'SDK_OUTPUT_REQUIRED'}
    $stage='host';$predicate='SDK_HOSTED_WINDOWS_REQUIRED'
    if(-not $IsWindows -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or $env:RUNNER_OS -cne 'Windows') {throw $predicate}
    $stage='path';$predicate='SDK_PATH_AND_CARDINALITY_REQUIRED'
    $items=@(Get-Item -LiteralPath $tool.path)
    if($items.Count -ne 1) {throw $predicate}
    $cursor=$items[0];$ancestors=0
    while($null -ne $cursor) {
        $predicate='SDK_LINK_REFUSED';$ancestors++
        if($ancestors -gt 32 -or ($cursor.Attributes -band [IO.FileAttributes]::ReparsePoint)) {throw $predicate}
        $cursor=$(if($cursor -is [IO.FileInfo]) {$cursor.Directory} else {$cursor.Parent})
    }
    $file=$items[0];$tool.bytes=[long]$file.Length
    $predicate='SDK_BYTES_CAP'
    if($file.PSIsContainer -or $file.Length -le 0 -or $file.Length -gt 16777216) {throw $predicate}
    $stage='read-lock';$predicate='SDK_READ_LOCK_REQUIRED'
    $stream=[IO.File]::Open($tool.path,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
    $stage='hash-before';$predicate='SDK_HASH_BEFORE_REQUIRED'
    $tool.sha256_before=(Get-FileHash -LiteralPath $tool.path -Algorithm SHA256).Hash.ToLowerInvariant()
    $stage='authenticode';$predicate='SDK_SIGNATURE_CARDINALITY_REQUIRED'
    $signatures=@(Get-AuthenticodeSignature -LiteralPath $tool.path)
    if($signatures.Count -ne 1) {throw $predicate}
    $signature=$signatures[0];$tool.status=[string]$signature.Status;$tool.signature_type=[string]$signature.SignatureType
    $certificate=$signature.SignerCertificate
    if($null -ne $certificate) {
        $tool.subject=$certificate.Subject;$tool.issuer=$certificate.Issuer;$tool.thumbprint=$certificate.Thumbprint
        $tool.certificate_sha256=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($certificate.RawData)).ToLowerInvariant()
        $tool.subject_der_hex=[Convert]::ToHexString($certificate.SubjectName.RawData).ToLowerInvariant()
    }
    $predicate='SDK_VALID_SIGNATURE_REQUIRED';if($signature.Status -ne 'Valid') {throw $predicate}
    $predicate='SDK_SIGNATURE_TYPE_REQUIRED';if($signature.SignatureType -notin @('Authenticode','Catalog')) {throw $predicate}
    $predicate='SDK_SIGNER_REQUIRED';if($null -eq $certificate) {throw $predicate}
    $stage='organization';$predicate='SDK_MICROSOFT_ORGANIZATION_REQUIRED'
    $organization=Get-SdkOrganization $certificate.SubjectName.RawData
    $tool.organization=$organization.organization;$tool.organization_count=$organization.organization_count
    if($organization.organization_count -ne 1 -or $organization.organization -cne 'Microsoft Corporation') {throw $predicate}
    $stage='eku';$predicate='SDK_CODE_SIGNING_PURPOSE_REQUIRED';$tool.code_signing_eku=$false
    foreach($extension in $certificate.Extensions) {
        if($extension -is [Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]) {
            foreach($oid in $extension.EnhancedKeyUsages) {if($oid.Value -ceq '1.3.6.1.5.5.7.3.3') {$tool.code_signing_eku=$true}}
        }
    }
    if(-not $tool.code_signing_eku) {throw $predicate}
    $stage='pe';$reader=[IO.BinaryReader]::new($stream)
    $predicate='SDK_PE_DOS';if($reader.ReadUInt16() -ne 0x5a4d) {throw $predicate}
    $stream.Position=60;$offset=$reader.ReadUInt32();$predicate='SDK_PE_OFFSET'
    if($offset -lt 64 -or $offset -gt 65536 -or $offset+24 -gt $stream.Length) {throw $predicate}
    $stream.Position=$offset;$predicate='SDK_PE_X64_REQUIRED'
    if($reader.ReadUInt32() -ne 0x00004550 -or $reader.ReadUInt16() -ne 0x8664) {throw $predicate}
    $tool.machine='x64';$stage='hash-after';$predicate='SDK_CHANGED_DURING_OBSERVATION'
    $tool.sha256_after=(Get-FileHash -LiteralPath $tool.path -Algorithm SHA256).Hash.ToLowerInvariant()
    if($tool.sha256_before -cne $tool.sha256_after -or (Get-Item -LiteralPath $tool.path).Length -ne $file.Length) {throw $predicate}
    $stage='version';$predicate='SDK_VERSION_REQUIRED'
    $tool.file_version=$file.VersionInfo.FileVersion;$tool.product_version=$file.VersionInfo.ProductVersion
    # Microsoft's FileVersion is an independent display value (observed 4.00).
    # ProductVersion identifies the SDK family installed at the fixed directory.
    if($tool.product_version -isnot [string] -or $tool.product_version -cnotmatch '\A10\.0\.26100\.[0-9]{1,5}\z' -or
       [int]($tool.product_version.Split('.')[-1]) -gt 65535) {throw $predicate}
    $tool.schema='costflow.signing_sdk_observation.v1';$tool.image_os=$env:ImageOS;$tool.image_version=$env:ImageVersion
    $stage='public-identity';$predicate='SDK_PUBLIC_IDENTITY_CAP'
    foreach($field in @('subject','issuer','file_version','product_version','image_os','image_version')) {
        if($tool[$field] -isnot [string] -or $tool[$field].Length -eq 0 -or $tool[$field].Length -gt 512) {throw $predicate}
    }
    if($tool.subject_der_hex.Length -gt 4096) {throw $predicate}
} catch {$failure=Get-SdkFailure $stage $predicate $_}
finally {
    if($null -ne $stream) {try {$stream.Dispose()} catch {$cleanup=Get-SdkFailure 'read-lock-cleanup' 'SDK_READ_LOCK_CLOSE_FAILED' $_}}
}
# Select public SDK observations only, never an exception message or environment dump.
foreach($field in @($tool.Keys)) {
    if($tool[$field] -is [string] -and $tool[$field].Length -gt $(if($field -ceq 'subject_der_hex'){4096}else{512})) {$tool[$field]=$null}
}
$passed=$null -eq $failure -and $null -eq $cleanup
$result=@{schema='costflow.signing_sdk_receipt.v1';passed=$passed;tool=$tool;
    diagnostic=$(if($null -ne $failure){$failure}elseif($null -ne $cleanup){$cleanup}else{@{stage='complete';predicate='SDK_ALL_CHECKS_PASSED';exception_type=$null;hresult=$null;exit_code=0}});
    cleanup_diagnostic=$cleanup;key_operations_performed=$false;input_application_executed=$false;trust_store_changed=$false;
    consumer=@{run_id=$env:GITHUB_RUN_ID;workflow_sha=$env:GITHUB_WORKFLOW_SHA};
    implementation=@{commit=$env:FROZEN_IMPLEMENTATION_SHA;tree=$env:FROZEN_IMPLEMENTATION_TREE}}
$raw=($result|ConvertTo-Json -Depth 10 -Compress)+[Environment]::NewLine;$bytes=[Text.UTF8Encoding]::new($false).GetBytes($raw)
try {Write-SdkRecord $Output $bytes}
catch {
    $result.passed=$false;$result.receipt_write_diagnostic=Get-SdkFailure 'receipt-write' 'SDK_RECEIPT_WRITE_FAILED' $_
    $raw=($result|ConvertTo-Json -Depth 10 -Compress)+[Environment]::NewLine
    try {Write-SdkRecord ($Output+'.failure.json') ([Text.UTF8Encoding]::new($false).GetBytes($raw))}
    catch {Write-Output ((Get-SdkFailure 'receipt-fallback' 'SDK_FALLBACK_RECEIPT_WRITE_FAILED' $_)|ConvertTo-Json -Compress)}
}
Write-Output $raw
if(-not $result.passed) {exit 1}
