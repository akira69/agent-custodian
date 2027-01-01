#!/usr/bin/env python3
"""Agent Custodian helps reclaim the disk space that AI coding agents leave behind.

  storage   Archive large files, compact offline QCOW2 images or review Unreal caches.
  multica   Inventory explicitly selected local workspace roots from offline metadata.
  report    Summarize storage and retention reminders as private JSON.
  diagnose  Report storage and Git checkpoints without creating an apply plan.
  history   Search local cleanup history and recovery records.
  verify    Check an archived run against the local record.
  restore   Preview or restore a quarantined item or archived run to an unused path.
  hold      Protect a file recovery copy from purge. Use unhold to release it.
  purge     Review expired local copies or permanently remove selected copies.

  scan   Read-only. Finds git worktrees, branches, build artifacts, archives
         and backups, package caches and agent session logs. Classifies each
         one and saves a numbered plan. Pass its ID to apply --plan ID.
  review Preview specific IDs in a terminal and confirm the scan's cleanup mode.
  apply  Re-checks the chosen plan items and acts only on those whose state
         has not changed since the scan. Never force-removes a worktree unless
         --force is given, and never touches origin unless --remote is given.

Classes:
  REMOVE          safe to reclaim: merged into the base branch, regenerable, or already gone
  NEEDS-DECISION  holds something unique: uncommitted or ignored files, unmerged commits,
                  build output, archives, logs
  KEEP-ACTIVE     open PR, recent work, or a new branch with no commits yet
  SKIP            main checkout, long-lived branch, locked, rebasing, in use by a process,
                  or on an unmounted drive

Python 3.9+ standard library only. Needs git; uses gh (GitHub CLI) when present
to see PR state, so squash-merged branches are recognised.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import closing, nullcontext
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

import inventory
import recovery
import review
import run_archive
from recovery import gitdir_target, linked_checkout

if os.name == "nt":
    from run_archive import reparse, windows_idle

VERSION = "1.11.0"
HOME = Path.home()
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local" / "state") / "agent-cleanup"
LOG_FILE = STATE_DIR / "history.jsonl"
PLAN_MAX_AGE_HOURS = 24
NOW = time.time()
os.environ["GIT_OPTIONAL_LOCKS"] = "0"  # keep `git status` from rewriting the index during a scan
DAY = 86400
CLASSES = ("REMOVE", "NEEDS-DECISION", "KEEP-ACTIVE", "SKIP")
CATEGORIES = ("git", "artifacts", "archives", "caches", "agents", "trash")
LONG_LIVED = re.compile(r"^(main|master|trunk|develop|development|dev|staging|stage|production|prod|"
                        r"gh-pages|releases?(/.*)?)$")

# Where agents keep isolated checkouts outside the repo. Worktrees inside a repo
# (Claude Code's .claude/worktrees, .worktrees) come from `git worktree list`.
# Extra roots: --agent-root or AGENT_CLEANUP_WORKTREE_ROOTS (os.pathsep-separated).
AGENT_WORKTREE_ROOTS = {
    "codex": "$CODEX_HOME/worktrees",
    "cursor": "~/.cursor/worktrees",
    "conductor": "~/conductor/workspaces",
    "vibe-kanban": "/var/tmp/vibe-kanban/worktrees",  # noqa: S108 - existing Linux location, checked by safe_vibe_root
}
AGENT_LABELS = {
    "codex": {"Codex"}, "claude": {"Claude Code"}, "gemini": {"Gemini CLI"}, "opencode": {"OpenCode"},
    "copilot": {"Copilot CLI", "VS Code", "VS Code Copilot", "VS Code agent sessions"},
}
CLIENTS = sorted(AGENT_LABELS.keys() | AGENT_WORKTREE_ROOTS.keys())
IN_REPO_WORKTREE_DIRS = (".claude/worktrees", ".worktrees")

# Agent logs, pruned by age. Each entry: agent, directory, what it holds, the
# agent's own retention setting, and what may be deleted: "files:<glob>" deletes
# matching files older than --keep-days (glob on the path relative to the
# directory; "!" entries are excluded), "dirs" deletes whole subdirectories whose
# newest file is older than --keep-days.
AGENT_DATA = [
    ("Claude Code", "$CLAUDE_CONFIG_DIR/file-history", "file checkpoints", "cleanupPeriodDays", ["*"]),
    ("Claude Code", "$CLAUDE_CONFIG_DIR/debug", "debug logs", "cleanupPeriodDays", ["*"]),
    ("Claude Code", "$CLAUDE_CONFIG_DIR/shell-snapshots", "shell snapshots", "cleanupPeriodDays", ["*"]),
    ("Claude Code", "$CLAUDE_CONFIG_DIR/paste-cache", "pasted content", "cleanupPeriodDays", ["*"]),
    ("Codex", "$CODEX_HOME/log", "logs", "none built in", ["*"]),
    ("OpenCode", "~/.local/share/opencode/snapshot", "undo snapshots per project",
     'none built in; "snapshot": false disables them', "dirs"),
    ("OpenCode", "~/.local/share/opencode/log", "logs", "none built in", ["*"]),
]

# Outside git there is no ignore check, so only unambiguous names qualify.
UNAMBIGUOUS = {
    "node_modules", ".next", ".nuxt", ".svelte-kit", ".turbo", ".parcel-cache", ".angular",
    ".tox", ".nox", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".gradle", ".dart_tool",
}
# Directories an install or build recreates exactly: REMOVE in a stale project.
REGENERABLE = UNAMBIGUOUS | {
    ".expo", "target", ".terraform", "test-results", "playwright-report", ".playwright-mcp", "DerivedData",
}
# Output that may hold a release, an export or hand-installed packages: NEEDS-DECISION.
BUILD_OUTPUT = {"build", "dist", "out", "coverage", ".output", ".venv", "venv"}
ARTIFACT_DIRS = REGENERABLE | BUILD_OUTPUT
# Ignored files that a merged worktree may lose without anyone missing them.
DISPOSABLE_NAMES = REGENERABLE | {"__pycache__", ".DS_Store", "Thumbs.db", ".eslintcache", ".cache",
                                  "next-env.d.ts", ".astro", ".vite"}
DISPOSABLE_SUFFIXES = (".pyc", ".pyo", ".tsbuildinfo", ".log", ".egg-info")
DISPOSABLE_PATHS = (".husky/_",)  # husky regenerates its hook shims on install
ARCHIVE_RE = re.compile(
    r"\.(zip|tar|tgz|tbz2?|txz|tar\.(gz|bz2|xz|zst)|7z|rar|dump|sql|sql\.gz|bak|orig|old)$", re.IGNORECASE)
BACKUP_DIR_RE = re.compile(r"(^|[-_.])(bak|backup|backups|old|orig)([-_.]|$)", re.IGNORECASE)
# Never walked into while looking for repos, archives and backups.
WALK_SKIP = ARTIFACT_DIRS | {".git", "Library", "Applications", "snap", ".Trash"}
REMOVABLE_MEDIA = ("/media/", "/run/media/", "/mnt/", "/Volumes/")
# Most entries a tree walk counts before giving up (AGENT_CLEANUP_TREE_LIMIT overrides).
try:
    TREE_LIMIT = max(1, int(os.environ.get("AGENT_CLEANUP_TREE_LIMIT") or 200_000))
except ValueError:
    TREE_LIMIT = 200_000

# (name, command that prints the cache dir, fallback dir, prune command, note)
CACHES = [
    ("npm", ["npm", "config", "get", "cache"], None, ["npm", "cache", "clean", "--force"], ""),
    ("pnpm", ["pnpm", "store", "path"], None, ["pnpm", "store", "prune"],
     "prunes only packages no project references"),
    ("yarn", ["yarn", "cache", "dir"], None, ["yarn", "cache", "clean"], ""),
    ("bun", ["bun", "pm", "cache"], None, ["bun", "pm", "cache", "rm"], ""),
    ("pip", ["pip3", "cache", "dir"], None, ["pip3", "cache", "purge"], ""),
    ("uv", ["uv", "cache", "dir"], None, ["uv", "cache", "prune"], "prunes only unused entries"),
    ("go build", ["go", "env", "GOCACHE"], None, ["go", "clean", "-cache"], ""),
    ("Homebrew", ["brew", "--cache"], None, ["brew", "cleanup", "--prune=all"],
     "also uninstalls outdated formula versions"),
    ("Xcode DerivedData", None, "~/Library/Developer/Xcode/DerivedData", None, ""),
]


# ---------------------------------------------------------------- helpers

def expand(p: str) -> Path:
    codex_home = os.environ.get("CODEX_HOME") or str(HOME / ".codex")
    claude_home = os.environ.get("CLAUDE_CONFIG_DIR") or str(HOME / ".claude")
    return Path(p.replace("$CODEX_HOME", codex_home).replace("$CLAUDE_CONFIG_DIR", claude_home)).expanduser()


def run(args, cwd=None, timeout=120):
    try:
        return run_archive.run_tool(args, cwd=cwd, timeout=timeout, text=True)
    except (OSError, subprocess.TimeoutExpired):
        return None


def git(repo, *args, timeout=120):
    """stdout of a git command, or None when it fails."""
    p = run(["git", "-C", str(repo), *args], timeout=timeout)
    return p.stdout.strip() if p and p.returncode == 0 else None


def git_ok(repo, *args) -> bool:
    p = run(["git", "-C", str(repo), *args])
    return bool(p) and p.returncode == 0


def walk_tree(path, **kwargs):
    """os.walk follows Windows junctions even with followlinks disabled."""
    if os.name == "nt" and os.path.lexists(path) and reparse(Path(path)):
        return
    for root, dirs, files in os.walk(path, **kwargs):
        if os.name == "nt":
            dirs[:] = [d for d in dirs if not reparse(Path(root, d))]
        yield root, dirs, files


def du(path, *, logical=False) -> int:
    """Use file lengths for previews, otherwise prefer allocated bytes when available."""
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return 0
    if path.is_symlink() or path.is_file():
        return path.lstat().st_size
    p = None if logical or os.name == "nt" else run(["du", "-sk", str(path)], timeout=900)
    if p and p.stdout.split():
        try:
            return int(p.stdout.split()[0]) * 1024
        except ValueError:
            pass
    total = 0
    for root, dirs, files in walk_tree(path):
        if logical:  # Match tree_stamp's accounting for links without following them.
            files.extend(d for d in dirs if os.path.islink(os.path.join(root, d)))
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def human(n: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit in ("B", "KiB") else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def parse_size(s: str) -> int:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KMGT]?)B?", s.strip(), re.IGNORECASE)
    if not m:
        raise argparse.ArgumentTypeError(f"bad size: {s}")
    return int(float(m.group(1)) * 1024 ** "_KMGT".index(m.group(2).upper() or "_"))


def short(p) -> str:
    s = str(p)
    h = str(HOME)
    return "~" + s[len(h):] if s == h or s.startswith(h + os.sep) else s


def day(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).astimezone().date().isoformat()


def raise_walk_error(error):
    raise error


def tree_stamp(path: Path, skip=frozenset(), limit=TREE_LIMIT, *, inventory=None):
    """(newest mtime, entry count, complete) over a whole tree, not entering .git or `skip` names."""
    try:
        newest = path.lstat().st_mtime
    except OSError:
        return 0.0, 0, False
    if path.is_symlink() or not path.is_dir():
        return newest, 1, True
    count = 0
    total = 0
    try:
        for root, dirs, files in walk_tree(path, onerror=raise_walk_error):
            if inventory is not None and (MARKERS.intersection(dirs + files) or ".git" in dirs + files):
                return newest, count, False
            dirs[:] = [d for d in dirs if d != ".git" and d not in skip]
            for n in dirs + files:
                info = os.lstat(os.path.join(root, n))
                newest = max(newest, info.st_mtime)
                if inventory is not None and not stat.S_ISDIR(info.st_mode):
                    total += info.st_size
                count += 1
                if count > limit:
                    print(review.safe(f"Folder too large: {path} exceeds {limit} entries. Review smaller subfolders."), file=sys.stderr)
                    return newest, count, False
    except OSError:
        return newest, count, False
    if inventory is not None:
        inventory[str(path)] = total
    return newest, count, True


def work_stamp(path: Path, limit=TREE_LIMIT):
    """(newest file mtime, complete) over a checkout, ignoring disposable output and folder mtimes,
    so an install, build or husky refresh doesn't count as someone working in it."""
    newest, count = 0.0, 0
    for root, dirs, files in walk_tree(path):
        rel = Path(os.path.relpath(root, path)).as_posix()
        rel = "" if rel == "." else rel + "/"
        dirs[:] = [d for d in dirs if d != ".git" and not disposable(rel + d)]
        for n in files:
            if (not rel and n == ".git") or disposable(rel + n):
                continue
            try:
                newest = max(newest, os.lstat(os.path.join(root, n)).st_mtime)
            except OSError:
                pass
            count += 1
            if count > limit:
                return newest, False
    return newest, True


