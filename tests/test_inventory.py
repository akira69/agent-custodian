import json
import time
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_run_archive import ArchiveFixture, archive, cleanup, recovery


class InventoryTest(ArchiveFixture):
    def setUp(self):
        super().setUp()
        import inventory
        self.third_run()
        (self.old / ".shared").touch()
        self.age()
        self.host = recovery.host_id(self.state, create=True)
        self.peer = "b" * 32
        self.policy = {"runs": {"batch": str(self.old)}, "participants": [self.host, self.peer],
                       "owner": self.host, "directory": str(self.dest), "volume": [-1, 12],
                       "exclusive": True}
        self.config = self.state / "inventory.json"
        self.config.write_text(json.dumps({"studio": self.policy}))
        self.remote = self.dest / f"studio-{self.peer}.json"
        self.local = self.dest / f"studio-{self.host}.json"
        self.now = int(time.time())
        row = {"alias": "batch", "count": 3, "bytes": 5, "hold": False,
               "command": "never", "path": str(self.old)}
        snapshot = inventory.snapshot([row], self.peer, "studio", self.now)
        self.report = {key: value for key, value in snapshot.items() if key not in inventory.NOTICE}

    def cli(self, *args):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors), patch.object(archive, "idle", return_value=True):
            status = cleanup.main(["inventory", *args])
        if not status:
            self.assertIn("stale or incomplete", errors.getvalue())
        return status, output.getvalue()

    def exported(self):
        status, output = self.cli("export", "--project", "studio")
        self.assertEqual(status, 0)
        for private in (str(self.old), str(self.dest), "log.txt", "command", self.peer):
            self.assertNotIn(private, output)
        data = json.loads(output)
        self.assertIs(data["advisory"], True)
        self.assertIs(data["authorizes_changes"], False)
        self.assertIn("absence or ownership", data["warning"])
        return data

    def test_stdout_and_read_only_comparison(self):
        data = self.exported()
        self.assertEqual(data["runs"], self.report["runs"])
        self.assertEqual(list(self.dest.iterdir()), [])
        self.local.write_text(json.dumps(data))
        self.remote.write_text(json.dumps(self.report))
        before = {p: p.read_bytes() for p in self.dest.iterdir()}
        status, output = self.cli("list", "--from", str(self.dest))
        self.assertEqual(status, 0)
        result = json.loads(output)
        self.assertIs(result["authorizes_changes"], False)
        self.assertEqual({r["host"] for r in result["reports"]}, {self.host, self.peer})
        self.assertEqual(before, {p: p.read_bytes() for p in self.dest.iterdir()})
        (self.old / ".keep").touch()
        self.assertEqual(self.exported()["runs"], [dict(data["runs"][0], count=0, bytes=0, hold=True)])
        with patch.object(archive, "inspect_runs", side_effect=PermissionError):
            self.assertEqual(self.cli("export", "--project", "studio"), (1, ""))
        self.assertEqual(before, {p: p.read_bytes() for p in self.dest.iterdir()})

    def test_removed_destination_rejected_before_access(self):
        from argparse import Namespace

        import inventory

        with patch.object(Path, "lstat", side_effect=AssertionError), patch.object(inventory, "policies") as policy:
            private = str(self.dest / "private-canary")
            for option in (["--to", private], ["--to=" + private]):
                with self.subTest(option=option):
                    out, err = StringIO(), StringIO()
                    with redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as error:
                        cleanup.main(["inventory", "export", "--project", "studio", *option])
                    self.assertEqual(error.exception.code, 2)
                    self.assertEqual(out.getvalue(), "")
                    self.assertNotIn("private-canary", err.getvalue())
                    self.assertIn("--to", err.getvalue())
            with self.assertRaises(ValueError):
                inventory.export(Namespace(directory=self.dest, project="studio"), self.state, lambda _: set())
            policy.assert_not_called()
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_untrusted_display(self):
        for raw in ('{"at":0,"at":1}', json.dumps(dict(self.report, command="secret")),
                    json.dumps(dict(self.report, at=self.now - 9000)), "[]" * 100000,
                    json.dumps(dict(self.report, at=self.now + 3600)), json.dumps(dict(self.report, host=self.host)),
                    json.dumps(dict(self.report, runs=[])), json.dumps(dict(self.report, advisory=True)),
                    json.dumps(dict(self.exported(), host=self.peer, authorizes_changes=True))):
            self.remote.write_text(raw)
            self.assertEqual(self.cli("list", "--from", str(self.dest)), (1, ""))

    def test_no_report_can_authorize_a_move(self):
        self.local.write_text(json.dumps(dict(self.report, host=self.host)))
        lock = self.dest / ".studio.claim"
        args = ["archive", "--runs", str(self.root), "--destination", str(self.dest), "--move", "--days", "7"]
        with patch.object(archive, "volume", side_effect=AssertionError), patch.object(recovery, "archive_run") as move:
            for changes in ({}, {"at": self.now - 9000}, {"runs": []}, {"host": self.host},
                            {"runs": [dict(self.report["runs"][0], hold=True)]}):
                self.remote.write_text(json.dumps(dict(self.report, **changes)))
                self.assertEqual(cleanup.main(args), 1)
            lock.mkdir()
            self.remote.unlink()
            self.config.unlink()
            self.assertEqual(cleanup.main(args), 1)
            move.assert_not_called()
        self.assertTrue(lock.is_dir())
        self.assertEqual((self.old / "log.txt").read_text(), "hello")

    def test_direct_shared_and_missing_marker_refused(self):
        marker = self.old / ".shared"
        for content in (b"", None, b"invalid"):
            if content is None:
                marker.unlink()
            else:
                marker.write_bytes(content)
            self.age()
            entries = archive.inspect_runs(self.root)[self.old]
            if content != b"":
                self.assertTrue(self.exported()["runs"][0]["hold"])
            self.assertEqual(self.move(), 1)
            with self.assertRaises(ValueError):
                recovery.archive_run(self.state, self.old, entries, self.dest, "test", lambda: True)
            with self.assertRaises(ValueError):
                archive.store(self.old, entries, self.dest, "test")
            with self.assertRaises(ValueError):
                archive.remove_verified(entries)
            self.assertTrue(self.old.exists())
            self.assertEqual(list(self.dest.iterdir()), [])

    def assert_alias_refused(self, alias):
        self.policy["runs"]["batch"] = str(alias)
        self.config.write_text(json.dumps({"studio": self.policy}))
        entries = archive.inspect_runs(self.root)[self.old]
        args = ["archive", "--runs", str(self.root), "--destination", str(self.dest), "--move"]
        with patch.object(archive, "volume", side_effect=AssertionError("destination accessed")), \
                patch.object(archive, "idle", return_value=True):
            self.assertEqual(cleanup.main(args), 1)
            with self.assertRaises(ValueError):
                recovery.archive_run(self.state, self.old, entries, self.dest, "test", lambda: True)
            with self.assertRaises(ValueError):
                archive.store(self.old, entries, self.dest, "test")
            with self.assertRaises(ValueError):
                archive.remove_verified(entries)
        self.assertEqual((self.old / "log.txt").read_bytes(), b"hello")
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_ambiguous_policy_components(self):
        (self.old / ".shared").unlink()
        self.old = self.old.rename(self.root / "café")
        self.age()
        for alias in (self.root / "cafe\u0301", self.old.with_name("CAFÉ"),
                      self.old.with_name("café."), self.old.with_name("café "),
                      self.root.with_name("runs.") / "different", self.root.with_name("runs ") / "different"):
            with self.subTest(alias=alias):
                self.assert_alias_refused(alias)

    def test_policy_parent_alias_is_never_probed(self):
        (self.old / ".shared").unlink()
        self.age()
        link = self.root.parent / "alias"
        self.directory_alias(link, self.root)
        original = Path.stat

        def guarded(path, *args, **kwargs):
            if link == path or link in path.parents:
                self.fail("policy path probed")
            return original(path, *args, **kwargs)

        with patch.object(Path, "stat", guarded), patch.object(Path, "samefile", side_effect=AssertionError):
            self.assert_alias_refused(link / self.old.name)

    def test_different_leaf_alias_and_ancestor_alias(self):
        (self.old / ".shared").unlink()
        self.age()
        for name, target in (("different", self.old), ("ancestor", self.root)):
            link = self.root.parent / name
            self.directory_alias(link, target)
            self.assertTrue(link.samefile(target))
            with self.subTest(name=name):
                self.assert_alias_refused(link)

    def test_untrusted_policy_parent_is_not_inspected(self):
        (self.old / ".shared").unlink()
        self.age()
        parent = self.root.parent / "outside"
        original = Path.stat

        def guarded(path, *args, **kwargs):
            if parent == path or parent in path.parents:
                self.fail("untrusted parent probed")
            return original(path, *args, **kwargs)

        with patch.object(Path, "stat", guarded):
            self.assert_alias_refused(parent / "different")

    def test_policy_leaf_replaced_during_final_check(self):
        (self.old / ".shared").unlink()
        self.age()
        entries = archive.inspect_runs(self.root)[self.old]
        link = self.root.parent / "different"
        self.policy["runs"]["batch"] = str(link)
        self.config.write_text(json.dumps({"studio": self.policy}))

        def redirect():
            self.directory_alias(link, self.old)
            return True

        identity = ("mount", -1, 12)
        with patch.object(archive, "volume", return_value=identity), self.assertRaises(ValueError):
            recovery.archive_run(self.state, self.old, entries, self.dest, identity, redirect)
        self.assertTrue(link.samefile(self.old))
        self.assertEqual((self.old / "log.txt").read_bytes(), b"hello")

    def test_missing_posix_open_flags_fail_closed(self):
        import inventory

        parents = {str(self.root): (self.root, self.root.lstat())}
        for missing in ("O_DIRECTORY", "O_NOFOLLOW"):
            platform = SimpleNamespace(name="posix", O_DIRECTORY=1, O_NOFOLLOW=2)
            delattr(platform, missing)
            with self.subTest(missing=missing), patch.object(inventory, "os", platform), self.assertRaises(ValueError):
                inventory._check_policy_leaf(self.root / "different", parents, set())

    def test_unrelated_shared_policy_keeps_local_run_eligible(self):
        (self.old / ".shared").unlink()
        self.age()
        self.policy["runs"]["batch"] = str(self.root / "other")
        self.config.write_text(json.dumps({"studio": self.policy}))
        self.assertEqual(self.move(), 0)
        self.assertFalse(self.old.exists())

    def test_late_shared_ancestor_stops_removal(self):
        (self.old / ".shared").unlink()
        self.config.unlink()
        self.age()
        entries = archive.inspect_runs(self.root)[self.old]

        def mark_parent():
            (self.root / ".shared").touch()
            return True

        identity = ("mount", -1, 12)
        with patch.object(archive, "volume", return_value=identity), self.assertRaises(ValueError):
            recovery.archive_run(self.state, self.old, entries, self.dest, identity, mark_parent)
        self.assertTrue((self.root / ".shared").exists())
        self.assertTrue((self.old / "log.txt").exists())

    def test_runs_only_local_policy_remains_eligible(self):
        (self.old / ".shared").unlink()
        self.config.write_text(json.dumps({"studio": {"runs": self.policy["runs"]}}))
        self.age()
        self.assertEqual(self.move(), 0)
        self.assertFalse(self.old.exists())

    def test_final_policy_change_preserves_source(self):
        (self.old / ".shared").unlink()
        self.config.unlink()
        self.age()
        entries = archive.inspect_runs(self.root)[self.old]

        def change_policy():
            self.config.write_text(json.dumps({"studio": self.policy}))
            return True

        with patch.object(archive, "volume", return_value=("mount", -1, 12)), self.assertRaises(ValueError):
            recovery.archive_run(self.state, self.old, entries, self.dest, ("mount", -1, 12), change_policy)
        self.assertTrue(self.config.exists())
        self.assertEqual((self.old / "log.txt").read_text(), "hello")

    def test_coordinate_requires_complete_matching_peers_and_fresh_local_review(self):
        args = ("coordinate", "--project", "studio", "--from", str(self.dest))
        status, output = self.cli(*args)
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output)["missing"], [self.peer])
        snapshot = self.exported()
        snapshot["host"] = self.peer
        self.remote.write_text(json.dumps(snapshot))
        status, output = self.cli(*args)
        self.assertEqual(status, 0)
        data = json.loads(output)
        self.assertFalse(data["authorizes_changes"])
        self.assertEqual(data["runs"][0]["next"], "review_locally")
        (self.old / ".active").touch()
        self.assertEqual(self.cli(*args)[0], 2)
        snapshot["at"] -= 3600
        self.remote.write_text(json.dumps(snapshot))
        self.assertEqual(self.cli(*args)[0], 1)
