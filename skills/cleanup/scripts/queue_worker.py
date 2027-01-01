"""Advisory worker findings, never an action provider."""

import os
import time
from collections import defaultdict
from pathlib import Path

import agent_cleanup
import checkout_evidence
import multica_live
import queue_git
import run_archive
import ticket_review
import worker_release
import worker_review
import worker_roots

RELEASE_HOLD = "Multica has no independent current owner release bound to this run and checkout identity"


def correlate(graphs, jobs, retired, activity):
    """Hold worker associations until a verified retirement producer exists.

    Worker histories and serialized claims cannot establish the former
    checkout's identity, even if its path and run happen to agree. Preserve
    the review boundary for a future producer that can authenticate a receipt.
    """
    result = {}
    for graph in graphs:
        reasons = ["missing_trusted_retirement"]
        try:
            clear = callable(activity) and activity(graph["checkout"]) == []
        except (OSError, ValueError):
            clear = False
        if not clear:
            reasons.append("activity_unverified_or_present")
        result[graph["id"]] = {
            "run_id": "",
            "reason_codes": reasons,
            "next_check": "Keep worker-linked graphs until a trusted retirement record proves the exact checkout identity.",
        }
    return result


def require_release(action, row, job, worker, release_provider, now):
    """Require complete service evidence for actions. A signed review alone cannot pass this gate."""
    if (action not in {"archive-checkout", "restore-checkout", "retire-checkout"}
            or not callable(release_provider) or worker.get("errors") != [] or not worker.get("revision")
            or job.get("reasons") != [] or job.get("incomplete") or row.get("incomplete")
            or row.get("reasons") != [] or not row.get("identity") or not row.get("proof_id")
            or any(not row.get(k) or row[k] != job.get(k) for k in ("run_id", "issue_id", "project_id"))
            or not any(p["path"] == row["path"] for p in job.get("paths", []))):
        raise ValueError(RELEASE_HOLD)
    expected = {"action": action, "run_id": row["run_id"], "identity": row["identity"],
                    "proof_id": row["proof_id"], "revision": worker["revision"]}
    release = release_provider(**expected)
    if (not isinstance(release, dict) or release.get("released") is not True
            or any(release.get(k) != v for k, v in expected.items())
            or type(release.get("issued")) not in (int, float) or type(release.get("expires")) not in (int, float)
            or not release["issued"] <= now < release["expires"] <= release["issued"] + 900):
        raise ValueError(RELEASE_HOLD)


def scan(profile: dict) -> list:
    if not profile.get("_multica_live") or "multica_connection" not in profile:
        return _scan(profile, run_archive.run_tool)
    import multica_setup
    pin = profile["multica_connection"]
    client = multica_setup.checked(run_archive.run_tool, pin)
    if not profile.get("_worker_roots"):
        raise ValueError("Connection only. Set up worker folders on the selected Linux host for a live scan.")
    # Only publish findings once the same owner and runtime are still online.
    cache = profile.setdefault("_scan_cache", {})
    for key in ("worker", "checkouts", "volumes", "ticket_snapshot", "ticket_folders"):
        cache.pop(key, None)
    pending = {}
    rows = _scan(dict(profile, _scan_cache=pending), client)
    multica_setup.checked(run_archive.run_tool, pin)
    cache.update(pending)
    if "_review_cache" in profile:
        profile["_review_cache"].update({k: pending[k] for k in ("ticket_snapshot", "ticket_folders")})
    return rows


