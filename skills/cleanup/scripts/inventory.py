"""Opt-in reports. Advisory observations only. Never use a report as authorization."""
import json
import os
import re
import stat
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import recovery
import run_archive

ALIAS = re.compile("[a-z][a-z0-9_]{0,31}")
LIMIT = 65536
MAX_AGE = 900
WARNING = (
    "Advisory only. Reports may be stale or incomplete. They cannot prove freshness, "
    "absence or ownership and cannot authorize any action."
)
NOTICE = {"advisory": True, "authorizes_changes": False, "warning": WARNING}


def require(condition):
    if not condition:
        raise ValueError("Invalid, conflicting or expired inventory evidence")


def alias_ok(name):
    return isinstance(name, str) and ALIAS.fullmatch(name)


def host_ok(value):
    return isinstance(value, str) and recovery.IDENTIFIER.fullmatch(value)


def read(path):
    run_archive.check_windows_path(path)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= LIMIT)
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    require(len(raw) <= LIMIT and run_archive.stamp(path.lstat()) == run_archive.stamp(info))
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=recovery._unique)
    except RecursionError as exc:
        raise ValueError("Excessive nesting") from exc


def validate(data, now):
    require(isinstance(data, dict))
    fields = {"schema", "host", "project", "at", "runs"}
    if set(data) != fields:
        require(set(data) == fields.union(NOTICE))
        for key, expected in NOTICE.items():
            require(type(data[key]) is type(expected) and data[key] == expected)
    require(type(data["schema"]) is int and data["schema"] == 1 and host_ok(data["host"]))
    require(alias_ok(data["project"]) and type(data["at"]) is int)
    require(now is None or 0 <= now - data["at"] <= MAX_AGE)
    require(isinstance(data["runs"], list) and 0 < len(data["runs"]) <= 256)
    seen = set()
    for row in data["runs"]:
        require(isinstance(row, dict) and set(row) == {"alias", "count", "bytes", "hold"})
        require(alias_ok(row["alias"]) and row["alias"] not in seen and type(row["hold"]) is bool)
        seen.add(row["alias"])
        for key in ("count", "bytes"):
            require(type(row[key]) is int and 0 <= row[key] < 2**63)
    return data


def snapshot(rows: list, host_id: str, alias: str, now: int) -> dict:
    runs = [{key: row[key] for key in ("alias", "count", "bytes", "hold")} for row in rows]
    return validate({"schema": 1, "host": host_id, "project": alias, "at": now, "runs": runs, **NOTICE}, now)


def reports(directory, project=None):
    results = []
    for path in sorted(directory.iterdir()):
        if path.suffix != ".json" or (project and not path.name.startswith(project + "-")):
            continue
        data = read(path)
        validate(data, int(time.time()))
        require(path.name == f"{data['project']}-{data['host']}.json")
        results.append({**data, **NOTICE})
    return results


def check_directory(path):
    run_archive.check_windows_path(path)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_ino)
    require(path.absolute() == path.resolve(strict=True))


def _name_key(name):
    return unicodedata.normalize("NFD", name.casefold())


def _check_spelling(path):
    # Reject ambiguous Windows components before any filesystem access, on every host.
    require(path.is_absolute() and not str(path).startswith(("//", "\\")))
    require(all(not part.endswith((".", " ")) and ":" not in part for part in path.parts[1:]))


def policies(state):
    data = read(state / "inventory.json")
    require(isinstance(data, dict))
    paths = set()
    for project, policy in data.items():
        require(alias_ok(project) and isinstance(policy, dict))
        runs = policy.get("runs")
        require(isinstance(runs, dict) and 0 < len(runs) <= 256)
        for alias, value in runs.items():
            require(alias_ok(alias) and isinstance(value, str) and Path(value).is_absolute())
            path = Path(value)
            _check_spelling(path)
            key = _name_key(str(path))
            require(key not in paths)
            paths.add(key)
    return data


def aggregate(alias, entries):
    sizes = [item[2] for item in entries.values() if stat.S_ISREG(item[5])]
    return {"alias": alias, "count": len(sizes), "bytes": sum(sizes), "hold": not entries}


def marked(run, entries):
    marker = entries.get(run / ".shared")
    return bool(marker and stat.S_ISREG(marker[5]) and marker[2] == 0)


