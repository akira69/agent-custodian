"""Advisory comparisons against private restore catalogs. Never authorize actions here."""

import hashlib
import json
import os
import re
import stat
from collections import Counter, defaultdict
from pathlib import Path

import multica_live
import queue_core
import worker_roots

FIELDS = {"path", "receipt", "run_id", "issue_id", "runtime_id", "sha256"}
MARKERS = {".keep", ".active", ".shared", ".protected"}
WRITERS = {
    "active_writer",
    "queued_writer",
    "retry",
    "pending",
    "handoff",
    "review_open",
    "app_owned",
    "issue_open",
    "unknown_run_state",
    "runtime_host_mismatch",
    "project_mismatch",
    "unsafe_path",
}


def validate(profile):
    reviews = profile["worker_reviews"]
    if not isinstance(reviews, list) or not reviews:
        raise ValueError("Expected explicit worker review entries")
    paths = set()
    for spec in reviews:
        if (
            not isinstance(spec, dict)
            or set(spec) != FIELDS
            or not all(isinstance(v, str) and v.isprintable() for v in spec.values())
            or not re.fullmatch("[0-9a-f]{64}", spec["sha256"])
            or not all(
                multica_live._id(spec[k]) for k in ("issue_id", "run_id", "runtime_id")
            )
        ):
            raise ValueError("Invalid worker review")
        path, receipt = Path(spec["path"]), Path(spec["receipt"])
        if (
            ".." in path.parts
            or not path.is_absolute()
            or str(path) != spec["path"]
            or sum(
                Path(r["path"]) in path.parents for r in profile.get("worker_roots", [])
            )
            != 1
            or worker_roots.overlaps(profile, receipt)
            or any(path.is_relative_to(p) or p.is_relative_to(path) for p in paths)
        ):
            raise ValueError("Invalid or overlapping worker review path")
        paths.add(path)


def _private_json(path, digest):
    queue_core._outside_repo(path)
    queue_core._private(path)
    if path.stat().st_size > 64 << 20:
        raise ValueError
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError
    return json.loads(content, object_pairs_hook=queue_core._unique)


def _catalog(spec, job, profile):
    path = Path(spec["receipt"])
    record = _private_json(path, spec["sha256"])
    if (
        not isinstance(record, dict)
        or record.get("restored") is not True
        or record["source"] != spec["path"]
        or record["run"] != job["run_id"]
        or not job["issue"]
        or record["issue"] != job["issue"]
        or not re.fullmatch(
            r"[A-Za-z0-9_-]+\.manifest\.json|manifest\.json", record["catalog"]
        )
    ):
        raise ValueError
    catalog = path.with_name(record["catalog"])
    if worker_roots.overlaps(profile, catalog):
        raise ValueError
    data = _private_json(catalog, record["catalog_sha256"])
    if (
        not isinstance(data, dict)
        or "." not in data
        or type(record["files"]) is not int
        or record["files"] < 1
        or sum(v[4] is not None for v in data.values()) != record["files"]
    ):
        raise ValueError
    return data


def _check_directory(fd, root):
    st = os.fstat(fd)
    if (
        worker_roots.LinuxProbe().mount_id(fd) != root["identity"][0]
        or st.st_dev != root["identity"][1]
        or not stat.S_ISDIR(st.st_mode)
    ):
        raise ValueError
    for marker in MARKERS:
        try:
            os.stat(marker, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise ValueError


def _stamp(st):
    return st.st_dev, st.st_ino, st.st_ctime_ns, st.st_size, st.st_mtime_ns, st.st_nlink


def compare(path, root, catalog, activity):
    """Walk from the enrolled descriptor. Hash only files already in the catalog."""
    inventory, stamps = [], {}
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK

    def visit(fd, relative):
        st = os.fstat(fd)
        if (
            st.st_dev != root["identity"][1]
            or worker_roots.LinuxProbe().mount_id(fd) != root["identity"][0]
        ):
            raise ValueError
        meta = [st.st_mode, st.st_uid, st.st_gid, st.st_mtime_ns]
        expected = catalog[relative]
        if meta != expected[:4] or os.listxattr(fd):
            raise ValueError
        stamps[relative] = _stamp(st)
        if stat.S_ISDIR(st.st_mode):
            if expected[4:] != [None, None]:
                raise ValueError
            for name in os.listdir(fd):
                key = name if relative == "." else relative + "/" + name
                if (
                    name in MARKERS
                    or (key.startswith(".git/") and name.endswith(".lock"))
                    or key not in catalog
                ):
                    raise ValueError
                mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
                if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                    raise ValueError
                child = os.open(name, flags, dir_fd=fd)
                try:
                    visit(child, key)
                finally:
                    os.close(child)
        else:
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_nlink != 1
                or expected[4] != st.st_size
            ):
                raise ValueError
            digest = hashlib.sha256()
            while True:
                block = os.read(fd, 1 << 20)
                if not block:
                    break
                digest.update(block)
            if expected[5:] != [digest.hexdigest()]:
                raise ValueError
            inventory.append(
                {
                    "identity": [st.st_dev, st.st_ino],
                    "bytes": st.st_size,
                    "allocated": st.st_blocks * 512,
                    "links": 1,
                }
            )
        if _stamp(st) != _stamp(os.fstat(fd)):
            raise ValueError

    def recheck(fd, relative):
        # A later file can be hashing when a writer edits an earlier one.
        _check_directory(fd, root)
        for name in os.listdir(fd):
            key = name if relative == "." else relative + "/" + name
            child = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stamps.get(key) != _stamp(child):
                raise ValueError
            if stat.S_ISDIR(child.st_mode):
                sub = os.open(name, flags | os.O_DIRECTORY, dir_fd=fd)
                try:
                    recheck(sub, key)
                finally:
                    os.close(sub)
        if _stamp(os.fstat(fd)) != stamps[relative]:
            raise ValueError

    binding = multica_live._bind(str(path), [root])
    # Validate ancestor markers before the activity probe can list descendants.
    for walk in (None, visit, recheck):
        # Check before opening checkout handles. lsof also sees our own descriptors.
        if walk and activity(path):
            raise ValueError
        chain = [os.dup(root["fd"])]
        try:
            _check_directory(chain[0], root)
            for part in path.relative_to(root["root"]).parts:
                chain.append(os.open(part, flags | os.O_DIRECTORY, dir_fd=chain[-1]))
                _check_directory(chain[-1], root)
            if [os.fstat(fd).st_ino for fd in chain] != binding["lineage"]:
                raise ValueError
            if not walk:
                continue
            walk(chain[-1], ".")
            if stamps.keys() != catalog.keys():
                raise ValueError
            for fd in chain:
                _check_directory(fd, root)
        finally:
            for fd in chain:
                os.close(fd)
    if binding != multica_live._bind(str(path), [root]):
        raise ValueError
    return inventory


