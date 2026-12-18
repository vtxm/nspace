"""The execviz player (from exec-visualizer, adapted here: no header, no scenario list; the IDE tells it what to show).

The player's files are this folder (index.html, src/, vendor/, tools/). The scenarios the agent writes and their
voice-over are the user's data, not the program's: <nspace data>/visualizer/{scenarios,audio,export}; the tools find
them through the EXECVIZ_DATA environment variable.
"""
from __future__ import annotations

from pathlib import Path

VIEWER = Path(__file__).resolve().parent


def data_dir(config=None) -> Path:
    """<the service's data folder>/visualizer ([service] data_dir of the config, else the OS per-user data folder)."""
    if config is None:
        from nspace.config import Config
        config = Config.load()
    return Path(config.data_dir) / "visualizer"
