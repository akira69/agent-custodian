"""Descriptor-bound, read-only worker volume enrollment, separate from offline roots."""

import hashlib
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path


class Hold(ValueError):
    """A stable reason suitable for a private queue finding."""


def _paths(spec):
    if (
        not isinstance(spec, dict)
        or set(spec) != {"host", "path", "mount", "filesystem_id", "role"}
        or not all(isinstance(v, str) and v.strip() and v.isprintable() for v in spec.values())
        or not all(re.fullmatch("[a-f0-9]{64}", spec[k]) for k in ("host", "filesystem_id"))
    ):
        raise Hold("invalid_enrollment")
    root, mount = Path(spec["path"]), Path(spec["mount"])
    if (
        not root.is_absolute()
        or not root.name
        or ".." in root.parts
        or root.anchor.startswith("//")
        or not root.is_relative_to(mount)
        or str(root) != spec["path"]
        or str(mount) != spec["mount"]
    ):
        raise Hold("invalid_enrollment")
    return root, mount


def overlaps(profile, *paths):
    """Reject ambiguous or overlapping recovery paths before probing any descendants."""
    for spec in profile.get("worker_roots", ()):
        worker = Path(spec["path"])
        for path in paths:
            if (path.anchor != "/" or ".." in path.parts
                    or path.is_relative_to(worker) or worker.is_relative_to(path)):
                return True
    return False


def validate(specs):
    """Validate only configuration here. Probe fresh at the point of use."""
    if not isinstance(specs, list):
        raise Hold("invalid_enrollment")
    roots = []
    for spec in specs:
        root, _ = _paths(spec)
        if any(root.is_relative_to(other) or other.is_relative_to(root) for other in roots):
            raise Hold("overlapping_roots")
        roots.append(root)


def _digest(*values):
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _identifier(path):
    value = Path(path).read_text(encoding="ascii").strip().replace("-", "")
    if not re.fullmatch("[a-f0-9]{32}", value) or not int(value, 16):
        raise Hold("unknown_identity")
    return value


class LinuxProbe:
    def host(self):
        if not sys.platform.startswith("linux") or not hasattr(os, "O_PATH"):
            raise Hold("unsupported_platform")
        return _digest("agent-custodian/worker-host/v1", _identifier("/etc/machine-id"))

    def boot_id(self):
        return _identifier("/proc/sys/kernel/random/boot_id")

    def mountinfo(self):
        return os.fsdecode(Path("/proc/self/mountinfo").read_bytes()).split("\n")[:-1]

    def mount_id(self, fd):
        with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as stream:
            for line in stream:
                if line.startswith("mnt_id:"):
                    return int(line.split()[1])
        raise Hold("unknown_identity")


def _table(probe, root, boundary):
    table = {}
    for line in probe.mountinfo():
        fields = line.split(" ")
        number, dev, origin, point = int(fields[0]), fields[2], fields[3], fields[4]
        mount = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), point))
        separator = fields.index("-", 6)
        if len(fields) < separator + 4:
            raise Hold("unknown_identity")
        kind, source = fields[separator + 1:separator + 3]
        if number <= 0 or number in table or not mount.is_absolute():
            raise Hold("unknown_identity")
        if mount != boundary and (mount.is_relative_to(root) or mount in root.parents and mount != Path("/")):
            raise Hold("unexpected_mount")
        table[number] = (mount, dev, origin, kind, source)
    return table


def _volume(probe, fd, st, number, table, boundary):
    if number not in table or table[number][0] != boundary:
        raise Hold("mount_missing")
    _, dev, origin, kind, source = table[number]
    # Bind the dataset only on ZFS. Preserve existing v1 fingerprints.
    extra = ()
    if kind == "zfs":
        if (origin != "/" or source in {"none", "unknown"} or len(source) > 255
                or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:-]*(?:/[A-Za-z0-9_.:-]+)*", source)
                or any(part in {".", ".."} for part in source.split("/"))):
            raise Hold("unknown_identity")
        extra = (source,)
    elif kind not in {"ext4", "xfs", "btrfs"}:
        raise Hold("unsupported_filesystem")
    fsid = getattr(os.fstatvfs(fd), "f_fsid", None)
    if not fsid or not st.st_ino or not st.st_dev or f"{os.major(st.st_dev)}:{os.minor(st.st_dev)}" != dev:
        raise Hold("unknown_identity")
    return _digest(probe.boot_id(), number, dev, origin, kind, fsid, st.st_ino, *extra)


