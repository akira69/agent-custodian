"""Sealed, descriptor-bound inventory for independently recoverable directories."""

import hashlib
import os
import re
import stat
import sys
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from pathlib import Path

import inventory as enrollment_state
import queue_archive_io as transport
import queue_core
import recovery
import run_archive
import worker_roots
from queue_disk_policy import HOLDS, in_repository, marked, review_idle, sensitive

MAX_MEMBERS = run_archive.MAX_MEMBERS
MAX_BYTES = run_archive.MAX_BYTES
MAX_CATALOG = 128 << 20
MAX_DEPTH = 128
ARCHIVE_LOCKFILES = {"cargo.lock", "deno.lock", "gemfile.lock", "pdm.lock", "poetry.lock", "uv.lock", "yarn.lock"}
# A key label can have an arbitrarily long prefix. Match its finite ending
# so an armor delimiter remains detectable across any read boundary.
PRIVATE_KEY_MARKERS = (
    b"PRIVATE KEY-----", b"PRIVATE KEY BLOCK-----",
    b"PuTTY-User-Key-File-2:", b"PuTTY-User-Key-File-3:",
)
PRIVATE_KEY_OVERLAP = max(map(len, PRIVATE_KEY_MARKERS)) - 1


def contains_private_key_marker(data):
    return any(marker in data for marker in PRIVATE_KEY_MARKERS)


def _canonical(value):
    if not isinstance(value, str) or not value.isprintable():
        raise ValueError("Expected a canonical directory path")
    path = Path(value)
    if path.anchor != "/" or not path.name or str(path) != value or ".." in path.parts:
        raise ValueError("Expected a canonical directory path")
    return path


def _overlaps(path, other):
    return path.is_relative_to(other) or other.is_relative_to(path)


def _protect(root, profile, *, live=False):
    config = profile["archive"]
    blocked = [config[key] for key in ("mount", "destination", "key_file", "historical_key_file") if key in config]
    for role in ("protected_paths", "generated_roots", "managed_roots", "task_roots"):
        blocked.extend(profile.get(role, ()))
    if profile.get("_state"):
        state = Path(profile["_state"])
        blocked.append(state.parents[1] if state.parent.name == "queue" else state)
    if worker_roots.overlaps(profile, root) or any(
        _overlaps(root, Path(path)) or (live and _overlaps(root, Path(path).resolve())) for path in blocked
    ):
        raise ValueError("Directory source overlaps a protected, generated, managed or archive path")


def validate(profile):
    sources = profile["directory_archives"]
    if not isinstance(sources, list) or len(sources) > 1000 or not profile.get("archive"):
        raise ValueError("Directory archives require an archive configuration and a bounded source list")
    paths = set()
    for source in sources:
        if (not isinstance(source, dict) or source.keys() - {"path", "kind", "publisher_fingerprint"}
                or source.get("kind") not in ("checkout", "release")):
            raise ValueError("Expected a release or checkout directory enrollment")
        root = _canonical(source.get("path"))
        fingerprint = source.get("publisher_fingerprint")
        if "publisher_fingerprint" in source and (
            source["kind"] != "release" or not isinstance(fingerprint, str)
            or not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", fingerprint)
        ):
            raise ValueError("Expected an independently pinned OpenPGP release fingerprint")
        if any(_overlaps(root, other) for other in paths):
            raise ValueError("Directory archive sources overlap")
        paths.add(root)
        _protect(root, profile)


def enrollment(root, profile):
    validate(profile)
    for source in profile["directory_archives"]:
        if source["path"] == str(root):
            return source
    raise ValueError("Directory source is not enrolled")


def _source_policy(root, profile):
    enrollment(root, profile)
    _protect(root, profile, live=True)
    if profile.get("_state"):
        state = Path(profile["_state"])
        enrollment_state.guard_multica(state.parents[1] if state.parent.name == "queue" else state, root)
    if in_repository(root):
        raise ValueError("Use a standalone checkout or release outside other repositories")
    queue_core._outside_repo(root)
    if any(marked(parent) for parent in root.parents):
        raise ValueError("Directory source has a held parent")
    transport.private_key(Path(profile["archive"]["key_file"]))


@contextmanager
def _root(path):
    _canonical(str(path))
    if not sys.platform.startswith("linux"):
        raise ValueError("Directory evidence requires Linux mount identities")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            new_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = new_fd
        yield fd
    finally:
        os.close(fd)


