@echo off
setlocal
cd /d "%~dp0"
python deploy_hf.py %*
if errorlevel 1 pause
endlocal
