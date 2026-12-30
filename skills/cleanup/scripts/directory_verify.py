"""Offline Git and publisher facts for a sealed directory. Never execute its code."""

import hashlib
import json
import os
import re
import selectors
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import checkout_evidence
import directory_evidence
import package_evidence
import queue_archive_io as transport
import queue_core
from queue_disk_policy import sensitive

GIT = Path("/usr/bin/git")
GPGV = Path("/usr/bin/gpgv")
MAX_OUTPUT = 32 << 20
MAX_GIT_ROOTS = 32
MAX_OBJECT_BYTES = 128 << 20
GIT_ENV = {
    "PATH": "/usr/bin:/bin",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_PROTOCOL_FROM_USER": "0",
    "LC_ALL": "C",
}
GIT_FLAGS = (
    "--no-lazy-fetch", "--no-optional-locks", "--no-replace-objects",
    "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
    "-c", "core.untrackedCache=false", "-c", "core.excludesFile=/dev/null",
    "-c", "core.attributesFile=/dev/null", "-c", "protocol.allow=never", "-c", "gc.auto=0",
)
STRUCTURAL_CONFIG = {
    "core.filemode": {"true", "false"}, "core.ignorecase": {"true", "false"},
    "core.symlinks": {"true", "false"}, "core.autocrlf": {"true", "false", "input"},
    "core.eol": {"lf", "crlf", "native"}, "core.repositoryformatversion": {"0", "1"},
    "core.checkstat": {"default", "minimal"}, "extensions.objectformat": {"sha1", "sha256"},
}
LFS_PREFIXES = (b"version https://git-lfs.github.com/spec/v1", b"version https://hawser.github.com/spec/v1")
BLOB_OVERLAP = max(directory_evidence.PRIVATE_KEY_OVERLAP, max(map(len, LFS_PREFIXES)) - 1)
SIGNATURE_FILES = {
    "release.tar", "release.tar.sig", "release-manifest.json", "release-manifest.json.sig", "publisher.asc",
}


def _trusted(executable):
    if executable.resolve(strict=True) != executable or not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError(f"Trusted {executable.name} verifier unavailable")
    for path in (executable, *executable.parents):
        info = path.lstat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError(f"Untrusted {executable.name} verifier")


def _run(command, scratch, *, input=b"", pass_fds=(), limit=MAX_OUTPUT, consume=None):
    """Bound both output pipes and wall time without writing untrusted logs."""
    env = dict(GIT_ENV, HOME=str(scratch), XDG_CONFIG_HOME=str(scratch), GNUPGHOME=str(scratch))
    deadline = time.monotonic() + 120
    with tempfile.TemporaryFile(dir=scratch) as data:
        data.write(input)
        data.seek(0)
        with subprocess.Popen(  # noqa: S603 - fixed trusted commands, isolated environment
            command, cwd=scratch, env=env, stdin=data, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, pass_fds=pass_fds,
        ) as process, selectors.DefaultSelector() as pipes:
            streams = {process.stdout: bytearray(), process.stderr: bytearray()}
            streamed = 0
            for stream in streams:
                pipes.register(stream, selectors.EVENT_READ)
            try:
                while pipes.get_map():
                    ready = pipes.select(max(0, deadline - time.monotonic()))
                    if not ready:
                        raise ValueError("Offline verifier timed out")
                    for key, _ in ready:
                        block = os.read(key.fd, 65536)
                        if not block:
                            pipes.unregister(key.fileobj)
                            continue
                        if time.monotonic() > deadline:
                            raise ValueError("Offline verifier time limit exceeded")
                        if key.fileobj is process.stdout and consume is not None:
                            streamed += len(block)
                            if streamed > limit:
                                raise ValueError("Offline verifier output limit exceeded")
                            consume(block)
                        else:
                            output = streams[key.fileobj]
                            output.extend(block)
                            if len(output) > min(limit, MAX_OUTPUT):
                                raise ValueError("Offline verifier output limit exceeded")
                code = process.wait(timeout=max(0, deadline - time.monotonic()))
            finally:
                if process.poll() is None:
                    process.kill()
    return code, bytes(streams[process.stdout]), bytes(streams[process.stderr])


