"""Read-only CLI checks against real Git and SQLite fixtures."""
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from test_agent_cleanup import OLD, Fixture


class DiagnosticTests(Fixture):
    def test_hardlink_owner_before_filter(self):
        import diagnostics

        root = self.dev / "sample"
        first, second = root / "dist", root / "node_modules"
        first.mkdir(parents=True)
        second.mkdir()
        (first / "shared").write_bytes(b"123456")
        os.link(first / "shared", second / "alias")
        (first / "extra").write_bytes(b"12345")
        scan = os.scandir

        @contextmanager
        def ordered(path):
            with scan(path) as entries:
                yield iter(sorted(entries, key=lambda e: e.name, reverse=reverse))

        opts = SimpleNamespace(root=[str(root)], agent=None, depth=3, recent_hours=0, stale_days=30)
        for reverse in (False, True):
            for minimum, expected in ((0, {str(first): 11, str(second): 0}), (10, {str(first): 11}), (12, {})):
                opts.min_size = minimum
                with self.subTest(reverse=reverse, minimum=minimum), patch("os.scandir", ordered):
                    rows = diagnostics.diagnose(opts)
                    self.assertEqual({row["path"]: row["size"] for row in rows}, expected)

    def test_generated_run_is_distinct_from_its_project(self):
        run = self.repo / "outputs/agent-runs/check/old"
        run.mkdir(parents=True)
        (run / "trace.bin").write_bytes(b"trace")
        (run / ".archive-ready").touch()
        report = self.diagnose("--root", str(self.repo))
        row = self.find(report["items"], "generated-run", str(run))
        self.assertEqual((row["size"], row["status"], row["action"]), (5, "protected", "report-only"))
        self.assertNotIn("id", row)

    def test_locked_checkout_and_cursor_storage(self):
        wt = self.worktree("locked", "topic")
        self.git("worktree", "lock", str(wt))
        report = self.diagnose("--root", str(wt), "--recent-hours", "0")
        self.assertEqual(self.find(report["items"], "worktree", str(wt))["status"], "protected")
        storage = self.home / ".cursor/projects"
        storage.mkdir(parents=True)
        (storage / "data").write_bytes(b"123")
        scoped = self.diagnose("--root", str(self.home), "--agent", "cursor")
        self.assertEqual(scoped["logical_bytes"], 3)

    def diagnose(self, *args):
        result = self.cli("diagnose", "--json", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_shared_checkpoints_are_report_only(self):
        prefix = "refs/codex/turn-diffs/checkpoints/"
        for name in ("first", "second"):
            self.git("update-ref", prefix + name, "HEAD")
        self.git("update-ref", "refs/codex/turn-diffs/unrelated", "HEAD")
        refs_before = self.git("show-ref")
        store = self.home / ".codex"
        (store / "sessions").mkdir(parents=True)
        (store / "sessions/message.jsonl").write_bytes(b"private conversation")
        db = store / "state_5.sqlite"

        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in self.tmp.rglob("*") if p.is_file()}

        with closing(sqlite3.connect(db)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE t (message TEXT)")
            conn.execute("INSERT INTO t VALUES ('private conversation')")
            before = snapshot()
            report = self.diagnose("--root", str(self.repo), "--root", str(store), "--root", str(self.home))
            self.assertEqual(before, snapshot())
        refs_after = self.git("show-ref")
        rows = report["items"]
        row = self.find(rows, "codex-checkpoints", str(self.repo))
        self.assertEqual((row["action"], row["reclaimable_bytes"], refs_after), ("report-only", None, refs_before))
        self.assertEqual(row["count"], 2)
        self.assertEqual({t["oid"] for t in row["targets"]}, {self.git("rev-parse", "HEAD").strip()})
        self.assertTrue(all(t["commit_date"] for t in row["targets"]))
        self.assertIsNone(row["size"])
        self.assertNotIn("private conversation", json.dumps(report))
        self.assertTrue(all("id" not in r and r["action"] == "report-only" for r in rows))
        for kind, suffix in (("database", ""), ("wal", "-wal"), ("sidecar", "-shm")):
            found = self.find(rows, kind, str(db) + suffix)
            self.assertEqual(found["status"], "protected")
        total = sum(size for p, (_, size) in before.items() if store in p.parents or p == self.repo / "README.md")
        self.assertEqual(report["logical_bytes"], total)
        self.git("config", "remote.origin.promisor", "true")
        partial = self.diagnose("--root", str(self.repo), "--agent", "codex")
        self.assertEqual([r["kind"] for r in partial["items"]], ["codex-checkpoints"])
        self.assertEqual([t["commit_date"] for t in partial["items"][0]["targets"]], [None, None])

    def test_exclusive_sizes_scope_and_protection(self):
        wt = self.worktree("linked", "topic")
        codex = self.home / ".codex"
        self.env["CODEX_HOME"] = str(codex)
        for folder in (wt / "dist", wt / "node_modules", codex / "log", self.home / ".claude/debug",
                       self.tmp / "state/agent-cleanup/recovery", self.dev / "agent-runs/run"):
            folder.mkdir(parents=True)
            (folder / "test").write_bytes(b"data")
        os.link(wt / "dist/test", wt / "dist/hardlink")
        os.utime(wt / "node_modules/test", (OLD, OLD))
        os.utime(wt / "node_modules", (OLD, OLD))
        (wt / "dist/.keep").touch()
        report = self.diagnose("--root", str(self.dev), "--root", str(wt), "--root", str(self.home),
                               "--root", str(self.tmp / "state"))
        rows = report["items"]
        self.assertEqual(self.find(rows, "worktree", str(wt))["status"], "protected")
        self.assertTrue(self.find(rows, "dependencies", str(wt / "node_modules"))["stale"])
        output = self.find(rows, "build-output", str(wt / "dist"))
        self.assertEqual((output["size"], output["status"]), (4, "protected"))
        self.assertNotIn("recovery", json.dumps(report))
        self.assertEqual(report["logical_bytes"], 2 * (wt / "README.md").stat().st_size + 5 * 4)
        filtered = self.diagnose("--root", str(self.home), "--agent", "codex")
        self.assertEqual(filtered["logical_bytes"], 4)
        self.assertNotIn(".claude", json.dumps(filtered))
        self.assertEqual(self.diagnose("--root", str(self.home), "--min-size", "1M")["items"], [])

    def test_busy_copilot_metadata_protects_scoped_worktrees(self):
        self.env["AGENT_CLEANUP_VSCODE_USER"] = str(self.home / "Code/User")
        db = self.home / "Code/agentSessionData/task/session.db"
        db.parent.mkdir(parents=True)
        wt = self.home / ".codex/worktrees/task/app"
        self.git("worktree", "add", "-q", "-b", "topic", str(wt))
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE session_metadata(key, value)")
            conn.execute("INSERT INTO session_metadata VALUES ('isArchived', 'true')")
            report = self.diagnose("--root", str(self.home), "--agent", "codex", "--recent-hours", "0")
            rows = report["items"]
            self.assertEqual(self.find(rows, "session-protection", "")["status"], "incomplete")
            self.assertEqual(self.find(rows, "worktree", str(wt))["status"], "protected")
            self.assertNotIn("session.db", json.dumps(report))

    def test_unclassified_missing_limit_and_control_characters(self):
        root = self.dev / "odd\u202eproject"
        root.mkdir()
        (root / "unknown").write_bytes(b"payload")
        report = self.diagnose("--root", str(root), "--root", str(self.tmp / "missing"))
        self.assertEqual({r["status"] for r in report["items"]}, {"unclassified", "incomplete"})
        text = self.cli("diagnose", "--root", str(root)).stdout
        self.assertNotIn("\u202e", text)
        self.assertIn("project", text)
        self.env["AGENT_CLEANUP_TREE_LIMIT"] = "1"
        (root / "extra").touch()
        limited = self.diagnose("--root", str(root))
        self.assertIn("incomplete", [r["status"] for r in limited["items"]])
