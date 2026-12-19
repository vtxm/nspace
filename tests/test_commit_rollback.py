"""Rollback of the Commit view (window and terminal share it: IdeCore.git_rollback), and the chat of a session
nspace runs showing the user's words, not nspace's message around them."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from nspace.agent.claude import chat_of
from nspace.ide.core import IdeCore


def sh(cwd, *a):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


class RollbackTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="nspace-rb-"))
        r = self.repo = self.tmp / "repo"
        (r / "src").mkdir(parents=True)
        sh(r, "git", "init", "-q", "-b", "main")
        sh(r, "git", "config", "user.email", "t@t")
        sh(r, "git", "config", "user.name", "T")
        sh(r, "git", "config", "core.autocrlf", "false")
        (r / "src/A.txt").write_text("a\n")
        (r / "src/B.txt").write_text("b\n")
        sh(r, "git", "add", ".")
        sh(r, "git", "commit", "-qm", "first")
        self.core = IdeCore(self.tmp / "ide")
        await self.core.open_paths([str(r)])
        self.pid = self.core.project_for(str(r)).id

    async def asyncTearDown(self):
        await self.core.close()
        shutil.rmtree(self.tmp, True)

    async def test_modified_staged_and_new_files(self):
        r = self.repo
        (r / "src/A.txt").write_text("a2\n")
        (r / "src/B.txt").write_text("b2\n")
        sh(r, "git", "add", "src/B.txt")                       # staged: goes back too
        (r / "src/N.txt").write_text("new\n")                  # untracked
        (r / "src/S.txt").write_text("staged new\n")
        sh(r, "git", "add", "src/S.txt")                       # added
        res = await self.core.git_rollback(self.pid, ["src"])
        self.assertEqual((r / "src/A.txt").read_text(), "a\n")
        self.assertEqual((r / "src/B.txt").read_text(), "b\n")
        self.assertEqual(res["unstaged"], ["src/S.txt"])
        self.assertTrue((r / "src/N.txt").exists() and (r / "src/S.txt").exists())   # new files: only out of git
        st = await self.core.git_status(self.pid, max_age=0)
        self.assertEqual(st, {"src/N.txt": "untracked", "src/S.txt": "untracked"})
        res = await self.core.git_rollback(self.pid, ["src/N.txt"], delete_new=True)   # ticked: deleted
        self.assertFalse((r / "src/N.txt").exists())
        self.assertEqual(len(res["deleted"]), 1)


class WorktreeForABranchTest(RollbackTest):
    async def test_a_branch_changes_keep_out_opens_in_a_new_worktree(self):
        r = self.repo
        sh(r, "git", "switch", "-q", "-c", "feature")
        (r / "src/A.txt").write_text("feature\n")
        sh(r, "git", "commit", "-qam", "feature")
        sh(r, "git", "switch", "-q", "main")
        (r / "src/A.txt").write_text("mine, not committed\n")            # in the way of checking out feature here
        res = await self.core.git_checkout(self.pid, "feature")
        self.assertFalse(res["ok"])
        self.assertTrue(res["dirty"])
        w = await self.core.git_worktree_new(self.pid, "feature")
        self.assertTrue(w["ok"], w)
        wt = Path(w["path"])
        self.assertEqual(wt.parent.name, "repo.worktrees")                 # beside the main checkout
        self.assertEqual((wt / "src/A.txt").read_text().replace("\r", ""), "feature\n")
        self.assertEqual((r / "src/A.txt").read_text(), "mine, not committed\n")   # this folder as it was
        b = await self.core.git_branches(self.pid)
        self.assertEqual(Path(next(x for x in b["local"] if x["name"] == "feature")["worktree"]), wt)
        sh(r, "git", "worktree", "remove", "--force", str(wt))


class PromptChatTest(unittest.TestCase):
    def test_a_voice_prompt_shows_only_the_words(self):
        e = {"type": "user", "timestamp": "2026-12-19T10:00:00Z", "message": {"content":
             "[nspace message #5 kind=voice reply_with=speak]\nThe user said: show the lease\nThey look at Foo.java:12. "
             "Answer aloud with the speak tool."}}
        m = chat_of(e)
        self.assertEqual([(x["role"], x["text"], x.get("inbox_id")) for x in m], [("user", "show the lease", 5)])

    def test_a_plain_prompt_stays(self):
        e = {"type": "user", "timestamp": "2026-12-19T10:00:00Z", "message": {"content": "hello"}}
        self.assertEqual(chat_of(e)[0]["text"], "hello")


if __name__ == "__main__":
    unittest.main()
