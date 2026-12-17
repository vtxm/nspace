"""`python -m nspace.ide [paths]` / `pythonw -m nspace.ide`: the window, as a shortcut starts it."""
import sys

from nspace.ide.launch import gui_main

sys.exit(gui_main())
