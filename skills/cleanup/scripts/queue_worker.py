"""Advisory worker findings, never an action provider."""

import time

import multica_live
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
                "incomplete": bool(evidence["errors"]),
            }
        )
    return rows
