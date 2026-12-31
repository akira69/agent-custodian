import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import nas_copy as nas


@unittest.skipIf(os.name == "nt", "POSIX NAS paths")
class CopyTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name).resolve()
        self.lib = root / "library"
        self.dest = self.lib / "exports"
        self.dest.mkdir(parents=True)
        (self.lib / ".marker").write_text(json.dumps({"library_id": "demo"}))
        self.source = root / "tested.zip"
        self.source.write_bytes(b"disposable payload")
        parser = argparse.ArgumentParser()
        nas.register(parser.add_subparsers())
        self.opts = parser.parse_args(["nas", "--root", str(self.lib), "--marker", ".marker",
                                       "--library-id", "demo", "--directory", "exports",
                                       "--via", "relay", "--host", "storage"])
        self.corrupt = False

    def simulate(self, args, **kwargs):
        if args[0] == "rsync":
            self.assertIn("--ignore-existing", args)
            path = args[-1].split(":", 1)[1]
            shutil.copyfile(args[-2], path)
            if self.corrupt:
                Path(path).write_bytes(b"wrong")
            return
        remote = shlex.split(shlex.split(args[-1])[0])
        self.assertEqual(remote[:4], ["python3", "-I", "-B", "-c"])
        return subprocess.run([sys.executable, *remote[1:]], capture_output=True, **kwargs)

    def via(self):
        with patch.object(nas.run_archive, "tool_path", return_value="/usr/bin/ssh"), \
                patch.object(nas.run_archive, "run_tool", side_effect=self.simulate):
            return nas.execute(self.opts)

    def test_relay_probe_and_no_replace(self):
        self.assertFalse(self.via()["copied"])
        self.assertEqual(list(self.dest.iterdir()), [])
        self.opts.copy = self.source
        receipt = self.via()
        self.assertEqual(receipt["sha256"], hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertFalse(receipt["authorizes_removal"])
        original = self.source.read_bytes()
        self.source.write_bytes(b"another")
        with self.assertRaises(subprocess.CalledProcessError):
            self.via()
        self.assertEqual((self.dest / self.source.name).read_bytes(), original)

    def test_wrong_library_corruption_and_path_escape(self):
        self.opts.library_id = "other"
        with self.assertRaises(subprocess.CalledProcessError):
            self.via()
        self.opts.library_id = "demo"
        self.opts.copy = self.source
        self.corrupt = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.via()
        self.assertFalse((self.dest / self.source.name).exists())
        self.assertTrue(self.source.exists())
        for value in ("../exports", "x;false", "/exports", "exports/.."):
            self.opts.directory = value
            with self.assertRaises(ValueError):
                self.via()

    def test_mounted_copy_checks_identity_again_before_publication(self):
        self.opts.via = None
        self.opts.host = None
        self.opts.copy = self.source
        with patch.object(nas, "mounted", side_effect=[(-1, 2), (-1, 3)]), self.assertRaises(ValueError):
            nas.execute(self.opts)
        self.assertEqual(list(self.dest.iterdir()), [])
        with patch.object(nas, "mounted", return_value=(-1, 2)):
            self.assertTrue(nas.execute(self.opts)["copied"])
            with self.assertRaises(FileExistsError):
                nas.execute(self.opts)
        self.assertEqual(self.source.read_bytes(), (self.dest / self.source.name).read_bytes())
