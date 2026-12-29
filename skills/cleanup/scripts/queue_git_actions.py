"""Explicit, single-item Git actions and private rescue receipts."""

import os
import uuid
from pathlib import Path

import inventory
import queue_core
import queue_git
import recovery
import run_archive
from queue_disk_policy import Policy


def restores(profile, locals_by_id, live, policy, clones):
    for path in Path(profile["_state"]).glob("branch-*.json"):
        receipt = queue_core._read(path)
        key = queue_core._digest(receipt)
        ref = "refs/agent-cleanup/rescue/" + key
        if path.name != f"branch-{key}.json":
            raise ValueError("Invalid Git receipt")
        if queue_core._read(path.with_name(f"removed-{key}.json"), {}) != {"removed": key}:
            continue
        local = locals_by_id.get(tuple(receipt["repo_id"]))
        if not local or receipt["path"] != str(local["repo"]) or local["project"] != receipt["project"]:
            continue
        repo = local["repo"]
        project, name, side = receipt["project"], receipt["name"], receipt["side"]
        info = live.get(project)
        if (
            repo not in map(Path.resolve, map(Path, profile["repositories"]))
            or any(tree["branch"].casefold() == name.casefold() for tree in local["worktrees"])
            or (project is not None and (not info or info["repository_id"] != receipt["repository_id"]))
        ):
            continue
        evidence = queue_git._evidence(local, info, profile, name, [])
        remote = info["branches"] if info else {}
        if (
            evidence["tracking"] != receipt["tracking"]
            or any(b != name and b.casefold() == name.casefold() for b in local["branches"].keys() | remote.keys())
            or evidence[f"{side}_tip"] is not None
            or (evidence["local_tip"] or evidence["remote_tip"]) not in (None, receipt["tip"])
            or (side == "remote" and not (info and profile["_remote"] and info["push"]))
        ):
            continue
        evidence["name"] = name
        if queue_git._blocker(evidence, local, info, profile, policy, clones[project] > 1):
            continue
        del evidence["name"]
        if queue_git._git(repo, "for-each-ref", "--format=%(objectname)%(symref)", ref) != receipt["tip"]:
            continue
        action = "restore-" + side
        row = queue_git._row(
            action,
            name,
            repo,
            f"{repo}#{name}",
            "ready",
            "Branch absent. Rescue ref verified.",
            identity=key,
            rescue=ref,
            tip=receipt["tip"],
            **evidence,
        )
        row.update(action=action, recovery="Keep rescue ref. Create only the missing branch at the rescued tip.")
        yield row


def _check_local(row, profile):
    # Re-read after all API calls, including branch rules and commit comparisons.
    repo = Path(row.get("repo", row["path"]))
    name = row.get("branch", row["name"])
    local = queue_git._local(repo)
    evidence = queue_git._local_evidence(local, name, row["target"])
    checkouts = [tree for tree in local["worktrees"] if tree["branch"] == name]
    if (
        any(row.get(k) != value for k, value in evidence.items())
        or checkouts != row["checkouts"]
        or local["busy"]
        or any(b != name and b.casefold() == name.casefold() for b in local["branches"])
        or local["owners"] != [os.getuid(), os.getuid()]
        or queue_git._pinned(repo, Policy(profile))
    ):
        raise ValueError("Local branch, owner, target, reservation or transport changed")
    if profile.get("_revalidate"):
        profile["_revalidate"]()


def _fresh(row, profile):
    provider = {
        k: v for k, v in row.items()
        if k not in {"id", "provider", "fingerprint", "change", "deferred_until", "build_retention"}
    }
    rows = queue_git.scan(profile, github=profile["_github"])
    if any(r.get("incomplete") for r in rows) or provider not in rows or not provider["action"]:
        raise ValueError("Git evidence or authorization changed. Review again.")
    _check_local(provider, profile)
    return provider


