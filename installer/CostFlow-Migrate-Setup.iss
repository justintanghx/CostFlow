; CostFlow 精简迁移包 (老 Inno 用户专用) — 不内嵌 1.1GB 大文件, 改为从老 Inno 目录就地复制。
;
; 与 Full Setup 的区别:
;   - Full Setup (新用户): 内嵌 bundles.7z(翻译模型+Ollama ~1.1GB), ~1.3GB, 离线可装。
;   - Migrate Setup (老用户): 老机已有这些大文件(在老 Inno 安装目录), 卸载前先就地复制到
;     %APPDATA%\CostFlow\bundles, 所以本包**只含代码**(~250MB), 下载省 ~1GB。
;
; 流程: 复制老 Inno 的 translation_model+ollama_runtime → %APPDATA%\CostFlow\bundles
;       → 卸老 Inno → 装 CA → 装 Velopack 代码 → 启动。数据(%APPDATA%\CostFlow)全程不动。
; 若机上无老 Inno / 无大文件: 复制步跳过, app 翻译走云端兜底(不致命)。

#ifndef MyAppVersion
  #define MyAppVersion "2.1.17"
#endif
#ifndef OutputDir
  #define OutputDir "release_out"
#endif

#define MyAppName "CostFlow"
#define MyAppPublisher "汤怀鑫·Cost工作室"
#define MyAppCopyright "Copyright (C) 2026 汤怀鑫·Cost工作室. 保留所有权利。"