def _git_roots(entries, kind):
    worktrees = {}
    bare_roots = set()
    for name, entry in entries.items():
        path = Path(name)
        if path.name == ".git" and ".git" not in path.parent.parts:
            if entry["type"] != "directory":
                raise ValueError("Git pointer or linked worktree is unsupported")
            worktrees[str(path.parent)] = (path, False)
        if path.name == "HEAD" and ".git" not in path.parent.parts and str(path.parent / "objects") in entries:
            bare_roots.add(path.parent)
    for bare in bare_roots:
        if str(bare) in worktrees:
            raise ValueError("Ambiguous Git roots in directory")
        worktrees[str(bare)] = (bare, True)
    if kind == "checkout" and "." not in worktrees:
        raise ValueError("Standalone Git root is missing")
    if len(worktrees) > MAX_GIT_ROOTS:
        raise ValueError("Directory contains too many Git roots")
    return worktrees


def _copy(root_fd, snapshot, name, destination):
    size = snapshot["entries"][name]["size"]
    remaining = size
    digest = hashlib.sha256()
    with directory_evidence.member(root_fd, snapshot, name) as source, os.fdopen(os.dup(source), "rb") as stream, \
            destination.open("xb") as target:
        while remaining:
            block = stream.read(min(1 << 20, remaining))
            if not block:
                raise ValueError("Git metadata changed while staging")
            digest.update(block)
            target.write(block)
            remaining -= len(block)
        if stream.read(1) or digest.hexdigest() != snapshot["entries"][name]["sha256"]:
            raise ValueError("Git metadata changed while staging")


def _stage_admin(source, snapshot, admin_path, temporary):
    entries = snapshot["entries"]
    admin = temporary / "git"
    admin.mkdir()
    for required in ("HEAD", "config", "objects", "refs"):
        expected = "file" if required in {"HEAD", "config"} else "directory"
        if entries.get(str(admin_path / required), {}).get("type") != expected:
            raise ValueError("Incomplete Git administration directory")
    staged = {}
    for name, entry in entries.items():
        path = Path(name)
        if path == admin_path or not path.is_relative_to(admin_path):
            continue
        relative = path.relative_to(admin_path)
        if (str(relative) in {
            "commondir", "gitdir", "info/grafts", "objects/info/alternates", "objects/info/http-alternates",
            "worktrees", "modules", "info/sparse-checkout",
        } or str(relative).endswith(".promisor")):
            raise ValueError("Git uses linked, redirected, partial or unsupported administration data")
        top = relative.parts[0]
        if top not in {"HEAD", "config", "objects", "refs", "logs", "packed-refs", "index", "shallow", "info"} \
                and not top.startswith("sharedindex."):
            continue
        if entry["type"] == "symlink":
            raise ValueError("Git administration symlinks are unsupported")
        staged[name] = (admin / relative, entry)
    if any(entries.get(str(admin_path / item), {}).get("size", 0) > MAX_OUTPUT
           for item in ("HEAD", "config", "shallow")):
        raise ValueError("Git administration metadata exceeds the read limit")
    usage = os.statvfs(temporary)
    needed = sum(entry.get("size", 0) + 8192 for _, entry in staged.values())
    if usage.f_bavail * usage.f_frsize < needed:
        raise ValueError("Insufficient private scratch space for offline Git verification")
    for name, (target, entry) in staged.items():
        if entry["type"] == "directory":
            target.mkdir()
        else:
            _copy(source, snapshot, name, target)
    return admin


