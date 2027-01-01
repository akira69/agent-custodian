"""Recovery drills using disposable releases and real isolated GnuPG."""

import hashlib
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import directory_evidence
import queue_archive as nas
import queue_archive_io as transport
import queue_core


class Fixture:
    def __init__(self, parent, target, mount, export):
        self.parent = parent
        self.target = target
        self.state = parent / "state"
        self.restores = parent / "restores"
        self.restores.mkdir(mode=0o700)
        self.profile = parent / "profile.json"
        self.key = parent / "key"
        self.key.write_text(secrets.token_hex(32))
        self.key.chmod(0o600)
        self.config = dict(version=1, archive=dict(mount=str(mount), destination=str(target),
                                                   export=export, key_file=str(self.key)),
                           directory_archives=[])

    def save(self):
        queue_core._write(self.profile, self.config)

    def release(self, n, kind="release"):
        source = self.parent / f"release-{n}"
        (source / "bin").mkdir(parents=True)
        (source / "venv").mkdir()
        python = source / "bin/python"
        python.write_text(f"synthetic runtime {n}\n")
        python.chmod(0o755)
        os.link(python, source / "bin/python3")
        (source / "venv/python").symlink_to(python)
        self.config["directory_archives"].append(dict(path=str(source), kind=kind))
        self.save()
        return source

    def run(self, operation, **kwargs):
        return queue_core.run(SimpleNamespace(profile=self.profile, github=False, remote=False,
                                              operation=operation, **kwargs), self.state)

    def rows(self, action):
        return [r for r in self.run("scan")["items"] if r["action"] == action]

    def preview(self, action, rows, **kwargs):
        return self.run("preview", ids=[r["id"] for r in rows], action=action, **kwargs)

    def apply(self, preview):
        return self.run("apply", ids=[r["id"] for r in preview["items"]],
                        action=preview["action"], approve=preview["digest"])

    def publish(self, rows=None):
        selected = self.rows("archive-directory") if rows is None else rows
        result = self.apply(self.preview("archive-directory", selected))
        if result["failed"]:
            raise AssertionError(result)
        return [entry["result"] for entry in result["results"].values()]

    def restore_preview(self, source, destination, portable=False):
        rows = [r for r in self.rows("restore-directory") if r["path"] == str(source)]
        return self.preview("restore-directory", rows, destination=[destination], portable=portable)

    def restore(self, source, name, portable=False):
        destination = self.restores / name
        result = self.apply(self.restore_preview(source, destination, portable))
        if result["failed"]:
            raise AssertionError(result)
        return destination, result


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux descriptor and mount identities")
class DirectoryArchive(unittest.TestCase):
    def fixture(self, *, real=False):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        parent = Path(temporary.name).resolve()
        if real:
            mount = Path(os.environ["CUSTODIAN_TEST_NFS_MOUNT"]).resolve(strict=True)
            if not str(mount).startswith("/mnt/") or mount == Path("/mnt/Bulk-Data"):
                self.fail("Use a disposable NFS mount under /mnt")
            with transport.directory(mount) as fd:
                _, root, mount_point, kind, export = transport._mount(fd)
            if root != "/" or mount_point != str(mount) or kind not in {"nfs", "nfs4"}:
                self.fail("Expected an actual disposable NFS export root")
            share = tempfile.TemporaryDirectory(prefix="custodian-drill-", dir=mount)
            self.addCleanup(share.cleanup)
            context = nullcontext()
            target = Path(share.name)
        else:
            mount = parent / "share"
            target = mount / "target"
            target.mkdir(mode=0o700, parents=True)
            activity = patch.object(directory_evidence, "review_idle", return_value=True)
            activity.start()
            self.addCleanup(activity.stop)
            export = "fixture:/disposable"
            context = patch.object(nas, "_share", return_value=[101, "/", str(mount), "nfs4", export])
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return Fixture(parent, target, mount, export)

    def test_source_offline_round_trip(self):
        f = self.fixture()
        source = f.release(0)
        external = f.parent / "external"
        os.link(source / "bin/python", external)
        (result,) = f.publish()
        self.assertEqual(result["status"], "verified")
        self.assertFalse(result["local_retirement_eligible"])
        self.assertTrue(source.exists())
        exact, _ = f.restore(source, "exact")
        self.assertEqual(os.readlink(exact / "venv/python"), str(source / "bin/python"))
        source.rename(f.parent / "offline")
        portable, receipt = f.restore(source, "portable", portable=True)
        self.assertFalse(source.exists())
        self.assertEqual((portable / "venv/python").read_text(), external.read_text())
        self.assertEqual(os.readlink(portable / "venv/python"), "../bin/python")
        self.assertTrue((portable / "bin/python").samefile(portable / "bin/python3"))
        self.assertFalse((portable / "bin/python").samefile(external))
        self.assertEqual((portable / "bin/python").stat().st_mode & 0o777, 0o755)
        self.assertEqual(receipt["confirmed_reclaimed"], 0)
        self.assertEqual({p.name for p in f.restores.iterdir()}, {"exact", "portable"})

    def test_restore_coverage_requires_source_bound_portable_drill(self):
        f = self.fixture()
        source = f.release(0)
        peer = f.release(1)
        (peer / "bin/python").write_bytes((source / "bin/python").read_bytes())
        self.assertFalse(f.rows("archive-directory")[0]["retirement_eligible"])
        f.publish()
        peer.rename(f.parent / "peer-offline")

        def coverage():
            item = next(r for r in f.rows("restore-directory") if r["path"] == str(source))
            proof = item["restore_coverage"]
            self.assertEqual(item["independent_recovery"] == "verified", proof["independent"])
            return proof

        self.assertEqual(coverage()["state"], "catalog_match")
        f.restore(source, "exact")
        self.assertFalse(coverage()["independent"])
        f.restore(source, "portable", portable=True)
        self.assertTrue(coverage()["independent"])
        self.assertIsNotNone(coverage()["verified_at"])
        (source / "bin/python").write_text("different source")
        self.assertEqual(coverage()["state"], "stale")

    def test_displaced_restore_stage_preserves_replacement(self):
        import directory_archive

        f = self.fixture()
        source = f.release(0)
        f.publish()
        destination = f.restores / "destination"
        plan = f.restore_preview(source, destination)
        compare = directory_archive._compare
        replacement = []

        def replace_stage(payload, root, *args, **kwargs):
            result = compare(payload, root, *args, **kwargs)
            stage = root.parent
            stage.rename(f.restores / "displaced")
            stage.mkdir(mode=0o700)
            marker = stage / "sentinel"
            marker.write_text("unrelated data")
            replacement.append(marker)
            return result

        with patch.object(directory_archive, "_compare", side_effect=replace_stage):
            result = f.apply(plan)
        self.assertTrue(result["failed"])
        self.assertEqual(result["states"], ["uncertain"])
        self.assertFalse(destination.exists())
        self.assertEqual(replacement[0].read_text(), "unrelated data")
        self.assertTrue((f.restores / "displaced" / source.name / "bin/python").is_file())

    def test_portable_root_links_with_boundary_separators(self):
        f = self.fixture()
        source = f.release(0)
        (source / "root-link").symlink_to(str(source) + "/")
        (source / "file-link").symlink_to(str(source) + "//bin//python")
        f.publish()
        exact, _ = f.restore(source, "exact")
        self.assertEqual(os.readlink(exact / "root-link"), str(source) + "/")
        self.assertEqual(os.readlink(exact / "file-link"), str(source) + "//bin//python")
        source.rename(f.parent / "offline")
        restored, _ = f.restore(source, "separator-links", portable=True)
        self.assertTrue((restored / "root-link").samefile(restored))
        self.assertEqual(os.readlink(restored / "file-link"), "bin//python")
        self.assertEqual((restored / "file-link").read_text(), "synthetic runtime 0\n")

    def test_existing_destination(self):
        f = self.fixture()
        source = f.release(0)
        f.publish()
        destination = f.restores / "existing"
        destination.write_text("keep")
        with self.assertRaises(ValueError):
            f.restore_preview(source, destination)
        self.assertEqual(destination.read_text(), "keep")

    def test_tampered_catalog(self):
        f = self.fixture()
        source = f.release(0)
        (receipt,) = f.publish()
        catalog = Path(receipt["catalog"])
        catalog.write_bytes(catalog.read_bytes() + b" ")
        self.assertFalse(f.rows("restore-directory"))
        self.assertTrue(source.exists())

    def test_ciphertext_digest_mismatch_during_readback(self):
        f = self.fixture()
        source = f.release(0)
        f.publish()
        destination = f.restores / "tampered"
        plan = f.restore_preview(source, destination)
        read_remote = transport.remote

        def tamper(fd, name, stamp, output=None):
            read_remote(fd, name, stamp, output)
            if output is not None:
                content = output.read_bytes()
                output.write_bytes(bytes([content[0] ^ 1]) + content[1:])

        with patch.object(transport, "remote", side_effect=tamper):
            result = f.apply(plan)
        self.assertTrue(result["failed"])
        self.assertEqual(result["states"], ["uncertain"])
        self.assertFalse(destination.exists())
        self.assertTrue(source.exists())

    def test_shared_symlink_with_incompatible_relocation_stays_held(self):
        f = self.fixture()
        source = f.release(0)
        (source / "venv/deeper").mkdir()
        os.link(source / "venv/python", source / "venv/deeper/python", follow_symlinks=False)
        report = f.run("scan")
        (blocked,) = [item for item in report["items"] if item["kind"] == "archive-directory"]
        self.assertEqual(blocked["status"], "unknown")
        self.assertIn("hard-link group", blocked["reason"])
        self.assertFalse(list(f.target.iterdir()))

    def test_share_replaced(self):
        f = self.fixture()
        source = f.release(0)
        plan = f.preview("archive-directory", f.rows("archive-directory"))
        f.target.rename(f.target.with_name("old"))
        f.target.mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            f.apply(plan)
        self.assertTrue(source.exists())
        self.assertFalse(list(f.target.iterdir()))

    def test_final_inventory_catches_same_size_source_drift_during_profile_revalidation(self):
        f = self.fixture()
        source = f.release(0)
        original = source / "bin/python"
        selected = f.preview("archive-directory", f.rows("archive-directory"))
        apply, stamp = nas.apply, directory_evidence._stamp
        info = original.stat()
        sealed = stamp(info)
        changed = False

        def apply_with_late_write(item, profile):
            progress, revalidate = profile["_archive_progress"], profile["_revalidate"]
            phase = None

            def remember_phase(**fields):
                nonlocal phase
                phase = fields.get("phase", phase)
                progress(**fields)

            def revalidate_with_source_write():
                nonlocal changed
                revalidate()
                if phase == "directory-readback" and not changed:
                    before = original.read_bytes()
                    after = before.replace(b"0", b"1")
                    self.assertNotEqual(before, after)
                    self.assertEqual(len(before), len(after))
                    original.write_bytes(after)
                    os.utime(original, ns=(info.st_atime_ns, info.st_mtime_ns))
                    changed = True

            return apply(item, dict(profile, _archive_progress=remember_phase, _revalidate=revalidate_with_source_write))

        def coarse_timestamp(member):
            actual = stamp(member)
            if changed and (member.st_dev, member.st_ino) == (info.st_dev, info.st_ino):
                actual[1] = sealed[1]
            return actual

        with (patch.object(nas, "apply", side_effect=apply_with_late_write),
              patch.object(directory_evidence, "_stamp", side_effect=coarse_timestamp)):
            result = f.apply(selected)
        self.assertTrue(changed)
        self.assertTrue(result["failed"])
        self.assertEqual(result["states"], ["uncertain"])
        self.assertFalse(f.rows("restore-directory"))
        self.assertEqual(original.read_bytes(), b"synthetic runtime 1\n")

    def test_expiry_during_final_inventory_holds_receipt(self):
        import directory_archive

        f = self.fixture()
        source = f.release(0)
        selected = f.preview("archive-directory", f.rows("archive-directory"))
        catalog, collect = directory_archive._catalog, directory_evidence.inventory
        reached_final_validation = False

        def capture_catalog_check(*args, **kwargs):
            nonlocal reached_final_validation
            result = catalog(*args, **kwargs)
            reached_final_validation = True
            return result

        def advance_after_final_inventory(root, *args, **kwargs):
            result = collect(root, *args, **kwargs)
            if root == source and reached_final_validation:
                clock.return_value = selected["expires"] + 1
            return result

        with (patch.object(directory_archive.time, "time", return_value=selected["created"]) as clock,
              patch.object(directory_archive, "_catalog", side_effect=capture_catalog_check),
              patch.object(directory_evidence, "inventory", side_effect=advance_after_final_inventory)):
            result = f.apply(selected)
        self.assertTrue(reached_final_validation)
        self.assertTrue(result["failed"])
        self.assertFalse(f.rows("restore-directory"))
        self.assertTrue(source.exists())

    def test_changed_original_and_interrupted_publication(self):
        f = self.fixture()
        source = f.release(0)
        plan = f.preview("archive-directory", f.rows("archive-directory"))
        publish = nas._publish

        def change_after_upload(*args):
            info = publish(*args)
            (source / "new-file").write_text("preserve")
            return info

        with patch.object(nas, "_publish", side_effect=change_after_upload):
            result = f.apply(plan)
        self.assertTrue(result["failed"])
        self.assertEqual(result["states"], ["uncertain"])
        self.assertEqual((source / "new-file").read_text(), "preserve")
        with self.assertRaises(ValueError):
            f.apply(plan)
        self.assertFalse(f.rows("restore-directory"))

    def drill(self, f):
        originals = [f.release(i) for i in range(6)]
        receipts = f.publish()
        self.assertEqual(len(receipts), 6)
        by_source = {r["source"]: r for r in receipts}
        receipts = [by_source[str(path)] for path in originals]
        self.assertEqual(len(set(r["package"] for r in receipts)), 6)
        self.assertEqual(set(p.name for p in f.target.iterdir()), {r["package"] for r in receipts})
        sampled = [(p / "bin/python").read_bytes() for p in originals]
        for i, original in enumerate(originals):
            original.rename(f.parent / f"offline-{i}")
        for i, (original, expected, receipt) in enumerate(zip(originals[:5], sampled, receipts)):
            package = f.target / receipt["package"]
            self.assertNotIn(expected, package.read_bytes())
            self.assertEqual(hashlib.sha256(package.read_bytes()).hexdigest(), receipt["archive_digest"])
            restored, result = f.restore(original, f"copy-{i}", portable=True)
            self.assertEqual(expected, (restored / "venv/python").read_bytes())
            self.assertEqual(result["confirmed_reclaimed"], 0)
            self.assertGreater(receipt["scratch_peak_payload_bytes"], receipt["ciphertext_bytes"])
            if os.environ.get("CUSTODIAN_TEST_NFS_MOUNT"):
                print(original.name, "verified", "ciphertext bytes", receipt["ciphertext_bytes"],
                      "scratch peak payload bytes", receipt["scratch_peak_payload_bytes"],
                      "scratch reserved bytes", receipt["scratch_reserved_bytes"],
                      "ciphertext digest", receipt["archive_digest"], "plaintext digest", receipt["plaintext_digest"])
        destination = f.restores / "corrupt"
        plan = f.restore_preview(originals[-1], destination, True)
        corrupt_receipt = next(r for r in receipts if r["source"] == str(originals[-1]))
        package = f.target / corrupt_receipt["package"]
        package.write_bytes(package.read_bytes()[:-1])
        with self.assertRaises(ValueError):
            f.apply(plan)
        self.assertFalse(destination.exists())
        if os.environ.get("CUSTODIAN_TEST_NFS_MOUNT"):
            print(originals[-1].name, "truncation held, no destination created; original retained",
                  "pre-corruption ciphertext digest", corrupt_receipt["archive_digest"])
        for i, data in enumerate(sampled):
            self.assertEqual((f.parent / f"offline-{i}/bin/python").read_bytes(), data)

    def test_no_plaintext_on_share_and_truncated_cipher(self):
        self.drill(self.fixture())

    @unittest.skipUnless(os.environ.get("CUSTODIAN_TEST_NFS_MOUNT"), "manual disposable NFS gate")
    def test_mounted_round_trip(self):
        self.drill(self.fixture(real=True))

    def test_detached_unborn_and_shallow_original_offline(self):
        f = self.fixture()
        def execute(*args):
            return subprocess.run(["/usr/bin/git", *map(str, args)], check=True, capture_output=True).stdout
        detached, unborn, shallow = [f.release(kind, "checkout") for kind in ("detached", "unborn", "shallow")]
        execute("init", detached)
        execute("-C", detached, "add", "bin/python")
        execute("-C", detached, "-c", "user.email=fixture@example.invalid", "-c", "user.name=Fixture",
                "commit", "-m", "fixture")
        execute("-C", detached, "checkout", "--detach")
        execute("init", unborn)
        shutil.rmtree(shallow)
        execute("clone", "--depth=1", detached.as_uri(), shallow)
        f.publish()
        for source in (detached, unborn, shallow):
            state = (source / ".git/HEAD").read_bytes()
            shallow_bytes = (source / ".git/shallow").read_bytes() if source == shallow else None
            source.rename(f.parent / f"offline-{source.name}")
            restored, _ = f.restore(source, f"{source.name}-copy")
            self.assertEqual((restored / ".git/HEAD").read_bytes(), state)
            execute("-C", restored, "fsck", "--strict", "--full")
            if shallow_bytes:
                self.assertEqual((restored / ".git/shallow").read_bytes(), shallow_bytes)
