[Setup]
AppName=Colour Pro Studio AI
AppVersion=3.0.0
AppPublisher=Ardhingini Photography & co
DefaultDirName={autopf}\Colour Pro Studio AI
DefaultGroupName=Colour Pro Studio AI
OutputDir=installer_output
OutputBaseFilename=ColourProStudioAI_Setup
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\ColourProStudioAI.exe
Compression=lzma
SolidCompression=yes
WizardStyle=modern
PrivilegesRequiredOverridesAllowed=dialog
VersionInfoVersion=3.0.0.0
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"

[Files]
Source: "dist\ColourProStudioAI.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Colour Pro Studio AI"; Filename: "{app}\ColourProStudioAI.exe"
Name: "{autodesktop}\Colour Pro Studio AI"; Filename: "{app}\ColourProStudioAI.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\ColourProStudioAI.exe"; Description: "Launch Colour Pro Studio AI"; Flags: nowait postinstall skipifsilent
