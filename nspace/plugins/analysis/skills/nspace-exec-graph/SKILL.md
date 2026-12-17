---
name: nspace-exec-graph
description: Build and discuss execution graphs of a project with nspace (exec_* tools) - what runs after a method through calls, async tasks, CompletableFuture continuations and messages between nodes; teach the analyzer the project's own async and messaging semantics with rules. Use when asked how a request/flow executes, what leads to a method, whether A can lead to B, or to show a flow in the IDE.
---

# Execution graphs (nspace)

nspace reads the project's **compiled** code (Java: WALA over `build/classes/java/main`, `target/classes`) into
facts, then answers graph queries deterministically. Nodes are methods and lambdas; every node and edge carries a
code anchor (`path:line`, repository-relative). Edge kinds:

| kind | meaning |
|---|---|
| `call` | a direct call; interface calls go to every implementation in the project (CHA) |
| `async` | the callback runs later on another thread (`Executor.execute`, `supplyAsync`, ...) |
| `continuation` | the callback runs when a future completes; the edge starts at what completes it (the async task, the handler that replies, the code that calls `complete`) |
| `message` | a message goes to the handlers of its type |
| `register` | a handler is registered for a message type |
| `callback` | a lambda passed to a call with no rule: it may run now or later - a hint that a rule is missing |

## Workflow

1. `exec_status {root}` - is there compiled code, are facts built. If facts are missing or old: the project must
   be built first (e.g. `./gradlew classes`), then `exec_build`.
2. `exec_graph {start: {method: "Class.method"} | {file, line}, depth, direction: "out"|"in", kinds, show}` -
   `show: true` draws it in the user's IDE (Execution Graph view); nodes in the reply are numbered, edges are
   `a -kind(label)-> b @ path:line [rule]`.
3. `exec_paths {from, to}` - the shortest execution paths, does A lead to B and through what.
4. Read the anchored code (`code_*`/files) before explaining; quote `path:line`.
5. Walk the user through it in the IDE: `ide_command exec.graph.focus {node: <label or id>}` selects a node and
   opens its code.

## Teaching the project's semantics

Built-in packs cover the JDK (`java.concurrent`: CompletableFuture stages, executors, threads, timers). A project's
own messaging, async helpers and future utilities are unknown until you add rules. Signs: many `callback` edges, or
the graph stops at a `send`/`invoke`/`publish`-like call. Find the API (its interface, its parameters), then:

`exec_rule_add {rule}` (one rule, replaces by id) or `exec_semantics_set {rules, packs}` (all of them). The
rules are stored in the user's data (`exec_semantics` shows the file); a team can commit theirs as
`.nspace/semantics.json` in the repository - both are merged.

A rule: `{"id", "kind", "call": "<regex over pkg/Class.method>" | "method": "<regex>", ...}`, argument indexes
count declared parameters from 0 (the receiver is not counted).

```json
[
  {"id": "net.send", "kind": "send", "call": "org/x/net/MessagingService\\.(send|respond)", "message": 1},
  {"id": "net.invoke", "kind": "send", "call": "org/x/net/MessagingService\\.invoke", "message": 1, "reply": true},
  {"id": "net.handlers", "kind": "register", "call": "org/x/net/MessagingService\\.addMessageHandler",
   "key": 0, "handler": 1, "key_match": "package",
   "note": "handlers are registered per message group (a class literal); a message matches its group by package"},
  {"id": "net.handler", "kind": "handler", "method": "org/x/net/NetworkMessageHandler\\.onReceived", "message": 0},
  {"id": "util.async", "kind": "async", "call": "org/x/util/Pool\\.runAsync", "callback": 0},
  {"id": "util.cf", "kind": "continuation", "call": "org/x/util/Futures\\.(whenDone|chain)", "callback": 1},
  {"id": "rest.entry", "kind": "entry", "method": "org/x/rest/.*Controller\\.[a-z].*"}
]
```

- `send` with `reply: true`: the call returns a future completed by the handler; continuations on it start at the handler.
- `register` with `key_match`: `assignable` (default), `package`, or `fn:<name>` (a matcher a plugin registered).
- `handler`: when handlers are not registered by calls, every implementation of the method receives messages.
- `complete` for project futures that are completed by an explicit call.

After changing rules, re-run `exec_graph`: edges name the rule that made them (`[net.invoke]`), so check each rule
produced what you expected. Tell the user which rules you added and why.

## Limits

- Precision is per call site, not per object: an interface call reaches every implementation in the project; a
  future stored in a field is matched to every `complete` of that field.
- Reflection, dynamic proxies and code generated at run time are invisible unless a rule says what they do.
- Only compiled code: rebuild the project and `exec_build` after changes.
