"""Private plan identity, concurrent target claims and read-only recovery history."""
import datetime as dt
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

import run_archive

PRODUCT = "agent-custodian"
SCHEMA = 1
IDENTIFIER = re.compile("[0-9a-f]{32}")
FIELDS = ("id", "at", "kind", "state", "agent", "project", "path", "destination", "plan_id", "host_id", "queue_profile")
STATES = ("preparing", "verified", "quarantined", "restored", "purged", "needs-review", "archived", "indexed")


def _directory(path, *, create=False):
    if create:
        if not path.parent.exists():
            _directory(path.parent, create=True)
        run_archive.check_windows_path(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)
    run_archive.check_windows_path(path)
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise ValueError(f"Expected local state directory at {path}")


def _regular(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"Unsafe metadata file at {path}")
    run_archive.check_windows_path(path)
    return path


def host_id(state, *, create=False):
    """Publish a complete random ID once, even on simultaneous first scans."""
    _directory(state, create=create)
    path = state / "host-id"
    if create and not path.exists():
        with tempfile.TemporaryDirectory(dir=state) as tmp:
            staged = Path(tmp) / "id"
            staged.write_text(uuid.uuid4().hex, encoding="ascii")
            try:
                os.link(staged, path)
            except FileExistsError:
                pass
    value = _regular(path).read_text(encoding="ascii")
    if not IDENTIFIER.fullmatch(value):
        raise ValueError("Invalid local installation ID")
    return value


@contextmanager
def claim(state, targets, *, operation=""):
    """Serialize registration only. An interrupted claim stays visible for manual review."""
    folder = state / "claims"
    _directory(folder, create=True)
    paths = {Path(p).resolve() for p in targets}
    prefix = f"{operation}-" if operation else ""
    marker = folder / (prefix + uuid.uuid4().hex + ".json")
    gate = folder / "registering"
    try:
        gate.mkdir()
    except FileExistsError as exc:
        raise RuntimeError("Another claim is being registered. Check history --claims.") from exc
    try:
        for other in folder.iterdir():
            if other == gate:
                continue
            try:
                names = json.loads(_regular(other).read_bytes())
            except FileNotFoundError:
                continue  # The owner finished while we were listing claims.
            if not isinstance(names, list) or not all(isinstance(n, str) and Path(n).is_absolute() for n in names):
                raise ValueError("Invalid claim. Check history --claims.")
            for parent in map(Path, names):
                if any(parent == p or parent in p.parents or p in parent.parents for p in paths):
                    raise RuntimeError("Overlapping cleanup claim. Check history --claims.")
        with marker.open("x", encoding="ascii") as stream:
            json.dump(sorted(map(str, paths)), stream)
    finally:
        gate.rmdir()
    try:
        yield
    finally:
        marker.unlink()


def _summary(record, key, *, audit=False):
    if (not isinstance(record, dict) or record.get("product") != PRODUCT or record.get("schema") != SCHEMA
            or record.get("id") != key or not IDENTIFIER.fullmatch(key)
            or any(not isinstance(record.get(k), str) or not record[k] for k in ("kind", "at", "state"))
            or any(k in record and not isinstance(record[k], str) for k in FIELDS)):
        raise ValueError("Invalid recovery record")
    if "queue_profile" in record and (
        record["kind"] != "artifacts" or not re.fullmatch("[0-9a-f]{24}", record["queue_profile"])
    ):
        raise ValueError("Invalid dependency recovery profile")
    dt.datetime.fromisoformat(record["at"])
    if not audit and (record["state"] not in STATES or not IDENTIFIER.fullmatch(record.get("host_id", ""))
                      or not re.fullmatch("[0-9a-f]{24}", record.get("plan_id", ""))):
        raise ValueError("Invalid recovery metadata")
    return {k: record[k] for k in FIELDS if k in record}


def write_record(root: Path, record: dict) -> None:
    """Publish one versioned manifest. Partial writes cannot replace the prior version."""
    key = record.get("id")
    if not isinstance(key, str) or not IDENTIFIER.fullmatch(key):
        raise ValueError("Invalid recovery ID")
    data = {"product": PRODUCT, "schema": SCHEMA, **record}
    _summary(data, key)
    _directory(root, create=True)
    folder = root / key
    _directory(folder, create=True)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        staged = Path(tmp) / "record"
        with staged.open("x", encoding="ascii") as stream:
            json.dump(data, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, folder / "manifest.json")
        _sync(folder)


def _sync(directory):
    if os.name == "posix":
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _plain_metadata(path, info):
    """Only accept metadata we can reproduce with ordinary local file operations."""
    if os.name == "nt":
        if (info.st_file_attributes & ~(stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_ARCHIVE
                                      | stat.FILE_ATTRIBUTE_NORMAL) or not run_archive.plain_streams(path)):
            return False
        import ctypes

        # Only inherited permissions. Reject protected DACLs and explicit rules.
        api = ctypes.WinDLL("advapi32", use_last_error=True)
        acl, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
        if api.GetNamedSecurityInfoW(str(path), 1, 4, None, None, ctypes.byref(acl), None, ctypes.byref(descriptor)):
            return False
        try:
            control, revision = ctypes.c_ushort(), ctypes.c_ulong()
            if (not acl.value or not api.GetSecurityDescriptorControl(
                    descriptor, ctypes.byref(control), ctypes.byref(revision)) or control.value & 0x1000):
                return False
            ace = ctypes.c_void_p()
            count = ctypes.c_ushort.from_address(acl.value + 4).value
            if not count or not all(api.GetAce(acl, i, ctypes.byref(ace)) and
                                    ctypes.c_ubyte.from_address(ace.value + 1).value & 0x10 for i in range(count)):
                return False
            length = ctypes.c_ushort.from_address(acl.value + 2).value
            return hashlib.sha256(ctypes.string_at(acl, length)).hexdigest()
        finally:
            run_archive.kernel.LocalFree(descriptor)
    if (info.st_uid != os.geteuid() or info.st_gid != os.getegid() or info.st_mode & 0o7000
            or getattr(info, "st_flags", 0)):
        return False
    if sys.platform == "darwin":
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        name = os.fsencode(path)
        if libc.listxattr(name, None, 0, 1) != 0:
            return False
        libc.acl_get_file.restype = ctypes.c_void_p
        acl = libc.acl_get_file(name, 0x100)  # ACL_TYPE_EXTENDED
        if not acl:
            return ctypes.get_errno() == errno.ENOENT
        try:
            entry = ctypes.c_void_p()
            return libc.acl_get_entry(ctypes.c_void_p(acl), 0, ctypes.byref(entry)) == -1 and ctypes.get_errno() == errno.ENOENT
        finally:
            libc.acl_free(ctypes.c_void_p(acl))
    return not os.listxattr(path, follow_symlinks=False)


