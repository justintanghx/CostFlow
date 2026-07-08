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
  #define MyAppVersion "2.1.17"
#endif
#ifndef OutputDir
  #define OutputDir "release_out"
#endif

#define MyAppName "CostFlow"
#define MyAppPublisher "汤怀鑫·Cost工作室"
#define MyAppCopyright "Copyright (C) 2026 汤怀鑫·Cost工作室. 保留所有权利。"
#define MyAppExeName "CostFlow.exe"

[Setup]
; 固定 AppId 让升级走对路径 (Inno Setup 卸载条目 key)
AppId={{A4E8B2F1-9C3D-4A5E-8F1B-2C3D4E5F6A7B}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
; ★新用户可自选安装位置(还原老 Inno 体验): 默认 %LOCALAPPDATA%\CostFlow, 向导可改盘/改文件夹,
;   选的路径 = {app}, 传给 Velopack Setup.exe 的 --installto。引导器本身 [Files] 全解到 {tmp},
;   不往 {app} 留东西(Uninstallable=no 避免在选的目录里产 unins000.exe 污染 Velopack 结构)。
DefaultDirName={localappdata}\CostFlow
DisableProgramGroupPage=yes
DisableDirPage=no
DirExistsWarning=no
Uninstallable=no
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
OutputDir={#OutputDir}
OutputBaseFilename=CostFlow-Full-Setup-{#MyAppVersion}
; ★署名: 安装器 exe 文件属性"详细信息"页显示创作者/公司/版权 (汤怀鑫·Cost工作室)
VersionInfoCompany={#MyAppPublisher}
VersionInfoCopyright={#MyAppCopyright}
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
VersionInfoVersion={#MyAppVersion}
VersionInfoDescription=CostFlow Setup
; LZMA2/ultra 极限压缩 — Full Setup 越小越好
Compression=lzma2/ultra
SolidCompression=yes
WizardStyle=modern
SetupLogging=yes
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName={#MyAppName} Full Setup Bootstrap

[Languages]
; 只用英文 — 本机 Inno 不带 ChineseSimplified.isl, 且 Full Setup 几乎全静默(runhidden),
; 向导界面极少, 英文可接受。装好的 CostFlow app 本身仍是中文。
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
; Build 时通过 scripts/build_full_setup.py 把这些都拷到 ../dist_full/
Source: "..\dist_full\costflow_ca.cer"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "..\dist_full\InstallCert.ps1"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "..\dist_full\bundles.7z"; DestDir: "{tmp}"; Flags: deleteafterinstall ignoreversion
Source: "..\dist_full\CostFlow-Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Run]
; ★只保留"启动" — CA/bundles/Velopack 装码全挪到 [Code] CurStepChanged(ssPostInstall),
; 每步检 rc + 失败中止。原因(验证揪出): 老 [Run] runhidden 忽略退出码, CA 装失败会被静默吞
; → 装出"无证书的 Velopack" → 以后所有更新永久验签失败(正是要根治的"更新不动"那类)。
; 启动用根 stub (Velopack 稳定入口, 自动解析到 current\; 避免直接指 current\CostFlow.exe 换版本后失效)。
Filename: "{app}\CostFlow.exe"; \
    Description: "启动 CostFlow"; \
    Flags: postinstall nowait skipifdoesntexist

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

// 跑一步外部命令, 失败(无法启动 或 退出码<>0)即弹错并中止整个安装(绝不留半成品)。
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

// 装 CA 公钥到 LocalMachine\TrustedPublisher+Root。★必须检 rc: CA 没装 → Velopack 验签
// 永久失败 → 更新静默死。InstallCert.ps1 失败返 1/2/3, 这里中止安装。
procedure InstallCA();
begin
  RunOrAbort('powershell.exe',
    '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\InstallCert.ps1') +
    '" "' + ExpandConstant('{tmp}\costflow_ca.cer') +
    '" "' + ExpandConstant('{userappdata}\CostFlow\install-cert.log') + '"',
    '安装 CostFlow CA 证书');
end;

// 停掉可能占用 bundles 的旧进程。Full Setup 本身是安装/修复动作, 如果旧 CostFlow 或内置
// Ollama 还在跑, Windows 可能无法删除/替换 %APPDATA%\CostFlow\bundles。
procedure StopCostFlowRuntime();
var
  rc: Integer;
begin
  Exec(ExpandConstant('{cmd}'), '/c taskkill /IM CostFlow.exe /F /T >nul 2>nul',
    '', SW_HIDE, ewWaitUntilTerminated, rc);
  Exec(ExpandConstant('{cmd}'), '/c taskkill /IM ollama.exe /F /T >nul 2>nul',
    '', SW_HIDE, ewWaitUntilTerminated, rc);
  Exec(ExpandConstant('{cmd}'), '/c taskkill /IM llama-server.exe /F /T >nul 2>nul',
    '', SW_HIDE, ewWaitUntilTerminated, rc);
  Sleep(1000);
end;

// 解压 bundles 到 %APPDATA%\CostFlow\bundles。临时目录→校验内容→原子 rename, 杜绝半成品/写穿到 db 同级。
procedure InstallBundles();
var
  base, incoming, finalDir: String;
begin
  StopCostFlowRuntime();
  base := ExpandConstant('{userappdata}\CostFlow');
  incoming := base + '\bundles.incoming';
  finalDir := base + '\bundles';
  ForceDirectories(base);
  if DirExists(incoming) then begin
    if not DelTree(incoming, True, True, True) then begin
      MsgBox('旧临时翻译模型目录无法删除。请关闭 CostFlow / Ollama 后重试。安装已中止。',
        mbCriticalError, MB_OK);
      Abort;
    end;
  end;
  ForceDirectories(incoming);
  // 解到 incoming(与 finalDir 同卷便于原子 rename); tar 是 Win10 1803+ 内置。
  RunOrAbort(ExpandConstant('{cmd}'),
    '/c tar -xf "' + ExpandConstant('{tmp}\bundles.7z') + '" -C "' + incoming + '"',
    '解压翻译模型 / Ollama 引擎');
  // 校验内容真落地(防静默空解压 / 打包器-解压器格式不匹配)。
  if not DirExists(incoming + '\translation_model') then begin
    DelTree(incoming, True, True, True);
    MsgBox('翻译模型解压失败(内容缺失)。安装已中止。', mbCriticalError, MB_OK);
    Abort;
  end;
  // 原子替换: 删旧 → rename incoming→bundles (失败即中止, 不留半成品)。
  if DirExists(finalDir) then begin
    if not DelTree(finalDir, True, True, True) then begin
      DelTree(incoming, True, True, True);
      MsgBox('旧翻译模型目录无法删除。请关闭 CostFlow / Ollama 后重试。安装已中止。',
        mbCriticalError, MB_OK);
      Abort;
    end;
  end;
  if DirExists(finalDir) then begin
    DelTree(incoming, True, True, True);
    MsgBox('旧翻译模型目录仍被占用。请关闭 CostFlow / Ollama 后重试。安装已中止。',
      mbCriticalError, MB_OK);
    Abort;
  end;
  if not RenameFile(incoming, finalDir) then begin
    RunOrAbort(ExpandConstant('{cmd}'),
      '/c move /Y "' + incoming + '" "' + finalDir + '" >nul',
      '移动翻译模型到 bundles');
  end;
  if not DirExists(finalDir + '\translation_model') then begin
    MsgBox('翻译模型就位失败(内容缺失)。安装已中止。', mbCriticalError, MB_OK);
    Abort;
  end;
end;

// Velopack 静默装代码到用户选的目录 {app}(默认 %LOCALAPPDATA%\CostFlow)。
procedure InstallVelopack();
begin
  RunOrAbort(ExpandConstant('{tmp}\CostFlow-Setup.exe'),
    '--silent --installto "' + ExpandConstant('{app}') + '"', '安装 CostFlow 程序 (Velopack)');
end;

// ★把安装目录写权限一次性授给当前用户(内置 Users 组 SID, 跨语言), 让之后 Velopack 每用户
//   Update.exe 静默换码不弹 UAC。Full Setup 本就提权(装 CA), 此刻顺手改 ACL。
procedure GrantUserWriteAccess(dir: String);
var
  ec: Integer;
begin
  if dir = '' then exit;
  Exec(ExpandConstant('{cmd}'),
    '/c icacls "' + dir + '" /grant "*S-1-5-32-545:(OI)(CI)M" /T /C /Q',
    '', SW_HIDE, ewWaitUntilTerminated, ec);
end;

// ★只在 CA+bundles+Velopack 全部成功(走到这一步)才写 = 代表"迁移已完成"。
// 这样过渡 cmd / 用户取消任一步都不会留下"假完成"标记。is_velopack_installed() 才是真护栏。
procedure WriteMigrationMarker();
begin
  SaveStringToFile(ExpandConstant('{userappdata}\CostFlow\inno_migrated.marker'),
    'migrated to velopack {#MyAppVersion}' + #13#10, False);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  unins: String;
  rc: Integer;
begin
  if CurStep = ssInstall then begin
    // 装码前: 静默卸载老 Inno CostFlow_X → 机上只剩一个 CostFlow。
    // ★安全: 老 CostFlow.iss 无 [UninstallDelete], 数据在 %APPDATA%\CostFlow 与安装目录分家,
    //   卸载只删程序目录绝不碰数据; Velopack 读同一 %APPDATA% → 数据无缝延续。新用户无老 Inno → 跳过。
    unins := GetOldInnoUninstaller();
    if (unins <> '') and FileExists(unins) then begin
      Exec(unins, '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE, ewWaitUntilTerminated, rc);
      Sleep(3000);  // 老卸载器复制自身到 temp 异步收尾, 留点时间(不影响新装, 目录不同)。
    end;
  end
  else if CurStep = ssPostInstall then begin
    // 此时 [Files] 已解到 {tmp}。按序装 + 每步检 rc, 任一失败中止(绝不留无证书/缺模型的半成品)。
    InstallCA();
    InstallBundles();
    InstallVelopack();                            // ★装到用户选的 {app}
    GrantUserWriteAccess(ExpandConstant('{app}')); // ★授写权限 → 之后自动更新静默不弹 UAC
    WriteMigrationMarker();
  end;
end;

function InitializeSetup(): Boolean;
begin
  // 不弹"请手动卸载"提示 — 安装时自动静默卸载老 Inno + 装 CA/bundles/Velopack (见 CurStepChanged)。
  // owner 要求: 不允许用户机存在两个 CostFlow + 全程一键。
  Result := True;
end;
