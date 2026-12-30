"""Exercise one-use previews, interrupted writes and accounting in disposable fixtures."""

import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import queue_archive
import queue_core
import queue_disk
import queue_disk_actions
import queue_receipts
import queue_worker
import recovery
import test_cache_evidence
import test_queue_archive
import test_queue_core
import test_queue_disk
import test_queue_git


class Flow(unittest.TestCase):
    def fixture(self, cls):
        case = cls()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_interrupted_batch(self):
        f = self.fixture(test_queue_core.QueueTests)
        f.rows.extend(dict(f.row, name=name) for name in ("second", "third"))
        ids = [r["id"] for r in f.command("scan")["items"]]
        args = ["--action", "remove-local", *(arg for i in ids for arg in ("--id", i))]
        digest = f.command("preview", *args)["digest"]
        approval = [*args, "--approve", digest]
        writes = []

        def stop(row, profile):
            writes.append(row["id"])
            if len(writes) == 2:
                raise KeyboardInterrupt
            return {"result": "ok"}

        with patch.object(f.git, "apply", stop):
            with self.assertRaises(KeyboardInterrupt):
                f.command("apply", *approval)
            (file,) = f.state.rglob("action-*.json")
            receipt = queue_core._read(file)
            states = [o["state"] for o in receipt["outcomes"]]
            self.assertEqual(states, ["complete", "uncertain", "untouched"])
            self.assertEqual(receipt["approval_digest"], digest)
            self.assertEqual(receipt["version"], 1)
            if os.name == "posix":
                self.assertEqual(file.stat().st_mode & 0o077, 0)
            f.command("apply", *approval, fails=True)
            f.command("scan")
            f.command("preview", *args, fails=True)
            f.command("preview", *args[:4], fails=True)
            f.command("reconcile", "--receipt", digest, "--inspected")
            f.command("preview", *args, fails=True)
            f.command("scan")
            f.command("preview", *args)
            f.command("apply", *approval, fails=True)
            replay_writes = len(writes) - 2
            self.assertEqual(replay_writes, 0)

    def test_recovery_roots_cannot_probe_offline_worker_or_parent(self):
        f, _ = self.archive_fixture()
        retained = shutil.copytree(f.source, f.other / f.source.name)
        queue_archive.apply(f.select("archive"), f.profile)
        self.assertTrue(f.select("retire"))
        f.profile["worker_roots"] = [{"path": str(retained)}]
        local = queue_archive.transport.local
        for root in (retained, f.other):
            with self.subTest(root=root):
                f.config["independent_roots"] = [str(root)]

                def check(path):
                    self.assertFalse(path.is_relative_to(retained), path)
                    return local(path)

                with patch.object(queue_archive.transport, "local", check):
                    self.assertFalse(any(row["action"] == "retire" for row in f.scan()))

    def test_cache_recovery_and_profile_cannot_overlap_worker(self):
        f = self.fixture(test_cache_evidence.CacheEvidence)
        folder = f.install(f.selection, "2.0.0")
        f.installer("one.vsix")
        profile = f.load()
        for worker in (folder, f.retained, f.selection.parent):
            with self.subTest(worker=worker):
                active = dict(profile, worker_roots=[{"path": str(worker)}])
                with patch("cache_evidence._stamp", side_effect=AssertionError("opened proof")):
                    rows = queue_disk.scan(active)
                    self.assertFalse(any(r.get("cache_verified") for r in rows))

    def test_installer_switch_during_final_hash(self):
        for target in ("selection", "installed", "retained"):
            with self.subTest(target=target):
                self.check_installation_change(target)

    def check_installation_change(self, target):
        f = self.fixture(test_cache_evidence.CacheEvidence)
        folder = f.install(f.selection, "2.0.0")
        path = f.installer("one.vsix")
        profile = dict(f.load(), _queue_actions=True, _expires=float("inf"))
        rows = queue_disk.scan(profile)
        if not sys.platform.startswith("linux"):
            self.assertFalse(any(r.get("cache_verified") for r in rows))
            return
        row = next(r for r in rows if r.get("cache_verified"))
        policy = queue_disk.Policy(profile)
        digest = queue_disk._digest

        def race(item, stamp):
            result = digest(item, stamp)
            if item == path:
                if target == "selection":
                    f.install(f.selection, "1.0.0")
                elif target == "installed":
                    metadata = folder / "package.json"
                    metadata.write_text(metadata.read_text().replace("demo", "changed"))
                else:
                    def check_reader(candidate):
                        if candidate == f.retained / path.name:
                            raise ValueError("new reader")
                    recovery._idle.side_effect = check_reader
            return result

        with patch.object(queue_disk, "_digest", race), self.assertRaises(ValueError):
            queue_disk_actions.retire_cache_file(row, policy, lambda *_: None)
        self.assertTrue(path.is_file())

    @unittest.skipUnless(os.name == "posix", "Quarantine requires POSIX file ownership")
    def test_disposable_quarantine_receipt(self):
        for interruption in ("none", "mid-copy", "after-remove"):
            with self.subTest(interruption=interruption):
                self.check_disposable_quarantine(interruption)

    def check_disposable_quarantine(self, interruption):
        f = self.fixture(test_queue_disk.DiskQueue)
        output = f.cache()
        size = output.stat().st_size
        profile = f.root / "profile.json"
        queue_core._write(profile, {"version": 1, "roots": [], "generated_roots": [str(f.runs)], "min_bytes": 1})

        def run(operation, **kwargs):
            opts = SimpleNamespace(profile=profile, github=False, remote=False, operation=operation, **kwargs)
            return queue_core.run(opts, f.state)

        def interrupt_copy(source, destination, files):
            destination.mkdir()
            (destination / "partial").write_bytes(b"x")
            raise KeyboardInterrupt

        def interrupt_after_remove(*args, **kwargs):
            remove(*args, **kwargs)
            raise KeyboardInterrupt

        row = next(r for r in run("scan")["items"] if r["kind"] == "cache")
        run("complete", ids=[row["id"]])
        run("scan")
        args = {"ids": [row["id"]], "action": "quarantine"}
        digest = run("preview", **args)["digest"]
        if interruption == "none":
            self.assertFalse(run("apply", approve=digest, **args)["failed"])
        else:
            remove = recovery.run_archive.remove_verified
            hook = (patch.object(recovery, "_copy", interrupt_copy) if interruption == "mid-copy"
                    else patch.object(recovery.run_archive, "remove_verified", interrupt_after_remove))
            with hook, self.assertRaises(KeyboardInterrupt):
                run("apply", approve=digest, **args)
        journal = run("receipt", receipt=digest, redacted=False)
        self.assertEqual(output.exists(), interruption == "mid-copy")
        self.assertEqual(journal["confirmed_reclaimed"], 0)
        self.assertEqual(journal["outcomes"][0]["state"], "complete" if interruption == "none" else "uncertain")
        (volume,) = journal["volumes"].values()
        self.assertEqual(volume["staging_bytes"], None if interruption == "mid-copy" else size)
        member = journal["members"][0]
        record = recovery.load_record(f.state / "recovery", member["recovery_id"])
        self.assertEqual(member["files"], record["files"])

    def test_redacted_legacy(self):
        f = self.fixture(test_queue_disk.DiskQueue)
        queue_core._write(f.queue / "action-old.json", {"old": {"status": "started"}})
        (legacy,) = queue_core._journals(f.queue)
        self.assertEqual(queue_receipts.redacted(legacy)["volumes"], [])

    def test_same_volume_quarantine(self):
        f = self.fixture(test_queue_core.QueueTests)
        f.row.update(action="quarantine", kind="generated")
        with patch.dict(
            sys.modules,
            queue_disk=SimpleNamespace(scan=lambda profile: [f.row], apply=f.apply_git),
            queue_git=SimpleNamespace(scan=lambda *a, **kw: []),
        ):
            selection = f.selection()
            digest = f.command("preview", *selection)["digest"]
            result = f.command("apply", *selection, "--approve", digest)
            self.assertEqual(result["confirmed_reclaimed"], 0)

    def start_patch(self, hook):
        self.addCleanup(hook.stop)
        return hook.start()

    def archive_fixture(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("Archive verification requires Linux mount and file identities")
        f = self.fixture(test_queue_archive.Archive)
        path = f.root / "profile.json"
        queue_core._write(
            path,
            {
                "version": 1,
                "roots": [],
                "archive": f.config,
                "generated_roots": [str(f.runs)],
                "min_bytes": 1,
            },
        )

        def run(operation, **kwargs):
            opts = SimpleNamespace(
                profile=path, github=False, remote=False, operation=operation, **kwargs
            )
            return queue_core.run(opts, f.state)

        def approve(action):
            (row,) = [r for r in run("scan")["items"] if r["action"] == action]
            plan = run("preview", ids=[row["id"]], action=action)
            return run("apply", ids=[row["id"]], action=action, approve=plan["digest"])

        self.start_patch(patch("queue_archive_io.check_tool"))
        self.start_patch(
            patch(
                "queue_archive_io.crypt",
                side_effect=lambda key, src, dest, **kwargs: shutil.copyfile(src, dest),
            )
        )
        return f, approve

    def test_archive_only(self):
        f, approve = self.archive_fixture()
        result = approve("archive")
        self.assertEqual(result["confirmed_reclaimed"], 0)
        self.assertTrue(f.source.exists())
        receipt = queue_core._read(next(f.state.rglob("action-*.json")))
        self.assertTrue(receipt["members"][0]["archive_digest"])
        self.assertGreater(
            sum(v["staging_bytes"] for v in receipt["volumes"].values()), 0
        )
        self.assertNotIn("key_id", json.dumps(receipt))
        restored = approve("restore-archive")
        (item,) = restored["results"].values()
        self.assertEqual(
            item["result"]["receipt"], receipt["outcomes"][0]["result"]["receipt"]
        )
        self.assertEqual(
            (Path(item["result"]["restored"]) / "result.log").read_bytes(),
            (f.source / "result.log").read_bytes(),
        )
        self.assertEqual(restored["confirmed_reclaimed"], 0)

    def test_legacy_receipt_restore(self):
        f, approve = self.archive_fixture()
        archived = approve("archive")
        (entry,) = archived["results"].values()
        receipt = Path(entry["result"]["receipt"])
        self.assertEqual(receipt.parent.name, "archives")
        self.assertEqual(queue_core._read(receipt)["version"], 1)
        offline = f.source.rename(f.root / "legacy-original")
        restored = approve("restore-archive")
        (entry,) = restored["results"].values()
        destination = Path(entry["result"]["restored"])
        self.assertFalse(f.source.exists())
        self.assertEqual(restored["confirmed_reclaimed"], 0)
        self.assertEqual((destination / "result.log").read_bytes(), (offline / "result.log").read_bytes())

    def test_archive_allocations_and_uncertain_sharing(self):
        f, approve = self.archive_fixture()
        shutil.copytree(f.source, f.other / f.source.name)
        archive = approve("archive")
        self.assertGreater(sum(v["allocated"] for v in archive["volumes"].values()), 0)
        retired = approve("retire")
        self.assertFalse(retired["failed"])
        (measured,) = [v for v in retired["volumes"].values() if v["allocated"]]
        self.assertTrue(measured["sharing_unknown"])
        self.assertEqual(measured["eligible"], 0)

    def test_staging_persisted_on_failure_after_publication(self):
        f, approve = self.archive_fixture()
        with patch.object(
            queue_archive, "_verify", side_effect=ValueError("post-publication failure")
        ):
            result = approve("archive")
        self.assertTrue(result["failed"])
        (package,) = f.target.glob("*.tar.gpg")
        journal = queue_core._read(next(f.state.rglob("action-*.json")))
        self.assertEqual(
            sum(v["staging_bytes"] for v in journal["volumes"].values()),
            package.stat().st_size * 2,
        )
        self.assertTrue(f.source.exists())

    def test_partial_stage_is_unknown(self):
        f, approve = self.archive_fixture()

        def partial(key, src, dest, **kwargs):
            dest.write_bytes(b"partial")
            raise OSError("stopped")

        with patch("queue_archive_io.crypt", side_effect=partial):
            result = approve("archive")
        self.assertTrue(result["failed"])
        journal = queue_core._read(next(f.state.rglob("action-*.json")))
        (volume,) = [
            v for v in journal["volumes"].values() if v["staging_bytes"] is None
        ]
        self.assertGreater(volume["staging_completed_bytes"], 0)
        self.assertTrue(f.source.exists())

    def test_final_digest_can_introduce_a_hold_or_expiry(self):
        for change in ("hold", "expiry", "recovery"):
            with self.subTest(change=change):
                self.check_final_digest(change)

    def check_final_digest(self, change):
        f, approve = self.archive_fixture()
        retained = shutil.copytree(f.source, f.other / f.source.name)
        approve("archive")
        target = f.source / "result.log"
        original = target.read_bytes()
        digest = queue_disk._digest
        triggered = []
        clock = self.start_patch(
            patch("queue_archive.time.time", return_value=1900000000)
        )

        def after_hash(path, stamp):
            result = digest(path, stamp)
            if path == target and not triggered:
                (receipt,) = f.state.rglob("archives/*.json")
                if queue_core._read(receipt)["status"] == "retiring":
                    triggered.append(change)
                    if change == "hold":
                        (f.source / ".keep").touch()
                    elif change == "expiry":
                        clock.return_value += 901
                    else:
                        (retained / target.name).write_bytes(b"changed")
            return result

        with patch.object(queue_disk, "_digest", side_effect=after_hash):
            result = approve("retire")
        self.assertEqual(triggered, [change])
        self.assertTrue(result["failed"])
        self.assertEqual(target.read_bytes(), original)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux cache proofs")
    def test_exact_cache_and_redacted_export(self):
        f = self.fixture(test_cache_evidence.CacheEvidence)
        f.install(f.selection, "2.0.0")
        source = f.installer("demo.vsix")
        sibling = f.installers / "sibling"
        sibling.write_bytes(b"other")
        profile = f.root / "profile.json"
        queue_core._write(profile, f.profile)

        def run(operation, **kwargs):
            opts = SimpleNamespace(
                profile=profile,
                github=False,
                remote=False,
                operation=operation,
                **kwargs,
            )
            return queue_core.run(opts, f.root / "private")

        action = "retire-cache-file"
        (row,) = [r for r in run("scan")["items"] if r["action"] == action]
        args = {"action": action, "ids": [row["id"]]}
        preview = run("preview", **args)
        before = source.stat()
        original = source.read_bytes()
        source.write_bytes(b"x" * len(original))
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(ValueError):
            run("apply", approve=preview["digest"], **args)
        self.assertTrue(source.exists())
        source.write_bytes(original)
        run("scan")
        digest = run("preview", **args)["digest"]
        result = run("apply", approve=digest, **args)
        self.assertFalse(result["failed"])
        self.assertFalse(source.exists())
        self.assertEqual(sibling.read_bytes(), b"other")
        self.assertIsNone(result["confirmed_reclaimed"])
        receipt = run("receipt", receipt=digest, redacted=False)
        self.assertEqual(receipt["receipt_id"], result["receipt_id"])
        (member,) = receipt["members"]
        self.assertEqual(member["files"][source.name]["sha256"], row["sha256"])
        self.assertEqual(Path(member["retained"]["path"]).read_bytes(), original)
        self.assertEqual(member["restore_path"], source.name)
        report = run("scan")
        self.assertTrue(
            any(
                r["receipt_id"] == digest and r["restore_steps"]
                for r in report["receipts"]
            )
        )
        share = json.dumps(run("receipt", receipt=digest, redacted=True))
        for private in (
            str(f.root),
            source.name,
            receipt["host"],
            row["sha256"],
            digest,
        ):
            self.assertNotIn(private, share)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux cache proofs")
    def test_late_cache_hold_stops_batch_and_preserves_siblings(self):
        f = self.fixture(test_cache_evidence.CacheEvidence)
        f.install(f.selection, "2.0.0")
        paths = [f.installer(name + ".vsix") for name in ("first", "second")]
        originals = [path.read_bytes() for path in paths]
        profile = f.root / "profile.json"
        queue_core._write(profile, f.profile)

        def run(operation, **kwargs):
            opts = SimpleNamespace(
                profile=profile,
                github=False,
                remote=False,
                operation=operation,
                **kwargs,
            )
            return queue_core.run(opts, f.root / "private")

        action = "retire-cache-file"
        ids = [r["id"] for r in run("scan")["items"] if r["action"] == action]
        self.assertEqual(len(ids), 2)
        args = {"action": action, "ids": ids}
        digest = run("preview", **args)["digest"]
        recheck = queue_disk.recheck_cache_file

        def add_hold(*args):
            proof = recheck(*args)
            (f.installers / ".keep").touch()
            return proof

        with patch.object(queue_disk, "recheck_cache_file", side_effect=add_hold):
            result = run("apply", approve=digest, **args)
        self.assertEqual(result["states"], ["uncertain", "untouched"])
        self.assertEqual(result["confirmed_reclaimed"], 0)
        self.assertEqual([path.read_bytes() for path in paths], originals)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux cache proofs")
    def test_nas_cache_retains_marker_and_recovery(self):
        f = self.fixture(test_cache_evidence.CacheEvidence)
        profile = f.root / "profile.json"
        f.state = f.state.parent / queue_core._digest(str(profile))[:24]
        f.state.mkdir(mode=0o700)
        source, marker, archive = f.model()
        queue_core._write(profile, f.profile)

        def run(operation, **kwargs):
            opts = SimpleNamespace(
                profile=profile,
                github=False,
                remote=False,
                operation=operation,
                **kwargs,
            )
            return queue_core.run(opts, f.root / "private")

        action = "retire-cache-file"
        (row,) = [r for r in run("scan")["items"] if r["action"] == action]
        args = {"action": action, "ids": [row["id"]]}
        digest = run("preview", **args)["digest"]
        result = run("apply", approve=digest, **args)
        self.assertEqual(result["states"], ["complete"])
        self.assertFalse(source.exists())
        self.assertTrue(
            marker.exists() and archive.exists() and (f.retained / source.name).exists()
        )
        receipt = run("receipt", receipt=digest, redacted=False)
        self.assertGreater(
            sum(v["staging_bytes"] for v in receipt["volumes"].values()), 0
        )

    def test_checkout_approval_cannot_remove_a_branch_or_worktree(self):
        f = self.fixture(test_queue_core.QueueTests)
        checkout = dict(
            f.row,
            kind="worker-checkout",
            identity="checkout",
            action="archive-checkout",
        )
        f.rows.clear()
        calls = []

        def fake_scan(profile):
            profile["_scan_cache"].update(
                worker={"revision": "fresh", "errors": []}, checkouts={}
            )
            return [checkout]

        def fake_apply(row, profile):
            calls.append(row["action"])

        with (
            patch.dict(queue_core.ACTIONS, worker={"archive-checkout"}),
            patch.object(queue_worker, "scan", fake_scan),
            patch.object(queue_worker, "apply", fake_apply, create=True),
        ):
            (item,) = f.command("scan", "--multica-live")["items"]
            ids = ["--multica-live", "--id", item["id"]]
            action = ["--action", "archive-checkout"]
            digest = f.command("preview", *ids, *action)["digest"]
            for other in (
                "remove-local",
                "remove-worktree",
                "remove-remote",
                "retire-cache-file",
            ):
                f.command(
                    "apply", *ids, "--action", other, "--approve", digest, fails=True
                )
            self.assertFalse(calls)
            f.command("apply", *ids, *action, "--approve", digest)
            self.assertEqual(calls, ["archive-checkout"])

    @unittest.skipUnless(os.name == "posix", "Local branch removal requires POSIX ownership")
    def test_live_git_revision(self):
        f = self.fixture(test_queue_git.GitQueue)
        revision = "one"

        def worker(profile):
            profile["_scan_cache"]["worker"] = {"revision": revision, "errors": []}
            return []

        with patch.object(queue_worker, "scan", worker):
            row = test_queue_git.finding(f.review("scan", multica_live=True)["items"])
            args = {"multica_live": True, "ids": [row["id"]], "action": "remove-local"}
            digest = f.review("preview", **args)["digest"]
            revision = "two"
            with self.assertRaises(ValueError):
                f.review("apply", **args, approve=digest)
            self.assertEqual(test_queue_git.git(f.repo, "rev-parse", "done"), f.tip)
            revision = "one"
            digest = f.review("preview", **args)["digest"]
            f.review("apply", **args, approve=digest)
            self.assertNotIn("refs/heads/done", test_queue_git.git(f.repo, "show-ref"))

    def test_worker_release_is_separate_current_and_exact(self):
        job = {
            "run_id": "run",
            "project_id": "project",
            "issue_id": "issue",
            "ownership_released": True,
            "reasons": [],
            "paths": [{"path": "/synthetic"}],
        }
        row = {
            "run_id": "run",
            "project_id": "project",
            "issue_id": "issue",
            "path": "/synthetic",
            "identity": "checkout",
            "proof_id": "proof",
            "reasons": [],
        }
        worker = {"revision": "current", "errors": []}
        for action in ("archive-checkout", "restore-checkout", "retire-checkout"):
            self.assertNotIn(action, queue_core.ACTIONS["worker"])
            release = {
                "action": action,
                "identity": "checkout",
                "run_id": "run",
                "revision": "current",
                "proof_id": "proof",
                "released": True,
                "issued": 99,
                "expires": 110,
            }
            for invalid in (
                None,
                job,
                dict(release, expires=100),
                dict(release, identity="other"),
                dict(release, revision="old"),
                dict(release, run_id="another"),
                dict(release, action="remove-local"),
            ):
                with self.assertRaises(ValueError):
                    queue_worker.require_release(
                        action,
                        row,
                        job,
                        worker,
                        lambda response=invalid, **kw: response,
                        100,
                    )
            queue_worker.require_release(
                action, row, job, worker, lambda response=release, **kw: response, 100
            )
            for other in ("remove-worktree", "remove-local", "remove-remote"):
                with self.assertRaises(ValueError):
                    queue_worker.require_release(
                        other,
                        row,
                        job,
                        worker,
                        lambda response=release, **kw: response,
                        100,
                    )

    def test_attribution(self):
        volumes = {
            "vol": {
                "before": 400,
                "after": 800,
                "eligible": 300,
                "staging_bytes": 20,
                "competing_writers": False,
                "sharing_unknown": False,
            }
        }
        plan = {
            "scan_id": "scan",
            "nonce": "batch",
            "digest": "approval",
            "action": "retire",
            "created": 1,
            "items": [
                {
                    "id": "a",
                    "path": "/synthetic",
                    "recovery": "Restore",
                    "provider": "archive",
                }
            ],
            "proof": {
                "host": "host",
                "members": [{"id": "a", "location": {"volume": "vol"}}],
            },
        }
        outcome = {"id": "a", "state": "complete"}
        result = queue_receipts.record(plan, [outcome], volumes)
        self.assertEqual(result["confirmed_reclaimed"], 300)
        self.assertEqual(result["volumes"]["vol"]["net_change"], 400)
        self.assertEqual(
            queue_receipts.record(plan, [dict(outcome, state="uncertain")], volumes)[
                "confirmed_reclaimed"
            ],
            0,
        )
        volumes["vol"]["competing_writers"] = True
        self.assertIsNone(
            queue_receipts.record(plan, [outcome], volumes)["confirmed_reclaimed"]
        )
