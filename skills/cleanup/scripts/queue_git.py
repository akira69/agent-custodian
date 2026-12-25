"""Queue review of independent branch tips and linked checkouts."""

import fnmatch
import os
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

import agent_cleanup
import queue_core
import queue_github
import recovery
import run_archive
from queue_disk_policy import marked

ERRORS = (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, subprocess.SubprocessError)
GH_URL = re.compile(
    r"(?:https://github\.com/|(?:ssh://)?git@github\.com[:/])"
    r"([a-z\d-]+/[a-z\d_.-]+?)(?:\.git)?/?",
    re.ASCII | re.IGNORECASE,
)
RESERVED = re.compile(
    r"(?:^|/)(?:releases?|backups?|recovery|rescue|stable|support|hotfix|lts|"
    r"maintenance|production|archive|pinned|keep|long-lived)(?:[./_-]|$)",
    re.IGNORECASE,
)
OPERATIONS = {
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "AUTO_MERGE",
    "BISECT_LOG",
    "BISECT_START",
    "rebase-merge",
    "rebase-apply",
    "sequencer",
    "REBASE_HEAD",
}


def _git(repo, *args):
    return recovery._git(repo, "--no-lazy-fetch", *args).decode("utf-8").rstrip("\n")


def _row(kind, name, path, group, status, reason, **extra):
    return dict(
        kind=kind,
        name=name,
        path=str(path),
        group=group,
        status=status,
        reason=reason,
        action="",
        bytes=0,
        savings=0,
        volume="",
        **extra,
    )


def _unknown(path, reason):
    return _row("git-source", str(path), "", str(path), "unknown", reason, incomplete=True)


def _discover(policy):
    """Follow explicit roots only. Linked copies are enumerated from their common repository."""
    explicit = {p.resolve() for p in policy.projects}
    candidates = set(explicit)
    for marker in policy.git_markers:
        if not any(p in policy.roots for p in marker.parents) or marker.is_symlink():
            continue
        if marker.is_dir():
            candidates.add(marker.parent)
        else:
            # Never follow a repository's .git pointer beyond authorized scope.
            admin = recovery.gitdir_target(marker)
            if admin and admin.parent.name == "worktrees" and len(admin.parents) >= 3:
                main = admin.parents[2]
                if main.resolve() == main and (main in explicit or any(main.is_relative_to(r) for r in policy.roots)):
                    candidates.add(main)
    return explicit, candidates


def _config(repo, *options):
    config = defaultdict(list)
    for record in _git(repo, "config", "--null", "--list", *options).split("\0"):
        if record:
            key, _, value = record.partition("\n")
            config[key].append(value)
    return config


def _project(repo, config):
    """Return None only for a repository with no remote, and an empty name for ambiguous identity."""
    remotes = _git(repo, "remote").splitlines()
    if not remotes:
        return None
    if len(remotes) != 1:
        return ""
    (remote,) = remotes
    raw = config[f"remote.{remote}.url"]
    if len(raw) != 1:
        return ""
    match = GH_URL.fullmatch(raw[0])
    if not match:
        return ""
    for flags in ([], ["--push"]):
        urls = _git(repo, "remote", "get-url", *flags, "--all", "--", remote).splitlines()
        if len(urls) != 1 or not (other := GH_URL.fullmatch(urls[0])) or other[1].lower() != match[1].lower():
            return ""
    return match[1].lower()


def _transport_policy(repo, config, project):
    """A private profile authorizes one GitHub endpoint, never repository-defined helpers."""
    if not project:
        return False
    local = _config(repo, "--local", "--includes")
    unsafe = (
        "credential.",
        "http.",
        "url.",
        "protocol.",
        "push.",
        "fetch.",
        "pack.",
        "core.askpass",
        "core.sshcommand",
        "core.gitproxy",
        "core.alternaterefscommand",
        "include.",
        "includeif.",
        "transfer.",
        "extensions.worktreeconfig",
    )
    if any(k.startswith(unsafe) for k in local):
        return False
    return not any(key.startswith("url.") for key in config)


def _worktrees(repo):
    for record in _git(repo, "worktree", "list", "--porcelain", "-z").strip("\0").split("\0\0"):
        fields = {item.partition(" ")[0]: item.partition(" ")[2] for item in record.split("\0")}
        yield {
            "path": fields["worktree"],
            "tip": fields["HEAD"],
            "branch": fields.get("branch", "").removeprefix("refs/heads/"),
            "locked": "locked" in fields or "prunable" in fields,
        }


