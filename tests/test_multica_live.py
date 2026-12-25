"""The Multica CLI, host and volume observations in this suite are synthetic."""

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import multica_live as live
import queue_worker
import worker_roots
import test_queue_core


AGENT, ISSUE, RUN, PROJECT, RUNTIME, OTHER = [f"aaaaaaaa-0000-4000-8000-{i:012d}" for i in range(6)]
CURSOR = f"2026-01-01T00:00:00Z|{RUN}"
MORE = f'More runs available; use --before "{CURSOR}" to fetch the next page.\n'


def response(data, stderr=""):
    return subprocess.CompletedProcess([], 0, json.dumps(data).encode(), stderr.encode())


class Client:
    def __init__(self, paths):
        self.calls = []
        self.issue_meta = {}
        self.unsupported = set()
        self.agents = [dict(id=AGENT, name="agent", status="idle")]
        self.issues = [
            dict(
                id=ISSUE,
                identifier="TEST-1",
                status="done",
                status_category="completed",
                assignee_id=AGENT,
                updated_at="2026-01-01",
                project_id=PROJECT,
                pending=False,
                retry=False,
                handoff=False,
                delivered=True,
                review_open=False,
                ownership_released=True,
            )
        ]
        self.task = dict(
            id=RUN,
            agent_id=AGENT,
            issue_id=ISSUE,
            project_id=PROJECT,
            runtime_id=RUNTIME,
            runtime_host="a" * 64,
            work_dir=paths[0],
            scratch_dirs=paths[1:],
            status="completed",
            attempt=1,
            max_attempts=2,
            pending=False,
            retry=False,
            handoff=False,
            delivered=True,
            review_open=False,
            ownership_released=True,
            updated_at="2026-01-01",
        )
        self.pages = {None: ([self.task], "")}

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        if command == ["multica", "agent", "list", "--output", "json"]:
            return response(self.agents)
        if command[:3] == ["multica", "issue", "list"]:
            offset = int(command[command.index("--offset") + 1])
            fields = command[command.index("--fields") + 1].split(",")
            if self.unsupported.intersection(fields):
                return subprocess.CompletedProcess(command, 1, b"", b"private error")
            page = self.issues[offset : offset + 1]
            return response(
                dict(
                    issues=[{k: row[k] for k in fields if k in row} for row in page],
                    **self.issue_meta,
                    total=len(self.issues),
                    has_more=offset + 1 < len(self.issues),
                )
            )
        if command[:3] == ["multica", "agent", "tasks"]:
            cursor = command[command.index("--before") + 1] if "--before" in command else None
            page = self.pages.get(cursor)
            if page is None:
                raise OSError("private error")
            return response(*page)
        raise AssertionError(command)


