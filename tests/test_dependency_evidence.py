"""Independent dependency trees provide comparison evidence only."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import queue_core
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
        with patch("queue_disk_policy.review_idle", return_value=True), patch(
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

    def scan(self, **extra):
        home = self.source.parents[1]
        profile = home / "profile.json"
        queue_core._write(profile, {"version": 1, "roots": [str(self.source.parent)],
                                    "dependency_reviews": [{"path": str(self.source), "reference": str(self.reference)}],
                                    **extra})
        opts = SimpleNamespace(profile=profile, github=False, remote=False, operation="scan")
        with patch("agent_cleanup.protected_paths", return_value=set()), patch(
            "agent_cleanup.process_cwds", return_value=[]
        ), patch("queue_disk_policy.review_idle", return_value=True):
            return queue_core.run(opts, home / "state")

    def test_profile_compares_internal_link_and_vendor_marker(self):
        for tree in (self.source, self.reference):
            (tree / ".bin").mkdir()
            (tree / ".bin/example").symlink_to("../example/bin/tool")
            (tree / "example/.keep").touch()
        report = self.scan()
        comparison, = [r for r in report["storage_review"]["rows"] if r["category"] == "dependency-tree"]
        self.assertEqual(comparison["evidence"]["verdict"], "equivalent", comparison)
        self.assertEqual(comparison["evidence"]["vendor_markers"], ["example/.keep"])
        self.assertEqual(comparison["provider_savings"], 0)
        self.assertTrue(any(r["status"] == "keep" for r in report["items"]))
        self.assertFalse(any(r["action"] for r in report["items"]))

        protected = self.scan(protected_paths=[str(self.source / "example/bin/tool")])
        comparison, = [r for r in protected["storage_review"]["rows"] if r["category"] == "dependency-tree"]
        self.assertEqual(comparison["disposition"], "hold")
        self.assertEqual(comparison["evidence"]["verdict"], "held")

    def test_comparison_preserves_external_dependency_pin(self):
        for tree in (self.source, self.reference):
            (tree / ".bin").mkdir()
            (tree / ".bin/example").symlink_to("../example/bin/tool")
        outside = self.source.parent / "shared"
        outside.symlink_to(self.source / "example/bin/tool")
        report = self.scan()
        row, = [r for r in report["storage_review"]["rows"] if r["category"] == "dependency-tree"]
        self.assertEqual(row["evidence"]["verdict"], "held")
        self.assertEqual(row["disposition"], "hold")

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
