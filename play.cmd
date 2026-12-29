@echo off
setlocal
title Assayer
pushd "%~dp0"
".venv\Scripts\python.exe" -B -m assayer
if errorlevel 1 pause
popd
endlocal
