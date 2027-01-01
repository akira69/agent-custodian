"""Read-only scan limits, pressure and worker summaries."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

S = Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"
sys.path.insert(0, str(S))
import agent_cleanup
import queue_pressure


@unittest.skipUnless(os.name == "posix", "POSIX queue path fixtures")
class Coverage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "effort"
        self.root.mkdir()

    def scan(self, *args, limit=200000):
        proc = subprocess.run([sys.executable, "-B", S / "agent_cleanup.py", "queue", "space",
                               "--root", self.root, "--json", *args], cwd=self.home, capture_output=True,
                              text=True, env=dict(os.environ, HOME=str(self.home),
                                                  AGENT_CLEANUP_TREE_LIMIT=str(limit)))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertFalse(any(r["action"] or r["savings"] for r in result["items"]))
        return result

    def test_wide_scan_does_not_report_empty_success(self):
        for n in range(4):
            (self.root / str(n)).touch()
        self.assertFalse(self.scan(limit=4)["partial"])
        report = self.scan(limit=3)
        self.assertTrue(report["partial"])
        self.assertIn("too large", report["sources"]["disk"]["error"].lower())
        self.assertIn("3 entries", report["coverage_gaps"][0]["reason"])
        self.assertEqual(report["coverage_gaps"][0]["path"], str(self.root))

    def test_missing_and_unhashed_paths(self):
        for name in ["a", "b"]:
            (self.root / name).write_bytes(b"abc")
        missing = self.home / "absent"
        report = self.scan("--root", missing, "--min-size", "1", "--hash-budget", "0")
        gaps = {g["path"]: g["reason"] for g in report["coverage_gaps"]}
        self.assertIn("not found", gaps[str(missing)].lower())
        self.assertIn("budget", gaps[str(self.root / "b")])

    def test_ticket_shared_objects_and_pins(self):
        left, right = [self.root / name for name in ("IT-506-build", "IT-506-next")]
        for folder in (left, right):
            (folder / "nested/.git/objects").mkdir(parents=True)
        obj = left / "nested/.git/objects/blob"
        obj.write_bytes(b"important")
        os.link(obj, right / "nested/.git/objects/blob")
        (right / ".keep").touch()
        group, = self.scan()["ticket_groups"]
        self.assertEqual((group["ticket"], group["checkouts"], group["pins"]), ("IT-506", 2, 1))
        # Generic scans see the Git markers but must never enter .git.
        self.assertIsNone(group["shared_objects"])
        self.assertEqual(group["verified_restores"], 0)
        self.assertEqual(group["savings"], 0)

    def test_headroom_and_comparison(self):
        old = self.scan("--multica-min-free", "5G", "--target-free", "8G")
        sample, = old["volume_pressure"]
        self.assertEqual(sample["claim_min_bytes"], 5 << 30)
        self.assertEqual(sample["target_bytes"], 8 << 30)
        previous = self.home / "prior.json"
        previous.write_text(json.dumps(old))
        previous.chmod(0o600)
        current, = self.scan("--previous", previous)["volume_pressure"]
        expected = current["free_bytes"] - sample["free_bytes"] if sample["identity"] else None
        self.assertEqual(current["free_delta_bytes"], expected)

    def test_claim_volume_requires_one_match_without_losing_the_review(self):
        from types import SimpleNamespace
        disk = {"free": 4 << 30, "capacity": 100 << 30, "fsid": 42}

        def review(selector, names):
            report = {"space": True, "items": [], "scanned_at": 10}
            cache = {"usage": dict.fromkeys(names, disk), "volumes": names}
            opts = SimpleNamespace(multica_min_free=5 << 30, claim_volume=selector)
            queue_pressure.augment(report, cache, {}, opts)
            return report

        volumes = {"1": "root", "2": "data"}
        for selector, names in [(None, volumes), ("typo", volumes), ("typo", {"1": "root"}),
                                ("root", {"1": "root", "2": "root"}), (None, {})]:
            result = review(selector, names)
            self.assertIn("--claim-volume", result["claim_warning"])
            self.assertIn(result["claim_warning"], list(queue_pressure.lines(result)))
            self.assertEqual(len(result["volume_pressure"]), len(names))
            self.assertTrue(all(v["claim_min_bytes"] is None for v in result["volume_pressure"]))
        result = review("root", volumes)
        self.assertNotIn("claim_warning", result)
        self.assertEqual([v["can_claim_by_disk"] for v in result["volume_pressure"]], [False, None])
        self.assertIn("--claim-volume", self.scan("--multica-min-free", "5G", "--claim-volume", "wrong-root")["claim_warning"])

    def test_distinct_units_and_claim_threshold(self):
        self.assertEqual(queue_pressure.threshold("4.7GB"), 4700000000)
        self.assertEqual(queue_pressure.threshold("5GiB"), 5 << 30)
        from types import SimpleNamespace
        opts = SimpleNamespace(multica_min_free=5 << 30, target_free=8 << 30)
        usage = {"1": {"free": 877395968, "capacity": 100 << 30, "fsid": 42}}
        with patch.object(queue_pressure.sys, "platform", "linux"), patch.object(Path, "read_text", return_value="boot"):
            before, = queue_pressure.pressure(usage, {}, opts, 10)
            self.assertTrue(before["below_claim_minimum"])
            self.assertEqual(before["claim_shortfall_bytes"], 4491313152)
            self.assertEqual(before["shortfall_bytes"], (8 << 30) - 877395968)
            opts.pressure_prior = {"scanned_at": 10, "volume_pressure": [before]}
            usage["1"]["free"] = 7149322240
            after, = queue_pressure.pressure(usage, {}, opts, 11)
            self.assertFalse(after["below_claim_minimum"])
            self.assertEqual(after["free_delta_bytes"], 6271926272)
            usage["1"]["fsid"] = 43
            changed, = queue_pressure.pressure(usage, {}, opts, 12)
            self.assertIsNone(changed["free_delta_bytes"])

    def test_queue_timeout_does_not_look_like_an_empty_folder(self):
        import queue_disk
        with patch.object(queue_disk, "SCAN_SECONDS", 0, create=True):
            scan = queue_disk._Storage(queue_disk.Policy({"roots": [str(self.root)], "_state": str(self.home / "state/q/s")}))
            rows = scan.collect()
        self.assertIn("timed out", rows[0]["reason"])
        self.assertTrue(rows[0]["incomplete"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Local Linux Docker socket")
    def test_builder_is_read_only_and_attributed_to_its_own_volume(self):
        import stat
        from types import SimpleNamespace
        real = Path.lstat
        def socket(path):
            return SimpleNamespace(st_mode=stat.S_IFSOCK) if path.name == "docker.sock" else real(path)
        with patch.object(Path, "lstat", socket), patch.object(agent_cleanup, "run", side_effect=[
                subprocess.CompletedProcess([], 0, str(self.root)),
                subprocess.CompletedProcess([], 0, "Build Cache\t4.7GB (100%)")]) as run:
            row = queue_pressure._docker()
        self.assertEqual(row["bytes"], 4700000000)
        self.assertEqual(row["filesystem_id"], str(self.root.stat().st_dev))
        for call in run.call_args_list:
            self.assertEqual(call.args[0][:3], ["docker", "--host", "unix:///var/run/docker.sock"])
            self.assertNotIn("prune", call.args[0])

    def test_scoped_totals_and_system_candidates_are_separate(self):
        npm = self.home / ".npm/_cacache"
        npm.mkdir(parents=True)
        (npm / "cache").write_bytes(b"example")
        with patch.dict(os.environ, PATH=""):
            report = self.scan("--system-caches")
        self.assertEqual(report["totals"]["cache_review"], 0)
        candidates = {row["provider"]: row for row in report["system_caches"]}
        self.assertEqual(candidates["npm"]["filesystem_id"], str(npm.stat().st_dev))
        self.assertEqual(candidates["npm"]["path"], str(npm))
        self.assertNotIn("action", candidates["npm"])
        self.assertEqual(report["items"], [])

    def test_worker_group_counts_shared_identity_once_and_separates_verified(self):
        report = {"items": [], "review": [], "partial": False}
        checkouts = {}
        for index in ("a", "b"):
            report["items"].append(dict(kind="worker-checkout", id=index, identity=index,
                                        group="issue", path=index, run_id="run", volume="device",
                                        archive={"verified": index == "a"}, reasons=["active_writer"]))
            report["review"].append(dict(id=index, allocated=1024, shared=512, filesystem_id="device"))
            checkouts[index] = {"files": {".git/objects/pack/data.pack": {"identity": [1, 2], "links": 2}}}
        group, = queue_pressure.worker_groups(report, {"checkouts": checkouts})
        self.assertEqual(group["shared_objects"], 1)
        self.assertEqual(group["verified_restores"], 1)
        self.assertEqual(group["allocated_bytes"], 2048)
        self.assertEqual(group["pins"], 1)
        self.assertEqual(group["savings"], 0)

    def test_docker_units(self):
        with patch.object(agent_cleanup.run_archive, "tool_path", return_value="/usr/bin/docker"), \
                patch.object(agent_cleanup, "run", side_effect=[
                    subprocess.CompletedProcess([], 0, "daemon"),
                    subprocess.CompletedProcess([], 0, "Build Cache\t4.7GB (100%)")]):
            item, = agent_cleanup.cache_items("docker")
        self.assertEqual(item["size"], 4700000000)

    def test_duplicate_limit_and_unstarted_roots_are_explicit(self):
        import queue_disk
        for name in ("a", "b", "c", "d"):
            (self.root / name).write_bytes(b"same")
        profile = {"roots": [str(self.root)], "_state": str(self.home / "state/q/s"),
                   "min_bytes": 1, "_hash_budget": 0}
        with patch.object(queue_disk, "MAX_FINDINGS", 2, create=True):
            rows = queue_disk._Storage(queue_disk.Policy(profile)).collect()
        self.assertTrue(any(row["kind"] == "scan-limit" for row in rows))
        next_root = self.home / "later"
        next_root.mkdir()
        report = self.scan("--root", next_root, limit=1)
        self.assertIn(str(next_root), [g["path"] for g in report["coverage_gaps"]])
