"""Selective review of disposable Orbit graph files. Never edit a revision database."""

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path

import queue_batch
import run_archive

if sys.platform.startswith("linux"):
    import fcntl

GRAPH = re.compile(r"graph\.[A-Za-z0-9_+-]+\.(bin|blocks)")
BLOCK = re.compile(r"[a-f0-9]{32}\.bin")
ID = re.compile(r"[0-9]{1,20}")
TTL = 900


def manifest_rows(path):
    try:
        result = run_archive.run_tool(
            ["orbit", "workspace", "list", "--db", str(path), "-F", "ndjson"],
            timeout=60,
            check=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Orbit could not read this manifest") from exc
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def identity(s):
    return (s.st_dev, s.st_ino, s.st_uid, s.st_mode)


def stamp(s):
    return (*identity(s), s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def normal(path, owner, directory=False):
    s = path.lstat()
    valid = (
        stat.S_ISDIR(s.st_mode)
        if directory
        else stat.S_ISREG(s.st_mode) and s.st_nlink == 1
    )
    if not valid or s.st_uid != owner or path.resolve(strict=True) != path:
        raise ValueError("unsafe owner, link or file type")
    return s


def checkout(repo, root):
    """Only ENOENT below a verified, explicit parent proves absence."""
    physical = root.resolve(strict=True)
    parent = physical
    proof = [str(physical), identity(physical.stat()), identity(root.lstat())]
    for part in repo.relative_to(root).parts:
        parent /= part
        try:
            s = parent.lstat()
        except FileNotFoundError:
            return proof
        if not stat.S_ISDIR(s.st_mode) or os.path.ismount(parent):
            raise ValueError("checkout path crosses a link, file or mount")
        proof.append(identity(s))
    raise ValueError("checkout still present")


def inventory(cache, owner):
    root = normal(cache, owner, directory=True)
    if os.path.ismount(cache):
        raise ValueError("mounted cache")
    files = {".": stamp(root)}
    total = root.st_blocks * 512
    for item in cache.iterdir():
        if item.name in {"refresh-queued", "refreshing", ".keep", ".active"}:
            raise ValueError(item.name)
        match = GRAPH.fullmatch(item.name)
        if not match:
            raise ValueError("unexpected cache content")
        folder = match[1] == "blocks"
        s = normal(item, owner, folder)
        if s.st_dev != root.st_dev or os.path.ismount(item):
            raise ValueError("nested mount")
        files[item.name] = stamp(s)
        total += s.st_blocks * 512
        if folder:
            for child in item.iterdir():
                if not BLOCK.fullmatch(child.name):
                    raise ValueError("unexpected block content")
                s = normal(child, owner)
                if s.st_dev != root.st_dev:
                    raise ValueError("mounted block")
                files[str(child.relative_to(cache))] = stamp(s)
                total += s.st_blocks * 512
    if not any(name.endswith(".bin") for name in files):
        raise ValueError("empty graph")
    return files, total


def busy_paths(owner, var):
    # Linux can deny /proc/PID/fd briefly as a process exits. Never skip
    # an unreadable process or accept a partial scan.
    for delay in (0.05, 0.15):
        try:
            return _scan_busy_paths(owner, var)
        except PermissionError:
            time.sleep(delay)
    return _scan_busy_paths(owner, var)


def _scan_busy_paths(owner, var):
    """One proc pass covers handles, mapped files, working directories and other readers."""
    busy = set()
    prefix = str(var) + "/"
    for proc in process_directories():
        try:
            if os.geteuid() and proc.stat().st_uid != owner:
                continue
            paths = []
            for link in [
                proc / "cwd",
                proc / "root",
                proc / "exe",
                *(proc / "fd").iterdir(),
            ]:
                try:
                    paths.append(os.readlink(link))
                except FileNotFoundError:
                    continue
            paths.extend(
                line.split(None, 5)[-1]
                for line in (proc / "maps").read_text(errors="replace").splitlines()
            )
            for path in paths:
                if path.startswith(prefix):
                    name = path[len(prefix) :].split("/", 1)[0]
                    if not (proc.name == str(os.getpid()) and name.endswith(".lock")):
                        busy.add(name.split(".", 1)[0])
        except (ProcessLookupError, FileNotFoundError):
            continue
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = line.split()
        for field in fields[3:5]:
            target = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), field)
            if target.startswith(prefix):
                busy.add(target[len(prefix) :].split("/", 1)[0])
    return busy


def process_directories():
    return Path("/proc").glob("[0-9]*")