@contextmanager
def _open(root, boundary, probe, expected):
    """Verify each component before opening the next. Never follow a redirect."""
    table = _table(probe, root, boundary)
    flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        parent_id = device = None
        lineage = []
        for path in (*reversed(root.parents), root):
            if path.name:
                child = os.open(path.name, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            number = probe.mount_id(fd)
            if number not in table:
                raise Hold("unknown_identity")
            st = os.fstat(fd)
            if path == boundary:
                volume = _volume(probe, fd, st, number, table, boundary)
                device = st.st_dev
                if expected is not None and volume != expected:
                    raise Hold("mount_changed")
            elif parent_id is not None and number != parent_id:
                raise Hold("unexpected_mount")
            if device is not None:
                if st.st_dev != device:
                    raise Hold("unexpected_mount")
                if not st.st_ino:
                    raise Hold("unknown_identity")
                lineage.append(st.st_ino)
            parent_id = number
        kind, source = table[number][-2:]
        pool = _digest("zfs-pool", source.partition("/")[0]) if kind == "zfs" else None
        yield volume, (number, device, st.st_ino), tuple(lineage), fd, pool
    finally:
        os.close(fd)


@contextmanager
def pinned(spec, probe=None):
    """Keep the O_PATH directory open for descriptor-relative reads. Discard on error."""
    root, boundary = _paths(spec)
    probe = probe or LinuxProbe()
    if probe.host() != spec["host"]:
        raise Hold("host_changed")
    with _open(root, boundary, probe, spec["filesystem_id"]) as (volume, identity, lineage, fd, pool):
        result = {
            "host": spec["host"],
            "root": str(root),
            "boundary": str(boundary),
            "volume": boundary.name or "system",
            "filesystem_id": volume,
            "role": spec["role"],
            "identity": identity,
            "lineage": lineage,
            "hold": "",
        }
        if pool:
            result["pool_id"] = pool
        yield result, fd
        with _open(root, boundary, probe, volume) as (_, current, ancestors, _fd, _pool):
            if current != identity or ancestors != lineage:
                raise Hold("root_changed")


def check_disjoint(roots):
    """Compare physical ancestors. A second mount may hide ancestors above a bind."""
    mounts, leaves, directories = {}, set(), set()
    for root in roots:
        number, device, inode = root["identity"]
        lineage = {(device, ancestor) for ancestor in root["lineage"]}
        if (
            mounts.setdefault(device, number) != number
            or (device, inode) in directories
            or leaves.intersection(lineage)
        ):
            raise Hold("overlapping_roots")
        directories.update(lineage)
        leaves.add((device, inode))


def resolve(spec: dict, probe=None) -> dict:
    try:
        with pinned(spec, probe) as (result, _):
            return result
    except Hold as exc:
        reason = str(exc)
    except (OSError, ValueError, IndexError, OverflowError):
        reason = "root_unavailable_or_unsafe"
    return {
        "host": "",
        "root": "",
        "boundary": "",
        "volume": "",
        "filesystem_id": "",
        "role": "",
        "hold": reason,
    }


def describe(path, mount, role, probe=None):
    """Produce a proposed private entry only. Never update a profile."""
    probe = probe or LinuxProbe()
    spec = {
        "host": probe.host(),
        "path": str(path),
        "mount": str(mount),
        "role": role,
        "filesystem_id": "0" * 64,
    }
    root, boundary = _paths(spec)
    with _open(root, boundary, probe, None) as (volume, _, _, _fd, _pool):
        spec["filesystem_id"] = volume
    return spec
