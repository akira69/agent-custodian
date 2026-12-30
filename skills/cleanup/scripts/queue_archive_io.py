"""Linux-only archive transport. Only ciphertext crosses the pinned share descriptor."""

import ctypes
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

import queue_core
import recovery
import run_archive

GPG = Path("/usr/bin/gpg")
LOCAL = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "tmpfs", "overlay"}
SHARED = {"nfs", "nfs4", "cifs", "smb3"}


def _mount(fd):
    """Match the actual open object, including overmounts and same-device binds."""
    info = Path(f"/proc/self/fdinfo/{fd}").read_bytes()
    (mid,) = re.findall(rb"^mnt_id:\s*(\d+)$", info, re.MULTILINE)
    lines = Path("/proc/self/mountinfo").read_bytes().splitlines()
    (line,) = [line for line in lines if line.startswith(mid + b" ")]
    left, right = line.split(b" - ", 1)
    fields = left.split()[3:5] + right.split()[:2]
    return [int(mid)] + [
        os.fsdecode(re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), field)) for field in fields
    ]


@contextmanager
def directory(path):
    if not sys.platform.startswith("linux"):
        raise ValueError("Archive verification requires Linux mount identities")
    if path.resolve(strict=True) != path:
        raise ValueError("Refusing redirected archive path")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        if not os.path.samestat(os.fstat(fd), path.lstat()):
            raise ValueError("Directory changed")
        yield fd
    finally:
        os.close(fd)


def local(path):
    with directory(path) as fd:
        if _mount(fd)[3] not in LOCAL:
            raise ValueError("Archive work and keys require verified local storage")


def share(config, fd):
    mount = Path(config["mount"])
    with directory(mount) as root:
        evidence = _mount(root)
        if (
            evidence[1:3] != ["/", str(mount)]
            or evidence[3] not in SHARED
            or evidence[4] != config["export"]
            or _mount(fd) != evidence
        ):
            raise ValueError("NAS mount or export changed. Check the configured share.")
        return evidence


