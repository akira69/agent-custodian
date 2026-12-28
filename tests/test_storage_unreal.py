import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import storage_unreal as unreal
from storage_dependencies import dependency_evidence


@unittest.skipUnless(os.name == "posix", "POSIX descriptor-relative removal")
class UnrealTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.project = self.base / "Example"
        self.cache = self.project / "Intermediate"
        self.cache.mkdir(parents=True)
        (self.project / "Example.uproject").write_text('{"FileVersion": 3}')
        self.obj = self.cache / "x.o"
        self.obj.write_bytes(b"object")
        for name in ("Content/foo.uasset", "Saved/Autosaves/x.umap", "Build/x.app/x", "Source/x.cpp"):
            path = self.project / name
            path.parent.mkdir(parents=True)
            path.write_bytes(b"preserve")
        for name, result in (
            ("agent_cleanup.process_cwds", []),
            ("agent_cleanup.protected_paths", set()),
            ("run_archive.idle", True),
        ):
            mock = patch(name, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)
        state = patch("agent_cleanup.STATE_DIR", self.base / "state")
        state.start()
        self.addCleanup(state.stop)
        self.age()

    def age(self):
        old = time.time() - 30 * 86400
        for path in [self.project, *self.project.rglob("*")]:
            if not path.is_symlink():
                os.utime(path, (old, old))

    def cli(self, *args):
        parser = argparse.ArgumentParser()
        unreal.register(parser.add_subparsers())
        opts = parser.parse_args(["unreal", "--project", str(self.project), *map(str, args)])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            unreal.command(opts)
        return json.loads(out.getvalue())

    def test_preview_and_apply(self):
        ddc = self.project / "DerivedDataCache"
        ddc.mkdir()
        (ddc / "key.udd").write_bytes(b"cache")
        self.age()
        preview = self.cli()
        self.assertTrue(self.obj.exists())
        self.assertEqual(len(preview["eligible"]), 2, preview)
        result = self.cli("--apply", "--approve", preview["approval_digest"])
        self.assertIsInstance(result["free_bytes_delta"], int)
        self.assertFalse(self.cache.exists())
        self.assertFalse(ddc.exists())
        for name in ("Content/foo.uasset", "Saved/Autosaves/x.umap", "Build/x.app/x", "Source/x.cpp"):
            self.assertEqual((self.project / name).read_bytes(), b"preserve")

    def test_changed_content_invalidates_approval(self):
        approval = self.cli()["approval_digest"]
        with self.assertRaises(ValueError):
            self.cli("--apply")
        self.obj.write_text("new")
        self.age()
        with self.assertRaises(ValueError):
            self.cli("--apply", "--approve", approval)
        self.assertTrue(self.obj.exists())

    def test_open_after_approval(self):
        preview = self.cli()
        with patch("run_archive.idle", side_effect=[True, False]), self.assertRaises(ValueError):
            self.cli("--apply", "--approve", preview["approval_digest"])
        self.assertTrue(self.obj.exists())

    def test_no_descriptor_or_unsafe_age(self):
        with self.assertRaises(ValueError):
            self.cli("--min-age-days", 0)
        (self.project / "Example.uproject").unlink()
        self.age()
        self.assertFalse(self.cli()["eligible"])

    def test_holds(self):
        for flag in ("--active", "--pin"):
            self.assertFalse(self.cli(flag, self.obj)["eligible"])
        with patch("run_archive.idle", return_value=False):
            self.assertFalse(self.cli()["eligible"])
        with patch("agent_cleanup.process_cwds", return_value=None):
            self.assertFalse(self.cli()["eligible"])
        (self.project / "Source/x.cpp").touch()
        self.assertFalse(self.cli()["eligible"])
        (self.project / ".keep").touch()
        self.age()
        self.assertFalse(self.cli()["eligible"])

    def test_packaged_tree_is_protected_even_if_explicit(self):
        bundle = self.base / "Packaged.app"
        bundle.mkdir()
        self.project = self.project.rename(bundle / self.project.name)
        self.age()
        self.assertFalse(self.cli()["eligible"])

    def test_autosave_tree_is_protected_even_if_explicit(self):
        saved = self.base / "Saved" / "Autosaves"
        saved.mkdir(parents=True)
        self.project = self.project.rename(saved / self.project.name)
        self.age()
        self.assertFalse(self.cli()["eligible"])

    def test_unsafe_entries(self):
        for name in ("orig.uasset", "script.py", "work.blend", "x.app", ".pin", "autosave.umap"):
            item = self.cache / name
            item.touch()
            self.age()
            self.assertFalse(self.cli()["eligible"], name)
            item.unlink()
        link = self.cache / "linked.o"
        link.symlink_to(self.obj)
        self.age()
        self.assertFalse(self.cli()["eligible"])
        link.unlink()
        os.link(self.obj, link)
        self.age()
        self.assertFalse(self.cli()["eligible"])

    def test_approval_binds_scan_scope(self):
        scripts = self.base / "tools"
        scripts.mkdir()
        preview = self.cli("--dev-root", scripts)
        (scripts / "build.sh").write_text(str(self.cache))
        with self.assertRaises(ValueError):
            self.cli("--apply", "--approve", preview["approval_digest"])
        self.assertTrue(self.obj.exists())

    def test_dependencies(self):
        scripts = self.base / "tools"
        scripts.mkdir()
        image = self.base / "dev.qcow2"
        (scripts / "history.md").write_text(str(image))
        historical = dependency_evidence(image, [scripts])
        self.assertTrue(historical["historical"])
        self.assertFalse(historical["blockers"])
        (scripts / "launch.sh").write_text("qemu dev.qcow2")
        current = dependency_evidence(image, [scripts])
        self.assertTrue(current["current"])
        self.assertTrue(current["blockers"])
        self.assertTrue(dependency_evidence(image, [self.base / "missing"])["blockers"])
        (scripts / "build.sh").write_text(str(self.cache))
        self.assertFalse(self.cli("--dev-root", scripts)["eligible"])
