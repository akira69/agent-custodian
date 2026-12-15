"""Offline advisory inventory. No workspace contents, Git processes or cleanup plans."""

from __future__ import annotations

import json
import os
import stat
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

FLAGS = ("pending", "retry", "handoff", "hold", "review_open", "retained")
BUSY = ("queued", "running", "dispatched", "waiting_local_directory")
STATES = ("protected", "unknown", "local_work", "missing", "review")
RUNNERS = ("runner-1", "runner-2", "runner-3", "runner-4")
WARNING = "Advisory only. Coverage may be incomplete or stale. Cleanup protection is not verified."


def register(sub):
    group = sub.add_parser("multica", help="offline workspace inventory")
    actions = group.add_subparsers(dest="action", required=True)
    inv = actions.add_parser("inventory", description=WARNING, allow_abbrev=False)
    inv.add_argument("--root", action="append", required=True, help="absolute local container, repeatable")
    inv.add_argument("--review-days", type=int, help="optional manual review threshold for empty directories")
    for parser in (inv, actions.add_parser("combine", description=WARNING, allow_abbrev=False)):
        parser.add_argument("--json", action="store_true")


def unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError
    return result


def token(value):
    return isinstance(value, str) and bool(value.strip())


def reasons(row):
    why = set()
    if not all(token(row.get(key)) for key in ("issue", "session")):
        why.add("session_or_issue_unknown")
    status = row.get("status")
    if status in BUSY:
        why.add("in_flight")
    elif status in ("failed", "cancelled", "interrupted"):
        why.add("manual_review_required")
    elif status != "completed":
        why.add("status_unknown")
    for key in FLAGS:
        if row.get(key) is True:
            why.add(key)
        elif row.get(key) is not False:
            why.add(key + "_unknown")
    return why


def history(data, now, errors):
    """Validate a single host across all runtimes and all agent cursor chains."""
    if type(data["version"]) is not int or data["version"] != 1 or data["cli"] != "0.16.0":
        raise ValueError
    runtimes, expected = data["runtimes"], data["expected"]
    if not (
        token(data["snapshot"])
        and runtimes
        and expected
        and all(token(k) and token(v) for k, v in runtimes.items())
        and len(set(runtimes.values())) == 1
        and isinstance(data["pages"], list)
    ):
        raise ValueError
    for flag in ("fresh", "online", "roster_complete", "lifecycle_complete"):
        if data.get(flag) is not True:
            errors.add(flag + "_unverified")
    owners = {}
    for agent, tasks in expected.items():
        if not token(agent) or not isinstance(tasks, list) or not all(map(token, tasks)):
            raise ValueError
        for task in tasks:
            if task in owners:
                errors.add("ambiguous_manifest")
            owners[task] = agent
    cursors = dict.fromkeys(expected)
    visited, seen = set(), set()
    rows = []
    for page in data["pages"]:
        agent, before, after = page["agent"], page["before"], page["next"]
        if (
            page["ok"] is not True
            or page["snapshot"] != data["snapshot"]
            or agent not in cursors
            or before != cursors.get(agent)
            or (agent, before) in visited
            or (after is not None and not token(after))
        ):
            errors.add("page_inconsistent")
        visited.add((agent, before))
        if after is None:
            cursors.pop(agent, None)
        else:
            cursors[agent] = after
        if not isinstance(page["rows"], list) or len(page["rows"]) > 200:
            raise ValueError
        for row in page["rows"]:
            task, activity = row.get("task"), row.get("activity")
            if (
                not token(task)
                or owners.get(task) != agent
                or agent not in expected
                or row.get("agent") != agent
                or task in seen
            ):
                errors.add("ownership_unknown")
            seen.add(task)
            why = reasons(row)
            if type(activity) is not int or not 0 < activity <= now:
                activity = None
                why.add("activity_unknown")
            path = row.get("path") if row.get("runtime") in runtimes else None
            rows.append((path, why, activity))
    if cursors or seen != set(owners):
        errors.add("history_incomplete")
    return rows


def identity(info):
    if not info.st_ino:
        raise ValueError
    return info.st_dev, info.st_ino


def mount_id(path):
    # Query only this descriptor, including same-device bind boundaries.
    fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
    try:
        with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as stream:
            for line in stream:
                if line.startswith("mnt_id:"):
                    return int(line.split()[1])
        raise ValueError
    except FileNotFoundError as exc:
        raise ValueError from exc
    finally:
        os.close(fd)


def checked(path, device=None):
    info = path.lstat()
    if (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & 0x400
        or (device is not None and info.st_dev != device)
    ):
        raise ValueError
    if sys.platform.startswith("linux") and mount_id(path) != mount_id(path.parent):
        raise ValueError
    identity(info)
    return info


