"""Shared safety checks for queue storage, recovery and project instructions."""

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import agent_cleanup
import inventory
import multica_inventory
import recovery
import run_archive

ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)
HOLDS = {".active", ".shared", ".keep", ".lock", ".pending", ".pin", ".hold", ".in-progress"}
SECRETS = {
    ".gnupg",
    ".kube",
    ".docker",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "secrets",
    ".secrets",
    ".password-store",
    ".azure",
    ".config",
    "keychains",
    ".git-credentials",
    "id_rsa",
    "id_ed25519",
}
VM = {".qcow", ".qcow2", ".vdi", ".vmdk", ".vhd", ".vhdx", ".img", ".raw"}
MODELS = {".gguf", ".safetensors", ".pt", ".pth", ".onnx", ".ckpt"}
OUTPUT = {".bin", ".log", ".txt", ".json", ".zip", ".tar", ".gz", ".zst", ".tgz", ".out", ".trace", ".whl"}


def sensitive(name):
    name = name.casefold()
    return name in SECRETS or bool(recovery._sensitive(name)) or name.endswith((".pfx", ".p12", ".kdbx"))


def marked(path):
    return any(os.path.lexists(path / name) for name in HOLDS | {".archive-ready"})


def row(path, kind, status, reason, **extra):
    return dict(
        path=str(path),
        kind=kind,
        name=path.name,
        status=status,
        reason=reason,
        group=str(path),
        volume="",
        action="",
        bytes=0,
        savings=0,
        **extra,
    )


def mount_points():
    """Avoid traversing even same-device Linux bind mounts in the advisory walk."""
    if not sys.platform.startswith("linux"):
        return set()
    paths = set()
    for line in Path("/proc/self/mountinfo").read_bytes().splitlines():
        entry = line.split(b" ")[4]
        unescaped = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), entry)
        paths.add(Path(os.fsdecode(unescaped)))
    return paths


def in_repository(path):
    for parent in path.parents:
        marker = parent / ".git"
        try:
            info = marker.lstat()
        except FileNotFoundError:
            if (parent / "HEAD").is_file() and (parent / "objects").is_dir():
                return True
            continue
        if not stat.S_ISDIR(info.st_mode) or any(marker.iterdir()):
            return True
    return False


ACTIVITY_ENTRIES = 200_000
ACTIVITY_READ_BYTES = 64 << 20
ACTIVITY_FDINFO_BYTES = 4096
ACTIVITY_LINE_BYTES = 8192


