@echo off
rem Window self-test. Run it from the desktop: SSH sessions cannot open a window.
rem The real CLIs are only displayed. Prompts go to the mock CLI. Result: smoke.json
setlocal
call "%~dp0env.cmd"
set "APP_CONNECTOR_DATA_DIR=%ROOT%smoke-data"
set "WEBVIEW2_USER_DATA_FOLDER=%ROOT%smoke-data\webview"
set "APP_CONNECTOR_SMOKE_MOCK=%ROOT%bin\mock-llm-cli.exe"
set "APP_CONNECTOR_SMOKE_REAL=1"
"%ROOT%app-connector.exe" --smoke-test "%ROOT%smoke.json"
type "%ROOT%smoke.json"
if not "%1"=="nopause" pause
