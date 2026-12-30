"""Independently rebuild a nominated secondary npm tree in private local scratch."""
import base64
import gzip
import hashlib
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

import dependency_evidence as evidence
import inventory
import queue_archive_io as transport
import queue_batch
import queue_core
import queue_disk_policy as disk
import run_archive
import worker_roots
from directory_verify import GIT, GIT_FLAGS, _run, _trusted

NODE, NPM = Path("/usr/bin/node"), Path("/usr/bin/npm")
CONTENT = ("_cacache", "content-v2", "sha512")
MAX_BYTES = 256 << 20
MAX_MEMBERS = 25_000
MAX_PACKAGES = 1024
TIMEOUT = 120
REGISTRY_TARBALL = re.compile(r"https://registry\.npmjs\.org/[@a-zA-Z0-9+._/-]+\.tgz")
DEPENDENCY_SPEC = re.compile(r"[a-zA-Z0-9* .+<>=~^|\-]+")
DIGEST = re.compile(r"[0-9a-f]{64}")


def validate(entries):
    if not isinstance(entries, list) or len(entries) > 256:
        raise ValueError("Expected a bounded list of dependency_rebuilds")
    paths = set()
    for item in entries:
        if (not isinstance(item, dict) or item.keys() != {"path", "cache"}
                or not all(queue_core._path(item[k]) and str(Path(item[k])) == item[k] for k in item)):
            raise ValueError("Expected canonical secondary dependency and offline cache paths")
        path, cache = Path(item["path"]), Path(item["cache"])
        if (path.name != "node_modules" or path in paths
                or any(queue_batch._overlap(path.parent, other.parent) for other in paths)
                or queue_batch._overlap(path.parent, cache) or not cache.name):
            raise ValueError("Expected distinct secondary projects and an independent offline cache")
        paths.add(path)


def _tool():
    _trusted(NODE)
    npm = NPM.resolve(strict=True)
    link = NPM.lstat()
    _trusted(npm)
    if link.st_uid or npm.name != "npm-cli.js":
        raise ValueError("Expected the root-owned system npm CLI")
    # npm's entrypoint delegates to its installed package. Bind both identities.
    package = npm.parent.parent / "package.json"
    info = package.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o022 or info.st_size > evidence.DOCUMENT:
        raise ValueError("Untrusted npm installation metadata")
    version = evidence._digest(package, run_archive.stamp(info))
    return {"node": list(run_archive.stamp(NODE.lstat())), "npm": str(npm),
            "entry": list(run_archive.stamp(npm.lstat())), "package": version}


def _integrity(record):
    url, pinned = record.get("resolved"), record.get("integrity")
    if (not isinstance(url, str) or not REGISTRY_TARBALL.fullmatch(url)
            or any(p in {".", ".."} for p in url.split("/"))
            or not isinstance(pinned, str) or not re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", pinned)):
        raise ValueError("Expected an integrity-pinned public npm registry tarball")
    raw = base64.b64decode(pinned[7:], validate=True)
    if len(raw) != 64 or base64.b64encode(raw).decode() != pinned[7:]:
        raise ValueError("Invalid npm tarball integrity")
    return raw.hex()


def _specs(package):
    if any(key in package for key in ("workspaces", "overrides", "bundleDependencies", "bundledDependencies")):
        raise ValueError("Workspace, overridden or bundled packages are outside the rebuild policy")
    for field in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies", "requires"):
        if any(not DEPENDENCY_SPEC.fullmatch(spec) for spec in package.get(field, {}).values()):
            raise ValueError("Unsupported registry version or dependency source")


def _lock_inputs(documents):
    _specs(documents["package.json"][1])
    lock = documents["package-lock.json"][1]
    if len(lock["packages"]) > MAX_PACKAGES:
        raise ValueError("Too many npm packages for a private offline rebuild")
    packages = []
    for key, record in lock["packages"].items():
        _specs(record)
        if key:
            packages.append(_integrity(record))
    # Lockfile v2 also carries a legacy dependency graph. Bound and validate
    # that graph independently before passing an exact copy to npm.
    pending = [lock.get("dependencies", {})]
    seen = 0
    while pending:
        records = pending.pop()
        for record in records.values():
            seen += 1
            if seen > MAX_PACKAGES or not isinstance(record, dict) or _integrity(record) not in packages:
                raise ValueError("Invalid legacy npm dependency record")
            version = record.get("version")
            if not isinstance(version, str) or not DEPENDENCY_SPEC.fullmatch(version):
                raise ValueError("Invalid legacy npm dependency version")
            _specs({**record, "dependencies": {}})
            pending.append(record.get("dependencies", {}))
    return packages


def _snapshot(path, policy, limits):
    entries, stamps, identities, _ = evidence.tree(path, limits)
    documents, _ = evidence._metadata(path, limits, stamps)
    identities.update((s[3], s[4]) for s in stamps.values())
    if not disk.review_idle(path.parent, identities=identities):
        raise ValueError("Dependency project is active or process visibility is unavailable")
    evidence.stable(stamps)
    return documents, entries, stamps


def _index_state(marker):
    if os.path.lexists(marker / "index.lock"):
        raise ValueError("The Git index is being written")
    try:
        info = (marker / "index").lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or info.st_mode & 0o022):
        raise ValueError("Unsupported Git index identity")
    return run_archive.stamp(info)


