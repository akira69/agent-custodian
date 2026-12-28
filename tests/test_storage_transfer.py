import argparse
import errno
import hashlib
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import storage_transfer as transfer


class Transfer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "payload"
        self.source.write_bytes(b"a" * 128 + b"tail")
        self.destination = self.root / "remote"
        self.destination.mkdir()
        self.output = self.root / "restored"
        volume = patch.object(transfer.run_archive, "volume", return_value=(self.destination, -1, 42))
        self.volume = volume.start()
        self.addCleanup(volume.stop)
        chunks = patch.object(transfer, "CHUNK_SIZE", 64)
        chunks.start()
        self.addCleanup(chunks.stop)

    def archive(self, **kwargs):
        return transfer.archive_file(self.source, self.destination, **kwargs)

    def test_roundtrip_and_no_overwrite(self):
        for data in (self.source.read_bytes(), b""):
            self.source.write_bytes(data)
            receipt = self.archive()
            self.assertEqual(self.archive(), receipt)
            self.assertEqual(transfer.verified_digest(receipt, self.source),
                             hashlib.sha256(data).hexdigest())
            transfer.restore_file(receipt, self.output)
            self.assertEqual(self.output.read_bytes(), data)
            with self.assertRaises((ValueError, FileExistsError)):
                transfer.restore_file(receipt, self.output)
            self.output.unlink()

    def test_expanded_size_beyond_legacy_limit(self):
        # Validate the receipt boundary without allocating a 65 GiB test file.
        receipt = self.archive()
        record = json.loads(receipt.read_text())
        record.update(size=65 << 30, chunk_size=64 << 20, chunks=["0" * 64] * 1040)
        receipt.write_text(json.dumps(record))
        with patch.object(transfer, "CHUNK_SIZE", 64 << 20):
            self.assertEqual(transfer._read(receipt)["size"], 65 << 30)

    def test_deadline_and_resume(self):
        with patch.object(transfer.time, "time", side_effect=[0, 2]):
            with self.assertRaises(TimeoutError):
                self.archive(stop_at=1)
        self.assertFalse(list(self.destination.rglob("receipt.json")))
        first, = self.destination.rglob("*.zlib")
        old = first.stat().st_ino
        verified = []

        def remote(path):
            verified.append(path)
            return hashlib.sha256(path.read_bytes()).hexdigest()

        receipt = self.archive(verifier=remote)
        self.assertIn(first, verified)
        self.assertEqual(first.stat().st_ino, old)
        transfer.restore_file(receipt, self.output)
        self.assertEqual(self.output.read_bytes(), self.source.read_bytes())

    def test_interrupted_verification_then_corrupt_partial(self):
        with self.assertRaises(KeyboardInterrupt):
            self.archive(verifier=lambda path: self.interrupt())
        first, = self.destination.rglob("*.zlib")
        first.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            self.archive()
        self.assertFalse(list(self.destination.rglob("receipt.json")))
        self.assertTrue(self.source.is_file())

    def interrupt(self):
        raise KeyboardInterrupt

    def test_remote_mismatch(self):
        with self.assertRaises(ValueError):
            self.archive(verifier=lambda path: "0" * 64)
        self.assertFalse(list(self.destination.rglob("receipt.json")))

    def test_corrupt_archive_or_receipt_never_publishes_restore(self):
        receipt = self.archive()
        original = receipt.read_bytes()
        record = json.loads(original)
        record["sha256"] = "0" * 64
        receipt.write_text(json.dumps(record))
        with self.assertRaises(ValueError):
            transfer.restore_file(receipt, self.output)
        receipt.write_bytes(original)
        next(receipt.parent.glob("*.zlib")).write_bytes(b"bad")
        with self.assertRaises(ValueError):
            transfer.restore_file(receipt, self.output)
        with self.assertRaises(ValueError):
            transfer.verified_digest(receipt, self.source)
        self.assertFalse(self.output.exists())

    def test_volume_change_stops_before_next_chunk(self):
        original = self.volume.return_value

        def unmount(path):
            self.volume.return_value = (original[0], -2, 42)
            return hashlib.sha256(path.read_bytes()).hexdigest()

        with self.assertRaises(ValueError):
            self.archive(verifier=unmount)
        self.assertEqual(len(list(self.destination.rglob("*.zlib"))), 1)
        self.assertFalse(list(self.destination.rglob("receipt.json")))

    def test_stable_handle_metadata_can_differ_from_path(self):
        real_fstat = os.fstat

        def handle_info(fd):
            info = real_fstat(fd)
            if not os.path.samestat(info, self.source.stat()):
                return info
            return SimpleNamespace(st_dev=info.st_dev, st_ino=info.st_ino, st_size=info.st_size,
                                   st_mode=info.st_mode, st_mtime_ns=info.st_mtime_ns,
                                   st_ctime_ns=info.st_ctime_ns + 100)

        with patch.object(os, "fstat", side_effect=handle_info):
            receipt = self.archive()
        transfer.restore_file(receipt, self.output)
        self.assertEqual(self.output.read_bytes(), self.source.read_bytes())

    def test_different_opened_file_is_rejected(self):
        other = self.root / "other"
        other.write_bytes(self.source.read_bytes())
        with patch.object(os, "fstat", return_value=other.stat()), self.assertRaises(ValueError):
            self.archive()
        self.assertFalse(list(self.destination.rglob("receipt.json")))

    def test_source_mutation(self):
        def mutate(path):
            self.source.write_bytes(b"replacement")
            return hashlib.sha256(path.read_bytes()).hexdigest()

        with self.assertRaises(ValueError):
            self.archive(verifier=mutate)
        self.assertFalse(list(self.destination.rglob("receipt.json")))

    def test_separate_volume_and_links(self):
        self.volume.return_value = (self.destination, self.source.stat().st_dev, 42)
        with self.assertRaises(ValueError):
            self.archive()
        self.volume.return_value = (self.destination, -1, 42)
        link = self.root / "link"
        try:
            link.symlink_to(self.source)
        except OSError as exc:
            if os.name == "nt" and exc.winerror == 1314:
                self.skipTest("Requires symlink privileges")
            raise
        with self.assertRaises(ValueError):
            transfer.archive_file(link, self.destination)
        receipt = self.archive()
        part = next(receipt.parent.glob("*.zlib"))
        part.unlink()
        part.symlink_to(self.source)
        with self.assertRaises(ValueError):
            transfer.restore_file(receipt, self.output)
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(sys.platform in ("darwin", "linux"), "POSIX no-replace rename")
    def test_share_without_directory_fsync_or_hardlinks(self):
        with patch.object(os, "link", side_effect=OSError(errno.ENOTSUP, "links")), \
                patch.object(transfer.recovery, "_sync", side_effect=OSError(errno.EINVAL, "dir fsync")):
            receipt = self.archive()
            transfer.restore_file(receipt, self.output)
            self.assertEqual(self.output.read_bytes(), self.source.read_bytes())

    def test_remote_verification_has_no_chunk_readback(self):
        def verify(path):
            return hashlib.sha256(path.read_bytes()).hexdigest()

        with patch.object(transfer.run_archive, "digest", side_effect=AssertionError):
            receipt = self.archive(verifier=verify)
            self.assertEqual(transfer.verified_digest(receipt, self.source, verifier=verify),
                             verify(self.source))

    def test_restore_target_race(self):
        with self.assertRaises(FileExistsError):
            with transfer._publish(self.output) as stream:
                stream.write(b"new")
                self.output.write_bytes(b"other")
        self.assertEqual(self.output.read_bytes(), b"other")

    def test_deadline_verification_and_restore_leave_no_output(self):
        receipt = self.archive()
        with self.assertRaises(TimeoutError):
            transfer.verified_digest(receipt, self.source, stop_at=1)
        with patch.object(transfer.time, "time", side_effect=[0, 2]), self.assertRaises(TimeoutError):
            transfer.restore_file(receipt, self.output, stop_at=1)
        self.assertFalse(self.output.exists())
        transfer.restore_file(receipt, self.output)
        self.assertEqual(self.source.read_bytes(), self.output.read_bytes())

    def test_cli(self):
        parser = argparse.ArgumentParser()
        transfer.register(parser.add_subparsers(dest="storage_action"))
        opts = parser.parse_args(["archive", "--source", str(self.source),
                                  "--destination", str(self.destination), "--stop-at", "1"])
        self.assertEqual(transfer.command(opts), 75)


@unittest.skipUnless(os.getenv("AGENT_CLEANUP_TEST_SHARE"), "requires a separate test volume")
class MountedTransfer(unittest.TestCase):
    def test_mounted_round_trip(self):
        with tempfile.TemporaryDirectory() as local, tempfile.TemporaryDirectory(
            dir=os.environ["AGENT_CLEANUP_TEST_SHARE"]
        ) as mounted:
            source = Path(local).resolve() / "source"
            source.write_bytes(b"fixture" * 1024)
            receipt = transfer.archive_file(source, Path(mounted).resolve())
            restored = source.with_name("restored")
            transfer.restore_file(receipt, restored)
            self.assertEqual(source.read_bytes(), restored.read_bytes())
