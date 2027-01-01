"""Exercise pre-package advice using disposable Mac bundle layouts."""
import datetime as dt
import hashlib
import json
import os
import plistlib
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "skills/cleanup/scripts/agent_cleanup.py"
EXECUTABLE = "ExampleRunner"
MARKER = ".example-working.json"


def write_bundle_file(path, data):
    # Storage tests compare st_blocks across invocations. Flush delayed allocation.
    with path.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def bundle(parent, contents=b"synthetic executable", identifier="org.example.runner",
           fmt=plistlib.FMT_BINARY, revision=None):
    app = parent / "Example.app"
    exe = app / "Contents/MacOS" / EXECUTABLE
    exe.parent.mkdir(parents=True)
    write_bundle_file(exe, contents)
    exe.chmod(0o700)
    metadata = {"CFBundleIdentifier": identifier, "CFBundleExecutable": EXECUTABLE}
    if revision is not None:
        metadata["CFBundleVersion"] = revision
    write_bundle_file(app / "Contents/Info.plist", plistlib.dumps(metadata, fmt=fmt))
    return app


ARM = struct.pack("<8I", 0xFEEDFACF, 0x0100000C, 0, 2, 0, 0, 0, 0)


def working_marker(run, app):
    # Build a fixture in the external marker format. Include a relative framework-style link.
    inventory = {}
    for path in (app, *app.rglob("*")):
        info = path.lstat()
        entry = [info.st_mode, {}]
        if path.is_symlink():
            entry.append(os.readlink(path))
        elif path.is_file():
            entry.extend((info.st_size, hashlib.sha256(path.read_bytes()).hexdigest()))
        inventory[path.relative_to(app).as_posix()] = entry
    (run / MARKER).write_text(json.dumps({
        "packaged": (run / "logs/package.exit").stat().st_mtime_ns,
        "bundle": hashlib.sha256(json.dumps(inventory, sort_keys=True).encode()).hexdigest(),
    }))


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "local Mac and Linux filesystem probes")
class PrebuildTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name).resolve()
        self.root = self.scratch / "mac-arm64-review"
        self.root.mkdir()
        self.env = dict(os.environ, XDG_STATE_HOME=str(self.scratch / "state"))

    def package(self, name, day, **kwargs):
        run = self.root / name
        app = bundle(run / "archive", **kwargs)
        logs = run / "logs"
        logs.mkdir()
        for phase in ("editor", "package"):
            log = logs / (phase + ".exit")
            log.write_text("0\n")
            os.utime(log, (day, day))
        return run, app

    def invoke(self, *options, root=None, code=2, as_json=True):
        args = [sys.executable, "-B", str(CLI), "queue", "prebuild",
                "--root", str(root or self.root), "--executable", EXECUTABLE,
                "--working-marker", MARKER, *options]
        result = subprocess.run(args + (["--json"] if as_json else []),
                                cwd=self.scratch, env=self.env,
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        self.assertFalse((self.scratch / "state").exists())
        self.assertTrue(result.stdout, result.stderr)
        return json.loads(result.stdout) if as_json else result.stdout

    def test_same_executable_and_bundle_id_for_two_architectures_stay_separate(self):
        header = lambda cpu: struct.pack("<8I", 0xFEEDFACF, cpu, 0, 2, 0, 0, 0, 0)
        self.package("arm", 100, contents=header(0x0100000C))
        self.package("x86", 200, contents=header(0x01000007))
        report = self.invoke()
        self.assertEqual({tuple(row["identity"]["architectures"]) for row in report["families"]},
                         {("arm64",), ("x86_64",)})
        self.assertEqual([row["run_count"] for row in report["families"]], [1, 1])

    def test_nested_revisions_group_changed_executables_and_deduplicate_staging(self):
        first, older = self.package("session-1/revision-a", 100, contents=b"first", fmt=plistlib.FMT_XML)
        run, app = self.package("session-2/packages/revision-b", 200, contents=b"new binary")
        staged = bundle(run / "src/engine/project/Saved/StagedBuilds/Mac", contents=b"stage")
        stage_file = staged / "Contents/MacOS" / EXECUTABLE
        stage_file.unlink()
        os.link(app / "Contents/MacOS" / EXECUTABLE, stage_file)
        third, separate = self.package("session-3", 300, identifier="org.example.other")
        helper = bundle(app / "Contents/Helpers")
        unrelated = bundle(run / "src/engine/Content")
        outside = bundle(self.scratch / "outside")
        (self.root / "outside-link").symlink_to(outside, target_is_directory=True)
        before = {p: p.lstat().st_ctime_ns for p in self.root.rglob("*")}

        report = self.invoke("--growth-bytes", "1")
        self.assertEqual((report["run_count"], report["copy_count"]), (3, 4))
        families = {group["bundle_id"]: group for group in report["families"]}
        self.assertEqual(families["org.example.runner"]["run_count"], 2)
        self.assertEqual(families["org.example.runner"]["copy_count"], 3)
        self.assertEqual(families["org.example.other"]["run_count"], 1)
        runs = {row["path"]: row for row in report["runs"]}
        self.assertEqual({row["path"] for row in runs[str(run)]["copies"]}, {str(app), str(staged)})
        counted = (stage_file, app / "Contents/Info.plist", staged / "Contents/Info.plist",
                   helper / "Contents/Info.plist", helper / "Contents/MacOS" / EXECUTABLE)
        self.assertEqual(runs[str(run)]["allocated_bytes"], sum(p.stat().st_blocks * 512 for p in counted))
        self.assertIn("recent_package_growth", report["warnings"])
        for path in (first, third, older, separate):
            self.assertIn(str(path), json.dumps(report))
        for path in (helper, unrelated, outside):
            self.assertNotIn(str(path), json.dumps(report))
        self.assertEqual(before, {p: p.lstat().st_ctime_ns for p in self.root.rglob("*")})
        human = self.invoke(as_json=False)
        self.assertIn(str(staged), human)
        self.assertIn("3 runs, 4 app copies", human)
        self.assertLess(human.lower().index("reuse"), human.index(str(staged)))

    def test_unknown_revision_or_architecture_has_no_archive_review(self):
        unknown_revision, _ = self.package("unknown-revision", 100, contents=ARM)
        unknown_arch, _ = self.package("unknown-architecture", 110, revision="1")
        other, other_app = self.package("unknown-architecture-tested", 180, revision="2")
        working_marker(other, other_app)
        known, _ = self.package("known", 120, contents=ARM, revision="1")
        tested, app = self.package("tested", 200, contents=ARM, revision="2")
        working_marker(tested, app)
        report = self.invoke("--keep-working", "1")
        rows = {row["path"]: row for row in report["runs"]}
        for path in (unknown_revision, unknown_arch):
            self.assertEqual(rows[str(path)]["status"], "untested")
            self.assertEqual(rows[str(path)]["retention"], "keep")
        self.assertEqual(rows[str(known)]["retention"], "review_archive")
        summaries = {path for family in report["families"] for path in family["possible_supersession"]}
        self.assertEqual(summaries, {str(known)})

    def test_mac_enrolled_success_record_protects_exact_older_package(self):
        record = self.scratch / "tested.json"
        profile = self.scratch / "profile.json"
        run, app = self.package("session/nested", 100, contents=ARM, revision="1")
        working_marker(run, app)
        digest = json.loads((run / MARKER).read_text())["bundle"]
        (run / MARKER).unlink()
        self.package("newer", 200, contents=ARM, revision="2")
        family = dict(project="app", root=str(self.root), target=EXECUTABLE, channel="stable",
                      platform="macOS", architecture="arm64")
        record.write_text(json.dumps({"version": 1, "family": family, "path": str(app),
                                     "tested_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                                     "inventory_digest": digest}))
        record.chmod(0o600)
        profile.write_text(json.dumps({"version": 1, "build_families": [
            dict(family, keep_count=1, min_days=1, success_record=str(record))
        ]}))
        profile.chmod(0o600)
        report = self.invoke("--profile", str(profile), "--keep-working", "1")
        row = next(row for row in report["runs"] if row["path"] == str(run))
        self.assertTrue(row["verified"])
        self.assertEqual(row["status"], "working")
        self.assertEqual(row["retention"], "keep")
        self.assertIn(str(record), row["evidence"])
        (app / "Contents/MacOS" / EXECUTABLE).write_bytes(ARM + b"changed")
        report = self.invoke("--profile", str(profile), "--keep-working", "1", code=1)
        self.assertIn("working_build_unverified", report["issues"])

    def test_working_proof_preserves_pinned_active_and_newer_untested_revisions(self):
        old, _ = self.package("build-a", 100, contents=ARM, revision="1")
        pinned, _ = self.package("build-b", 150)
        (pinned / ".keep").touch()
        active, _ = self.package("build-c", 170)
        (active / "archive/.active").touch()
        tested, app = self.package("build-d", 200, contents=ARM, revision="2")
        (app / "Contents/MacOS/Current").symlink_to(EXECUTABLE)
        working_marker(tested, app)
        newest, _ = self.package("build-e", 250)
        failed, _ = self.package("build-f", 300)
        (failed / "logs/package.exit").write_text("1")
        os.utime(failed / "logs/package.exit", (300, 300))

        rows = {item["path"]: item for item in self.invoke()["runs"]}
        for run, state in ((old, "superseded_review"), (pinned, "protected"),
                           (active, "protected"), (tested, "working"),
                           (newest, "untested"), (failed, "incomplete")):
            self.assertEqual(rows[str(run)]["status"], state, rows[str(run)])
        self.assertIn(str(tested / MARKER), rows[str(tested)]["evidence"])

    def test_changed_proof_and_metadata_conflicts_do_not_establish_working_build(self):
        old, _ = self.package("old", 100)
        run, app = self.package("candidate", 200)
        working_marker(run, app)
        (app / "Contents/MacOS" / EXECUTABLE).chmod(0o755)
        rows = {item["path"]: item for item in self.invoke()["runs"]}
        self.assertEqual(rows[str(run)]["status"], "protected")
        self.assertEqual(rows[str(old)]["status"], "untested")
        self.assertIn("working_proof_changed", rows[str(run)]["holds"])

        working_marker(run, app)
        bundle(run / "Saved/StagedBuilds/Mac", identifier="org.example.conflict")
        report = self.invoke(code=1)
        self.assertTrue(report["partial"])
        self.assertFalse(any(item["status"] == "working" for item in report["runs"]))

    def test_missing_root_and_unavailable_plist_return_incomplete(self):
        self.assertTrue(self.invoke(root=self.root / "missing", code=1)["partial"])
        run, app = self.package("run", 100)
        (app / "Contents/Info.plist").unlink()
        report = self.invoke(code=1)
        self.assertEqual(report["runs"][0]["path"], str(run))
        self.assertIsNone(report["runs"][0]["copies"][0]["bundle_id"])
        self.assertIsNone(report["comparison"]["free_delta_bytes"])

    def test_recent_growth_threshold_and_compatible_free_space_comparison(self):
        prior = self.invoke(code=0)
        baseline = self.scratch / "prior.json"
        baseline.write_text(json.dumps(prior))
        self.package("a", 100)
        self.package("b", 200)
        report = self.invoke("--previous", str(baseline))
        self.assertEqual(report["comparison"]["status"], "comparable")
        self.assertEqual(report["comparison"]["free_delta_bytes"],
                         report["free_bytes"] - prior["free_bytes"])
        self.assertGreater(report["comparison"]["package_delta_bytes"], 0)
        self.assertEqual(report["comparison"]["package_delta_bytes"], report["allocated_bytes"])
        self.assertIsNone(prior["comparison"]["free_delta_bytes"])
        size = report["recent_allocated_bytes"]
        self.assertGreater(size, 0)
        self.assertIn("recent_package_growth", self.invoke("--growth-bytes", str(size))["warnings"])
        self.assertNotIn("recent_package_growth", self.invoke("--growth-bytes", str(size + 1))["warnings"])
        compared = self.invoke("--previous", str(baseline), "--growth-bytes", str(size))
        self.assertIn("observed_package_growth", compared["warnings"])
        prior["scope"]["executable"] = "Another"
        baseline.write_text(json.dumps(prior))
        unknown = self.invoke("--previous", str(baseline))["comparison"]
        self.assertIsNone(unknown["free_delta_bytes"])
        self.assertIsNone(unknown["package_delta_bytes"])

    def test_malformed_xml_and_large_metadata_report_partial_coverage(self):
        _, app = self.package("run", 100)
        plist = app / "Contents/Info.plist"
        for contents in (b"<?xml version='1.0'?><plist><dict></plist>", b"x" * (2 << 20)):
            with self.subTest(contents=contents[:20]):
                plist.write_bytes(contents)
                self.assertTrue(self.invoke(code=1)["partial"])

    def test_archived_proof_never_authorizes_following_external_bundle_link(self):
        _, app = self.package("earlier", 100)
        run, candidate = self.package("candidate", 200)
        outside = self.scratch / "outside"
        outside.write_text("outside")
        (candidate / "Contents/outside").symlink_to(outside)
        working_marker(run, candidate)
        report = self.invoke()
        rows = {item["path"]: item for item in report["runs"]}
        self.assertEqual(rows[str(run)]["status"], "protected")
        self.assertIn("external_or_broken_bundle_link", rows[str(run)]["holds"])
        self.assertEqual(rows[str(app.parent.parent)]["status"], "untested")

    def test_duplicate_proof_fields_never_establish_working_status(self):
        run, app = self.package("run", 100)
        working_marker(run, app)
        marker = run / MARKER
        marker.write_text('{"packaged": 42, ' + marker.read_text()[1:])
        (row,) = self.invoke()["runs"]
        self.assertEqual(row["status"], "protected")
        self.assertIn("working_proof_unavailable", row["holds"])

    def test_generated_source_worktree_staging_is_counted_and_held(self):
        run, app = self.package("run", 100)
        src = run / "src"
        src.mkdir()
        (src / ".git").write_text("gitdir: missing-synthetic-registration")
        staged = bundle(src / "project/Saved/StagedBuilds/Mac", contents=b"stage")
        editable_app = bundle(src / "project/Content/archive")
        working_marker(run, app)
        report = self.invoke()
        self.assertEqual((report["run_count"], report["copy_count"]), (1, 2))
        (row,) = report["runs"]
        self.assertEqual(row["status"], "working")
        self.assertNotIn(str(editable_app), json.dumps(report))
        copies = {copy["path"]: copy for copy in row["copies"]}
        self.assertIn(".git", copies[str(staged)]["holds"])

    def test_redirected_staging_components_leave_review_incomplete(self):
        cases = (
            ("Saved", "StagedBuilds/Mac"),
            ("Saved/StagedBuilds", "Mac"),
            ("Saved/StagedBuilds/Mac", ""),
            ("src", "project/Saved/StagedBuilds/Mac"),
            ("src/project/Saved", "StagedBuilds/Mac"),
            ("src/project/Saved/StagedBuilds", "Mac"),
            ("src/project/Saved/StagedBuilds/Mac", ""),
        )
        for component, remaining_layout in cases:
            with self.subTest(redirected=component), tempfile.TemporaryDirectory(dir=self.scratch) as fixture:
                root = Path(fixture) / "revision"
                (root / "logs").mkdir(parents=True)
                link = root / component
                link.parent.mkdir(parents=True, exist_ok=True)
                target = Path(fixture) / "outside"
                bundle(target / remaining_layout)
                link.symlink_to(target, target_is_directory=True)

                report = self.invoke(root=root, code=1)
                self.assertEqual(report["status"], "incomplete")
                self.assertEqual(report["copy_count"], 0)

    def test_stage_directory_scope_keeps_owner_inside_supplied_root(self):
        stage = self.root / "Saved/StagedBuilds/Mac"
        app = bundle(stage)
        (row,) = self.invoke(root=stage)["runs"]
        self.assertEqual(row["path"], str(stage))
        self.assertEqual(row["copies"][0]["path"], str(app))

    def test_unsupported_proof_inventory_stays_unknown(self):
        run, app = self.package("run", 100)
        working_marker(run, app)
        os.link(app / "Contents/MacOS" / EXECUTABLE, self.scratch / "other-link")
        (row,) = self.invoke()["runs"]
        self.assertEqual(row["status"], "protected")
        self.assertIn("hard_linked_proof", row["holds"])
        self.assertIn("working_proof_unavailable", row["holds"])
        self.assertNotIn("working_proof_changed", row["holds"])

    def test_pinned_proof_can_establish_latest_working_build(self):
        old, old_app = self.package("older", 100, contents=ARM, revision="1")
        working_marker(old, old_app)
        candidate, _ = self.package("candidate", 200, contents=ARM, revision="2")
        pinned, pinned_app = self.package("pinned", 300, contents=ARM, revision="3")
        (pinned / ".keep").touch()
        working_marker(pinned, pinned_app)

        rows = {item["path"]: item for item in self.invoke()["runs"]}
        self.assertEqual(rows[str(old)]["status"], "tested")
        self.assertEqual(rows[str(candidate)]["status"], "superseded_review")
        self.assertEqual(rows[str(pinned)]["status"], "working")
        self.assertIn(".keep", rows[str(pinned)]["holds"])

    def test_pinned_proof_keeps_changed_and_unavailable_diagnostics(self):
        changed, changed_app = self.package("changed", 100)
        unavailable, unavailable_app = self.package("unavailable", 200)
        for run, app in ((changed, changed_app), (unavailable, unavailable_app)):
            (run / ".keep").touch()
            working_marker(run, app)
        write_bundle_file(changed_app / "Contents/MacOS" / EXECUTABLE, b"changed executable")
        os.link(unavailable_app / "Contents/MacOS" / EXECUTABLE, self.scratch / "hard-link")

        rows = {item["path"]: item for item in self.invoke()["runs"]}
        for run, diagnosis in ((changed, "working_proof_changed"), (unavailable, "working_proof_unavailable")):
            with self.subTest(diagnosis=diagnosis):
                self.assertEqual(rows[str(run)]["status"], "protected")
                self.assertIn(".keep", rows[str(run)]["holds"])
                self.assertIn(diagnosis, rows[str(run)]["holds"])

    def test_protection_above_effort_root_is_inherited(self):
        older, _ = self.package("older", 100)
        latest, app = self.package("latest", 200)
        working_marker(latest, app)

        for marker in (".keep", ".git", ".active"):
            with self.subTest(marker=marker):
                pin = self.root.parent / marker
                pin.touch()
                try:
                    rows = {item["path"]: item for item in self.invoke()["runs"]}
                    self.assertEqual(rows[str(older)]["status"], "protected")
                    self.assertEqual(rows[str(latest)]["status"], "working" if marker == ".keep" else "protected")
                    self.assertIn(marker, rows[str(older)]["holds"])
                    self.assertIn(marker, rows[str(latest)]["holds"])
                finally:
                    pin.unlink()

    def test_external_symlink_held_and_never_used_as_executable(self):
        run, app = self.package("run", 100)
        external = self.scratch / "other"
        external.write_bytes(b"external")
        external.chmod(0o700)
        exe = app / "Contents/MacOS" / EXECUTABLE
        exe.unlink()
        exe.symlink_to(external)
        report = self.invoke(code=1)
        self.assertEqual(report["runs"][0]["path"], str(run))
        self.assertIsNone(report["runs"][0]["copies"][0]["bundle_id"])
        self.assertEqual(external.read_bytes(), b"external")


if __name__ == "__main__":
    unittest.main()

    def test_intermediates_are_held_and_never_supply_proof(self):
        run, app = self.package("tested", 200)
        working_marker(run, app)
        extra = bundle(run / "tmp/first/archive")
        (run / "tmp/.active").touch()
        report = self.invoke("--keep-working", "1")
        self.assertEqual(report["copy_count"], 2)
        rows = {r["path"]: r for r in report["runs"]}
        self.assertEqual(rows[str(run)]["status"], "working")
        row = rows[str(extra.parent)]
        self.assertEqual(row["copies"][0]["role"], "intermediate")
        self.assertIn(".active", row["holds"])
        self.assertEqual(row["retention"], "keep")
        self.assertFalse(row["verified"])

    def test_keep_target_holds_until_enough_distinct_verified_packages(self):
        old, _ = self.package("a", 10, contents=ARM, revision="1")
        runs = [self.package(str(i), i, contents=ARM, revision=str(i)) for i in (20, 30, 40)]
        for run, app in runs:
            working_marker(run, app)
        (runs[0][0] / ".keep").touch()
        def results(n):
            return {r["path"]: r["retention"] for r in self.invoke("--keep-working", n)["runs"]}
        self.assertEqual(set(results("4").values()), {"keep"})
        one = results("1")
        self.assertEqual(one[str(old)], "review_archive")
        self.assertEqual(one[str(runs[0][0])], "keep")
        self.assertEqual(one[str(runs[1][0])], "review_proof")
        self.assertEqual(one[str(runs[2][0])], "keep")
        self.assertEqual(results("2")[str(runs[1][0])], "keep")
        (self.root / "tmp").symlink_to(self.scratch)
        partial = self.invoke("--keep-working", "1", code=1)
        self.assertEqual({r["retention"] for r in partial["runs"]}, {"keep"})
