@echo off
rem Build a complete distribution: exe + docs + embedded PostgreSQL.
rem
rem   build_release.bat
rem
rem Result:
rem   release\GRP Analyzer\             portable folder (run as is)
rem   release\GRP_Analyzer_portable.zip  the same folder as ZIP
rem   release\GRP_Analyzer_Setup.exe     installer (if Inno Setup 6 is installed)
rem
rem PostgreSQL is taken from vendor\pgsql (downloaded automatically) or from
rem the folder in GRP_PGSQL_DIR (for example, D:\postgress).
rem NOTE: this file is intentionally ASCII-only: cmd.exe reads .bat in the OEM
rem code page, and UTF-8 Cyrillic breaks command parsing on Russian Windows.
setlocal EnableExtensions
cd /d "%~dp0"

set "RELEASE=release\GRP Analyzer"
set "PORTABLE=release\GRP_Analyzer_portable.zip"

echo [1/5] Installing dependencies...
py -X utf8 -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto :error

echo [2/5] Building the application...
py -X utf8 -m PyInstaller GRP_Analyzer.spec --noconfirm --clean
if errorlevel 1 goto :error

echo [3/5] Assembling the release folder...
if exist "release" rmdir /s /q "release"
mkdir "%RELEASE%"
xcopy /E /I /Y "dist\GRP_Analyzer\*" "%RELEASE%\" >nul
if errorlevel 1 goto :error
xcopy /E /I /Y "docs" "%RELEASE%\docs\" >nul
if errorlevel 1 goto :error
copy /Y "README.md" "%RELEASE%\README.md" >nul
if exist "icon.ico" copy /Y "icon.ico" "%RELEASE%\icon.ico" >nul

echo [4/5] Adding embedded PostgreSQL...
set "PGSRC="
if exist "vendor\pgsql\bin\pg_ctl.exe" set "PGSRC=vendor\pgsql"
if not defined PGSRC if defined GRP_PGSQL_DIR if exist "%GRP_PGSQL_DIR%\bin\pg_ctl.exe" set "PGSRC=%GRP_PGSQL_DIR%"
if not defined PGSRC (
    powershell -NoProfile -ExecutionPolicy Bypass -File "tools\fetch_pgsql.ps1"
    if errorlevel 1 goto :error
    set "PGSRC=vendor\pgsql"
)
mkdir "%RELEASE%\pgsql"
for %%D in (bin lib share) do (
    xcopy /E /I /Y "%PGSRC%\%%D" "%RELEASE%\pgsql\%%D\" >nul
    if errorlevel 1 goto :error
)
if exist "%PGSRC%\COPYRIGHT" copy /Y "%PGSRC%\COPYRIGHT" "%RELEASE%\pgsql\COPYRIGHT" >nul

echo [5/5] Packing the portable ZIP...
powershell -NoProfile -Command "Compress-Archive -Path '%RELEASE%\*' -DestinationPath '%PORTABLE%' -Force"
if errorlevel 1 goto :error

set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if exist "%ISCC%" (
    echo Building the Inno Setup installer...
    "%ISCC%" "installer\grp_analyzer.iss"
    if errorlevel 1 goto :error
) else (
    echo.
    echo Inno Setup 6 not found - installer skipped.
    echo Install it from https://jrsoftware.org/isdl.php and run this build again,
    echo or use the release\GRP Analyzer folder / the portable ZIP.
)

echo.
echo Done:
echo   %RELEASE%
echo   %PORTABLE%
if exist "release\GRP_Analyzer_Setup.exe" echo   release\GRP_Analyzer_Setup.exe
echo.
exit /b 0

:error
echo.
echo Build failed. See the message above.
exit /b 1