def process_cwds():
    """Working directories of every process we can see, or None if they can't be listed."""
    if os.name == "nt":
        return []  # Windows probes individual targets at apply time.
    cwds = set()
    if Path("/proc").is_dir():
        for d in os.listdir("/proc"):
            if d.isdigit():
                try:
                    cwds.add(os.readlink(f"/proc/{d}/cwd"))
                except OSError:
                    pass
        return sorted(cwds)
    p = run(["lsof", "-d", "cwd", "-Fn"], timeout=180)  # macOS and other BSDs
    if not p or not p.stdout:
        return None
    return sorted(line[1:] for line in p.stdout.splitlines() if line.startswith("n/"))


def in_use(path: str, cwds) -> bool:
    """A process runs inside path. Unknown process list counts as in use."""
    if cwds is None:
        return True
    real = os.path.realpath(path)
    return any(c in (path, real) or c.startswith((path + os.sep, real + os.sep))
               for c in cwds)


def drive_unmounted(path: str) -> bool:
    """A missing path on removable media whose drive is not mounted.

    Mounted means some existing ancestor below the media root is a mount point.
    """
    if os.name == "nt":
        return True  # Missing checkouts may be disconnected or inaccessible.
    prefix = next((m for m in REMOVABLE_MEDIA if path.startswith(m)), None)
    if not prefix:
        return False
    p = Path(path).parent
    while str(p) + "/" != prefix and len(p.parts) > 1:
        if p.exists() and os.path.ismount(p):
            return False
        p = p.parent
    return True


def check_removal_path(path):
    path = Path(os.path.abspath(path))
    if len(path.parts) < 3 or path in (HOME, HOME.parent, Path("/")) or path.parent == HOME:
        raise RuntimeError(f"refusing to delete {path}")
    return path


def safe_rmtree(path: Path):
    """Delete a file or tree, refusing anything that looks like a root or a home folder."""
    path = check_removal_path(path)
    import build_retention

    build_retention.require(STATE_DIR, path)
    inventory.guard_multica(STATE_DIR, path)
    if path.is_symlink() or path.is_file():
        path.unlink()
        return

    def onerror(func, p, _exc):  # read-only files and folders (node_modules, Go modules)
        for target in (os.path.dirname(p), p):
            try:
                os.chmod(target, stat.S_IRWXU)
            except OSError:
                pass
        func(p)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=onerror)
    else:
        shutil.rmtree(path, onerror=onerror)


def item_key(kind, path, repo="", branch=""):
    return "|".join([kind, str(path), str(repo), branch])


def item(kind, cls, path, note, size=0, **extra):
    d = {"kind": kind, "class": cls, "path": str(path) if path else "", "note": note, "size": size}
    d.update(extra)
    d["key"] = item_key(kind, d["path"], d.get("repo", ""), d.get("branch", ""))
    return d


# ---------------------------------------------------------------- git

