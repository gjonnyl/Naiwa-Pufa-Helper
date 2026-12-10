#define AppName "占南弦创作的奶蛙普法小助手"
#ifndef AppVersion
  #define AppVersion "1.1.0"
#endif

#ifndef FileVersion
  #define FileVersion "1.1.0"
#endif

[Setup]
AppId={{C7395E04-4A5C-4534-A3D5-D79624A3FEE9}
AppName={#AppName}
AppVersion={#AppVersion}
VersionInfoVersion={#FileVersion}
VersionInfoProductVersion={#FileVersion}
VersionInfoDescription={#AppName}
VersionInfoProductName={#AppName}
VersionInfoTextVersion={#AppVersion}
VersionInfoProductTextVersion={#AppVersion}
DefaultDirName={autopf}\NaiwaAssistant
DefaultGroupName={#AppName}
DisableDirPage=no
UninstallDisplayIcon={app}\main.exe
OutputDir=dist\installer
OutputBaseFilename={#AppName}
#if FileExists(AddBackslash(SourcePath) + "assets\app.ico")
SetupIconFile=assets\app.ico
#endif
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\main.dist\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\main.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\main.exe"; Tasks: desktopicon
