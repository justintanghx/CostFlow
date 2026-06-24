; Velopack POC — Full Setup 包装器模板 (M1 验证)
;
; 流程:
;   1. SmartScreen 警告 (首次必经)
;   2. UAC 提升 (需要 admin 装 CA 到 LocalMachine\Root)
;   3. 跑 InstallCert.ps1: certutil -addstore TrustedPublisher costflow_ca.cer
;                       + certutil -addstore Root costflow_ca.cer
;   4. 解压 bundles.7z 到 %APPDATA%\HelloWorld\bundles\ (POC 用 dummy ~10MB 文件)
;   5. 调内嵌的 HelloWorld-Setup.exe (Velopack 标准产物) 静默装代码
;   6. 启动 HelloWorld.exe
;
; M1 POC 不需要 7z 真有内容, 用一个 dummy.txt 占位即可, 验证流程通畅.

#define MyAppName "HelloWorld"
#define MyAppVersion "0.0.1"
#define MyAppPublisher "CostFlow Internal"
#define MyAppExeName "HelloWorld.exe"

[Setup]
; AppId 用 GUID 区分 Inno Setup 卸载条目
AppId={{B3E5A7F0-8E1C-4D5A-9F2B-7C8D9E0F1A2B}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={tmp}\HelloWorldFullSetup
; tmp 目录: 这是 wrapper 引导器, 解压后跑内嵌组件, 不在标准 Programs 留东西
DisableProgramGroupPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
OutputBaseFilename=HelloWorld-Full-Setup-{#MyAppVersion}
Compression=lzma2/ultra
SolidCompression=yes
WizardStyle=modern
; SignTool 在 Build POC 时手动签 (M1 后段)
; SignTool=signtool sign /f "C:\CostFlowSigningCerts\code-signing.pfx" /p {pfxpassword} /td sha256 /fd sha256 /tr http://timestamp.digicert.com $f
WizardSmallImageFile=
WizardImageFile=
SetupLogging=yes
; 提升后再装 CA 到 LocalMachine. 否则只能装到 CurrentUser.
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "chinese"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Files]
; M1: 这些文件 build POC 时拷进 velopack_poc/dist_full/ 目录
; 实际 build 命令: 在 velopack_poc/ 下放好这些再跑 ISCC
Source: "dist_full\costflow_ca.cer"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "dist_full\InstallCert.ps1"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "dist_full\bundles.7z"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "dist_full\7za.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall
; Velopack Setup.exe — 在 vpk pack 完成后从 release_out/ 拷过来
Source: "dist_full\HelloWorld-Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Run]
; Step 1: 装 CA 到 TrustedPublisher 和 Root (LocalMachine, admin)
Filename: "powershell.exe"; \
    Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{tmp}\InstallCert.ps1"" ""{tmp}\costflow_ca.cer"""; \
    StatusMsg: "Installing CostFlow CA certificate..."; \
    Flags: runhidden

; Step 2: 解压 bundles.7z 到 %APPDATA%\HelloWorld\bundles\
Filename: "{tmp}\7za.exe"; \
    Parameters: "x ""{tmp}\bundles.7z"" -o""{userappdata}\HelloWorld\bundles"" -y"; \
    StatusMsg: "Extracting bundles to %APPDATA%\HelloWorld\bundles..."; \
    Flags: runhidden

; Step 3: 调 Velopack Setup.exe 静默装代码到 %LOCALAPPDATA%\HelloWorld\app-x.y.z\
Filename: "{tmp}\HelloWorld-Setup.exe"; \
    Parameters: "--silent"; \
    StatusMsg: "Installing HelloWorld via Velopack..."; \
    Flags: waituntilterminated

; Step 4: 启动 HelloWorld (装在 %LOCALAPPDATA% 默认路径)
Filename: "{userappdata}\..\Local\HelloWorld\current\HelloWorld.exe"; \
    Description: "Launch HelloWorld"; \
    Flags: postinstall nowait

[Code]
function InitializeSetup(): Boolean;
begin
    // M1 POC: 没什么特殊检测; 实际生产版本可在这检测老 Inno 安装是否存在并提示
    Result := True;
end;