def _config(admin, scratch, bare):
    config = admin / "config"
    code, records, error = _run([GIT, "config", "--null", "--no-includes", "--file", config, "--list"], scratch)
    if code or error:
        raise ValueError("Git configuration is invalid")
    projection = {"core": {"bare": "true" if bare else "false"}}
    for record in records.decode("utf-8").strip("\0").split("\0"):
        key, _, value = record.partition("\n")
        if (key.startswith(("include.", "includeif.", "credential.", "http.", "fsck.", "filter."))
                or key in {"core.worktree", "core.alternaterefscommand", "core.sparsecheckout",
                           "core.excludesfile", "core.attributesfile"}
                or key.endswith((".promisor", ".partialclonefilter"))):
            raise ValueError("Git configuration binds external, credential, filter or unsupported settings")
        if key.startswith("remote.") and key.endswith((".url", ".pushurl")) and "://" in value:
            url = urlsplit(value)
            if url.password is not None or url.query or url.fragment or (url.username and url.scheme in ("http", "https")):
                raise ValueError("Git remote configuration contains possible credentials")
        if key.startswith("extensions.") and key not in STRUCTURAL_CONFIG:
            raise ValueError("Git repository extension is unsupported")
        if key in STRUCTURAL_CONFIG:
            if value.lower() not in STRUCTURAL_CONFIG[key]:
                raise ValueError("Git structural configuration is unsupported")
            section, setting = key.split(".", 1)
            projection.setdefault(section, {})[setting] = value.lower()
    config.write_text("".join(
        f"[{section}]\n" + "".join(f"\t{key} = {value}\n" for key, value in settings.items())
        for section, settings in projection.items()
    ), encoding="ascii")