def children(path, expected):
    """Pin directory enumeration where descriptor-relative access is available."""
    if os.listdir in os.supports_fd:
        fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            if identity(os.fstat(fd)) != identity(expected):
                raise ValueError
            names = os.listdir(fd)
        finally:
            os.close(fd)
        for name in names:
            yield path / name
    else:
        if identity(checked(path)) != identity(expected):
            raise ValueError
        yield from path.iterdir()


def local_root(raw):
    if not token(raw) or raw.startswith(("//", "\\\\")) or "://" in raw:
        raise ValueError
    path = Path(raw)
    if not path.is_absolute() or not path.name or ".." in path.parts:
        raise ValueError
    if os.name == "nt":
        import ctypes

        if (
            path.drive.startswith(("\\", "//"))
            or len(path.drive) != 2
            or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3
        ):
            raise ValueError
    elif sys.platform == "darwin":
        if path.parts[1].casefold() in ("volumes", "network", "net"):
            raise ValueError
    elif not sys.platform.startswith("linux"):
        raise ValueError
    current = Path(path.anchor)
    device = None
    for part in path.parts[1:]:
        if os.name == "nt" and (":" in part or part.endswith((" ", ".")) or Path(part).is_reserved()):
            raise ValueError
        current /= part
        info = checked(current, device)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError
        device = info.st_dev
    return path, info


def inspect_tree(path, initial):
    """Revalidate the complete listing before committing any size observations."""
    pending = [(path, initial)]
    observations = []
    files = {}
    evidence = set()
    latest = 0
    while pending:
        current, info = pending.pop()
        observations.append((current, info))
        latest = max(latest, info.st_mtime_ns, info.st_ctime_ns)
        if current.name.casefold() == ".git":
            evidence.add("repository_or_attached_checkout")
        if stat.S_ISDIR(info.st_mode):
            if identity(checked(current, initial.st_dev)) != identity(info):
                raise ValueError
            for child in children(current, info):
                pending.append((child, checked(child, initial.st_dev)))
        elif stat.S_ISREG(info.st_mode):
            files[identity(info)] = info
            if current.suffix.casefold() in (".diff", ".patch"):
                evidence.add("patch")
            if current.name == "stash" and current.parent.name == "refs":
                evidence.add("stash")
            if "heads" in current.parts and "refs" in current.parts:
                evidence.add("local_branch")
        else:
            raise ValueError
    for current, prior in observations:
        after = checked(current, initial.st_dev)
        if (
            identity(after) != identity(prior)
            or after.st_size != prior.st_size
            or after.st_ctime_ns != prior.st_ctime_ns
            or after.st_mtime_ns != prior.st_mtime_ns
        ):
            raise ValueError
    if len(observations) > 1 and not files:
        evidence.add("directory_structure")
    if files:
        evidence.add("possible_local_files")
    return files, evidence, (latest + 999999999) // 1000000000


def sizes(files):
    return {
        "logical_bytes": sum(info.st_size for info in files.values()),
        "allocated_bytes": (
            sum(info.st_blocks * 512 for info in files.values())
            if all(hasattr(info, "st_blocks") for info in files.values())
            else None
        ),
    }


def classify(path, info, refs, errors, overlap, days, now, all_files):
    why = set().union(*(ref[1] for ref in refs))
    if not refs:
        why.add("no_history")
    if overlap:
        why.add("overlap")
    latest = max((ref[2] or 0 for ref in refs), default=0)
    item = {"references": len(refs), "latest": latest or None, "logical_bytes": None, "allocated_bytes": None}
    state = "unknown"
    if info is None:
        state = "missing"
        why.add("absent")
    elif why.intersection((*FLAGS, "in_flight", "overlap", "manual_review_required")):
        state = "protected"
    elif errors:
        why.add("coverage_incomplete")
    elif not why:
        try:
            files, evidence, changed = inspect_tree(path, info)
            item.update(sizes(files))
            all_files.update(files)
            item["latest"] = max(latest, changed)
            if evidence:
                state = "local_work"
                why.update(evidence)
                why.add("backup_unverified")
            elif days is None:
                why.add("threshold_unset")
            elif now - item["latest"] < days * 86400:
                state = "protected"
                why.add("recent_activity")
            else:
                state = "review"
                why.add("empty_manual_review")
        except (ValueError, OSError):
            why.add("changed_or_inaccessible")
            errors.add("inspection_incomplete")
    return dict(item, state=state, reasons=sorted(why))


