"""Verified NAS copies and independent, separately approved restoration and retirement."""

import hashlib
import hmac
import os
import re
import shutil
import stat
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import inventory
import package_evidence
import queue_archive_io as transport
import queue_core
import queue_disk
import recovery
import run_archive
import worker_roots
from queue_archive_io import extract as _extract
from queue_archive_io import publish as _publish
from queue_archive_io import share as _share
from queue_disk_policy import ERRORS, HOLDS, Policy, row

LIMIT = run_archive.MAX_BYTES
RECOVERY = "Use restore-archive with this local receipt and key to create a new private copy."


def restore_only(profile):
    return "historical_key_file" in profile["archive"]


def _key_recovery(profile, access):
    confirmation = profile["archive"].get("key_recovery_confirmed") or {}
    return (not restore_only(profile) and confirmation.get("key_id") == access["key_id"]
            and 0 < confirmation.get("confirmed_at", 0) <= time.time())


@contextmanager
def _access(profile):
    config = profile["archive"]
    state = Path(profile["_state"])
    destination = Path(config["destination"])
    mount = Path(config["mount"])
    key_path = Path(config.get("historical_key_file", config["key_file"]))
    inventory.guard_multica(state.parents[1] if state.parent.name == "queue" else state, state, destination, key_path)
    if worker_roots.overlaps(profile, state, destination, key_path):
        raise ValueError("Archive access overlaps an enrolled worker")
    if mount not in destination.parents or key_path.is_relative_to(mount) or state.is_relative_to(mount):
        raise ValueError("Expected a dedicated NAS subdirectory and separate local key and state")
    for role in ("generated_roots", "managed_roots", "task_roots", "repositories"):
        if any(state.is_relative_to(p) or key_path.is_relative_to(p) for p in profile.get(role, ())):
            raise ValueError("Keep archive keys and private staging outside jobs and repositories")
    transport.check_tool()
    queue_core._outside_repo(state / "archives")
    queue_core._private(state, directory=True)
    transport.local(state)
    key = transport.private_key(key_path)
    with transport.directory(destination) as fd:
        identity = _share(config, fd)
        queue_core._private(destination, directory=True)
        info = os.fstat(fd)
        if (
            info.st_mode & 0o777 != 0o700
            or info.st_uid != os.getuid()
            or not os.access(destination, os.R_OK | os.W_OK | os.X_OK)
        ):
            raise ValueError("Expected private, writable NAS destination")
        yield (
            fd,
            key,
            {
                "mount": identity,
                "destination": str(destination),
                "directory": [info.st_dev, info.st_ino],
                "export": config["export"],
                "key_id": hashlib.sha256(key).hexdigest(),
            },
        )


def _capacity(state, files, fd=None):
    size = sum(entry["size"] for entry in files.values())
    if size > LIMIT:
        raise ValueError("Archive exceeds the 64 GiB limit")
    estimate = size + len(files) * 8192 + 1024**2
    if shutil.disk_usage(state).free < estimate * 3:
        raise ValueError("Insufficient local space to restore and compare")
    if fd is not None and shutil.disk_usage(fd).free < estimate:
        raise ValueError("Insufficient NAS capacity")


def _source(path, inventory, *, hashes=True):
    """Bound the whole tree before reading bytes. Match the disk policy's exact identities."""
    transport.local(path)
    files, stamps = {}, {}
    pending = [path]
    size = 0
    while pending:
        current = pending.pop()
        name = str(transport._safe(current.relative_to(path).as_posix()))
        info = current.lstat()
        queue_disk.check_entry(current, info)
        directory = stat.S_ISDIR(info.st_mode)
        if not directory:
            size += info.st_size
        if (
            len(stamps) >= run_archive.MAX_MEMBERS
            or size > LIMIT
            or not (directory or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1))
        ):
            raise ValueError("Unsupported file, link or archive size limit")
        stamps[current] = run_archive.stamp(info)
        files[name] = {
            "mode": info.st_mode,
            "mtime_ns": info.st_mtime_ns,
            "size": 0 if directory else info.st_size,
        }
        if directory:
            pending.extend(current.iterdir())
    if queue_core._digest({str(k): v for k, v in stamps.items()}) != inventory:
        raise ValueError("Source changed since dependency review")
    if hashes:
        for name, entry in files.items():
            item = path / name
            entry["sha256"] = None if stat.S_ISDIR(entry["mode"]) else queue_disk._digest(item, stamps[item])
    return files, stamps


