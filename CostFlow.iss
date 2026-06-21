; CostFlow_X 安装程序(Inno Setup 6)。把 dist\CostFlow 整个目录(exe + _internal + translation_model)
; 打成一个 setup.exe, 双击安装 → 建开始菜单/桌面快捷方式, 带卸载。详见 docs/BUILD_EXE.md。
;
; 设计要点:
;   * 每用户安装(PrivilegesRequired=lowest, 装到 {localappdata}\Programs\CostFlow) → 自动更新换码
;     无需管理员权限; 也不污染 Program Files。
;   * 用户数据在 %APPDATA%\CostFlow(与安装目录分家), 卸载/更新都不动它。
;   * 翻译模型(translation_model, ~1GB gguf)以 nocompression 收纳(本就压不动, 省构建时间)。
;   * 安装器图标 = 绿色「流」徽标 logo.ico。
;
; 构建: "C:\Users\<you>\AppData\Local\Programs\Inno Setup 6\ISCC.exe" CostFlow.iss
;       产物: release_out\CostFlow_X-Setup-<版本>.exe

#define MyAppName "CostFlow_X"
#define MyAppVersion "2.1.0"
#define MyAppPublisher "汤怀鑫"
#define MyAppExeName "CostFlow.exe"

[Setup]
AppId={{8F3C2A14-9B7E-4D2A-AE6F-1A2B3C4D5E6F}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\CostFlow
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=release_out
OutputBaseFilename=CostFlow_X-Setup-{#MyAppVersion}
Compression=lzma2/fast
SolidCompression=no
WizardStyle=modern
SetupIconFile=costflow\assets\logo.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut / 创建桌面快捷方式"; GroupDescription: "Additional icons:"

[Files]
; 主程序 + 代码(压缩)。
Source: "dist\CostFlow\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "dist\CostFlow\_internal\*"; DestDir: "{app}\_internal"; Flags: recursesubdirs createallsubdirs ignoreversion
; 翻译模型(随软件附带, 免下载) —— 不压缩(gguf 本就压不动, 省时间)。
Source: "dist\CostFlow\translation_model\*"; DestDir: "{app}\translation_model"; Flags: recursesubdirs createallsubdirs ignoreversion nocompression
; 内置 Ollama 翻译引擎(CPU, ~70MB) —— 用户彻底不用装 Ollama。
Source: "dist\CostFlow\ollama_runtime\*"; DestDir: "{app}\ollama_runtime"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName} / 立即启动"; Flags: nowait postinstall skipifsilent
