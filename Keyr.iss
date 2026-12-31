; Packs dist\Keyr, built by Keyr.spec, into dist\Keyr-Setup.exe

#define Exe "dist\Keyr\Keyr.exe"
#define Version GetStringFileInfo(Exe, "ProductVersion")

[Setup]
AppId={{5B0E6C1D-3F0A-4C0B-9C55-7D1E0A6B2F84}
AppName=Keyr
AppVersion={#Version}
AppVerName=Keyr {#Version}
AppPublisher=kebabcode1
AppPublisherURL=https://github.com/kebabcode1/keyr
AppSupportURL=https://github.com/kebabcode1/keyr/issues
AppUpdatesURL=https://github.com/kebabcode1/keyr/releases
VersionInfoVersion={#Version}
LicenseFile=LICENSE

; Installs for the current user only, so it doesn't need administrator rights
PrivilegesRequired=lowest
DefaultDirName={autopf}\Keyr
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0

OutputDir=dist
OutputBaseFilename=Keyr-Setup
SetupIconFile=keyr\ui\keyr.ico
UninstallDisplayIcon={app}\Keyr.exe
WizardStyle=modern
Compression=lzma2
SolidCompression=yes

[Tasks]
Name: desktopicon; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[InstallDelete]
; Files from an older version that the new one no longer has
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\Keyr\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs

[Icons]
; The ID matches _use_own_taskbar_icon in overlay.py, so a pinned shortcut and the window are one button
Name: "{autoprograms}\Keyr"; Filename: "{app}\Keyr.exe"; AppUserModelID: "Keyr.Keyr"
Name: "{autodesktop}\Keyr"; Filename: "{app}\Keyr.exe"; AppUserModelID: "Keyr.Keyr"; Tasks: desktopicon

[Run]
Filename: "{app}\Keyr.exe"; Description: "{cm:LaunchProgram,Keyr}"; Flags: nowait postinstall skipifsilent

[Code]
const
  WebView2Key = 'Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  WebView2Url = 'https://developer.microsoft.com/microsoft-edge/webview2/';

function HasWebView2: Boolean;
var
  Version: String;
begin
  Result :=
    (RegQueryStringValue(HKLM32, 'SOFTWARE\' + WebView2Key, 'pv', Version) or
     RegQueryStringValue(HKCU, 'Software\' + WebView2Key, 'pv', Version)) and
    (Version <> '') and (Version <> '0.0.0.0');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ErrorCode: Integer;
begin
  if (CurStep = ssPostInstall) and not HasWebView2 then
    if SuppressibleMsgBox(
        'Keyr needs the Microsoft WebView2 runtime, which is not on this PC.' + #13#10#13#10 +
        'Open Microsoft''s download page now?', mbConfirmation, MB_YESNO, IDNO) = IDYES then
      ShellExec('open', WebView2Url, '', '', SW_SHOWNORMAL, ewNoWait, ErrorCode);
end;
