"""Explain scoped ownership observations without granting any action authority."""

import re
from collections import Counter, defaultdict
from pathlib import Path

MAX_AGE = 300
RUN_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
TICKET = re.compile(r"([A-Z][A-Z0-9]{0,15}-[0-9]{1,10})(?:[-_. ]|$)", re.IGNORECASE)


def _fresh(when, now):
    return type(when) in (int, float) and type(now) in (int, float) and 0 <= now - when <= MAX_AGE


def _scope(folder, record):
    return all(folder.get(key) and folder[key] == record.get(key) for key in ("host", "workspace"))


def _owner(record):
    return record.get("project_id"), record.get("issue_id")


def resolve(folder, runs, receipts, observations):
    """Join only normalized, source-bound observations from a pinned workspace."""
    path = folder["path"]
    parts = Path(path).parts
    full_ids = {part for part in parts if RUN_ID.fullmatch(part)}
    if RUN_ID.fullmatch(folder.get("run_id") or ""):
        full_ids.add(folder["run_id"])
    hint = folder.get("issue_hint")
    holds = set(folder.get("holds", ()))
    evidence = set()
    when = observations.get("observed_at")
    now = observations.get("now")
    current = observations.get("available") is True and _fresh(when, now)
    complete = current and observations.get("complete") is True
    if observations.get("available") is not True:
        holds.add("service_unavailable")
    elif not current:
        holds.add("stale_service")
    if current and not complete:
        holds.add("incomplete_service")
    confirmed, suggested, related = [], [], []
    for record in runs:
        if not _scope(folder, record) or not all(_owner(record)):
            continue
        run_id = record.get("run_id") or ""
        bound = path in record.get("paths", ())
        is_exact = run_id in full_ids and bound
        is_hint = (hint and hint.casefold() == (record.get("issue") or "").casefold()) or any(
            run_id.startswith(part) for part in parts if re.fullmatch(r"[0-9a-f]{8,12}", part)
        )
        if is_exact and complete and not record.get("incomplete"):
            confirmed.append(record)
            evidence.add("scoped_full_run_id")
        elif is_hint or is_exact or bound:
            suggested.append(record)
            evidence.add("scoped_path_or_label_hint")
        if bound:
            related.append(record)
    for record in receipts:
        if not (record.get("trusted") is True and _scope(folder, record)
                and all(_owner(record)) and path == record.get("path")):
            continue
        if not _fresh(record.get("observed_at"), now):
            holds.add("stale_receipt")
        elif folder.get("identity") and record.get("identity") == folder["identity"]:
            confirmed.append(record)
            evidence.add("trusted_source_receipt")
    if hint:
        evidence.add("path_label")
    if len({_owner(r) for r in confirmed + suggested}) > 1:
        state, owner = "conflicting", {}
        holds.add("conflicting_owners")
    elif confirmed:
        state, owner = "confirmed", confirmed[0]
    elif suggested or hint or full_ids:
        state, owner = "suggested", suggested[0] if suggested else {}
    else:
        state, owner = "unknown", {}
    lifecycle_holds = set()
    for record in related:
        lifecycle_holds.update(record.get("holds", ()))
        if record.get("status") in {"running", "started", "in_progress", "queued", "pending", "scheduled"}:
            lifecycle_holds.add("active_run")
        if record.get("issue_state") not in {"completed", "cancelled", "canceled"}:
            lifecycle_holds.add("issue_open")
    holds.update(lifecycle_holds)
    latest = [when] if type(when) in (int, float) else []
    latest.extend(r["observed_at"] for r in confirmed if type(r.get("observed_at")) in (int, float))
    result = {
        "confidence": state, "issue": owner.get("issue") or (hint if state != "conflicting" else None),
        "issue_id": owner.get("issue_id"), "project_id": owner.get("project_id"),
        "evidence": sorted(evidence), "holds": sorted(holds),
        "observed_at": max(latest, default=None), "completion": bool(
            state == "confirmed" and complete and not lifecycle_holds and "other_runtime_path" not in holds
            and owner.get("issue_state") == "completed"
            and any(_owner(r) == _owner(owner) and r.get("status") == "completed" for r in related)
        ),
    }
    for key in ("completed_at", "work_type", "run_id"):
        value = folder.get(key) if key == "work_type" else owner.get(key)
        if result["completion"] and value is not None:
            result[key] = value
    return result


def report(folders, runs, observations, receipts=()):
    rows = [
        {"path": folder["path"], "workspace": folder.get("workspace"),
         "volume": folder.get("volume"), **resolve(folder, runs, receipts, observations)}
        for folder in folders
    ]
    return {
        "rows": rows,
        "reasons": dict(Counter(reason for row in rows for reason in row["holds"])),
        "observed_at": observations.get("observed_at"),
    }


