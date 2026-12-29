"""Exercise real disposable files, replacing only the NAS and host activity checks."""

import hashlib
import io
import json
import os
import secrets
import shutil
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import agent_cleanup
import queue_archive as nas
import queue_archive_io as transport
import queue_core
import recovery
import run_archive


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux mount and file identities")
class Archive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "private"
        self.queue = self.state / "queue" / "profile"
        self.mount = self.root / "share"
        self.target = self.mount / "private"
        self.key = self.root / "secret"
        self.key.write_text(secrets.token_hex(32) + "\n")
        self.key.chmod(0o600)
        self.other = self.root / "retained"
        self.runs = self.root / "runs"
        for p in (self.state, self.queue.parent, self.queue, self.target, self.other, self.runs):
            p.mkdir(parents=True, mode=0o700)
        self.config = {
            "mount": str(self.mount),
            "destination": str(self.target),
            "export": "server:/archive",
            "key_file": str(self.key),
            "independent_roots": [str(self.other)],
            "key_recovery_confirmed": {
                "key_id": hashlib.sha256(transport.private_key(self.key)).hexdigest(),
                "confirmed_at": 1234,
            },
        }
        self.profile = {key: [] for key in queue_core.LISTS}
        self.profile.update(
            _state=str(self.queue), generated_roots=[str(self.runs)], min_bytes=1, archive=self.config
        )
        self.source = self.runs / "build-0"
        for n in range(3):
            run = self.runs / f"build-{n}"
            (run / "nested").mkdir(parents=True)
            (run / "nested/build.zip").write_bytes(b"opaque packaged duplicate")
            (run / "result.log").write_bytes(b"private content")
            (run / ".archive-ready").touch()
            then = time.time_ns() - (15 - n) * 86400 * 10**9
            for p in [*run.rglob("*"), run]:
                os.utime(p, ns=(then, then))
        for hook in (
            patch.dict(os.environ, HOME=str(self.root)),
            patch.object(agent_cleanup, "STATE_DIR", self.state),
            patch.object(agent_cleanup, "protected_paths", return_value={self.state}),
            patch.object(agent_cleanup, "process_cwds", return_value=[]),
            patch.object(run_archive, "idle", return_value=True),
            patch.object(nas, "_share", return_value=["test-mount"]),
        ):
            hook.start()
            self.addCleanup(hook.stop)

    def scan(self):
        return [queue_core._finding("archive", item, self.profile) for item in nas.scan(self.profile)]

    def select(self, action):
        rows = self.scan()
        matches = [item for item in rows if item["action"] == action]
        self.assertEqual(len(matches), 1, rows)
        return matches[0]

    def archive(self):
        if not hasattr(Archive, "agent"):
            Archive.agent = False
            if Path("/usr/bin/gpg").is_file():
                try:
                    probe = self.root / "probe"
                    probe.write_bytes(b"data")
                    transport.crypt(secrets.token_hex(32).encode(), probe, self.root / "probe.gpg")
                except ValueError:
                    pass
                else:
                    Archive.agent = True
        if not Archive.agent:
            self.skipTest("GnuPG or its agent is unavailable for the isolated test home")
        return nas.apply(self.select("archive"), self.profile)

    def test_scan_is_read_only_and_obeys_retention_and_holds(self):
        row = self.select("archive")
        self.assertEqual(row["path"], str(self.source))
        self.assertEqual(row["bytes"], 0)
        self.assertIn("nested/build.zip", row["files"])
        self.assertFalse(list(self.target.iterdir()))
        self.assertFalse(list(self.queue.iterdir()))
        (self.source / ".active").touch()
        self.assertFalse(any(r["action"] for r in self.scan()))
        with self.assertRaises(ValueError):
            nas.apply(row, self.profile)

    def test_missing_or_untrusted_destination_and_keys_are_visible(self):
        self.key.chmod(0o644)
        self.assertEqual(self.scan()[0]["status"], "unknown")
        self.key.chmod(0o600)
        self.target.chmod(0o755)
        self.assertFalse(self.scan()[0]["action"])
        self.target.chmod(0o700)
        with patch.object(nas, "_share", side_effect=ValueError("unexpected export")):
            self.assertIn("export", self.scan()[0]["reason"])
        self.key.unlink()
        self.assertFalse(self.scan()[0]["action"])

    def test_offline_mount_or_insufficient_space(self):
        with patch.object(nas, "_share", side_effect=OSError("offline")):
            self.assertFalse(self.scan()[0]["action"])
        with patch.object(shutil, "disk_usage", return_value=shutil.disk_usage(self.root)._replace(free=0)):
            self.assertFalse(self.scan()[0]["action"])

    def test_real_encryption_and_restore_do_not_retire_or_overwrite(self):
        original = recovery.inventory(self.source, run=True)
        result = self.archive()
        self.assertEqual(original, recovery.inventory(self.source, run=True))
        (package,) = self.target.iterdir()
        self.assertNotIn(b"private content", package.read_bytes())
        receipt = Path(result["receipt"])
        self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)
        data = json.loads(receipt.read_bytes())
        self.assertEqual(data["files"], original[0])
        self.assertEqual(data["ciphertext_sha256"], run_archive.digest(package))
        self.assertEqual(data["status"], "verified")
        self.assertNotIn(self.key.read_text().strip(), receipt.read_text())
        self.assertFalse(any(r["action"] == "retire" for r in self.scan()))
        row = self.select("restore-archive")
        restored = Path(nas.apply(row, self.profile)["restored"])
        self.assertEqual(recovery.inventory(restored, run=True)[0], original[0])
        another = Path(nas.apply(self.select("restore-archive"), self.profile)["restored"])
        self.assertNotEqual(restored, another)
        self.assertTrue(restored.exists())

    def test_signature_and_manifest_alone_cannot_replace_staged_payload(self):
        # Inert generated files exercise inventory completeness without executing code.
        (self.source / "launcher.bin").write_bytes(b"fixture executable")
        (self.source / "package.json").write_text(
            '{"signature":"fixture","required":["launcher.bin","content.zip"]}'
        )
        payload = self.source / "content.zip"
        payload.write_bytes(b"staged data")
        digest, _ = nas.queue_disk._inventory(self.source)
        files, _ = nas._source(self.source, digest)
        copy = shutil.copytree(
            self.source, self.other / self.source.name, ignore=shutil.ignore_patterns("content.zip")
        )
        self.assertIsNone(nas._independent(self.config, self.source, files))
        shutil.copy2(payload, copy / payload.name)
        self.assertIsNotNone(nas._independent(self.config, self.source, files))

    def test_retire_needs_separate_current_independent_proof(self):
        copy = shutil.copytree(self.source, self.other / self.source.name)
        self.archive()
        row = self.select("retire")
        self.assertTrue(self.source.exists())
        (copy / "result.log").write_bytes(b"changed content")
        with self.assertRaises(ValueError):
            nas.apply(row, self.profile)
        self.assertTrue(self.source.exists())
        (copy / "result.log").write_bytes(b"private content")
        result = nas.apply(self.select("retire"), self.profile)
        self.assertIsNone(result["confirmed_freed_bytes"])
        self.assertFalse(self.source.exists())
        self.assertTrue(copy.exists())
        self.assertTrue(self.select("restore-archive"))

    def test_unsafe_directory_namespace_does_not_hide_legacy_restore(self):
        published = self.archive()
        invalid = self.queue / "directory_archives"
        invalid.symlink_to(self.other, target_is_directory=True)
        rows = self.scan()
        self.assertTrue(any(r["status"] == "unknown" and r["path"] == str(invalid) for r in rows))
        restore = nas.apply(self.select("restore-archive"), self.profile)
        self.assertEqual(restore["receipt"], published["receipt"])
        self.assertTrue(self.source.exists())

    def test_legacy_receipt_restore_without_key_recovery_confirmation(self):
        shutil.copytree(self.source, self.other / self.source.name)
        published = self.archive()
        proof = self.config.pop("key_recovery_confirmed")
        self.assertFalse(any(r["action"] == "retire" for r in self.scan()))
        receipt = nas.apply(self.select("restore-archive"), self.profile)
        self.assertEqual(receipt["receipt"], published["receipt"])
        self.assertEqual((Path(receipt["restored"]) / "result.log").read_bytes(), b"private content")
        self.assertTrue(self.source.exists())
        self.config["key_recovery_confirmed"] = proof
        historical = self.key.with_name("historical")
        self.key.rename(historical)
        self.key.write_text(secrets.token_hex(32))
        self.key.chmod(0o600)
        self.archive()
        self.assertFalse(any(r["action"] == "retire" for r in self.scan()))
        self.config["historical_key_file"] = str(historical)
        self.assertFalse(any(r["action"] in {"archive", "retire"} for r in self.scan()))
        recovered = nas.apply(self.select("restore-archive"), self.profile)
        self.assertEqual(recovered["receipt"], published["receipt"])

    def test_coordinator_credits_verified_retirement_once_on_source_volume(self):
        shutil.copytree(self.source, self.other / self.source.name)
        self.profile.update(_github=False, _remote=False, bases={})
        volume = str(self.source.stat().st_dev)
        # Storage counts payload allocations, excluding the empty .archive-ready marker.
        allocation = sum((self.source / name).stat().st_blocks * 512 for name in ("result.log", "nested/build.zip"))
        self.assertGreater(allocation, 0)
        before = queue_core._scan(self.queue, self.profile, {})
        self.assertFalse(before["partial"], before["sources"])
        self.assertEqual(before["totals"]["savings"], 0)
        self.archive()
        report = queue_core._scan(self.queue, self.profile, {})
        self.assertFalse(report["partial"], report["sources"])
        (row,) = [r for r in report["items"] if r["action"] == "retire"]
        self.assertEqual((row["bytes"], row["volume"], row["savings"]), (0, volume, allocation))
        self.assertIn("snapshots", row["uncertainty"])
        self.assertEqual(report["totals"]["savings"], allocation)
        self.assertEqual(
            report["totals"]["volumes"][volume],
            dict(bytes=before["totals"]["volumes"][volume]["bytes"], savings=allocation),
        )

    def test_package_or_key_substitution_blocks_retirement(self):
        shutil.copytree(self.source, self.other / self.source.name)
        self.archive()
        row = self.select("retire")
        secret = self.key.read_bytes()
        self.key.write_text(secrets.token_hex(32))
        with self.assertRaises(ValueError):
            nas.apply(row, self.profile)
        self.key.write_bytes(secret)
        (package,) = self.target.iterdir()
        package.write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            nas.apply(row, self.profile)
        self.assertTrue(self.source.exists())

    def test_receipt_substitution_has_no_authority(self):
        receipt = Path(self.archive()["receipt"])
        data = json.loads(receipt.read_bytes())
        data["source"] = str(self.other)
        receipt.write_text(json.dumps(data))
        rows = self.scan()
        self.assertFalse(any(r["action"] in {"retire", "restore-archive"} for r in rows))
        self.assertTrue(any(r["status"] == "unknown" for r in rows))

    def test_interrupted_upload_is_inspectable(self):
        with patch.object(nas, "_publish", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.archive()
        self.assertTrue(self.source.exists())
        self.assertTrue(any("incomplete" in r["reason"].lower() for r in self.scan()))

    def test_bad_tar_member_rejected_without_writing_outside_restore(self):
        payload = self.root / "package.tar"
        with tarfile.open(payload, "w") as stream:
            stream.addfile(tarfile.TarInfo("../escape"), io.BytesIO())
        with self.assertRaises(ValueError):
            nas._extract(payload, self.root / "restore", recovery.inventory(self.source, run=True)[0])
        self.assertFalse((self.root / "escape").exists())

    def test_mount_must_be_exact_without_nested_alias(self):
        valid = [42, "/", str(self.mount), "nfs4", self.config["export"]]
        for invalid in (
            [42, "/", str(self.mount), "nfs4", "server:/other"],
            [42, "/sub", str(self.mount), "nfs4", self.config["export"]],
            [42, "/", str(self.mount), "ext4", self.config["export"]],
            [42, "/", str(self.root), "nfs4", self.config["export"]],
        ):
            with patch.object(transport, "_mount", return_value=invalid), self.assertRaises(ValueError):
                transport.share(self.config, -1)
        with (
            patch.object(transport, "_mount", side_effect=[valid, [43, *valid[1:]]]),
            self.assertRaises(ValueError),
        ):
            transport.share(self.config, -1)
        with patch.object(transport, "_mount", return_value=valid):
            self.assertEqual(transport.share(self.config, -1), valid)

    def test_exclusive_publish_and_restore_collisions(self):
        original = self.target / "existing"
        original.write_bytes(b"keep this")
        with transport.directory(self.target) as fd, self.assertRaises(FileExistsError):
            transport.publish(fd, original.name, self.source / "result.log")
        self.assertEqual(original.read_bytes(), b"keep this")
        files, stamps = recovery.inventory(self.source, run=True)
        package = self.root / "package"
        transport.pack(self.source, package, files, stamps)
        with self.assertRaises(FileExistsError):
            transport.extract(package, self.other, files)
        self.assertFalse(list(self.other.iterdir()))

    def test_unavailable_host_and_redirected_destination(self):
        with patch.object(sys, "platform", "darwin"):
            self.assertEqual(self.scan()[0]["status"], "unknown")
        alias = self.mount / "alias"
        alias.symlink_to(self.target)
        self.config["destination"] = str(alias)
        self.assertFalse(self.scan()[0]["action"])

    def test_unsafe_independent_link_and_changed_source_after_verification(self):
        alias = self.other / self.source.name
        alias.symlink_to(self.source)
        self.archive()
        self.assertFalse(any(item["action"] == "retire" for item in self.scan()))
        alias.unlink()
        shutil.copytree(self.source, alias)
        row = self.select("retire")
        verify = nas._verify

        def add_hold(*args):
            verify(*args)
            (self.source / ".keep").touch()

        with patch.object(nas, "_verify", side_effect=add_hold), self.assertRaises(ValueError):
            nas.apply(row, self.profile)
        self.assertTrue((self.source / "result.log").exists())

    def test_verify_rejects_corrupt_bytes_even_with_matching_file_stat(self):
        shutil.copytree(self.source, self.other / self.source.name)
        self.archive()
        row = self.select("retire")
        remote = transport.remote

        def corrupt(fd, name, stamp, output=None):
            remote(fd, name, stamp, output)
            if output:
                output.write_bytes(b"tampered")

        with (
            patch.object(transport, "remote", side_effect=corrupt),
            self.assertRaisesRegex(ValueError, "checksum"),
        ):
            nas.apply(row, self.profile)
        self.assertTrue(self.source.exists())

    def test_archive_refuses_preexisting_staging_inside_a_generated_tree(self):
        self.profile["generated_roots"].append(str(self.state))
        self.assertFalse(self.scan()[0]["action"])

    def test_oversize_run_is_refused_before_hashing(self):
        payload = self.source / "nested/build.zip"
        before = payload.stat().st_mtime_ns
        with payload.open("ab") as stream:
            stream.truncate(nas.LIMIT + 1)
        os.utime(payload, ns=(before, before))
        with patch.object(nas.queue_disk, "_digest", side_effect=AssertionError("unbounded read")):
            self.assertFalse(self.scan()[0]["action"])

    def test_independent_lost_after_source_revalidation(self):
        copy = shutil.copytree(self.source, self.other / self.source.name)
        self.archive()
        row = self.select("retire")
        check = nas._fresh

        def lose_copy(*args):
            result = check(*args)
            (copy / "result.log").unlink()
            return result

        with patch.object(nas, "_fresh", side_effect=lose_copy), self.assertRaises((OSError, ValueError)):
            nas.apply(row, self.profile)
        self.assertTrue((self.source / "result.log").exists())

    def test_scan_skips_unchanged_content_and_retains_inventory(self):
        with patch.object(nas.queue_disk, "_digest", side_effect=AssertionError("content read")):
            self.assertEqual(self.select("archive")["files"]["result.log"]["size"], 15)

    def test_long_queue_path_does_not_exceed_agent_socket_limit(self):
        self.queue = self.queue / ("nested-" * 20)
        self.queue.mkdir(mode=0o700)
        self.profile["_state"] = str(self.queue)
        self.assertTrue(Path(self.archive()["receipt"]).exists())

    def test_key_loss_during_final_independent_scan_blocks_retirement(self):
        retained = shutil.copytree(self.source, self.other / self.source.name)
        self.archive()
        item = self.select("retire")
        inventory = nas.queue_disk._inventory
        fresh = nas._fresh
        validated = False

        def finish_source(*args):
            nonlocal validated
            result = fresh(*args)
            validated = True
            return result

        def lose_key(path):
            result = inventory(path)
            if validated and path == retained:
                self.key.unlink()
            return result

        with (
            patch.object(nas, "_fresh", side_effect=finish_source),
            patch.object(nas.queue_disk, "_inventory", side_effect=lose_key),
            self.assertRaises((OSError, ValueError)),
        ):
            nas.apply(item, self.profile)
        self.assertFalse(self.key.exists())
        self.assertTrue((self.source / "result.log").exists())

    def test_same_size_replacement_before_pack_never_published(self):
        pack = transport.pack

        def replace(*args):
            replacement = self.root / "replacement"
            replacement.write_bytes(b"changed content")
            replacement.replace(self.source / "result.log")
            return pack(*args)

        with patch.object(transport, "pack", side_effect=replace), self.assertRaises(ValueError):
            self.archive()
        self.assertFalse(list(self.target.iterdir()))

    def test_manifest_digest_mismatch_never_published(self):
        with patch.object(nas.queue_disk, "_digest", return_value="0" * 64), self.assertRaises(ValueError):
            self.archive()
        self.assertFalse(list(self.target.iterdir()))

    def test_hold_after_pack_blocks_publication(self):
        pack = transport.pack

        def pin(*args):
            pack(*args)
            (self.source / ".keep").touch()

        with patch.object(transport, "pack", side_effect=pin), self.assertRaises(ValueError):
            self.archive()
        self.assertFalse(list(self.target.iterdir()))

    def test_dash_prefixed_filename_restores_below_root(self):
        (self.source / "result.log").rename(self.source / "-result.log")
        files, stamps = recovery.inventory(self.source, run=True)
        package = self.root / "package"
        target = self.root / "restored"
        transport.pack(self.source, package, files, stamps)
        with tarfile.open(package) as tar:
            self.assertEqual(tar.next().name, ".")
        transport.extract(package, target, files)
        self.assertEqual((target / "-result.log").read_bytes(), b"private content")
