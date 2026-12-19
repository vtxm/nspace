"""The visualizer in the terminal IDE: its scenarios play in this terminal with tools/term.js (pixels where the
terminal draws sixel or kitty pictures, braille elsewhere, the voice-over aloud); Q returns to the IDE.
Ctrl+E, 6 lists the visualizations made in nspace, the one the agent showed last first. When the agent shows one
(viz {id}, ui.visualizer.open) the IDE does not give the terminal away unasked: it says so, and Ctrl+E, 6 plays it.
"""
from __future__ import annotations

import os
import shutil

from rich.text import Text


def activate(tui):
    async def scenarios():
        r = await tui.backend.call("scenarios", {})
        if not r.get("configured"):
            raise RuntimeError(f"exec-visualizer is not configured ([plugins.visualizer] viewer; now {r.get('viewer')})")
        return r

    async def play(id=None, step=None, **a):
        if not id:
            return
        r = await scenarios()
        node, tool = shutil.which("node"), os.path.join(r.get("viewer") or "", "tools", "term.js")
        if not node or not os.path.isfile(tool):
            tui.ui.notify("the terminal player needs Node.js (node) and the visualizer's tools/term.js", severity="error")
            return
        tui.storage["last"] = id
        tui.save()
        argv = [node, tool, id] + (["--step", str(step)] if step else [])
        await tui.run_external(argv, cwd=r.get("viewer"), env={"EXECVIZ_DATA": r.get("data") or ""},
                               banner=f"{id} plays in a window of its own: Space pause · ←/→ steps · V voice · Q closes it")
        return {"played": id}

    async def choose(**a):
        try:
            r = await scenarios()
        except Exception as e:  # noqa: BLE001
            return tui.ui.notify(str(e), severity="warning")
        last = tui.storage.get("last")
        rows = sorted(r.get("scenarios") or [], key=lambda x: x["id"] != last)

        async def src(q):
            return [x for x in rows if not q or q.lower() in f"{x['id']} {x.get('title') or ''}".lower()]
        tui.ui.pick("Show Visualization (plays in this terminal; Q returns)", src,
                    lambda x, q: Text.assemble(("▶ " + (x.get("title") or x["id"]), "bold"),
                                               (f"  {x['id']} · {x.get('kind') or ''} · {x.get('steps') or 0} steps", "dim")),
                    lambda x: play(id=x["id"]))

    def shown(d):
        if (d or {}).get("id"):
            tui.storage["last"] = d["id"]
            tui.ui.notify(f"Visualization {d['id']} is ready: Ctrl+E, 6 plays it in this terminal", timeout=12)
            return {"shown": "announced: the terminal IDE plays it on Ctrl+E, 6"}

    async def viz(id=None, **a):          # the window's command: from the agent, it is announced, not played
        return shown({"id": id}) if id else await choose()

    tui.commands.register("viz", title="Show Visualization", panel="6", run=viz, description="args {id}: announced")
    tui.commands.register("visualizer.play", title="Visualizer: Play", run=play, description="args {id, step?}: plays now")
    tui.backend.on("open", shown)