def _scan(profile, client):
    if not profile.get("_multica_live"):
        return []
    roots = profile.get("_worker_roots")
    if not roots:
        raise ValueError("missing_worker_roots")
    scope = {}
    layout = profile.get("worker_scratch_layout") == "issue-prefix-v1"
    if profile.get("_confirmations") or (layout and (profile.get("_release_request") or "worker_release" in profile)):
        scope["confirmations"] = profile["worker_reviews"]
        if layout:
            scope["issue_scratch"] = True
    evidence = multica_live.collect(roots, client, time.time, **scope)
    jobs = evidence.pop("jobs")
    profile.setdefault("_scan_cache", {})["worker"] = evidence
    checkouts = {} if evidence["errors"] or profile.get("worker_reviews") else checkout_evidence.inspect(jobs, queue_git.WorkerGit(profile), activity)
    if checkouts and "archive" in profile:
        import queue_archive

        queue_archive.checkout_proofs(profile, checkouts)
    profile["_scan_cache"]["checkouts"] = checkouts
    profile["_scan_cache"]["volumes"] = {str(r["identity"][1]): r["filesystem_id"] for r in roots}
    if "_review_cache" in profile:
        usage = profile["_scan_cache"]["worker_usage"] = {}
        for root in roots:
            try:
                stats = os.fstatvfs(root["fd"])
                usage[str(root["identity"][1])] = {
                    "free": stats.f_bavail * stats.f_frsize, "capacity": stats.f_blocks * stats.f_frsize,
                    "fsid": getattr(stats, "f_fsid", None)}
            except (OSError, KeyError, AttributeError):
                continue
    if profile.get("worker_reviews"):
        rows = list(worker_review.nominated(profile, jobs, evidence, activity, time.time))
        # Long comparisons can outlast the scheduler observation. Re-read
        # after hashing and discard the entire comparison on lifecycle drift.
        if any(r["comparison"]["matches"] for r in rows):
            final = multica_live.collect(roots, client, time.time, **scope)
            if scope:
                evidence["summary"] = final["summary"]
                evidence["coverage"] = sorted(set(evidence["coverage"]) | set(final["coverage"]))
                evidence["errors"] = sorted(set(evidence["errors"]) | set(final["errors"]))
            evidence["captured_at"] = final["captured_at"]
            expired = final["captured_at"] - evidence["started_at"] > multica_live.MAX_CAPTURE_SECONDS
            if (final["revision"] != evidence["revision"] or expired
                    or (scope and set(final["coverage"]) - {"incomplete_issue_fields"})):
                reason = "stale_evidence" if expired else "changed_roster"
                for field in ("coverage", "errors"):
                    evidence[field] = sorted(set(evidence[field]) | {reason})
                for job in jobs:
                    job["reasons"] = sorted(set(job["reasons"]) | {reason})
                rows = list(worker_review.nominated(profile, jobs, evidence, activity, time.time))
        release = evidence["release"] = worker_release.assess(profile, rows, evidence, time.time, client, activity)
        for row in rows:
            row["comparison"]["release"] = release["state"]
            decisions = {
                "verified": "Worker owner release verified at scan. Independent recovery and removal approval still required",
                "reviewed": "Agent replies and reconstruction verified. Review the batch with the runtime owner",
                "confirmed": "Worker release confirmed. Separate removal approval and dependency checks required",
            }
            if release["state"] in decisions:
                decision = decisions[release["state"]]
                row["reasons"][1] = decision
                row["reason"] = f'{row["name"]} · {row["comparison"]["state"]}. {decision}'
        evidence["summary"].update(nominated=len(rows), matching=sum(r["comparison"]["matches"] for r in rows),
                                   shallow=sum(r["comparison"]["shallow"] for r in rows))
        profile["_scan_cache"].update(ticket_observations(profile, roots, jobs, evidence, checkouts))
        return rows
    profile["_scan_cache"].update(ticket_observations(profile, roots, jobs, evidence, checkouts))
    if evidence["errors"] and len(jobs) > 64:
        groups = list(worker_review.groups(jobs))
        if groups:
            return groups
        jobs = []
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


