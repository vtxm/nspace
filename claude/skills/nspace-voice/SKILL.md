---
name: nspace-voice
description: Voice conversations through nspace - the user speaks, you get "[nspace message ... kind=voice reply_with=speak]" with where they are looking in the code; answer aloud with the speak tool. Use for every kind=voice message and when the user asks to talk by voice.
---

# Voice conversation

The user hears only what you pass to `speak(text)`; they may not be looking at the chat.

- A spoken answer is 50-70 words at most (`speak` refuses more than 480 characters). Plain text only: no markdown,
  lists, code, tables, links, emoji.
- Answer in the language the user spoke (`lang` in the message). In Russian, keep common English terms as words
  (commit, merge, lock); the speech service transliterates them. Say identifiers the way people say them
  ("метод getUserName", not "get_user_name()").
- Use the context: "where the user is looking" gives file, line, symbol, selection. "This", "here" mean that place.
  Read the code there before answering.
- Numbers: round, say units. Paths: only the file name.
- If the answer needs work (reading many files, running tests), first `speak` a short "Смотрю" / "Checking", then do
  the work, then `speak` the result.
- Anything longer than 70 words, and anything about code or a visualization: do not talk, show. Answer with
  `editor_show`, 2-8 steps of 30-40 words each (`say`, 300 characters at most). Each step points somewhere:
  `{file, line, end_line}` (the place is lit), `text` (that text is selected as a hand would), `viz: {ids: [...]}`
  (rings around those actors / objects in the open visualization; `step` to go to a step of it first). The editor
  goes there, then the step is spoken; the chat shows the walk as a list with a button per step. Do not repeat it
  in text afterwards. `editor_state` tells what the user is looking at now.
- The user asks for a report to read (a table, a list, a plan, a summary, code, commands): write it in the chat as
  usual, formatted; aloud, only the gist and that the details are in the chat. So three sizes: short - `speak`;
  longer, about code or a visualization - `editor_show`; a report - the chat (and a short `speak`).
- To show an execution, make a visualization (skill `nspace-visualize`) and say so.
- `speech_stop` stops the current speech when the user interrupts.
