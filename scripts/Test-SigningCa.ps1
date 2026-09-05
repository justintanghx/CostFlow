[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$CaCerPath,
    [string]$SignerThumbprint = "",
    [string]$SignedFilePath = "",
    [string]$SignerCerPath = ""
)

$ErrorActionPreference = "Stop"

try {
    Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1')
    Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1')
    if ($SignedFilePath -and $SignerCerPath) {
        throw "Select either a signed file or a public signer certificate."
    }
    $thumbprint = ($SignerThumbprint -replace '\s', '').ToUpperInvariant()
    if ($thumbprint -and $thumbprint -notmatch '^[0-9A-F]{40}$') {
        throw "Signer thumbprint must contain 40 hexadecimal characters."
    }
    $caPath = (Resolve-Path -LiteralPath $CaCerPath).Path
    $ca = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($caPath)
    $authenticodeStatus = $null
    if ($SignedFilePath) {
        $signature = Get-AuthenticodeSignature -LiteralPath $SignedFilePath
        $authenticodeStatus = [string]$signature.Status
        if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate) {
            throw "Input installer Authenticode must be Valid."
        }
        $signer = $signature.SignerCertificate
    } elseif ($SignerCerPath) {
        $signerPath = (Resolve-Path -LiteralPath $SignerCerPath).Path
        $signer = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($signerPath)
    } elseif ($thumbprint) {
        $signer = Get-Item -LiteralPath "Cert:\CurrentUser\My\$thumbprint"
    } else {
        throw "A signer certificate or signed installer is required."
    }
    if ($thumbprint -and $signer.Thumbprint -ne $thumbprint) {
        throw "Input installer signer differs from the selected release signer."
    }
    $constraints = @($ca.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.19' })
    if ($constraints.Count -ne 1 -or -not $constraints[0].CertificateAuthority) {
        throw "Bundled certificate must be a root CA."
    }
    if ($ca.Subject -ne $ca.Issuer -or $ca.Thumbprint -eq $signer.Thumbprint) {
        throw "Bundled certificate must be a distinct self-issued root CA."
    }
    $chain = New-Object System.Security.Cryptography.X509Certificates.X509Chain
    try {
        $null = $chain.ChainPolicy.ExtraStore.Add($ca)
        $null = $chain.ChainPolicy.ApplicationPolicy.Add((New-Object System.Security.Cryptography.Oid('1.3.6.1.5.5.7.3.3')))
        # This check establishes the cryptographic CA binding without changing
        # machine trust. Normal Authenticode verification remains mandatory for
        # every signed file; this is not a replacement trust/revocation check.
        $chain.ChainPolicy.VerificationFlags = 'AllowUnknownCertificateAuthority'
        $chain.ChainPolicy.RevocationMode = 'NoCheck'
        if (-not $chain.Build($signer) -or $chain.ChainElements.Count -lt 2) {
            throw "Release signer does not have a valid code-signing certificate chain."
        }
        $root = $chain.ChainElements[$chain.ChainElements.Count - 1].Certificate
        if ($root.Thumbprint -ne $ca.Thumbprint) {
            throw "Bundled CA does not match the release signer certificate chain."
        }
        [ordered]@{
            ready = $true
            signer_thumbprint = $signer.Thumbprint
            ca_thumbprint = $ca.Thumbprint
            ca_sha256 = (Get-FileHash -LiteralPath $caPath -Algorithm SHA256).Hash.ToLowerInvariant()
            authenticode_status = $authenticodeStatus
            machine_trust_changed = $false
        } | ConvertTo-Json -Compress
    } finally {
        $chain.Dispose()
    }
} catch {
    Write-Error -Message $_.Exception.Message -ErrorAction Continue
    exit 2
}
