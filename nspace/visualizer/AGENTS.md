# AGENTS.md — how an agent uses execviz

execviz shows how a distributed-systems execution unfolds (a bug or a normal run), step by step, in 3D (and a 2D debug view), with an
optional Russian voice-over. Everything runs locally; nothing needs a server or the internet at view time.
The tool must stay product-neutral: no product-specific types or names in the code, schema or docs.

## In nspace: the tools, and which visualization for which request

Every scenario has a `title` (required): a short human name in the user's language, what the chat's link and its
Files → Visualizations list show ("Гонка при остановке узла", not the id).

You work through nspace's MCP tools, not the scripts: `viz_dsl` (this guide and the format), `viz_source` (the
files and changed blocks of a change), `viz_validate`, `viz_add` (save, voice, open), `viz_list`, `viz_open`
(`id`, optional `step`, `alternative`), `viz_export_svg`. Scenarios are saved in the user's data folder, never in a
project. The IDE plays a scenario in its Visualization window (under the editor); the code of a diff scenario's
steps opens in the editor itself: a diff tab per file, the step's lines lit, the call a transition goes through
blinking, the tab of the next file blinking before the view moves to it.

- **"Show the bug" / "how it breaks"**: `kind: "bug"`, ending in the `violation`.
- **"Show how it should work" / the correct run**: `kind: "normal"` (or `"proof"` for a design with claims).
- **Both, the bug and its fix**: one scenario with the bug as the baseline and the fix as an alternative
  (`kind: "normal"`), see "Variants" below; `viz_open {"id", "alternative": "<fix id>"}` shows the fix. Two separate
  scenarios are fine when the runs differ in most steps.
- **A change of code** (`kind: "diff"`, below): pick the `source` by what the user points at:

| the user asks about | source |
|---|---|
| what is not committed yet (all of it) | `{"mode": "worktree", "repo": R}` |
| what is about to be committed (staged) | `{"mode": "staged", "repo": R}` |
| one commit | `{"mode": "commit", "repo": R, "commit": "<hash>"}` |
| two commits (a range, as they are) | `{"mode": "commits", "repo": R, "base": "<older>", "head": "<newer>"}` |
| a branch against another (what it adds, as a PR shows it) | `{"mode": "branches", "repo": R, "base": "main", "head": "<branch>"}` |
| a patch / .diff file | `{"mode": "patch", "repo": R, "patch": "<file>", "base": "HEAD"}` (`"base": "worktree"`: over the files as they are now) |
| a pull request | `{"mode": "pr", "repo": R, "pr": 123, "into": "main"}` |

`R` is the project's absolute path; give every path absolute. The IDE's message context tells you what the user
looks at (`focus`: the commits selected in the history, the diff tab and its versions): take the hashes from there.
Call `viz_source` with the source first: it lists the changed files and blocks with their line numbers on both sides.

## Make a scenario from a ticket or a task

1. Read `viewer/DSL.md` (the `execviz/1` format: actors, objects, ops, and a recipe "Writing a scenario from a ticket").
   The JSON Schema is `viewer/schema/execviz.schema.json`.
