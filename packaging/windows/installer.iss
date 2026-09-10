#ifndef AppVersion
  #define AppVersion "0.3.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\PharmValidate"
#endif
[Setup]
AppId={{F9140745-3C9F-40DD-8B11-9B9C923B4A72}
AppName=PharmValidate
AppVersion={#AppVersion}
AppPublisher=Adriano Marques Gonçalves (UNIARA)
DefaultDirName={localappdata}\Programs\PharmValidate
DefaultGroupName=PharmValidate
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist\release
OutputBaseFilename=PharmValidate-{#AppVersion}-Setup
Compression=lzma2
SolidCompression=yes
UninstallDisplayIcon={app}\PharmValidate.exe
SetupIconFile=..\..\src\pharmvalidate\resources\icons\pharmvalidate.ico
[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
[Icons]
Name: "{group}\PharmValidate"; Filename: "{app}\PharmValidate.exe"
Name: "{group}\Uninstall PharmValidate"; Filename: "{uninstallexe}"
