import argparse
import contextlib
import errno
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"
sys.path.insert(0, str(SCRIPTS))
import queue_cli
import queue_core
import scheduled_review


@unittest.skipUnless(sys.platform.startswith("linux"), "locality requires Linux mount evidence")
class ScheduledReview(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.roots = self.base / "output"
        self.roots.mkdir()
        self.state = self.base / "state"
        self.profile = {"version": 1, "roots": [str(self.roots)],
                        "monitor": {"min_free_bytes": {str(self.roots): 0},
                                    "growth_bytes": {str(self.roots): 1}}}
        self.path = self.base / "profile.json"
        self.save()
        self.file = self.roots / "first"
        self.file.write_bytes(bytes(4096))

    def save(self):
        queue_core._write(self.path, self.profile)

    def invoke(self, profile=None):
        output, errors = io.StringIO(), io.StringIO()
        opts = argparse.Namespace(operation="monitor", profile=profile or self.path, json=True)
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = queue_cli.command(opts, self.state)
        return code, json.loads(output.getvalue()), errors.getvalue()

    def test_claim_pressure_and_private_forecast_are_independent_of_legacy_history(self):
        self.profile["monitor"]["claim_min_free_bytes"] = {str(self.roots): 2**62}
        self.save()
        (_, samples, minimum, _), = scheduled_review.forecast_view(self.path, self.state).values()
        self.assertEqual((samples, minimum), ([], 2**62))
        code, first, _ = self.invoke()
        self.assertEqual(code, 2)
        self.assertEqual(first["alerts"][0]["event"], "raised")
        volume, = first["monitor"]["volumes"]
        self.assertFalse(volume["can_claim_by_disk"])
        self.assertEqual(volume["forecast"]["seconds_to_minimum"], 0)
        series, = (self.state / "monitor").glob("*/forecast.json")
        self.assertEqual(series.stat().st_mode & 0o777, 0o600)
        last = series.read_bytes()
        with patch.object(scheduled_review, "MAX_ENTRIES", 0):
            code, incomplete, _ = self.invoke()
        self.assertEqual(code, 1)
        self.assertEqual(incomplete["alerts"], [
            {"kind": "forecast", "subject": volume["id"], "active": True, "event": ""},
        ])
        self.assertEqual(incomplete["monitor"]["volumes"], [])
        self.assertEqual(series.read_bytes(), last)
        self.assertEqual(self.invoke()[1]["alerts"][0]["event"], "")
        series.write_text("damaged")
        self.assertEqual(self.invoke()[1]["alerts"][0]["event"], "")
        self.profile["monitor"]["claim_min_free_bytes"][str(self.roots)] = 0
        self.save()
        code, recovered, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertEqual(recovered["alerts"][0]["event"], "recovered")

    def test_limit_reason(self):
        with patch.object(scheduled_review, "MAX_ENTRIES", 0):
            code, report, error = self.invoke()
        self.assertEqual(code, 1)
        self.assertEqual(report["monitor"]["coverage"]["reason"], "folder_too_large")
        self.assertIn("too large", error)
        self.assertNotIn(str(self.roots), error)

    def test_no_mutation_or_network(self):
        forbidden = ("subprocess.Popen", "socket.create_connection", "queue_core._collect",
                     "queue_core._review", "queue_core._apply", "queue_archive.scan",
                     "worker_review.validate", "dependency_rebuild.offers")
        with contextlib.ExitStack() as guards:
            for target in forbidden:
                guards.enter_context(patch(target, side_effect=AssertionError(target)))
            queue = self.state / "queue"
            self.state.mkdir(mode=0o700)
            queue.mkdir(mode=0o700)
            journal = queue / "existing.json"
            journal.write_text("untouched")
            code, report, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertFalse(report["partial"])
        self.assertEqual(report["items"], [])
        self.assertEqual(list(queue.iterdir()), [journal])
        self.assertEqual(journal.read_text(), "untouched")
        self.assertEqual(self.file.read_bytes(), bytes(4096))
        self.assertEqual(list(self.roots.iterdir()), [self.file])

    def test_remote_profile_refused(self):
        self.profile["github_repositories"] = ["example/remote"]
        self.save()
        with contextlib.ExitStack() as guards:
            guards.enter_context(patch("scheduled_review.observe", side_effect=AssertionError("provider")))
            guards.enter_context(patch("queue_core.load_profile", side_effect=AssertionError("general profile parser")))
            code, report, _ = self.invoke()
        self.assertEqual(code, 1)
        self.assertTrue(report["partial"])
        self.assertFalse(self.state.exists())

    def test_busy_writer(self):
        self.assertEqual(self.invoke()[0], 0)
        directory, = (self.state / "monitor").iterdir()
        with scheduled_review.writer(directory):
            self.assertEqual(self.invoke()[0], 1)

    def test_equivalent_profiles_share_lock_history_and_alerts(self):
        other_root = self.base / "second-root"
        other_root.mkdir()
        self.profile["roots"].append(str(other_root))
        self.profile["monitor"]["min_free_bytes"][str(self.roots)] = 2**62
        self.save()
        other_profile = self.base / "other-profile.json"
        queue_core._write(other_profile, dict(self.profile, roots=list(reversed(self.profile["roots"]))))
        first = self.invoke()[1]
        self.assertEqual(first["alerts"][0]["event"], "raised")
        directory, = (self.state / "monitor").iterdir()
        with scheduled_review.writer(directory):
            self.assertEqual(self.invoke(other_profile)[0], 1)
        code, next_report, _ = self.invoke(other_profile)
        self.assertEqual(code, 2)
        self.assertEqual(next_report["alerts"][0]["event"], "")
        self.assertEqual(len(json.loads((directory / "latest.json").read_bytes())["history"]), 2)
        self.assertEqual(list((self.state / "monitor").iterdir()), [directory])

    def test_full_state_volume(self):
        self.assertEqual(self.invoke()[0], 0)
        current, = (self.state / "monitor").glob("*/latest.json")
        old = current.read_bytes()
        with patch("scheduled_review.publish", side_effect=OSError(errno.ENOSPC, "private path")):
            code, report, errors = self.invoke()
        self.assertEqual(code, 1)
        self.assertTrue(report["partial"])
        self.assertNotIn("private path", errors)
        self.assertEqual(current.read_bytes(), old)

        self.profile["monitor"]["min_free_bytes"][str(self.roots)] = 2**62
        self.save()
        sync = scheduled_review.recovery._sync
        failed = False

        def fail_after_replacement(directory):
            nonlocal failed
            if directory == current.parent and not failed:
                staged = json.loads(current.read_bytes())
                self.assertEqual(staged["report"]["alerts"][0]["event"], "raised")
                failed = True
                raise OSError(errno.ENOSPC, "private path")
            sync(directory)

        with patch("scheduled_review.recovery._sync", side_effect=fail_after_replacement):
            code, report, errors = self.invoke()
        self.assertTrue(failed)
        self.assertEqual(code, 1)
        self.assertTrue(report["partial"])
        self.assertEqual(report["alerts"], [])
        self.assertNotIn("private path", errors)
        self.assertEqual(current.read_bytes(), old)
        self.assertEqual(self.invoke()[1]["alerts"][0]["event"], "raised")

    def test_restart_after_interrupted_publication_keeps_single_linked_state(self):
        self.assertEqual(self.invoke()[0], 0)
        current, = (self.state / "monitor").glob("*/latest.json")
        old = current.read_bytes()
        self.profile["monitor"]["min_free_bytes"][str(self.roots)] = 2**62
        self.save()

        # Terminate at the actual replacement boundary so Python cannot clean up staging.
        interrupt = """
import os
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import scheduled_review

replace = os.replace
def stop(source, destination):
    if Path(source).name == "candidate" and Path(destination).name == "latest.json":
        os._exit(77)
    return replace(source, destination)
os.replace = stop
scheduled_review.run(Path(sys.argv[2]), Path(sys.argv[3]))
"""
        result = subprocess.run([sys.executable, "-B", "-c", interrupt, str(SCRIPTS), str(self.path), str(self.state)],
                                capture_output=True, check=False, timeout=15)
        self.assertEqual(result.returncode, 77, result.stderr)
        backup, = current.parent.glob("*/previous")
        self.assertEqual(current.read_bytes(), old)
        self.assertEqual(current.stat().st_nlink, 1)
        self.assertEqual(backup.read_bytes(), old)
        self.assertEqual(backup.stat().st_nlink, 1)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(backup.stat().st_uid, os.getuid())
        self.assertNotEqual(backup.stat().st_ino, current.stat().st_ino)

        code, report, _ = self.invoke()
        self.assertEqual(code, 2)
        self.assertEqual(report["alerts"][0]["event"], "raised")
        self.assertEqual(len(json.loads(current.read_bytes())["history"]), 2)

    def test_deadline_enforced_before_each_entry_probe(self):
        (self.roots / "second").write_text("next entry")
        expired = False
        opened = os.open
        probes = []

        def instrument(path, flags, *args, **kwargs):
            nonlocal expired
            if path in ("first", "second"):
                probes.append(path)
                expired = True
            return opened(path, flags, *args, **kwargs)

        with contextlib.ExitStack() as hooks:
            hooks.enter_context(patch("os.open", side_effect=instrument))
            hooks.enter_context(patch("scheduled_review.time.monotonic", side_effect=lambda: 10 if expired else 0))
            with self.assertRaisesRegex(ValueError, "scan budget"):
                scheduled_review.observe(scheduled_review.LocalMounts(), [self.roots], [], 5)
        self.assertEqual(probes, ["first"])

    def test_restart_dedup(self):
        self.profile["monitor"]["min_free_bytes"][str(self.roots)] = 2**62
        self.save()
        first = self.invoke()[1]
        next_report = self.invoke()[1]
        self.assertEqual(first["status"], "warning")
        self.assertEqual(first["alerts"][0]["event"], "raised")
        self.assertEqual(next_report["alerts"][0]["event"], "")
        self.assertNotIn(str(self.roots), json.dumps(first["alerts"]))
        self.profile["monitor"]["min_free_bytes"][str(self.roots)] = 0
        self.save()
        self.assertEqual(self.invoke()[1]["alerts"][0]["event"], "recovered")

    def test_threshold_equality(self):
        prior = {}
        limits = {"min_free_bytes": {"volume": 100}, "growth_bytes": {"project": 8}}
        alerts, _ = scheduled_review.transitions(limits, {"volume": 100}, {"project": 8}, prior)
        self.assertEqual([item["kind"] for item in alerts], ["growth"])
        self.assertEqual(alerts[0]["event"], "raised")

    def test_missed_schedule_and_partial_failure_keep_baseline(self):
        self.assertEqual(self.invoke()[0], 0)
        current, = (self.state / "monitor").glob("*/latest.json")
        first = current.read_bytes()
        with patch("scheduled_review.observe", side_effect=ValueError("unavailable")):
            self.assertEqual(self.invoke()[0], 1)
        self.assertEqual(current.read_bytes(), first)
        for index in range(8):
            (self.roots / f"new-{index}").write_bytes(os.urandom(4096))
        previous = json.loads(first)["history"][-1]["at"]
        with patch("scheduled_review.time.time", return_value=previous + 2 * 86400):
            code, report, _ = self.invoke()
        self.assertEqual(code, 2)
        self.assertEqual(report["monitor"]["projects"][0]["elapsed_seconds"], 2 * 86400)
        self.assertEqual(len(json.loads(current.read_bytes())["history"]), 2)

    def test_active_forecast_on_replaced_volume_retires_without_recovery(self):
        self.profile["monitor"]["claim_min_free_bytes"] = {str(self.roots): 2**62}
        self.save()
        code, first, _ = self.invoke()
        self.assertEqual(code, 2)
        subject = first["monitor"]["volumes"][0]["id"]
        self.profile["monitor"]["claim_min_free_bytes"][str(self.roots)] = 0
        self.save()
        observe = scheduled_review.observe

        def remounted(*args):
            data = observe(*args)
            replacement = "a" * 64
            data["volumes"] = {replacement: next(iter(data["volumes"].values()))}
            data["roots"][str(self.roots)] = replacement
            data["projects"][str(self.roots)]["filesystem_id"] = replacement
            return data

        with patch.object(scheduled_review, "observe", side_effect=remounted):
            code, report, _ = self.invoke()
            self.assertEqual(code, 0)
            self.assertEqual(report["alerts"], [{
                "kind": "forecast", "subject": subject, "active": False,
                "event": "retired", "reason": "filesystem_changed",
            }])
            self.assertEqual(self.invoke()[1]["alerts"], [])

    def test_replaced_volume_keeps_growth_unknown(self):
        self.assertEqual(self.invoke()[0], 0)
        observe = scheduled_review.observe

        def replaced(*args):
            data = observe(*args)
            data["volumes"] = {"replacement": next(iter(data["volumes"].values()))}
            data["roots"][str(self.roots)] = "replacement"
            data["projects"][str(self.roots)]["filesystem_id"] = "replacement"
            return data

        with patch("scheduled_review.observe", side_effect=replaced):
            code, report, _ = self.invoke()
        self.assertEqual(code, 0)
        change, = report["monitor"]["projects"]
        self.assertEqual(change["reason"], "filesystem_changed")
        self.assertIsNone(change["growth_bytes"])
        self.assertIsNone(report["monitor"]["volumes"][0]["free_delta_bytes"])

    def write_allocation(self, path):
        with path.open("wb") as stream:
            stream.write(os.urandom(64 * 1024))
            stream.flush()
            os.fsync(stream.fileno())

    def test_replaced_root_does_not_raise_growth_alert(self):
        self.file.unlink()
        self.assertEqual(self.invoke()[0], 0)
        self.roots.rename(self.base / "retired-root")
        self.roots.mkdir()
        self.write_allocation(self.file)

        code, report, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertEqual(report["alerts"], [])
        change, = report["monitor"]["projects"]
        self.assertIsNone(change["growth_bytes"])
        self.assertIsInstance(report["monitor"]["volumes"][0]["free_delta_bytes"], int)

    def test_replaced_nested_project_does_not_clear_growth_alert(self):
        project = self.roots / "project"
        project.mkdir()
        self.profile["repositories"] = [str(project)]
        self.profile["monitor"]["growth_bytes"] = {str(project): 1}
        self.save()
        self.assertEqual(self.invoke()[0], 0)
        self.write_allocation(project / "grown")
        self.assertEqual(self.invoke()[1]["alerts"][0]["event"], "raised")

        project.rename(self.base / "retired-project")
        project.mkdir()
        code, report, _ = self.invoke()
        self.assertEqual(code, 2)
        (alert,) = report["alerts"]
        self.assertTrue(alert["active"])
        self.assertEqual(alert["event"], "")
        change = next(row for row in report["monitor"]["projects"] if row["project"] == project.name)
        self.assertIsNone(change["growth_bytes"])

    def test_legacy_history_does_not_clear_growth_alert(self):
        self.file.unlink()
        self.assertEqual(self.invoke()[0], 0)
        self.write_allocation(self.file)
        self.assertEqual(self.invoke()[1]["alerts"][0]["event"], "raised")
        latest, = (self.state / "monitor").glob("*/latest.json")
        state = json.loads(latest.read_bytes())
        for sample in state["history"]:
            for project in sample["projects"].values():
                project.pop("directory_id", None)
        queue_core._write(latest, state)

        self.file.unlink()
        code, report, _ = self.invoke()
        self.assertEqual(code, 2)
        (alert,) = report["alerts"]
        self.assertTrue(alert["active"])
        self.assertEqual(alert["event"], "")
        change, = report["monitor"]["projects"]
        self.assertIsNone(change["growth_bytes"])
        self.assertIsInstance(report["monitor"]["volumes"][0]["free_delta_bytes"], int)

    def test_remote_mount_refused_before_opening_scan_root(self):
        probe = scheduled_review.worker_roots.LinuxProbe()
        mountinfo = probe.mountinfo()
        mountinfo.append(f"123456 1 1:1 / {self.roots} rw - nfs4 fixture-server:/private rw")
        opened = os.open

        def check(path, *args, **kwargs):
            self.assertNotIn(Path(path), (self.roots, Path(self.roots.name)))
            return opened(path, *args, **kwargs)

        with patch.object(type(probe), "mountinfo", return_value=mountinfo), patch("os.open", side_effect=check):
            code, report, _ = self.invoke()
        self.assertEqual(code, 1)
        self.assertTrue(report["partial"])
        self.assertFalse(self.state.exists())

    def test_real_cli(self):
        env = dict(os.environ, HOME=str(self.base), XDG_STATE_HOME=str(self.state))
        result = subprocess.run([sys.executable, "-B", str(SCRIPTS / "agent_cleanup.py"), "queue", "monitor",
                                 "--profile", str(self.path), "--json"], env=env, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["monitor"]["version"], 1)
