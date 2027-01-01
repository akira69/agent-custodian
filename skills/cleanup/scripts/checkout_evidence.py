"""Advisory evidence from verified worker paths. No approval or recovery credit."""

import hashlib
import os
import stat
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit

import multica_live
import queue_archive_io
import queue_core
import queue_git
import run_archive
import worker_roots
from queue_disk_policy import HOLDS, sensitive

MAX_ENTRIES = 200_000


class CheckoutLimit(Exception):
    pass


def _overlap(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def _eligible(jobs, git):
    paths = [(job, binding, Path(binding["path"])) for job in jobs for binding in job["paths"]]
    protected = [Path(p) for p in git.profile.get("protected_paths", [])]
    # A held sibling can borrow from any provider. Keep that coverage gap visible.
    for i, (job, _, path) in enumerate(paths):
        reasons = job.setdefault("reasons", [])
        lifecycle = job.get("lifecycle", {})
        if not all(job.get(key) for key in ("issue_id", "project_id", "run_id")) or (
            job.get("status") != "completed" or job.get("issue_state") not in ("completed", "canceled", "cancelled")
        ):
            reasons.append("missing or unfinished run evidence")
        for key, (blocking, reason) in multica_live.FLAGS.items():
            if lifecycle.get(key) is not (not blocking) and reason not in reasons:
                reasons.append(reason if key in lifecycle else "missing_" + key)
        if any(i != j and _overlap(path, other) for j, (_, _, other) in enumerate(paths)):
            reasons.append("shared output or overlapping run " + str(path))
        if any(_overlap(path, p) for p in protected):
            reasons.append("protected path " + str(path))
    for job, binding, path in paths:
        if not job["reasons"]:
            yield job, binding, path


@contextmanager
def _opened(fd, part, mount, device):
    child = os.open(part, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
    try:
        st = os.fstat(child)
        if (worker_roots.LinuxProbe().mount_id(child) != mount or st.st_dev != device
                or not st.st_ino or not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode))):
            raise ValueError("redirect, special file or mount change")
        yield child, st
    finally:
        os.close(child)


@contextmanager
def _directory(root, path):
    fd = os.dup(root["fd"])
    try:
        for part in path.relative_to(root["root"]).parts:
            with _opened(fd, part, *root["identity"][:2]) as (child, st):
                if not stat.S_ISDIR(st.st_mode):
                    raise ValueError
                replacement = os.dup(child)
                os.close(fd)
                fd = replacement
        yield fd
    finally:
        os.close(fd)


def _file(fd, st, path, pointers):
    digest = hashlib.sha256()
    # Compare the bytes on disk even when Git assumes a file is unchanged.
    blob = hashlib.sha1(f"blob {st.st_size}\0".encode(), usedforsecurity=False)
    with open(f"/proc/self/fd/{fd}", "rb") as stream:
        if ".git" in path.parts and path.name in {".git", "commondir", "gitdir", "alternates"}:
            if st.st_size > 65536:
                raise ValueError
            pointers[path] = stream.read().decode("utf-8").rstrip("\n")
            stream.seek(0)
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
            blob.update(block)
    if st.st_ctime_ns != os.fstat(fd).st_ctime_ns:
        raise ValueError
    return {"identity": [st.st_dev, st.st_ino], "mode": stat.S_IMODE(st.st_mode), "links": st.st_nlink,
                "bytes": st.st_size, "allocated": st.st_blocks * 512, "sha256": digest.hexdigest(),
                "blob": blob.hexdigest(), "tracked": False}


def _walk(fd, path, root, files, dirs, pointers, gaps, stamps, budget, depth=0):
    if depth > 128:
        raise CheckoutLimit(f"Worker folder too deep (128 levels) at {path}")
    before = os.fstat(fd)
    dirs[path] = [before.st_dev, before.st_ino]
    stamps[path] = run_archive.stamp(before)
    names = []
    with os.scandir(f"/proc/self/fd/{fd}") as listing:
        for entry in listing:
            if not budget[0]:
                raise CheckoutLimit(f"Worker folder too large for {MAX_ENTRIES} entries at {path}")
            budget[0] -= 1
            names.append(entry.name)
    for name in sorted(names):
        child = path / name
        try:
            if not name.isprintable() or (name not in HOLDS | {".git"} and sensitive(name)):
                raise ValueError
            with _opened(fd, name, *root["identity"][:2]) as (handle, st):
                if stat.S_ISDIR(st.st_mode):
                    _walk(handle, child, root, files, dirs, pointers, gaps, stamps, budget, depth + 1)
                else:
                    stamps[child] = run_archive.stamp(st)
                    files[child] = _file(handle, st, child, pointers)
        except (OSError, ValueError, RecursionError):
            gaps.append(child)
    if before.st_ctime_ns != os.fstat(fd).st_ctime_ns:
        gaps.append(path)


