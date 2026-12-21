# nspace plugin API

A plugin extends the nspace service (backend), the IDE window, and the agent at once. Develop one like this:

1. `plugin_scaffold(name, parts=["backend","ui","skill"], description=...)` creates a working plugin in the first
   user plugin folder (`plugins.dirs`) and loads it. Every IDE window loads its window part at once.
2. Edit its files. A saved change reloads the plugin by itself: `.py` / `plugin.toml` reload the backend and the
   window part, `ui.js` and other files only the window part.
3. `plugin_check(name)` reloads it and reports: backend load error, rpc methods, tools, and from the IDE window
   whether `activate` ran and what it registered (commands, views). `plugin_logs(name)` has the tracebacks:
   import / setup errors, failed event handlers and rpc calls, exceptions in the window part (with stacks).
4. Try it: `plugin_call(name, method, args)` calls its backend; `ide_command(id, args)` runs its commands in the
   window; `ide_view(id, "show")` opens its views; `ide_state()` shows what the user sees.
5. Ship skills with it in `skills/<skill>/SKILL.md`; `plugin_skills_install(name)` installs them for Claude Code.

Never restart the service or the IDE to load a change; never edit nspace's own code for what a plugin can do.

## Folder

    <plugins dir>/my_plugin/
      plugin.toml       name, title, description, version
      __init__.py       backend (optional): NAME, DESCRIPTION, MODES, DEFAULTS, setup(ctx)
      ui.js             window part (optional): export function activate(ide) { ... }; export function deactivate()
      *.js, assets/     more modules and files: import './graph.js' from ui.js; ide.asset('assets/x.png') -> URL
      skills/<name>/SKILL.md

A one-file plugin `my_plugin.py` is a backend-only plugin. Built-in plugins live in `nspace/plugins/` the same way
(`visualizer/` is a system plugin with a window part).

## Backend: `setup(ctx)`

```python
NAME = "my_plugin"; DESCRIPTION = "..."; MODES = ("full",); DEFAULTS = {"limit": 100}

def setup(ctx):
    ctx.config            # DEFAULTS + [plugins.my_plugin] of the config
    ctx.log               # logging.Logger; its records go to plugin_logs
    ctx.dir               # the plugin folder (Path) or None
    ctx.store             # entities / records / props / blobs in the nspace database

    @ctx.rpc("search")                      # the window: await ide.backend.call("search", {q})
    async def search(args, call): return [...]          # also plugin_call("my_plugin", "search", {...})

    await ctx.ui.emit("progress", {"done": 3})          # the window: ide.backend.on("progress", fn)
    await ctx.ui.command("goto-file", {})               # run any IDE command in the user's window
    await ctx.agent.send("text", session_id)            # a message into an agent session
    await ctx.agent.skill("nspace-visualize", session_id, {"id": "x"}, "note")   # ask the session to run a skill

    @ctx.tool("my_tool", "what it does", {"q": {"type": "string"}}, required=["q"])
    async def my_tool(args, call): ...                  # an MCP tool for agents (and skills)

    @ctx.subscribe("code.index.idle")                   # bus events (patterns with *)
    async def on_idle(ev): ...
    await ctx.emit("my_plugin.changed", {...})

    @ctx.schedule("poll", "every 10m")
    async def poll(ev): ...

    @ctx.job("my_plugin.build", lane="my_plugin")      # long work: submitted, staged, waited for
    async def build(job): await job.stage("parsed", {...}); return {...}

    @ctx.route("GET", "data/*")                         # HTTP: /api/p/my_plugin/data/...
    async def data(req): ...

    ctx.on_unload(fn)                                   # cleanup on unload / reload
    code, out, err = await ctx.run(["git", "status"], cwd=...)   # a CLI, no console window
```

`call` (a ToolCall) has `session_id` (the agent session, for tools), `frontend_id` (the window, for rpc).
`ctx.service.code` is the code index service (symbols, files, references), `ctx.service.languages` the languages.

## Review notes

