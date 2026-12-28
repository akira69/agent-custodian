"""Resumable single-file transfers. Only receipt.json marks a complete archive."""

import ctypes
import errno
import hashlib
import json
import math
import os
import re
import stat
import sys
import tempfile
import time
import zlib
from contextlib import contextmanager
from pathlib import Path

import recovery
import run_archive

CHUNK_SIZE = 64 * 1024 * 1024
MAX_RECEIPT = 16 * 1024 * 1024


def _check(path, *, directory=False):
    run_archive.check_windows_path(path)
    if path.resolve(strict=True) != path.absolute() or ".." in path.parts:
        raise ValueError(f"Refusing linked or traversing path: {path}")
    info = path.lstat()
    if not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode):
        raise ValueError(f"Unexpected file type: {path}")
    return info


def _volume(destination, source_info):
    _check(destination, directory=True)
    identity = run_archive.volume(destination)
    if source_info.st_dev == identity[1]:
        raise ValueError("Choose a separate archive volume")
    return identity


def _commit(pending, path):
    # SMB servers may reject hardlinks. Use atomic no-replace renames where
    # available. Never fall back to a POSIX rename that can overwrite a file.
    if os.name == "nt":
        pending.rename(path)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(pending), os.fsencode(path)
    if sys.platform == "darwin":
        result = libc.renamex_np(src, dst, 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        os.link(pending, path)
        return
    if result:
        code = ctypes.get_errno()
        if code in (errno.ENOTSUP, errno.ENOSYS, errno.EINVAL):
            os.link(pending, path)
        else:
            raise OSError(code, os.strerror(code), path)


def _sync(directory):
    try:
        recovery._sync(directory)
    except OSError as error:
        # Some mounted shares support file fsync only.
        if error.errno not in (errno.ENOTSUP, errno.EINVAL):
            raise


@contextmanager
def _publish(path, *, expected=None, verifier=None):
    """Sync before publication. A crash can leave only an ignored temp file."""
    _check(path.parent, directory=True)
    if os.path.lexists(path):
        raise FileExistsError(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            if expected is not None:
                _verify(pending, expected, verifier)
            _commit(pending, path)
            _sync(path.parent)
        finally:
            stream.close()
            pending.unlink(missing_ok=True)


def _deadline(stop_at):
    if stop_at is not None:
        if not math.isfinite(stop_at):
            raise ValueError("Expected a finite Unix timestamp")
        if time.time() >= stop_at:
            raise TimeoutError("Transfer paused. Repeat with a later deadline to resume.")


def _part(folder, index):
    return folder / f"{index:08d}.zlib"


def _verify(path, expected, verifier):
    before = run_archive.stamp(_check(path))
    if (verifier or run_archive.digest)(path) != expected or run_archive.stamp(_check(path)) != before:
        raise ValueError(f"Archive verification failed: {path}")


def _transfer(source, folder, info, size, verifier, stop_at=None, *, upload_volume=None):
    """Rebuild expected compressed hashes from local bytes, never trust a partial."""
    digest = hashlib.sha256()
    chunks = []
    with source.open("rb") as stream:
        # Path and handle timestamps may differ on Windows. Bind identity across
        # APIs, then compare each full metadata stamp against its own baseline.
        opened = os.fstat(stream.fileno())
        if (not os.path.samestat(opened, info) or opened.st_size != info.st_size
                or run_archive.stamp(_check(source)) != run_archive.stamp(info)):
            raise ValueError("Source changed before opening")
        for index in range((info.st_size + size - 1) // size):
            _deadline(stop_at)
            block = stream.read(size)
            digest.update(block)
            packed = zlib.compress(block, 1)
            checksum = hashlib.sha256(packed).hexdigest()
            path = _part(folder, index)
            if upload_volume is not None and not os.path.lexists(path):
                if _volume(folder.parent, info) != upload_volume:
                    raise ValueError("Archive volume changed")
                with _publish(path) as out:
                    out.write(packed)
            _verify(path, checksum, verifier)
            chunks.append(checksum)
        if run_archive.stamp(os.fstat(stream.fileno())) != run_archive.stamp(opened):
            raise ValueError("Open source changed during transfer")
    _deadline(stop_at)
    if run_archive.stamp(_check(source)) != run_archive.stamp(info):
        raise ValueError("Source changed during transfer")
    return {"version": 1, "source": str(source.absolute()), "size": info.st_size,
            "sha256": digest.hexdigest(), "chunk_size": size, "chunks": chunks}


def archive_file(source: Path, destination: Path, *, stop_at=None, verifier=None) -> Path:
    info = _check(source)
    identity = _volume(destination, info)
    key = json.dumps([str(source.absolute()), run_archive.stamp(info), CHUNK_SIZE]).encode()
    folder = destination / ("file-" + hashlib.sha256(key).hexdigest())
    folder.mkdir(mode=0o700, exist_ok=True)
    if _check(folder, directory=True).st_dev != destination.stat().st_dev:
        raise ValueError("Nested archive mount")
    _sync(destination)
    receipt = folder / "receipt.json"
    complete = os.path.lexists(receipt)
    record = _transfer(source, folder, info, CHUNK_SIZE, verifier, stop_at,
                       upload_volume=None if complete else identity)
    if _volume(destination, info) != identity:
        raise ValueError("Archive volume changed")
    encoded = json.dumps(record).encode()
    if len(encoded) > MAX_RECEIPT:
        raise ValueError("Archive receipt too large")
    if not complete:
        with _publish(receipt, expected=hashlib.sha256(encoded).hexdigest(), verifier=verifier) as out:
            out.write(encoded)
    if _read(receipt) != record:
        raise ValueError("Receipt readback mismatch")
    return receipt


def _read(receipt):
    if receipt.name != "receipt.json" or _check(receipt).st_size > MAX_RECEIPT:
        raise ValueError("Invalid receipt path or size")
    with receipt.open("rb") as stream:
        record = json.loads(stream.read(MAX_RECEIPT + 1))
    if not isinstance(record, dict) or record.get("version") != 1:
        raise ValueError("Invalid transfer receipt")
    size, chunk, chunks = (record.get(key) for key in ("size", "chunk_size", "chunks"))
    if (type(size) is not int or size < 0 or type(chunk) is not int or not 0 < chunk <= CHUNK_SIZE
            or not isinstance(chunks, list) or len(chunks) != (size + chunk - 1) // chunk
            or any(not isinstance(h, str) or not re.fullmatch("[0-9a-f]{64}", h)
                   for h in [record.get("sha256"), *chunks])):
        raise ValueError("Invalid transfer metadata")
    return record


def verified_digest(receipt: Path, source: Path, *, verifier=None, stop_at=None) -> str:
    record = _read(receipt)
    info = _check(source)
    destination = receipt.parent.parent
    identity = _volume(destination, info)
    if (receipt.parent.stat().st_dev != destination.stat().st_dev
            or record.get("source") != str(source.absolute()) or record["size"] != info.st_size
            or _transfer(source, receipt.parent, info, record["chunk_size"], verifier, stop_at) != record
            or _volume(destination, info) != identity or _read(receipt) != record):
        raise ValueError("Source or archive mismatch")
    return record["sha256"]


def restore_file(receipt: Path, output: Path, *, verifier=None, stop_at=None) -> None:
    record = _read(receipt)
    digest = hashlib.sha256()
    size = record["chunk_size"]
    with _publish(output) as stream:
        for index, checksum in enumerate(record["chunks"]):
            _deadline(stop_at)
            path = _part(receipt.parent, index)
            _check(path)
            with path.open("rb") as part:
                packed = part.read(size * 2 + 128)
                if part.read(1):
                    raise ValueError(f"Oversized archive chunk: {path}")
            if hashlib.sha256(packed).hexdigest() != checksum:
                raise ValueError(f"Corrupt archive chunk: {path}")
            if verifier:
                _verify(path, checksum, verifier)
            decoder = zlib.decompressobj()
            expected = min(size, record["size"] - index * size)
            try:
                block = decoder.decompress(packed, expected + 1)
            except zlib.error as error:
                raise ValueError(f"Invalid compression: {path}") from error
            if not decoder.eof or decoder.unused_data or len(block) != expected:
                raise ValueError(f"Invalid chunk size: {path}")
            digest.update(block)
            stream.write(block)
        _deadline(stop_at)
        if digest.hexdigest() != record["sha256"]:
            raise ValueError("Restore digest mismatch")


def register(sub):
    archive = sub.add_parser("archive", help="Archive or resume a file on a separate volume")
    archive.add_argument("--source", type=Path, required=True)
    archive.add_argument("--destination", type=Path, required=True)
    archive.add_argument("--stop-at", type=float, metavar="UNIX")
    restore = sub.add_parser("restore", help="Verify and restore to a new file")
    restore.add_argument("--stop-at", type=float, metavar="UNIX")
    restore.add_argument("--receipt", type=Path, required=True)
    restore.add_argument("--output", type=Path, required=True)


def command(opts, verifier=None):
    if opts.storage_action == "archive":
        try:
            print(archive_file(opts.source, opts.destination, stop_at=opts.stop_at, verifier=verifier))
        except TimeoutError as error:
            print(error)
            return 75
    else:
        restore_file(opts.receipt, opts.output, verifier=verifier, stop_at=opts.stop_at)
        print(opts.output)
    return 0
