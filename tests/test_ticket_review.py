import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))

import ticket_review


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        self.run = "12345678-1234-1234-1234-123456789abc"
        self.folder = {"path": f"/scratch/{self.run}", "workspace": "workspace", "host": "host"}
        self.job = {
            "run_id": self.run, "issue_id": "issue", "project_id": "project", "issue": "WORK-42",
            "workspace": "workspace", "host": "host", "status": "completed", "issue_state": "completed",
            "paths": [self.folder["path"]],
        }
        self.snapshot = {"available": True, "complete": True, "observed_at": 1000, "now": 1001}

    def resolve(self, folder=None, runs=None, receipts=(), **snapshot):
        return ticket_review.resolve(
            self.folder if folder is None else folder, [self.job] if runs is None else runs,
            receipts, dict(self.snapshot, **snapshot),
        )

    def test_report_matches_resolver_with_single_pass_evidence(self):
        folders = [self.folder, dict(self.folder, path="/scratch/12345678"),
                   dict(self.folder, path="/scratch/123456781", issue_hint="work-42"),
                   dict(self.folder, path="/other", identity="id"), dict(self.folder, host="other")]
        runs = [self.job, dict(self.job, paths=[], issue="OTHER-9", issue_id="other"),
                dict(self.job, run_id="different", status="running", holds=["pin"])]
        receipts = [dict(self.job, trusted=True, path="/other", identity="id", observed_at=1000),
                    dict(self.job, trusted=True, path="/other", observed_at=1)]
        rows = ticket_review.report(folders, iter(runs), self.snapshot, iter(receipts))["rows"]
        for folder, row in zip(folders, rows):
            self.assertEqual(row, dict(self.resolve(folder, runs, receipts),
                                       path=folder["path"], workspace="workspace", volume=None))

    def test_shared_ticket_keeps_bindings_and_limits_repeated_hints(self):
        from unittest.mock import patch
        folders = [dict(self.folder, path=f"/scratch/{i}", issue_hint="WORK-42", run_id=self.run)
                   for i in range(40)]
        runs = [dict(self.job, paths=[f["path"]]) for f in folders]
        runs.append(dict(runs[0], status="running"))
        counts = []
        original = ticket_review.resolve

        def counted(folder, candidates, receipts, observations):
            candidates = list(candidates)
            counts.append(len(candidates))
            return original(folder, candidates, receipts, observations)

        with patch.object(ticket_review, "resolve", counted):
            rows = ticket_review.report(folders, runs, self.snapshot)["rows"]
        self.assertEqual(counts, [3] + [2] * 39)
        self.assertIn("active_run", rows[0]["holds"])
        for folder, row in zip(folders, rows):
            self.assertEqual(row["evidence"], self.resolve(folder, runs)["evidence"])

    def test_receipt_requires_same_owner(self):
        import queue_worker
        binding = dict(path=self.folder["path"], filesystem_id="volume", identity="source")
        job = dict(self.job, paths=[binding], workspace_id="workspace", runtime_id="runtime", reasons=[])
        checkout = dict(self.job, path=binding["path"], archive={"verified": True})
        def receipts(item):
            data = queue_worker.ticket_observations(
                {"multica_connection": {"workspace_id": "workspace", "runtime_id": "runtime"}}, [{"host": "host"}],
                [job], {"captured_at": 1000, "errors": []}, {"checkout": item})
            return data["ticket_snapshot"]["receipts"]
        self.assertEqual(len(receipts(checkout)), 1)
        for key in ("run_id", "project_id", "issue_id"):
            self.assertEqual(receipts(dict(checkout, **{key: "different"})), [])

    def test_service_scope_requires_the_selected_runtime(self):
        import queue_worker

        binding = {"path": str(Path("scratch/opaque")), "filesystem_id": "volume"}
        pin = {"multica_connection": {"workspace_id": "workspace", "runtime_id": "runtime"}}
        job = dict(self.job, paths=[binding], workspace_id="workspace", reasons=[],
                   completed_at="2027-01-01T00:00:00Z")

        def scan(*runtimes):
            return queue_worker.ticket_observations(
                pin, [{"host": "host"}], [dict(job, runtime_id=runtime) for runtime in runtimes],
                {"captured_at": 1000, "errors": [], "revision": "current"}, {},
            )

        self.assertFalse(scan("different")["ticket_folders"])
        data = scan("runtime")
        snapshot = data["ticket_snapshot"]
        folder, = data["ticket_folders"].values()
        result = ticket_review.resolve(folder, snapshot["runs"], [], dict(snapshot["observations"], now=1001))
        self.assertEqual(result["confidence"], "confirmed")
        self.assertTrue(result["completion"])
        self.assertEqual(result["work_type"], "worker_scratch")
        self.assertEqual(result["completed_at"], "2027-01-01T00:00:00Z")
        shared = scan("runtime", "different")
        snapshot = shared["ticket_snapshot"]
        folder, = shared["ticket_folders"].values()
        result = ticket_review.resolve(folder, snapshot["runs"], [], dict(snapshot["observations"], now=1001))
        self.assertIn("other_runtime_path", result["holds"])
        self.assertFalse(result["completion"])

    def test_exact_scoped_id(self):
        self.assertEqual(self.resolve()["confidence"], "confirmed")
        self.assertTrue(self.resolve()["completion"])

    def test_filename_hint_and_reused_labels(self):
        folder = dict(self.folder, path="/scratch/WORK-42-bundle", issue_hint="WORK-42", run_id="")
        self.assertEqual(self.resolve(folder)["confidence"], "suggested")
        other = dict(self.job, project_id="other", issue_id="other")
        self.assertEqual(self.resolve(folder, [self.job, other])["confidence"], "conflicting")

    def test_closed_issue_with_writer(self):
        result = self.resolve(runs=[dict(self.job, status="running")])
        self.assertIn("active_run", result["holds"])
        self.assertFalse(result["completion"])

    def test_blocked_issue_and_unavailable_snapshot(self):
        self.assertIn("issue_open", self.resolve(runs=[dict(self.job, issue_state="blocked")])["holds"])
        self.assertFalse(self.resolve(available=False)["completion"])
        self.assertFalse(self.resolve(complete=False)["completion"])

    def test_stale_receipt(self):
        folder = dict(self.folder, path="/scratch/receipt")
        receipt = dict(self.job, path=folder["path"], trusted=True, observed_at=1)
        result = self.resolve(folder, [], [receipt])
        self.assertIn("stale_receipt", result["holds"])
        self.assertFalse(result["completion"])


