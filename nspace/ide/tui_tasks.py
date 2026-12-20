"""Scheduled tasks in the terminal, as the window's File -> Scheduled Tasks: the tasks on the left; the chosen one's
schedule, handlers, runs; a run's outcome per handler (the error, the traceback). The problems' red light in the corner
of the status line (failed / unhandled / overdue tasks) opens their list; a problem opens its run here."""
from __future__ import annotations

import asyncio
import datetime as dt

from rich.markup import escape
from rich.text import Text
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, OptionList, Static
from textual.widgets.option_list import Option

BAD = ("error", "interrupted", "no-handlers")
STYLE = {"ok": "green", "error": "bold red", "interrupted": "bold red", "no-handlers": "bold red", "running": "bold blue"}


def when(t) -> str:
    try:
        return f"{dt.datetime.fromtimestamp(float(t)):%m-%d %H:%M:%S}" if t else ""
    except (TypeError, ValueError, OSError):
        return ""


def took(r: dict) -> str:
    a, b = r.get("started_at"), r.get("finished_at")
    return f"{b - a:.2f} s" if a and b and b - a < 10 else (f"{b - a:.0f} s" if a and b else "")


def badge(st: str | None) -> Text:
    return Text(f"{(st or 'never'):<11}", style=STYLE.get(st or "", "dim"))


