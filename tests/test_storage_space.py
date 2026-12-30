"""The private allocation is an upper bound, never inferred from logical length."""
import ctypes
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import storage_space


class SpaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "disk"
        with self.path.open("wb") as stream:
            stream.write(b"x" * 8192)
            stream.seek(2**24 - 1)
            stream.write(b"x")

    def test_partial_sharing_and_unknown(self):
        stat = self.path.stat()
        allocated = getattr(stat, "st_blocks", 0) * 512
        for result, expected in [(allocated // 2, allocated // 2), (None, None),
                                 (allocated + 1, None), (-1, None)]:
            with self.subTest(result=result), patch.object(storage_space, "_private", return_value=result):
                self.assertEqual(storage_space.measure(self.path), {
                    "logical_bytes": 2**24, "allocated_bytes": allocated, "private_bytes": expected,
                })

    def test_stat_only_measurement_skips_darwin_path_query(self):
        info = self.path.stat()
        with patch.object(sys, "platform", "darwin"), patch.object(
            storage_space, "_darwin_query", return_value=(None, None)
        ) as query:
            size = storage_space.measure(None, info)
        query.assert_not_called()
        self.assertEqual(size, {
            "logical_bytes": info.st_size,
            "allocated_bytes": getattr(info, "st_blocks", 0) * 512,
            "private_bytes": None,
        })

    def test_hardlinks_do_not_claim_space(self):
        os.link(self.path, self.path.with_name("other"))
        self.assertEqual(storage_space.measure(self.path)["private_bytes"], 0)

    @unittest.skipUnless(sys.platform == "darwin", "Darwin allocation API")
    def test_macos_measurement(self):
        size = storage_space.measure(self.path)
        if size["private_bytes"] is None:
            self.skipTest("private allocation unavailable")
        self.assertLessEqual(size["private_bytes"], size["allocated_bytes"])
        clone = self.path.with_name("clone")
        if ctypes.CDLL(None).clonefile(os.fsencode(self.path), os.fsencode(clone), 0):
            self.skipTest("clones unavailable")
        self.assertEqual(storage_space.measure(clone)["private_bytes"], 0)

    def test_reject_non_file(self):
        with self.assertRaises(ValueError):
            storage_space.measure(self.path.parent)