def _stamp(info):
    return [*run_archive.stamp(info), info.st_uid, info.st_gid, info.st_nlink]


def _hash(stream, size, stop_at=None):
    digest = hashlib.sha256()
    tail = b""
    remaining = size
    while remaining:
        if stop_at is not None and time.monotonic() >= stop_at:
            raise ValueError("Directory inventory exceeded its time budget")
        block = stream.read(min(remaining, 1 << 20))
        if not block:
            raise ValueError("File size changed while hashing")
        data = tail + block
        if contains_private_key_marker(data):
            raise ValueError("Directory contains private key material")
        tail = data[-PRIVATE_KEY_OVERLAP:]
        digest.update(block)
        remaining -= len(block)
    if stream.read(1):
        raise ValueError("File size changed while hashing")
    return digest.hexdigest()


def _hold_name(name, relative):
    folded = name.casefold()
    if (folded in HOLDS | {".archive-ready", "locked"} or name in recovery.OPERATIONS
            or (folded.endswith(".lock") and (".git" in relative.parts or folded not in ARCHIVE_LOCKFILES))):
        raise ValueError("Directory contains a live lock or hold marker")
    if folded != ".git" and not folded.endswith(".app") and sensitive(folded):
        raise ValueError("Directory contains a sensitive path")


def _admissible(info):
    if (info.st_uid != os.geteuid() or info.st_gid != os.getegid() or info.st_mode & 0o7000
            or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode))
            or (not stat.S_ISLNK(info.st_mode) and info.st_mode & 0o022)):
        raise ValueError("Directory contains unsupported ownership, permissions or file type")


@contextmanager
def _open(parent, name, info, mount_id):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if stat.S_ISDIR(info.st_mode):
        flags |= os.O_DIRECTORY
    fd = os.open(name, flags, dir_fd=parent)
    try:
        if _stamp(os.fstat(fd)) != _stamp(info) or worker_roots.LinuxProbe().mount_id(fd) != mount_id:
            raise ValueError("Entry changed or crossed a mount")
        yield fd
        if _stamp(os.fstat(fd)) != _stamp(info):
            raise ValueError("Entry changed during inventory")
    finally:
        os.close(fd)


def _record(info):
    kind = "directory" if stat.S_ISDIR(info.st_mode) else "file" if stat.S_ISREG(info.st_mode) else "symlink"
    return {"type": kind, "mode": info.st_mode, "uid": info.st_uid, "gid": info.st_gid, "mtime_ns": info.st_mtime_ns}


def _resolve(links, entries, root, name):
    parts = [*Path(name).parts[:-1]]
    pending = deque([Path(name).name])
    expansions = 0
    while pending:
        part = pending.popleft()
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise ValueError("Link escapes the archive source")
            parts.pop()
            continue
        target_name = "/".join([*parts, part])
        entry = entries.get(target_name)
        if entry is None:
            raise ValueError("Link target is absent from the archive source")
        if target_name in links:
            expansions += 1
            if expansions > 40:
                raise ValueError("Link chain is cyclic or too deep")
            target = links[target_name]
            if target.startswith("/"):
                if target == root:
                    target = "."
                elif target.startswith(root + "/"):
                    target = target[len(root) + 1:]
                else:
                    raise ValueError("Link escapes the archive source")
                parts.clear()
            pending.extendleft(reversed(target.split("/")))
        else:
            if pending and entry["type"] != "directory":
                raise ValueError("Link crosses a non-directory archive entry")
            parts.append(part)


def _groups(entries, stamps):
    groups = defaultdict(list)
    for name, stamp in stamps.items():
        if entries[name]["type"] != "directory" and stamp[-1] > 1:
            groups[tuple(stamp[3:5])].append(name)
    external = {}
    for names in groups.values():
        names.sort()
        representative = names[0]
        extra = stamps[representative][-1] - len(names)
        if extra < 0 or any(stamps[name][-1] != stamps[representative][-1] for name in names):
            raise ValueError("Hard-link membership changed")
        if extra:
            external[representative] = extra
        if len(names) > 1:
            for name in names:
                entries[name]["hardlink"] = representative
    return external