def _push(row, restore):
    repo = Path(row["path"])
    ref = "refs/heads/" + row["name"]
    expected = "" if restore else row["tip"]
    source = row["tip"] if restore else ""
    url = f"https://github.com/{row['project']}.git"
    command = [
        "git",
        "-C",
        str(repo),
        "-c",
        f"core.hooksPath={os.devnull}",
        "push",
        "--porcelain",
        "--no-follow-tags",
        "--recurse-submodules=no",
        f"--force-with-lease={ref}:{expected}",
        url,
        f"{source}:{ref}",
    ]
    result = run_archive.run_tool(command)
    if result.returncode or not any(
        line.startswith(b"*\t" if restore else b"-\t") for line in result.stdout.splitlines()
    ):
        raise ValueError("Leased GitHub push failed or branch changed")


def _rescue(row, profile, side):
    receipt = {k: row[k] for k in ("repo_id", "project", "repository_id", "path", "name", "tip", "tracking")}
    receipt.update(nonce=uuid.uuid4().hex, side=side)
    key = queue_core._digest(receipt)
    rescue = "refs/agent-cleanup/rescue/" + key
    repo, tip = Path(row["path"]), row["tip"]
    try:
        queue_git._git(repo, "cat-file", "-e", tip + "^{commit}")
    except ValueError:
        if side != "remote":
            raise
        url = f"https://github.com/{row['project']}.git"
        result = run_archive.run_tool(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                f"core.hooksPath={os.devnull}",
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                "--no-recurse-submodules",
                "--no-auto-maintenance",
                url,
                tip,
            ]
        )
        if result.returncode:
            raise ValueError("Cannot fetch exact recovery commit") from None
    _check_local(row, profile)
    queue_git._git(repo, "update-ref", "--no-deref", rescue, tip, "0" * len(tip))
    if (
        queue_git._git(repo, "for-each-ref", "--format=%(objectname)%(symref)", rescue) != tip
        or queue_git._git(repo, "cat-file", "-t", tip) != "commit"
    ):
        raise ValueError("Failed to verify rescue ref")
    queue_core._write(Path(profile["_state"]) / f"branch-{key}.json", receipt)
    return rescue


def execute(row, profile):
    retention = row.get("build_retention")
    row = _fresh(row, profile)
    state = Path(profile["_state"]).parents[1]
    repo = Path(row.get("repo", row["path"]))
    inventory.guard_multica(state, repo, row["path"])
    with recovery.claim(state, [repo, row["path"]]):
        if row["action"] == "remove-worktree":
            recovery.host_id(state, create=True)
            result = recovery.save_worktree(
                dict(queue_git._entry(row), build_retention=retention),
                state / "recovery",
                queue_core._digest(row)[:24],
                recheck=lambda: queue_git._entry(_fresh(row, profile)),
                staging=profile.get("_staging"),
            )
            return {"quarantine": result}
        verb, side = row["action"].split("-")
        restoring = verb == "restore"
        rescue = row["rescue"] if restoring else _rescue(row, profile, side)
        _fresh(row, profile)
        if (
            queue_git._git(repo, "for-each-ref", "--format=%(objectname)%(symref)", rescue) != row["tip"]
            or queue_git._git(repo, "cat-file", "-t", row["tip"]) != "commit"
        ):
            raise ValueError("Git reservation, repository or rescue changed")
        _check_local(row, profile)
        if side == "remote":
            _push(row, restoring)
        else:
            ref, tip = "refs/heads/" + row["name"], row["tip"]
            operation = [ref, tip, "0" * len(tip)] if restoring else ["-d", ref, tip]
            queue_git._git(repo, "update-ref", "--no-deref", *operation)
        if not restoring:
            key = rescue.rsplit("/", 1)[-1]
            queue_core._write(Path(profile["_state"]) / f"removed-{key}.json", {"removed": key})
        return {"rescue": rescue, "tip": row["tip"], "tracking": row["tracking"]}