class TasksScreen(ModalScreen):
    """Tab moves between the tasks, the runs and the details; r: run now, o: on / off, d: dismiss the run's problem."""
    BINDINGS = [Binding("escape", "dismiss(None)", "Close"), Binding("r", "run_now", "Run now"),
                Binding("o", "toggle", "On / off"), Binding("d", "seen", "Dismiss the problem")]
    DEFAULT_CSS = """
    TasksScreen { align: center middle; }
    TasksScreen > Vertical { width: 96%; height: 92%; border: round $accent; background: $panel; }
    TasksScreen #tk-top { height: 1; }
    TasksScreen #tk-title { height: 1; width: 1fr; padding: 0 1; text-style: bold; }
    TasksScreen #tk-close { width: 5; min-width: 3; }
    TasksScreen #tk-body { height: 1fr; }
    TasksScreen #tk-tasks { width: 38; height: 1fr; border: none; border-right: solid $panel-lighten-2; }
    TasksScreen #tk-side { width: 1fr; }
    TasksScreen #tk-head { height: auto; padding: 0 1; }
    TasksScreen #tk-runs { height: 1fr; max-height: 40%; border: none; border-top: solid $panel-lighten-2; }
    TasksScreen #tk-detail { height: 1fr; border-top: solid $panel-lighten-2; padding: 0 1; }
    TasksScreen #tk-keys { height: 1; padding: 0 1; color: $text-muted; }
    """

    def __init__(self, core, schedule: str | None = None, run: int | None = None):
        super().__init__()
        self.core, self.cur, self.run_id = core, schedule, run
        self.rows: list[dict] = []
        self.runs: list[dict] = []

    def compose(self):
        with Vertical():
            with Horizontal(id="tk-top"):
                yield Static("Scheduled Tasks", id="tk-title")
                yield Button("✕", id="tk-close", compact=True, tooltip="Close (Esc)")
            with Horizontal(id="tk-body"):
                yield OptionList(id="tk-tasks")
                with Vertical(id="tk-side"):
                    yield Static("", id="tk-head")
                    yield OptionList(id="tk-runs")
                    with VerticalScroll(id="tk-detail"):
                        yield Static("", id="tk-out")
            yield Static("Tab: tasks / runs / details   r: run now   o: on / off   d: dismiss the problem   Esc: close",
                         id="tk-keys")

    async def on_mount(self):
        await self.refresh_all()
        self.query_one("#tk-tasks").focus()

    async def refresh_all(self, ev: dict | None = None):
        try:
            self.rows = await self.core.schedules()
        except Exception as e:  # noqa: BLE001
            self.query_one("#tk-head", Static).update(Text(str(e), style="red"))
            return
        if not self.cur and self.rows:
            self.cur = next((r["name"] for r in self.rows if r.get("last_status") in BAD), self.rows[0]["name"])
        ol = self.query_one("#tk-tasks", OptionList)
        ol.clear_options()
        for r in self.rows:
            st = "running" if r.get("running") else r.get("last_status")
            t = Text.assemble(badge(st), (r["name"], "" if r.get("active") else "dim"),
                              ("  off" if not r.get("enabled", 1) else "", "dim"))
            ol.add_option(Option(t, id=r["name"]))
        if not self.rows:
            ol.add_option(Option(Text("No scheduled tasks: plugins declare them", style="dim"), disabled=True))
        names = [r["name"] for r in self.rows]
        if self.cur in names:
            ol.highlighted = names.index(self.cur)
        if not ev or ev.get("name") == self.cur:
            await self.show_task()

    def task(self) -> dict | None:
        return next((r for r in self.rows if r["name"] == self.cur), None)

    async def show_task(self):
        r = self.task()
        head = self.query_one("#tk-head", Static)
        if not r:
            head.update("")
            return
        hs = ", ".join(r.get("handlers") or []) or "[red]none: nothing runs[/]"
        head.update(f"[b]{escape(r['name'])}[/]\n"
                    f"[dim]Schedule[/]    {escape(r.get('spec') or '')}\n"
                    f"[dim]Declared by[/] {escape(r.get('owner') or '')}{'' if r.get('active') else '  [dim](its plugin is not loaded)[/]'}\n"
                    f"[dim]Handlers[/]    {hs if r.get('handlers') else hs}\n"
                    f"[dim]Last run[/]    {when(r.get('last_run'))} {escape(r.get('last_status') or '')}\n"
                    f"[dim]Next run[/]    {when(r.get('next_run')) if r.get('enabled', 1) else 'off'}   [dim]runs[/] {r.get('runs') or 0}"
                    + (f"\n[dim]Last error[/]  [red]{escape(r['last_error'].strip())}[/]" if r.get("last_error") else ""))
        runs_err = ""
        try:
            self.runs = await self.core.schedule_runs(r["name"], 100)
        except Exception as e:  # noqa: BLE001 - an older service: what failed is still shown above
            self.runs, runs_err = [], str(e)
        if self.run_id is None and self.runs and self.runs[0]["status"] in BAD:
            self.run_id = self.runs[0]["id"]
        ol = self.query_one("#tk-runs", OptionList)
        ol.clear_options()
        for x in self.runs:
            last = [s for s in (x.get("error") or "").splitlines() if s.strip()][-1:]
            ol.add_option(Option(Text.assemble(badge(x["status"]), f"{when(x['started_at'])}  ", (f"{took(x):>8}  ", "dim"),
                                               ("by hand  " if x.get("manual") else "missed  " if x.get("missed") else "", "dim"),
                                               ((last[0] if last else "")[:120], "dim")), id=str(x["id"])))
        if not self.runs:
            ol.add_option(Option(Text(f"The runs could not be read: {runs_err} (an older service: restart it)", style="red")
                                 if runs_err else Text("No runs yet", style="dim"), disabled=True))
        ids = [x["id"] for x in self.runs]
        if self.run_id in ids:
            ol.highlighted = ids.index(self.run_id)
        await self.show_run()

    async def show_run(self):
        out = self.query_one("#tk-out", Static)
        if not self.run_id:
            out.update(Text("Choose a run: what each handler said, the error", style="dim"))
            return
        try:
            x = await self.core.schedule_run_get(self.run_id)
        except Exception as e:  # noqa: BLE001
            out.update(Text(f"Run #{self.run_id} could not be read: {e}", style="red"))
            return
        t = Text()
        t.append_text(badge(x["status"]))
        t.append(f" run #{x['id']} · {when(x['started_at'])} → {when(x.get('finished_at'))} · {took(x)}")
        if x["status"] in BAD and not x.get("seen"):
            t.append("   d: dismiss the problem", style="dim")
        t.append("\n")
        if x["status"] == "no-handlers":
            t.append("Nobody handles this task: its plugin is off or failed to load.\n", style="red")
        outs = x.get("outcomes") if isinstance(x.get("outcomes"), list) else []
        for o in outs:
            t.append("\n")
            t.append(" ok " if o.get("ok") else " error ", style="bold green" if o.get("ok") else "bold white on red")
            t.append(f" {o.get('owner') or ''}", style="bold")
            t.append(f"  {o.get('ms', '')} ms\n", style="dim")
            if o.get("ok"):
                if o.get("result") not in (None, "null"):
                    t.append(f"{o['result']}\n")
            else:
                t.append(f"{o.get('error') or ''}\n", style="red")
                if o.get("traceback"):
                    t.append(o["traceback"], style="#ffb4b4")
        if not outs and x.get("error"):
            t.append(x["error"], style="#ffb4b4")
        elif not outs and x["status"] != "no-handlers":
            t.append("Interrupted: the service stopped while it ran; no handler finished." if x["status"] == "interrupted"
                     else "Still running…" if x["status"] == "running" else "Nothing was recorded for this run.", style="dim")
        out.update(t)

    async def on_option_list_option_highlighted(self, ev: OptionList.OptionHighlighted):
        if ev.option.disabled or ev.option.id is None:
            return
        if ev.option_list.id == "tk-tasks" and ev.option.id != self.cur:
            self.cur, self.run_id = ev.option.id, None
            await self.show_task()
        elif ev.option_list.id == "tk-runs" and int(ev.option.id) != self.run_id:
            self.run_id = int(ev.option.id)
            await self.show_run()

    def on_option_list_option_selected(self, ev: OptionList.OptionSelected):
        nxt = {"tk-tasks": "#tk-runs", "tk-runs": "#tk-detail"}.get(ev.option_list.id or "")
        if nxt:
            self.query_one(nxt).focus()

    def on_button_pressed(self, ev):
        if ev.button.id == "tk-close":
            self.dismiss(None)

    async def action_run_now(self):
        r = self.task()
        if r and r.get("active"):
            await self.core.schedule_run_now(r["name"])
            self.app.notify(f"{r['name']}: started")

    async def action_toggle(self):
        r = self.task()
        if r:
            await self.core.schedule_enable(r["name"], not r.get("enabled", 1))
            await self.refresh_all()

    def action_seen(self):
        """Asked first, as in the window: a stray D does not hide a failure."""
        if not self.run_id:
            return
        from nspace.ide.tui import Confirm
        rid, name = self.run_id, self.cur

        async def yes():
            await self.core.problem_dismiss(f"run:{rid}")
            await self.show_run()
        self.app.push_screen(Confirm(f"Dismiss the problem: the failed run #{rid} of {name}? The red light stops showing it; "
                                     "the run stays in the task's history, and the next failure is a problem again.",
                                     "Dismiss", "Keep"), lambda v: v and self.app.call_later(yes))