def _discover(job, binding, base, root, activity):
    files, dirs, pointers, gaps, stamps = {}, {}, {}, [], {}
    with _directory(root, base) as fd:
        st = os.fstat(fd)
        if [st.st_dev, st.st_ino] != binding["identity"]:
            raise ValueError
        _walk(fd, base, root, files, dirs, pointers, gaps, stamps, [MAX_ENTRIES])
    paths = set(files) | set(dirs) | set(gaps)
    checkouts = {p.parent for p in paths if p.name == ".git" and ".git" not in p.parent.parts}
    markers = [p for p in paths if p.name in HOLDS | queue_git.OPERATIONS
               or p.name.endswith(".lock") or p.name == "locked"]
    sibling = next((p for p in files if not checkouts.intersection(p.parents)), None)
    if sibling:
        job["reasons"].append(f"review sibling evidence {sibling}")
    if gaps:
        job["incomplete"] = True
        job["reasons"].extend(f"unsafe or unreadable path {p}" for p in gaps[:5])
    if markers:
        job["reasons"].extend(f"hold or lock {p}" for p in sorted(markers)[:5])
    # Index once by containing checkout. Keep each nested copy independent
    # because later Git evidence annotates each checkout's tracked files.
    inventories = defaultdict(dict)
    memberships = 0
    for file, data in files.items():
        for parent in file.parents:
            if parent in checkouts:
                memberships += 1
                if memberships > MAX_ENTRIES:
                    raise CheckoutLimit(f"Nested checkout inventory too large under {base} ({MAX_ENTRIES} entries)")
                inventories[parent][str(file.relative_to(parent))] = data.copy()
    for path in sorted(checkouts):
        inventory = inventories[path]
        identity = queue_core._digest([binding["filesystem_id"], dirs[path]])
        reasons = [*job["reasons"], *([] if gaps else activity(path))]
        if any(f["links"] > 1 for f in inventory.values()):
            reasons.append(f"shared hard links under {path}")
        yield path, {
            "identity": identity, "path": str(path), "volume": binding["volume"], "project_id": job["project_id"],
            "issue_id": job["issue_id"], "run_id": job["run_id"], "reasons": reasons, "files": inventory,
            "objects": [], "refs": {}, "index": {}, "providers": [], "consumers": [], "dependencies": [],
            "local": {"tip": None, "independent": False}, "archive": {"verified": False},
            "remote_default": {"contains": None}, "checkpoints": {}, "incomplete": bool(gaps),
            "_root": root, "_pointers": pointers, "_dirs": dirs, "_stamps": stamps,
        }


def _recheck(fd, path, row):
    """Revalidate the discovery snapshot before and after read-only Git plumbing."""
    st = os.fstat(fd)
    stamps = row["_stamps"]
    if stamps[path] != run_archive.stamp(st):
        raise ValueError
    for name in os.listdir(f"/proc/self/fd/{fd}"):
        child = path / name
        with _opened(fd, name, *row["_root"]["identity"][:2]) as (handle, info):
            if stamps.get(child) != run_archive.stamp(info):
                raise ValueError
            if stat.S_ISDIR(info.st_mode):
                _recheck(handle, child, row)


def _target(base, value):
    if not value or not value.isprintable() or value.startswith(('"', "~")):
        raise ValueError
    return Path(os.path.normpath(base / value))


def _config(git, fd):
    data = git.read(fd, "config", "--null", "--no-includes", "--file", f"/proc/self/fd/{fd}",
                    "--list")
    urls = []
    for record in data.split("\0"):
        key, _, value = record.partition("\n")
        if (key.startswith(("include.", "includeif.", "url.", "filter.", "fsck.", "extensions."))
                or key in {"core.worktree", "core.alternaterefscommand", "core.attributesfile"}
                or key.endswith((".promisor", ".partialclonefilter"))):
            raise ValueError
        if key.startswith("remote.") and key.endswith((".url", ".pushurl")):
            urls.append(value)
    return urls


