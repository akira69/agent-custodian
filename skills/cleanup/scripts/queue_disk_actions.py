"""Explicit, separately approved project guidance and local recovery actions."""

import os
import stat
import tempfile
import time
from pathlib import Path

import inventory
import queue_core
import queue_git
import recovery
import run_archive
from queue_disk_policy import ERRORS, Policy, check_entry, marked, row

START = "<!-- agent-custodian:review:begin -->"
END = "<!-- agent-custodian:review:end -->"
LEGACY_BLOCK = f"""{START}
## Cleanup review

Follow stricter project retention rules. Record the task ID, repository, branch,
base, worktree and generated-output folder when starting. Keep generated files
separate from source and unique deliverables. Create `.active` before writing.
After writers stop and delivery is confirmed, record what was delivered, what
remains unfinished, and how to rebuild or restore it. Only mark completed
disposable output with `.archive-ready`. Use `.keep` to protect retained output.
Refresh the Custodian review at handoff. Report unmerged work and separately
offer local, GitHub, checkout and archive actions. Get explicit approval before removal.
{END}
"""
BLOCK = f"""{START}
## Cleanup review

Follow stricter project retention rules. Find existing checkouts for the
repository and branch before creating one. Reuse a checkout only when it is
suitable and idle. Reserve scratch capacity for the expected peak writes.
Record the task ID, repository, branch, base, worktree and output directory.
Keep generated output separate from source and unique deliverables. Create
`.active` before writing and use `.keep` to protect retained output.

Keep known working builds for each target, platform, architecture and channel.
Record the exact tested build, inventory digest and test time in private
retention evidence after a successful test. Keep newer failed builds separate
from known working releases.

After writers stop and delivery is confirmed, record what was delivered, any
unmerged or unfinished work and how to rebuild or restore it. Only mark
completed disposable output with `.archive-ready`. Refresh the Custodian review
at handoff and get separate approval before any removal or archive action.
{END}
"""



def _instructions(policy, repo):
    path = repo / "AGENTS.md"
    policy.check(path)
    identity = recovery._repository(repo)
    if repo not in policy.projects or queue_git._busy(repo):
        raise ValueError("Not an idle authorized project")
    old = b""
    stamp = None
    if os.path.lexists(path):
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1 << 20:
            raise ValueError("Unsafe project instructions")
        check_entry(path, info)
        stamp = run_archive.stamp(info)
        old = path.read_bytes()
        text = old.decode("utf-8")
        if "\x00" in text:
            raise ValueError("Ambiguous project instructions")
    header = f"--- {'a/AGENTS.md' if old else '/dev/null'}\n+++ b/AGENTS.md\n"
    method = "append"
    if START.encode() in old or END.encode() in old:
        before, found, after = old.partition(LEGACY_BLOCK.encode())
        if (not found or old.count(START.encode()) != 1 or old.count(END.encode()) != 1
                or before and not before.endswith(b"\n") or not recovery._plain_metadata(path, info)):
            raise ValueError("Instruction block already present or ambiguous content")
        method = "replace"
        change = before + BLOCK.encode() + after
        line = len(before.splitlines()) + 1
        removed, added = LEGACY_BLOCK.splitlines(), BLOCK.splitlines()
        diff = header + f"@@ -{line},{len(removed)} +{line},{len(added)} @@\n"
        diff += "".join("-" + item + "\n" for item in removed)
    else:
        # Zero context keeps custom private instructions out of reports.
        lines = len(old.splitlines())
        change = (b"\n" if old and not old.endswith(b"\n") else b"") + (b"\n" if old else b"") + BLOCK.encode()
        added = ([""] if old else []) + BLOCK.splitlines()
        diff = header + f"@@ -{lines},0 +{lines + 1},{len(added)} @@\n"
    item = row(
        path,
        "agents",
        "ready",
        "Refresh managed cleanup guidance, preserving custom instructions.",
        diff=diff + "".join("+" + line + "\n" for line in added),
        method=method,
        inventory=queue_core._digest([identity, old.hex(), stamp]),
        stamp=list(stamp) if stamp else None,
        original_bytes=len(old),
        recovery=("Restore only the previous managed block from the reviewed diff." if method == "replace"
                  else "Remove only the appended review block and separator, or truncate to the recorded original size after verifying it."),
    )
    item["group"] = str(repo)
    reason = policy.hold(repo)
    if not reason:
        try:
            recovery._idle(repo)
        except ERRORS:
            reason = "Project is busy or process visibility is incomplete. Recheck before editing."
    if reason:
        item.update(status="keep", reason=reason)
    else:
        item["action"] = "update-agents"
    return item, change


