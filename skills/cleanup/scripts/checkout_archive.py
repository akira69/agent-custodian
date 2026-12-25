"""Offline checkout recovery. No scan, approval, registration or removal entry point."""

import hmac
import os
import re
import shutil
import stat
import tarfile
import tempfile
import uuid
from pathlib import Path

import checkout_evidence as evidence
import queue_archive as nas
import queue_archive_io as transport
import queue_core
import queue_git
import queue_worker
import run_archive
import worker_roots
from queue_disk_policy import HOLDS, sensitive

ERRORS = (*queue_git.ERRORS, tarfile.TarError, IndexError, OverflowError)
UNSUPPORTED = {
    ".git/commondir",
    ".git/gitdir",
    ".git/worktrees",
    ".git/modules",
    ".git/shallow",
    ".git/info/grafts",
    ".git/objects/info/alternates",
    ".git/objects/info/http-alternates",
    ".git/config.worktree",
    ".gitmodules",
}


def _check_name(name):
    path = transport._safe(name)
    if (
        name in UNSUPPORTED
        or path.name in HOLDS | queue_git.OPERATIONS | {"locked"}
        or name.endswith((".lock", ".promisor"))
        or (name != ".git" and sensitive(path.name))
    ):
        raise ValueError("Sensitive path, lock, nested repository or dependent Git store")


def _config(git, fd, boundary):
    """Read config as data before repository plumbing. Reject credentials and external helpers."""
    with (
        evidence._opened(fd, ".git", *boundary) as (admin, _),
        evidence._opened(admin, "config", *boundary) as (config, _),
    ):
        raw = git.read(
            config, "config", "--null", "--no-includes", "--file", f"/proc/self/fd/{config}", "--list"
        )
    for entry in raw.split("\0"):
        if not entry:
            continue
        key, _, value = entry.partition("\n")
        if re.fullmatch(r"remote\..+\.(?:url|pushurl)", key):
            if not queue_git.GH_URL.fullmatch(value):
                raise ValueError("Unsupported remote")
        elif not re.fullmatch(
            r"core\.(?:repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|symlinks)"
            r"|user\.(?:name|email)|remote\..+\.fetch|branch\..+\.(?:remote|merge)",
            key,
        ):
            raise ValueError("Unsupported or sensitive Git configuration")


# Search only for recognizable material. Never include matched bytes in errors.
# Each alternative is shorter than the staged stream's overlap.
CREDENTIAL = re.compile(
    rb"-----BEGIN [A-Z0-9 -]{0,48}(?:PRIVATE KEY|PRIVATE KEY BLOCK)-----"
    rb"|PuTTY-User-Key-File-|(?<![a-z0-9])(?:gh[pousr]_|github_pat_|sk-(?:proj-)?|xox[baprs]-)[a-z0-9_-]{16}"
    rb"|(?:AKIA|ASIA)[A-Z0-9]{16}"
    rb"|(?:authorization|proxy-authorization)[ \t]{0,32}:[ \t]{0,32}(?:basic|bearer)[ \t]"
    rb"|(?:password|passwd|access[_-]?token|api[_-]?key|client[_-]?secret|secret[_-]?access[_-]?key)"
    rb"""["']?\s{0,32}[:=]\s{0,32}["']?[^\s"']"""
    rb"|https?://[^/\s:@]{1,128}:[^/\s@]{1,256}@",
    re.IGNORECASE,
)
OBJECT_BATCH = 32 * 1024**2


def _screen(data):
    if CREDENTIAL.search(data):
        raise ValueError("Recognizable credential material in checkout")


def _screen_payload(payload):
    # Inspect the exact tar bytes about to be encrypted, including untracked files.
    overlap = b""
    with payload.open("rb") as stream:
        while block := stream.read(1024**2):
            _screen(overlap + block)
            overlap = block[-512:]


