import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))

import queue_core


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux mount identity")
class DirectoryEvidenceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name).resolve()
        self.release = self.parent / "release"
        self.release.mkdir()
        self.payload = self.release / "asset"
        self.payload.write_text("example")

    def inventory(self):
        import directory_evidence

        return directory_evidence.inventory(self.release)

    def test_absolute_chain_escape(self):
        (self.release / "bridge").symlink_to(self.parent, target_is_directory=True)
        (self.release / "launcher").symlink_to(self.release / "bridge/../release/asset")
        self.assertTrue(self.inventory()["holds"])

    def test_internal_absolute_link_with_original_absent(self):
        import directory_evidence

        (self.release / "launcher").symlink_to(self.payload)
        before = self.inventory()
        restored = self.parent / "restored"
        self.release.rename(restored)
        after = directory_evidence.inventory(restored, link_root=self.release)
        self.assertEqual([], after["holds"])
        self.assertEqual(before["manifest_digest"], after["manifest_digest"])

    def test_shared_inode(self):
        import directory_evidence

        second = self.release / "also"
        external = self.parent / "elsewhere"
        os.link(self.payload, second)
        os.link(self.payload, external)
        original = self.inventory()
        self.assertEqual([], original["holds"])
        self.assertEqual({"also": 1}, original["external_links"])
        self.assertEqual("also", original["entries"]["asset"]["hardlink"])
        restored = self.parent / "restored"
        restored.mkdir()
        shutil.copy2(self.payload, restored / "asset")
        os.link(restored / "asset", restored / "also")
        shutil.copystat(self.release, restored)
        readback = directory_evidence.inventory(restored)
        self.assertEqual(original["manifest_digest"], readback["manifest_digest"])
        self.assertEqual({}, readback["external_links"])

    def test_size_boundary(self):
        import directory_evidence

        with patch.object(directory_evidence, "MAX_BYTES", 7):
            self.assertEqual([], self.inventory()["holds"])
            os.link(self.payload, self.release / "also")
            self.assertIn("size", self.inventory()["holds"][0].lower())

    def test_changed_during_hash(self):
        import directory_evidence

        digest = directory_evidence._hash
        # Let the real write advance mtime even on a coarse-clock filesystem.
        os.utime(self.payload, (1, 1))

        def change(stream, size):
            result = digest(stream, size)
            self.payload.write_text("changed")
            return result

        with patch.object(directory_evidence, "_hash", side_effect=change):
            self.assertTrue(self.inventory()["holds"])

    def test_hidden_credential(self):
        (self.release / ".env.local").write_text("API_TOKEN=synthetic")
        proof = self.inventory()
        self.assertTrue(proof["holds"])
        self.assertNotIn("synthetic", str(proof))

    def test_lock_and_noncanonical_sources(self):
        import directory_evidence

        (self.release / "index.lock").touch()
        self.assertTrue(self.inventory()["holds"])
        alias = self.parent / "alias"
        alias.symlink_to(self.release)
        self.assertTrue(directory_evidence.inventory(alias)["holds"])

    def test_profile_enrollment(self):
        profile = self.parent / "profile"
        key = self.parent / "key"
        key.write_text("x" * 32)
        key.chmod(0o600)
        config = {"version": 1, "directory_archives": [{"path": str(self.release), "kind": "release"}]}
        archive = {"mount": str(self.parent / "mount"), "export": "example:/export",
                   "destination": str(self.parent / "mount/data"), "key_file": str(key)}
        for invalid in ({}, {"archive": archive, "managed_roots": [str(self.release)]},
                        {"archive": archive, "directory_archives": config["directory_archives"] * 2}):
            with self.subTest(invalid=invalid):
                queue_core._write(profile, dict(config, **invalid))
                with self.assertRaises(ValueError):
                    queue_core.load_profile(profile)
        queue_core._write(profile, dict(config, archive=archive))
        loaded = queue_core.load_profile(profile)
        self.assertEqual(loaded["directory_archives"], config["directory_archives"])

        def idle(root, *, identities=frozenset()):
            for handle in Path("/proc/self/fd").iterdir():
                try:
                    target = Path(os.readlink(handle))
                except FileNotFoundError:
                    continue
                self.assertFalse(target.is_relative_to(root), f"activity check sees its own {handle}")
            return True

        import directory_evidence

        with patch.object(directory_evidence, "review_idle", side_effect=idle):
            self.assertEqual([], directory_evidence.inventory(self.release, loaded)["holds"])
        with patch.object(directory_evidence, "review_idle", return_value=False):
            self.assertTrue(directory_evidence.inventory(self.release, loaded)["holds"])
        key.chmod(0o644)
        with patch.object(directory_evidence, "review_idle", return_value=True):
            self.assertTrue(directory_evidence.inventory(self.release, loaded)["holds"])

    def test_extended_metadata(self):
        try:
            os.setxattr(self.payload, "user.fixture", b"synthetic")
        except OSError as exc:
            self.skipTest(str(exc))
        self.assertTrue(self.inventory()["holds"])

    def test_private_key_body(self):
        self.payload.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nsynthetic\n")
        self.assertTrue(self.inventory()["holds"])

    def test_capacity_combines_local_reservations(self):
        from types import SimpleNamespace

        import directory_evidence

        snapshot = self.inventory()
        free = 6 * (snapshot["logical_bytes"] + len(snapshot["entries"]) * 8192 + (1 << 20))
        usage = SimpleNamespace(f_frsize=1, f_bavail=free)
        share = os.open(self.parent, os.O_RDONLY)
        try:
            with patch.object(directory_evidence.os, "statvfs", return_value=usage):
                with self.assertRaisesRegex(ValueError, "capacity"):
                    directory_evidence.capacity(snapshot, self.release, self.parent, share)
                usage.f_bavail = 2 * free
                self.assertEqual({"stage", "scratch", "share"}, directory_evidence.capacity(
                    snapshot, self.release, self.parent, share
                ).keys())
        finally:
            os.close(share)