def _independent(config, source, files, *, profile=None):
    """Accept an exact copy or an actual retained rebuild, never a claimed recipe."""
    for root in map(Path, config.get("independent_roots", ())):
        if worker_roots.overlaps(profile or {}, root):
            continue
        for path in (root / source.name, root):
            try:
                if (
                    path.is_relative_to(source)
                    or source.is_relative_to(path)
                    or path.is_relative_to(config["mount"])
                ):
                    continue
                transport.local(path)
                if not stat.S_ISREG((path / ".archive-ready").lstat().st_mode):
                    continue
                digest, _ = queue_disk._inventory(path)
                other, stamps = _source(path, digest)
                if (
                    other.keys() == files.keys()
                    and not path.samefile(source)
                    and all(
                        other[name][field] == entry[field]
                        for name, entry in files.items()
                        for field in ("sha256", "mode", "size")
                    )
                    and all(not p.samefile(source / p.relative_to(path)) for p in stamps)
                ):
                    return {
                        "path": str(path),
                        "inventory": digest,
                        "kind": "exact copy" if other == files else "verified rebuild",
                    }
            except ERRORS:
                continue
    return None


def _sign(record, key):
    return hmac.digest(key, queue_core._json(record).encode("ascii"), "sha256").hex()


def _save(path, record, status, key):
    record.update(status=status, updated_ns=time.time_ns())
    queue_core._write(path, dict(record, signature=_sign(record, key)))


def _load(path, key, access):
    record = queue_core._read(path)
    if (
        not re.fullmatch("[0-9a-f]{32}", path.stem)
        or not hmac.compare_digest(record.pop("signature", ""), _sign(record, key))
        or record["version"] != 1
        or record["package"] != path.stem + ".tar.gpg"
        or any(record[field] != access[field] for field in ("destination", "export", "key_id", "directory"))
    ):
        raise ValueError("Invalid archive receipt, changed key or changed NAS destination")
    return record


def _records(state):
    folder = state / "archives"
    if os.path.lexists(folder):
        queue_core._private(folder, directory=True)
        transport.local(folder)
        yield from sorted(folder.glob("*.json"))


def _offer(source, action, reason, access, **extra):
    item = row(source, action, "ready", reason, access=access, recovery=RECOVERY, **extra)
    item["action"] = action
    return item


