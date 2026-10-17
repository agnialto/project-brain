; Inno Setup script for Project Brain. Built by scripts/build_app.py (passes /DAppVersion=... /DSourceDir=... /DOutDir=...).
; Per-user install: no administrator rights, and a stable path so editor configs keep working after an upgrade.
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\build\app\dist\Project Brain"
#endif
#ifndef OutDir
  #define OutDir "..\build\app"
#endif

[Setup]
AppId={{6C1F2B0E-5C58-4B1E-9B7B-0D6A7E5B1A42}
AppName=Project Brain
AppVersion={#AppVersion}
AppPublisher=Project Brain
DefaultDirName={localappdata}\Programs\Project Brain
DefaultGroupName=Project Brain
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
OutputDir={#OutDir}
OutputBaseFilename=ProjectBrainSetup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\ProjectBrain.exe
CloseApplications=yes
#ifdef IconFile
SetupIconFile={#IconFile}
#endif

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked
Name: "autostart"; Description: "Start Project Brain with Windows (hidden in the tray)"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Project Brain"; Filename: "{app}\ProjectBrain.exe"
Name: "{autodesktop}\Project Brain"; Filename: "{app}\ProjectBrain.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "ProjectBrain"; \
  ValueData: """{app}\ProjectBrain.exe"" --background"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\ProjectBrain.exe"; Description: "Open Project Brain"; Flags: nowait postinstall skipifsilent

; Your projects' memory lives in %USERPROFILE%\.brain. Uninstalling leaves it alone on purpose.