def review_idle(*paths, identities=frozenset()):
    """Check names and inventoried inodes without walking candidate trees."""
    if not sys.platform.startswith("linux"):
        return False
    roots = tuple(os.fsencode(path) for path in paths)
    # Btrfs subvolume devices and the devices in proc mapping records can
    # differ for the same inode. Keep ambiguous cross-device matches held.
    inodes = {inode for _, inode in identities if inode}
    entries, read_bytes = ACTIVITY_ENTRIES, ACTIVITY_READ_BYTES

    def inside(target, root):
        return target == root or target.startswith(root.rstrip(b"/") + b"/")

    def touches(raw):
        target = raw.removesuffix(b" (deleted)")
        return any(inside(target, root) for root in roots)

    def activity_lines(stream):
        nonlocal entries, read_bytes
        while line := stream.readline(min(ACTIVITY_LINE_BYTES, read_bytes) + 1):
            entries -= 1
            read_bytes -= len(line)
            if (entries < 0 or read_bytes < 0 or len(line) > ACTIVITY_LINE_BYTES
                    or not line.endswith(b"\n")):
                raise ValueError("Process activity read limit exceeded")
            yield line

    def mount_table():
        mounts = {}
        with Path("/proc/self/mountinfo").open("rb") as table:
            for line in activity_lines(table):
                before, separator, after = line.partition(b" - ")
                if not separator:
                    raise ValueError("Process mount metadata unavailable")
                device, origin, point = before.split()[2:5]
                origin, point = (
                    re.sub(rb"\\([0-7]{3})", lambda match: bytes([int(match[1], 8)]), field)
                    for field in (origin, point)
                )
                kind = after.split()[0]
                if not origin.startswith(b"/") or not point.startswith(b"/"):
                    raise ValueError("Process mount path unavailable")
                # Stacked mounts at a single path make its backing path ambiguous.
                mounts[point] = None if point in mounts else (device, kind, origin)
        if b"/" not in mounts:
            raise ValueError("Process root mount unavailable")
        return mounts

    def backing_paths(target, mounts):
        nonlocal entries
        if not target.startswith(b"/") or os.path.normpath(target) != target:
            raise ValueError("Process path unavailable")
        point = target
        while True:
            entries -= 1
            if entries < 0:
                raise ValueError("Process activity read limit exceeded")
            if point in mounts:
                if mounts[point] is None:
                    raise ValueError("Process mount path ambiguous")
                device, kind, origin = mounts[point]
                relative = target[len(point):].lstrip(b"/")
                yield device, kind, os.path.join(origin, relative).rstrip(b"/") or b"/"
            if point == b"/":
                break
            point = point.rpartition(b"/")[0] or b"/"

    def recorded_inode(fdinfo):
        nonlocal read_bytes
        with fdinfo.open("rb") as stream:
            data = stream.read(min(ACTIVITY_FDINFO_BYTES, read_bytes) + 1)
        read_bytes -= len(data)
        if read_bytes < 0 or len(data) > ACTIVITY_FDINFO_BYTES:
            raise ValueError("Process activity read limit exceeded")
        for line in data.splitlines():
            if line.startswith(b"ino:"):
                inode = int(line[4:])
                if inode > 0:
                    return inode
        raise ValueError("Process handle inode unavailable")

    def descriptor_touches(link, fdinfo):
        target = os.readlink(os.fsencode(link))
        if touches(target):
            return True
        if not inodes or not target.startswith(b"/"):
            return False
        try:
            return recorded_inode(fdinfo) in inodes
        except FileNotFoundError as exc:
            # A descriptor can close between readlink and fdinfo. If
            # the link still exists, missing metadata is a visibility gap.
            os.readlink(link)
            raise ValueError("Process descriptor metadata unavailable") from exc

    try:
        mounts = mount_table()
        locations = [next(backing_paths(root, mounts)) for root in roots]
        namespace = os.readlink("/proc/self/ns/mnt")
        with os.scandir("/proc") as processes:
            for process in processes:
                entries -= 1
                if entries < 0:
                    return False
                if not process.name.isdecimal():
                    continue
                proc = Path(process.path)
                try:
                    same_namespace = False
                    for name in ("cwd", "root", "exe"):
                        entries -= 1
                        if entries < 0:
                            return False
                        try:
                            target = os.readlink(os.fsencode(proc / name))
                        except FileNotFoundError:
                            continue
                        if touches(target) or target.endswith(b" (deleted)"):
                            return False
                        if not same_namespace:
                            if os.readlink(proc / "ns/mnt") != namespace:
                                return False
                            same_namespace = True
                        # An overmount can hide a process's original path.
                        # Check mount ancestors using local proc metadata.
                        for device, kind, backing in backing_paths(target, mounts):
                            for root_device, root_kind, root in locations:
                                same_fs = device == root_device or kind == root_kind == b"btrfs"
                                if same_fs and inside(backing, root):
                                    return False
                    with os.scandir(proc / "fd") as descriptors:
                        for descriptor in descriptors:
                            entries -= 1
                            if entries < 0:
                                return False
                            try:
                                if descriptor_touches(descriptor.path, proc / "fdinfo" / descriptor.name):
                                    return False
                            except FileNotFoundError:
                                continue
                    with (proc / "maps").open("rb") as mappings:
                        for line in activity_lines(mappings):
                            fields = line.split(None, 5)
                            if len(fields) == 6 and touches(fields[5][:-1].replace(b"\\012", b"\n")):
                                return False
                            if inodes and int(fields[4]) in inodes:
                                return False
                except (FileNotFoundError, ProcessLookupError):
                    if proc.exists():
                        return False
    except (OSError, ValueError, OverflowError, IndexError):
        return False
    return True


