; Inno Setup script for hunney_bedjur's CAD CONVERT.
; Build with packaging\build.ps1, which freezes the app first and passes the
; version in as /DMyAppVersion=<cadconvert.__version__>. Compiles with Inno
; Setup 6.3 or later (including 7).
;
; Fixed for the life of the app (versioning scheme §1.2), never change:
;   AppId           {D2D34659-9AFB-4886-AA9A-CE0FC1EC88C0}
;   settings folder %APPDATA%\HunneyBedjursCADConvert\  (written by the app,
;                   not by this installer, and kept on uninstall)

#ifndef MyAppVersion
  #define MyAppVersion "1.2.2"
#endif
#define MyAppName      "hunney_bedjur's CAD CONVERT"
#define MyShortName    "CAD Convert"
#define MyAppPublisher "hunney_bedjur"
#define MyAppExeName   "HunneyBedjursCADConvert.exe"
#define MyCliExeName   "cadconvert-cli.exe"
#define MyBundle       "..\dist\HunneyBedjursCADConvert"

[Setup]
AppId={{D2D34659-9AFB-4886-AA9A-CE0FC1EC88C0}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppCopyright=Copyright (c) 2026 {#MyAppPublisher}
VersionInfoVersion={#MyAppVersion}
VersionInfoProductName={#MyShortName}
VersionInfoDescription={#MyShortName} setup
; Per-user install by default, no administrator rights needed; the dialog
; offers an all-users install to those who have them.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; SOLIDWORKS is 64-bit only, and so is the bundled Python
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile=..\LICENSE
SetupIconFile=cadconvert.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
OutputDir=..\dist\installer
OutputBaseFilename=CADConvert_v{#MyAppVersion}_Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; The window holds the first mutex while it is open; every process that changes
; SOLIDWORKS preferences (window batch, command line, --diagnose) holds the
; second while it does (cadconvert/coord.py). Setup and uninstall wait for both,
; so they also wait for a command-line batch (M4). Names are comma-separated.
AppMutex=HunneyBedjursCADConvert,HunneyBedjursCADConvert.Batch
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; An upgrade replaces the bundle wholesale, so no module from an older build
; is left behind next to the new one.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#MyBundle}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion
Source: "..\TRADEMARKS.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyShortName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{#MyShortName} command line"; Filename: "{cmd}"; Parameters: "/k """"{app}\{#MyCliExeName}"" --help"""; WorkingDir: "{userdocs}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyShortName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyShortName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyShortName}}"; Flags: nowait postinstall skipifsilent

[Code]
// CAD Convert drives SOLIDWORKS over COM. Without SOLIDWORKS registered the
// window still opens, but every conversion fails, so say so before installing.
function InitializeSetup(): Boolean;
begin
  Result := True;
  if not RegKeyExists(HKEY_CLASSES_ROOT, 'SldWorks.Application') then
    Result := SuppressibleMsgBox(
      'SOLIDWORKS was not found on this computer.' + #13#10#13#10 +
      'CAD Convert uses an installed, licensed SOLIDWORKS to convert files. ' +
      'You can install CAD Convert now and SOLIDWORKS later; until then, ' +
      'conversions will fail.' + #13#10#13#10 + 'Continue with the installation?',
      mbConfirmation, MB_YESNO, IDYES) = IDYES;
end;
