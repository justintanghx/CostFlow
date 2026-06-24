# Velopack POC (M1)

CostFlow 迁移到 Velopack 框架的 M1 概念验证 (POC) 工作区.

## 目标

在 owner 一台机上验证以下流程**全程通畅**, 才进 M2 改 CostFlow 真代码:

1. ✅ PyInstaller 打 hello-world Python app
2. ✅ vpk pack 出签名的 nupkg + Update.exe + Setup.exe
3. ✅ Inno Setup 把 Velopack Setup + 假 bundles + CA + InstallCert 打成 Full Setup
4. ✅ Full Setup 双击 → CA 装好 → bundles 解压 → Velopack 装代码 → 启动 (1 次完整流程)
5. ✅ 自签 CA 装好后 UAC 显 "Verified publisher: CostFlow Internal CA"
6. ✅ bump 版本号重新打包后, app 内 "检查更新" 能查到新版
7. ✅ "下载 + 应用更新" 真重启到新版本

## 前置工具

`build_poc.ps1` 跑前确保已装:

| 工具 | 安装 |
|------|------|
| Python 3.10+ | 已有 |
| PyInstaller | `pip install pyinstaller` |
| .NET 8 SDK | `winget install Microsoft.DotNet.SDK.8` |
| vpk CLI | `dotnet tool install -g vpk` |
| Inno Setup 6 | `winget install JRSoftware.InnoSetup` 已装在 `%LOCALAPPDATA%\Programs\Inno Setup 6\` |

## 一次性: 生成自签 CA

```powershell
cd <repo root>
.\scripts\gen_signing_cert.ps1 -OutputDir C:\CostFlowSigningCerts
# 设密码, 等几秒, 产物到 C:\CostFlowSigningCerts\
#   costflow_ca.cer       公钥 (进 Full Setup)
#   code-signing.pfx      子证书+私钥 (vpk pack 用)
#   costflow_ca.pfx       CA 完整备份 (含私钥, 安全保管)
```

## 跑 POC 构建

```powershell
cd velopack_poc
.\build_poc.ps1 -Version 0.0.1 `
    -PfxPath C:\CostFlowSigningCerts\code-signing.pfx `
    -PfxPassword <密码> `
    -CertCerPath C:\CostFlowSigningCerts\costflow_ca.cer
```

产物:
- `dist/HelloWorld/` — PyInstaller 打包结果
- `release_out/HelloWorld-Setup.exe` + `*.nupkg` + `RELEASES` — Velopack 标准产物
- `dist_full/` — Full Setup 引导器内嵌素材
- `Output/HelloWorld-Full-Setup-0.0.1.exe` — 给"新用户"的离线安装包

## 验证流程

### Test 1: Full Setup 在干净环境装
1. 拿一台从没装过的 Win 机 (虚拟机或第二个 Win 账户都行)
2. 双击 `HelloWorld-Full-Setup-0.0.1.exe`
3. 看 SmartScreen 警告 (首次必经) → 点 "更多信息" → "仍要运行"
4. UAC 弹 → 点 "是"
5. 看 PowerShell 跑 `InstallCert.ps1` (静默, 安装 CA)
6. bundles 解到 `%APPDATA%\HelloWorld\bundles\`
7. Velopack 装代码到 `%LOCALAPPDATA%\HelloWorld\current\`
8. HelloWorld 窗口出现, 标题 "Hello Velopack — v0.0.1"

### Test 2: Velopack 签名后的进程显 "Verified publisher"
1. 装完后右键 `%LOCALAPPDATA%\HelloWorld\current\HelloWorld.exe` → 属性
2. 数字签名标签 → 列表有 "CostFlow Code Signing"
3. 双击签名条目 → "证书路径" → 链是 "CostFlow Internal CA" → "CostFlow Code Signing"
4. 链验证 OK 即说明 CA 已装好

### Test 3: in-app 自动更新
1. 起本地 HTTP server 模拟 manifest URL:
   ```powershell
   cd velopack_poc\release_out
   python -m http.server 8000
   ```
2. 改 `hello_world.py` 里 `VERSION = "0.0.2"`
3. 重跑 `build_poc.ps1 -Version 0.0.2 ...`
4. 把新的 `release_out\*` 覆盖到 HTTP server 的目录
5. 点 HelloWorld 里 "检查更新" → 看是否说有新版 0.0.2
6. 点 "下载 + 应用更新" → 看 Velopack 是否真升到 0.0.2
7. boot.log 应有一行 `ver=0.0.2`

### Test 4: UAC 安装更新无警告
- 第一次装 Full Setup (Test 1) UAC 显 "未知发布者" (CA 还没装)
- Test 3 升级时 UAC 不应再弹 (Velopack 自更新不需要 admin)
- 即便弹也应显 "Verified publisher: CostFlow Internal CA"

## 失败模式 (M1 必须钉死)

| 现象 | 真因 | 修法 |
|------|------|------|
| Full Setup 装 CA 失败 (UAC 不弹) | Inno Setup PrivilegesRequired 设置错 | 检查 FullSetup.iss [Setup] 段 |
| Velopack Setup 启动 SmartScreen 拦 | CA 没装好 / pfx 没签 / 时间戳错 | 看 EventLog Application 找 SmartScreen 日志 |
| Update.exe --check 找不到新版 | RELEASES 文件没在 URL 根目录 / 防火墙 / 中文路径 | curl URL/RELEASES 看到底返什么 |
| in-app 更新后启动崩 | bootloader 加载新 _internal 不兼容 | 看 %APPDATA%\HelloWorld\boot.log |
| 中文用户名机 Full Setup 死 | Inno Setup ANSI vs Unicode 路径 | iss 文件用 UTF-8 + Inno 6 默认 Unicode |

## M1 退出标准

- [ ] Test 1 在干净 Win 机上 100% 装好
- [ ] Test 2 UAC 显 "Verified publisher: CostFlow Internal CA"
- [ ] Test 3 in-app 0.0.1 → 0.0.2 升级一次成功
- [ ] Test 4 升级过程无 SmartScreen / UAC 警告 (CA 已装好后)
- [ ] 写完 `docs/VELOPACK_CLI.md` 记 vpk 与 Update.exe CLI 实测结论

全过才进 M2.