def _plain_directory(info):
    attributes = getattr(info, "st_file_attributes", 0)
    return stat.S_ISDIR(info.st_mode) and not (attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _identity_chain(path):
    """Compare both endpoints with the other's ancestors, including native aliases."""
    _check_spelling(path)
    identities = []
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            # A historical source (purge) or unregistered worktree may be absent.
            identities.append(None)
            break
        if not info.st_ino or not (_plain_directory(info) or (
                part == path and stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
            raise ValueError("Ambiguous Multica path or alias")
        identities.append((info.st_dev, info.st_ino))
    return identities


def multica_roots(state):
    """Only local enrollment is authoritative. Never infer release from task data."""
    folder = state / "multica"
    # Enrollment is independent of both the workspace and its advisory report.
    # Losing either local copy must never silently disable the other.
    required = state / "multica-required.json"
    try:
        required.lstat()
    except FileNotFoundError:
        try:
            folder.lstat()
        except FileNotFoundError:
            return {}
        raise ValueError("Missing Multica enrollment anchor") from None
    check_directory(folder)
    rows = read(folder / "roots.json")
    if rows != read(required):
        raise ValueError("Inconsistent Multica enrollment")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Missing Multica enrollment")
    state_chain = _identity_chain(folder)
    roots = {}
    for row in rows:
        if (not isinstance(row, list) or len(row) != 3 or not isinstance(row[0], str)
                or any(type(n) is not int for n in row[1:])):
            raise ValueError("Invalid Multica enrollment")
        root = Path(row[0])
        chain = _identity_chain(root)
        if chain[-1] != tuple(row[1:]) or not _plain_directory(root.lstat()):
            raise ValueError("Multica root missing or replaced")
        if chain[-1] in state_chain:
            raise ValueError("Multica enrollment overlaps cleanup state")
        roots[root] = chain
    return roots


def guard_multica(state, *targets):
    roots = multica_roots(state)
    if not roots:
        return
    for target in targets:
        if not target:
            continue
        path = Path(target)
        chain = _identity_chain(path)
        for root, enrolled in roots.items():
            if (enrolled[-1] in chain or chain[-1] in enrolled
                    or root in path.parents or path in root.parents or path == root):
                raise ValueError("Protected Multica workspace")


def _local_chain(target):
    """Check the existing prefix, including ancestors of an absent restore target."""
    _check_spelling(target)
    for directory in (*reversed(target.parents), target):
        try:
            info = directory.lstat()
        except FileNotFoundError:
            break
        require(_plain_directory(info))
        try:
            (directory / ".shared").lstat()
        except FileNotFoundError:
            yield directory, info
        else:
            raise ValueError("Shared runs are advisory only")


def _check_missing_windows_leaf(path, destination):
    if destination is None or path.parent not in destination.parents:
        return
    # A new NTFS entry can acquire an absent 8.3 name. For simple ASCII names
    # the initial letter survives shortening, even when the numeric tail changes.
    # Do not predict a suffix, remove punctuation or attempt OEM transliteration.
    child = destination.relative_to(path.parent).parts[0]
    if (not re.fullmatch("[A-Za-z][A-Za-z0-9]*", child)
            or not re.fullmatch("[A-Za-z][A-Za-z0-9~]*", path.name)
            or child[0].lower() == path.name[0].lower()):
        raise ValueError("Cannot exclude a reserved Windows short name on the restore path")


def _check_policy_leaf(path, parents, identities, destination=None):
    # Only inspect a single entry in an already checked local directory.
    if str(path.parent) not in parents:
        raise ValueError("Cannot exclude a shared run alias outside the checked local directories")
    parent, expected = parents[str(path.parent)]
    if os.name == "nt":
        run_archive.check_windows_path(parent)
        require(os.path.samestat(expected, parent.lstat()))
        try:
            info = (parent / path.name).lstat()
        except FileNotFoundError:
            _check_missing_windows_leaf(path, destination)
            return
    else:
        directory = getattr(os, "O_DIRECTORY", None)
        nofollow = getattr(os, "O_NOFOLLOW", None)
        if not directory or not nofollow:
            raise ValueError("Cannot check the local policy directory without following links")
        fd = os.open(parent, os.O_RDONLY | directory | nofollow)
        try:
            require(os.path.samestat(expected, os.fstat(fd)))
            try:
                info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                return
        finally:
            os.close(fd)
    if (not _plain_directory(info) or not info.st_ino
            or (info.st_dev, info.st_ino) in identities):
        raise ValueError("Ambiguous shared run alias")


def require_local(state, run, entries=(), *, destination=None):
    """Check local archive or restore paths without consulting policy destinations."""
    if any(path.parent == run and path.name.casefold() == ".shared" for path in entries):
        raise ValueError("Shared runs are advisory only")
    targets = (run,) if destination is None else (run, destination)
    checked = {path: info for target in targets for path, info in _local_chain(target)}
    try:
        (state / "inventory.json").lstat()
    except FileNotFoundError:
        return

    # Only direct siblings and children of the local state parent are in scope.
    # The state parent must itself be on a checked source or destination chain.
    allowed = {target.parent for target in targets} | {state.parent}
    parents = {str(path): (path, info) for path, info in checked.items()
               if path in allowed and path.name and info.st_ino}
    identities = {(info.st_dev, info.st_ino) for info in checked.values()}
    names = {_name_key(part) for target in targets for part in target.parts[1:]}
    for policy in policies(state).values():
        if policy.keys() - {"runs"}:
            for value in policy["runs"].values():
                path = Path(value)
                if not path.name or _name_key(path.name) in names:
                    raise ValueError("Configured shared runs are advisory only")
                _check_policy_leaf(path, parents, identities, destination)


def export(opts, state, protected_paths):
    require(getattr(opts, "directory", None) is None)
    project = opts.project
    require(alias_ok(project))
    policy = policies(state).get(project)
    require(policy is not None)
    host = recovery.host_id(state, create=True)
    now = int(time.time())
    pins = protected_paths(opts)
    rows = []
    scanned = {}
    for alias, value in policy["runs"].items():
        run = Path(value)
        run_archive.check_windows_path(run)
        require(run.resolve(strict=True) == run)
        if run.parent not in scanned:
            scanned[run.parent] = run_archive.inspect_runs(run.parent, pins)
        entries = scanned[run.parent].get(run)
        if entries and (policy.keys() - {"runs"} or run / ".shared" in entries) and not marked(run, entries):
            entries = None
        rows.append(aggregate(alias, entries if entries and run_archive.idle(run) else {}))
    data = snapshot(rows, host, project, now)
    return validate(data, int(time.time()))


def coordinate(opts, state, protected_paths):
    """Local operator handoff only. Never execute, import plans or adopt remote paths."""
    from argparse import Namespace

    check_directory(opts.directory)
    require(alias_ok(opts.project))
    policy = policies(state).get(opts.project, {})
    peers = policy.get("participants")
    require(isinstance(peers, list) and 2 <= len(peers) <= 256 and all(map(host_ok, peers)))
    local = recovery.host_id(state)
    require(len(set(peers)) == len(peers) and local in peers)
    remote = {r["host"]: r for r in reports(opts.directory, opts.project) if r["host"] != local}
    require(remote.keys() <= set(peers))
    current = export(Namespace(project=opts.project), state, protected_paths)
    require(current["host"] == local and policies(state)[opts.project] == policy)
    snapshots = {**remote, local: current}
    indexed = {host: {r["alias"]: r for r in validate(data, int(time.time()))["runs"]}
               for host, data in snapshots.items()}
    missing = sorted(set(peers) - indexed.keys())
    rows = []
    for alias in sorted(set().union(*(set(entries) for entries in indexed.values()))):
        held = sorted(host for host in peers if indexed.get(host, {}).get(alias, {}).get("hold", True))
        different = len({(e[alias]["count"], e[alias]["bytes"]) for e in indexed.values() if alias in e}) > 1
        rows.append({"alias": alias, "held_or_missing": held, "different_totals": different,
                     "next": "hold" if held or different else "review_locally"})
    return {**NOTICE, "project": opts.project, "local": local, "missing": missing, "runs": rows}


def command(opts, state, protected_paths):
    try:
        if opts.action == "coordinate":
            result = coordinate(opts, state, protected_paths)
        elif opts.action == "export":
            result = export(opts, state, protected_paths)
        else:
            require(opts.action == "list")
            check_directory(opts.directory)
            result = {**NOTICE, "reports": reports(opts.directory)}
        print(WARNING, file=sys.stderr)
        print(json.dumps(result, indent=2))
        if opts.action == "coordinate" and any(row["next"] == "hold" for row in result["runs"]):
            return 2
        return 0
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        print("Inventory unavailable. Check local configuration and report validity.", file=sys.stderr)
        return 1
