"""Read-only, allocation-based storage review. Only private digest hints persist."""

import hashlib
import importlib.util
import os
import shutil
import stat
import time
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path

import agent_cleanup
import queue_core
import queue_git
import recovery
import run_archive
import storage_space
from queue_disk_policy import (
    ACTIVITY_ENTRIES,
    ERRORS,
    HOLDS,
    MODELS,
    OUTPUT,
    VM,
    Policy,
    check_entry,
    mount_points,
    row,
    sensitive,
)

SCAN_SECONDS = 120
MAX_FINDINGS = 10_000
HASH_BUDGET = 8 << 30
CACHE_LIMIT = 128 << 20
UNCERTAIN = "Allocated bytes only. Shared extents and snapshots may reduce savings."
CACHES = agent_cleanup.REGENERABLE | {".cache", "__pycache__", "cache", "_cacache"}
LEGACY = agent_cleanup.BUILD_OUTPUT | {"staging", "releases", "agent-runs", "artifacts"}


def _digest(path, expected):
    if path.resolve() != path:
        raise ValueError("Linked path")
    digest = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        if run_archive.stamp(os.fstat(fd)) != expected:
            raise ValueError("Changed file")
        left = expected[2]
        while left:
            block = stream.read(min(left, 4 << 20))
            if not block:
                raise ValueError("Short read")
            digest.update(block)
            left -= len(block)
        if run_archive.stamp(os.fstat(fd)) != expected or run_archive.stamp(path.lstat()) != expected:
            raise ValueError("Changed file")
    return digest.hexdigest()


def _duplicates(policy, sizes):
    cache = Path(policy.profile["_state"]) / "disk-digests.json"
    fresh = "_hash_budget" in policy.profile or "_review_cache" in policy.profile
    hints = {} if fresh else queue_core._read(cache, {})
    verified = {}
    remaining = policy.profile.get("_hash_budget", HASH_BUDGET)
    metrics = policy.profile.get("_review_cache", {}).get("scan_metrics")
    for size, files in sorted(sizes.items(), reverse=True):
        if len(files) < 2:
            continue
        matches = defaultdict(list)
        for path, stamp, allocated in files:
            if path in policy.cache_files:
                continue
            key = queue_core._digest([str(path), stamp])
            sha = hints.get(key)
            if not sha:
                if size > remaining:
                    yield row(
                        path, "unverified", "unknown", "Duplicate hash budget exhausted", logical_bytes=size
                    )
                    continue
                remaining -= size
                try:
                    sha = _digest(path, stamp)
                except ERRORS as exc:
                    yield row(path, "unverified", "unknown", "Duplicate check failed. " + _unavailable(exc))
                    continue
                if metrics is not None:
                    metrics["bytes_hashed"] += size
            verified[key] = sha
            matches[sha].append((path, allocated))
        for sha, copies in matches.items():
            if len(copies) > 1:
                paths, allocations = zip(*copies)
                reason = "Equal contents. Verify use and independent recovery before any decision."
                if any(p.suffix.casefold() in VM for p in paths):
                    reason = (
                        "Equal VM images. Check backing chains, snapshots and active guests. Inspect only."
                    )
                yield row(
                    paths[0],
                    "duplicate",
                    "investigate",
                    reason,
                    identity=sha,
                    paths=list(map(str, paths)),
                    logical_bytes=size,
                    sha256=sha,
                    duplicate_bytes=sum(allocations) - max(allocations),
                    uncertainty=UNCERTAIN,
                )
    if "_review_cache" in policy.profile:
        policy.profile["_review_cache"]["hash_remaining"] = remaining
    if not fresh and hints != verified:
        queue_core._write(cache, verified)


