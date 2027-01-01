"""Synthetic dispatch estimates. Never open a real worker directory."""

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"
sys.path.insert(0, str(SCRIPTS))
import queue_accounting
import queue_capacity
import queue_cli
import queue_core
import worker_roots


class Peak(unittest.TestCase):
    def test_reuse_advisory_only(self):
        request = dict(self.request, owner="one", milestone="build", revision="tip",
                       checkouts=[{"owner": "one", "milestone": "build", "revision": "tip"}])
        report = queue_capacity.estimate(request, self.volumes, [])
        self.assertEqual(report["reuse_advisory"], "Check the existing checkout is suitable and idle before reuse.")
        self.assertEqual(report["volumes"]["work"]["required"], 500)

    def setUp(self):
        self.request = {"writes": {"work": {"build": 500}}}
        self.volumes = {"work": {"free": 1000, "headroom": 200}}
        self.busy = {"id": "job", "volume": "work", "bytes": 400, "expires_at": 4102444800}

    def test_disk_minimum_is_independent_of_online_and_target_headroom(self):
        self.volumes["work"].update(claim_minimum=1001, online=True)
        below = queue_capacity.estimate(self.request, self.volumes, [])["volumes"]["work"]
        self.assertFalse(below["can_claim_by_disk"])
        self.volumes["work"]["claim_minimum"] = 1000
        equal = queue_capacity.estimate(self.request, self.volumes, [])["volumes"]["work"]
        self.assertTrue(equal["can_claim_by_disk"])

    def test_combined_peak(self):
        report = queue_capacity.estimate(self.request, self.volumes, [self.busy, self.busy.copy()])
        self.assertEqual(report["limiting_volume"], "work")
        row = report["volumes"]["work"]
        available, required, shortfall = row["available"], row["required"], row["shortfall"]
        assert available == 800 and required == 900 and shortfall == 100
        self.assertEqual(row["status"], "insufficient")

    def test_all_writes_overlap_on_their_own_volume(self):
        writes = {"input": 1, "checkout": 2, "build": 4, "scratch": 8, "staging": 16, "restore": 32}
        self.request["writes"]["other"] = writes
        self.volumes["other"] = {"free": 50, "headroom": 5}
        report = queue_capacity.estimate(
            self.request, self.volumes, [self.busy, dict(self.busy, volume="other")]
        )
        self.assertEqual(report["limiting_volume"], "other")
        self.assertEqual(report["volumes"]["other"]["required"], 463)
        self.assertEqual(report["volumes"]["other"]["shortfall"], 418)
        self.assertIn("overlap", report["assumption"])

    def test_missing_telemetry_and_stale_reservations(self):
        for volumes in ({}, {"work": {"free": 1200}}, {"work": {"headroom": 10}}):
            row = queue_capacity.estimate(self.request, volumes, [])["volumes"]["work"]
            self.assertEqual(row["status"], "unknown")
            self.assertIsNone(row["shortfall"])
        stale = dict(self.busy, expires_at=1)
        row = queue_capacity.estimate(self.request, self.volumes, [stale])["volumes"]["work"]
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(row["required"], 900)
        self.assertEqual(row["stale"], ["job"])

    def test_verified_reusable_input_and_redundant_checkout(self):
        request = {
            "writes": {"work": {"input": 900, "checkout": 50}},
            "revision": "r2",
            "owner": "one",
            "milestone": "build",
            "checkouts": [{"owner": "one", "milestone": "build", "revision": "r2"}],
        }
        source = {"revision": "r2", "read_only": True, "verified": True}
        for candidate, avoided in [
            (source, 900),
            (dict(source, revision="r1"), 0),
            (dict(source, read_only=False), 0),
            (dict(source, verified=1), 0),
        ]:
            report = queue_capacity.estimate(dict(request, reusable_input=candidate), self.volumes, [])
            row = report["volumes"]["work"]
            self.assertEqual(row["required"], 950)
            self.assertEqual(row["shortfall"], 150)
            self.assertEqual(row["reusable"], avoided)
            self.assertTrue(report["redundant_clone"])
        self.assertFalse(
            queue_capacity.estimate(dict(request, owner="two"), self.volumes, [])["redundant_clone"]
        )

    def test_never_bank_reclaimable_bytes_or_unknown_sharing(self):
        summary = queue_accounting.summarize(
            [
                {
                    "filesystem_id": "work",
                    "logical": 1400,
                    "allocated": 1200,
                    "shared": 0,
                    "eligible": 400,
                    "sharing_unknown": True,
                }
            ]
        )
        volumes = summary["volumes"]
        volumes["work"].update(self.volumes["work"])
        row = queue_capacity.estimate(self.request, volumes, [self.busy])["volumes"]["work"]
        self.assertEqual(row["available"], 800)
        self.assertTrue(row["sharing_unknown"])
        self.assertEqual(row["allocated"], 1200)

    def test_invalid_data_does_not_reduce_peak(self):
        for amount in (-1, True, 3.5):
            with self.assertRaises(ValueError):
                queue_capacity.estimate({"writes": {"work": {"input": amount}}}, self.volumes, [])
        with self.assertRaises(ValueError):
            queue_capacity.estimate({"writes": {"work": {"typo": 5}}}, self.volumes, [])
        with self.assertRaises(ValueError):
            queue_capacity.estimate(self.request, self.volumes, [self.busy, dict(self.busy, bytes=1)])


