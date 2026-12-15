"""Manual, aggregate-only reports. Never follow locations from history."""
import datetime as dt
import json
import os
import tempfile
from collections.abc import Iterable

import diagnostics
import recovery
import run_archive


def build_report(rows: list, records: Iterable[dict]) -> dict:
    """Use effective deadlines from recovery.iter_records, without inspecting payloads."""
    now = dt.datetime.now(dt.timezone.utc)
    expired = holds = failed = 0
    incomplete = any(row["status"] == "incomplete" for row in rows)
    for record in records:
        state = record["state"]
        if state == "unavailable":
            incomplete = True
        if state == "needs-review" and record.get("destination"):
            failed += 1
        if record.get("hold") is True:
            holds += 1
        if record.get("kind") in recovery.FILE_KINDS and state in ("quarantined", "restored"):
            try:
                deadline = dt.datetime.fromisoformat(record["expires"])
                if type(record.get("hold")) is not bool:
                    raise ValueError("Missing hold status")
                expired += int(not record["hold"] and deadline <= now)
            except (KeyError, TypeError, ValueError):
                incomplete = True
    return {
        "at": now.isoformat(), "incomplete": incomplete,
        "logical_bytes": sum(row["size"] or 0 for row in rows),
        "protected_bytes": sum(row["size"] or 0 for row in rows if row["status"] == "protected"),
        "checkpoints": sum(row.get("count") or 0 for row in rows if row["kind"] == "codex-checkpoints"),
        "holds": holds, "expired_candidates": expired, "failed_restores": failed,
        "shares_checked": 0, "offline_shares": 0,
    }


def _publish(target, text):
    # Publish a complete file exclusively, even if another process wins the name.
    run_archive.check_windows_path(target.parent)
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        with tempfile.NamedTemporaryFile(dir=staging, mode="w", encoding="utf-8", delete=False) as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(stream.name, target)


def _report_records(root):
    try:
        yield from recovery.iter_records(root)
    except (OSError, RuntimeError, ValueError, TypeError, OverflowError):
        yield {"state": "unavailable"}


def command(opts, state):
    try:
        rows = diagnostics.diagnose(opts) if opts.root else []
    except (OSError, RuntimeError, ValueError):
        rows = [{"kind": "storage", "status": "incomplete", "size": None}]
    report = build_report(rows, _report_records(state / "recovery"))
    for share in opts.share:
        report["shares_checked"] += 1
        try:
            folder = share.resolve(strict=True)
            if not folder.is_dir():
                raise ValueError("Missing folder")
            run_archive.volume(folder)
        except (OSError, RuntimeError, ValueError):
            report["offline_shares"] += 1
            report["incomplete"] = True
    text = json.dumps(report) + "\n"
    if opts.output:
        _publish(opts.output, text)
    else:
        print(text, end="")
    return 0
