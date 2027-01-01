"""Publish and recover one authenticated, independently restorable directory."""

import hashlib
import hmac
import json
import os
import re
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import directory_evidence as evidence
import directory_verify
import inventory
import queue_archive as archive
import queue_archive_io as transport
import queue_batch
import queue_core
import run_archive
import ticket_review
from queue_disk_policy import ERRORS, row

FORMAT = "directory-v1"
RECORD_LIMIT = 64 << 10
CHUNK = 1 << 20
DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
RESTORE = "Preview restore-directory to a new private local destination, with exact or portable links."


def _checked(result):
    if result["holds"]:
        raise ValueError("; ".join(result["holds"]))
    return result


def _current(profile, source, fd):
    state = Path(profile["_state"])
    snapshot = _checked(evidence.inventory(source, profile))
    _relocate(snapshot["entries"], str(source))
    evidence.capacity(snapshot, state, state, fd)
    proof = _checked(directory_verify.inspect_source(source, snapshot, profile, scratch=state))
    binding = {
        "inventory": snapshot["manifest_digest"],
        "source_identity": snapshot["source_identity"],
        "source_stamps": queue_core._digest(snapshot["source_stamps"]),
        "external_links_digest": queue_core._digest(snapshot["external_links"]),
        "external_link_count": sum(snapshot["external_links"].values()),
        "verifier_digest": queue_core._digest(proof),
    }
    return snapshot, proof, binding


def _folder(state):
    folder = Path(state) / "directory_archives"
    if os.path.lexists(folder):
        queue_core._private(folder, directory=True)
        transport.local(folder)
    return folder


def _bounded(path, limit):
    queue_core._private(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or not os.path.samestat(before, path.lstat())
                or before.st_size > limit or before.st_uid != os.getuid()
                or before.st_nlink != 1 or before.st_mode & 0o077
                or transport._mount(fd)[3] not in transport.LOCAL):
            raise ValueError("Unsafe or oversized private directory record")
        data = stream.read(limit + 1)
        if (len(data) != before.st_size
                or run_archive.stamp(os.fstat(fd)) != run_archive.stamp(before)):
            raise ValueError("Private directory record changed")
    return data


def _receipt(profile, path, key, access, *, parse_catalog=False):
    folder = _folder(profile["_state"])
    if path != folder / f"{path.stem}.json" or not re.fullmatch("[0-9a-f]{32}", path.stem):
        raise ValueError("Expected a directory-v1 receipt in private queue storage")
    record = json.loads(_bounded(path, RECORD_LIMIT), object_pairs_hook=queue_core._unique)
    signature = record.pop("signature", "")
    if (record.get("version") != 1 or record.get("format") != FORMAT
            or not hmac.compare_digest(signature, archive._sign(record, key))
            or record.get("package") != path.stem + ".directory.gpg"
            or any(record[field] != access[field] for field in ("export", "destination", "directory", "key_id"))):
        raise ValueError("Invalid directory receipt, changed key or changed NAS destination")
    if record["status"] != "verified":
        raise ValueError("Incomplete directory archive. Inspect the queue journal and ciphertext.")
    return record, _catalog(path.with_suffix(".catalog"), record, parse=parse_catalog)


def _catalog(path, record, *, parse=False):
    data = _bounded(path, evidence.MAX_CATALOG)
    if len(data) != record["catalog_bytes"] or hashlib.sha256(data).hexdigest() != record["catalog_sha256"]:
        raise ValueError("Directory catalog authentication failed")
    if not parse:
        return None
    catalog = json.loads(data, object_pairs_hook=queue_core._unique)
    if (catalog["format"] != FORMAT or queue_core._digest(catalog["entries"]) != record["inventory"]
            or catalog["proof"]["source_root"] != record["source"]):
        raise ValueError("Directory catalog differs from its receipt")
    return catalog


def _offer(source, action, reason, access, **extra):
    item = archive._offer(source, action, reason, access, **extra)
    return dict(item, recovery=RESTORE, format=FORMAT,
                local_retirement_eligible=False, retirement_eligible=False)


def _drill_path(path):
    return path.with_suffix(".drill")


