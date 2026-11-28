@echo off
rem ===========================================================================
rem  Desktop Gallery installer
rem
rem  Makes a "Desktop Gallery" folder in the place you choose, containing only
rem  what the app needs to run:
rem      Desktop Gallery.bat     starts the app
rem      Create shortcuts.bat    adds a Desktop shortcut
rem      app\                    the program
rem      python\                 the official Python from python.org (signed, so
rem                              Smart App Control allows it) and the libraries
rem  That folder is self-contained: copy it to another PC (or give it to someone)
rem  and it runs there straight away.
rem
rem  Downloads are kept in this setup folder (.cache) so installing again or
rem  updating is quick. You can delete this setup folder after installing.
rem
rem  Run it again (choosing the same place) to update an installed copy.
rem  Optional: pass the folder to install into, e.g.
rem      "Install Desktop Gallery.bat" "D:\Apps"
rem ===========================================================================
setlocal
cd /d "%~dp0"
set "SRC=%~dp0"
set "CACHE=%~dp0.cache"
set "UV=%CACHE%\uv.exe"
set "UV_CACHE_DIR=%CACHE%\uv-cache"
set "UV_VERSION=0.13.9"
set "PYVER=3.12.10"
set "PYTAG=312"
set "PYZIP=%CACHE%\python-%PYVER%-embed-amd64.zip"

echo.
echo  ============================================================
echo    Desktop Gallery - install
echo  ============================================================
echo.

rem ---------------------------------------------------------------- where to
set "PARENT=%~1"
if not "%PARENT%"=="" goto have_parent
echo  Choose where to put the app (a "Desktop Gallery" folder is made there)...
for /f "usebackq delims=" %%D in (`powershell -NoProfile -STA -ExecutionPolicy Bypass -Command "try { Add-Type -AssemblyName System.Windows.Forms; $d=New-Object System.Windows.Forms.FolderBrowserDialog; $d.Description='Choose where to install Desktop Gallery. A Desktop Gallery folder will be made inside the folder you pick.'; $d.ShowNewFolderButton=$true; $p=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Programs'; if (Test-Path $p) { $d.SelectedPath=$p }; if ($d.ShowDialog() -eq 'OK') { $d.SelectedPath } else { 'CANCEL' } } catch { }"`) do set "PARENT=%%D"
if /i "%PARENT%"=="CANCEL" (
    echo  Cancelled - nothing was installed.
    goto end_pause
)
if not "%PARENT%"=="" goto have_parent
rem The folder window couldn't be shown: ask in this window instead.
set "PARENT=%LOCALAPPDATA%\Programs"
echo  Type the folder to install into, or press Enter for:
echo    %PARENT%
set /p "TYPED=  Folder: "
if not "%TYPED%"=="" set "PARENT=%TYPED:"=%"
:have_parent
if "%PARENT:~-1%"=="\" set "PARENT=%PARENT:~0,-1%"
rem Picked an existing install itself? Then update that one instead of nesting a new folder in it.
if exist "%PARENT%\app\main.py" (
    set "DEST=%PARENT%"
) else (
    set "DEST=%PARENT%\Desktop Gallery"
)
echo  Installing to: %DEST%
echo.
if not exist "%DEST%" mkdir "%DEST%"
if not exist "%DEST%" (
    echo  Can't create that folder. Pick a folder you're allowed to write to.
    goto fail
)
if not exist "%CACHE%" mkdir "%CACHE%"

rem ---------------------------------------------------------------- downloads (kept in .cache)
if exist "%UV%" goto have_uv
echo [1/4] Downloading the installer tool (uv %UV_VERSION%)...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;" ^
  "$zip=Join-Path $env:CACHE 'uv.zip';" ^
  "Invoke-WebRequest -UseBasicParsing -Uri ('https://github.com/astral-sh/uv/releases/download/' + $env:UV_VERSION + '/uv-x86_64-pc-windows-msvc.zip') -OutFile $zip;" ^
  "Expand-Archive -Path $zip -DestinationPath (Join-Path $env:CACHE 'uvtmp') -Force;" ^
  "Get-ChildItem -Path (Join-Path $env:CACHE 'uvtmp') -Recurse -Filter 'uv.exe' | Select-Object -First 1 | Copy-Item -Destination $env:UV -Force;" ^
  "Remove-Item $zip -Force; Remove-Item (Join-Path $env:CACHE 'uvtmp') -Recurse -Force"
