"""Storage opportunities must stay separate from authorized savings."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "skills/cleanup/scripts/agent_cleanup.py"


@unittest.skipUnless(os.name == "posix", "POSIX allocated blocks")
class SpaceReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()

    def put(self, name, content=b"payload"):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def scan(self, *args):
        result = subprocess.run(
            [sys.executable, "-B", CLI, "queue", "space", "--json", *args],
            env=dict(
                os.environ, HOME=str(self.home), XDG_STATE_HOME=str(self.home / "state")
            ),
            cwd=self.home,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["advisory"])
        self.assertFalse(any(r["action"] or r["savings"] for r in report["items"]))
        self.assertEqual(report["totals"]["savings"], 0)
        return report

    def test_completed_retention_limits_are_opt_in_and_read_only(self):
        root = self.put("review/run/output").parents[1]
        default = self.scan("--root", str(root))
        preview = self.scan("--root", str(root), "--keep-completed", "1", "--min-completed-days", "2")
        self.assertEqual(default.get("completed_retention", []), [])
        self.assertEqual([r["state"] for r in preview["completed_retention"]], ["hold"])
        self.assertIn("service_unavailable", preview["completed_retention"][0]["reasons"])
        self.assertEqual([item["action"] for item in preview["items"] if item["action"]], [])

    def test_default_caches_and_older_packages(self):
        files = [self.put(".npm/_cacache/content/a")]
        for version in ("1.0.9", "1.0.10", "1.0.11"):
            f = self.put(f".cache/copilot/pkg/linux-x64/{version}/runtime")
            if version == "1.0.9":
                files.append(f)
        for version in ("4.149.0", "4.150.0"):
            f = self.put(f".cache/code-server/code-server_{version}_amd64.deb")
            if version == "4.149.0":
                files.append(f)
        self.put(".cache/unrelated/user-work")
        self.put("Downloads/personal")
        report = self.scan("--html", str(self.home / "report.html"))
        self.assertFalse(report["partial"])
        self.assertEqual(
            report["totals"]["cache_review"],
            sum(f.stat().st_blocks * 512 for f in files),
        )
        self.assertEqual(sum(r["kind"] == "older-package" for r in report["items"]), 2)
        self.assertNotIn("personal", json.dumps(report))
        self.assertTrue((self.home / "report.html").is_file())

    def test_mac_layout_and_held_cache(self):
        self.put("Library/Developer/Xcode/Archives/mybuild")
        self.put("Library/Developer/CoreSimulator/Devices/data")
        cache = self.put("Library/Caches/Homebrew/downloads/a")
        self.put("Library/Developer/Xcode/DerivedData/project/build")
        self.put("Library/Developer/Xcode/DerivedData/.keep")
        report = self.scan("--root", str(self.home / "Library"))
        by_name = {r["name"]: r for r in report["items"]}
        self.assertEqual(by_name["Archives"]["status"], "keep")
        self.assertEqual(by_name["CoreSimulator"]["status"], "keep")
        self.assertEqual(by_name["DerivedData"]["status"], "keep")
        self.assertEqual(report["totals"]["cache_review"], cache.stat().st_blocks * 512)

    def test_multiple_roots_deduplicate_without_adding_savings(self):
        first = self.put("a/vm.qcow2")
        self.put("b/vm.qcow2")
        os.link(first, self.home / "a/alias.qcow2")
        self.put("a/.ssh/excluded-key-fixture")
        (self.home / "a/link").symlink_to(self.home / "b")
        args = [
            "--root",
            str(self.home / "a"),
            "--root",
            str(self.home / "b"),
            "--min-size",
            "1",
        ]
        report = self.scan(*args)
        (dup,) = (r for r in report["items"] if r["kind"] == "duplicate")
        self.assertEqual(len(dup["paths"]), 2)
        self.assertIn("VM", dup["reason"])
        self.assertEqual(dup["status"], "keep")
        self.assertNotIn("excluded-key-fixture", json.dumps(report))
        self.assertEqual(
            report["totals"]["duplicate_bytes"], first.stat().st_blocks * 512
        )
        limited = self.scan(*args, "--hash-budget", "1")
        self.assertEqual(limited["totals"]["duplicate_bytes"], 0)
        self.assertTrue(any(r["kind"] == "unverified" for r in limited["items"]))

    def test_default_and_explicit_roots_and_unavailable_paths(self):
        self.put(".npm/_cacache/content", b"npm")
        self.put("extra/objects/pack/item.pack")
        self.put("extra/objects/pack/other.pack")
        report = self.scan("--include-defaults", "--root", str(self.home / "extra"))
        self.assertTrue(any(r["name"] == "_cacache" for r in report["items"]))
        self.put("extra/old.journal", b"logs")
        self.put("extra/new.journal", b"logs")
        report = self.scan("--root", str(self.home / "extra"), "--min-size", "1")
        (dup,) = [r for r in report["items"] if r["kind"] == "duplicate"]
        self.assertEqual(dup["status"], "keep")
        self.assertIn("Git object", dup["reason"])
        self.assertTrue(self.scan("--root", str(self.home / "absent"))["partial"])

    def test_links_do_not_supply_version_evidence(self):
        old = self.put(".cache/code-server/code-server_1.2.3_amd64.deb")
        self.put(".cache/code-server/code-server_1.2.4_arm64.deb")
        old.with_name("code-server_1.2.5_amd64.deb").symlink_to(old)
        self.put(".cache/copilot/pkg/darwin-arm64/1.0.1/app")
        newer = self.put(".cache/copilot/pkg/darwin-arm64/1.0.2/app").parent
        newer.with_name("1.0.3").symlink_to(newer)
        report = self.scan("--root", str(self.home / ".cache"))
        self.assertFalse(any(r["kind"] == "older-package" for r in report["items"]))
