"""Publish a self-contained, unprivileged snapshot in the VS Code dashboard shell."""
import base64
import json
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path


def _asset(name):
    return Path(__file__).with_name(name).read_text(encoding="utf-8")


def render(report):
    # Keep JSON out of both executable script and interpolated HTML. Escaping '<'
    # prevents closing the data block even for invalid UTF-8 path components.
    data = json.dumps(report, ensure_ascii=True, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    fields = {
        "logo": base64.b64encode(Path(__file__).with_name("icon.png").read_bytes()).decode("ascii"),
        "nonce": secrets.token_hex(16),
        "title": "Cleanup review",
        "timestamp": datetime.fromtimestamp(report["scanned_at"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "styles": _asset("queue.css"),
        "body": _asset("queue.html") + f'<script type="application/json" id="report">{data}</script>',
        "script": _asset("queue.js"),
    }
    return re.sub(r"{{(\w+)}}", lambda match: fields[match[1]], _asset("dashboard.html"))
