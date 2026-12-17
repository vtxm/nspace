@echo off
rem Adds "nspace IDE" to the Start menu and the desktop (right click it -> Pin to taskbar).
rem Run it with the Python that has nspace installed (pip install -e .[ide]).
cd /d "%~dp0.."
python -m nspace ide --install-shortcut --desktop
echo.
pause
