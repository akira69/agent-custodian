"""Discovery and classification of test runtimes, installers and Unreal output."""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import build_evidence
import queue_core
from queue_disk_policy import Policy

CLI = Path(__file__).resolve().parents[1] / "skills/cleanup/scripts/agent_cleanup.py"


class BuildFamily(unittest.TestCase):
    def test_recent_allocation_is_unique_and_older_working_build_is_protected(self):
        family = dict(project="game", target="Game", channel="test", platform="macOS",
                      architecture="arm64", root="/build")
        candidates = [
            dict(family=family, path="/build/nested/old", bundle_id="org.example.Game",
                 revision="a", packaged_ns=1, allocations={"shared": 4096}),
            dict(family=family, path="/build/new", bundle_id="org.example.Game",
                 revision="b", packaged_ns=2, allocations={"shared": 4096, "new": 4096}),
            dict(family=family, path="/build/next", bundle_id="org.example.Game",
                 revision=None, packaged_ns=3, allocations={"next": 4096}),
            dict(family=dict(family, architecture="x64"), path="/build/other",
                 bundle_id="org.example.Game", packaged_ns=4),
        ]
        summary = build_evidence.family_summary(candidates, family, {"/build/nested/old"})
        self.assertEqual(len(summary["members"]), 3)
        self.assertIn("/build/nested/old", summary["protected"])
        self.assertIn("possible_reuse", summary["reasons"])
        self.assertEqual(summary["recent_bytes"], 12288)


