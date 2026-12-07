@echo off
setlocal
chcp 65001 >nul
where python.exe >nul 2>nul
if errorlevel 1 goto launcher
python.exe -B -X utf8 "%~dp0run_sheet.py" %*
goto finished
:launcher
py.exe -3 -B -X utf8 "%~dp0run_sheet.py" %*
:finished
set "sheet_rc=%errorlevel%"
if not defined CIXING_NO_PAUSE pause
exit /b %sheet_rc%