def _busy(repo):
    gitdir = repo / ".git"
    admins = [gitdir]
    if (gitdir / "worktrees").exists():
        admins.extend((gitdir / "worktrees").iterdir())
    for admin in admins:
        if admin.is_symlink() or any(p.name in OPERATIONS or p.name.endswith(".lock") for p in admin.iterdir()):
            return True
    return any((gitdir / "refs").rglob("*.lock")) or (gitdir / "info/grafts").exists()


def _local(repo):
    identity = recovery._repository(repo)
    config = _config(repo)
    refs = _git(
        repo, "for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)", "refs/heads", "refs/remotes"
    )
    branches, tracking, aliases = {}, {}, set()
    for line in refs.splitlines():
        name, tip, alias = line.split("\0")
        if alias:
            aliases.update((name, alias))
        if name.startswith("refs/heads/"):
            branches[name[11:]] = tip
        else:
            tracking[name] = tip
    project = _project(repo, config)
    identities = {
        match[1].lower()
        for k, values in config.items()
        if k.startswith("remote.") and k.endswith((".url", ".pushurl"))
        for value in values
        if (match := GH_URL.fullmatch(value))
    }
    return {
        "repo": repo,
        "project": project,
        "repo_id": identity,
        "branches": branches,
        "identities": identities,
        "remote_config": queue_core._digest(config),
        "owners": [repo.stat().st_uid, (repo / ".git").stat().st_uid],
        "safe_transport": _transport_policy(repo, config, project),
        "tracking": tracking,
        "config": config,
        "aliases": aliases,
        "worktrees": list(_worktrees(repo)),
        "shallow": _git(repo, "rev-parse", "--is-shallow-repository") != "false",
        "busy": _busy(repo),
    }


def _hold(name, profile, target, default):
    return (
        name in {default, target}
        or agent_cleanup.LONG_LIVED.fullmatch(name.lower())
        or RESERVED.search(name)
        or any(fnmatch.fnmatchcase(name, p) for p in profile["protected_branches"])
    )


def _pinned(path, policy):
    return (
        policy.hold(path)
        or "agent-runs" in path.parts
        or marked(path)
        or any(marked(parent) for parent in path.parents)
    )


def _compare(local, live, base, tip):
    if tip == base:
        return 0, 0
    if local and not local["shallow"]:
        try:
            behind, ahead = _git(
                local["repo"], "rev-list", "--left-right", "--count", f"{base}...{tip}", "--"
            ).split()
            return int(ahead), int(behind)
        except ValueError:
            if not live:
                raise
    if live:
        cache = live["comparisons"]
        if (base, tip) not in cache:
            cache[base, tip] = None
            cache[base, tip] = queue_github.compare(live["project"], base, tip)
        if cache[base, tip] is not None:
            return cache[base, tip]
    raise ValueError("History is unavailable")


def _history(row, local, live):
    name, base, tip = row["name"], row["base"], row["tip"]
    ahead, behind = _compare(local, live, base, tip)
    row.update(ahead=ahead, behind=behind)
    prior = []
    for pr in row["pulls"]:
        if pr["head"] != name or pr["base"] != row["target"] or pr["owner"] != row["project"]:
            continue
        if not pr["merge"]:
            if pr["tip"] == tip:
                prior.append("Closed PR without merge")
        elif pr["tip"] == tip:
            if not _compare(local, live, base, pr["merge"])[0]:
                return "ready", f"PR merged (#{pr['number']}), exact tip and merge result verified"
            prior.append("PR merge result no longer in target")
        else:
            prior.append("Tip changed after PR merge or name reused")
    if not ahead:
        return "ready", "Contained in target history"
    reason = prior[0] if prior else "Unique commits, no matching PR"
    if local and not local["shallow"]:
        try:
            trees = _git(local["repo"], "rev-parse", f"{base}^{{tree}}", f"{tip}^{{tree}}").splitlines()
            if len(trees) == 2 and trees[0] == trees[1]:
                reason += ". Matching content alone is inconclusive"
        except ValueError:
            pass
    return "investigate", reason


def _tracking(local, name):
    config = local["config"]
    tracking = {}
    for suffix in ("remote", "merge", "pushremote", "rebase"):
        values = config.get(f"branch.{name}.{suffix}", [])
        if len(values) > 1:
            raise ValueError("Ambiguous branch configuration")
        if values:
            value = values[0]
            if not re.fullmatch(r"[\w./+-]+", value) or ".." in value:
                raise ValueError("Unsupported tracking configuration")
            tracking[suffix] = value
    return tracking


