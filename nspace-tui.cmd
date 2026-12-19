@echo off
rem The terminal nspace IDE in this console: the projects open last time, or the folders given
rem (nspace-tui E:\path\to\folder; nspace-tui . for this one). The same as nspace with no arguments.
python -m nspace ide --tui %*
