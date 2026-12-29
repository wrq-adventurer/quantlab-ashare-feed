@echo off
setlocal
title Assayer Web Workbench
pushd "%~dp0"
".venv\Scripts\python.exe" -B -m assayer web %*
if errorlevel 1 pause
popd
endlocal
