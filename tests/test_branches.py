"""The branch switcher's backend: branches with the worktree they are checked out in, checkout, smart checkout."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from nspace.ide.core import IdeCore


def sh(cwd, *a):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


class BranchesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="nspace-br-"))
        r = self.repo = self.tmp / "repo"
        r.mkdir()
        sh(r, "git", "init", "-q", "-b", "main")
        sh(r, "git", "config", "user.email", "t@t")
        sh(r, "git", "config", "user.name", "T")
        (r / "a.txt").write_text("one\n")
        sh(r, "git", "add", ".")
        sh(r, "git", "commit", "-qm", "first")
        sh(r, "git", "branch", "feature")
        sh(r, "git", "branch", "other")
        (r / "a.txt").write_text("two\n")
        sh(r, "git", "commit", "-qam", "second on main")
        self.wt = self.tmp / "wt"
        sh(r, "git", "worktree", "add", "-q", str(self.wt), "other")
        os.environ["NSPACE_HOME"] = str(self.tmp / "home")
        self.core = IdeCore(self.tmp / "ide")
        await self.core.open_paths([str(r)])
        self.pid = self.core.active_project

    async def asyncTearDown(self):
        await self.core.close()
        shutil.rmtree(self.tmp, True)

    async def test_branches_know_their_worktrees(self):
        b = await self.core.git_branches(self.pid)
        self.assertEqual(b["current"], "main")
        names = {x["name"]: x for x in b["local"]}
        self.assertEqual(set(names), {"main", "feature", "other"})
        self.assertEqual(os.path.normcase(names["other"]["worktree"]), os.path.normcase(os.path.normpath(str(self.wt))))
        self.assertIsNone(names["feature"]["worktree"])
        self.assertIsNone(names["main"]["worktree"])                      # checked out here, not elsewhere
        self.assertEqual(len(b["worktrees"]), 2)

    async def test_checkout_new_branch_and_a_branch_of_another_worktree(self):
        r = await self.core.git_checkout(self.pid, "feature")
        self.assertTrue(r["ok"], r)
        self.assertEqual((self.repo / "a.txt").read_text(), "one\n")
        r = await self.core.git_checkout(self.pid, "other")                # git refuses: it is the other worktree's
        self.assertFalse(r["ok"])
        self.assertTrue(r.get("worktree"), r)
        r = await self.core.git_checkout(self.pid, "topic", create=True)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["branch"], "topic")

    async def test_smart_checkout_keeps_local_changes(self):
        (self.repo / "a.txt").write_text("mine\n")                       # conflicts with feature's a.txt
        r = await self.core.git_checkout(self.pid, "feature")
        self.assertFalse(r["ok"])
        self.assertTrue(r["dirty"], r)
        r = await self.core.git_checkout(self.pid, "feature", stash=True)
        self.assertTrue(r["ok"], r)
        self.assertEqual(await self.core.git_branch(self.pid), "feature")
        self.assertIn("stash_conflict", r)                                 # "mine" vs feature's "one": left in the stash
        (self.repo / "b.txt").write_text("new\n")                          # no conflict: carried over
        sh(self.repo, "git", "reset", "-q", "--hard")                     # the conflict resolved: as it was
        r = await self.core.git_checkout(self.pid, "main", stash=True)
        self.assertTrue(r["ok"], r)
        self.assertNotIn("stash_conflict", r)
        self.assertEqual((self.repo / "b.txt").read_text(), "new\n")


class WorktreeInProjectTest(unittest.IsolatedAsyncioTestCase):
    """A worktree is a working tree of its project, not a project of its own."""
    async def test_worktree_is_inside_the_project(self):
        import tempfile
        import subprocess
        from nspace.ide.core import IdeCore, main_worktree, same
        tmp = Path(tempfile.mkdtemp())
        repo = tmp / "repo"
        repo.mkdir()
        g = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)  # noqa: E731
        g("init", "-q", "-b", "main"); g("config", "user.email", "t@t"); g("config", "user.name", "T")
        (repo / "a.txt").write_text("one\n"); (repo / "only-main.txt").write_text("x\n")
        g("add", "."); g("commit", "-qm", "first"); g("branch", "other")
        g("worktree", "add", "-q", str(tmp / "wt"), "other")
        (tmp / "wt" / "only-main.txt").unlink()
        self.assertTrue(same(main_worktree(str(tmp / "wt")), str(repo)))
        core = IdeCore(tmp / "data")
        await core.open_paths([str(repo)])
        pid = core.active_project
        await core.open_tab(str(repo / "a.txt")); await core.open_tab(str(repo / "only-main.txt"))
        r = core.switch_worktree(pid, str(tmp / "wt"))
        p = core.projects[pid]
        self.assertTrue(same(p.root, str(tmp / "wt")))
        self.assertEqual(p.name, "repo")                                   # still the project
        self.assertTrue(same(r["moved"][str(repo / "a.txt")], str(tmp / "wt" / "a.txt")))
        self.assertIsNone(r["moved"][str(repo / "only-main.txt")])           # not in the other tree: closed
        self.assertTrue(same(p.info()["worktree"], str(tmp / "wt")))
        # opening the worktree folder does not make a second project
        await core.open_paths([str(repo)])
        await core.open_paths([str(tmp / "wt")])
        self.assertEqual(len(core.projects), 1)
        self.assertTrue(same(core.projects[pid].root, str(tmp / "wt")))
