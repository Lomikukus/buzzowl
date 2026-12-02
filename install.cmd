@echo off
rem Buzzowl on Windows: double-click this file to install or start it.
rem   install.cmd            install, or start again
rem   install.cmd stop       stop; your data stays
rem   install.cmd status     what is running, and the link
rem It only starts install.ps1 next to it (see that file for what it does).
rem The window stays open afterwards so the link can be read.
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set "BUZZOWL_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %BUZZOWL_EXIT%
