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
import queue_cli
import queue_core
import worker_roots as wr


class Profiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.profile = Path(tmp.name).resolve() / "profile.json"
        self.mount = self.profile.parent / "build"
        self.root = self.mount / "worker"
        self.root.mkdir(parents=True)
        self.spec = dict(
            host="a" * 64, path=str(self.root), mount=str(self.mount), filesystem_id="b" * 64, role="scratch"
        )

    def load(self, **config):
        self.profile.write_text(json.dumps(dict(version=1, **config)))
        self.profile.chmod(0o600)
        return queue_core.load_profile(self.profile)

    def test_opt_in(self):
        self.assertNotIn("worker_roots", self.load(multica=True))
        self.assertEqual(self.load(worker_roots=[self.spec])["worker_roots"], [self.spec])

    def test_reject_ambiguous_enrollment(self):
        for invalid in (
            None,
            {},
            [None],
            [self.spec, self.spec],
            [self.spec, dict(self.spec, path=str(self.root / "nested"))],
            [dict(self.spec, host="")],
            [dict(self.spec, role=False)],
            [dict(self.spec, filesystem_id="unknown")],
            [dict(self.spec, extra=0)],
            [dict(self.spec, path=str(self.root) + "/../redirect")],
            [dict(self.spec, mount=str(self.root / "child"))],
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.load(worker_roots=invalid)


class SyntheticLinux(wr.LinuxProbe):
    """Model mountinfo and descriptor mount IDs, leaving directory opens real."""

    def __init__(self, mount):
        self.mount = mount
        self.kind = "ext4"
        self.mount_number = 2
        self.boot = "1" * 32
        self.nested = None
        self.ids = {mount.stat().st_ino, (mount / "worker").stat().st_ino}

    def host(self):
        return "a" * 64

    def boot_id(self):
        return self.boot

    def mount_id(self, fd):
        return self.mount_number if os.fstat(fd).st_ino in self.ids else 1

    def mountinfo(self):
        dev = self.mount.stat().st_dev
        pair = f"{os.major(dev)}:{os.minor(dev)}"
        system = Path("/").stat().st_dev
        rows = [f"1 0 {os.major(system)}:{os.minor(system)} / / rw - ext4 /dev/a rw"]
        if self.mount_number != 1:
            rows.append(f"{self.mount_number} 1 {pair} / {self.mount} rw - {self.kind} /dev/b rw")
        if self.nested:
            rows.append(f"3 2 {pair} /data {self.nested} rw - ext4 /dev/b rw")
        return rows


@unittest.skipUnless(sys.platform.startswith("linux"), "descriptor mount IDs require Linux")
class Enrollment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mount = Path(tmp.name).resolve() / "build"
        self.root = self.mount / "worker"
        self.root.mkdir(parents=True)
        self.probe = SyntheticLinux(self.mount)
        self.spec = wr.describe(self.root, self.mount, "scratch", self.probe)

    def test_enrolled_volume(self):
        enrolled = wr.resolve(self.spec, self.probe)
        self.assertEqual(enrolled["volume"], "build")
        self.assertEqual(enrolled["root"], str(self.root))
        self.assertEqual(enrolled["boundary"], str(self.mount))
        self.assertEqual(enrolled["role"], "scratch")
        self.assertFalse(enrolled["hold"])
        self.probe.mount_number = 4
        original = os.open

        def guard(name, *args, **kwargs):
            if Path(name).name == "worker":
                self.fail("opened a descendant on the replaced mount")
            return original(name, *args, **kwargs)

        with patch.object(os, "open", guard):
            replaced = wr.resolve(self.spec, self.probe)
        self.assertEqual(replaced["hold"], "mount_changed")

    def test_missing_mount_with_surviving_directory(self):
        self.probe.mount_number = 1
        self.assertEqual(wr.resolve(self.spec, self.probe)["hold"], "mount_missing")

    def test_redirected_ancestor(self):
        actual = self.mount.rename(self.mount.with_name("actual"))
        self.mount.symlink_to(actual)
        self.assertTrue(wr.resolve(self.spec, self.probe)["hold"])

    def test_same_device_nested_bind(self):
        self.probe.nested = self.root / "nested"
        self.probe.nested.mkdir()
        self.assertEqual(wr.resolve(self.spec, self.probe)["hold"], "unexpected_mount")

    def test_undeclared_crossing(self):
        self.probe.mount_number = 1
        spec = wr.describe(self.root, Path("/"), "jobs", self.probe)
        self.assertEqual(wr.resolve(spec, self.probe)["volume"], "system")
        self.probe.mount_number = 2
        self.assertEqual(wr.resolve(spec, self.probe)["hold"], "unexpected_mount")

    def test_installation_reboot_and_network_filesystem(self):
        self.assertEqual(wr.resolve(dict(self.spec, host="c" * 64), self.probe)["hold"], "host_changed")
        self.probe.boot = "2" * 32
        self.assertEqual(wr.resolve(self.spec, self.probe)["hold"], "mount_changed")
        self.probe.kind = "nfs4"
        self.assertEqual(wr.resolve(self.spec, self.probe)["hold"], "unsupported_filesystem")

    def test_root_stays_pinned_and_replacement_invalidates_observation(self):
        before = self.root.stat().st_ino
        with self.assertRaisesRegex(ValueError, "root_changed"):
            with wr.pinned(self.spec, self.probe) as (_, fd):
                self.root.rename(self.mount / "old")
                self.root.mkdir()
                self.probe.ids.add(self.root.stat().st_ino)
                self.assertEqual(os.fstat(fd).st_ino, before)

    def test_refresh_holds_worker_paths_and_invalidates_changed_mount(self):
        profile = dict(
            worker_roots=[self.spec],
            managed_roots=[],
            protected_paths=[],
            _state=str(self.mount.parent / "state"),
            _github=False,
        )

        def scan(profile):
            return [
                dict(
                    kind="generated",
                    name="example",
                    path=str(self.root / "example"),
                    status="ready",
                    action="quarantine",
                    reason="example",
                    recovery="example",
                    group="example",
                    volume="",
                    bytes=1,
                    savings=1,
                )
            ]

        modules = dict(
            queue_disk=SimpleNamespace(scan=scan),
            queue_worker=SimpleNamespace(scan=lambda profile: []),
            queue_git=SimpleNamespace(scan=lambda profile, github: []),
            queue_archive=SimpleNamespace(scan=lambda profile: []),
        )
        with patch.dict(sys.modules, modules), patch.object(wr, "LinuxProbe", return_value=self.probe):
            self.probe.mount_number = 4
            rows, sources = queue_core._collect(profile)
            self.assertFalse(any(src["error"] for src in sources.values()))
            self.assertEqual(rows[0]["action"], "")
            profile["_multica_live"] = True
            self.probe.mount_number = 2
            rows, sources = queue_core._collect(profile)
            self.assertFalse(any(src["error"] for src in sources.values()))
            self.assertEqual(rows[0]["action"], "")
            self.probe.mount_number = 4
            rows, sources = queue_core._collect(profile)
            self.assertIn("mount_changed", sources["worker"]["error"])
            self.assertEqual(rows, [])

    def test_cli_fragment(self):
        parser = argparse.ArgumentParser()
        queue_cli.register(parser.add_subparsers())
        opts = parser.parse_args(
            [
                "queue",
                "worker-root",
                "--path",
                str(self.root),
                "--mount",
                str(self.mount),
                "--role",
                "scratch",
            ]
        )
        output = io.StringIO()
        with patch.object(wr, "LinuxProbe", return_value=self.probe), contextlib.redirect_stdout(output):
            self.assertEqual(queue_cli.command(opts, None), 0)
        self.assertEqual(json.loads(output.getvalue()), self.spec)
