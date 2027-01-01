"""Read-only, incremental accounting over this scan's observations only.

An inventory is a sequence of file observations. Identity is (device, inode)
within a filesystem. An absent shared measurement is unknown, never zero.
The ranked projection has no actions or approval data.
"""

import heapq
from collections import defaultdict
from pathlib import Path

import storage_space


def monitor_bytes(info, seen):
    # Match the storage projection's file-identity accounting and allocation units.
    identity = (info.st_dev, info.st_ino)
    if identity in seen:
        return 0
    seen.add(identity)
    return storage_space.measure(None, info)["allocated_bytes"]


def _measure(row, seen, fresh):
    logical = allocated = shared = eligible = overlap = 0
    unknown = False
    for file in row["inventory"]:
        identity = (row["filesystem_id"], *file["identity"])
        if identity in seen or identity in fresh:
            overlap += 1
            continue
        fresh.add(identity)
        size = file["allocated"]
        logical += file["bytes"]
        allocated += size
        common = size if file["links"] > 1 else file.get("shared")
        if common is None:
            unknown = True
        else:
            shared += common
            if row["verified"] and not row["holds"] and not row["partial"]:
                eligible += size - common
    return {
        "logical": logical,
        "allocated": allocated,
        "shared": shared,
        "eligible": eligible,
        "sharing_unknown": unknown,
        "overlap": overlap,
    }


def rank(rows: list, volume: str) -> list:
    """Return ranked reviews for a filesystem ID, or all volumes when empty."""
    candidates = []
    for source in rows:
        if volume and volume not in source.get("filesystems", [source["filesystem_id"]]):
            continue
        if source["kind"] != "worker-checkout" and (
            source.get("tracked") or any(f.get("tracked") for f in source.get("inventory", []))
        ):
            continue
        row = dict(
            {
                "holds": [],
                "partial": False,
                "proof": 0,
                "verified": False,
                "inventory": [],
                "exclusions": [],
            },
            **source,
        )
        row.update(_measure(row, set(), set()))
        candidates.append(row)

    def priority(row):
        if row["eligible"]:
            tier = 0
        elif row["kind"] == "build-review":
            tier = 1
        else:
            tier = 4 if row["partial"] else 3 if row["holds"] else 2
        return tier, -row["eligible"], -row["proof"], row["id"]

    # An unselected row's eligible bytes can only decrease as the union grows.
    # Reprice the best remaining upper bound before assigning it any identities.
    pending = [(priority(row), i, row) for i, row in enumerate(candidates)]
    heapq.heapify(pending)
    seen, ranked = set(), []
    while pending:
        _, index, row = heapq.heappop(pending)
        fresh = set()
        row.update(_measure(row, seen, fresh))
        if pending and priority(row) > pending[0][0]:
            heapq.heappush(pending, (priority(row), index, row))
            continue
        seen.update(fresh)
        ranked.append(row)
        if count := row.pop("overlap"):
            row["exclusions"] = [
                *row["exclusions"],
                f"{count} file identities already counted",
            ]
        if row["sharing_unknown"]:
            row["exclusions"] = [
                *row["exclusions"],
                "Unknown shared extents excluded from eligible bytes",
            ]
        row["decision"] = (
            "partial"
            if row["partial"]
            else "held"
            if row["holds"]
            else "eligible"
            if row["eligible"]
            else "investigate"
        )
        del row["inventory"], row["verified"]
    return ranked


def summarize(rows: list) -> dict:
    """Sum a ranked projection. Scans cannot confirm actual reclaimed space."""

    def empty():
        return {
            "logical": 0,
            "allocated": 0,
            "shared": 0,
            "sharing_unknown": False,
            "eligible": 0,
            "reclaimed": 0,
        }

    result = dict(empty(), volumes={})
    for row in rows:
        for fs in row.get("filesystems", []):
            result["volumes"].setdefault(fs, empty())
        targets = [result]
        if row["filesystem_id"] or not row.get("filesystems"):
            targets.append(result["volumes"].setdefault(row["filesystem_id"], empty()))
        for target in targets:
            for key in ("logical", "allocated", "shared", "eligible"):
                target[key] += row[key]
            target["sharing_unknown"] |= row["sharing_unknown"]
    return result


