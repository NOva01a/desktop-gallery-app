@echo off
rem Puts a "Desktop Gallery" shortcut, with the app's icon, on the Desktop.
rem Run it again after moving or copying this folder.
setlocal
set "APPDIR=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop'; $sh=New-Object -ComObject WScript.Shell; $dir=$env:APPDIR.TrimEnd('\'); $q=[char]34;" ^
  "$l=$sh.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Desktop Gallery.lnk'));" ^
  "$l.TargetPath=(Join-Path $dir 'python\pythonw.exe'); $l.Arguments=($q + (Join-Path $dir 'app\main.py') + $q);" ^
  "$l.WorkingDirectory=$dir; $l.IconLocation=(Join-Path $dir 'app\dgallery\app.ico'); $l.Description='Desktop Gallery'; $l.Save();" ^
  "$old=Join-Path ([Environment]::GetFolderPath('Programs')) 'Desktop Gallery.lnk'; if (Test-Path $old) { Remove-Item $old -Force }"
if errorlevel 1 (
    echo.
    echo  Couldn't create the shortcut. You can still start the app with "Desktop Gallery.bat".
) else (
    echo  Added "Desktop Gallery" to the Desktop.
)
if /i not "%~1"=="quiet" pause
endlocal
