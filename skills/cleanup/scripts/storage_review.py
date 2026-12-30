"""Project-by-filesystem projection of an existing scan. Never opens paths."""
from pathlib import Path


def _project(path, projects):
    if path:
        path = Path(path)
        for roots in (projects.get("repositories", ()), projects.get("roots", ())):
            for ancestor in (path, *path.parents):
                if ancestor in roots:
                    return str(ancestor)
    return ""


def _projects(profile):
    return {
        "repositories": set(map(Path, profile.get("repositories", ()))),
        "roots": {
            Path(path)
            for key in ("roots", "generated_roots", "task_roots")
            for path in profile.get(key, ())
        } | {Path(spec["path"]) for spec in profile.get("worker_roots", ())},
    }


def _row(item, measured, projects, partial, evidence):
    if evidence.get("finding_kind", item["kind"]) != item["kind"]:
        evidence = {}
    path = item["path"]
    volume = measured.get("filesystem_id", item.get("filesystem_id", item["volume"]))
    holds = list(measured.get("holds", ()))
    reasons = []
    gaps = list(measured.get("missing", ()))
    category = evidence.get("category", item["kind"])
    holds.extend(evidence.get("holds", ()))
    gaps.extend(evidence.get("gaps", ()))
    unknown_sharing = measured.get("sharing_unknown", False)
    incomplete = partial or measured.get("partial") or item["status"] == "unknown"
    if incomplete:
        reasons.append("incomplete_scan")
        gaps.append("Refresh incomplete evidence")
    retention = item.get("build_retention", {})
    if retention.get("decision") == "protect":
        reasons.extend(retention["reasons"])
        holds.append("Build retention: " + ", ".join(retention["reasons"]))
    if item["status"] == "keep" or holds or item.get("deferred_until"):
        reasons.append("existing_hold")
        if not holds:
            holds.append(item.get("reason", "Held finding"))
    if unknown_sharing:
        reasons.append("unknown_sharing")
        gaps.append("Shared allocation is unknown")
    exclusions = measured.get("exclusions", ())
    if item["kind"] == "duplicate":
        reasons.append("duplicate_content")
        if not volume and len(measured.get("filesystems", ())) > 1:
            reasons.append("cross_filesystem_duplicate")
    if exclusions:
        gaps.extend(exclusions)
    disposition = "investigate"
    if incomplete or holds:
        disposition = "hold"
    elif item.get("action") and item["status"] == "ready":
        disposition = "ready"
    elif evidence.get("rebuildable"):
        disposition = "rebuildable"
        reasons.append("matching_rebuild_evidence")
    elif item.get("archive_eligible") or item["kind"] in {"generated", "legacy", "older-package"}:
        disposition = "archive_first"
        reasons.append("independent_recovery_required")
    if not reasons:
        reasons.append("review_evidence")
    allocated = measured.get("allocated", 0)
    shared = measured.get("shared", 0)
    estimated = None if incomplete or unknown_sharing else 0
    if estimated is not None and disposition in {"ready", "rebuildable"}:
        estimated = allocated - shared if disposition == "rebuildable" else measured.get("eligible", 0)
    return {
        "finding_id": item["id"],
        "project": _project(path, projects),
        "path": path,
        "filesystem_id": volume,
        "filesystems": measured.get("filesystems", [volume] if volume else []),
        "category": category,
        "disposition": disposition,
        "reason_codes": reasons,
        "gaps": list(dict.fromkeys(gaps)),
        "holds": list(dict.fromkeys(holds)),
        "allocated_bytes": allocated,
        "shared_bytes": shared,
        "estimated_bytes": estimated,
        "recovery": measured.get("recovery", item.get("recovery", "")),
        "next_check": evidence.get("next_check") or measured.get("next_check") or item.get("reason", ""),
        "duplicate_bytes": item.get("duplicate_bytes", 0),
        "provider_savings": item.get("savings", 0) if disposition == "ready" else 0,
        **({"evidence": evidence["details"]} if "details" in evidence else {}),
    }


def _volume(fs, usage):
    free, capacity = usage.get("free"), usage.get("capacity")
    return {
        "filesystem_id": fs,
        "free_bytes": free,
        "capacity_bytes": capacity,
        "free_fraction": free / capacity if free is not None and capacity else None,
        "allocated_bytes": 0,
        "shared_bytes": 0,
        "estimated_bytes": 0,
        "unknown_estimates": 0,
        "archive_bytes": 0,
        "held_bytes": 0,
        "provider_savings": 0,
    }


def build(report, projects, evidence):
    projects = _projects(projects)
    accounting = {r["id"]: r for r in report.get("review", ())}
    extra = evidence.get("storage_evidence", {})
    usage = {
        evidence.get("volumes", {}).get(device, device): row
        for device, row in evidence.get("usage", {}).items()
    }
    volumes = {fs: _volume(fs, row) for fs, row in usage.items()}
    rows = []
    for item in report["items"]:
        if item.get("provider") == "git" or item["kind"] in {"agents", "restore-output", "restore-worktree"}:
            continue
        row = _row(item, accounting.get(item["id"], {}), projects, report.get("partial"), extra.get(item["path"], {}))
        rows.append(row)
        for fs in row["filesystems"]:
            if fs:
                volumes.setdefault(fs, _volume(fs, usage.get(fs, {})))
        fs = row["filesystem_id"]
        if not fs and row["filesystems"]:
            # Cross-volume rows are displayed in each relevant view only.
            continue
        volume = volumes.setdefault(fs, _volume(fs, usage.get(fs, {})))
        for key in ("allocated_bytes", "shared_bytes", "provider_savings"):
            volume[key] += row[key]
        estimate = row["estimated_bytes"]
        if estimate is None:
            volume["unknown_estimates"] += 1
        else:
            volume["estimated_bytes"] += estimate
        if row["disposition"] == "archive_first":
            volume["archive_bytes"] += row["allocated_bytes"]
        elif row["disposition"] == "hold":
            volume["held_bytes"] += row["allocated_bytes"]
    ordered = sorted(volumes.values(), key=lambda v: (
        v["free_fraction"] is None, v["free_fraction"] or 0, v["filesystem_id"],
    ))
    priority = {v["filesystem_id"]: i for i, v in enumerate(ordered)}
    rows.sort(key=lambda r: (
        priority.get(r["filesystem_id"], len(ordered)),
        r["estimated_bytes"] is None,
        -(r["estimated_bytes"] or 0),
        r["finding_id"],
    ))
    return {
        "version": 1, "rows": rows, "volumes": ordered,
        "metrics": dict(evidence.get("scan_metrics", {})),
    }


def select(block, volume):
    return dict(block, volumes=[v for v in block["volumes"] if v["filesystem_id"] == volume],
                rows=[r for r in block["rows"] if volume in r["filesystems"]])
