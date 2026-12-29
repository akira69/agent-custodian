"""Exercise the queue CLI against private state and disposable provider data."""
import contextlib
import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_agent_cleanup import cleanup


class QueueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.profile = self.root / "personal.json"
        self.config = {"version": 1, "roots": [str(self.root / "projects")]}
        (self.root / "projects").mkdir()
        self.save()
        self.state = self.root / "state"
        self.output = self.root / "effect"
        self.row = dict(kind="branch", name="topic", status="ready", reason="contained",
                        action="remove-local", path=self.config["roots"][0], group="app",
                        bytes=0, savings=0, volume="", tip="abc", recovery="rescue ref")
        self.rows = [self.row]
        self.git = SimpleNamespace(scan=self.scan_git, apply=self.apply_git)
        empty = SimpleNamespace(scan=lambda profile: [])
        modules = dict(queue_git=self.git, queue_disk=empty, queue_archive=empty)
        for p in (patch.dict(sys.modules, modules), patch.object(cleanup, "STATE_DIR", self.state)):
            p.start()
            self.addCleanup(p.stop)

    def save(self):
        self.profile.write_text(json.dumps(self.config))
        self.profile.chmod(0o600)

    def scan_git(self, profile, github=False):
        return [dict(r, github=github) for r in self.rows]

    def apply_git(self, row, profile):
        with self.output.open("a") as output:
            print(row["name"], file=output)
        return {"result": "ok"}

    def command(self, operation, *args, fails=False):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cleanup.main(["queue", operation, "--profile", str(self.profile), "--json", *args])
            except SystemExit as exc:
                code = exc.code
        if fails:
            self.assertNotEqual(code, 0)
            return err.getvalue()
        self.assertEqual(code, 0, err.getvalue())
        return json.loads(out.getvalue())

    def selection(self, *flags):
        item = self.command("scan", *flags)["items"][0]
        return [*flags, "--action", self.row["action"], "--id", item["id"]]

    def test_private_profile_outside_repositories(self):
        if os.name == "posix":
            self.profile.chmod(0o644)
            self.command("scan", fails=True)
            self.profile.chmod(0o600)
            alias = self.root / "alias"
            alias.symlink_to(self.profile)
            with patch.object(self, "profile", alias):
                self.command("scan", fails=True)
        (self.root / ".git").mkdir()
        self.assertFalse(self.command("scan")["partial"])
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.command("scan", fails=True)

    def test_profile_rejects_ambiguous_or_authorizing_input(self):
        for bad in ({"version": True}, {"version": 2}, {"roots": ["."]}, {"roots": "x"},
                    {"github_repositories": ["--foo"]}, {"archive": {"command": "x"}},
                    {"approve": True}, {"min_bytes": -1}, {"multica": 1}):
            with self.subTest(bad=bad):
                self.profile.write_text(json.dumps({**self.config, **bad}))
                self.command("scan", fails=True)
        self.profile.write_text('{"version":1,"roots":[],"roots":["/"]}')
        self.command("scan", fails=True)
        self.assertFalse(self.state.exists())

    def test_default_local_private_snapshots_and_deltas(self):
        first = self.command("scan")
        self.assertFalse(first["items"][0]["github"])
        self.assertEqual(first["items"][0]["change"], "new")
        self.assertEqual(self.command("scan")["items"][0]["change"], "unchanged")
        self.row.update(tip="def")
        last = self.command("scan")
        self.assertEqual(last["items"][0]["change"], "changed")
        self.assertEqual(first["items"][0]["id"], last["items"][0]["id"])
        saved = [p for p in self.state.rglob("*.json") if json.loads(p.read_bytes()) == last]
        self.assertTrue(saved)
        if os.name == "posix":
            self.assertEqual(saved[0].stat().st_mode & 0o077, 0)

    def test_partial_scan_keeps_last_good_and_disables_preview(self):
        first = self.command("scan")
        for bad in (lambda p: [{"name": "invalid"}], lambda p: 1/0,
                    lambda p: [dict(self.row, incomplete=True, action="", status="unknown")]):
            with patch.object(sys.modules["queue_disk"], "scan", bad):
                report = self.command("scan")
                self.assertTrue(report["partial"])
                self.assertEqual(report["last_good"], first["scanned_at"])
                self.assertTrue(report["sources"]["disk"]["error"])
                self.command("preview", "--action", "remove-local", "--id", first["items"][0]["id"], fails=True)
        self.assertEqual(self.command("scan")["items"][0]["change"], "unchanged")

    @unittest.skipUnless(sys.platform.startswith("linux"), "local build inventory requires Linux")
    def test_working_build_enrollment_and_policy_change_invalidate_approval(self):
        import build_retention
        import queue_core

        root = Path(self.config["roots"][0])
        success = self.root / "tested.json"
        family = dict(project="app", target="desktop", platform="linux", architecture="x64",
                      channel="stable", root=str(root), success_record=str(success), keep_count=2, min_days=7)
        self.config["build_families"] = [family]
        self.save()
        now = time.time()

        def generated(name, days):
            output = root / name
            output.mkdir()
            (output / "payload").write_text(name)
            os.utime(output, (now - days * 86400,) * 2)
            row = dict(self.row, path=str(output), name=name, kind="generated", action="quarantine")
            return output, row

        working, working_row = generated("tested", 25)
        older, older_row = generated("older", 30)
        generated("failed-a", 8)
        generated("failed-b", 9)
        profile = {"version": 1, "build_families": [family]}
        sys.modules["queue_disk"] = SimpleNamespace(
            scan=lambda _: [working_row, older_row],
            apply=lambda *args: self.fail("attempted to mutate under changed retention"),
        )
        self.rows = []
        initial = self.command("scan")
        self.assertTrue(all(not row["action"] for row in initial["items"]))

        index = self.state / "build-retention"
        index.mkdir(mode=0o700)
        queue_core._write(index / "families.json", profile)
        queue_core._write(success, {
            "version": 1, "family": {key: family[key] for key in build_retention.IDENTITY},
            "path": str(working), "inventory_digest": build_retention.inventory_digest(working),
            "tested_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        })
        del self.config["build_families"]
        self.save()
        rows = {row["name"]: row for row in self.command("scan")["items"]}
        self.assertEqual(rows["tested"]["build_retention"]["reasons"], ["last_working_build"])
        self.assertEqual(rows["tested"]["action"], "")
        selected = ("--action", "quarantine", "--id", rows["older"]["id"])
        preview = self.command("preview", *selected)
        self.assertEqual(preview["expires"] - preview["created"], 900)
        self.assertIn("build_retention", preview["proof"]["members"][0])

        # A policy-only change preserves this item's ordinary disposition but
        # must invalidate the exact preview and prevent dispatch to its provider.
        family["keep_count"] = 3
        queue_core._write(index / "families.json", profile)
        self.command("apply", *selected, "--approve", preview["digest"], fails=True)
        self.assertTrue((older / "payload").is_file())
        self.assertTrue((working / "payload").is_file())

    def test_overlapping_scan_refused(self):
        def nested(profile):
            error = self.command("scan", fails=True)
            self.assertIn("claim", error.lower())
            return []
        with patch.object(sys.modules["queue_disk"], "scan", nested):
            self.assertFalse(self.command("scan")["partial"])

    def test_defer_expires_on_time_and_changed_evidence(self):
        item = self.selection()[-1]
        self.command("defer", "--id", item, "--days", "1")
        self.assertTrue(self.command("scan")["items"][0]["deferred_until"])
        with patch("time.time", return_value=4102444800):
            self.assertFalse(self.command("scan")["items"][0].get("deferred_until"))
        self.row.update(status="keep", reason="active", action="")
        self.assertFalse(self.command("scan")["items"][0].get("deferred_until"))

    @unittest.skipUnless(os.name == "posix", "local UID required")
    def test_completion_requires_owner_and_bound_inventory(self):
        import queue_core

        self.row.update(owner_uid=os.getuid() + 1, owner_eligible=True, checkout=str(self.root),
                        status="investigate", action="", inventory="A")
        item = self.selection()[-1]
        self.command("complete", "--id", item, fails=True)
        self.row.update(owner_uid=os.getuid())
        self.command("scan")
        self.command("complete", "--id", item)

        def inspect_owner(profile, github=False):
            return [dict(self.row, completed=queue_core.owner_complete(profile, self.row))]
        with patch.object(self.git, "scan", inspect_owner):
            self.assertTrue(self.command("scan")["items"][0]["completed"])
            for change in (dict(inventory="B"), dict(tip="def"), dict(owner_eligible=False),
                           dict(checkout=self.row["path"])):
                with patch.dict(self.row, change):
                    self.assertFalse(self.command("scan")["items"][0]["completed"])
        self.assertFalse(self.output.exists())

    def test_scans_keep_only_current_and_last_good_without_touching_old_snapshots(self):
        first = self.command("scan")
        root = next(self.state.rglob("current.json")).parent
        self.assertFalse(list(root.glob("scan-*.json")))
        old = root / "scan-legacy.json"
        old.write_text("existing")
        second = self.command("scan")
        self.assertNotEqual(first["scan_id"], second["scan_id"])
        self.assertEqual(list(root.glob("scan-*.json")), [old])
        self.assertEqual(old.read_text(), "existing")
        for name in ("current", "last-good"):
            self.assertEqual(json.loads((root / f"{name}.json").read_text()), second)

    @unittest.skipUnless(os.name == "posix", "local UID required")
    @patch.dict(sys.modules, queue_worker=SimpleNamespace(scan=lambda profile: []))
    def test_live_owner_actions_require_matching_flags(self):
        self.row.update(owner_uid=os.getuid(), owner_eligible=True, checkout=str(self.root),
                        status="investigate", action="", inventory="A")
        item = self.selection("--multica-live")[-1]
        for op, args in (("defer", ["--days", "1"]), ("complete", [])):
            self.command(op, "--id", item, *args, fails=True)
            result = self.command(op, "--multica-live", "--id", item, *args)
            self.assertEqual(result["recorded"], [item])

    def test_preview_requires_current_scan_and_same_evidence(self):
        selection = self.selection()
        self.row["tip"] = "new"
        self.command("preview", *selection, fails=True)
        self.row.update(tip="abc")
        self.command("preview", *selection, "--id", selection[-1], fails=True)
        preview = self.command("preview", *selection)
        self.assertEqual(preview["items"][0]["recovery"], "rescue ref")
        self.assertFalse(self.output.exists())
        approval = ["--approve", preview["digest"]]
        self.command("apply", *selection, "--approve", "0"*64, fails=True)
        self.command("apply", "--id", selection[-1], "--action", "restore-local", *approval, fails=True)
        with patch.dict(self.row, tip="another"):
            self.command("apply", *selection, *approval, fails=True)
        self.command("apply", *selection, *approval, fails=True)
        self.assertFalse(self.output.exists())
        approval = ["--approve", self.command("preview", *selection)["digest"]]
        self.command("apply", *selection, *approval)
        self.command("apply", *selection, *approval, fails=True)
        self.assertEqual(self.output.read_text(), "topic\n")

    def test_profile_and_time_bound_approval(self):
        selection = self.selection()
        approval = ["--approve", self.command("preview", *selection)["digest"]]
        with patch("time.time", return_value=4102444800):
            self.command("apply", *selection, *approval, fails=True)
        self.config["protected_paths"] = [self.row["path"]]
        self.save()
        self.command("apply", *selection, *approval, fails=True)
        self.assertFalse(self.command("scan")["items"][0]["action"])
        self.assertFalse(self.output.exists())

    def test_remote_restore_requires_distinct_scan_preview_and_apply_opt_ins(self):
        self.row.update(action="restore-remote")
        self.assertFalse(self.command("scan", "--github")["items"][0]["action"])
        selection = self.selection("--github", "--remote")
        self.command("preview", *selection[1:], fails=True)
        approval = ["--approve", self.command("preview", *selection)["digest"]]
        self.command("apply", *selection[2:], *approval, fails=True)
        self.assertFalse(self.output.exists())
        self.command("apply", *selection, *approval)
        self.assertEqual(self.output.read_text(), "topic\n")

    def test_html_output_never_overwrites_a_profile_or_reviewed_source(self):
        original = self.profile.read_bytes()
        path = self.root / "projects"
        source = path / "README"
        source.write_text("existing")
        renderer = SimpleNamespace(render=lambda report: "<html>review</html>")
        with patch.dict(sys.modules, queue_html=renderer):
            for target in (self.profile, source):
                self.command("scan", "--html", str(target), fails=True)
            self.command("scan", "--html", str(self.root / "review.html"))
        self.assertEqual(self.profile.read_bytes(), original)
        self.assertEqual(source.read_text(), "existing")
        self.assertEqual((self.root / "review.html").read_text(), "<html>review</html>")

    def pair(self):
        self.rows.append(dict(self.row, name="second"))
        ids = {row["name"]: row["id"] for row in self.command("scan")["items"]}
        return ["--action", "remove-local", "--id", ids["topic"], "--id", ids["second"]]

    def test_changed_last_member(self):
        selection = self.pair()
        approval = ["--approve", self.command("preview", *selection)["digest"]]
        writes = []
        with patch.object(self.git, "apply", lambda row, profile: writes.append(row["name"])):
            with patch.dict(self.rows[1], tip="changed"):
                self.command("apply", *selection, *approval, fails=True)
            self.assertEqual(writes, [])
            self.command("apply", *selection, *approval, fails=True)
            self.assertEqual(writes, [])

    def test_order_errors_do_not_consume_approval(self):
        selection = self.pair()
        approval = ["--approve", self.command("preview", *selection)["digest"]]
        self.command("apply", *selection[:2], *selection[4:], *selection[2:4], *approval, fails=True)
        self.command("apply", *selection, *approval)
        self.assertEqual(self.output.read_text(), "topic\nsecond\n")

    def test_replaced_source_invalidates_retry_even_if_provider_row_is_unchanged(self):
        selection = self.selection()
        approval = ["--approve", self.command("preview", *selection)["digest"]]
        original = Path(self.row["path"])
        original.rename(self.root / "old")
        original.mkdir()
        self.command("apply", *selection, *approval, fails=True)
        self.assertFalse(self.output.exists())

    def test_partial_batch_cannot_replay_previous_success(self):
        selection = self.pair()
        approval = ["--approve", self.command("preview", *selection)["digest"]]

        def change_second(row, profile):
            self.rows[1].update(tip="changed")
            return self.apply_git(row, profile)
        with patch.object(self.git, "apply", change_second):
            self.command("apply", *selection, *approval, fails=True)
        self.rows[1].update(tip="abc")
        self.command("apply", *selection, *approval, fails=True)
        self.assertEqual(self.output.read_text(), "topic\n")

    def test_changed_risk_permanently_cancels_a_deferral(self):
        item = self.selection()[-1]
        self.command("defer", "--id", item, "--days", "1")
        with patch.dict(self.row, status="keep", action="", reason="active"):
            self.assertFalse(self.command("scan")["items"][0].get("deferred_until"))
        self.assertFalse(self.command("scan")["items"][0].get("deferred_until"))

    @unittest.skipUnless(os.name == "posix", "local UID required")
    def test_completion_cannot_revive_when_observed_checkout_evidence_reverts(self):
        import queue_core

        self.row.update(owner_uid=os.getuid(), owner_eligible=True, checkout=str(self.root),
                        status="investigate", action="", inventory="A")

        def inspect_owner(profile, github=False):
            completed = queue_core.owner_complete(profile, self.row)
            return [dict(self.row, completed=completed, reason="done" if completed else "waiting")]

        with patch.object(self.git, "scan", inspect_owner):
            for change in (dict(inventory="B"), dict(tip="def")):
                with self.subTest(change=change):
                    item = self.selection()[-1]
                    self.command("complete", "--id", item)
                    for _ in range(2):
                        self.assertTrue(self.command("scan")["items"][0]["completed"])
                    with patch.dict(self.row, change):
                        self.assertFalse(self.command("scan")["items"][0]["completed"])
                    self.assertFalse(self.command("scan")["items"][0]["completed"])

    def test_partial_scan_invalidates_changed_deferrals_only(self):
        self.rows.append(dict(self.row, name="second"))
        ids = {row["name"]: row["id"] for row in self.command("scan")["items"]}
        self.command("defer", "--id", ids["topic"], "--id", ids["second"], "--days", "1")
        with patch.object(sys.modules["queue_disk"], "scan", lambda p: None), patch.dict(self.row, tip="changed"):
            self.assertTrue(self.command("scan")["partial"])
        findings = {row["name"]: row for row in self.command("scan")["items"]}
        self.assertTrue(findings["second"]["deferred_until"])
        self.assertFalse(findings["topic"].get("deferred_until"))

    def test_actionable_finding_requires_nonblank_recovery(self):
        selection = self.selection()
        del self.row["recovery"]
        for value in (None, "", " \t", 123):
            with self.subTest(value=value):
                if value is not None:
                    self.row["recovery"] = value
                self.assertTrue(self.command("scan")["partial"])
                self.command("preview", *selection, fails=True)
        self.assertFalse(self.output.exists())