2. Write the scenario JSON. Conventions:
   - `id` is the ticket id (letters, digits, `.`, `_`, `-`), e.g. `BUG-123`.
   - `title`, `initial` and every step `text` in **Russian**, short spoken sentences, narration style.
     Keep the specific English terms as they are (`heartbeat`, `write-ahead log`, `leader election`,
     `ERR_TIMEOUT`); do not translate them. The voice reads exactly the step text.
   - Names inside `actors` / `objects` / op labels stay short and English.
   - `kind` is required. `"bug"`: the last step has `"result": true` and a `violation` on the entities that show
     the bug. `"normal"` (a run that works): the last step has `"result": true` and a `success` on what it achieves;
     no `violation`. Example: `viewer/test/fixtures/normal.json`.
     `"proof"` (a correct design): name the key events with `"ev"`, give `"claims"` (`before` / `concurrent`)
     that the compiler checks on the happens-before graph; model concurrent threads as separate actors, use `"by"`
     for who does an op and `"after"` for a continuation or a read that saw a write. Example:
     `viewer/scenarios/IGN-VACUUM.json`. Nest actors as they really are (node → engine → pool → thread): the
     player zooms into nested frames by itself.
   - Messages: `request` / `response` (with `re`, the request's id) for an exchange of information within one
     interaction (a call and its result, a read of remote state; both may be in one step, the response then flies after
     the request); `send` for a standalone message. Messages of one step otherwise fly at the same time.
   - Write `initial` as `<actor id> — <role>; <actor id> — <role>.`: the intro (each actor ringed and named
     before step 1) is built from it. Override per actor with `"intro": {"A": "..."}`.
   - Do not add `pronounce` for ordinary English words: the dictionaries already read and stress them. Only if a term
     is read badly (check `python tools/translit.py --explain word`), add `"pronounce": {"word": "сл+ово"}` with `+` before
     the stressed vowel; a value without `+` is stressed by the Russian model (`commit` → к+оммит), the validator warns.
3. Send it to the one entry point (validates, saves `viewer/scenarios/<id>.json`,
   makes the voice-over by default):

   ```
   cd viewer
   python tools/add.py scenario.json          # or: python tools/add.py - < scenario.json
   ```

   Input may also be an envelope: `{"scenario": {...}, "voice": false, "speaker": "kseniya", "overwrite": true}`.
   stdout is exactly one JSON object: `ok`, `id`, `file`, `created`, `steps`, `errors`, `warnings`, `voice`.
   Exit codes: 0 done · 1 invalid (read `errors`, fix, resend; nothing was written) · 2 file exists with other
   content (resend with `"overwrite": true` only if replacing is intended) · 3 saved, voice failed (`voice.error`).
4. Only validate: `node tools/validate.js < scenario.json`. Check all: `node tools/check.js`.
5. To attach the animation to a ticket (people without the tool): `node tools/export-svg.js <ID>` writes
   `viewer/export/<ID>.svg` — the 2D view with captions and the step list, CSS-animated, no sound, tens of KB
   (with alternatives: one file per run, `<ID>.baseline.svg`, `<ID>.<alternative>.svg`).

6. To look at a scenario without a browser (a terminal, an SSH session): `node tools/term.js <ID>` plays the 3D view as real
   pixels (sixel or kitty graphics; braille characters where the terminal has no graphics); `node tools/term.js <ID>
   --frame N --cell 10x20` prints the picture at the end of step N.

## Alternatives: a fix, a design variant, the code after a change

Any scenario may show up to two **alternatives** next to its **baseline** (see "Alternatives" in `viewer/DSL.md`):
`"baseline": {"name": ...}`, `"alternatives": [{"id", "name", "kind", "actors"?, "objects"?, "without"?}]`, and steps
that differ written as `{"baseline": step, "<alternative id>": step | null}` (a run without its key does the
baseline's step). Choose them by the kind:
- `bug`: the baseline is what the code does now (the ticket); an alternative is a proposed **fix** (`kind: normal`,
  with its own `success`). Show a fix when the ticket or the analysis suggests one; two fixes if two are discussed.
- `normal` / `proof`: alternatives are **design variants** (another lock policy, a queue with one writer instead of
  shared writes). A variant may have other actors: give them in `alternatives[].actors` / `objects`, and list what it
  drops in `without`.
- `diff`: the baseline is the code before the change, the alternative `after` is the PR (below).
Names are short chip labels in Russian (`"Фикс: lock на cnt"`, `"до PR"`); the step texts of each run are spoken.

**Narration** (how the story tells the alternatives; the player's user may switch it). The mode follows only from
`narration.blocks` (blocks: inline, none: sequential); what follows is a recommendation, the validator does not check it:
- if an alternative differs in **fewer than half of the steps** and **each stretch where it differs is at most 4
  steps**, give `"narration": {"blocks": [{"alternative", "from", "to", "intro", "outro"}]}` (one block per stretch,
  `from`/`to` are 1-based row numbers): the story tells it inline, right after the baseline's steps `from..to`, between
  a short `intro` ("А теперь те же шаги с фиксом: ...") and `outro` ("Возвращаемся к исполнению без lock.");
- otherwise give no blocks: the default is sequential, the whole baseline, then each alternative from its step 1.
Examples: `viewer/scenarios/IGN-LOCKS.json` (inline), `viewer/scenarios/RACE-1.json` (inline: a common first step, then
one block with the fix).

## Make diff scenarios from a change (PR, commits, uncommitted edits)

A diff scenario (`"kind": "diff"`, see "Diff" in `viewer/DSL.md`) is a scenario with the alternative `after`: one list
of steps, common ones (plain steps), changed ones (`{"baseline": step, "after": step}`), and steps only in the old or
only in the new code (`"after": null` / `{"after": step}`). It compiles into two runs, `baseline` and `after`, each
with its own `kind` (`"baseline": {"kind", "name": "до PR"}`, `"alternatives": [{"id": "after", "name": "после PR",
"kind"}]`), so either version can be shown as correct or as buggy. A fix is baseline `bug`, `after` `normal`; a PR
that brings in a race is baseline `proof|normal`, `after` `bug`. (The old `"runs": {"now", "after"}` and `"now"` keys
still compile, with a warning.) Steps point at lines on either side of the diff with
`"code": ["File.java@before:120-140", "File.java@after:150-170"]`. Do not try to cover a whole PR in one scenario.

1. Choose the source (`"source"` in the scenario): the table above. Also `{"mode": "files", "root": "<dir>", "patch":
   "<file>"}` (a folder with the old files plus a patch) and `{"mode": "pr", "github": "owner/repo", "pr": 123, "dir":
   "<dir>"}` (downloads a PR once). Add `title`, `pr`, `base`, `head` for the labels.
2. See what the change touches: `viz_source {"source": ...}` lists every changed block with its method and its line
   numbers on both sides.
3. Pick the paths worth a scenario: the main path of the change, plus each case with its own concurrency, async or
   cross-node behaviour (a future chain, a lock, a recovery or a stale-primary path). Read the code on both sides
   before you write the steps.
4. Write the steps as one list. Give each step that executes code its `code` refs with the real line numbers; refs to
   unchanged lines of a changed file are fine (the caller, the lock around the change). Model nested actors as they
   are (node → listener → thread) so the top-level view reads as the big picture and the player zooms into the part
   that changed. Use `"after": null` and `{"after": ...}` rows for what the change removes and adds.
   Where a step's code calls into the next step, add `"transition": {"line": N, "text": "theCall"}` to its variant
   (`file` optional, default: the step's first code ref); the compiler checks the text is on that line, the player
   lights the call and moves the code view to the next step.
5. Send it through `viz_add` as usual. It validates the refs against the source (file, side, line range) and
   `tools/srcfile.js` writes the code next to it as `scenarios/<ID>.src.js`. The voice is
   made per row (`step-NN`, `baseline-NN`, `after-NN`, and `narr-NN-intro/outro` for narration phrases).
   `node tools/export-svg.js <ID>` writes `<ID>.baseline.svg` and `<ID>.after.svg`.
6. For a large PR, make one top-level scenario of the main path plus scoped ones (ids `<PR id>` and
   `<PR id>-<CASE>`), e.g. `IGN-7527` with `IGN-27494-EXPIRED`.

## Voice-over

- Silero TTS on CPU, settings in `viewer/voice.ini` (speaker `kseniya` by default; `format = opus` writes `.ogg`).
- First-time install on a machine: `viewer/setup.bat` or `python tools/setup.py` (CPU torch, silero, cmudict, soundfile, model download).
- Regenerate one scenario: `python tools/voice.py <ID>`; see what will be read: `python tools/voice.py <ID> --print`.
- English words are transliterated deterministically (`tools/translit.py`) with Silero stress marks: a pronunciation
  lexicon (CMUdict, then misaki's US lexicon), else a split into lexicon words and English endings, else letter rules.
  Above the dictionaries: `tools/it-lexicon.txt`, general IT words read the way developers say them (id → ай+ди,
  json → дж+ейсон); only general words there, never product terms. A single word of one scenario: `pronounce`.
  `python tools/translit.py --explain word`.
  Do not regenerate voice for all scenarios unless asked; it takes time.

## Embed the player

`ExecViz.mount(element, options)` (`viewer/src/app.js`) puts a player into any element (options `version` /
`alternative` and `narration`, commands `execviz.setAlternative` / `execviz.setNarration`); everything stays under the root
`.execviz` (no ids, no global CSS). A page, iframe or webview that is only the player uses `index.html` (`src/boot.js`)
with URL / `data-*` options and talks `execviz.*` postMessage: commands in, events out, including `execviz.code` (the
file, lines and substrings of each step, for an editor). Options, API and the message tables: README, "Встраивание".
Examples: `viewer/embed/` (page.html, iframe.html, vscode/). Keep it CSP-clean: no inline scripts or handlers, no
`style=""` in markup (set `element.style`), no eval; `test/embed.test.js` checks this.

## Change the tool

- Code: `viewer/src` (engine, DSL compiler, 2D/3D renderers, the terminal renderer `renderterm.js`, app, embedding), `viewer/tools`.
- After DSL changes: `node tools/gen-schema.js`; after changes to src/: `node tools/stamp.js` (code versions in index.html). The player shows the one scenario it is given (`execviz.load`, `?scenario=ID`): there is no bundle of all of them.
- Tests: `cd viewer && node --test test/*.test.js` (Node 18+). They use `test/fixtures/*.json` (a bug and a normal run) and, when
  present, every file in `scenarios/`.
- Not in git (see `.gitignore`): scenarios, audio, the task/ticket files, images and screenshots,
  venvs and caches. Never add them.
