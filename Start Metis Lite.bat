@echo off
chcp 65001 >nul
rem Starts Métis and opens it in the browser. Double-click this file, or the "Métis" shortcut on the Desktop.
title Métis
cd /d "%~dp0"
where pythonw >nul 2>nul
if errorlevel 1 goto nopython
python -c "import metis_lite.app" >nul 2>nul
if errorlevel 1 goto broken
start "" pythonw -m metis_lite.app
exit /b 0

:nopython
echo.
echo   Métis needs Python, and Python was not found on this PC.
echo   Install Python 3.11 or newer from python.org. During setup, tick
echo   "Add python.exe to PATH". Then double-click Métis again.
echo.
pause
exit /b 1

:broken
echo.
echo   Métis could not start: its files in this folder are incomplete.
echo   Download the program again, then double-click Métis.
echo.
pause
exit /b 1
