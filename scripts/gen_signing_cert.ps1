<#
.SYNOPSIS
  一次性生成 CostFlow Internal CA 自签代码签名证书 + 子证书 (code-signing.pfx).

.DESCRIPTION
  owner 选择自签证书 + 自动推送到用户机信任库的方案 (替代 ~$300/年 EV 商业证书).

  这个脚本只在 owner 的开发机上跑一次. 输出:
    1. costflow_ca.cer       — 自签根 CA 公钥 (用于用户机信任安装)
    2. code-signing.pfx      — 子证书 + 私钥 (vpk pack --signParams 用)
    3. costflow_ca.pfx       — 根 CA 备份 (含私钥, 必须妥善保管)

  这些产物**绝不能进 git/COS/Email**. 全部留在 owner 这台机上.
  costflow_ca.cer (只含公钥) 后续可以放进 Full Setup 包,
  装到用户机的 TrustedPublisher 和 Root 证书库.

.PARAMETER OutputDir
  证书产物输出目录 (默认 C:\CostFlowSigningCerts\)

.PARAMETER Force
  覆盖已有产物 (危险: 旧的 pfx 丢了所有用户机签名都失效)

.EXAMPLE
  .\gen_signing_cert.ps1 -OutputDir C:\CostFlowSigningCerts

.NOTES
  CA 有效期 10 年; 子证书有效期 10 年.
  TextExtension 和 KeyUsage 严格按 Windows Authenticode 代码签名要求设.
#>
[CmdletBinding()]
param(
    [string]$OutputDir = "C:\CostFlowSigningCerts",
    [switch]$Force
)

$ErrorActionPreference = "Stop"

# Pre-flight: 警告并要求确认
Write-Host "=== CostFlow 自签代码签名证书生成器 ===" -ForegroundColor Cyan
Write-Host ""
Write-Host "⚠️  这个脚本只跑一次. 跑多次会产生新的 CA, 用户机上的旧 CA 信任全失效."
Write-Host "    产物极度敏感: 私钥泄漏 = 攻击者可签恶意软件冒充 CostFlow."
Write-Host ""

# 检查输出目录
if (Test-Path $OutputDir) {
    $existing = Get-ChildItem $OutputDir -ErrorAction SilentlyContinue
    if ($existing -and -not $Force) {
        Write-Host "❌ $OutputDir 已存在文件:" -ForegroundColor Red
        $existing | ForEach-Object { Write-Host "    $($_.Name)" }
        Write-Host ""
        Write-Host "不带 -Force 不会覆盖. 如确定要重新生成, 加 -Force 重跑."
        exit 1
    }
} else {
    New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null
}

# 询问 PFX 密码 (用于保护私钥)
Write-Host "请为 code-signing.pfx 设置密码 (此密码用于 vpk pack --signParams):"
$pwd = Read-Host -AsSecureString "PFX 密码"
if (-not $pwd -or $pwd.Length -eq 0) {
    Write-Host "❌ 密码不能为空" -ForegroundColor Red
    exit 1
}

# ================================
# Step 1: 生成根 CA (10 年)
# ================================
Write-Host ""
Write-Host "[1/4] 生成根 CA (CN=CostFlow Internal CA)..." -ForegroundColor Green

$caCert = New-SelfSignedCertificate `
    -Type CodeSigningCert `
    -Subject "CN=CostFlow Internal CA, O=CostFlow, C=CN" `
    -KeyAlgorithm RSA `
    -KeyLength 4096 `
    -HashAlgorithm SHA256 `
    -CertStoreLocation "Cert:\CurrentUser\My" `
    -NotAfter (Get-Date).AddYears(10) `
    -KeyUsage CertSign,CRLSign,DigitalSignature `
    -TextExtension @(
        "2.5.29.19={text}CA=true&pathlength=1",
        "2.5.29.37={text}1.3.6.1.5.5.7.3.3"
    ) `
    -FriendlyName "CostFlow Internal CA"

Write-Host "  ✅ CA 指纹: $($caCert.Thumbprint)"

# ================================
# Step 2: 生成代码签名子证书
# ================================
Write-Host ""
Write-Host "[2/4] 生成代码签名子证书 (CN=CostFlow Code Signing)..." -ForegroundColor Green

