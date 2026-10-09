[Setup]
AppId=CostFlowPublicToolQualificationProbe
AppName=CostFlow Public Tool Qualification Probe
AppVersion=1.0.0
DefaultDirName={tmp}\CostFlowToolProbe
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
Uninstallable=no
OutputBaseFilename=CostFlow-Unsigned-Tool-Probe
Compression=lzma2
SolidCompression=yes
SetupLogging=no

[Files]
Source: "payload.txt"; DestDir: "{app}"; Flags: ignoreversion
