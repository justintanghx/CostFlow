# Read-only verifier for three closed wrapper roles. No key, certificate-store
# writes, signing command, trust import, NoCheck or system-setting mutation.
# Native/CMS/RFC3161 checks derive from the hash-verified V7 public reference;
# this is a new independent verifier, not an edit to its EXE-only adapter.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
function Remaining([double]$Cap) {
    $left = [double]$request.deadline - ([Diagnostics.Stopwatch]::GetTimestamp() / [double][Diagnostics.Stopwatch]::Frequency)
    if ([double]::IsNaN($left) -or [double]::IsInfinity($left) -or $left -le 0) { throw 'deadline' }
    return [Math]::Min($Cap, $left)
}
function Hash-Bytes([byte[]]$Bytes) {
    $hash = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($hash.ComputeHash($Bytes))).Replace('-','').ToLowerInvariant() }
    finally { $hash.Dispose() }
}
function Hash-File([string]$Path) {
    $stream = [IO.File]::OpenRead($Path); $hash = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($hash.ComputeHash($stream))).Replace('-','').ToLowerInvariant() }
    finally { $stream.Dispose(); $hash.Dispose() }
}
function Check-Leaf($Certificate, $Signer) {
    if ($Certificate.Thumbprint -cne $Signer.thumbprint -or
        (Hash-Bytes $Certificate.RawData) -cne $Signer.certificate_sha256 -or
        ('CN=' + $Certificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName,$false)) -cne $Signer.subject -or
        ('CN=' + $Certificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName,$true)) -cne $Signer.issuer) { throw 'leaf' }
    $eku = @($Certificate.Extensions | Where-Object {$_.Oid.Value -eq '2.5.29.37'})
    $constraints = @($Certificate.Extensions | Where-Object {$_.Oid.Value -eq '2.5.29.19'})
    $usage = @($Certificate.Extensions | Where-Object {$_.Oid.Value -eq '2.5.29.15'})
    if ($eku.Count -ne 1 -or '1.3.6.1.5.5.7.3.3' -notin @($eku[0].EnhancedKeyUsages.Value) -or
        $constraints.Count -gt 1 -or $usage.Count -ne 1) { throw 'extensions' }
    if ($constraints.Count -eq 1) {
        $decoded = [Security.Cryptography.X509Certificates.X509BasicConstraintsExtension]::new($constraints[0],$constraints[0].Critical)
        if ($decoded.get_CertificateAuthority()) { throw 'ca-leaf' }
    }
    $decoded = [Security.Cryptography.X509Certificates.X509KeyUsageExtension]::new($usage[0],$usage[0].Critical)
    $flags = $decoded.get_KeyUsages()
    if (-not ($flags -band [Security.Cryptography.X509Certificates.X509KeyUsageFlags]::DigitalSignature) -or
        ($flags -band [Security.Cryptography.X509Certificates.X509KeyUsageFlags]::KeyCertSign) -or
        $Certificate.NotBefore.ToUniversalTime() -gt [DateTime]::UtcNow -or
        $Certificate.NotAfter.ToUniversalTime() -le [DateTime]::UtcNow) { throw 'constraints' }
}
function Check-Chain($Certificate, [string]$Purpose, [DateTime]$At, $Signer) {
    $chain = [Security.Cryptography.X509Certificates.X509Chain]::new()
    try {
        $chain.ChainPolicy.RevocationMode = 'Online'
        $chain.ChainPolicy.RevocationFlag = 'ExcludeRoot'
        $chain.ChainPolicy.VerificationFlags = 'NoFlag'
        $chain.ChainPolicy.VerificationTime = $At
        $chain.ChainPolicy.UrlRetrievalTimeout = [TimeSpan]::FromSeconds((Remaining 15))
        [void]$chain.ChainPolicy.ApplicationPolicy.Add([Security.Cryptography.Oid]::new($Purpose))
        if (-not $chain.Build($Certificate)) { throw 'native-chain' }
        [void](Remaining 90)
        if ($Purpose -ceq '1.3.6.1.5.5.7.3.3') {
            $root = $chain.ChainElements[$chain.ChainElements.Count - 1].Certificate
            $constraints = @($root.Extensions | Where-Object {$_.Oid.Value -eq '2.5.29.19'})
            if ($chain.ChainElements.Count -ne 2 -or (Hash-Bytes $root.RawData) -cne $Signer.root_sha256 -or
                $constraints.Count -ne 1 -or -not $constraints[0].CertificateAuthority -or
                [Convert]::ToBase64String($Certificate.IssuerName.RawData) -cne [Convert]::ToBase64String($root.SubjectName.RawData)) { throw 'root' }
        }
    } finally { $chain.Dispose() }
}
try {
    if (-not $IsWindows) { throw 'windows' }
    Add-Type -AssemblyName System.Security.Cryptography.Pkcs
    $request = [Console]::In.ReadToEnd() | ConvertFrom-Json
    [void](Remaining 90)
    if ($request.role -cnotin @('stub','setup','full_setup','payload') -or
        (Get-Item -LiteralPath $request.file).Length -ne $request.bytes -or
        (Hash-File $request.file) -cne $request.sha256) { throw 'binding' }
    if ($request.role -ceq 'full_setup') {
        if ($request.version -cnotmatch '^[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[1-9][0-9]*)?$') { throw 'version' }
        $info = [Diagnostics.FileVersionInfo]::GetVersionInfo($request.file)
        $numeric = $request.version.Split('-')[0] + '.0'
        $fileNumeric = "$($info.FileMajorPart).$($info.FileMinorPart).$($info.FileBuildPart).$($info.FilePrivatePart)"
        $productNumeric = "$($info.ProductMajorPart).$($info.ProductMinorPart).$($info.ProductBuildPart).$($info.ProductPrivatePart)"
        if ($info.FileVersion -cne $request.version -or $info.ProductVersion -cne $request.version -or
            $fileNumeric -cne $numeric -or $productNumeric -cne $numeric -or
            $info.ProductName -cne 'CostFlow') { throw 'version' }
    }
    $process = [Diagnostics.Process]::new()
    try {
        $process.StartInfo.FileName = $request.signtool
        $process.StartInfo.Arguments = 'verify /pa /all /tw "' + $request.file + '"'
        $process.StartInfo.UseShellExecute = $false
        $process.StartInfo.CreateNoWindow = $true
        $process.StartInfo.RedirectStandardOutput = $true
        $process.StartInfo.RedirectStandardError = $true
        if (-not $process.Start()) { throw 'start' }
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit([int]([Math]::Floor((Remaining 30) * 1000)))) {
            $process.Kill($true)
            if (-not $process.WaitForExit(3000)) { throw 'cleanup-incomplete' }
            throw 'timeout'
        }
        if ($process.ExitCode -ne 0) { throw 'native-pe' }
        [void]$stdout.GetAwaiter().GetResult(); [void]$stderr.GetAwaiter().GetResult()
    } finally { $process.Dispose() }
    $signature = Get-AuthenticodeSignature -LiteralPath $request.file
    [void](Remaining 90)
    if ($signature.Status -ne 'Valid') { throw 'authenticode' }
    Check-Leaf $signature.SignerCertificate $request.signer
    Check-Chain $signature.SignerCertificate '1.3.6.1.5.5.7.3.3' ([DateTime]::UtcNow) $request.signer
    $cms = [Security.Cryptography.Pkcs.SignedCms]::new()
    $cms.Decode([Convert]::FromBase64String($request.cms))
    if ($cms.Detached -or $cms.ContentInfo.ContentType.Value -cne '1.3.6.1.4.1.311.2.1.4' -or
        $cms.SignerInfos.Count -ne 1) { throw 'cms' }
    $cms.CheckSignature($true)
    $signer = $cms.SignerInfos[0]; Check-Leaf $signer.Certificate $request.signer
    $attributes = @($signer.UnsignedAttributes | Where-Object {$_.Oid.Value -eq '1.3.6.1.4.1.311.3.3.1'})
    if ($attributes.Count -ne 1 -or $attributes[0].Values.Count -ne 1) { throw 'rfc3161' }
    $raw = $attributes[0].Values[0].RawData
    $token = $null; $consumed = 0; $authority = $null
    if (-not [Security.Cryptography.Pkcs.Rfc3161TimestampToken]::TryDecode(
        [ReadOnlyMemory[byte]]::new($raw), [ref]$token, [ref]$consumed) -or $consumed -ne $raw.Length -or
        $token.TokenInfo.HashAlgorithmId.Value -ne '2.16.840.1.101.3.4.2.1' -or
        -not $token.VerifySignatureForSignerInfo($signer, [ref]$authority, $null)) { throw 'timestamp-imprint' }
    $at = $token.TokenInfo.Timestamp
    if ($at -gt [DateTimeOffset]::UtcNow.AddMinutes(5) -or
        $at.UtcDateTime -lt $signer.Certificate.NotBefore.ToUniversalTime() -or
        $at.UtcDateTime -gt $signer.Certificate.NotAfter.ToUniversalTime()) { throw 'timestamp-time' }
    $eku = @($authority.Extensions | Where-Object {$_.Oid.Value -eq '2.5.29.37'})
    if ($eku.Count -ne 1 -or '1.3.6.1.5.5.7.3.8' -notin @($eku[0].EnhancedKeyUsages.Value)) { throw 'tsa-eku' }
    Check-Chain $authority '1.3.6.1.5.5.7.3.8' $at.UtcDateTime $request.signer
    [void](Remaining 90)
    if ((Get-Item -LiteralPath $request.file).Length -ne $request.bytes -or
        (Hash-File $request.file) -cne $request.sha256) { throw 'changed' }
    @{verified=$true; role=$request.role; bytes=$request.bytes; sha256=$request.sha256;
      signer_thumbprint=$request.signer.thumbprint} | ConvertTo-Json -Compress
} catch {
    '{"verified":false}'
    exit 2
}