def _parents(path):
    if not path.is_absolute() or any(p.casefold() in {"..", ".git"} for p in path.parts) or (os.name == "nt" and (
            path.drive.startswith("\\\\") or any(":" in p or p.endswith((" ", ".")) for p in path.parts[1:]))):
        raise ValueError("Use a local absolute path without traversal or named streams")
    run_archive.check_windows_path(path.parent)
    if path.parent.resolve(strict=True) != path.parent:
        raise ValueError("Refusing linked parent")


def database_kind(name):
    base, _, suffix = name.lower().rpartition("-")
    if suffix not in ("wal", "shm", "journal"):
        base, suffix = name.lower(), ""
    if base.endswith((".db", ".sqlite", ".sqlite3", ".vscdb")):
        return {"": "database", "wal": "wal"}.get(suffix, "sidecar")
    return None


def _sensitive(name):
    name = name.casefold()
    return (database_kind(name) or name in {
        ".git", ".keep", ".shared", ".active", ".archive-ready", ".ssh", ".aws", ".env", "credentials",
        "credentials.json", "auth.json", "chatsessions", "sessions",
    } or name.startswith(".env.") or name.endswith((".app", ".photoslibrary", ".pem", ".key")))


def inventory(path, *, permissions=None, worktree=False, run=False):
    """Return portable file evidence and local identities for guarded removal."""
    _parents(path)
    files, stamps = {}, {}
    stack = [path]
    while stack:
        current = stack.pop()
        info = current.lstat()
        directory = stat.S_ISDIR(info.st_mode)
        marker = run and current == path / ".archive-ready" and not directory and info.st_size == 0
        if (len(files) >= 200_000 or (not marker and _sensitive(current.name))
                or not (directory or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1))
                or not (metadata := _plain_metadata(current, info))):
            raise ValueError(f"Unsafe file, link, repository, metadata or inventory limit at {current}")
        rel = current.relative_to(path).as_posix()
        if permissions is not None and os.name == "nt":
            permissions[rel] = metadata
        files[rel] = {"mode": info.st_mode, "mtime_ns": info.st_mtime_ns,
                      "size": 0 if directory else info.st_size,
                      "sha256": None if directory else run_archive.digest(current)}
        stamps[current] = run_archive.stamp(info)
        if directory:
            children = list(current.iterdir())
            if worktree and current == path:
                _regular(path / ".git")
                children.remove(path / ".git")
            if {p.name for p in children} >= {"HEAD", "objects", "refs"} or current.is_mount():
                raise ValueError(f"Repository or mount at {current}")
            stack.extend(children)
    return files, stamps


def _idle(path):
    if path.is_dir() or os.name == "nt":
        idle = run_archive.idle(path)
    else:
        result = run_archive.run_tool(["lsof", "-nP", "-Fn", "--", str(path)])
        idle = result.returncode == 1 and not result.stdout and not result.stderr
    if not idle:
        raise ValueError(f"Busy or inaccessible source at {path}")


