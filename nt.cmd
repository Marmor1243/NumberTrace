@echo off
rem Convenience: run  .\nt  from the project folder (no global setup needed).
call "%~dp0bin\nt.cmd" %*
exit /b %ERRORLEVEL%
