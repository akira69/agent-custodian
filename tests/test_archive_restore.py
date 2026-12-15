import json
import os
import shutil
import tarfile
import time
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_run_archive import ArchiveFixture, archive, cleanup, recovery


class RestoreTest(ArchiveFixture):
    def setUp(self):
        super().setUp()
        self.third_run()
        self.target = self.root.parent / "restored"
        self.records = self.state / "recovery"
        mount = patch.object(archive, "volume", return_value=("mount", -1, 12))
        self.volume = mount.start()
        self.addCleanup(mount.stop)

    def cli(self, *args, reject=False):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            argv = list(map(str, args))
            if reject:
                with self.assertRaises(SystemExit) as caught:
                    cleanup.main(argv)
                self.assertEqual(caught.exception.code, 2)
            else:
                self.assertEqual(cleanup.main(argv), 0)
        return output.getvalue()

    def archived(self):
        self.assertEqual(self.move(), 0)
        row, = json.loads(self.cli("history", "--kind", "run", "--json"))["items"]
        self.assertEqual(row["state"], "archived")
        return row["id"]

    def test_verified_run_round_trip_and_replaced_mount(self):
        folder = self.old / "café"
        folder.mkdir()
        (folder / "empty").mkdir()
        (folder / "λ").write_bytes(bytes(range(256)))
        past = time.time() - 12 * 86400
        for path in [*folder.iterdir(), folder, self.old]:
            os.utime(path, (past, past))

        def inventory(root):
            return {p.relative_to(root): None if p.is_dir() else p.read_bytes() for p in root.rglob("*")}

        original_inventory = inventory(self.old)
        key = self.archived()
        self.assertFalse(self.old.exists())
        self.cli("verify", key)
        self.cli("restore", key, reject=True)
        self.cli("restore", key, "--to", self.target)
        self.assertFalse(self.target.exists())
        self.cli("restore", key, "--to", self.target, "--apply")
        restored_inventory = inventory(self.target)
        self.cli("restore", key, "--to", self.target, "--apply", reject=True)
        self.volume.return_value = ("mount", -2, 12)
        self.cli("verify", key, reject=True)
        self.cli("restore", key, "--to", self.old, "--apply", reject=True)
        self.assertFalse(self.old.exists())
        shutil.copytree(self.target, self.old)
        for path in [*self.old.rglob("*"), self.old]:
            os.utime(path, (past, past))

        def swap(run):
            if len(list(self.dest.glob("*/receipt.json"))) > 1:
                self.volume.return_value = ("mount", -3, 12)
            return True

        with patch.object(archive, "idle", side_effect=swap):
            archive.command(self.opts)
        self.assertEqual(self.volume.return_value[1], -3)
        removed_after_swap = len(original_inventory) - len(inventory(self.old))
        escaped_files = list(self.root.parent.rglob("escaped"))
        self.assertEqual((restored_inventory, removed_after_swap, escaped_files), (original_inventory, 0, []))

    def test_receipts_are_preview_only_even_with_independent_hash(self):
        entries = archive.inspect_runs(self.root)[self.old]
        package, expected = archive.store(self.old, entries, self.dest, self.volume.return_value)
        receipt = package.with_name("receipt.json")
        args = ("history", "--import-receipt", receipt)
        self.cli(*args)
        self.assertFalse(self.state.exists())
        receipt.write_text(json.dumps({"source": str(self.target), "archive": "../other", "sha256": expected}))
        self.assertIn("legacy", self.cli(*args).lower())
        self.cli(*args, "--apply", reject=True)
        self.cli(*args, "--sha256", "0" * 64, "--apply", reject=True)
        self.assertFalse(self.state.exists())
        self.cli(*args, "--sha256", expected, "--apply", reject=True)
        self.assertFalse(self.state.exists())
        with self.assertRaises(ValueError):
            archive.read_package(package, self.target)
        self.assertFalse(self.target.exists())

    def test_old_import_cannot_restore_even_after_retry(self):
        key = self.archived()
        local = recovery.load_record(self.records, key)
        for state in ("indexed", "needs-review", "restored", "archived"):
            record = recovery._index_run(self.records, "old", local["files"], local["package"], state)
            with patch.object(recovery, "_package", side_effect=AssertionError):
                self.cli("restore", record["id"], "--to", self.target, "--apply", reject=True)
                with self.assertRaises(ValueError):
                    recovery.restore_run(record, self.target, apply=True, root=self.records, recheck=lambda: None)
            self.assertFalse(self.target.exists())

    def test_foreign_and_late_shared_restore_refused(self):
        key = self.archived()
        record = recovery.load_record(self.records, key)
        foreign = dict(record, host_id="a" * 32)
        with self.assertRaises(ValueError):
            recovery.restore_run(foreign, self.target, apply=True, root=self.records, recheck=lambda: None)

        def configure():
            policy = {"studio": {"runs": {"batch": str(self.old)}, "exclusive": True}}
            (self.state / "inventory.json").write_text(json.dumps(policy))

        with self.assertRaises(ValueError):
            recovery.restore_run(record, self.target, apply=True, root=self.records, recheck=configure)
        self.assertFalse(self.target.exists())
        self.assertEqual(recovery.load_record(self.records, key), record)

    def assert_late_change_refused(self, change):
        key = self.archived()
        manifest = self.records / key / "manifest.json"
        before = manifest.read_bytes()
        record = recovery.load_record(self.records, key)
        receipt = Path(record["package"]["receipt"])
        with self.assertRaises(ValueError):
            recovery.restore_run(record, self.target, apply=True, root=self.records, recheck=lambda: change(receipt))
        self.assertFalse(self.target.exists())
        self.assertEqual(manifest.read_bytes(), before)

    def test_shared_restore_ancestors_before_and_after_callback(self):
        key = self.archived()
        manifest = self.records / key / "manifest.json"
        before = manifest.read_bytes()
        for configured in (True, False):
            with self.subTest(configured=configured):
                parent = self.root.parent / ("configured" if configured else "marked")
                target = parent / "nested" / "output"
                target.parent.mkdir(parents=True)
                policy = self.state / "inventory.json"

                def protect(configured=configured, parent=parent, policy=policy):
                    if configured:
                        shared = {"runs": {"batch": str(parent)}, "exclusive": True}
                        policy.write_text(json.dumps({"studio": shared}))
                    else:
                        (parent / ".shared").touch()

                for callback in (protect, lambda: None):
                    record = recovery.load_record(self.records, key)
                    with self.assertRaises(ValueError):
                        recovery.restore_run(record, target, apply=True, root=self.records, recheck=callback)
                    self.assertFalse(target.exists())
                    self.assertEqual(manifest.read_bytes(), before)
                self.cli("restore", key, "--to", target, "--apply", reject=True)
                self.assertFalse(target.exists())
                self.assertEqual(manifest.read_bytes(), before)
                policy.unlink(missing_ok=True)

    def test_policy_leaf_redirected_to_restore_ancestor(self):
        key = self.archived()
        manifest = self.records / key / "manifest.json"
        before = manifest.read_bytes()
        parent = self.root.parent / "protected"
        target = parent / "nested" / "output"
        target.parent.mkdir(parents=True)
        link = self.root.parent / "different"
        policy = {"studio": {"runs": {"batch": str(link)}, "exclusive": True}}
        (self.state / "inventory.json").write_text(json.dumps(policy))
        row = recovery.load_record(self.records, key)
        with self.assertRaises(ValueError):
            recovery.restore_run(row, target, apply=True, root=self.records,
                                 recheck=lambda: self.directory_alias(link, parent))
        self.assertTrue(link.samefile(parent))
        self.cli("restore", key, "--to", target, "--apply", reject=True)
        self.assertFalse(target.exists())
        self.assertEqual(manifest.read_bytes(), before)

    def test_distinct_local_policy_sibling_round_trip(self):
        sibling = self.root / "different"
        sibling.mkdir()
        recovery.host_id(self.state, create=True)
        policy = {"studio": {"runs": {"batch": str(sibling)}, "exclusive": True}}
        (self.state / "inventory.json").write_text(json.dumps(policy))
        key = self.archived()
        self.cli("restore", key, "--to", self.target, "--apply")
        self.assertEqual((self.target / "log.txt").read_bytes(), b"hello")
        self.assertEqual(list(sibling.iterdir()), [])

    def test_absent_windows_policy_alias_refuses_before_any_write(self):
        import inventory

        key = self.archived()
        manifest = self.records / key / "manifest.json"
        before = manifest.read_bytes()
        config = self.state / "inventory.json"
        target = self.root / "LongReservedBatch"
        # Exercise the Windows lookup on every host. Native 8.3 assignment is tested separately.
        with patch.object(inventory, "os", SimpleNamespace(name="nt", path=os.path)):
            for alias in ("LONGRE~1", "LO1234~2", "LongReservedBatch", "LÖNG~1"):
                policy = {"studio": {"runs": {"batch": str(self.root / alias)}, "exclusive": True}}
                config.write_text(json.dumps(policy))
                for destination in (target, target / "child"):
                    for apply in (False, True):
                        with self.subTest(alias=alias, destination=destination, apply=apply):
                            flags = ["--apply"] if apply else []
                            with patch.object(recovery, "claim", side_effect=AssertionError("claim written")), \
                                    patch.object(recovery, "verify_run", side_effect=AssertionError("package read")):
                                self.cli("restore", key, "--to", destination, *flags, reject=True)
                                record = recovery.load_record(self.records, key)
                                with self.assertRaises((ValueError, OSError)):
                                    recovery.restore_run(record, destination, apply=apply, root=self.records,
                                                         recheck=lambda: None)
                            self.assertFalse(target.exists())
                            self.assertEqual(manifest.read_bytes(), before)
                            self.assertEqual(json.loads(config.read_bytes()), policy)

    def test_absent_windows_alias_unrelated_restore_and_late_change(self):
        import inventory

        key = self.archived()
        manifest = self.records / key / "manifest.json"
        before = manifest.read_bytes()
        config = self.state / "inventory.json"

        def reserve(name):
            policy = {"studio": {"runs": {"batch": str(self.root / name)}, "exclusive": True}}
            config.write_text(json.dumps(policy))

        reserve("LONGRE~1")
        target = self.root / "SeparateLocalRun"
        with patch.object(inventory, "os", SimpleNamespace(name="nt", path=os.path)):
            self.cli("restore", key, "--to", target)
            self.assertFalse(target.exists())
            self.assertEqual(manifest.read_bytes(), before)
            record = recovery.load_record(self.records, key)
            with self.assertRaises(ValueError):
                recovery.restore_run(record, target, apply=True, root=self.records,
                                     recheck=lambda: reserve("SEPARA~1"))
            self.assertFalse(target.exists())
            self.assertEqual(manifest.read_bytes(), before)
            reserve("LONGRE~1")
            self.cli("restore", key, "--to", target, "--apply")
            self.assertEqual((target / "log.txt").read_bytes(), b"hello")
            self.assertEqual(recovery.load_record(self.records, key)["state"], "restored")

    def test_absent_windows_alias_of_restore_ancestor(self):
        import inventory

        key = self.archived()
        manifest = self.records / key / "manifest.json"
        before = manifest.read_bytes()
        parent = self.root / "LongReservedBatch"
        parent.mkdir()
        target = parent / "nested"
        policy = {"studio": {"runs": {"batch": str(self.root / "L~9")}, "exclusive": True}}
        (self.state / "inventory.json").write_text(json.dumps(policy))
        with patch.object(inventory, "os", SimpleNamespace(name="nt", path=os.path)):
            for apply in (False, True):
                flags = ["--apply"] if apply else []
                self.cli("restore", key, "--to", target, *flags, reject=True)
                with self.assertRaises(ValueError):
                    recovery.restore_run(recovery.load_record(self.records, key), target, apply=apply,
                                         root=self.records, recheck=lambda: None)
                self.assertFalse(target.exists())
                self.assertEqual(manifest.read_bytes(), before)

    def test_busy_then_idle_local_restore(self):
        payload = self.old / "log.txt"
        with payload.open("rb") as stream:
            self.assertEqual(self.move(lambda _: False), 0)
            self.assertEqual(stream.read(), b"hello")
            self.assertTrue(payload.exists())
            self.assertEqual(list(self.dest.iterdir()), [])
        key = self.archived()
        self.cli("restore", key, "--to", self.old, "--apply")
        self.assertEqual(payload.read_bytes(), b"hello")

    def test_late_receipt_change(self):
        self.assert_late_change_refused(lambda receipt: receipt.write_bytes(receipt.read_bytes() + b" "))

    def test_late_package_change(self):
        self.assert_late_change_refused(lambda receipt: receipt.with_name(archive.PACKAGE).write_bytes(b"changed"))

    def test_late_volume_change(self):
        def replace_volume(_):
            self.volume.return_value = ("mount", -2, 12)

        self.assert_late_change_refused(replace_volume)

    def test_preexisting_shared_archive_without_current_marker_or_policy(self):
        # Construct the old on-disk format independently of the guarded archive writer.
        folder = self.dest / "historic"
        folder.mkdir()
        payload = folder / archive.PACKAGE
        with tarfile.open(payload, "w:gz") as data:
            data.add(self.old, arcname="old")
            data.addfile(tarfile.TarInfo("old/.shared"))
        name, files = archive.read_package(payload)
        receipt = folder / "receipt.json"
        receipt.write_text(json.dumps(archive.receipt_for(name, files, archive.digest(payload))))
        _, package = recovery._package(receipt)
        args = ("history", "--import-receipt", receipt, "--sha256", package["sha256"], "--apply")
        self.cli(*args, reject=True)
        self.assertFalse(self.records.exists())
        row = recovery._index_run(self.records, self.old, files, package, "archived")
        manifest = self.records / row["id"] / "manifest.json"
        before = manifest.read_bytes()
        self.cli("restore", row["id"], "--to", self.target, "--apply", reject=True)
        with self.assertRaises(ValueError):
            recovery.restore_run(row, self.target, apply=True, root=self.records, recheck=lambda: None)
        self.assertFalse(self.target.exists())
        self.assertEqual(manifest.read_bytes(), before)

    def test_corrupt_pair_and_interrupted_publication(self):
        with patch.object(recovery, "write_record", side_effect=OSError("full")):
            self.assertEqual(self.move(), 1)
        self.assertTrue(self.old.exists())
        key = self.archived()
        package = recovery.load_record(self.records, key)["package"]
        receipt = Path(package["receipt"])
        payload = receipt.with_name("run.tar.gz")
        payload.write_bytes(b"broken")
        receipt.write_text(json.dumps({**json.loads(receipt.read_bytes()), "sha256": archive.digest(payload)}))
        self.cli("verify", key, reject=True)
        self.cli("restore", key, "--to", self.target, "--apply", reject=True)
        self.assertFalse(self.target.exists())

    def test_workspace_reopened_during_final_digest(self):
        digest = archive.digest

        def activate(path):
            if path.name == archive.PACKAGE and self.records.exists():
                self.activate_workspace()
            return digest(path)

        with patch.object(archive, "digest", side_effect=activate):
            self.assertEqual(self.move(), 0)
        self.assertTrue(self.old.exists())
        row, = recovery.find_records(self.records, {})
        self.assertEqual(row["state"], "needs-review")

    def test_interrupted_transfer_never_removes_source(self):
        with patch.object(archive.shutil, "copyfileobj", side_effect=OSError("offline")):
            self.assertEqual(self.move(), 1)
        self.assertTrue(self.old.exists())
        self.assertFalse(list(self.dest.glob("*/receipt.json")))
        self.assertFalse(recovery.find_records(self.records, {}))

    def test_linked_parent_swap_during_preview(self):
        key = self.archived()
        parent = self.root.parent / "parent"
        parent.mkdir()
        outside = self.root.parent / "outside"
        outside.mkdir()
        original = recovery.verify_run

        def swap(*args, **kwargs):
            result = original(*args, **kwargs)
            parent.rmdir()
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(outside), str(parent))
            else:
                parent.symlink_to(outside)
            return result

        with patch.object(recovery, "verify_run", side_effect=swap):
            self.cli("restore", key, "--to", parent / "escaped", "--apply", reject=True)
        self.assertFalse(list(outside.iterdir()))

    def test_reject_sparse_map_before_parsing_it(self):
        package = self.dest / "run.tar.gz"
        with tarfile.open(package, "w:gz") as data:
            item = tarfile.TarInfo("old/sparse")
            item.pax_headers = {"GNU.sparse.major": "1", "GNU.sparse.minor": "0"}
            data.addfile(item)
        with self.assertRaisesRegex(ValueError, "sparse"):
            archive.read_package(package)

    def test_untrusted_tar_and_limits(self):
        package = self.dest / "run.tar.gz"
        for name, kind in [("../escaped", tarfile.REGTYPE), ("a", tarfile.REGTYPE), ("A", tarfile.REGTYPE),
                           ("x", tarfile.SYMTYPE), ("x", tarfile.LNKTYPE), ("x", tarfile.CHRTYPE),
                           ("x", tarfile.FIFOTYPE), ("CON.txt", tarfile.REGTYPE),
                           ("C:escaped", tarfile.REGTYPE), ("..\\escaped", tarfile.REGTYPE)]:
            with self.subTest(name=name, kind=kind):
                with tarfile.open(package, "w:gz") as data:
                    parent = tarfile.TarInfo("old")
                    parent.type = tarfile.DIRTYPE
                    data.addfile(parent)
                    data.addfile(tarfile.TarInfo("old/.archive-ready"))
                    data.addfile(tarfile.TarInfo("old/a"))
                    item = tarfile.TarInfo("old/" + name)
                    item.type = kind
                    item.linkname = "../escaped"
                    data.addfile(item, BytesIO())
                with self.assertRaises(ValueError):
                    archive.read_package(package)
        self.assertFalse(list(self.root.parent.rglob("escaped")))
        key = self.archived()
        for limit in ("MAX_BYTES", "MAX_MEMBERS"):
            with patch.object(archive, limit, 1):
                self.cli("restore", key, "--to", self.target, "--apply", reject=True)
                self.assertFalse(self.target.exists())