def _blocker(row, local, live, profile, policy, duplicate):
    name = row["name"]
    if _hold(name, profile, row["target"], row["default"]) or row["protected"]:
        return "keep", "Default, protected, pinned or long-lived branch"
    if live and not live["policy_available"]:
        return "unknown", "GitHub plan does not expose ruleset policy. Keep until policy can be verified"
    if live and not live["upstream_verified"]:
        return "unknown", "Fork upstream PR dependencies have not been verified"
    if row["pair"] == "diverged":
        return "keep", "Local and remote tips differ. Review unpushed commits"
    if any(pr["state"] == "open" for pr in row["pulls"]):
        return "keep", "Open PR uses branch as head or base"
    if any(not pr["owner"] for pr in row["pulls"]):
        return "unknown", "PR source repository unavailable"
    if not local:
        return "investigate", "No matching local repository for recovery"
    repo = local["repo"]
    if duplicate:
        return "keep", "Multiple local clones have this GitHub identity"
    if _pinned(repo, policy) or local["busy"]:
        return "keep", "Managed, active or pinned repository, dependency, lock or interrupted Git operation"
    if os.name != "posix" or local["owners"] != [os.getuid(), os.getuid()]:
        return "unknown", "Local repository ownership unavailable"
    ref = "refs/heads/" + name
    if any(
        key.startswith("branch.") and key.endswith(".merge") and key != f"branch.{name}.merge" and ref in values
        for key, values in local["config"].items()
    ):
        return "keep", "Another local branch depends on this upstream"
    if ref in local["aliases"] or name.startswith("-"):
        return "keep", "Ambiguous branch reference"
    if local["project"] is not None and not live:
        return "unknown", "Needs --github and an allowlisted, verified repository and policy"
    if not row["base"]:
        return "unknown", "Configure or verify the integration target"
    if live:
        if not local["safe_transport"]:
            return "unknown", "Unverified credentials, URL rewrite or transport policy"
        for cached, tip in local["tracking"].items():
            if cached.split("/", 3)[-1] == name and tip != row["remote_tip"]:
                return "unknown", "Stale remote-tracking reference. Refresh it outside review"
        row["restrictions"] = queue_github.restrictions(live, name)
        if row["restrictions"]:
            return "keep", "Active GitHub branch rules"
    tracking = row["tracking"]
    remote = tracking.get("remote")
    if (
        remote
        and remote != "."
        and (
            not live
            or f"remote.{remote}.url" not in local["config"]
            or tracking.get("merge") != ref
            or tracking.get("pushremote", remote) != remote
        )
    ):
        return "keep", "Upstream does not match the reviewed branch"
    return None


def _entry(row):
    return {
        "kind": "worktree",
        "path": row["path"],
        "repo": row["repo"],
        "branch": row["branch"],
        "head": row["tip"],
        "fingerprint": row["inventory"],
    }


def _checkout(tree, local, profile, group, policy, blocker):
    repo, path = local["repo"], Path(tree["path"])
    name = tree["branch"]
    row = _row(
        "worktree",
        name or "(detached)",
        path,
        group,
        "keep",
        "Primary checkout",
        repo=str(repo),
        branch=name,
        tip=tree["tip"],
        checkout=str(path),
        inventory="",
    )
    if repo == path:
        return row
    if blocker:
        row.update(status=blocker[0], reason=blocker[1])
        return row
    if not policy.checkout_scope(path):
        row.update(reason="Configure a parent directory in roots. Keep scan roots outside the checkout.")
        return row
    if tree["locked"] or path.resolve() != path:
        row.update(reason="Locked, unavailable or outside authorized roots")
        return row
    if _pinned(path, policy):
        row.update(reason="Managed, pinned, in active use or needed by another path")
        return row
    try:
        policy.check(path)
        # Filters may execute external programs even for status. Check before inspecting a checkout.
        if recovery.linked_checkout(path, repo) != (path, repo, name):
            raise ValueError("Unverified checkout pointer")
        if any(key.startswith("filter.") for key in _config(path)):
            raise ValueError("Unsupported content filter")
        if _git(
            path, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored", "--ignore-submodules=all"
        ):
            row.update(reason="Dirty, untracked or ignored files present")
            return row
        recovery._idle(path)
        row["inventory"] = recovery.worktree_snapshot(_entry(row))[0]
        row.update(owner_uid=path.stat().st_uid, owner_eligible=True)
    except ERRORS:
        row.update(status="unknown", reason="Cannot verify idle, clean, recoverable worktree")
        return row
    if queue_core.owner_complete(profile, row):
        row.update(
            status="ready",
            reason="Owner confirmed this clean, idle checkout",
            action="remove-worktree",
            recovery="Quarantine checkout for worktree recovery. Keep the branch.",
        )
    else:
        row.update(status="investigate", reason="Personal checkout requires owner completion")
    return row


