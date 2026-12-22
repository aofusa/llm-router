@echo off
rem Windows の画面の自己診断。SSH では窓を作れないので、デスクトップから実行する。
rem 結果は .work\smoke-windows.json に残る。実物の claude / grok は表示だけ確かめ、依頼は送らない。
cd /d "%~dp0\.."
set APP_CONNECTOR_DATA_DIR=%CD%\.work\smoke-data-%RANDOM%
set APP_CONNECTOR_SECRET_STORE=file
set APP_CONNECTOR_SMOKE_MOCK=%CD%\.work\target\debug\mock-llm-cli.exe
set APP_CONNECTOR_SMOKE_REAL=1
.work\target\debug\app-connector.exe --smoke-test .work\smoke-windows.json
type .work\smoke-windows.json
pause
