"""Selection-wide checks use only temporary trees and synthetic findings."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_queue_core


class Batch(unittest.TestCase):
    def setUp(self):
        self.cli = test_queue_core.QueueTests()
        self.cli.setUp()
        self.addCleanup(self.cli.doCleanups)
        self.cli.rows.clear()
        a, b, c = (self.cli.root / name for name in "abc")
        for folder in a, b, c:
            folder.mkdir()
        self.copy = {"path": str(c), "inventory": "retained", "kind": "exact copy"}
        self.rows = [
            dict(
                self.cli.row,
                name=p.name,
                path=str(p),
                action="retire",
                kind="retire",
                inventory=p.name,
                independent=self.copy,
                owner_uid=1,
                receipt_digest=p.name,
            )
            for p in (a, b)
        ]
        self.writes = []
        archive = SimpleNamespace(
            scan=lambda profile: self.rows, apply=lambda row, profile: self.writes.append(row["name"])
        )
        provider = patch.dict(sys.modules, queue_archive=archive)
        provider.start()
        self.addCleanup(provider.stop)

    def selection(self):
        scan = self.cli.command("scan")
        self.assertFalse(scan["partial"])
        ids = {r["name"]: r["id"] for r in scan["items"]}
        return ["--action", "retire", "--id", ids["a"], "--id", ids["b"]]

    def test_mutual_backup(self):
        a, b = self.rows
        a["independent"] = dict(self.copy, path=b["path"])
        b["independent"] = dict(self.copy, path=a["path"])
        selection = self.selection()
        self.cli.command("preview", *selection, fails=True)
        self.assertEqual(self.writes, [])

    def test_retained_copy_outside_selection(self):
        selection = self.selection()
        plan = self.cli.command("preview", *selection)
        self.assertEqual(plan["expires"] - plan["created"], 900)
        self.cli.command("apply", *selection, "--approve", plan["digest"])
        self.assertEqual(self.writes, ["a", "b"])

    def test_replaced_copy_or_host_invalidates_whole_batch(self):
        import queue_batch

        selection = self.selection()
        plan = self.cli.command("preview", *selection)
        with patch.object(queue_batch, "host", return_value="other-host"):
            self.cli.command("apply", *selection, "--approve", plan["digest"], fails=True)
        self.cli.command("apply", *selection, "--approve", plan["digest"], fails=True)
        plan = self.cli.command("preview", *selection)
        retained = Path(self.copy["path"])
        retained.rename(self.cli.root / "old")
        retained.mkdir()
        self.cli.command("apply", *selection, "--approve", plan["digest"], fails=True)
        self.assertEqual(self.writes, [])

    def test_names_the_member_with_changed_retained_identity(self):
        other = self.cli.root / "other"
        other.mkdir()
        self.rows[1]["independent"] = dict(self.copy, path=str(other))
        selection = self.selection()
        plan = self.cli.command("preview", *selection)
        other.rename(self.cli.root / "old")
        other.mkdir()
        error = self.cli.command("apply", *selection, "--approve", plan["digest"], fails=True)
        self.assertIn(selection[-1], error)
        self.assertEqual(self.writes, [])

    def test_incomplete_worker_evidence(self):
        import queue_batch

        rows = self.cli.command("preview", *self.selection())["items"]
        for row in rows:
            row["worker_revision"] = "revision"
        evidence = {
            "scope": {"profile_digest": "profile", "multica_live": True},
            "host": "host",
            "worker": {"revision": "revision", "errors": ["missing_page"]},
            "checkouts": {},
        }
        with self.assertRaises(ValueError):
            queue_batch.validate(rows, evidence, "retire")
        evidence["worker"]["errors"] = []
        proof = queue_batch.validate(rows, evidence, "retire")
        self.assertEqual(proof["revision"], "revision")
        del evidence["checkouts"]
        with self.assertRaises(ValueError):
            queue_batch.validate(rows, evidence, "retire")

    def test_missing_inventory_or_receipt_proof(self):
        for changes in ({"inventory": ""}, {"receipt_digest": ""}):
            with self.subTest(changes=changes), patch.dict(self.rows[1], changes):
                self.cli.command("preview", *self.selection(), fails=True)

    def test_dependent_or_unverified_copy(self):
        for changes in (
            {"providers": [self.rows[1]["path"]]},
            {"incomplete": True},
            {"local": {"independent": False}},
            {"inventory": ""},
            {"kind": "recipe"},
            {"links": 2},
        ):
            with self.subTest(changes=changes), patch.dict(self.copy, changes):
                self.cli.command("preview", *self.selection(), fails=True)
        self.assertEqual(self.writes, [])

    def test_repeat_refresh(self):
        import queue_batch

        selection = self.selection()
        rows = self.cli.command("preview", *selection)["items"]
        evidence = {"host": "host", "scope": {"profile_digest": "profile"}, "at": 123}

        def fingerprint(**extra):
            return queue_batch.validate(rows, dict(evidence, **extra), "retire")["fingerprint"]

        expected = fingerprint()
        self.assertEqual(expected, fingerprint(at=456))
        self.assertNotEqual(expected, fingerprint(host="other"))
        self.assertNotEqual(expected, fingerprint(scope={"profile_digest": "modified"}))
        with patch.dict(rows[0], owner_uid=2):
            self.assertNotEqual(expected, fingerprint())
        with patch.dict(rows[1]["independent"], inventory="new"):
            self.assertNotEqual(expected, fingerprint())
        rows.reverse()
        self.assertNotEqual(expected, fingerprint())

    def test_reject_partial_mixed_duplicate_and_borrowed(self):
        import queue_batch

        selection = self.selection()
        rows = self.cli.command("preview", *selection)["items"]
        evidence = {"host": "host", "scope": {"profile_digest": "profile"}}
        checkout = {"path": self.copy["path"], "providers": ["unselected"], "local": {"independent": False}}
        for selected, data in (
            (rows, {}),
            (rows, dict(evidence, checkouts={"other": checkout})),
            ([rows[0], rows[0]], evidence),
            ([rows[0], dict(rows[1], action="archive")], evidence),
            ([rows[0], dict(rows[1], incomplete=True)], evidence),
        ):
            with self.subTest(), self.assertRaises(ValueError):
                queue_batch.validate(selected, data, "retire")