def summarize(rows, edges, coverage):
    """Union by filesystem identity and attribute cross-group files to their volume."""
    groups, observations = {}, {}
    by_path = defaultdict(set)
    dependencies = defaultdict(set)

    def group(key, kind):
        volume, workspace, project, issue_id = key
        return groups.setdefault((kind, key), {
            "kind": kind, "filesystem_id": volume, "workspace": workspace, "project_id": project,
            "issue_id": issue_id, "issue": None, "members": 0, "logical_bytes": 0, "allocated_bytes": 0,
            "shared_bytes": 0, "dependency_edges": 0, "holds": set(),
            "restore_coverage": Counter(), "unknowns": set(), "approved_savings": 0,
        })

    for row in rows:
        path = row["path"]
        key = (row.get("volume"), row.get("workspace"), row.get("project_id"),
               row.get("issue_id") or row.get("issue"))
        by_path[path].add(key)
        summary = group(key, "ticket")
        summary["issue"] = row.get("issue")
        summary["members"] += 1
        summary["holds"].update(row.get("holds", ()))
        summary["unknowns"].update(row.get("unknowns", ()))
        if row.get("confidence") != "confirmed":
            summary["unknowns"].add("ownership")
        proof = coverage.get(path, {})
        summary["restore_coverage"][proof.get("state", "none")] += 1
        for file in row.get("inventory", ()):
            identity = (key[0], *file["identity"])
            entry = observations.setdefault(identity, (set(), set()))
            entry[0].add(key)
            shared = file["allocated"] if file["links"] > 1 else file.get("shared")
            entry[1].add((file["bytes"], file["allocated"], shared))

    for identity, (keys, measurements) in observations.items():
        if len(measurements) != 1:
            for key in keys:
                group(key, "ticket")["unknowns"].add("changing_file_identity")
            continue
        logical, allocated, shared = next(iter(measurements))
        if len(keys) > 1:
            summary = group((identity[0], None, None, None), "shared_volume")
            shared = allocated
            for key in keys:
                group(key, "ticket")["holds"].add("cross_group_shared_allocation")
        else:
            summary = group(next(iter(keys)), "ticket")
        summary["logical_bytes"] += logical
        summary["allocated_bytes"] += allocated
        summary["shared_bytes"] += shared or 0
        if shared is None:
            summary["unknowns"].add("shared_extents")

    for edge in edges:
        source, target, kind = edge["source"], edge["target"], edge["kind"]
        worktree = kind in {"attached worktree", "common Git directory"}
        for path, direction in ((source, "outgoing"), (target, "incoming")):
            for key in by_path[path]:
                summary = group(key, "ticket")
                dependencies[key].add((source, target, kind))
                summary["holds"].add(f"{direction}_worktree" if worktree else f"{direction}_dependency")
                if kind == "alternate":
                    summary["holds"].add("shared_object_store")
                if not by_path[target if direction == "outgoing" else source]:
                    summary["unknowns"].add("dependency_outside_observation")

    for (kind, key), summary in groups.items():
        summary["dependency_edges"] = len(dependencies[key]) if kind == "ticket" else 0
        for field in ("holds", "unknowns"):
            summary[field] = sorted(summary[field])
    return list(groups.values())


def coverage(source, receipt, drill):
    """Classify trusted internal outcomes for one exact directory binding."""
    def result(state, reason, verified_at=None):
        return {
            "state": state, "reason": reason, "verified_at": verified_at,
            "independent": state == "verified_restore",
        }

    if source.get("holds"):
        return result("held", "Current source verification is incomplete or held")
    if not (receipt.get("format") == "directory-v1" and receipt.get("authenticated") is True
            and receipt.get("source") == source["path"] and receipt.get("receipt_digest")):
        return result("none", "No authenticated directory receipt for this source")
    if not source.get("inventory") or not source.get("source_binding"):
        return result("held", "Current source binding could not be verified")
    if any(source[k] != receipt.get(k) for k in ("inventory", "source_binding")):
        return result("stale", "Current source differs from the authenticated directory receipt")
    if (drill.get("authenticated") is True and drill.get("isolated") is True
            and drill.get("receipt_digest") == receipt["receipt_digest"] and drill.get("restored_at")):
        return result("verified_restore", "Independent directory restore verified", drill["restored_at"])
    return result("catalog_match", "Authenticated catalog matches; separate restore drill not recorded")
