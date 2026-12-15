"""Manual reports must stay independent of cleanup and scheduling."""
import contextlib
import io
import json
import os
import subprocess
from unittest.mock import patch

from test_agent_cleanup import Fixture, cleanup


class ReportTests(Fixture):
    def test_report_never_mutates_targets_or_enables_jobs(self):
        store = self.home / ".cursor"
        store.mkdir()
        secret = store / "private-name"
        secret.write_bytes(b"private text")
        before = set(self.home.rglob("*"))
        if os.name == "posix":
            self.home.chmod(0o500)
            self.addCleanup(self.home.chmod, 0o700)
        with patch.dict(os.environ, self.env), patch.object(cleanup, "STATE_DIR", self.tmp / "state"), \
                patch.object(subprocess, "Popen") as launched:
            six = ["cursor", "claude", "codex", "copilot", "gemini", "opencode"]
            for clients in ([], ["claude"], ["cursor"], ["cursor", "claude"], six):
                args = [arg for name in clients for arg in ("--agent", name)]
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    cleanup.main(["report", "--json", "--root", str(store),
                                  "--share", str(self.tmp / "missing"), *args])
                data = json.loads(out.getvalue())
                self.assertEqual((data["logical_bytes"], data["offline_shares"], data["incomplete"]),
                                 (0 if clients == ["claude"] else 12, 1, True))
                self.assertNotIn("private", out.getvalue())
                self.assertNotIn(str(self.home), out.getvalue())
        mutations = [secret] if secret.read_bytes() != b"private text" else []
        scheduled_jobs = launched.call_args_list
        published_reports = list(before.symmetric_difference(self.home.rglob("*")))
        self.assertFalse((self.tmp / "state").exists())
        self.assertEqual((mutations, scheduled_jobs, published_reports), ([], [], []))

    def test_report_streams_before_late_read_error(self):
        record = {"state": "needs-review", "destination": "private", "hold": True}

        def interrupted(root):
            yield record
            record.clear()  # A buffered consumer would lose the first record.
            raise PermissionError

        with patch.object(cleanup.recovery, "iter_records", interrupted), \
                patch.object(cleanup.recovery, "find_records", side_effect=AssertionError), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            cleanup.main(["report", "--json"])
        data = json.loads(out.getvalue())
        self.assertEqual((data["holds"], data["failed_restores"], data["incomplete"]), (1, 1, True))

    def test_permission_denied_is_incomplete(self):
        with patch("os.scandir", side_effect=PermissionError), contextlib.redirect_stdout(io.StringIO()) as out:
            cleanup.main(["report", "--json", "--root", str(self.home)])
        self.assertTrue(json.loads(out.getvalue())["incomplete"])

    def test_private_output_never_replaces_existing_files(self):
        target = self.tmp / "weekly.json"
        args = ("report", "--output", str(target))
        self.assertEqual(self.cli(*args).stdout, "")
        self.assertFalse(json.loads(target.read_bytes())["incomplete"])
        if os.name == "posix":
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        target.write_bytes(b"keep")
        before = set(self.tmp.iterdir())
        self.assertNotEqual(self.cli(*args, check=False).returncode, 0)
        self.assertEqual(target.read_bytes(), b"keep")
        self.assertEqual(before, set(self.tmp.iterdir()))

    def test_retention_and_restore_reminders(self):
        import reporting

        expired = {"kind": "backup", "state": "quarantined", "hold": False, "expires": "2000-01-01T00:00:00+00:00"}
        records = [expired, dict(expired, hold=True), dict(expired, state="purged"),
                   {"state": "needs-review", "destination": "secret"}, {"state": "needs-review"},
                   {"state": "unavailable"}]
        report = reporting.build_report([], records)
        self.assertEqual((report["holds"], report["expired_candidates"], report["failed_restores"]), (1, 1, 1))
        self.assertTrue(report["incomplete"])
        self.assertNotIn("secret", json.dumps(report))

    def test_effective_expiry_and_unreadable_record(self):
        state = self.tmp / "state/agent-cleanup"
        root = state / "recovery"
        cleanup.recovery.write_record(root, {
            "id": "a" * 32, "host_id": "b" * 32, "plan_id": "c" * 24, "kind": "archive",
            "state": "quarantined", "at": "2020-01-01T00:00:00+00:00", "hold": False,
            "expires": "2020-01-31T00:00:00+00:00", "path": "private",
        })
        self.assertEqual(json.loads(self.cli("report", "--json").stdout)["expired_candidates"], 1)
        (state / "retention.json").write_text('{"days": 50000}')
        (root / ("d" * 32)).mkdir()
        data = json.loads(self.cli("report", "--json").stdout)
        self.assertEqual((data["expired_candidates"], data["incomplete"]), (0, True))

    def test_interrupted_write_leaves_no_file(self):
        before = set(self.tmp.iterdir())
        with patch("os.fsync", side_effect=OSError), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit):
            cleanup.main(["report", "--output", str(self.tmp / "new.json")])
        self.assertEqual(before, set(self.tmp.iterdir()))
