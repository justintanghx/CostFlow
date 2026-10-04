<# Read only the preinstalled Microsoft SDK; never execute signtool or input. #>
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$Output)
$ErrorActionPreference='Stop'
try {
    if(-not $IsWindows -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or $env:RUNNER_OS -cne 'Windows') { throw 'SDK_HOSTED_WINDOWS_REQUIRED' }
    $path='C:/Program Files (x86)/Windows Kits/10/bin/10.0.26100.0/x64/signtool.exe'
    $cursor=Get-Item -LiteralPath $path
    while($null -ne $cursor) {
        if($cursor.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'SDK_LINK_REFUSED' }
        $cursor=$(if($cursor -is [IO.FileInfo]) {$cursor.Directory} else {$cursor.Parent})
    }
    $file=Get-Item -LiteralPath $path
    if($file.PSIsContainer -or $file.Length -le 0 -or $file.Length -gt 16777216) { throw 'SDK_BYTES_CAP' }
    $stream=[IO.File]::Open($path,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
    try {
    $before=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    $signature=Get-AuthenticodeSignature -LiteralPath $path
    if($signature.Status -ne 'Valid' -or $signature.SignatureType -notin @('Authenticode','Catalog') -or
        $null -eq $signature.SignerCertificate -or $signature.SignerCertificate.Subject -cnotmatch '(^|, )O=Microsoft Corporation(,|$)') { throw 'SDK_MICROSOFT_SIGNATURE_REQUIRED' }
    $eku=$false
    foreach($extension in $signature.SignerCertificate.Extensions) {
        if($extension -is [Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]) {
            foreach($oid in $extension.EnhancedKeyUsages) { if($oid.Value -ceq '1.3.6.1.5.5.7.3.3') {$eku=$true} }
        }
    }
    if(-not $eku) { throw 'SDK_CODE_SIGNING_PURPOSE_REQUIRED' }
        $reader=[IO.BinaryReader]::new($stream)
        if($reader.ReadUInt16() -ne 0x5a4d) { throw 'SDK_PE_DOS' }
        $stream.Position=60; $offset=$reader.ReadUInt32()
        if($offset -lt 64 -or $offset -gt 65536 -or $offset+24 -gt $stream.Length) { throw 'SDK_PE_OFFSET' }
        $stream.Position=$offset
        if($reader.ReadUInt32() -ne 0x00004550 -or $reader.ReadUInt16() -ne 0x8664) { throw 'SDK_PE_X64_REQUIRED' }
    $after=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    if($before -cne $after -or (Get-Item -LiteralPath $path).Length -ne $file.Length) { throw 'SDK_CHANGED_DURING_OBSERVATION' }
    $value=@{schema='costflow.signing_sdk_observation.v1';path=$path;bytes=[long]$file.Length;
        sha256_before=$before;sha256_after=$after;status=[string]$signature.Status;signature_type=[string]$signature.SignatureType;
        subject=$signature.SignerCertificate.Subject;issuer=$signature.SignerCertificate.Issuer;
        thumbprint=$signature.SignerCertificate.Thumbprint;
        certificate_sha256=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($signature.SignerCertificate.RawData)).ToLowerInvariant();
        code_signing_eku=$eku;file_version=$file.VersionInfo.FileVersion;product_version=$file.VersionInfo.ProductVersion;
        machine='x64';image_os=$env:ImageOS;image_version=$env:ImageVersion}
    if($value.file_version -cnotmatch '^10\.0\.26100\.' -or $value.product_version -cnotmatch '^10\.0\.26100\.') {throw 'SDK_VERSION_REQUIRED'}
    } finally {$stream.Dispose()}
    $raw=($value|ConvertTo-Json -Depth 6 -Compress)+"`n"
    if([Text.Encoding]::UTF8.GetByteCount($raw) -gt 8192) { throw 'SDK_OBSERVATION_CAP' }
    $out=[IO.File]::Open($Output,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try {$bytes=[Text.UTF8Encoding]::new($false).GetBytes($raw);$out.Write($bytes,0,$bytes.Length)} finally {$out.Dispose()}
    Write-Host 'Preinstalled Microsoft SDK observation complete; no executable was launched.'
} catch { throw 'SDK_OBSERVATION_REJECTED_NO_KEY_OPERATIONS' }
