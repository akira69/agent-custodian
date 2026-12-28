"""Bounded local reference checks. Evidence never includes script contents."""

import os
import stat
from pathlib import Path

from queue_disk_policy import sensitive

_CURRENT = {
    ".sh",
    ".bash",
    ".zsh",
    ".fish",
    ".cmd",
    ".bat",
    ".ps1",
    ".py",
    ".rb",
    ".pl",
    ".js",
    ".mjs",
    ".ts",
    ".yml",
    ".yaml",
    ".json",
    ".toml",
    ".xml",
    ".ini",
    ".cfg",
    ".conf",
    ".service",
    ".plist",
    ".txt",
    ".mk",
    ".cmake",
    ".cs",
    ".code-workspace",
}
_HISTORY = {".md", ".rst", ".log", ".bak", ".old"}


def add_dependency_args(parser):
    parser.add_argument("--dev-root", action="append", default=[], help="Local script/config tree to check")
    parser.add_argument("--active", action="append", default=[], help="Protect an active path")
    parser.add_argument("--pin", action="append", default=[], help="Protect a retained path")


def _overlap(path, values):
    for value in values:
        other = Path(value).expanduser().resolve()
        if path == other or path in other.parents or other in path.parents:
            return True
    return False


def _references(path, roots, result, snapshots):
    if roots and os.name != "posix":
        raise ValueError("Local script scan requires POSIX")
    count = total = 0
    needle = os.fsencode(path.name).lower()
    # A QEMU monitor command may name only the saved state, without an image path.
    names = {os.fsencode(s["name"]).lower() for s in snapshots if s.get("name")}
    for raw in roots:
        root = Path(raw).expanduser().absolute()
        if root.resolve(strict=True) != root or not root.is_dir() or root == Path(root.anchor):
            raise ValueError("Expected a direct script directory")
        stack = [root]
        while stack:
            folder = stack.pop()
            with os.scandir(folder) as entries:
                for item in entries:
                    count += 1
                    if count > 50000:
                        raise ValueError("Dependency entry limit")
                    file = Path(item.path)
                    if file.name == ".git" or sensitive(file.name):
                        continue
                    if item.is_symlink():
                        if _overlap(path, [file]):
                            result["current"].append(str(file))
                        else:
                            raise ValueError("Uninspected script link")
                        continue
                    if item.is_dir(follow_symlinks=False):
                        if file.is_mount():
                            raise ValueError("Nested script mount")
                        stack.append(file)
                        continue
                    info = item.stat(follow_symlinks=False)
                    suffix = file.suffix.lower()
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError("Special file in script tree")
                    if suffix and suffix not in _CURRENT | _HISTORY and not info.st_mode & 0o111:
                        continue
                    total += info.st_size
                    if total > 64 * 1024**2 or info.st_size > 2 * 1024**2:
                        raise ValueError("Dependency size limit")
                    fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    with os.fdopen(fd, "rb") as stream:
                        if not os.path.samestat(info, os.fstat(fd)):
                            raise ValueError("Script changed")
                        data = stream.read(info.st_size + 1)
                    if len(data) != info.st_size:
                        raise ValueError("Script changed")
                    data = data.lower()
                    if needle in data or (b"loadvm" in data and any(name in data for name in names)):
                        historical = suffix in _HISTORY and not info.st_mode & 0o111
                        result["historical" if historical else "current"].append(str(file))


def dependency_evidence(path, roots=(), active=(), pinned=(), *, snapshots=()):
    result = {"active": False, "pinned": False, "current": [], "historical": [], "blockers": []}
    try:
        # Bind approvals to the inspected scope even when there are no references yet.
        result["scope"] = {
            key: sorted({str(Path(p).expanduser().absolute()) for p in paths})
            for key, paths in (("roots", roots), ("active", active), ("pinned", pinned))
        }
        path = Path(path).expanduser().resolve()
        for key in ("active", "pinned"):
            result[key] = _overlap(path, result["scope"][key])
            if result[key]:
                result["blockers"].append(f"Explicit {key} path")
        _references(path, result["scope"]["roots"], result, snapshots)
    except (OSError, ValueError, RuntimeError) as exc:
        result["blockers"].append(f"Incomplete dependency scan: {exc}")
    for key in ("current", "historical"):
        result[key] = sorted(set(result[key]))
    if result["current"]:
        result["blockers"].append("Current development reference")
    return result
