"""Disposable repositories, disposable encryption keys and a local stand-in for the share."""

import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import checkout_archive
import checkout_evidence
import multica_live
import queue_archive
import queue_archive_io as transport
import queue_core
import queue_git
import queue_worker
import worker_roots


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux archive transport")
class CheckoutArchive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.worker = self.base / "worker"
        self.source = self.worker / "repo"
        self.state = self.base / "private"
        self.restore = self.state / "restored"
        self.share = self.base / "share" / "private"
        self.copy = self.base / "independent" / "repo"
        key = self.base / "key"
        key.write_text(secrets.token_hex(32))
        key.chmod(0o600)
        for folder in (self.source, self.state, self.share):
            folder.mkdir(mode=0o700, parents=True)
        for hook in (
            patch.dict(os.environ, HOME=str(self.base), GIT_CONFIG_NOSYSTEM="1"),
            patch.object(queue_archive, "_share", return_value=["fixture"]),
            patch.object(queue_worker, "activity", return_value=[]),
        ):
            hook.start()
            self.addCleanup(hook.stop)
        fd = os.open(self.worker, os.O_PATH | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        st = os.fstat(fd)
        self.roots = [
            {
                "root": str(self.worker),
                "fd": fd,
                "role": "scratch",
                "volume": "fixture",
                "filesystem_id": "fixture",
                "identity": [worker_roots.LinuxProbe().mount_id(fd), st.st_dev, st.st_ino],
            }
        ]
        self.profile = {
            "_worker_roots": self.roots,
            "_state": str(self.state),
            "_multica_live": True,
            "archive": {
                "mount": str(self.share.parent),
                "destination": str(self.share),
                "export": "fixture:/share",
                "key_file": str(key),
                "independent_roots": [str(self.copy.parent)],
            },
        }
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.org")
        (self.source / "tracked").write_text("v1")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.remote = self.git("rev-parse", "HEAD")
        self.git("commit", "-q", "--allow-empty", "-m", "local")
        self.git("update-ref", "refs/private/save", "HEAD")
        self.git("remote", "add", "origin", "https://github.com/team/fixture.git")
        self.scan()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.source), *args], text=True).strip()

    def scan(self):
        job = {
            "run_id": "run",
            "project_id": "project",
            "issue_id": "issue",
            "status": "completed",
            "issue_state": "completed",
            "paths": [multica_live._bind(str(self.source), self.roots)],
            "lifecycle": {k: not v[0] for k, v in multica_live.FLAGS.items()},
        }
        git = queue_git.WorkerGit(self.profile)
        with patch.object(git, "remote", return_value=("main", {"main": self.remote})):
            rows = checkout_evidence.inspect([job], git, queue_worker.activity)
        self.profile["_scan_cache"] = {"checkouts": rows, "worker": {"errors": [], "revision": "one"}}
        (self.identity,) = rows
        self.row = rows[self.identity]

    def archive(self, **options):
        if not transport.GPG.is_file():
            self.skipTest("GnuPG unavailable")
        self.record = checkout_archive.create(self.profile, self.identity, **options)
        self.parts = [part["package"] for part in self.record["parts"]]
        self.manifest = {"profile": self.profile, "record": self.record}

    def verify(self):
        return queue_archive.verify_checkout(self.profile, self.record, self.restore)

    def test_split_restore(self):
        self.archive(part_bytes=32768)
        self.assertGreater(len(self.parts), 1)
        for parts in (self.parts[:-1], self.parts[::-1], self.parts + self.parts[:1]):
            self.assertFalse(checkout_archive.verify(self.manifest, parts, self.restore)["verified"])
        self.assertTrue(self.verify()["verified"])
        self.restore = self.state / "second"
        (self.share / self.parts[-1]).rename(self.share / "unavailable")
        missing_part = checkout_archive.verify(self.manifest, self.parts, self.restore)
        assert missing_part["verified"] is False
        self.assertFalse(self.restore.exists())

    def test_missing_private_ref(self):
        self.archive()
        # Simulate a packer omitting a private ref from its Git payload.
        original = transport.extract_members

        def omit(*args):
            original(*args)
            (self.restore / ".git/refs/private/save").unlink()

        with patch.object(transport, "extract_members", side_effect=omit):
            proof = self.verify()
        self.assertFalse(proof["verified"])
        reasons = proof["blockers"]
        assert "missing_ref" in reasons

    def test_independent_restore(self):
        shutil.copytree(self.source, self.copy)
        self.archive()
        with patch.object(queue_git.WorkerGit, "remote", side_effect=AssertionError("network")):
            proof = self.verify()
        remote_missing = len(proof["remote_default"]["missing"])
        assert proof["verified"] and remote_missing == 1, proof
        self.assertEqual(proof["git"]["refs"], self.row["refs"])
        self.assertEqual(proof["git"]["objects"], self.row["objects"])
        self.assertTrue(proof["retained_copy_ids"])
        self.assertEqual(proof["confirmed_reclaimed"], 0)
        self.assertEqual(proof["retirement_blockers"], [])
        self.assertEqual((self.restore / "tracked").read_text(), "v1")
        self.assertFalse(queue_worker._summary(self.row)["action"])

    def test_retained_or_source_changed(self):
        shutil.copytree(self.source, self.copy)
        self.archive()
        (self.copy / "tracked").chmod(0o700)
        (self.source / "tracked").write_text("changed")
        proof = self.verify()
        self.assertTrue(proof["verified"])
        self.assertFalse(proof["retained_copy_ids"])
        self.assertIn("source_changed", proof["retirement_blockers"])
        self.assertIn("no_independent_copy", proof["retirement_blockers"])

    def test_reject_modified_receipt_and_destination(self):
        self.archive()
        self.record["files"]["tracked"]["mode"] ^= 0o100
        self.assertFalse(self.verify()["verified"])
        self.record["files"]["tracked"]["mode"] ^= 0o100
        self.restore.mkdir()
        self.assertFalse(self.verify()["verified"])
        self.assertEqual(list(self.restore.iterdir()), [])

    def test_unsafe_entries_and_dependencies(self):
        for name in (".env", ".keep", "file:alias", ".git/objects/info/alternates"):
            with self.subTest(name=name):
                path = self.source / name
                path.touch()
                self.scan()
                with self.assertRaises(ValueError):
                    checkout_archive.create(self.profile, self.identity)
                path.unlink()
        (self.source / "link").symlink_to("tracked")
        self.scan()
        with self.assertRaises(ValueError):
            checkout_archive.create(self.profile, self.identity)
        self.assertEqual(list(self.share.iterdir()), [])

    def test_capacity_and_mount(self):
        with (
            patch.object(shutil, "disk_usage", return_value=type("Usage", (), {"free": 0})),
            self.assertRaises(ValueError),
        ):
            checkout_archive.create(self.profile, self.identity)
        self.assertEqual(list(self.share.iterdir()), [])
        self.archive()
        with patch.object(queue_archive, "_share", return_value=["other"]):
            self.assertFalse(self.verify()["verified"])
        self.assertFalse(self.restore.exists())

    def test_refuse_credential_config_or_live_consumer(self):
        self.row["consumers"].append("another checkout")
        with self.assertRaises(ValueError):
            checkout_archive.create(self.profile, self.identity)
        self.git("config", "http.extraheader", "synthetic-header")
        self.scan()
        with self.assertRaises(ValueError):
            checkout_archive.create(self.profile, self.identity)
        self.assertEqual(list(self.share.iterdir()), [])

    def test_source_absent_after_receipt_round_trip(self):
        self.archive()
        receipt = self.state / "receipt.json"
        queue_core._write(receipt, self.record)
        self.record = queue_core._read(receipt)
        self.source.rename(self.base / "offline")
        del self.profile["_scan_cache"]
        del self.profile["_worker_roots"]
        proof = self.verify()
        self.assertTrue(proof["verified"])
        self.assertIn("source_changed", proof["retirement_blockers"])

    def test_no_credit_for_an_alias_or_hardlink(self):
        self.archive()
        self.copy.parent.mkdir()
        self.copy.symlink_to(self.source)
        self.assertFalse(self.verify()["retained_copy_ids"])
        self.copy.unlink()
        shutil.copytree(self.source, self.copy, copy_function=os.link)
        self.restore = self.state / "second"
        self.assertFalse(self.verify()["retained_copy_ids"])

    def test_restored_borrower_never_enters_git(self):
        self.archive()
        original = transport.extract_members

        def borrow(*args):
            original(*args)
            (self.restore / ".git/objects/info/alternates").write_text(str(self.source / ".git/objects"))

        with (
            patch.object(transport, "extract_members", side_effect=borrow),
            patch.object(queue_git.WorkerGit, "read", side_effect=AssertionError("Git entered borrower")),
        ):
            self.assertFalse(self.verify()["verified"])

    def test_missing_object_or_timestamp(self):
        oid = self.git("hash-object", "-w", "tracked")
        self.scan()
        self.archive()
        original = transport.extract_members

        def change(*args):
            original(*args)
            if self.restore.name == "time":
                os.utime(self.restore / "tracked", ns=(0, 0))
            else:
                (self.restore / ".git/objects" / oid[:2] / oid[2:]).unlink()

        with patch.object(transport, "extract_members", side_effect=change):
            for name in ("time", "object"):
                self.restore = self.state / name
                self.assertFalse(self.verify()["verified"])

    def test_malformed_parts_are_held(self):
        self.archive()
        self.record["parts"] = [None]
        self.assertFalse(self.verify()["verified"])

    def test_interrupted_upload_detects_late_source_change(self):
        original = transport.publish

        def change(*args):
            stamp = original(*args)
            (self.source / "tracked").write_text("late change")
            return stamp

        with patch.object(transport, "publish", side_effect=change), self.assertRaises(ValueError):
            self.archive()

        (receipt,) = (self.state / "checkout_archives").glob("*.json")
        record = queue_core._read(receipt)
        self.assertEqual(record["status"], "incomplete")
        self.assertFalse(queue_archive.verify_checkout(self.profile, record, self.restore)["verified"])

    def test_reject_alias_of_source_as_retained_root(self):
        shutil.copytree(self.source, self.copy)
        self.archive()
        # A second mount of the same tree can have a different canonical path.
        original = Path.samefile

        def alias(path, other):
            if {path, other} == {self.copy, self.source}:
                return True
            return original(path, other)

        with patch.object(Path, "samefile", alias):
            self.assertFalse(self.verify()["retained_copy_ids"])

    def test_allocation_is_accounting_only(self):
        self.row["files"]["tracked"]["allocated"] += 512
        self.archive()
        self.assertTrue(self.verify()["verified"])

    def test_changed_root_stops_before_activity_or_descendant_reads(self):
        self.roots[0]["identity"][0] += 1
        with (
            patch.object(queue_worker, "activity", side_effect=AssertionError("opened replaced root")),
            self.assertRaises(ValueError),
        ):
            checkout_archive.create(self.profile, self.identity)

    def test_archive_key_inside_checkout_rejected(self):
        key = self.source / "ordinary"
        key.write_text(secrets.token_hex(32))
        key.chmod(0o600)
        self.profile["archive"]["key_file"] = str(key)
        self.scan()
        with self.assertRaises(ValueError):
            checkout_archive.create(self.profile, self.identity)
        self.assertEqual(list(self.share.iterdir()), [])

    def test_private_key_marker_in_ordinary_file_never_published(self):
        (self.source / "notes").write_bytes(b"." * (1024**2 - 12) + b"-----BEGIN OPENSSH PRIVATE KEY-----")
        self.scan()
        with self.assertRaisesRegex(ValueError, "credential"):
            checkout_archive.create(self.profile, self.identity)
        self.assertEqual(list(self.share.iterdir()), [])

    def test_sensitive_history_never_published(self):
        (self.source / "old").write_text("-----BEGIN PRIVATE KEY-----")
        self.git("add", "old")
        self.git("commit", "-qm", "old")
        (self.source / "old").unlink()
        self.git("commit", "-qam", "new")
        self.git("repack", "-adq")
        self.scan()
        with self.assertRaisesRegex(ValueError, "credential"):
            checkout_archive.create(self.profile, self.identity)
        self.assertEqual(list(self.share.iterdir()), [])

    def test_unverified_history_never_published(self):
        original = queue_git.WorkerGit.read

        def incomplete(git, fd, *args, **kwargs):
            if "--batch" in args:
                return b""
            return original(git, fd, *args, **kwargs)

        with patch.object(queue_git.WorkerGit, "read", incomplete), self.assertRaises(ValueError):
            checkout_archive.create(self.profile, self.identity)
        self.assertEqual(list(self.share.iterdir()), [])

    def test_error_on_exit_revokes_verified_status(self):
        self.archive()
        original = queue_archive._access
        calls = 0

        @contextmanager
        def fail_outer_exit(profile):
            nonlocal calls
            calls += 1
            outer = calls == 1
            with original(profile) as access:
                yield access
            if outer:
                raise OSError("transport cleanup failed")

        with patch.object(queue_archive, "_access", fail_outer_exit):
            proof = self.verify()
        self.assertEqual(proof["git"]["refs"], self.row["refs"])
        self.assertTrue(proof["blockers"])
        self.assertFalse(proof["verified"])

    def test_dangling_blob_never_published(self):
        note = self.source / "note"
        note.write_text("Authorization: Bearer synthetic-marker")
        self.git("hash-object", "-w", "note")
        note.unlink()
        self.scan()
        with self.assertRaisesRegex(ValueError, "credential"):
            checkout_archive.create(self.profile, self.identity)
        self.assertEqual(list(self.share.iterdir()), [])

    def test_unindexed_pack_never_published(self):
        pack = self.source / ".git/objects/pack" / ("pack-" + "a" * 40 + ".pack")
        pack.write_bytes(b"fixture")
        self.scan()
        with self.assertRaises(ValueError):
            checkout_archive.create(self.profile, self.identity)
        self.assertEqual(list(self.share.iterdir()), [])

    def test_clean_packed_history_can_be_recovered(self):
        self.git("repack", "-adq")
        self.scan()
        self.archive()
        self.assertTrue(self.verify()["verified"])