def _screen_batch(git, fd, batch):
    data = git.read(fd, "cat-file", "--batch", object_ids=[oid for oid, _, _ in batch])
    offset = 0
    for oid, kind, length in batch:
        header = f"{oid} {kind} {length}\n".encode("ascii")
        start = offset + len(header)
        end = start + length
        if not data.startswith(header, offset) or data[end : end + 1] != b"\n":
            raise ValueError("Incomplete Git object content")
        _screen(data[start:end])
        offset = end + 1
    if offset != len(data):
        raise ValueError("Unexpected Git object data")


def _screen_history(git, fd, objects, files):
    """Inspect decoded local objects, including packed history and dangling work."""
    # --batch-all-objects cannot see a loose file under an invalid name or a
    # pack with no index. Do not silently archive unsupported object stores.
    expected = set(objects)
    for name in files:
        if not name.startswith(".git/objects/"):
            continue
        relative = name.removeprefix(".git/objects/")
        if re.fullmatch(r"[a-f0-9]{2}/[a-f0-9]{38}", relative) and relative.replace("/", "") in expected:
            continue
        if relative in {"info/packs", "info/commit-graph"}:
            continue
        if re.fullmatch(r"pack/pack-[a-f0-9]{40}\.(?:pack|idx|rev|bitmap|mtimes)", relative):
            base = name.rsplit(".", 1)[0]
            if base + ".idx" in files and base + ".pack" in files:
                continue
        raise ValueError("Unverified Git object store entry")
    listing = git.read(fd, "cat-file", "--batch-all-objects", "--batch-check")
    batch, seen = [], set()
    size = total = 0
    for line in listing.splitlines():
        oid, kind, value = line.split()
        length = int(value)
        total += length
        if (
            kind not in {"blob", "commit", "tree", "tag"}
            or oid in seen
            or not 0 <= length <= OBJECT_BATCH
            or total > nas.LIMIT
        ):
            raise ValueError("Unsupported or oversized Git object inventory")
        if size + length > OBJECT_BATCH or len(batch) >= 1024:
            _screen_batch(git, fd, batch)
            batch, size = [], 0
        batch.append((oid, kind, length))
        seen.add(oid)
        size += length
    if not batch or sorted(seen) != objects:
        raise ValueError("Incomplete Git object inventory")
    _screen_batch(git, fd, batch)


def _inventory(path, root=None, *, screen_history=False):
    """Capture metadata, Git proof and local identity separately. Never follow an alternate."""
    files, stamps, blobs = {}, {}, {}
    size = 0

    def walk(fd, info, item):
        nonlocal size
        name = item.relative_to(path).as_posix()
        _check_name(name)
        directory = stat.S_ISDIR(info.st_mode)
        length = 0 if directory else info.st_size
        size += length
        if (
            len(files) >= run_archive.MAX_MEMBERS
            or size > nas.LIMIT
            or info.st_uid != os.geteuid()
            or info.st_gid != os.getegid()
            or info.st_mode & 0o7022
            or os.listxattr(f"/proc/self/fd/{fd}")
            or (not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))
        ):
            raise ValueError("Unsupported link, metadata, ownership or archive limit")
        stamps[item] = run_archive.stamp(info)
        if not directory:
            blobs[name] = evidence._file(fd, info, item, {})
        files[name] = {
            "mode": info.st_mode,
            "size": length,
            "mtime_ns": info.st_mtime_ns,
            "uid": info.st_uid,
            "gid": info.st_gid,
            "sha256": blobs.get(name, {}).get("sha256"),
        }
        if directory:
            for child in sorted(os.listdir(f"/proc/self/fd/{fd}")):
                with evidence._opened(fd, child, *boundary) as (handle, st):
                    walk(handle, st, item / child)

    with transport.directory(path) as fd:
        st = os.fstat(fd)
        mount = transport._mount(fd)
        boundary = (mount[0], st.st_dev)
        if mount[3] not in transport.LOCAL:
            raise ValueError("Checkout must reside on verified local storage")
        if root:
            with evidence._directory(root, path) as pinned:
                if tuple(root["identity"][:2]) != boundary or not os.path.samestat(st, os.fstat(pinned)):
                    raise ValueError("Changed checkout mount")
        walk(fd, st, path)
        if (
            not all(stat.S_ISDIR(files[name]["mode"]) for name in (".git", ".git/objects", ".git/refs"))
            or not {".git/HEAD", ".git/config"} <= blobs.keys()
        ):
            raise ValueError("Incomplete Git directories")
        git = queue_git.WorkerGit({"_worker_roots": []})
        _config(git, fd, boundary)
        # Task 3 plumbing pins both paths to fd, disables network, hooks and
        # replacement objects, and checks all objects with git fsck --full.
        row = {"files": blobs, "reasons": [], "refs": {}, "index": {}, "local": {}, "providers": []}
        watch = {"_root": {"identity": boundary}, "_stamps": stamps}
        evidence._recheck(fd, path, watch)
        evidence._git_evidence(row, git, fd)
        if screen_history:
            _screen_history(git, fd, row["objects"], blobs)
        evidence._recheck(fd, path, watch)
        if (
            not row["local"].get("independent")
            or any(v[0] == "160000" for v in row["index"].values())
            or run_archive.stamp(path.lstat()) != stamps[path]
            or transport._mount(fd) != mount
        ):
            raise ValueError("Incomplete, dependent or changed Git checkout")
    return files, stamps, blobs, _git(row), mount


