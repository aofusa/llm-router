@echo off
rem Start app-connector without a window. It keeps running after an SSH session ends.
rem WMI starts it outside the session. Nothing is registered. Stop: cli.cmd serve --stop
setlocal
set "HERE=%~dp0"
powershell -NoProfile -NonInteractive -Command "$r = $env:HERE; $c = 'cmd /d /c ' + [char]34 + [char]34 + $r + 'cli.cmd' + [char]34 + ' serve > ' + [char]34 + $r + 'serve.log' + [char]34 + ' 2>&1' + [char]34; exit (Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $c; CurrentDirectory = $r }).ReturnValue"
if errorlevel 1 exit /b 1
for /l %%i in (1,1,20) do (
  call "%~dp0cli.cmd" status >nul 2>&1 && goto ready
  ping -n 2 127.0.0.1 >nul
)
type "%~dp0serve.log"
exit /b 1
:ready
call "%~dp0cli.cmd" status
