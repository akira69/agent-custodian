"""Approval and key-rotation regressions for directory recovery."""

import hashlib
import secrets
import time
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_directory_archive


# Reuse the fixture without collecting the recovery drill tests a second time.
@unittest.skipUnless(sys.platform.startswith("linux"), "Linux descriptor and mount identities")
class DirectoryActions(unittest.TestCase):
    fixture = test_directory_archive.DirectoryArchive.fixture

    def test_globally_enrolled_worker_remains_held(self):
        from test_directory_archive import queue_core

        f = self.fixture()
        source = f.release(0)
        managed = f.state / "multica"
        managed.mkdir(mode=0o700, parents=True)
        f.state.chmod(0o700)
        info = source.stat()
        enrollment = [[str(source), info.st_dev, info.st_ino]]
        # The state writer accepts list payloads when writing Multica's enrollment.
        queue_core._write(managed / "roots.json", enrollment)
        queue_core._write(f.state / "multica-required.json", enrollment)
        (blocked,) = [r for r in f.run("scan")["items"] if r["kind"] == "archive-directory"]
        self.assertFalse(blocked["action"])
        self.assertIn("Protected Multica workspace", blocked["reason"])
        self.assertFalse(list(f.target.iterdir()))

    def test_swapped_source(self):
        f = self.fixture()
        source = f.release(0)
        plan = f.preview("archive-directory", f.rows("archive-directory"))
        source.rename(f.parent / "original")
        source.mkdir()
        with self.assertRaises(ValueError):
            f.apply(plan)
        self.assertFalse(list(f.target.iterdir()))

    def test_replay_and_parent_replacement(self):
        f = self.fixture()
        source = f.release(0)
        plan = f.preview("archive-directory", f.rows("archive-directory"))
        self.assertFalse(f.apply(plan)["failed"])
        with self.assertRaises(ValueError):
            f.apply(plan)
        destination = f.restores / "selected"
        plan = f.restore_preview(source, destination)
        f.restores.rename(f.parent / "original-parent")
        f.restores.mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            f.apply(plan)
        self.assertFalse(destination.exists())

    def test_restore_batch_binds_order_mode_and_distinct_destinations(self):
        f = self.fixture()
        f.release(0)
        f.release(1)
        f.publish()
        rows = f.rows("restore-directory")
        destinations = [f.restores / name for name in ("first", "second")]
        with self.assertRaises(ValueError):
            f.preview("restore-directory", rows, destination=destinations[:1] * 2)
        plan = f.preview("restore-directory", rows, destination=destinations, portable=True)
        self.assertEqual([r["destination"] for r in plan["items"]], list(map(str, destinations)))
        self.assertTrue(all(r["restore_mode"] == "portable" for r in plan["items"]))
        with self.assertRaises(ValueError):
            f.run("apply", ids=[r["id"] for r in reversed(rows)], action="restore-directory", approve=plan["digest"])
        self.assertFalse(f.apply(plan)["failed"])
        for row, destination in zip(rows, destinations):
            expected = Path(row["path"]) / "bin/python"
            self.assertEqual((destination / "venv/python").read_bytes(), expected.read_bytes())

    def test_receipt_namespace_and_runnable_hold(self):
        from test_directory_archive import nas, queue_core

        f = self.fixture()
        source = f.release(0)
        (offer,) = f.rows("archive-directory")
        self.assertTrue(offer["launch"]["package"])
        self.assertFalse(offer["launch"]["ready"])
        (archive,) = f.publish([offer])
        receipt = Path(archive["receipt"])
        self.assertEqual(receipt.parent.name, "directory_archives")
        record = queue_core._read(receipt)
        legacy = receipt.parent.with_name("archives")
        legacy.mkdir(mode=0o700)
        impostor = legacy / receipt.name
        queue_core._write(impostor, record)
        profile = dict(queue_core.load_profile(f.profile), _state=str(receipt.parent.parent))
        with nas._access(profile) as (_, key, access):
            with self.assertRaises(ValueError):
                nas._load(impostor, key, access)
        self.assertFalse(f.rows("retire"))
        self.assertTrue(source.exists())

    def test_directory_nomination_protects_parent_and_children(self):
        from queue_disk_policy import Policy
        from test_directory_archive import queue_core

        f = self.fixture()
        source = f.release(0)
        profile = dict(queue_core.load_profile(f.profile), _state=str(f.state / "queue/test"))
        policy = Policy(profile)
        self.assertTrue(policy.hold(source.parent))
        self.assertTrue(policy.hold(source / "bin"))
        self.assertTrue(f.publish())

    def test_archived_source_hold_allows_independent_restore(self):
        f = self.fixture()
        source = f.release(0)
        f.publish()
        f.config.pop("directory_archives")
        f.config["protected_paths"] = [str(source), str(f.restores / "protected")]
        f.save()
        with self.assertRaises(ValueError):
            f.restore_preview(source, f.restores / "protected")
        destination, result = f.restore(source, "unprotected")
        self.assertFalse(result["failed"])
        self.assertTrue((destination / "bin/python").is_file())
        self.assertTrue(source.exists())

    def test_interrupted_publication(self):
        from test_directory_archive import nas

        f = self.fixture()
        source = f.release(0)
        plan = f.preview("archive-directory", f.rows("archive-directory"))
        publish = nas._publish

        def interrupt(*args):
            publish(*args)
            raise SystemExit(91)

        with patch.object(nas, "_publish", side_effect=interrupt), self.assertRaises(SystemExit):
            f.apply(plan)
        journal = f.run("receipt", receipt=plan["digest"], redacted=False)
        (outcome,) = journal["outcomes"]
        self.assertEqual(outcome["phase"], "directory-upload")
        self.assertEqual(outcome["state"], "uncertain")
        self.assertTrue(Path(outcome["archive_receipt"]).is_file())
        self.assertTrue((f.target / outcome["package"]).is_file())
        self.assertFalse(f.rows("restore-directory"))
        with self.assertRaises(ValueError):
            f.apply(plan)
        self.assertTrue(source.exists())
        result = f.run("reconcile", receipt=plan["digest"], inspected=True)
        self.assertTrue(result["scan_required"])
        (restored,) = f.publish()
        self.assertNotEqual(outcome["package"], restored["package"])

    def test_historical_key_restore_only(self):
        f = self.fixture()
        source = f.release(0)
        f.config["archive"]["key_recovery_confirmed"] = {
            "key_id": hashlib.sha256(f.key.read_bytes()).hexdigest(),
            "confirmed_at": time.time(),
        }
        f.save()
        (receipt,) = f.publish()
        historical = f.parent / "historical"
        f.key.rename(historical)
        f.key.write_text(secrets.token_hex(32))
        f.key.chmod(0o600)
        self.assertFalse(f.rows("restore-directory"))
        f.config["archive"]["historical_key_file"] = str(historical)
        f.save()
        self.assertFalse(f.rows("archive-directory"))
        self.assertFalse(f.rows("retire"))
        source.rename(f.parent / "original")
        restored, result = f.restore(source, "under-A", portable=True)
        self.assertEqual((restored / "venv/python").read_text(), "synthetic runtime 0\n")
        self.assertEqual(next(iter(result["results"].values()))["result"]["receipt"], receipt["receipt"])
