"""Synthetic Linux fixtures for the opt-in Multica issue layout."""

import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import multica_live as ml
import worker_roots

SPACE, RUNTIME, TARGET, ISSUE, JOB, WRITER, PREVIOUS, AGENT = [
    f"cb000000-0000-4000-9000-{n:012d}" for n in range(8)
]


@unittest.skipUnless(sys.platform.startswith("linux"), "pinned worker roots")
class IssueScratch(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        base = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.roots = []
        self.system, self.scratch = base / "system", base / "scratch"
        for path in (self.system, self.scratch):
            path.mkdir()
            fd = os.open(path, os.O_DIRECTORY | os.O_PATH)
            stack.callback(os.close, fd)
            st = path.stat()
            mount = worker_roots.LinuxProbe().mount_id(fd)
            self.roots.append(
                {
                    "root": str(path),
                    "role": path.name,
                    "fd": fd,
                    "identity": (mount, st.st_dev, st.st_ino),
                    "volume": path.name,
                    "filesystem_id": "test",
                    "host": "host",
                }
            )
        self.work = self.system / "workspace" / "job-21" / "workdir"
        self.work.mkdir(parents=True)
        self.marker = self.work.parent / ".task_owner"
        self.marker.write_text(json.dumps({"workspace_id": SPACE, "task_id": WRITER}))
        self.target = self.scratch / "JOB-2.one" / "checkout"
        self.target.mkdir(parents=True)
        self.other = self.scratch / "JOB-21.two"
        self.other.mkdir()
        self.reviews = [
            {
                "issue_id": TARGET,
                "run_id": JOB,
                "runtime_id": RUNTIME,
                "path": str(self.target),
            }
        ]
        self.issues = {TARGET: {"identifier": "JOB-2"}, ISSUE: {"identifier": "JOB-21"}}
        common = {"agent_id": AGENT, "runtime_id": RUNTIME, "workspace_id": SPACE}
        self.runs = {
            JOB: dict(common, id=JOB, issue_id=TARGET, status="completed"),
            WRITER: dict(
                common,
                id=WRITER,
                issue_id=ISSUE,
                status="running",
                work_dir=str(self.work),
            ),
        }

    def errors(self, **changes):
        runs = dict(self.runs)
        runs[WRITER] = dict(runs[WRITER], **changes)
        errors = set()
        ml.confirmation_scope(
            self.reviews, runs, self.issues, errors, issue_roots=self.roots
        )
        return errors

    def test_scoped_disjoint_and_reused_directory(self):
        self.assertFalse(self.errors())
        self.marker.write_text(json.dumps({"workspace_id": SPACE, "task_id": PREVIOUS}))
        self.assertTrue(self.errors())
        self.runs[PREVIOUS] = dict(self.runs[WRITER], id=PREVIOUS, status="completed")
        self.assertFalse(self.errors())
        self.runs[PREVIOUS]["issue_id"] = TARGET
        self.assertTrue(self.errors())

    def test_unverified_writers_stay_blocked(self):
        for change in [
            {"work_dir": None},
            {"issue_id": TARGET},
            {"runtime_id": None},
            {"work_dir": str(self.target)},
            {"status": "queued"},
            {"scratch_dirs": "invalid"},
            {"scratch_dirs": [str(self.target.parent)]},
            {"scratch_dirs": [str(self.target / "a")]},
            {"scratch_dirs": [str(self.target)]},
            {"scratch_dirs": ["relative"]},
            {"work_dir": "/somewhere/else"},
            {"workspace_id": PREVIOUS},
        ]:
            with self.subTest(change=change):
                self.assertIn("unresolved_writer", self.errors(**change))
        self.marker.unlink()
        self.assertTrue(self.errors())

    def test_alias_and_ambiguous_partition(self):
        self.other.rmdir()
        self.other.symlink_to(self.target)
        self.assertTrue(self.errors())
        self.other.unlink()
        self.assertFalse(self.errors())
        self.issues[ISSUE]["identifier"] = "JOB-2"
        self.assertTrue(self.errors())
        self.issues[ISSUE]["identifier"] = "JOB-21"
        (self.scratch / "unassigned").mkdir()
        self.assertTrue(self.errors())

    def test_approval_is_layout_bound_and_default_remains_strict(self):
        errors = set()
        standard = ml.confirmation_scope(self.reviews, self.runs, self.issues, errors)
        self.assertIn("unresolved_writer", errors)
        errors.clear()
        scoped = ml.confirmation_scope(
            self.reviews, self.runs, self.issues, errors, issue_roots=self.roots
        )
        self.assertFalse(errors)
        self.assertNotEqual(standard, scoped)
        self.assertFalse(self.errors(scratch_dirs=[str(self.other)]))
        self.assertTrue(self.errors(scratch_dirs=[str(self.other / "missing")]))
        self.assertTrue(self.errors(runtime_host="other"))
        self.assertTrue(self.errors(handoff=True))

    def test_owner_and_path_substitutions(self):
        self.issues[TARGET]["identifier"] = "JOB-3"
        self.assertTrue(self.errors())
        self.issues[TARGET]["identifier"] = "JOB-2"
        self.marker.write_text("broken")
        self.assertTrue(self.errors())
        self.marker.rename(self.marker.with_suffix(".old"))
        self.marker.symlink_to(self.marker.with_suffix(".old"))
        self.assertTrue(self.errors())
        self.marker.unlink()
        self.marker.write_text(json.dumps({"workspace_id": SPACE, "task_id": WRITER}))
        self.work.rmdir()
        self.work.symlink_to(self.target)
        self.assertTrue(self.errors())
