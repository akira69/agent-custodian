"""Advisory peak writes, separate from the scanning and approval paths."""

import os
import time
from contextlib import ExitStack

import worker_roots

WRITES = ("input", "checkout", "build", "scratch", "staging", "restore")
CLONE = ("revision", "owner", "milestone")


def _name(value):
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError("Expected a nonempty identifier")
    return value


def _number(value):
    if type(value) is not int or not 0 <= value < 2**53:
        raise ValueError("Expected a nonnegative safe integer")
    return value


def _fields(row, allowed):
    if not isinstance(row, dict) or row.keys() - set(allowed):
        raise ValueError("Unexpected capacity fields")


def _reservations(rows):
    """One remaining peak per concurrent job per filesystem. Never drop stale jobs."""
    if not isinstance(rows, list):
        raise TypeError("Expected a reservation list")
    by_volume = {}
    for row in rows:
        _fields(row, ("volume", "id", "bytes", "expires_at"))
        jobs = by_volume.setdefault(_name(row.get("volume")), {})
        job = _name(row.get("id"))
        entry = (_number(row.get("bytes")), _number(row.get("expires_at")))
        if jobs.setdefault(job, entry) != entry:
            raise ValueError("Conflicting reservations for one job and volume")
    return by_volume


def _reuse(request):
    for key in CLONE:
        if key in request:
            _name(request[key])
    checkouts = request.get("checkouts", [])
    if not isinstance(checkouts, list):
        raise TypeError("Expected existing checkouts")
    for row in checkouts:
        _fields(row, CLONE)
        for key in CLONE:
            _name(row.get(key))
    redundant = any(all(row[key] == request.get(key) for key in CLONE) for row in checkouts)
    source = request.get("reusable_input", {})
    _fields(source, ("verified", "read_only", "revision"))
    reusable = (
        source.get("verified") is True
        and source.get("read_only") is True
        and bool(request.get("revision"))
        and source.get("revision") == request["revision"]
    )
    return redundant, reusable


def estimate(request: dict, volumes: dict, reservations: list) -> dict:
    """Volumes are Task 4 accounting rows keyed by filesystem ID plus free and headroom."""
    _fields(request, (*CLONE, "writes", "checkouts", "reusable_input"))
    writes = request.get("writes")
    if not isinstance(writes, dict) or not writes or not isinstance(volumes, dict):
        raise ValueError("Expected volume writes and accounting")
    now = time.time()
    jobs = _reservations(reservations)
    redundant, reusable = _reuse(request)
    rows = {}
    margins = {}
    # A reservation can outlive the enrollment or be the only use of a volume.
    for fs in dict.fromkeys((*writes, *jobs)):
        _name(fs)
        needs = writes.get(fs, {})
        _fields(needs, WRITES)
        if fs in writes and not needs:
            raise ValueError("Expected at least one write estimate per volume")
        amounts = {key: _number(needs.get(key, 0)) for key in WRITES}
        pending = jobs.get(fs, {})
        reserved = sum(size for size, _ in pending.values())
        required = _number(reserved + sum(amounts.values()))
        stale = sorted(job for job, (_, expires) in pending.items() if expires <= now)
        volume = volumes.get(fs, {})
        if not isinstance(volume, dict):
            raise TypeError("Expected volume accounting")
        free, headroom = volume.get("free"), volume.get("headroom")
        minimum = volume.get("claim_minimum")
        allocated = volume.get("allocated")
        for value in (free, headroom, allocated, minimum):
            if value is not None:
                _number(value)
        available = shortfall = None
        status = "unknown"
        if free is not None and headroom is not None:
            available = max(0, free - headroom)
            margins[fs] = free - headroom - required
            shortfall = _number(max(0, -margins[fs]))
            if not stale:
                status = "insufficient" if shortfall else "fits"
        rows[fs] = {
            "writes": amounts,
            "reserved": reserved,
            "required": required,
            "stale": stale,
            "status": status,
            "free": free,
            "headroom": headroom,
            "claim_min_bytes": minimum,
            "claim_min_origin": "capacity_request" if minimum is not None else None,
            "can_claim_by_disk": free >= minimum if free is not None and minimum is not None else None,
            "available": available,
            "shortfall": shortfall,
            "reusable": amounts["input"] if reusable else 0,
            "allocated": allocated,
            "sharing_unknown": volume.get("sharing_unknown") is not False,
        }
    return {
        "volumes": rows,
        "limiting_volume": min(margins, key=margins.get, default=None),
        "redundant_clone": redundant and any(r["writes"]["checkout"] for r in rows.values()),
        "reuse_advisory": "Check the existing checkout is suitable and idle before reuse." if redundant else "",
        "assumption": "All writes and remaining reservations overlap. No cleanup or reuse credited. "
        "Check shared storage pools separately.",
    }


def _free(specs, requested):
    """Read each enrolled filesystem once. Discard all results if a pin changes."""
    free = {}
    pools = {}
    try:
        with ExitStack() as pins:
            roots = []
            for spec in specs:
                if spec["filesystem_id"] not in requested:
                    continue
                root, fd = pins.enter_context(worker_roots.pinned(spec))
                roots.append(root)
                fs = root["filesystem_id"]
                if root.get("pool_id"):
                    pools.setdefault(root["pool_id"], set()).add(fs)
                if fs not in free:
                    stat = os.fstatvfs(fd)
                    if stat.f_frsize > 0 and stat.f_bavail >= 0:
                        free[fs] = stat.f_bavail * stat.f_frsize
            worker_roots.check_disjoint(roots)
    except (OSError, ValueError, IndexError, OverflowError):
        return {}
    # Several datasets can report the same pool's free space. Without a pool
    # budget and quota breakdown, independent fits would be misleading.
    for datasets in pools.values():
        if len(datasets) > 1:
            for fs in datasets:
                free.pop(fs, None)
    return free


def snapshot(profile, data):
    """Read no path from the request. No state creation or scheduler access."""
    request = data.copy()
    volumes = request.pop("volumes", {})
    reservations = request.pop("reservations", None)
    if not isinstance(volumes, dict) or not isinstance(request.get("writes"), dict):
        raise TypeError("Expected volumes and writes")
    for row in volumes.values():
        _fields(
            row, ("headroom", "claim_minimum", "allocated", "shared", "eligible", "logical", "sharing_unknown", "reclaimed")
        )
    involved = request["writes"].keys() | _reservations(reservations).keys()
    free = _free(profile.get("worker_roots", []), involved)
    observed = {fs: dict(volumes.get(fs, {}), free=free.get(fs)) for fs in involved}
    capacity = estimate(request, observed, reservations)
    return {
        "version": 1,
        "advisory": True,
        "scanned_at": time.time(),
        "github": False,
        "remote": False,
        "items": [],
        "sources": {},
        "protected_paths": [],
        "protected_branches": [],
        "capacity": capacity,
        "partial": any(row["status"] == "unknown" for row in capacity["volumes"].values()),
    }
