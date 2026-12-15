"""Read-only storage inventory. Each measured file contributes to one row."""
import json
import os
import stat
from pathlib import Path

import agent_cleanup as cleanup
from recovery import database_kind

CHECKPOINTS = "refs/codex/turn-diffs/checkpoints/"
DEPENDENCIES = {"node_modules", "venv", ".venv"}


def _row(kind, path, status, size=0, **details):
    return dict(kind=kind, path=str(path), status=status, size=size, protected=status == "protected",
                action="report-only", reclaimable_bytes=None, **details)


def _protect(row):
    row["protected"] = True
    if row["status"] != "incomplete":
        row["status"] = "protected"


def _checkpoints(repo, scoped=False):
    # Reading object dates in a partial clone can download missing objects.
    fmt = "%(objectname)"
    config = cleanup.run(["git", "-C", str(repo), "config", "--name-only", "--get-regexp",
                          r"^(remote\..*\.(promisor|partialclonefilter)|extensions\.partialclone)$"])
    if config and config.returncode == 1:  # No partial clone configuration.
        fmt += "%09%(committerdate:iso-strict)"
    refs = cleanup.git(repo, "for-each-ref", f"--format={fmt}", CHECKPOINTS)
    if refs == "" and not scoped:
        return None
    targets = []
    for line in (refs or "").splitlines():
        oid, _, date = line.partition("\t")
        targets.append({"oid": oid, "commit_date": date or None})
    return _row("codex-checkpoints", repo, "shared" if refs is not None else "incomplete", None,
                repo=str(repo), count=len(targets) if refs is not None else None, targets=targets, agent="codex")


def _stores():
    stores = {**cleanup.AGENT_WORKTREE_ROOTS, "codex": "$CODEX_HOME", "claude": "$CLAUDE_CONFIG_DIR",
              "copilot": os.getenv("COPILOT_HOME") or "~/.copilot", "gemini": "~/.gemini",
              "opencode": "~/.local/share/opencode", "cursor": "~/.cursor"}
    return {cleanup.expand(folder).resolve(): name for name, folder in stores.items()}


