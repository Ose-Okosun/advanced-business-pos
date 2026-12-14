#define AppName "Advanced Business POS"
#ifndef AppVersion
#define AppVersion "0.0.0"
#endif
#ifndef AppVersionFourPart
#define AppVersionFourPart "0.0.0.0"
#endif
#define AppPublisher "Advanced Business POS"
#define AppId "{{9B090C94-AF2F-4FF9-AE43-B4C7525FB7EA}"
#define StageDir "stage"

[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\Advanced Business POS
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableReadyMemo=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
WizardStyle=modern
SetupIconFile=assets\pos.ico
UninstallDisplayIcon={app}\server\POS.exe
UninstallDisplayName={#AppName}
OutputDir=..
OutputBaseFilename=AdvancedBusinessPOS-Setup
Uninstallable=yes
Compression=lzma2/max
SolidCompression=yes
UsePreviousAppDir=yes
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
VersionInfoVersion={#AppVersionFourPart}
VersionInfoProductName={#AppName}
VersionInfoProductVersion={#AppVersion}
VersionInfoCompany={#AppPublisher}

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Dirs]
Name: "{app}\windows"
Name: "{app}\mariadb"

[Files]
Source: "{#StageDir}\POS\*"; DestDir: "{app}\server"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\mariadb\*"; DestDir: "{app}\mariadb"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\POSService.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "POSService.xml"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\UpdaterService.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "UpdaterService.xml"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\UpdateRunner.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\VC_redist.x64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "..\application\VERSION"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#StageDir}\licenses\Python-LICENSE.txt"; DestDir: "{app}\licenses"; Flags: ignoreversion
Source: "{#StageDir}\THIRD-PARTY-NOTICES.md"; DestDir: "{app}\licenses"; Flags: ignoreversion
Source: "{#StageDir}\mariadb\COPYING"; DestDir: "{app}\licenses"; DestName: "MariaDB-COPYING.txt"; Flags: ignoreversion
Source: "{#StageDir}\WinSW-LICENSE.txt"; DestDir: "{app}\licenses"; Flags: ignoreversion
Source: "install-service.ps1"; DestDir: "{app}\windows"; Flags: ignoreversion
Source: "Uninstall-AdvancedBusinessPOS.ps1"; DestDir: "{app}\windows"; Flags: ignoreversion
Source: "..\application\db\01-schema.sql"; DestDir: "{app}\db"; Flags: ignoreversion
Source: "..\application\db\02-grants.sql"; DestDir: "{app}\db"; Flags: ignoreversion
Source: "..\application\db\migrations\*.sql"; DestDir: "{app}\db\migrations"; Flags: ignoreversion
Source: "assets\pos.ico"; DestDir: "{app}\assets"; Flags: ignoreversion

[Icons]
Name: "{group}\Advanced Business POS"; Filename: "{app}\server\POS.exe"; Parameters: "open"; WorkingDir: "{app}\server"; IconFilename: "{app}\assets\pos.ico"
Name: "{group}\Back up POS data"; Filename: "{app}\server\POS.exe"; Parameters: "backup"; WorkingDir: "{app}\server"; IconFilename: "{app}\assets\pos.ico"
Name: "{autodesktop}\Advanced Business POS"; Filename: "{app}\server\POS.exe"; Parameters: "open"; WorkingDir: "{app}\server"; IconFilename: "{app}\assets\pos.ico"; Tasks: desktopicon

[Run]
Filename: "{tmp}\VC_redist.x64.exe"; Parameters: "/install /quiet /norestart"; StatusMsg: "Installing the Microsoft Visual C++ runtime..."; Flags: runhidden waituntilterminated
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File ""{app}\windows\install-service.ps1"" -SetupExe ""{srcexe}"""; WorkingDir: "{app}"; StatusMsg: "Setting up the private shop database and Windows services..."; Flags: runhidden waituntilterminated

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File ""{app}\windows\Uninstall-AdvancedBusinessPOS.ps1"" -DataAction {code:UninstallDataAction}"; WorkingDir: "{app}"; RunOnceId: "StopPOSServices"; Flags: runhidden waituntilterminated

[Code]
var
  KeepShopData: Boolean;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Result := '';
  Exec(ExpandConstant('{sys}\sc.exe'), 'stop AdvancedBusinessPOS', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\sc.exe'), 'stop AdvancedBusinessPOSUpdater', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\sc.exe'), 'stop AdvancedBusinessPOSMariaDB', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(2500);
end;

function InitializeUninstall(): Boolean;
begin
  KeepShopData := MsgBox(
    'Keep this shop''s products, sales, staff, and settings on this computer?' + #13#10 + #13#10 +
    'Choose Yes to keep the data (recommended). Choose No to permanently remove it.',
    mbConfirmation, MB_YESNO or MB_DEFBUTTON1) = IDYES;
  Result := True;
end;

function UninstallDataAction(Param: String): String;
begin
  if KeepShopData then Result := 'keep' else Result := 'remove';
end;
