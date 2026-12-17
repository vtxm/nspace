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
    title: 'My View', area: 'right',      // left | right | bottom | float; the user can drag it elsewhere
    description: 'tooltip',
    create(el, view) {                    // el: an empty element; any DOM, <canvas>, WebGL, <iframe>
      el.innerHTML = '<div class="pl-pad">...</div>';
      view.setTitle('My View: 3 items');
      return { dispose() {}, focus() {}, shown() {}, hidden() {} };
    },
    disposeOnHide: false,                 // true: create() again each time it is shown
  });
  ide.views.show('my.view'); ide.views.hide('my.view'); ide.views.move('my.view', 'float'); ide.views.isOpen(id);
  ide.views.collapse('bottom', true);     // panels left | right | bottom: collapse keeps the tabs; show() expands
  ide.views.toggleArea('left'); ide.views.hideAll(); ide.views.areas();   // -> {left: {collapsed, empty, views}, ...}

  ide.appearance.get();                   // {theme, editorFont, editorSize, lineHeight, uiFont, uiSize}
  ide.appearance.set({ editorSize: 15 }); ide.appearance.on((a) => {});   // changed by the user or the agent

  ide.backend.call('search', { q });      // the plugin's @ctx.rpc; ide.backend.callOf(plugin, method, args)
  ide.backend.on('progress', (data) => {});   // ctx.ui.emit; ide.backend.onOf(plugin, topic, fn)
  ide.backend.tool('code_query', {...});  // any MCP tool

  ide.agent.send('text');                 // into the project's agent session
  ide.agent.skill('nspace-visualize', { id: 'x' }, 'note');

  ide.editor.open('src/A.java', { line: 10, end_line: 12, highlight: 'my', message: 'here' });  // relative to the project
  ide.editor.active();                    // {project, file, line, col, selection, visible}
  ide.editor.highlight('my', { path, line, end_line, col, end_col }, 'message', 'info' | 'focus' | 'warning');
  ide.editor.clear('my');

  ide.events.on('tab' | 'cursor' | 'save' | 'project', (data) => {});
  ide.ui.toast('...'); ide.ui.status('...');
  await ide.ui.pick({ title, items: [{ title, detail, ...any }] | async (q) => [...] });   // -> item | null
  await ide.ui.input('Name', 'value'); await ide.ui.confirm('Sure?');
  ide.ui.menu([{ title, run }], anchorElement);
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

## Agent tools for the window

`ide_commands(query)`, `ide_command(id, args)`, `ide_views()`, `ide_view(id, action, area)`, `ide_layout(action, area)`,
`ide_appearance(set)`, `ide_state()`,
`plugin_call`, `plugin_check`, `plugin_logs`, `plugin_scaffold`, `plugin_reload`, `plugins_list`, `plugin_skills_install`.
