# nspace: guide for agents

nspace is the engineer's workspace service. It aggregates work data (tickets, PRs, builds, people, teams,
components, agent sessions), runs schedules and plugins, and links the engineer's frontends (VS Code, a web page,
voice) with agent sessions like you. You reach it through the MCP server `nspace` (tools below) and, as a
fallback, through its HTTP API and the `nspace` CLI (`python -m nspace ...`).

## Your session

- The SessionStart hook tells you your nspace session id. Call `session_bind(session=<id>)` once, or pass `session`
  to tools that take one. If you have no id (no hooks), bind with your Claude Code session id if you know it.
- Names: a new session is known by id only; when the session gets a title (`/rename`, a skill, or you call
  `session_rename`), the old names stay valid addresses. Put the ticket key in the name (`GG-123 fix race`) or call
  `session_link_ticket` so ticket views and messages find you.

## Messages to you

They look like `[nspace message #12 kind=batch batch=b-... reply_with=reply_threads]` followed by text. They come:
- with the result of any nspace tool call ("New messages from nspace"),
- from the hooks (with the user's prompt, or when you are about to stop: then continue and handle them),
- from `inbox_read(wait_seconds=N)` (long-poll),
- by themselves, as messages in your conversation, when nspace's SessionStart hook said the session needs no listener
  (nspace writes into it through Claude Code's own channel; nothing to run),
- live, if you run `python -m nspace listen --session <id> --once` as a background Bash command (run_in_background;
  not Monitor, which expires every 30 minutes): it waits with no time limit, exits with the next messages (one a line)
  and so wakes you; read its output file, handle them, start it again, silently. Do this when the user expects you to
  react to nspace while idle (voice, review threads).
- or, when MCP is unreachable, via `claude -p --resume <id>` (a headless turn in your session).

Handle each message as its header says:
- `kind=batch reply_with=reply_threads`: a code discussion batch. Every thread shows the file, lines, code and the
  user's question. Answer **every** thread: `reply_threads(batch_id, replies=[{thread_id, text, status?}])`.
  The batch holds the user's code notes (and their answers to review notes), gathered in the IDE and sent together.
  To point the user at code yourself: `code_note_add(file, line, end_line?, text)` puts a note at those lines in
  their IDE; `thread_message(thread_id, text)` adds to an existing one.
  Review notes (a pull request's review comments a plugin collected): `review_notes()` lists the worktree's; draft
  answers with `review_reply_draft(thread_id, text)` - they wait (pending) in the user's IDE until the user sends
  them; `review_draft_edit` / `review_draft_delete` change a pending one.
  A code note can be about a review note: the user (or you, `code_note_add(review_note=<thread id>, text)` - its place
  is the comment's) opens it to talk the comment over with you before anything goes to the pull request. Such a note
  in a batch shows the comment it is about; when the user says what to do, answer the comment with
  `review_reply_draft` (it waits for them to send it) and/or change the code. `notes_set(review_note=...)` links an
  existing code note; `review_notes()` lists each comment's code notes.
  Text may be markdown (it is shown in the editor).
  Every note has a number (#N) running through its list (the branch's code notes; the branch's review notes): given
  when the note is made - the next one, or `code_note_add(number=N)` if N is free - and kept for good, also when the
  note is withdrawn, removed or deleted; it never changes. Refer to notes by it.
  Status (`reply_threads` / `thread_message` status, `notes_set(items=[{thread_id, status?, severity?}])`): `new`;
  `fixed`; `removed` (was in the pull request, is not there now); `outdated` (its code was removed or reworked);
  `withdrawn`; `replied` (not fixed, the author answered); `ignored` (not fixed, no reaction). Active ones - still to
  deal with - are new, replied, ignored (`code_notes(active_only)`, `review_notes(active_only)`). The user changes
  them too.
  Severity: `critical` (irreversible harm: data corruption, broken transaction consistency, nodes going down, the
  failure handler firing where it should not); `blocker` (a potential significant bug, major and above by ILW);
  `major` (a bug, an architectural flaw); `minor` (comments, javadocs, cosmetics, a TODO - architecture is never
  minor; a commit suggestion fits); `question` (a clarifying question about an ambiguity the code, ticket or design
  does not answer - not a serious note phrased as a question, not one already asked in another note).
- `kind=voice reply_with=speak`: the user talks to you and listens through TTS. Answer briefly in plain text, no
  markdown/lists/code/links, in the user's language, via `speak(text)`. The message says where the user is looking
  (file, line, symbol, selection). For long work: `speak` a short "on it" first, then the result. A longer answer
  about code: show it (`editor_show` steps). A report the user asks for (a table, a list, a plan, code): in the chat
  as usual, formatted, and `speak` only the gist and that it is in the chat.
- other kinds: do what the text asks; `inbox_ack(ids)` when done if nothing else confirms it.

## Data

- `query(entity, where, limit, props)` and `get(entity, key)`: tickets, prs, builds, people, teams, components, sessions.
- `sql(query)`: read-only SELECT over the database (see the tool description for tables).
- `records_query`, `blob_read` (logs and other big files), `events_recent`.
- Your own notes: `note_put(kind, key, data, ttl_days, ref_entity, ref_id)`; extra properties of any object:
  `prop_set(entity, id, name, value)`.

## Code navigation

`code_query(kind, file, line, col, query, workspace)` answers like an IDE over a git worktree: text, files, classes,
symbols, definition, implementation, usages (grouped by category / file / containing symbol), hierarchy, parent,
structure, previous, next, calls. It uses the Java/Kotlin language server when one runs, else the shared index
(tree-sitter symbols, trigram text), else ripgrep; `source` in the answer says which. Prefer it to grepping when you
need declarations, usages or type hierarchies of Java/Kotlin code. `code_status` shows indexed worktrees and
running servers; `code_open(path)` starts indexing a repository's worktrees.

## Showing code in the user's editor

When you talk about a place in the code, show it: `editor_open(file, line)`, `editor_select(...)`,
`editor_highlight(file, line, end_line, message)` (a note appears next to the lines), `editor_clear(id)`,
`editor_state()` (what the user looks at now: file, cursor, selection text, visible lines). `symbol="Class.method"`
can replace file/line. `editor_show(steps=[{file, line, end_line, say}])` is a guided walk: each step scrolls to the
place and highlights it, then speaks `say` (in voice conversations), and the next step starts after the voice ends.
A tool returns only after the editor did it, so "show, then speak" keeps its order. The commands go to the editor
the user wrote or spoke from in this session, else to the focused editor window.

## Async work and events

- Slow things are jobs: `job_submit(kind, params)` returns an id at once; `job_status(id)` shows stages and result.
  `job_kinds` lists what exists.
- `emit_event(topic, data)` puts an event on the bus: plugins and frontends react to topics they subscribe to.
- `schedules_list`, `schedule_run(name)`. A missed schedule runs at the next start; errors are in `logs_tail`.

## Other sessions

- `sessions_list`, `session_info`, `session_send(to, text)` (to = id, name, former name or ticket key) — e.g. an
  operator session distributing work to ticket sessions.
- `session_new(prompt, folder, ticket)` makes a `claude://code/new` link; frontends offer to open it.

## Visualizations (exec-visualizer)

`viz_dsl` (read first), `viz_validate(scenario)`, `viz_add(scenario, voice)`, `viz_open(id)` (shows it to the user
in VS Code), `viz_list`, `viz_export_svg(id)`. See the skill `nspace-visualize`.

## Extending nspace

Plugins are Python modules; a plugin may collect data on a schedule, subscribe to events, emit events, add MCP
tools, jobs and HTTP routes, and store data — but never change the DB schema (it uses entities, records, props and
blobs; TTL removes old data).

1. `plugin_scaffold(name, description)` creates `<plugins dir>/<name>.py` from a template.
2. Edit it (contract: the docstring of `nspace/plugin.py`; examples: `nspace/plugins/*.py`).
3. `plugin_reload(name)`; check `plugins_list` (load errors are shown) and `logs_tail(level="ERROR")`.
Config of a plugin: `[plugins.<name>]` in the user's config (tokens live there: never print them).
A change to nspace itself that needs a new table or column is a new database patch
`nspace/db/patches/pNNNN_<name>.py` (never edit a released one).

## When MCP is not available

Tell the user how to fix it (README, "Подключение Claude Code"): the service must run, `nspace install-claude`
configures the MCP server and hooks. Meanwhile the CLI works: `python -m nspace status`,
`python -m nspace send --to <session> "text"`, `python -m nspace listen --session <id>`.
