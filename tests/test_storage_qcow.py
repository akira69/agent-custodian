"""All images, including the simulated remote store, are disposable fixtures."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import run_archive
import storage_qcow as qcow


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def img(*args):
    return subprocess.check_output(["qemu-img", *args])


@unittest.skipUnless(shutil.which("qemu-img") and shutil.which("lsof"), "needs QEMU and lsof")
class QcowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = self.root / "store"
        self.store.mkdir()
        self.a = self.root / "one.qcow2"
        self.b = self.root / "two.qcow2"
        for path in (self.a, self.b):
            seed = self.root / "seed.raw"
            seed.write_bytes(path.name.encode().ljust(1024 * 1024, bytes(1)))
            img("convert", "-f", "raw", "-O", "qcow2", seed, path)
            seed.unlink()
            img("snapshot", "-c", "old state", path)

        for module in (qcow, run_archive):
            context = patch.object(module, "volume", return_value=(self.store, 1234, 2))
            context.start()
            self.addCleanup(context.stop)

    def invoke(self, *args):
        parser = argparse.ArgumentParser()
        qcow.register(parser.add_subparsers())
        opts = parser.parse_args(["qcow", "--destination", str(self.store), *map(str, args)])
        with redirect_stdout(StringIO()) as output:
            qcow.command(opts)
        return json.loads(output.getvalue())

    def apply(self, *args):
        approval = self.invoke(*args)["approval_digest"]
        return self.invoke(*args, "--apply", "--approve", approval)

    def test_preview_stale_approval_and_open_source(self):
        row = self.invoke(self.a)
        self.assertEqual(row["images"][0]["snapshots"][0]["name"], "old state")
        inspected = row["images"][0]
        private = inspected["space"]["private_bytes"]
        self.assertEqual(inspected["estimated_free_bytes_delta"], None if private is None
                         else private - inspected["estimated_compact_bytes"])
        self.assertFalse(list(self.store.iterdir()))
        img("snapshot", "-c", "new", self.a)
        with self.assertRaises(ValueError):
            self.invoke(self.a, "--apply", "--approve", row["approval_digest"])
        with self.a.open("rb"), self.assertRaises(ValueError):
            self.invoke(self.a)
        self.assertFalse(list(self.store.iterdir()))

    def test_reject_links_backing_and_duplicate(self):
        link = self.root / "link"
        link.symlink_to(self.a)
        child = self.root / "child"
        img("create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", self.a, child)
        for paths in ((link,), (child,), (self.a, self.a)):
            with self.assertRaises(ValueError):
                self.invoke(*paths)
        os.link(self.b, self.root / "copy")
        with self.assertRaises(ValueError):
            self.invoke(self.b)

    def test_pair_preserves_originals_in_store_only(self):
        before = [digest(p) for p in (self.a, self.b)]
        report = self.apply(self.a, self.b)
        self.assertIn("observed_free_bytes_delta", report)
        for original, path, record in zip(before, (self.a, self.b), report["archives"]):
            restored = self.store / path.name
            qcow.restore_file(Path(record["receipt"]), restored)
            self.assertEqual(original, digest(restored))
            self.assertFalse(json.loads(img("info", "--output=json", path)).get("snapshots"))
            img("compare", path, self.store / path.name)

    @unittest.skipUnless(sys.platform == "darwin", "Darwin extended attributes")
    def test_preserve_metadata_on_compact_disk(self):
        self.a.chmod(0o600)
        subprocess.run(["/usr/bin/xattr", "-w", "org.custodian.test", "fixture", self.a], check=True)
        self.apply(self.a)
        self.assertEqual(0o600, self.a.stat().st_mode & 0o777)
        value = subprocess.check_output(["/usr/bin/xattr", "-p", "org.custodian.test", self.a])
        self.assertEqual(value.strip(), b"fixture")

    def test_snapshot_reference_without_disk_name(self):
        scripts = self.root / "scripts"
        scripts.mkdir()
        script = scripts / "pilot.py"
        script.write_text("vm.hmp('loadvm old state')")
        args = (self.a, "--dev-root", scripts)
        evidence = self.invoke(*args)["images"][0]["dependencies"]
        self.assertEqual(evidence["current"], [str(script)])
        with self.assertRaises(ValueError):
            self.apply(*args)
        note = script.rename(scripts / "notes.md")
        evidence = self.invoke(*args)["images"][0]["dependencies"]
        self.assertEqual(evidence["historical"], [str(note)])
        self.assertFalse(evidence["blockers"])

    def test_bad_restore_does_not_swap(self):
        before = digest(self.a)
        with patch.object(qcow, "restore_file", lambda src, dst: dst.write_bytes(b"bad")), \
                self.assertRaises(ValueError):
            self.apply(self.a)
        self.assertEqual(before, digest(self.a))

    def test_new_protection_after_archive_stops_install(self):
        before = digest(self.a)
        restore = qcow.restore_file

        def protect(src, dst):
            restore(src, dst)
            (self.root / ".keep").touch()

        with patch.object(qcow, "restore_file", protect), self.assertRaises(ValueError):
            self.apply(self.a)
        self.assertEqual(before, digest(self.a))

    def test_pair_rollback_and_crash_recovery(self):
        before = [digest(p) for p in (self.a, self.b)]
        replace = os.replace
        for failure in (OSError, SystemExit):
            def fail_second(src, dst, exc=failure):
                if Path(dst) == self.b:
                    raise exc("interrupted")
                return replace(src, dst)

            with patch.object(os, "replace", fail_second), self.assertRaises(failure):
                self.apply(self.a, self.b)
            if failure is SystemExit:
                journal = self.root / ".one.qcow2.qcow-install.json"
                original = journal.read_bytes()
                journal.write_text("{}")
                with self.assertRaises(ValueError):
                    self.invoke(self.a, self.b, "--recover")
                journal.write_bytes(original)
                for args in ((self.b,), (self.b, self.a)):
                    with self.assertRaises(ValueError):
                        self.invoke(*args)
                with patch.object(qcow, "volume", side_effect=OSError("offline")):
                    self.apply(self.a, self.b, "--recover")
            self.assertEqual(before, [digest(p) for p in (self.a, self.b)])
            self.assertEqual(set(self.root.iterdir()), {self.store, self.a, self.b})

    def test_receipt_disappears_during_install(self):
        before = digest(self.a)
        compare = qcow._compare

        def remove_receipt(original, candidate, row):
            compare(original, candidate, row)
            if candidate == self.a:
                next(self.store.glob("*/receipt.json")).unlink()

        with patch.object(qcow, "_compare", remove_receipt), self.assertRaises((OSError, ValueError)):
            self.apply(self.a)
        self.assertEqual(before, digest(self.a))

    def test_committed_recovery_refuses_damaged_archive_after_partial_release(self):
        unlink = Path.unlink

        def crash(path, *args, **kwargs):
            if path.name.startswith(".two.") and path.suffix == ".original":
                raise SystemExit()
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", crash), self.assertRaises(SystemExit):
            self.apply(self.a, self.b)
        remaining, = self.root.glob("*.original")
        receipt = next(self.store.glob("*/receipt.json"))
        saved = receipt.read_bytes()
        receipt.write_text("{}")
        with self.assertRaises(ValueError):
            self.apply(self.a, self.b, "--recover")
        self.assertTrue(remaining.exists())
        receipt.write_bytes(saved)
        self.apply(self.a, self.b, "--recover")
        self.assertFalse(remaining.exists())

    def test_crash_placing_secondary_marker(self):
        before = digest(self.a)
        journal = qcow._journal

        def crash(path, tx):
            if path.name.startswith(".two."):
                raise SystemExit()
            journal(path, tx)

        with patch.object(qcow, "_journal", crash), self.assertRaises(SystemExit):
            self.apply(self.a, self.b)
        self.apply(self.a, self.b, "--recover")
        self.assertEqual(before, digest(self.a))
        self.assertEqual(set(self.root.iterdir()), {self.store, self.a, self.b})

    def test_foreign_stage_and_hold(self):
        (self.root / ".pending").touch()
        with self.assertRaises(ValueError):
            self.apply(self.a)
        (self.root / ".pending").unlink()
        token = qcow.uuid.uuid4()
        _, existing = qcow._siblings(self.a, token.hex)
        existing.write_bytes(b"preexisting")
        with patch.object(qcow.uuid, "uuid4", return_value=token), self.assertRaises(FileExistsError):
            self.apply(self.a)
        self.assertEqual(existing.read_bytes(), b"preexisting")

    def test_deadline_after_conversion_keeps_original(self):
        before = digest(self.a)
        qemu = qcow._qemu
        expired = False

        def run(*args):
            nonlocal expired
            result = qemu(*args)
            if args[0] == "convert":
                expired = True
            return result

        with patch.object(qcow, "_qemu", run), \
                patch.object(qcow.transfer.time, "time", side_effect=lambda: 11 if expired else 1), \
                self.assertRaises(TimeoutError):
            self.apply(self.a, "--stop-at", 10)
        self.assertEqual(before, digest(self.a))
        self.assertEqual(set(self.root.iterdir()), {self.store, self.a, self.b})
