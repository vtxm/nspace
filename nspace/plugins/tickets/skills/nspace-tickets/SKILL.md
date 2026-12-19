---
name: nspace-tickets
description: Set up or extend the user's Tickets board in nspace (Ctrl+Alt+T) - collect tickets from their tracker, PRs and sessions, configure columns, sub-statuses, card fields, quick filters, action buttons, the attention queue and auto-fix. Use when the user asks to connect Jira/YouTrack/GitHub issues to nspace, to change the board, or to put something into "needs attention".
---

# The Tickets board

The board is the user's own, not a tracker: the system plugin `tickets` shows the tickets that are the user's and
keeps what no tracker has. Data comes from collectors (plugins); the board's look is configuration in the database.
Change both through tools - never nspace's own code.

## Where the data is (tool `sql` reads it)

| Table | Who writes | What |
|---|---|---|
| `tickets` (key, title, status, assignee, url, tracker, type, priority, component, epic, data) | collector: `ctx.store.upsert("tickets", {...})` | the tracker's ticket; extra fields go to `data` (`data.description_md`: the description as markdown; `data.reviewers`: the ticket's reviewers, several - ids, logins or names) |
| `prs` (id, ticket_key, url, state, ci_state, review_state) | collector | a PR of a ticket |
| `people` (id, name, jira, github, team_id, is_me) | collector / once by hand | `is_me = 1` is the user: their tickets are "mine"; same `team_id` = the team's lane order |
| `ticket_sessions` | nspace: a session whose name has the key | the ticket's agent sessions |
| `ticket_tracks` (ticket_key, source, reason, ref, expires_at) | collectors, `tickets_track` | why a ticket is on the board besides being mine (review, watch, filter:<id>) |
| `ticket_state` (substatus, note, autofix) | the user, `tickets_set` | the user's own state |
| `attention_queue` | `tickets_queue_add` | "needs attention" |
| `ticket_candidates` (title, body, source, url, project, actions, dedupe, status) | `tickets_candidate_add` | "ticket candidates": things that may deserve a ticket |
| `ticket_columns`, `ticket_substatuses`, `ticket_fields`, `ticket_filters`, `ticket_actions` | `plugin_call('tickets', 'config_set', ...)` | the board's configuration |

## Configure (plugin_call("tickets", method, args))

- `config` - everything at once. `config_set {table, rows, replace?}` writes rows (`id` optional), `config_delete {table, id}`.
- columns: `{id, title, statuses: ["In Progress", "Dev"], color}` - a status no column takes is not shown (done, closed).
  No columns at all: a column per status.
- substatuses: `{id, title, color, quiet: 0|1, description (when a collector sets it)}`, e.g. `re_review` "Look
  again: fixed after your review", `waiting` "Waiting for the author" (quiet). `quiet` is the white list: see below.
- fields (chips on cards and in the ticket window): `{title, path: "priority" | "data.sprint" | "substatus", on_card,
  colors: {"High": "#e5484d", "*": "#888"}}`.
- filters: local `{title, rules: [{field, op: eq|ne|in|nin|contains|empty|set, value}]}` (fields: ticket columns,
  `sources`, `substatus`, `autofix`, `mine`, `data.<x>`), or tracker `{title, tracker: "jira", query: "JQL"}` via
  `filter_save` - it emits `tickets.filter.run {filter, source}`; the collector runs the query and tracks each hit with
  `source = "filter:<id>"` (with a ttl so stale hits go away). `view: "list"` makes a filter a list of the tickets it
  selects (any status, a row per ticket) instead of the board narrowed by it.
- actions (buttons): `{title, kind: agent | command | tool | rpc | url, target, args, color, place: card|modal|both,
  rules}`. agent: `target` is a prompt with `{key} {title} {url} {status} {substatus} {reason} {data.x}`, sent to the
  ticket's session (violet by default); command: an IDE command id; tool: an MCP tool; rpc: `plugin.method`; url: a link.

