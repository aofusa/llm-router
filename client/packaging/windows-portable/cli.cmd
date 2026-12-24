@echo off
rem Run app-connector commands with the data in this folder. Example: cli.cmd status
rem Pass long or special text through stdin: type prompt.txt ^| cli.cmd ask
setlocal
call "%~dp0env.cmd"
"%ROOT%app-connector.exe" %*
exit /b %ERRORLEVEL%