@unittest.skipUnless(sys.platform.startswith("linux"), "worker roots require Linux")
class Live(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.roots, self.paths = [], []
        for index, volume in enumerate(["system", "build"]):
            path = self.base / volume / "work"
            path.mkdir(parents=True)
            self.paths.append(str(path))
            fd = os.open(path.parent, os.O_PATH | os.O_DIRECTORY)
            self.addCleanup(os.close, fd)
            st = os.fstat(fd)
            self.roots.append(
                dict(
                    fd=fd,
                    host="a" * 64,
                    root=str(path.parent),
                    volume=volume,
                    role="scratch",
                    filesystem_id=str(index) * 64,
                    identity=(index + 1, st.st_dev, st.st_ino),
                )
            )
        probe = patch.object(
            worker_roots.LinuxProbe,
            "mount_id",
            side_effect=lambda fd: (
                2 if Path(os.readlink(f"/proc/self/fd/{fd}")).is_relative_to(self.base / "build") else 1
            ),
        )
        self.mount = probe.start()
        self.addCleanup(probe.stop)
        self.client = Client(self.paths)

    def collect(self, clock=lambda: 100):
        return live.collect(self.roots, self.client, clock)

    def rows(self):
        with patch.object(queue_worker.run_archive, "run_tool", self.client):
            return queue_worker.scan(dict(_worker_roots=self.roots, _multica_live=True, _scan_cache={}))

    def test_cross_volume_run(self):
        report = self.collect()
        self.assertEqual(report["errors"], [])
        (job,) = report["jobs"]
        self.assertEqual(job["roots"], ["build", "system"])
        self.assertEqual({p["path"] for p in job["paths"]}, set(self.paths))
        self.assertEqual(job["reasons"], [])
        self.assertEqual(job["run_id"], RUN)
        self.assertEqual(report["revision"], self.collect(lambda: 110)["revision"])
        self.assertTrue(all(row["action"] == "" for row in self.rows()))

    def test_retry_between_pages(self):
        seen = []

        def changing(command, **kwargs):
            if "--before" in command:
                seen.append(1)
                original.pages[None] = (
                    [dict(original.task, id=OTHER, attempt=2, status="queued")],
                    MORE,
                )
            return original(command)

        original = self.client
        original.pages = {
            None: ([original.task], MORE),
            CURSOR: ([dict(original.task, id=RUNTIME)], ""),
        }
        self.client = changing
        rows = self.rows()
        self.assertTrue(seen and rows)
        for row in rows:
            self.assertEqual(row["action"], "")
            self.assertIn("changed_roster", row["reasons"])
            self.assertTrue(row["incomplete"])

    def test_missing_pages_and_cursor_loops(self):
        for last in (None, ([dict(self.client.task, id=OTHER)], MORE), ([], "")):
            self.client.pages = {None: ([self.client.task], MORE), CURSOR: last}
            report = self.collect()
            self.assertIn("incomplete_runs", report["errors"])
            self.assertNotIn("private error", json.dumps(report))
            self.assertIn(CURSOR, json.dumps(report["cursors"]))

    def test_every_agent_and_issue_page(self):
        self.client.issues.insert(0, dict(self.client.issues[0], id=OTHER))
        self.client.agents.append(dict(id=OTHER, status="idle"))
        original = self.client

        def client(command, **kwargs):
            if command[:4] == ["multica", "agent", "tasks", OTHER]:
                original.calls.append(command)
                return response([])
            return original(command)

        self.client = client
        self.assertEqual(self.collect()["errors"], [])
        self.assertTrue(any(OTHER in command for command in original.calls))

    def test_ambiguous_ids(self):
        self.client.pages[None][0].append(dict(self.client.task, runtime_id=OTHER))
        self.assertIn("ambiguous_run", self.collect()["errors"])
        self.client.pages[None][0].pop()
        self.client.task["id"] = RUN[:8]
        self.assertIn("invalid_run_id", self.collect()["errors"])
        self.client.agents[0]["id"] = "--help"
        self.assertIn("invalid_agent_id", self.collect()["errors"])
        self.assertFalse(any("--help" in command for command in self.client.calls))

    def test_completed_run_on_open_issue(self):
        self.client.issues[0].update(status="active", status_category="started")
        self.assertIn("issue_open", self.collect()["jobs"][0]["reasons"])

    def test_queued_sibling_holds_other_runtime(self):
        self.client.pages[None][0].append(
            dict(
                self.client.task,
                id=OTHER,
                runtime_id=OTHER,
                status="queued",
                attempt=2,
                retry=True,
            )
        )
        report = self.collect()
        self.assertEqual(len(report["jobs"]), 2)
        for job in report["jobs"]:
            self.assertIn("queued_writer", job["reasons"])
            self.assertIn("retry", job["reasons"])

    def test_missing_lifecycle_fields(self):
        for key in (
            "review_open",
            "delivered",
            "handoff",
            "retry",
            "pending",
            "ownership_released",
            "scratch_dirs",
            "runtime_host",
            "project_id",
        ):
            del self.client.task[key]
        del self.client.issues[0]["project_id"]
        rows = self.rows()
        self.assertTrue(rows)
        for row in rows:
            self.assertIn("missing_review_open", row["reasons"])
            self.assertNotIn("review_open", row["reasons"])
            self.assertTrue(row["incomplete"])
            self.assertFalse(row["action"])

    def test_independent_issue_project(self):
        self.client.issues[0]["project_id"] = OTHER
        self.assertIn("project_mismatch", self.collect()["errors"])
        del self.client.issues[0]["project_id"]
        self.assertIn("missing_issue_project_id", self.collect()["errors"])

    def test_unsupported_issue_fields_leave_partial_report(self):
        self.client.unsupported.add("project_id")
        report = self.collect()
        self.assertIn("missing_issue_project_id", report["errors"])
        self.assertNotIn("private error", json.dumps(report))
        self.assertEqual(report["jobs"][0]["issue_state"], "completed")
        self.assertTrue(self.rows()[0]["incomplete"])

    def test_projection_fallback_preserves_project(self):
        self.client.unsupported.add("handoff")
        report = self.collect()
        self.assertIn("incomplete_issue_fields", report["errors"])
        self.assertIn("missing_issue_handoff", report["errors"])
        self.assertNotIn("missing_issue_project_id", report["errors"])

    def test_second_page_metadata(self):
        self.client.issues.append(dict(self.client.issues[0], id=OTHER))
        self.client.issue_meta = dict(offset=0, fresh=True, captured_at=100)
        report = self.collect()
        self.assertIn("incomplete_issues", report["errors"])
        self.assertEqual(report["cursors"]["issues"], [1])

    def test_independent_issue_flags(self):
        self.client.issues[0].update(handoff=True, review_open=True, ownership_released=False)
        (job,) = self.collect()["jobs"]
        for reason in ("handoff", "review_open", "app_owned"):
            self.assertIn(reason, job["reasons"])

    def test_invalid_issue_envelope(self):
        for key, value in (
            ("fresh", False),
            ("captured_at", -500),
            ("observed_at", 101),
            ("captured_at", None),
        ):
            with self.subTest(key=key, value=value):
                self.client.issue_meta = {key: value}
                self.assertIn("stale_evidence", self.collect()["errors"])
        for offset in (False, 1):
            self.client.issue_meta = {"offset": offset}
            self.assertIn("incomplete_issues", self.collect()["errors"])

    def test_invalid_agent_envelope(self):
        self.client.agents = dict(agents=self.client.agents, total=1, offset=0, has_more=False, fresh=False)
        self.assertIn("stale_evidence", self.collect()["errors"])
        self.client.agents.update(fresh=True, offset=1)
        self.assertIn("incomplete_agents", self.collect()["errors"])

    def test_valid_roster_offsets(self):
        original = self.client

        def client(command, **kwargs):
            if command[1:3] == ["agent", "list"]:
                start = int(command[-3]) if "--offset" in command else 0
                return response(
                    dict(
                        agents=[dict(id=[AGENT, OTHER][start], status="idle")],
                        total=2,
                        has_more=not start,
                        offset=start,
                    )
                )
            if command[:4] == ["multica", "agent", "tasks", OTHER]:
                return response([])
            return original(command)

        self.client = client
        self.assertEqual(self.collect()["cursors"]["agents"], [1, None])

    def test_untrusted_cursor_and_redaction(self):
        self.client.pages[None] = ([self.client.task], "private error")
        report = self.collect()
        self.assertIn("incomplete_runs", report["errors"])
        self.assertNotIn("private error", json.dumps(report))
        self.assertFalse(any("--before" in cmd for cmd in self.client.calls))

    def test_unknown_host_only_reports_claims(self):
        del self.client.task["runtime_host"]
        with patch.object(os, "open", side_effect=AssertionError):
            (job,) = self.collect()["jobs"]
        self.assertIn("missing_runtime_host", job["reasons"])
        self.assertEqual(job["paths"], [])
        self.assertEqual(job["claims"], self.paths)

    def test_stale_server_and_conflicting_lifecycle(self):
        self.client.task["fresh"] = False
        self.client.issues[0].update(status="active", review_open=True)
        report = self.collect()
        self.assertIn("stale_evidence", report["errors"])
        self.assertIn("issue_state_mismatch", report["errors"])
        self.assertIn("review_open", report["jobs"][0]["reasons"])

    def test_handoff_and_app_ownership(self):
        self.client.issues[0].update(handoff=True, delivered=False, ownership_released=False)
        self.client.task.update(handoff=True, delivered=False, ownership_released=False)
        (job,) = self.collect()["jobs"]
        self.assertEqual(set(job["reasons"]), {"handoff", "undelivered", "app_owned"})

    def test_observation_time_is_not_lifecycle_state(self):
        self.client.task["observed_at"] = 99
        first = self.collect()
        self.client.task["observed_at"] = 100
        self.assertEqual(first["revision"], self.collect()["revision"])
        self.assertIn("stale_evidence", self.collect(lambda: 1000)["errors"])

    def test_rebound_directory(self):
        original = self.client

        def client(command, **kwargs):
            if command[1:3] == ["agent", "list"] and original.calls:
                path = Path(self.paths[0])
                path.rename(path.with_name("saved"))
                path.mkdir()
            return original(command)

        self.client = client
        self.assertIn("changed_path", self.collect()["errors"])

    def test_stale_capture(self):
        self.assertIn("stale_evidence", self.collect(iter([0, 1000]).__next__)["errors"])

    def test_no_path_guessing(self):
        redirect = self.base / "system" / "redirect"
        redirect.symlink_to(self.paths[0])
        for value in (
            str(redirect),
            self.paths[0] + "/../work",
            str(self.base / "system"),
            "work",
        ):
            self.client.task.update(work_dir=value, scratch_dirs=[])
            result = self.collect()
            self.assertTrue(result["errors"])
            self.assertFalse(result["jobs"][0]["paths"])

    def test_nested_mount(self):
        self.mount.side_effect = lambda fd: 5
        self.assertIn("unsafe_path", self.collect()["errors"])


class Queue(unittest.TestCase):
    def setUp(self):
        self.cli = test_queue_core.QueueTests()
        self.cli.setUp()
        self.addCleanup(self.cli.doCleanups)
        self.client = Client([str(self.cli.root / "worker" / "work")])
        (self.cli.root / "worker" / "work").mkdir(parents=True)
        run = patch.object(queue_worker.run_archive, "run_tool", self.client)
        run.start()
        self.addCleanup(run.stop)

    def test_dormant(self):
        self.cli.config.update(multica=True)
        self.cli.save()
        self.assertNotIn("worker", self.cli.command("scan")["sources"])
        self.assertTrue(self.cli.command("scan", "--multica-live")["partial"])
        self.assertFalse(self.client.calls)

    @unittest.skipUnless(sys.platform.startswith("linux"), "worker roots require Linux")
    def test_scope_freshness_and_stable_fingerprints(self):
        path = self.cli.root / "worker"
        spec = dict(
            path=str(path),
            host="a" * 64,
            filesystem_id="b" * 64,
            role="scratch",
            mount="/",
        )
        self.cli.config.update(worker_roots=[spec])
        self.cli.save()

        @contextlib.contextmanager
        def pinned(spec):
            fd = os.open(path, os.O_PATH | os.O_DIRECTORY)
            try:
                st = os.fstat(fd)
                yield (
                    dict(
                        spec,
                        root=str(path),
                        volume="system",
                        identity=(1, st.st_dev, st.st_ino),
                        lineage=[st.st_ino],
                    ),
                    fd,
                )
            finally:
                os.close(fd)

        with (
            patch.object(worker_roots, "pinned", pinned),
            patch.object(worker_roots.LinuxProbe, "mount_id", return_value=1),
        ):
            self.cli.command("scan")
            self.assertFalse(self.client.calls)
            first = self.cli.command("scan", "--multica-live")
            self.assertFalse(first["partial"])
            second = self.cli.command("scan", "--multica-live")
            self.assertTrue(all(row["change"] == "unchanged" for row in second["items"]))
            args = [
                "--action",
                "remove-local",
                "--id",
                next(r["id"] for r in first["items"] if r["action"]),
            ]
            self.cli.command("preview", *args, fails=True)
            plan = self.cli.command("preview", *args, "--multica-live")
            self.cli.command("apply", *args, "--approve", plan["digest"], fails=True)
            self.client.task["retry"] = True
            self.client.issues[0]["retry"] = True
            changed = self.cli.command("scan", "--multica-live")
            self.assertFalse(changed["partial"])
            self.assertNotEqual(first["sources"]["worker"]["revision"], changed["sources"]["worker"]["revision"])
            self.assertTrue(any(r["action"] for r in changed["items"]))
            self.cli.command(
                "apply",
                *args,
                "--approve",
                plan["digest"],
                "--multica-live",
                fails=True,
            )
            self.assertFalse(self.cli.output.exists())