def _cache_inventory(path):
    """Pin this flat cache and hash only previously inspected regular files."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory = os.open(path, flags | os.O_DIRECTORY)
    try:
        root = os.fstat(directory)
        check_entry(path, root)
        initial = run_archive.stamp(root)
        newest = root.st_mtime_ns
        total = 0
        entries = {}
        for name in os.listdir(directory):
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            total += info.st_size
            if (
                sensitive(name)
                or not name.casefold().endswith(".pyc")
                or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or total > CACHE_LIMIT
                or len(entries) >= 199_999
            ):
                raise ValueError("Unsafe, mixed or oversized Python cache")
            check_entry(path / name, info)
            stamp = run_archive.stamp(info)
            fd = os.open(name, flags, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                if run_archive.stamp(os.fstat(fd)) != stamp:
                    raise ValueError("Cache entry changed during inspection")
                magic = stream.read(4)
                if magic != importlib.util.MAGIC_NUMBER:
                    raise ValueError("Unrecognized Python cache")
                digest = hashlib.sha256(magic)
                left = info.st_size - len(magic)
                while left > 0:
                    block = stream.read(min(left, 4 << 20))
                    if not block:
                        raise ValueError("Incomplete cache file")
                    digest.update(block)
                    left -= len(block)
                if run_archive.stamp(os.fstat(fd)) != stamp:
                    raise ValueError("Cache entry changed during inspection")
            newest = max(newest, info.st_mtime_ns)
            entries[name] = [stamp, digest.hexdigest()]
        if (
            not entries
            or run_archive.stamp(os.fstat(directory)) != initial
            or run_archive.stamp(path.lstat()) != initial
        ):
            raise ValueError("Empty or changed Python cache")
        return queue_core._digest([initial, entries]), newest
    finally:
        os.close(directory)


def _inventory(path):
    """Check every entry, including same-device bind boundaries."""
    stack = [path]
    stamps = {}
    newest = count = 0
    while stack:
        item = stack.pop()
        info = item.lstat()
        name = item.name.casefold()
        marker = item == path / ".archive-ready"
        if name in HOLDS or name.endswith(".lock"):
            raise ValueError("Active, shared or held output")
        if (not marker and sensitive(name)) or len(stamps) >= 200_000:
            raise ValueError("Sensitive data, nested repository or inventory limit")
        check_entry(item, info)
        stamps[str(item)] = run_archive.stamp(info)
        newest = max(newest, info.st_mtime_ns)
        if stat.S_ISDIR(info.st_mode):
            if marker or (item != path and (name in CACHES or name in {"models", "runtime", "services"})):
                raise ValueError("Mixed or ambiguous directory")
            stack.extend(item.iterdir())
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Unsafe link or special file")
        elif marker:
            if info.st_size:
                raise ValueError("Completion marker must be empty")
        else:
            if item.suffix.lower() not in OUTPUT:
                raise ValueError("Unsupported file. Check for source, VM, models or unique deliverables.")
            count += 1
    if not count or str(path / ".archive-ready") not in stamps:
        raise ValueError("Missing completed output")
    return queue_core._digest(stamps), newest


def _assess(policy, path, item):
    hold = policy.hold(path)
    if hold:
        item.update(status="keep", reason=hold)
        return
    cache = item["kind"] == "cache"
    try:
        if cache and (path.name != "__pycache__" or path.parent not in policy.outputs):
            return
        if not cache and (path.name.startswith(".") or not os.path.lexists(path / ".archive-ready")):
            return
        policy.check(path, idle=True)
        item["inventory"], item["newest_ns"] = _cache_inventory(path) if cache else _inventory(path)
        if cache:
            item.update(
                owner_eligible=True,
                owner_uid=path.stat().st_uid,
                checkout=str(path),
                tip=item["inventory"],
                reason="Personal Python cache. Confirm completion before quarantine.",
            )
            if queue_core.owner_complete(policy.profile, item):
                item.update(
                    action="quarantine",
                    status="ready",
                    reason="Idle Python cache confirmed by its owner",
                    recovery="Copy and verify in local quarantine. Restore to original path with restore-output.",
                )
    except ERRORS as exc:
        item.update(
            status="keep" if isinstance(exc, ValueError) else "unknown",
            reason=f"Cannot verify idle disposable output. {exc}",
        )


def _retention(groups):
    cutoff = time.time_ns() - 7 * 86400 * 10**9
    for items in groups.values():
        order = sorted([r["newest_ns"] for r in items], reverse=True)
        for item in items:
            retain = len(order) <= 2 or item["newest_ns"] >= cutoff or item["newest_ns"] >= order[1]
            if retain:
                item.update(
                    retained=True,
                    status="keep",
                    reason="Retain the newest two eligible runs and at least seven days for rollback.",
                )
            else:
                item.update(
                    archive_eligible=True,
                    reason="Completed, idle run outside retention. Configure a verified archive to copy.",
                )


class ScanLimit(Exception):
    """Unwind the whole walk without repeatedly probing skipped siblings."""

    def __init__(self, path, reason):
        self.path = path
        super().__init__(reason + ". Scan smaller subfolders separately.")


def _unavailable(exc):
    if isinstance(exc, FileNotFoundError):
        return "Path not found or disappeared during scan"
    if isinstance(exc, PermissionError):
        return "Permission denied"
    if isinstance(exc, OSError):
        return f"Filesystem error {exc.errno} ({exc.strerror or type(exc).__name__})"
    if isinstance(exc, ValueError):
        return str(exc) or "Unsafe or changed path"
    return "Cannot inspect path (" + type(exc).__name__ + ")"


class _Storage:
    def __init__(self, policy, *, dependencies_only=False):
        self.policy = policy
        # The live provider alone may open a worker root. Even a broad generic
        # profile root must stop at that boundary, including in offline scans.
        workers = {Path(r["path"]) for r in policy.profile.get("worker_roots", [])}
        policy.excluded.update(workers)
        policy.projects = {p for p in policy.projects if not any(p.is_relative_to(w) for w in workers)}
        review = policy.profile.get("_review_cache")
        self.measurements = review.setdefault("measurements", {}) if review is not None else None
        self.usage = review.setdefault("usage", {}) if review is not None else None
        self.metrics = review.setdefault("scan_metrics", {"files_visited": 0, "bytes_hashed": 0}) if review is not None else None
        self.build_candidates = {}
        self.build_path = None
        self.unreal_projects = {}
        self.build_references = {Path(r["path"]): r for r in policy.profile.get("build_reviews", ())}
        self.scope = review.setdefault("scope_measurements", {}) if review is not None and policy.profile.get("_storage_review") else None
        self.dependencies_only = dependencies_only
        self.rows = []
        self.entries = 0
        self.deadline = time.monotonic() + SCAN_SECONDS
        self.dirs = set()
        self.files = set()
        self.mounts = mount_points()
        self.branches = {}
        for repo in (() if dependencies_only else policy.projects):
            if repo.resolve() != repo or any(sensitive(part) for part in repo.parts):
                continue
            try:
                recovery._repository(repo)
                for checkout in queue_git._worktrees(repo):
                    self.branches[Path(checkout["path"])] = f"{repo}#{checkout['branch']}"
            except (*ERRORS, KeyError):
                continue
        self.sizes = defaultdict(list)
        self.threshold = max(1, policy.profile.get("min_bytes", 100 << 20))

    def _directory(self, path, names, parent):
        name = path.name
        policy = self.policy
        in_cache = parent and parent["kind"] == "cache" and path not in policy.outputs | policy.tasks
        if in_cache and path not in policy.roots | policy.projects:
            return parent
        if in_cache:
            result = row(path, "storage", "investigate", "Inspected files in an enrolled directory")
        elif name == "workdir" and any(
            path.is_relative_to(p) and len(path.relative_to(p).parts) in (2, 3) for p in policy.tasks
        ):
            result = row(
                path, "task", "investigate", "Managed workspace. Confirm status and delivery with the owner."
            )
            result.update(name=path.parent.name, task=path.parent.name, group=str(path.parent))
        elif name in CACHES:
            result = row(
                path,
                "cache",
                "investigate",
                "Potentially regenerable cache. Check its owner and dependencies.",
            )
        elif ".archive-ready" not in names and (name in LEGACY or name.endswith(("-staging", "_staging"))):
            result = row(
                path, "legacy", "investigate", "Legacy staging. Check release, delivery and rollback needs."
            )
        elif path.parent in policy.outputs or (
            ".archive-ready" in names and any(p in path.parents for p in policy.outputs)
        ):
            result = row(
                path,
                "generated",
                "investigate",
                "Unmarked output. Confirm completion and retention.",
                archive_eligible=False,
                retained=False,
                inventory="",
            )
        elif path.parent in policy.tasks:
            result = row(
                path, "workspace", "investigate", "Task folder. Check active work and owner delivery."
            )
        elif (
            not parent
            or path in self.branches
            or path in policy.roots | policy.projects | policy.tasks | policy.outputs
        ):
            result = row(path, "storage", "investigate", "Inspected files outside recognized output folders")
        else:
            return parent
        if path in self.branches:
            result["group"] = self.branches[path]
        elif (
            parent
            and result["kind"] not in {"task", "workspace"}
            and (parent["kind"] in {"task", "generated", "workspace"} or parent["path"] != parent["group"])
        ):
            result["group"] = parent["group"]
        result["uncertainty"] = UNCERTAIN
        self.rows.append(result)
        return result

    def _file(self, path, info, owner):
        build = self.build_path
        if self.scope is not None and self.build_references.get(path, {}).get("kind") == "installer":
            build = path
            self.build_candidates[path] = {"category": "installer", "info": info, "problems": set()}
        if self.metrics is not None:
            self.metrics["files_visited"] += 1
        key = (info.st_dev, info.st_ino)
        if info.st_nlink > 1:
            owner["hardlinks"] = True
        if not info.st_ino or key in self.files:
            return
        self.files.add(key)
        allocated = getattr(info, "st_blocks", 0) * 512
        if self.measurements is not None:
            observation = {"identity": key, "bytes": info.st_size, "allocated": allocated, "links": info.st_nlink}
            private = storage_space.measure(path, info)["private_bytes"]
            if private is not None:
                observation["shared"] = allocated - private
            self.measurements[str(path)] = owner["path"], observation
            if build is not None:
                self.scope.setdefault(str(build), []).append(observation)
        if allocated < info.st_size:
            owner["sparse_or_unknown"] = True
        owner["bytes"] += allocated
        if path.suffix.casefold() in VM | MODELS or recovery.database_kind(path.name):
            self.rows.append(
                row(
                    path,
                    "protected",
                    "keep",
                    "VM, model or runtime data. Inspect only.",
                    logical_bytes=info.st_size,
                )
            )
        if (
            info.st_size >= self.threshold
            and not recovery.database_kind(path.name)
            and not path.name.endswith((".journal", ".journal~"))
            and path.suffix.casefold() not in MODELS
        ):
            self.sizes[info.st_size].append((path, run_archive.stamp(info), allocated))

    def _check_time(self, path):
        if time.monotonic() >= self.deadline:
            raise ScanLimit(path, f"Scan timed out after {SCAN_SECONDS} seconds")

    def _walk(self, path, info, parent=None):
        self._check_time(path)
        key = (info.st_dev, info.st_ino)
        if key in self.dirs:
            self.policy.pin(path)
            return
        self.dirs.add(key)
        if not stat.S_ISDIR(info.st_mode) or (parent is None and path.resolve() != path):
            raise ValueError("Linked or unavailable directory")
        with ExitStack() as opened:
            if os.scandir in os.supports_fd:
                handle = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                opened.callback(os.close, handle)
                current = os.fstat(handle)
            else:
                handle, current = path, path.lstat()
            if not os.path.samestat(current, info) or not stat.S_ISDIR(current.st_mode):
                raise ValueError("Directory changed during scan")
            if self.usage is not None and parent is None and str(info.st_dev) not in self.usage:
                try:
                    if isinstance(handle, int) and hasattr(os, "fstatvfs"):
                        usage = os.fstatvfs(handle)
                        free = usage.f_bavail * usage.f_frsize
                        capacity = usage.f_blocks * usage.f_frsize
                    else:
                        usage = shutil.disk_usage(path)
                        free, capacity = usage.free, usage.total
                        if not os.path.samestat(path.lstat(), current) or path.resolve() != path:
                            raise ValueError("Changed volume path")
                    if 0 <= free <= capacity and capacity > 0:
                        self.usage[str(info.st_dev)] = {"free": free, "capacity": capacity,
                                                        "fsid": getattr(usage, "f_fsid", None)}
                except ERRORS:
                    pass
            entries = []
            with os.scandir(handle) as listing:
                for entry in listing:
                    self._check_time(path)
                    if self.entries >= agent_cleanup.TREE_LIMIT:
                        raise ScanLimit(path, f"Folder too large for scan budget of {agent_cleanup.TREE_LIMIT} entries")
                    self.entries += 1
                    entries.append(entry)
            entries.sort(key=lambda e: e.name)
            opened.callback(setattr, self, "build_path", self.build_path)
            self._children(path, info, parent, entries, handle if isinstance(handle, int) else None)

    def _children(self, path, info, parent, entries, directory):
        build = self.build_path
        names = {e.name for e in entries}
        if self.scope is not None and not self.dependencies_only:
            import build_evidence
            descriptors = sorted(name for name in names if name.endswith(".uproject"))
            if descriptors:
                self.unreal_projects[path] = path / descriptors[0] if len(descriptors) == 1 else None
            kind = build_evidence.category(path, path.parent in self.unreal_projects)
            if kind:
                if build is not None:
                    self.build_candidates[build]["problems"].add("Nested build review boundary")
                self.build_path = build = path
                self.build_candidates[path] = {
                    "category": kind, "info": info, "problems": set(),
                    "descriptor": self.unreal_projects.get(path.parent),
                }
                if kind == "unreal-intermediate":
                    self.build_candidates[path]["identities"] = {(info.st_dev, info.st_ino)}
        candidate = self.build_candidates.get(build)
        owner = {} if self.dependencies_only else self._directory(path, names, parent)
        owner["volume"] = str(info.st_dev)
        if candidate is not None and names & HOLDS:
            candidate["problems"].add("Retention or activity marker inside the build scope")
        if self.measurements is not None and not self.policy.profile.get("_space") and names & HOLDS:
            if owner is parent:
                owner = row(path, "boundary", "keep", "Retention marker")
                owner["volume"] = str(info.st_dev)
                self.rows.append(owner)
            owner.update(status="keep", reason="Active or held output. Check the retention marker.")
            self.policy.gap(path, vendor_marker=names & HOLDS == {".keep"})
            self.policy.excluded.add(path)
            return
        for entry in entries:
            self._check_time(path)
            if len(self.rows) >= MAX_FINDINGS:
                raise ScanLimit(path, f"Folder too large for one report ({MAX_FINDINGS:,} findings)")
            child = path / entry.name
            if child in self.mounts:
                if candidate is not None:
                    candidate["problems"].add("Build crosses a mount boundary")
                self.policy.pin(child)
                self.rows.append(row(child, "boundary", "keep", "Separate mount or filesystem alias"))
                continue
            try:
                # A sensitive name can still reference a disposable output. Inspect
                # the link itself, never its target or the contents of a secret.
                # Windows DirEntry metadata can omit device, file ID and link count.
                # Fetch those from the path without following the final link.
                st = child.lstat() if os.name == "nt" else entry.stat(follow_symlinks=False)
                if candidate is not None and candidate["category"] == "unreal-intermediate":
                    import storage_unreal
                    identities = candidate["identities"]
                    if len(identities) < ACTIVITY_ENTRIES:
                        identities.add((st.st_dev, st.st_ino))
                    else:
                        candidate["problems"].add("Build identity inventory limit exceeded")
                    try:
                        storage_unreal.check_cache_member(child, st, build)
                    except ValueError as exc:
                        candidate["problems"].add(str(exc))
                if entry.name == ".git" and (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
                    self.policy.git_markers.add(child)
                if self.policy.profile.get("_space") and self.metrics is not None and (
                        entry.name in HOLDS or child in self.policy.git_markers):
                    self.policy.profile["_review_cache"].setdefault("ticket_markers", []).append((child, str(st.st_dev)))
                if stat.S_ISLNK(st.st_mode):
                    target = (
                        os.readlink(entry.name, dir_fd=directory)
                        if directory is not None
                        else os.readlink(child)
                    )
                    self.policy.pin(Path(os.path.abspath(path / target)), origin=child)
                if entry.name in HOLDS:
                    owner.update(status="keep", reason="Active, held or shared output")
                    continue
                if (
                    stat.S_ISLNK(st.st_mode)
                    or child in self.policy.excluded
                    or (sensitive(entry.name) and not recovery.database_kind(entry.name))
                ):
                    continue
                if st.st_dev != info.st_dev or getattr(st, "st_file_attributes", 0) & 0x400:
                    if candidate is not None:
                        candidate["problems"].add("Build crosses a filesystem boundary")
                    self.policy.pin(child)
                    self.rows.append(row(child, "boundary", "keep", "Separate filesystem or redirected path"))
                elif stat.S_ISDIR(st.st_mode) and not recovery.database_kind(entry.name):
                    if len(child.parts) - self.root_depth > 128:
                        raise ScanLimit(child, "Folder too deep for one scan (128 levels)")
                    self._walk(child, st, owner)
                elif not self.dependencies_only and stat.S_ISREG(st.st_mode):
                    self._file(child, st, owner)
            except ERRORS as exc:
                if candidate is not None:
                    candidate["problems"].add("Build entry unavailable")
                self.policy.gap(child)
                self.rows.append(row(child, "unavailable", "unknown", _unavailable(exc)))

    def collect(self, *, outputs_only=False):
        policy = self.policy
        # An external configured root may contain a link to a generated run.
        roots = policy.outputs | policy.projects | policy.roots | policy.tasks
        stopped = None
        for root in sorted(roots, key=lambda p: (len(p.parts), p)):
            if stopped:
                self.rows.append(row(root, "unavailable-root", "unknown", "Scan stopped earlier. " + stopped, incomplete=True))
                continue
            self.root_depth = len(root.parts)
            if any(sensitive(part) for part in root.parent.parts) or any(
                root.is_relative_to(p) for p in policy.excluded
            ):
                self.rows.append(row(root, "excluded", "keep", "Sensitive or private root excluded"))
                continue
            try:
                info = root.lstat()
                if stat.S_ISLNK(info.st_mode):
                    policy.pin(Path(os.path.abspath(root.parent / os.readlink(root))))
                    self.rows.append(row(root, "alias", "keep", "Linked scan root skipped"))
                    continue
                if sensitive(root.name):
                    self.rows.append(row(root, "excluded", "keep", "Sensitive root excluded"))
                    continue
                if (info.st_dev, info.st_ino) not in self.dirs:
                    self._walk(root, info)
            except ScanLimit as exc:
                stopped = str(exc)
                policy.gap(root)
                self.rows.append(row(exc.path, "scan-limit", "unknown", stopped, incomplete=True,
                                     scan_root=str(root), entries=self.entries))
            except ERRORS as exc:
                policy.gap(root)
                self.rows.append(row(root, "unavailable-root", "unknown", _unavailable(exc), incomplete=True))
        if self.dependencies_only:
            return
        groups = defaultdict(list)
        for item in self.rows:
            path = Path(item["path"])
            if item["kind"] in {"generated", "cache"}:
                _assess(policy, path, item)
                if item["kind"] == "generated" and item["inventory"]:
                    groups[path.parent].append(item)
            elif item["kind"] in {"task", "workspace", "legacy"} and (hold := policy.hold(path)):
                item.update(status="keep", reason=hold)
        _retention(groups)
        if outputs_only:
            return [r for r in self.rows if r["kind"] == "generated"]
        if stopped:
            return self.rows
        for finding in _duplicates(policy, self.sizes):
            if len(self.rows) >= MAX_FINDINGS:
                path = Path(finding["path"])
                policy.gap(path)
                self.rows.append(row(path, "scan-limit", "unknown",
                                     f"Duplicate report too large ({MAX_FINDINGS:,} findings). "
                                     "Scan smaller subfolders separately.", incomplete=True))
                return self.rows
            self.rows.append(finding)
        if self.scope is not None and (self.build_candidates or self.build_references):
            import build_evidence
            build_evidence.finish(policy, self.build_candidates, self.build_references, self.rows)
        return self.rows


def generated(profile):
    """Marked and legacy outputs with current holds and per-effort retention."""
    cache = profile.get("_scan_cache", {})
    if "generated" in cache:
        return cache["generated"]
    return _Storage(Policy(profile)).collect(outputs_only=True) if profile.get("generated_roots") else []


def dependencies(profile):
    """Direct Git rechecks need fresh links and boundaries, without hashing output or duplicates."""
    cache = profile.get("_scan_cache", {})
    if "policy" in cache:
        return cache["policy"]
    policy = Policy(profile)
    _Storage(policy, dependencies_only=True).collect()
    return policy


def scan(profile):
    import queue_disk_actions

    if (profile.get("cache_files") or profile.get("dependency_rebuilds")) and "_review_cache" not in profile:
        profile = dict(profile, _review_cache={})
    policy = Policy(profile)
    storage = _Storage(policy)
    rows = storage.collect()
    if storage.measurements is not None:
        import queue_space
        rows = queue_space.profile_findings(policy, storage.measurements, rows)
        if profile.get("_storage_review") and profile.get("dependency_reviews"):
            import dependency_evidence
            dependency_evidence.discover(policy, rows)
        if profile.get("_queue_actions"):
            for item in rows:
                if (item["kind"] == "cache-review" and item["status"] == "investigate"
                        and item.get("cache_verified") is True and not item.get("reasons")):
                    item.update(action="retire-cache-file", status="ready",
                                reason="Exact cache file and independent recovery verified")
    if "_scan_cache" in profile:
        profile["_scan_cache"].update(policy=policy, generated=[r for r in rows if r["kind"] == "generated"])
    if profile.get("_queue_actions") and profile.get("dependency_rebuilds"):
        import dependency_rebuild
        rows.extend(dependency_rebuild.offers(policy, rows))
    rows.extend(queue_disk_actions.offers(policy))
    return rows


def recheck_cache_file(row, profile):
    """Repeat discovery, ownership and exact restoration before any future action."""
    if not row.get("cache_verified") or row["kind"] != "cache-review":
        raise ValueError("Missing cache file proof")
    fresh = scan(dict(profile, _review_cache={}, _scan_cache={}))
    expected = {k: v for k, v in row.items()
                if k not in {"id", "fingerprint", "provider", "change", "deferred_until", "worker_revision", "build_retention"}}
    if expected not in fresh:
        raise ValueError("Changed cache file evidence")
    return expected


def apply(row, profile):
    import queue_disk_actions

    if row["action"] == "retire-cache-file":
        return queue_disk_actions.retire_cache_file(row, Policy(profile), recheck_cache_file)

    def recheck(*_):
        if row["action"] == "quarantine":
            import build_retention

            build_retention.require(Path(profile["_state"]).parents[1], row["path"], row.get("build_retention"),
                                    families=profile.get("build_families", []))
        expected = {
            k: v
            for k, v in row.items()
            if k not in {"id", "fingerprint", "provider", "change", "deferred_until", "build_retention"}
        }
        if not expected.get("action") or expected not in scan(profile):
            raise ValueError("Missing or changed disk evidence")
        if profile.get("_revalidate"):
            profile["_revalidate"]()
        return expected

    return queue_disk_actions.execute(recheck(), Policy(profile), recheck)