def _git(row):
    return {k: row[k] for k in ("local", "refs", "reflogs", "objects", "index")}


def _source(profile, identity, *, screen_history=False):
    row, root = queue_worker.archive_source(profile, identity)
    path = Path(row["path"])
    files, stamps, blobs, git, mount = _inventory(path, root, screen_history=screen_history)
    # Delayed filesystem allocation changes st_blocks without a file change.
    # It informs accounting only. Still bind identity, links, mode, length and digests.
    for name in blobs.keys() & row["files"].keys():
        blobs[name]["allocated"] = row["files"][name]["allocated"]
    if (
        queue_core._digest([root["filesystem_id"], list(stamps[path][3:5])]) != identity
        or blobs != row["files"]
        or git != _git(row)
    ):
        raise ValueError("Checkout differs from worker evidence")
    inventory = queue_core._digest([mount, {str(p): stamp for p, stamp in stamps.items()}])
    return (
        {
            "source": str(path),
            "identity": identity,
            "files": files,
            "git": git,
            "inventory": inventory,
            "run_id": row["run_id"],
            "issue_id": row["issue_id"],
            "project_id": row["project_id"],
        },
        stamps,
        root,
    )


def _publish_parts(profile, key, payload, part_bytes, receipt, record):
    """Encrypt every chunk privately, then publish only ciphertext under a fresh pin."""
    parts = record["parts"]
    with payload.open("rb") as stream:
        while stream.tell() < payload.stat().st_size:
            if len(parts) >= 4096:
                raise ValueError("Too many archive parts")
            name = f"{receipt.stem}.{len(parts):04d}.gpg"
            with tempfile.TemporaryDirectory(dir=payload.parent) as tmp:
                plain, cipher = Path(tmp) / "chunk", Path(tmp) / "encrypted.gpg"
                with plain.open("xb") as chunk:
                    left = part_bytes
                    while left and (block := stream.read(min(left, 1024**2))):
                        chunk.write(block)
                        left -= len(block)
                transport.crypt(key, plain, cipher)
                record["pending"] = name
                nas._save(receipt, record, "incomplete", key)
                with nas._access(profile) as (fd, _, current):
                    if current != record["access"]:
                        raise ValueError("Changed archive destination")
                    stamp = transport.publish(fd, name, cipher)
                parts.append({"package": name, "stamp": stamp, "sha256": run_archive.digest(cipher)})
                del record["pending"]
                nas._save(receipt, record, "incomplete", key)


