// The window's left panel keeps the user's choice: a plugin's view brought back after the start (Agents, saved open)
// does not take it after Ctrl+K (the Commit view). Run by tests/test_dock_js.py: node dock_left_choice.mjs <host.js url>
const el = () => ({ dataset: {}, classList: { add() {}, remove() {}, toggle() {}, contains: () => false }, remove() {}, focus() {}, style: {}, appendChild() {}, querySelector: () => null });
globalThis.document = { createElement: el };
const { Dock } = await import(process.argv[2]);
const seen = [];
const d = { app: { classList: { contains: () => false, toggle() {}, remove() {} }, style: { setProperty() {}, getPropertyValue: () => '' } },
  $: () => null, leftViews: (views, active) => seen.push(active), saveLayout() {}, onAreas() {}, onError: (o, e) => console.error(e), contextMenu() {} };
const dock = new Dock(d);
dock.restore({ views: { 'agents.sessions': { area: 'left', open: true } } });
dock.leftActivate(null);                                      // the user: Ctrl+K (the Commit view)
dock.register('agents.sessions', { title: 'Agents', area: 'left', global: true, create: () => ({}) }, 'agents');
await new Promise((r) => setTimeout(r, 50));
console.log(JSON.stringify({ chosen: dock.areas.left.active, renders: seen }));
const dock2 = new Dock(d); seen.length = 0;                   // without a choice: it comes back in front, as before
dock2.restore({ views: { 'agents.sessions': { area: 'left', open: true } } });
dock2.register('agents.sessions', { title: 'Agents', area: 'left', global: true, create: () => ({}) }, 'agents');
await new Promise((r) => setTimeout(r, 50));
console.log(JSON.stringify({ unchosen: dock2.areas.left.active }));
// spec.always: a tab from the start (saved closed by a layout that knew nothing of it), behind the project; the
// user closing it is kept
const spec = { title: 'Agents', area: 'left', global: true, always: true, create: () => ({}) };
const dock3 = new Dock(d);
dock3.restore({ views: { 'agents.sessions': { area: 'left', open: false } } });
dock3.register('agents.sessions', spec, 'agents');
await new Promise((r) => setTimeout(r, 50));
const tab = dock3.areas.left.ids.slice(), front = dock3.areas.left.active;
dock3.close('agents.sessions');
const saved = dock3.layout().views['agents.sessions'];
const dock4 = new Dock(d);
dock4.restore({ views: { 'agents.sessions': saved } });
dock4.register('agents.sessions', spec, 'agents');
await new Promise((r) => setTimeout(r, 50));
console.log(JSON.stringify({ tab, front, saved, after: dock4.areas.left.ids }));
process.exit(0);
