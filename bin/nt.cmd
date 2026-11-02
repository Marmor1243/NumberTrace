@echo off
rem NumberTrace launcher. Works from any directory once this folder is on PATH, or run it directly as  .\bin\nt
rem -ExecutionPolicy Bypass applies to this one process only; no system or user execution policy is changed.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0..\scripts\nt.ps1" %*
exit /b %ERRORLEVEL%
