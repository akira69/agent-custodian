"""Synthetic allocations and disposable scan inputs. No live worker access."""

import contextlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import agent_cleanup
import queue_accounting as accounting
import queue_cli
import queue_core
import queue_disk
import queue_html


def file(ino, size, **options):
    return dict(
        {
            "identity": [7, ino],
            "allocated": size,
            "bytes": size,
            "links": 1,
            "shared": 0,
        },
        **options,
    )


def batch(key, *files, **options):
    return dict(
        {
            "id": key,
            "kind": "worker-checkout",
            "path": "/" + key,
            "volume": "build",
            "filesystem_id": "one",
            "proof": 2,
            "verified": True,
            "inventory": list(files),
        },
        **options,
    )


class Accounting(unittest.TestCase):
    def test_nested_overlap(self):
        asset = file(1, 48 << 20)
        checkout = batch("checkout", asset, file(2, 464 << 20))
        nested = batch("asset", asset, path="/checkout/asset", kind="duplicate")
        rows = accounting.rank([nested, checkout], "one")
        eligible = sum(row["eligible"] for row in rows)
        assert eligible == 512 * 2**20
        self.assertEqual(rows[0]["id"], "checkout")
        self.assertEqual(accounting.summarize(rows)["allocated"], eligible)
        self.assertTrue(rows[1]["exclusions"])
        self.assertFalse(accounting.rank([dict(nested, tracked=True)], "one"))

    def test_each_ranked_prefix_matches_its_union(self):
        ab, bc = file(1, 90), file(2, 4)
        candidates = [batch("a", ab, file(3, 10)), batch("b", ab, bc), batch("c", bc, file(4, 10))]
        rows = accounting.rank(candidates, "one")
        self.assertEqual([r["id"] for r in rows], ["a", "c", "b"])
        inventory = {r["id"]: r["inventory"] for r in candidates}
        union = {}
        for count, row in enumerate(rows, 1):
            union.update({tuple(f["identity"]): f["allocated"] for f in inventory[row["id"]]})
            totals = accounting.summarize(rows[:count])
            self.assertEqual(totals["eligible"], sum(union.values()))
            self.assertEqual(totals["allocated"], sum(union.values()))
        self.assertEqual([r["eligible"] for r in rows], [100, 14, 0])

    def test_same_names_hardlinks_and_unknown_extents(self):
        link = file(3, 8192, links=2)
        unknown = file(4, 4096, shared=None)
        rows = accounting.rank(
            [
                batch("a", link),
                batch("b", link, unknown),
                batch("c", file(3, 4096), filesystem_id="two"),
            ],
            "",
        )
        stats = accounting.summarize(rows)
        self.assertEqual(stats["volumes"]["one"]["allocated"], 12288)
        self.assertEqual(stats["volumes"]["one"]["shared"], 8192)
        self.assertTrue(stats["volumes"]["one"]["sharing_unknown"])
        self.assertEqual(stats["volumes"]["one"]["eligible"], 0)
        self.assertEqual(stats["volumes"]["two"]["eligible"], 4096)
        self.assertEqual(stats["reclaimed"], 0)

    def test_unknown_sharing_withholds_storage_estimate(self):
        import storage_review

        item = {"id": "a", "kind": "storage", "path": "/left", "volume": "7", "status": "investigate"}
        observed = accounting.rank([batch("a", file(1, 4096, shared=None), path="/left")], "")
        block = storage_review.build({"items": [item], "review": observed}, {}, {})
        self.assertIsNone(block["rows"][0]["estimated_bytes"])
        self.assertEqual(block["volumes"][0]["unknown_estimates"], 1)

    def test_cross_volume_duplicate_stays_with_its_filesystem(self):
        observations = {
            "/a": ("/left", file(1, 10)),
            "/b": ("/right", file(1, 20, identity=[8, 1])),
        }
        base = {
            "provider": "disk",
            "status": "investigate",
            "reason": "inspect",
            "kind": "storage",
        }
        items = [
            dict(base, id="a", volume="", path="/a", kind="duplicate", paths=["/a", "/b"]),
            dict(base, id="b", volume="7", path="/left"),
            dict(base, id="c", volume="8", path="/right"),
        ]
        rows = accounting.review(items, {"disk": {"at": 1}}, {"measurements": observations}, False)
        stats = accounting.summarize(rows)
        self.assertEqual(stats["allocated"], 30)
        self.assertEqual(stats["volumes"]["7"]["allocated"], 10)
        self.assertEqual(stats["volumes"]["8"]["allocated"], 20)
        report = {
            "review": rows, "totals": {},
            "storage_review": {
                "rows": [{"filesystems": ["7"]}, {"filesystems": ["8"]}],
                "volumes": [{"filesystem_id": "7"}, {"filesystem_id": "8"}],
            },
            "ticket_review": {
                "rows": [{"volume": "7", "holds": ["pin"]}, {"volume": "8", "holds": ["writer"]}],
                "groups": [{"filesystem_id": "7"}, {"filesystem_id": "8"}],
            },
        }
        queue_cli._select_volume(report, "7")
        self.assertEqual(report["storage_review"]["volumes"], [{"filesystem_id": "7"}])
        self.assertEqual(report["storage_review"]["rows"], [{"filesystems": ["7"]}])
        self.assertEqual(report["ticket_review"]["groups"], [{"filesystem_id": "7"}])
        self.assertEqual(report["ticket_review"]["reasons"], {"pin": 1})
        self.assertEqual(list(report["totals"]["review"]["volumes"]), ["7"])
        duplicate = next(r for r in report["review"] if r["kind"] == "duplicate")
        self.assertEqual(duplicate["members"], ["/a", "/b"])

    def test_stable_proof_and_incremental_order(self):
        rows = [
            batch("a", file(1, 7), proof=1),
            batch("b", file(2, 7)),
            batch("c", file(3, 7)),
            batch("d", file(4, 65536), holds=["writer"]),
            batch("e", file(5, 1), filesystem_id="two"),
        ]
        ordered = accounting.rank(rows[::-1], "one")
        self.assertEqual([r["id"] for r in ordered], ["b", "c", "a", "d"])
        self.assertEqual(ordered[-1]["eligible"], 0)
        self.assertEqual(ordered[-1]["decision"], "held")


class ProfileReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.scan_root = root / "input"
        self.scan_root.mkdir()
        self.state = root / "state/queue/profile"
        self.state.mkdir(parents=True, mode=0o700)
        self.profile = {key: [] for key in queue_core.LISTS}
        self.profile.update(
            roots=[str(self.scan_root)],
            _state=str(self.state),
            min_bytes=1,
            _github=False,
            _remote=False,
        )
        for hook in (
            patch.object(agent_cleanup, "protected_paths", return_value=set()),
            patch.object(agent_cleanup, "process_cwds", return_value=[]),
        ):
            hook.start()
            self.addCleanup(hook.stop)

    def scan(self):
        return queue_core._scan(
            self.state,
            self.profile,
            {"profile": "demo", "github": False, "remote": False},
        )

    def test_budget_and_read_only_views(self):
        cache = self.scan_root / "CachedExtensionVSIXs"
        cache.mkdir()
        for name in ("first.vsix", "second.vsix"):
            (cache / name).write_bytes(b"asset")
        with patch.object(queue_disk, "HASH_BUDGET", 0):
            report = self.scan()
        rows = report["review"]
        partial = [r for r in rows if r["decision"] == "partial"]
        self.assertEqual(len(partial), 2)
        self.assertIn("budget", str(partial[0]["holds"]))
        self.assertEqual(report["totals"]["review"]["eligible"], 0)
        self.assertFalse(any(r.get("action") for r in rows))
        page = queue_html.render(report)
        payload = json.loads(re.search(r'id="report">(.*?)</script>', page, re.DOTALL)[1])
        self.assertEqual(payload["review"], rows)
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            queue_cli._summary(report)
        for row in rows:
            self.assertIn(row["id"], text.getvalue())
        (cache / "second.vsix").unlink()
        self.assertFalse(any(r["decision"] == "partial" for r in self.scan()["review"]))

    @unittest.skipUnless(shutil.which("node"), "VS Code viewer needs Node")
    def test_matching_ids_totals_and_holds(self):
        held = self.scan_root / "held"
        held.mkdir()
        (held / ".active").touch()
        (held / "untouched.vsix").write_bytes(b"data")
        (self.scan_root / "data").write_bytes(b"observed")
        report = self.scan()
        self.assertTrue(any(r["holds"] for r in report["review"]))
        script = r"""
          const html=require('./vscode/dashboard').queueDashboard(require('fs').readFileSync(0,'utf8'))
          const data=JSON.parse(html.match(/id="report">(.*?)<\/script>/s)[1])
          const api=require('./skills/cleanup/scripts/queue')
          if (!data.advisory || api.selection(data).commands().length) throw Error('expected inert report')
          console.log(JSON.stringify(api.storageReview(data)))
        """
        result = subprocess.run(
            ["node", "-e", script],
            text=True,
            input=json.dumps(report),
            cwd=Path(__file__).resolve().parents[1],
            check=True,
            capture_output=True,
        )
        view = json.loads(result.stdout)
        self.assertEqual(view.pop("rows"), report["review"])
        self.assertEqual(
            view,
            {k: v for k, v in report["totals"]["review"].items() if k != "volumes"},
        )

    def test_project_files_not_individually_offered(self):
        repo = self.scan_root / "project"
        (repo / ".git").mkdir(parents=True)
        cache = repo / "CachedExtensionVSIXs"
        cache.mkdir()
        for name in ("one.vsix", "two.vsix"):
            (cache / name).write_bytes(b"tracked")
        for budget in (1024, 0):
            with self.subTest(budget=budget), patch("queue_git.scan", return_value=[]), patch.object(
                queue_disk, "HASH_BUDGET", budget
            ):
                report = self.scan()
                self.assertFalse(report["sources"]["disk"]["error"])
                for rows in (report["items"], report["review"]):
                    self.assertFalse(any(r["kind"] in {"duplicate", "unverified", "cache-review"} for r in rows))

    def test_worker_overlap_no_traversal(self):
        worker = self.scan_root / "worker"
        worker.mkdir()
        (worker / "private").write_bytes(b"secret")
        self.profile["worker_roots"] = [{"path": str(worker)}]
        original = queue_disk._Storage._walk

        def walk(storage, path, *args):
            if path.is_relative_to(worker):
                self.fail("entered unenrolled worker scope")
            return original(storage, path, *args)

        with patch.object(queue_disk._Storage, "_walk", walk):
            report = self.scan()
        self.assertFalse(report["sources"]["disk"]["error"])
        self.assertEqual(report["totals"]["review"]["allocated"], 0)