def default_base(repo) -> str:
    head = git(repo, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
    if head:
        return head.split("/", 1)[1]
    for b in ("main", "master", "trunk", "develop"):
        if git_ok(repo, "rev-parse", "-q", "--verify", f"refs/heads/{b}"):
            return b
    return git(repo, "branch", "--show-current") or "main"


def pr_states(repo, base) -> dict:
    """branch -> (state, number, headOid). A PR merged into another branch doesn't count as merged."""
    if os.environ.get("AGENT_CLEANUP_NO_GH"):
        return {}
    p = run(["gh", "pr", "list", "--state", "all", "--limit", "1000",
             "--json", "headRefName,state,number,headRefOid,baseRefName"], cwd=repo, timeout=60)
    if not p or p.returncode != 0:
        return {}
    prs = {}
    for pr in reversed(json.loads(p.stdout or "[]")):  # oldest first, so newer ones overwrite
        state = pr["state"]
        if state == "MERGED" and pr.get("baseRefName") != base:
            state = "CLOSED"  # merged into a stacked parent, not into base
        cur = prs.get(pr["headRefName"])
        if cur is None or state != "CLOSED":
            prs[pr["headRefName"]] = (state, pr["number"], pr["headRefOid"])
    return prs


def worktrees(repo):
    """Parsed `git worktree list --porcelain`."""
    out = git(repo, "worktree", "list", "--porcelain") or ""
    wts, cur = [], None
    for line in out.splitlines() + [""]:
        if line.startswith("worktree "):
            cur = {"path": str(Path(line[9:])), "head": "", "branch": "", "locked": False, "bare": False}
        elif cur is None:
            continue
        elif line.startswith("HEAD "):
            cur["head"] = line[5:]
        elif line.startswith("branch "):
            cur["branch"] = re.sub(r"^refs/heads/", "", line[7:])
        elif line.startswith("locked"):
            cur["locked"] = True
        elif line == "bare":
            cur["bare"] = True
        elif line == "":
            wts.append(cur)
            cur = None
    return wts


def rebasing_branch(path):
    """Branch being rebased in this checkout, or None."""
    gitdir = git(path, "rev-parse", "--absolute-git-dir")
    for d in ("rebase-merge", "rebase-apply"):
        f = Path(gitdir or "/nonexistent") / d / "head-name"
        if f.is_file():
            return re.sub(r"^refs/heads/", "", f.read_text().strip())
    return None


def disposable(rel: str) -> bool:
    rel = rel.rstrip("/")
    for part in rel.split("/"):  # The enclosing artifact owns its contents, including logs.
        if part in BUILD_OUTPUT:
            return False
        if part in DISPOSABLE_NAMES:
            return True
    return rel.endswith(DISPOSABLE_SUFFIXES) or any(f"/{d}/" in f"/{rel}/" for d in DISPOSABLE_PATHS)


def worktree_state(path):
    """Hash Git's index object IDs and the actual bytes of every non-disposable change."""
    dirty, kept, state = 0, [], hashlib.sha256()
    try:
        # NUL delimiters preserve arbitrary names. Disabling renames gives one path per record.
        status = run_archive.run_tool(["git", "-C", path, "status", "--porcelain=v2", "-z", "--no-renames",
                                       "--untracked-files=all", "--ignored=matching", "--ignore-submodules=none"],
                                      check=True)
        # Git can warn about unreadable directories and still exit successfully.
        if status.stderr or (status.stdout and not status.stdout.endswith(b"\0")):
            raise ValueError
        for record in status.stdout.split(b"\0"):
            if not record:
                continue
            if record.startswith(b"! "):
                name = os.fsdecode(record[2:])
                if disposable(name):
                    continue
                kept.append(ascii(name)[1:-1])
            elif record.startswith(b"? "):
                name = os.fsdecode(record[2:])
                dirty += 1
                if name.endswith("/"):  # Nested repository.
                    raise ValueError
            elif record.startswith(b"1 "):
                _, _, sub, _, _, mode, _, _, raw = record.split(b" ", 8)
                if sub != b"N...":
                    raise ValueError
                dirty += 1
                if mode == b"000000":  # Deleted in the index or worktree.
                    state.update(record + b"\0")
                    continue
                name = os.fsdecode(raw)
            else:
                raise ValueError  # Unmerged index or unsupported record.
            stamp = deep_fingerprint(Path(path, name))
            if not stamp:
                raise ValueError
            state.update(record + b"\0" + stamp[1].encode())
        return dirty, kept, state.hexdigest()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, [], ""


class RepoScan:
    """Classifies one repository's worktrees and local branches."""

    def __init__(self, repo: Path, opts, cwds, pins):
        self.pins = pins
        self.repo, self.opts, self.cwds = repo, opts, cwds
        self.base = opts.base or default_base(repo)
        self.base_ref = f"origin/{self.base}"
        if not git_ok(repo, "rev-parse", "-q", "--verify", f"refs/remotes/{self.base_ref}"):
            self.base_ref = self.base
        self.base_tree = git(repo, "rev-parse", f"{self.base_ref}^{{tree}}")
        self.prs = pr_states(repo, self.base) if self.base_tree else {}

    def content_merged(self, head) -> bool:
        """True when merging head into base changes nothing (catches squash and rebase merges)."""
        p = run(["git", "-C", str(self.repo), "merge-tree", "--write-tree", self.base_ref, head])
        if p and p.returncode == 0:
            return p.stdout.split("\n", 1)[0].strip() == self.base_tree
        if p and p.returncode == 1:  # conflicts
            return False
        return git_ok(self.repo, "merge-base", "--is-ancestor", head, self.base_ref)  # git < 2.38

    def creation(self, br):
        """(reflog entries, creation time) for a local branch; (0, None) without a reflog."""
        log = git(self.repo, "reflog", "show", "--date=unix", "--format=%gd", f"refs/heads/{br}", "--")
        stamps = re.findall(r"@\{(\d+)\}", log or "")
        return (len(stamps), float(stamps[-1])) if stamps else (0, None)

    def upstream_alive(self, br) -> bool:
        up = git(self.repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", f"{br}@{{upstream}}")
        return bool(up) and git_ok(self.repo, "rev-parse", "-q", "--verify", f"refs/remotes/{up}")

    def no_own_commits(self, br, head, age):
        """Class for a branch whose head is already an ancestor of base."""
        stale = self.opts.stale_days
        entries, created = self.creation(br) if br else (0, None)
        if entries == 1:  # only the creation entry: nothing was ever committed to it
            if NOW - created <= stale * DAY:
                return "KEEP-ACTIVE", "new branch, no commits yet"
            return "REMOVE", f"created {day(created)}, never committed to"
        if entries == 0:
            if age <= stale:
                return "KEEP-ACTIVE", "no commits of its own; recent"
            return "NEEDS-DECISION", "no commits of its own; no reflog to tell new from merged"
        if br and self.upstream_alive(br):
            return "KEEP-ACTIVE", "tracks a live remote branch; no commits beyond base"
        return "REMOVE", f"merged into {self.base_ref}"

    def classify(self, kind, br, path, head, locked, main_wt):
        """kept: ignored files git would delete that don't look regenerable."""
        state, num, oid = self.prs.get(br, ("", "", "")) if br else ("", "", "")
        last = float(git(self.repo, "log", "-1", "--format=%ct", head) or 0)
        touched = last
        if path:
            idx = git(path, "rev-parse", "--path-format=absolute", "--git-path", "index")
            if idx and os.path.exists(idx):
                touched = max(touched, os.stat(idx).st_mtime)
        age = int((NOW - touched) // DAY)
        unpushed = git(self.repo, "rev-list", "--count", head, "--not", "--remotes") or "?"
        pr = f"PR #{num} {state.lower()}" if num else "no PR"
        stale = self.opts.stale_days

        dirty, kept, fingerprint = 0, [], ""
        reversible = kind == "worktree" and getattr(self.opts, "quarantine", False)
        if path and path != main_wt and not locked:
            dirty, kept, fingerprint = worktree_state(path)
        if path == main_wt or br == self.base:
            cls, note = "SKIP", "main checkout / base branch"
        elif br and LONG_LIVED.match(br):
            cls, note = "SKIP", "long-lived branch"
        elif locked:
            cls, note = "SKIP", "locked"
        elif path and in_use(path, self.cwds):
            cls, note = "SKIP", "in use (a process is running inside it)"
        elif dirty is None:
            cls, note = "SKIP", "cannot verify git status or changed files; check by hand"
        elif dirty and reversible:
            cls, note = "SKIP", "uncommitted changes prevent worktree quarantine"
        elif dirty:
            cls, note = "NEEDS-DECISION", f"{dirty} uncommitted path(s), {pr}"
        elif kept and not reversible:
            shown = ", ".join(kept[:3]) + (", ..." if len(kept) > 3 else "")
            cls, note = "NEEDS-DECISION", f"{len(kept)} ignored path(s) removal would delete: {shown}"
        elif state == "OPEN":
            cls, note = "KEEP-ACTIVE", f"PR #{num} open"
        else:
            merged = self.content_merged(head)
            if state == "MERGED" and (oid == head or merged):
                cls, note = "REMOVE", f"PR #{num} merged"
            elif merged and git_ok(self.repo, "merge-base", "--is-ancestor", head, self.base_ref):
                cls, note = self.no_own_commits(br, head, age)
            elif merged:
                cls, note = "REMOVE", f"content already on {self.base_ref}"
            elif state == "MERGED":
                cls, note = "NEEDS-DECISION", f"commits after PR #{num} merged, {unpushed} unpushed"
            elif age <= stale:
                cls, note = "KEEP-ACTIVE", f"touched {age}d ago, {pr}"
            elif state == "CLOSED":
                cls, note = "NEEDS-DECISION", f"PR #{num} closed unmerged, {unpushed} unpushed"
            else:
                cls, note = "NEEDS-DECISION", f"stale {age}d, no PR, {unpushed} unpushed commit(s)"
        if cls == "REMOVE" and path:  # merged, but an agent or a person may still be working in it
            newest, complete = work_stamp(Path(path))
            if NOW - newest < getattr(self.opts, "recent_hours", 24) * 3600:  # older plans lack it
                cls, note = "KEEP-ACTIVE", f"{note}, but files touched {(NOW - newest) / 3600:.0f}h ago"
            elif not complete:
                cls, note = "NEEDS-DECISION", f"{note}, but too many files to confirm nothing changed recently"
        if reversible and cls in ("REMOVE", "NEEDS-DECISION"):
            try:
                fingerprint = recovery.worktree_snapshot({"path": path, "repo": self.repo, "branch": br,
                                                           "head": head})[0]
                note += "; retain branch and ignored files" if br else "; pin detached HEAD and ignored files"
            except (OSError, ValueError, RuntimeError) as error:
                cls, note = "SKIP", f"cannot recover worktree: {error}"
        elif cls == "REMOVE" and br and unpushed != "0":
            n = "local-only commits (count unknown)" if unpushed == "?" else f"{unpushed} local-only commit(s)"
            note += f"; {n} saved under refs/agent-cleanup/ on delete"
        return item(kind, cls, path, note, repo=str(self.repo), branch=br or "", head=head,
                    fingerprint=fingerprint if reversible else f"{head}:{fingerprint}",
                    last_commit=day(last) if last else "")

    def scan(self, only_key=None, scope=None):
        if not self.base_tree:
            return [item("repo", "SKIP", self.repo, f"no base branch '{self.base}' found",
                         repo=str(self.repo))]
        out, taken = [], set()  # taken: branches handled with their worktree
        wts = worktrees(self.repo)
        main_wt = wts[0]["path"] if wts else str(self.repo)
        # Branch rechecks still need all checkout and rebase reservations.
        branch_only = only_key and only_key.startswith("branch|")
        for wt in wts:
            path, br = wt["path"], wt["branch"]
            if scope and (not os.path.isdir(path) or not scope(Path(path), self.repo)):
                continue
            if only_key and only_key.startswith("worktree|") and only_key not in (
                    item_key("worktree", path, self.repo, br), item_key("worktree", path, self.repo)):
                continue
            if wt["bare"]:
                taken.add(br)
                continue
            if (os.path.lexists(path) and not owned_checkout(Path(path), self.repo)) or (
                    not os.path.isdir(path) and wt["locked"]):
                taken.add(br)
                out.append(item("worktree", "SKIP", path, "cannot verify repository ownership",
                                repo=str(self.repo), branch=br))
                continue
            if not os.path.isdir(path):
                if getattr(self.opts, "quarantine", False):
                    taken.add(br)
                    out.append(item("worktree", "SKIP", path, "no checkout to recover", repo=str(self.repo), branch=br))
                elif drive_unmounted(path):
                    taken.add(br)
                    out.append(item("worktree", "SKIP", path, "drive not mounted",
                                    repo=str(self.repo), branch=br))
                else:  # the branch is classified on its own below
                    out.append(item("worktree", "REMOVE", path, "directory is gone; unregister it",
                                    repo=str(self.repo), registered_branch=br, head=wt["head"],
                                    fingerprint=f"missing:{wt['head']}"))
                continue
            taken.add(br)
            rebasing = rebasing_branch(path)
            if rebasing:
                taken.add(rebasing)
                out.append(item("worktree", "SKIP", path, f"rebase of {rebasing} in progress",
                                repo=str(self.repo), branch=br))
                continue
            if not branch_only:
                out.append(self.classify("worktree", br, path, wt["head"], wt["locked"], main_wt))
        refs = ""
        if not scope and (not only_key or branch_only):
            refs = git(self.repo, "for-each-ref", "--format=%(refname:short)%09%(objectname)",
                       "refs/heads") or ""
        for line in refs.splitlines():
            br, head = line.split("\t")
            if br not in taken and (not only_key or only_key == item_key("branch", "", self.repo, br)):
                out.append(self.classify("branch", br, "", head, False, main_wt))
        if only_key:
            out = [row for row in out if row["key"] == only_key]
        protect_items(out, self.pins)
        if self.opts.remote and not only_key:
            out += self.remote_items(out)
        return out

    def remote_items(self, local):
        """origin branches whose local copy is REMOVE and whose remote tip is merged too."""
        out = []
        for it in local:
            br = it.get("branch")
            if it["class"] != "REMOVE" or not br:
                continue
            sha = git(self.repo, "rev-parse", "-q", "--verify", f"refs/remotes/origin/{br}")
            if not sha:
                continue
            state, _, oid = self.prs.get(br, ("", "", ""))
            if (state == "MERGED" and oid == sha) or self.content_merged(sha):
                out.append(item("remote-branch", "REMOVE", "", f"origin/{br} is merged",
                                repo=str(self.repo), branch=br, fingerprint=sha,
                                local_key=it["key"], local_fingerprint=it["fingerprint"]))
        return out


def main_repo_of(path: Path):
    """Main repository for a checkout (linked worktree or clone); None for submodules."""
    if git(path, "rev-parse", "--show-superproject-working-tree"):
        return None
    common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        return None
    common = Path(common)
    return common.parent if common.name == ".git" else common  # else: bare repository


def owned_checkout(path, repo):
    return (not path.is_symlink() and (path / ".git").exists()
            and not (os.name == "nt" and reparse(path))
            and (top := git(path, "rev-parse", "--show-toplevel")) and Path(top) == path
            and main_repo_of(path) == repo)


def is_orphan(d: Path) -> bool:
    """A linked worktree whose admin dir (and usually whole repo) no longer exists."""
    dotgit = d / ".git"
    if not dotgit.is_file():
        return False
    target = gitdir_target(dotgit)
    if target is None:
        return False
    if target.exists():
        return False
    return not drive_unmounted(str(target))


# ---------------------------------------------------------------- discovery

def in_state(path):
    return Path(path).resolve().is_relative_to(STATE_DIR.resolve())


def walk(root: Path, depth: int):
    """Yield (dirpath, dirnames, filenames) to `depth`, skipping WALK_SKIP and dot dirs."""
    if in_state(root):
        return
    state = STATE_DIR.resolve()
    root_depth = len(root.parts)
    for dirpath, dirnames, filenames in walk_tree(root):
        d = Path(dirpath)
        keep = []
        for n in dirnames:
            if n == "agent-runs" or n in WALK_SKIP or (n.startswith(".") and n not in (".claude", ".worktrees")):
                continue
            if d / n == state or (d / n).is_symlink():
                continue
            keep.append(n)
        dirnames[:] = keep if len(d.parts) - root_depth < depth else []
        yield d, dirnames, filenames


def discover(roots, agent_roots, depth):
    """Repos, orphaned worktrees and backup/archive candidates under the given roots."""
    repos, orphans, candidates = set(), [], []

    def checkout(d: Path):
        dotgit = d / ".git"
        if dotgit.is_dir():
            repos.add(d)
        elif is_orphan(d) and not any(p.name.endswith(".worktrees") for p in d.parents):
            orphans.append(d)
        elif dotgit.is_file():
            main = main_repo_of(d)
            if main:
                repos.add(main)

    for root in agent_roots:
        for d, dirnames, _ in walk(root, 3):
            if (d / ".git").exists():
                checkout(d)
                dirnames[:] = []
    for root in roots:
        for d, dirnames, filenames in walk(root, depth):
            if (d / ".git").exists():
                checkout(d)
            for n in list(dirnames):
                if BACKUP_DIR_RE.search(n):
                    candidates.append(d / n)
                    dirnames.remove(n)
            candidates += [d / f for f in filenames if ARCHIVE_RE.search(f)]
    for repo in list(repos):
        for sub in IN_REPO_WORKTREE_DIRS:
            base = repo / sub
            if base.is_dir():
                orphans += [d for d in base.iterdir() if is_orphan(d)]
    return sorted(repos), sorted(set(orphans)), sorted(set(candidates))


def deep_fingerprint(p: Path, *, inventory=None):
    """Only complete, stable inventories can authorize deleting unique data."""
    digest = hashlib.sha256()
    newest = 0
    stack = [p]
    count = 0
    total = 0
    try:
        while stack:
            current = stack.pop()
            count += 1
            if count > TREE_LIMIT:
                print(review.safe(f"Folder too large: {p} exceeds {TREE_LIMIT} entries. Review smaller subfolders."), file=sys.stderr)
                return None
            if os.name == "nt" and reparse(current):
                return None
            if inventory is not None and (current.name in MARKERS or current.name == ".git"):
                return None
            info = current.lstat()
            newest = max(newest, info.st_mtime)
            digest.update(os.fsencode(current.relative_to(p)) + b"\0")
            digest.update(f"{info.st_mode}:{info.st_size}:{info.st_mtime_ns}:{info.st_ino}\0".encode())
            if stat.S_ISDIR(info.st_mode):
                stack.extend(sorted(current.iterdir()))
            elif stat.S_ISREG(info.st_mode):
                total += info.st_size
                digest.update(run_archive.digest(current).encode())
            else:
                return None
    except OSError:
        return None
    if inventory is not None:
        inventory[str(p)] = total
    return newest, digest.hexdigest()


def in_checkout(path):
    return any(os.path.lexists(folder / ".git") for folder in (path, *path.parents))


def orphan_items(orphans, cwds):
    out = []
    for d in orphans:
        if in_use(str(d), cwds):
            continue
        stamp = deep_fingerprint(d)
        if not stamp:
            continue
        _, fp = stamp
        out.append(item("orphan-worktree", "NEEDS-DECISION", d,
                        "worktree whose repository is gone; any changes in it exist nowhere else",
                        fingerprint=fp))
    return out


def candidate_items(candidates, opts, cwds):
    out = []
    for p in candidates:
        if not (p.exists() or p.is_symlink()) or (p.is_dir() and in_use(str(p), cwds)):
            continue
        if NOW - p.lstat().st_mtime < opts.stale_days * DAY:
            continue
        if in_checkout(p.parent) and git(p.parent, "--literal-pathspecs", "ls-files", "--", p.name) != "":
            continue
        stamp = deep_fingerprint(p)
        if not stamp:
            continue
        newest, fp = stamp
        if NOW - newest < opts.stale_days * DAY:
            continue
        kind = "backup" if p.is_dir() else "archive"
        note = f"untouched since {day(newest)}"
        if (p / ".git").exists():
            note += "; contains a git checkout (check for unpushed work)"
        out.append(item(kind, "NEEDS-DECISION", p, note, fingerprint=fp))
    return out


def artifact_dirs(project: Path, is_git: bool):
    """Regenerable and build-output dirs inside a project."""
    found = []
    root_depth = len(project.parts)
    for dirpath, dirnames, _ in walk_tree(project):
        d = Path(dirpath)
        keep = []
        for n in dirnames:
            p = d / n
            if n == ".git" or p.is_symlink():
                continue
            if (p / ".git").exists() or n == "agent-runs" or n.endswith(".worktrees"):
                continue  # nested checkout: scanned on its own
            if n in ARTIFACT_DIRS:
                if is_artifact(project, p, n, is_git):
                    found.append(p)
                continue
            keep.append(n)
        dirnames[:] = keep if len(d.parts) - root_depth < 4 else []
    return found


def is_artifact(project, p: Path, name, is_git) -> bool:
    if name in ("venv", ".venv") and not (p / "pyvenv.cfg").exists():
        return False
    if name == "target" and not any((p.parent / m).exists() for m in ("Cargo.toml", "pom.xml")):
        return False
    if is_git:
        rel = os.path.relpath(p, project)
        return (git_ok(project, "check-ignore", "-q", "--", rel)
                and git(project, "--literal-pathspecs", "ls-files", "--", rel) == "")
    return name in UNAMBIGUOUS or name in ("venv", ".venv", "target")


def project_touched(project: Path, is_git: bool):
    """Newest activity in a project outside its artifact dirs, or None if too big to tell."""
    newest, _, complete = tree_stamp(project, skip=ARTIFACT_DIRS)
    if not complete:
        return None
    if is_git:
        newest = max(newest, float(git(project, "log", "-1", "--format=%ct") or 0))
        idx = git(project, "rev-parse", "--path-format=absolute", "--git-path", "index")
        if idx and os.path.exists(idx):
            newest = max(newest, os.stat(idx).st_mtime)
    return newest


def artifact_items(project: Path, is_git: bool, opts, cwds):
    if not is_git and in_checkout(project):
        return []
    touched = project_touched(project, is_git)
    if touched is None or NOW - touched < opts.stale_days * DAY or in_use(str(project), cwds):
        return []
    out = []
    dirs = []
    sizes = {}
    outputs = {}
    for path in artifact_dirs(project, is_git):
        if path.name in BUILD_OUTPUT or getattr(opts, "quarantine", False):
            stamp = deep_fingerprint(path, inventory=sizes)
            if not stamp:
                continue
            newest, outputs[path] = stamp
        else:
            newest, _, complete = tree_stamp(path, inventory=sizes)
            if not complete:
                continue
        if NOW - newest >= opts.stale_days * DAY:
            dirs.append(path)
    for kind, cls, names, why in (
            ("artifacts", "REMOVE", REGENERABLE, "the next install or build recreates them"),
            ("build-output", "NEEDS-DECISION", BUILD_OUTPUT, "may hold a release, export or hand-installed packages")):
        mine = [p for p in dirs if p.name in names]
        if mine:
            listed = ", ".join(sorted({p.name for p in mine}))
            out.append(item(kind, cls, project, f"{listed} in a project untouched since {day(touched)}; {why}",
                            paths=[str(p) for p in mine], is_git=is_git,
                            path_sizes={str(p): sizes[str(p)] for p in mine},
                            fingerprint=[touched, str(main_repo_of(project)) if is_git else "",
                                         {str(p): outputs[p] for p in mine if p in outputs}]))
    return out


# ---------------------------------------------------------------- storage

def cache_items(only=None):
    out = []
    search = run_archive.search_path(HOME)
    for name, locator, fallback, prune, note in CACHES:
        if only and only != name:
            continue
        cmd = []
        if prune:
            executable = run_archive.tool_path(prune[0], search)
            if not executable:
                continue
            cmd = [executable, *prune[1:]]
        if locator:
            p = run([cmd[0], *locator[1:]], cwd=str(HOME), timeout=30)
            if not p or p.returncode or not p.stdout.strip():
                continue
            path = Path(p.stdout.strip().splitlines()[-1])
        else:
            path = expand(fallback)
        if name == "npm":
            path = path / "_cacache"
        if not path.is_absolute() or not path.is_dir():
            continue
        how = " ".join(cmd) if cmd else "delete contents"
        out.append(item("cache", "REMOVE", path,
                        f"{name} cache; `{how}`" + (f" ({note})" if note else ""),
                        name=name, command=cmd))
    if only in (None, "docker") and (docker := run_archive.tool_path("docker", search)):
        server = run([docker, "info", "--format", "{{.ID}}"], cwd=str(HOME), timeout=20)
        if not server or server.returncode or not server.stdout.strip():
            return out
        p = run([docker, "system", "df", "--format", "{{.Type}}\t{{.Reclaimable}}"], cwd=str(HOME), timeout=20)
        if p and p.returncode == 0:
            for line in p.stdout.splitlines():
                kind, _, rec = line.partition("\t")
                if kind == "Build Cache":
                    size = docker_estimate(rec)
                    if size is None:
                        continue
                    out.append(item("cache", "REMOVE", "", "docker build cache; `docker builder prune -f`",
                                    size=size, name="docker", command=[docker, "builder", "prune", "-f"],
                                    fingerprint=server.stdout.strip()))
    return out


def prunable(path: Path, rule, keep_days: int):
    """(path, size) of what an agent-data rule allows deleting: old matching files, or old subdirs."""
    cutoff = NOW - keep_days * DAY
    if rule == "dirs":
        for d in sorted(path.iterdir()):
            if d.is_dir() and not d.is_symlink():
                newest, _, complete = tree_stamp(d)
                if complete and newest < cutoff:
                    yield str(d), du(d)
        return
    include = [g for g in rule if not g.startswith("!")]
    exclude = [g[1:] for g in rule if g.startswith("!")]
    for root, _dirs, files in walk_tree(path):
        for f in files:
            fp = os.path.join(root, f)
            rel = os.path.relpath(fp, path)
            if not any(fnmatch.fnmatch(rel, g) for g in include) or any(fnmatch.fnmatch(rel, g) for g in exclude):
                continue
            try:
                st = os.lstat(fp)
            except OSError:
                continue
            if st.st_mtime < cutoff:
                yield fp, st.st_size


def vscode_users():
    base = HOME / "Library/Application Support" if sys.platform == "darwin" else Path(
        os.getenv("XDG_CONFIG_HOME") or HOME / ".config")
    if os.name == "nt":
        base = Path(os.getenv("APPDATA") or HOME / "AppData/Roaming")
    users = [base / edition / "User" for edition in ("Code", "Code - Insiders")]
    if os.getenv("AGENT_CLEANUP_VSCODE_USER"):
        users.append(expand(os.environ["AGENT_CLEANUP_VSCODE_USER"]))
    return set(users)


def session_storage():
    """Yield (label, path, workspace metadata) without opening transcripts."""
    for label, path in (
        ("Codex", "$CODEX_HOME/sessions"), ("Codex", "$CODEX_HOME/archived_sessions"),
        ("Claude Code", "$CLAUDE_CONFIG_DIR/projects"), ("Gemini CLI", "~/.gemini/tmp"),
    ):
        yield label, expand(path), None
    copilot = Path(os.getenv("COPILOT_HOME") or HOME / ".copilot").expanduser()
    for name in ("session-state", "session-store.db", "logs"):
        yield "Copilot CLI", copilot / name, None
    for user in vscode_users():
        yield "VS Code agent sessions", user.parent / "agentSessionData", None
        yield "VS Code Copilot", user / "globalStorage/github.copilot-chat", None
        yield "VS Code", user / "globalStorage/emptyWindowChatSessions", None
        storage = user / "workspaceStorage"
        if not session_stat(storage):
            continue
        for workspace in storage.iterdir():
            info = session_stat(workspace)
            if info and stat.S_ISDIR(info.st_mode):
                for name in ("chatSessions", "chatEditingSessions"):
                    path = workspace / name
                    if session_stat(path):
                        yield "VS Code", path, workspace / "workspace.json"


def local_folder(value):
    """Decode only local absolute file URIs, including VS Code's escaped drive colon."""
    if not isinstance(value, str):
        return None
    uri = urlsplit(value)
    if uri.scheme != "file" or uri.netloc or uri.query or uri.fragment or not uri.path.startswith("/"):
        return None
    # CPython 3.13 checks the drive separator before decoding escapes.
    raw = re.sub(r"^/([a-zA-Z])%3[aA]/", r"/\1:/", uri.path) if os.name == "nt" else uri.path
    name = url2pathname(raw)
    if name.replace("\\", "/").startswith("//") or "\x00" in name:
        return None
    path = Path(name)
    return path if path.is_absolute() else None


def session_stat(path):
    """Distinguish absent session files from inaccessible or redirected ones."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or (os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError(f"linked session path {path}")
    return info


def session_metadata(db, *, metadata_only=False):
    uri = db.absolute().as_uri() + "?mode=ro"
    # Immutable mode bypasses locks. Only offline WAL databases need it to avoid creating sidecars.
    with db.open("rb") as stream:
        stream.seek(18)  # SQLite header write/read versions.
        wal_mode = stream.read(2) == b"\x02\x02"
    if metadata_only:
        if any(session_stat(Path(str(db) + suffix)) for suffix in ("-wal", "-shm", "-journal")):
            raise OSError("session data may be in use")
        uri += "&immutable=1"
    elif wal_mode and not session_stat(Path(str(db) + "-wal")) and not session_stat(Path(str(db) + "-journal")):
        uri += "&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='session_metadata' COLLATE NOCASE").fetchone():
            return {}  # Other session providers may use a different schema.
        return dict(conn.execute(
            "SELECT key, value FROM session_metadata WHERE key IN "
            "('copilot.worktree.path','copilot.worktree.repositoryRoot',"
            "'copilot.worktree.branchName','isArchived')"))


def session_databases(root):
    """Path.glob suppresses access errors, which could hide active sessions."""
    try:
        if not session_stat(root):
            return
        for directory in root.iterdir():
            info = session_stat(directory)
            if not info or not stat.S_ISDIR(info.st_mode):
                continue
            db = directory / "session.db"
            info = session_stat(db)
            if not info:
                continue
            if not stat.S_ISREG(info.st_mode) or not info.st_size:
                raise OSError(f"empty or unsafe session database {db}")
            yield db
    except OSError as exc:
        raise RuntimeError(f"Cannot inspect VS Code sessions under {root}: {exc}. Check access and rescan.") from exc


def copilot_worktrees(pins, *, metadata_only=False, restoring=None):
    """Read only explicit worktree metadata. Any non-archived session protects the checkout."""
    sessions = {}
    for user in vscode_users():
        for db in session_databases(user.parent / "agentSessionData"):
            try:
                meta = session_metadata(db, metadata_only=metadata_only)
                path = local_folder(meta.get("copilot.worktree.path", ""))
            except (sqlite3.Error, OSError, ValueError) as exc:
                raise RuntimeError(f"Cannot read VS Code session metadata at {db}: {exc}. "
                                   "Check the database and rescan.") from exc
            if not path:
                continue
            try:
                if path.is_symlink() or (os.name == "nt" and os.path.lexists(path) and reparse(path)):
                    pins.add(path.resolve())
                    continue
                path = path.resolve()
                repo = local_folder(meta.get("copilot.worktree.repositoryRoot", ""))
                flag = str(meta.get("isArchived")).lower()
                # A removed checkout has no pointers. Trust only matching archived metadata at its recorded path.
                if (restoring and repo and not os.path.lexists(path) and flag in ("true", "1")
                        and restoring == (path, repo.resolve(), meta.get("copilot.worktree.branchName"))):
                    continue
                checkout = linked_checkout(path, repo.resolve()) if repo else None
                if not checkout:
                    pins.add(path)
                    continue
                path, repo, branch = checkout
                if meta.get("copilot.worktree.branchName", branch) != branch:
                    pins.add(path)
                    continue
                state = {"true": "archived", "1": "archived", "false": "active",
                         "0": "active", "": "active"}.get(flag, "unknown")
                if state != "archived":
                    pins.add(path)
                previous = sessions.get(path)
                if not previous or previous[2] == "archived" or state == "active":
                    sessions[path] = (repo, branch, state)
            except (OSError, ValueError, TypeError, RuntimeError):
                pins.add(path)
    return sessions


def label_sessions(items, sessions, discover=False):
    """Keep metadata-only discoveries review-only and outside fetch and branch scans."""
    remaining = sessions.copy()
    for entry in items:
        entry.pop("session_state", None)  # Recheck may have copied the archived state from the plan.
        if entry["kind"] in ("artifacts", "build-output", "archive", "backup"):
            path = Path(entry["path"])
            for root in (path, *path.parents):
                if root in sessions:
                    entry["session_state"] = sessions[root][2]
                    break
            continue
        if entry["kind"] != "worktree":
            continue
        path = Path(entry["path"])
        session = remaining.pop(path, None)
        if not session:
            if client := checkout_client(path, Path(entry["repo"]), None):
                entry["agent"] = client
            continue
        repo, branch, state = session
        if Path(entry["repo"]) != repo or entry.get("branch") != branch:
            entry.update({"class": "SKIP", "note": "VS Code worktree registration changed"})
            continue
        entry.update(owner="VS Code Copilot", session_state=state)
        if state != "archived":
            entry["class"] = "SKIP"
        entry["note"] = f"VS Code Copilot ({state}) · " + entry["note"]
    if discover:
        for path, (repo, branch, state) in remaining.items():
            items.append(item("worktree", "SKIP", path, f"VS Code Copilot ({state}) · outside scan scope",
                              repo=str(repo), branch=branch, owner="VS Code Copilot", session_state=state))


def protected_paths(opts, sessions=None, *, metadata_only=False, include_state=True, restoring=None):
    """Rebuild local pins and recent single-folder VS Code activity on each pass."""
    paths = {expand(p).resolve() for p in os.getenv("AGENT_CLEANUP_PROTECT", "").split(os.pathsep) if p}
    paths.update(inventory.multica_roots(STATE_DIR))
    if getattr(opts, "cmd", "") == "storage":
        # Specialized image and Unreal maintenance have no build-family review.
        # Keep their existing dependency and revalidation checks in charge.
        import build_retention

        retention = build_retention.Snapshot(STATE_DIR)
        if retention.error:
            raise ValueError("Build retention index unavailable")
        for family, _ in retention.entries:
            root = Path(family["root"])
            paths.update({root, root.resolve()})
    if include_state:
        paths.add(STATE_DIR.resolve())
    found = copilot_worktrees(paths, metadata_only=metadata_only, restoring=restoring)
    if sessions is not None:
        sessions.update(found)
    for _, path, metadata in session_storage():
        paths.add(path.resolve())
        if not metadata:
            continue
        try:
            newest, _, complete = tree_stamp(path)
            if complete and NOW - newest >= getattr(opts, "recent_hours", 24) * 3600:
                continue
            if not session_stat(metadata):
                continue  # Empty editor windows need not have a folder mapping.
            folder = local_folder(json.loads(metadata.read_text(encoding="utf-8")).get("folder", ""))
            if folder:
                paths.add(folder.resolve())
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            raise RuntimeError(f"Cannot read VS Code workspace metadata at {metadata}: {exc}") from exc
    return paths


MARKERS = {".shared", ".active", ".keep", ".archive-ready", "agent-runs"}


def protected(path, pins, *, inspected=False, restoring=None):
    """Protect both sides of a containment overlap, including enclosing deletions."""
    path = Path(path).resolve()
    if any(p == path or p in path.parents or path in p.parents for p in pins):
        return True
    for container in path.parents:
        if container.name.endswith(".worktrees"):
            checkout = container / path.relative_to(container).parts[0]
            if restoring and checkout == path == restoring[0] and not os.path.lexists(path):
                continue
            owner = main_repo_of(checkout)
            if not owner or not owned_checkout(checkout, owner):
                return True
    if "agent-runs" in path.parts or path.name.endswith(".worktrees") or any(
            (p / m).exists() for p in path.parents for m in (".active", ".keep", ".shared", ".archive-ready")):
        return True

    if inspected:  # Artifact inventory already checked markers and nested repositories.
        return False
    try:
        for root, dirs, files in walk_tree(path, onerror=raise_walk_error) if path.is_dir() else ():
            if MARKERS.intersection(dirs) or MARKERS.intersection(files):
                return True
            if Path(root) != path and (".git" in dirs or ".git" in files):
                return True
            if ".git" in dirs:
                dirs.remove(".git")
    except OSError:
        return True
    return False


def protect_items(items, pins, *, inspected=False):
    import build_retention

    retention = build_retention.Snapshot(STATE_DIR)
    for entry in items:
        if entry["class"] in ("KEEP-ACTIVE", "SKIP") or not entry["path"]:
            continue
        paths = entry.get("paths", entry.get("targets", [entry["path"]]))
        family = {str(path): result for path in paths if (result := retention.inspect(path))}
        if family:
            entry["build_retention_by_path"] = family

        held = {path for path, result in family.items() if result["decision"] == "protect"}

        if entry["kind"] in ("artifacts", "build-output"):
            entry["paths"] = [p for p in entry["paths"] if str(p) not in held and not protected(p, pins, inspected=inspected)]
            entry["path_sizes"] = {p: entry["path_sizes"][p] for p in entry["paths"]}
            if entry["paths"]:
                continue
        elif not held and not protected(entry["path"], pins):
            continue
        entry.update({"class": "SKIP", "note": "protected workspace, session data, nested checkout or run"})


def selection_fingerprint(targets):
    """Bind a bulk action to the exact reviewed names and contents."""
    digest = hashlib.sha256()
    for target in sorted(targets):
        stamp = deep_fingerprint(target)
        if not stamp:
            return None
        digest.update(os.fsencode(target) + b"\0" + stamp[1].encode())
    return digest.hexdigest()


def agent_data_items(opts):
    out = []
    seen = set()
    selected = getattr(opts, "agent", None)
    labels = set().union(*(AGENT_LABELS.get(name, set()) for name in selected or ()))
    for label, path, _ in session_storage():
        if selected and label not in labels:
            continue
        if path.exists() and path.resolve() not in seen:
            seen.add(path.resolve())
            out.append(item("session-storage", "SKIP", path, f"{label} storage, review only", size=du(path)))
    for agent, d, what, retention, rule in AGENT_DATA:
        if selected and agent not in labels:
            continue
        path = expand(d)
        if not path.is_dir() or path.is_symlink():
            continue
        targets = {Path(p): size for p, size in prunable(path, rule, opts.keep_days)}
        old = sum(targets.values())
        if not targets or old < opts.min_size or not (fingerprint := selection_fingerprint(targets)):
            continue
        logical = sum(du(p, logical=True) for p in targets) if rule == "dirs" else old
        out.append(item("agent-data", "NEEDS-DECISION", path,
                        f"{agent} {what} older than {opts.keep_days}d; retention: {retention}",
                        size=old, logical_bytes=logical, agent=agent, rule=rule, keep_days=opts.keep_days,
                        fingerprint=fingerprint))
    return out


def trash_entries(t: Path):
    """Top-level items in the trash (Linux keeps them under files/ and info/)."""
    entries = []
    for sub in ((t / "files", t / "info") if (t / "files").is_dir() else (t,)):
        if sub.is_symlink():
            raise ValueError(f"Refusing linked trash directory {sub}")
        if sub.is_dir():
            entries += sorted(sub.iterdir())
    return entries


def trash_items(opts):
    for t in (HOME / ".local/share/Trash", HOME / ".Trash"):
        if t.is_dir() and not t.is_symlink():
            size = du(t)
            if size >= opts.min_size and (fingerprint := selection_fingerprint(trash_entries(t))):
                return [item("trash", "NEEDS-DECISION", t, "files already deleted to the trash",
                             size=size, fingerprint=fingerprint)]
    return []


# ---------------------------------------------------------------- scan

def safe_vibe_root(root):
    """Only auto-discover existing, user-owned directories under Linux's shared temp area."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        for directory in (root.parent, root):
            info = directory.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
                return False
    except OSError:
        return False
    return True


def default_roots(selected):
    for name, folder in AGENT_WORKTREE_ROOTS.items():
        if selected and name not in selected:
            continue
        root = expand(folder)
        if name != "vibe-kanban" or safe_vibe_root(root):
            yield name, root


def checkout_client(path, repo, selected):
    if (not selected or "claude" in selected) and repo / ".claude/worktrees" in path.parents:
        return "claude"
    return next((name for name, root in default_roots(selected) if root.resolve() in path.parents), None)


def in_agent_scope(path, repo, selected, sessions):
    """Match registered checkouts by verified session or configured storage location."""
    if path in sessions:
        return "copilot" in selected
    return checkout_client(path, repo, selected) is not None


def fetch_problem(repo):
    try:
        result = run_archive.run_tool(["git", "-C", str(repo), "fetch", "--prune", "--quiet"],
                                      timeout=120, text=True)
    except subprocess.TimeoutExpired:
        return "fetch timed out"
    except OSError:
        return "could not run fetch"
    return f"fetch failed (exit {result.returncode})" if result.returncode else ""


def scan(opts):
    sessions = {}
    pins = protected_paths(opts, sessions)
    cwds = process_cwds()
    if os.name == "nt":
        print("Windows checks for busy files and directories at apply time. Close editors first.",
              file=sys.stderr)
    elif cwds is None:
        print("warning: could not list running processes; every worktree is treated as in use",
              file=sys.stderr)
    selected = getattr(opts, "agent", None)

    def scope(path, repo):
        return in_agent_scope(path, repo, selected, sessions)

    extra = os.environ.get("AGENT_CLEANUP_WORKTREE_ROOTS", "").split(os.pathsep)
    agent_roots = [root for _, root in default_roots(selected)]
    agent_roots.extend(expand(p) for p in opts.agent_root + extra if p)
    for folder in agent_roots + [expand(r) for r in opts.root + opts.repo]:
        if folder.exists():
            run_archive.check_windows_path(folder)
    agent_roots = sorted({p.resolve() for p in agent_roots if p.is_dir()})
    roots = sorted({expand(r).resolve() for r in opts.root})
    repos, orphans, candidates = discover(roots, agent_roots, opts.depth)
    for r in opts.repo:
        main = main_repo_of(Path(r).expanduser())
        if main:
            repos.append(main)
    repos = sorted({p.resolve() for p in repos if not in_state(p)})
    cats = set(opts.only or CATEGORIES)
    items = []

    if opts.fetch and "git" in cats:
        with cf.ThreadPoolExecutor(8) as ex:
            problems = dict(zip(repos, ex.map(fetch_problem, repos)))
        for repo, problem in problems.items():
            if problem:
                note = f"scan incomplete: {problem}. Skipping repository. Retry with --fetch."
                print(review.safe(f"warning: {repo}: {note}"), file=sys.stderr)
                items.append(item("repo", "SKIP", repo, note, repo=str(repo)))
        repos = [repo for repo in repos if not problems[repo]]
    if "git" in cats:
        with cf.ThreadPoolExecutor(8) as ex:
            for res in ex.map(lambda r: RepoScan(r, opts, cwds, pins).scan(scope=scope if selected else None), repos):
                items += res
        if not selected:
            items += orphan_items(orphans, cwds)
    if "artifacts" in cats:
        removable = {i["path"] for i in items if i["class"] == "REMOVE"}
        projects = {}
        for r in repos:
            for wt in worktrees(r):
                if selected and not scope(Path(wt["path"]), r):
                    continue
                if (not wt["bare"] and not wt["locked"] and os.path.isdir(wt["path"])
                            and wt["path"] not in removable and owned_checkout(Path(wt["path"]), r)
                            and not rebasing_branch(wt["path"])):
                    projects.setdefault(Path(wt["path"]), True)
        for root in (() if selected else roots):  # non-git projects directly under a root
            if in_state(root):
                continue
            for d in sorted(root.iterdir()) if root.is_dir() else []:
                if (d.is_dir() and not d.is_symlink() and not (d / ".git").exists()
                        and not d.name.startswith(".") and not d.name.endswith(".worktrees") and not in_state(d)):
                    projects.setdefault(d, False)
        with cf.ThreadPoolExecutor(8) as ex:
            for res in ex.map(lambda kv: artifact_items(kv[0], kv[1], opts, cwds), projects.items()):
                items += res
    if "archives" in cats:
        items += candidate_items(candidates, opts, cwds)
    if "caches" in cats:
        items += cache_items()
    if "agents" in cats:
        items += agent_data_items(opts)
    if "trash" in cats:
        items += trash_items(opts)

    protect_items((i for i in items if i["kind"] != "worktree"), pins, inspected=True)
    label_sessions(items, sessions, discover="git" in cats and (not selected or "copilot" in selected))

    def size_of(i):
        if not i["path"] or i["kind"] == "branch" or i["class"] in ("KEEP-ACTIVE", "SKIP"):
            return i["size"]
        if "paths" in i:
            return unique_bytes([i])
        # Preserve the original size for threshold filtering, ordering and execution.
        if "logical_bytes" not in i:
            i["logical_bytes"] = du(i["path"], logical=True)
        return i["size"] or du(i["path"])

    with cf.ThreadPoolExecutor(8) as ex:
        for i, size in zip(items, ex.map(size_of, items)):
            i["size"] = size
    # Storage-only items below the threshold are noise; git items always show.
    items = [i for i in items if i["kind"] in ("worktree", "branch", "remote-branch", "orphan-worktree",
                                               "repo") or i["size"] >= opts.min_size]
    order = {c: n for n, c in enumerate(CLASSES)}
    items.sort(key=lambda i: (order[i["class"]], -i["size"], i["kind"], i["path"], i.get("branch", "")))
    for n, i in enumerate(items, 1):
        i["id"] = n
    return items


def unique_bytes(items):
    """Count whole directories once, including any separately listed children."""
    sizes = {}
    extra = 0
    for entry in items:
        size = entry.get("logical_bytes", entry["size"])
        if "path_sizes" in entry:
            sizes.update(entry["path_sizes"])
        elif not entry["path"] or entry["kind"] == "agent-data":
            # Docker estimates and filtered subsets have no whole-directory target.
            extra += size
        elif size:
            sizes[entry["path"]] = size

    roots = {Path(path): size for path, size in sizes.items()}
    for path, size in roots.items():
        if not any(parent in roots for parent in path.parents):
            extra += size
    return extra


def render(items, show_all: bool):
    header = {
        "REMOVE": "REMOVE: safe to reclaim (merged, regenerable, or already gone)",
        "NEEDS-DECISION": "NEEDS-DECISION: holds something unique; delete only on an explicit pick",
        "KEEP-ACTIVE": "KEEP-ACTIVE: in use or recent; left alone",
        "SKIP": "SKIP: never touched",
    }
    lines = []
    recommended = [i for i in items if i["class"] == "REMOVE"]
    review = [i for i in items if i["class"] == "NEEDS-DECISION"]
    rec = unique_bytes(recommended)
    combined = unique_bytes(recommended + review)
    for cls in CLASSES:
        group = [i for i in items if i["class"] == cls]
        if not group:
            continue
        total = combined - rec if cls == "NEEDS-DECISION" else unique_bytes(group)
        suffix = " additional" if cls == "NEEDS-DECISION" else ""
        lines.append(f"\n{header[cls]}  [{len(group)} item(s), {human(total)}{suffix}]")
        if cls in ("KEEP-ACTIVE", "SKIP") and not show_all:
            lines.append("  (listed with --all)")
            continue
        for i in group:
            where = short(i["path"] or i.get("repo") or i.get("name", ""))
            estimate = i.get("logical_bytes", i["size"])
            size = human(estimate) if estimate else "-"
            why = (f"{i['branch']} · " if i.get("branch") else "") + i["note"]
            lines.append(f"  {i['id']:>3}  {size:>9}  {i['kind']:<15} {where}")
            lines.append(f"  {'':>3}  {'':>9}  {'':<15} {why}")
    lines.append(f"\nEstimated logical size: {human(rec)} recommended (REMOVE), up to {human(combined)} with NEEDS-DECISION.")
    lines.append("Net savings unknown.")
    return "\n".join(lines)


def plan_id(raw):
    # The legacy client shares this state directory and accepts plain SHA-256 tokens.
    return hashlib.sha256(b"agent-custodian/plan/v1\0" + raw).hexdigest()[:24]


def save_plan(opts, items):
    inventory.guard_multica(STATE_DIR, STATE_DIR / "host-id")
    plan = {"product": recovery.PRODUCT, "schema": recovery.SCHEMA,
            "host_id": recovery.host_id(STATE_DIR, create=True),
            "version": VERSION, "created": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "created_ts": NOW, "options": {k: v for k, v in vars(opts).items() if k != "func"},
            "items": items}
    plan["platform"] = sys.platform
    raw = json.dumps(plan).encode()
    token = plan_id(raw)
    target = STATE_DIR / f"{token}.json"
    with tempfile.TemporaryDirectory(dir=STATE_DIR) as temp:
        staged = Path(temp) / "plan"
        staged.write_bytes(raw)
        staged.replace(target)
    return token, plan


def cmd_scan(opts):
    items = scan(opts)
    token, plan = save_plan(opts, items)
    target = STATE_DIR / f"{token}.json"
    for old in STATE_DIR.glob("*.json"):
        if re.fullmatch(r"[a-f0-9]{24}", old.stem) and old != target:
            try:
                if (NOW - old.lstat().st_mtime > PLAN_MAX_AGE_HOURS * 3600
                        and old.is_file() and not old.is_symlink() and plan_id(old.read_bytes()) == old.stem):
                    old.unlink()
            except OSError:
                pass  # Another client may already have expired it.
    if opts.json:
        print(json.dumps(dict(plan, plan_id=token), indent=1))
        return 0
    print(f"Agent Custodian {VERSION} scan, {plan['created']}. Plan saved to {short(target)}")
    print(render(items, opts.all))
    flags = "--quarantine --dry-run <ids>" if opts.quarantine else "--dry-run <ids>  (or --recommended)"
    print(f"Preview: apply --plan {token} {flags}")
    return 0


# ---------------------------------------------------------------- apply

def parse_ids(tokens, count):
    ids = set()
    for tok in tokens:
        for part in tok.split(","):
            if not part:
                continue
            m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
            if not m or (m.group(2) and int(m.group(2)) < int(m.group(1))):
                raise ValueError(f"bad id or range: {part}")
            first, last = int(m.group(1)), int(m.group(2) or m.group(1))
            if first < 1 or last > count:
                raise ValueError(f"unknown id or range: {part}")
            ids.update(range(first, last + 1))
    return ids


def recheck(entry, opts):
    """Rebuild only the reviewed target after slow size and lock checks."""
    kind = entry["kind"]
    path = Path(entry["path"]) if entry["path"] else None
    if (entry.get("repo") and in_state(entry["repo"])) or (path and in_state(path)):
        return None
    if sys.platform.startswith("linux"):
        vibe = Path(AGENT_WORKTREE_ROOTS["vibe-kanban"])
        for target in (path, Path(entry["repo"]) if entry.get("repo") else None):
            if target and (target == vibe or vibe in target.parents) and not safe_vibe_root(vibe):
                return None
    cwds = process_cwds()
    rows = []
    repo = None
    if kind in ("worktree", "branch", "remote-branch"):
        repo = Path(entry["repo"])
        if repo.is_dir():
            scanner = RepoScan(repo, opts, cwds, set())
            if kind == "remote-branch":
                if not scanner.base_tree or scanner.prs.get(entry["branch"], ("",))[0] == "OPEN":
                    return None
                key = entry["local_key"]
                if key in opts.removed:
                    # Only allow a missing ref after we removed its reviewed local item.
                    ref = run(["git", "-C", str(repo), "show-ref", "--verify", "--quiet",
                               "refs/heads/" + entry["branch"]])
                    if not ref or ref.returncode != 1:
                        return None
                    local = [entry]
                else:
                    local = scanner.scan(only_key=key)
                    protect_items(local, protected_paths(opts))
                    if not local or local[0].get("fingerprint") != entry["local_fingerprint"]:
                        return None
                rows = scanner.remote_items(local)
            else:
                rows = scanner.scan(only_key=entry["key"])
    elif kind == "orphan-worktree" and path.is_dir() and is_orphan(path):
        rows = orphan_items([path], cwds)
    elif kind in ("archive", "backup"):
        rows = candidate_items([path], opts, cwds)
    elif kind in ("artifacts", "build-output") and path.is_dir():
        if path.is_symlink() or (path / ".git").exists() != entry["is_git"]:
            return None
        if entry["is_git"]:
            repo = main_repo_of(path)
            if not repo or not owned_checkout(path, repo) or rebasing_branch(path) or not any(
                    wt["path"] == str(path) and not wt["locked"] for wt in worktrees(repo)):
                return None
        rows = artifact_items(path, entry["is_git"], opts, cwds)
    elif kind in ("trash", "agent-data") and path.is_dir() and not path.is_symlink():
        if kind == "trash":
            targets = trash_entries(path)
        elif any(path == expand(d) and entry["rule"] == rule for _, d, _, _, rule in AGENT_DATA):
            targets = [Path(p) for p, _ in prunable(path, entry["rule"], entry["keep_days"])]
        else:
            return None
        rows = [dict(entry, fingerprint=selection_fingerprint(targets), targets=targets)]
    elif kind == "cache":
        rows = [row for row in cache_items(entry["name"]) if row["command"] == entry["command"]]
    current = next((row for row in rows if row["key"] == entry["key"]), None)
    if current is None:
        return None
    sessions = {}
    pins = protected_paths(opts, sessions)
    protect_items([current], pins)
    label_sessions([current], sessions)
    if getattr(opts, "agent", None) and repo and not in_agent_scope(path, repo, opts.agent, sessions):
        return None
    if current.get("session_state") != entry.get("session_state"):
        return None
    return current


def save_tip(repo, ref, tip):
    """Create only if absent. An identical direct pin is already safe."""
    if git(repo, "symbolic-ref", "-q", ref):
        return False
    if git_ok(repo, "update-ref", "--no-deref", ref, tip, ""):
        return True
    return (git(repo, "symbolic-ref", "-q", ref) is None
            and git(repo, "show-ref", "--verify", "--hash", ref) == tip)


def rescue_branch(repo, br, expected=None):
    """Save a branch tip that no remote has under refs/agent-cleanup/ before deleting it.

    An unknown count counts as unpushed; raises when the tip can't be saved.
    """
    sha = git(repo, "rev-parse", "-q", "--verify", f"refs/heads/{br}")
    if not sha:
        raise RuntimeError(f"could not resolve branch {br} to save it; nothing deleted")
    if expected is not None and sha != expected:
        raise PlanChanged(f"branch {br} moved; nothing deleted")
    if git(repo, "rev-list", "--count", sha, "--not", "--remotes") == "0":
        return ""
    ref = f"refs/agent-cleanup/branches/{br}-{sha[:10]}"
    if not save_tip(repo, ref, sha):
        raise RuntimeError(f"could not save {br} as {ref}; nothing deleted")
    return f"; local-only commits saved as {ref}"


def delete_branch(repo, br, head):
    """Check checkout reservations and atomically delete only the reviewed tip."""
    ref = f"refs/heads/{br}"
    inventory.guard_multica(STATE_DIR, repo)
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common or recovery.git_busy(Path(common)):
        raise RuntimeError("repository busy or unavailable")
    trees = git(repo, "worktree", "list", "--porcelain", "-z")
    if not trees or any(field.casefold() == "branch " + ref.casefold() for field in trees.split("\0")):
        raise RuntimeError("branch checked out or worktree list unavailable")
    if not head or git(repo, "symbolic-ref", "-q", ref):
        raise RuntimeError("missing tip or symbolic branch")
    p = run(["git", "-C", repo, "update-ref", "--no-deref", "-d", ref, head])
    if not p or p.returncode:
        raise RuntimeError(p.stderr.strip() if p else "git not found")
    # Match git branch -D's removal of local tracking settings.
    exists = run(["git", "-C", repo, "show-ref", "--verify", "--quiet", ref])
    if exists and exists.returncode == 1:
        git(repo, "config", "--local", "--remove-section", f"branch.{br}")


@dataclass
class ApplyResult:
    text: str
    freed: int = 0
    partial: bool = False


def remove_many(paths, success):
    paths = list(paths)
    for index, target in enumerate(paths):
        try:
            safe_rmtree(Path(target))
        except (OSError, ValueError, RuntimeError) as error:
            if not index:
                raise RuntimeError(f"failed at {target} ({error}); inspect before retrying") from error
            removed = ", ".join(map(str, paths[:index]))
            pending = ", ".join(map(str, paths[index + 1:])) or "none"
            return ApplyResult(f"removed {removed}; failed at {target} ({error}); not attempted: {pending}", partial=True)
    return ApplyResult(success)


def docker_estimate(text):
    # The reclaimable field may include a parenthesized percentage.
    return docker_reclaimed("Total: " + text.partition("(")[0].strip())


def docker_reclaimed(output):
    # Docker reports SI sizes. Only accept an explicit final total.
    match = re.search(r"(?im)^(?:Total reclaimed space|Total):[ \t]*(\d{1,16}(?:\.\d+)?)\s*([KMGT]?)B\s*\Z", output)
    if match:
        from decimal import Decimal
        return int(Decimal(match[1]) * 1000 ** "_KMGT".index(match[2].upper() or "_"))
    return None


def execute(i, opts):
    """Perform one item's action after review."""
    k, path, repo, br = i["kind"], i["path"], i.get("repo", ""), i.get("branch", "")
    if opts.dry_run:
        return ApplyResult("would " + describe(i, opts.force))
    import build_retention

    targets = i.get("paths", i.get("targets", [path] if path else []))
    for target in targets:
        build_retention.require(STATE_DIR, target, i.get("build_retention_by_path", {}).get(str(target)))
    inventory.guard_multica(STATE_DIR, repo, *i.get("paths", [path]), *i.get("targets", []))
    if k == "worktree":
        rescue = ""
        head = i.get("head")
        if not br and not i.get("registered_branch") and head and not git(
                repo, "for-each-ref", "--count=1", "--contains", head):  # detached, reachable from no ref
            ref = f"refs/agent-cleanup/{Path(path).name}-{head[:10]}"
            if not save_tip(repo, ref, head):
                raise RuntimeError(f"could not save detached HEAD as {ref}; nothing removed")
            rescue = f"; detached HEAD saved as {ref}"
        if br and i["class"] == "REMOVE":  # its branch goes too: save it while nothing is removed yet
            rescue += rescue_branch(repo, br, head)
        args = ["git", "-C", repo, "worktree", "remove"]
        if opts.force and i["class"] == "NEEDS-DECISION":
            args.append("--force")
        inventory.guard_multica(STATE_DIR, repo, path)
        build_retention.require(STATE_DIR, path, i.get("build_retention_by_path", {}).get(path))
        p = run(args + [path])
        if not p or p.returncode != 0:
            raise RuntimeError("git refused: " + (p.stderr.strip() if p else "git not found") + rescue)
        if i.get("fingerprint", "").startswith("missing:"):
            kept = f"; branch {i['registered_branch']} kept" if i.get("registered_branch") else ""
            return ApplyResult("unregistered" + kept + rescue)
        if br and i["class"] == "REMOVE":
            try:
                delete_branch(repo, br, head)
            except (OSError, ValueError, RuntimeError) as error:
                return ApplyResult(f"worktree removed; branch {br} kept ({error})" + rescue, partial=True)
            return ApplyResult(f"worktree removed, branch {br} deleted" + rescue)
        return ApplyResult("worktree removed" + (f"; branch {br} kept (has unmerged work)" if br else "") + rescue)
    if k == "branch":
        rescue = rescue_branch(repo, br, i["head"])
        try:
            delete_branch(repo, br, i["head"])
        except (OSError, ValueError, RuntimeError) as error:
            raise RuntimeError(f"git refused: {error}" + rescue) from error
        return ApplyResult(f"branch {br} deleted (was {i['head'][:10]})" + rescue)
    if k == "remote-branch":  # the lease refuses if origin moved since the scan
        p = run(["git", "-C", repo, "push", f"--force-with-lease=refs/heads/{br}:{i['fingerprint']}",
                 "origin", f":refs/heads/{br}"], timeout=120)
        if not p or p.returncode != 0:
            raise RuntimeError("push refused: " + (p.stderr.strip() if p else "git not found"))
        return ApplyResult(f"origin/{br} deleted")
    if k in ("artifacts", "build-output"):
        return remove_many(i["paths"], f"deleted {len(i['paths'])} dir(s)")
    if k in ("orphan-worktree", "archive", "backup"):
        safe_rmtree(Path(path))
        return ApplyResult("deleted")
    if k == "cache":
        if i["command"]:
            p = run(i["command"], cwd=str(HOME), timeout=1800)
            if not p or p.returncode != 0:
                raise RuntimeError(f"`{' '.join(i['command'])}` failed: " + (p.stderr.strip()[-300:] if p else ""))
            message = f"ran `{' '.join(i['command'])}`"
            if i["name"] == "docker":
                amount = docker_reclaimed(p.stdout)
                if amount is None:
                    return ApplyResult(message + "; reclaimed space unknown, excluded from total")
                return ApplyResult(message + f"; Docker reported {amount / 1e9:g} GB ({human(amount)}) reclaimed", amount)
            return ApplyResult(message)
        return remove_many(Path(path).iterdir(), "emptied")
    if k in ("agent-data", "trash"):
        message = "trash emptied" if k == "trash" else f"deleted {len(i['targets'])} item(s) older than {i['keep_days']}d"
        return remove_many(i["targets"], message)
    raise RuntimeError(f"no action for kind {k}")


def describe(i, force=False):
    k = i["kind"]
    flag = " --force" if force and i["class"] == "NEEDS-DECISION" else ""
    return {
        "worktree": f"git worktree remove{flag} {short(i['path'])}" + (" + delete reviewed branch " + i["branch"]
                                                                 if i.get("branch") and i["class"] == "REMOVE" else ""),
        "branch": f"delete reviewed branch {i.get('branch')}",
        "remote-branch": f"git push --force-with-lease=refs/heads/{i.get('branch')}:{i.get('fingerprint')} "
                         f"origin :refs/heads/{i.get('branch')}",
        "artifacts": "delete " + ", ".join(short(p) for p in i.get("paths", [])),
        "build-output": "delete " + ", ".join(short(p) for p in i.get("paths", [])),
        "cache": "run " + (" ".join(i.get("command") or []) or f"empty {short(i['path'])}"),
        "agent-data": f"delete {short(i['path'])} entries older than {i.get('keep_days')}d",
        "trash": f"empty {short(i['path'])}",
    }.get(k, f"delete {short(i['path'])}")


class PlanChanged(RuntimeError):
    """Reviewed evidence no longer matches."""


def reviewed(entry, scan_opts, targets):
    if os.name == "nt" and not all(windows_idle(Path(path)) for path in targets if os.path.lexists(path)):
        raise PlanChanged("busy, inaccessible or linked Windows target")
    current = recheck(entry, scan_opts)
    if not current:
        raise PlanChanged("no longer present, protected or now in use")
    if (current["class"] != entry["class"] or current.get("fingerprint") != entry.get("fingerprint")
            or current.get("build_retention_by_path") != entry.get("build_retention_by_path")):
        raise PlanChanged(f"changed since scan (now {current['class']}: {current['note']})")
    if "paths" in entry and set(entry["paths"]) != set(current["paths"]):
        raise PlanChanged("artifact selection changed since scan")
    return current


def execute_measured(entry, opts, scan_opts):
    """Measure at execution time because prior actions may have removed overlapping paths."""
    targets = entry.get("paths", [entry["path"]] if entry["path"] else [])
    before = {} if opts.dry_run else {path: du(path) for path in targets}
    result = execute(reviewed(entry, scan_opts, targets), opts)
    if before:
        result.freed = sum(max(size - du(path), 0) for path, size in before.items())
    return result


def load_plan(token: str, *, action="scan") -> dict:
    if not re.fullmatch(r"[a-f0-9]{24}", token):
        raise ValueError("Invalid plan ID. Use the ID from scan.")
    path = STATE_DIR / f"{token}.json"
    raw = path.read_bytes() if path.is_file() and not path.is_symlink() else b""
    if not raw or plan_id(raw) != token:
        raise ValueError("Plan missing or changed. Scan and review again.")
    plan = json.loads(raw)
    if (not isinstance(plan, dict) or plan.get("product") != recovery.PRODUCT
            or plan.get("schema") != recovery.SCHEMA or plan.get("version") != VERSION
            or plan.get("platform") != sys.platform or plan.get("host_id") != recovery.host_id(STATE_DIR)):
        raise ValueError("Foreign or outdated plan. Scan again with this installation.")
    created = plan.get("created_ts")
    if not isinstance(created, (int, float)) or not 0 <= time.time() - created <= PLAN_MAX_AGE_HOURS * 3600:
        raise ValueError("Expired or invalid plan timestamp. Scan again.")
    if (not isinstance(plan.get("options"), dict) or plan["options"].get("cmd") != action
            or not isinstance(plan.get("items"), list)
            or not isinstance(plan.get("created"), str)
            or any(not isinstance(row, dict) or row.get("id") != n or row.get("class") not in CLASSES
                   for n, row in enumerate(plan["items"], 1))):
        raise ValueError("Invalid plan contents. Scan again.")
    return plan


def cmd_hold(opts):
    recovery.set_hold(STATE_DIR / "recovery", opts.record, opts.cmd == "hold")
    print(f"{'Held' if opts.cmd == 'hold' else 'Released'} {opts.record}")
    return 0


def cmd_purge(opts):
    root = STATE_DIR / "recovery"
    if opts.expired:
        if opts.apply or opts.ids:
            raise ValueError("--expired only previews eligible recovery copies")
        pins = protected_paths(opts, include_state=False)
        items, skipped = recovery.preview_purge(root, time.time(), lambda path: protected(path, pins))
        token, plan = save_plan(opts, items)
        if opts.json:
            print(json.dumps(dict(plan, plan_id=token, skipped=skipped)))
        else:
            print(f"Purge preview {token}. {len(items)} eligible, {len(skipped)} unavailable. No copies removed.")
            for item in items:
                print(f"#{item['id']} {item['record']} {item['kind']} {human(item['size'])} "
                      f"expired {item['expires']} {json.dumps(item['path'])}")
            if items:
                print(f"Permanent removal: purge --plan {token} ITEM_IDS --apply")
        return 0
    if not opts.apply or not opts.ids or opts.json:
        raise ValueError("Use purge --plan PLAN_ID ITEM_IDS --apply for permanent removal")
    items = load_plan(opts.plan, action="purge")["items"]
    ids = parse_ids(opts.ids, len(items))

    def check(payload):
        load_plan(opts.plan, action="purge")
        if protected(payload, protected_paths(opts, include_state=False)):
            raise ValueError("Protected recovery copy")

    recovery.purge(root, [i for i in items if i["id"] in ids], opts.plan, check,
                   protected_original=lambda source: protected(source, protected_paths(opts, include_state=False)))
    return 0


def local_free(paths):
    try:
        if len({p.stat().st_dev for p in paths}) == 1:
            return shutil.disk_usage(STATE_DIR).free
    except OSError:
        pass
    return None


def cmd_quarantine(chosen, opts, scan_opts):
    paths = []
    repos = set()
    for entry in chosen:
        if (entry["kind"] not in review.QUARANTINE_KINDS
                or entry["class"] in ("KEEP-ACTIVE", "SKIP")):
            raise ValueError("Quarantine requires eligible archive, backup, artifact or linked worktree IDs")
        if entry["kind"] in ("artifacts", "worktree") and not getattr(scan_opts, "quarantine", False):
            raise ValueError("Rescan with scan --quarantine to review all folder contents")
        if entry["kind"] == "worktree":
            repos.add(Path(entry["repo"]))
        for path in map(Path, entry.get("paths", [entry["path"]])):
            check_removal_path(path)
            if any(p == path or p in path.parents or path in p.parents for p in paths):
                raise ValueError("Overlapping selections")
            paths.append(path)

    with nullcontext() if opts.dry_run else recovery.claim(STATE_DIR, [*paths, *repos]):
        if len(paths) > 1 and not opts.dry_run:
            for entry in chosen:
                reviewed(entry, scan_opts, entry.get("paths", [entry["path"]]))
                recovery.quarantine(entry, STATE_DIR / "recovery", opts.plan, dry_run=True)
        before = local_free([STATE_DIR, *paths])
        failures = 0
        for entry in chosen:
            targets = entry.get("paths", [entry["path"]])

            def check(source=None, entry=entry, targets=targets):
                load_plan(opts.plan)
                if source is None:
                    return reviewed(entry, scan_opts, targets)
                if protected(source, protected_paths(scan_opts)):
                    raise PlanChanged("target became protected")
                return None

            try:
                result = recovery.quarantine(check(), STATE_DIR / "recovery", opts.plan,
                                             recheck=check, dry_run=opts.dry_run)
            except (RuntimeError, ValueError, OSError) as error:
                result = f"stopped, inspect history: {error}"
                failures += 1
            print(review.safe(f"#{entry['id']} {result}"))
        if not opts.dry_run:
            after = local_free([STATE_DIR])
            change = f"{after - before:+d} bytes" if None not in (before, after) else "unknown"
            print(f"Net free-space change: {change}")
    return int(bool(failures))


def cmd_restore(opts):
    root = STATE_DIR / "recovery"
    record = recovery.load_record(root, opts.record)
    if record["kind"] == "run" and not opts.to:
        raise ValueError("Archived runs require --to NEW_PATH")
    destination = opts.to or Path(record["path"])
    targets = [destination, root / opts.record]
    git_tree = record["kind"] == "worktree"
    restoring = None
    if opts.detached and (not git_tree or not opts.to):
        raise ValueError("--detached requires a worktree and --to NEW_PATH")
    if git_tree:
        repo = Path(record["git"]["repo"])
        targets.append(repo)
        if destination == Path(record["path"]):
            restoring = destination, repo, record["git"]["branch"]

    def check():
        if protected(destination, protected_paths(opts, restoring=restoring), restoring=restoring):
            raise ValueError("Protected restore destination")

    if record["kind"] == "run" and opts.apply:
        recovery.check_run_restore(record, destination, root)
    with recovery.claim(STATE_DIR, targets) if opts.apply else nullcontext():
        check()
        if record["kind"] == "run":
            recovery.restore_run(record, destination, apply=opts.apply, root=root, recheck=check)
        elif git_tree:
            recovery.restore_worktree(record, destination, apply=opts.apply, root=root, detached=opts.detached,
                                      recheck=check)
            branch = record["git"]["branch"]
            label = "detached" if opts.detached or not branch else json.dumps(branch)
            print(f"Git worktree {label} at {record['git']['head']}")
        else:
            recovery.restore(record, destination, apply=opts.apply, root=root)
    print(f"{'Restored' if opts.apply else 'Restore preview'} {opts.record} to {json.dumps(str(destination))}")
    return 0


def cmd_review(opts):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Review requires an interactive terminal for input and output")
    plan = load_plan(opts.plan)
    scan_opts = plan["options"]

    def diagnose():
        import diagnostics

        roots = scan_opts["root"] + scan_opts["repo"]
        if not roots or not all(Path(p).is_absolute() for p in roots):
            print("Run diagnose --root DIR separately for a scan without absolute roots.")
            return
        diagnostics.command(argparse.Namespace(**{**scan_opts, "root": roots, "json": False}))

    ids = review.pick(plan, input, print, diagnose=diagnose)
    if not ids:
        return 0
    selected = [plan["items"][i - 1] for i in ids]
    quarantine = scan_opts.get("quarantine", False)
    action = "QUARANTINE" if quarantine else "DELETE"
    print(f"Dry run for {action}. Logical size: {human(unique_bytes(selected))}. Net savings unknown.")
    for row in selected:
        print(f"#{row['id']} {review.safe(row['kind'])} {review.detail(row)}")
        for path in row.get("paths", []):
            print("  ", repr(path))
    apply = argparse.Namespace(plan=opts.plan, ids=list(map(str, ids)), quarantine=quarantine,
                               recommended=False, remote=False, force=False, dry_run=True)
    result = cmd_apply(apply)
    if result:
        return result
    try:
        if input(f"Type {action} to confirm these IDs, or press Enter to cancel: ") != action:
            return 0
    except (EOFError, KeyboardInterrupt):
        return 0
    apply.dry_run = False
    return cmd_apply(apply)


def check_audit_file(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or (os.name != "nt" and (info.st_uid != os.geteuid() or info.st_mode & 0o077))):
        raise ValueError("Expected a private, single-link regular audit log")


def verify_audit(fd):
    opened = os.fstat(fd)
    check_audit_file(opened)
    run_archive.check_windows_path(LOG_FILE)
    current = LOG_FILE.lstat()
    if os.name == "nt" and not recovery._plain_metadata(LOG_FILE, current):
        raise ValueError("Expected inherited permissions and no named streams on the audit log")
    if not os.path.samestat(opened, current):
        raise ValueError("Audit log replaced")
    return opened


def open_audit():
    """Validate both the directory entry and the handle used for the entire batch."""
    run_archive.check_windows_path(LOG_FILE.parent)
    flags = os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        before = LOG_FILE.lstat()
    except FileNotFoundError:
        before = None
        flags |= os.O_CREAT | os.O_EXCL
    else:
        run_archive.check_windows_path(LOG_FILE)
        check_audit_file(before)
    fd = os.open(LOG_FILE, flags, 0o600)
    try:
        opened = verify_audit(fd)
        if before is not None and not os.path.samestat(before, opened):
            raise ValueError("Audit log changed while opening")
        return os.fdopen(fd, "ab", buffering=0)
    except Exception:
        os.close(fd)
        raise


def cmd_apply(opts):
    try:
        plan = load_plan(opts.plan)
    except (OSError, ValueError, RecursionError, OverflowError) as error:
        print(error, file=sys.stderr)
        return 2
    items = plan["items"]
    o = plan["options"]
    if o.get("quarantine") and not opts.quarantine:
        raise ValueError("This plan requires apply --quarantine with explicit IDs")
    print(review.safe(f"Plan from {plan['created']}: repos {', '.join(short(r) for r in o.get('repo') or []) or '-'}, "
                      f"roots {', '.join(short(r) for r in o.get('root') or []) or '-'}"))
    if opts.recommended:
        chosen = [i for i in items if i["class"] == "REMOVE"
                  and (i["kind"] != "remote-branch" or opts.remote)]
    else:
        try:
            ids = parse_ids(opts.ids, len(items))
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        chosen = [i for i in items if i["id"] in ids]
    if not chosen:
        print("Nothing selected.")
        return 0
    inventory.guard_multica(STATE_DIR, LOG_FILE, STATE_DIR / "claims")
    scan_opts = argparse.Namespace(**o, removed=set())
    if opts.quarantine:
        return cmd_quarantine(chosen, opts, scan_opts)
    try:
        audit = nullcontext() if opts.dry_run else open_audit()
    except (OSError, ValueError) as error:
        print(review.safe(f"Cannot open audit log. Nothing applied. {error}"), file=sys.stderr)
        return 1
    try:
        with audit as stream:
            return apply_items(chosen, opts, scan_opts, stream)
    except OSError as error:
        print(review.safe(f"Apply interrupted. Changes may have been made. {error}"), file=sys.stderr)
        return 1


def apply_items(chosen, opts, scan_opts, stream):
    freed, failures, partials = 0, 0, 0
    # Worktrees before their branches; branches before remote branches.
    rank = {"worktree": 0, "branch": 1, "remote-branch": 2}
    for i in sorted(chosen, key=lambda x: rank.get(x["kind"], 3)):
        label = f"#{i['id']} {i['kind']} {short(i['path']) or i.get('branch', '')}".rstrip()
        partial = False
        if i["class"] in ("KEEP-ACTIVE", "SKIP"):
            result, ok = f"refused: class {i['class']} is never acted on", False
        elif i["kind"] == "remote-branch" and not opts.remote:
            result, ok = "refused: deleting branches on origin needs --remote", False
        else:
            try:
                targets = i.get("paths") or [i["path"] or i.get("repo") or STATE_DIR / "docker"]
                if i["kind"] == "worktree":
                    targets = [*targets, i["repo"]]
                with nullcontext() if opts.dry_run else recovery.claim(STATE_DIR, targets):
                    if stream is not None:
                        verify_audit(stream.fileno())
                    outcome = execute_measured(i, opts, scan_opts)
                partial = outcome.partial
                result = ("partial: " if partial else "") + outcome.text
                ok = not partial
                if ok and not opts.dry_run and i["kind"] in ("worktree", "branch"):
                    scan_opts.removed.add(i["key"])
                freed += outcome.freed
            except PlanChanged as e:
                result, ok = f"skipped: {e}", False
            except (OSError, ValueError, RuntimeError) as e:
                result, ok = f"failed: {e}", False
        failures += not ok and not partial
        partials += partial
        print(review.safe(f"{label}: {result}"))
        if stream is not None:
            record = {"plan_id": opts.plan, "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                      "ok": ok, "partial": partial, "result": result, "item": i}
            line = (json.dumps(record) + "\n").encode("ascii")
            try:
                verify_audit(stream.fileno())
                if stream.write(line) != len(line):
                    raise OSError("short write")
                os.fsync(stream.fileno())
            except (OSError, ValueError) as error:
                outcome = "applied" if ok else "unsuccessful"
                print(review.safe(f"{label}: {outcome}, audit write failed ({error}). "
                                  "Stopped before the next item. Check state before retrying."))
                return 1
    if not opts.dry_run:
        print(f"\nFreed about {human(freed)}. {failures} item(s) not applied. "
              f"{partials} partially applied. Log: {review.safe(short(LOG_FILE))}")
    return 1 if failures or partials else 0


# ---------------------------------------------------------------- cli

def main(argv=None):
    ap = argparse.ArgumentParser(prog="agent_cleanup.py", description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("\n\n", 1)[1])
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    import multica_inventory
    import nas_copy
    import queue_cli
    import storage_cli

    multica_inventory.register(sub)
    queue_cli.register(sub)
    storage_cli.register(sub)

    nas_copy.register(sub)
    check = sub.add_parser("codex-check", help="review local Codex CLI, plugins and skill duplicates",
                           allow_abbrev=False)
    check.add_argument("--offline", action="store_true", help="inspect explicit local settings and cache only")
    inv = sub.add_parser("inventory", help="advisory reports only", description=inventory.WARNING,
                         allow_abbrev=False)
    actions = inv.add_subparsers(dest="action", required=True)
    export = actions.add_parser("export", help="write local aggregates to stdout only",
                                description=inventory.WARNING + " Stdout only. --to is disabled.",
                                allow_abbrev=False)
    export.add_argument("--project", required=True)
    listing = actions.add_parser("list", help="compare supplied reports read-only",
                                 description=inventory.WARNING, allow_abbrev=False)
    listing.add_argument("--from", dest="directory", type=Path, required=True)

    coordinate = actions.add_parser("coordinate", help="compare enrolled hosts against fresh local evidence",
                                    description=inventory.WARNING, allow_abbrev=False)
    coordinate.add_argument("--project", required=True)
    coordinate.add_argument("--from", dest="directory", type=Path, required=True)

    h = sub.add_parser("history", help="search local action and recovery metadata", allow_abbrev=False)
    h.add_argument("--import-receipt", type=Path, help="preview one mounted run receipt")
    h.add_argument("--sha256", help="independently trusted package digest for import")
    h.add_argument("--apply", action="store_true", help="disabled for receipt imports")
    v = sub.add_parser("verify", help="verify an archived run against local evidence")
    v.add_argument("record", help="run ID from history")
    for field in ("id", "query", "kind", "agent"):
        h.add_argument("--" + field)
    for field in ("since", "until"):
        h.add_argument("--" + field, type=dt.date.fromisoformat, metavar="YYYY-MM-DD")
    h.add_argument("--claims", action="store_true", help="inspect active or interrupted claims")
    h.add_argument("--json", action="store_true")

    for name, help_text in (("hold", "protect a local recovery copy"), ("unhold", "release a local hold")):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("record", help="recovery ID from history")
        command.set_defaults(func=cmd_hold)

    purge = sub.add_parser("purge", help="review expired recovery copies or permanently purge selected IDs",
                           allow_abbrev=False)
    mode = purge.add_mutually_exclusive_group(required=True)
    mode.add_argument("--expired", action="store_true", help="preview eligible local recovery copies")
    mode.add_argument("--plan", help="ID from a reviewed purge preview")
    purge.add_argument("ids", nargs="*", help="numbered purge items")
    purge.add_argument("--apply", action="store_true", help="permanently remove the selected recovery copies")
    purge.add_argument("--json", action="store_true", help="show preview as JSON")
    purge.set_defaults(func=cmd_purge)

    report = sub.add_parser("report", help="manual storage and retention summary", allow_abbrev=False)
    output = report.add_mutually_exclusive_group(required=True)
    output.add_argument("--json", action="store_true", help="print JSON to stdout")
    output.add_argument("--output", type=Path, metavar="FILE", help="create a new private JSON file")
    report.add_argument("--scoped", action="store_true", help="include measurement scope and null unavailable metrics")
    report.add_argument("--share", type=Path, action="append", default=[], help="check mounted folder (repeatable)")
    diagnose = sub.add_parser("diagnose", help="report storage and checkpoints without saving a cleanup plan")
    diagnose.add_argument("--json", action="store_true")
    for d in (diagnose, report):
        d.add_argument("--root", action="append", required=d is diagnose, default=[], help="inspection root (repeatable)")
        d.add_argument("--agent", action="append", choices=[*CLIENTS, "all"])
        d.add_argument("--depth", type=int, default=3)
        d.add_argument("--stale-days", type=int, default=14)
        d.add_argument("--recent-hours", type=int, default=24)
        d.add_argument("--min-size", type=parse_size, default=0)

    r = sub.add_parser("restore", help="restore local copies or locally archived runs only", allow_abbrev=False)
    r.add_argument("record", help="recovery ID from history")
    r.add_argument("--to", type=Path, help="unused absolute destination path")
    r.add_argument("--detached", action="store_true", help="restore a worktree at its saved commit with --to")
    r.add_argument("--apply", action="store_true", help="restore and keep the recovery copy")
    r.set_defaults(func=cmd_restore)

    s = sub.add_parser("scan", help="read-only inventory; saves a numbered plan")
    s.add_argument("--quarantine", action="store_true", help="also hash regenerable folders and clean linked worktrees")
    s.add_argument("--repo", action="append", default=[],
                   help="repository to inventory (default: the one containing the current directory)")
    s.add_argument("--root", action="append", default=[],
                   help="folder of projects to sweep for repos, artifacts, archives and backups (repeatable)")
    s.add_argument("--agent-root", action="append", default=[], help="extra agent worktree folder")
    s.add_argument("--agent", action="append", choices=[*CLIENTS, "all"],
                   help="limit results to client storage and registered worktrees (repeatable)")
    s.add_argument("--only", type=lambda v: v.split(","), help=f"comma list from {','.join(CATEGORIES)}")
    s.add_argument("--base", help="base branch for every repo (default: origin/HEAD per repo)")
    s.add_argument("--stale-days", type=int, default=14, help="untouched this long counts as stale (14)")
    s.add_argument("--keep-days", type=int, default=30, help="agent logs newer than this are kept (30)")
    s.add_argument("--recent-hours", type=int, default=24,
                   help="merged worktrees with files edited this recently are kept (24)")
    s.add_argument("--min-size", type=parse_size, default=parse_size("20M"),
                   help="hide storage items smaller than this (20M)")
    s.add_argument("--depth", type=int, default=3, help="how deep to look under each --root (3)")
    s.add_argument("--fetch", action="store_true", help="git fetch --prune each repo first")
    s.add_argument("--remote", action="store_true", help="also offer deleting merged branches on origin")
    s.add_argument("--all", action="store_true", help="also list KEEP-ACTIVE and SKIP items")
    s.add_argument("--json", action="store_true", help="print the plan as JSON")
    s.set_defaults(func=cmd_scan)

    picker = sub.add_parser("review", help="pick IDs, preview and confirm cleanup in a terminal", allow_abbrev=False)
    picker.add_argument("--plan", required=True, help="plan ID from scan")
    picker.set_defaults(func=cmd_review)

    a = sub.add_parser("apply", help="act on plan items after re-checking them")
    a.add_argument("--plan", required=True, help="plan ID from the reviewed scan")
    a.add_argument("ids", nargs="*", help="item ids in the reviewed plan: 3 5 7-9 or 3,5,7-9")
    a.add_argument("--recommended", action="store_true", help="every REMOVE item (remote branches need --remote)")
    a.add_argument("--remote", action="store_true", help="allow deleting the chosen branches on origin")
    a.add_argument("--dry-run", action="store_true", help="show what would happen")
    a.add_argument("--quarantine", action="store_true", help="retain verified local recovery copies for selected IDs")
    a.add_argument("--force", action="store_true",
                   help="allow `git worktree remove --force` on NEEDS-DECISION worktrees (discards their changes)")
    a.set_defaults(func=cmd_apply)

    archive = sub.add_parser("archive", help="preview or archive marked generated runs to a mounted volume",
                             allow_abbrev=False)
    archive.add_argument("--runs", type=Path, required=True, help="one effort's generated run directory")
    archive.add_argument("--destination", type=Path, required=True, help="existing folder on the archive volume")
    archive.add_argument("--days", type=int, default=7, help="minimum idle days")
    archive.add_argument("--keep", type=int, default=2, help="minimum number of recent runs to keep")
    archive.add_argument("--move", action="store_true", help="remove eligible local runs only after verified transfer")

    # Unknown arguments are normally echoed verbatim, including private paths.
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:2] == ["inventory", "export"] and any(arg.partition("=")[0] == "--to" for arg in argv[2:]):
        export.error("--to is disabled. Export writes only to stdout.")
    opts = ap.parse_args(argv)
    if opts.cmd == "storage":
        try:
            return storage_cli.command(opts, protected_paths)
        except TimeoutError as error:
            print(review.safe(str(error)), file=sys.stderr)
            return 75
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            ap.error(review.safe(str(error)))
    if opts.cmd == "queue":
        try:
            return queue_cli.command(opts, STATE_DIR)
        except (OSError, RuntimeError, TypeError, ValueError) as error:
            ap.error(review.safe(str(error)))
    if opts.cmd == "multica":
        return multica_inventory.command(opts)
    if opts.cmd in ("diagnose", "report", "history", "verify"):
        try:
            if opts.cmd == "verify":
                record = recovery.load_record(STATE_DIR / "recovery", opts.record)
                recovery.verify_run(record)
                print("Verified", opts.record, "SHA-256", record["package"]["sha256"])
                return 0
            if opts.cmd == "history":
                return recovery.history(STATE_DIR, opts)
            import diagnostics

            if "all" in (opts.agent or []):
                opts.agent = CLIENTS
            if opts.cmd == "report":
                import reporting
                return reporting.command(opts, STATE_DIR)
            return diagnostics.command(opts)
        except (OSError, RuntimeError, ValueError) as error:
            ap.error(str(error))
    if opts.cmd == "nas":
        return nas_copy.command(opts)
    if opts.cmd == "codex-check":
        import codex_check
        return codex_check.command(offline=opts.offline)
    if opts.cmd == "inventory":
        return inventory.command(opts, STATE_DIR, protected_paths)
    if opts.cmd == "archive":
        return run_archive.command(opts, protected_paths, STATE_DIR, recovery.archive_run)
    if opts.cmd == "scan" and opts.agent:
        if "all" in opts.agent:
            opts.agent = CLIENTS
        allowed = ["agents", "git", "artifacts"]
        if opts.remote or opts.fetch or (opts.only and set(opts.only) - set(allowed)):
            ap.error("--agent supports local git,artifacts,agents only. Omit --remote and --fetch.")
        opts.only = opts.only or allowed
    if opts.cmd == "scan" and opts.only:
        bad = set(opts.only) - set(CATEGORIES)
        if bad:
            ap.error(f"unknown --only categories: {', '.join(sorted(bad))}")
    if opts.cmd == "scan" and not opts.repo and not opts.root:
        here = git(os.getcwd(), "rev-parse", "--show-toplevel")
        if here:
            opts.repo = [here]
    if opts.cmd == "apply" and bool(opts.ids) == opts.recommended:
        ap.error("choose either item ids or --recommended")
    if opts.cmd == "apply" and opts.quarantine and (opts.recommended or opts.remote or opts.force):
        ap.error("--quarantine requires explicit IDs without --force or --remote")
    if not run_archive.tool_path("git", run_archive.search_path()):
        ap.error("git is required")
    try:
        return opts.func(opts)
    except (OSError, RuntimeError, ValueError) as error:
        ap.error(review.safe(str(error)))


if __name__ == "__main__":
    sys.exit(main())