def locate(raw, containers, work, refs, overlap, prefixes):
    """Use only validated relative components under a selected root."""
    if not token(raw) or raw.startswith(("//", "\\\\")):
        raise ValueError
    path = Path(raw)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError
    matches = [(k, p) for k, p in containers.items() if p in path.parents]
    if not matches:
        raise ValueError
    root_key, current = min(matches, key=lambda pair: len(pair[1].parts))
    parts = path.relative_to(current).parts
    ancestors = []
    stamps = []
    for part in parts:
        if os.name == "nt" and (":" in part or part.endswith((" ", ".")) or Path(part).is_reserved()):
            raise ValueError
        current /= part
        try:
            info = checked(current, root_key[0])
        except FileNotFoundError as exc:
            exc.missing_prefix = (current, tuple(stamps))
            raise
        stamps.append((identity(info), info.st_ctime_ns, info.st_mtime_ns))
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError
        key = identity(info)
        ancestors.append(key)
    if len(parts) == 1 and key not in work:
        raise ValueError
    if any(refs.get(parent) or parent in containers for parent in ancestors[:-1]):
        overlap.update(ancestors)
    prefixes.update(ancestors[:-1])
    work.setdefault(key, (current, info))
    return key


def inventory(data, roots, days=None):
    now = int(time.time())
    errors = set()
    if not roots or (days is not None and days <= 0):
        raise ValueError
    rows = history(data, now, errors)
    if data.get("storage", "local") != "local":
        errors.add("shared_or_unknown_storage")
    containers, work, missing, initial = {}, {}, {}, {}
    refs = defaultdict(list)
    overlap = set()
    if not errors.intersection(("online_unverified", "shared_or_unknown_storage")):
        for raw in roots:
            try:
                root, info = local_root(raw)
                key = identity(info)
                if key in containers:
                    errors.add("duplicate_root")
                containers[key] = root
                initial[key] = info
            except (OSError, ValueError):
                errors.add("root_unavailable_or_unsafe")
    for key, root in containers.items():
        try:
            if any(other in root.parents for other in containers.values()):
                overlap.add(key)
                continue
            for child in children(root, initial[key]):
                info = checked(child, key[0])
                if stat.S_ISDIR(info.st_mode):
                    work[identity(info)] = (child, info)
        except (OSError, ValueError):
            errors.add("listing_incomplete")
    unmapped = 0
    prefixes = set()
    absent = {}
    for row in sorted(rows, key=lambda r: len(Path(r[0]).parts) if token(r[0]) else 0):
        try:
            key = locate(row[0], containers, work, refs, overlap, prefixes)
            refs[key].append(row)
        except FileNotFoundError as exc:
            path = Path(row[0])
            absent.setdefault(path, getattr(exc, "missing_prefix", None))
            missing.setdefault(path, []).append(row)
        except (ValueError, OSError):
            errors.add("unmapped_reference")
            unmapped += 1
    for key in prefixes:
        if refs.get(key):
            overlap.add(key)
        else:
            work.pop(key, None)
    for path in missing:
        parent = path.parent
        while parent not in containers.values() and parent != parent.parent:
            if parent in (entry[0] for entry in work.values()):
                errors.add("nested_path_missing")
                break
            parent = parent.parent
    if overlap:
        errors.add("overlapping_roots")
    files = {}
    items = [
        classify(
            path,
            info,
            refs[key],
            errors,
            key in overlap,
            days,
            now,
            files,
        )
        for key, (path, info) in sorted(work.items())
    ]
    for key, root in containers.items():
        try:
            info = local_root(str(root))[1]
            if identity(info) != key or info.st_mtime_ns != initial[key].st_mtime_ns:
                raise ValueError
        except (OSError, ValueError):
            errors.add("root_changed")
    if not errors:
        for key, (path, prior) in work.items():
            try:
                info = checked(path)
                if identity(info) != key or info.st_ctime_ns != prior.st_ctime_ns:
                    raise ValueError
            except (OSError, ValueError):
                errors.add("workspace_changed")
    # Rewalk absent paths through the same component checks. A newly arrived
    # directory, changed ancestor or inaccessible path invalidates coverage.
    for path, group in missing.items():
        item = classify(path, None, group, errors, False, days, now, files)
        items.append(item)
        try:
            locate(str(path), containers, {}, {}, set(), set())
        except FileNotFoundError as exc:
            if absent[path] and absent[path] == getattr(exc, "missing_prefix", None):
                continue
        except (ValueError, OSError):
            pass
        errors.add("missing_path_changed")
        item["state"] = "protected" if "in_flight" in item["reasons"] else "unknown"
        item["reasons"] = sorted((set(item["reasons"]) - {"absent"}) | {"missing_path_changed"})
    if errors:
        files.clear()
        for item in items:
            item.update(logical_bytes=None, allocated_bytes=None)
            if item["state"] == "review":
                item.update(state="unknown", reasons=["coverage_incomplete"])
    return {
        "version": 1,
        "advisory": True,
        "warning": WARNING,
        "observed": now,
        "errors": sorted(errors),
        "runner": next((r for r in RUNNERS if r in data["runtimes"].values()), None),
        "references": len(rows),
        "unmapped": unmapped,
        "workspaces": items,
        "totals": summary(items, files if not errors else None),
        "review_days": days,
    }


