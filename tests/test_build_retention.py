"""Working-build protections on synthetic, independently tested outputs."""
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import build_retention
import mac_prebuild
import queue_core
import recovery

DAY = 86400


@unittest.skipUnless(sys.platform in {"linux", "darwin"}, "pinned package inventory")
class DarwinEnrollment(unittest.TestCase):
    def test_enrolled_cross_target_package_uses_native_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "packages"
            package = root / "nested" / "out"
            package.mkdir(parents=True)
            (package / "payload").write_text("test build")
            record = base / "success.json"
            family = dict(project="app", target="runtime", platform="linux", architecture="x64",
                          channel="stable", root=str(root), success_record=str(record))
            local = mac_prebuild.fs.Local()
            with patch.object(sys, "platform", "darwin"), patch.object(mac_prebuild.fs, "Local", return_value=local):
                digest = build_retention.inventory_digest(package)
                queue_core._write(record, {"version": 1, "family": {
                    key: family[key] for key in build_retention.IDENTITY
                }, "path": str(package), "inventory_digest": digest,
                    "tested_at": dt.datetime.now(dt.timezone.utc).isoformat()})
                with local.directory(root) as root_fd:
                    scan = mac_prebuild.Scan(mac_prebuild.fs.Tree(local, root, root_fd), "runtime", None)
                    with patch("scheduled_review.LocalMounts", side_effect=AssertionError("Linux-only provider")):
                        rows, families, _, _ = mac_prebuild._enrolled_package(scan, family)
                        self.assertEqual([row["path"] for row in rows], [str(package)])
                        self.assertEqual(families[0]["protected"], [str(package)])
                        (package / "payload").write_text("changed build")
                        rows, _, _, _ = mac_prebuild._enrolled_package(scan, family)
                        self.assertEqual(rows, [])
                        self.assertIn("working_build_unverified", scan.issues)


@unittest.skipUnless(sys.platform.startswith("linux"), "local mount identity requires Linux")
class BuildRetention(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.state = self.base / "state"
        self.index = self.state / "build-retention"
        self.index.mkdir(parents=True, mode=0o700)
        self.state.chmod(0o700)
        self.root = self.base / "output"
        self.root.mkdir()
        self.record = self.base / "tested.json"
        self.now = time.time()
        self.family = dict(project="app", target="runtime", platform="linux", architecture="x64",
                           channel="stable", root=str(self.root), success_record=str(self.record),
                           keep_count=2, min_days=7)
        self.publish()
        self.working = self.make("working", 80)
        self.pin(self.working)

    def publish(self):
        queue_core._write(self.index / "families.json", {"version": 1, "build_families": [self.family]})

    def make(self, name, days):
        path = self.root / name
        path.mkdir()
        file = path / "build.txt"
        file.write_text(name)
        for target in (path, file):
            os.utime(target, (self.now - days * DAY,) * 2)
        return path

    def pin(self, path):
        queue_core._write(self.record, {"version": 1, "family": {
            key: self.family[key] for key in ("project", "target", "platform", "architecture", "channel", "root")
        }, "path": str(path), "inventory_digest": build_retention.inventory_digest(path),
            "tested_at": dt.datetime.fromtimestamp(self.now - 1, dt.timezone.utc).isoformat()})

    def test_non_mac_prebuild_uses_only_enrolled_working_inventory(self):
        profile = self.base / "builds.json"
        queue_core._write(profile, {"version": 1, "build_families": [self.family]})
        self.make("unenrolled-output", 1)
        result = subprocess.run([sys.executable, "-B", str(Path(build_retention.__file__).with_name("agent_cleanup.py")),
                                 "queue", "prebuild", "--root", str(self.root), "--executable", self.family["target"],
                                 "--profile", str(profile), "--json"], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 2, result.stderr)
        report = json.loads(result.stdout)
        family, = report["families"]
        self.assertEqual(family["members"], [str(self.working)])
        self.assertEqual(family["protected"], [str(self.working)])

    def test_newer_failure(self):
        failed = [self.make("failed-a", 10), self.make("failed-b", 9)]
        eligible = self.make("older", 100)
        for path in [*failed, self.working]:
            self.assertEqual(build_retention.inspect(self.state, path, now=self.now)["decision"], "protect")
        self.assertEqual(build_retention.inspect(self.state, eligible, now=self.now)["decision"], "review")

    def test_channel_isolation(self):
        release = self.base / "beta"
        release.mkdir()
        beta = dict(self.family, channel="beta", root=str(release), success_record=str(self.base / "beta.json"))
        queue_core._write(self.index / "families.json", {"version": 1, "build_families": [self.family, beta]})
        self.assertEqual(build_retention.inspect(self.state, self.working, now=self.now)["working_build"],
                         str(self.working))
        self.assertEqual(build_retention.inspect(self.state, release, now=self.now)["decision"], "protect")

    def test_missing_success_holds_family(self):
        old = self.make("old", 120)
        for break_record in (lambda: (self.working / "build.txt").write_text("new content"),
                             self.record.unlink, (self.index / "families.json").unlink):
            break_record()
            self.assertEqual(build_retention.inspect(self.state, old, now=self.now)["decision"], "protect")
        self.assertIsNone(build_retention.inspect(self.base / "legacy", old, now=self.now))

    def test_historical_age_survives_original_path_reuse(self):
        self.family["min_days"] = 60
        self.publish()
        self.make("failed-a", 10)
        self.make("failed-b", 9)
        replacement = self.make("reused-name", 100)
        self.assertEqual(build_retention.inspect(self.state, replacement, now=self.now)["decision"], "review")
        receipt = build_retention.inspect(self.state, replacement, now=self.now, origin_time=self.now - 40 * DAY)
        self.assertEqual(receipt["decision"], "protect")
        self.assertIn("minimum_age", receipt["reasons"])
        old = build_retention.inspect(self.state, replacement, now=self.now, origin_time=self.now - 95 * DAY)
        self.assertEqual(old["decision"], "review")

    def test_equal_timestamp(self):
        builds = [self.make("newest", 12), self.make("tie-a", 15), self.make("tie-b", 15)]
        rows = [{"id": p.name, "path": str(p), "mtime": p.stat().st_mtime, "owned": True}
                for p in [self.working, *builds]]
        assessments = build_retention.evaluate(self.family, rows, self.now)
        self.assertTrue(all(value["decision"] == "protect" for value in assessments.values()))

    def test_weaker_override(self):
        young = self.make("recent", 4)
        for name in ("newest", "next"):
            self.make(name, 0)
        weak = dict(self.family, keep_count=0, min_days=0)
        self.assertEqual(build_retention.inspect(self.state, young, families=[weak], now=self.now)["decision"],
                         "protect")
        with self.assertRaises(ValueError):
            build_retention.validate([self.family, dict(self.family, channel="other", root=str(self.root / "nested"))])

    @patch.object(recovery, "_idle", return_value=None)
    def test_policy_changed_after_preview(self, _idle):
        eligible = self.make("older", 100)
        self.make("failed-a", 10)
        self.make("failed-b", 9)
        reviewed = build_retention.inspect(self.state, eligible, now=self.now)
        self.assertEqual(reviewed["decision"], "review")
        self.family["min_days"] = 110
        self.publish()
        with self.assertRaisesRegex(ValueError, "retention|working"):
            recovery.quarantine({"path": str(eligible), "kind": "backup", "build_retention": reviewed},
                                self.state / "recovery", "a" * 24)
        self.assertTrue(eligible.is_dir())