def ticket_observations(profile, roots, jobs, evidence, checkouts):
    """Reuse already pinned observations. No additional service requests."""
    pin = profile.get("multica_connection", {})
    workspace, runtime = pin.get("workspace_id"), pin.get("runtime_id")
    host = roots[0].get("host") if roots else None
    runs, receipts, folders, owners = [], [], {}, defaultdict(set)
    foreign_paths = set()
    folders_by_path = {r["path"]: r for r in checkouts.values()}
    for job in jobs:
        if not workspace or job.get("workspace_id") != workspace or not host:
            continue
        paths = [p["path"] for p in job["paths"]]
        if not runtime or job.get("runtime_id") != runtime:
            foreign_paths.update(paths)
            continue
        runs.append({
            **{k: job.get(k) for k in ("run_id", "issue_id", "project_id", "issue", "status",
                                       "issue_state", "completed_at")},
            "workspace": workspace, "host": host, "paths": paths, "holds": job["reasons"],
            "incomplete": job.get("incomplete", False),
        })
        for binding in job["paths"]:
            path = binding["path"]
            info = folders_by_path.get(path, {})
            owners[path].add(job["run_id"])
            match = next((m for part in reversed(Path(path).parts) if (m := ticket_review.TICKET.match(part))), None)
            folder = folders.setdefault(path, {
                "path": path, "volume": binding["filesystem_id"], "workspace": workspace, "host": host,
                "holds": {"worker_owned"}, "issue_hint": match[1].upper() if match else None,
                "work_type": "checkout" if info else "worker_scratch",
            })
            if (info.get("archive", {}).get("verified") is True
                    and all(job.get(k) and info.get(k) == job[k] for k in ("run_id", "project_id", "issue_id"))):
                folder["identity"] = binding["identity"]
                receipts.append(dict(
                    runs[-1], trusted=True, path=path, identity=binding["identity"],
                    observed_at=evidence.get("captured_at"),
                ))
            if info.get("reasons"):
                folder["holds"].add("checkout_dependencies_or_local_changes")
            if info.get("incomplete"):
                folder["holds"].add("incomplete_checkout")
    for path, ids in owners.items():
        if path in foreign_paths:
            folders[path]["holds"].add("other_runtime_path")
        if len(ids) == 1:
            folders[path]["run_id"] = next(iter(ids))
        else:
            folders[path]["holds"].add("multiple_bound_runs")
    return {
        "ticket_snapshot": {"runs": runs, "receipts": receipts, "observations": {
            "available": bool(workspace and runtime and host and evidence.get("revision")),
            "complete": not evidence["errors"], "observed_at": evidence.get("captured_at"),
        }},
        "ticket_folders": folders,
    }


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
                release_hold=RELEASE_HOLD, reason=", ".join([*summary["reasons"], RELEASE_HOLD]),
                remote_default=tip(row["remote_default"]),
                checkpoints={k: tip(v) for k, v in list(row["checkpoints"].items())[:12]},
                checkpoint_count=len(row["checkpoints"]))


def archive_source(profile, identity):
    """Require a current full scan, including the still-open worker root pin."""
    cache = profile["_scan_cache"]
    worker = cache["worker"]
    row = cache["checkouts"][identity]
    if (not profile.get("_multica_live") or worker["errors"] or not worker["revision"]
            or row["identity"] != identity or row["incomplete"] or not row["local"]["independent"]
            or row["providers"] or row["consumers"] or row["dependencies"]):
        raise ValueError("Incomplete checkout, unsupported link or live dependency")
    # Custom refs and missing remote commits are exactly what the archive must
    # preserve. All operational holds and unknown evidence remain blocking.
    if any(not reason.startswith(("custom ref ", "default branch ", "dangling object ", "stash ",
                                  "unstaged ", "staged ", "untracked ", "ignored "))
           for reason in row["reasons"]):
        raise ValueError("Checkout is held")
    path = Path(row["path"])
    roots = [root for root in profile["_worker_roots"] if Path(root["root"]) in path.parents]
    if len(roots) != 1:
        raise ValueError("Unpinned checkout")
    root = roots[0]
    current = os.open(root["root"], os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        st = os.fstat(current)
        observed = (worker_roots.LinuxProbe().mount_id(current), st.st_dev, st.st_ino)
        if observed != tuple(root["identity"]) or not os.path.samestat(st, os.fstat(root["fd"])):
            raise ValueError("Changed worker root")
        with checkout_evidence._directory(root, path) as fd:
            if not os.path.samestat(os.fstat(fd), path.lstat()) or activity(path):
                raise ValueError("Changed or active checkout")
    finally:
        os.close(current)
    return row, root