def diagnose(opts):
    """Discover groups to the requested depth and measure their exclusive logical bytes."""
    scoped = getattr(opts, "scoped", False)
    roots = set()
    rows = []
    state = cleanup.STATE_DIR.resolve()
    for value in opts.root:
        path = cleanup.expand(value)
        try:
            cleanup.run_archive.check_windows_path(path)
            path = path.resolve(strict=True)
            if state != path and state not in path.parents and ".git" not in path.parts:
                roots.add(path)
        except (OSError, RuntimeError, ValueError):
            rows.append(_row("storage", path, "incomplete", None))

    sessions = {}
    stores = _stores()
    try:
        for label, path, _ in cleanup.session_storage():
            if label.startswith("VS Code"):
                stores[path.resolve()] = "copilot"
        pins = cleanup.protected_paths(opts, sessions, metadata_only=True)
    except (OSError, RuntimeError, ValueError):
        pins = roots
        sessions.clear()
        rows.append(_row("session-protection", "", "incomplete", None))

    repos = {}
    hardlinks = {}
    selected = opts.agent
    stale_before = cleanup.NOW - opts.stale_days * cleanup.DAY
    recent_after = cleanup.NOW - opts.recent_hours * 3600

    def group(path, parent, depth, agent):
        kind = None
        if depth <= opts.depth and cleanup.session_stat(path / ".git"):
            repo = cleanup.main_repo_of(path)
            if repo and repo not in repos:
                repos[repo] = {Path(w["path"]): w["locked"] for w in cleanup.worktrees(repo) if not w["bare"]}
                if (not selected or "codex" in selected) and (refs := _checkpoints(repo, scoped)):
                    rows.append(refs)
            if repo and path in repos[repo]:
                kind = "worktree"
                if repos[repo][path]:
                    pins.add(path)
                if path in sessions:
                    agent = "copilot"
                elif repo / ".claude/worktrees" in path.parents:
                    agent = "claude"
                if selected and not cleanup.in_agent_scope(path, repo, selected, sessions):
                    return None
            elif not selected:
                return _row("worktree", path, "incomplete", agent=agent)
        if selected and agent not in selected:
            return None
        if not kind and path.parent.parent.name == "agent-runs":
            kind = "generated-run"
        if not kind and depth <= opts.depth and path.name in cleanup.ARTIFACT_DIRS:
            kind = "dependencies" if path.name in DEPENDENCIES else "build-output"
        if not kind and path in stores:
            kind = "client-storage"
        if not kind and parent is not None:
            return parent
        status = "measured" if kind else "unclassified"
        if agent and not kind:
            kind = "client-storage"
        if kind == "client-storage" or cleanup.protected(path, pins, inspected=True):
            status = "protected"
        return _row(kind or "storage", path, status, agent=agent)

    def account(path, info, row):
        kind = database_kind(path.name)
        if kind:
            rows.append(_row(kind, path, "protected", info.st_size, agent=row.get("agent")))
        else:
            row["size"] += info.st_size

    for root in sorted(roots):
        if any(p in roots for p in root.parents):
            continue
        owner = next((stores[p] for p in root.parents if p in stores), None)
        stack = [(root, None, 0, owner)]
        count = 0
        while stack:
            path, parent, depth, agent = stack.pop()
            if path in roots or path in stores:
                depth = 0
            agent = stores.get(path, agent)
            row = None
            try:
                directory = cleanup.session_stat(path)
                if not directory or not stat.S_ISDIR(directory.st_mode):
                    raise OSError("directory unavailable")
                row = group(path, parent, depth, agent)
                if row is not None and row is not parent:
                    rows.append(row)
                    agent = row["agent"]
                newest = directory.st_mtime
                with os.scandir(path) as entries:
                    for entry in entries:
                        child = Path(entry.path)
                        if child == state or child.name == ".git":
                            continue
                        count += 1
                        if count > cleanup.TREE_LIMIT:
                            stack.clear()
                            raise OSError("inventory limit")
                        # Windows DirEntry.stat omits the file identity and link count.
                        info = child.lstat() if os.name == "nt" else entry.stat(follow_symlinks=False)
                        newest = max(newest, info.st_mtime)
                        if os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            stack.append((child, row, depth + 1, agent))
                        elif row is not None and stat.S_ISREG(info.st_mode):
                            if info.st_nlink > 1:
                                key = info.st_dev, info.st_ino
                                if key not in hardlinks or child < hardlinks[key][0]:
                                    hardlinks[key] = child, info, row
                            else:
                                account(child, info, row)
                        if row and child.name in cleanup.MARKERS:
                            _protect(row)
                if row and row["kind"] == "dependencies" and row["status"] != "incomplete":
                    row["stale"] = row.get("stale", True) and newest < stale_before
            except OSError:
                if row:
                    row["status"] = "incomplete"
                    row.pop("stale", None)
                else:
                    rows.append(_row("storage", path, "incomplete", None))
            if row and row["kind"] == "worktree" and newest >= recent_after:
                _protect(row)

    # Assign each shared file to its smallest eligible path before applying the threshold.
    for child, info, row in hardlinks.values():
        account(child, info, row)
    return sorted((r for r in rows if r["status"] == "incomplete" or r["size"] is None
                   or (r["size"] >= opts.min_size and (scoped or r["size"] or r["kind"] != "storage"))),
                  key=lambda r: (-(r["size"] or 0), r["path"]))


def command(opts):
    rows = diagnose(opts)
    total = sum(row["size"] or 0 for row in rows)
    if opts.json:
        print(json.dumps({"logical_bytes": total, "items": rows}))
    else:
        print(f"Report only. {cleanup.human(total)} measured (logical). Reclaimable space unknown.")
        for row in rows:
            size = cleanup.human(row["size"]) if row["size"] is not None else "unknown"
            label = "stale " if row.get("stale") else ""
            print(size, row["status"], label + row["kind"], ascii(cleanup.short(row["path"])))
            if row.get("count"):
                print(f"  {row['count']} refs")
                for target in row["targets"]:
                    print(" ", target["oid"], target["commit_date"] or "unknown date")
    return 0
