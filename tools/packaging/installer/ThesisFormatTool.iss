; Inno Setup script for Thesis Format Tool.
; Compile with tools/packaging/build_installer.ps1 after build_windows.ps1
;
; Expected command-line defines:
;   /DMyAppVersion=0.1.0
;   /DSourceDir=E:\...\dist\ThesisFormatTool
;   /DOutputDir=E:\...\dist\installer

#ifndef MyAppVersion
#define MyAppVersion "0.1.0"
#endif

#ifndef SourceDir
#define SourceDir "..\..\dist\ThesisFormatTool"
#endif

#ifndef OutputDir
#define OutputDir "..\..\dist\installer"
#endif

#define MyAppName "Thesis Format Tool"
#define MyAppExeName "ThesisFormatTool.exe"
#define MyAppPublisher "Thesis Format Tool"
#define MyAppURL "https://example.invalid/thesis-format-tool"

[Setup]
AppId={{6E7B08B5-144F-457E-A8E5-2C3FE38BC12D}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={localappdata}\Programs\ThesisFormatTool
DefaultGroupName=Thesis Format Tool
DisableProgramGroupPage=yes
OutputDir={#OutputDir}
OutputBaseFilename=ThesisFormatTool-Setup-{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
VersionInfoVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription=Thesis Format Tool Windows installer
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}

[Languages]
Name: "chinesesimp"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Thesis Format Tool"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\卸载 Thesis Format Tool"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Thesis Format Tool"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,Thesis Format Tool}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\ThesisFormatTool\cache"
