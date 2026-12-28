"""Explicit offline QCOW2 inspection and reversible current-state conversion."""
import ctypes
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import uuid
from pathlib import Path

import storage_transfer as transfer
from queue_disk_policy import HOLDS
from run_archive import digest as _hash
from run_archive import run_tool, volume
from storage_dependencies import add_dependency_args, dependency_evidence
from storage_space import measure
from storage_transfer import archive_file, restore_file, verified_digest


def register(sub):
    parser = sub.add_parser("qcow", help="Inspect or archive and flatten offline QCOW2 images")
    parser.add_argument("images", nargs="+", type=Path)
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--approve", help="Exact approval_digest from preview")
    parser.add_argument("--recover", action="store_true", help="Resolve interrupted installation")
    parser.add_argument("--stop-at", type=float, help="Archive deadline in Unix seconds")
    add_dependency_args(parser)


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def _closed(path):
    result = run_tool(["lsof", "-t", "--", str(path)], timeout=30)
    if result.returncode != 1 or result.stdout or result.stderr:
        raise ValueError(f"Image open or open-file check inconclusive: {path}")


def _identity(path, links=1):
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != links:
        raise ValueError(f"Expected standalone regular file: {path}")
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def _qemu(*args):
    result = run_tool(["qemu-img", *map(str, args)], timeout=86400, text=True)
    if result.returncode:
        raise ValueError(f"qemu-img {args[0]} failed: {result.stderr or result.stdout}")
    return result.stdout


def _info(path):
    # Reject backing chains, encryption and external data before opening via QEMU.
    with path.open("rb") as f:
        header = f.read(104)
    version = int.from_bytes(header[4:8], "big")
    if (len(header) < 104 or header[:4] != b"QFI\xfb" or version not in (2, 3)
            or any(header[8:20]) or any(header[32:36]) or (version == 3 and header[79] & 4)):
        raise ValueError(f"Expected self-contained unencrypted QCOW2 image: {path}")
    info = json.loads(_qemu("info", "--output=json", "-f", "qcow2", path))
    data = info["format-specific"]["data"]
    if (info.get("backing-filename") or info.get("dirty-flag") or info.get("encrypted")
            or data.get("data-file") or data.get("corrupt") or data.get("bitmaps")):
        raise ValueError(f"Unsafe or unsupported QCOW2 metadata: {path}")
    return {"virtual_bytes": info["virtual-size"], "snapshots": info.get("snapshots", [])}


def _dependencies(path, opts, snapshots=()):
    pins = opts.refresh_pins() if hasattr(opts, "refresh_pins") else opts.pin
    deps = dependency_evidence(path, opts.dev_root, opts.active, pins, snapshots=snapshots)
    for directory in path.parents:
        for marker in sorted(HOLDS):
            try:
                (directory / marker).lstat()
            except FileNotFoundError:
                continue
            deps["blockers"].append(str(directory / marker))
    return deps


def _inspect(path, opts):
    identity = _identity(path)
    _closed(path)
    info = _info(path)
    deps = _dependencies(path, opts, info["snapshots"])
    estimate = json.loads(_qemu("measure", "--output=json", "-f", "qcow2", "-O", "qcow2", path))
    if _identity(path) != identity:
        raise ValueError(f"Image changed during inspection: {path}")
    space = measure(path)
    private = space["private_bytes"]
    return {"path": str(path), "identity": identity, "space": space,
            "estimated_free_bytes_delta": None if private is None else private - estimate["required"],
            "dependencies": deps, "estimated_compact_bytes": estimate["required"], **info}


def _stable(path, row):
    if _identity(path) != row["identity"]:
        raise ValueError(f"Image changed: {path}")
    _closed(path)


def _space(directory, size):
    if shutil.disk_usage(directory).free < size:
        raise ValueError(f"Need {size} free bytes in {directory}")


def _check(path):
    _qemu("check", "-f", "qcow2", path)


def _compare(original, compact, row):
    if _info(compact) != {"virtual_bytes": row["virtual_bytes"], "snapshots": []}:
        raise ValueError(f"Replacement size or snapshot mismatch: {compact}")
    _check(compact)
    _qemu("compare", "-f", "qcow2", "-F", "qcow2", original, compact)


