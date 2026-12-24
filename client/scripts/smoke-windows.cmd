@echo off
rem Window self-test. Run it from the desktop: SSH sessions cannot open a window.
rem Result: .work\smoke-windows.json. The real claude / grok are only displayed; no prompt is sent.
cd /d "%~dp0\..\.."
set APP_CONNECTOR_DATA_DIR=%CD%\.work\smoke-data-%RANDOM%
set APP_CONNECTOR_SECRET_STORE=file
set APP_CONNECTOR_SMOKE_MOCK=%CD%\.work\target\debug\mock-llm-cli.exe
set APP_CONNECTOR_SMOKE_REAL=1
.work\target\debug\app-connector.exe --smoke-test .work\smoke-windows.json
type .work\smoke-windows.json
pause
