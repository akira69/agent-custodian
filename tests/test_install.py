import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class InstallTest(unittest.TestCase):
    def test_installed_history_and_diagnostics_from_outside_checkout(self):
        self.assertEqual(self.install("--agent", "agents").returncode, 0)
        cli = self.home / ".agents/skills/cleanup/scripts/agent_cleanup.py"
        version = subprocess.check_output([sys.executable, "-B", str(cli), "--version"], env=self.env,
                                          cwd=self.home, text=True).strip()
        self.assertIn(f'version: "{version}"', (cli.parents[1] / "SKILL.md").read_text(encoding="utf-8"))
        empty = self.home / "empty"
        empty.mkdir()
        for args in (["history"], ["diagnose", "--root", str(empty)], ["report"]):
            result = subprocess.run([sys.executable, "-B", str(cli), *args, "--json"],
                                    cwd=empty, env=self.env, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b'"holds": 0' if args == ["report"] else b'"items": []', result.stdout)
        self.assertFalse((self.home / "state").exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux mount identity")
    def test_installed_directory_evidence(self):
        self.assertEqual(self.install("--agent", "agents").returncode, 0)
        scripts = self.home / ".agents/skills/cleanup/scripts"
        fixture = self.home / "fixture"
        fixture.mkdir()
        (fixture / "release.txt").write_text("example")
        command = ("import directory_evidence as tree; import directory_verify as proof; "
                   "from pathlib import Path; root = Path.cwd(); "
                   "snapshot = tree.inventory(root); assert not snapshot['holds'], snapshot; "
                   "result = proof.inspect_source(root, snapshot, {'kind': 'release'}); "
                   "assert not result['holds'], result")
        result = subprocess.run([sys.executable, "-B", "-c", command], cwd=fixture,
                                env=dict(self.env, PYTHONPATH=str(scripts)), capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux mount and file identities")
    def test_installed_directory_cli_recovers_both_modes_with_original_absent(self):
        self.assertEqual(self.install("--agent", "agents").returncode, 0)
        scripts = self.home / ".agents/skills/cleanup/scripts"
        cli = scripts / "agent_cleanup.py"
        source, mount, private = (self.home / name for name in ("release", "share", "private"))
        for folder in (source, mount, private):
            folder.mkdir(mode=0o700)
        target = mount / "nas"
        target.mkdir(mode=0o700)
        export = "fixture:/installed"
        (source / "file").write_text("installed fixture")
        (source / "link").symlink_to(source / "file")
        key = self.home / "key"
        key.write_text(os.urandom(32).hex())
        key.chmod(0o600)
        profile = self.home / "profile.json"
        profile.write_text(json.dumps({
            "version": 1,
            "archive": {"mount": str(mount), "destination": str(target), "export": export, "key_file": str(key)},
            "directory_archives": [{"path": str(source), "kind": "release"}],
        }))
        profile.chmod(0o600)
        command = (
            "import runpy, sys; import directory_evidence, queue_archive; "
            "directory_evidence.review_idle = lambda *args, **kw: True; "
            "mount, export = sys.argv.pop(1), sys.argv.pop(1); "
            "queue_archive._share = lambda *args: [101, '/', mount, 'nfs4', export]; "
            "sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name='__main__')"
        )

        def queue(operation, *args):
            result = subprocess.run([sys.executable, "-B", "-c", command, str(mount), export, str(cli),
                                     "queue", operation, "--profile", str(profile), "--json", *args],
                                    cwd=self.home, env=dict(self.env, PYTHONPATH=str(scripts)),
                                    capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, (result.stderr, result.stdout))
            return json.loads(result.stdout)

        def apply(action, *opts):
            (row,) = [r for r in queue("scan")["items"] if r["action"] == action]
            args = ["--id", row["id"], "--action", action]
            preview = queue("preview", *args, *opts)
            self.assertEqual(preview["expires"] - preview["created"], 900)
            result = queue("apply", *args, "--approve", preview["digest"])
            self.assertEqual(result["confirmed_reclaimed"], 0)
            return preview

        apply("archive-directory")
        source.rename(self.home / "offline")
        exact, portable = private / "exact", private / "portable"
        plan = apply("restore-directory", "--destination", str(exact))
        self.assertEqual(plan["items"][0]["restore_mode"], "exact")
        self.assertEqual(os.readlink(exact / "link"), str(source / "file"))
        plan = apply("restore-directory", "--destination", str(portable), "--portable")
        self.assertEqual(plan["items"][0]["restore_mode"], "portable")
        self.assertEqual((portable / "link").read_text(), "installed fixture")
        self.assertFalse(source.exists())

    def test_installed_space_scan_has_advisory_projection(self):
        self.assertEqual(self.install("--agent", "agents").returncode, 0)
        cli = self.home / ".agents/skills/cleanup/scripts/agent_cleanup.py"
        fixture = self.home / "fixture"
        fixture.mkdir()
        (fixture / "asset").write_text("example")
        result = subprocess.check_output(
            [sys.executable, "-B", str(cli), "queue", "space", "--root", str(fixture), "--json"],
            env=self.env, cwd=self.home,
        )
        self.assertEqual(json.loads(result).get("storage_review", {}).get("version"), 1)

    def test_installed_monitor_uses_private_profile_and_no_queue_state(self):
        self.assertEqual(self.install("--agent", "agents").returncode, 0)
        cli = self.home / ".agents/skills/cleanup/scripts/agent_cleanup.py"
        directory = self.home / "fixture"
        directory.mkdir()
        (directory / "asset").write_text("example")
        profile = self.home / "monitor.json"
        profile.write_text(json.dumps({"version": 1, "roots": [str(directory)],
                                       "monitor": {"min_free_bytes": {str(directory): 0}}}))
        profile.chmod(0o600)
        result = subprocess.run([sys.executable, "-B", str(cli), "queue", "monitor", "--profile", str(profile), "--json"],
                                env=self.env, cwd=self.home, capture_output=True, check=False)
        report = json.loads(result.stdout)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        self.assertEqual(report["monitor"]["version"], 1)
        self.assertEqual(report["status"], "healthy" if result.returncode == 0 else "incomplete")
        self.assertFalse((self.home / "state/agent-cleanup/queue").exists())

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "local Mac and Linux filesystem probes")
    def test_installed_prebuild_uses_only_explicit_local_scope(self):
        self.assertEqual(self.install("--agent", "agents").returncode, 0)
        cli = self.home / ".agents/skills/cleanup/scripts/agent_cleanup.py"
        effort = self.home.resolve() / "mac-arm64-review"
        effort.mkdir()
        result = subprocess.run([sys.executable, "-B", str(cli), "queue", "prebuild",
                                 "--root", str(effort), "--executable", "ExampleRunner", "--json"],
                                cwd=self.home, env=self.env, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["copy_count"], 0)
        self.assertFalse((self.home / "state").exists())

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.env = dict(os.environ, HOME=temp.name, USERPROFILE=temp.name, CODEX_HOME="", COPILOT_HOME="",
                        CLAUDE_CONFIG_DIR="", XDG_CONFIG_HOME="", APPDATA=temp.name,
                        XDG_STATE_HOME=str(self.home / "state"))

    def install(self, *args):
        script = Path(__file__).resolve().parents[1] / "scripts/install_shared.py"
        return subprocess.run([sys.executable, str(script), *args], env=self.env, capture_output=True, check=False)

    def test_single_agent_install_without_other_client(self):
        for agent in ("copilot", "codex", "claude", "cursor", "gemini", "opencode", "agents"):
            with self.subTest(agent=agent):
                home = self.home / agent
                self.env.update(HOME=str(home), USERPROFILE=str(home))
                result = self.install("--agent", agent)
                self.assertEqual(result.returncode, 0, result.stderr)
                folder = ".config/opencode" if agent == "opencode" else "." + agent
                self.assertEqual(list(home.iterdir()), [home / folder.split("/")[0]])
                skill = home / folder / "skills/cleanup"
                for name in ("SKILL.md", "scripts/agent_cleanup.py", "scripts/run_archive.py",
                             "scripts/recovery.py", "scripts/diagnostics.py", "scripts/inventory.py", "scripts/multica_inventory.py",
                             "scripts/reporting.py", "scripts/review.py", "scripts/dependency_rebuild.py",
                             "scripts/build_retention.py", "scripts/storage_trends.py", "scripts/scheduled_review.py",
                             "scripts/queue_pressure.py", "scripts/mac_prebuild.py", "scripts/mac_prebuild_fs.py",
                             "scripts/nas_copy.py", "scripts/codex_check.py"):
                    self.assertTrue((skill / name).is_file())
                self.assertIn(b"0 updated", self.install("--agent", agent).stdout)
                (skill / "SKILL.md").write_text("custom")
                self.assertNotEqual(self.install("--agent", agent).returncode, 0)
                self.assertEqual((skill / "SKILL.md").read_text(), "custom")

    def test_copy_or_receipt_failure_preserves_previous_installation(self):
        installer = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/install_shared.py"))
        root = self.home / "skills/cleanup"
        (root / "scripts").mkdir(parents=True)
        old = {}
        for name in installer["FILES"][:2]:
            (root / name).write_text("previous")
            old[name] = installer["digest"](root / name)
        record = root.parent / ".cleanup-install.json"
        record.write_text(json.dumps(old))
        wanted = {n: installer["digest"](installer["SOURCE"] / n) for n in installer["FILES"]}
        plan = installer["prepare"](root, wanted)
        replace, copy = Path.replace, installer["shutil"].copy2

        def fail_second(src, dest):
            if src == installer["SOURCE"] / installer["FILES"][1]:
                raise OSError("copy failed")
            return copy(src, dest)

        def fail_record(src, dest):
            if dest == record:
                raise OSError("receipt failed")
            return replace(src, dest)

        for failure in (patch.object(installer["shutil"], "copy2", fail_second),
                        patch.object(Path, "replace", fail_record)):
            with failure, self.assertRaises(OSError):
                installer["update_files"](*plan, wanted)
            self.assertEqual(json.loads(record.read_text()), old)
            self.assertEqual({n: installer["digest"](root / n) for n in wanted if (root / n).exists()}, old)

    def test_some_all_and_automatic(self):
        result = self.install("--agent", "claude", "--agent", "gemini", "--agent", "copilot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({d.name for d in self.home.iterdir()}, {".claude", ".gemini", ".copilot"})
        self.assertEqual(self.install().stdout.count(b"0 updated"), 3)
        self.assertEqual(self.install("--agent", "all").returncode, 0)
        for folder in (".claude", ".gemini", ".copilot", ".codex", ".cursor", ".config/opencode"):
            self.assertTrue((self.home / folder / "skills/cleanup/SKILL.md").is_file())
        self.assertFalse((self.home / ".agents").exists())

    def test_custom_claude_home(self):
        self.env["CLAUDE_CONFIG_DIR"] = str(self.home / "claude-profile")
        self.assertEqual(self.install("--agent", "claude").returncode, 0)
        self.assertTrue((self.home / "claude-profile/skills/cleanup/SKILL.md").exists())
        self.assertFalse((self.home / ".claude").exists())

    def test_detect_one_then_both(self):
        self.assertNotEqual(self.install().returncode, 0)
        self.assertFalse(list(self.home.iterdir()))
        for agent in ("copilot", "codex"):
            root = self.home / ("." + agent)
            root.mkdir()
            self.assertEqual(self.install().returncode, 0)
            self.assertTrue((root / "skills/cleanup/SKILL.md").exists())

    def test_both_and_custom_homes(self):
        self.env.update(CODEX_HOME=str(self.home / "cx"), COPILOT_HOME=str(self.home / "cp"))
        result = self.install("--agent", "both")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({d.name for d in self.home.iterdir()}, {"cx", "cp"})
        for root in ("cx", "cp"):
            self.assertTrue((self.home / root / "skills/cleanup/SKILL.md").is_file())
        self.assertEqual(self.install("--agent", "both").returncode, 0)

    def test_both_preflights_customizations(self):
        copilot = self.home / ".copilot/skills/cleanup"
        copilot.mkdir(parents=True)
        (copilot / "SKILL.md").write_text("custom")
        self.assertNotEqual(self.install("--agent", "both").returncode, 0)
        self.assertFalse((self.home / ".codex").exists())
        self.assertEqual((copilot / "SKILL.md").read_text(), "custom")
        self.assertNotEqual(self.install("--unlink").returncode, 0)

    @unittest.skipIf(os.name == "nt", "shared symlink is POSIX-only")
    def test_install_update_conflicts_and_rollback(self):
        link = self.home / ".copilot/skills/cleanup"
        source = self.home / ".codex/skills/cleanup/SKILL.md"
        self.assertEqual(self.install("--agent", "both").returncode, 0)
        self.assertTrue((link / "SKILL.md").samefile(source))
        self.assertIn(b"0 updated", self.install().stdout)
        source.write_text("custom")
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.install("--unlink").returncode, 0)
        self.assertFalse(link.is_symlink())
        self.assertEqual(source.read_text(), "custom")
        link.mkdir()
        self.assertNotEqual(self.install().returncode, 0)
        self.assertTrue(link.is_dir())