def _copy(source, destination, files, *, permissions=None, registration=None):
    """Use only names from the live walk. Create every destination exclusively."""
    _parents(destination)
    directories = {}
    for rel, item in files.items():
        target = destination / rel
        if rel != "." and not os.path.samestat(target.parent.lstat(), directories[target.parent]):
            raise ValueError("Destination parent changed")
        times = (item["mtime_ns"], item["mtime_ns"])
        if stat.S_ISDIR(item["mode"]):
            if rel == "." and registration is not None:
                if not os.path.samestat(registration, target.lstat()) or list(target.iterdir()) != [target / ".git"]:
                    raise ValueError("New worktree is no longer empty")
            elif os.name == "nt":
                target.mkdir()  # Inherit the parent DACL. 0700 creates explicit rules on Python 3.13.
            else:
                target.mkdir(mode=0o700)
            directories[target] = target.lstat()
            if permissions and _plain_metadata(target, directories[target]) != permissions[rel]:
                raise ValueError("Restore directory permissions differ from original")
        else:
            with (source / rel).open("rb") as src, open(
                    target, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as dst:
                if permissions and _plain_metadata(target, target.lstat()) != permissions[rel]:
                    raise ValueError("Restore file permissions differ from original")
                shutil.copyfileobj(src, dst)
                dst.flush()
                if os.name == "posix":
                    os.fchmod(dst.fileno(), stat.S_IMODE(item["mode"]))
                    os.utime(dst.fileno(), ns=times)
                os.fsync(dst.fileno())
            if os.name == "nt":
                run_archive.check_windows_path(target)
                os.utime(target, ns=times)
    for target, created in reversed(directories.items()):
        if not os.path.samestat(target.lstat(), created):
            raise ValueError("Destination directory changed")
        item = files[target.relative_to(destination).as_posix()]
        if os.name == "posix":
            os.chmod(target, stat.S_IMODE(item["mode"]))
        run_archive.check_windows_path(target)
        os.utime(target, ns=(item["mtime_ns"], item["mtime_ns"]), follow_symlinks=os.name == "nt")
        _sync(target)
    _sync(destination.parent)
    if inventory(destination, worktree=registration is not None)[0] != files:
        raise ValueError("Copy verification failed")


FILE_KINDS = {"archive", "backup", "artifacts", "build-output"}


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate metadata key")
    return data


def retention_policy(state):
    path = state / "retention.json"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {}
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
        raise ValueError("Use a private, owner-controlled retention.json")
    policy = json.loads(_regular(path).read_bytes(), object_pairs_hook=_unique)
    if (not isinstance(policy, dict) or policy.keys() - {"days", "by_kind"}
            or not isinstance(policy.get("by_kind", {}), dict)
            or policy.get("by_kind", {}).keys() - FILE_KINDS):
        raise ValueError("Invalid retention.json. Use days and optional by_kind overrides for local files")
    remaining = (dt.date.max - dt.datetime.now(dt.timezone.utc).date()).days
    for days in (policy.get("days", 30), *policy.get("by_kind", {}).values()):
        if type(days) is not int or not 1 <= days <= remaining:
            raise ValueError("Retention days must be positive whole numbers")
    return policy


def _expiry(start, kind, policy):
    days = policy.get("by_kind", {}).get(kind, policy.get("days", 30))
    try:
        return start + dt.timedelta(days=days)
    except OverflowError as exc:
        raise ValueError("Retention exceeds the supported date range") from exc


def _deadline(record, policy):
    if not record.get("expires") or not isinstance(record["expires"], str):
        raise ValueError("Missing expiry")
    start = dt.datetime.fromisoformat(record["at"])
    stored = dt.datetime.fromisoformat(record["expires"])
    days = record.get("retention_days", 30)
    if (not start.tzinfo or not stored.tzinfo or type(days) is not int or days < 1
            or stored != _expiry(start, record["kind"], {"days": days})):
        raise ValueError("Invalid retention dates")
    return max(stored, _expiry(start, record["kind"], policy))


def purge_candidates(records: list, policy: dict, now: int) -> list:
    """Filter metadata. Actual payloads must also pass a complete inspection."""
    return [row for row in records if row.get("kind") in FILE_KINDS
            and row.get("state") in ("quarantined", "restored") and row.get("hold") is False
            and _deadline(row, policy).timestamp() <= now]


def set_hold(root, key, hold):
    if not IDENTIFIER.fullmatch(key):
        raise ValueError("Invalid recovery ID")
    with claim(root.parent, [root / key]):
        record = load_record(root, key)
        if record["kind"] not in FILE_KINDS or record["state"] not in ("quarantined", "restored", "needs-review"):
            raise ValueError("Only local file recovery copies can be held or released")
        if type(record.get("hold")) is not bool:
            raise ValueError("Invalid hold state")
        if record["hold"] != hold:
            record.update(hold=hold, hold_changed=dt.datetime.now(dt.timezone.utc).isoformat())
            write_record(root, record)


def _inspect_purge(root, key, policy, now):
    import build_retention
    from inventory import guard_multica

    record = load_record(root, key)
    guard_multica(root.parent, record["path"], root / key)
    if not purge_candidates([record], policy, now):
        return None
    folder = root / key
    if {p.name for p in folder.iterdir()} != {"manifest.json", "payload"}:
        raise ValueError("Missing or unexpected recovery data")
    retention = build_retention.inspect(root.parent, record["path"], now=now,
                                        origin_time=dt.datetime.fromisoformat(record["at"]).timestamp())
    if retention and retention["decision"] == "protect":
        raise ValueError("Protected original build")
    payload = folder / "payload"
    files, stamps = inventory(payload)
    if files != record["files"]:
        raise ValueError("Changed recovery copy")
    _idle(payload)
    # Bind the complete manifest, payload identities and current policy to this review.
    evidence = [record, policy, sorted((str(p), stamp) for p, stamp in stamps.items())]
    if retention is not None:
        evidence.append(retention)
    item = {"record": key, "kind": record["kind"], "path": record["path"],
            "class": "NEEDS-DECISION", "size": sum(f["size"] for f in files.values()),
            "expires": _deadline(record, policy).isoformat(),
            "fingerprint": hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()}
    return item, record, stamps, retention


def preview_purge(root, now, protected):
    policy = retention_policy(root.parent)
    items, skipped = [], []
    if root.exists():
        _directory(root)
        for folder in sorted(root.iterdir()):
            if not IDENTIFIER.fullmatch(folder.name):
                continue
            try:
                inspected = _inspect_purge(root, folder.name, policy, now)
                if inspected and (protected(folder / "payload") or protected(Path(inspected[1]["path"]))):
                    skipped.append(folder.name)
                elif inspected:
                    items.append(dict(inspected[0], id=len(items) + 1))
            except (OSError, ValueError, RecursionError, TypeError, KeyError, OverflowError):
                skipped.append(folder.name)
    return items, skipped


def purge(root, items, plan, recheck, *, protected_original=None):
    import build_retention
    from inventory import guard_multica

    def check_current(record, policy, retention):
        key = record["id"]
        recheck(root / key / "payload")
        if (retention_policy(root.parent) != policy or load_record(root, key) != record
                or {p.name for p in (root / key).iterdir()} != {"manifest.json", "payload"}):
            raise ValueError("Recovery metadata changed. Preview again.")
        source = Path(record["path"])
        if protected_original and protected_original(source):
            raise ValueError("Protected original recovery path")
        build_retention.require(root.parent, source, retention,
                                origin_time=dt.datetime.fromisoformat(record["at"]).timestamp())

    def validate(item):
        key = item["record"]
        policy = retention_policy(root.parent)
        inspected = _inspect_purge(root, key, policy, time.time())
        if not inspected or dict(inspected[0], id=item["id"]) != item:
            raise ValueError("Purge selection changed. Preview again.")
        check_current(inspected[1], policy, inspected[3])
        return inspected[1], inspected[2], policy, inspected[3]

    keys = [item.get("record") for item in items]
    if (not keys or not all(isinstance(k, str) and IDENTIFIER.fullmatch(k) for k in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError("Invalid purge selection")
    guard_multica(root.parent, root.parent / "claims", *(root / key for key in keys))
    with claim(root.parent, [root / key for key in keys]):
        if len(items) > 1:
            for item in items:
                validate(item)
        for item in items:
            record, stamps, policy, retention = validate(item)
            record["purge_plan"] = plan
            _publish(root, record, "needs-review")
            folder = root / record["id"]
            payload = folder / "payload"
            if inventory(payload) != (record["files"], stamps):
                raise ValueError("Recovery copy changed before purge")
            _idle(payload)
            check_current(record, policy, retention)
            guard_multica(root.parent, record["path"], folder)
            run_archive.remove_verified(stamps, state=root.parent)
            _sync(folder)
            if os.path.lexists(payload):
                raise ValueError("Unexpected payload after purge. Inspect history.")
            record["purged_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            _publish(root, record, "purged")
            print(f"Purged #{item['id']} {record['id']} ({item['size']} logical bytes)")


def gitdir_target(dotgit: Path):
    """For a linked worktree's .git file: the admin dir it points to."""
    try:
        text = dotgit.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    target = Path(text[7:].strip())
    return target if target.is_absolute() else (dotgit.parent / target)


def linked_checkout(path, repo):
    """Verify both Git pointers without executing commands in a session-supplied directory."""
    dotgit = path / ".git"
    if not dotgit.is_file() or dotgit.is_symlink() or repo == path:
        return None
    admin = gitdir_target(dotgit)
    if (not admin or admin.is_symlink() or not admin.parent.samefile(repo / ".git/worktrees")
            or any(not (admin / f).is_file() or (admin / f).is_symlink() for f in ("gitdir", "commondir", "HEAD"))):
        return None
    backlink = (admin / "gitdir").read_text(encoding="utf-8").strip()
    common = (admin / "commondir").read_text(encoding="utf-8").strip()
    if not (admin / backlink).samefile(dotgit) or not (admin / common).samefile(repo / ".git"):
        return None
    head = (admin / "HEAD").read_text(encoding="utf-8").strip()
    branch = head.removeprefix("ref: refs/heads/")
    if branch == head and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
        return None
    # Use Git's spelling on case-insensitive or Unicode-normalizing volumes.
    return (admin / backlink).resolve().parent, admin.resolve().parents[2], branch if branch != head else ""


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


def git_busy(gitdir):
    admins = [gitdir]
    if (gitdir / "worktrees").exists():
        admins.extend((gitdir / "worktrees").iterdir())
    for admin in admins:
        if admin.is_symlink() or any(p.name in OPERATIONS or p.name.endswith(".lock") for p in admin.iterdir()):
            return True
    return any((gitdir / "refs").rglob("*.lock")) or (gitdir / "info/grafts").exists()


def _git(repo, *args):
    """Use Git's own registration and index machinery. Disable hooks during recovery."""
    if any(name in os.environ for name in (
            "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG",
            "GIT_REPLACE_REF_BASE", "GIT_GRAFT_FILE", "GIT_SHALLOW_FILE", "GIT_QUARANTINE_PATH",
    )) or os.getenv("GIT_CONFIG_COUNT", "0") != "0":
        raise ValueError("Refusing Git environment overrides")
    try:
        result = run_archive.run_tool(["git", "-C", str(repo), "--no-replace-objects",
                                      "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", *args])
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Git timed out") from exc
    if result.returncode or result.stderr:
        raise ValueError(f"Git could not verify or perform {args[0]}")
    return result.stdout


def _identity(path):
    _directory(path)
    info = path.lstat()
    if not info.st_ino or path.resolve(strict=True) != path:
        raise ValueError("Ambiguous Git directory")
    return [info.st_dev, info.st_ino]


def _repository(repo):
    _parents(repo)
    identity = _identity(repo / ".git")
    if Path(os.fsdecode(_git(repo, "rev-parse", "--show-toplevel").rstrip(b"\n"))) != repo:
        raise ValueError("Repository ownership changed")
    return identity


def _registration(path, repo, branch, head):
    pointer = _regular(path / ".git")
    admin = gitdir_target(pointer)
    if (not admin or admin.parent != repo / ".git/worktrees" or pointer.lstat().st_nlink != 1
            or (os.name == "nt" and not run_archive.plain_streams(pointer))
            or linked_checkout(path, repo) != (path, repo, branch)
            or _git(path, "rev-parse", "--verify", "HEAD").strip() != head.encode()
            or (branch and _git(repo, "show-ref", "--verify", "--hash", "refs/heads/" + branch).strip()
                != head.encode())):
        raise ValueError("Git registration or branch changed")
    identity = _identity(admin)
    allowed = {"HEAD", "commondir", "gitdir", "index", "logs", "refs", "ORIG_HEAD", "COMMIT_EDITMSG"}
    for item in admin.iterdir():
        if item.name not in allowed:
            raise ValueError("Locked, in-progress or unsupported Git worktree")
        if item.name in ("refs", "logs"):
            _directory(item)
            for child in item.iterdir():
                if item.name != "logs" or child.name != "HEAD":
                    raise ValueError("Private worktree refs or logs require manual review")
                _regular(child)
        else:
            _regular(item)
    refs = _git(repo, "worktree", "list", "--porcelain", "-z").split(b"\0")
    if branch and refs.count(b"branch refs/heads/" + branch.encode()) != 1:
        raise ValueError("Branch registration is ambiguous")
    index = _git(path, "ls-files", "--stage", "-v", "-z")
    if any(not line.startswith((b"H 100644 ", b"H 100755 ")) for line in index.split(b"\0") if line):
        raise ValueError("Unsupported Git index, submodule, link or hidden change")
    return {"repo": str(repo), "repo_id": _repository(repo), "admin": str(admin), "admin_id": identity,
            "branch": branch, "head": head, "pointer": run_archive.digest(pointer)}


def worktree_snapshot(entry):
    path, repo = Path(entry["path"]), Path(entry["repo"])
    registration = _registration(path, repo, entry["branch"], entry["head"])
    permissions = {}
    files, stamps = inventory(path, permissions=permissions, worktree=True)
    evidence = json.dumps([registration, files, permissions], sort_keys=True).encode()
    return hashlib.sha256(evidence).hexdigest(), registration, files, stamps, permissions


def _pin(record):
    data = record["git"]
    repo = Path(data["repo"])
    ref = "refs/agent-cleanup/recovery/" + record["id"]
    if (record.get("recovery_ref") != ref or _repository(repo) != data["repo_id"]
            or _git(repo, "for-each-ref", "--format=%(objectname)%(symref)", ref).strip() != data["head"].encode()
            or _git(repo, "cat-file", "-t", ref) != b"commit\n"):
        raise ValueError("Repository or recovery ref changed")
    return repo


def _key(record):
    immutable = {k: record[k] for k in ("nonce", "host_id", "path", "files", "permissions", "plan_id", "kind", "at")}
    if "queue_profile" in record:
        immutable["queue_profile"] = record["queue_profile"]
    if "retention_days" in record:
        immutable.update(retention_days=record["retention_days"], expires=record.get("expires"))
    if record["kind"] == "worktree":
        immutable["git"] = record.get("git")
    if record["kind"] == "run":
        immutable["package"] = record.get("package")
    return hashlib.sha256(json.dumps(immutable, sort_keys=True).encode()).hexdigest()[:32]


def load_record(root, key):
    if not IDENTIFIER.fullmatch(key):
        raise ValueError("Invalid recovery ID")
    folder = root / key
    _parents(folder)
    _directory(folder)
    data = json.loads(_regular(folder / "manifest.json").read_bytes(), object_pairs_hook=_unique)
    _summary(data, key)
    if (data["host_id"] != host_id(root.parent) or not {"nonce", "path", "files", "permissions"} <= data.keys()
            or not isinstance(data["files"], dict) or _key(data) != key):
        raise ValueError("Foreign or changed recovery record")
    return data


def _publish(root, record, state):
    record["state"] = state
    write_record(root, record)


def save_worktree(entry: dict, root: Path, plan: str, *, recheck, dry_run=False, staging=None) -> str:
    if not dry_run and not recheck:
        raise ValueError("Worktree requires a current reviewed plan")
    fingerprint, registration, files, stamps, permissions = worktree_snapshot(entry)
    if entry["fingerprint"] != fingerprint or "paths" in entry:
        raise ValueError("Worktree changed since review")
    return _quarantine(entry, root, plan, recheck, dry_run, (registration, files, stamps, permissions), staging)


def quarantine(entry: dict, root: Path, plan: str, *, recheck=None, dry_run=False, staging=None) -> str:
    if entry["kind"] == "worktree":
        return save_worktree(entry, root, plan, recheck=recheck, dry_run=dry_run, staging=staging)
    return _quarantine(entry, root, plan, recheck, dry_run, staging=staging)


def _quarantine(entry, root, plan, recheck, dry_run, worktree=None, staging=None):
    import build_retention
    from inventory import guard_multica

    guard_multica(root.parent, root, entry.get("repo"), *entry.get("paths", [entry["path"]]))
    policy = None if worktree else retention_policy(root.parent)
    prepared = []
    claims = ExitStack()
    try:
        for source in map(Path, entry.get("paths", [entry["path"]])):
            declared = entry.get("build_retention_by_path", {})
            expected = declared.get(str(source), entry.get("build_retention", build_retention._UNSPECIFIED))
            retention = build_retention.require(root.parent, source, expected)
            if worktree:
                registration, files, stamps, permissions = worktree
            else:
                permissions = {}
                files, stamps = inventory(source, permissions=permissions)
            _idle(source)
            if dry_run:
                continue
            now = dt.datetime.now(dt.timezone.utc)
            record = {
                "host_id": host_id(root.parent), "nonce": uuid.uuid4().hex, "plan_id": plan,
                "at": now.isoformat(), "kind": entry["kind"], "path": str(source), "files": files,
                "permissions": permissions,
                "project": entry.get("repo") or str(source.parent),
                "agent": entry.get("agent") or entry.get("owner") or "",
            }
            if "queue_profile" in entry:
                record["queue_profile"] = entry["queue_profile"]
            if worktree:
                record["git"] = registration
            else:
                expires = _expiry(now, entry["kind"], policy)
                record.update(retention_days=(expires - now).days, expires=expires.isoformat(), hold=False)
            record["id"] = _key(record)
            if worktree:
                record["recovery_ref"] = "refs/agent-cleanup/recovery/" + record["id"]
            folder = root / record["id"]
            _parents(root)
            _directory(root, create=True)
            claims.enter_context(claim(root.parent, [folder]))
            folder.mkdir(mode=0o700)
            _sync(root)
            _sync(root.parent)
            prepared.append((source, record, stamps, retention))
            _publish(root, record, "preparing")
            if worktree:
                head = registration["head"]
                if _repository(Path(registration["repo"])) != registration["repo_id"]:
                    raise ValueError("Repository changed before pinning")
                _git(registration["repo"], "update-ref", "--no-deref", record["recovery_ref"], head, "0" * len(head))
                _pin(record)
            if staging:
                staging(None, record)
            _copy(source, folder / "payload", files)
            if staging:
                staging(sum(f["size"] for f in files.values()))
            _publish(root, record, "verified")
        if dry_run:
            return "would quarantine"
        if recheck and not worktree:
            recheck()
        for source, record, stamps, retention in prepared:
            key = record["id"]
            permissions = {}
            if ((not worktree and retention_policy(root.parent) != policy)
                    or load_record(root, key)["state"] != "verified"
                    or inventory(root / key / "payload")[0] != record["files"]):
                raise ValueError("Recovery copy or policy changed before removal")
            if worktree:
                if recheck()["fingerprint"] != entry["fingerprint"]:
                    raise ValueError("Worktree requires a current reviewed plan")
                repo = _pin(record)
                if _registration(source, repo, registration["branch"], registration["head"]) != registration:
                    raise ValueError("Worktree registration changed")
            _idle(source)
            if (inventory(source, permissions=permissions, worktree=bool(worktree)) != (record["files"], stamps)
                    or permissions != record["permissions"]):
                raise ValueError("Source changed before removal")
            guard_multica(root.parent, source, root, entry.get("repo"))
            if recheck and not worktree:
                recheck(source)
            build_retention.require(root.parent, source, retention)
            if worktree:
                _git(repo, "worktree", "remove", "--", str(source))
                if os.path.lexists(source) or os.path.lexists(registration["admin"]):
                    raise ValueError("Incomplete worktree removal")
            else:
                run_archive.remove_verified(stamps, state=root.parent)
            _sync(source.parent)
            _publish(root, record, "quarantined")
        size = sum(f["size"] for _, record, _, _ in prepared for f in record["files"].values())
        keys = ", ".join(record["id"] for _, record, _, _ in prepared)
        return f"quarantined {keys} ({size} logical bytes, {size} copied, {size} retained)"
    except (OSError, ValueError, RuntimeError):
        for _, record, _, _ in prepared:
            if record["state"] != "quarantined":
                _publish(root, record, "needs-review")
        raise
    finally:
        claims.close()


def _restore_source(record, destination, root):
    key = record["id"]
    record = load_record(root, key)
    if record["kind"] == "run":
        raise ValueError("Use local run recovery")
    if record["state"] not in ("quarantined", "restored", "verified", "needs-review"):
        raise ValueError("Record has no verified recovery copy")
    _parents(destination)
    if (_sensitive(destination.name) or os.path.lexists(destination)
            or root.parent.resolve() in destination.parents):
        raise ValueError("Restore requires a new path outside local state")
    payload = root / key / "payload"
    files, _ = inventory(payload)
    if files != record["files"]:
        raise ValueError("Recovery copy failed verification")
    return record, payload, files


def restore_worktree(record: dict, destination: Path, *, apply: bool, root: Path, detached=False,
                     recheck=None) -> dict:
    record, payload, files = _restore_source(record, destination, root)
    if apply and recheck:
        recheck()
    repo = _pin(record)
    head = record["git"]["head"]
    branch = "" if detached else record["git"]["branch"]
    if detached and destination == Path(record["path"]):
        raise ValueError("Detached recovery requires a different destination")
    fields = _git(repo, "worktree", "list", "--porcelain", "-z").split(b"\0")
    if any(Path(os.fsdecode(f[9:])) == destination for f in fields if f.startswith(b"worktree ")):
        raise ValueError("Destination already registered with Git")
    if branch:
        ref = "refs/heads/" + branch
        if (branch.startswith("-") or b"branch " + ref.encode() in fields
                or _git(repo, "for-each-ref", "--format=%(refname) %(objectname)%(symref)", ref).strip()
                != f"{ref} {head}".encode()):
            raise ValueError("Branch moved, missing or occupied. Use --detached --to NEW_PATH")
    if not apply:
        return record
    record["destination"] = str(destination)
    _publish(root, record, "needs-review")
    destination.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    registration = destination.lstat()
    mode = [] if branch else ["--detach"]
    _git(repo, "worktree", "add", "-q", "--no-checkout", "--no-guess-remote", *mode, "--",
         str(destination), branch or head)
    _registration(destination, repo, branch, head)
    _git(destination, "read-tree", head)
    _copy(payload, destination, files, permissions=record["permissions"], registration=registration)
    _registration(destination, repo, branch, head)
    if _pin(record) != repo or _git(destination, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Restored worktree failed Git verification")
    _publish(root, record, "restored")
    return record


def restore(record: dict, destination: Path, *, apply: bool, root: Path) -> dict:
    record, payload, files = _restore_source(record, destination, root)
    if record["kind"] == "worktree":
        raise ValueError("Git registration required for worktree restoration")
    if apply:
        _copy(payload, destination, files, permissions=record["permissions"])
        record["destination"] = str(destination)
        _publish(root, record, "restored")
    return record


def _run_files(path):
    files, _ = inventory(path, run=True)
    return {rel: {"size": item["size"], "mode": stat.S_IMODE(item["mode"]), "sha256": item["sha256"]}
            for rel, item in files.items()}


def _package(receipt):
    folder = receipt.parent
    if (not receipt.is_absolute() or receipt.name != "receipt.json"
            or folder.resolve(strict=True) != folder):
        raise ValueError("Use an absolute path to a mounted receipt.json without links")
    _directory(folder)
    mount, device, inode = run_archive.volume(folder.parent)
    payload = folder / run_archive.PACKAGE
    for path, limit in ((receipt, run_archive.MAX_RECEIPT), (payload, 2 * run_archive.MAX_BYTES)):
        info = _regular(path).stat()
        if info.st_size > limit or info.st_nlink != 1 or info.st_dev != folder.stat().st_dev:
            raise ValueError("Invalid run package size, device or link")
    with receipt.open("rb") as stream:
        raw = stream.read(run_archive.MAX_RECEIPT + 1)
    if len(raw) > run_archive.MAX_RECEIPT:
        raise ValueError("Oversized receipt")
    data = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(data, dict) or "sha256" not in data:
        raise ValueError("Invalid run receipt")
    package = {"receipt": str(receipt), "receipt_sha256": hashlib.sha256(raw).hexdigest(),
               "mount": [str(mount), device, inode, folder.stat().st_dev, folder.stat().st_ino],
               "sha256": run_archive.digest(payload)}
    if package["sha256"] != data["sha256"]:
        raise ValueError("Archive checksum mismatch")
    return data, package


def _index_run(root, path, files, package, state):
    record = {"kind": "run", "path": str(path), "at": dt.datetime.now(dt.timezone.utc).isoformat(),
              "host_id": host_id(root.parent, create=True), "nonce": uuid.uuid4().hex,
              "plan_id": package["sha256"][:24], "files": files, "permissions": {}, "package": package}
    record["id"] = _key(record)
    _publish(root, record, state)
    _sync(root)
    return load_record(root, record["id"])


def archive_run(state, run, entries, destination, identity, unchanged):
    import build_retention
    from inventory import guard_multica, require_local

    retention = build_retention.require(state, run)
    guard_multica(state, run, destination, state / "recovery")
    require_local(state, run, entries)
    root = state / "recovery"
    with claim(state, [run]):
        files = _run_files(run)
        remote, expected = run_archive.store(run, entries, destination, identity, state=state)
        receipt = remote.with_name("receipt.json")
        data, package = _package(receipt)
        if data != run_archive.receipt_for(run.name, files, expected) or run_archive.volume(destination) != identity:
            raise ValueError("Archive or receipt changed before removal")
        record = _index_run(root, run, files, package, "verified")
        print("VERIFIED", record["id"], remote)

        def published():
            return [run_archive.stamp(_regular(p).lstat()) for p in (remote, receipt)]

        stamps = published()
        if (_run_files(run) != files or _package(receipt)[1] != package
                or load_record(root, record["id"]) != record):
            raise ValueError("Run or archive changed before removal")
        if not unchanged():
            return False
        if published() != stamps or run_archive.volume(destination) != identity:
            raise ValueError("Run or archive changed before removal")
        require_local(state, run, entries)
        guard_multica(state, run, destination)
        build_retention.require(state, run, retention)
        run_archive.remove_verified(entries, state=state)
        _publish(root, record, "archived")
        return True


def import_run(state, opts):
    if opts.apply:
        raise ValueError("Receipt import is preview only. Cross-host restore is disabled")
    receipt = opts.import_receipt
    data, package = _package(receipt)
    legacy = set(data) == {"source", "archive", "sha256"}
    if legacy:
        print("Legacy receipt lacks an inventory. Ignore its paths and verify the digest independently.")
    if opts.sha256 is not None and opts.sha256 != package["sha256"]:
        raise ValueError("Independent SHA-256 mismatch")
    name, files = run_archive.read_package(receipt.with_name(run_archive.PACKAGE))
    if (not legacy and data != run_archive.receipt_for(name, files, package["sha256"])) or _package(receipt)[1] != package:
        raise ValueError("Invalid or changed run receipt")
    print("Run", json.dumps(name), "SHA-256", package["sha256"])
    print("Preview only. Imported evidence cannot authorize restore.")
    return 0


def verify_run(record, staging=None):
    if record["kind"] != "run":
        raise ValueError("Expected an archived run ID")
    package = record["package"]
    receipt = Path(package["receipt"])
    if _package(receipt)[1] != package:
        raise ValueError("Run receipt, package or mount changed")
    payload = receipt.with_name(run_archive.PACKAGE)
    if staging:
        # Extraction must use exactly the bytes checked in preflight, even if a share changes.
        local = staging / run_archive.PACKAGE
        remaining = payload.stat().st_size
        if remaining > 2 * run_archive.MAX_BYTES:
            raise ValueError("Oversized run package")
        with payload.open("rb") as source, local.open("xb") as target:
            while remaining:
                block = source.read(min(remaining, 1024 * 1024))
                if not block:
                    raise ValueError("Incomplete run package")
                target.write(block)
                remaining -= len(block)
        if run_archive.digest(local) != package["sha256"]:
            raise ValueError("Archive changed during restore")
        payload = local
    if run_archive.read_package(payload)[1] != record["files"] or _package(receipt)[1] != package:
        raise ValueError("Run contents changed")
    return payload


def check_run_restore(record, destination, root):
    """Validate before claiming, staging or creating output. Repeat after callbacks."""
    from inventory import require_local

    _parents(destination)
    if os.path.lexists(destination):
        raise ValueError("Choose an unused local directory")
    # Old imports stored only a package basename, even after retry or restore.
    # State alone is mutable. The original path is bound into the record ID.
    current = load_record(root, record["id"])
    source = Path(current["path"])
    if (current != record or current["kind"] != "run" or not source.is_absolute()
            or current["state"] not in ("archived", "verified", "restored", "needs-review")
            or any(name.casefold() == ".shared" for name in current["files"])):
        raise ValueError("Only locally archived, unshared runs can be restored")
    require_local(root.parent, source, destination=destination)


def restore_run(record: dict, destination: Path, *, apply: bool, root: Path, recheck) -> dict:
    check_run_restore(record, destination, root)
    if not apply:
        verify_run(record)
        return record
    with tempfile.TemporaryDirectory() as tmp:
        payload = verify_run(record, Path(tmp))
        recheck()
        # The callback can invalidate preflight. Fail before publishing even a review state.
        check_run_restore(record, destination, root)
        package = record["package"]
        if (_package(Path(package["receipt"]))[1] != package
                or run_archive.digest(payload) != package["sha256"]):
            raise ValueError("Archive evidence changed before restore")
        check_run_restore(record, destination, root)
        record["destination"] = str(destination)
        _publish(root, record, "needs-review")
        check_run_restore(record, destination, root)
        if (run_archive._read_package(payload, destination)[1] != record["files"]
                or _package(Path(record["package"]["receipt"]))[1] != record["package"]):
            raise ValueError("Restored run failed verification")
        _publish(root, record, "restored")
    return record


def iter_records(root: Path):
    """Yield unsorted summaries without inspecting archived payloads."""
    if root.exists():
        _directory(root)
        try:
            policy = retention_policy(root.parent)
        except (OSError, ValueError, RecursionError):
            policy = None
        for folder in root.iterdir():
            if not IDENTIFIER.fullmatch(folder.name):
                continue
            try:
                _directory(folder)
                data = json.loads(_regular(folder / "manifest.json").read_bytes())
                row = _summary(data, folder.name)
                if data["kind"] in FILE_KINDS and type(data.get("hold")) is bool:
                    row.update(hold=data["hold"], expires=_deadline(data, policy).isoformat()
                               if policy is not None else "unknown")
                if row["state"] in ("preparing", "verified"):
                    row["phase"] = row["state"]
                    row["state"] = "needs-review"
                yield row
            except (OSError, ValueError, RecursionError):
                yield {"id": folder.name, "state": "unavailable"}

    log = root.parent / "history.jsonl"
    if not log.exists():
        return
    _directory(root.parent)
    with _regular(log).open("rb") as stream:
        for index, raw in enumerate(stream):
            key = hashlib.sha256(str(index).encode() + b":" + raw).hexdigest()[:32]
            try:
                event = json.loads(raw)
                item = event["item"]
                if not isinstance(item, dict) or not isinstance(event["ok"], bool):
                    raise TypeError
                row = _summary({
                    "product": PRODUCT, "schema": SCHEMA, "id": key, "at": event["at"],
                    "plan_id": event.get("plan_id", ""), "kind": item["kind"],
                    "state": "partial" if event.get("partial") else "applied" if event["ok"] else "not-applied",
                    "agent": item.get("agent") or item.get("owner") or "",
                    "path": item.get("path") or "", "project": item.get("repo") or "",
                }, key, audit=True)
                if row["state"] == "partial" and isinstance(event.get("result"), str):
                    row["result"] = event["result"]
                yield row
            except (KeyError, TypeError, ValueError, RecursionError):
                yield {"id": key, "state": "unavailable"}


def _history_order(row):
    """Compare instants, assuming UTC for legacy timestamps and sorting unavailable rows last."""
    if "at" not in row:
        return False, None
    at = dt.datetime.fromisoformat(row["at"])
    if at.tzinfo is None:
        at = at.replace(tzinfo=dt.timezone.utc)
    return True, at


def find_records(root: Path, filters: dict) -> list:
    """Read summaries only. No lookups in archived payloads, repositories or NAS shares."""
    query = (filters.get("query") or "").casefold()
    rows = []
    for row in iter_records(root):
        if any(filters.get(k) and row.get(k) != filters[k] for k in ("id", "kind")):
            continue
        if filters.get("agent") and filters["agent"].casefold() not in row.get("agent", "").casefold().split():
            continue
        if query and not any(query in str(value).casefold() for value in row.values()):
            continue
        day = row.get("at", "")[:10]
        if filters.get("since") and day < str(filters["since"]):
            continue
        if filters.get("until") and (not day or day > str(filters["until"])):
            continue
        rows.append(row)
    return sorted(rows, key=_history_order, reverse=True)


def history(state, opts):
    if opts.import_receipt:
        if any((opts.claims, opts.json, opts.since, opts.until, opts.kind, opts.agent, opts.query, opts.id)):
            raise ValueError("Import a single receipt without history filters")
        return import_run(state, opts)
    if opts.apply or opts.sha256 is not None:
        raise ValueError("--apply and --sha256 require --import-receipt")
    if opts.claims:
        for field in ("id", "query", "kind", "agent", "since", "until"):
            if getattr(opts, field) is not None:
                raise ValueError(f"--claims cannot be combined with --{field}")
        rows = []
        for parent in (state, state / "queue"):
            folder = parent / "claims"
            if not parent.exists():
                continue
            _directory(parent)
            if not folder.exists():
                continue
            _directory(folder)
            for path in folder.iterdir():
                info = {"id": path.name, "kind": "queue" if parent != state else "cleanup", "claim_file": str(path)}
                try:
                    if path.name == "registering":
                        _directory(path)
                        rows.append(dict(info, state="registering"))
                        continue
                    targets = json.loads(_regular(path).read_bytes())
                    if not isinstance(targets, list) or not all(isinstance(p, str) for p in targets):
                        raise ValueError
                    rows.append(dict(info, state="claimed", path=", ".join(targets)))
                except (OSError, ValueError, RecursionError):
                    rows.append(dict(info, state="unavailable"))
    else:
        if opts.since and opts.until and opts.since > opts.until:
            raise ValueError("--since must not be later than --until")
        rows = find_records(state / "recovery", vars(opts))
    if opts.json:
        print(json.dumps({"items": rows}))
    else:
        for row in rows:
            if "hold" in row:
                row["retention"] = "held" if row["hold"] else f"expires {row['expires']}"
            print("  ".join(json.dumps(row[k])[1:-1] for k in
                             ("at", "id", "kind", "state", "agent", "project", "path", "destination", "retention", "claim_file", "result")
                             if row.get(k)))
        if not rows:
            print("No matching records.")
    return 0