class _Inventory:
    def __init__(self, mount_id, device, build_budget=None, stop_at=None):
        self.mount_id = mount_id
        self.build_budget = build_budget
        self.stop_at = stop_at
        self.device = device
        self.entries = {}
        self.stamps = {}
        self.links = {}
        self.total = 0
        self.catalog_bytes = 0

    def visit(self, parent, name, relative, info, depth):
        if self.stop_at is not None and time.monotonic() >= self.stop_at:
            raise ValueError("Directory inventory exceeded its time budget")
        if depth > MAX_DEPTH or len(self.entries) >= MAX_MEMBERS:
            raise ValueError("Directory member or depth limit exceeded")
        _admissible(info)
        if info.st_dev != self.device:
            raise ValueError("Directory entry crosses a filesystem")
        self.stamps[relative] = _stamp(info)
        entry = self.entries[relative] = _record(info)
        if entry["type"] == "symlink":
            target = os.readlink(name, dir_fd=parent)
            if (not target.isprintable() or "\\" in target or ":" in target or target.startswith("//")
                    or os.listxattr(f"/proc/self/fd/{parent}/{name}", follow_symlinks=False)
                    or _stamp(os.stat(name, dir_fd=parent, follow_symlinks=False)) != self.stamps[relative]):
                raise ValueError("Unsupported or changing link")
            entry["target"] = self.links[relative] = target
            entry["size"] = info.st_size
        else:
            if entry["type"] == "file":
                self.total += info.st_size
                limit = MAX_BYTES if self.build_budget is None else min(self.build_budget, MAX_BYTES)
                if self.total > limit:
                    raise ValueError("Directory logical size limit exceeded")
            with _open(parent, name, info, self.mount_id) as fd:
                if os.listxattr(fd):
                    raise ValueError("Directory contains ACLs or extended metadata")
                if entry["type"] == "directory":
                    with os.scandir(fd) as children:
                        for child in children:
                            rel = str(Path(relative) / child.name)
                            path = transport._safe(rel)
                            child_info = child.stat(follow_symlinks=False)
                            completion = (self.build_budget is not None and rel == ".archive-ready"
                                          and stat.S_ISREG(child_info.st_mode) and child_info.st_size == 0)
                            if not completion:
                                _hold_name(child.name, path)
                            self.visit(fd, child.name, rel, child_info, depth + 1)
                else:
                    entry["size"] = info.st_size
                    with os.fdopen(os.dup(fd), "rb") as stream:
                        entry["sha256"] = (_hash(stream, info.st_size) if self.stop_at is None
                                           else _hash(stream, info.st_size, self.stop_at))
        self.catalog_bytes += len(queue_core._json([relative, entry, self.stamps[relative]]))
        if self.catalog_bytes > MAX_CATALOG:
            raise ValueError("Directory catalog size limit exceeded")


def _identity(root, fd, mount):
    info = os.fstat(fd)
    return {"path": str(root), "device": info.st_dev, "inode": info.st_ino, "mount": mount}


@contextmanager
def pinned(root, snapshot):
    """Open only the root bound to a complete inventory."""
    root = Path(root)
    with _root(root) as fd:
        if (snapshot.get("holds") or _identity(root, fd, transport._mount(fd)) != snapshot["source_identity"]
                or _stamp(os.fstat(fd)) != snapshot["source_stamps"]["."]):
            raise ValueError("Directory root or mount changed after inventory")
        yield fd
        if (_stamp(root.lstat()) != snapshot["source_stamps"]["."]
                or _identity(root, fd, transport._mount(fd)) != snapshot["source_identity"]):
            raise ValueError("Directory root or mount changed after inventory")


@contextmanager
def member(root_fd, snapshot, name, *, directory=False):
    """Open a sealed regular file or directory. Never follow a link."""
    path = transport._safe(name)
    stamps = snapshot["source_stamps"]
    mount = snapshot["source_identity"]["mount"][0]
    kind = "directory" if directory else "file"
    if snapshot["entries"].get(name, {}).get("type") != kind:
        raise ValueError("Member type differs from inventory")
    fd = os.dup(root_fd)
    try:
        for i, component in enumerate(path.parts, 1):
            relative = Path(*path.parts[:i]).as_posix()
            info = os.stat(component, dir_fd=fd, follow_symlinks=False)
            if _stamp(info) != stamps[relative] or stat.S_ISLNK(info.st_mode):
                raise ValueError("Directory member changed after inventory")
            with _open(fd, component, info, mount) as child:
                replacement = os.dup(child)
            os.close(fd)
            fd = replacement
        yield fd
        if _stamp(os.fstat(fd)) != stamps[name]:
            raise ValueError("Directory member changed after inventory")
    finally:
        os.close(fd)


