@echo off
setlocal
chcp 65001 >nul
set "WORKBENCH_PY=%LOCALAPPDATA%\CiXingKnitOCR\gradio-env\Scripts\python.exe"
if not exist "%WORKBENCH_PY%" (
    echo 本机未找到工艺单工作台的 Gradio 环境。
    pause
    exit /b 1
)
pushd "%~dp0"
"%WORKBENCH_PY%" -B -u -X utf8 "%~dp0workbench.py" %*
set "WORKBENCH_EXIT=%errorlevel%"
popd
if not "%WORKBENCH_EXIT%"=="0" pause
exit /b %WORKBENCH_EXIT%
