import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))


@unittest.skipUnless(sys.platform.startswith("linux") and Path("/usr/bin/git").is_file(), "Linux and trusted Git")
class DirectoryVerifyTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name).resolve()
        self.root = self.parent / "checkout"
        self.root.mkdir()
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(self.parent), "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                    "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}
        self.git("init", "-q", "--initial-branch=main")

    def git(self, *args, root=None, input=None):
        return subprocess.check_output(["/usr/bin/git", *args], cwd=root or self.root,
                                       env=self.env, input=input).decode().strip()

    def commit(self, text):
        (self.root / "tracked").write_text(text)
        self.git("add", "tracked")
        self.git("commit", "-qm", text)
        return self.git("rev-parse", "HEAD")

    def inspect(self, root=None, **policy):
        import directory_evidence
        import directory_verify

        root = root or self.root
        snapshot = directory_evidence.inventory(root)
        self.assertEqual([], snapshot["holds"])
        return directory_verify.inspect_source(root, snapshot, {"kind": "checkout", **policy})

    def verify(self, evidence, *, change=lambda _: None):
        import directory_verify

        restored = self.parent / "restored"
        shutil.copytree(self.root, restored, symlinks=True)
        self.root.rename(self.parent / "original-offline")
        change(restored)
        return directory_verify.verify_restored(restored, evidence)

    def test_detached_no_refs(self):
        tip = self.commit("one")
        self.git("checkout", "--detach", "-q", tip)
        self.git("update-ref", "-d", "refs/heads/main")
        self.git("reflog", "expire", "--expire=all", "--all")
        evidence = self.inspect()
        self.assertEqual([], evidence["holds"])
        self.assertEqual("detached", evidence["git"]["."]["head"]["kind"])
        self.assertEqual([], self.verify(evidence)["holds"])

    def test_unborn(self):
        evidence = self.inspect()
        self.assertEqual([], evidence["holds"])
        self.assertEqual("unborn", evidence["git"]["."]["head"]["kind"])
        self.assertEqual([], self.verify(evidence)["holds"])

    def test_shallow_boundary(self):
        self.commit("one")
        self.commit("two")
        shallow = self.parent / "shallow"
        self.git("clone", "-q", "--depth=1", self.root.as_uri(), str(shallow))
        self.root = shallow
        evidence = self.inspect()
        self.assertEqual([], evidence["holds"])
        self.assertEqual([self.git("rev-parse", "HEAD")], evidence["git"]["."]["shallow"])
        self.assertEqual([], self.verify(evidence)["holds"])

    def test_hidden_reflog_objects(self):
        tip = self.commit("one")
        abandoned = self.commit("two")
        self.git("reset", "--hard", tip)
        evidence = self.inspect()
        self.assertEqual([], evidence["holds"])

        def remove(restored):
            (restored / ".git/objects" / abandoned[:2] / abandoned[2:]).unlink()

        self.assertTrue(self.verify(evidence, change=remove)["holds"])

    def test_equal_commits_unequal_objects(self):
        self.commit("one")
        evidence = self.inspect()
        self.assertEqual([], evidence["holds"])

        def add(restored):
            self.git("hash-object", "-w", "--stdin", root=restored, input=b"unreachable extra blob")

        self.assertTrue(self.verify(evidence, change=add)["holds"])

    def test_historical_credential_path(self):
        self.commit("one")
        encoded = self.git("hash-object", "-w", "--stdin", input=b"synthetic private configuration")
        self.git("update-index", "--add", "--cacheinfo", f"100644,{encoded},.env.local")
        self.git("commit", "-qm", "synthetic historical credential")
        self.git("rm", "--cached", ".env.local")
        self.git("commit", "-qm", "remove fixture credential")
        self.assertTrue(self.inspect()["holds"])

    def pack_deleted_blob(self, contents):
        self.commit("one")
        oid = self.git("hash-object", "-w", "--stdin", input=contents)
        self.git("update-index", "--add", "--cacheinfo", f"100644,{oid},asset.bin")
        self.git("commit", "-qm", "add synthetic blob")
        self.git("rm", "--cached", "asset.bin")
        self.git("commit", "-qm", "remove synthetic blob")
        self.git("gc", "--quiet", "--prune=now")
        objects = self.root / ".git/objects"
        self.assertTrue(list((objects / "pack").glob("*.pack")))
        self.assertFalse((objects / oid[:2] / oid[2:]).exists())

    def test_packed_historical_private_key(self):
        self.pack_deleted_blob(b"x" * 131072 + b"-----BEGIN OPENSSH PRIVATE KEY-----\nsynthetic")
        self.assertIn("Git history contains private key material", self.inspect()["holds"])

    def test_split_private_key_marker_in_git_batch(self):
        import directory_verify

        oid = "f" * 40
        first = b"-----BEGIN " + b"SYNTHETIC " * 25 + b"PRIVATE K"
        second = b"EY BLOCK-----\nsynthetic"
        size = len(first) + len(second)
        scanner = directory_verify._BlobScan([(oid, size)])
        scanner.consume(f"{oid} blob {size}\n".encode("ascii") + first)
        with self.assertRaisesRegex(ValueError, "private key material"):
            scanner.consume(second + b"\n")

    def test_split_private_key_marker_in_local_file(self):
        import directory_evidence

        first = b"-----BEGIN " + b"SYNTHETIC " * 25 + b"PRIVATE K"
        second = b"EY-----\nsynthetic"
        (self.root / "asset.bin").write_bytes(b"x" * ((1 << 20) - len(first)) + first + second)
        self.assertIn("Directory contains private key material", directory_evidence.inventory(self.root)["holds"])

    def test_packed_history_budget(self):
        import directory_verify

        self.pack_deleted_blob(b"x" * 131072)
        self.assertEqual([], self.inspect()["holds"])
        with patch.object(directory_verify, "MAX_OBJECT_BYTES", 65536):
            self.assertTrue(any("offline read limit" in hold for hold in self.inspect()["holds"]))

    def test_external_status_config(self):
        self.commit("one")
        (self.root / "ignored.txt").write_text("fixture")
        excludes = self.parent / "excludes"
        excludes.write_text("ignored.txt\n")
        self.assertIn("ignored.txt", self.git("status", "--porcelain"))
        self.git("config", "core.excludesFile", str(excludes))
        self.assertEqual("", self.git("status", "--porcelain"))
        self.assertTrue(self.inspect()["holds"])

        self.git("config", "--unset", "core.excludesFile")
        attributes = self.parent / "attributes"
        attributes.write_text("tracked text eol=crlf\n")
        self.git("config", "core.attributesFile", str(attributes))
        self.assertTrue(self.inspect()["holds"])

    def test_external_alternate(self):
        self.commit("one")
        (self.root / ".git/objects/info/alternates").write_text(str(self.parent / "objects") + "\n")
        self.assertTrue(self.inspect()["holds"])

    def test_partial_clone_and_linked_worktree(self):
        self.commit("one")
        self.git("config", "remote.origin.promisor", "true")
        self.assertTrue(self.inspect()["holds"])
        self.git("config", "--unset", "remote.origin.promisor")
        self.git("worktree", "add", "-q", str(self.parent / "linked"), "-b", "linked")
        self.assertTrue(self.inspect()["holds"])
        self.assertTrue(self.inspect(self.parent / "linked")["holds"])

    def test_nested_git_roots_and_submodule(self):
        tip = self.commit("one")
        nested = self.root / "nested"
        nested.mkdir()
        self.git("init", "-q", "--bare", "--initial-branch=main", root=nested)
        evidence = self.inspect()
        self.assertEqual([], evidence["holds"])
        self.assertEqual({".", "nested"}, evidence["git"].keys())
        self.git("update-index", "--add", "--cacheinfo", f"160000,{tip},gitlink")
        self.assertTrue(self.inspect()["holds"])

    def test_live_git_hook_is_never_launched(self):
        self.commit("one")
        marker = self.parent / "ran"
        hook = self.root / "fsmonitor"
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o700)
        self.git("config", "core.fsmonitor", str(hook))
        self.assertEqual([], self.inspect()["holds"])
        self.assertFalse(marker.exists())

    def test_lfs_pointer(self):
        self.commit("version https://git-lfs.github.com/spec/v1\noid sha256:" + "a" * 64 + "\nsize 42\n")
        self.commit("resolved working tree")
        self.assertTrue(self.inspect()["holds"])

    @unittest.skipUnless(Path("/usr/bin/gpg").is_file(), "GnuPG")
    def test_wrong_signer(self):
        import hashlib
        import json

        home = self.parent / "signer"
        home.mkdir(mode=0o700)

        def gpg(*args):
            return subprocess.check_output(
                ["/usr/bin/gpg", "--no-options", "--homedir", str(home), "--batch", "--no-tty",
                 "--pinentry-mode", "loopback", "--passphrase", "", *args],
                stderr=subprocess.DEVNULL, env=self.env,
            )

        gpg("--quick-generate-key", "Synthetic Fixture <fixture@example.invalid>", "ed25519", "sign", "1d")
        fingerprint = next(row.split(":")[9] for row in gpg("--with-colons", "--list-keys").decode().splitlines()
                           if row.startswith("fpr:"))
        folder = self.parent / "release"
        folder.mkdir()
        archive = folder / "release.tar"
        app = folder / "Example.exe"
        app.write_text("synthetic executable")
        with tarfile.open(archive, "x:") as payload:
            payload.add(app, arcname=app.name)
        manifest = folder / "release-manifest.json"
        manifest.write_text(json.dumps({"version": 1, "archive": "release.tar",
                                        "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}))
        (folder / "publisher.asc").write_bytes(gpg("--armor", "--export", fingerprint))
        for artifact in (archive, manifest):
            gpg("--detach-sign", str(artifact))
        wrong = self.inspect(folder, kind="release", publisher_fingerprint="0" * 40)
        self.assertTrue(wrong["holds"])
        result = self.inspect(folder, kind="release", publisher_fingerprint=fingerprint)
        self.assertEqual([], result["holds"])
        self.assertTrue(result["signatures"]["verified"])
        self.assertTrue(result["runnable"]["package"])
        self.assertFalse(result["runnable"]["launched"])
        self.assertFalse(result["runnable"]["retirement_eligible"])
        self.root = folder
        self.assertEqual([], self.verify(result)["holds"])