def _restore_drill(path, record, key):
    """Return only authenticated, receipt-bound success from the verifier."""
    try:
        check = json.loads(_bounded(_drill_path(path), RECORD_LIMIT), object_pairs_hook=queue_core._unique)
        signature = check.pop("signature", "")
        if (check["version"] == 1 and check["kind"] == "directory-restore-drill"
                and check["status"] == "verified"
                and check["receipt_digest"] == queue_core._digest(record)
                and record["updated_ns"] <= check["updated_ns"] <= time.time_ns()
                and check["mode"] in {"exact", "portable"}
                and re.fullmatch(r"[0-9a-f]{64}", check["restored_manifest_digest"])
                and hmac.compare_digest(signature, archive._sign(check, key))):
            return {"authenticated": True, "isolated": True, "receipt_digest": check["receipt_digest"],
                    "restored_at": check["updated_ns"] / 1e9}
    except (*ERRORS, KeyError, TypeError, AttributeError):
        pass
    return {}


def review(profile, fd, key, access):
    folder = _folder(profile["_state"])
    receipts = {}
    for path in sorted(folder.glob("*.json")):
        try:
            record, _ = _receipt(profile, path, key, access)
            transport.remote(fd, record["package"], record["stamp"])
            receipts.setdefault(record["source"], []).append((path, record))
        except (*ERRORS, KeyError, TypeError, AttributeError) as exc:
            yield row(path, "directory-receipt", "unknown", f"Cannot verify directory receipt. {exc}")

    observed = {}
    for entry in profile.get("directory_archives", ()):
        source = Path(entry["path"])
        try:
            _, proof, binding = _current(profile, source, fd)
            observed[str(source)] = {"path": str(source), "inventory": binding["inventory"],
                                     "source_binding": queue_core._digest(binding)}
            records = receipts.get(str(source), ())
            if archive.restore_only(profile) or any(
                (r["inventory"], r["source_binding"]) ==
                (binding["inventory"], observed[str(source)]["source_binding"]) for _, r in records
            ):
                continue
            reason = "Encrypt, publish and restore to verify. Retain the original."
            if proof["runnable"].get("hold"):
                reason += " " + proof["runnable"]["hold"]
            yield _offer(source, "archive-directory", reason, access, **binding, launch=proof["runnable"],
                         archive_status="pending", independent_recovery="pending",
                         restore_coverage=ticket_review.coverage(observed[str(source)], {}, {}))
        except ERRORS as exc:
            observed[str(source)] = {"path": str(source), "holds": ["source_unverified"]}
            if not archive.restore_only(profile):
                yield dict(row(source, "archive-directory", "unknown", f"Cannot archive directory. {exc}"),
                           restore_coverage=ticket_review.coverage(observed[str(source)], {}, {}))

    for source, records in receipts.items():
        for path, record in records:
            normalized = dict(record, authenticated=True, receipt_digest=queue_core._digest(record))
            drill = _restore_drill(path, record, key)
            coverage = ticket_review.coverage(observed.get(source, {"path": source}), normalized, drill)
            yield _offer(Path(source), "restore-directory", "Restore one verified directory to a new private path.",
                         access, identity=path.stem, receipt=str(path), receipt_digest=normalized["receipt_digest"],
                         archive_digest=record["ciphertext_sha256"], inventory=record["inventory"],
                         archive_status="verified", restore_coverage=coverage,
                         independent_recovery="verified" if coverage["independent"] else coverage["state"],
                         package=record["package"], launch=record["launch"], logical_bytes=record["logical_bytes"],
                         member_count=record["member_count"], catalog_bytes=record["catalog_bytes"])


def _copy(stream, output, size, expected):
    digest = hashlib.sha256()
    while size:
        block = stream.read(min(size, CHUNK))
        if not block:
            raise ValueError("Truncated directory payload")
        digest.update(block)
        output.write(block)
        size -= len(block)
    if digest.hexdigest() != expected:
        raise ValueError("Directory member checksum mismatch")


def _primary(name, entry):
    return entry.get("hardlink", name) == name


