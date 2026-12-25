"""Advisory worker findings, never an action provider."""

import time
from pathlib import Path

import agent_cleanup
import checkout_evidence
import multica_live
import queue_git
import run_archive


def scan(profile: dict) -> list:
    if not profile.get("_multica_live"):
        return []
    roots = profile.get("_worker_roots")
    if not roots:
        raise ValueError("missing_worker_roots")
    evidence = multica_live.collect(roots, run_archive.run_tool, time.time)
    jobs = evidence.pop("jobs")
    profile.setdefault("_scan_cache", {})["worker"] = evidence
    checkouts = {} if evidence["errors"] else checkout_evidence.inspect(jobs, queue_git.WorkerGit(profile), activity)
    profile["_scan_cache"]["checkouts"] = checkouts
    profile["_scan_cache"]["volumes"] = {str(r["identity"][1]): r["filesystem_id"] for r in roots}
    rows = []
    if not jobs and evidence["errors"]:
        jobs = [{"run_id": "", "issue_id": "", "paths": [], "reasons": evidence["errors"]}]
    for job in jobs:
        reasons = job["reasons"]
        status = "keep" if reasons else "investigate"
        rows.append(
            {
                "kind": "worker-run",
                "identity": job["run_id"],
                "name": job["run_id"] or "Worker coverage",
                "group": job["issue_id"],
                "volume": ", ".join(job.get("roots", [])),
                "path": "",
                "status": "unknown" if evidence["errors"] else status,
                "reason": ", ".join(reasons) or "Check checkout dependencies and recovery",
                "bytes": 0,
                "savings": 0,
                "action": "",
                "reasons": reasons,
                "job": job,
                "revision": evidence["revision"],
                "incomplete": bool(evidence["errors"] or job.get("incomplete")),
            }
        )
    for row in checkouts.values():
        root = next(r for r in roots if Path(row["path"]).is_relative_to(r["root"]))
        rows.append(dict(_summary(row), filesystem_id=root["filesystem_id"],
                         volume_name=row["volume"], volume=root["filesystem_id"]))
    return rows


def activity(path):
    reasons = []
    try:
        cwds = agent_cleanup.process_cwds()
        if cwds is None or agent_cleanup.in_use(str(path), cwds):
            reasons.append(f"active process or unknown process visibility at {path}")
        if not run_archive.idle(path):
            reasons.append(f"open handle or incomplete handle visibility at {path}")
    except queue_git.ERRORS:
        reasons.append(f"process or handle visibility unavailable at {path}")
    return reasons


def _summary(row):
    """Keep per-file and per-object proof in the refresh cache only."""
    summary = {key: value for key, value in row.items()
               if key not in {"files", "objects", "refs", "index", "reflogs", "checkpoints", "remote_default"}}
    for key in ("reasons", "dependencies", "providers", "consumers"):
        summary[key] = row[key][:12]
        summary[key + "_count"] = len(row[key])

    def tip(value):
        missing = value.get("missing", [])
        return dict(value, missing=missing[:5], missing_count=len(missing))

    files = row["files"].values()
    status = "unknown" if row["incomplete"] else "keep" if row["reasons"] else "investigate"
    return dict(summary, kind="worker-checkout", name=Path(row["path"]).name, group=row["issue_id"],
                bytes=sum(f["bytes"] for f in files), allocated=sum(f["allocated"] for f in files),
                shared=sum(f["allocated"] for f in files if f["links"] > 1),
                savings=0, status=status, action="",
                reason=", ".join(summary["reasons"]) or "Verify independent recovery and restored archive",
                remote_default=tip(row["remote_default"]),
                checkpoints={k: tip(v) for k, v in list(row["checkpoints"].items())[:12]},
                checkpoint_count=len(row["checkpoints"]))