@unittest.skipUnless(os.name == "posix", "POSIX file identities")
class BuildEvidence(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.root = self.home / "workspace"
        self.root.mkdir()
        self.policy = Policy({"_state": str(self.home / "state/queue/test"), "roots": [str(self.root)]})
        self.policy.cwds, self.policy.missing = set(), False

    def scan(self, **extra):
        profile = self.home / "profile.json"
        profile.write_text(json.dumps({"version": 1, "roots": [str(self.root)], **extra}))
        profile.chmod(0o600)
        report = subprocess.run(
            [sys.executable, "-B", CLI, "queue", "scan", "--profile", profile, "--json"],
            cwd=self.home, env=dict(os.environ, HOME=str(self.home), XDG_STATE_HOME=str(self.home / "state")),
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(report.returncode, 0, report.stderr)
        return json.loads(report.stdout)

    def put(self, path, content=b"fixture"):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def test_versioned_test_runtime(self):
        app = self.put(".vscode-test/vscode-linux-x64-1.100.0/resources/app/product.json")
        profile_data = self.put(".vscode-test/user-data/settings.json")
        report = self.scan()
        by_path = {r["path"]: r for r in report["storage_review"]["rows"]}
        runtime = app.parents[2]
        self.assertIn(str(runtime), by_path)
        self.assertEqual(by_path[str(runtime)]["category"], "test-runtime")
        self.assertNotEqual(by_path[str(runtime)]["disposition"], "ready")
        self.assertFalse(any(r["category"] == "test-runtime" and r["path"] == str(profile_data.parent)
                             for r in by_path.values()))

    def test_installer_extra_member(self):
        archive = self.root / "editor-install.zip"
        with zipfile.ZipFile(archive, "w") as stream:
            stream.writestr("tool", b"tool")
            stream.writestr(".complete", b"")
        entry = {"path": str(archive), "kind": "installer", "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                 "members": ["tool"]}
        report = self.scan(build_reviews=[entry])
        row, = [r for r in report["storage_review"]["rows"] if r["category"] == "installer"]
        self.assertEqual(row["disposition"], "rebuildable")
        with zipfile.ZipFile(archive, "a") as stream:
            stream.writestr("private.dat", b"unique")
        entry["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        report = self.scan(build_reviews=[entry])
        row, = [r for r in report["storage_review"]["rows"] if r["category"] == "installer"]
        self.assertEqual(row["disposition"], "hold")
        self.assertEqual(report["totals"]["savings"], 0)

    def test_mixed_unreal_project(self):
        self.put("game/game.uproject", b'{"FileVersion":3}')
        object_file = self.put("game/Intermediate/object.o")
        self.put("game/Binaries/runner")
        self.put("game/Saved/Autosaves/changes")
        self.put("game/Source/main.cpp")
        report = self.scan()
        by_path = {r["path"]: r for r in report["storage_review"]["rows"]}
        cache = str(object_file.parent)
        self.assertIn(cache, by_path)
        self.assertEqual(by_path[cache]["category"], "unreal-intermediate")
        for name in ("Binaries", "Saved", "Source"):
            self.assertEqual(by_path[str(object_file.parents[1] / name)]["disposition"], "hold")
        self.assertEqual(report["totals"]["savings"], 0)

    def test_busy_build_tool(self):
        try:
            import build_evidence
        except ImportError:
            self.fail("Build evidence unavailable")
        cache = self.put(".vscode-test/vscode-linux-x64-1.100.0/tool").parent
        self.policy.cwds = [str(cache)]
        result = build_evidence.classify(cache, {"category": "test-runtime"}, self.policy)
        self.assertTrue(result["holds"])

    @unittest.skipUnless(shutil.which("git"), "Git index available")
    def test_tracked_builds_are_held_even_with_matching_reference(self):
        archive = self.root / "editor-install.zip"
        with zipfile.ZipFile(archive, "w") as stream:
            stream.writestr("tool", b"tool")
        runtime_file = self.put(".vscode-test/vscode-linux-x64-1.100.0/resources/app/product.json")
        runtime = runtime_file.parents[2]
        reference = self.home / "runtime-reference"
        shutil.copytree(runtime, reference)
        for args in (["init", "-q"], ["add", "--", str(archive), str(runtime)]):
            subprocess.run(["git", "-C", self.root, *args], check=True, capture_output=True)
        report = self.scan(build_reviews=[
            {"path": str(archive), "kind": "installer", "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
             "members": ["tool"]},
            {"path": str(runtime), "kind": "test-runtime", "reference": str(reference)},
        ])
        found = [r for r in report["storage_review"]["rows"] if r["category"] in {"installer", "test-runtime"}]
        self.assertEqual(len(found), 2)
        for row in found:
            self.assertEqual(row["disposition"], "hold", row)
            self.assertTrue(any("Tracked " in reason for reason in row["holds"]), row)
        self.assertTrue(archive.exists())
        self.assertTrue(runtime_file.exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux proc evidence")
    def test_activity_check_holds_open_runtime_without_recursive_walk(self):
        import build_evidence

        tool = self.put(".vscode-test/vscode-linux-x64-1.100.0/tool")
        runtime = tool.parent
        reference = self.home / "runtime-reference"
        shutil.copytree(runtime, reference)
        observation = {"category": "test-runtime", "info": runtime.lstat(),
                       "reference": {"kind": "test-runtime", "reference": str(reference)}}
        from queue_disk_policy import review_idle

        with self.fixture_process(), patch(
            "run_archive.idle", side_effect=AssertionError("recursive tree activity check")
        ):
            self.assertTrue(review_idle(runtime))
            with tool.open("rb"):
                result = build_evidence.classify(runtime, observation, self.policy)
            self.assertFalse(result["rebuildable"])
            self.assertTrue(result["holds"])
            self.assertTrue(build_evidence.classify(runtime, observation, self.policy)["rebuildable"])
            with patch("queue_disk_policy.ACTIVITY_ENTRIES", 0):
                self.assertFalse(review_idle(runtime))

    def fixture_process(self):
        real_scandir = os.scandir

        @contextmanager
        def visible_fixture_process(path):
            if path == "/proc":
                pid = str(os.getpid())
                yield iter([SimpleNamespace(name=pid, path=f"/proc/{pid}")])
            else:
                with real_scandir(path) as entries:
                    yield entries

        return patch("queue_disk_policy.os.scandir", side_effect=visible_fixture_process)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux proc evidence")
    def test_runtime_holds_open_inode_reported_under_another_mount_path(self):
        import build_evidence

        tool = self.put(".vscode-test/vscode-linux-x64-1.100.0/tool")
        runtime = tool.parent
        reference = self.home / "runtime-reference"
        shutil.copytree(runtime, reference)
        observation = {"category": "test-runtime", "info": runtime.lstat(),
                       "reference": {"kind": "test-runtime", "reference": str(reference)}}
        real_readlink = os.readlink
        with tool.open("rb") as opened, self.fixture_process():
            descriptor = os.fsencode(f"/proc/{os.getpid()}/fd/{opened.fileno()}")

            def reported_path(path, *args, **kwargs):
                if path == descriptor:
                    return os.fsencode(self.home / "alternate-mount/tool")
                return real_readlink(path, *args, **kwargs)

            with patch("queue_disk_policy.os.readlink", side_effect=reported_path):
                result = build_evidence.classify(runtime, observation, self.policy)
        self.assertFalse(result["rebuildable"], result)
        self.assertTrue(result["holds"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux proc evidence")
    def test_mapping_holds_when_kernel_and_inventory_devices_differ(self):
        from queue_disk_policy import review_idle

        tool = self.put("runtime/tool")
        info = tool.stat()
        mapping = Path(f"/proc/{os.getpid()}/maps")
        real_open = Path.open
        mapped = f"1000-2000 r--p 00000000 00:00 {info.st_ino} /alternate-mount/tool\n".encode()

        def reported_maps(path, *args, **kwargs):
            if path == mapping:
                return io.BytesIO(mapped)
            return real_open(path, *args, **kwargs)

        with self.fixture_process(), patch.object(Path, "open", reported_maps):
            self.assertFalse(review_idle(tool.parent, identities={(info.st_dev, info.st_ino)}))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux proc evidence")
    def test_activity_does_not_stat_process_handles(self):
        from queue_disk_policy import review_idle

        tool = self.put("runtime/tool")
        unrelated = self.put("unrelated/tool")
        info = tool.stat()
        identities = {(info.st_dev, info.st_ino)}
        real_stat = os.stat
        real_open = Path.open
        proc = Path(f"/proc/{os.getpid()}")

        def prevent_handle_stat(path, *args, **kwargs):
            path = Path(os.fsdecode(path))
            if path.parent in {proc, proc / "fd"}:
                raise AssertionError(f"stat would follow an unrelated process handle: {path}")
            return real_stat(path, *args, **kwargs)

        with unrelated.open("rb") as opened, self.fixture_process():
            with patch("queue_disk_policy.os.stat", side_effect=prevent_handle_stat):
                self.assertTrue(review_idle(tool.parent, identities=identities))
            unreadable = proc / "fdinfo" / str(opened.fileno())

            for error in (PermissionError, FileNotFoundError):
                with self.subTest(error=error.__name__):
                    def unavailable_fdinfo(path, *args, exc_type=error, **kwargs):
                        if path == unreadable:
                            raise exc_type(path)
                        return real_open(path, *args, **kwargs)

                    with patch.object(Path, "open", unavailable_fdinfo):
                        self.assertFalse(review_idle(tool.parent, identities=identities))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux proc evidence")
    def test_activity_does_not_open_process_magic_links(self):
        from queue_disk_policy import review_idle

        tool = self.put("runtime/tool")
        info = tool.stat()
        proc = Path(f"/proc/{os.getpid()}")
        real_open = os.open
        real_readlink = os.readlink
        identities = {(info.st_dev, info.st_ino)}

        def prevent_handle_open(path, *args, **kwargs):
            path = Path(os.fsdecode(path))
            if path.parent == proc / "fd" or (path.parent == proc and path.name in {"cwd", "root", "exe"}):
                raise AssertionError(f"open would follow a process magic link: {path}")
            return real_open(path, *args, **kwargs)

        def removed_cwd(path, *args, **kwargs):
            if path == os.fsencode(proc / "cwd"):
                return b"/remote/workdir (deleted)"
            return real_readlink(path, *args, **kwargs)

        with self.fixture_process(), patch("queue_disk_policy.os.open", side_effect=prevent_handle_open):
            self.assertTrue(review_idle(tool.parent, identities=identities))
            with patch("queue_disk_policy.os.readlink", side_effect=removed_cwd):
                self.assertFalse(review_idle(tool.parent, identities=identities))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux proc evidence")
    def test_activity_holds_process_directory_under_bind_alias(self):
        from queue_disk_policy import review_idle

        tool = self.put("runtime/current/tool")
        runtime = tool.parents[1]
        info = tool.stat()
        proc = Path(f"/proc/{os.getpid()}")
        runtime_root = os.fsencode(runtime)
        base_mountinfo = (
            b"1 0 0:1 / / rw - ext4 /dev/fixture rw\n"
            b"2 1 0:1 " + runtime_root + b" /alternate\\040mount rw - ext4 /dev/fixture rw\n"
        )
        real_open = Path.open
        real_readlink = os.readlink

        def reported_mounts(path, *args, **kwargs):
            if path == Path("/proc/self/mountinfo"):
                return io.BytesIO(mountinfo)
            return real_open(path, *args, **kwargs)

        overmount = b"3 2 0:2 / /alternate\\040mount/current rw - tmpfs tmpfs rw\n"
        for name in ("cwd", "root"):
            def reported_path(path, *args, **kwargs):
                if path == os.fsencode(proc / name):
                    return b"/alternate mount/current"
                return real_readlink(path, *args, **kwargs)

            for overmounted, mountinfo in ((False, base_mountinfo), (True, base_mountinfo + overmount)):
                with self.subTest(name=name, overmounted=overmounted):
                    with self.fixture_process(), patch.object(Path, "open", reported_mounts), patch(
                        "queue_disk_policy.os.readlink", side_effect=reported_path
                    ):
                        self.assertFalse(review_idle(runtime, identities={(info.st_dev, info.st_ino)}))

    def test_unknown_profile_entry_rejected(self):
        path = self.home / "profile.json"
        path.write_text(json.dumps({"version": 1, "build_reviews": [{"path": "relative", "kind": "installer"}]}))
        path.chmod(0o600)
        with self.assertRaises(ValueError):
            queue_core.load_profile(path)
