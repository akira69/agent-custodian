"""Expiry is eligibility only. Exercise explicit purging in disposable state."""
import datetime as dt
import json
import os
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from test_agent_cleanup import OLD, SCRIPT, Fixture

sys.path.insert(0, str(SCRIPT.parent))
import agent_cleanup as cleanup
import recovery

DAY = 86400


class RetentionTests(Fixture):
    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state/agent-cleanup"
        self.root = self.state / "recovery"
        self.policy = self.state / "retention.json"
        self.host = recovery.host_id(self.state, create=True)

    def make(self, name="old.zip", *, age=40, kind="archive", state="quarantined", hold=False):
        # Create a pre-policy 30-day record and bind its actual file bytes.
        payload = self.tmp / "payload"
        if kind == "backup":
            payload.mkdir()
            (payload / "saved").write_bytes(b"recoverable")
        else:
            payload.write_bytes(b"recoverable")
        permissions = {}
        files, _ = recovery.inventory(payload, permissions=permissions)
        created = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=age)
        data = {"at": created.isoformat(), "expires": (created + dt.timedelta(days=30)).isoformat(),
                "host_id": self.host, "plan_id": "a" * 24, "nonce": uuid.uuid4().hex,
                "kind": kind, "state": state, "path": str(self.dev / name), "files": files,
                "permissions": permissions, "hold": hold}
        key = data["id"] = recovery._key(data)
        recovery.write_record(self.root, data)
        payload.rename(self.root / key / "payload")
        return key

    def preview(self):
        return json.loads(self.cli("purge", "--expired", "--json").stdout)

    def apply(self, plan, *ids):
        return self.cli("purge", "--plan", plan["plan_id"], *ids, "--apply", check=False)

    @patch.object(recovery, "_idle", return_value=None)
    def test_multica_purge_stale_origin_and_late_payload(self, idle):
        from test_multica import enroll

        key = self.make(kind="backup")
        items, skipped = recovery.preview_purge(self.root, time.time(), lambda _: False)
        self.assertEqual((len(items), skipped), (1, []))
        payload = self.root / key / "payload"
        enroll(self.state, self.dev)
        self.assertEqual(recovery.preview_purge(self.root, time.time(), lambda _: False), ([], [key]))
        with self.assertRaisesRegex(ValueError, "Multica"):
            recovery.purge(self.root, items, "b" * 24, lambda _: None)
        self.assertEqual((payload / "saved").read_bytes(), b"recoverable")
        enroll(self.state, self.repo)
        publish = recovery.write_record

        def late(root, record):
            publish(root, record)
            if record["state"] == "needs-review":
                enroll(self.state, payload)

        with patch.object(recovery, "write_record", late), self.assertRaisesRegex(ValueError, "Multica"):
            recovery.purge(self.root, items, "b" * 24, lambda _: None)
        self.assertEqual((payload / "saved").read_bytes(), b"recoverable")

    def test_purge_checks_original_pins_at_preview_and_apply(self):
        key = self.make()
        original = Path(recovery.load_record(self.root, key)["path"])
        items, skipped = recovery.preview_purge(self.root, time.time(), lambda path: path == original)
        self.assertEqual((items, skipped), ([], [key]))
        plan = self.preview()
        with patch.dict(self.env, {"AGENT_CLEANUP_PROTECT": str(original)}):
            self.assertNotEqual(self.apply(plan, "1").returncode, 0)
        self.assertTrue((self.root / key / "payload").exists())

    def test_purge_holds_recovery_created_before_working_build_enrollment(self):
        import queue_core

        build_root = self.dev / "builds"
        build_root.mkdir()
        key = self.make("builds/last-tested", age=60, kind="backup")
        plan = self.preview()
        self.assertEqual(plan["items"][0]["record"], key)
        index = self.state / "build-retention"
        index.mkdir(mode=0o700)
        family = dict(project="editor", target="desktop", platform="linux", architecture="x64", channel="stable",
                      root=str(build_root), keep_count=2, min_days=7, success_record=str(self.tmp / "missing.json"))
        queue_core._write(index / "families.json", {"version": 1, "build_families": [family]})
        self.assertEqual(self.preview()["items"], [])
        self.assertNotEqual(self.apply(plan, "1").returncode, 0)
        self.assertTrue((self.root / key / "payload" / "saved").is_file())

    @unittest.skipUnless(sys.platform.startswith("linux"), "local build inventory requires Linux")
    def test_purge_uses_receipt_age_when_original_build_path_is_reused(self):
        import build_retention
        import queue_core

        root = self.dev / "builds"
        root.mkdir()
        key = self.make("builds/reused", age=40, kind="backup")
        previous = self.preview()
        self.assertEqual(previous["items"][0]["record"], key)
        now = time.time()
        for name, age in (("tested", 80), ("failed-a", 10), ("failed-b", 9), ("reused", 100)):
            directory = root / name
            directory.mkdir()
            (directory / "artifact").write_text(name)
            os.utime(directory, (now - age * DAY,) * 2)
        index = self.state / "build-retention"
        index.mkdir(mode=0o700)
        tested = root / "tested"
        success = self.tmp / "success.json"
        family = dict(project="editor", target="desktop", platform="linux", architecture="x64", channel="stable",
                      root=str(root), keep_count=2, min_days=60, success_record=str(success))
        queue_core._write(index / "families.json", {"version": 1, "build_families": [family]})
        queue_core._write(success, {
            "version": 1, "family": {field: family[field] for field in build_retention.IDENTITY},
            "path": str(tested), "inventory_digest": build_retention.inventory_digest(tested),
            "tested_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        })
        self.assertEqual(self.preview()["items"], [])
        self.assertNotEqual(self.apply(previous, "1").returncode, 0)
        self.assertTrue((self.root / key / "payload" / "saved").is_file())

    def test_expiry_hold_and_changed_preview(self):
        expired_unheld_id = self.make()
        self.make("recent.zip", age=29)
        self.make("locked.zip", hold=True)
        self.make("incomplete.zip", state="verified")
        self.make("backup", kind="backup")
        self.make("worktree", kind="worktree")
        self.make("receipt", kind="nas")
        missing = self.make("missing.zip")
        (self.root / missing / "payload").unlink()
        self.policy.write_text('{"days": 30, "by_kind": {"backup": 45}}')
        record = recovery.load_record(self.root, expired_unheld_id)
        boundary = dt.datetime.fromisoformat(record["expires"]).timestamp()
        self.assertFalse(recovery.purge_candidates([record], {}, boundary - 0.001))
        self.assertEqual(recovery.purge_candidates([record], {}, boundary), [record])
        plan = self.preview()
        eligible_ids = [i["record"] for i in plan["items"]]
        self.assertEqual(eligible_ids, [expired_unheld_id])
        self.cli("hold", expired_unheld_id)
        self.assertFalse(self.preview()["items"])
        self.assertNotEqual(self.apply(plan, "1").returncode, 0)
        self.assertTrue((self.root / expired_unheld_id / "payload").exists())
        self.cli("unhold", expired_unheld_id)
        self.assertNotEqual(self.apply(plan, "1").returncode, 0)
        self.assertEqual(self.apply(self.preview(), "1").returncode, 0)

    def test_only_explicit_ids_and_correct_plan_can_purge(self):
        self.make("a.zip")
        self.make("b.zip")
        plan = self.preview()
        first, second = (i["record"] for i in plan["items"])
        original = Path(recovery.load_record(self.root, first)["path"])
        original.write_bytes(b"new work")
        self.scan("--only", "archives")
        for args in (("apply", "--plan", plan["plan_id"], "1"),
                     ("purge", "--plan", self.plan_id, "1", "--apply"),
                     ("purge", "--plan", plan["plan_id"], "1"),
                     ("purge", "--plan", plan["plan_id"], "--apply"),
                     ("purge", "--plan", plan["plan_id"], "1", "--app"),
                     ("purge", "--expired", "--apply")):
            self.assertEqual(self.cli(*args, check=False).returncode, 2, args)
        self.assertTrue((self.root / first / "payload").exists())
        result = self.apply(plan, "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / first / "payload").exists())
        self.assertTrue((self.root / second / "payload").exists())
        self.assertEqual(original.read_bytes(), b"new work")
        self.assertEqual(recovery.load_record(self.root, first)["state"], "purged")
        self.assertNotEqual(self.apply(plan, "1").returncode, 0)
        self.assertNotEqual(self.cli("restore", first, "--apply", check=False).returncode, 0)

    def test_changed_batch_or_conflicting_claim_removes_nothing(self):
        self.make()
        self.make("other.zip")
        plan = self.preview()
        first, last = (self.root / i["record"] / "payload" for i in plan["items"])
        with recovery.claim(self.state, [last.parent]):
            self.assertNotEqual(self.apply(plan, "1-2").returncode, 0)
            self.assertNotEqual(self.cli("hold", last.parent.name, check=False).returncode, 0)
        self.policy.write_text('{"days":90}')
        self.assertNotEqual(self.apply(plan, "1-2").returncode, 0)
        self.policy.unlink()
        old = last.stat()
        last.write_bytes(b"replacement")
        os.utime(last, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertNotEqual(self.apply(plan, "1-2").returncode, 0)
        self.assertEqual(first.read_bytes(), b"recoverable")
        self.assertEqual(last.read_bytes(), b"replacement")
        self.assertEqual(len(self.preview()["items"]), 1)

    def test_expiry_stored_and_never_shortened(self):
        self.policy.write_text('{"days": 9, "by_kind": {"archive": 60}}')
        source = self.dev / "source.zip"
        source.write_bytes(b"sample")
        os.utime(source, (OLD, OLD))
        self.scan("--only", "archives")
        self.assertEqual(self.cli("apply", "--quarantine", "1").returncode, 0)
        row, = json.loads(self.cli("history", "--json").stdout)["items"]
        when = dt.datetime.fromisoformat(row["at"]).timestamp()
        self.assertEqual(dt.datetime.fromisoformat(row["expires"]).timestamp(), when + 60 * DAY)
        self.assertFalse(row["hold"])
        record = recovery.load_record(self.root, row["id"])
        self.assertFalse(recovery.purge_candidates([record], {"days": 1}, when + 59 * DAY))
        self.assertFalse(recovery.purge_candidates([record], {"days": 90}, when + 61 * DAY))
        self.cli("hold", row["id"])
        self.cli("restore", row["id"], "--apply")
        self.assertTrue(recovery.load_record(self.root, row["id"])["hold"])
        self.assertEqual(source.read_bytes(), b"sample")

    def test_invalid_policy_and_records_fail_closed(self):
        key = self.make()
        for raw in ('[]', '{}{', '{"days":0}', '{"days":true}', '{"days":1.5}', '{"days":-2}',
                    '{"by_kind":[]}', '{"by_kind":{"archive":0}}', '{"days":1,"days":2}', '{"days":99999999}',
                    '{"by_kind":{"unknown":1}}', '{"day":1}'):
            self.policy.write_text(raw)
            self.assertEqual(self.cli("purge", "--expired", check=False).returncode, 2, raw)
        self.policy.unlink()
        for name in ("../" + key, "x", "a" * 32):
            self.assertEqual(self.cli("unhold", name, check=False).returncode, 2)
        record = recovery.load_record(self.root, key)
        for changes in ({"expires": record["at"]}, {"host_id": "0" * 32}, {"hold": 0}):
            (self.root / key / "manifest.json").write_text(json.dumps({**record, **changes}))
            self.assertFalse(self.preview()["items"])
        self.assertTrue((self.root / key / "payload").exists())

    def test_unknown_or_linked_contents_block_tree_purge(self):
        key = self.make("backup", kind="backup", state="restored")
        payload = self.root / key / "payload"
        plan = self.preview()
        self.assertEqual(len(plan["items"]), 1)
        receipt = payload.parent / "receipt.json"
        receipt.write_text("unknown")
        self.assertFalse(self.preview()["items"])
        self.assertNotEqual(self.apply(plan, "1").returncode, 0)
        receipt.unlink()
        outside = self.tmp / "outside"
        os.link(payload / "saved", outside)
        self.assertFalse(self.preview()["items"])
        self.assertNotEqual(self.apply(plan, "1").returncode, 0)
        self.assertEqual(outside.read_bytes(), b"recoverable")
        outside.unlink()
        result = self.apply(self.preview(), "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(payload.exists())

    def test_protected_payload_and_live_policy_in_history(self):
        key = self.make()
        plan = self.preview()
        payload = self.root / key / "payload"
        self.env["AGENT_CLEANUP_PROTECT"] = str(payload)
        self.assertNotEqual(self.apply(plan, "1").returncode, 0)
        self.assertFalse(self.preview()["items"])
        self.assertTrue(payload.exists())
        self.policy.write_text('{"days":90}')
        row, = json.loads(self.cli("history", "--json").stdout)["items"]
        self.assertEqual(dt.datetime.fromisoformat(row["expires"]) - dt.datetime.fromisoformat(row["at"]),
                         dt.timedelta(days=90))

    def test_verified_record_reserved_until_source_removal(self):
        path = self.dev / "old.zip"
        path.write_bytes(b"data")
        publish = recovery.write_record

        def during_copy(root, record):
            publish(root, record)
            if record["state"] == "verified":
                with self.assertRaisesRegex(RuntimeError, "claim"), recovery.claim(self.state, [root / record["id"]]):
                    self.fail("Verified record was available before removal")

        with patch.object(recovery, "write_record", during_copy):
            recovery.quarantine({"kind": "archive", "path": str(path)}, self.root, "a" * 24)

    def test_late_policy_change_during_revalidation(self):
        key = self.make()
        plan = self.preview()

        def extend(_path):
            self.policy.write_text('{"days":100}')

        with patch.object(recovery, "_idle", extend), self.assertRaises(ValueError):
            recovery.purge(self.root, plan["items"], plan["plan_id"], lambda _path: None)
        self.assertTrue((self.root / key / "payload").exists())

    def test_preview_leaves_existing_plans_intact(self):
        self.scan("--only", "archives")
        existing = self.state / (self.plan_id + ".json")
        os.utime(existing, (OLD, OLD))
        self.preview()
        self.assertTrue(existing.exists())

    def test_changes_during_purge_publication_keep_the_payload(self):
        key = self.make()
        plan = self.preview()
        publish = recovery.write_record

        def extend(root, record):
            publish(root, record)
            if record["state"] == "needs-review":
                self.policy.write_text('{"days":100}')

        with patch.object(recovery, "write_record", extend), self.assertRaises(ValueError):
            recovery.purge(self.root, plan["items"], plan["plan_id"], lambda _path: None)
        self.assertTrue((self.root / key / "payload").exists())

    def test_interrupted_purge_remains_visible(self):
        key = self.make()
        plan = self.preview()
        with patch.object(cleanup, "STATE_DIR", self.state), \
                patch.object(cleanup, "protected_paths", return_value=set()), \
                patch.object(recovery.run_archive, "remove_verified", side_effect=PermissionError("busy")), \
                self.assertRaises(SystemExit):
            cleanup.main(["purge", "--plan", plan["plan_id"], "1", "--apply"])
        self.assertTrue((self.root / key / "payload").exists())
        self.assertEqual(recovery.load_record(self.root, key)["state"], "needs-review")
        self.assertFalse(self.preview()["items"])

    def test_expired_preview_rejected(self):
        key = self.make()
        plan = self.preview()
        with patch.object(cleanup, "STATE_DIR", self.state), patch("time.time", return_value=time.time() + DAY + 1), \
                self.assertRaises(SystemExit):
            cleanup.main(["purge", "--plan", plan["plan_id"], "1", "--apply"])
        self.assertTrue((self.root / key / "payload").exists())
