<#
.SYNOPSIS
  Install the CostFlow signing CA into LocalMachine certificate stores.

.DESCRIPTION
  The Full Setup bootstrapper runs this script elevated. It must be compatible
  with Windows PowerShell 5.1 on clean machines, so keep runtime output ASCII
  and write an explicit log file for remote diagnostics.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)]
    [string]$CertPath,

    [string]$LogPath = ""
)

$ErrorActionPreference = "Stop"
$script:LogPath = $LogPath

function Write-InstallLog {
    param([string]$Message)
    $line = "{0} {1}" -f (Get-Date).ToString("o"), $Message
    Write-Host $line
    if ($script:LogPath) {
        Add-Content -LiteralPath $script:LogPath -Value $line -Encoding UTF8
    }
}

function Fail-Install {
    param(
        [int]$ExitCode,
        [string]$Message
    )
    Write-InstallLog "ERROR: $Message"
    exit $ExitCode
}

try {
    if ($script:LogPath) {
        $parent = Split-Path -Parent $script:LogPath
        if ($parent) {
            New-Item -ItemType Directory -Force -Path $parent | Out-Null
        }
        Set-Content -LiteralPath $script:LogPath -Value "" -Encoding UTF8
    }

    Write-InstallLog "=== CostFlow CA install start ==="
    Write-InstallLog "PowerShellVersion=$($PSVersionTable.PSVersion)"
    Write-InstallLog "CertPath=$CertPath"

    if (-not (Test-Path -LiteralPath $CertPath)) {
        Fail-Install 1 "Certificate file does not exist: $CertPath"
    }

    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    $isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    Write-InstallLog "IsAdministrator=$isAdmin"

    if (-not $isAdmin) {
        Fail-Install 1 "Administrator privileges are required."
    }

    function Add-CertificateToStore {
        param(
            [string]$StoreName,
            [int]$FailureExitCode
        )
        Write-InstallLog "Adding certificate to LocalMachine\\$StoreName"
        $output = & certutil.exe -addstore -f $StoreName $CertPath 2>&1
        foreach ($line in $output) {
            Write-InstallLog ("certutil: " + $line.ToString())
        }
        if ($LASTEXITCODE -ne 0) {
            Fail-Install $FailureExitCode "certutil failed for $StoreName with rc=$LASTEXITCODE"
        }
    }

    Add-CertificateToStore -StoreName "TrustedPublisher" -FailureExitCode 2
    Add-CertificateToStore -StoreName "Root" -FailureExitCode 3

    Write-InstallLog "=== CostFlow CA install complete ==="
    exit 0
} catch {
    Write-InstallLog ("UNHANDLED: " + $_.Exception.Message)
    exit 1
}