def _edge(rows, path, provider, kind):
    row = rows[path]
    row["dependencies"].append({"kind": kind, "path": str(provider)})
    if provider not in rows or provider == path:
        row["reasons"].append(f"unverified {kind} for {path}")
        row["incomplete"] = True
        return
    row["reasons"].append(f"{kind} depends on {provider}")
    rows[provider]["reasons"].append(f"{kind} required by {path}")


def _dependencies(rows, path, git, fd):
    row = rows[path]
    pointers = row["_pointers"]
    admin = path / ".git"
    if admin in pointers:
        value = pointers[admin]
        if not value.startswith("gitdir: "):
            raise ValueError
        target = _target(path, value[8:])
        owner = next((p for p in rows if target.is_relative_to(p / ".git")), None)
        if owner is None:
            raise ValueError
        _edge(rows, path, owner, "common Git directory")
        row["incomplete"] = True  # A linked checkout is not an independent repository.
        return
    if admin not in row["_dirs"] or admin / "commondir" in pointers:
        raise ValueError
    for required in (admin / "objects", admin / "refs"):
        if required not in row["_dirs"]:
            row["reasons"].append(f"missing Git directory {required}")
            raise ValueError
    if ".git/HEAD" not in row["files"]:
        row["reasons"].append(f"missing HEAD at {admin}")
        raise ValueError
    if any(key in row["files"] for key in (".git/shallow", ".git/info/grafts")) or any(
        key.startswith(".git/objects/pack/") and key.endswith(".promisor") for key in row["files"]
    ):
        row["reasons"].append(f"shallow, grafted or partial object history at {admin}")
        row["incomplete"] = True
    for pointer, value in pointers.items():
        if pointer.match("worktrees/*/gitdir") and pointer.parent.parent.parent == admin:
            linked = _target(pointer.parent, value).parent
            if linked in rows:
                _edge(rows, linked, path, "attached worktree")
            else:
                row["reasons"].append(f"attached worktree outside verified paths {pointer}")
                row["incomplete"] = True
    objects = admin / "objects"
    for value in pointers.get(objects / "info/alternates", "").splitlines():
        store = _target(objects, value)
        canonical = str(store) if os.path.isabs(value) else os.path.relpath(store, objects)
        if store.name != "objects" or store.parent.name != ".git" or canonical != value:
            row["reasons"].append(f"unverified alternate {objects}/info/alternates")
            raise ValueError
        _edge(rows, path, store.parent.parent, "alternate")
    boundary = row["_root"]["identity"][:2]
    with _opened(fd, ".git", *boundary) as (admin_fd, _), \
            _opened(admin_fd, "config", *boundary) as (config_fd, _):
        urls = _config(git, config_fd)
    for url in urls:
        if match := queue_git.GH_URL.fullmatch(url):
            if len(urls) == 1:
                row["_project"] = match[1].casefold()
        elif url.startswith("file://") or ":" not in url:
            target = _target(path, unquote(urlsplit(url).path) if url.startswith("file://") else url)
            _edge(rows, path, target.parent if target.name == ".git" else target, "local remote")
        else:
            row["reasons"].append(f"unverified remote for {path}")
    for other in rows:
        if path in other.parents:
            row["reasons"].append(f"contains nested checkout {other}")
            rows[other]["reasons"].append(f"nested under {path}")


def _closure(rows):
    for path, row in rows.items():
        pending, seen = [path], set()
        while pending:
            node = pending.pop()
            for edge in rows[node]["dependencies"]:
                target = Path(edge["path"])
                if target not in rows or target in seen:
                    continue
                seen.add(target)
                pending.append(target)
                if target == path:
                    row["reasons"].append(f"dependency cycle at {path}")
                    row["incomplete"] = True
                    continue
                row["providers"].append(str(target))
                rows[target]["consumers"].append(str(path))
                if node != path:
                    rows[target]["reasons"].append(f"transitive {edge['kind']} required by {path} via {node}")
        if any(rows[p]["incomplete"] for p in seen):
            row["incomplete"] = True
            row["reasons"].append(f"incomplete provider evidence for {path}")


