"""Exercise the line picker and both confirmation paths in disposable profiles."""
import json
import os
import subprocess
import sys
from unittest.mock import patch

from test_agent_cleanup import OLD, SCRIPT, Fixture, cleanup


class ReviewTests(Fixture):
    def setUp(self):
        super().setUp()
        self.file = self.dev / "one.zip"
        self.file.write_bytes(b"original")
        os.utime(self.file, (OLD, OLD))
        self.state = self.tmp / "state/agent-cleanup"

    def terminal(self, answers):
        # Simulate only the terminal check. Keep real input, plan loading and execution.
        code = ("import sys; sys.path.insert(0, sys.argv.pop(1)); import agent_cleanup as a; "
                "sys.stdin.isatty = sys.stdout.isatty = lambda: True; sys.exit(a.main())")
        return subprocess.run([sys.executable, "-c", code, str(SCRIPT.parent), "review", "--plan", self.plan_id],
                              cwd=self.tmp, env=self.env, text=True, input=answers, capture_output=True, check=False)

    def test_filter_preserves_ids_and_cancel_is_inert(self):
        self.scan("--only", "archives")
        before = {p: p.read_bytes() for p in self.state.iterdir() if p.is_file()}
        for answers in ("", "\n", "cancel\n", "1\n", "1\ncancel\n", "1\nQUARANTINE\n"):
            result = self.terminal(answers)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.file.read_bytes(), b"original")
        cancel_writes = sum(before.get(p) != p.read_bytes() for p in self.state.iterdir() if p.is_file())

        from review import pick

        items = [dict(cleanup.item("archive", "REMOVE", f"雪/{n}.zip", "test", size=n), id=n)
                 for n in range(1, 13)]
        items[0].update(path="hidden", note="\x1b[2J\r\n#2\u202e")
        lines = []
        answers = iter(["sort size", "filter 雪", "1", "12 3 12"])
        with patch.dict(os.environ, COLUMNS="12"):
            selected_ids = pick({"items": items, "options": {}}, lambda _: next(answers), lines.append)
        self.assertEqual((selected_ids, cancel_writes), ([12, 3], 0))
        rendered = "".join(lines)
        self.assertIn("雪/12.zip", rendered)
        self.assertNotRegex(rendered, r"[\x1b\r\u202e]")

    def test_redirected_input_and_wrong_confirmation_are_inert(self):
        self.scan("--only", "archives", "--quarantine")
        redirected = self.cli("review", "--plan", self.plan_id, check=False)
        self.assertEqual(redirected.returncode, 2)
        self.assertIn("terminal", redirected.stderr)
        result = self.terminal("1\nDELETE\n")
        self.assertIn("would quarantine", result.stdout)
        self.assertFalse((self.state / "recovery").exists())
        self.assertTrue(self.file.exists())

    def test_confirmation_distinguishes_similar_targets(self):
        from review import detail

        branch = cleanup.item("branch", "REMOVE", "", "merged", branch="topic", repo="first")
        self.assertNotEqual(detail(branch), detail({**branch, "repo": "second"}))
        row = cleanup.item("archive", "REMOVE", "output\nfile.zip", "old")
        self.assertNotEqual(detail(row), detail({**row, "path": r"output\nfile.zip"}))

    def test_agent_group_uses_configured_checkout_location(self):
        from review import group

        for client, root in (("claude", self.repo / ".claude/worktrees"), ("codex", self.tmp / "worktrees")):
            row = cleanup.item("worktree", "REMOVE", root / "task", "merged", repo=str(self.repo))
            with patch.object(cleanup, "AGENT_WORKTREE_ROOTS", {"codex": str(self.tmp / "worktrees")}):
                cleanup.label_sessions([row], {})
            self.assertEqual(group(row)[1], client)

    def test_confirmed_quarantine_only_moves_the_chosen_file(self):
        other = self.dev / "two.zip"
        other.write_bytes(b"untouched")
        os.utime(other, (OLD, OLD))
        self.git("update-ref", "refs/codex/turn-diffs/checkpoints/one", "HEAD")
        row = self.find(self.scan("--only", "archives", "--quarantine"), "archive", self.file.name)
        result = self.terminal(f"diagnose\n{row['id']}\nQUARANTINE\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("codex-checkpoints", result.stdout)
        self.assertIn("would quarantine", result.stdout)
        self.assertIn("Net free-space", result.stdout)
        self.assertEqual(other.read_bytes(), b"untouched")
        self.assertFalse(self.file.exists())
        record, = json.loads(self.cli("history", "--json").stdout)["items"]
        self.assertEqual((record["state"], record["path"]), ("quarantined", str(self.file)))

    def test_permanent_preview_escapes_controls_and_blocks_changed_files(self):
        if os.name != "nt":
            self.file = self.file.rename(self.dev / "two\x1b[2J\r.zip")
        self.scan("--only", "archives")
        preview = self.terminal("1\nno\n")
        self.assertIn("PERMANENT", preview.stdout)
        self.assertIn("would delete", preview.stdout)
        self.assertNotIn("\x1b", preview.stdout)
        self.file.write_bytes(b"replaced")
        result = self.terminal("1\nDELETE\n")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse((self.state / "history.jsonl").exists())
        self.assertTrue(self.file.exists())
        os.utime(self.file, (OLD, OLD))
        self.scan("--only", "archives")
        result = self.terminal("1\nDELETE\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.file.exists())

    def test_protected_or_unsupported_ids_block_the_whole_selection(self):
        from review import pick

        row = dict(cleanup.item("archive", "NEEDS-DECISION", "one.zip", "unique"), id=1)
        for cls, kind, quarantine in (("KEEP-ACTIVE", "worktree", False), ("SKIP", "archive", False),
                                      ("REMOVE", "remote-branch", False), ("REMOVE", "branch", True)):
            other = {**row, "class": cls, "kind": kind, "id": 2, "note": "pinned"}
            plan = {"items": [row, other], "options": {"quarantine": quarantine}}
            answers = iter(["1 2", "cancel"])
            lines = []
            self.assertEqual(pick(plan, lambda _, answers=answers: next(answers), lines.append), [])
            self.assertIn("pinned", "".join(lines))

    def test_worktree_preview_preserves_branch_and_checkout(self):
        wt = self.worktree("topic", "feature")
        self.commit(wt, "new", "unmerged\n", old=True)
        self.age(wt)
        rows = self.scan("--only", "git", "--quarantine")
        row = self.find(rows, "worktree", str(wt))
        result = self.terminal(f"{row['id']}\ncancel\n")
        self.assertIn("would quarantine", result.stdout)
        self.assertIn(self.git("rev-parse", "feature").strip(), result.stdout)
        self.assertTrue(wt.exists())
        self.assertFalse((self.state / "recovery").exists())