def _untracked(path, state):
    """Check every enclosing index, including an outer checkout above a nested one."""
    repositories = []
    for parent in path.parents:
        marker = parent / ".git"
        try:
            info = marker.lstat()
        except FileNotFoundError:
            if (parent / "HEAD").is_file() and (parent / "objects").is_dir():
                raise ValueError("Unsupported bare Git repository") from None
            continue
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022
                or marker.resolve(strict=True) != marker or len(repositories) >= 8):
            raise ValueError("Unverified repository or linked Git worktree")
        repositories.append((parent, marker, run_archive.stamp(info)))

    def tracked(_):
        raise ValueError("The Git index tracks files in the nominated dependency directory")

    if repositories:
        _trusted(GIT)
    for parent, marker, identity in repositories:
        index = _index_state(marker)
        code, _, error = _run(
            [str(GIT), *GIT_FLAGS, f"--git-dir={marker}", f"--work-tree={parent}",
             "--literal-pathspecs", "ls-files", "-z", "--cached", "--", str(path.relative_to(parent))],
            state, consume=tracked,
        )
        if code or error or _index_state(marker) != index or run_archive.stamp(marker.lstat()) != identity:
            raise ValueError("The Git index could not be verified")
    if any(os.path.lexists(parent / ".git") for parent in path.parents
           if all(parent != repo for repo, _, _ in repositories)):
        raise ValueError("A repository appeared during the dependency review")


def _live(policy, path, cache):
    if not sys.platform.startswith("linux") or not policy.checkout_scope(path):
        raise ValueError("Dependency rebuild requires a secondary install below an enrolled Linux root")
    policy.check(path)
    inventory.require_local(policy.state, path)
    transport.local(path)
    queue_core._outside_repo(cache)
    queue_core._private(cache, directory=True)
    transport.local(cache)
    inventory.guard_multica(policy.state, cache)
    if queue_batch._overlap(cache, policy.state):
        raise ValueError("Keep the approved offline cache separate from custody state")
    limits = evidence.Limits(policy, recoverable=True, byte_limit=MAX_BYTES, member_limit=MAX_MEMBERS)
    documents, entries, stamps = _snapshot(path, policy, limits)
    packages = _lock_inputs(documents)
    _untracked(path, policy.state)
    return {
        "version": 1,
        "source": queue_batch._location(path),
        "cache": queue_batch._location(cache),
        "manifests": {name: hashlib.sha256(raw).hexdigest() for name, (raw, _) in documents.items()},
        "source_digest": queue_core._digest(entries),
        "logical_bytes": sum(stamps[path / k][2] for k, v in entries.items() if v[0] == "file"),
        "members": len(entries),
        "identities": queue_core._digest({str(path): stamp for path, stamp in stamps.items()}),
        "tool": _tool(),
    }, documents, entries, stamps, packages