def create(profile: dict, identity: str, *, part_bytes=2**30) -> dict:
    """Stage a signed private record for subsequent verify(). No verification credit here."""
    if type(part_bytes) is not int or part_bytes < 16384:
        raise ValueError("Invalid part size")
    state = Path(profile["_state"])
    source, stamps, root = _source(profile, identity)
    path = Path(source["source"])

    def opener(item):
        with (
            evidence._directory(root, item.parent) as parent,
            evidence._opened(parent, item.name, *root["identity"][:2]) as (fd, st),
        ):
            if run_archive.stamp(st) != stamps[item]:
                raise ValueError("Changed source")
            return os.open(f"/proc/self/fd/{fd}", os.O_RDONLY)

    with nas._access(profile) as (fd, key, access):
        nas._capacity(state, source["files"], fd)
        archive_id = uuid.uuid4().hex
        with tempfile.TemporaryDirectory(dir=state) as tmp:
            payload = Path(tmp) / "checkout.tar"
            transport.pack(path, payload, source["files"], stamps, opener=opener)
            size = payload.stat().st_size
            if size > part_bytes * 4096 or shutil.disk_usage(fd).free < size + 4096 * (
                size // part_bytes + 1
            ):
                raise ValueError("Archive split or capacity limit")
            _screen_payload(payload)
            if _source(profile, identity, screen_history=True)[0] != source:
                raise ValueError("Changed checkout before publication")
            folder = state / "checkout_archives"
            folder.mkdir(mode=0o700, exist_ok=True)
            queue_core._private(folder, directory=True)
            transport.local(folder)
            receipt = folder / (archive_id + ".json")
            receipt.touch(mode=0o600, exist_ok=False)
            row = profile["_scan_cache"]["checkouts"][identity]
            record = dict(
                kind="checkout",
                version=1,
                archive_id=archive_id,
                access=access,
                **source,
                remote_default=row["remote_default"],
                checkpoints=row["checkpoints"],
                plaintext_sha256=run_archive.digest(payload),
                parts=[],
            )
            _publish_parts(profile, key, payload, part_bytes, receipt, record)
            if _source(profile, identity)[0] != source:
                raise ValueError("Changed checkout during publication")
            nas._save(receipt, record, "uploaded", key)
            return queue_core._read(receipt)


def _receive(fd, key, record, payload):
    with payload.open("xb") as output:
        for index, part in enumerate(record["parts"]):
            if part["package"] != f"{record['archive_id']}.{index:04d}.gpg":
                raise ValueError("Invalid part sequence")
            with tempfile.TemporaryDirectory(dir=payload.parent) as tmp:
                cipher, plain = Path(tmp) / "part.gpg", Path(tmp) / "part"
                transport.remote(fd, part["package"], part["stamp"], cipher)
                if run_archive.digest(cipher) != part["sha256"]:
                    raise ValueError("Encrypted part changed")
                transport.crypt(key, cipher, plain, decrypt=True)
                with plain.open("rb") as stream:
                    shutil.copyfileobj(stream, output, 1024**2)
    if run_archive.digest(payload) != record["plaintext_sha256"]:
        raise ValueError("Archive digest mismatch")


def _retained(profile, record, destination):
    source = Path(record["source"])
    for root in map(Path, profile["archive"].get("independent_roots", ())):
        if worker_roots.overlaps(profile, root):
            continue
        for path in (root / source.name, root):
            if any(
                evidence._overlap(path, other)
                for other in (source, destination, Path(profile["archive"]["mount"]), Path(profile["_state"]))
            ):
                continue
            try:
                transport.local(path)
                if (
                    not stat.S_ISDIR((path / ".git").lstat().st_mode)
                    or path.samefile(source)
                    or path.samefile(destination)
                    or queue_worker.activity(path)
                ):
                    continue
                files, stamps, _, git, mount = _inventory(path)
                if files == record["files"] and git == record["git"]:
                    return {
                        "path": str(path),
                        "inventory": queue_core._digest([mount, {str(p): s for p, s in stamps.items()}]),
                        "kind": "exact copy",
                    }
            except ERRORS:
                continue
    return None


