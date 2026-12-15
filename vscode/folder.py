"""Private Linux helper for the gated folder refresh. No general report imports."""

import ctypes
import json
import os
import stat
import sys
from contextlib import contextmanager
from datetime import datetime, timezone

LIMIT = 4096
MAX_BYTES = 2**53 - 1
# Linux x86-64 openat2. Reject mount crossings (including bind mounts)
# and symlinks anywhere in the lookup. No path-based fallback.
NO_XDEV = 0x01
NO_SYMLINKS = 0x04
AT_FDCWD = -100
libc = ctypes.CDLL(None, use_errno=True)


@contextmanager
def handle(parent, name, flags):
    how = (ctypes.c_uint64 * 3)(flags | os.O_CLOEXEC, 0, NO_XDEV | NO_SYMLINKS)
    fd = libc.syscall(437, parent, name, how, ctypes.sizeof(how))
    if fd < 0:
        raise OSError(ctypes.get_errno())
    try:
        yield fd
    finally:
        os.close(fd)


def identity(fd):
    info = os.fstat(fd)
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns


def check_root(path, expected):
    with handle(AT_FDCWD, path, os.O_PATH | os.O_DIRECTORY) as current:
        if identity(current) != expected:
            raise ValueError


def measure(root):
    total = 0
    with os.scandir(root) as entries:
        for index, entry in enumerate(entries):
            if index >= LIMIT:
                raise ValueError
            # O_PATH never opens contents or activates a device. With
            # O_NOFOLLOW a final symlink yields the link itself.
            with handle(root, os.fsencode(entry.name), os.O_PATH | os.O_NOFOLLOW) as fd:
                info = os.fstat(fd)
                if info.st_ino != entry.inode():
                    raise ValueError
                if stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError
                if not 0 <= info.st_size <= MAX_BYTES - total:
                    raise ValueError
                total += info.st_size
    return total


def run(path):
    if (
        sys.platform != "linux"
        or os.uname().machine != "x86_64"
        or ctypes.sizeof(ctypes.c_void_p) != 8
        or not path.startswith(b"/")
        or len(path) > 4095
        or any(part in (b"", b".", b"..", b".git") for part in path.split(b"/")[1:])
    ):
        raise ValueError
    with handle(AT_FDCWD, path, os.O_RDONLY | os.O_DIRECTORY) as root:
        selected = identity(root)
        print("ready", flush=True)
        if sys.stdin.buffer.readline(5) != b"yes\n":
            raise ValueError
        check_root(path, selected)
        total = measure(root)
        check_root(path, selected)
        if identity(root) != selected:
            raise ValueError
    print(
        json.dumps(
            {
                "scope": "direct-files-v1",
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "incomplete": True,
                "logical_bytes": total,
                "protected_bytes": None,
                "checkpoints": None,
                "holds": None,
                "expired_candidates": None,
                "failed_restores": None,
                "shares_checked": None,
                "offline_shares": None,
            },
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    if not (
        sys.flags.isolated
        and sys.flags.no_site
        and sys.dont_write_bytecode
        and len(sys.argv) == 3
        and sys.argv[1] == "--root"
    ):
        sys.exit(2)
    try:
        run(sys.argv[2].encode("utf-8"))
    except (OSError, ValueError):
        sys.exit(1)
