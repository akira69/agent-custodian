"""Bounded, descriptor-relative filesystem reads for the pre-package check."""
import ctypes
import hashlib
import json
import os
import stat
import struct
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path

import worker_roots
from queue_accounting import monitor_bytes
from queue_archive_io import LOCAL as LINUX_FILESYSTEMS
from scheduled_review import LocalMounts

MAX_DEPTH = 48
MAX_ENTRIES = 150_000
MAX_HASH_BYTES = 32 << 30
MAX_ATTRIBUTE = 64 << 20
MAX_ATTRIBUTES = 64 << 10
METADATA_BYTES = 1 << 20
PROTECTED = {".active", ".keep", ".git"}
PROOF_RESERVED = PROTECTED | {".env", ".ssh", ".aws"}


class Hold(ValueError):
    pass


def signature(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_ctime_ns, info.st_mtime_ns)


def architectures(fd, size):
    """Read bounded Mach-O headers from a checked executable descriptor."""
    header = os.pread(fd, min(size, 8 + 32 * 32), 0)
    if len(header) < 8:
        return ()
    magic = int.from_bytes(header[:4], "big")
    names = {7: "i386", 12: "arm", 0x01000007: "x86_64", 0x0100000C: "arm64"}
    thin = {0xFEEDFACE: ">", 0xFEEDFACF: ">", 0xCEFAEDFE: "<", 0xCFFAEDFE: "<"}
    if magic in thin:
        if size < (32 if magic in {0xFEEDFACF, 0xCFFAEDFE} else 28):
            return ()
        cpu = struct.unpack_from(thin[magic] + "I", header, 4)[0]
        return (names[cpu],) if cpu in names else ()
    fat = {0xCAFEBABE: (">", "IIIII"), 0xBEBAFECA: ("<", "IIIII"),
           0xCAFEBABF: (">", "IIQQII"), 0xBFBAFECA: ("<", "IIQQII")}
    if magic not in fat:
        return ()
    order, entry = fat[magic]
    count = struct.unpack_from(order + "I", header, 4)[0]
    width = struct.calcsize(order + entry)
    end = 8 + count * width
    if not 1 <= count <= 32 or len(header) < end:
        return ()
    result = set()
    for start in range(8, end, width):
        cpu, _, offset, length, *_ = struct.unpack_from(order + entry, header, start)
        if cpu not in names or offset < end or length < 28 or offset + length > size:
            return ()
        result.add(names[cpu])
    return tuple(sorted(result))


