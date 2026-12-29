"""Exercise the CLI report boundary including hostile findings and a standalone install."""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_agent_cleanup import SCRIPT


class OfflineReviewTests(unittest.TestCase):
    def render(self, **extra):
        import queue_html

        return queue_html.render(dict(version=1, scanned_at=123456, **extra))

    def test_old_snapshot(self):
        page = self.render(items=[])
        self.assertIn("Ranked storage review", page)
        self.assertIn("projectReview(report", page)

    def test_partial_snapshot(self):
        block = dict(version=1, rows=[{"finding_id": "a" * 20, "path": "</script><img src=x>"}], volumes=[])
        page = self.render(items=[], partial=True, storage_review=block)
        self.assertIn('id="project-volumes"', page)
        self.assertNotIn("<img src=x>", page)
        data = re.search(r'<script type="application/json" id="report">(.*?)</script>', page, re.DOTALL)
        self.assertEqual(json.loads(data[1])["storage_review"], block)

    def test_inert_data_round_trips_only_in_json_block(self):
        name = '</script><img src="//x">{{script}}&"\n\u2028\udcff'
        page = self.render(items=[{"name": name}], profile=name)
        page.encode("utf-8")
        self.assertNotIn("<img", page)
        block = re.search(r'<script type="application/json" id="report">(.*?)</script>', page, re.DOTALL)
        self.assertIsNotNone(block)
        self.assertEqual(json.loads(block[1])["items"][0]["name"], name)
        self.assertEqual(page.count("<script"), 2)
        self.assertEqual(page.count("</script>"), 2)

    def test_offline_csp_is_per_document_and_controls_are_labelled(self):
        page = self.render(items=[])
        nonce = re.search(r"script-src 'nonce-(\w+)'", page)[1]
        self.assertNotIn(nonce, self.render(items=[]))
        self.assertIn("default-src 'none'", page)
        self.assertIn(f'<script nonce="{nonce}">', page)
        self.assertIn(f'<style nonce="{nonce}">', page)
        self.assertNotRegex(page, r'<\w+ [^>]*(?:src|href|onclick)=')
        self.assertIn('role="status"', page)
        controls = re.findall(r'<(?:input|select) id="([^"]+)"', page)
        self.assertTrue(controls)
        for control in controls:
            self.assertIn(f'<label for="{control}">', page)

    def test_standalone_install_scans_to_new_private_page_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            env = dict(os.environ, HOME=tmp, USERPROFILE=tmp, APPDATA=tmp, XDG_STATE_HOME=str(home / "state"))
            installer = SCRIPT.parents[3] / "scripts/install_shared.py"

            def invoke(script, *args):
                return subprocess.run(  # noqa: S603 - private fixture CLI, no shell
                    [sys.executable, "-B", script, *args], cwd=tmp, env=env, capture_output=True, check=False
                )

            invoke(installer, "--agent", "agents").check_returncode()
            cli = home / ".agents/skills/cleanup/scripts/agent_cleanup.py"
            profile, target = home / "profile.json", home / "review.html"
            profile.write_text('{"version":1}')
            profile.chmod(0o600)
            cmd = [cli, "queue", "scan", "--profile", profile, "--html", target, "--json"]
            result = invoke(*cmd)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(json.loads(result.stdout)["partial"])
            content = target.read_bytes()
            self.assertIn(b"Cleanup review", content)
            icon = (SCRIPT.parents[3] / "vscode/icon.png").read_bytes()
            self.assertIn(b"data:image/png;base64," + base64.b64encode(icon), content)
            self.assertIn(b"img-src data:;", content)
            if os.name == "posix":
                self.assertEqual(target.stat().st_mode & 0o077, 0)
            self.assertNotEqual(invoke(*cmd).returncode, 0)
            self.assertEqual(target.read_bytes(), content)
