; Установщик «Системы анализа ГРП».
;
; Собирается после build_release.bat командой:
;   "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\grp_analyzer.iss
;
; Устанавливается в профиль пользователя (%LOCALAPPDATA%\Programs), поэтому
; права администратора не нужны — и встроенный PostgreSQL, который не умеет
; работать под администратором, запускается нормально.

#define MyAppName "Система анализа ГРП"
#define MyAppVersion "1.0.0"
#define MyAppExeName "GRP_Analyzer.exe"

[Setup]
AppId={{8D3F5A2C-6B71-4E3A-9C3E-2B9A0F4D7C11}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=ГРП
; Путь установки может быть любым, в том числе с кириллицей и пробелами:
; программа, встроенный PostgreSQL и схема ГРП работают с Unicode-путями.
; По умолчанию — профиль пользователя, потому что PostgreSQL на Windows
; нельзя запускать под администратором и не нужно писать в Program Files.
DefaultDirName={localappdata}\Programs\GRP Analyzer
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; Сборка несёт 64-битный PostgreSQL, на 32-битной Windows она не заработает.
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; Тот же мьютекс держит работающее приложение: мастер попросит его закрыть,
; прежде чем перезаписывать файлы.
AppMutex=Local\GRP_Analyzer_Instance
PrivilegesRequired=lowest
SetupLogging=yes
OutputDir=..\release
OutputBaseFilename=GRP_Analyzer_Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
UninstallDisplayIcon={app}\{#MyAppExeName}
#if FileExists("..\icon.ico")
SetupIconFile=..\icon.ico
#endif

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\release\GRP Analyzer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{group}\Демонстрационные данные"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--demo"; WorkingDir: "{app}"
Name: "{group}\Удалить {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\pgsql\bin\pg_ctl.exe"; Parameters: "-D ""{localappdata}\GRP_Analyzer\pgdata"" -m fast -w -t 15 stop"; Flags: runhidden skipifdoesntexist; RunOnceId: "StopEmbeddedDb"

; [UninstallDelete] намеренно отсутствует:
;  * %LOCALAPPDATA%\GRP_Analyzer (база и журналы) должна переживать
;    переустановку, поэтому её не трогаем;
;  * «Замены.xlsx» создаётся пользователем рядом с exe (в {app}) — если
;    удалять {app} целиком, файл пользователя пропадёт.
; Inno Setup сам удалит только те файлы, которые установил.