def nominated(profile, jobs, evidence, activity, clock):
    """A local receipt binds a comparison target only. It cannot release a managed job."""
    runs = {job["run_id"]: job for job in jobs}
    cache = profile["_scan_cache"]["comparisons"] = {}
    busy = [
        (Path(p), blockers)
        for other in jobs
        if (blockers := set(other["reasons"]) & WRITERS)
        for p in {*other["claims"], *(b["path"] for b in other["paths"])}
    ]
    for spec in profile["worker_reviews"]:
        job = runs.get(spec["run_id"], {})
        path = Path(spec["path"])
        root = next(
            r for r in profile["_worker_roots"] if Path(r["root"]) in path.parents
        )
        reasons = set(job.get("reasons", []))
        for claim, blockers in busy:
            if path.is_relative_to(claim) or claim.is_relative_to(path):
                reasons.update(blockers)
        inventory = []
        state = "Run, issue or runtime mismatch"
        if (
            not 0
            <= clock() - evidence["started_at"]
            <= multica_live.MAX_CAPTURE_SECONDS
        ):
            reasons.add("stale_evidence")
            state = "Scheduler evidence expired before local comparison"
        elif (
            job.get("runtime_id") == spec["runtime_id"]
            and job.get("issue_id") == spec["issue_id"]
            and job.get("status") == "completed"
            and job.get("issue_state") == "completed"
            and job.get("issue_project_id")
            and job.get("issue")
        ):
            if (
                reasons & WRITERS
                or any(r.startswith("conflicting_") for r in reasons)
                or set(evidence["coverage"]) - {"incomplete_issue_fields"}
            ):
                state = "Writer or inconsistent lifecycle evidence"
            else:
                state = "Receipt or catalog unavailable or changed"
                try:
                    catalog = _catalog(spec, job, profile)
                    state = "Local inventory changed, busy or protected"
                    binding = multica_live._bind(str(path), [root])
                    checked = compare(path, root, catalog, activity)
                    if binding != multica_live._bind(str(path), [root]):
                        raise ValueError
                    inventory = checked
                    state = "Local files match prior restore catalog"
                except (
                    OSError,
                    KeyError,
                    ValueError,
                    IndexError,
                    TypeError,
                    RecursionError,
                ):
                    pass
        cache[str(path)] = inventory
        shallow = bool(inventory and ".git/shallow" in catalog)
        if shallow:
            state += " · shallow Git history"
        label = job.get("issue") or "Unmatched run"
        decision = "Owner release and independent recovery not established"
        yield {
            "kind": "worker-review",
            "name": label,
            "group": label,
            "path": str(path),
            "run_id": spec["run_id"],
            "identity": [spec["run_id"], str(path)],
            "action": "",
            "savings": 0,
            "status": "keep",
            "incomplete": True,
            "volume": root["filesystem_id"],
            "volume_name": root["volume"],
            "filesystem_id": root["filesystem_id"],
            "bytes": sum(f["bytes"] for f in inventory),
            "reason": f"{label} · {state}. {decision}",
            "reasons": [state, decision, *sorted(reasons & WRITERS)],
            "comparison": {
                "matches": bool(inventory),
                "binding": binding if inventory else None,
                "shallow": shallow,
                "files": len(inventory),
                "issue": label,
                "state": state,
                "project": job.get("issue_project_id", ""),
                "run_status": job.get("status", ""),
                "issue_status": job.get("issue_state", ""),
                "gaps": sorted(reasons),
            },
        }


def groups(jobs):
    """One advisory row per in-scope issue. Keep unrelated history in counters only."""
    buckets = defaultdict(list)
    for job in jobs:
        if (
            job["claims"]
            or job["paths"]
            or set(job["reasons"]) & {"active_writer", "queued_writer"}
        ):
            buckets[job["issue_id"]].append(job)
    for key, batch in sorted(buckets.items()):
        label = batch[0].get("issue") or key or "Unmatched issue"
        states = Counter(j["status"] for j in batch)
        reasons = sorted(
            {v for j in batch for v in j["reasons"] if not v.startswith("missing_")}
        )
        yield {
            "kind": "worker-group",
            "name": label,
            "group": label,
            "identity": key,
            "path": "",
            "volume": "",
            "status": "unknown",
            "incomplete": True,
            "action": "",
            "savings": 0,
            "bytes": 0,
            "reasons": reasons,
            "reason": f"{label} · {len(batch)} runs · {batch[0]['issue_state'] or 'unknown issue'} · incomplete evidence",
            "statuses": dict(states),
            "run_ids": [j["run_id"] for j in batch],
            "paths": sorted({p for j in batch for p in j["claims"]}),
        }
