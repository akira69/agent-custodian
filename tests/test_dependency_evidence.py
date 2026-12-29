"""Independent dependency trees provide comparison evidence only."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
from queue_disk_policy import Policy


@unittest.skipUnless(os.name == "posix", "POSIX identities and permissions")
class DependencyEvidence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        self.source = home / "demo/node_modules"
        self.reference = home / "reference/node_modules"
        self.policy = Policy({"_state": str(home / "state/queue/test"), "roots": [str(self.source.parent)]})
        self.policy.cwds, self.policy.missing = set(), False
        package = {"name": "example", "version": "1.2.3", "bin": {"example": "bin/tool"}}
        manifest = {"name": "demo", "version": "0.0.1", "dependencies": {"example": "1.2.3"}}
        packages = {"": manifest, "node_modules/example": package}
        self.write(self.source.parent / "package.json", manifest)
        self.write(self.source.parent / "package-lock.json", {"lockfileVersion": 3, "packages": packages})
        self.write(self.source / ".package-lock.json", {"lockfileVersion": 3, "packages": {"node_modules/example": package}})
        self.write(self.source / "example/package.json", package)
        tool = self.source / "example/bin/tool"
        tool.parent.mkdir()
        tool.write_bytes(b"synthetic native executable")
        tool.chmod(0o755)
        shutil.copytree(self.source.parent, self.reference.parent)

    def write(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content))

    def compare(self):
        try:
            from dependency_evidence import compare
        except ImportError:
            self.fail("Independent dependency comparison unavailable")
        with patch("run_archive.idle", return_value=True), patch(
            "subprocess.Popen", side_effect=AssertionError("unexpected command")
        ):
            return compare(self.source, self.reference, self.policy)

    def test_extra_media_holds(self):
        (self.source / "example/custom.blend").write_bytes(b"unique artwork")
        diff = self.compare()
        self.assertEqual(diff["verdict"], "different")
        self.assertIn("example/custom.blend", [r["path"] for r in diff["differences"]])
        self.assertTrue(diff["holds"])

    def test_installer_binary_copy(self):
        (self.source / ".bin").mkdir()
        shutil.copy2(self.source / "example/bin/tool", self.source / ".bin/example")
        diff = self.compare()
        self.assertEqual(diff["verdict"], "equivalent")
        self.assertEqual(diff["provenance"], "comparison_only")
        self.assertTrue(diff["tree_digest"])
        (self.source / ".bin/example").write_bytes(b"mutated executable")
        self.assertEqual(self.compare()["verdict"], "different")

    def test_sdk_placeholder(self):
        for tree in (self.source, self.reference):
            (tree / "example/.keep").touch()
        diff = self.compare()
        self.assertEqual(diff["verdict"], "equivalent")
        self.assertEqual(diff["vendor_markers"], ["example/.keep"])
        (self.source.parent / ".keep").touch()
        self.assertEqual(self.compare()["verdict"], "held")

    def test_external_link(self):
        outside = self.source.parents[1] / "outside"
        outside.write_bytes(b"data")
        for tree in (self.source, self.reference):
            (tree / "example/link").symlink_to(outside)
        self.assertNotEqual(self.compare()["verdict"], "equivalent")

    def test_reference_alias(self):
        copy = self.reference / "example/bin/tool"
        copy.unlink()
        os.link(self.source / "example/bin/tool", copy)
        self.assertEqual(self.compare()["verdict"], "held")