def protection(fd):
    held = set()
    for marker in PROTECTED:
        try:
            os.stat(marker, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        held.add(marker)
    return held


class _DarwinStatFS(ctypes.Structure):
    # Darwin's 64-bit statfs ABI, shared by arm64 and x86_64.
    _fields_ = [
        ("bsize", ctypes.c_uint32), ("iosize", ctypes.c_int32),
        ("counts", ctypes.c_uint64 * 5), ("fsid", ctypes.c_int32 * 2),
        ("owner", ctypes.c_uint32), ("kind", ctypes.c_uint32),
        ("flags", ctypes.c_uint32), ("subtype", ctypes.c_uint32),
        ("name", ctypes.c_char * 16), ("mount", ctypes.c_char * 1024),
        ("source", ctypes.c_char * 1024), ("reserved", ctypes.c_uint32 * 8),
    ]


class Local:
    def __init__(self):
        self.linux = None
        if sys.platform == "darwin":
            self.lib = ctypes.CDLL(None, use_errno=True)
            self.lib.flistxattr.restype = ctypes.c_ssize_t
            self.lib.fgetxattr.restype = ctypes.c_ssize_t
            boot = ctypes.create_string_buffer(64)
            size = ctypes.c_size_t(len(boot))
            if self.lib.sysctlbyname(b"kern.bootsessionuuid", boot, ctypes.byref(size), None, 0):
                raise Hold("local_host_identity_unavailable")
            self.host = hashlib.sha256(boot.value).hexdigest()
        elif sys.platform.startswith("linux"):
            self.linux = LocalMounts()
            self.boundaries = {}
            for number, row in self.linux.table.items():
                self.boundaries.setdefault(row[0], set()).add(number)
            self.host = f"{self.linux.host}/{self.linux.boot}"
        else:
            raise Hold("unsupported_platform")

    def mount(self, fd):
        if self.linux:
            number = self.linux.probe.mount_id(fd)
            point, kind, device, origin, source = self.linux.table[number]
            if kind not in LINUX_FILESYSTEMS:
                raise Hold("unknown_or_remote_filesystem")
            return (number, str(point), kind, device, origin, source)
        info = _DarwinStatFS()
        # macOS uses fstatfs$INODE64 on x86_64. arm64 exports fstatfs directly.
        call = getattr(self.lib, "fstatfs$INODE64", None) or self.lib.fstatfs
        if call(fd, ctypes.byref(info)) or not info.flags & 0x1000 or not any(info.fsid):
            raise Hold("unknown_or_remote_filesystem")
        return (*info.fsid, os.fsdecode(info.mount), os.fsdecode(info.source))

    def reject_boundary(self, path, mount):
        if self.linux and self.boundaries.get(path, set()) - {mount[0]}:
            raise Hold("mount_boundary")

    @contextmanager
    def directory(self, path, *, ancestor_holds=None):
        if path.anchor != "/" or ".." in path.parts or len(path.parts) > MAX_DEPTH:
            raise Hold("use_a_canonical_local_path")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_NONBLOCK
        fd = os.open("/", flags)
        try:
            self.mount(fd)
            current = Path("/")
            for part in path.parts[1:]:
                if ancestor_holds is not None:
                    ancestor_holds.update(current / name for name in protection(fd))
                current = current / part
                if self.linux and any(self.linux.table[number][1] not in LINUX_FILESYSTEMS
                                      for number in self.boundaries.get(current, ())):
                    raise Hold("unknown_or_remote_filesystem")
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                self.mount(fd)
            yield fd
        finally:
            os.close(fd)


class Tree:
    def __init__(self, local, root, fd):
        self.local = local
        self.root = root
        self.fd = fd
        self.info = os.fstat(fd)
        self.mount = local.mount(fd)
        self.entries = 0
        self.hash_bytes = MAX_HASH_BYTES

    def info_at(self, fd, name, path):
        self.local.reject_boundary(path, self.mount)
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if info.st_dev != self.info.st_dev:
            raise Hold("mount_boundary")
        return info

    @contextmanager
    def opened(self, parent, name, info, *, link=False):
        flags = os.O_RDONLY | os.O_NONBLOCK
        if stat.S_ISDIR(info.st_mode):
            flags |= os.O_DIRECTORY
        if link:
            # Darwin opens the link itself with O_SYMLINK. Adding O_NOFOLLOW raises ELOOP.
            flags |= getattr(os, "O_SYMLINK", 0x00200000)
        else:
            flags |= os.O_NOFOLLOW
        fd = os.open(name, flags, dir_fd=parent)
        try:
            if signature(os.fstat(fd)) != signature(info) or self.local.mount(fd) != self.mount:
                raise Hold("changed_entry_or_mount")
            yield fd
            if signature(os.fstat(fd)) != signature(info):
                raise Hold("changed_entry")
        finally:
            os.close(fd)

    @contextmanager
    def directory(self, path):
        parts = path.relative_to(self.root).parts
        if len(parts) > MAX_DEPTH:
            raise Hold("directory_depth_limit")

        # Preserve every pinned ancestor while reading the exact path.
        with ExitStack() as stack:
            fd, current = self.fd, self.root
            for part in parts:
                current = current / part
                info = self.info_at(fd, part, current)
                if not stat.S_ISDIR(info.st_mode):
                    raise Hold("redirected_directory")
                fd = stack.enter_context(self.opened(fd, part, info))
            yield fd

    def members(self, fd, depth):
        if depth > MAX_DEPTH:
            raise Hold("directory_depth_limit")
        names = []
        with os.scandir(fd) as children:
            for child in children:
                self.entries += 1
                if self.entries > MAX_ENTRIES:
                    raise Hold("entry_limit")
                names.append(child.name)
        return sorted(names)

    def read(self, path, limit=METADATA_BYTES):
        with self.directory(path.parent) as parent:
            info = self.info_at(parent, path.name, path)
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise Hold("metadata_unavailable_or_too_large")
            with self.opened(parent, path.name, info) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(limit + 1)
                if len(data) != info.st_size:
                    raise Hold("changed_entry")
            return data, info

    def spend(self, amount):
        if amount > self.hash_bytes:
            raise Hold("proof_hash_budget")
        self.hash_bytes -= amount

    def attributes(self, fd):
        if self.local.linux:
            # The external format has no Linux xattr representation.
            if os.listxattr(fd):
                raise Hold("unsupported_proof_attributes")
            return {}
        lib = self.local.lib
        size = lib.flistxattr(fd, None, 0, 0)
        if not 0 <= size <= MAX_ATTRIBUTES:
            raise Hold("unreadable_or_large_proof_attributes")
        if not size:
            return {}
        self.spend(size)
        keys = ctypes.create_string_buffer(size)
        if lib.flistxattr(fd, keys, size, 0) != size:
            raise Hold("proof_attributes_changed")
        result = {}
        for key in keys.raw.rstrip(b"\0").split(b"\0"):
            size = lib.fgetxattr(fd, key, None, 0, 0, 0)
            if not 0 <= size <= MAX_ATTRIBUTE:
                raise Hold("unreadable_or_large_proof_attributes")
            self.spend(size)
            value = ctypes.create_string_buffer(size)
            if lib.fgetxattr(fd, key, value, size, 0, 0) != size:
                raise Hold("proof_attributes_changed")
            result[os.fsdecode(key)] = hashlib.sha256(value.raw).hexdigest()
        return result

    def inspect(self, app, prove):
        files, inventory, holds = {}, {}, set()
        seen = set()

        def proof(parent, name, info, fd, link, relative):
            if name in PROOF_RESERVED or info.st_uid != os.getuid():
                raise Hold("protected_proof_content")
            if link is not None and self.local.linux:
                link_path = f"/proc/self/fd/{parent}/{name}"
                if os.listxattr(link_path, follow_symlinks=False):
                    raise Hold("unsupported_proof_attributes")
                attrs = {}
            else:
                attrs = self.attributes(fd)
            row = [info.st_mode, attrs]
            if link is not None:
                row.append(link)
            elif stat.S_ISREG(info.st_mode):
                if info.st_nlink != 1:
                    raise Hold("hard_linked_proof")
                self.spend(info.st_size)
                digest = hashlib.sha256()
                remaining = info.st_size
                while remaining:
                    data = os.read(fd, min(1 << 20, remaining))
                    if not data:
                        raise Hold("short_proof_read")
                    remaining -= len(data)
                    digest.update(data)
                row.extend((info.st_size, digest.hexdigest()))
            inventory[relative] = row

        def visit(parent, name, path, depth):
            info = self.info_at(parent, name, path)
            directory = stat.S_ISDIR(info.st_mode)
            regular = stat.S_ISREG(info.st_mode)
            is_link = stat.S_ISLNK(info.st_mode)
            if name in PROTECTED:
                holds.add(name)
            if regular:
                identity = info.st_dev, info.st_ino
                if identity not in seen:
                    files[identity] = monitor_bytes(info, seen)
            if not (directory or regular or is_link):
                holds.add("special_file")
            relative = path.relative_to(app).as_posix()

            def record(fd, link=None):
                if prove and not proof_holds:
                    try:
                        proof(parent, name, info, fd, link, relative)
                    except (OSError, Hold) as exc:
                        proof_holds.add(str(exc) if isinstance(exc, Hold) else "unreadable_proof")

            if is_link:
                link = os.readlink(name, dir_fd=parent)
                if prove and not proof_holds and not self.local.linux:
                    try:
                        with self.opened(parent, name, info, link=True) as fd:
                            record(fd, link)
                    except (OSError, Hold):
                        proof_holds.add("unreadable_link_attributes")
                else:
                    record(None, link)
            elif directory or regular and prove and not proof_holds:
                with self.opened(parent, name, info) as fd:
                    record(fd)
                    if directory:
                        for child in self.members(fd, depth):
                            visit(fd, child, path / child, depth + 1)
            if signature(self.info_at(parent, name, path)) != signature(info):
                raise Hold("changed_bundle")

        proof_holds = set()
        with self.directory(app.parent) as parent:
            visit(parent, app.name, app, 0)
        if not prove or proof_holds or holds:
            return files, None, sorted(holds | proof_holds)
        if any(not _internal_link(inventory, name) for name, row in inventory.items() if stat.S_ISLNK(row[0])):
            return files, None, ["external_or_broken_bundle_link"]
        digest = hashlib.sha256(json.dumps(inventory, sort_keys=True).encode()).hexdigest()
        return files, digest, []


def _internal_link(inventory, name):
    """Resolve relative links against the pinned inventory without following them on disk."""
    pending = list(Path(name).parts)
    stack = []
    count = 0
    while pending:
        part = pending.pop(0)
        if part == "..":
            if not stack:
                return False
            stack.pop()
            continue
        path = "/".join((*stack, part))
        row = inventory.get(path)
        if row is None:
            return False
        if stat.S_ISLNK(row[0]):
            count += 1
            target = Path(row[2])
            if target.is_absolute() or count > 40:
                return False
            pending[:0] = target.parts
        else:
            if pending and not stat.S_ISDIR(row[0]):
                return False
            stack.append(part)
    return True


ERRORS = (OSError, ValueError, KeyError, worker_roots.Hold)
