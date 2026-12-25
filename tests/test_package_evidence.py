"""An archive can be complete while its application remains unverified."""

import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import agent_cleanup
import package_evidence as proof
import queue_archive as nas


class FakeRunner:
    """Only an independently stored result can be redeemed. Never run a process."""

    def __init__(self):
        self.launches = 0
        self.results = {}

    def run(self, staged, restored, **changes):
        check = proof.verify(staged, restored, {})
        if not check["inventory"]:
            return {}
        claims = dict(manifest=check["manifest"], runner="test-worker", platform="fixture",
                      isolated=True, signature=True, signer="fixture-publisher",
                      launched=True, ready=True, exit_code=0)
        claims.update(changes)
        if claims["signature"] and claims["signer"] == staged["signer"]:
            self.launches += 1
        receipt = str(len(self.results))
        self.results[receipt] = claims
        return {"receipt": receipt}

    def authenticate(self, attestation):
        return self.results.get(attestation.get("receipt"))


@unittest.skipUnless(sys.platform.startswith("linux"), "local mount identities")
class Package(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root / "stage"
        self.source.mkdir()
        (self.source / "launcher.bin").write_bytes(b"inert launcher")
        (self.source / "launcher.bin").chmod(0o755)
        (self.source / "package.json").write_text('{"signature":"fixture"}')
        (self.source / "asset.bin").write_bytes(b"asset")
        (self.source / "texture.bin").write_bytes(b"texture")
        (self.source / "alias").symlink_to("asset.bin")
        self.staged = proof.capture(self.source, platform="fixture", signer="fixture-publisher")
        self.restored = shutil.copytree(self.source, self.root / "restore", symlinks=True)
        self.runner = FakeRunner()

    def test_missing_asset(self):
        (self.restored / "asset.bin").unlink()
        self.assert_incomplete_package()

    def test_missing_unreferenced_asset(self):
        (self.restored / "texture.bin").unlink()
        self.assertTrue((self.restored / "alias").is_file())
        self.assert_incomplete_package()

    def assert_incomplete_package(self):
        receipt = self.runner.run(self.staged, self.restored)
        check = proof.verify(self.staged, self.restored, receipt)
        self.assertFalse(check["inventory"])
        self.assertFalse(check["runnable"])
        self.assertEqual(self.runner.launches, 0)

    def test_runner_proof(self):
        with patch.dict(proof.TRUSTED_RUNNERS, {"fixture": self.runner.authenticate}):
            for change in (dict(signer="other"), dict(signature=False), dict(manifest="0" * 64),
                           dict(platform="incompatible"), dict(isolated=False), dict(runner=""),
                           dict(launched=False), dict(ready="timeout"), dict(exit_code=1),
                           dict(exit_code=False)):
                with self.subTest(change=change):
                    receipt = self.runner.run(self.staged, self.restored, **change)
                    check = proof.verify(self.staged, self.restored, receipt)
                    self.assertTrue(check["inventory"])
                    self.assertFalse(check["runnable"])
                    self.assertTrue(check["hold"])
            receipt = self.runner.run(self.staged, self.restored)
            check = proof.verify(self.staged, self.restored, receipt)
            self.assertTrue(check["runnable"])
            self.assertEqual(check["signer"], "fixture-publisher")
            self.assertEqual(check["runner"], "test-worker")
            self.assertTrue(check["ready"])
            self.assertEqual(check["exit_code"], 0)
            forged = dict(self.runner.results[receipt["receipt"]], authenticated=True)
            self.assertFalse(proof.verify(self.staged, self.restored, forged)["runnable"])
        self.assertFalse(proof.verify(self.staged, self.restored, receipt)["runnable"])

    def test_inventory_first(self):
        receipt = self.runner.run(self.staged, self.restored)
        alias = self.restored / "alias"
        asset = self.restored / "asset.bin"
        with patch.dict(proof.TRUSTED_RUNNERS, {"fixture": self.fail}):
            alias.unlink()
            alias.symlink_to("launcher.bin")
            self.assertFalse(proof.verify(self.staged, self.restored, receipt)["inventory"])
            alias.unlink()
            alias.symlink_to("asset.bin")
            mode = asset.stat().st_mode
            asset.chmod(0o755)
            self.assertFalse(proof.verify(self.staged, self.restored, receipt)["inventory"])
            asset.chmod(mode)
            asset.write_bytes(b"wrong")
            self.assertFalse(proof.verify(self.staged, self.restored, receipt)["inventory"])
            asset.write_bytes(b"asset")
            (self.restored / "extra").touch()
            self.assertFalse(proof.verify(self.staged, self.restored, receipt)["inventory"])

    def test_escaping_link_held_even_if_present_when_staged(self):
        (self.source / "unsafe").symlink_to("../outside")
        with self.assertRaises(ValueError):
            proof.capture(self.source, platform="fixture", signer="fixture-publisher")

    def test_cli_offline_hold(self):
        output = io.StringIO()
        with redirect_stdout(output):
            rc = agent_cleanup.main(["queue", "package-stage", "--root", str(self.source),
                                     "--platform", "fixture", "--signer", "fixture-publisher"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(output.getvalue()), self.staged)
        manifest = self.root / "private.json"
        manifest.write_text(output.getvalue())
        manifest.chmod(0o600)
        output = io.StringIO()
        with redirect_stdout(output):
            rc = agent_cleanup.main(["queue", "package-check", "--staged", str(manifest),
                                     "--restored", str(self.restored)])
        self.assertEqual(rc, 1)
        check = json.loads(output.getvalue())
        self.assertTrue(check["inventory"])
        self.assertFalse(check["runnable"])
        self.assertIn("runner", check["hold"])

    def test_package_marker_still_allows_copy_and_explains_hold_before_archive(self):
        files = {"custodian-package.json": {"size": 5, "mode": 0o100644}}
        config = {"_state": str(self.root), "archive": {}}
        item = dict(path=str(self.source), archive_eligible=True, retained=False, inventory="identity")
        with (patch.object(nas.queue_disk, "generated", return_value=[item]),
              patch.object(nas, "_source", return_value=(files, {})), patch.object(nas, "_capacity")):
            rows = list(nas._review(config, 0, b"", {}))
        self.assertEqual([r["action"] for r in rows], ["archive"])
        self.assertIn("runner", rows[0]["reason"])

    def test_package_hold_rechecked_before_removal(self):
        self.assert_retirement_blocked("nested/program.bin", 0o100755)

    def test_apply_rejects_windows_runnables_without_posix_execute_bits(self):
        for extension in ("exe", "EXE", "CoM", "Bat", "cmd", "SCR", "MSI", "Ps1", "msix", "APPX"):
            with self.subTest(extension=extension):
                self.assert_retirement_blocked(f"nested/Product.{extension}", 0o100644)

    def assert_retirement_blocked(self, name, mode):
        record = {"files": {name: {"mode": mode}}}
        item = {"access": {}, "receipt": "receipt", "action": "retire",
                "receipt_digest": nas.queue_core._digest(record)}
        with (patch.object(nas, "_load", return_value=record),
              patch.object(nas, "_verify", side_effect=AssertionError("unexpected restore")),
              self.assertRaisesRegex(ValueError, "runner")):
            nas._recover({}, item, 0, b"", self.root)

    def test_scan_holds_even_a_verified_legacy_package(self):
        self.assert_scan_holds("package.json")

    def test_scan_holds_windows_runnable_without_posix_execute_bits(self):
        self.assert_scan_holds("Product.exe")
        self.assert_scan_holds("nested/Product.eXe")

    def assert_scan_holds(self, name):
        config = {"_state": str(self.root), "archive": {}}
        item = dict(path=str(self.source), archive_eligible=True, retained=False,
                    inventory="identity", volume="test", bytes=5, uncertainty="")
        record = dict(source=str(self.source), package="archive", stamp=[], status="verified",
                      ciphertext_sha256="a" * 64,
                      inventory="identity", files={name: {"mode": 0o100644, "size": 5}})
        with (patch.object(nas, "_records", return_value=[self.root / "test.json"]),
              patch.object(nas, "_load", return_value=record),
              patch.object(nas.queue_disk, "generated", return_value=[item]),
              patch.object(nas.transport, "remote"), patch.object(nas, "_independent", return_value={"path": "copy"}),
              patch.object(proof, "verify", side_effect=AssertionError("do not run on scans"))):
            rows = list(nas._review(config, 0, b"", {}))
        self.assertEqual([row["action"] for row in rows], ["restore-archive", ""])
        self.assertEqual(rows[0]["archive_digest"], record["ciphertext_sha256"])
        self.assertIn("runner", rows[1]["reason"])
        self.assertEqual(rows[1]["savings"], 0)