def _entries(output):
    for record in output.split("\0"):
        if record:
            metadata, name = record.split("\t", 1)
            yield name, metadata.split()


def _changes(row, read):
    reasons, index = row["reasons"], row["index"]
    tree = {name: [mode, oid] for name, (mode, _, oid) in _entries(read("ls-tree", "-rz", "HEAD"))}
    for name, (mode, oid, stage) in _entries(read("ls-files", "--stage", "-z")):
        if stage != "0":
            reasons.append("unmerged " + name)
        index[name] = [mode, oid]
        item = row["files"].get(name)
        if mode == "160000":
            reasons.append("submodule " + name + " " + oid)
            continue
        if item:
            item["tracked"] = True
        if not item or item["blob"] != oid or bool(item["mode"] & stat.S_IXUSR) != (mode == "100755"):
            reasons.append("unstaged " + name)
    reasons.extend("staged " + name for name in sorted(tree.keys() | index.keys())
                   if tree.get(name) != index.get(name))
    ignored = set(read("ls-files", "--others", "--ignored", "--exclude-standard", "-z").split("\0"))
    for name, item in row["files"].items():
        if name.startswith(".git/") or item["tracked"]:
            continue
        reasons.append(("ignored " if name in ignored else "untracked ") + name)


def _remote(row, read, git):
    project = row.get("_project")
    if not project:
        return
    try:
        tips = git.remote(project)
        if not tips:
            return
        default, branches = tips
        for name, tip in sorted(branches.items()):
            result = {"name": name, "tip": tip, "contains": None}
            if name == default:
                row["remote_default"] = result
            else:
                row["checkpoints"][name] = result
            if tip not in row["objects"]:
                row["reasons"].append(f"remote tip unavailable locally {name} {tip}")
                continue
            missing = read("rev-list", "--single-worktree", "--all", "--reflog", "HEAD", "--not", tip).splitlines()
            result.update(contains=row["local"]["tip"] not in missing, missing=missing)
            if missing and name == default:
                row["reasons"].append(f"default branch {name} lacks {len(missing)} local commits")
                absent = set(missing)
                for ref, oid in row["refs"].items():
                    if oid in absent:
                        row["reasons"].append(f"default branch {name} lacks {ref} {oid}")
    except queue_git.ERRORS:
        row["reasons"].append(f"remote coverage unavailable for {project}")


def _git_evidence(row, git, fd):
    def read(*args):
        return git.read(fd, *args)

    try:
        row["local"]["tip"] = read("rev-parse", "--verify", "HEAD^{commit}").strip()
    except queue_git.ERRORS:
        row["reasons"].append("missing or unreadable HEAD")
        row["incomplete"] = True
        return
    _changes(row, read)
    for record in read("for-each-ref", "--format=%(objectname) %(refname)").splitlines():
        oid, ref = record.split(" ", 1)
        row["refs"][ref] = oid
        if ref == "refs/stash":
            row["reasons"].append("stash " + oid)
        elif not ref.startswith(("refs/heads/", "refs/tags/", "refs/remotes/")):
            row["reasons"].append("custom ref " + ref + " " + oid)
    row["reflogs"] = {name: f["sha256"] for name, f in row["files"].items()
                      if name.startswith(".git/logs/")}
    row["objects"] = sorted(read("cat-file", "--batch-all-objects", "--batch-check=%(objectname)").splitlines())
    for line in read("fsck", "--full", "--unreachable", "--no-progress").splitlines():
        if line.startswith("unreachable "):
            row["reasons"].append("dangling object " + line.split()[-1])
        else:
            raise ValueError
    row["local"]["independent"] = not row["providers"] and not any(
        f["links"] > 1 for f in row["files"].values())
    _remote(row, read, git)


