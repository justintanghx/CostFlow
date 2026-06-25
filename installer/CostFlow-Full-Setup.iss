; CostFlow Full Setup — 新用户离线安装包 (Inno Setup 包装 Velopack)
;
; 流程:
;   1. SmartScreen 警告 (首次必经, 即便签名了 Microsoft 信誉库也认不出新 publisher)
;   2. UAC 提升 (装 CA 到 LocalMachine 需要 admin)
;   3. 跑 InstallCert.ps1: 装 CostFlow Internal CA 到 TrustedPublisher + Root
;   4. 解压 bundles.7z 到 %APPDATA%\CostFlow\bundles\ (translation_model + ollama_runtime)
;   5. 调内嵌的 CostFlow-Setup.exe (Velopack 标准产物) 静默装代码
;   6. 启动 CostFlow
;
; 重建条件:
;   - bundles 内容变 (新翻译模型 / Ollama 升级)
;   - 自签 CA 重新生成 (10 年才一次)
;   - Velopack Setup 自身有大变化
;   一般 1-3 个月一次. 平时 release 走 Velopack 增量.

#ifndef MyAppVersion
  #define MyAppVersion "2.1.16"
#endif
#ifndef OutputDir
  #define OutputDir "release_out"
#endif

#define MyAppName "CostFlow"
#define MyAppPublisher "CostFlow Internal"
#define MyAppExeName "CostFlow.exe"

[Setup]
; 固定 AppId 让升级走对路径 (Inno Setup 卸载条目 key)
AppId={{A4E8B2F1-9C3D-4A5E-8F1B-2C3D4E5F6A7B}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
; 这是引导器, 不在正式安装目录留东西, 临时解到 tmp 跑完就清掉
DefaultDirName={tmp}\CostFlowFullSetup
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
OutputDir={#OutputDir}
OutputBaseFilename=CostFlow-Full-Setup-{#MyAppVersion}
; LZMA2/ultra 极限压缩 — Full Setup 越小越好
Compression=lzma2/ultra
SolidCompression=yes
WizardStyle=modern
SetupLogging=yes
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName={#MyAppName} Full Setup Bootstrap

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "chinese"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Files]
; Build 时通过 scripts/build_full_setup.py 把这些都拷到 ../dist_full/
Source: "..\dist_full\costflow_ca.cer"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "..\dist_full\InstallCert.ps1"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "..\dist_full\bundles.7z"; DestDir: "{tmp}"; Flags: deleteafterinstall ignoreversion
Source: "..\dist_full\CostFlow-Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Run]
; Step 1: 装 CA 到 TrustedPublisher + Root (admin 必需)
Filename: "powershell.exe"; \
    Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{tmp}\InstallCert.ps1"" ""{tmp}\costflow_ca.cer"""; \
    StatusMsg: "正在安装 CostFlow CA 证书 (一次性)..."; \
    Flags: runhidden waituntilterminated

; Step 2: 解压 bundles.7z 到 %APPDATA%\CostFlow\bundles\
; 用 PowerShell Expand-7zArchive 或 tar 兜底
; Inno Setup 没自带 7z, 改用 tar (Win10 1803+ 内置) 处理 .tar.gz / .tar 也能解 7z 格式吗?
; 不能. 改用 PowerShell + 调用 Windows builtin tar 处理 tar 包.
; build_full_setup.py 若没装 7z 会用 tar 替代 (重命名为 .7z), 这里用 tar 解.
Filename: "{cmd}"; \
    Parameters: "/c if not exist ""{userappdata}\CostFlow\bundles"" md ""{userappdata}\CostFlow\bundles"" && tar -xf ""{tmp}\bundles.7z"" -C ""{userappdata}\CostFlow\bundles"""; \
    StatusMsg: "正在解压翻译模型和 Ollama 引擎 (约 1.1GB, 2-3 分钟)..."; \
    Flags: runhidden waituntilterminated

; Step 3: 调 Velopack Setup.exe 静默装代码到 %LOCALAPPDATA%\CostFlow\
Filename: "{tmp}\CostFlow-Setup.exe"; \
    Parameters: "--silent"; \
    StatusMsg: "正在安装 CostFlow 代码 (Velopack)..."; \
    Flags: waituntilterminated

; Step 4: 启动 CostFlow — 用根 stub (Velopack 稳定入口, 自动解析到 current\; 避免直接指
; current\CostFlow.exe 在换版本后链接失效的坑)。
Filename: "{localappdata}\CostFlow\CostFlow.exe"; \
    Description: "Launch CostFlow"; \
    Flags: postinstall nowait

[Code]
// 老 Inno CostFlow_X 的卸载注册表键 (AppId 固定; 见旧 CostFlow.iss + 真机注册表确认)。
const
  OLD_INNO_KEY = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{8F3C2A14-9B7E-4D2A-AE6F-1A2B3C4D5E6F}_is1';

function StripQuotes(S: String): String;
begin
  Result := S;
  if (Length(Result) >= 2) and (Result[1] = '"') then
    Result := Copy(Result, 2, Length(Result) - 1);
  if (Length(Result) >= 1) and (Result[Length(Result)] = '"') then
    Result := Copy(Result, 1, Length(Result) - 1);
end;

// 找老 Inno CostFlow_X 的卸载器路径 (per-user HKCU 优先, 兜底 per-machine HKLM 64/32)。
function GetOldInnoUninstaller(): String;
var
  s: String;
begin
  Result := '';
  if RegQueryStringValue(HKCU, OLD_INNO_KEY, 'UninstallString', s) then
    Result := StripQuotes(s)
  else if RegQueryStringValue(HKLM, OLD_INNO_KEY, 'UninstallString', s) then
    Result := StripQuotes(s)
  else if RegQueryStringValue(HKLM32, OLD_INNO_KEY, 'UninstallString', s) then
    Result := StripQuotes(s);
end;

// 装新版前自动静默卸载老 Inno CostFlow_X → 用户机上只剩一个 CostFlow(Velopack)。
// ★安全: 老 CostFlow.iss 无 [UninstallDelete], 数据在 %APPDATA%\CostFlow 与安装目录分家,
//   卸载只删 D:\...\CostFlow 程序文件, 绝不碰数据; Velopack 读同一个 %APPDATA% → 数据无缝延续。
procedure CurStepChanged(CurStep: TSetupStep);
var
  unins: String;
  rc: Integer;
begin
  if CurStep <> ssInstall then
    exit;
  unins := GetOldInnoUninstaller();
  if (unins = '') or (not FileExists(unins)) then
    exit;  // 没老 Inno (新用户) → 跳过, 直接装
  // Inno 卸载器静默参数; 尽力等它结束。
  Exec(unins, '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '',
       SW_HIDE, ewWaitUntilTerminated, rc);
  // 老卸载器会复制自身到 temp 异步收尾, 留点时间清掉旧程序目录(不影响新装, 目录不同)。
  Sleep(3000);
end;

function InitializeSetup(): Boolean;
begin
  // 不再弹"请手动卸载"提示 — 安装时自动静默卸载老 Inno (见 CurStepChanged)。
  // owner 要求: 不允许用户机存在两个 CostFlow + 全程一键。
  Result := True;
end;
