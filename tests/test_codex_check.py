import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import codex_check as audit


class AuditTest(unittest.TestCase):
    def test_duplicate_and_versions(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            shared = home / "shared"
            cache = home / "plugins/cache/public/pdf"
            for folder in (shared / "local", home / "skills/.system/pdf", cache / "1.0.0/skills/pdf",
                           cache / "2.0.0/skills/pdf", cache / "latest/skills/pdf"):
                folder.mkdir(parents=True)
                (folder / "SKILL.md").write_text("---\nname: pdf\n---\n")
            data = audit.catalog({"installed": [{"pluginId": "pdf@public", "enabled": True, "version": "1.0.0"},
                                                {"pluginId": "pdf@other", "enabled": False, "version": "1.0.0"}],
                                  "available": [{"pluginId": "pdf@public", "version": "2.0.0"}]})
            report = audit.inspect(home, shared, data)
            self.assertEqual(report["issues"], [])
            self.assertEqual(report["skill_count"], 3)
            self.assertEqual(len(report["skill_name_overlaps"]["pdf"]), 3)
            self.assertFalse(report["duplicate_plugins"])
            self.assertEqual(report["plugins"][1]["comparison"], "newer_available")
            self.assertEqual(report["plugins"][1]["cached"], ["1.0.0", "2.0.0"])
            data["pdf@other"]["enabled"] = True
            self.assertIn("pdf", audit.inspect(home, shared, data)["duplicate_plugins"])
            self.assertEqual(audit.compare("release", "2.1.1"), "unknown")

    def test_broken_wrapper_never_prints_diagnostics(self):
        output = StringIO()
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"CODEX_HOME": temp}), \
                patch.object(Path, "home", return_value=Path(temp)), redirect_stdout(output), \
                patch.object(audit.run_archive, "run_tool", side_effect=FileNotFoundError("PRIVATE")):
            self.assertEqual(audit.command(), 1)
        self.assertNotIn("PRIVATE", output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["cli"], "unavailable")

    def test_older_plugin_listing_and_timeout(self):
        import subprocess
        from types import SimpleNamespace
        version = SimpleNamespace(stdout="codex-cli 0.178.0\n")
        older = subprocess.CalledProcessError(2, "codex")
        listing = SimpleNamespace(stdout='{"installed":[]}')
        for responses, expected in (([version, older, listing], 0),
                                    ([version, subprocess.TimeoutExpired("codex", 30)], 1)):
            output = StringIO()
            with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"CODEX_HOME": temp}), \
                    patch.object(Path, "home", return_value=Path(temp)), redirect_stdout(output), \
                    patch.object(audit.run_archive, "run_tool", side_effect=responses):
                self.assertEqual(audit.command(), expected)
            self.assertEqual(json.loads(output.getvalue())["cli"], "ok")

    @unittest.skipUnless(sys.version_info >= (3, 11), "standard TOML reader")
    def test_local_settings_fallback_preserves_uncertainty(self):
        import subprocess
        from types import SimpleNamespace
        version = SimpleNamespace(stdout="codex-cli 0.178.0\n")
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"CODEX_HOME": temp}), \
                patch.object(Path, "home", return_value=Path(temp)):
            home = Path(temp)
            (home / "config.toml").write_text('private="secret"\n[plugins."pdf@demo"]\nenabled=true\n')
            for d in ("skills/pdf", "plugins/cache/demo/pdf/v1/skills/pdf"):
                folder = home / d
                folder.mkdir(parents=True)
                (folder / "SKILL.md").write_text("---\nname: pdf\n---\n")
            for offline in (False, True):
                output = StringIO()
                with patch.object(audit.run_archive, "run_tool", side_effect=[
                        version, subprocess.TimeoutExpired("codex", 30)]) as run, redirect_stdout(output):
                    self.assertEqual(audit.command(offline=offline), int(not offline))
                    self.assertEqual(run.call_count, 1 if offline else 2)
                data = json.loads(output.getvalue())
                self.assertNotIn("secret", output.getvalue())
                self.assertEqual(data["catalog"], "local_config_only")
                self.assertTrue(data["plugins"][0]["configured_enabled"])
                self.assertNotIn("enabled", data["plugins"][0])
                self.assertIn("pdf", data["skill_name_overlaps"])
