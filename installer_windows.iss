; Inno Setup Script per Utilità Fatture AdE — SCTechnologies

#define MyAppName "Utilità Fatture AdE"
#define MyAppVersion "1.0.2"
#define MyAppPublisher "SCTechnologies"
#define MyAppExeName "UtilitaFattureAdE.exe"

[Setup]
AppId={{7A4E2C19-8B41-4E5A-9D31-5F2B8C1E4A90}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\UtilitaFattureAdE
DisableProgramGroupPage=yes
OutputDir=dist
OutputBaseFilename=UtilitaFattureAdE_Setup_v{#MyAppVersion}
SetupIconFile=assets\app_icon.ico
Compression=lzma
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "italian"; MessagesFile: "compiler:Languages\Italian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "dist\UtilitaFattureAdE\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "dist\UtilitaFattureAdE\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