def _review(profile, fd, key, access):
    state = Path(profile["_state"])
    eligible = {} if restore_only(profile) else {
        Path(item["path"]): item
        for item in queue_disk.generated(profile)
        if item["archive_eligible"] and not item["retained"]
    }
    covered = set()
    for path in _records(state):
        try:
            record = _load(path, key, access)
            source = Path(record["source"])
            if record["status"] == "incomplete":
                raise ValueError("Incomplete archive. Inspect local receipt and any partial upload.")
            transport.remote(fd, record["package"], record["stamp"])
            files = record["files"]
            _capacity(state, files)
            evidence = {
                "identity": path.stem,
                "receipt": str(path),
                "receipt_digest": queue_core._digest(record),
                "archive_digest": record["ciphertext_sha256"],
                "package": record["package"],
                "files": files,
            }
            yield _offer(
                source,
                "restore-archive",
                f"Restore a fresh copy under {state / 'restores'}",
                access,
                **evidence,
            )
            if record["status"] == "retiring":
                yield row(
                    path, "interrupted", "unknown", "Interrupted retirement. Inspect original and restore."
                )
            item = eligible.get(source)
            if (
                record["status"] != "verified"
                or not item
                or item["inventory"] != record["inventory"]
                or source in covered
            ):
                continue
            covered.add(source)
            if package_evidence.is_package(files):
                yield row(source, "package", "keep", package_evidence.RUNNER_HOLD)
                continue
            if not _key_recovery(profile, access):
                yield row(source, "retain", "keep", "Keep this run until the owner confirms independent key recovery.")
                continue
            independent = _independent(profile["archive"], source, files, profile=profile)
            if independent:
                retirement = _offer(
                    source,
                    "retire",
                    f"Reverify and remove this run. Keep {independent['path']}",
                    access,
                    independent=independent,
                    inventory=item["inventory"],
                    **evidence,
                )
                # The disk provider already counted the inspected allocation.
                retirement.update(volume=item["volume"], savings=item["bytes"], uncertainty=item["uncertainty"])
                yield retirement
            else:
                yield row(source, "retain", "keep", "Keep this run. No verified independent copy or rebuild.")
        except (*ERRORS, KeyError, TypeError) as exc:
            yield row(path, "archive-receipt", "unknown", f"Cannot verify receipt. {exc}")
    for source, item in eligible.items():
        if source in covered:
            continue
        try:
            files, _ = _source(source, item["inventory"], hashes=False)
            _capacity(state, files, fd)
            reason = "Encrypt, publish and restore to verify. Retain the original."
            if package_evidence.is_package(files):
                reason += " " + package_evidence.RUNNER_HOLD
            yield _offer(
                source,
                "archive",
                reason,
                access,
                files=files,
                inventory=item["inventory"],
            )
        except ERRORS as exc:
            yield row(source, "archive", "unknown", f"Cannot archive output. {exc}")


def scan(profile):
    if "archive" not in profile:
        return []
    try:
        with _access(profile) as (fd, key, access):
            import directory_archive

            rows = []
            state = Path(profile["_state"])
            namespaces = (
                (state / "archives", "archive-receipt", _review),
                (state / "directory_archives", "directory-receipt", directory_archive.review),
            )
            for folder, kind, provider in namespaces:
                try:
                    rows.extend(provider(profile, fd, key, access))
                except ERRORS as exc:
                    rows.append(row(folder, kind, "unknown", f"Archive receipt namespace unavailable. {exc}"))
            return rows
    except ERRORS as exc:
        return [
            row(
                Path(profile["archive"]["destination"]),
                "archive-access",
                "unknown",
                f"Archive unavailable. {exc}",
            )
        ]


def _eligible(profile, item):
    source = Path(item["path"])
    if not any(
        r["path"] == str(source)
        and r["archive_eligible"]
        and not r["retained"]
        and r["inventory"] == item["inventory"]
        for r in queue_disk.generated(profile)
    ):
        raise ValueError("Output no longer eligible for archive")
    return source


def _fresh(profile, item, expected=None):
    source = _eligible(profile, item)
    files, stamps = _source(source, item["inventory"])
    if expected is not None and files != expected:
        raise ValueError("Changed source")
    return files, stamps


@contextmanager
def _stage(notify, size):
    # A crash or exception between these writes leaves this stage's size unknown.
    if notify:
        notify(None)
    yield
    if notify:
        notify(size())


def _verify(fd, key, record, work, destination, notify=None):
    downloaded = work / "received.gpg"
    with _stage(notify, lambda: downloaded.stat().st_size):
        transport.remote(fd, record["package"], record["stamp"], downloaded)
    if run_archive.digest(downloaded) != record["ciphertext_sha256"]:
        raise ValueError("NAS checksum mismatch")
    payload = work / "restored.tar"
    with _stage(notify, lambda: payload.stat().st_size):
        transport.crypt(key, downloaded, payload, decrypt=True)
    if run_archive.digest(payload) != record["plaintext_sha256"]:
        raise ValueError("Plaintext checksum mismatch")
    with _stage(notify, lambda: sum(entry["size"] for entry in record["files"].values())):
        _extract(payload, destination, record["files"])
    transport.remote(fd, record["package"], record["stamp"])