def _compare(rows):
    groups = defaultdict(list)
    for row in rows.values():
        if row["local"]["tip"]:
            groups[row["project_id"], row["local"]["tip"]].append(row)
    for peers in groups.values():
        for row in peers:
            for peer in peers:
                if peer is row:
                    continue
                if (row["files"].get(".git/index", {}).get("sha256")
                        != peer["files"].get(".git/index", {}).get("sha256")):
                    detail = "staged entries differ" if row["index"] != peer["index"] else "metadata may differ"
                    row["reasons"].append(f"raw index differs from {peer['path']} ({detail})")
                for key in ("reflogs", "refs", "objects"):
                    if row.get(key) != peer.get(key):
                        row["reasons"].append(f"{key} differ from {peer['path']}")
                for name, oid in row["refs"].items():
                    if peer["refs"].get(name) != oid:
                        row["reasons"].append(f"local ref {name} {oid} differs from {peer['path']}")


def _scope_gaps(roots, eligible):
    """Compare enrolled container names with complete released subtrees only.

    A binding deeper than a direct child does not release its parent or its
    siblings. Never descend to find out what that unreported scope contains.
    """
    released = defaultdict(set)
    for job, binding, base in eligible:
        if not job.get("incomplete") and str(base.parent) == binding["root"]:
            released[binding["root"]].add(base.name)
    for root in roots:
        fd, path = root["fd"], root["root"]
        try:
            st = os.fstat(fd)
            identity = (worker_roots.LinuxProbe().mount_id(fd), st.st_dev, st.st_ino)
            if identity != tuple(root["identity"]):
                raise ValueError
            names = set(os.listdir(f"/proc/self/fd/{fd}"))
            if st.st_ctime_ns != os.fstat(fd).st_ctime_ns:
                raise ValueError
            if names != released[path]:
                yield f"unreported or unreleased paths under {path} may depend on this checkout"
        except (ValueError, OSError):
            yield f"cannot verify incoming dependency coverage under {path}"


def inspect(jobs: list, git, activity) -> dict:
    """Inspect only released bindings. Resolve the complete graph before invoking repository Git."""
    rows = {}
    roots = {root["root"]: root for root in git.roots}
    eligible = list(_eligible(jobs, git))
    for job, binding, base in eligible:
        try:
            if multica_live._bind(str(base), git.roots) != binding:
                raise ValueError
            rows.update(_discover(job, binding, base, roots[binding["root"]], activity))
        except CheckoutLimit as exc:
            job["incomplete"] = True
            job["reasons"].append(f"{exc}. Review smaller approved scopes separately.")
        except queue_git.ERRORS:
            job["incomplete"] = True
            job["reasons"].append(f"changed or unreadable worker path {base}")
    for path, row in rows.items():
        try:
            if not row["incomplete"]:
                with _directory(row["_root"], path) as fd:
                    _recheck(fd, path, row)
                    _dependencies(rows, path, git, fd)
        except queue_git.ERRORS:
            row["reasons"].append(f"unverified Git config or dependency {path}")
            row["incomplete"] = True
    _closure(rows)
    for path, row in rows.items():
        if row["incomplete"]:
            continue
        try:
            with _directory(row["_root"], path) as fd:
                st = os.fstat(fd)
                if row["_dirs"][path] != [st.st_dev, st.st_ino]:
                    raise ValueError
                _git_evidence(row, git, fd)
                _recheck(fd, path, row)
                stamps = {str(p): s for p, s in row["_stamps"].items() if p.is_relative_to(path)}
                row["archive_inventory"] = queue_core._digest([queue_archive_io._mount(fd), stamps])
        except queue_git.ERRORS:
            row["incomplete"] = True
            row["local"]["independent"] = False
            row["reasons"].append(f"incomplete Git inventory or connectivity {path}")
    _compare(rows)
    gaps = list(_scope_gaps(git.roots, eligible)) if rows else []
    partial = (len(eligible) != sum(len(job["paths"]) for job in jobs)
               or any(j.get("incomplete") for j in jobs) or any(r["incomplete"] for r in rows.values()))
    results = {}
    holds = {j["run_id"]: j["reasons"] for j in jobs}
    for row in rows.values():
        row["reasons"].extend(holds[row["run_id"]])
        for key in list(row):
            if key.startswith("_"):
                del row[key]
        if gaps:
            row["incomplete"] = True
            row["reasons"].extend(gaps)
        if partial:
            row["reasons"].append("check incoming dependencies from held or unreadable paths")
        row["reasons"] = sorted(set(row["reasons"]))
        row["proof_id"] = queue_core._digest(row)
        results[row["identity"]] = row
    return results