def _compare(profile, record, destination, proof):
    files, _, _, git, _ = _inventory(destination)
    proof["git"] = git
    if files != record["files"]:
        proof["blockers"].append("file_mismatch")
    if git != record["git"]:
        expected = record["git"]
        if any(git["refs"].get(ref) != tip for ref, tip in expected["refs"].items()):
            proof["blockers"].append("missing_ref")
        if set(expected["objects"]) - set(git["objects"]):
            proof["blockers"].append("missing_object")
        proof["blockers"].append("git_mismatch")
    if proof["blockers"]:
        return
    if profile.get("_scratch_verify"):
        # A scratch check never probes the original worker or an independent copy.
        proof["retirement_blockers"].append("live_source_and_independent_copy_unchecked")
        return
    retained = _retained(profile, record, destination)
    try:
        source = _source(profile, record["identity"])[0]
        if any(record[k] != value for k, value in source.items()):
            raise ValueError("Changed source")
    except ERRORS:
        proof["retirement_blockers"].append("source_changed")
    if retained and _retained(profile, record, destination) == retained:
        proof["independent"] = retained
        proof["retained_copy_ids"].append(retained["inventory"])
    else:
        proof["retirement_blockers"].append("no_independent_copy")


def verify(manifest: dict, parts: list, destination: Path) -> dict:
    """Bind a signed record to the caller's trusted runtime profile, never one read from an archive."""
    proof = {
        "verified": False,
        "blockers": [],
        "retirement_blockers": [],
        "retained_copy_ids": [],
        "confirmed_reclaimed": 0,
    }
    try:
        profile, record = manifest["profile"], dict(manifest["record"])
        signature = record.pop("signature")
        with nas._access(profile) as (fd, key, access):
            if (
                not hmac.compare_digest(signature, nas._sign(record, key))
                or record["kind"] != "checkout"
                or record["status"] != "uploaded"
                or record["version"] != 1
                or not re.fullmatch("[a-f0-9]{32}", record["archive_id"])
                or record["access"] != access
            ):
                raise ValueError("Untrusted manifest or changed transport")
            if not parts or parts != [p["package"] for p in record["parts"]]:
                proof["blockers"].append("incomplete_parts")
                return proof
            proof.update(
                archive_id=record["archive_id"],
                archive_digest=queue_core._digest(record),
                files=record["files"],
                remote_default=record["remote_default"],
                checkpoints=record["checkpoints"],
            )
            parent = destination.parent
            queue_core._outside_repo(destination)
            queue_core._private(parent, directory=True)
            transport.local(parent)
            if os.path.lexists(destination) or not parent.is_relative_to(profile["_state"]):
                raise ValueError("Expected fresh destination under private state")
            with transport.directory(parent) as pin, tempfile.TemporaryDirectory(dir=parent) as tmp:
                mount = transport._mount(pin)
                nas._capacity(parent, record["files"])
                payload = Path(tmp) / "checkout.tar"
                _receive(fd, key, record, payload)
                with transport.directory(parent) as current:
                    if mount != transport._mount(current) or not os.path.samestat(
                        os.fstat(current), os.fstat(pin)
                    ):
                        raise ValueError("Changed restore directory")
                transport.extract_members(payload, destination, record["files"])
                _compare(profile, record, destination, proof)
                with nas._access(profile) as (current, _, after):
                    if access != after:
                        raise ValueError("Changed archive access")
                    for part in record["parts"]:
                        transport.remote(current, part["package"], part["stamp"])
                if not os.path.samestat(parent.lstat(), os.fstat(pin)):
                    raise ValueError("Changed restore directory")
        proof["verified"] = not proof["blockers"]
    except ERRORS:
        proof["blockers"].append("incomplete_or_unsafe_restore")
    return proof