def _recheck(profile, item, receipt, record):
    with _access(profile) as (fd, key, access):
        if item["access"] != access or _load(receipt, key, access) != record:
            raise ValueError("Changed archive access or receipt")
        transport.remote(fd, record["package"], record["stamp"])


def _archive(profile, item, fd, key, work):
    folder = work.parent / "archives"
    folder.mkdir(mode=0o700, exist_ok=True)
    queue_core._private(folder, directory=True)
    transport.local(folder)
    receipt = folder / (uuid.uuid4().hex + ".json")
    receipt.touch(mode=0o600, exist_ok=False)
    record = dict(
        version=1,
        source=item["path"],
        files=item["files"],
        inventory=item["inventory"],
        package=receipt.stem + ".tar.gpg",
        recovery=RECOVERY,
        **item["access"],
    )
    _save(receipt, record, "incomplete", key)
    source = Path(item["path"])
    record["files"], stamps = _fresh(profile, item)
    payload = work / "output.tar"
    encrypted = work / "encrypted.gpg"
    with _stage(profile.get("_staging"), lambda: payload.stat().st_size):
        transport.pack(source, payload, record["files"], stamps)
    record["plaintext_sha256"] = run_archive.digest(payload)
    with _stage(profile.get("_staging"), lambda: encrypted.stat().st_size):
        transport.crypt(key, payload, encrypted)
    payload.unlink()
    record["ciphertext_sha256"] = run_archive.digest(encrypted)
    _save(receipt, record, "incomplete", key)
    _eligible(profile, item)
    with _access(profile) as (current_fd, _, access):
        if access != item["access"]:
            raise ValueError("Archive destination changed before publication")
        record["stamp"] = _publish(current_fd, record["package"], encrypted)
    encrypted.unlink()
    _save(receipt, record, "incomplete", key)
    _verify(fd, key, record, work, work / "comparison", profile.get("_staging"))
    _fresh(profile, item, record["files"])
    _recheck(profile, item, receipt, record)
    _save(receipt, record, "verified", key)
    return {"receipt": str(receipt), "package": record["package"], "status": "verified",
            "archive_digest": record["ciphertext_sha256"], "files": record["files"]}


