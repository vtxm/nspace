@echo off
rem The terminal nspace IDE in this console: the projects open last time, or the folders given
rem (nspace-tui E:\path\to\folder; nspace-tui . for this one). The same as nspace with no arguments.
rem First what this machine lacks is installed (scripts\setup.py: only the missing; with all there, no network).
python "%~dp0scripts\setup.py" --quiet
python -m nspace ide --tui %*