def _pack(source, snapshot, payload):
    with (evidence.pinned(source, snapshot) as root,
          payload.open("xb") as output):
        for name, entry in sorted(snapshot["entries"].items()):
            if entry["type"] != "file" or not _primary(name, entry):
                continue
            with evidence.member(root, snapshot, name) as fd, os.fdopen(os.dup(fd), "rb") as stream:
                _copy(stream, output, entry["size"], entry["sha256"])
                if stream.read(1):
                    raise ValueError("Directory source grew during staging")


def _relocate(entries, source):
    result = {}
    for name, entry in entries.items():
        target = entry.get("target", "")
        if target.startswith("/"):
            if target != source and not target.startswith(source + "/"):
                raise ValueError("Absolute directory link escapes its source")
            internal = target[len(source):].lstrip("/") or "."
            # Keep lexical components, including any symlink followed by '..'.
            target = "../" * (len(Path(name).parts) - 1) + internal
            result[name] = dict(entry, target=target, size=len(os.fsencode(target)))
        else:
            result[name] = entry
    for name, entry in result.items():
        if (entry["type"] == "symlink" and not _primary(name, entry)
                and entry["target"] != result[entry["hardlink"]]["target"]):
            raise ValueError("A shared symlink cannot preserve its hard-link group during relocation")
    return result


@contextmanager
def _directory_at(anchor, parts):
    fd = os.dup(anchor)
    try:
        for part in parts:
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _metadata(parent, name, entry):
    uid, gid = entry["uid"], entry["gid"]
    times = (entry["mtime_ns"], entry["mtime_ns"])
    if entry["type"] == "symlink":
        os.chown(name, uid, gid, dir_fd=parent, follow_symlinks=False)
        os.utime(name, ns=times, dir_fd=parent, follow_symlinks=False)
        return
    flags = DIR_FLAGS if entry["type"] == "directory" else os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name, flags, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if entry["type"] == "file" and not stat.S_ISREG(info.st_mode):
            raise ValueError("Restore member type changed during extraction")
        if (info.st_uid, info.st_gid) != (uid, gid):
            os.fchown(fd, uid, gid)
        os.fchmod(fd, stat.S_IMODE(entry["mode"]))
        os.utime(fd, ns=times)
        os.fsync(fd)
    finally:
        os.close(fd)


def _contents(payload, anchor, paths, entries):
    with payload.open("rb") as stream:
        for name, path in paths.items():
            entry = entries[name]
            if name == "." or not _primary(name, entry) or entry["type"] == "symlink":
                continue
            with _directory_at(anchor, path.parts[:-1]) as parent:
                if entry["type"] == "directory":
                    os.mkdir(path.name, mode=0o700, dir_fd=parent)
                elif entry["type"] == "file":
                    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                    fd = os.open(path.name, flags, 0o600, dir_fd=parent)
                    with os.fdopen(fd, "wb") as output:
                        _copy(stream, output, entry["size"], entry["sha256"])
                else:
                    raise ValueError("Unknown directory catalog entry")
        if stream.read(1):
            raise ValueError("Trailing directory payload")


def _links(anchor, paths, entries):
    for name, path in paths.items():
        entry = entries[name]
        if _primary(name, entry) and entry["type"] == "symlink":
            with _directory_at(anchor, path.parts[:-1]) as parent:
                os.symlink(entry["target"], path.name, dir_fd=parent)
    for name, path in paths.items():
        entry = entries[name]
        if not _primary(name, entry):
            leader = entry["hardlink"]
            if (leader == "." or entries.get(leader, {}).get("type") != entry["type"]
                    or not _primary(leader, entries[leader]) or entry["type"] == "directory"):
                raise ValueError("Invalid directory hard-link group")
            source = paths[leader]
            with _directory_at(anchor, source.parts[:-1]) as origin, _directory_at(anchor, path.parts[:-1]) as parent:
                os.link(source.name, path.name, src_dir_fd=origin, dst_dir_fd=parent, follow_symlinks=False)