def _recover(profile, item, fd, key, work):
    receipt = Path(item["receipt"])
    record = _load(receipt, key, item["access"])
    if queue_core._digest(record) != item["receipt_digest"]:
        raise ValueError("Changed receipt")
    if item["action"] == "restore-archive":
        root = work.parent / "restores"
        root.mkdir(mode=0o700, exist_ok=True)
        queue_core._private(root, directory=True)
        transport.local(root)
        folder = root / uuid.uuid4().hex
        folder.mkdir(mode=0o700)
        destination = folder / "payload"
        _verify(fd, key, record, work, destination, profile.get("_staging"))
        _recheck(profile, item, receipt, record)
        return {"restored": str(destination), "receipt": str(receipt)}
    if package_evidence.is_package(record["files"]):
        raise ValueError(package_evidence.RUNNER_HOLD)
    if not _key_recovery(profile, item["access"]):
        raise ValueError("Retirement requires confirmed independent key recovery")
    _verify(fd, key, record, work, work / "comparison", profile.get("_staging"))
    if _independent(profile["archive"], Path(item["path"]), item["files"], profile=profile) != item["independent"]:
        raise ValueError("Independent copy or rebuild changed")
    _, stamps = _fresh(profile, item, record["files"])
    # Both trees can change while a large readback and comparison are running.
    _eligible(profile, item)
    retained = Path(item["independent"]["path"])
    transport.local(retained)
    if queue_disk._inventory(retained)[0] != item["independent"]["inventory"]:
        raise ValueError("Independent proof changed after comparison")
    _recheck(profile, item, receipt, record)
    record["independent"] = item["independent"]
    _save(receipt, record, "retiring", key)
    _recheck(profile, item, receipt, record)
    source = Path(item["path"])
    marker = source / ".archive-ready"

    def check_holds(path):
        if profile.get("_revalidate"):
            profile["_revalidate"]()
        if hashlib.sha256(transport.private_key(Path(profile["archive"]["key_file"]))).hexdigest() != item["access"]["key_id"]:
            raise ValueError("Archive key changed during retirement")
        policy = Policy(profile)
        policy.check(source, idle=True)
        # Recovery roots are deliberately pinned against mutation. Check read access separately.
        inventory.guard_multica(policy.state, retained)
        transport.local(retained)
        recovery._idle(retained)
        if (any(os.path.lexists(source / hold) for hold in HOLDS)
                or (path != source and run_archive.stamp(marker.lstat()) != stamps[marker])
                or time.time() > profile.get("_expires", float("inf"))):
            raise ValueError("Retirement hold, expiry or changed completion marker")

    def recheck_file(path):
        # Even after some unlinks, preserve every survivor on new ownership or writer evidence.
        check_holds(path)
        if queue_disk._inventory(retained)[0] != item["independent"]["inventory"]:
            raise ValueError("Changed recovery inventory")
        rel = path.relative_to(source)
        expected = record["files"][rel.as_posix()]["sha256"]
        if expected is not None:
            other = retained / rel
            retained_stamp = run_archive.stamp(other.lstat())
            if (queue_disk._digest(other, retained_stamp) != expected
                    or queue_disk._digest(path, stamps[path]) != expected):
                raise ValueError("Changed retirement file or recovery")
        # Inventory and hashing can outlast approval or a writer's idle period.
        if queue_disk._inventory(retained)[0] != item["independent"]["inventory"]:
            raise ValueError("Recovery changed during file verification")
        check_holds(path)
        if expected is not None and run_archive.stamp(other.lstat()) != retained_stamp:
            raise ValueError("Retained file replaced during verification")

    import build_retention

    build_retention.require(work.parent.parents[1], source, item.get("build_retention"),
                            families=profile.get("build_families", []))
    run_archive.remove_verified(stamps, state=work.parent.parents[1], recheck=recheck_file)
    _save(receipt, record, "retired", key)
    return {"receipt": str(receipt), "retired": item["path"], "confirmed_freed_bytes": None}


def apply(row, profile):
    """Coordinator authorizes a single action. Reconstruct its evidence here too."""
    if row["action"] in {"archive-directory", "restore-directory"}:
        import directory_archive

        if row["action"] == "archive-directory":
            return directory_archive.publish_verified(profile, row, profile.get("_staging"))
        return directory_archive.restore_directory(profile, row, row["destination"],
                                                   portable=row["restore_mode"] == "portable")
    if row["action"] == "retire":
        import build_retention

        build_retention.require(Path(profile["_state"]).parents[1], row["path"], row.get("build_retention"),
                                families=profile.get("build_families", []))
    with _access(profile) as (fd, key, access):
        for item in _review(profile, fd, key, access):
            if item["action"] and all(row.get(k) == v for k, v in item.items()):
                with tempfile.TemporaryDirectory(dir=profile["_state"]) as tmp:
                    if item["action"] == "archive":
                        return _archive(profile, item, fd, key, Path(tmp))
                    return _recover(profile, dict(item, build_retention=row.get("build_retention")),
                                    fd, key, Path(tmp))
    raise ValueError("Archive action unavailable or evidence changed")


def verify_checkout(profile, record, destination):
    """Bind a private signed receipt to trusted runtime settings. Never called on scan."""
    import checkout_archive

    try:
        parts = [part["package"] for part in record["parts"]]
    except (TypeError, KeyError):
        parts = []
    return checkout_archive.verify({"profile": profile, "record": record}, parts, destination)


