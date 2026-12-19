# execviz DSL (`execviz/1`) — guide for scenario authors (agents)

A scenario is one JSON file. The machine-readable contract is
[`schema/execviz.schema.json`](schema/execviz.schema.json) (JSON Schema 2020-12, generated from `src/dsl.js`).
Everything is **closed**: unknown types, ops, fields, states of actors and references to entities that do
not exist (or were already destroyed) are errors. Check a file with `node tools/check.js path/to/file.json`.

The DSL contains only **types**. Every concrete name (node A, job j1, "mutex M", "ERR_TIMEOUT") lives in the scenario.

## Shape

```json
{
  "dsl": "execviz/1",
  "id": "TICKET-1",
  "kind": "bug",
  "title": "one line",
  "initial": "initial conditions in prose (optional)",
  "actors":  [{"id": "A", "type": "node", "name": "node A"}, {"id": "h", "type": "component", "name": "handler", "in": "A"}],
  "objects": [{"id": "tx0", "type": "transaction", "at": "A", "state": "active"}],
  "links":   [{"type": "holds", "from": "tx0", "to": "lk"}],
  "steps": [
    {"at": "t1", "text": "what happens, in the words of the scenario", "ops": [ {"op": "...", "...": "..."} ]},
    {"text": "result: ...", "result": true, "ops": [{"op": "violation", "at": ["lk"], "text": "what is broken"}]}
  ]
}
```

* The voice-over (`tools/voice.py`) reads **exactly the step `text`**, the same words as on screen. Write `text`
  as a narrator would say it, in the language of the voice, keeping technical terms, letters and digits in English
  (`heartbeat timeout`, `retry`, `FAILED`, `j1`); do not translate them. `tools/translit.py` turns them into
  Russian-accent Cyrillic for the voice by fixed rules (no LLM, no product word lists): words by their dictionary
  pronunciation (CMUdict), single letters and consonant runs by English letter names, numbers in Russian:

  | in `text` | the voice says |
  |---|---|
  | `computer`, `hello world` | комп+ютер, хел+оу у+орлд |
  | `guitar`, `cat`, `BANANA` | гит+ар, кэт, бан+эна |
  | `x1`, `v2`, node `B`, `XY+Z` | экс один, ви два, нода би, экс уай плюс зед |

  Check it without TTS: `python tools/voice.py ID --print`. When a word comes out wrong, fix only that word for the
  voice with the scenario-level `"pronounce": {"queue": "кь+ю"}` (mark the stress with `+`, or the Russian model guesses it); the screen keeps the original word.
* **Intro.** Before step 1 the viewer introduces every top-level actor: it rings the actor and says one short
  phrase about it (voiced like the steps). The phrase is deterministic: `"intro": {"A": "..."}` if given (`""` leaves
  that actor out); else the part of `initial` that starts with the actor id (`"initial": "A — leader; B — follower."`
  gives «Нода A — leader.»); else a phrase from the actor's type, name and what is on it at the start.
  So write `initial` as `<id> — <role>; <id> — <role>.` to get a good intro for free.
  In the player the intro items are steps `0.1`, `0.2`, … on the same timeline: in the step list, on the scrub bar,
  for prev/next and step mode.
* One scenario step = one DSL step. `at` is the moment label (`t1`, `t2`...), `text` is the step itself.
* `kind` is required: `"bug"` shows how something breaks and **must** contain a `violation` op (the last step,
  the result, should have it); `"normal"` shows a run that works: it **must** contain a `success` op (again best in the
  last step) and may not contain a `violation`. A bug scenario may also use `success` on the way (a step that works).
* `"kind": "proof"` shows a **correct design** as its execution graph. The compiler derives happens-before from the
  ops: one lane per actor (an actor runs its events in order: model threads/components as actors where
  concurrency matters), an event per op on the lane of the actor doing it (`"by"` names the doer when it is not
  where the entity lives), and edges for message send → receipt, lock `release` → next `acquire`, `complete` of a
  future → `wake` on it (or, for anything else waited on, its last change by another actor → `wake`: give that
  change its `"by"`), and explicit `"after": "<event>"` (a continuation, callback, barrier, a read that saw a write).
  Name the events that matter with `"ev"` (messages are also `send:<id>` / `recv:<id>`, an exchange `req:<id>` / `resp:<id>`) and list top-level
  `"claims"`: `{"id": "C1", "text": "...", "before": [a, b]}` (a path of edges leads from a to b) or
  `"concurrent": [a, b]` (nothing orders them). A proof must have claims, every one must hold (a failing one is an
  error that says why) and it has no violation; the claims are its result. Any scenario may have claims;
  `"expect": "fails"` marks a claim that a bug breaks. Example: `scenarios/IGN-VACUUM.json`.
