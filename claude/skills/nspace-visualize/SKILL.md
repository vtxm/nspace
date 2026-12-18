---
name: nspace-visualize
description: Explain how an execution unfolds (a race, a bug, a protocol, a PR's change) as an animated 3D/2D scenario with a Russian voice-over, using exec-visualizer through nspace's viz_* MCP tools. Use when the user asks to visualize, animate or "show" an execution, a bug scenario, a concurrency issue or a diff.
---

# Visualize an execution

1. `viz_dsl()` — read the DSL and the guide (actors, objects, ops, kinds bug / normal / proof / diff, alternatives,
   narration). Follow its conventions: `id` = ticket id; title, `initial` and step texts in short spoken Russian;
   English terms stay English; names of actors and objects short and English.
2. Read the code or ticket you visualize. Model actors as they nest (node → component → thread). One scenario covers
   one path; for a big change make a main scenario plus scoped ones (`<ID>-<CASE>`).
   Tie the steps to the code they run (DSL "Code"): `"source": {"root": <project>}`, each step's `code` lines, and
   on every step but the last a `transition` (strongly preferred): the call on the step's code that leads to the next
   step, `{"line", "text"}` as written in the code. Without it the IDE only jumps between places; with it the call
   blinks, the next file's tab is pointed at, the editor goes there. `select` for the exact text to show. A scenario
   from static analysis: add transitions with `static_annotate` (the steps stay), then `static_show` again.
3. For a bug, add a fix as an alternative if one is known (`kind: normal` with its `success`).
4. `viz_validate(scenario)`; fix every error.
5. `viz_add(scenario, voice=true)` — saves, voices and opens it in the IDE, playing (a job; check `job_status` if it
   is still running). Exit details are in the result (`errors`, `warnings`, `voice`).
6. Once it plays, do NOT explain the scenario in the chat (its steps, what it shows, what to watch for): the player
   tells it with its voice-over. Answer in one short line that it is playing. An older one: `viz_open(id)` plays it.
7. For a ticket comment: `viz_export_svg(id)` gives an animated SVG file.
