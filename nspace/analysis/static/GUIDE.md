# Scenarios of execution by static analysis

nspace derives a scenario from the code, not from your reading of it: the steps (key points, messages, commands) and
their order come from a static analysis of the compiled code; you give the analysis the meaning of the project's
calls (a **semantics set**), choose what to analyze, and then annotate the steps it found with words. The
visualization shows and voices exactly what the analysis found: you cannot add, remove or reorder steps.

## 1. The semantics set

A set is a JSON document (`"schema": "nspace.semantics/1"`; the full schema: `static_guide` part `schema`). A project
may have several sets (one per protocol, per subsystem); each extends packs of the language plugins and may extend
other sets of the project:

```json
{"schema": "nspace.semantics/1", "name": "messaging", "extends": ["java.concurrent"],
 "sites": [
   {"id": "send",    "kind": "send",    "call": "org/x/net/Messaging\\.send",    "payload": 1},
   {"id": "invoke",  "kind": "request", "call": "org/x/net/Messaging\\.invoke",  "payload": 1},
   {"id": "respond", "kind": "reply",   "call": "org/x/net/Messaging\\.respond", "payload": 1},
   {"id": "propose", "kind": "propose", "call": "org/x/log/Log\\.propose",       "payload": 0},
   {"id": "point",   "kind": "sync",    "call": "org/x/Points\\.pass",           "name": {"arg": 0}}],
 "messages": {"handlers": [{"id": "reg", "register": "org/x/net/Messaging\\.addHandler", "type": 0, "handler": 1}]},
 "commands": {"apply": [{"id": "store", "method": "org/x/state/Store\\.apply", "command": 0}]},
 "assumptions": [{"id": "storage", "kind": "completing", "call": "org/x/storage/Storage\\.write",
                  "reason": "the storage completes every write, normally or with a failure"}],
 "protocols": [{"name": "lease", "keypoints": ["lease.*"], "messages": ["*Lease*"], "commands": ["*Lease*"]}]}
```

* Patterns are regular expressions over `pkg/Class.method` (slashes, `$` for nested classes, escape the dots); a
  call matches by its **declared** target (the interface method the code calls).
* Argument indexes count the declared parameters from 0, without the receiver (`-1`: the receiver).
* `sites`: where steps come from. `sync` - a point passed where the code calls it (named by a constant argument or
  `text`); `meta` - a point that happens when a future completes; `send` / `request` / `reply` / `propose` / `handle`
  - protocol calls (their `payload` argument is the message or command: its type, from the analysis, names the step).
  A project without key point calls still has steps: every message type sent, handled, replied, every command
  proposed and applied.
* `messages.handlers`: how messages reach code - a registration call (`register`, the `handler` argument, the
  `type` argument: a class literal) or handler methods (`method`, the `payload` parameter).
* `commands.apply`: the methods that apply a command of their parameter's type.
* `assumptions`: facts about code that is not analyzed (a library, another module): `completing` (the future such a
  call returns completes), `proposing` (the call proposes its argument), `completed` (futures in these fields are
  complete). Every assumption has a `reason`. One that covers nothing is reported as stale.
* `futures`, `tasks`, `listeners`, `containers`: the model of futures, executors and collections; the packs have the
  JDK's. `analyze.opaque`: code not to analyze; `analyze.ignore`: calls that mean nothing for the order.
* `guards`: which branch conditions become guards of the steps (calls on messages, comparisons of the given classes,
  the class's own state); they appear in the preconditions.
* `protocols`: which steps a scenario shows (globs over key point names, message and command types).

Write the set with `static_set_put` (validated). It is kept in nspace's own data of the project, not in the repository;
`where: "repo"` (`<project>/.nspace/semantics`, to commit) only when the user asks for it.
Find the calls to describe in the code (the messaging service, the replicated log, the key point API); describe the
general mechanism, never a single flow.

## 2. The analysis

`static_analyze {id, title, set, modules, files?, entries?, protocol?, start?, target?}`:

* `modules` - what is analyzed (folder names like `placement-driver`, or paths); the other modules of the project
  give the class hierarchy only (calls into them are opaque).
* `files` / `entries` - where the analysis starts (the classes of these source files, or these methods: `Class.method`
  with as much of the package as you like, `Outer$Inner.m`, or an id `org/x/A.m(desc)`); default:
  every method of the modules that outside code may call.
* `protocol` - the steps to keep; `start` / `target` - globs over step ids (`request:*Lease*`): only what lies between.

The result: the run (the steps in order, each with its place in the code), the must / may edges between steps, and
`incomplete`: what the analysis could not follow (opaque futures, unresolved calls, limits, points that never
happen, stale assumptions). Read it: most gaps are fixed in the set (an assumption, a handler registration, a site),
then analyze again. `static_get` gives the whole document (preconditions of each step, guards).

## 3. Annotate and show

`static_steps {id}` lists the steps with the code they point at. `static_annotate {id, notes}` sets the words:

```json
{"title": "Выдача лиза", "summary": "...", "initial": "LeaseUpdater — выдаёт лизы; ReplicaManager — реплика.",
 "steps": {"request:LeaseGrantedMessage": {"text": "LeaseUpdater предлагает лиз реплике",
                                           "transition": {"line": 581, "text": "sendMessage"},
                                           "select": {"line": 575, "text": "new LeaseGrantedMessage"}}}}
```

Write `text` as a narrator says it, in the language of the voice (Russian), keeping technical terms in English.

Add a `transition` to every step but the last (preferred: it does not change the steps, only how the IDE walks the
code between them). It is the call on the step's code that leads to the next step: `line` (1-based, in the step's
file), `text` (the call as written on that line), `file` if it is another file. As the player goes, the call blinks;
if the next step is in another file, a frame shrinks onto that file's tab and it blinks; then the editor goes there
(in the same file it slides). `static_steps` shows `transition_guess` (the first call on the step's line) where you
have not set one: check it against the code and set the real call. `select` (optional): text the editor selects on
the step as a hand would. Then
`static_show {id}` converts the scenario into a visualization (deterministically: actors are the classes of the
steps, messages fly between them, the must edges are its claims), voices it and opens it; the editor opens the code
of each step as the player goes. The chat keeps a card of each analysis call: what went in and what came out.
