#define MyAppName "Nikon Watermark"
#define MyAppVersion "1.1.0"
#define MyAppExeName "NikonWatermark.exe"

[Setup]
AppId={{0A49DD2F-2818-4BCE-A93A-A6D83CC7AA50}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=Nikon Watermark Contributors
DefaultDirName={localappdata}\Programs\NikonWatermark
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
OutputDir=..\artifacts
OutputBaseFilename=NikonWatermark-{#MyAppVersion}-Setup
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
VersionInfoVersion=1.1.0.0

[Files]
Source: "..\dist\NikonWatermark\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加快捷方式："

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent
