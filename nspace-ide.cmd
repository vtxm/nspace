@echo off
rem Starts the nspace IDE window without a console (double click, or: nspace-ide.cmd E:\path\to\folder)
cd /d "%~dp0"
start "" pythonw -m nspace.ide %*