class Policy:
    def __init__(self, profile):
        self.profile = profile
        self.state = Path(profile["_state"]).parents[1]
        self.tasks = set(map(Path, profile.get("task_roots", ())))
        self.outputs = set(map(Path, profile.get("generated_roots", ())))
        self.projects = set(map(Path, profile.get("repositories", ())))
        self.roots = set(map(Path, profile.get("roots", ())))
        self.pins = {self.state}
        for key in ("protected_paths", "managed_roots", "task_roots"):
            self.pins.update(Path(p).resolve() for p in profile.get(key, ()))
        self.cache_files = {Path(r["path"]): r for r in profile.get("cache_files", [])}
        for record in self.cache_files.values():
            self.pins.update(Path(record[k]) for k in ("copy_root", "selection", "extensions") if k in record)
        for record in profile.get("directory_archives", ()):
            source = Path(record["path"])
            self.pins.update({source, source.resolve()})
        self.excluded = {self.state}
        for record in profile.get("dependency_rebuilds", ()):
            cache = Path(record["cache"])
            locations = {cache, cache.resolve()}
            self.pins.update(locations)
            self.excluded.update(locations)
        if "archive" in profile:
            config = profile["archive"]
            self.excluded.update(map(Path, (config["mount"], config["key_file"])))
            self.pins.update(map(Path, config.get("independent_roots", ())))
            self.pins.update(self.excluded)
        self.dependency_gap = False
        self.vendor_gaps = set()
        self.other_gap = False
        self.comparison_pins = {}
        self.git_markers = set()
        self.missing = False
        self.pin_parents = None
        try:
            self.pins.update(agent_cleanup.protected_paths(None, metadata_only=True))
            enrolled = inventory.multica_roots(self.state)
            self.pins.update(enrolled)
            if profile.get("multica"):
                self.tasks.update(enrolled)
        except ERRORS:
            self.missing = True
        try:
            self.cwds = agent_cleanup.process_cwds()
        except ERRORS:
            self.cwds = None

    def checkout_scope(self, path):
        # Removing any configured root would make the next scan incomplete and block restore.
        return any(p in self.roots for p in path.parents) and not any(
            root.is_relative_to(path) for root in self.roots | self.outputs | self.tasks | self.projects
        )

    def pin(self, path, *, origin=None):
        if origin is not None and self.profile.get("dependency_reviews"):
            if path not in self.pins or path in self.comparison_pins:
                self.comparison_pins.setdefault(path, set()).add(origin)
        else:
            self.comparison_pins.pop(path, None)
        self.pins.add(path)
        self.pin_parents = None

    def gap(self, path, *, vendor_marker=False):
        self.dependency_gap = True
        if vendor_marker and self.profile.get("dependency_reviews"):
            self.vendor_gaps.add(path)
            self.pin(path, origin=path / ".keep")
        else:
            self.other_gap = True
            self.pin(path)

    def _comparison_pin(self, pin, roots):
        origins = self.comparison_pins.get(pin)
        return origins and any(
            pin != root and pin.is_relative_to(root) and all(o.is_relative_to(root) for o in origins)
            for root in roots
        )

    def hold(self, path, *, comparison_roots=()):
        if self.cwds is not None and agent_cleanup.in_use(str(path), self.cwds):
            return "Active process in this path"
        if self.dependency_gap and (not comparison_roots or self.other_gap or not self.vendor_gaps or any(
            not any(gap != root and gap.is_relative_to(root) for root in comparison_roots) for gap in self.vendor_gaps
        )):
            return "Incomplete dependency coverage. Check inaccessible paths and rescan."
        if self.missing or self.cwds is None:
            return "Session or process visibility unavailable"
        # Construct once, after traversal adds all observed link dependencies.
        if self.pin_parents is None:
            self.pin_parents = {ancestor for pin in self.pins for ancestor in pin.parents}
        pinned = path in self.pins or path in self.pin_parents or any(p in self.pins for p in path.parents)
        if pinned and (not comparison_roots or any(
            not self._comparison_pin(pin, comparison_roots)
            for pin in self.pins if path.is_relative_to(pin) or pin.is_relative_to(path)
        )):
            return "Protected path, dependency, managed task or session"
        if any(
            sensitive(part)
            or part.casefold()
            in {
                ".codex",
                ".claude",
                ".cursor",
                ".copilot",
                ".multica",
                ".worktrees",
                "models",
                "runtime",
                "services",
            }
            or part.casefold().startswith("multica-")
            or part.endswith(".worktrees")
            for part in path.parts
        ):
            return "Protected agent, service or sensitive data"
        return ""

    def check(self, path, *, idle=False, cache_file=False):
        if self.hold(path) or os.name != "posix" or path.resolve() != path:
            raise ValueError("Unverified path, ownership, activity or dependencies")
        inventory.guard_multica(self.state, path)
        for parent in path.parents:
            info = parent.lstat()
            if (
                info.st_uid not in {0, os.getuid()}
                or info.st_mode & 0o022
                and not info.st_mode & stat.S_ISVTX
                or marked(parent)
            ):
                raise ValueError("Untrusted or held parent")
        if path.parent.stat().st_uid != os.getuid():
            raise ValueError("Parent ownership uncertain")
        if idle:
            inventory.require_local(self.state, path.parent if cache_file else path)
            if in_repository(path):
                raise ValueError("Repository output requires separate review")
            recovery._idle(path)


def check_entry(path, expected):
    info = multica_inventory.checked(path)
    if (
        run_archive.stamp(info) != run_archive.stamp(expected)
        or info.st_mode & 0o022
        or not recovery._plain_metadata(path, info)
    ):
        raise ValueError("Changed path, unsupported ownership or metadata")