* Objects live **at** an actor or inside another object (`"at": "R1"` puts a record into replica R1).
  Child actors live **in** a node (`"in": "A"`). Layout is derived from this; never give coordinates.
  Actors nest to any depth (`"in": "eng"` where `eng` is itself `"in": "A"`). A nested actor that holds other actors
  or 4+ entities is drawn as its own smaller frame, and the player zooms onto it on the steps that happen inside it:
  model the real structure (node → engine → pool → thread) and the detail levels follow; never add zoom hints.
  Inside a frame the player groups by itself: each actor with what is placed `at` it and what only it uses (by the
  links of the steps, and the ops it does on it with `by`) in a thin frame, actors of one type side by side, and what several actors share in a row of its
  own. So put a thing `at` its owner (a thread's own buffer at the thread) and a shared one at the node; give every
  actor and object its real `type`: the type decides how it looks.

## Types

| Actors (`actors[].type`) | meaning |
|---|---|
| `node` | process / host / server instance |
| `client` | external caller: user, application, driver |
| `service` | cluster-wide service or replicated group seen as one actor |
| `component` | logical subsystem inside a node (manager, handler, scheduler, monitor) |
| `thread` | thread, thread pool, worker |
| `timer` | scheduled task / periodic tick |
| `clock` | wall, monotonic or logical clock |
| `harness` | test, operator, tool driving the system |

Actor states (closed): `up` (default), `busy`, `blocked`, `paused`, `partitioned`, `restarting`, `down`, `stopped`.

| Objects (`objects[].type`, `create.type`) | meaning |
|---|---|
| `transaction` | unit of work with a lifecycle |
| `lock` | lock or lock queue on a resource |
| `record` | row / key / version / uncommitted write |
| `replica` | copy of a replicated group (shard, partition) on a node |
| `log` | log entry / index of a replicated log |
| `snapshot` | snapshot or checkpoint |
| `future` | future / promise / pending callback |
| `state` | in-memory or persisted metadata, context, cache |
| `config` | configuration / membership / ownership, incl. time-limited grants such as leases |
| `storage` | storage engine, data store, file |
| `counter` | quota, limit, resource counter, sequence number |
| `value` | plain value, timestamp, result |
| `error` | error / status returned to someone |

Object states are free text (`PENDING`, `held X`, `v1`...). The colour is derived from the words
and shows what the state means:

| tone | colour | words (examples) |
|---|---|---|
| `bad` | red | abort, fail, lost, expired, crash, timed out, rejected |
| `warn` | orange | waiting, blocked, slow, paused, retry, suspect, … forever |
| `progress` | yellow | pending, queued, in flight, preparing, replicating, uncommitted |
| `good` | green | committed, applied, done, success, completed, acked, delivered, persisted, ok |
| `ok` | cyan | granted, held, leader, primary, up, active, ready, running |
| `neutral` | blue-grey | anything else (`v1`, `epoch 3`) |

Override with `"tone": "<tone>"` only when the words mislead.
`"volatile": true` marks an object that is lost when its node crashes, stops or restarts.

Relations (`link.type`): `holds`, `waits`, `depends`, `replicates`, `member`, `subscribes`, `refers`.

## Ops

| op | fields (required **bold**) | effect |
|---|---|---|
| `create` | **id, type, at**, name, state, attrs, volatile, tone | a new object appears |
| `set` | **id**, state, attrs, name, tone | change state / badges |
| `move` | **id, to**, state | object moves to another owner (config, snapshot, replica) |
| `destroy` | **id**, lost, text | object disappears (`lost: true` = data loss, drawn red) |
| `send` | **from, to**, id, label, kind, arrive | message flies from → to. `arrive: false` keeps it in flight |
| `request` | **id, from, to**, label, arrive | an exchange of information starts: a call, a read of remote state |
| `response` | **re**, from, to, id, label, arrive | the answer to request `re`; from / to default to the request's, reversed |
| `deliver` / `drop` | **id**, text | finish / lose an in-flight message |
| `link` / `unlink` | **type, from, to**, id, label | add / remove a relation |
| `acquire` / `release` | **by, lock**, mode | `holds` link + lock state |
| `wait` / `wake` | **by, on**, label | `waits` link (pulsing amber) |
| `complete` / `fail` / `timeout` | **id**, state, text | finish a future / transaction with a flash |
| `crash` / `stop` / `restart` | **id**, text | actor down; volatile objects inside are lost; in-flight messages to it are dropped |
| `pause` / `resume` | **id** | GC pause, stalled component |
| `partition` / `heal` | **id** | actor cut off from the others |
| `wipe` | **id**, keep, text | everything inside the actor/object is destroyed except `keep` |
| `clock` | **id, jump**, text | clock jump (e.g. `"-5s"`) |
| `note` | **text**, at | explanation pinned to the step |
| `violation` | **text**, at (id or list) | marks where and how it breaks; the entities stay red (⚠) |
| `success` | **text**, at (id or list) | marks what was achieved; the entities stay green with a ✓ (needed in a `normal` scenario) |

**Messages and exchanges.** The messages of one step fly at the same time. Use `request` / `response` for an
exchange of information within one interaction (a call and its result, a read of remote state), and `send` for a
standalone message (a notification, a heartbeat, a message nobody answers). A response may come in the step of its
request: it then flies after the request has arrived, and after the requests made while handling it (a request
from the request's receiver in the same step nests in it: client → server → store → server → client is four flights
in a row). Such a step lasts longer. A response may also come in a later step. The compiler checks that `re` names
an earlier request, answered once, and warns when a response does not go back the way its request came, or when a
request gets no response. In the execution graph a request is the event `req:<id>`, its response's arrival
`resp:<id>` (also `send:` / `recv:` of their messages): claims and `after` may name them. A response is drawn as a
ring with `↩` before its label.

## Writing a scenario from a ticket

1. List actors: every node, client, test and every component/thread the steps name as doing something.
2. List objects that exist before step 1 (`objects`) — everything else is `create`d in the step it appears.
   Links in `links` hold from the start but are drawn from the first step that touches one of their ends.
3. Translate each step into ops. Prefer the ops with meaning (`acquire`, `wait`, `timeout`, `crash`) over `set`.
4. Bug (`"kind": "bug"`): put `violation` on the entities that show the bug (the lock that stays held, the future
   that never completes). Normal run (`"kind": "normal"`): put `success` on what the run achieves (the committed
   entry on every replica, the answered request). `at` may also name an invariant id.
5. Run `python tools/add.py file.json` (validates, saves, voices), or only check it: `node tools/check.js file.json`.

## Alternatives: other runs of the same story (`"baseline"`, `"alternatives"`, `"narration"`)

Any scenario (`bug`, `normal`, `proof`, `diff`) may show, next to its main run, **up to two alternatives**: other
runs of the same story that differ in some steps. The main run is the **baseline**.

* a `bug`: the baseline is what the code does now (master), an alternative is a proposed **fix** (or two fixes);
* a `normal` or `proof` run: the baseline is the main design, the alternatives are **design variants**;
* a `diff`: the baseline is the code before the change, the alternative `after` is the code after it (see "Diff").

```json
{
  "dsl": "execviz/1", "id": "RACE-1", "kind": "bug", "title": "...", "initial": "...",
  "baseline": {"name": "master: без lock"},
  "alternatives": [
    {"id": "lock", "name": "Фикс: lock на cnt", "kind": "normal",
     "objects": [{"id": "L", "type": "lock", "name": "lock cnt", "at": "N", "state": "free"}]},
    {"id": "queue", "name": "Дизайн: один писатель", "kind": "normal", "without": ["T1", "T2"],
     "actors": [{"id": "Q", "type": "component", "name": "queue Q", "in": "N"}, {"id": "W", "type": "thread", "name": "writer W", "in": "N"}]}
  ],
  "actors": [...], "objects": [...],
  "steps": [
    {"text": "common to all runs", "ops": [...]},
    {"baseline": {"text": "...", "ops": [...]}, "queue": {"text": "...", "ops": [...]}},
    {"baseline": {"text": "...", "ops": [...]}, "lock": {"text": "...", "ops": [...]}, "queue": null},
    {"baseline": {"text": "result now", "result": true, "ops": [...]},
     "lock": {"text": "result with the fix", "result": true, "ops": [...]}, "queue": {...}}
  ]
}
```

**Declaring them.**

| field | meaning |
|---|---|
| `baseline` | optional: `name` (the chip of the run, e.g. `"master"`, `"до PR"`), `title`, `claims`; a diff also gives `kind` |
| `alternatives[]` | 1–2 runs: `id` (letters, digits, `_`, `-`; the key of its variants in the steps), `name` (its chip, e.g. `"Фикс: lock"`), `kind` (default: `normal` for a bug's alternative, else the baseline's kind), `title`, `claims` |
| `alternatives[].actors` / `objects` / `links` | what only this run has (a lock the fix adds, a queue and a writer of another design) |
| `alternatives[].without` | ids of declared actors / objects / links this run does not have (the two threads a single-writer design drops) |

Names are short and spoken by nobody: they are the labels of the chips and the step buttons. Write them in Russian
with English terms as they are.

**Steps (rows).** One list of steps for all runs:

| row | meaning |
|---|---|
| a plain step | common: the same step in every run |
| `{"baseline": step, "lock": step}` | changed: the baseline does this, `lock` does that; a run without its key does the baseline's step |
| `{"baseline": step, "lock": null}` | `lock` has no such step |
| `{"baseline": null, "lock": step}` or `{"lock": step}` | only `lock` has it (with no `baseline` key the baseline has no such step) |

Each run is compiled as a full scenario with the rules of its kind (a `bug` run needs its `violation`, a `normal`
one its `success`, a `proof` its claims): the last row usually gives each run its own result. All runs share one cast
and one layout, so switching runs moves nothing. `"now"` is the old name of `"baseline"` (a warning), and a diff's
old `"runs": {"now", "after"}` still compiles (a warning).

**Colours.** Each run has a colour of its own: the baseline blue, alternative 1 **violet**, alternative 2 **emerald**.
It tints the scene's background (dark blue, dark violet, dark emerald; one second to change), the chips at the top
right (the run on screen lit) and the message paths. The elements use only two marks, whatever the alternative:
**violet** is what the baseline does not have, **grey** what only the baseline has. A plain element shows the mark in
its lines: the circuit lines of a chip cube, the edges (and the inner slab) of a smaller block. A link always keeps the colour of its kind (holds, waits, refers… differ);
the mark is a sheath around it and an underline of its label. An element
that already shows its state (green done, orange waiting / in progress, red failed) keeps that colour, and its side
faces take the mark.

**Narration** (`"narration"`, optional): the order in which the story tells the runs.

```json
"narration": {"blocks": [
  {"alternative": "nowait", "from": 6, "to": 6, "intro": "Для сравнения, политика no-wait на этом же шаге.", "outro": "Вернёмся к wait-die."},
  {"alternative": "nowait", "from": 9, "to": 10, "intro": "А вот как заканчивается история с no-wait.", "outro": "На этом всё."}
]}
```

* **inline** (the default when there are blocks): the baseline is told step by step. After its step `to` of a block,
  the narrator says the block's `intro` (the scene switches to the alternative as it stands before step `from`; the
  background changes), tells the alternative's steps `from`..`to`, says the `outro`, and goes back to the baseline.
  `from` / `to` are row numbers as in `steps` (1-based). The blocks of one alternative go in order and do not overlap.