class CapacityCLI(unittest.TestCase):
    def test_obsolete_reservation_remains_visible_with_valid_request(self):
        valid, obsolete = "a" * 64, "b" * 64
        data = {
            "writes": {valid: {"build": 500}},
            "volumes": {valid: {"headroom": 200}},
            "reservations": [{"id": "expired", "volume": obsolete, "bytes": 400, "expires_at": 1}],
        }
        with patch.object(queue_capacity, "_free", return_value={valid: 1000}):
            report = queue_capacity.snapshot({"worker_roots": [{"filesystem_id": valid}]}, data)
        self.assertTrue(report["partial"])
        self.assertEqual(report["capacity"]["limiting_volume"], valid)
        rows = report["capacity"]["volumes"]
        self.assertEqual(rows[valid]["status"], "fits")
        self.assertEqual(rows[valid]["required"], 500)
        self.assertEqual(rows[obsolete]["status"], "unknown")
        self.assertEqual(rows[obsolete]["stale"], ["expired"])
        self.assertEqual(sum(rows[obsolete]["writes"].values()), 0)
        self.assertEqual(rows[obsolete]["required"], 400)
        self.assertIsNone(rows[obsolete]["shortfall"])

    def test_shared_pool_does_not_offer_free_bytes_twice(self):
        @contextlib.contextmanager
        def pin(spec):
            fs = spec["filesystem_id"]
            yield {"filesystem_id": fs, "identity": (1, fs, 1), "lineage": (1,), "pool_id": "synthetic"}, 5

        profile = {"worker_roots": [{"filesystem_id": fs} for fs in ("one", "two")]}
        data = {
            "writes": {"one": {"build": 700}, "two": {"build": 700}},
            "volumes": {"one": {"headroom": 0}, "two": {"headroom": 0}},
            "reservations": [],
        }
        with (
            patch.object(worker_roots, "pinned", pin),
            patch.object(
                os, "fstatvfs", return_value=SimpleNamespace(f_frsize=10, f_bavail=100), create=True
            ),
        ):
            report = queue_capacity.snapshot(profile, data)
            self.assertTrue(report["partial"])
            self.assertTrue(all(row["status"] == "unknown" for row in report["capacity"]["volumes"].values()))
            del data["writes"]["two"]
            data["reservations"].append({"id": "j", "volume": "two", "bytes": 700, "expires_at": 4102444800})
            self.assertTrue(queue_capacity.snapshot(profile, data)["partial"])

    def test_read_only_report_binds_telemetry_to_enrollment(self):
        fs = "a" * 64
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            profile, request = base / "profile", base / "request"
            root = {
                "host": "b" * 64,
                "path": str(base / "worker" / "jobs"),
                "mount": str(base / "worker"),
                "role": "jobs",
                "filesystem_id": fs,
            }
            profile.write_text(json.dumps({"version": 1, "worker_roots": [root]}))
            request.write_text(
                json.dumps(
                    {"writes": {fs: {"scratch": 500}}, "volumes": {fs: {"headroom": 200}}, "reservations": []}
                )
            )
            for path in (profile, request):
                path.chmod(0o600)
            parser = argparse.ArgumentParser()
            queue_cli.register(parser.add_subparsers())
            args = ["queue", "capacity", "--profile", str(profile), "--request", str(request)]

            def invoke(fmt):
                out = io.StringIO()
                with (
                    contextlib.redirect_stdout(out),
                    patch.object(queue_core, "run", side_effect=AssertionError),
                ):
                    self.assertEqual(queue_cli.command(parser.parse_args(args + [fmt]), base / "state"), 0)
                return out.getvalue()

            @contextlib.contextmanager
            def pin(spec):
                self.assertEqual(spec, root)
                yield {"filesystem_id": fs, "identity": (1, 1, 1), "lineage": (1,)}, 55

            with (
                patch.object(worker_roots, "pinned", pin),
                patch.object(
                    os, "fstatvfs", return_value=SimpleNamespace(f_frsize=10, f_bavail=100), create=True
                ) as usage,
            ):
                report = json.loads(invoke("--json"))
                usage.assert_called_once_with(55)
                self.assertTrue(report["advisory"])
                self.assertEqual(report["items"], [])
                self.assertEqual(report["capacity"]["volumes"][fs]["available"], 800)
                self.assertIn('"limiting_volume":"' + fs + '"', invoke("--html"))
            with patch.object(worker_roots, "pinned", side_effect=worker_roots.Hold("mount_changed")):
                row = json.loads(invoke("--json"))["capacity"]["volumes"][fs]
                self.assertEqual(row["status"], "unknown")
            self.assertEqual(set(base.iterdir()), {profile, request})
