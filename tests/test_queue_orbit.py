import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"
sys.path.insert(0, str(SCRIPTS))
import agent_cleanup
import queue_orbit as orbit

if sys.platform.startswith("linux"):
    import fcntl


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux handle checks")
class SelectiveOrbit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.base = self.home / ".gitlab/orbit"
        self.root = self.home / "projects"
        self.root.mkdir()
        self.repo = self.root / "gone"
        self.rows = []
        self.cache = self.index("123", self.repo)
        (self.base / "local/manifest.duckdb").touch()
        manifest = patch.object(orbit, "manifest_rows", return_value=self.rows)
        manifest.start()
        self.addCleanup(manifest.stop)
        # Inspect real open files in this fixture's process. Other jobs on a
        # shared runner can have unreadable /proc entries unrelated to the test.
        processes = patch.object(
            orbit,
            "process_directories",
            return_value=[Path("/proc") / str(os.getpid())],
        )
        processes.start()
        self.addCleanup(processes.stop)
        self.args = [
            "queue",
            "orbit",
            "--home",
            str(self.home),
            "--root",
            str(self.root),
            "--json",
        ]

    def index(self, number, repo):
        cache = self.base / "var" / number
        cache.mkdir(parents=True)
        (cache.parent / (number + ".lock")).touch()
        (cache / "graph.python.bin").write_bytes(b"data")
        blocks = cache / "graph.python.blocks"
        blocks.mkdir()
        (blocks / ("a" * 32 + ".bin")).write_bytes(b"block")
        sha = "b" * 40
        db = self.base / "local/revisions" / number / (sha + ".duckdb")
        db.parent.mkdir(parents=True)
        db.touch()
        self.rows.append(
            dict(
                repo_path=str(repo),
                status="indexed",
                commit_sha=sha,
                database_path=str(db),
            )
        )
        return cache

    def scan(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(agent_cleanup.main(self.args + list(args)), 0)
        return json.loads(buf.getvalue())

    def rejected(self, token):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.scan("--apply", token)
        self.assertTrue(self.cache.is_dir())

    def test_worker_recommendation_requires_trusted_retirement(self):
        report = self.scan("--only", "123")
        review = report.get("worker_correlation", {}).get("123", {})
        self.assertEqual(review.get("run_id"), "")
        self.assertIn("missing_trusted_retirement", review["reason_codes"])
        self.assertTrue(report["approval"])
        self.assertTrue(self.cache.is_dir())

    def test_preview_and_apply_only_gone_graph(self):
        live = self.root / "live"
        live.mkdir()
        protected = self.index("456", live)
        unrelated = self.index("789", self.home / "outside")
        result = self.scan()
        self.assertEqual((result["kind"], result["version"]), ("orbit", 1))
        self.assertGreater(result["scanned_at"], 0)
        self.assertEqual([r["id"] for r in result["eligible"]], ["123"])
        self.assertGreater(result["allocated_bytes"], 0)
        self.assertTrue(self.cache.is_dir())
        result = self.scan("--apply", result["approval"])
        self.assertEqual(result["removed"], ["123"])
        self.assertFalse(self.cache.exists())
        for item in (
            protected,
            unrelated,
            self.base / "var/123.lock",
            Path(self.rows[0]["database_path"]),
        ):
            self.assertTrue(item.exists())

    def test_changed_tree_or_checkout_blocks_entire_batch(self):
        second = self.index("456", self.root / "later")
        token = self.scan()["approval"]
        (second / "graph.python.bin").write_bytes(b"edit")
        self.rejected(token)
        token = self.scan()["approval"]
        self.repo.mkdir()
        self.rejected(token)
        self.assertTrue(second.exists())

    def test_protection_and_markers(self):
        self.assertFalse(self.scan("--exclude", "GONE")["eligible"])
        for name in ("refreshing", "refresh-queued", ".keep", ".active", "other"):
            with self.subTest(name=name):
                (self.cache / name).touch()
                self.assertFalse(self.scan()["eligible"])
                (self.cache / name).unlink()

    def test_symlink_and_hard_link(self):
        target = self.cache / "graph.python.bin"
        target.unlink()
        external = self.home / "external"
        external.write_bytes(b"unique")
        target.symlink_to(external)
        self.assertFalse(self.scan()["eligible"])
        target.unlink()
        os.link(external, target)
        self.assertFalse(self.scan()["eligible"])

    def test_live_fd_and_lock(self):
        with (self.cache / "graph.python.bin").open("rb"):
            self.assertFalse(self.scan()["eligible"])
        with (self.base / "var/123.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertFalse(self.scan()["eligible"])

    def test_ambiguous_index_and_failed_row(self):
        self.rows.append(dict(self.rows[0], repo_path=str(self.home / "outside")))
        self.assertFalse(self.scan()["eligible"])
        self.rows[-1] = dict(repo_path=str(self.repo), status="error")
        self.assertFalse(self.scan()["eligible"])

    def test_only_id_and_dangling_repo(self):
        self.index("456", self.root / "other")
        self.assertEqual(
            [r["id"] for r in self.scan("--only", "456")["eligible"]], ["456"]
        )
        self.repo.symlink_to(self.home / "other")
        self.assertFalse(self.scan("--only", "123")["eligible"])

    def test_expired_and_scope_changed_approval(self):
        token = self.scan()["approval"]
        with patch.object(
            orbit.time, "time", return_value=int(token.split(".")[0]) + 901
        ):
            self.rejected(token)
        self.args.extend(["--exclude", "another-project"])
        self.rejected(token)

    def test_parent_alias_cannot_hide_excluded_name_or_change(self):
        real = self.home / "protected"
        self.root.rename(real)
        self.root.symlink_to(real)
        self.assertFalse(self.scan("--exclude", "protected")["eligible"])
        token = self.scan()["approval"]
        self.root.unlink()
        self.root.mkdir()
        self.rejected(token)

    def test_checkout_on_another_mount_and_inaccessible_cache(self):
        with patch.object(
            orbit.os.path, "ismount", side_effect=lambda p: p == self.cache
        ):
            self.assertFalse(self.scan()["eligible"])
        with patch.object(
            orbit, "inventory", side_effect=PermissionError("unreadable")
        ):
            self.assertFalse(self.scan()["eligible"])

    def test_shared_revisions_count_once_and_stay_on_disk(self):
        db = Path(self.rows[0]["database_path"]).with_name("d" * 40 + ".duckdb")
        db.touch()
        self.rows.append(dict(self.rows[0], commit_sha="d" * 40, database_path=str(db)))
        result = self.scan()
        self.assertEqual(len(result["eligible"]), 1)
        self.assertEqual(result["eligible"][0]["revisions"], 2)
        self.scan("--apply", result["approval"])
        self.assertTrue(db.exists())

    def test_late_reader_blocks_removal(self):
        token = self.scan()["approval"]
        with patch.object(orbit, "busy_paths", side_effect=[set(), {"123"}]):
            self.rejected(token)

    def test_same_size_content_change_blocks_apply(self):
        token = self.scan()["approval"]
        target = self.cache / "graph.python.bin"
        before = target.stat()
        target.write_bytes(b"edit")
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.rejected(token)

    def test_malformed_or_foreign_mapping_is_never_actionable(self):
        self.rows[0]["database_path"] = (
            "/other/local/revisions/123/" + "b" * 40 + ".duckdb"
        )
        self.assertFalse(self.scan()["eligible"])
        self.rows[0]["database_path"] = "/other/unknown"
        self.assertIsNone(self.scan()["approval"])

    def test_reader_during_final_inventory_stops_batch(self):
        token = self.scan()["approval"]
        inventory = orbit.inventory
        calls = 0
        with contextlib.ExitStack() as readers:

            def late_reader(cache, owner):
                nonlocal calls
                calls += 1
                if calls == 2:
                    readers.enter_context((cache / "graph.python.bin").open("rb"))
                return inventory(cache, owner)

            with patch.object(orbit, "inventory", late_reader):
                self.rejected(token)

    def test_manifest_change_during_final_inventory_stops_batch(self):
        token = self.scan()["approval"]
        inventory = orbit.inventory
        calls = 0

        def late_update(cache, owner):
            nonlocal calls
            calls += 1
            if calls == 2:
                (self.base / "local/manifest.duckdb").write_bytes(b"new mapping")
            return inventory(cache, owner)

        with patch.object(orbit, "inventory", late_update):
            self.rejected(token)

    def test_preview_releases_each_lock_before_next_graph(self):
        self.index("456", self.root / "second")
        inventory = orbit.inventory

        def probe(cache, owner):
            if cache.name == "456":
                with (self.base / "var/123.lock").open("rb") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return inventory(cache, owner)

        with patch.object(orbit, "inventory", probe):
            self.assertEqual(len(self.scan()["eligible"]), 2)
            (self.cache / ".keep").touch()
            self.assertEqual([r["id"] for r in self.scan()["eligible"]], ["456"])

    def test_exact_expiry_boundary(self):
        token = self.scan()["approval"]
        with patch.object(
            orbit.time, "time", return_value=int(token.split(".")[0]) + 900
        ):
            self.assertEqual(self.scan("--apply", token)["removed"], ["123"])

    def test_transient_process_access_retries_then_detects_reader(self):
        with patch.object(
            orbit, "_scan_busy_paths", side_effect=[PermissionError(), {"123"}]
        ) as scan:
            self.assertFalse(self.scan()["eligible"])
            self.assertEqual(scan.call_count, 2)

    def test_persistent_process_access_failure_aborts_apply(self):
        token = self.scan()["approval"]
        with patch.object(
            orbit, "_scan_busy_paths", side_effect=PermissionError()
        ) as scan:
            self.rejected(token)
            self.assertEqual(scan.call_count, 3)
