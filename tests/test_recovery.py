"""Local recovery metadata and exclusion between clients."""
import datetime as dt
import json
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from test_agent_cleanup import OLD, SCRIPT, Fixture

sys.path.insert(0, str(SCRIPT.parent))
import recovery


class RecoveryTests(Fixture):
    def test_queue_claim_and_registration_are_visible_and_remain_blocking(self):
        queue = self.tmp / "state/agent-cleanup/queue"
        with recovery.claim(queue, [queue], operation="scan"):
            gate = queue / "claims/registering"
            gate.mkdir()
            rows = json.loads(self.cli("history", "--claims", "--json").stdout)["items"]
            self.assertEqual({r["state"] for r in rows}, {"registering", "claimed"})
            self.assertTrue(all(r["kind"] == "queue" and Path(r["claim_file"]).exists() for r in rows))
            self.assertIn("scan-", self.cli("history", "--claims").stdout)
            gate.rmdir()
            with self.assertRaisesRegex(RuntimeError, "Overlapping"), recovery.claim(queue, [queue]):
                self.fail("Queue claim bypassed")

    def test_claims_reject_history_filters(self):
        state = self.tmp / "state/agent-cleanup"
        state.mkdir(parents=True)
        with recovery.claim(state, [self.dev]):
            result = self.cli("history", "--claims", "--json")
            self.assertEqual(result.returncode, 0)
            claim, = json.loads(result.stdout)["items"]
            self.assertEqual(claim["path"], str(self.dev))
            for flag, value in (("--id", "missing"), ("--query", ""), ("--kind", "archive"),
                                ("--agent", "codex"), ("--since", "2026-01-01"), ("--until", "2026-12-31")):
                with self.subTest(flag=flag):
                    result = self.cli("history", "--claims", flag, value, "--json", check=False)
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("--claims", result.stderr)
                    self.assertIn(flag, result.stderr)
                    self.assertEqual(result.stdout, "")

    def test_history_sorts_instants_but_filters_recorded_dates(self):
        state = self.tmp / "state/agent-cleanup"
        utc = "2026-11-12T09:00:00+00:00"
        recovery.write_record(state / "recovery", {
            "at": utc, "id": "a" * 32, "host_id": "b" * 32, "plan_id": "c" * 24,
            "kind": "archive", "state": "verified",
        })
        east = "2026-11-12T10:00:00+02:00"
        legacy = "2026-11-12T08:30:00"
        west = "2026-11-11T23:30:00-10:00"
        events = [json.dumps({"at": at, "ok": True, "item": {"kind": "archive"}})
                  for at in (east, legacy, west)]
        (state / "history.jsonl").write_text("{bad\n" + "\n".join(events) + "\n")

        def timestamps(*args):
            rows = json.loads(self.cli("history", "--json", *args).stdout)["items"]
            return [row.get("at") for row in rows]

        self.assertEqual(timestamps(), [west, utc, legacy, east, None])
        self.assertEqual(timestamps("--since", "2026-11-12"), [utc, legacy, east])
        self.assertEqual(timestamps("--until", "2026-11-11"), [west])

    def test_plan_host_and_claim(self):
        target = self.dev / "out.zip"
        target.write_text("keep")
        os.utime(target, (OLD, OLD))
        self.scan("--only", "archives")
        state = self.tmp / "state/agent-cleanup"
        other = self.tmp / "other"
        original_plan = self.plan_id
        with patch.dict(self.env, XDG_STATE_HOME=str(other)):
            self.scan("--only", "archives")
            name = original_plan + ".json"
            (other / "agent-cleanup" / name).write_bytes((state / name).read_bytes())
            foreign_plan = self.cli("apply", "--plan", original_plan, "1", check=False)
        self.plan_id = original_plan
        with recovery.claim(state, [self.dev]):
            claim, = json.loads(self.cli("history", "--claims", "--json").stdout)["items"]
            self.assertEqual(claim["path"], str(self.dev))
            blocked = self.cli("apply", "1", check=False)
            self.assertEqual(blocked.returncode, 1)
            self.assertIn("claim", blocked.stdout.lower())
            self.assertTrue(target.exists())
            self.assertEqual(self.cli("apply", "1", "--dry-run").returncode, 0)
        self.assertTrue(target.exists())

        rendezvous = threading.Barrier(2, timeout=10)

        def compete(path):
            rendezvous.wait()
            try:
                with recovery.claim(state, [path]):
                    rendezvous.wait()
                    return 1
            except RuntimeError:
                rendezvous.wait()
                return 0

        with ThreadPoolExecutor(2) as workers:
            concurrent_winners = sum(workers.map(compete, (target, self.dev)))
        self.assertEqual((foreign_plan.returncode, concurrent_winners), (2, 1))
        self.assertEqual(self.cli("apply", "1").returncode, 0)
        self.assertFalse(target.exists())
        rows = json.loads(self.cli("history", "--kind", "archive", "--json").stdout)["items"]
        self.assertCountEqual([r["state"] for r in rows], ["not-applied", "applied"])
        row, = [r for r in rows if r["state"] == "applied"]
        self.assertEqual((row["plan_id"], row["state"]), (original_plan, "applied"))
        self.assertEqual(row["path"], str(target))

    def test_history_is_read_only_and_escapes_untrusted_text(self):
        state = self.tmp / "state/agent-cleanup"
        self.assertEqual(json.loads(self.cli("history", "--json").stdout)["items"], [])
        self.assertFalse(state.exists())
        state.mkdir(parents=True)
        legacy = {"at": "2026-11-12T04:05:06+00:00", "ok": True,
                  "item": {"kind": "worktree", "owner": "VS Code Copilot", "path": "/project/\x1b[2J\nfile",
                           "command": ["hidden-value"]}}
        log = state / "history.jsonl"
        log.write_text(json.dumps(legacy) + "\n{bad\n")
        raw = self.cli("history").stdout
        self.assertIn("unavailable", raw)
        self.assertNotIn("\x1b", raw)
        self.assertNotIn("hidden-value", raw)
        row, = json.loads(self.cli("history", "--json", "--agent", "copilot",
                                   "--query", "PROJECT", "--since", "2026-11-12",
                                   "--until", "2026-11-12").stdout)["items"]
        self.assertIn(row["id"], self.cli("history", "--id", row["id"]).stdout)
        self.assertNotIn(row["id"], self.cli("history", "--until", "2026-11-11").stdout)
        self.assertEqual(self.cli("history", "--since", "2026-13-42", check=False).returncode, 2)
        self.assertEqual(list(state.iterdir()), [log])


class RecordTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.record = {"id": "a" * 32, "kind": "archive", "state": "preparing",
                       "at": dt.datetime.now(dt.timezone.utc).isoformat(), "agent": "codex",
                       "project": "sandbox", "path": "/fixture/example.zip", "host_id": "b" * 32,
                       "plan_id": "c" * 24}

    def test_record_is_atomic_filtered_and_metadata_only(self):
        record = dict(self.record, payload={"secret": "never display"})
        recovery.write_record(self.root, record)
        with patch("os.replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            recovery.write_record(self.root, dict(record, state="verified"))
        row, = recovery.find_records(self.root, {"query": "sandbox", "agent": "codex"})
        self.assertEqual((row["state"], row["phase"]), ("needs-review", "preparing"))
        self.assertNotIn("secret", str(row))
        self.assertFalse(recovery.find_records(self.root, {"kind": "worktree"}))
        self.assertFalse(recovery.find_records(self.root, {"id": "a" * 30}))
        manifest = self.root / record["id"] / "manifest.json"
        manifest.write_bytes(b"{}")
        self.assertEqual(recovery.find_records(self.root, {})[0]["state"], "unavailable")
        with self.assertRaises(ValueError):
            recovery.write_record(self.root, dict(record, id="../other"))

    def test_refuse_unrecognized_or_incomplete_record(self):
        for change in ({"product": "someone-else"}, {"schema": 0},
                       {"host_id": "?"}, {"plan_id": "?"}, {"state": "maybe"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                recovery.write_record(self.root, dict(self.record, **change))
        self.assertFalse(list(self.root.iterdir()))

    def test_disjoint_claim_and_interrupted_claim(self):
        with self.assertRaisesRegex(ValueError, "stop"), recovery.claim(self.root, [self.root / "one"]), \
                recovery.claim(self.root, [self.root / "two"]):
            raise ValueError("stop")
        with recovery.claim(self.root, [self.root / "one"]), self.assertRaises(RuntimeError), \
                recovery.claim(self.root, [self.root / "one" / "sub"]):
            self.fail("descendant claim should have failed")
