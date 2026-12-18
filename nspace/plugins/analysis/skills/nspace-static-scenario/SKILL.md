---
name: nspace-static-scenario
description: Build a scenario of execution of a flow (a protocol: messages between nodes, commands of a replicated log, key points) by static analysis of the compiled code with nspace (static_* tools), annotate its steps and show it in the visualizer with a voice-over. Use when asked to show or explain how a flow runs "by the code", to make a visualization from static analysis, or to teach the analyzer a project's messaging and futures (semantics sets).
---

# Scenarios by static analysis (nspace)

The steps and their order come from the analysis, not from you: you give it the meaning of the project's calls (a
semantics set), choose the code, read what it found and what it could not follow, fix the set, and then write the
words of the steps. The visualization shows exactly the steps the analysis found.

1. `static_guide` - the guide and the JSON schema of a semantics set. Read it once.
2. `static_sets {root}` - the sets of the project and the packs (`java.concurrent`: CompletableFuture, executors,
   threads, collections). Read the existing ones (`static_set_get`) before writing a new one.
3. Find the project's mechanism in the code: how a message is sent, requested, answered, how handlers are
   registered, what a key point call looks like, what proposes and applies a command. Describe the mechanism, not
   one flow: arguments by type (`{"type": "pkg/NetworkMessage"}`) cover every overload; `match: "package"` for
   handlers registered per message group.
4. `static_set_put {set}` - kept in nspace's data of the project (not in the repository); `where: "repo"`
   (`<project>/.nspace/semantics`, to commit) only when the user asks for it.
5. `static_analyze {id, title, set, modules, entries?, files?, protocol?}`: modules are analyzed, the rest of the
   project gives the hierarchy only. Start narrow (entries: the methods that start the flow - a periodic task, a
   component's start). Read `incomplete`: an opaque future that never completes, a reply that never happens, a
   handler that is not found. Fix them with the set (an assumption with its reason, a site, a handler rule) and
   analyze again. Never invent steps to fill a gap: a gap the code really has stays (say so).
6. `static_steps {id}` - each step with its code; `static_annotate {id, notes}` - the title, the intro (`initial`:
   actors and their roles) and the narrator's text of each step (Russian for the voice, technical terms in English).
   Also give each step but the last a `transition`: the call on its code that leads to the next step (`{"line",
   "text"}`; `file` when it is in another file). It changes no step, only how the IDE walks the code: the call blinks,
   the next file's tab is pointed at, the editor goes there. `static_steps` shows a `transition_guess`: check it in the
   code and set the real call. `select` (optional) selects text on a step. An already shown scenario: annotate the
   transitions and `static_show` it again.
7. `static_show {id}` - converts, voices, opens and plays it; the editor follows the code of each step as it plays.
   Then do NOT explain the scenario in the chat: the voice-over tells it. One short line that it is playing.

The chat shows a card for each analysis call: the inputs, the steps found, the raw JSON.
