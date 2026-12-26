"""Only synthetic local files, fake NAS access and deterministic activity probes."""

import hashlib
import json
import os
import secrets
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import agent_cleanup
import queue_archive as nas
import queue_archive_io as transport
import queue_core
import queue_disk
import recovery
import run_archive


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux mount identity")
class CacheEvidence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / "private/queue/profile"
        self.cache = self.root / ".cache"
        self.installers = self.cache / "CachedExtensionVSIXs"
        self.retained = self.root / "retained"
        self.extensions = self.root / "extensions"
        self.selection = self.root / "personal/extensions.json"
        for directory in (self.state.parent.parent, self.state.parent, self.state,
                          self.installers, self.retained, self.extensions, self.selection.parent):
            directory.mkdir(mode=0o700, parents=True)
        self.profile = {"version": 1, "roots": [str(self.cache)], "cache_files": []}
        for hook in (
            patch.dict(os.environ, HOME=str(self.root)),
            patch.object(agent_cleanup, "STATE_DIR", self.root / "private"),
            patch.object(agent_cleanup, "protected_paths", return_value=set()),
            patch.object(agent_cleanup, "process_cwds", return_value=[]),
            patch.object(recovery, "_idle", return_value=None),
            patch.object(nas, "_share", return_value=["fixture"]),
            patch.object(transport, "check_tool"),
            patch.object(
                transport, "crypt", side_effect=lambda k, src, dest, **kwargs: shutil.copyfile(src, dest)
            ),
        ):
            hook.start()
            self.addCleanup(hook.stop)

    def load(self):
        path = self.root / "profile.json"
        queue_core._write(path, self.profile)
        return dict(queue_core.load_profile(path), _state=str(self.state), _github=False, _remote=False)

    def preview(self):
        return [
            row
            for row in queue_disk.scan(dict(self.load(), _review_cache={}))
            if row["kind"] == "cache-review"
        ]

    def enroll(self, path, **extra):
        rel = path.name
        shutil.copy2(path, self.retained / rel)
        self.profile["cache_files"].append(
            dict(path=str(path), restore_path=rel, copy_root=str(self.retained), **extra)
        )

    def install(self, selection, version, platform="linux-x64"):
        key = f"demo.one-{version}-{platform}"
        folder = self.extensions / key
        folder.mkdir()
        package = {
            "publisher": "demo",
            "name": "one",
            "version": version,
            "__metadata": {"targetPlatform": platform},
        }
        (folder / "package.json").write_text(json.dumps(package))
        selected = {
            "identifier": {"id": "demo.one"},
            "version": version,
            "relativeLocation": key,
            "location": {"path": str(folder), "scheme": "file"},
            "metadata": package["__metadata"],
        }
        selection.write_text(json.dumps([selected]))
        return folder

    def installer(
        self, filename, version="2.0.0", platform="linux-x64", publisher="demo", name="one", padding=""
    ):
        path = self.installers / filename
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as package:
            package.writestr(
                "extension/package.json",
                json.dumps({"publisher": publisher, "name": name, "version": version, "padding": padding}),
            )
            package.writestr(
                "extension.vsixmanifest",
                f'<PackageManifest><Metadata><Identity Id="{name}" '
                f'Publisher="{publisher}" Version="{version}" TargetPlatform="{platform}"/>'
                "</Metadata></PackageManifest>",
            )
        self.enroll(path, selection=str(self.selection), extensions=str(self.extensions))
        return path

    def test_unenrolled_duplicates_keep_their_group(self):
        self.install(self.selection, "2.0.0")
        path = self.installer("enrolled.vsix")
        siblings = [self.installers / name for name in ("left.vsix", "right.vsix")]
        for sibling in siblings:
            shutil.copy2(path, sibling)
        rows = queue_disk.scan(dict(self.load(), min_bytes=1, _review_cache={}))
        (group,) = [row for row in rows if row["kind"] == "duplicate"]
        self.assertEqual(set(group["paths"]), set(map(str, siblings)))
        self.assertEqual(group["duplicate_bytes"], siblings[0].stat().st_blocks * 512)

    def test_enrolled_files_have_exact_proof(self):
        self.install(self.selection, "2.0.0")
        source = self.installer("cached.vsix")
        rows = queue_disk.scan(dict(self.profile, _state=str(self.state), _review_cache={}))
        self.assertEqual([r["path"] for r in rows if r.get("cache_verified")], [str(source)])

    def test_enrolled_extensionless_installer_and_settings(self):
        self.install(self.selection, "2.0.0")
        installer = self.installer("demo.one-2.0.0-linux-x64")
        self.installer("settings.json")
        rows = self.preview()
        self.assertEqual([r["path"] for r in rows if r.get("cache_verified")], [str(installer)])
        self.assertFalse(any(r["action"] for r in rows))

    def test_matching_unsupported_platform_is_held(self):
        self.install(self.selection, "2.0.0", platform="unknown-x64")
        self.installer("unsupported.vsix", platform="unknown-x64")
        (row,) = self.preview()
        self.assertFalse(row["cache_verified"])
        self.assertEqual(row["status"], "keep")
        self.assertFalse(row["action"])

    def test_installer_identity(self):
        self.install(self.selection, "2.0.0")
        self.install(self.root / "other.json", "1.0.0")
        matched_file = self.installer("opaque.vsix")
        older = self.installer("demo.one-2.0.0.vsix", version="1.0.0")
        self.installer("other-platform.vsix", platform="darwin-arm64")
        self.installer("other-publisher.vsix", publisher="different")
        self.installer("other-extension.vsix", name="different")
        self.installer("oversized.vsix", padding="x" * (2 << 20))
        self.installer("unlisted.vsix")
        self.profile["cache_files"].pop()
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        rows = self.preview()
        eligible = [Path(r["path"]) for r in rows if r.get("cache_verified")]
        self.assertEqual(eligible, [matched_file])
        self.assertFalse(any(r["action"] or r["savings"] for r in rows))
        proof = next(r for r in rows if r.get("cache_verified"))
        self.assertEqual(proof["selected_version"], "2.0.0")
        self.assertEqual(proof["sha256"], hashlib.sha256(matched_file.read_bytes()).hexdigest())
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.selection.write_text((self.root / "other.json").read_text())
        self.assertEqual([Path(r["path"]) for r in self.preview() if r.get("cache_verified")], [older])

    def test_selection_or_recovery_is_not_an_assertion(self):
        folder = self.install(self.selection, "2.0.0")
        path = self.installer("opaque.vsix")
        self.assertTrue(self.preview()[0]["cache_verified"])
        (folder / "package.json").write_text("{}")
        self.assertFalse(self.preview()[0]["cache_verified"])
        with self.assertRaises(ValueError):
            self.profile["cache_files"][0]["restore_path"] = "../" + path.name
            self.load()

    def model(self):
        source = self.cache / "weights.gguf"
        source.write_bytes(b"abcde")
        archive_id = "a" * 32
        marker = self.cache / ".custodian-archive"
        marker.write_text(archive_id + "\n")
        self.enroll(source, archive_id=archive_id)
        destination = self.root / "share/private"
        destination.mkdir(parents=True, mode=0o700)
        key = self.root / "passphrase"
        key.write_bytes(secrets.token_hex(32).encode())
        key.chmod(0o600)
        self.profile["archive"] = {
            "mount": str(destination.parent),
            "destination": str(destination),
            "export": "fixture:/share",
            "key_file": str(key),
            "independent_roots": [str(self.retained)],
        }
        receipt = self.state / "archives" / (archive_id + ".json")
        receipt.parent.mkdir(mode=0o700)
        staged = self.root / "staged"
        staged.mkdir()
        shutil.copy2(source, staged / source.name)
        payload = self.root / "staged.tar"
        with nas._access(dict(self.profile, _state=str(self.state))) as (fd, secret, access):
            files, stamps = recovery.inventory(staged)
            transport.pack(staged, payload, files, stamps)
            package = archive_id + ".tar.gpg"
            digest = run_archive.digest(payload)
            record = dict(
                access,
                version=1,
                package=package,
                source=str(staged),
                files=files,
                stamp=transport.publish(fd, package, payload),
                plaintext_sha256=digest,
                ciphertext_sha256=digest,
                inventory="fixture",
            )
            nas._save(receipt, record, "verified", secret)
        return source, marker, receipt

    def test_replaced_cache(self):
        source, marker, receipt = self.model()
        copy = self.retained / source.name
        before = self.preview()[0]
        self.assertTrue(before["cache_verified"], before)
        self.assertEqual(before["restore_path"], source.name)
        self.assertEqual(before["independent"]["path"], str(copy))
        self.assertFalse(before["action"])
        writes = []

        def attempt():
            with self.assertRaises(ValueError):
                queue_disk.recheck_cache_file(before, self.load())
                writes.append(source)

        queue_disk.recheck_cache_file(before, self.load())
        with patch.object(recovery, "_idle", side_effect=ValueError("open handle")):
            attempt()
        os.link(source, self.root / "alias")
        attempt()
        (self.root / "alias").unlink()
        before = self.preview()[0]
        marker.rename(self.root / "marker")
        attempt()
        (self.root / "marker").rename(marker)
        before = self.preview()[0]
        copy.rename(self.root / "copy")
        attempt()
        copy.symlink_to(self.root / "copy")
        attempt()
        copy.unlink()
        (self.root / "copy").rename(copy)
        before = self.preview()[0]
        info = source.stat()
        source.write_bytes(b"ABCDE")
        os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns))
        attempt()
        self.assertFalse(self.preview()[0]["cache_verified"])
        source.unlink()
        source.symlink_to(copy)
        attempt()
        self.assertEqual(writes, [])
        self.assertTrue(receipt.is_file())

    def test_changes_during_restore_hold_the_file(self):
        source, marker, _ = self.model()
        verify = nas._verify

        def restore(*args):
            verify(*args)
            marker.unlink()

        with patch.object(nas, "_verify", side_effect=restore):
            self.assertFalse(self.preview()[0]["cache_verified"])
        self.assertTrue(source.exists())

    def test_retained_copy_requires_idle_independent_file(self):
        self.install(self.selection, "2.0.0")
        path = self.installer("opaque.vsix")
        retained = self.retained / path.name

        def idle(file):
            if file == retained:
                raise ValueError("open handle")

        with patch.object(recovery, "_idle", side_effect=idle):
            self.assertFalse(self.preview()[0]["cache_verified"])
        retained.unlink()
        os.link(path, retained)
        self.assertFalse(self.preview()[0]["cache_verified"])
        retained.unlink()
        shutil.copy2(path, retained)
        self.profile["managed_roots"] = [str(self.retained)]
        self.assertFalse(self.preview()[0]["cache_verified"])

    def test_enrolled_model_has_only_one_exact_review_and_no_savings(self):
        source, _, _ = self.model()
        profile = self.load()
        report = queue_core._scan(self.state, profile, {})
        rows = [r for r in report["items"] if r["path"] == str(source)]
        self.assertEqual([r["kind"] for r in rows], ["cache-review"])
        self.assertTrue(rows[0]["cache_verified"])
        self.assertFalse(rows[0]["action"] or rows[0]["savings"])
        self.assertFalse(report["partial"])

    def test_manifest_aliases_and_unbounded_metadata_are_held(self):
        self.install(self.selection, "2.0.0")
        source = self.installer("alias.vsix")
        with zipfile.ZipFile(source, "a") as archive:
            archive.writestr("extension/../extension/package.json", "{}")
        shutil.copy2(source, self.retained / source.name)
        self.assertFalse(self.preview()[0]["cache_verified"])

    def test_signed_receipt_and_fresh_restore_required(self):
        source, marker, receipt = self.model()
        self.assertTrue(self.preview()[0]["cache_verified"])
        with patch.object(
            transport, "crypt", side_effect=lambda k, src, dest, **kwargs: dest.write_bytes(b"bad")
        ):
            self.assertFalse(self.preview()[0]["cache_verified"])
        marker.write_text("b" * 32 + "\n")
        self.assertFalse(self.preview()[0]["cache_verified"])
        marker.write_text("a" * 32 + "\n")
        queue_core._write(receipt, dict(queue_core._read(receipt), signature=""))
        self.assertFalse(self.preview()[0]["cache_verified"])
        self.assertEqual(source.read_bytes(), b"abcde")