def _archive(path, row, store, opts, verifier):
    _stable(path, row)
    transfer._deadline(opts.stop_at)
    _check(path)
    receipt = archive_file(path, store, stop_at=opts.stop_at, verifier=verifier)
    deadline = {"stop_at": opts.stop_at} if opts.stop_at is not None else {}
    receipt_hash = _hash(receipt)
    digest = verified_digest(receipt, path, verifier=verifier, **deadline)
    transfer._deadline(opts.stop_at)
    if verifier and hasattr(verifier, "restore_test"):
        verifier.restore_test(receipt, digest, row, **deadline)
    else:
        _restore_test(receipt, digest, row, store, **deadline)
    _stable(path, row)
    transfer._deadline(opts.stop_at)
    return {"receipt": str(receipt), "original": digest, "receipt_hash": receipt_hash}


def _restore_test(receipt, digest, row, store, **deadline):
    _space(store, row["identity"][2])
    with tempfile.TemporaryDirectory(dir=store) as scratch:
        copy = Path(scratch) / "restored.qcow2"
        restore_file(receipt, copy, **deadline)
        transfer._deadline(deadline.get("stop_at"))
        if _hash(copy) != digest or _info(copy)["snapshots"] != row["snapshots"]:
            raise ValueError(f"Archive restore mismatch: {receipt}")
        _check(copy)


def _siblings(path, token):
    base = f".{path.name}.{token}"
    return path.with_name(base + ".original"), path.with_name(base + ".compact")


def _prepare(path, row, candidate, owned, stop_at):
    _stable(path, row)
    _space(path.parent, row["estimated_compact_bytes"])
    transfer._deadline(stop_at)
    with candidate.open("xb") as f:
        owned[candidate] = os.fstat(f.fileno()).st_ino
        os.fchmod(f.fileno(), 0o600)
    _qemu("convert", "-f", "qcow2", "-O", "qcow2", path, candidate)
    transfer._deadline(stop_at)
    if _identity(candidate)[1] != owned[candidate]:
        raise ValueError("Candidate replaced during conversion")
    source = path.stat()
    if source.st_uid != candidate.stat().st_uid:
        raise ValueError("Only compact images owned by the current user")
    if source.st_gid != candidate.stat().st_gid:
        os.chown(candidate, -1, source.st_gid)
    if sys.platform == "darwin":
        # copyfile.h: COPYFILE_METADATA (ACL, stat, xattrs) | COPYFILE_NOFOLLOW.
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.copyfile(os.fsencode(path), os.fsencode(candidate), None, 7 | (3 << 18)):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), path)
    else:
        shutil.copystat(path, candidate)
        if hasattr(os, "listxattr"):
            for name in os.listxattr(path):
                if os.getxattr(path, name) != os.getxattr(candidate, name):
                    raise ValueError("Extended attribute mismatch")
    if candidate.stat().st_mode != source.st_mode:
        raise ValueError("Image permissions changed")
    _compare(path, candidate, row)
    transfer._deadline(stop_at)
    with candidate.open("rb") as f:
        os.fsync(f.fileno())
    return _hash(candidate)