if not exist "%UV%" (
    echo  Could not download uv. Check your internet connection, or whether a
    echo  firewall / antivirus blocks PowerShell downloads from github.com.
    goto fail
)
:have_uv
if exist "%PYZIP%" goto have_pyzip
echo [2/4] Downloading the official Python %PYVER% from python.org...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;" ^
  "Invoke-WebRequest -UseBasicParsing -Uri ('https://www.python.org/ftp/python/' + $env:PYVER + '/python-' + $env:PYVER + '-embed-amd64.zip') -OutFile ($env:PYZIP + '.part');" ^
  "Move-Item ($env:PYZIP + '.part') $env:PYZIP -Force"
if not exist "%PYZIP%" (
    echo  Could not download Python. Check your internet connection, or whether a
    echo  firewall / antivirus blocks PowerShell downloads from python.org.
    goto fail
)
:have_pyzip

rem ---------------------------------------------------------------- Python + libraries
set "PYDIR=%DEST%\python"
set "SITE=%PYDIR%\Lib\site-packages"
set "REQH="
for /f "usebackq delims=" %%H in (`powershell -NoProfile -Command "(Get-FileHash -Algorithm SHA1 -LiteralPath (Join-Path $env:SRC 'requirements.txt')).Hash"`) do set "REQH=%%H"
set "MARK=%PYVER%-%REQH%"
set "DONE="
if exist "%PYDIR%\.installed" set /p DONE=<"%PYDIR%\.installed"
if /i "%DONE%"=="%MARK%" if exist "%PYDIR%\pythonw.exe" (
    echo [3/4] Python and the libraries are up to date.
    goto have_libs
)
echo [3/4] Setting up Python and the app's libraries (about 400 MB, a few minutes)...
if exist "%PYDIR%" rmdir /s /q "%PYDIR%"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop';" ^
  "Expand-Archive -Path $env:PYZIP -DestinationPath $env:PYDIR -Force;" ^
  "Set-Content -Path (Join-Path $env:PYDIR ('python' + $env:PYTAG + '._pth')) -Encoding ASCII -Value @(('python' + $env:PYTAG + '.zip'), '.', 'Lib\site-packages', 'import site');" ^
  "New-Item -ItemType Directory -Force -Path $env:SITE | Out-Null;" ^
  "$sig=Get-AuthenticodeSignature (Join-Path $env:PYDIR 'python.exe');" ^
  "Write-Host ('      python.exe signature: ' + $sig.Status + ' (' + $sig.SignerCertificate.Subject + ')')"
if not exist "%PYDIR%\python.exe" goto fail
"%UV%" pip install --python "%PYDIR%\python.exe" --target "%SITE%" -r "%SRC%requirements.txt"
if errorlevel 1 goto fail
>"%PYDIR%\.installed" echo %MARK%
:have_libs

rem ---------------------------------------------------------------- the app itself
echo [4/4] Copying the app...
robocopy "%SRC%files\app" "%DEST%\app" /MIR /XD __pycache__ /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto fail
copy /y "%SRC%files\Desktop Gallery.bat" "%DEST%\" >nul || goto fail
copy /y "%SRC%files\Create shortcuts.bat" "%DEST%\" >nul || goto fail
copy /y "%SRC%README.md" "%DEST%\README.md" >nul

echo.
echo  Installed in: %DEST%
echo.
choice /c YN /m "  Put a Desktop Gallery shortcut on the Desktop"
if errorlevel 2 goto skip_shortcuts
call "%DEST%\Create shortcuts.bat" quiet
:skip_shortcuts
echo.
echo  Done. Start the app with "Desktop Gallery.bat" in that folder (or the Desktop shortcut).
echo  The folder is self-contained: copy it to another PC to use it there.
echo  You can delete this setup folder now (keep it if you want quick reinstalls).
start "" explorer "%DEST%"
goto end_pause

:fail
echo.
echo  *** Install failed - see the messages above. ***
echo  You can run the installer again; finished downloads are reused.
:end_pause
echo.
pause
endlocal
