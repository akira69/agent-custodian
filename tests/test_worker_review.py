"""Live legacy CLI and explicitly nominated recovery comparisons."""

import hashlib
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_multica_live as live
import queue_worker


@unittest.skipUnless(sys.platform.startswith("linux"), "worker pins require Linux")
class Review(unittest.TestCase):
    def setUp(self):
        case = live.Live()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.client = case.client
        for root in case.roots:
            root["lineage"] = [root["identity"][2]]
        self.profile = dict(
            _worker_roots=case.roots, _multica_live=True, _scan_cache={}
        )
        self.client.task.pop("project_id")
        self.client.task.pop("runtime_host")
        self.client.task.pop("scratch_dirs")
        self.client.issues[0].update(status_category="done")
        self.client.unsupported.add("pending")
        self.source = Path(case.paths[1])
        self.file = self.source / "payload"
        self.file.write_bytes(b"new")
        self.catalog = case.base / "manifest.json"
        self.receipt = case.base / "receipt.json"
        manifest = {}
        for path in (self.source, self.file):
            st = path.stat()
            manifest[str(path.relative_to(self.source))] = [
                st.st_mode,
                st.st_uid,
                st.st_gid,
                st.st_mtime_ns,
                st.st_size if path.is_file() else None,
                hashlib.sha256(path.read_bytes()).hexdigest()
                if path.is_file()
                else None,
            ]
        self.catalog.write_text(json.dumps(manifest))
        self.catalog.chmod(0o600)
        self.receipt.write_text(
            json.dumps(
                dict(
                    run=live.RUN,
                    issue="TEST-1",
                    source=str(self.source),
                    restored=True,
                    files=1,
                    catalog=self.catalog.name,
                    catalog_sha256=hashlib.sha256(
                        self.catalog.read_bytes()
                    ).hexdigest(),
                )
            )
        )
        self.receipt.chmod(0o600)
        self.target = dict(
            path=str(self.source),
            receipt=str(self.receipt),
            issue_id=live.ISSUE,
            runtime_id=live.RUNTIME,
            run_id=live.RUN,
            sha256=hashlib.sha256(self.receipt.read_bytes()).hexdigest(),
        )
        self.profile["worker_reviews"] = [self.target]

    def scan(self):
        with (
            patch.object(queue_worker.run_archive, "run_tool", self.client),
            patch.object(queue_worker, "activity", return_value=[]),
        ):
            return queue_worker.scan(self.profile)

    def test_legacy_evidence_is_advisory(self):
        (row,) = self.scan()
        self.assertTrue(row["comparison"]["matches"])
        self.assertEqual(row["comparison"]["issue"], "TEST-1")
        self.assertEqual(row["comparison"]["project"], live.PROJECT)
        self.assertTrue(row["incomplete"])
        self.assertEqual((row["action"], row["savings"]), ("", 0))
        self.assertGreater(row["bytes"], 0)
        self.assertNotIn("issue_open", row["reasons"])
        st = self.file.stat()
        self.file.write_bytes(b"old")
        os.utime(self.file, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertFalse(self.scan()[0]["comparison"]["matches"])

    def test_mismatch_and_writer_prevent_inspection(self):
        with patch("worker_review.compare", side_effect=AssertionError("inspected")):
            for key in ("runtime_id", "issue_id", "run_id", "sha256"):
                with (
                    self.subTest(key=key),
                    patch.dict(
                        self.target, {key: live.OTHER if key != "sha256" else "0" * 64}
                    ),
                ):
                    self.assertFalse(self.scan()[0]["comparison"]["matches"])
            self.client.pages[None][0].append(
                dict(self.client.task, id=live.OTHER, status="queued")
            )
            self.assertIn("queued_writer", self.scan()[0]["reasons"])

    def test_hold_alias_or_catalog_change(self):
        (self.source.parent / ".keep").touch()
        self.assertFalse(self.scan()[0]["comparison"]["matches"])
        (self.source.parent / ".keep").unlink()
        self.catalog.write_text("{}")
        self.assertFalse(self.scan()[0]["comparison"]["matches"])

    def test_compact_partial_groups_but_does_not_lose_activity(self):
        del self.profile["worker_reviews"]
        tasks = self.client.pages[None][0]
        tasks.extend(
            dict(self.client.task, id=f"bbbbbbbb-0000-4000-8000-{i:012d}")
            for i in range(100)
        )
        tasks[10]["status"] = "running"
        rows = self.scan()
        self.assertLessEqual(len(rows), 2)
        self.assertTrue(all(not r["action"] and r["incomplete"] for r in rows))
        self.assertIn("active_writer", rows[0]["reasons"])
        self.assertEqual(self.profile["_scan_cache"]["worker"]["summary"]["runs"], 101)

    def test_unrelated_issue_does_not_contaminate_job(self):
        self.client.pages[None][0].append(
            dict(self.client.task, id=live.OTHER, issue_id=live.OTHER)
        )
        evidence = live.live.collect(
            self.profile["_worker_roots"], self.client, lambda: 100
        )
        self.assertIn("unmatched_issue", evidence["errors"])
        self.assertNotIn(
            "unmatched_issue",
            next(j for j in evidence["jobs"] if j["run_id"] == live.RUN)["reasons"],
        )

    def test_activity_probe_never_sees_custodians_own_checkout_handle(self):
        def handles(path):
            return [
                fd for fd in Path("/proc/self/fd").iterdir() if fd.resolve() == path
            ]

        with (
            patch.object(queue_worker.run_archive, "run_tool", self.client),
            patch.object(queue_worker, "activity", handles),
        ):
            (row,) = queue_worker.scan(self.profile)
        self.assertTrue(row["comparison"]["matches"])

    def test_other_issue_sharing_path_blocks_comparison(self):
        with patch(
            "worker_review.compare", side_effect=AssertionError("active checkout")
        ):
            for path in (self.source.parent, self.source, self.file):
                task = dict(
                    self.client.task,
                    id=live.OTHER,
                    issue_id=live.OTHER,
                    status="queued",
                    work_dir=str(path),
                )
                self.client.pages[None] = ([self.client.task, task], "")
                self.assertIn("queued_writer", self.scan()[0]["reasons"])

    def test_late_change_after_read(self):
        calls = []

        def probe(path):
            calls.append(path)
            if len(calls) == 2:
                stamp = self.file.stat()
                self.file.write_bytes(b"old")
                os.utime(self.file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            return []

        with (
            patch.object(queue_worker.run_archive, "run_tool", self.client),
            patch.object(queue_worker, "activity", probe),
        ):
            (row,) = queue_worker.scan(self.profile)
        self.assertFalse(row["comparison"]["matches"])

    def test_legacy_chart_uses_allocated(self):
        import queue_core

        items = [
            dict(self.scan()[0], id="entry", provider="worker", fingerprint="proof")
        ]
        profile = dict(self.profile, protected_paths=[], protected_branches=[])

        def collect(current):
            current["_review_cache"].update(self.profile["_scan_cache"])
            return items, {"worker": dict(at=1, error="incomplete")}

        with patch.object(queue_core, "_collect", collect):
            report = queue_core._scan(self.receipt.parent, profile, {})
        self.assertEqual(report["items"][0]["logical_bytes"], 3)
        self.assertEqual(report["items"][0]["bytes"], self.file.stat().st_blocks * 512)

    def test_new_writer_after_long_comparison_invalidates_review(self):
        import worker_review

        original = worker_review.compare

        def change(*args):
            result = original(*args)
            self.client.pages[None][0].append(
                dict(self.client.task, id=live.OTHER, status="queued")
            )
            return result

        with patch.object(worker_review, "compare", change):
            (row,) = self.scan()
        self.assertFalse(row["comparison"]["matches"])
        self.assertIn("changed_roster", row["comparison"]["gaps"])
        self.assertEqual(row["bytes"], 0)

    def test_expired_evidence_stops_before_next_target(self):
        import worker_review

        job = live.live.collect(
            self.profile["_worker_roots"], self.client, lambda: 100
        )["jobs"][0]
        evidence = {"coverage": ["incomplete_issue_fields"], "started_at": 100}
        self.profile["worker_reviews"].append(dict(self.target))
        clock = [100]
        calls = []

        def compare(*args):
            calls.append(1)
            clock[0] += live.live.MAX_CAPTURE_SECONDS + 1
            return [{"bytes": 3}]

        with patch("worker_review.compare", compare):
            rows = list(
                worker_review.nominated(
                    self.profile, [job], evidence, lambda p: [], lambda: clock[0]
                )
            )
        self.assertEqual(len(calls), 1)
        self.assertIn("stale_evidence", rows[1]["comparison"]["gaps"])

    def test_exact_signed_release_is_separate_from_retirement(self):
        import shutil
        import subprocess
        import worker_release

        if not shutil.which("ssh-keygen"):
            self.skipTest("requires OpenSSH")
        key = self.catalog.with_name("signing")
        target = self.catalog.with_name("request.json")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        public = " ".join(key.with_suffix(".pub").read_text().split()[:2])
        self.profile["_release_request"] = target

        def check(status):
            row, = self.scan()
            self.assertEqual(self.profile["_scan_cache"]["worker"]["release"]["state"], status)
            self.assertEqual((row["status"], row["action"], row["savings"]), ("keep", "", 0))
            self.assertTrue(row["incomplete"])
            return row

        with self.assertRaises(ValueError):
            worker_release._batch(self.profile, [], {})
        check("requested")
        request = json.loads(target.read_bytes())
        self.assertEqual(request["members"][0]["run_id"], live.RUN)
        self.assertEqual(request["action"], "retire-checkout")
        check("invalid")  # Existing requests are never overwritten.
        del self.profile["_release_request"]
        self.profile["worker_release"] = dict(request=str(target), public_key=public)
        worker_release.validate(self.profile)
        check("invalid")
        subprocess.run(["ssh-keygen", "-Y", "sign", "-q", "-n", worker_release.NAMESPACE, "-f", key, target], check=True)
        signature = Path(str(target) + ".sig")
        signature.chmod(0o600)
        row = check("verified")
        self.assertIn("Independent recovery", row["reason"])
        with patch.dict(self.profile["worker_release"], public_key="ssh-ed25519 " + "A" * 68):
            check("invalid")
        with patch.dict(self.client.task, updated_at="2026-01-02"):
            check("invalid")
        with patch.dict(self.client.task, retry=True):
            check("blocked")
        with patch("queue_worker.time.time", return_value=request["expires"]):
            check("invalid")
        with patch("queue_worker.time.time", return_value=request["issued"]-1):
            check("invalid")
        signature.chmod(0o644)
        check("invalid")
        signature.chmod(0o600)
        target.write_bytes(target.read_bytes() + b" ")
        check("invalid")

    def test_release_request_fails_closed_on_writer_and_unsafe_output(self):
        import worker_release

        output = self.source / "unsafe.json"
        self.profile["worker_roots"] = [{"path":str(self.source.parent)}]
        self.profile["worker_release"] = dict(request=str(output), public_key="not a key")
        with self.assertRaises(ValueError):
            worker_release.validate(self.profile)
        del self.profile["worker_release"]
        self.profile["_release_request"] = output
        self.scan()
        self.assertFalse(output.exists())
        self.assertEqual(self.profile["_scan_cache"]["worker"]["release"]["state"], "invalid")
        self.profile["_release_request"] = self.catalog.with_name("blocked.json")
        self.client.pages[None][0].append(dict(self.client.task, id=live.OTHER, status="queued"))
        self.scan()
        self.assertFalse(self.profile["_release_request"].exists())
        self.assertEqual(self.profile["_scan_cache"]["worker"]["release"]["state"], "blocked")

    def test_lost_binding_after_comparison_blocks_entire_request(self):
        import worker_review

        self.profile["_release_request"] = self.catalog.with_name("lost.json")
        original = worker_review.compare

        def lose_binding(*args):
            checked = original(*args)
            self.source.rename(self.source.with_name("moved"))
            return checked

        with patch.object(worker_review, "compare", lose_binding):
            row, = self.scan()
        self.assertFalse(row["comparison"]["matches"])
        self.assertEqual(row["comparison"]["release"], "blocked")
        self.assertFalse(self.profile["_release_request"].exists())
