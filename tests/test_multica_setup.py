"""Guided connection setup uses synthetic CLI projections."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import multica_setup as wizard
import queue_core
import queue_worker

A, W, R, X = [f"aaaaaaaa-0000-4000-8000-{i:012d}" for i in range(4)]


class Setup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.output = self.base / "team.json"
        self.calls = []
        self.user = dict(id=A, name="Owner", email="sensitive")
        self.space = dict(id=W, name="Workspace")
        self.runtime = dict(
            id=R,
            name="Worker",
            status="online",
            workspace_id=W,
            owner_id=A,
            metadata="sensitive",
        )
        self.pin = dict(account_id=A, workspace_id=W, runtime_id=R)
        self.profile = dict(version=1, multica_connection=self.pin, worker_roots=[])

    def client(self, args, **opts):
        self.calls.append(args)
        self.assertEqual(args[0], "multica")
        if args[1] == "--workspace-id":
            self.assertEqual(args[2], W)
            args = args[:1] + args[3:]
        self.assertEqual(args[-2:], ["--output", "json"])
        result = {
            "workspace list": [self.space],
            "user profile get": self.user,
            "workspace get": self.space,
            "runtime list": [self.runtime, dict(self.runtime, id=X, status="offline")],
        }
        return subprocess.CompletedProcess(
            args, 0, json.dumps(result[" ".join(args[1:-2])]).encode(), b""
        )

    def interact(self, answers):
        with patch("builtins.input", side_effect=answers), patch("builtins.print"):
            return wizard.interactive(self.client, self.output)

    def test_create_recheck_and_no_overwrite(self):
        self.assertEqual(
            self.interact(
                ["1", "1"]
                + ([""] if sys.platform.startswith("linux") else [])
                + ["yes"]
            ),
            0,
        )
        raw = json.loads(self.output.read_text())
        self.assertEqual(raw, self.profile)
        self.assertEqual(
            queue_core.load_profile(self.output)["multica_connection"], self.pin
        )
        if os.name == "posix":
            self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        self.assertTrue(any(c[1:3] == ["--workspace-id", W] for c in self.calls))
        with self.assertRaises(ValueError):
            wizard.save(self.client, self.pin, [], self.output)
        self.assertEqual(raw, json.loads(self.output.read_text()))

    def test_cancel_no_write(self):
        self.interact(
            ["1", "1"] + ([""] if sys.platform.startswith("linux") else []) + ["no"]
        )
        self.assertFalse(self.output.exists())
        self.interact([EOFError()])
        self.assertFalse(self.output.exists())

    def test_fail_closed_on_mismatch_and_unknown_selection(self):
        for obj, change in [
            (self.user, dict(id=X)),
            (self.runtime, dict(status="offline")),
            (self.runtime, dict(owner_id=X)),
            (self.space, dict(id=X)),
        ]:
            with patch.dict(obj, change), self.assertRaises(ValueError):
                wizard.save(self.client, self.pin, [], self.output)
        for value in [
            dict(self.pin, runtime_id="--help"),
            dict(self.pin, secret="bad"),
            None,
        ]:
            with self.assertRaises(ValueError):
                wizard.validate(value)
        self.assertFalse(self.output.exists())

    def test_refuse_repository_and_overlap(self):
        (self.base / ".git").mkdir()
        (self.base / ".git/HEAD").touch()
        with self.assertRaises(ValueError):
            wizard.save(self.client, self.pin, [], self.output)
        self.assertFalse(self.output.exists())

    def test_mismatched_runtime_stops_live_collection(self):
        with (
            patch("run_archive.run_tool", side_effect=self.client),
            patch("multica_live.collect") as collect,
        ):
            self.runtime["status"] = "offline"
            with self.assertRaises(ValueError):
                queue_worker.scan(
                    dict(self.profile, _multica_live=True, _worker_roots=[{}])
                )
            collect.assert_not_called()

    def test_service_errors_are_actionable_and_redacted(self):
        def bad(args, **opts):
            return subprocess.CompletedProcess(args, 1, b"secret", b"secret")

        with self.assertRaisesRegex(ValueError, "multica login") as caught:
            wizard.discover(bad)
        self.assertNotIn("secret", str(caught.exception))

    def test_live_checks_use_workspace_and_discard_results_after_drift(self):
        profile = dict(self.profile, _multica_live=True, _worker_roots=[{}])

        def scan(p, client):
            wizard.read(client, "runtime", "list")
            p["_scan_cache"]["worker"] = {"status": "passed"}
            self.runtime["status"] = "offline"
            return []

        with (
            patch("run_archive.run_tool", side_effect=self.client),
            patch.object(queue_worker, "_scan", scan),
        ):
            with self.assertRaises(ValueError):
                queue_worker.scan(profile)
        self.assertEqual(profile["_scan_cache"], {})
        self.assertTrue(all(call[1:3] == ["--workspace-id", W] for call in self.calls))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux mounts")
    def test_folder_uses_deepest_mount_and_rejects_overlap(self):
        probe = wizard.worker_roots.LinuxProbe
        mounts = ["1 0 0:1 / / rw", "2 1 0:2 / /data rw"]
        with (
            patch.object(probe, "mountinfo", return_value=mounts),
            patch.object(wizard.worker_roots, "describe") as describe,
        ):
            wizard.folder("/data/work", "scratch")
            describe.assert_called_once_with("/data/work", "/data", "scratch")
        root = dict(
            path=str(self.base),
            mount="/",
            role="scratch",
            host="a" * 64,
            filesystem_id="b" * 64,
        )
        with self.assertRaises(ValueError):
            wizard.check_output(self.output, [root])
        alias = self.base / "link"
        alias.symlink_to(self.base)
        with self.assertRaises(ValueError):
            wizard.check_output(alias / "profile.json", [])
