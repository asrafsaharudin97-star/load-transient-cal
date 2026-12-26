@echo off
setlocal EnableExtensions

cd /d "%~dp0.."

echo ============================================================
echo   Load Transient Cal - Build EXE ^& Installer
echo ============================================================

echo [1/6] Checking Python...
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found in PATH.
    exit /b 1
)
for /f "delims=" %%v in ('python --version 2^>^&1') do echo   Found: %%v

echo [2/6] Checking PyInstaller...
python -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] PyInstaller is not installed. Run: pip install pyinstaller
    exit /b 1
)
for /f "delims=" %%v in ('python -m PyInstaller --version 2^>^&1') do echo   Found: PyInstaller %%v

echo [3/6] Synchronizing version metadata...
python build\sync_version.py
if errorlevel 1 (
    echo [ERROR] build\sync_version.py failed.
    exit /b 1
)

for /f "usebackq delims=" %%i in (`python -c "import version; print(version.APP_EXE_NAME)"`) do set "APP_EXE_NAME=%%i"
for /f "usebackq delims=" %%i in (`python -c "import version; print(version.APP_VERSION)"`) do set "APP_VERSION=%%i"
for /f "usebackq delims=" %%i in (`python -c "import version; print(version.BUILD_DATE)"`) do set "BUILD_DATE=%%i"

if not defined APP_EXE_NAME (
    echo [ERROR] Failed to read APP_EXE_NAME from version.py.
    exit /b 1
)
echo   App: %APP_EXE_NAME%  Version: v%APP_VERSION%  Build Date: %BUILD_DATE%

echo [4/6] Running PyInstaller (--onedir)...
python -m PyInstaller ^
    --onedir ^
    --windowed ^
    --noconfirm ^
    --clean ^
    --workpath "build\pyinstaller_work" ^
    --name "%APP_EXE_NAME%" ^
    --icon "asset\transient.ico" ^
    --version-file "build\file_version_info.txt" ^
    --add-data "asset;asset" ^
    --hidden-import matplotlib.backends.backend_tkagg ^
    --hidden-import openpyxl ^
    --hidden-import pyvisa ^
    --hidden-import _build_meta ^
    main.py
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    exit /b 1
)

echo [5/6] Staging runtime folders and config beside .exe...
set "OUT_DIR=dist\%APP_EXE_NAME%"
if not exist "%OUT_DIR%\%APP_EXE_NAME%.exe" (
    echo [ERROR] Expected executable not found: %OUT_DIR%\%APP_EXE_NAME%.exe
    exit /b 1
)

if exist "config.json" (
    copy /Y "config.json" "%OUT_DIR%\config.json" >nul
    if errorlevel 1 (
        echo [ERROR] Failed to copy config.json to %OUT_DIR%.
        exit /b 1
    )
)

for %%d in (calibration Reports Logs) do (
    if not exist "%OUT_DIR%\%%d" mkdir "%OUT_DIR%\%%d"
)

if exist "calibration\*.txt" (
    copy /Y "calibration\*.txt" "%OUT_DIR%\calibration\" >nul
    if errorlevel 1 (
        echo [ERROR] Failed to copy calibration template .txt files.
        exit /b 1
    )
)

echo   EXE ready: %OUT_DIR%\%APP_EXE_NAME%.exe

echo [6/6] Detecting Inno Setup 6 (ISCC.exe)...
set "ISCC_EXE="
for /f "delims=" %%p in ('where iscc 2^>nul') do (
    if not defined ISCC_EXE set "ISCC_EXE=%%p"
)
if not defined ISCC_EXE if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC_EXE if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC_EXE if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"

if not defined ISCC_EXE goto :no_inno
echo   Found: %ISCC_EXE%
"%ISCC_EXE%" "build\installer.iss"
if errorlevel 1 (
    echo [ERROR] Inno Setup compilation failed.
    exit /b 1
)
echo [OK] Build complete: EXE + Inno Setup installer generated in dist\.
exit /b 0

:no_inno
echo [INFO] Inno Setup 6 (ISCC.exe) not found. Skipping installer step.
echo [OK] Build complete: Standalone EXE ready at %OUT_DIR%\%APP_EXE_NAME%.exe
exit /b 0