def review(items, sources, cache, partial):
    """Join current provider rows to private inventories without reopening paths."""
    measurements = cache.get("measurements", {})
    checkouts = cache.get("checkouts", {})
    files = defaultdict(list)
    for owner, observation in measurements.values():
        files[owner].append(observation)
    jobs = {item["job"]["run_id"]: item["job"] for item in items if "job" in item}
    volumes = cache.get("volumes", {})
    rows = []
    for item in items:
        kind, path = item["kind"], item["path"]
        if item["provider"] == "git" or kind in {
            "agents",
            "restore-output",
            "restore-worktree",
        "restore-directory",
        }:
            continue
        source = sources[item["provider"]]
        details = checkouts.get(item.get("identity"), {}) if kind == "worker-checkout" else {}
        job = item.get("job", {})
        run = jobs.get(item.get("run_id"), job)
        if kind == "worker-run" and not item.get("reasons") and not item.get("incomplete"):
            continue
        members = item.get("paths") or [p["path"] for p in job.get("paths", [])] or ([path] if path else [])
        inventory = files.get(path, [])
        if kind == "build-review":
            inventory = cache.get("scope_measurements", {}).get(path, [])
        if kind == "worker-review":
            inventory = cache["comparisons"][path]
        if details:
            inventory = list(details["files"].values())
        elif kind == "duplicate":
            # A content group may cross volumes. Its allocations are already
            # assigned to their source files, never to a guessed shared volume.
            inventory = []
        elif not inventory and kind in {"unverified", "protected", "cache-review", "older-package"}:
            inventory = [measurements[p][1] for p in members if p in measurements]
        elif item["provider"] == "archive" and kind != "retire":
            inventory = []
        volume = item.get("volume_name", item["volume"]) or (
            str(inventory[0]["identity"][0]) if inventory else ""
        )
        fs = item.get("filesystem_id") or volumes.get(volume, volume)
        related = {p["filesystem_id"] for p in job.get("paths", [])}
        if kind == "duplicate":
            for p in members:
                if p in measurements:
                    device = str(measurements[p][1]["identity"][0])
                    related.add(volumes.get(device, device))
        if related:
            fs = next(iter(related)) if len(related) == 1 else ""
        holds = list(details.get("reasons", item.get("reasons", [])))
        if item["status"] in ("keep", "unknown") and not holds:
            holds.append(item["reason"])
        if partial:
            holds.append("Incomplete scan. Refresh failed sources before preview.")
        if item.get("deferred_until"):
            holds.append("Deferred by owner")
        verified = (
            (kind == "retire" and item["action"] == "retire"
             or kind == "cache-review" and item["action"] == "retire-cache-file" and item.get("cache_verified"))
            and item["status"] == "ready"
            and bool(item.get("independent") and item.get("receipt_digest"))
        )
        retained = item.get("independent", {}).get("path", "")
        recovery = item.get("recovery", "")
        missing = [] if verified or item.get("cache_verified") else ["Independent recovery and verified restore required"]
        checkout = {}
        receipts = [item["receipt"]] if item.get("receipt") else []
        if kind == "worker-review" and item.get("comparison", {}).get("release") in ("reviewed", "confirmed"):
            missing = ["Current dependency checks and separate removal approval required"]
            if item["comparison"]["release"] == "reviewed":
                missing.append("Runtime owner confirmation required")
            recovery = "Keep the verified reconstruction archive and its retained peer."
        if kind == "worker-checkout":
            holds.append(item.get("release_hold", "Current run and checkout ownership release required"))
            checkout = {key: item.get(key, {}) for key in ("local", "remote_default", "checkpoints")}
            archive = checkout["archive"] = item.get("archive", {"verified": False})
            checkout["checkpoint_count"] = item.get("checkpoint_count", len(checkout["checkpoints"]))
            missing = ["Current owner release and independent recovery required"]
            if archive["verified"]:
                receipts.append(archive["archive_id"])
                recovery = "Keep the signed checkout manifest, key and all parts. Recheck with checkout-check."
            else:
                missing.append("Checkout restore unverified for this inventory and archive")
        rows.append(
            {
                "id": item["id"],
                "kind": kind,
                **({"label": item["name"]} if kind in ("worker-group", "worker-review") else {}),
                "path": path,
                "members": members,
                "volume": volume,
                "filesystem_id": fs,
                "filesystems": sorted(related or {fs}),
                "exclusions": ["Allocation included in source files"] if kind == "duplicate" else [],
                "inventory": inventory,
                "verified": verified,
                "proof": 2 if verified else int(bool(item.get("receipt_digest") or checkout.get("archive", {}).get("verified"))),
                "evidence_at": source.get("captured_at", source["at"]),
                "holds": holds,
                "partial": bool(partial or item["status"] == "unknown" or item.get("incomplete")),
                "missing": missing,
                "next_check": "Check shared extents before preview" if verified else item["reason"],
                "retained": retained,
                "recovery": recovery,
                "receipts": receipts,
                **checkout,
                "owner": run.get("agent_id", ""),
                "run_id": item.get("run_id", job.get("run_id", "")),
                "dependencies": details.get("dependencies", item.get("dependencies", [])),
            }
        )
    return rank(rows, "")


def ticket_inventories(paths, cache):
    """Reuse measured disk and worker identities. Never open a path in this join."""
    inventory = defaultdict(list)
    for name, (_, info) in cache.get("measurements", {}).items():
        if not paths:
            break
        for parent in Path(name).parents:
            path = str(parent)
            if path in paths:
                inventory[path].append(info)
                break
    # Worker inventories can describe nested roots and may carry more detail.
    # Prefer a single provider for a path, so different observation granularities
    # do not turn a stable inode into a synthetic disagreement.
    for path, files in cache.get("comparisons", {}).items():
        if path in paths:
            inventory[path] = files
    for checkout in cache.get("checkouts", {}).values():
        if checkout["path"] in paths:
            inventory[checkout["path"]] = list(checkout["files"].values())
    return inventory