def _proofs(policy):
    root = Path(policy.profile["_state"])
    proofs, times = {}, {}
    host = queue_batch.host()
    journals = policy.profile.get("_review_cache", {}).get("journals", queue_core._journals(root))
    for journal in journals:
        if journal["action"] != "verify-dependencies" or journal["host"] != host:
            continue
        for member, outcome in zip(journal["members"], journal["outcomes"]):
            proof = outcome.get("result", {}).get("dependency_rebuild")
            completed, source = outcome.get("completed", 0), member["source"]
            if (outcome["state"] == "complete" and completed > times.get(source, 0)
                    and member["id"] == outcome["id"]
                    and isinstance(proof, dict) and proof.get("version") == 1
                    and proof.get("source", {}).get("path") == source):
                proofs[source] = (journal["receipt_id"], proof)
                times[source] = completed
    return proofs


def _cache_path(cache, digest):
    return cache.joinpath(*CONTENT, digest[:2], digest[2:4], digest[4:])


def _cache_stamps(cache, packages):
    mounts = disk.mount_points()
    stamps = {}
    for digest in sorted(set(packages)):
        path = _cache_path(cache, digest)
        if (path.resolve(strict=True) != path or any(
                part in mounts for part in (path, *path.parents) if part != cache and part.is_relative_to(cache))):
            raise ValueError("Linked or separately mounted npm cache entry")
        info = path.lstat()
        if not _cache_file(info):
            raise ValueError("Unsupported offline npm cache entry")
        stamps[digest] = run_archive.stamp(info)
    return stamps


def _cache_file(info):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
            and not info.st_mode & 0o022 and 0 < info.st_size <= MAX_BYTES)


def offers(policy, rows):
    proofs = _proofs(policy)
    candidates = {r["path"]: r for r in rows if r["kind"] in {"cache", "storage"}}
    comparisons = {r["path"]: r["reference"] for r in policy.profile.get("dependency_reviews", ())}
    current = policy.profile.get("_review_cache", {}).get("storage_evidence", {})
    for spec in policy.profile["dependency_rebuilds"]:
        path, cache = Path(spec["path"]), Path(spec["cache"])
        if not os.path.lexists(path):
            continue
        item = disk.row(path, "dependency-rebuild", "keep", "Secondary dependency install on hold")
        candidate = candidates.get(str(path))
        if not candidate or candidate["status"] == "keep":
            yield dict(item, reason="Missing disk evidence or an existing storage hold")
            continue
        try:
            if str(path) in comparisons:
                prior = current.get(str(path), {}).get("details")
                if prior is None:
                    prior = evidence.compare(path, comparisons[str(path)], policy)
                if prior["verdict"] != "equivalent":
                    raise ValueError("Existing dependency comparison hold")
            live, _, _, _, packages = _live(policy, path, cache)
            proof = proofs.get(str(path))
            if proof and proof[1] == dict(
                live, rebuilt_digest=live["source_digest"], cache_digest=queue_core._digest(_cache_stamps(cache, packages))
            ):
                transport.local(Path(policy.profile["_state"]))
                item.update(action="quarantine", reason="Exact secondary install verified by an offline npm rebuild",
                            rebuild_receipt=proof[0],
                            recovery="Copy and verify in local quarantine. Use restore-output to recover the tree.")
            else:
                item.update(action="verify-dependencies", reason="Run an independent npm rebuild in private scratch",
                            recovery="Keep original files. Review the private rebuild receipt before selecting quarantine.")
            item.update(status="ready", rebuild_inputs=live, inventory=live["source_digest"])
        except (*disk.ERRORS, AttributeError, TypeError, UnicodeError, RecursionError) as exc:
            item["reason"] = str(exc)
        yield item


