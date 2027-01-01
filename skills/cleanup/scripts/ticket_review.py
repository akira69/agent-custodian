"""Explain scoped ownership observations without granting any action authority."""

import re
from collections import Counter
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
            state == "confirmed" and complete and not lifecycle_holds and owner.get("issue_state") == "completed"
            and any(_owner(r) == _owner(owner) and r.get("status") == "completed" for r in related)
        ),
    }
    for key in ("completed_at", "work_type"):
        if result["completion"] and owner.get(key) is not None:
            result[key] = owner[key]
    return result


def report(folders, runs, observations):
    rows = [
        {"path": folder["path"], "workspace": folder.get("workspace"),
         "volume": folder.get("volume"), **resolve(folder, runs, (), observations)}
        for folder in folders
    ]
    return {
        "rows": rows,
        "reasons": dict(Counter(reason for row in rows for reason in row["holds"])),
        "observed_at": observations.get("observed_at"),
    }
