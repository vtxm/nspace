@echo off
rem Starts the nspace IDE window without a console (double click, or: nspace-ide.cmd E:\path\to\folder).
rem First what this machine lacks is installed (scripts\setup.py: only the missing; with all there, no network).
cd /d "%~dp0"
python scripts\setup.py --quiet
start "" pythonw -m nspace.ide %*
