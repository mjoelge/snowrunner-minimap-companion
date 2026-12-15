; Windows installer (Inno Setup). Built by .github/workflows/build.yml:  iscc /DAppVersion=0.1.9 packaging\windows\installer.iss
; Installing a newer version over an older one replaces it completely. Settings, pairing and downloaded maps live
; in %LOCALAPPDATA%\TrailNav and are never touched.
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "Snowrunner Minimap Companion"
#define AppExe "SnowrunnerMinimapCompanion.exe"

[Setup]
; never change this id: it is how a new version finds, and replaces, the old one
AppId={{B3F6A0C2-6B9A-4E0E-9D43-5A8C1E2F7D10}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=mjoelge
AppPublisherURL=https://github.com/mjoelge/snowrunner-minimap-companion
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist
OutputBaseFilename=SnowrunnerMinimapCompanion-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExe}
; close a running companion instead of failing on locked files
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"; Flags: unchecked

[InstallDelete]
; files of an older version that this version no longer ships
Type: filesandordirs; Name: "{app}\_internal"
; old builds left behind by --auto-update (each is a full copy of the app)
Type: filesandordirs; Name: "{localappdata}\TrailNav\updates"

[Files]
Source: "..\..\dist\SnowrunnerMinimapCompanion\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Start {#AppName}"; Flags: nowait postinstall skipifsilent
