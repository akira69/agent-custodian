"""Private workspace and agent evidence, simulated without Multica."""

import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import worker_confirmation as wc
import queue_core

W, U, R, I, A, J, T, D, C, P, X = [
    f"bf000000-0000-4000-8000-{i:012d}" for i in range(11)
]
NOW = 1800000000
EARLY = "2027-01-15T07:00:00Z"
LATE = "2027-01-15T07:50:00Z"


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Confirm(unittest.TestCase):
    def setUp(self):
        self.member = dict(
            issue="TEST-1", issue_id=I, runtime_id=R, run_id=J, project_id=P
        )
        self.batch = dict(members=[self.member], revision="current")
        self.cfg = dict(
            owner_id=U,
            workspace_id=W,
            discussion_id=D,
            question_sha256=sha("TEST-1 " + J),
            replies=[dict(comment=C, run=T, agent_id=A, sha256=sha("No further use"))],
        )
        done = dict(
            status="done", workspace_id=W, blocking=[], blocked_by=[], updated_at=EARLY
        )
        run = dict(
            status="completed",
            workspace_id=W,
            agent_id=A,
            runtime_id=R,
            completed_at=EARLY,
        )
        self.reply = dict(
            id=C,
            author_id=A,
            author_type="agent",
            issue_id=D,
            source_task_id=T,
            revision=1,
            content="No further use",
            created_at=LATE,
            updated_at=LATE,
        )
        self.issue = dict(done, id=I, assignee_id=A, project_id=P, identifier="TEST-1")
        self.data = {
            ("user", "profile", "get"): dict(id=U),
            ("workspace", "get"): dict(id=W),
            ("runtime", "list"): [
                dict(id=R, owner_id=U, status="online", workspace_id=W)
            ],
            ("issue", "get", D): dict(
                done,
                id=D,
                creator_id=U,
                creator_type="member",
                description="TEST-1 " + J,
            ),
            ("issue", "runs", D): [dict(run, id=T, issue_id=D, completed_at=LATE)],
            ("issue", "comment", "list", D): [self.reply],
            ("issue", "get", I): self.issue,
            ("issue", "runs", I): [dict(run, id=J, issue_id=I)],
        }
        for key in (D, I):
            self.data["issue", "runs", key, "--active"] = []
            self.data["issue", "wakeup", "list", key] = []

    def client(self, args, **kw):
        self.assertEqual(args[0], "multica")
        self.assertEqual(args[-2:], ["--output", "json"])
        return subprocess.CompletedProcess(
            args, 0, json.dumps(self.data[tuple(args[1:-2])]).encode(), b""
        )

    def check(self):
        return wc.live(self.cfg, self.batch, self.client, NOW)

    def test_signed_in_owner_and_reviewed_agent(self):
        self.assertTrue(self.check())
        self.assertEqual(wc.connection(self.client)["workspace_id"], W)
        self.assertNotIn("No further use", str(self.check()))

    def test_changed_or_missing_evidence(self):
        for target, updates in [
            (self.reply, dict(content="Do not release")),
            (self.reply, dict(revision=2)),
            (self.reply, dict(author_type="member")),
            (self.reply, dict(source_task_id=X)),
            (self.issue, dict(status="in_progress")),
            (self.issue, dict(blocking=[{}])),
            (self.issue, dict(updated_at=LATE)),
            (self.issue, dict(assignee_id=X)),
            (self.data["runtime", "list"][0], dict(owner_id=X)),
            (self.cfg, dict(workspace_id=X)),
            (self.cfg, dict(owner_id=X)),
            (self.data["issue", "runs", I][0], dict(runtime_id=X)),
            (self.data["issue", "runs", D][0], dict(status="failed")),
        ]:
            with (
                self.subTest(updates=updates),
                patch.dict(target, updates),
                self.assertRaises(ValueError),
            ):
                self.check()
        for key, item in [
            (("issue", "runs", I, "--active"), dict(status="queued")),
            (("issue", "wakeup", "list", I), dict(issue_id=I, enabled=True)),
            (("issue", "comment", "list", D), dict(self.reply, id=X)),
            (
                ("issue", "runs", I),
                dict(self.data["issue", "runs", I][0], agent_id=X, id=X),
            ),
        ]:
            with (
                patch.dict(self.data, {key: self.data[key] + [item]}),
                self.assertRaises(ValueError),
            ):
                self.check()
        with self.assertRaises(ValueError):
            wc.live(self.cfg, self.batch, self.client, NOW + 86400)

    def test_owner_must_confirm_exact_unexpired_batch(self):
        preview = wc.approval(self.batch, None, NOW)
        self.assertEqual(preview["state"], "reviewed")
        token = str(preview["issued"]) + "." + preview["batch"]
        self.assertEqual(wc.approval(self.batch, token, NOW + 1)["state"], "confirmed")
        for batch, t in [
            (dict(self.batch, revision="changed"), NOW),
            (self.batch, NOW - 1),
            (self.batch, NOW + 900),
        ]:
            with self.assertRaises(ValueError):
                wc.approval(batch, token, t)
        self.assertFalse(queue_core.ACTIONS["worker"])

    def test_candidate_pins_do_not_include_private_text(self):
        info = wc.candidates(self.client, D, wc.connection(self.client))
        self.assertEqual(info["unreviewed_replies"], self.cfg["replies"])
        self.assertNotIn("replies", info)
        self.assertNotIn("No further use", str(info))

    def test_warning_and_partial_pages_block_confirmation(self):
        def truncated(*a, **kw):
            response = self.client(*a, **kw)
            response.stderr = b"Additional results omitted"
            return response

        with self.assertRaises(ValueError):
            wc.live(self.cfg, self.batch, truncated, NOW)

    def test_archive_and_reconstruction_are_required(self):
        import tempfile
        from contextlib import ExitStack

        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            base = Path(tmp).resolve()
            archive = base / "backup"
            archive.write_bytes(b"verified")
            archive.chmod(0o600)
            receipt = base / "proof"
            peer = base / "workers" / "peer"
            selected = base / "workers" / "candidate"
            profile = dict(
                worker_reviews=[dict(receipt="source")],
                _worker_roots=[dict(root=str(base / "workers"))],
            )
            entry = dict(
                source=str(selected),
                run_id=J,
                issue="TEST-1",
                fsck=True,
                inventory=True,
                catalog_sha256="catalog",
                files=5,
            )
            proof = dict(
                version=1,
                archive=str(archive),
                sha256=sha("verified"),
                retained_peer=str(peer),
                keeper_receipt_sha256="peer",
                checkouts=[entry],
            )
            cfg = dict(
                receipt=str(receipt),
                retained=dict(
                    path=str(peer), sha256="peer", receipt="keeper", run_id=X
                ),
            )
            batch = dict(
                members=[
                    dict(
                        self.member,
                        checkout=dict(path=str(selected)),
                        receipt_sha256="source",
                    )
                ]
            )
            stub = dict(
                issue="TEST-2", catalog_sha256="catalog", files=5, restored=True
            )
            real = wc.worker_review._private_json
            stack.enter_context(
                patch.object(
                    wc.worker_review,
                    "_private_json",
                    side_effect=lambda p, h: real(p, h) if p == receipt else stub,
                )
            )
            stack.enter_context(patch.object(wc.worker_review, "validate"))
            stack.enter_context(patch.object(wc.worker_review, "_catalog"))
            check = stack.enter_context(
                patch.object(wc.worker_review, "compare", return_value=[{}])
            )

            def verify():
                receipt.write_text(json.dumps(proof))
                receipt.chmod(0o600)
                cfg["sha256"] = sha(receipt.read_text())
                wc.recovery(profile, cfg, batch, None)

            verify()
            for reviews in ([], profile["worker_reviews"] * 2):
                with patch.dict(profile, worker_reviews=reviews), self.assertRaises(ValueError):
                    verify()
            for field in ("inventory", "fsck", "catalog_sha256", "run_id", "source"):
                with (
                    patch.dict(entry, {field: False}),
                    self.assertRaises((ValueError, KeyError)),
                ):
                    verify()
            check.return_value = []
            with self.assertRaises(ValueError):
                verify()
            check.return_value = [{}]
            archive.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                verify()

    def test_batch_scope_keeps_foreign_claims_and_rejects_unlocated_writers(self):
        import multica_live as ml

        review = [dict(path="/workers/result", run_id=J, issue_id=I, runtime_id=R)]
        base = {J: dict(issue_id=I, status="completed", runtime_id=R)}
        other = dict(issue_id=X, status="running", runtime_id=X, work_dir="/elsewhere")

        def snapshot(extra=None):
            errors = set()
            runs = base.copy()
            if extra:
                runs[X] = extra
            revision = ml.confirmation_scope(
                review, runs, {I: {"status": "done"}}, errors
            )
            return revision, errors

        unchanged = snapshot()
        self.assertEqual(unchanged, snapshot(other))
        for claim in ("/workers", "/workers/result", "/workers/result/.git"):
            with self.subTest(claim=claim):
                self.assertTrue(snapshot(dict(other, work_dir=claim))[1])
        self.assertTrue(snapshot(dict(other, runtime_id=R))[1])
        self.assertTrue(snapshot(dict(other, runtime_id=None))[1])
        self.assertTrue(snapshot(dict(other, issue_id=I))[1])
        self.assertNotEqual(
            unchanged, snapshot(dict(other, issue_id=I, status="completed"))
        )
        self.assertTrue(snapshot(dict(other, scratch_dirs=["/workers/result"]))[1])

    def test_no_credentials_or_content_returned_on_setup_failure(self):
        import contextlib
        import io
        from types import SimpleNamespace

        import queue_cli

        opts = SimpleNamespace(operation="multica-check", discussion=None)
        out, err = io.StringIO(), io.StringIO()
        with (
            patch(
                "run_archive.run_tool", side_effect=FileNotFoundError("private detail")
            ),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(queue_cli.command(opts, None), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("multica login", err.getvalue())
        self.assertNotIn("private detail", err.getvalue())