## Collect (a plugin of the user: `plugin_scaffold(name, parts=["collector"])`)

1. On a schedule: upsert the user's tickets (assignee, status, url, data.description_md, data.reviewers) and their PRs (`ticket_key`, `ci_state`; `data.reviewers` and `data.review_states` {login: approved | changes_requested | commented} - the ticket's window lists every reviewer once).
2. `tickets_track(key, source, reason, ttl)` for tickets the user follows without being the assignee (reviews, watches).
3. Subscribe to `tickets.filter.run` (run tracker queries) and `tickets.describe.request {key}` (fetch a description).
4. Derive the sub-status from what was collected and set it: `tickets_set(key, substatus, note)` (the note is the
   reason the user reads). Same sub-status but new information (another push after review): `renew=true`. For a
   one-off reaction with no sub-status: `tickets_queue_add(key, reason, dedupe="...", actions=[...])`.
5. Auto-fix is a subscription: a ticket with auto-fix on is subscribed to its agent session (the one the user chose
   in the ticket's window, else the latest linked). A collector that finds something the agent can fix watches the
   subscribed tickets - `tickets_autofix_subscriptions` (key, PRs with branch / head / CI state, the session with its
   cwd and branch), or the events `tickets.autofix.subscribed` / `unsubscribed` {key, session} - and sends each
   finding: `tickets_autofix_event(key, kind, title, prompt, meta, dedupe)` (a plugin: `ctx.emit("tickets.autofix.event",
   {...})`). kind: `ci_failed`, `review`, `conflict`, or its own; prompt: what the agent should do; meta: every detail
   the agent needs (the logs folder, failed tests, review comments with files and lines, the conflicting files, the
   CI build's URL); dedupe: one per failure (`ci:<pr>:<head sha>`), so polling sends it once. nspace sends it into the
   session as a message - the session wakes up and works on it; with no session it goes to Needs attention. A failed
   CI of a ticket's PR is built in (prs.ci_state). Auto-fix off: nothing is sent.

6. Ticket candidates: when something happened that may deserve a ticket (an alert, a red nightly build, a chat
   message, a log error), `tickets_candidate_add(title, body, url, project, dedupe, actions)`. The body is markdown:
   what happened and why it may need a ticket. `actions` are the buttons of its window, the plugin's own: `{title,
   kind: agent (text: a prompt, {title} {body} {data.x}) | command | tool | rpc | url, target, args, color}` - e.g.
   "Create in Jira" (rpc of the collector). The window has "Ask the agent to investigate", "Remove…" (asked first) and "Close" of its own. After making the ticket,
   `plugin_call('tickets', 'candidate_set', {id, status: 'done', ticket_key})`: the ticket goes onto the board.

The screen's font is `[plugins.tickets] font_size` (px); the user's own size (Settings -> Appearance) wins.
Everything that addresses the agent is violet (#8b5cf6): agent actions, "Send to agent", the auto-fix switch.

Secrets (tracker tokens) are declared in the collector (`SECRETS`), never put in files or the chat.

## "Needs attention" is a state machine over the sub-status

- A ticket is in the queue while its sub-status is **not quiet** and the user has **not marked it seen** since the
  sub-status was set or renewed. A new sub-status is loud by default, so no reaction is missed: mark quiet only the
  states that need nothing from the user (waiting for others, in progress, done). No sub-status: not in the queue.
- Seen holds until the sub-status changes to another loud one or a collector renews it; a quiet sub-status takes the
  ticket out by itself. Changing `quiet` of a sub-status re-checks every ticket (`reconcile` does it by hand).
- Manual items (`tickets_queue_add`) do not depend on sub-statuses; seen removes them.
- Every step is in `ticket_substatus_log` (set | renew | queued | seen | left, with note and source): read it with
  `sql` to explain to the user why a ticket is (or is not) in the queue.
