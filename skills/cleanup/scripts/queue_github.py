"""Read-only GitHub REST evidence. Verify all pages before inferring absence."""

import json
import re
from urllib.parse import quote

import queue_core
import run_archive


class PlanRestriction(ValueError):
    """This repository's subscription cannot expose the branch policy."""


def _require(condition):
    if not condition:
        raise ValueError("Incomplete GitHub evidence")


def _sha(value):
    _require(isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value) and value != "0" * 40)
    return value


def _name(value):
    _require(isinstance(value, str) and value and value.isprintable())
    return value


def _get(project, path=""):
    response = run_archive.run_tool(
        ["gh", "api", "--hostname", "github.com", f"repos/{project}{path}"], timeout=45
    )
    if response.returncode:
        if path.startswith("/rulesets?") and b"(HTTP 403)" in response.stderr:
            message = "Upgrade to GitHub Pro or make this repository public to enable this feature."
            detail = json.loads(response.stdout, object_pairs_hook=queue_core._unique)
            if detail.get("message") == message:
                raise PlanRestriction(message)
        raise ValueError("GitHub request failed. Check access and rate limits.")
    return json.loads(response.stdout, object_pairs_hook=queue_core._unique)


def _pages(project, endpoint):
    separator = "&" if "?" in endpoint else "?"
    for page in range(1, 1001):
        data = _get(project, f"/{endpoint}{separator}per_page=100&page={page}")
        _require(isinstance(data, list) and len(data) <= 100 and all(isinstance(r, dict) for r in data))
        yield from data
        if len(data) < 100:
            return
    raise ValueError("GitHub pagination exceeded the review limit")


def _pulls(project):
    entries = {}
    numbers = set()
    for pr in _pages(project, "pulls?state=all"):
        head, base = pr["head"], pr["base"]
        _require(_name(base["repo"]["full_name"]).casefold() == project.casefold())
        number, state = pr["number"], pr["state"]
        _require(type(number) is int and number > 0 and number not in numbers and state in {"open", "closed"})
        numbers.add(number)
        owner = _name(head["repo"]["full_name"]).casefold() if head["repo"] is not None else ""
        source, target = _name(head["ref"]), _name(base["ref"])
        _require(type(pr["draft"]) is bool)
        merged = pr["merged_at"] is not None
        _require(not merged or (state == "closed" and _name(pr["merged_at"])))
        summary = {
            "number": number,
            "head": source,
            "owner": owner,
            "tip": _sha(head["sha"]),
            "base": target,
            "state": state,
            "draft": pr["draft"],
            "merge": _sha(pr["merge_commit_sha"]) if merged else "",
            "url": f"https://github.com/{project}/pull/{number}",
        }
        if state == "open" or owner in ("", project.casefold()):
            entries.setdefault(source, []).append(summary)
        if state == "open" and source != target:
            entries.setdefault(target, []).append(summary)
    return entries


def inventory(project):
    info = _get(project)
    _require(_name(info["full_name"]).casefold() == project.casefold() and type(info["id"]) is int)
    default = _name(info["default_branch"])
    upstream = {}
    if info.get("fork") is not False:
        for key in ("parent", "source"):
            parent = info.get(key) or {}
            upstream[str(parent.get("full_name", "")).casefold()] = parent.get("id")
    branches = {}
    for row in _pages(project, "branches"):
        name = _name(row["name"])
        _require(name not in branches and type(row["protected"]) is bool)
        branches[name] = {"tip": _sha(row["commit"]["sha"]), "protected": row["protected"]}
    _require(default in branches)
    active = []
    try:
        rules = list(_pages(project, "rulesets?includes_parents=true"))
        policy_available = True
    except PlanRestriction:
        rules = []
        policy_available = False
    for rule in rules:
        _require(rule["enforcement"] in {"active", "disabled", "evaluate"} and type(rule["id"]) is int)
        if rule["enforcement"] == "active" and rule["target"] != "tag":
            active.append(rule["id"])
    return {
        "project": project,
        "upstream": upstream,
        "comparisons": {},
        "repository_id": info["id"],
        "delete_branch_on_merge": info.get("delete_branch_on_merge"),
        "default": default,
        "branches": branches,
        "rules": sorted(active),
        "push": info.get("permissions", {}).get("push") is True and not info.get("archived", False),
        "policy_available": policy_available,
        "pulls": _pulls(project),
    }


def correlate(repositories):
    """An open PR in a base repository also reserves its head in the source repository."""
    for project, live in repositories.items():
        live["upstream_verified"] = all(
            name in repositories and name != project and repositories[name]["repository_id"] == identity
            for name, identity in live["upstream"].items()
        )
        for branch, pulls in live["pulls"].items():
            for pr in pulls:
                source = pr["owner"]
                if (
                    pr["state"] == "open"
                    and branch == pr["head"]
                    and source in repositories
                    and source != project
                    and pr["url"].startswith(f"https://github.com/{project}/")
                ):
                    repositories[source]["pulls"].setdefault(branch, []).append(pr)


def restrictions(live, branch):
    if not live["rules"]:
        return []
    return [_name(rule["type"]) for rule in _pages(live["project"], "rules/branches/" + quote(branch, safe=""))]


def compare(project, base, tip):
    result = _get(project, f"/compare/{_sha(base)}...{_sha(tip)}")
    ahead, behind = result["ahead_by"], result["behind_by"]
    _require(result["base_commit"]["sha"] == base and all(type(n) is int and n >= 0 for n in (ahead, behind)))
    state = ("diverged" if behind else "ahead") if ahead else ("behind" if behind else "identical")
    _require(result["status"] == state and (base == tip) == (state == "identical"))
    return ahead, behind


def checkout_tips(profile, project):
    """Reuse this scan's allowlisted API evidence. Never use local tracking refs as live tips."""
    allowed = {name.casefold() for name in profile.get("github_repositories", [])}
    if not profile.get("_github") or project not in allowed:
        return None
    cache = profile.setdefault("_scan_cache", {})
    if "github" in cache:
        live = cache["github"][project]
    else:
        fallback = cache.setdefault("worker_github", {})
        if project not in fallback:
            fallback[project] = inventory(project)
        live = fallback[project]
    return live["default"], {name: branch["tip"] for name, branch in live["branches"].items()}
