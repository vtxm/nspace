@echo off
rem Windows: install the speech dependencies into the Python on PATH (or pass the interpreter as %1)
set PY=%1
if "%PY%"=="" set PY=python
%PY% -m pip install -e "%~dp0.."
%PY% "%~dp0setup_speech.py" %2 %3 %4