def _read_blob(cache_fd, digest, target, expected, used, members, state, deadline):
    with ExitStack() as stack:
        directory = cache_fd
        mounts = worker_roots.LinuxProbe()
        mount = mounts.mount_id(cache_fd)
        for part in (*CONTENT, digest[:2], digest[2:4]):
            directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            stack.callback(os.close, directory)
            if mounts.mount_id(directory) != mount:
                raise ValueError("Offline npm cache crosses a mount boundary")
        source = os.open(digest[4:], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        inp = stack.enter_context(os.fdopen(source, "rb"))
        info = os.fstat(source)
        if (run_archive.stamp(info) != expected or not _cache_file(info)
                or info.st_size > MAX_BYTES - used or mounts.mount_id(source) != mount):
            raise ValueError("Unsupported offline npm cache entry")
        _headroom(state, used + info.st_size, members)
        target.parent.mkdir(parents=True, exist_ok=True)
        out = stack.enter_context(target.open("xb"))
        check = hashlib.sha512()
        remaining = info.st_size
        while remaining:
            chunk = inp.read(min(1 << 20, remaining))
            if not chunk or time.monotonic() > deadline:
                raise ValueError("Offline npm cache changed or its read timed out")
            remaining -= len(chunk)
            check.update(chunk)
            out.write(chunk)
        if check.hexdigest() != digest or run_archive.stamp(info) != run_archive.stamp(os.fstat(source)):
            raise ValueError("Offline npm cache integrity mismatch")
        return info.st_size


def _tar_usage(path, bytes_left, entries_left, deadline):
    """Bound all gzip output before allowing npm to see a simple tar archive."""
    total = 0
    names, occupied = set(), set()
    ended = False
    with gzip.open(path, "rb") as stream:
        zero = bytes(512)
        while header := stream.read(512):
            total += len(header)
            if len(header) != 512 or total > bytes_left or time.monotonic() > deadline:
                raise ValueError("Offline npm tarball exceeds the read budget")
            if header == zero:
                ended = True
                continue
            if ended:
                raise ValueError("Unexpected trailing npm tar entry")
            info = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
            name = PurePosixPath(info.name)
            if (not name.parts or name.parts[0] != "package" or {"..", "node_modules"}.intersection(name.parts) or "\\" in info.name
                    or not info.name.isprintable() or len(name.parts) > 32 or name in names
                    or len(names) >= entries_left or info.size < 0
                    or info.type not in {tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE}):
                raise ValueError("Unsupported npm tar member or file count")
            names.add(name)
            occupied.add(name)
            occupied.update(name.parents)
            if len(occupied) > entries_left:
                raise ValueError("Offline npm tarball has too many files and directories")
            size = (info.size + 511) // 512 * 512
            total += size
            if total > bytes_left:
                raise ValueError("Oversized npm tarball")
            while size:
                block = stream.read(min(size, 1 << 20))
                if not block or time.monotonic() > deadline:
                    raise ValueError("Incomplete or unreadable npm tarball")
                size -= len(block)
    if not ended or not names:
        raise ValueError("Incomplete npm tarball")
    return total, len(occupied)


def _headroom(path, data, entries):
    info = os.statvfs(path)
    if (info.f_frsize <= 0 or info.f_bavail * info.f_frsize < data + entries * info.f_frsize * 2 + (16 << 20)
            or info.f_files and info.f_favail < entries + 128):
        raise ValueError("Insufficient private local space for the dependency operation")


def _ready(profile):
    if (not profile.get("_queue_actions") or not callable(profile.get("_revalidate"))
            or time.time() > profile.get("_expires", 0)):
        raise ValueError("Dependency operation requires a fresh approval")
    profile["_revalidate"]()


def rebuild(profile, row):
    _ready(profile)
    path = Path(row["path"])
    policy = disk.Policy(profile)
    cache = Path(next(spec["cache"] for spec in profile["dependency_rebuilds"] if spec["path"] == str(path)))
    original, documents, entries, stamps, packages = _live(policy, path, cache)
    if row.get("action") != "verify-dependencies" or original != row.get("rebuild_inputs"):
        raise ValueError("Dependency rebuild inputs changed")

    cached = _cache_stamps(cache, packages)
    state = Path(profile["_state"])
    transport.local(state)
    deadline = time.monotonic() + TIMEOUT
    with tempfile.TemporaryDirectory(prefix="npm-rebuild-", dir=state) as folder, transport.directory(cache) as fd:
        work = Path(folder)
        project, private_cache = work / "project", work / "cache"
        project.mkdir()
        user_config, global_config = work / "user-npmrc", work / "global-npmrc"
        user_config.touch()
        global_config.touch()
        for name in ("package.json", "package-lock.json"):
            (project / name).write_bytes(documents[name][0])
        used = sum(len(raw) for raw, _ in documents.values())
        members = 6 + len(set(packages)) * 3 + len(packages) * 3
        _headroom(state, used, members)
        for digest, expected in cached.items():
            target = _cache_path(private_cache, digest)
            used += _read_blob(fd, digest, target, expected, used, members, state, deadline)
        for digest in packages:
            target = _cache_path(private_cache, digest)
            size, count = _tar_usage(target, MAX_BYTES - used, MAX_MEMBERS - members, deadline)
            used += size
            members += count
        _headroom(state, used, members)
        _ready(profile)
        if (_tool() != original["tool"] or queue_batch._location(cache) != original["cache"]
                or not os.path.samestat(os.fstat(fd), cache.lstat())):
            raise ValueError("Offline npm cache or tool changed")
        evidence.stable(stamps)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("Offline dependency rebuild timed out")
        result = subprocess.run(  # noqa: S603 - pinned system tools and independent bounded inputs
            [str(NODE), original["tool"]["npm"], "ci", "--offline", "--ignore-scripts", "--no-audit",
             "--no-fund", "--no-bin-links", "--no-update-notifier", "--fetch-retries=0", "--logs-max=0",
             f"--userconfig={user_config}", f"--globalconfig={global_config}", "--registry=https://registry.npmjs.org/",
             "--cache", str(private_cache)],
            env={"PATH": "/usr/bin:/bin", "HOME": folder, "TMPDIR": folder, "XDG_CONFIG_HOME": folder, "LC_ALL": "C"},
            cwd=project, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=remaining, check=False,
        )
        if result.returncode:
            raise ValueError("Offline npm install failed")
        limits = evidence.Limits(policy, recoverable=True, byte_limit=MAX_BYTES, member_limit=MAX_MEMBERS)
        rebuilt, rebuilt_stamps, _, _ = evidence.tree(project / "node_modules", limits)
        rebuilt_documents, _ = evidence._metadata(project / "node_modules", limits, rebuilt_stamps)
        evidence.stable(rebuilt_stamps)
        if rebuilt != entries or {k: v[0] for k, v in rebuilt_documents.items()} != {k: v[0] for k, v in documents.items()}:
            raise ValueError("Offline npm install differs from the source")
        evidence.stable(stamps)
        fresh, _, _, _, _ = _live(policy, path, cache)
        _ready(profile)
        if fresh != original or _cache_stamps(cache, packages) != cached:
            raise ValueError("Dependency rebuild inputs changed during installation")
    return {"status": "verified", "dependency_rebuild": dict(
        original, rebuilt_digest=queue_core._digest(rebuilt), cache_digest=queue_core._digest(cached)
    )}


def quarantine_guard(profile, row, recheck):
    """Reuse the live disk comparison at each existing guarded recovery boundary."""
    if row.get("action") != "quarantine" or not DIGEST.fullmatch(row.get("rebuild_receipt", "")):
        raise ValueError("Missing offline dependency rebuild receipt")

    state = Path(profile["_state"])
    location = queue_batch._location(state)

    def guarded(target=None):
        _ready(profile)
        if (target is not None and str(target) != row["path"]) or recheck() != row:
            raise ValueError("Changed secondary quarantine target or receipt")
        if target is not None:
            _untracked(target, state)
        if queue_batch._location(state) != location:
            raise ValueError("Local quarantine storage changed")
        _ready(profile)

    transport.local(state)
    # Quarantine copies the measured tree and its recovery inventory.
    _headroom(state, row["rebuild_inputs"]["logical_bytes"], row["rebuild_inputs"]["members"])
    guarded()
    return guarded