def groups(base, rows, roots, exclusions, selected):
    revisions = base / "local/revisions"
    records = defaultdict(list)
    failed = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("repo_path"), str):
            raise TypeError("unsupported Orbit manifest")
        repo = Path(row["repo_path"])
        db = Path(row.get("database_path") or "")
        number = db.parent.name
        if not ID.fullmatch(number):
            failed.add(repo)
            continue
        records[number].append((repo, db, row))
    for number, entries in records.items():
        if selected and number not in selected:
            continue
        repos = {r for r, _, _ in entries}
        if any(x in str(p).casefold() for p in repos for x in exclusions):
            continue
        if len(repos) != 1:
            continue
        (repo,) = repos
        root = next((p for p in roots if p in repo.parents), None)
        if root is None or ".." in repo.parts or not repo.is_absolute():
            continue
        if any(
            x in str(root.resolve() / repo.relative_to(root)).casefold()
            for x in exclusions
        ):
            continue
        mapped = repo not in failed and all(
            row.get("status") == "indexed"
            and db.parent.parent == revisions
            and re.fullmatch(
                "[a-f0-9]{40}(?:[a-f0-9]{24})?", row.get("commit_sha") or ""
            )
            and db.name == row["commit_sha"] + ".duckdb"
            for _, db, row in entries
        )
        yield number, repo, root, entries, mapped


def review(opts, stack):
    home = opts.home.absolute()
    if home.resolve(strict=True) != home or home == Path("/"):
        raise ValueError("use the canonical account home")
    owner = home.stat().st_uid
    if os.geteuid() not in {owner, 0}:
        raise ValueError("account not accessible")
    base = home / ".gitlab/orbit"
    var = base / "var"
    manifest = base / "local/manifest.duckdb"
    normal(base, owner, True)
    normal(var, owner, True)
    normal(manifest, owner)
    roots = sorted({p.absolute() for p in opts.root}, key=lambda p: -len(p.parts))
    for root in roots:
        if not root.is_dir() or root.resolve() == Path("/") or ".." in root.parts:
            raise ValueError("provide a specific existing checkout parent")
    if any(not ID.fullmatch(x) for x in opts.only):
        raise ValueError("expected a numeric graph ID")
    exclusions = [x.casefold() for x in opts.exclude]
    version = stamp(manifest.stat())
    rows = manifest_rows(manifest)
    if version != stamp(manifest.stat()):
        raise ValueError("Orbit manifest changed during discovery")
    busy = busy_paths(owner, var)
    eligible, held, plans = [], [], {}
    for number, repo, root, entries, mapped in groups(
        base, rows, roots, exclusions, opts.only
    ):
        cache = var / number
        lock = var / (number + ".lock")
        row = {
            "id": number,
            "checkout": str(repo),
            "cache": str(cache),
            "revisions": len(entries),
        }
        try:
            if not mapped:
                raise ValueError("incomplete index mapping")
            missing = checkout(repo, root)
            if number in busy:
                raise ValueError("open handle, mapped file or mount")
            for _, db, _ in entries:
                normal(db, owner)
            lock_stat = normal(lock, owner)
            with ExitStack() as graph:
                handle = graph.enter_context(
                    os.fdopen(os.open(lock, os.O_RDONLY | os.O_NOFOLLOW), "rb")
                )
                if stamp(os.fstat(handle.fileno())) != stamp(lock_stat):
                    raise ValueError("lock changed")
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                files, allocated = inventory(cache, owner)
                # Only an apply needs the locks and file lists across graphs.
                if opts.apply is not None:
                    stack.enter_context(graph.pop_all())
                    plans[number] = (repo, root, missing, files, stamp(lock_stat))
            if checkout(repo, root) != missing:
                raise ValueError("Checkout identity changed during graph review")
            evidence = [
                missing,
                stamp(lock_stat),
                sorted(digest(r) for _, _, r in entries),
                files,
            ]
            row.update(allocated_bytes=allocated, evidence=digest(evidence))
            eligible.append(row)
        except (OSError, ValueError) as exc:
            row["reason"] = exc.strerror if isinstance(exc, OSError) else str(exc)
            held.append(row)
    if eligible and opts.apply is None:
        try:
            busy = busy_paths(owner, var)
        except (OSError, ValueError):
            busy = {row["id"] for row in eligible}
        available_graphs = []
        for row in eligible:
            if row["id"] in busy:
                held.append({"id": row["id"], "checkout": row["checkout"], "cache": row["cache"],
                             "reason": "Activity changed or visibility was lost during review"})
            else:
                available_graphs.append(row)
        eligible = available_graphs
    eligible.sort(key=lambda r: (-r["allocated_bytes"], r["id"]))
    if version != stamp(manifest.stat()):
        raise ValueError("Orbit manifest changed during review")
    return (
        {
            "eligible": eligible,
            "held": held,
            "allocated_bytes": sum(r["allocated_bytes"] for r in eligible),
        },
        plans,
        version,
    )


