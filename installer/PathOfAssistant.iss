; Path of Assistant - Windows One-Click Installer (Inno Setup 6)
; Builds PathOfAssistant-Setup.exe (per-user install, no admin rights required).
; Invoked by installer/build_release.py with /DMyAppVersion=... /DSourceDir=...

#ifndef MyAppVersion
  #define MyAppVersion "1.10.3"
#endif

#ifndef SourceDir
  #define SourceDir "..\dist\stage\PathOfAssistant"
#endif

#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
AppId={{7D2D6E48-6F21-4B3C-9E3A-1F7B58C29E01}
AppName=Path of Assistant
AppVersion={#MyAppVersion}
AppVerName=Path of Assistant {#MyAppVersion}
AppPublisher=Arif Taha
AppPublisherURL=https://github.com/aaron-cuddeback/path-of-assistant
AppSupportURL=https://github.com/aaron-cuddeback/path-of-assistant/issues
AppUpdatesURL=https://github.com/aaron-cuddeback/path-of-assistant/releases
DefaultDirName={localappdata}\PathOfAssistant
DefaultGroupName=Path of Assistant
PrivilegesRequired=lowest
DisableWelcomePage=no
DisableDirPage=auto
DisableProgramGroupPage=yes
DisableReadyPage=yes
DisableFinishedPage=yes
OutputDir={#OutputDir}
OutputBaseFilename=PathOfAssistant-Setup
SetupIconFile=..\assets\poe2-oracle.ico
UninstallDisplayIcon={app}\assets\poe2-oracle.ico
UninstallDisplayName=Path of Assistant
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &Desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Path of Assistant\Path of Assistant"; Filename: "wscript.exe"; Parameters: """{app}\launch_app.vbs"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\poe2-oracle.ico"; Comment: "Path of Assistant - Path of Exile 2 Build & Mechanics Companion"
Name: "{autoprograms}\Path of Assistant\Uninstall Path of Assistant"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Path of Assistant"; Filename: "wscript.exe"; Parameters: """{app}\launch_app.vbs"""; WorkingDir: "{app}"; IconFilename: "{app}\assets\poe2-oracle.ico"; Comment: "Path of Assistant - Path of Exile 2 Build & Mechanics Companion"; Tasks: desktopicon

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\installer\setup.ps1"" -SkipShortcuts"; Description: "Finish setup (Python and dependencies, and launch)"; Flags: skipifsilent nowait

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\stop_app.ps1"""; Flags: runhidden; RunOnceId: "StopPoAServer"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\backend\.venv"
Type: filesandordirs; Name: "{app}\frontend\out"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  StopScript: String;
  ResultCode: Integer;
begin
  Result := '';
  StopScript := ExpandConstant('{app}\stop_app.ps1');
  if FileExists(StopScript) then
  begin
    Exec(
      'powershell.exe',
      '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + StopScript + '"',
      '',
      SW_HIDE,
      ewWaitUntilTerminated,
      ResultCode
    );
  end;
end;
