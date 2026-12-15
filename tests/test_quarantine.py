"""Recovery drills run only in disposable state and project directories."""
import errno
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

from test_agent_cleanup import OLD, SCRIPT, Fixture

sys.path.insert(0, str(SCRIPT.parent))
import recovery
import run_archive


class QuarantineTests(Fixture):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "state/agent-cleanup/recovery"
        self.source = self.dev / "report.zip"
        self.source.write_bytes(b"original")
        os.utime(self.source, (OLD, OLD))

    def records(self):
        return json.loads(self.cli("history", "--json").stdout)["items"]

    def take(self):
        self.scan("--only", "archives")
        result = self.cli("apply", "--quarantine", "1")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("retained", result.stdout)
        return self.records()[0]["id"]

    def test_copy_failure_and_verified_restore(self):
        entry = self.scan("--only", "archives")[0]
        original_digest = run_archive.digest(self.source)
        for failure in (OSError("short copy"), OSError(errno.ENOSPC, "full")):
            with patch("shutil.copyfileobj", side_effect=failure), self.assertRaises(OSError):
                recovery.quarantine(entry, self.root, self.plan_id)
            self.assertEqual(self.records()[0]["state"], "needs-review")
        source_survived_failure = self.source.is_file()
        key = self.take()
        self.assertFalse(self.source.exists())
        self.assertIn("preview", self.cli("restore", key).stdout.lower())
        self.assertFalse(self.source.exists())
        for target in (self.tmp / "auth.json", self.repo / ".git/hooks/new", self.root / "new"):
            self.assertEqual(self.cli("restore", key, "--to", str(target), "--apply", check=False).returncode, 2)
            self.assertFalse(target.exists())
        self.source.write_bytes(b"new")
        self.assertEqual(self.cli("restore", key, "--apply", check=False).returncode, 2)
        overwrites = int(self.source.read_bytes() != b"new")
        destination = self.tmp / "unused"
        self.cli("restore", key, "--to", str(destination), "--apply")
        self.assertEqual((source_survived_failure, run_archive.digest(destination), overwrites),
                         (True, original_digest, 0))
        self.assertTrue((self.root / key / "payload").is_file())
        self.assertEqual(self.records()[0]["state"], "restored")

    def test_tree_round_trip_and_no_merge(self):
        tree = self.dev / "project-backup"
        folder = tree / "nested"
        folder.mkdir(parents=True)
        data = tree / "data"
        data.write_bytes(b"test")
        for p in (data, folder, tree):
            os.utime(p, (OLD, OLD))
        row = self.find(self.scan("--only", "archives"), "backup", str(tree))
        args = ("apply", "--quarantine", str(row["id"]))
        self.assertEqual(self.cli(*args, "--dry-run").returncode, 0)
        self.assertFalse(self.root.exists())
        result = self.cli(*args)
        self.assertFalse(tree.exists(), result.stdout)
        key = self.records()[0]["id"]
        self.assertEqual(self.cli("restore", key, "--to", str(self.dev), "--apply", check=False).returncode, 2)
        self.cli("restore", key, "--apply")
        self.assertTrue(folder.is_dir())
        self.assertEqual(data.read_bytes(), b"test")

    def test_corrupt_payload_foreign_host_and_invalid_id(self):
        key = self.take()
        payload = self.root / key / "payload"
        payload.write_bytes(b"replaced")
        for token in (key, "../" + key):
            self.assertEqual(self.cli("restore", token, "--apply", check=False).returncode, 2)
        payload.write_bytes(b"original")
        (self.root.parent / "host-id").write_text("0" * 32)
        self.assertEqual(self.cli("restore", key, "--apply", check=False).returncode, 2)
        self.assertFalse(self.source.exists())

    def test_crash_after_manifest_publication(self):
        entry = self.scan("--only", "archives")[0]
        publish = recovery.write_record
        key = ""
        for phase in ("preparing", "verified", "quarantined", "restored"):
            def interrupt(root, record, phase=phase):
                publish(root, record)
                if record["state"] == phase:
                    raise KeyboardInterrupt

            with patch.object(recovery, "write_record", interrupt), self.assertRaises(KeyboardInterrupt):
                if phase == "restored":
                    record = recovery.load_record(self.root, key)
                    recovery.restore(record, self.source, apply=True, root=self.root)
                else:
                    recovery.quarantine(entry, self.root, self.plan_id)
            row = self.records()[0]
            key = row["id"]
            self.assertEqual(row["state"], "needs-review" if phase in ("preparing", "verified") else phase)
            if phase == "quarantined":
                self.assertFalse(self.source.exists())
                self.assertEqual((self.root / key / "payload").read_bytes(), b"original")
            else:
                self.assertEqual(self.source.read_bytes(), b"original")

    def test_unsafe_content_and_metadata(self):
        tree = self.dev / "project-backup"
        tree.mkdir()
        file = tree / "file"
        os.link(self.source, file)
        with self.assertRaises(ValueError):
            recovery.inventory(tree)
        file.unlink()
        (tree / ".git").mkdir()
        with self.assertRaises(ValueError):
            recovery.inventory(tree)
        if os.name == "nt":
            Path(str(self.source) + ":hidden").write_bytes(b"extra")
            with self.assertRaises(ValueError):
                recovery.inventory(self.source)
        else:
            file.symlink_to(self.source)
            with self.assertRaises(ValueError):
                recovery.inventory(file)
            if hasattr(os, "listxattr"):
                with patch("os.listxattr", return_value=["system.posix_acl_access"]), self.assertRaises(ValueError):
                    recovery.inventory(self.source)

    def test_failed_removal_and_late_source_change(self):
        entry = self.scan("--only", "archives")[0]
        with patch.object(run_archive, "remove_verified", side_effect=PermissionError), self.assertRaises(OSError):
            recovery.quarantine(entry, self.root, self.plan_id)
        self.assertTrue(self.source.exists())
        self.assertEqual(self.records()[0]["state"], "needs-review")
        publish = recovery.write_record

        def edit(root, record):
            publish(root, record)
            if record["state"] == "verified":
                self.source.write_bytes(b"replaced")
                os.utime(self.source, (OLD, OLD))

        with patch.object(recovery, "write_record", edit), self.assertRaises(ValueError):
            recovery.quarantine(entry, self.root, self.plan_id)
        self.assertEqual(self.source.read_bytes(), b"replaced")

    def test_late_protection_stops_next_folder(self):
        extra = self.dev / "second.zip"
        extra.write_bytes(b"second")
        entry = {"kind": "artifacts", "path": str(self.dev), "paths": [str(self.source), str(extra)]}
        self.scan("--only", "archives")

        def check(path=None):
            if path == extra:
                raise ValueError("late pin")

        with self.assertRaisesRegex(ValueError, "late pin"):
            recovery.quarantine(entry, self.root, self.plan_id, recheck=check)
        self.assertEqual(extra.read_bytes(), b"second")
        self.assertCountEqual([r["state"] for r in self.records()], ["quarantined", "needs-review"])

    def test_restore_refuses_different_inherited_permissions(self):
        if os.name != "nt":
            self.skipTest("Windows DACL inheritance")
        key = self.take()
        private = self.tmp / "private"
        private.mkdir(mode=0o700)
        target = private / "out.zip"
        record = recovery.load_record(self.root, key)
        original = recovery._plain_metadata

        def changed(path, info):
            return "different-acl" if path == target else original(path, info)

        with patch.object(recovery, "_plain_metadata", changed), self.assertRaises(ValueError):
            recovery.restore(record, target, apply=True, root=self.root)
        self.assertFalse(target.exists() and target.stat().st_size)

    def test_power_loss_after_source_removal(self):
        entry = self.scan("--only", "archives")[0]
        publish = recovery.write_record

        def interrupt(root, record):
            if record["state"] == "quarantined":
                raise KeyboardInterrupt
            publish(root, record)

        with patch.object(recovery, "write_record", interrupt), self.assertRaises(KeyboardInterrupt):
            recovery.quarantine(entry, self.root, self.plan_id)
        self.assertFalse(self.source.exists())
        row, = self.records()
        self.assertEqual((row["state"], row["phase"]), ("needs-review", "verified"))
        self.cli("restore", row["id"], "--apply")
        self.assertEqual(self.source.read_bytes(), b"original")

    def test_sensitive_files_block_quarantine(self):
        tree = self.dev / "project-backup"
        tree.mkdir()
        for name in ("db.sqlite-wal", "users.db", ".env", "auth.json", "private.key"):
            file = tree / name
            file.touch()
            with self.assertRaises(ValueError):
                recovery.inventory(tree)
            file.unlink()

    def test_replaced_directory_survives_removal(self):
        _, stamps = recovery.inventory(self.source)
        self.source.rename(self.tmp / "original")
        self.source.mkdir()
        with self.assertRaises(ValueError):
            run_archive.remove_verified(stamps)
        self.assertTrue(self.source.is_dir())

    def test_failed_restore_keeps_private_permissions(self):
        if os.name == "nt":
            self.skipTest("POSIX permissions")
        self.source.chmod(0o600)
        key = self.take()
        record = recovery.load_record(self.root, key)
        with patch("shutil.copyfileobj", side_effect=OSError("full")), self.assertRaises(OSError):
            recovery.restore(record, self.source, apply=True, root=self.root)
        self.assertEqual(self.source.stat().st_mode & 0o077, 0)
        self.assertEqual((self.root / key / "payload").read_bytes(), b"original")

    def test_reversible_plan_never_falls_back_to_delete(self):
        self.scan("--only", "archives", "--quarantine")
        self.assertEqual(self.cli("apply", "1", check=False).returncode, 2)
        self.assertTrue(self.source.exists())

    def test_unsupported_last_target_blocks_entire_batch(self):
        other = self.dev / "z.zip"
        other.write_bytes(b"later")
        os.utime(other, (OLD, OLD))
        os.link(other, self.tmp / "link")
        rows = self.scan("--only", "archives")
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(self.cli("apply", "--quarantine", "1-2", check=False).returncode, 0)
        self.assertTrue(self.source.exists() and other.exists())
        self.assertFalse(self.root.exists())

    def test_protected_and_mixed_batches_refused(self):
        log = self.home / ".claude/debug/old.log"
        log.parent.mkdir(parents=True)
        log.write_text("data")
        os.utime(log, (OLD, OLD))
        rows = self.scan("--only", "archives,agents")
        self.assertGreaterEqual(len(rows), 2)
        for option in ("1-2", "--recommended", "--force"):
            args = ["apply", "--quarantine", option]
            if option == "--force":
                args.append("1")
            self.assertEqual(self.cli(*args, check=False).returncode, 2)
        self.env["AGENT_CLEANUP_PROTECT"] = str(self.source)
        row = self.find(rows, "archive", str(self.source))
        self.assertNotEqual(self.cli("apply", "--quarantine", str(row["id"]), check=False).returncode, 0)
        self.assertTrue(self.source.exists())
        self.assertFalse(self.root.exists())
