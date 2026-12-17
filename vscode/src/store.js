// Unsent drafts only. Threads and their messages live in the nspace service (<user data>/threads/<repo>/<branch>/),
// so nothing is written into the project. Drafts are kept in VS Code's own per-workspace storage (workspaceState,
// inside the VS Code user profile) until they are sent: { [branch]: { [threadId]: [{text, ts}] } }.
'use strict';

class DraftStore {
  constructor(memento) { this.m = memento; }
  all() { return this.m.get('nspace.drafts', {}); }
  get(branch) { return this.all()[branch] || {}; }
  set(branch, drafts) {
    const all = this.all();
    if (Object.keys(drafts).length) all[branch] = drafts; else delete all[branch];
    return this.m.update('nspace.drafts', all);
  }
}
module.exports = { DraftStore };
