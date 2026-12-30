"""Disposable, local-only storage review and recovery fixtures."""

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import agent_cleanup
import queue_core
import queue_disk as disk
import recovery
import run_archive


def file(path, data=b"generated"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def git(repo, *args):
    return subprocess.check_output(  # noqa: S603
        ["git", "-C", str(repo), "-c", "core.hooksPath=" + os.devnull, *args],  # noqa: S607
        text=True,
    ).strip()


def one(rows, kind, path=None):
    (row,) = [r for r in rows if r["kind"] == kind and (not path or r["path"] == str(path))]
    return row


@unittest.skipUnless(os.name == "posix", "POSIX file identities and owners")
class DiskQueue(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        self.runs = self.root / "runs"
        self.runs.mkdir()
        self.state = self.root / "private"
        self.queue = self.state / "queue" / "profile"
        for directory in (self.state, self.queue.parent, self.queue):
            directory.mkdir(mode=0o700)
        self.profile = {key: [] for key in queue_core.LISTS}
        self.profile.update(_state=str(self.queue), generated_roots=[str(self.runs)], min_bytes=1)
        for hook in (
            patch.dict(os.environ, HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1"),
            patch.object(agent_cleanup, "STATE_DIR", self.state),
            patch.object(agent_cleanup, "protected_paths", return_value={self.state}),
            patch.object(agent_cleanup, "process_cwds", return_value=[]),
            patch.object(run_archive, "idle", return_value=True),
        ):
            hook.start()
            self.addCleanup(hook.stop)

    def scan(self):
        rows = disk.scan(self.profile)
        ids = {queue_core._finding("disk", r, self.profile)["id"] for r in rows}
        self.assertEqual(len(ids), len(rows))
        return rows

    def complete(self, row):
        queue_core._write(
            self.queue / "completed.json", {row["checkout"]: {"evidence": queue_core._owner(row)}}
        )

    def builds(self, count=3):
        paths = []
        for n in range(count):
            run = self.runs / f"build-{n}"
            output = file(run / "result.log")
            marker = file(run / ".archive-ready", b"")
            then = time.time() - (count - n + 10) * 86400
            for p in (output, marker, run):
                os.utime(p, (then, then))
            paths.append(run)
        return paths

    def repository(self):
        git(self.root, "init", "-q", "-b", "main", "repo")
        git(self.repo, "config", "user.name", "Fixture")
        git(self.repo, "config", "user.email", "fixture@example.org")
        file(self.repo / "source")
        git(self.repo, "add", "source")
        git(self.repo, "commit", "-qm", "first")
        self.profile.update(repositories=[str(self.repo)], roots=[str(self.repo)])

    def test_tasks_and_nested_cache_count_hardlinks_once_with_aliases(self):
        tasks = self.root / "multica-devbox" / "workspaces"
        work = tasks / "group" / "IT-486" / "workdir"
        a = file(work / "package.zip")
        b = file(work / "node_modules" / "entry.bin", b"other")
        os.link(a, work / "again.zip")
        alias = self.root / "alias"
        alias.symlink_to(tasks)
        self.profile.update(task_roots=[str(tasks)], roots=[str(tasks), str(alias), str(work)], multica=True)
        with patch.object(agent_cleanup, "process_cwds", return_value=[str(work / "subdir")]):
            rows = self.scan()
        task = one(rows, "task", work)
        self.assertEqual(task["name"], "IT-486")
        self.assertIn("active", task["reason"].lower())
        self.assertEqual(task["bytes"], a.stat().st_blocks * 512)
        self.assertEqual(one(rows, "cache")["bytes"], b.stat().st_blocks * 512)
        self.assertEqual(sum(x["bytes"] for x in rows), (a.stat().st_blocks + b.stat().st_blocks) * 512)
        self.assertFalse(any(x.get("owner_eligible") or x["action"] or x["savings"] for x in rows))

    def test_sparse_vm_digest_group_is_verified_bounded_and_advisory(self):
        vm = self.runs / "disk.qcow2"
        vm2 = self.runs / "copy.qcow2"
        for p in (vm, vm2, self.runs / "distinct.qcow2"):
            with p.open("wb") as stream:
                stream.write(b"z" if p.name.startswith("distinct") else b"x")
                stream.truncate(1 << 20)
        with patch.object(disk, "HASH_BUDGET", 1024):
            self.assertFalse(any(r["kind"] == "duplicate" for r in self.scan()))
        rows = self.scan()
        dup = one(rows, "duplicate")
        self.assertEqual(set(dup["paths"]), {str(vm), str(vm2)})
        self.assertEqual(dup["sha256"], hashlib.sha256(vm.read_bytes()).hexdigest())
        self.assertIn("sparse", json.dumps(rows).lower())
        self.assertIn("VM", dup["reason"])
        self.assertFalse(any(r["action"] or r["savings"] for r in rows))
        self.assertEqual(sum(x["bytes"] for x in rows), 3 * vm.stat().st_blocks * 512)
        vm2.write_bytes(b"w" * (1 << 20))
        self.assertFalse(any(r["kind"] == "duplicate" for r in self.scan()))

    def test_legacy_staging_credentials_and_links_are_never_proposals(self):
        stage = self.root / "app-staging"
        sample = file(stage / "rc" / "build.zip")
        file(stage / ".aws" / "forbidden.zip")
        file(stage / ".env")
        (stage / "link").symlink_to(self.root)
        self.profile.update(roots=[str(stage)])
        rows = self.scan()
        self.assertEqual(one(rows, "legacy", stage)["bytes"], sample.stat().st_blocks * 512)
        self.assertNotIn("forbidden", json.dumps(rows))
        self.assertFalse(any(x["action"] or x["kind"] == "duplicate" for x in rows))

    def test_retention_excludes_active_held_shared_and_unmarked_siblings(self):
        first, second, third, *others = self.builds(6)
        for p, marker in zip(others, (".keep", ".active", ".shared")):
            file(p / marker, b"")
        legacy = file(self.runs / "legacy" / "build.bin").parent
        rows = self.scan()
        self.assertTrue(one(rows, "generated", first)["archive_eligible"])
        for p in (second, third):
            self.assertTrue(one(rows, "generated", p)["retained"])
        for p in others:
            self.assertEqual(one(rows, "generated", p)["status"], "keep")
        self.assertFalse(one(rows, "generated", legacy)["archive_eligible"])
        self.assertFalse((legacy / ".archive-ready").exists())
        os.utime(first / "result.log", None)
        self.assertFalse(one(disk.generated(self.profile), "generated", first)["archive_eligible"])

    def test_all_recent_runs_retained_even_with_three_newer_siblings(self):
        for p in self.builds(4):
            os.utime(p / "result.log", None)
        self.assertFalse(any(r["archive_eligible"] for r in disk.generated(self.profile)))

    def test_holds_process_uncertainty_and_dependencies_are_path_scoped(self):
        first, second, *_ = self.builds(5)
        self.profile["managed_roots"] = [str(first)]
        with patch.object(run_archive, "idle", side_effect=lambda p: p != first):
            rows = self.scan()
        self.assertTrue(one(rows, "generated", second)["archive_eligible"])
        self.assertFalse(any(r.get("incomplete") for r in rows))
        with patch.object(agent_cleanup, "process_cwds", return_value=None):
            self.assertFalse(any(r["archive_eligible"] for r in disk.generated(self.profile)))
        with patch.object(run_archive, "idle", side_effect=PermissionError):
            self.assertFalse(any(r["archive_eligible"] for r in disk.generated(self.profile)))
        (self.runs / "latest").symlink_to(second)
        self.assertFalse(one(self.scan(), "generated", second)["archive_eligible"])

    def test_nested_repo_mixed_sources_and_protected_descendants_hold_runs(self):
        first, second, third, *_ = self.builds(6)
        file(first / ".git" / "HEAD")
        file(second / "original.py")
        self.profile["protected_paths"] = [str(third / "result.log")]
        rows = self.scan()
        for p in (first, second, third):
            self.assertFalse(one(rows, "generated", p)["archive_eligible"])

    def cache(self):
        return file(
            self.runs / "__pycache__" / "lib.cpython-311.pyc", importlib.util.MAGIC_NUMBER + bytes(32)
        )

    def test_cache_completion_binds_content_and_quarantine_can_restore(self):
        output = self.cache()
        proposed = one(self.scan(), "cache")
        self.assertFalse(proposed["action"])
        self.complete(proposed)
        action = one(self.scan(), "cache")
        self.assertEqual(action["action"], "quarantine")
        self.assertEqual(action["savings"], 0)
        disk.apply(action, self.profile)
        self.assertFalse(output.exists())
        restore = one(self.scan(), "restore-output")
        self.assertEqual(restore["action"], "restore-output")
        disk.apply(restore, self.profile)
        self.assertEqual(output.read_bytes(), importlib.util.MAGIC_NUMBER + bytes(32))

    def test_changed_profile_after_staging_blocks_quarantine(self):
        output = self.cache()
        self.complete(one(self.scan(), "cache"))
        action = one(self.scan(), "cache")
        root = self.state / "recovery"

        def revalidate():
            if any(root.glob("*/payload")):
                raise ValueError("Changed profile")

        with self.assertRaisesRegex(ValueError, "Changed profile"):
            disk.apply(action, dict(self.profile, _revalidate=revalidate))
        self.assertTrue(output.exists())

    def test_new_content_or_pin_invalidates_quarantine_even_with_old_approval(self):
        output = self.cache()
        self.complete(one(self.scan(), "cache"))
        row = one(self.scan(), "cache")
        with (
            patch.object(agent_cleanup, "protected_paths", return_value={output}),
            self.assertRaises(ValueError),
        ):
            disk.apply(row, self.profile)
        before = output.stat()
        output.write_bytes(importlib.util.MAGIC_NUMBER + b"x" * 32)
        os.utime(output, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(output.stat().st_size, before.st_size)
        with self.assertRaises(ValueError):
            disk.apply(row, self.profile)
        self.assertTrue(output.exists())
        self.assertFalse(one(self.scan(), "cache")["action"])

    def test_no_cache_completion_in_managed_or_mixed_folder(self):
        output = self.cache()
        self.profile.update(task_roots=[str(self.runs)])
        self.assertFalse(one(self.scan(), "cache").get("owner_eligible"))
        self.profile.update(task_roots=[])
        file(output.parent / "report.txt")
        self.assertFalse(one(self.scan(), "cache").get("owner_eligible"))

    def test_project_scoped_diff_separate_action_preserves_original_and_is_idempotent(self):
        self.repository()
        instructions = file(self.repo / "AGENTS.md", b"Keep backups forever.")
        proposal = one(self.scan(), "agents")
        self.assertIn("+", proposal["diff"])
        self.assertNotIn("Keep backups forever", proposal["diff"])
        self.assertEqual(instructions.read_bytes(), b"Keep backups forever.")
        self.assertEqual(proposal["action"], "update-agents")
        disk.apply(proposal, self.profile)
        self.assertTrue(instructions.read_bytes().startswith(b"Keep backups forever.\n"))
        self.assertIn(".archive-ready", instructions.read_text())
        self.assertFalse(any(r["action"] == "update-agents" for r in self.scan()))
        with self.assertRaises(ValueError):
            disk.apply(proposal, self.profile)

    def test_repeat_guidance_noop(self):
        self.repository()
        instructions = file(self.repo / "AGENTS.md", b"Retain all release assets.")
        proposal = one(self.scan(), "agents")
        self.assertIn("suitable and idle", proposal["diff"])
        self.assertIn("Reserve scratch", proposal["diff"])
        self.assertIn("tested build", proposal["diff"])
        disk.apply(proposal, self.profile)
        first = instructions.read_bytes()
        self.assertFalse(any(row["action"] == "update-agents" for row in self.scan()))
        self.assertEqual(instructions.read_bytes(), first)

    def test_custom_guidance_preserved(self):
        from queue_disk_actions import LEGACY_BLOCK

        self.repository()
        instructions = file(self.repo / "AGENTS.md",
                            b"Personal text before.\n" + LEGACY_BLOCK.encode() + b"Personal text after.")
        proposal = one(self.scan(), "agents")
        self.assertNotIn("Personal text", proposal["diff"])
        disk.apply(proposal, self.profile)
        self.assertTrue(instructions.read_text().startswith("Personal text before.\n"))
        self.assertTrue(instructions.read_text().endswith("Personal text after."))
        self.assertIn("Reserve scratch", instructions.read_text())

    def test_instructions_refuse_scope_changes_and_links(self):
        self.repository()
        proposal = one(self.scan(), "agents")
        instructions = self.repo / "AGENTS.md"
        instructions.symlink_to(self.repo / "source")
        with self.assertRaises(ValueError):
            disk.apply(proposal, self.profile)
        self.assertFalse(any(r["action"] == "update-agents" for r in self.scan()))
        self.assertEqual((self.repo / "source").read_bytes(), b"generated")
        instructions.unlink()
        self.profile.update(repositories=[])
        self.assertFalse(any(r["action"] == "update-agents" for r in self.scan()))

    def test_restore_worktree_preserves_branch_and_requires_absence(self):
        self.repository()
        work = self.root / "trees" / "work"
        work.parent.mkdir()
        self.profile["roots"].append(str(work.parent))
        git(self.repo, "worktree", "add", "-q", "-b", "done", str(work))
        recovery.host_id(self.state, create=True)
        entry = {
            "kind": "worktree",
            "path": str(work),
            "repo": str(self.repo),
            "branch": "done",
            "head": git(self.repo, "rev-parse", "HEAD"),
        }
        entry["fingerprint"] = recovery.worktree_snapshot(entry)[0]
        recovery.save_worktree(entry, self.state / "recovery", "0" * 24, recheck=lambda: entry)
        restore = one(self.scan(), "restore-worktree")
        self.assertEqual(restore["action"], "restore-worktree")
        work.mkdir()
        with self.assertRaises(ValueError):
            disk.apply(restore, self.profile)
        work.rmdir()
        disk.apply(restore, self.profile)
        self.assertEqual(git(work, "branch", "--show-current"), "done")
        self.assertEqual((work / "source").read_bytes(), b"generated")

    def test_archive_never_releases_run_used_through_another_root(self):
        first, *_ = self.builds(4)
        project = self.root / "dependency"
        project.mkdir()
        (project / "current").symlink_to(first)
        self.profile["roots"] = [str(project)]
        self.assertFalse(one(disk.generated(self.profile), "generated", first)["archive_eligible"])

    def test_unreadable_root_surfaces_coverage_failure_but_process_gap_is_local(self):
        self.profile["roots"] = [str(self.root / "missing")]
        self.assertTrue(one(self.scan(), "unavailable-root").get("incomplete"))
        self.profile["roots"] = []
        first, second, *_ = self.builds(4)
        with patch.object(run_archive, "idle", side_effect=lambda p: p != first):
            rows = self.scan()
        self.assertFalse(any(r.get("incomplete") for r in rows))
        self.assertFalse(one(rows, "generated", first)["archive_eligible"])
        self.assertTrue(one(rows, "generated", second)["archive_eligible"])

    def test_held_legacy_and_stateful_data_are_visible_without_content_hashes(self):
        stage = self.root / "app-staging"
        file(stage / ".pending", b"")
        db = file(stage / "runtime.db")
        self.profile.update(roots=[str(stage)])
        rows = self.scan()
        self.assertEqual(one(rows, "protected", db)["status"], "keep")
        self.assertEqual(one(rows, "legacy", stage)["status"], "keep")
        self.assertEqual(sum(r["bytes"] for r in rows), db.stat().st_blocks * 512)

    def test_preexisting_local_symlink_does_not_pin_unrelated_project(self):
        self.repository()
        (self.repo / "self").symlink_to(self.repo)
        first, *_ = self.builds(3)
        self.assertTrue(one(self.scan(), "generated", first)["archive_eligible"])

    def test_nested_repository_storage_and_build_share_current_branch_group(self):
        self.repository()
        file(self.repo / "dist" / "bundle.js")
        rows = self.scan()
        self.assertEqual(one(rows, "legacy", self.repo / "dist")["group"], f"{self.repo}#main")

    def test_restart_after_generated_hold_invalidates_earlier_owner_evidence(self):
        output = self.cache()
        self.complete(one(self.scan(), "cache"))
        file(output.parent / ".active", b"")
        self.assertFalse(one(self.scan(), "cache").get("owner_eligible"))

    def test_workdir_below_task_and_embedded_workdir_are_one_owner(self):
        tasks = self.root / "multica-devbox" / "workspaces"
        work = tasks / "group" / "IT-486" / "workdir"
        file(work / "other" / "workdir" / "embedded.log")
        file(work / "node_modules" / "vendor" / "build" / "dist" / "js")
        self.profile.update(task_roots=[str(tasks)])
        rows = self.scan()
        self.assertEqual(one(rows, "task")["name"], "IT-486")
        self.assertEqual(one(rows, "cache")["group"], str(work.parent))
        self.assertFalse(any(r["kind"] == "legacy" for r in rows))

    def test_incremental_digest_budget_preserves_known_duplicates_and_allocated_estimate(self):
        for n in range(3):
            file(self.runs / f"same-{n}.qcow2")
        with patch.object(disk, "HASH_BUDGET", len(b"generated")):
            self.assertFalse(any(r["kind"] == "duplicate" for r in self.scan()))
            self.assertEqual(len(one(self.scan(), "duplicate")["paths"]), 2)
            dup = one(self.scan(), "duplicate")
        self.assertEqual(len(dup["paths"]), 3)
        self.assertEqual(dup["duplicate_bytes"], 2 * (self.runs / "same-1.qcow2").stat().st_blocks * 512)
        self.assertFalse(dup["savings"] or dup["bytes"] or dup["action"])

    def test_linked_worktree_build_is_grouped_by_common_repository_and_branch(self):
        self.repository()
        trees = self.root / "trees"
        trees.mkdir()
        work = trees / "feature"
        git(self.repo, "worktree", "add", "-q", "-b", "feature", str(work))
        self.profile["roots"].append(str(trees))
        file(work / "build" / "bundle.bin")
        self.assertEqual(one(self.scan(), "legacy", work / "build")["group"], f"{self.repo}#feature")

    def test_nested_build_and_cache_keep_task_group(self):
        tasks = self.root / "tasks"
        work = tasks / "group" / "IT-486" / "workdir"
        file(work / "build" / ".cache" / "output.log")
        self.profile.update(task_roots=[str(tasks)])
        self.assertEqual(one(self.scan(), "cache")["group"], str(work.parent))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux mount namespaces")
    def test_same_device_bind_is_a_boundary_before_hashing(self):
        target = self.runs / "bind"
        file(target / "not-in-scope.bin")
        file(self.runs / "copy.bin")
        original = Path.read_bytes

        def mounted(path):
            if str(path) == "/proc/self/mountinfo":
                return f"10 9 1:2 /sensitive {target} ro - tmpfs tmpfs ro\n".encode()
            return original(path)

        with patch.object(Path, "read_bytes", mounted):
            rows = self.scan()
        self.assertEqual(one(rows, "boundary", target)["status"], "keep")
        self.assertFalse(any(r["kind"] == "duplicate" for r in rows))

    def test_legacy_staging_inside_generated_root_keeps_roll_back_warning(self):
        stage = self.runs / "app-staging"
        file(stage / "release.zip")
        rows = self.scan()
        self.assertIn("rollback", one(rows, "legacy", stage)["reason"])

    def test_directory_replaced_by_link_after_entry_lookup_does_not_escape(self):
        outside = self.root / "private-source"
        file(outside / "outside.qcow2")
        nested = self.runs / "nested"
        nested.mkdir()
        original = disk._Storage._walk

        def replaced(scanner, path, info, parent=None):
            if path == nested:
                nested.rmdir()
                nested.symlink_to(outside)
            return original(scanner, path, info, parent)

        with patch.object(disk._Storage, "_walk", replaced):
            rows = self.scan()
        self.assertNotIn("outside.qcow2", json.dumps(rows))

    def test_generated_under_credential_directory_never_eligible_or_hashed(self):
        self.runs = self.root / ".ssh" / "generated"
        self.builds()
        self.profile.update(generated_roots=[str(self.runs)])
        self.assertFalse(disk.generated(self.profile))
        self.assertFalse(any(r["kind"] == "duplicate" for r in self.scan()))

    def test_marker_in_nested_project_excludes_clean_and_ignored_outputs(self):
        self.repository()
        self.runs = self.repo / "runs"
        self.builds()
        self.profile.update(generated_roots=[str(self.runs)])
        self.assertFalse(any(r["archive_eligible"] for r in disk.generated(self.profile)))

    def test_sensitive_link_pins_target_and_never_hashes_secrets(self):
        first, *_ = self.builds(4)
        outside = self.root / "other"
        file(outside / ".aws" / "private.zip")
        (outside / ".env").symlink_to(first / "result.log")
        self.profile["roots"] = [str(outside)]
        rows = self.scan()
        self.assertFalse(one(rows, "generated", first)["archive_eligible"])
        self.assertFalse(one(disk.generated(self.profile), "generated", first)["archive_eligible"])
        self.assertNotIn("private.zip", json.dumps(rows))

    def test_unreadable_subtree_holds_disk_actions_and_archive_without_global_failure(self):
        self.repository()
        self.builds()
        self.cache()
        self.complete(one(self.scan(), "cache"))
        hidden = self.repo / "cannot-inspect"
        hidden.mkdir()
        original = disk._Storage._walk

        def unavailable(scanner, path, info, parent=None):
            if path == hidden:
                raise PermissionError
            return original(scanner, path, info, parent)

        with patch.object(disk._Storage, "_walk", unavailable):
            rows = self.scan()
            runs = disk.generated(self.profile)
        self.assertFalse(any(r["action"] or r.get("owner_eligible") for r in rows))
        self.assertFalse(any(r.get("incomplete") for r in rows))
        self.assertFalse(any(r["archive_eligible"] for r in runs))
        self.assertIn("dependenc", one(rows, "cache")["reason"].lower())

    def test_missing_root_holds_archive_eligibility_even_for_direct_provider_use(self):
        self.builds()
        self.profile["roots"] = [str(self.root / "missing")]
        self.assertFalse(any(r["archive_eligible"] for r in disk.generated(self.profile)))

    def test_cache_file_replaced_after_metadata_check_cannot_support_completion(self):
        output = self.cache()
        check = disk.check_entry

        def replace(path, info):
            check(path, info)
            if path == output:
                path.rename(path.with_suffix(".old"))
                file(path, importlib.util.MAGIC_NUMBER + b"changed")

        with patch.object(disk, "check_entry", replace):
            item = one(self.scan(), "cache")
        self.assertFalse(item.get("owner_eligible"))

    def test_cache_replaced_by_fifo_after_check_does_not_read_writer(self):
        output = self.cache()
        check = disk.check_entry
        writer = []

        def replace(path, info):
            check(path, info)
            if path == output:
                path.unlink()
                os.mkfifo(path)
                writer.append(os.open(path, os.O_RDWR | os.O_NONBLOCK))
                self.addCleanup(os.close, writer[0])
                os.write(writer[0], b"data")

        with patch.object(disk, "check_entry", replace):
            item = one(self.scan(), "cache")
        self.assertFalse(item.get("owner_eligible"))
        try:
            remaining = os.read(writer[0], 4)
        except BlockingIOError:
            remaining = b""
        self.assertEqual(remaining, b"data")

    def test_cache_replaced_by_symlink_cannot_read_private_file(self):
        output = self.cache()
        secret = file(self.root / "secret", b"secret")
        os.utime(secret, (100000, 100000))
        check = disk.check_entry

        def replace(path, info):
            check(path, info)
            if path == output:
                path.unlink()
                path.symlink_to(secret)

        with patch.object(disk, "check_entry", replace):
            item = one(self.scan(), "cache")
        self.assertFalse(item.get("owner_eligible"))
        self.assertEqual(secret.stat().st_atime, 100000)

    def test_new_activity_under_repository_prevents_instruction_update(self):
        self.repository()
        proposal = one(self.scan(), "agents")
        with patch.object(agent_cleanup, "process_cwds", return_value=[str(self.repo / "source-tree")]):
            self.assertFalse(any(r["action"] == "update-agents" for r in self.scan()))
            with self.assertRaises(ValueError):
                disk.apply(proposal, self.profile)
        self.assertFalse((self.repo / "AGENTS.md").exists())

    def test_instruction_update_rechecks_repository_writers_and_protected_descendants(self):
        self.repository()
        proposal = one(self.scan(), "agents")
        with (
            patch.object(run_archive, "idle", side_effect=lambda p: p != self.repo),
            self.assertRaises(ValueError),
        ):
            disk.apply(proposal, self.profile)
        self.profile["protected_paths"] = [str(self.repo / "source")]
        self.assertFalse(any(r["action"] == "update-agents" for r in self.scan()))
        self.assertFalse((self.repo / "AGENTS.md").exists())

    def test_busy_project_shows_advisory_guidance_without_action_or_existing_text(self):
        self.repository()
        file(self.repo / "AGENTS.md", b"Prior private instructions")
        with patch.object(run_archive, "idle", return_value=False):
            proposal = one(self.scan(), "agents")
        self.assertFalse(proposal["action"])
        self.assertEqual(proposal["status"], "keep")
        self.assertIn(".archive-ready", proposal["diff"])
        self.assertNotIn("Prior private instructions", json.dumps(proposal))

    def test_cache_skips_sensitive_file_name_even_if_it_looks_like_bytecode(self):
        output = self.cache()
        output.rename(output.parent / ".env.pyc")
        self.assertFalse(one(self.scan(), "cache").get("owner_eligible"))

    def test_sensitive_named_root_link_to_run_holds_archive(self):
        first, *_ = self.builds()
        link = self.root / ".env"
        link.symlink_to(first)
        self.profile["roots"] = [str(link)]
        self.assertFalse(one(disk.generated(self.profile), "generated", first)["archive_eligible"])
