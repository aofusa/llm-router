@echo off
rem Start the app. All data stays in this folder.
setlocal
call "%~dp0env.cmd"
start "" "%ROOT%app-connector.exe"
