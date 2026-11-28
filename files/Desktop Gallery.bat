@echo off
rem Starts Desktop Gallery. Everything it needs is in this folder (app\ and python\),
rem so the folder can be copied to another PC and run there.
if not exist "%~dp0python\pythonw.exe" (
    echo The python folder is missing. Copy the whole "Desktop Gallery" folder, or install again.
    pause
    exit /b 1
)
start "" "%~dp0python\pythonw.exe" "%~dp0app\main.py" %*
