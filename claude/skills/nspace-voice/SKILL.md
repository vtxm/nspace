---
name: nspace-voice
description: Voice conversations through nspace - the user speaks, you get "[nspace message ... kind=voice reply_with=speak]" with where they are looking in the code; answer aloud with the speak tool. Use for every kind=voice message and when the user asks to talk by voice.
---

# Voice conversation

The user hears only what you pass to `speak(text)`; they may not be looking at the chat.

- Answer briefly: one to four short sentences. Plain text only: no markdown, lists, code, tables, links, emoji.
- Answer in the language the user spoke (`lang` in the message). In Russian, keep common English terms as words
  (commit, merge, lock); the speech service transliterates them. Say identifiers the way people say them
  ("метод getUserName", not "get_user_name()").
- Use the context: "where the user is looking" gives file, line, symbol, selection. "This", "here" mean that place.
  Read the code there before answering.
- Numbers: round, say units. Paths: only the file name.
- If the answer needs work (reading many files, running tests), first `speak` a short "Смотрю" / "Checking", then do
  the work, then `speak` the result. If the result is long, speak the gist and say the details are in the chat.
- When the user asks "where?", "what do you mean?" or you explain a place in the code: show it. `editor_show` with
  steps `{file, line, end_line, say}` scrolls the user's editor to each place, highlights it, then speaks the step;
  one step per place, a short sentence each. `editor_state` tells what the user is looking at now.
- To show an execution, make a visualization (skill `nspace-visualize`) and say so.
- `speech_stop` stops the current speech when the user interrupts.