def _head(admin, refs, read):
    with (admin / "HEAD").open("rb") as stream:
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise ValueError("Unrecognized Git HEAD")
    raw = raw.decode("utf-8").rstrip("\n")
    if raw.startswith("ref: "):
        ref = raw[5:]
        read("check-ref-format", ref)
        if ref not in refs:
            if not ref.startswith("refs/heads/"):
                raise ValueError("Unrecognized unborn Git HEAD")
            return {"kind": "unborn", "ref": ref, "oid": None}
        return {"kind": "symbolic", "ref": ref, "oid": read("rev-parse", "--verify", "HEAD^{commit}").decode().strip()}
    oid = read("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    if raw != oid:
        raise ValueError("Unrecognized detached Git HEAD")
    return {"kind": "detached", "ref": None, "oid": oid}


def _check_tree(data, hash_bytes):
    position = 0
    while position < len(data):
        end = data.index(b"\0", position)
        mode, _, name = data[position:end].partition(b" ")
        if mode == b"160000" or name == b".gitmodules":
            raise ValueError("Git history contains an unsupported submodule")
        label = os.fsdecode(name).casefold()
        if not label.endswith(".app") and sensitive(label):
            raise ValueError("Git history contains a sensitive path")
        position = end + 1 + hash_bytes
    if position != len(data):
        raise ValueError("Invalid Git tree object")


class _BlobScan:
    """Check Git's batch framing and scan every blob without retaining its body."""

    def __init__(self, blobs):
        self.blobs = iter(blobs)
        self.expected = next(self.blobs, None)
        self.header = b""
        self.remaining = None
        self.tail = b""

    def consume(self, block):
        at = 0
        while at < len(block):
            if self.expected is None:
                raise ValueError("Git blob inventory changed")
            oid, size = self.expected
            if self.remaining is None:
                end = block.find(b"\n", at)
                expected_header = f"{oid} blob {size}".encode("ascii")
                if end < 0:
                    if not expected_header.startswith(self.header + block[at:]):
                        raise ValueError("Git blob inventory changed")
                    self.header += block[at:]
                    return
                if self.header + block[at:end] != expected_header:
                    raise ValueError("Git blob inventory changed")
                self.header = self.tail = b""
                self.remaining = size
                at = end + 1
            take = min(self.remaining, len(block) - at)
            if take:
                data = self.tail + block[at:at + take]
                if size - self.remaining == len(self.tail) and data.startswith(LFS_PREFIXES):
                    raise ValueError("Git history contains an unresolved LFS pointer")
                if directory_evidence.contains_private_key_marker(data):
                    raise ValueError("Git history contains private key material")
                self.tail = data[-BLOB_OVERLAP:]
                self.remaining -= take
                at += take
            if self.remaining == 0 and at < len(block):
                if block[at] != 10:
                    raise ValueError("Git blob inventory changed")
                self.remaining = None
                self.expected = next(self.blobs, None)
                at += 1


def _check_objects(read, objects, hash_bytes):
    content_bytes = sum(size + 128 for _, kind, size in objects if kind in {"blob", "tree"})
    if content_bytes > MAX_OBJECT_BYTES:
        raise ValueError("Git object checks exceed the offline read limit")
    blobs = [(oid, size) for oid, kind, size in objects if kind == "blob"]
    if blobs:
        scanner = _BlobScan(blobs)
        read("cat-file", "--batch", input="".join(f"{oid}\n" for oid, _ in blobs).encode("ascii"),
             limit=content_bytes, consume=scanner.consume)
        if scanner.expected is not None:
            raise ValueError("Git blob inventory changed")

    batch = []
    batch_bytes = 0
    for oid, kind, size in objects:
        if kind != "tree":
            continue
        if size > MAX_OUTPUT // 2:
            raise ValueError("Git tree checks exceed the offline read limit")
        batch.append((oid, kind, size))
        batch_bytes += size + 128
        if len(batch) >= 512 or batch_bytes >= MAX_OUTPUT // 4:
            _object_batch(read, batch, hash_bytes)
            batch.clear()
            batch_bytes = 0
    if batch:
        _object_batch(read, batch, hash_bytes)


def _object_batch(read, batch, hash_bytes):
    raw = read("cat-file", "--batch", input="".join(f"{oid}\n" for oid, _, _ in batch).encode("ascii"))
    at = 0
    for oid, kind, size in batch:
        header = f"{oid} {kind} {size}\n".encode("ascii")
        if raw[at:at + len(header)] != header:
            raise ValueError("Git object inventory changed")
        at += len(header)
        _check_tree(raw[at:at + size], hash_bytes)
        at += size + 1
    if at != len(raw):
        raise ValueError("Git object inventory changed")


def _reflogs(admin, admin_path, entries, hash_bytes):
    oid_size = hash_bytes * 2
    pattern = re.compile(rb"[0-9a-f]{%d}" % oid_size)
    zero = b"0" * oid_size
    roots, reflogs = set(), {}
    total = 0
    for item, entry in entries.items():
        path = Path(item)
        if entry["type"] != "file" or not path.is_relative_to(admin_path / "logs"):
            continue
        relative = str(path.relative_to(admin_path))
        total += entry["size"]
        if total > MAX_OUTPUT:
            raise ValueError("Git reflog inventory exceeds the read limit")
        reflogs[relative] = entry["sha256"]
        with (admin / relative).open("rb") as records:
            for record in records:
                old, new, _ = record.split(b" ", 2)
                for oid in (old, new):
                    if not pattern.fullmatch(oid):
                        raise ValueError("Git reflog contains a malformed object ID")
                    if oid != zero:
                        roots.add(oid)
    return reflogs, b"".join(oid + b"\n" for oid in sorted(roots))


def _checkout(source, snapshot, name, admin_path, bare, scratch):
    admin = _stage_admin(source, snapshot, admin_path, scratch)
    _config(admin, scratch, bare)
    with directory_evidence.member(source, snapshot, name, directory=True) as tree:
        def read(*args, input=b"", notices=False, limit=MAX_OUTPUT, consume=None):
            worktree = [] if bare else ["--work-tree", f"/proc/self/fd/{tree}"]
            code, data, error = _run(
                [GIT, *GIT_FLAGS, "--git-dir", admin, *worktree, *args],
                scratch, input=input, pass_fds=(tree,), limit=limit, consume=consume,
            )
            allowed = (b"notice: HEAD points to an unborn branch ", b"notice: No default references")
            if code or any(not notices or not line.startswith(allowed) for line in error.splitlines()):
                raise ValueError(f"Offline Git {args[0]} check failed")
            return data

        ref_records = read("for-each-ref", "--format=%(refname)%09%(objectname)%09%(symref)").decode().splitlines()
        refs = {ref: {"oid": oid, "target": target} for ref, oid, target in (line.split("\t") for line in ref_records)}
        head = _head(admin, refs, read)
        records = read("cat-file", "--batch-all-objects", "--batch-check=%(objectname) %(objecttype) %(objectsize)")
        objects = [(oid, kind, int(size)) for oid, kind, size in (line.split() for line in records.decode().splitlines())]
        object_format = read("rev-parse", "--show-object-format").strip()
        if object_format not in (b"sha1", b"sha256"):
            raise ValueError("Git object format is unsupported")
        hash_bytes = 20 if object_format == b"sha1" else 32
        _check_objects(read, objects, hash_bytes)
        read("fsck", "--full", "--strict", "--no-progress", notices=True)
        shallow = admin / "shallow"
        boundaries = sorted(shallow.read_text(encoding="ascii").splitlines()) if shallow.exists() else []
        reflogs, reflog_roots = _reflogs(admin, admin_path, snapshot["entries"], hash_bytes)
        reachable = sorted(read("rev-list", "--objects", "--no-object-names", "--all", "--reflog", "--stdin",
                                *([head["oid"]] if head["oid"] else []), input=reflog_roots).splitlines())
        index, status = b"", b""
        if not bare:
            index = read("ls-files", "--stage", "-z")
            if any(metadata[0] == "160000" for _, metadata in checkout_evidence._entries(os.fsdecode(index))):
                raise ValueError("Git index contains an unsupported submodule")
            status = read("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching",
                          "--ignore-submodules=all")
        raw_index = snapshot["entries"].get(str(admin_path / "index"), {}).get("sha256")
        return {"head": head, "refs": refs, "index": raw_index, "index_entries": hashlib.sha256(index).hexdigest(),
                "status": hashlib.sha256(status).hexdigest(), "object_format": object_format.decode(),
                "objects": {"count": len(objects), "digest": queue_core._digest(sorted(objects))},
                "shallow": boundaries, "reflogs": reflogs,
                "reflog_reachability": hashlib.sha256(b"\n".join(reachable)).hexdigest(), "fsck": True}


def _worktree_dependencies(source, snapshot):
    for name, entry in snapshot["entries"].items():
        path = Path(name)
        if path.name == ".gitmodules":
            raise ValueError("Git submodules are unsupported")
        if ".git" in path.parts or entry["type"] != "file" or not 0 < entry["size"] <= 1024:
            continue
        with directory_evidence.member(source, snapshot, name) as fd:
            if os.read(fd, 1024).startswith(LFS_PREFIXES):
                raise ValueError("Working tree contains an unresolved LFS pointer")


def _verify_signature(source, snapshot, name, scratch, keyring, expected):
    with directory_evidence.member(source, snapshot, name) as body, \
            directory_evidence.member(source, snapshot, name + ".sig") as signature:
        code, messages, _ = _run(
            [GPGV, "--homedir", scratch, "--status-fd", "1", "--keyring", keyring,
             f"/proc/self/fd/{signature}", f"/proc/self/fd/{body}"], scratch, pass_fds=(signature, body), limit=65536,
        )
    valid, invalid = [], {"BADSIG", "ERRSIG", "NO_PUBKEY", "REVKEYSIG", "EXPSIG", "EXPKEYSIG", "KEYEXPIRED", "SIGEXPIRED"}
    for line in messages.decode("utf-8").splitlines():
        if not line.startswith("[GNUPG:] "):
            continue
        status, *fields = line.removeprefix("[GNUPG:] ").split()
        if status in invalid:
            raise ValueError("Release signature is expired, revoked or invalid")
        if status == "VALIDSIG":
            valid.append(fields[9] if len(fields) > 9 else fields[0])
    if code or valid != [expected]:
        raise ValueError("Release signature does not match the pinned publisher")


def _signed_release(source, snapshot, fingerprint, scratch):
    entries = snapshot["entries"]
    if any(entries.get(name, {}).get("type") != "file" for name in SIGNATURE_FILES):
        raise ValueError("Unsupported signed release layout")
    for name in SIGNATURE_FILES - {"release.tar"}:
        if not 0 < entries[name]["size"] <= 65536:
            raise ValueError("Signed release metadata exceeds the read limit")
    _trusted(transport.GPG)
    _trusted(GPGV)
    with directory_evidence.member(source, snapshot, "publisher.asc") as fd:
        key = os.read(fd, 65537)
    if not key.startswith(b"-----BEGIN PGP PUBLIC KEY BLOCK-----"):
        raise ValueError("Unsupported publisher key format")
    code, payload, _ = _run([transport.GPG, "--no-options", "--batch", "--no-tty", "--dearmor"], scratch,
                           input=key, limit=65536)
    if code or not payload:
        raise ValueError("Publisher public key could not be read")
    keyring = scratch / "publisher.gpg"
    keyring.write_bytes(payload)
    expected = fingerprint.upper()
    for name in ("release.tar", "release-manifest.json"):
        _verify_signature(source, snapshot, name, scratch, keyring, expected)
    with directory_evidence.member(source, snapshot, "release-manifest.json") as fd:
        manifest = json.loads(os.read(fd, 65537), object_pairs_hook=queue_core._unique)
    archive_digest = entries["release.tar"]["sha256"]
    if (not isinstance(manifest, dict) or type(manifest.get("version")) is not int
            or manifest != {"version": 1, "archive": "release.tar", "sha256": archive_digest}):
        raise ValueError("Signed manifest does not bind the release archive")
    return {"requested": True, "verified": True, "fingerprint": expected, "archive_sha256": archive_digest,
            "manifest_sha256": entries["release-manifest.json"]["sha256"]}


def inspect_source(root, inventory, policy, *, scratch=None):
    """Derive independent Git, publisher and runner facts from an exact inventory."""
    root = Path(root)
    result = {
        "version": 1, "source_root": str(root), "policy": {}, "git": {},
        "signatures": {"requested": False, "verified": False}, "holds": [],
        "runnable": {"package": False, "launched": False, "ready": False, "retirement_eligible": False},
    }
    if inventory.get("holds"):
        result["holds"].extend(inventory["holds"])
        return result
    try:
        if "directory_archives" in policy:
            policy = directory_evidence.enrollment(root, policy)
        kind = policy["kind"]
        if kind not in ("checkout", "release"):
            raise ValueError("Unknown directory evidence kind")
        fingerprint = policy.get("publisher_fingerprint")
        result["policy"] = {"kind": kind}
        if fingerprint is not None:
            result["signatures"]["requested"] = True
            if (kind != "release" or not isinstance(fingerprint, str)
                    or not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", fingerprint)):
                raise ValueError("An independently pinned release publisher fingerprint is required")
            result["policy"]["publisher_fingerprint"] = fingerprint.upper()
        files = inventory["entries"]
        package = package_evidence.is_package({root.name if name == "." else name: entry
                                               for name, entry in files.items() if ".git" not in Path(name).parts})
        result["runnable"]["package"] = package
        if package:
            result["runnable"]["hold"] = package_evidence.RUNNER_HOLD
        repositories = _git_roots(files, kind)
        scratch_parent = Path(scratch if scratch is not None else tempfile.gettempdir()).resolve(strict=True)
        if scratch_parent.is_relative_to(root):
            raise ValueError("Offline verification scratch must be outside the directory source")
        transport.local(scratch_parent)
        with tempfile.TemporaryDirectory(dir=scratch_parent) as folder:
            temporary = Path(folder)
            with directory_evidence.pinned(root, inventory) as source:
                if repositories:
                    _trusted(GIT)
                    _worktree_dependencies(source, inventory)
                    for name, (admin, bare) in sorted(repositories.items()):
                        with tempfile.TemporaryDirectory(dir=temporary) as git_scratch:
                            result["git"][name] = _checkout(source, inventory, name, admin, bare, Path(git_scratch))
                if fingerprint is not None:
                    result["signatures"] = _signed_release(source, inventory, fingerprint, temporary)
        directory_evidence.recheck(root, inventory)
    except ValueError as exc:
        # Tool output, paths and contents are never used in verifier failures.
        result["holds"].append(str(exc) if type(exc) is ValueError else "Malformed directory or signature evidence")
    except (KeyError, OSError, RuntimeError, subprocess.SubprocessError, TypeError):
        result["holds"].append("Offline directory verification is unavailable or incomplete")
    return result


def verify_restored(root, evidence, *, snapshot=None, scratch=None):
    """Repeat the offline checks on independent data and compare the sealed facts."""
    if evidence.get("version") != 1 or evidence.get("holds") or not evidence.get("policy"):
        return {"version": 1, "git": {}, "signatures": {}, "runnable": {"retirement_eligible": False},
                "holds": ["Complete source verification evidence is required"]}
    if snapshot is None:
        snapshot = directory_evidence.inventory(root, link_root=evidence["source_root"])
    actual = inspect_source(root, snapshot, evidence["policy"], scratch=scratch)
    if snapshot.get("external_links"):
        actual["holds"].append("Restored directory still shares external hard links")
    for fact in ("git", "signatures", "runnable"):
        if actual[fact] != evidence[fact]:
            actual["holds"].append(f"Restored {fact} evidence differs from the source")
    return actual
