---
name: nspace
description: Work with the nspace workspace service - bind the session, handle "[nspace message ...]" blocks (code review batches, voice, events), query tickets/PRs/builds/sessions, run jobs, message other sessions, extend nspace with plugins. Use when a message from nspace arrives or the user mentions nspace, review threads, or the workspace.
---

# nspace

1. If the SessionStart context gave you an nspace session id and you have not bound it yet, call the MCP tool
   `session_bind(session=<id>)`. If the nspace tools are missing, tell the user to run the service and
   `python -m nspace install-claude` (README, "Подключение Claude Code"); meanwhile use the CLI (`python -m nspace ...`).
2. Read `nspace_help` once per session when you need more than the basics below.
3. Handle each `[nspace message #N kind=... reply_with=...]` block as its header says:
   - `reply_with=reply_threads`: answer every thread of the batch with `reply_threads(batch_id, replies=[{thread_id, text}])`.
     Look at the code at the given file and lines in the workspace before answering. Mark a thread
     `status: "resolved"` only when the question is fully answered or the change is done.
   - `reply_with=speak`: see the skill `nspace-voice`.
   - otherwise do what it asks; `inbox_ack([N])` when done.
4. If nspace's SessionStart hook said this session needs no listener, messages come in by themselves (nspace writes
   into the session through Claude Code's own channel): start nothing. Otherwise, when the user wants you to react to
   nspace while you are idle (review threads, voice), start
   `python -m nspace listen --session <id> --once` as a background Bash command (run_in_background; not Monitor, which
   expires every 30 minutes): it exits with the next messages, one a line, which wakes you; read its output file,
   handle them, start it again. Silently: no word to the user about the listener.
5. Keep your session findable: the ticket key in the session name, or `session_link_ticket(ticket)`.
6. To extend nspace or the nspace IDE (tools, windows, commands): the skill `nspace-plugin-dev` (`plugin_scaffold` →
   edit → `plugin_check` / `plugin_logs`; the reference is `plugin_api`). Drive the IDE with `ide_command` / `ide_view`.