def summary(items, files):
    counts = Counter(i["state"] for i in items)
    measured = sum(i["logical_bytes"] is not None for i in items)
    amount = (
        sizes(files) if files is not None and measured else {"logical_bytes": None, "allocated_bytes": None}
    )
    return dict(amount, measured=measured, counts={key: counts[key] for key in STATES})


def number(value, nullable=False):
    if nullable and value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError
    return value


def validated_totals(totals, references):
    counts = {key: number(totals["counts"][key]) for key in STATES}
    measured = number(totals["measured"])
    logical = number(totals["logical_bytes"], True)
    allocated = number(totals["allocated_bytes"], True)
    # Missing paths consume references but cannot be measured. Only unknown
    # workspaces may have no history, and several references may share a path.
    workspaces = sum(counts.values())
    if (
        measured > workspaces - counts["missing"]
        or measured < counts["local_work"] + counts["review"]
        or measured + counts["missing"] > references
        or workspaces - counts["unknown"] > references
        or (references and not workspaces)
        or (logical is None) != (measured == 0)
        or (not measured and allocated is not None)
    ):
        raise ValueError
    return {
        "counts": counts,
        "measured": measured,
        "logical_bytes": logical,
        "allocated_bytes": allocated,
    }


def combine(reports):
    """Use positional runner aliases. Never forward strings from an imported report."""
    if not isinstance(reports, list) or not reports:
        raise ValueError
    runners = []
    errors = set()
    if len(reports) != len(RUNNERS):
        errors.add("incomplete_runner_roster")
    for index, report in enumerate(reports, 1):
        runner = {"alias": f"runner-{index}", "coverage": "unknown", "totals": None}
        runners.append(runner)
        try:
            if (
                not isinstance(report, dict)
                or index > len(RUNNERS)
                or report.get("runner") != runner["alias"]
                or number(report.get("version")) != 1
                or report.get("advisory") is not True
                or report.get("errors") != []
            ):
                raise ValueError
            references = number(report["references"])
            runner.update(
                coverage="reported",
                observed=number(report["observed"]),
                references=references,
                totals=validated_totals(report["totals"], references),
            )
        except (KeyError, TypeError, ValueError):
            errors.add("runner_unavailable_or_incomplete")
    combined = None
    if not errors:
        values = [entry["totals"] for entry in runners]
        combined = {"counts": {key: sum(t["counts"][key] for t in values) for key in STATES}}
        for field in ("measured", "logical_bytes", "allocated_bytes"):
            amounts = [t[field] for t in values]
            combined[field] = None if None in amounts else sum(amounts)
    return {
        "version": 1,
        "advisory": True,
        "warning": WARNING,
        "errors": sorted(errors),
        "runners": runners,
        "totals": combined,
    }


def command(opts):
    try:
        data = json.load(sys.stdin, object_pairs_hook=unique)
        result = combine(data) if opts.action == "combine" else inventory(data, opts.root, opts.review_days)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError, OverflowError):
        result = {"version": 1, "advisory": True, "warning": WARNING, "errors": ["unsupported_or_invalid"]}
    if opts.json:
        print(json.dumps(result, sort_keys=True))
    else:
        print(WARNING)
        for entry in result.get("runners", [result]):
            totals = entry.get("totals")
            print(entry.get("alias", "Local"), "references", entry.get("references", "unknown"))
            if totals:
                print(" ".join(f"{key}={count}" for key, count in totals["counts"].items()))
                print(
                    "Measured",
                    totals["measured"],
                    "logical bytes",
                    totals["logical_bytes"],
                    "allocated bytes",
                    totals["allocated_bytes"],
                )
        for item in result.get("workspaces", []):
            print(item["state"], item["references"], ", ".join(item["reasons"]))
        if result["errors"]:
            print("Incomplete:", ", ".join(result["errors"]))
    return 2 if result["errors"] else 0
