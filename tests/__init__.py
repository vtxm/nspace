"""The tests never install anything on the machine (the IDE starts scripts/setup.py in the background otherwise)."""
import os

os.environ.setdefault("NSPACE_NO_SETUP", "1")