def _extract(payload, root, entries):
    """Use a new private tree and open each parent without following links."""
    if (len(entries) > evidence.MAX_MEMBERS or entries["."]["type"] != "directory"
            or sum(e.get("size", 0) for e in entries.values() if e["type"] == "file") > evidence.MAX_BYTES):
        raise ValueError("Directory catalog exceeds extraction limits")
    paths = {name: transport._safe(name) for name in sorted(entries)}
    for path in paths.values():
        parent = entries.get(path.parent.as_posix(), {})
        if (len(path.parts) > evidence.MAX_DEPTH or parent.get("type") != "directory"
                or "hardlink" in parent):
            raise ValueError("Invalid directory catalog parent")
    root.mkdir(mode=0o700)
    anchor = os.open(root, DIR_FLAGS)
    try:
        _contents(payload, anchor, paths, entries)
        _links(anchor, paths, entries)
        for name in reversed(paths):
            path = paths[name]
            with _directory_at(anchor, path.parts[:-1]) as parent:
                _metadata(parent, path.name or ".", entries[name])
    finally:
        os.close(anchor)


def _compare(payload, root, catalog, scratch, *, portable, extract_to=None):
    proof, entries = catalog["proof"], catalog["entries"]
    source = proof["source_root"]
    if portable:
        entries = _relocate(entries, source)
    _extract(payload, extract_to or root, entries)
    actual = _checked(evidence.inventory(root, link_root=None if portable else source))
    if actual["entries"] != entries or actual["external_links"]:
        raise ValueError("Restored directory differs from its catalog")
    _checked(directory_verify.verify_restored(root, proof, snapshot=actual, scratch=scratch))
    return actual["manifest_digest"]


def _download(fd, key, record, work, notify):
    ciphertext = work / "readback.gpg"
    with archive._stage(notify, lambda: ciphertext.stat().st_size):
        transport.remote(fd, record["package"], record["stamp"], ciphertext)
    if (ciphertext.stat().st_size != record["ciphertext_bytes"]
            or run_archive.digest(ciphertext) != record["ciphertext_sha256"]):
        raise ValueError("Directory ciphertext checksum or length mismatch")
    payload = work / "readback.data"
    with archive._stage(notify, lambda: payload.stat().st_size):
        transport.crypt(key, ciphertext, payload, decrypt=True, output_limit=record["plaintext_bytes"] + 1)
    if (payload.stat().st_size != record["plaintext_bytes"]
            or run_archive.digest(payload) != record["plaintext_sha256"]):
        raise ValueError("Directory plaintext checksum or length mismatch")
    return payload


def _access_matches(profile, approved):
    with archive._access(profile) as (_, _, actual):
        if actual != approved:
            raise ValueError("Directory archive access changed")


def _check_expiry(profile):
    if time.time() > profile.get("_expires", float("inf")):
        raise ValueError("Directory approval expired")


def _validate_approval(profile):
    if profile.get("_revalidate"):
        profile["_revalidate"]()
    _check_expiry(profile)


def publish_verified(profile, item, notify):
    if archive.restore_only(profile):
        raise ValueError("Historical archive key access is restore only")
    state = Path(profile["_state"])
    source = Path(item["path"])
    with archive._access(profile) as (fd, key, access):
        if access != item["access"]:
            raise ValueError("Directory archive access changed")
        snapshot, proof, binding = _current(profile, source, fd)
        if any(item[k] != v for k, v in binding.items()):
            raise ValueError("Directory source or verifier evidence changed")
        return _publish(profile, item, notify, fd, key, state, source, snapshot, proof, binding)