class AllocationTests(unittest.TestCase):
    def test_nested_members_and_incoming_worktree(self):
        def file(inode, links=1):
            return {"identity": (7, inode), "bytes": 100, "allocated": 4096, "links": links}

        def row(path, files, issue="WRK-1"):
            return {
                "path": path, "volume": "7", "workspace": "worker", "issue_id": issue, "issue": issue,
                "inventory": files,
            }

        shared = file(1, 2)
        outer = row("/workspace/a", [shared, file(2)])
        nested = row("/workspace/a/nested", [shared, file(3)])
        edge = {"source": "/workspace/b", "target": outer["path"], "kind": "attached worktree"}
        group, = ticket_review.summarize([outer, nested], [edge], {})
        self.assertEqual(group["allocated_bytes"], 12288)
        self.assertEqual(group["shared_bytes"], 4096)
        self.assertIn("incoming_worktree", group["holds"])
        self.assertEqual(group["approved_savings"], 0)
        peer = row("/workspace/b", [shared], "WRK-2")
        groups = ticket_review.summarize([outer, nested, peer], [edge], {})
        volume, = [g for g in groups if g["kind"] == "shared_volume"]
        self.assertEqual(volume["allocated_bytes"], 4096)
        self.assertEqual(sum(g["allocated_bytes"] for g in groups), 12288)

    def test_local_nested_ticket_files_appear_once_in_volume_bucket(self):
        import queue_accounting

        outer = Path("root/WRK-1")
        inner = outer / "WRK-2"
        payload = {"identity": (7, 42), "bytes": 200, "allocated": 4096, "links": 1}
        inventories = queue_accounting.ticket_inventories(
            {str(outer), str(inner)}, {"measurements": {str(inner / "output"): (str(inner), payload)}},
        )
        groups = ticket_review.summarize([
            {"path": str(path), "volume": "7", "workspace": "worker", "issue": path.name,
             "inventory": inventories[str(path)]}
            for path in (outer, inner)
        ], [], {})
        bucket, = [g for g in groups if g["kind"] == "shared_volume"]
        self.assertEqual(bucket["allocated_bytes"], 4096)
        self.assertEqual(sum(g["allocated_bytes"] for g in groups), 4096)

    def test_many_nested_checkout_markers_do_not_multiply_allocation(self):
        rows = [
            {"path": "/workspace/" + "/".join(f"nested-{j}" for j in range(i + 1)),
             "volume": "7", "workspace": "worker", "issue_id": "WRK-1", "issue": "WRK-1",
             "inventory": [{"identity": (7, 1), "bytes": 100, "allocated": 4096, "links": 1}]}
            for i in range(370)
        ]
        group, = ticket_review.summarize(rows, [], {})
        self.assertEqual(group["allocated_bytes"], 4096)
        self.assertEqual(group["members"], 370)


class CoverageTests(unittest.TestCase):
    def test_catalog_and_drill_are_bound_to_one_source(self):
        source = {"path": "/enrolled/app", "inventory": "same", "source_binding": "binding"}
        receipt = {
            "format": "directory-v1", "authenticated": True, "source": source["path"],
            "inventory": source["inventory"], "receipt_digest": "receipt", "source_binding": "binding",
        }
        drill = {"authenticated": True, "receipt_digest": "receipt", "restored_at": 42, "isolated": True}
        coverage = ticket_review.coverage
        self.assertEqual(coverage(source, dict(receipt, format="package-v1"), drill)["state"], "none")
        self.assertFalse(coverage(source, receipt, {})["independent"])
        self.assertTrue(coverage(source, receipt, drill)["independent"])
        self.assertFalse(coverage(source, receipt, dict(drill, receipt_digest="sibling"))["independent"])
        self.assertEqual(coverage(dict(source, inventory="changed"), receipt, drill)["state"], "stale")
        self.assertEqual(coverage(dict(source, holds=["external_link"]), receipt, drill)["state"], "held")