def remove_graph(var_fd, number, plan):
    """Unlink only reviewed names relative to pinned directory descriptors."""
    repo, root, proof, files, lock = plan
    if checkout(repo, root) != proof:
        raise ValueError("checkout parent changed")
    if stamp(os.stat(number + ".lock", dir_fd=var_fd, follow_symlinks=False)) != lock:
        raise ValueError("graph lock changed")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        directories = {}
        for name, expected in files.items():
            if not stat.S_ISDIR(expected[3]):
                continue
            fd = os.open(
                number if name == "." else name,
                flags,
                dir_fd=directories.get(".", var_fd),
            )
            stack.callback(os.close, fd)
            if stamp(os.fstat(fd)) != expected:
                raise ValueError("graph directory changed")
            directories[name] = fd
        for name, expected in files.items():
            if name in directories:
                continue
            path = Path(name)
            fd = directories[str(path.parent)]
            if stamp(os.stat(path.name, dir_fd=fd, follow_symlinks=False)) != expected:
                raise ValueError("graph file changed")
            os.unlink(path.name, dir_fd=fd)
        for name, fd in reversed(list(directories.items())):
            parent, item = (var_fd, number) if name == "." else (directories["."], name)
            if not os.path.samestat(
                os.stat(item, dir_fd=parent, follow_symlinks=False), os.fstat(fd)
            ):
                raise ValueError("graph moved during cleanup")
            os.rmdir(item, dir_fd=parent)


def available(path):
    info = os.statvfs(path)
    return info.f_bavail * info.f_frsize


def command(opts, state=None):
    import build_retention

    if state is None:
        from agent_cleanup import STATE_DIR as state
    if not sys.platform.startswith("linux"):
        raise ValueError("Orbit review requires Linux process and mount checks")
    now = int(time.time())
    issued = int(opts.apply.split(".", 1)[0]) if opts.apply is not None else now
    if not 0 <= now - issued <= TTL:
        raise ValueError("expired Orbit preview")
    with ExitStack() as stack:
        result, plans, version = review(opts, stack)
        retention = build_retention.Snapshot(state)
        build_proofs = {}
        eligible = []
        for row in result["eligible"]:
            proof = retention.inspect(row["cache"])
            if proof and proof["decision"] == "protect":
                result["held"].append(dict(
                    row, reason="Build retention protects this cache or an enrolled build below it"
                ))
                plans.pop(row["id"], None)
            else:
                eligible.append(row if proof is None else dict(row, build_retention=proof))
                build_proofs[row["id"]] = proof
        result["eligible"] = eligible
        result["allocated_bytes"] = sum(row["allocated_bytes"] for row in eligible)
        scope = [
            queue_batch.host(),
            issued,
            list(map(str, opts.root)),
            opts.exclude,
            opts.only,
        ]
        approval = (
            f"{issued}." + digest([scope, result["eligible"]])
            if result["eligible"]
            else None
        )
        result.update(
            kind="orbit",
            version=1,
            scanned_at=now,
            approval=approval,
            removed=[],
            free_change_bytes=0,
        )
        if opts.apply is not None:
            if not plans or approval != opts.apply:
                raise ValueError(
                    "Orbit selection changed or not approved, preview again"
                )
            var = opts.home.absolute() / ".gitlab/orbit/var"
            fd = os.open(var, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            owner = os.fstat(fd).st_uid
            manifest = var.parent / "local/manifest.duckdb"
            # Check the entire batch under the locks before the first unlink.
            for number, (repo, root, proof, files, lock) in plans.items():
                if (
                    checkout(repo, root) != proof
                    or inventory(var / number, owner)[0] != files
                    or stamp(normal(var / (number + ".lock"), owner)) != lock
                ):
                    raise ValueError("Orbit graph changed during approval")
            if busy_paths(owner, var).intersection(plans):
                raise ValueError("graph now in use")
            if not 0 <= int(time.time()) - issued <= TTL:
                raise ValueError("expired Orbit preview")
            before = available(var)
            for number, plan in plans.items():
                try:
                    if version != stamp(manifest.stat()):
                        raise ValueError("Orbit manifest changed")
                    build_retention.require(state, var / number, build_proofs[number])
                    remove_graph(fd, number, plan)
                except (OSError, ValueError) as exc:
                    raise ValueError(
                        f"Stopped during graph {number}, inspect it before retrying. "
                        f"Previously removed IDs {result['removed']}. {exc}"
                    ) from exc
                result["removed"].append(number)
            result.update(approval=None, free_change_bytes=available(var) - before)
    if opts.apply is None:
        import queue_worker

        checked = {row["checkout"] for row in result["eligible"]}
        result["worker_correlation"] = queue_worker.correlate(
            [*result["eligible"], *result["held"]], (), (),
            lambda path: [] if path in checked else None,
        )
    if opts.json:
        print(json.dumps(result, sort_keys=True))
    else:
        for row in result["eligible"]:
            print(
                row["id"],
                row["allocated_bytes"],
                json.dumps(row["checkout"]),
                json.dumps(row["cache"]),
            )
        for row in result["held"]:
            print(
                "held",
                row["id"],
                json.dumps(row["reason"]),
                json.dumps(row["checkout"]),
            )
        print("Allocated bytes", result["allocated_bytes"])
        if result.get("worker_correlation"):
            print("Worker correlation held pending a trusted record of exact checkout retirement.")
        if result["approval"]:
            print(
                "Preview valid for 15 minutes. After approval repeat with --apply",
                result["approval"],
            )
        if result["removed"]:
            print("Removed", *result["removed"])
            print("Observed free byte change", result["free_change_bytes"])
    return 0