A plugin that collects review comments (a pull request's) writes them as review notes; the IDE shows them in Code
Notes → Review of the worktree whose repository and branch they are of, at their lines in the editor, and the user's
answers gather as drafts sent to the agent session (`review.reply` on the bus names each answered thread:
`{thread_id, source, external_id, repo, anchor, new}` - `new`: a review note the user started in the IDE (the context
menu's Add Review Note…, `source` "user", no `external_id`): a new comment for the pull request; the text: the thread's
messages).

```python
await ctx.review_notes.put("pr-12-comment-345", repo="owner/name", branch="feature", file="src/A.java",
                           line=10, end_line=12, title="PR #12", url="https://...", status="open",  # or resolved
                           messages=[{"id": 345, "author": "alice", "text": "Why here?", "created_at": 1700000000}])
await ctx.review_notes.remove("pr-12-comment-345")
rows = await ctx.review_notes.list(repo="owner/name", branch="feature")   # this plugin's, with their messages
```

`put` is idempotent: messages it already has (by `id`) are skipped, so a schedule can put a whole review again.
Each note gets a number (#N) in the branch's review notes, kept for good. `status` is the pull request's state:
"resolved" makes the note fixed, "open" brings back only a note the plugin itself closed (a status the agent or the
user set stays). `remove` keeps the note, as removed (it was in the pull request, it is not there now).

## Secrets: API tokens and passwords

A plugin that needs a token declares it; it never keeps it itself. The IDE asks the user for the missing ones on the
plugin's first start (a dialog with a password field; or `nspace secret set NAME` in a terminal), the value is stored
encrypted by the OS for this user (Windows DPAPI; macOS Keychain, Linux Secret Service hold the key of AES-GCM files)
in `<data>/secrets/` (see `nspace paths`), outside every project.

```python
SECRETS = {"teamcity.token": {"title": "TeamCity access token", "help": "read-only is enough",
                              "url": "https://teamcity.example.com/profile.html?item=accessTokens"}}
# or in plugin.toml:  [secrets."teamcity.token"]  title = "..."  help = "..."  url = "..."  optional = false

token = ctx.secrets.get("teamcity.token")     # at the moment of the request; raises SecretMissing until it is set
env = ctx.secrets.env({"TEAMCITY_TOKEN": "teamcity.token"})   # for ctx.run(..., env=env): the child process only
await ctx.secrets.ask("teamcity.token", "the server rejected it")   # drop it and ask the user again
ctx.secrets.has("teamcity.token")
@ctx.secrets.on_change                          # fn(name, is_set): the user entered (or removed) one
```

- Only declared names: `get` of another one raises PermissionError. Every read goes to the access log
  (`nspace secret log`: time, name, plugin - no values). Nothing is cached: read it again for the next request.
- Never write a secret to a file, a log, a URL, an event, a tool result or the chat. The agent sees names only
  (`secrets_list`) and asks the user through the IDE (`secret_ask`), never in the chat.
- A CLI that keeps its own login (gh, tc, az...) needs no secret: `ctx.run([...])`.
- `plugin_scaffold(name, parts=["collector"])` makes the skeleton of a data collector: a schedule, SECRETS, and the
  places to fill in for the user's infrastructure.

## Window: `activate(ide)`

Everything registered through `ide` belongs to the plugin and is removed on reload. Exceptions thrown in callbacks
given to `ide` are caught, shown in the status line and logged to `plugin_logs`.

```js
export function activate(ide) {
  ide.commands.register({ id: 'my.show', title: 'My: Show', keys: ['Ctrl+Alt+M'], menu: 'Tools',
                          description: 'args: {q}', run: async (args) => { ... return result; } });
  ide.commands.run('goto-file');          // any command (built-in ids: ide_commands)
  ide.keymap.bind('Ctrl+Alt+K', 'my.show');
  ide.menus.add('Analysis', 'my.show');   // a new top-level menu is created when needed

  ide.views.register('my.view', {
    title: 'My View', area: 'right',      // left | right | bottom | editor (under the editors) | float; the user can drag it
    description: 'tooltip',
    create(el, view) {                    // el: an empty element; any DOM, <canvas>, WebGL, <iframe>
      el.innerHTML = '<div class="pl-pad">...</div>';
      view.setTitle('My View: 3 items');
      return { dispose() {}, focus() {}, shown() {}, hidden() {} };
    },
    disposeOnHide: false,                 // true: create() again each time it is shown
    keys: {                               // the view's own keys: only these, only while the focus is in the view;
      'Ctrl+F': () => {},                 // they come before the IDE's keymap (names as in the keymap: Ctrl+Alt+Shift+X)
    },
     switcher: 'T',                        // Ctrl+T in the switcher (Ctrl+Tab / Ctrl+E) opens it; digits 1-9 are the IDE's
    global: false,                        // a view belongs to the active project: switching the project puts it away
                                          // and brings back the new project's panels (also into a collapsed area);
                                          // keep the view's own state per project with ide.events.on('project');
                                          // true: one view for all projects
  });
  ide.views.show('my.view'); ide.views.hide('my.view'); ide.views.move('my.view', 'float'); ide.views.isOpen(id);
  ide.views.collapse('bottom', true);     // panels left | right | bottom: collapse keeps the tabs; show() expands
  ide.views.toggleArea('left'); ide.views.hideAll(); ide.views.areas();   // -> {left: {collapsed, empty, views}, ...}

  // a screen: another view of the whole window in place of the panels and editors (the Tickets board); the status
  // line gets a button for it next to the IDE's own, a click switches; opening a file goes back to the editors
  ide.screens.register('my.screen', { title: 'My Screen', icon: '▦', keys: 'Ctrl+Alt+M',
    create(el, screen) { /* any DOM; screen.close() goes back */ return { dispose() {}, shown() {}, hidden() {}, focus() {} }; } });
  ide.screens.show('my.screen'); ide.screens.hide(); ide.screens.toggle('my.screen'); ide.screens.current();
  // its font: fontSize (px) in the spec or later ide.screens.update(id, { fontSize }) - take it from the plugin's own
  // setting ([plugins.<name>] font_size, read by an rpc); the user's size for the screen (Settings -> Appearance,
  // Ctrl+wheel over it) wins. Size everything in the screen in em so it follows.

  ide.appearance.get();                   // {theme, editorFont, editorSize, lineHeight, uiFont, uiSize}
  ide.appearance.set({ editorSize: 15 }); ide.appearance.on((a) => {});   // changed by the user or the agent

  ide.backend.call('search', { q });      // the plugin's @ctx.rpc; ide.backend.callOf(plugin, method, args)
  ide.backend.on('progress', (data) => {});   // ctx.ui.emit; ide.backend.onOf(plugin, topic, fn)
  ide.backend.tool('code_query', {...});  // any MCP tool

  ide.agent.send('text');                 // into the project's agent session
  ide.agent.skill('nspace-visualize', { id: 'x' }, 'note');
  ide.agent.use(sessionId);               // make it the project's session (voice, ide.agent.send go there)
  await ide.agent.current();              // the project's session (or null)

  ide.editor.open('src/A.java', { line: 10, end_line: 12, highlight: 'my', message: 'here' });  // relative to the project
  ide.editor.active();                    // {project, file, line, col, selection, visible}
  ide.editor.highlight('my', { path, line, end_line, col, end_col }, 'message', 'info' | 'focus' | 'warning');
  ide.editor.clear('my');
  // a diff of two texts in a tab of its own (the visualizer walks a change's code this way); side: 'before' | 'after'
  await ide.editor.diff({ key, path, title, left, right });     // opens the tab (or shows it again)
  ide.editor.diffMark(key, 'after', 'my', { line, end_line, col, end_col }, 'info' | 'focus' | 'call');
  ide.editor.diffUnmark(key | null, 'my');  ide.editor.diffShow(key, 'before', line);  ide.editor.hasDiff(key);
  ide.editor.blinkTab(key, ms);              // a tab blinks: the code goes on in that file

  ide.events.on('tab' | 'cursor' | 'save' | 'project', (data) => {});
  ide.events.on('voice', (v) => {});   // {state: idle | recording | sending | transcribing, session: {id, name}, heard?, skipped?}
  ide.ui.toast('...'); ide.ui.status('...');
  await ide.ui.pick({ title, items: [{ title, detail, ...any }] | async (q) => [...] });   // -> item | null
  await ide.ui.input('Name', 'value'); await ide.ui.confirm('Sure?');
  ide.ui.menu([{ title, run }], anchorElement); ide.ui.open('https://...');   // a link in the browser
  ide.project();                          // {id, name, root}
  ide.storage.get(k, dflt) / set(k, v); ide.storage.project().get(k) / set(k, v)
  ide.asset('assets/x.png');              // URL of a file of the plugin
  ide.onDispose(() => {});                // e.g. remove a window.addEventListener
}
```

The page's CSS variables (`--bg`, `--bg2`, `--bg3`, `--panel`, `--fg`, `--fg2`, `--mut`, `--acc`, `--border`) follow
the color scheme; classes `btn`, `tb`, `pl-pad`, `mut` are there to use. Fonts follow the settings too: a view that
shows text (code, logs) uses `font: var(--ed-size)/var(--ed-lh) var(--ed-font)`, a tool view `var(--ui-size)` and
`var(--ui-font)` (the page's default). Size things in `calc(var(--ui-size) ...)`, not fixed px, so they grow with the font.

Each plugin window has its own font size (Ctrl+wheel over it, Settings → Appearance → Plugin windows): it is set on
the view's element, so size text in `em` or inherit it, and use `var(--ed-size)` for code inside the view.

What the user looks at, for the agent: a voice message (Ctrl+R) carries the place in the editor and the window
that has the focus. A view says what is in it by a function on any of its elements, the nearest one above the focus
answers; without it the agent gets the view's title and the selected text:

```js
el.nsContext = () => ({ panel: 'Build', job: 'deploy-42', selected_step: 'tests', failed: ['A.java:12'] });
```

## Agent tools for the window

`ide_commands(query)`, `ide_command(id, args)`, `ide_views()`, `ide_view(id, action, area)`, `ide_layout(action, area)`,
`ide_appearance(set)`, `ide_state()`,
`plugin_call`, `plugin_check`, `plugin_logs`, `plugin_scaffold`, `plugin_reload`, `plugins_list`, `plugin_skills_install`.