def _local_evidence(local, name, target):
    return {
        "repo_id": local["repo_id"],
        "owners": local["owners"],
        "project": local["project"],
        "local_tip": local["branches"].get(name),
        "local_base": local["branches"].get(target),
        "remote_config": local["remote_config"],
        "safe_transport": local["safe_transport"],
        "tracking": _tracking(local, name),
        "cached_tips": {
            ref: tip for ref, tip in local["tracking"].items() if ref.split("/", 3)[-1] in {name, target}
        },
        "shallow": local["shallow"],
        "aliases": sorted(local["aliases"]),
    }


def _evidence(local, live, profile, name, checkouts):
    project = local["project"] if local else live["project"].casefold()
    repo = local["repo"] if local else ""
    default = live["default"] if live else ""
    target = next((v for k, v in profile["bases"].items() if Path(k).resolve() == repo), default)
    branches = local["branches"] if local else {}
    remote = live["branches"] if live else {}
    base = remote.get(target, {}).get("tip") if live else branches.get(target)
    here, there = branches.get(name), remote.get(name, {}).get("tip")
    pair = (
        ("matching" if here == there else "diverged")
        if here and there
        else ("remote-only" if there else "local-only" if live or project is None else "remote unknown")
    )
    evidence = {
        "project": project,
        "repo_id": local["repo_id"] if local else None,
        "repository_id": live["repository_id"] if live else None,
        "default": default,
        "target": target,
        "base": base,
        "local_tip": here,
        "remote_tip": there,
        "pair": pair,
        "pulls": live["pulls"].get(name, []) if live else [],
        "protected": remote.get(name, {}).get("protected", False),
        "rulesets": live["rules"] if live else [],
        "checkouts": checkouts,
    }
    if local:
        evidence.update(_local_evidence(local, name, target))
    if live:
        evidence["upstream"] = live["upstream"]
        evidence["can_push"] = live["push"]
        evidence["policy_available"] = live["policy_available"]
    return evidence


def _review(local, live, profile, policy, authorized, duplicate):
    project = local["project"] if local else live["project"].casefold()
    repo = local["repo"] if local else ""
    branches = local["branches"] if local else {}
    remote = live["branches"] if live else {}
    checkouts = defaultdict(list)
    if local:
        for tree in local["worktrees"]:
            checkouts[tree["branch"]].append(tree)
    names = branches.keys() | remote.keys() | checkouts.keys()
    spellings = Counter(name.casefold() for name in names)
    for name in sorted(names):
        group = f"{repo or project}#{name}"
        evidence = _evidence(local, live, profile, name, checkouts[name])
        base, here, there = evidence["base"], evidence["local_tip"], evidence["remote_tip"]
        common = dict(evidence, name=name)
        try:
            blocker = _blocker(common, local, live, profile, policy, duplicate)
            if spellings[name.casefold()] > 1:
                blocker = ("keep", "Ambiguous branch spelling across filesystems")
            if local and not authorized:
                blocker = ("keep", "Discovered repository requires explicit allowlisting")
        except ERRORS:
            blocker = ("unknown", "Cannot verify branch policy")
            common["incomplete"] = True
        for tree in checkouts[name]:
            worktree = _checkout(tree, local, profile, group, policy, blocker)
            worktree.update(evidence)
            yield worktree
        history = {}
        for side, tip in (("local", here), ("remote", there)):
            if not tip:
                continue
            row = _row(
                f"{side}-branch",
                name,
                repo,
                group,
                "investigate",
                "",
                tip=tip,
                identity=[str(repo), project, name],
                **evidence,
            )
            if "restrictions" in common:
                row["restrictions"] = common["restrictions"]
            if common.get("incomplete"):
                row["incomplete"] = True
            hold = blocker
            if not hold and checkouts[name]:
                hold = ("keep", "Checked out. Review the checkout separately")
            if base:
                try:
                    if tip not in history:
                        proof = dict(row)
                        result = _history(proof, local, live)
                        history[tip] = result, proof["ahead"], proof["behind"]
                    result, row["ahead"], row["behind"] = history[tip]
                    row["history"] = result[1]
                    hold = hold or result
                except ERRORS:
                    row["history"] = "History comparison unavailable. Check access and target commits."
                    if not hold:
                        hold = ("unknown", "Cannot verify complete history against the current target")
                        if live:
                            row["incomplete"] = True
            else:
                row["history"] = "History comparison unavailable. Check integration target."
            row["status"], row["reason"] = hold
            if row["status"] == "ready":
                if side == "remote" and not (profile["_remote"] and live["push"]):
                    row.update(status="investigate", reason=row["reason"] + ". Needs --remote and push access")
                else:
                    row.update(
                        action="remove-" + side,
                        recovery=f"Preserve {tip} in a local rescue ref. Restore only if absent.",
                    )
            yield row