def _restore(policy, summary):
    root = policy.state / "recovery"
    path = Path(summary["path"])
    worktree = summary["kind"] == "worktree"
    if worktree:
        if not policy.checkout_scope(path):
            return None
    elif "queue_profile" in summary:
        if summary["queue_profile"] != Path(policy.profile["_state"]).name or not policy.checkout_scope(path):
            return None
    elif summary["kind"] not in recovery.FILE_KINDS or (
        path.parent not in policy.outputs
        and not any(spec["path"] == str(path) for spec in policy.profile.get("dependency_rebuilds", ()))
    ):
        return None
    kind = "restore-worktree" if worktree else "restore-output"
    item = row(
        path,
        kind,
        "unknown",
        "Check original location, scope, branch and recovery evidence.",
        identity=summary["id"],
        receipt=summary["id"],
    )
    try:
        policy.check(path)
        record = recovery.load_record(root, summary["id"])
        if record.get("hold") or record["state"] != "quarantined":
            return item
        if worktree:
            git = record["git"]
            repo = Path(git["repo"])
            if (
                repo not in policy.projects
                or repo.resolve() != repo
                or policy.hold(repo)
                or marked(repo)
                or recovery._repository(repo) != git["repo_id"]
                or queue_git._busy(repo)
                or any(key.startswith("filter.") for key in queue_git._config(repo))
            ):
                return item
            recovery.restore_worktree(record, path, root=root, apply=False)
            item.update(repo=str(repo), tip=git["head"], group=f"{repo}#{git['branch']}")
        else:
            recovery.restore(record, path, root=root, apply=False)
        item.update(
            status="ready",
            action=kind,
            reason="Verified local quarantine. Original location absent.",
            recovery="Restore exclusively to the original path. Keep the verified quarantine copy.",
        )
    except (*ERRORS, KeyError, TypeError):
        pass
    return item


def offers(policy):
    for repo in sorted(policy.projects):
        try:
            yield _instructions(policy, repo)[0]
        except ERRORS:
            continue
    for summary in recovery.iter_records(policy.state / "recovery"):
        if summary.get("state") == "quarantined" and summary.get("path"):
            item = _restore(policy, summary)
            if item:
                yield item
        elif summary.get("state") in ("unavailable", "needs-review"):
            yield row(
                policy.state / "recovery" / summary["id"],
                "receipt",
                "unknown",
                "Interrupted or unreadable local recovery. Inspect history.",
            )


