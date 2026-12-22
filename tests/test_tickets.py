"""The Tickets board (system plugin `tickets`): which tickets are the user's, columns and lanes, quick filters, the
attention queue, sub-statuses, actions, auto-fix."""
import asyncio
import unittest

from nspace.core.bus import Listener
from nspace.plugins.tickets import fill, passes
from tests.helpers import make_service


class RulesTest(unittest.TestCase):
    def test_rules_and_templates(self):
        card = {"key": "A-1", "status": "In Review", "sources": ["mine", "review"], "data": {"sprint": "S5"}, "autofix": False}
        self.assertTrue(passes(card, [{"field": "status", "value": "in review"}]))
        self.assertTrue(passes(card, [{"field": "sources", "op": "in", "value": ["review"]}]))
        self.assertFalse(passes(card, [{"field": "sources", "op": "ne", "value": "mine"}]))
        self.assertTrue(passes(card, [{"field": "data.sprint", "op": "contains", "value": "s"}, {"field": "autofix", "op": "empty"}]))
        self.assertEqual(fill("{key} in {data.sprint}{nope}", card), "A-1 in S5")


class TicketsBoardTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s, self.tmp = make_service()
        await self.s.start()
        st = self.s.store
        await st.upsert("teams", {"id": "core", "name": "Core"})
        await st.upsert("people", {"id": "me", "name": "Me", "jira": "me.j", "team_id": "core", "is_me": 1})
        await st.upsert("people", {"id": "ann", "name": "Ann", "jira": "ann.j", "team_id": "core"})
        await st.upsert("tickets", {"key": "A-1", "title": "Mine", "status": "In Progress", "assignee": "me.j", "priority": "High"})
        await st.upsert("tickets", {"key": "A-2", "title": "Ann's, I review", "status": "In Review", "assignee": "ann.j"})
        await st.upsert("tickets", {"key": "A-3", "title": "Done long ago", "status": "Closed", "assignee": "me.j"})
        await st.upsert("tickets", {"key": "B-9", "title": "Nobody's", "status": "Open", "assignee": "bob"})

    async def asyncTearDown(self):
        await self.s.stop()

    async def call(self, method, **args):
        return await self.s.tools.call("plugin_call", {"plugin": "tickets", "method": method, "args": args}, None)

    async def test_board_queue_state_and_filters(self):
        await self.call("track", key="A-2", source="review", reason="you review it")
        b = await self.call("board")
        keys = {t["key"] for lane in b["lanes"] for t in lane["tickets"]}
        self.assertEqual(keys, {"A-1", "A-2", "A-3"})                    # B-9 is nobody's business of mine
        self.assertEqual([lane["id"] for lane in b["lanes"]], ["me", "ann"])   # me first, then the team
        self.assertFalse(b["configured"])

        # columns: statuses no column takes are off the board
        await self.call("config_set", table="columns", rows=[
            {"id": "doing", "title": "Doing", "statuses": ["In Progress"]},
            {"id": "review", "title": "Review", "statuses": ["in review"]}])
        await self.call("config_set", table="fields", rows=[{"id": "prio", "title": "Priority", "path": "priority",
                                                             "colors": {"High": "red"}}])
        b = await self.call("board")
        self.assertEqual([c["id"] for c in b["columns"]], ["doing", "review"])
        cards = {t["key"]: t for lane in b["lanes"] for t in lane["tickets"]}
        self.assertEqual(set(cards), {"A-1", "A-2"})
        self.assertEqual(cards["A-1"]["fields"], [{"id": "prio", "title": "Priority", "value": "High", "color": "red"}])
        self.assertEqual(cards["A-2"]["column"], "review")
        self.assertEqual((await self.call("board", person="ann"))["lanes"][0]["tickets"][0]["key"], "A-2")

        # a local quick filter; a tracker filter asks the collectors and shows what they tracked
        await self.call("filter_save", id="reviews", title="Reviews", rules=[{"field": "sources", "value": "review"}])
        self.assertEqual([t["key"] for lane in (await self.call("board", filter="reviews"))["lanes"] for t in lane["tickets"]],
                         ["A-2"])
        listener = self.s.bus.add_listener(Listener(["tickets.filter.run"]))
        await self.call("filter_save", id="jql", title="Team bugs", tracker="jira", query="type = Bug")
        ev = await asyncio.wait_for(listener.queue.get(), 5)
        self.assertEqual(ev["data"]["source"], "filter:jql")
        self.s.bus.remove_listener(listener)
        await self.call("track", key="A-1", source="filter:jql", reason="Team bugs")
        self.assertEqual([t["key"] for lane in (await self.call("board", filter="jql"))["lanes"] for t in lane["tickets"]],
                         ["A-1"])

        # the attention queue: order, to the top, seen; a ticket only in the queue is on the board
        q1 = await self.call("queue_add", key="A-1", reason="CI failed")
        q2 = await self.call("queue_add", key="B-9", reason="asked for your opinion")
        self.assertEqual([q["ticket_key"] for q in (await self.call("queue"))["queue"]], ["A-1", "B-9"])
        await self.call("queue_move", id=q2["id"], to="top")
        self.assertEqual([q["ticket_key"] for q in (await self.call("queue"))["queue"]], ["B-9", "A-1"])
        await self.call("config_set", table="columns", rows=[{"id": "open", "title": "Open", "statuses": ["Open"]}])
        self.assertIn("B-9", {t["key"] for lane in (await self.call("board"))["lanes"] for t in lane["tickets"]})
        await self.call("queue_seen", id=q1["id"])
        self.assertEqual([q["ticket_key"] for q in (await self.call("queue"))["queue"]], ["B-9"])
        again = await self.call("queue_add", key="B-9", reason="still", dedupe="x")
        self.assertTrue(again["added"])
        self.assertFalse((await self.call("queue_add", key="B-9", reason="still again", dedupe="x"))["added"])

        # a sub-status that is not quiet puts the ticket into the queue
        await self.call("config_set", table="substatuses", rows=[{"id": "re_review", "title": "Look again", "color": "#c80"}])
        t = await self.call("set_state", key="A-2", substatus="re_review", note="the author fixed the comments")
        self.assertEqual(t["substatus"], "re_review")
        self.assertEqual(t["queue"][0]["reason"], "the author fixed the comments")

    async def test_autofix_that_did_not_work_lights_the_red_light(self):
        """"красная лампочка ... если автофикс не смог отправить ... в сессию, либо не дождался от нее ответа": the send
        failed, no session, the message not taken in autofix_wait_minutes; Open: the ticket; Dismiss: gone."""
        await self.s.register_session("sess-1", name="fix A-1", cwd=str(self.tmp), status="seen")
        await self.s.store.link_ticket_session("A-1", "sess-1", "name")
        await self.call("set_state", key="A-1", autofix=True)
        await self.call("set_state", key="A-2", autofix=True)
        probs = lambda: self.s.scheduler.problems()                                      # noqa: E731
        self.assertEqual([p for p in await probs() if p["id"].startswith("autofix:")], [])
        # delivered, not taken yet: no problem until the wait is over
        r = await self.call("autofix_event", key="A-1", kind="ci_failed", title="CI red")
        self.assertEqual(r["status"], "delivered")
        self.assertEqual([p for p in await probs() if p["id"].startswith("autofix:")], [])
        self.s.db.execute("UPDATE ticket_autofix_log SET at = at - 16 * 60")              # 16 minutes later, still pending
        (p,) = [p for p in await probs() if p["id"].startswith("autofix:")]
        self.assertEqual((p["kind"], p["ticket"], p["open"]), ("autofix.unanswered", "A-1",
                                                              {"command": "tickets.open", "args": {"key": "A-1"}}))
        self.assertIn("has not taken", p["title"])
        self.assertTrue(p["dismiss"])
        await self.s.sessions.take("sess-1", "listen")                                    # the session took it: no problem
        self.assertEqual([p for p in await probs() if p["id"].startswith("autofix:")], [])
        # no session; the send failed
        self.assertEqual((await self.call("autofix_event", key="A-2", kind="ci_failed", title="red"))["status"], "no_session")
        orig = self.s.sessions.send

        async def broken(*a, **kw):
            raise OSError("the inbox is gone")
        self.s.sessions.send = broken
        try:
            r = await self.call("autofix_event", key="A-1", kind="review", title="2 comments")
        finally:
            self.s.sessions.send = orig
        self.assertEqual((r["status"], r["error"]), ("failed", "OSError: the inbox is gone"))
        ps = [p for p in await probs() if p["id"].startswith("autofix:")]
        self.assertEqual(sorted(p["kind"] for p in ps), ["autofix.failed", "autofix.no_session"])
        self.assertIn("OSError: the inbox is gone", next(p for p in ps if p["kind"] == "autofix.failed")["detail"])
        # Dismiss: off the light, still in the ticket's log
        await self.s.scheduler.dismiss(ps[0]["id"])
        self.assertEqual(len([p for p in await probs() if p["id"].startswith("autofix:")]), 1)
        self.assertEqual(len((await self.call("ticket", key="A-1"))["autofix_log"]), 2)

    async def test_needs_attention_shows_a_ticket_once(self):
        """Several reasons of one ticket: once in the queue, where its first reason stands; its reasons are the
        window's (each with Seen); the ticket's ⋯ moves and sees all of them."""
        await self.call("queue_add", key="A-1", reason="CI red")
        await self.call("queue_add", key="A-2", reason="review asked")
        await self.call("queue_add", key="A-1", reason="a comment")
        q = (await self.call("board"))["queue"]
        self.assertEqual([(x["ticket_key"], x["count"], x["reasons"]) for x in q],
                         [("A-1", 2, ["CI red", "a comment"]), ("A-2", 1, ["review asked"])])
        self.assertEqual(len((await self.call("ticket", key="A-1"))["queue"]), 2)
        await self.call("queue_move", key="A-1", to="bottom")
        self.assertEqual([x["ticket_key"] for x in (await self.call("board"))["queue"]], ["A-2", "A-1"])
        await self.call("queue_seen", key="A-1")
        self.assertEqual([x["ticket_key"] for x in (await self.call("board"))["queue"]], ["A-2"])

    async def test_reviewers_of_a_ticket(self):
        """Several reviewers: the tracker's (data.reviewers) and its PRs' (data.reviewers, review_states), each once,
        by the person's name."""
        await self.s.store.upsert("tickets", {"key": "A-1", "reviewers": ["ann.j", "zed"]})
        import json
        import time
        self.s.db.execute("INSERT INTO prs (id, repo, number, ticket_key, data, updated_at) VALUES (?,?,?,?,?,?)",
                          ("o/r#5", "o/r", 5, "A-1", json.dumps({"reviewers": ["ann.j"], "review_states": {"ann.j": "approved",
                                                                                                          "me.j": "commented"}}), time.time()))
        t = await self.call("ticket", key="A-1")
        revs = {r["name"]: r for r in t["reviewers"]}
        self.assertEqual(list(revs), ["Ann", "zed", "Me"])
        self.assertEqual(revs["Ann"]["sources"], ["tracker", "o/r#5"])
        self.assertEqual(revs["Ann"]["state"], "approved")
        self.assertTrue(revs["Me"]["me"])

    async def test_a_filter_groups_its_tickets(self):
        """"давай сделаем группировку ... над группой писала название группы": group_by - the list's sections in the
        configuration's order (columns), the ones without a value last; on the board its groups are the lanes."""
        await self.call("config_set", table="columns", rows=[
            {"id": "doing", "title": "Doing", "statuses": ["In Progress"]},
            {"id": "review", "title": "Review", "statuses": ["In Review"]}])
        await self.call("track", key="A-2", source="review", reason="you review it")
        await self.call("filter_save", id="lst", title="Everything", view="list", group_by="status",
                        rules=[{"field": "key", "op": "set"}])
        b = await self.call("board", filter="lst")
        self.assertEqual(b["group_by"], "status")
        self.assertEqual([g["title"] for g in b["groups"]], ["In Progress", "In Review", "Closed"])
        self.assertEqual([[t["key"] for t in g["tickets"]] for g in b["groups"]], [["A-1"], ["A-2"], ["A-3"]])
        self.assertEqual([t["key"] for t in b["list"]], ["A-1", "A-2", "A-3"])          # the list in the groups' order
        await self.call("filter_group", id="lst", group_by="priority")
        b = await self.call("board", filter="lst")
        self.assertEqual([g["title"] for g in b["groups"]], ["High", "No priority"])
        # on the board: the lanes are the groups (not the people)
        await self.call("filter_save", id="brd", title="Board", rules=[{"field": "key", "op": "set"}], group_by="priority")
        b = await self.call("board", filter="brd")
        self.assertEqual([(ln["name"], ln.get("group")) for ln in b["lanes"]], [("High", True), ("No priority", True)])
        await self.call("filter_group", id="brd", group_by=None)
        b = await self.call("board", filter="brd")
        self.assertIsNone(b["groups"])
        self.assertEqual([ln["id"] for ln in b["lanes"]], ["me", "ann"])

    async def test_list_filter_and_candidates(self):
        await self.call("config_set", table="columns", rows=[{"id": "doing", "title": "Doing", "statuses": ["In Progress"]}])
        # a list filter: its tickets in one list, a status no column takes included (A-3 is Closed)
        await self.call("filter_save", id="all_mine", title="All mine", view="list",
                        rules=[{"field": "assignee", "value": "me.j"}])
        b = await self.call("board", filter="all_mine")
        self.assertEqual(b["view"], "list")
        self.assertEqual(b["lanes"], [])
        self.assertEqual(sorted(t["key"] for t in b["list"]), ["A-1", "A-3"])
        self.assertEqual(b["filters"][0]["view"], "list")
        self.assertEqual((await self.call("board"))["view"], "board")

        # candidates: a plugin suggests, the same dedupe updates; buttons run; dismissed / done
        c = await self.s.tools.call("tickets_candidate_add", {
            "title": "Nightly build red 3 times", "body": "## What\n`OrderTest` fails", "source": "ci", "dedupe": "nightly",
            "actions": [{"title": "Ask the agent", "kind": "agent", "text": "Look at {title}"},
                        {"title": "Open", "kind": "url", "target": "https://ci/{data.build}"}],
            "data": {"build": 42}}, None)
        self.assertTrue(c["added"])
        again = await self.call("candidate_add", title="Nightly build red 4 times", dedupe="nightly", source="ci")
        self.assertFalse(again["added"])
        self.assertEqual(again["id"], c["id"])
        b = await self.call("board")
        self.assertEqual([x["title"] for x in b["candidates"]], ["Nightly build red 4 times"])
        await self.call("candidate_add", title="Nightly build red 3 times", body="## What", dedupe="nightly",
                        actions=[{"title": "Ask the agent", "kind": "agent", "text": "Look at {title}"},
                                 {"title": "Open", "kind": "url", "target": "https://ci/{data.build}"}], data={"build": 42})
        full = await self.call("candidate", id=c["id"])
        self.assertEqual(full["actions"][0]["color"], "#8b5cf6")          # to the agent: violet
        self.assertEqual(await self.call("candidate_action", id=c["id"], index=0),
                         {"kind": "agent", "text": "Look at Nightly build red 3 times"})
        self.assertEqual((await self.call("candidate_action", id=c["id"], index=1))["url"], "https://ci/42")
        await self.call("candidate_set", id=c["id"], status="done", ticket_key="B-9")
        b = await self.call("board")
        self.assertEqual(b["candidates"], [])
        self.assertIn("candidate", (await self.call("ticket", key="B-9"))["sources"])
        await self.call("candidate_add", title="x", dedupe="nightly")      # seen again: stays done
        self.assertEqual((await self.call("candidates"))["candidates"], [])

    async def test_attention_follows_the_substatus(self):
        """The state machine: loud sub-status -> queued; seen -> out until it changes or is renewed; quiet -> out."""
        await self.call("config_set", table="substatuses", rows=[
            {"id": "re_review", "title": "Look again"}, {"id": "ci_red", "title": "CI failed"},
            {"id": "waiting", "title": "Waiting for the author", "quiet": 1}])
        queued = lambda: self.call("queue")                                               # noqa: E731
        keys = lambda q: [(x["ticket_key"], x["kind"]) for x in q["queue"]]               # noqa: E731

        await self.call("set_state", key="A-2", substatus="waiting", source="github")    # quiet: not queued
        self.assertEqual(keys(await queued()), [])
        await self.call("set_state", key="A-2", substatus="re_review", note="fixed after review", source="github")
        q = await queued()
        self.assertEqual(keys(q), [("A-2", "substatus")])
        self.assertEqual(q["queue"][0]["substatus_title"], "Look again")

        await self.call("queue_seen", id=q["queue"][0]["id"])                            # seen: out
        self.assertEqual(keys(await queued()), [])
        await self.call("set_state", key="A-2", substatus="re_review", source="github")  # the same again: still seen
        self.assertEqual(keys(await queued()), [])
        await self.call("set_state", key="A-2", substatus="re_review", renew=True, note="pushed again", source="github")
        q = await queued()
        self.assertEqual([(x["ticket_key"], x["reason"]) for x in q["queue"]], [("A-2", "pushed again")])   # renewed: back
        await self.call("set_state", key="A-2", substatus="ci_red", note="build 12 red", source="ci")    # another loud one
        q = await queued()
        self.assertEqual([x["reason"] for x in q["queue"]], ["build 12 red"])             # the same item, new reason
        await self.call("set_state", key="A-2", substatus="waiting", source="github")    # quiet: leaves by itself
        self.assertEqual(keys(await queued()), [])

        # the white list changes: tickets follow it
        await self.call("set_state", key="A-1", substatus="waiting")
        await self.call("config_set", table="substatuses", rows=[{"id": "waiting", "title": "Waiting", "quiet": 0}])
        self.assertEqual(sorted(keys(await queued())), [("A-1", "substatus"), ("A-2", "substatus")])
        await self.call("config_set", table="substatuses", rows=[{"id": "waiting", "quiet": 1}])
        self.assertEqual(keys(await queued()), [])

        # a manual item does not depend on sub-statuses; the log tells the whole story
        await self.call("queue_add", key="A-1", reason="ask Ann")
        self.assertEqual(keys(await queued()), [("A-1", "manual")])
        h = (await self.call("ticket", key="A-2"))["history"]
        self.assertEqual([x["event"] for x in reversed(h)],
                         ["set", "set", "queued", "seen", "renew", "queued", "set", "set", "left", "queued", "left"])

    async def inbox(self, sid):
        return await self.s.db.aquery("SELECT text, meta FROM inbox WHERE session_id = ? ORDER BY id", (sid,))

    async def test_autofix_is_a_subscription_from_a_collector_to_the_session(self):
        """"автофикс должен декларировать подписку для тикета и сессии ... сборщики отправляют события с метаданными и
        промптом ... подписка перенаправляет в агента в нужную сессию": the whole flow, collector -> session."""
        await self.s.register_session("sess-1", name="fix A-1", cwd=str(self.tmp), status="seen")
        await self.s.register_session("sess-2", name="another", cwd=str(self.tmp), status="seen")
        await self.s.store.link_ticket_session("A-1", "sess-1", "name")
        await self.s.store.upsert("prs", {"id": "o/r#5", "repo": "o/r", "number": 5, "ticket_key": "A-1", "branch": "fix-a1"})
        ev = {"key": "A-1", "kind": "conflict", "title": "conflicts with main", "prompt": "Rebase on main and resolve.",
              "meta": {"files": ["src/A.java"], "logs": "C:/ci/123"}, "dedupe": "conflict:main@42"}

        # off: nothing is sent, nothing subscribed
        self.assertEqual((await self.call("autofix_event", **ev))["status"], "off")
        self.assertEqual((await self.call("autofix_subscriptions"))["subscriptions"], [])

        # on: the collectors learn it (an event, the list of subscriptions with the session and the PRs)
        listener = self.s.bus.add_listener(Listener(["tickets.autofix.subscribed", "tickets.autofix.unsubscribed"]))
        await self.call("set_state", key="A-1", autofix=True)
        sub = await asyncio.wait_for(listener.queue.get(), 5)
        self.assertEqual((sub["topic"], sub["data"]), ("tickets.autofix.subscribed", {"key": "A-1", "session": "sess-1"}))
        subs = (await self.call("autofix_subscriptions"))["subscriptions"]
        self.assertEqual([(x["key"], x["session"]["id"], [p["branch"] for p in x["prs"]]) for x in subs], [("A-1", "sess-1", ["fix-a1"])])

        # a collector's event (a bus event, as a plugin sends it): into the session, prompt and details in the text
        await self.s.bus.emit("tickets.autofix.event", ev, source="git-watch")
        for _ in range(50):
            if await self.inbox("sess-1"):
                break
            await asyncio.sleep(0.05)
        (m,) = await self.inbox("sess-1")
        self.assertIn("[nspace auto-fix] A-1 (Mine): conflicts with main - from git-watch", m["text"])
        self.assertIn("Rebase on main and resolve.", m["text"])
        self.assertIn("- logs: C:/ci/123", m["text"])
        self.assertIn('"src/A.java"', m["text"])
        # the same event again (a collector polls): not sent twice
        self.assertEqual((await self.call("autofix_event", **ev))["status"], "duplicate")
        self.assertEqual(len(await self.inbox("sess-1")), 1)

        # the session chosen for the subscription: there, not to the latest linked one
        await self.call("set_state", key="A-1", autofix_session="sess-2")
        r = await self.call("autofix_event", key="A-1", kind="review", title="2 comments", meta={"pr": "o/r#5"})
        self.assertEqual((r["status"], r["session"]), ("delivered", "sess-2"))
        self.assertIn("Auto-fix is on for this ticket", (await self.inbox("sess-2"))[0]["text"])   # the default prompt

        # no session at all: the user's attention queue, not lost
        await self.call("set_state", key="A-2", autofix=True)
        r = await self.call("autofix_event", key="A-2", kind="ci_failed", title="red")
        self.assertEqual(r["status"], "no_session")
        q = (await self.call("queue"))["queue"]
        self.assertIn(("A-2", "auto-fix: red - no agent session to send it to"), [(x["ticket_key"], x["reason"]) for x in q])

        # the ticket's window shows the log; off: the collectors learn it
        t = await self.call("ticket", key="A-1")
        self.assertEqual([(x["kind"], x["status"]) for x in t["autofix_log"]], [("review", "delivered"), ("conflict", "delivered")])
        self.assertEqual(t["autofix_session"], "sess-2")
        while not listener.queue.empty():
            listener.queue.get_nowait()
        await self.call("set_state", key="A-1", autofix=False)
        un = await asyncio.wait_for(listener.queue.get(), 5)
        self.assertEqual(un["topic"], "tickets.autofix.unsubscribed")
        self.s.bus.remove_listener(listener)

    async def test_ticket_window_actions_sessions_and_autofix(self):
        await self.s.register_session("sess-1", name="fix the parser", cwd=str(self.tmp), status="seen")
        await self.s.store.link_ticket_session("A-1", "sess-1", "name")
        await self.s.store.upsert("prs", {"id": "o/r#5", "repo": "o/r", "number": 5, "ticket_key": "A-1", "ci_state": "running",
                                          "url": "https://example.test/pr/5"})
        await self.call("config_set", table="actions", rows=[
            {"id": "ask", "title": "Ask the agent", "kind": "agent", "target": "Look at {key}: {title}"},
            {"id": "pr", "title": "Open", "kind": "url", "target": "https://x.test/{key}", "place": "card",
             "rules": [{"field": "status", "value": "In Progress"}]}])
        t = await self.call("ticket", key="A-1")
        self.assertEqual([x["id"] for x in t["sessions"]], ["sess-1"])
        # "две ссылки: в nspace и в самом Claude Code": with no template, Claude Code's own - a CLI session imported
        self.assertEqual(t["sessions"][0]["url"], "claude://resume?session=sess-1")
        from nspace.plugins.tickets import session_link
        self.assertEqual(session_link("", "sess-1", "local_ab-12", ""), "claude://code/continue?session=local_ab-12")
        self.assertEqual(session_link("x://{id}/{app_id}", "s", "local_a", ""), "x://s/local_a")
        self.assertEqual([p["id"] for p in t["prs"]], ["o/r#5"])
        # the CI on the card (a tag next to the sub-status) and in the window (a row of its own)
        self.assertEqual((t["ci"]["state"], t["ci"]["kind"], t["prs"][0]["ci_kind"]), ("running", "running", "running"))
        await self.s.store.upsert("prs", {"id": "o/r#6", "repo": "o/r", "number": 6, "ticket_key": "A-1", "ci_state": "failure"})
        card = next(c for ln in (await self.call("board"))["lanes"] for c in ln["tickets"] if c["key"] == "A-1")
        self.assertEqual((card["ci"]["state"], card["ci"]["kind"]), ("failure", "failed"))    # the worst of them
        self.assertEqual({p["id"]: p["kind"] for p in card["ci"]["prs"]}, {"o/r#5": "running", "o/r#6": "failed"})
        await self.s.store.upsert("prs", {"id": "o/r#6", "repo": "o/r", "number": 6, "ticket_key": "A-1", "ci_state": None})
        self.assertEqual([(a["id"], a["color"]) for a in t["actions"]], [("ask", "#8b5cf6")])    # agent: violet
        self.assertIn("session", t["sources"])
        r = await self.call("run_action", id="ask", key="A-1")
        self.assertTrue(r["sent"])
        self.assertEqual(r["text"], "Look at A-1: Mine")
        self.assertEqual((await self.call("run_action", id="pr", key="A-1"))["url"], "https://x.test/A-1")

        # auto-fix: a failed CI of the ticket's PR (the built-in collector) wakes the ticket's session
        await self.call("set_state", key="A-1", autofix=True)
        await self.s.store.upsert("prs", {"id": "o/r#5", "repo": "o/r", "number": 5, "ci_state": "failed", "head_sha": "abc"})
        for _ in range(50):
            if len(await self.inbox("sess-1")) > 1:
                break
            await asyncio.sleep(0.05)
        msgs = await self.inbox("sess-1")
        self.assertEqual(len(msgs), 2)                                   # the action "ask" above, then auto-fix
        self.assertIn("[nspace auto-fix] A-1 (Mine): CI failed on o/r#5", msgs[-1]["text"])
        self.assertIn("head_sha: abc", msgs[-1]["text"])

        d = await self.call("describe", key="A-1")
        self.assertTrue(d["requested"])
        await self.s.store.upsert("tickets", {"key": "A-1", "description_md": "# Parser\n\nfix it"})
        self.assertEqual((await self.call("describe", key="A-1"))["markdown"], "# Parser\n\nfix it")


if __name__ == "__main__":
    unittest.main()