class TasksMixin:
    """IdeTui's part: the actions, the light, the refresh on the service's events."""

    def action_scheduled_tasks(self, schedule: str | None = None, run: int | None = None):
        self.push_screen(TasksScreen(self.core, schedule, run))

    async def refresh_problems(self):
        try:
            self.problems_now = await self.core.problems()
        except Exception:  # noqa: BLE001
            self.problems_now = []
        items = self.__dict__.setdefault("status_items", {})
        n = len(self.problems_now)
        if n:
            items["~problems"] = {"text": f"● {n}" if n > 1 else "●", "style": "bold red", "action": "problems",
                                  "blink": True}
        else:
            items.pop("~problems", None)
        self.render_status(None)

    def action_problems(self):
        rows = list(getattr(self, "problems_now", None) or [])

        async def src(q):
            return [p for p in rows if not q or q.lower() in (p["title"] + (p.get("detail") or "")).lower()]

        def take(p):
            if not p.get("open"):
                return self.action_scheduled_tasks(p.get("schedule"), p.get("run"))   # its run; d there dismisses it
            # a plugin's problem (auto-fix): Open (its window: the ticket's) or Dismiss, asked first
            acts = [{"id": "open", "title": "Open"}] + ([{"id": "dismiss", "title": "Dismiss…"}] if p.get("dismiss") else [])

            async def asrc(q):
                return acts

            async def act(a):
                from nspace.ide.tui import Confirm
                if a["id"] == "open":
                    await self.plugins.run_command(p["open"]["command"], p["open"].get("args") or {})
                    return
                fut = asyncio.get_running_loop().create_future()
                self.push_screen(Confirm(p.get("dismiss_text") or f"Dismiss the problem: {p['title']}?", "Dismiss", "Keep",
                                         fut), lambda v: fut.done() or fut.set_result(v))
                if await fut:
                    await self.core.problem_dismiss(p["id"])
                    await self.refresh_problems()
            self._pick(p["title"], asrc, lambda a, q: Text(a["title"]), act, allow_empty=True)
        self._pick("Problems (Enter: open it: the run, or Open / Dismiss…)", src,
                   lambda p, q: Text.assemble(("● ", "bold red"), (p["title"], "bold"), (f"  {when(p.get('at'))}", "dim"),
                                              (f"\n  {p['detail'].strip()}" if p.get("detail") else "", "dim")),
                   take, allow_empty=True)

    def on_tasks_event(self, ev: dict):
        topic = ev.get("topic") or ""
        if topic == "problems.changed":
            self.call_later(self.refresh_problems)
        elif topic == "scheduler.run":
            for s in self.screen_stack:
                if isinstance(s, TasksScreen):
                    self.call_later(s.refresh_all, ev.get("data") or {})