def _sync(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _marker(path):
    return path.with_name(f".{path.name}.qcow-install.json")


def _journal(path, transaction):
    data = json.dumps({"transaction": transaction, "digest": _digest(transaction)}).encode()
    if not transaction["committed"]:
        with transfer._publish(path) as stream:
            stream.write(data)
    else:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            try:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(stream.name, path)
            finally:
                Path(stream.name).unlink(missing_ok=True)
    _sync(path.parent)


def _read_journal(path):
    if _identity(path)[2] > 1024 * 1024:
        raise ValueError("Oversized recovery journal")
    record = json.loads(path.read_text())
    if (not isinstance(record, dict) or not isinstance(record.get("transaction"), dict)
            or record.get("digest") != _digest(record["transaction"])):
        raise ValueError("Invalid recovery journal")
    return record["transaction"]


def _check_archives(tx, verifier, stop_at):
    # Recheck every sealed receipt and its chunks before releasing either original.
    store = Path(tx["store"])
    if list(map(str, volume(store))) != tx["volume"]:
        raise ValueError("Archive destination changed")
    for path, item in zip(tx["paths"], tx["items"]):
        transfer._deadline(stop_at)
        receipt = Path(item["receipt"])
        if receipt.parent.parent != store:
            raise ValueError("Unexpected receipt location")
        record = transfer._read(receipt)
        if record["sha256"] != item["original"] or record.get("source") != path:
            raise ValueError("Archive does not match original")
        for index, checksum in enumerate(record["chunks"]):
            transfer._deadline(stop_at)
            transfer._verify(transfer._part(receipt.parent, index), checksum, verifier)
        transfer._verify(receipt, item["receipt_hash"], verifier)
    transfer._deadline(stop_at)


def _state(paths, transaction, stop_at=None):
    if ([str(p) for p in paths] != transaction["paths"]
            or uuid.UUID(transaction["token"]).hex != transaction["token"]
            or len(transaction["items"]) != len(paths)):
        raise ValueError("Recovery journal does not match images")
    for path in paths[1:]:
        marker = _marker(path)
        if os.path.lexists(marker) and _read_journal(marker) != dict(transaction, committed=False):
            raise ValueError(f"Conflicting transaction at {path}")
    states = []
    for path, item in zip(paths, transaction["items"]):
        backup, candidate = _siblings(path, transaction["token"])
        transfer._deadline(stop_at)
        linked = backup.exists() and backup.samefile(path)
        _identity(path, 2 if linked else 1)
        _closed(path)
        installed = path.stat().st_ino == item["new_inode"]
        if not installed and path.stat().st_ino != item["old_inode"]:
            raise ValueError(f"Unexpected image identity: {path}")
        if _hash(path) != item["compact" if installed else "original"]:
            raise ValueError(f"Image modified after interruption: {path}")
        if transaction["committed"] and not installed:
            raise ValueError("Expected installed replacement")
        if installed and not transaction["committed"] and not backup.exists():
            raise ValueError(f"Missing rollback copy: {backup}")
        for sibling, key in ((candidate, "compact"), (backup, "original")):
            transfer._deadline(stop_at)
            if os.path.lexists(sibling):
                _identity(sibling, 2 if linked and sibling == backup else 1)
                _closed(sibling)
                expected_inode = item["old_inode" if sibling == backup else "new_inode"]
                if sibling.stat().st_ino != expected_inode or _hash(sibling) != item[key]:
                    raise ValueError(f"Changed recovery file: {sibling}")
        states.append(installed)
    return states


def _finish(paths, transaction, states):
    for path, installed, item in zip(paths, states, transaction["items"]):
        backup, candidate = _siblings(path, transaction["token"])
        for sibling, key in ((candidate, "new_inode"), (backup, "old_inode")):
            if os.path.lexists(sibling) and sibling.lstat().st_ino != item[key]:
                raise ValueError(f"Replaced recovery file: {sibling}")
        if installed and not transaction["committed"]:
            os.replace(backup, path)
        else:
            backup.unlink(missing_ok=True)
        candidate.unlink(missing_ok=True)
        _sync(path.parent)
    # The first image owns the commit decision. Remove that journal last.
    for path in reversed(paths):
        marker = _marker(path)
        if os.path.lexists(marker):
            if _read_journal(marker)["token"] != transaction["token"]:
                raise ValueError(f"Conflicting transaction at {path}")
            marker.unlink()
            _sync(path.parent)


def _install(paths, rows, tx, opts, verifier):
    _journal(_marker(paths[0]), tx)
    if len(paths) == 2:
        try:
            _journal(_marker(paths[1]), tx)
        except FileExistsError:
            # Another pair reserved the second image first. No swaps took place.
            if _read_journal(_marker(paths[0])) == tx:
                _marker(paths[0]).unlink()
                _sync(paths[0].parent)
            raise
    try:
        for path, row, item in zip(paths, rows, tx["items"]):
            backup, candidate = _siblings(path, tx["token"])
            _stable(path, row)
            if _dependencies(path, opts, row["snapshots"]) != row["dependencies"]:
                raise ValueError(f"Dependencies changed: {path}")
            if _identity(candidate)[1] != item["new_inode"]:
                raise ValueError(f"Staged image changed: {candidate}")
            _closed(candidate)
            transfer._deadline(opts.stop_at)
            os.link(path, backup)
            _sync(path.parent)
            os.replace(candidate, path)
            _sync(path.parent)
        for path, row in zip(paths, rows):
            backup, _ = _siblings(path, tx["token"])
            transfer._deadline(opts.stop_at)
            _compare(backup, path, row)
        # Check both full-file digests again before releasing either rollback copy.
        _state(paths, tx, opts.stop_at)
        _check_archives(tx, verifier, opts.stop_at)
    except Exception:
        _finish(paths, tx, _state(paths, tx))
        raise
    tx["committed"] = True
    _journal(_marker(paths[0]), tx)
    _finish(paths, tx, [True] * len(paths))


def _resolve(path):
    absolute = path.expanduser().absolute()
    if absolute.resolve(strict=True) != absolute:
        raise ValueError(f"Use a canonical path without links: {path}")
    return absolute


def command(opts, verifier=None):
    transfer._deadline(opts.stop_at)
    paths = [_resolve(p) for p in opts.images]
    if len(paths) not in (1, 2) or len(set(paths)) != len(paths):
        raise ValueError("Specify one image or two distinct images")
    journal = _marker(paths[0])
    tx = _read_journal(journal) if opts.recover else None
    rollback = opts.recover and not tx["committed"]
    store = _resolve(opts.destination) if opts.destination and not rollback else None
    plan = {"verify_host": getattr(opts, "verify_host", None),
            "remote_root": getattr(opts, "remote_root", None),
            "remote_cli": getattr(opts, "remote_cli", None),
            "dev_roots": [str(Path(p).expanduser().absolute()) for p in opts.dev_root],
            "destination": str(store) if store else None, "recover": opts.recover,
            "volume": list(map(str, volume(store))) if store else None}
    if opts.recover:
        if not rollback and (tx["volume"] != plan["volume"] or tx["store"] != str(store)):
            raise ValueError("Use the original archive destination to finish committed cleanup")
        plan.update(transaction=tx, installed=_state(paths, tx),
                    dependencies=[_dependencies(p, opts) for p in paths])
    else:
        if any(os.path.lexists(_marker(path)) for path in paths):
            raise ValueError("Interrupted installation. Preview with --recover first.")
        rows = [_inspect(path, opts) for path in paths]
        plan.update(images=rows, warning="All internal snapshots remain only in the archive. "
                    "Keep guests stopped. Historical scripts may rely on snapshot names.")
    transfer._deadline(opts.stop_at)
    plan["approval_digest"] = _digest(plan)
    if not opts.apply:
        print(json.dumps(plan, indent=2))
        return 0
    if (not store and not rollback) or opts.approve != plan["approval_digest"]:
        raise ValueError("Supply --destination and --approve with matching preview digest")
    if opts.recover:
        if any(deps["blockers"] for deps in plan["dependencies"]):
            raise ValueError("Resolve dependency blockers before recovery")
        if not rollback:
            _check_archives(tx, verifier, opts.stop_at)
        _finish(paths, tx, plan["installed"])
        print(json.dumps({"recovered": tx}))
        return 0
    if any(r["dependencies"]["blockers"] for r in rows):
        raise ValueError("Resolve dependency blockers before compaction")
    devices = {p.stat().st_dev: p.parent for p in paths}
    before = {dev: shutil.disk_usage(directory).free for dev, directory in devices.items()}
    items = [_archive(p, r, store, opts, verifier) for p, r in zip(paths, rows)]
    token = uuid.uuid4().hex
    tx = {"volume": plan["volume"], "store": str(store), "token": token, "paths": list(map(str, paths)), "items": items, "committed": False}
    owned = {}
    try:
        for path, row, item in zip(paths, rows, items):
            _, candidate = _siblings(path, token)
            item.update(compact=_prepare(path, row, candidate, owned, opts.stop_at),
                        old_inode=path.stat().st_ino, new_inode=candidate.stat().st_ino)
        transfer._deadline(opts.stop_at)
        if list(map(str, volume(store))) != plan["volume"]:
            raise ValueError("Archive destination changed")
        _install(paths, rows, tx, opts, verifier)
    finally:
        if not os.path.lexists(journal):
            for candidate, inode in owned.items():
                if os.path.lexists(candidate) and candidate.lstat().st_ino == inode:
                    candidate.unlink()
    after = [measure(p) for p in paths]
    delta = sum(shutil.disk_usage(directory).free - before[dev] for dev, directory in devices.items())
    print(json.dumps({"archives": items, "after": after, "observed_free_bytes_delta": delta,
                      "allocated_bytes_saved": sum(r["space"]["allocated_bytes"] for r in rows)
                      - sum(a["allocated_bytes"] for a in after)}, indent=2))
    return 0
