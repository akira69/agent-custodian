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
import multica_inventory as mi


class Inventory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "container"
        self.workspace = self.root / "private-name"
        self.workspace.mkdir(parents=True)

    def snapshot(self, n=1):
        tasks = [f"private-task-{i}" for i in range(n)]
        pages = []
        for start in range(0, n, 200):
            rows = [
                dict(
                    task=task,
                    agent="a",
                    runtime="r",
                    session="s",
                    issue="i",
                    activity=10,
                    status="completed",
                    path=str(self.workspace),
                    **dict.fromkeys(mi.FLAGS, False),
                )
                for task in tasks[start : start + 200]
            ]
            pages.append(
                {
                    "snapshot": "v",
                    "agent": "a",
                    "ok": True,
                    "before": str(start) if start else None,
                    "next": str(start + 200) if start + 200 < n else None,
                    "rows": rows,
                }
            )
        return {
            "version": 1,
            "cli": "0.16.0",
            "snapshot": "v",
            "expected": {"a": tasks},
            "pages": pages,
            "runtimes": {"r": "private-host", "second": "private-host"},
            "fresh": True,
            "online": True,
            "roster_complete": True,
            "lifecycle_complete": True,
        }

    def run_cli(self, raw, *args):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "agent_cleanup.py"), "multica", *args],
            input=raw,
            capture_output=True,
            text=True,
            check=False,
            cwd=self.root.parent,
        )

    def test_682_and_two_runtimes(self):
        data = self.snapshot(682)
        data["pages"][0]["rows"][0].update(runtime="second", status="queued")
        with patch.object(mi, "inspect_tree", side_effect=AssertionError):
            report = mi.inventory(data, [self.root.as_posix()])
        (item,) = report["workspaces"]
        self.assertEqual((item["references"], item["state"]), (682, "protected"))
        self.assertFalse(report["errors"])

    def test_all_holds(self):
        for field in mi.FLAGS:
            data = self.snapshot(2)
            data["pages"][0]["rows"][0][field] = True
            with patch.object(mi, "inspect_tree", side_effect=AssertionError):
                (item,) = mi.inventory(data, [str(self.root)])["workspaces"]
            self.assertIn(field, item["reasons"])

    def test_retry_on_second_runtime_overrides_completed_run(self):
        data = self.snapshot(2)
        data["pages"][0]["rows"][1].update(runtime="second", retry=True, status="queued")
        with patch.object(mi, "inspect_tree", side_effect=AssertionError):
            (item,) = mi.inventory(data, [str(self.root)], days=1)["workspaces"]
        self.assertEqual(item["state"], "protected")
        self.assertTrue({"retry", "in_flight"}.issubset(item["reasons"]))

    @patch.dict(os.environ, GIT_CONFIG_COUNT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    def test_equal_heads_with_borrowed_objects_unique_ref_or_edit_stay_held(self):
        source = self.root.parent / "origin"

        def git(repo, *args):
            return subprocess.check_output(
                [
                    "git",
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=f@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    *args,
                ],
                cwd=repo,
            )

        source.mkdir()
        git(source, "init", "-q")
        (source / "input").write_bytes(b"original")
        git(source, "add", "input")
        git(source, "commit", "-qm", "input")
        head = git(source, "rev-parse", "HEAD")
        for case in ("alternate", "ref", "edit"):
            with self.subTest(case=case):
                target = self.root / case
                option = "--shared" if case == "alternate" else "--no-local"
                git(self.root, "clone", "-q", option, str(source), str(target))
                if case == "alternate":
                    self.assertTrue((target / ".git/objects/info/alternates").is_file())
                elif case == "ref":
                    tree = git(target, "rev-parse", "HEAD^{tree}").strip().decode()
                    tip = git(target, "commit-tree", tree, "-m", "only here").strip().decode()
                    git(target, "update-ref", "refs/fixture/submitted", tip)
                else:
                    (target / "input").write_bytes(b"local edit")
                self.assertEqual(git(target, "rev-parse", "HEAD"), head)
                data = self.snapshot()
                data["pages"][0]["rows"][0]["path"] = str(target)
                report = mi.inventory(data, [str(self.root)], days=1)
                (item,) = [v for v in report["workspaces"] if v["references"]]
                self.assertEqual(item["state"], "local_work")
                self.assertIn("backup_unverified", item["reasons"])

    def test_unknown_history(self):
        for change in (
            {"path": None},
            {"session": None},
            {"issue": None},
            {"runtime": "wrong"},
            {"activity": False},
            {"pending": None},
            {"status": "new"},
        ):
            data = self.snapshot()
            data["pages"][0]["rows"][0].update(change)
            with patch.object(mi, "inspect_tree", side_effect=AssertionError):
                report = mi.inventory(data, [str(self.root)], 1)
            self.assertEqual(report["totals"]["counts"]["unknown"], 1)

    def test_bad_coverage(self):
        for key in ("online", "fresh", "roster_complete", "lifecycle_complete", "pages"):
            data = self.snapshot()
            data[key] = [] if key == "pages" else False
            with patch.object(mi, "inspect_tree", side_effect=AssertionError):
                result = mi.inventory(data, [str(self.root)])
            self.assertTrue(result["errors"])
            self.assertIsNone(result["totals"]["logical_bytes"])

    def test_stale_page_and_duplicates(self):
        data = self.snapshot(201)
        data["pages"][1].update(before="wrong", snapshot="old")
        data["pages"][1]["rows"][0]["task"] = "private-task-1"
        result = mi.inventory(data, [str(self.root)])
        self.assertIn("page_inconsistent", result["errors"])
        self.assertIn("ownership_unknown", result["errors"])

    def test_missing_queued_workspace_appears(self):
        data = self.snapshot(2)
        child = self.workspace / "pending"
        data["pages"][0]["rows"][0]["path"] = str(self.workspace / "sibling")
        (self.workspace / "sibling").mkdir()
        data["pages"][0]["rows"][1].update(path=str(child), status="queued")
        original = mi.locate

        def race(*args):
            try:
                return original(*args)
            except FileNotFoundError:
                child.mkdir()
                raise

        with patch.object(mi, "locate", race):
            report = mi.inventory(data, [str(self.root)])
        self.assertIn("missing_path_changed", report["errors"])
        self.assertIsNone(report["totals"]["logical_bytes"])
        self.assertIn("protected", [item["state"] for item in report["workspaces"]])

    def test_missing_and_unowned(self):
        data = self.snapshot()
        data["pages"][0]["rows"][0]["path"] = str(self.root / "absent")
        report = mi.inventory(data, [str(self.root)])
        self.assertEqual(sorted(w["state"] for w in report["workspaces"]), ["missing", "unknown"])
        self.assertIsNone(report["totals"]["logical_bytes"])

    def test_overlap(self):
        with patch.object(mi, "inspect_tree", side_effect=AssertionError):
            result = mi.inventory(self.snapshot(), [str(self.root), str(self.workspace)])
        self.assertIn("overlapping_roots", result["errors"])
        self.assertEqual(result["workspaces"][0]["state"], "protected")

    def test_refuse_shared_before_lookup(self):
        with patch.object(Path, "lstat", side_effect=AssertionError):
            result = mi.inventory(self.snapshot(), ["//invalid/test", "smb://invalid/test"])
        self.assertIn("root_unavailable_or_unsafe", result["errors"])

    def test_link(self):
        try:
            (self.workspace / "escape").symlink_to(self.root, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        result = mi.inventory(self.snapshot(), [str(self.root)])
        self.assertTrue(result["errors"])
        self.assertIsNone(result["totals"]["logical_bytes"])

    def test_hardlinks_and_patch(self):
        other = self.root / "other"
        other.mkdir()
        payload = other / "file.patch"
        payload.write_bytes(b"private-body")
        os.link(payload, self.workspace / "copy")
        data = self.snapshot(2)
        data["pages"][0]["rows"][0]["path"] = str(other)
        result = mi.inventory(data, [str(self.root)])
        totals = result["totals"]
        self.assertEqual(totals["logical_bytes"], payload.stat().st_size)
        self.assertEqual(totals["counts"]["local_work"], 2)
        blocks = getattr(payload.stat(), "st_blocks", None)
        self.assertEqual(totals["allocated_bytes"], None if blocks is None else blocks * 512)
        self.assertNotIn("private", json.dumps(result))

    @patch.dict(os.environ, GIT_CONFIG_COUNT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    def test_clean_commit_preserved(self):
        def git(*args):
            return subprocess.check_output(
                [
                    "git",
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=f@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    *args,
                ],
                cwd=self.workspace,
            )

        git("init", "-q")
        git("commit", "-qm", "test", "--allow-empty")
        self.assertEqual(git("status", "--porcelain"), b"")
        index = self.workspace / ".git/index"
        before = index.read_bytes() if index.exists() else None
        with patch.object(subprocess, "Popen", side_effect=AssertionError):
            (item,) = mi.inventory(self.snapshot(), [str(self.root)])["workspaces"]
        self.assertEqual(item["state"], "local_work")
        self.assertIn("local_branch", item["reasons"])
        self.assertEqual(before, index.read_bytes() if index.exists() else None)

    def test_replacement_discards_size(self):
        original = mi.inspect_tree

        def changed(path, info):
            result = original(path, info)
            path.rename(path.with_name("moved"))
            path.mkdir()
            return result

        with patch.object(mi, "inspect_tree", changed):
            report = mi.inventory(self.snapshot(), [str(self.root)])
        self.assertTrue(report["errors"])
        self.assertIsNone(report["totals"]["logical_bytes"])

    def test_threshold_opt_in(self):
        with patch.object(mi.time, "time", return_value=self.workspace.stat().st_ctime + 86400 * 40):
            self.assertEqual(
                mi.inventory(self.snapshot(), [str(self.root)])["workspaces"][0]["state"], "unknown"
            )
            self.assertEqual(
                mi.inventory(self.snapshot(), [str(self.root)], 30)["workspaces"][0]["state"], "review"
            )

    def test_cli_and_redaction(self):
        raw = json.dumps(self.snapshot())
        args = ["inventory", "--root", str(self.root)]
        output = self.run_cli(raw, *args, "--json")
        self.assertEqual(output.returncode, 0, output.stderr)
        self.assertNotIn("private", output.stdout)
        self.assertNotIn("token", output.stdout)
        self.assertIn("Advisory", self.run_cli(raw, *args).stdout)
        report = json.loads(output.stdout)
        report.update(alias="private", path="private")
        combined = self.run_cli(json.dumps([report, None]), "combine", "--json")
        self.assertEqual(combined.returncode, 2)
        self.assertIsNone(json.loads(combined.stdout)["runners"][1]["totals"])
        self.assertNotIn("private", combined.stdout)
        self.assertEqual(self.run_cli(raw, "inventory").returncode, 2)

    def test_invalid_input(self):
        for raw in ('{"private":1,"private":2}', '{"version":2}', "private"):
            out = self.run_cli(raw, "inventory", "--root", str(self.root), "--json")
            self.assertEqual(out.returncode, 2)
            self.assertNotIn("private", out.stdout + out.stderr)

    def test_nested_reference_does_not_walk_siblings(self):
        nested = self.workspace / "workdir"
        nested.mkdir()
        (self.workspace / "unrelated").write_bytes(b"ignored")
        data = self.snapshot()
        data["pages"][0]["rows"][0]["path"] = str(nested)
        result = mi.inventory(data, [str(self.root)])
        (item,) = result["workspaces"]
        self.assertEqual(item["logical_bytes"], 0)
        self.assertEqual(item["references"], 1)

    def test_busy_nested_reference_blocks_parent(self):
        nested = self.workspace / "workdir"
        nested.mkdir()
        data = self.snapshot(2)
        data["pages"][0]["rows"][0].update(path=str(nested), status="running")
        with patch.object(mi, "inspect_tree", side_effect=AssertionError):
            result = mi.inventory(data, [str(self.root)])
        self.assertEqual(result["totals"]["counts"]["protected"], 2)
        self.assertIsNone(result["totals"]["logical_bytes"])

    def test_shared_storage_label(self):
        data = self.snapshot()
        data["storage"] = "shared"
        with patch.object(Path, "lstat", side_effect=AssertionError):
            result = mi.inventory(data, [str(self.root)])
        self.assertIn("shared_or_unknown_storage", result["errors"])

    def test_denied_or_locked(self):
        with patch.object(mi, "inspect_tree", side_effect=PermissionError):
            result = mi.inventory(self.snapshot(), [str(self.root)])
        (item,) = result["workspaces"]
        self.assertEqual(item["state"], "unknown")
        self.assertIsNone(item["logical_bytes"])

    def test_distinct_case_and_unicode_or_alias(self):
        for other in ["PRIVATE-NAME", "café"]:
            original = self.workspace if other == "PRIVATE-NAME" else self.root / "cafe\u0301"
            original.mkdir(exist_ok=True)
            alias = self.root / other
            alias.mkdir(exist_ok=True)
            data = self.snapshot(2)
            first, second = data["pages"][0]["rows"]
            first.update(path=str(original))
            second.update(path=str(alias), status="queued")
            report = mi.inventory(data, [str(self.root)])
            items = [item for item in report["workspaces"] if item["references"]]
            self.assertEqual(len(items), 1 if alias.samefile(original) else 2)
            self.assertEqual(sum(i["state"] == "protected" for i in items), 1)

    def runner_reports(self, *, busy=False):
        reports = []
        for runner in mi.RUNNERS:
            data = self.snapshot()
            data["runtimes"] = dict.fromkeys(data["runtimes"], runner)
            if busy:
                data["pages"][0]["rows"][0]["status"] = "running"
            reports.append(mi.inventory(data, [str(self.root)]))
        return reports

    def test_zero_workspaces_cannot_contribute_bytes(self):
        (self.workspace / "draft").write_bytes(b"x" * 300)
        reports = self.runner_reports()
        self.assertEqual(mi.combine(reports)["totals"]["logical_bytes"], 1200)
        for report in reports:
            report.update(references=0, workspaces=[])
            report["totals"]["counts"] = dict.fromkeys(mi.STATES, 0)
        result = self.run_cli(json.dumps(reports), "combine", "--json")
        self.assertEqual(result.returncode, 2)
        output = json.loads(result.stdout)
        self.assertTrue(output["errors"])
        self.assertIsNone(output["totals"])
        self.assertTrue(all(slot["totals"] is None for slot in output["runners"]))

    def test_one_impossible_summary_suppresses_combined_totals(self):
        empty = dict.fromkeys(mi.STATES, 0)
        for change in (
            {"measured": 2},
            {"logical_bytes": None},
            {"measured": 0, "allocated_bytes": None},
            {"measured": 0, "logical_bytes": None},
            {"counts": empty},
            {"counts": dict(empty, missing=1)},
            {"counts": dict(empty, review=1), "measured": 0, "logical_bytes": None, "allocated_bytes": None},
            {"measured": True},
            {"logical_bytes": -1},
        ):
            with self.subTest(change=change):
                reports = self.runner_reports()
                reports[1]["totals"].update(change)
                output = mi.combine(reports)
                self.assertTrue(output["errors"])
                self.assertIsNone(output["totals"])
                self.assertEqual(
                    [slot["coverage"] for slot in output["runners"]],
                    ["reported", "unknown", "reported", "reported"],
                )
                self.assertIsNone(output["runners"][1]["totals"])

    def test_references_allow_unowned_workspaces_but_not_unreferenced_measurements(self):
        (self.root / "unowned").mkdir()
        reports = self.runner_reports()
        totals = mi.combine(reports)["totals"]
        self.assertEqual(totals["counts"]["unknown"], 8)
        self.assertEqual(totals["measured"], 4)
        reports[1]["references"] = 0
        self.assertIsNone(mi.combine(reports)["totals"])

    def test_zero_unmeasured_and_unavailable(self):
        reports = self.runner_reports()
        reports[0]["totals"]["allocated_bytes"] = None
        totals = mi.combine(reports)["totals"]
        self.assertEqual((totals["measured"], totals["logical_bytes"]), (4, 0))
        self.assertIsNone(totals["allocated_bytes"])
        reports[0] = self.runner_reports(busy=True)[0]
        output = mi.combine(reports)
        self.assertFalse(output["errors"])
        self.assertEqual(output["runners"][0]["coverage"], "reported")
        self.assertEqual(output["totals"]["measured"], 3)
        self.assertIsNone(output["totals"]["logical_bytes"])
        self.assertIsNone(output["totals"]["allocated_bytes"])
        reports[0] = None
        output = mi.combine(reports)
        self.assertEqual(output["runners"][0]["coverage"], "unknown")
        self.assertIsNone(output["totals"])

    def test_combined_totals(self):
        (self.workspace / "draft").write_bytes(b"private")
        reports = self.runner_reports()
        report = reports[0]
        self.assertIsNone(mi.combine([report])["totals"])
        self.assertIsNone(mi.combine([report] * 4)["totals"])
        self.assertIsNone(mi.combine([*reports[:3], None])["totals"])
        output = mi.combine(reports)
        self.assertEqual(output["totals"]["logical_bytes"], 28)
        self.assertNotIn("private", json.dumps(output))
        self.assertIsNone(mi.combine([report, None])["totals"])