def _publish(profile, item, notify, fd, key, state, source, snapshot, proof, binding):
    archive_id = item["archive_id"]
    if not re.fullmatch("[0-9a-f]{32}", archive_id):
        raise ValueError("Invalid planned directory archive ID")
    folder = _folder(state)
    receipt = folder / f"{archive_id}.json"
    catalog_path = receipt.with_suffix(".catalog")
    package = archive_id + ".directory.gpg"
    catalog = {"format": FORMAT, "proof": proof, "entries": snapshot["entries"], "external_links": snapshot["external_links"]}
    catalog_text = queue_core._json(catalog)
    if len(catalog_text) > evidence.MAX_CATALOG:
        raise ValueError("Directory catalog exceeds size limit")
    capacity = evidence.capacity(dict(snapshot, catalog_bytes=len(catalog_text)), state, state, fd)
    progress = profile.get("_archive_progress", lambda **fields: None)
    _validate_approval(profile)
    progress(archive_receipt=str(receipt), package=package, phase="directory-receipt")
    folder.mkdir(mode=0o700, exist_ok=True)
    _folder(state)
    receipt.touch(mode=0o600, exist_ok=False)
    record = dict(version=1, format=FORMAT, source=str(source), source_identity=snapshot["source_identity"],
                  inventory=snapshot["manifest_digest"], source_binding=queue_core._digest(binding), package=package,
                  catalog_sha256=hashlib.sha256(catalog_text.encode("ascii")).hexdigest(),
                  catalog_bytes=len(catalog_text), logical_bytes=snapshot["logical_bytes"],
                  member_count=len(snapshot["entries"]), launch=proof["runnable"], **item["access"])
    archive._save(receipt, record, "incomplete", key)
    queue_core._write(catalog_path, catalog)
    with tempfile.TemporaryDirectory(dir=state, prefix="directory-") as tmp:
        work = Path(tmp)
        payload = work / "payload.data"
        encrypted = work / "payload.gpg"
        with archive._stage(notify, lambda: payload.stat().st_size):
            _pack(source, snapshot, payload)
        record.update(plaintext_bytes=payload.stat().st_size, plaintext_sha256=run_archive.digest(payload))
        with archive._stage(notify, lambda: encrypted.stat().st_size):
            transport.crypt(key, payload, encrypted)
        payload.unlink()
        record.update(ciphertext_bytes=encrypted.stat().st_size, ciphertext_sha256=run_archive.digest(encrypted))
        archive._save(receipt, record, "incomplete", key)
        evidence.recheck(source, snapshot, profile)
        with archive._access(profile) as (current, _, access):
            if access != item["access"]:
                raise ValueError("Directory share changed before publication")
            _validate_approval(profile)
            progress(phase="directory-upload")
            record["stamp"] = archive._publish(current, package, encrypted)
        encrypted.unlink()
        archive._save(receipt, record, "incomplete", key)
        progress(phase="directory-readback")
        payload = _download(fd, key, record, work, notify)
        for mode in ("exact", "portable"):
            checked = work / mode
            checked.mkdir(mode=0o700)
            with archive._stage(notify, lambda: snapshot["logical_bytes"]):
                _compare(payload, checked / source.name, catalog, work, portable=mode == "portable")
        _access_matches(profile, item["access"])
        transport.remote(fd, package, record["stamp"])
        _catalog(catalog_path, record)
        _validate_approval(profile)
        # Source stamps can miss a same-size write on a coarse-clock filesystem.
        current = _checked(evidence.inventory(source, profile))
        if current != snapshot:
            raise ValueError("Directory source changed during archive verification")
        _check_expiry(profile)
        archive._save(receipt, record, "verified", key)
    peak = record["ciphertext_bytes"] + record["plaintext_bytes"] + 2 * snapshot["logical_bytes"]
    return {"source": str(source), "receipt": str(receipt), "catalog": str(catalog_path), "package": package,
                "status": "verified", "archive_status": "verified", "independent_recovery": "catalog_match",
                "local_retirement_eligible": False, "archive_digest": record["ciphertext_sha256"],
                "plaintext_digest": record["plaintext_sha256"], "ciphertext_bytes": record["ciphertext_bytes"],
                "scratch_reserved_bytes": capacity["scratch"], "scratch_peak_payload_bytes": peak}


def destination_location(profile, source, destination):
    path = evidence._canonical(str(destination))
    evidence._protect(path, profile, live=True)
    if (evidence._overlaps(path, Path(source)) or any(
            evidence._overlaps(path, Path(entry["path"])) for entry in profile.get("directory_archives", ()))):
        raise ValueError("Restore destination overlaps an archive source")
    state = Path(profile["_state"])
    inventory.guard_multica(state.parents[1] if state.parent.name == "queue" else state, path)
    queue_core._outside_repo(path)
    queue_core._private(path.parent, directory=True)
    if not os.access(path.parent, os.W_OK | os.X_OK):
        raise ValueError("Restore destination parent is not writable")
    transport.local(path.parent)
    if os.path.lexists(path):
        raise ValueError("Restore destination already exists")
    return queue_batch._location(path.parent)


