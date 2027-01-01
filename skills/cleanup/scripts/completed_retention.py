"""Advisory retention policy for confirmed, independently measured work."""
import math
from collections import defaultdict
from datetime import datetime, timedelta

DAY = 86400


def positive(value):
    count = int(value)
    if count <= 0:
        raise ValueError("Expected a positive integer")
    return count


def options(parser):
    parser.add_argument("--keep-completed", type=positive, metavar="N",
                        help="preview keeping at least N completed runs of each work type")
    parser.add_argument("--min-completed-days", type=positive, metavar="D",
                        help="require at least D elapsed days before archive review")


def policy(opts):
    keep = getattr(opts, "keep_completed", None)
    days = getattr(opts, "min_completed_days", None)
    if (keep is None) != (days is None):
        raise ValueError("--keep-completed and --min-completed-days must be supplied together")
    return keep, days


def _timestamp(value, now):
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
            if parsed.utcoffset() != timedelta(0):
                return None
            value = parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            return None
    return value if type(value) in (int, float) and 0 < value <= now and math.isfinite(value) else None


def retention(rows, keep_completed, min_days, now):
    if keep_completed is None and min_days is None:
        return []
    if any(type(n) is not int or n <= 0 for n in (keep_completed, min_days)):
        raise ValueError("Retention requires paired positive limits")
    groups = defaultdict(dict)
    observed = []
    for row in rows:
        stamp = _timestamp(row.get("completed_at"), now) if row.get("completion") is True else None
        key = tuple(row.get(field) for field in ("workspace", "project_id", "issue_id", "work_type"))
        reasons = set(row.get("holds", ()))
        if row.get("confidence") != "confirmed" or not all(isinstance(k, str) and k for k in key):
            reasons.add("ownership_or_work_type_unverified")
        elif stamp is not None:
            run = row.get("run_id") or row["path"]
            groups[key][run] = max(stamp, groups[key].get(run, 0))
        if stamp is None:
            reasons.add("completion_time_unverified")
        observed.append((row, key, stamp, reasons))

    boundaries = {}
    for key, runs in groups.items():
        stamps = sorted(runs.values(), reverse=True)
        boundaries[key] = stamps[min(keep_completed, len(stamps)) - 1]
    result = []
    for row, key, stamp, holds in observed:
        reasons = holds - {"worker_owned"}
        state = "hold"
        if not reasons:
            if groups[key][row.get("run_id") or row["path"]] >= boundaries[key]:
                state, reasons = "keep", {"newest_completed"}
            elif now - stamp < min_days * DAY:
                state, reasons = "keep", {"minimum_age"}
            else:
                proof = row.get("restore_coverage") or {}
                if proof.get("independent") is True and proof.get("state") == "verified_restore":
                    state, reasons = "review", {"older_completed"}
                else:
                    state, reasons = "hold", {"independent_recovery_unverified", "archive_review"}
        result.append({"path": row.get("path", ""), "filesystem_id": row.get("volume", ""),
                       "state": state, "reasons": sorted(reasons | holds), "completed_at": stamp,
                       "allocated_bytes": row.get("unique_allocated_bytes")})
    return result


def held_bytes(rows):
    """Attribute each exclusive allocation once, using a stable primary reason."""
    totals = defaultdict(int)
    seen = set()
    for row in rows:
        key = row["filesystem_id"], row["path"]
        size = row["allocated_bytes"]
        if row["state"] == "hold" and type(size) is int and size >= 0 and key not in seen:
            reason = next((r for r in row["reasons"] if r != "archive_review"), "archive_review")
            totals[reason] += size
            seen.add(key)
    return dict(totals)


def augment(report, opts):
    keep, days = policy(opts)
    if keep is None:
        return
    rows = report.get("ticket_review", {}).get("rows", [])
    if report.get("partial"):
        rows = [dict(row, holds=[*row.get("holds", ()), "incomplete_coverage"]) for row in rows]
    preview = retention(rows, keep, days, report["scanned_at"])
    report["completed_retention"] = preview
    report["completed_retention_held_bytes"] = held_bytes(preview)