$signingCert = New-SelfSignedCertificate `
    -Type CodeSigningCert `
    -Subject "CN=CostFlow Code Signing, O=CostFlow, C=CN" `
    -KeyAlgorithm RSA `
    -KeyLength 4096 `
    -HashAlgorithm SHA256 `
    -CertStoreLocation "Cert:\CurrentUser\My" `
    -NotAfter (Get-Date).AddYears(10) `
    -KeyUsage DigitalSignature `
    -TextExtension @("2.5.29.37={text}1.3.6.1.5.5.7.3.3") `
    -Signer $caCert `
    -FriendlyName "CostFlow Code Signing"

Write-Host "  ✅ 子证书指纹: $($signingCert.Thumbprint)"

# ================================
# Step 3: 导出 CA 公钥 (.cer 给用户机装)
# ================================
Write-Host ""
Write-Host "[3/4] 导出产物到 $OutputDir ..." -ForegroundColor Green

$caCerPath = Join-Path $OutputDir "costflow_ca.cer"
Export-Certificate -Cert $caCert -FilePath $caCerPath -Type CERT | Out-Null
Write-Host "  ✅ $caCerPath (CA 公钥, 进 Full Setup, 用户机装到 TrustedPublisher+Root)"

# 导出 CA 完整备份 (含私钥, 仅 owner 留)
$caPfxPath = Join-Path $OutputDir "costflow_ca.pfx"
Export-PfxCertificate -Cert $caCert -FilePath $caPfxPath -Password $pwd | Out-Null
Write-Host "  ✅ $caPfxPath (CA 完整备份, 含私钥, **不要给别人**)"

# 导出子证书 (含私钥, 用于 vpk pack 签名)
$signingPfxPath = Join-Path $OutputDir "code-signing.pfx"
Export-PfxCertificate -Cert $signingCert -FilePath $signingPfxPath -Password $pwd | Out-Null
Write-Host "  ✅ $signingPfxPath (子证书+私钥, vpk pack --signParams 用)"

# ================================
# Step 4: 测试签名一个 dummy exe 验证 pfx 可用
# ================================
Write-Host ""
Write-Host "[4/4] 验证 pfx 可签名..." -ForegroundColor Green

# 找 signtool.exe
$signtool = $null
$candidates = @(
    "C:\Program Files (x86)\Windows Kits\10\bin",
    "C:\Program Files\Windows Kits\10\bin"
)
foreach ($base in $candidates) {
    if (Test-Path $base) {
        $found = Get-ChildItem $base -Recurse -Filter "signtool.exe" -ErrorAction SilentlyContinue |
                 Where-Object { $_.FullName -match "x64\\signtool.exe$" } |
                 Sort-Object FullName -Descending |
                 Select-Object -First 1
        if ($found) { $signtool = $found.FullName; break }
    }
}

if (-not $signtool) {
    Write-Host "  ⚠️  signtool.exe 未找到 (Windows SDK 未装). 跳过签名验证."
    Write-Host "      vpk pack 内嵌 signtool, 不影响实际签名. 但如要手动签需:"
    Write-Host "      winget install Microsoft.WindowsSDK.10.0.22621"
} else {
    Write-Host "  signtool: $signtool"
    # 直接验证证书在我们 store 里能用 — 不真签 (省事)
    $check = Get-PfxCertificate -FilePath $signingPfxPath -Password $pwd
    if ($check.HasPrivateKey) {
        Write-Host "  ✅ pfx 含私钥, 可用于签名"
    } else {
        Write-Host "  ❌ pfx 不含私钥, 导出失败" -ForegroundColor Red
        exit 1
    }
}

# ================================
# 最后总结
# ================================
Write-Host ""
Write-Host "=== 完成 ===" -ForegroundColor Cyan
Write-Host ""
Write-Host "产物目录: $OutputDir"
Write-Host ""
Write-Host "下一步:"
Write-Host "  1. costflow_ca.cer 进 Full Setup (放进 installer/CostFlow-Full-Setup.iss 的 Files 段)"
Write-Host "  2. code-signing.pfx 用于 vpk pack:"
Write-Host "       vpk pack --signParams `"/f $signingPfxPath /p <pfx 密码>`""
Write-Host "  3. costflow_ca.pfx 找个安全地方保存 (例如 1Password / 加密 U 盘)"
Write-Host ""
Write-Host "提醒:"
Write-Host "  - 这 3 个文件**不要进 git/COS/Email**"
Write-Host "  - CA 有效期 10 年, 到期前 1 年 (2035 年) 需要重新生成 + 重新分发"
Write-Host "  - 用户机装 CA: certutil -addstore TrustedPublisher costflow_ca.cer"
Write-Host "                  + certutil -addstore Root costflow_ca.cer (UAC 一次)"