* **sequential** (the default without blocks): the whole baseline, then each alternative from its step 1 (the actor
  intro is not repeated). No phrases: the background and the chips mark the switch.

The **player's user picks the mode** (the `inline | sequential` switch under the chips, `N`, or `?narration=`); the
scenario's mode is only the default. In the inline mode, an alternative without blocks is told by stretches: after
each stretch of rows where it differs, its steps of that stretch, without phrases. In the sequential mode the
phrases are not said. A chip (or `D`) shows one run alone; a run's button on a step shows that step in that run.

**Which mode to write (a recommendation for an author).** The mode is decided by the blocks alone: with blocks the
default is inline, without them sequential; the compiler checks only that the blocks are well formed. As a rule of
thumb, give an alternative blocks with short `intro` / `outro` phrases when it differs in a minority of the steps and
its differing steps fit into short stretches (up to about 4 steps): then it is told inline, as the story goes.
Otherwise give it no blocks: first one whole run, then the other. The `intro` says what the alternative is and why it is shown ("А теперь те же шаги с фиксом:
перед чтением поток берёт lock."), the `outro` brings the listener back ("Возвращаемся к исполнению без lock.").

**Voice-over.** `step-NN` for a common row, `<run>-NN` for a variant (a run that inherits the baseline's step plays
the baseline's file), `narr-NN-intro` / `narr-NN-outro` for the phrases (NN: the block's number). `voice.js` has
`runs.<run>.steps` per run and `narration`; the player assembles either mode from them. `tools/export-svg.js ID`
writes one SVG per run: `export/ID.baseline.svg`, `export/ID.<alternative>.svg`.

**Examples.** `RACE-1`: a bug with a fix (`lock`, adds a lock object) and a design variant with other actors
(`queue`: a queue and one writer instead of two threads), told sequentially. `IGN-LOCKS`: a normal run (wait-die)
with a policy variant (`no-wait`) that differs in three steps, told inline with phrases.

## Code: any scenario walks the project's code (`"source": {"root"}`, `"code"`, `"transition"`, `"select"`)

A scenario that is not a diff may name the code its steps run, in the project's own files: the host's editor (the
nspace IDE) walks it as the player's code panel walks a diff's.

```json
{"source": {"root": "G:/projects/app"},
 "steps": [
  {"text": "...", "ops": [...], "code": ["src/A.java:3-6"], "transition": {"line": 5, "text": "b.run"}},
  {"text": "...", "ops": [...], "code": ["src/B.java:42-45"], "select": {"line": 43, "text": "x * 2"}}]}
```

- `source.root`: the folder the `code` paths are relative to (absolute paths need none).
- `code`: the step's places, `"path:from-to"` or `{"file", "lines": [from, to]}` (no sides): the lines are lit, the method
  around them faintly.
- `transition` (`{"line", "text"?, "file"?}`, give it on every step but the last): the call on this step's code that
  leads to the next step; it blinks
  for 350 ms (no `text`: the whole line). If the next step's code is in another file, a frame shrinks onto that file's
  tab (500 ms), the tab blinks (350 ms), then the editor goes there; in the same file the view slides (350 ms).
- `select` (`{"line", "text"?, "end_line"?, "file"?}`): text the editor selects on this step as a hand would, from its
  first character to its last in 350 ms (`text` is found from `line` on; without it, the lines `line`..`end_line`).

## Diff: a change shown as two runs (`"kind": "diff"`)

A diff scenario shows what a code change does to an execution. It has **one list of steps**. Each step is either
common to both versions of the code, or changed, or found in only one of them. The compiler turns that list into two
runs, as alternatives (above): the **baseline** (the code as it is) and the alternative **`after`** (with the change).
Each run has its own `kind`, so either one can be correct or buggy: a fix is usually baseline `bug`, `after`
`normal`, and a PR that brings a bug in is baseline `normal` (or `proof`) with `after` `bug`. Steps point at **lines** on either side of the diff, and the player shows that code above
the scene.

```json
{
  "dsl": "execviz/1", "id": "PR-123", "kind": "diff", "title": "...", "initial": "A — ...; B — ...",
  "source": {"mode": "files", "root": "examples/pr-123/base", "patch": "examples/pr-123/pr-123.diff",
             "title": "PR title", "pr": "owner/repo#123", "base": "abc^", "head": "abc"},
  "baseline": {"kind": "bug", "name": "до PR"},
  "alternatives": [{"id": "after", "name": "после PR", "kind": "normal"}],
  "actors": [...], "objects": [...],
  "steps": [
    {"text": "common to both versions", "code": ["Handler.java:120-131"], "ops": [...]},
    {"baseline": {"text": "what the code does now",      "code": ["Handler.java@before:140-153"], "ops": [...]},
     "after":    {"text": "what it does with the change", "code": ["Handler.java@after:159-181"],  "ops": [...]}},
    {"baseline": {"text": "only in the code now", "ops": [...]}, "after": null},
    {"baseline": null, "after": {"text": "only with the change", "code": [{"file": "Sender.java", "side": "after", "lines": [251, 272]}], "ops": [...]}},
    {"baseline": {"text": "result now", "result": true, "ops": [...]}, "after": {"text": "result after", "result": true, "ops": [...]}}
  ]
}
```

**Steps (rows).**

| row | meaning |
|---|---|
| a plain step (or `{"baseline": step}`) | common: the same step in both runs |
| `{"baseline": step, "after": step}` | changed: this step now, that step with the change |
| `{"baseline": step, "after": null}` | only in the code now (the change removes it) |
| `{"baseline": null, "after": step}` (or `{"after": step}`) | only with the change (the change adds it) |

In the player each version plays only its own steps (no pause for a missing one). The step list keeps the other
version's steps in their place, struck and without a number; a click opens one in its version. Switching version (D)
on a step the other version does not have stands where it would be (after the step before it) and says so.

Each run is compiled as a full scenario with the rules of its kind. A `bug` run needs its `violation`, a `normal`
one its `success`, and a `proof` its claims. `claims` of a diff go in `baseline` / `alternatives[0]`. A diff may have a
second alternative (another way to make the change), and narration blocks, like any scenario. The old form
(`"runs": {"now", "after"}`, rows keyed `"now"`) still compiles, with a warning.

**Code references** (`"code"` on a step): `"File.java:120-140"`, `"File.java@after:120-140"`, `"File.java@before:7"`,
or `{"file", "side": "before" | "after", "lines": [from, to]}`. `File.java` is the end of a changed file's path, and
it must match exactly one changed file. Without a side, a common step and a `baseline` step point at the code before the
change, and an alternative's step at the code after it (`@now` is the old spelling of `@before`). The lines are checked against the resolved source: the file must
be one of the changed files and must exist on that side, and the lines must be inside it. A reference may point at
unchanged lines of a changed file (context: the caller of the changed method, a loop, a lock). To find the lines,
`node tools/diffsrc.js scenario.json --blocks` lists each changed block of each file with the method it is in and
its line numbers on both sides.

**Transition** (optional, inside a variant: `baseline` or `after`): the call on this step's code that leads to the next step.

```json
{"baseline": {"text": "...", "code": ["Handler.java@before:140-153"], "transition": {"line": 150, "text": "resolveTxState"}}}
```

- `line`: a line number on the side of the variant (a common step: the code now; `after`: the code after the change);
  `text`: the call as written on that line; `file` (optional): by default the file of the step's first `code` ref.
- The compiler checks that the file is in the source, the line exists and the text is on it.
- The player: at the end of the step (also when stepping with →) the text on that line blinks for ~350 ms. If the next
  step's code is in another file, its tab lights up and ~200 ms later the view switches to it at the next step's lines;
  in the same file the view scrolls there over 350 ms. Seeking backwards or scrubbing jumps without it.

**Source** (`"source"`): where the code comes from. `tools/diffsrc.js` resolves it (`tools/srcfile.js` writes it next to
the scenario as `scenarios/<ID>.src.js`, which the player loads on demand).

| mode | fields | the change |
|---|---|---|
| `files` | `root` (the files before the change, by their path in the patch), `patch` (a unified diff) | the patch applied to the files; the simplest: download the files and the `.diff` once, keep them under `examples/` |
| `worktree` | `repo` | everything not committed: `git diff HEAD` |
| `staged` | `repo` | what is about to be committed: `git diff --cached` |
| `commit` | `repo`, `commit` | one commit: its parent → it |
| `commits` | `repo`, `base`, `head` | `git diff base head` (two commits as they are) |
| `branches` | `repo`, `base`, `head` | what `head` adds to `base`: from their merge base (as a pull request) |
| `patch` | `repo`, `patch`, `base` (default `HEAD`; `worktree`: the files as they are) | a patch file over the repository |
| `pr` | `repo`, `pr`, `remote` (default `origin`), `into` (default `main`) | fetches `pull/<pr>/head` into the local clone; the base is the merge base with `remote/into` |
| `pr` | `github` (`owner/repo`), `pr`, `dir` | downloads the PR's `.diff` and the old files once into `dir`, then works as `files` |

Common fields: `title`, `pr`, `base`, `head` (shown above the code), and `files`, a list of file names to show even
if no step points at them. A file the change does not touch can be listed too, by its full path from the root of the
source: it is shown unchanged, as context (for example the other side of a lock), and steps may point at its lines
(all modes but `pr`). By default the code shown is of the files the steps point at. With no references, it is all
changed files except tests. Give paths (`root`, `patch`, `repo`, `dir`) absolute.

**What the player shows.**
* At the top, a side-by-side diff in IDE colours. Green is added, blue is changed (the changed words brighter),
  grey is removed. It has line numbers, syntax colours and one tab per file. The lines of the step in play are
  highlighted, and the panel scrolls to them. `F7` / `F6` go to the next / previous change, across files.
  The splitter under the panel sets its height.
* Below it is the scene (3D or 2D), with the happens-before panel under the scene. On the right is the list of
  steps, where `≠` marks a changed step and `+` a step only this run has, with a button per run under it. A click on a code reference
  in the list shows those lines.
* The chips at the top right (`до PR`, `после PR`), `D` and the step buttons switch runs and stay on the same row.
  Both runs share one cast, so nothing moves. What only one run uses is drawn in its colour (violet: only after the
  change; grey: only before it), dimmed when it belongs to the other run. An entity in both runs that ends in a
  different state is listed at the end as `baseline → after`.
* Voice-over and SVG as for any alternatives (above): `step-NN`, `baseline-NN` / `after-NN`; `export/ID.baseline.svg`,
  `export/ID.after.svg`.

**Scope.** One scenario covers one path through the change, not the whole PR. For a large PR, make one top-level
scenario of the main path plus scoped ones for the cases (`IGN-27494` and `IGN-27494-EXPIRED`). `IGN-RACE-PR`
shows a PR that brings in a race (a deliberately broken patch): the baseline is a `proof` with a lock edge, `after` a `bug`
where the same two events are `concurrent`. The big example
`IGN-7527` follows one request through seven files and three nodes. Nest actors as they really are (node → replica
listener → thread), so the player's detail levels let one scenario show the big picture and zoom into the part
that changed.

`tools/diff2json.js` (a unified diff in, JSON out) lists what a diff touches, which helps to pick the scopes:

```
git diff BASE HEAD | node tools/diff2json.js - --list                    # scopes: +/-, file :: method [hunk ids]
git diff BASE HEAD | node tools/diff2json.js - --scope resolveTxState     # hunks of matching scopes (regex, repeatable)
```

Options: `--tests` keeps test files (left out by default), and `--context N` sets the lines of context (default 3).

## Adding a scenario with one command

`tools/add.py` is the one entry point for an agent: send a JSON, get a JSON back. It validates the scenario with the
viewer's own compiler, writes `scenarios/<id>.json` (with the code of a diff) and makes the voice-over
(on by default; speaker, effect and model come from `voice.ini`). Everything runs locally.

```
python tools/add.py scenario.json          # or: python tools/add.py - < scenario.json
```

Input: the scenario object itself, or an envelope with options (command-line flags `--no-voice`, `--speaker`,
`--effect`, `--overwrite` win over it):

```json
{"scenario": {"dsl": "execviz/1", "id": "BUG-1", "...": "..."}, "voice": true, "speaker": "kseniya", "effect": "none", "overwrite": false}
```

Output: exactly one JSON object on stdout (progress goes to stderr):

```json
{"ok": true, "id": "BUG-1", "file": "scenarios/BUG-1.json", "created": true, "steps": 5, "errors": [], "warnings": [],
 "voice": {"ok": true, "speaker": "kseniya", "effect": "none", "dir": "audio/BUG-1", "seconds": 61.2}}
```

| exit | meaning |
|---|---|
| 0 | saved (and voiced, unless `voice: false`) |
| 1 | invalid input or scenario: `errors` lists every problem, nothing is written |
| 2 | `scenarios/<id>.json` exists with other content: resend with `"overwrite": true` |
| 3 | saved, but the voice failed: `voice.error` says why (e.g. torch not installed) |

`id` is required for saving (letters, digits, `.`, `_`, `-`). Only validation: `node tools/validate.js < scenario.json`.

## Why these types

The taxonomy follows common classes of distributed-system failures. How they look:

| class | pattern | shown as |
|---|---|---|
| lost release / leaked ownership | the owner disappears before giving a resource back | lock stays held, red, waiters pile up |
| hang | a future is never completed | amber future, `waits` link pulses forever |
| deadlock / starvation | a cycle of `waits` | cycle of amber links, all marked red |
| race / lost update | two writers interleave and one update is lost | value overwritten, violation on the record |
| stale leader / stale read | a decision made on an old view is applied after the view changed | `move`d `config`, stale `config` state |
| data loss | the only copy is deleted | `wipe` / `destroy lost`, red cross |
| wrong error / outcome | the caller is told X, the system did Y | `error` object vs record state |
| leak | state that nothing removes | object stays, marked `leaked` |
| clock problems | clock jump, GC pause | `clock`, `pause` flashes |
| use after close / crash | write after shutdown | `crash` flash, node down |
