"""nspace IDE: a fast editor frontend for nspace.

- `core.py`    the logical core shared by every view (window and terminal): projects, files, tabs, navigation
               history, recent files, the project / commit tree, git history and diffs, code navigation through
               the nspace service (with a local ripgrep fallback), the agent's editor commands.
- `server.py`  the core for the window view: WebSocket RPC + static files.
- `launch.py`  `nspace ide [paths]`: one instance per user; a second call opens its paths in the running one.
- `web/`       the window view (CodeMirror 6, no framework).

Startup is the first requirement: nothing is scanned or indexed at start; the tree lists a folder when it is opened;
per-project state lives in <user data>/ide/projects/<project>/ and is created only when there is something to keep.
"""
