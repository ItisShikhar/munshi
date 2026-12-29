[Setup]
; Keep this identifier stable across versions.
AppId=Munshi.Desktop
AppName=Munshi
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}
AppPublisher=Shikhar Srivastava
AppPublisherURL={#RepositoryUrl}
DefaultDirName={localappdata}\Programs\Munshi
UsePreviousAppDir=no
DefaultGroupName=Munshi
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
MinVersion=10.0.22000
CloseApplications=no
RestartApplications=no
UninstallDisplayIcon={app}\Munshi.exe
OutputBaseFilename=MunshiInstall
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\Munshi"; Filename: "{app}\Munshi.exe"