def private_key(path):
    queue_core._outside_repo(path)
    queue_core._private(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not os.path.samestat(info, path.lstat()) or _mount(fd)[3] not in LOCAL or info.st_size > 4096:
            raise ValueError("Expected a protected local archive key")
        key = stream.read(4097).removesuffix(b"\n")
        if (
            not 32 <= len(key) <= 4096
            or not all(32 <= b < 127 for b in key)
            or not key.strip()
            or run_archive.stamp(info) != run_archive.stamp(os.fstat(fd))
        ):
            raise ValueError("Expected one private archive passphrase of 32–4096 printable ASCII bytes")
        return key


def check_tool():
    if not sys.platform.startswith("linux") or GPG.resolve(strict=True) != GPG:
        raise ValueError("Archive verification requires a trusted Linux GnuPG installation")
    for path in [GPG, *GPG.parents]:
        info = path.lstat()
        if info.st_uid or info.st_mode & 0o022:
            raise ValueError("Untrusted GnuPG installation")
    if not GPG.is_file() or not os.access(GPG, os.X_OK):
        raise ValueError("GnuPG unavailable")


def crypt(key, source, output, *, decrypt=False, output_limit=None):
    check_tool()
    with tempfile.TemporaryDirectory(dir=source.parent) as home, output.open("xb") as stream:
        command = [
            str(GPG),
            "--no-options",
            "--homedir",
            home,
            "--batch",
            "--no-tty",
            "--pinentry-mode",
            "loopback",
            "--passphrase-fd",
            "0",
            "--no-symkey-cache",
            "--no-auto-key-retrieve",
            "--output",
            "-",
        ]
        if decrypt:
            if output_limit is not None:
                command.extend(["--max-output", str(output_limit)])
            command.append("--decrypt")
        else:
            command.extend(["--cipher-algo", "AES256", "--compress-algo", "none", "--symmetric"])
        result = subprocess.run(  # noqa: S603 - trusted absolute executable, isolated home
            [*command, str(source)],
            env={"HOME": home, "PATH": "/usr/bin:/bin"},
            cwd=home,
            input=key + b"\n",
            stdout=stream,
            stderr=subprocess.DEVNULL,
            timeout=7200,
            check=False,
        )
        if result.returncode:
            raise ValueError("GnuPG verification failed. Check key access, agent and local space.")


def _safe(name):
    path = Path(name)
    if (
        not name.isprintable()
        or path.is_absolute()
        or ".." in path.parts
        or str(path) != name
        or "\\" in name
        or ":" in name
    ):
        raise ValueError("Unsafe archive path")
    return path


class _DigestReader:
    """Hash the exact bytes consumed by TarFile.addfile."""

    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()

    def read(self, size):
        block = self.stream.read(size)
        self.digest.update(block)
        return block


def pack(source, output, files, stamps, *, opener=None):
    """Only encode the reviewed inventory. No implicit recursion or link handling."""
    with tarfile.open(output, "x:", format=tarfile.PAX_FORMAT) as tar:
        for name in sorted(files, key=lambda name: (name != ".", name)):
            entry = files[name]
            path = source / _safe(name)
            item = tarfile.TarInfo(name)
            item.mode = stat.S_IMODE(entry["mode"])
            item.mtime = entry["mtime_ns"] // 10**9
            if stat.S_ISDIR(entry["mode"]):
                item.type = tarfile.DIRTYPE
                tar.addfile(item)
            else:
                item.size = entry["size"]
                fd = opener(path) if opener else os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as handle:
                    before = os.fstat(fd)
                    if not stat.S_ISREG(before.st_mode) or run_archive.stamp(before) != stamps[path]:
                        raise ValueError("Archive source changed before packing")
                    reader = _DigestReader(handle)
                    tar.addfile(item, reader)
                    if (
                        run_archive.stamp(os.fstat(fd)) != stamps[path]
                        or run_archive.stamp(path.lstat()) != stamps[path]
                        or reader.digest.hexdigest() != entry["sha256"]
                    ):
                        raise ValueError("Archive source changed during packing")


def extract_members(payload, destination, files):
    """Never trust a tar member for a path, attributes, size, link or device."""
    seen = set()
    with tarfile.open(payload, "r:") as tar:
        for member in tar:
            name = member.name
            path = destination / _safe(name)
            entry = files.get(name)
            if (
                not entry
                or name in seen
                or member.size != entry["size"]
                or member.mode != stat.S_IMODE(entry["mode"])
                or member.mtime != entry["mtime_ns"] // 10**9
                or member.sparse is not None
                or member.linkname
            ):
                raise ValueError("Unexpected archive member")
            seen.add(name)
            if member.type == tarfile.DIRTYPE and stat.S_ISDIR(entry["mode"]):
                path.mkdir(mode=0o700)
            elif member.type == tarfile.REGTYPE and stat.S_ISREG(entry["mode"]):
                with tar.extractfile(member) as source, path.open("xb") as output:
                    shutil.copyfileobj(source, output, 1024**2)
                    output.flush()
                    os.fsync(output.fileno())
            else:
                raise ValueError("Unsupported archive member")
    if seen != files.keys():
        raise ValueError("Missing archive members")
    for name in sorted(files, key=lambda name: len(Path(name).parts), reverse=True):
        info = files[name]
        path = destination / name
        os.chmod(path, stat.S_IMODE(info["mode"]))
        os.utime(path, ns=(info["mtime_ns"], info["mtime_ns"]))


def extract(payload, destination, files):
    extract_members(payload, destination, files)
    if recovery.inventory(destination, run=True)[0] != files:
        raise ValueError("Restored contents or metadata differ")


def _copy_size(source, output, size):
    remaining = size
    while remaining:
        block = source.read(min(remaining, 1 << 20))
        if not block:
            raise ValueError("Archive object was truncated during copying")
        output.write(block)
        remaining -= len(block)
    if source.read(1):
        raise ValueError("Archive object grew during copying")


def publish(directory_fd, name, encrypted):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
    with os.fdopen(fd, "wb") as output, encrypted.open("rb") as source:
        _copy_size(source, output, os.fstat(source.fileno()).st_size)
        output.flush()
        os.fsync(fd)
        info = os.fstat(fd)
    os.fsync(directory_fd)
    return list(run_archive.stamp(info))


def remote(directory_fd, name, stamp, output=None):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_mode & 0o077
            or info.st_uid != os.getuid()
            or list(run_archive.stamp(info)) != stamp
            or _mount(fd) != _mount(directory_fd)
        ):
            raise ValueError("Changed or unsafe NAS package")
        if output is not None:
            with output.open("xb") as handle:
                _copy_size(stream, handle, info.st_size)
            if list(run_archive.stamp(os.fstat(fd))) != stamp:
                raise ValueError("Changed NAS package during verification")


@contextmanager
def private_stage(parent, parent_fd):
    """Stage an exclusive sibling on the destination filesystem."""
    name = ".custodian-restore-" + uuid.uuid4().hex
    os.mkdir(name, mode=0o700, dir_fd=parent_fd)
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        visible = parent / name
        info = os.fstat(fd)
        if (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700
                or not os.path.samestat(info, visible.lstat())):
            raise ValueError("Restore staging directory changed")
        yield visible, fd
        # An interrupted restore keeps its actual private stage for inspection.
        # A completed restore has moved its only child out of this pinned stage.
        with os.scandir(fd) as entries:
            if next(entries, None) is not None:
                raise ValueError("Unexpected content in completed restore staging directory")
        if not os.path.samestat(info, os.stat(name, dir_fd=parent_fd, follow_symlinks=False)):
            raise ValueError("Restore staging directory moved; inspect the action receipt")
        os.rmdir(name, dir_fd=parent_fd)
        os.fsync(parent_fd)
    finally:
        os.close(fd)


def rename_new(from_fd, source, to_fd, destination):
    """Atomically commit the verified restore without replacing any existing leaf."""
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        raise ValueError("Exclusive directory publication is unavailable")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(from_fd, os.fsencode(source), to_fd, os.fsencode(destination), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