def execute(item, policy, recheck):
    path = Path(item["path"])
    action = item["action"]
    root = policy.state / "recovery"
    targets = [path]
    if "receipt" in item:
        targets.append(root / item["receipt"])
    if "repo" in item:
        targets.append(item["repo"])
    inventory.guard_multica(policy.state, *targets)
    with recovery.claim(policy.state, targets):
        recheck()
        if action == "update-agents":
            fresh, contents = _instructions(Policy(policy.profile), path.parent)
            if fresh != item:
                raise ValueError("Changed instructions")
            if item["method"] == "replace":
                with tempfile.TemporaryDirectory(dir=path.parent) as directory:
                    staged = Path(directory) / "AGENTS.md"
                    with staged.open("xb") as stream:
                        os.fchmod(stream.fileno(), stat.S_IMODE(item["stamp"][-1]))
                        stream.write(contents)
                        stream.flush()
                        os.fsync(stream.fileno())
                    if _instructions(Policy(policy.profile), path.parent)[0] != item:
                        raise ValueError("Changed instructions during staging")
                    os.replace(staged, path)
                recovery._sync(path.parent)
                return {"updated": str(path), "original_bytes": item["original_bytes"]}
            flags = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW
            if item["stamp"] is None:
                flags |= os.O_CREAT | os.O_EXCL
            with os.fdopen(os.open(path, flags, 0o600), "ab") as stream:
                if item["stamp"] and list(run_archive.stamp(os.fstat(stream.fileno()))) != item["stamp"]:
                    raise ValueError("Changed instruction file")
                stream.write(contents)
                stream.flush()
                os.fsync(stream.fileno())
            recovery._sync(path.parent)
            return {"appended": str(path), "original_bytes": item["original_bytes"]}
        if item["kind"] == "dependency-rebuild":
            import dependency_rebuild

            if action == "verify-dependencies":
                return dependency_rebuild.rebuild(policy.profile, item)
            recheck = dependency_rebuild.quarantine_guard(policy.profile, item, recheck)
        if action == "quarantine":
            recovery.host_id(policy.state, create=True)
            entry = {"kind": "artifacts", "path": str(path)}
            if item["kind"] == "dependency-rebuild":
                entry["queue_profile"] = Path(policy.profile["_state"]).name
            result = recovery.quarantine(entry, root, queue_core._digest(item)[:24],
                                         recheck=recheck, staging=policy.profile.get("_staging"))
            return {"quarantine": result, "freed": 0}
        record = recovery.load_record(root, item["receipt"])
        if action == "restore-worktree":
            recovery.restore_worktree(record, path, apply=True, root=root, recheck=recheck)
        elif action == "restore-output":
            recovery.restore(record, path, apply=True, root=root)
        else:
            raise ValueError("Unsupported disk action")
        return {"restored": str(path), "receipt": item["receipt"]}


def retire_cache_file(row, policy, recheck):
    """Allow only the coordinator's typed, enrolled, single-file action."""
    import build_retention
    import cache_evidence
    import queue_disk

    profile = policy.profile
    path = Path(row["path"])
    if (not profile.get("_queue_actions") or not profile.get("_expires")
            or row["action"] != "retire-cache-file" or path not in policy.cache_files):
        raise ValueError("Missing approved cache selection")
    retained = Path(row["independent"]["path"])
    with recovery.claim(policy.state, [path, retained]):
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            recheck(row, profile)
            inventory.guard_multica(policy.state, path, retained)
            recovery._idle(retained)
            if (queue_disk._digest(retained, tuple(row["independent"]["stamp"])) != row["sha256"]
                    or queue_disk._digest(path, tuple(row["file_stamp"])) != row["sha256"]):
                raise ValueError("Changed cache contents")
            Policy(profile).check(path, idle=True, cache_file=True)
            inventory.guard_multica(policy.state, retained)
            recovery._idle(retained)
            spec = policy.cache_files[path]
            if "selection" in spec:
                selected = cache_evidence._installer(path, tuple(row["file_stamp"]), spec)
                if any(row.get(key) != value for key, value in selected.items()):
                    raise ValueError("Installer selection or installed metadata changed")
            if "marker" in row and list(run_archive.stamp(Path(row["marker"]).lstat())) != row["marker_stamp"]:
                raise ValueError("Changed cache archive marker")
            if (not os.path.samestat(os.fstat(parent), path.parent.lstat())
                    or list(cache_evidence._stamp(retained)) != row["independent"]["stamp"]
                    or time.time() > profile["_expires"]):
                raise ValueError("Changed cache parent, recovery or expired approval")
            info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                    or list(run_archive.stamp(info)) != row["file_stamp"]):
                raise ValueError("Cache identity changed before removal")
            if profile.get("_revalidate"):
                profile["_revalidate"]()
            build_retention.require(policy.state, path, row.get("build_retention"),
                                    families=profile.get("build_families", []))
            os.unlink(path.name, dir_fd=parent)
            os.fsync(parent)
        finally:
            os.close(parent)
    return {"retired": str(path), "confirmed_freed_bytes": None}