def _recheck(fd, relative, snapshot):
    stamps = snapshot["source_stamps"]
    mount = snapshot["source_identity"]["mount"][0]
    if _stamp(os.fstat(fd)) != stamps[relative]:
        raise ValueError("Directory changed after inventory")
    with os.scandir(fd) as children:
        for child in children:
            name = str(Path(relative) / child.name)
            info = child.stat(follow_symlinks=False)
            if _stamp(info) != stamps.get(name):
                raise ValueError("Directory member changed after inventory")
            if not stat.S_ISLNK(info.st_mode):
                with _open(fd, child.name, info, mount) as handle:
                    if stat.S_ISDIR(info.st_mode):
                        _recheck(handle, name, snapshot)
    if _stamp(os.fstat(fd)) != stamps[relative]:
        raise ValueError("Directory changed after inventory")


def recheck(root, snapshot, profile=None):
    """Check live source binding, membership, metadata, mounts and optional activity again."""
    root = Path(root)
    if profile is not None:
        _source_policy(root, profile)
        identities = {tuple(stamp[3:5]) for stamp in snapshot["source_stamps"].values()}
        # Close the inventory's own descriptors before looking for active handles.
        if not review_idle(root, identities=identities):
            raise ValueError("Directory is active or process visibility is incomplete")
    with pinned(root, snapshot) as fd:
        _recheck(fd, ".", snapshot)


def inventory(root, policy=None, *, link_root=None, build_budget=None, stop_at=None):
    """Seal an enrolled source or inspect private scratch using the original link root."""
    root = Path(root)
    result = {"version": 1, "entries": {}, "source_identity": {}, "manifest_digest": None,
              "source_stamps": {}, "external_links": {}, "logical_bytes": 0, "holds": []}
    try:
        if policy is not None:
            _source_policy(root, policy)
            if link_root is not None:
                raise ValueError("Enrolled source links must resolve within the source")
            if not review_idle(root):
                raise ValueError("Directory is active or process visibility is incomplete")
        anchor = _canonical(str(link_root if link_root is not None else root))
        _hold_name(root.name, Path("."))
        with _root(root) as fd:
            mount = transport._mount(fd)
            if mount[3] not in transport.LOCAL:
                raise ValueError("Directory evidence requires verified local storage")
            info = os.fstat(fd)
            collection = _Inventory(mount[0], info.st_dev, build_budget, stop_at)
            collection.visit(fd, ".", ".", info, 0)
            for name in collection.links:
                _resolve(collection.links, collection.entries, str(anchor), name)
            external = _groups(collection.entries, collection.stamps)
            entries = dict(sorted(collection.entries.items()))
            snapshot = dict(result, entries=entries, source_identity=_identity(root, fd, mount),
                            manifest_digest=queue_core._digest(entries), source_stamps=collection.stamps,
                            external_links=external, logical_bytes=collection.total)
            if len(queue_core._json(snapshot)) > MAX_CATALOG:
                raise ValueError("Directory catalog size limit exceeded")
        recheck(root, snapshot, policy)
        return snapshot
    except ValueError as exc:
        result["holds"].append(str(exc))
    except (KeyError, OSError, RuntimeError, TypeError):
        result["holds"].append("Directory evidence is unavailable or changed")
    return result


def capacity(snapshot, stage, scratch, share_fd):
    """Reserve room for expanded logical data at each independent write location."""
    members = len(snapshot["entries"]) if "entries" in snapshot else snapshot["member_count"]
    estimate = snapshot["logical_bytes"] + members * 8192 + snapshot.get("catalog_bytes", 0) + (1 << 20)
    needed = {"stage": 2 * estimate, "scratch": 4 * estimate, "share": estimate if share_fd is not None else 0}
    devices = defaultdict(list)
    for role, location in (("stage", stage), ("scratch", scratch), ("share", share_fd)):
        if location is None:
            continue
        info = os.fstat(location) if isinstance(location, int) else os.stat(location)
        usage = os.statvfs(location)
        if usage.f_frsize <= 0 or usage.f_bavail <= 0:
            raise ValueError(f"Unknown or exhausted {role} capacity")
        devices[info.st_dev].append((role, usage.f_bavail * usage.f_frsize))
    for members in devices.values():
        if min(free for _, free in members) < sum(needed[role] for role, _ in members):
            raise ValueError("Insufficient directory stage, scratch or share capacity")
    return needed