[Setup]
AppId={{A4E8B2F1-9C3D-4A5E-8F1B-2C3D4E5F6A7B}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={tmp}\CostFlowMigrateSetup
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
OutputDir={#OutputDir}
OutputBaseFilename=CostFlow-Migrate-Setup-{#MyAppVersion}
; ★署名: 安装器 exe 文件属性显示创作者/公司/版权 (汤怀鑫·Cost工作室)
VersionInfoCompany={#MyAppPublisher}
VersionInfoCopyright={#MyAppCopyright}
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
VersionInfoVersion={#MyAppVersion}
VersionInfoDescription=CostFlow Migrate Setup
Compression=lzma2/ultra
SolidCompression=yes
WizardStyle=modern
SetupLogging=yes
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName={#MyAppName} Migrate Bootstrap

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
; ★不含 bundles.7z — 大文件从老 Inno 目录就地复制。
Source: "..\dist_full\costflow_ca.cer"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "..\dist_full\InstallCert.ps1"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "..\dist_full\CostFlow-Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Run]
; ★装到哪就从哪启动(老用户=老 Inno 原位置)。用 {code:GetLaunchPath} 取运行期决定的目标目录。
Filename: "{code:GetLaunchPath}"; \
    Description: "启动 CostFlow"; \
    Flags: postinstall nowait skipifdoesntexist

[Code]
const
  OLD_INNO_KEY = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{8F3C2A14-9B7E-4D2A-AE6F-1A2B3C4D5E6F}_is1';

var
  TargetDir: String;  // ★Velopack 安装目标: 老用户=老 Inno 原确切路径; 无老 Inno → 兜底 %LOCALAPPDATA%\CostFlow

function StripQuotes(S: String): String;
begin
  Result := S;
  if (Length(Result) >= 2) and (Result[1] = '"') then
    Result := Copy(Result, 2, Length(Result) - 1);
  if (Length(Result) >= 1) and (Result[Length(Result)] = '"') then
    Result := Copy(Result, 1, Length(Result) - 1);
end;

function RegReadOldInno(ValueName: String): String;
var
  s: String;
begin
  Result := '';
  if RegQueryStringValue(HKCU, OLD_INNO_KEY, ValueName, s) then
    Result := StripQuotes(s)
  else if RegQueryStringValue(HKLM, OLD_INNO_KEY, ValueName, s) then
    Result := StripQuotes(s)
  else if RegQueryStringValue(HKLM32, OLD_INNO_KEY, ValueName, s) then
    Result := StripQuotes(s);
end;

// ★决定 Velopack 安装目标: 老 Inno 装哪就装哪(读注册表 InstallLocation, 确切原路径, 一字不改);
//   无老 Inno(纯新装走 Full Setup, 不该到这) → 兜底默认 %LOCALAPPDATA%\CostFlow。
function ResolveTargetDir(): String;
var
  loc: String;
begin
  loc := RegReadOldInno('InstallLocation');
  if loc <> '' then begin
    if (Length(loc) >= 1) and (loc[Length(loc)] = '\') then
      loc := Copy(loc, 1, Length(loc) - 1);
    Result := loc;
  end else
    Result := ExpandConstant('{localappdata}\CostFlow');
end;

// [Run] 启动路径: 装到哪就从哪启动(根 stub CostFlow.exe = Velopack 稳定入口, 自动解析 current\)。
function GetLaunchPath(Param: String): String;
begin
  if TargetDir = '' then
    TargetDir := ResolveTargetDir();
  Result := TargetDir + '\CostFlow.exe';
end;

// ★把目标目录写权限一次性授给当前用户(内置 Users 组 SID S-1-5-32-545, 跨语言), 让之后
//   Velopack 每用户 Update.exe 以普通权限就地换码、自动更新静默不弹 UAC。迁移安装器本就提权
//   (卸老 Inno + 装 CA), 此刻顺手改 ACL = 一次提权换来后续永久静默更新(同 Chrome 等大厂做法)。
procedure GrantUserWriteAccess(dir: String);
var
  ec: Integer;
begin
  if dir = '' then exit;
  Exec(ExpandConstant('{cmd}'),
    '/c icacls "' + dir + '" /grant "*S-1-5-32-545:(OI)(CI)M" /T /C /Q',
    '', SW_HIDE, ewWaitUntilTerminated, ec);
end;

procedure RunOrAbort(Cmd, Params, StepName: String);
var
  rc: Integer;
begin
  if not Exec(Cmd, Params, '', SW_HIDE, ewWaitUntilTerminated, rc) then begin
    Log('Install step could not start: ' + StepName);
    if not WizardSilent then
      MsgBox('安装步骤无法启动: ' + StepName + #13#10#13#10 +
             '请关闭杀毒软件后重试, 或联系管理员。安装已中止。', mbCriticalError, MB_OK);
    Abort;
  end;
  if rc <> 0 then begin
    Log('Install step failed: ' + StepName + ' rc=' + IntToStr(rc));
    if not WizardSilent then
      MsgBox('安装步骤失败: ' + StepName + ' (错误码 ' + IntToStr(rc) + ')' + #13#10#13#10 +
             '为避免装出不可用的版本, 安装已中止。请重试或联系管理员。', mbCriticalError, MB_OK);
    Abort;
  end;
end;

// ★精简包核心: 卸老 Inno 前, 把它目录里的大文件就地复制到 %APPDATA%\CostFlow\bundles
//   (避免重下 1.1GB)。best-effort: 没老 Inno / 没大文件 → 跳过, app 翻译走云端兜底, 不致命。
procedure CopyLocalBundles();
var
  loc, dst, rc: String;
  ec: Integer;
begin
  loc := RegReadOldInno('InstallLocation');
  if loc = '' then
    exit;  // 无老 Inno → 无本地大文件可复用
  if Copy(loc, Length(loc), 1) <> '\' then
    loc := loc + '\';
  dst := ExpandConstant('{userappdata}\CostFlow\bundles');
  ForceDirectories(dst);
  // robocopy 复制(/E 含子目录); translation_model 内含 MODELS.json, app 据此识别。
  if DirExists(loc + 'translation_model') then
    Exec(ExpandConstant('{cmd}'),
      '/c robocopy "' + loc + 'translation_model" "' + dst + '\translation_model" /E /NFL /NDL /NJH /NJS /R:1 /W:1',
      '', SW_HIDE, ewWaitUntilTerminated, ec);
  if DirExists(loc + 'ollama_runtime') then
    Exec(ExpandConstant('{cmd}'),
      '/c robocopy "' + loc + 'ollama_runtime" "' + dst + '\ollama_runtime" /E /NFL /NDL /NJH /NJS /R:1 /W:1',
      '', SW_HIDE, ewWaitUntilTerminated, ec);
end;

procedure InstallCA();
begin
  RunOrAbort('powershell.exe',
    '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\InstallCert.ps1') +
    '" "' + ExpandConstant('{tmp}\costflow_ca.cer') +
    '" "' + ExpandConstant('{userappdata}\CostFlow\install-cert.log') + '"',
    '安装 CostFlow CA 证书');
end;

procedure InstallVelopack();
begin
  // ★装到确切目标目录(老用户=老 Inno 原位置, 一字不改)。--installto 是 Velopack 官方标志。
  RunOrAbort(ExpandConstant('{tmp}\CostFlow-Setup.exe'),
    '--silent --installto "' + TargetDir + '"', '安装 CostFlow 程序 (Velopack)');
end;

procedure WriteMigrationMarker();
begin
  SaveStringToFile(ExpandConstant('{userappdata}\CostFlow\inno_migrated.marker'),
    'migrated to velopack {#MyAppVersion} (slim)' + #13#10, False);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  unins: String;
  rc: Integer;
begin
  if CurStep = ssInstall then begin
    // ★先定下安装目标(必须在卸载老 Inno、注册表键被删之前读 InstallLocation)。
    TargetDir := ResolveTargetDir();
    // ★先就地复制大文件(趁老 Inno 目录还在), 再卸老 Inno。
    CopyLocalBundles();
    unins := RegReadOldInno('UninstallString');
    if (unins <> '') and FileExists(unins) then begin
      Exec(unins, '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE, ewWaitUntilTerminated, rc);
      Sleep(3000);
    end;
  end
  else if CurStep = ssPostInstall then begin
    // 只装 CA + Velopack 代码(大文件已就地复制, 无需解压/下载)。每步检 rc, 失败中止。
    InstallCA();
    InstallVelopack();                // ★装到 TargetDir(老用户=老 Inno 原确切路径)
    GrantUserWriteAccess(TargetDir);  // ★授写权限 → 之后 Velopack 自动更新静默不弹 UAC
    WriteMigrationMarker();
  end;
end;

function InitializeSetup(): Boolean;
begin
  // 精简迁移: 自动复制本地大文件 + 卸老 Inno + 装 CA/Velopack, 全程一键。
  Result := True;
end;