def plan_restore(profile, offer, destination):
    location = destination_location(profile, offer["path"], destination)
    evidence.capacity(offer, destination.parent, Path(profile["_state"]), None)
    return location


def restore_directory(profile, item, destination, portable=False):
    destination = Path(destination)
    state = Path(profile["_state"])
    receipt = Path(item["receipt"])
    notify = profile.get("_staging")
    progress = profile.get("_archive_progress", lambda **fields: None)
    with archive._access(profile) as (fd, key, access):
        record, catalog = _receipt(profile, receipt, key, access, parse_catalog=True)
        if access != item["access"] or queue_core._digest(record) != item["receipt_digest"]:
            raise ValueError("Directory receipt or archive access changed")
        location = plan_restore(profile, item, destination)
        if location != item["destination_parent"] or portable != (item["restore_mode"] == "portable"):
            raise ValueError("Directory restore parent or mode changed")
        _validate_approval(profile)
        progress(archive_receipt=str(receipt), package=record["package"],
                 destination=str(destination), phase="directory-readback")
        with tempfile.TemporaryDirectory(dir=state, prefix="directory-restore-") as tmp:
            work = Path(tmp)
            payload = _download(fd, key, record, work, notify)
            restored_manifest = _restore_output(profile, item, destination, portable, record, catalog, payload, work, progress)
        # An exact restore with absolute links can still reference the
        # original tree. Portable relocation removes those dependencies.
        isolated = portable or not any(entry.get("target", "").startswith("/")
                                       for entry in catalog["entries"].values())
        if isolated:
            archive._save(_drill_path(receipt), {
                "version": 1, "kind": "directory-restore-drill", "receipt_digest": queue_core._digest(record),
                "mode": item["restore_mode"], "restored_manifest_digest": restored_manifest,
            }, "verified", key)
    return {"restored": str(destination), "receipt": str(receipt), "status": "verified", "archive_status": "verified",
                "archive_digest": record["ciphertext_sha256"], "restore_mode": item["restore_mode"],
                "restored_manifest_digest": restored_manifest,
                "independent_recovery": "verified" if isolated else "catalog_match",
                "local_retirement_eligible": False}


def _restore_output(profile, item, destination, portable, record, catalog, payload, work, progress):
    parent = destination.parent
    with evidence._root(parent) as pinned:
        info = os.fstat(pinned)
        if [info.st_dev, info.st_ino] != item["destination_parent"]["identity"]:
            raise ValueError("Directory restore parent changed")
        progress(phase="directory-extract")
        with transport.private_stage(parent, pinned) as (temp, stage_fd):
            root = temp / Path(record["source"]).name
            pinned_root = Path(f"/proc/self/fd/{stage_fd}") / root.name
            progress(stage_path=str(temp))
            with archive._stage(profile.get("_staging"), lambda: record["logical_bytes"]):
                restored_manifest = _compare(payload, root, catalog, work, portable=portable, extract_to=pinned_root)
            tree = pinned_root.lstat()
            if not os.path.samestat(root.lstat(), tree):
                raise ValueError("Restore staging directory changed")
            with archive._access(profile) as (fd, key, access):
                current, _ = _receipt(profile, Path(item["receipt"]), key, access)
                if access != item["access"] or current != record:
                    raise ValueError("Directory restore receipt or access changed")
                transport.remote(fd, record["package"], record["stamp"])
            if destination_location(profile, record["source"], destination) != item["destination_parent"]:
                raise ValueError("Directory restore parent changed")
            _validate_approval(profile)
            progress(phase="directory-commit")
            os.fsync(stage_fd)
            transport.rename_new(stage_fd, root.name, pinned, destination.name)
            os.fsync(pinned)
            if not os.path.samestat(tree, destination.lstat()):
                raise ValueError("Directory restore moved during commit; inspect the action receipt")
            return restored_manifest
