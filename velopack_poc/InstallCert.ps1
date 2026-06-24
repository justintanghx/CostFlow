<#
.SYNOPSIS
  把 CostFlow 自签 CA 公钥装到用户机的 TrustedPublisher + Root 证书库.

.DESCRIPTION
  Full Setup 引导器跑这个脚本 (admin 模式), 让用户机一次性信任 CostFlow CA.
  后续所有 Velopack 自动更新签名验证就静默通过.

.PARAMETER CertPath
  costflow_ca.cer 路径 (Full Setup 解到 {tmp} 后传过来)

.NOTES
  必须 admin 跑. Inno Setup 引导器配 PrivilegesRequired=admin 保证.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)]
    [string]$CertPath
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $CertPath)) {
    Write-Error "证书文件不存在: $CertPath"
    exit 1
}

# 检查是否已 admin
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin) {
    Write-Error "需要 Administrator 权限. 请通过 admin Inno Setup 引导器调用."
    exit 1
}

Write-Host "=== Installing CostFlow CA certificate ===" -ForegroundColor Cyan
Write-Host "Cert file: $CertPath"
Write-Host ""

# 装到 LocalMachine\TrustedPublisher
# 这让 SmartScreen 和 UAC 在看到该 CA 签的子证书签名的 exe 时显 "Verified publisher: CostFlow Internal CA"
Write-Host "[1/2] Adding to LocalMachine\TrustedPublisher..." -ForegroundColor Green
try {
    $cert = Import-Certificate -FilePath $CertPath -CertStoreLocation Cert:\LocalMachine\TrustedPublisher
    Write-Host "  ✅ Imported: $($cert.Subject) (Thumbprint $($cert.Thumbprint))"
} catch {
    Write-Error "Failed to import to TrustedPublisher: $_"
    exit 2
}

# 装到 LocalMachine\Root (自签 CA 必须装到 Root 才能链验证通过)
Write-Host "[2/2] Adding to LocalMachine\Root..." -ForegroundColor Green
try {
    $cert = Import-Certificate -FilePath $CertPath -CertStoreLocation Cert:\LocalMachine\Root
    Write-Host "  ✅ Imported: $($cert.Subject) (Thumbprint $($cert.Thumbprint))"
} catch {
    Write-Error "Failed to import to Root: $_"
    exit 3
}

Write-Host ""
Write-Host "=== CA install complete ===" -ForegroundColor Cyan
Write-Host "All future signed updates will show 'Verified publisher' without warning."
exit 0