def _auto_delete(repo):
    project = repo["project"]
    enabled = repo.get("delete_branch_on_merge")
    if enabled is False:
        status, reason = "investigate", "Automatic branch deletion is off. Review Settings → General → Pull Requests."
    elif enabled is True:
        status, reason = "keep", "GitHub automatically deletes eligible head branches after a PR merge."
    else:
        enabled = None
        status, reason = "unknown", "Cannot verify automatic branch deletion. Check repository settings or access."
    return _row(
        "github-auto-delete", project, "", project, status, reason,
        project=project, repository_id=repo["repository_id"], delete_branch_on_merge=enabled,
    )


def scan(profile, github=False):
    import queue_disk

    rows = []
    live = {}
    names = {p.casefold() for p in profile["github_repositories"]}
    if github:
        for name in sorted(names):
            try:
                live[name] = queue_github.inventory(name)
                rows.append(_auto_delete(live[name]))
            except ERRORS:
                rows.append(
                    _unknown(name, "Cannot verify GitHub repository, branches, PRs or policy. Check access.")
                )
    queue_github.correlate(live)
    if "_scan_cache" in profile:
        profile["_scan_cache"]["github"] = live
    policy = queue_disk.dependencies(profile)
    explicit, candidates = _discover(policy)
    locals_by_id = {}
    for repo in sorted(candidates, key=lambda p: (p not in explicit, str(p))):
        try:
            local = _local(repo)
            locals_by_id.setdefault(tuple(local["repo_id"]), local)
        except ERRORS:
            rows.append(_unknown(repo, "Cannot verify Git repository or worktree registration"))
    clones = Counter(name for local in locals_by_id.values() for name in local["identities"])
    represented = {local["project"] for local in locals_by_id.values()}
    for local in locals_by_id.values():
        project = local["project"]
        rows.extend(
            _review(
                local,
                live.get(project),
                profile,
                policy,
                local["repo"] in explicit,
                clones[project] > 1,
            )
        )
    for name in names - represented:
        if name in live:
            rows.extend(_review(None, live[name], profile, policy, False, False))
        elif not github:
            rows.append(_row("git-source", name, "", name, "unknown", "Enable --github for remote inventory"))
    from queue_git_actions import restores

    rows.extend(restores(profile, locals_by_id, live, policy, clones))
    return rows


def apply(row, profile):
    from queue_git_actions import execute

    return execute(row, profile)


class WorkerGit:
    """Read plumbing only, in a pinned checkout, with no inherited Git configuration."""

    def __init__(self, profile):
        self.profile = profile
        self.roots = profile["_worker_roots"]

    def remote(self, project):
        return queue_github.checkout_tips(self.profile, project)

    def read(self, fd, *args, object_ids=None):
        search = run_archive.search_path(os.readlink(f"/proc/self/fd/{fd}"))
        executable = run_archive.tool_path("git", search)
        if not executable:
            raise ValueError("Git unavailable")
        # Config reads use --file and --no-includes from outside the checkout.
        # Only enter a repository once the pointers and config have been checked.
        anchor = f"/proc/self/fd/{fd}"
        options = [] if args[0] == "config" else [
            "-C", anchor, "--git-dir", f"{anchor}/.git", "--work-tree", anchor,
        ]
        streams = {"stdin": subprocess.DEVNULL}
        if object_ids is not None:
            if args != ("cat-file", "--batch") or not all(re.fullmatch("[0-9a-f]{40}", oid) for oid in object_ids):
                raise ValueError("Invalid object batch")
            streams = {"input": "".join(oid + "\n" for oid in object_ids).encode("ascii")}
        result = subprocess.run(  # noqa: S603 - approved executable, no shell, isolated Git environment
            [executable, *options, "--no-lazy-fetch", "--no-optional-locks", "--no-replace-objects",
             "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
             "-c", "core.untrackedCache=false", "-c", "core.excludesFile=/dev/null",
             "-c", "protocol.allow=never", "-c", "gc.auto=0", *args],
            env={"PATH": search, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                 "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1", "LC_ALL": "C"},
            check=False, pass_fds=(fd,), timeout=120, capture_output=True, **streams,
        )
        if result.returncode or result.stderr:
            raise ValueError("Incomplete Git evidence")
        return result.stdout if object_ids is not None else result.stdout.decode("utf-8")
