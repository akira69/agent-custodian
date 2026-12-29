"""Installed CLI tests using an actual offline npm cache and synthetic package."""
import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
INSTALLER = REPO / "scripts/install_shared.py"
NPM = Path("/usr/bin/npm")
REVIEW = (
    "import runpy, sys; import agent_cleanup, queue_disk_policy, recovery; "
    "agent_cleanup.protected_paths = lambda *args, **kw: set(); "
    "queue_disk_policy.review_idle = lambda *args, **kw: True; "
    "recovery._idle = lambda *args, **kw: None; "
    "sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name='__main__')"
)


@unittest.skipUnless(sys.platform.startswith("linux") and NPM.is_file(), "Linux with system npm")
class DependencyRebuild(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.project = self.home / "secondary"
        self.project.mkdir()
        self.modules = self.project / "node_modules"
        self.cache = self.home / "offline"
        self.cache.mkdir(mode=0o700)
        self.profile = self.home / "profile.json"
        self.config = {
            "version": 1,
            "roots": [str(self.project)],
            "dependency_rebuilds": [{"path": str(self.modules), "cache": str(self.cache)}],
        }
        self.write_profile(self.config)
        self.cli = self.home / ".agents/skills/cleanup/scripts/agent_cleanup.py"
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(self.home), "XDG_STATE_HOME": str(self.home / "state"),
                    "PYTHONPATH": str(self.cli.parent), "LC_ALL": "C"}
        install = subprocess.run([sys.executable, "-B", str(INSTALLER), "--agent", "agents"],
                                 env=self.env, cwd=self.home, capture_output=True)
        self.assertEqual(install.returncode, 0, install.stderr)
        self.marker = self.home / "executed"
        self.package = {"name": "custodian-test", "version": "1.2.3",
                        "scripts": {"install": f"touch {self.marker}"}}
        fixture = io.BytesIO()
        with tarfile.open(fileobj=fixture, mode="w:gz", format=tarfile.USTAR_FORMAT) as archive:
            for name, data in (("package.json", json.dumps(self.package).encode()), ("asset.txt", b"synthetic")):
                member = tarfile.TarInfo(f"package/{name}")
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
        payload = fixture.getvalue()
        expected = hashlib.sha512(payload)
        raw = expected.hexdigest()
        self.blob = self.cache / "_cacache/content-v2/sha512" / raw[:2] / raw[2:4] / raw[4:]
        self.blob.parent.mkdir(parents=True)
        self.blob.write_bytes(payload)
        pinned = "sha512-" + base64.b64encode(expected.digest()).decode()
        manifest = {"name": "secondary", "version": "1.0.0", "scripts": self.package["scripts"],
                    "dependencies": {"custodian-test": "1.2.3"}}
        lock = {"name": "secondary", "version": "1.0.0", "lockfileVersion": 3,
                "packages": {"": {key: value for key, value in manifest.items() if key != "scripts"},
                             "node_modules/custodian-test": {
                                 "version": "1.2.3", "integrity": pinned, "hasInstallScript": True,
                                 "resolved": "https://registry.npmjs.org/custodian-test/-/custodian-test-1.2.3.tgz",
                             }}}
        self.manifest = self.project / "package.json"
        self.lock = self.project / "package-lock.json"
        self.manifest.write_text(json.dumps(manifest))
        self.lock.write_text(json.dumps(lock))
        real_install_cache = self.home / "fixture-cache"
        shutil.copytree(self.cache, real_install_cache)
        npm = subprocess.run([str(NPM), "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund",
                              "--update-notifier=false", "--cache", str(real_install_cache)],
                             cwd=self.project, env=self.env, capture_output=True, timeout=20)
        self.assertEqual(npm.returncode, 0, npm.stderr)
        self.assertEqual((self.modules / "custodian-test/asset.txt").read_bytes(), b"synthetic")
        self.assertFalse(self.marker.exists())

    def write_profile(self, config):
        self.profile.write_text(json.dumps(config))
        self.profile.chmod(0o600)

    def queue(self, operation, *args, success=True, hook=""):
        env = {**self.env, "npm_config_offline": "false", "npm_config_ignore_scripts": "false",
               "CI_JOB_TOKEN": "synthetic-do-not-inherit"}
        result = subprocess.run([sys.executable, "-B", "-c", hook + REVIEW, str(self.cli), "queue", operation,
                                 "--profile", str(self.profile), "--json", *args], env=env, cwd=self.home,
                                capture_output=True, timeout=45)
        if success:
            self.assertEqual(result.returncode, 0, (result.stderr, result.stdout))
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0, (result.stderr, result.stdout))
        return result

    def actions(self):
        scan = self.queue("scan")
        self.assertFalse(scan["partial"], scan["sources"])
        return {row["action"]: row["id"] for row in scan["items"] if row["action"]}

    def preview(self, action):
        actions = self.actions()
        self.assertIn(action, actions)
        args = ("--id", actions[action], "--action", action)
        plan = self.queue("preview", *args)
        self.assertEqual(plan["expires"] - plan["created"], 900)
        return (*args, "--approve", plan["digest"])

    def manual(self, *args, success=True, hook=""):
        result = subprocess.run([sys.executable, "-B", "-c", hook + REVIEW, str(self.cli), *args],
                                env=self.env, cwd=self.home, capture_output=True, timeout=45)
        if success:
            self.assertEqual(result.returncode, 0, (result.stderr, result.stdout))
        else:
            self.assertNotEqual(result.returncode, 0, (result.stderr, result.stdout))
        return result.stdout

    def git_project(self):
        git = ["/usr/bin/git", "-C", str(self.project), "--no-optional-locks"]
        subprocess.check_output([*git, "init", "--quiet", "--template="], env=self.env)
        (self.project / ".gitignore").write_text("node_modules/\n")
        subprocess.check_output([*git, "add", ".gitignore", "package.json", "package-lock.json"], env=self.env)
        return git

    def snapshot(self):
        return {str(path.relative_to(self.project)): path.read_bytes()
                for path in self.project.rglob("*") if path.is_file() and ".git" not in path.parts}

    def test_copied_tree_is_advisory(self):
        reference = self.home / "reference"
        shutil.copytree(self.project, reference)
        review = [{"path": str(self.modules), "reference": str(reference / "node_modules")}]
        self.write_profile({"version": 1, "roots": self.config["roots"], "dependency_reviews": review})
        self.assertEqual(self.actions(), {})
        self.write_profile(dict(self.config, dependency_reviews=review))
        self.assertEqual(set(self.actions()), {"verify-dependencies"})

    def test_existing_comparison_hold(self):
        reference = self.home / "reference"
        shutil.copytree(self.project, reference)
        (reference / "node_modules/custodian-test/asset.txt").write_text("different")
        review = [{"path": str(self.modules), "reference": str(reference / "node_modules")}]
        self.write_profile(dict(self.config, dependency_reviews=review))
        self.assertEqual(self.actions(), {})

    def test_unavailable_offline_package(self):
        self.blob.unlink()
        before = self.snapshot()
        self.queue("apply", *self.preview("verify-dependencies"), success=False)
        self.assertNotIn("quarantine", self.actions())
        self.assertEqual(self.snapshot(), before)

    def test_lifecycle_script_never_runs(self):
        (self.project / ".npmrc").write_text("ignore-scripts=false\noffline=false\n")
        before = self.snapshot()
        args = self.preview("verify-dependencies")
        self.assertEqual(self.queue("apply", *args)["confirmed_reclaimed"], 0)
        self.queue("apply", *args, success=False)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.snapshot(), before)

    def test_lock_swap(self):
        args = self.preview("verify-dependencies")
        original = self.lock.read_bytes()
        replacement = self.project / "replacement"
        replacement.write_bytes(original)
        replacement.replace(self.lock)
        self.queue("apply", *args, success=False)
        self.assertEqual(self.lock.read_bytes(), original)
        self.assertNotIn("quarantine", self.actions())

    def test_dependency_link_hold(self):
        self.queue("apply", *self.preview("verify-dependencies"))
        args = self.preview("quarantine")
        link = self.modules / "custodian-test/link"
        link.symlink_to("asset.txt")
        self.queue("apply", *args, success=False)
        self.assertNotIn("quarantine", self.actions())
        self.assertTrue(link.is_symlink())

    def test_independent_cache_stays_protected(self):
        nested_cache = {"path": str(self.home / "other/node_modules"),
                        "cache": str(self.modules / "custodian-test")}
        self.write_profile(dict(self.config, dependency_rebuilds=self.config["dependency_rebuilds"] + [nested_cache]))
        self.assertEqual(self.actions(), {})

    def test_lost_cache_holds_quarantine(self):
        self.queue("apply", *self.preview("verify-dependencies"))
        args = self.preview("quarantine")
        self.blob.unlink()
        self.queue("apply", *args, success=False)
        self.assertTrue(self.modules.is_dir())

    def test_unmatched_files_hold(self):
        extra = self.modules / "custodian-test/work-in-progress.txt"
        extra.write_text("unique local edit")
        self.queue("apply", *self.preview("verify-dependencies"), success=False)
        self.assertNotIn("quarantine", self.actions())
        self.assertEqual(extra.read_text(), "unique local edit")

    def test_late_manifest_change_holds_quarantine(self):
        hook = (
            "import recovery, sys; from pathlib import Path\n"
            "original = recovery.inventory\n"
            f"source = Path({str(self.modules)!r})\n"
            "def changed(path, **opts):\n"
            "    result = original(path, **opts)\n"
            "    if path == source and list(path.parents[1].glob('state/agent-cleanup/recovery/*/manifest.json')):\n"
            "        manifest = path.parent / 'package-lock.json'\n"
            "        data = manifest.read_bytes()\n"
            "        if not data.endswith(b'\\n'):\n"
            "            manifest.write_bytes(data + b'\\n')\n"
            "    return result\n"
            "recovery.inventory = changed\n"
        )
        self.queue("apply", *self.preview("verify-dependencies"))
        args = self.preview("quarantine")
        self.queue("apply", *args, success=False, hook=hook)
        self.assertTrue(self.modules.is_dir())
        self.assertTrue(self.lock.read_bytes().endswith(b"\n"))

    def test_tracked_dependency_holds_verification(self):
        git = self.git_project()
        subprocess.check_output([*git, "add", "-f", "--", "node_modules/custodian-test/asset.txt"], env=self.env)
        self.assertEqual(self.actions(), {})

    def test_staged_dependency_after_preview_holds_quarantine(self):
        git = self.git_project()
        self.queue("apply", *self.preview("verify-dependencies"))
        args = self.preview("quarantine")
        subprocess.check_output([*git, "add", "-f", "--", "node_modules/custodian-test/asset.txt"], env=self.env)
        status = [*git, "status", "--porcelain"]
        before_status = subprocess.check_output(status, env=self.env)
        self.queue("apply", *args, success=False)
        self.assertTrue(self.modules.is_dir())
        self.assertEqual(subprocess.check_output(status, env=self.env), before_status)

    def test_directory_enrollment_holds_dependency_quarantine(self):
        self.queue("apply", *self.preview("verify-dependencies"))
        args = self.preview("quarantine")
        share = self.home / "share"
        destination = share / "archives"
        destination.mkdir(parents=True)
        key = self.home / "archive-key"
        key.write_text("synthetic-offline-key-12345678900")
        key.chmod(0o600)
        self.write_profile(dict(self.config,
                                archive={"mount": str(share), "destination": str(destination),
                                         "export": "synthetic:/offline", "key_file": str(key)},
                                directory_archives=[{"path": str(self.project), "kind": "release"}]))
        self.assertNotIn("quarantine", self.actions())
        self.assertNotIn("verify-dependencies", self.actions())
        self.queue("apply", *args, success=False)
        self.assertTrue(self.modules.is_dir())

    def test_manual_recovery_hold_and_purge_after_unenrollment(self):
        self.queue("apply", *self.preview("verify-dependencies"))
        action = self.queue("apply", *self.preview("quarantine"))
        record = self.queue("receipt", "--receipt", action["receipt_id"])["members"][0]["recovery_id"]
        self.write_profile({"version": 1, "roots": self.config["roots"]})
        self.manual("restore", record)
        self.manual("restore", record, "--apply")
        self.assertEqual((self.modules / "custodian-test/asset.txt").read_bytes(), b"synthetic")
        future = "import time\noriginal_clock = time.time\ntime.time = lambda: original_clock() + 31*86400\n"
        self.manual("hold", record)
        held = json.loads(self.manual("purge", "--expired", "--json", hook=future))
        self.assertEqual(held["items"], [])
        self.manual("unhold", record)
        plan = json.loads(self.manual("purge", "--expired", "--json", hook=future))
        self.assertEqual([r["record"] for r in plan["items"]], [record])
        apply = ("purge", "--plan", plan["plan_id"], "1", "--apply")
        self.manual(*apply, hook=future)
        self.manual(*apply, success=False, hook=future)
        self.assertEqual((self.modules / "custodian-test/asset.txt").read_bytes(), b"synthetic")

    def test_quarantine_and_restore(self):
        git = self.git_project()
        status = [*git, "status", "--porcelain"]
        before_status = subprocess.check_output(status, env=self.env)
        before_blobs = sorted(path.relative_to(self.cache) for path in self.cache.rglob("*"))
        before = self.snapshot()
        args = self.preview("verify-dependencies")
        result = self.queue("apply", *args)
        self.assertEqual(result["confirmed_reclaimed"], 0)
        self.assertEqual(self.snapshot(), before)
        rebuild_receipt = result["receipt_id"]
        proof = self.queue("receipt", "--receipt", rebuild_receipt)["outcomes"][0]["result"]["dependency_rebuild"]
        self.assertEqual(proof["source_digest"], proof["rebuilt_digest"])
        self.assertTrue(proof["cache_digest"])
        self.assertEqual(subprocess.check_output(status, env=self.env), before_status)
        self.queue("apply", *args, success=False)
        args = self.preview("quarantine")
        result = self.queue("apply", *args)
        self.assertEqual(result["confirmed_reclaimed"], 0)
        self.assertFalse(self.modules.exists())
        receipt = self.queue("receipt", "--receipt", result["receipt_id"])
        self.assertEqual(receipt["members"][0]["dependency_rebuild_receipt"], rebuild_receipt)
        self.assertEqual(set(self.snapshot()), {".gitignore", "package.json", "package-lock.json"})
        original_profile = self.profile
        self.profile = self.home / "unrelated-profile.json"
        self.write_profile(self.config)
        self.assertNotIn("restore-output", self.actions())
        self.profile = original_profile
        self.write_profile({"version": 1, "roots": self.config["roots"]})
        self.queue("apply", *self.preview("restore-output"))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(subprocess.check_output(status, env=self.env), before_status)
        self.assertEqual(sorted(path.relative_to(self.cache) for path in self.cache.rglob("*")), before_blobs)
