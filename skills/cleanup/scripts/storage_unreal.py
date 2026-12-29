"""Opt-in removal of old, validated caches under explicitly named Unreal projects."""

import hashlib
import json
import os
import shutil
import stat
import time
from pathlib import Path

import agent_cleanup
import inventory
import multica_inventory
import queue_disk_policy as policy
import run_archive
from storage_dependencies import add_dependency_args, dependency_evidence
from storage_space import measure

CACHE_TYPES = {
    "Intermediate": (
        ".o",
        ".pch",
        ".gch",
        ".dep",
        ".d",
        ".rsp",
        ".response",
        ".res",
        ".pdb",
        ".cache",
        ".tlog",
        ".gen.cpp",
        ".generated.h",
        ".uhtmanifest",
        ".ubt",
    ),
    "DerivedDataCache": (".udd", ".ddc", ".cache", ".ddp"),
}


def register(sub):
    parser = sub.add_parser("unreal", help="Review old Unreal project caches")
    parser.add_argument("--project", action="append", required=True, help="Explicit project directory")
    parser.add_argument("--min-age-days", type=int, default=14)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--approve", help="Digest from a matching preview")
    add_dependency_args(parser)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def check_descriptor(descriptor):
    info = multica_inventory.checked(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_size > 1024**2:
        raise ValueError("Invalid project descriptor")
    expected = run_archive.stamp(info)
    fd = os.open(descriptor, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        if run_archive.stamp(os.fstat(fd)) != expected:
            raise ValueError("Project descriptor changed")
        raw = stream.read(info.st_size)
    if len(raw) != info.st_size or run_archive.stamp(descriptor.lstat()) != expected:
        raise ValueError("Project descriptor changed")
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict) or type(data.get("FileVersion")) is not int:
        raise ValueError("Missing project FileVersion")


def _project(project, days, *, after_removal=False):
    if os.name != "posix" or project.resolve(strict=True) != project or not project.is_dir():
        raise ValueError("Requires a direct POSIX project directory")
    if any(
        part.casefold() in {"saved", "autosaves", "stagedbuilds", "packaged", "backups"}
        for part in project.parts
    ):
        raise ValueError("Saved or packaged project tree")
    agent_cleanup.check_removal_path(project)
    inventory.require_local(agent_cleanup.STATE_DIR, project)
    checks = policy.Policy({"_state": str(agent_cleanup.STATE_DIR / "storage" / "profile")})
    checks.check(project)
    if policy.marked(project):
        raise ValueError("Project hold marker")
    descriptors = list(project.glob("*.uproject"))
    if len(descriptors) != 1:
        raise ValueError("Expected one .uproject")
    descriptor = descriptors[0]
    check_descriptor(descriptor)
    cutoff = time.time_ns() - days * 86400 * 10**9
    device = project.stat().st_dev
    stack = [project]
    count = 0
    while stack:
        path = stack.pop()
        count += 1
        if count > 500000:
            raise ValueError("Project entry limit")
        info = multica_inventory.checked(path, device)
        if info.st_mtime_ns >= cutoff and not (after_removal and path == project):
            raise ValueError(f"Recent project activity in {path}")
        if path.name.casefold() in policy.HOLDS or path.name.endswith(".lock"):
            raise ValueError("Project hold or lock")
        if stat.S_ISDIR(info.st_mode):
            stack.extend(p for p in multica_inventory.children(path, info) if p.name != ".git")
        elif not stat.S_ISREG(info.st_mode):
            raise ValueError("Special project entry")
    if not run_archive.idle(project):
        raise ValueError("Project open or activity unknown")
    return run_archive.stamp(project.stat()), run_archive.stamp(descriptor.stat())


def check_git_cache(cache, *, check_ignore=False):
    if policy.in_repository(cache):
        if any(k in os.environ for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")):
            raise ValueError("Git environment overrides")
        tracked = run_archive.run_tool(
            [
                "git",
                "-C",
                str(cache.parent),
                "--literal-pathspecs",
                "-c",
                "core.fsmonitor=false",
                "ls-files",
                "-z",
                "--",
                cache.name,
            ],
            check=True,
        )
        if tracked.stdout or tracked.stderr:
            raise ValueError("Tracked cache contents or uncertain Git state")
        if check_ignore:
            ignore = run_archive.run_tool(
                ["git", "-C", str(cache.parent), "--literal-pathspecs", "-c", "core.fsmonitor=false", "check-ignore", "--quiet",
                 "--", cache.name],
            )
            if ignore.returncode != 0 or ignore.stderr:
                raise ValueError("Unreal cache is not confirmed ignored")
            return True
    return None


def check_cache_member(path, info, cache):
    name = path.name.casefold()
    if (
        name.startswith(".")
        or policy.sensitive(name)
        or name
        in {
            "autosaves",
            "content",
            "saved",
            "source",
            "config",
            "plugins",
            "backups",
        }
        or name.endswith((".app", ".bundle", ".framework"))
    ):
        raise ValueError(f"Protected cache entry: {path}")
    if not stat.S_ISDIR(info.st_mode) and (
        path == cache
        or not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_mode & 0o111
        or not name.endswith(CACHE_TYPES[cache.name])
    ):
        raise ValueError(f"Unrecognized or linked cache entry: {path}")


def _snapshot(cache):
    agent_cleanup.check_removal_path(cache)
    check_git_cache(cache)
    device = cache.parent.stat().st_dev
    stamps = {}
    allocated = logical = private = 0
    stack = [cache]
    while stack:
        path = stack.pop()
        info = multica_inventory.checked(path, device)
        policy.check_entry(path, info)
        check_cache_member(path, info, cache)
        if stat.S_ISDIR(info.st_mode):
            stack.extend(multica_inventory.children(path, info))
        else:
            logical += info.st_size
            size = measure(path, info)["private_bytes"]
            private = None if size is None or private is None else private + size
        allocated += info.st_blocks * 512
        stamps[str(path.relative_to(cache))] = run_archive.stamp(info)
    return {
        "path": str(cache),
        "digest": _digest(stamps),
        "logical_bytes": logical,
        "allocated_bytes": allocated,
        "private_bytes": private,
    }, stamps


def _remove(parent, name, stamps, relative="."):
    """Only unlink inventoried names. Never recurse into a replacement directory."""
    expected = stamps.get(relative)
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if run_archive.stamp(info) != expected:
        raise ValueError("Cache changed during removal")
    if stat.S_ISREG(info.st_mode):
        os.unlink(name, dir_fd=parent)
        return
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=parent)
    try:
        if run_archive.stamp(os.fstat(fd)) != expected:
            raise ValueError("Cache directory changed")
        for child in os.listdir(fd):
            _remove(fd, child, stamps, str(Path(relative) / child))
        if not os.path.samestat(info, os.stat(name, dir_fd=parent, follow_symlinks=False)):
            raise ValueError("Cache replaced")
        os.rmdir(name, dir_fd=parent)
    finally:
        os.close(fd)


def _scan(opts):
    if opts.min_age_days < 1:
        raise ValueError("Require at least one day of inactivity")
    report = {"eligible": [], "blocked": [], "dependencies": {}, "min_age_days": opts.min_age_days}
    projects = {}
    for project in sorted({Path(p).expanduser().absolute() for p in opts.project}):
        evidence = dependency_evidence(project, opts.dev_root, opts.active, opts.pin)
        report["dependencies"][str(project)] = evidence
        try:
            if evidence["blockers"]:
                raise ValueError(", ".join(evidence["blockers"]))
            projects[project] = _project(project, opts.min_age_days)
        except policy.ERRORS as exc:
            report["blocked"].append({"path": str(project), "reason": str(exc) or "Unsafe project"})
            continue
        for name in CACHE_TYPES:
            cache = project / name
            try:
                if not os.path.lexists(cache):
                    continue
                item, _ = _snapshot(cache)
                item["project_digest"] = _digest(projects[project])
                report["eligible"].append(item)
            except policy.ERRORS as exc:
                report["blocked"].append({"path": str(cache), "reason": str(exc) or "Unsafe cache"})
    report["approval_digest"] = _digest(report)
    return report, projects


def command(opts):
    report, projects = _scan(opts)
    if opts.apply:
        if not opts.approve or report["approval_digest"] != opts.approve or not report["eligible"]:
            raise ValueError("Require a matching nonempty preview digest")
        report.update(removed=[], free_bytes_delta=0)
        for item in report["eligible"]:
            cache = Path(item["path"])
            project = cache.parent
            expected, descriptor = projects[project]
            pins = opts.refresh_pins() if hasattr(opts, "refresh_pins") else opts.pin
            evidence = dependency_evidence(project, opts.dev_root, opts.active, pins)
            if evidence != report["dependencies"][str(project)]:
                raise ValueError("Project activity or dependencies changed")
            after_removal = any(Path(p).parent == project for p in report["removed"])
            if _project(project, opts.min_age_days, after_removal=after_removal) != (expected, descriptor):
                raise ValueError("Project descriptor changed")
            current, stamps = _snapshot(cache)
            if current["digest"] != item["digest"]:
                raise ValueError("Cache changed since approval")
            before = shutil.disk_usage(project).free
            fd = os.open(project, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
            try:
                if run_archive.stamp(os.fstat(fd)) != expected:
                    raise ValueError("Project changed")
                _remove(fd, cache.name, stamps)
                projects[project] = run_archive.stamp(os.fstat(fd)), descriptor
            finally:
                os.close(fd)
            report["free_bytes_delta"] += shutil.disk_usage(project).free - before
            report["removed"].append(str(cache))
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0