def _checkout_folder(profile):
    folder = Path(profile["_state"]) / "checkout_archives"
    if ("archive" not in profile or restore_only(profile)
            or worker_roots.overlaps(profile, folder.parent)):
        raise ValueError("Expected private checkout archive storage outside workers")
    queue_core._outside_repo(folder)
    queue_core._private(folder, directory=True)
    transport.local(folder)
    return folder


def _checkout_record(folder, archive_id, key, access):
    if not re.fullmatch("[0-9a-f]{32}", archive_id):
        raise ValueError("Invalid checkout archive ID")
    record = queue_core._read(folder / (archive_id + ".json"))
    signature = record.pop("signature", "")
    if (not hmac.compare_digest(signature, _sign(record, key))
            or record.get("kind") != "checkout" or record.get("status") != "uploaded"
            or record.get("archive_id") != archive_id or record.get("version") != 1
            or record.get("access") != access):
        raise ValueError("Untrusted checkout receipt or changed archive access")
    return record, signature


def check_checkout(profile, archive_id):
    """Explicit scratch verification. Publish success only after cleanup and transport checks."""
    folder = _checkout_folder(profile)
    with _access(profile) as (_, key, access):
        record, signature = _checkout_record(folder, archive_id, key, access)
    path = folder / (archive_id + ".verified.json")
    check = {
        "version": 1,
        "kind": "checkout-check",
        "archive_id": archive_id,
        "archive_digest": queue_core._digest(record),
    }
    # Invalidate previous success before a new attempt, including on interruption.
    _save(path, check, "pending", key)
    with tempfile.TemporaryDirectory(dir=profile["_state"]) as scratch:
        proof = verify_checkout(dict(profile, _scratch_verify=True), dict(record, signature=signature),
                                Path(scratch) / "checkout")
    verified = proof["verified"] and proof["archive_digest"] == check["archive_digest"]
    _save(path, check, "verified" if verified else "failed", key)
    return {"archive_id": archive_id, "verified": verified, "blockers": proof["blockers"], "confirmed_reclaimed": 0}


def checkout_proofs(profile, rows):
    """Join prior scratch checks to this live inventory without restoring or writing."""
    import checkout_archive

    matched = {}
    try:
        folder = _checkout_folder(profile)
        with _access(profile) as (fd, key, access):
            for path in folder.glob("*.verified.json"):
                try:
                    check = queue_core._read(path)
                    signature = check.pop("signature")
                    if (not hmac.compare_digest(signature, _sign(check, key))
                            or check["kind"] != "checkout-check" or check["version"] != 1
                            or check["status"] != "verified" or path.name != check["archive_id"] + ".verified.json"):
                        continue
                    record, _ = _checkout_record(folder, check["archive_id"], key, access)
                    row = rows[record["identity"]]
                    if (row["incomplete"] or record["source"] != row["path"]
                            or not record["updated_ns"] <= check["updated_ns"] <= time.time_ns()
                            or check["archive_digest"] != queue_core._digest(record)
                            or record["inventory"] != row["archive_inventory"]
                            or record["git"] != checkout_archive._git(row)
                            or any(record[k] != row[k] for k in ("project_id", "issue_id", "run_id"))
                            or {name: f["sha256"] for name, f in record["files"].items() if f["sha256"]}
                            != {name: f["sha256"] for name, f in row["files"].items()}):
                        continue
                    for part in record["parts"]:
                        transport.remote(fd, part["package"], part["stamp"])
                    when = check["updated_ns"] / 1e9
                    if when > matched.get(row["identity"], {}).get("verified_at", 0):
                        matched[row["identity"]] = {
                            "verified": True,
                            "verified_at": when,
                            "archive_id": record["archive_id"],
                            "archive_digest": check["archive_digest"],
                        }
                except checkout_archive.ERRORS:
                    continue
    except checkout_archive.ERRORS:
        return
    for identity, proof in matched.items():
        rows[identity]["archive"] = proof
