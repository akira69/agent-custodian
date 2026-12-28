import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"
sys.path.insert(0, str(SCRIPTS))
import storage_cli
import storage_transfer


class StorageCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = self.root / "archive"
        self.store.mkdir()
        self.source = self.root / "sample"
        self.source.write_bytes(b"guest" * 10000)
        self.digest = hashlib.sha256(self.source.read_bytes()).hexdigest()

    def archive(self):
        with patch("run_archive.volume", return_value=(self.store, -1, 1)):
            return storage_transfer.archive_file(self.source, self.store)

    def invoke(self, *args):
        return subprocess.run([sys.executable, SCRIPTS / "agent_cleanup.py", "storage", *args],
                              capture_output=True, text=True)

    def test_installed_actions(self):
        result = self.invoke("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        for action in ("archive", "restore", "verify", "unreal", "qcow"):
            self.assertIn(action, result.stdout)

    def test_verify_scratch_cleanup_and_corruption(self):
        receipt = self.archive()
        before = set(self.store.iterdir())
        result = self.invoke("verify", "--receipt", receipt)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["sha256"], self.digest)
        self.assertEqual(before, set(self.store.iterdir()))
        next(receipt.parent.glob("*.zlib")).write_bytes(b"changed")
        self.assertNotEqual(self.invoke("verify", "--receipt", receipt).returncode, 0)
        self.assertEqual(before, set(self.store.iterdir()))

    def remote(self, **options):
        defaults = dict(verify_host="archive", remote_root="/pool/a ' b", remote_cli="/tools/agent_cleanup.py")
        return storage_cli.Remote(self.store, argparse.Namespace(**{**defaults, **options}))

    def test_remote_mapping_and_failed_proof(self):
        receipt = self.archive()
        with patch("run_archive.run_tool") as tool:
            tool.return_value = subprocess.CompletedProcess([], 0, self.digest + "  receipt.json\n")
            self.assertEqual(self.remote()(receipt), self.digest)
            args = tool.call_args.args[0]
            self.assertIn("StrictHostKeyChecking=yes", args)
            self.assertEqual(shlex.split(args[-1]), ["sha256sum", "--",
                "/pool/a ' b/" + receipt.parent.name + "/receipt.json"])
            with self.assertRaises(ValueError):
                self.remote()(self.source)
            tool.return_value = subprocess.CompletedProcess([], 0, '{"sha256":"wrong"}')
            with self.assertRaises(ValueError):
                self.remote().restore_test(receipt, self.digest, {"identity": [1, 2, 100]})

    @unittest.skipUnless(os.name == "posix", "POSIX SSH host paths")
    def test_remote_scratch_protocol(self):
        receipt = self.archive()
        remote = self.remote(remote_root=str(self.store), remote_cli=str(SCRIPTS / "agent_cleanup.py"))

        def local_ssh(args, **kwargs):
            argv = shlex.split(args[-1])
            self.assertEqual(argv[:2], ["python3", "-B"])
            return subprocess.run([sys.executable, *argv[1:]], capture_output=True, text=True)

        row = {"identity": [1, 2, self.source.stat().st_size]}
        with patch("run_archive.run_tool", side_effect=local_ssh):
            remote.restore_test(receipt, self.digest, row)
            with self.assertRaises(TimeoutError):
                remote.restore_test(receipt, self.digest, row, stop_at=1)

    def test_reject_bad_mapping(self):
        for opts in ({"verify_host": "-oProxyCommand=bad"}, {"remote_root": "../outside"},
                     {"remote_root": "/pool/../outside"}, {"remote_cli": "relative"}):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                self.remote(**opts)

    def test_deadline_during_scratch_verification(self):
        receipt = self.archive()
        result = self.invoke("verify", "--receipt", receipt, "--stop-at", "1")
        self.assertEqual(result.returncode, 75, result.stderr)

    @unittest.skipUnless(os.name == "posix", "QCOW2 requires POSIX")
    def test_no_implicit_remote(self):
        with patch.dict(os.environ, AGENT_CLEANUP_PROTECT=str(self.source)):
            with patch("storage_qcow.command", return_value=0) as action:
                opts = argparse.Namespace(storage_action="qcow", verify_host=None, remote_root=None,
                                          remote_cli=None, pin=[])
                storage_cli.command(opts, lambda _: {self.source})
                self.assertIn(str(self.source), action.call_args.args[0].pin)
                self.assertIsNone(action.call_args.kwargs["verifier"])
