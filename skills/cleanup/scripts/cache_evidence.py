"""Exact, opt-in Linux cache file review. Never install or execute a package."""

import json
import os
import re
import stat
import struct
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path

import inventory
import multica_inventory
import queue_archive as nas
import queue_archive_io as transport
import queue_core
import queue_disk
import recovery as storage
import run_archive
import worker_roots
from queue_disk_policy import ERRORS, MODELS, check_entry, in_repository, sensitive

METADATA = 1 << 20
MAX_VSIX = 128 << 20
# Only recognized, explicit VSIX targets can corroborate the profile selection.
VSIX_TARGETS = {
    "linux-x64", "linux-arm64", "linux-armhf", "alpine-x64", "alpine-arm64",
    "darwin-x64", "darwin-arm64", "win32-x64", "win32-arm64", "win32-ia32",
    "universal", "web",
}


def validate(records):
    """Only a private profile enrolls source, copy, and selection or archive."""
    seen = set()
    if not isinstance(records, list) or len(records) > 1000:
        raise ValueError("Expected cache_files list")
    for record in records:
        required = {"path", "copy_root", "restore_path"}
        if not isinstance(record, dict) or not required <= record.keys():
            raise ValueError("Invalid cache file enrollment")
        fields = record.keys() - required
        if fields not in (
            {"archive_id"},
            {"extensions", "selection"},
            {"archive_id", "extensions", "selection"},
        ):
            raise ValueError("Expected an archive or VS Code selection")
        for key, value in record.items():
            if not queue_core._text(value):
                raise ValueError("Invalid cache evidence field")
            if key == "archive_id":
                if not re.fullmatch("[0-9a-f]{32}", value):
                    raise ValueError("Invalid cache archive ID")
            elif key == "restore_path":
                if not transport._safe(value).name:
                    raise ValueError("Missing relative restore file")
            elif not queue_core._path(value) or str(Path(value)) != value or not Path(value).name:
                raise ValueError("Invalid absolute cache evidence path")
        if record["path"] in seen:
            raise ValueError("Ambiguous cache file enrollment")
        seen.add(record["path"])


def _stamp(path, limit=nas.LIMIT):
    queue_core._outside_repo(path)
    transport.local(path.parent)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
        raise ValueError("Unsupported cache file")
    check_entry(path, info)
    return run_archive.stamp(info)


def _read(path):
    stamp = _stamp(path, METADATA)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if run_archive.stamp(os.fstat(fd)) != stamp:
            raise ValueError("Changed metadata")
        data = stream.read(METADATA + 1)
        if len(data) != stamp[2] or _stamp(path, METADATA) != stamp:
            raise ValueError("Changed metadata")
        return data


def _json(data):
    return json.loads(data.decode("utf-8-sig"), object_pairs_hook=queue_core._unique)


def _metadata(package, name):
    info = package.getinfo(name)
    if (
        info.file_size > METADATA
        or info.compress_size > METADATA
        or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
    ):
        raise ValueError("Unsupported package metadata")
    return package.read(info)


def _zip_index(stream, size):
    # Bound the central directory before ZipFile allocates one object per entry.
    # Support ordinary, single-disk VSIX without a comment or ZIP64 trailers.
    if size < 22:
        raise ValueError("Incomplete VSIX")
    stream.seek(-22, os.SEEK_END)
    signature, disk, start, count, total, length, offset, comment = struct.unpack("<4s4H2IH", stream.read(22))
    if (
        signature != b"PK\x05\x06"
        or disk
        or start
        or comment
        or count != total
        or not 2 <= count <= 20000
        or length > 2 * METADATA
        or offset + length != size - 22
    ):
        raise ValueError("Unsupported VSIX index")
    stream.seek(-42, os.SEEK_END)
    if stream.read(4) == b"PK\x06\x07":
        raise ValueError("Unsupported ZIP64 installer")
    return count


def _installer(path, stamp, spec):
    if stamp[2] > MAX_VSIX:
        raise ValueError("Oversized installer")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if run_archive.stamp(os.fstat(fd)) != stamp:
            raise ValueError("Installer changed")
        count = _zip_index(stream, stamp[2])
        with zipfile.ZipFile(stream) as package:
            names = {
                transport._safe(item.orig_filename.removesuffix("/")).as_posix().casefold()
                for item in package.infolist()
            }
            if count != len(package.infolist()) or len(names) != count:
                raise ValueError("Ambiguous VSIX")
            manifest = _metadata(package, "extension.vsixmanifest").decode("utf-8-sig")
            if "<!" in manifest:
                raise ValueError("Unsupported VSIX declarations")
            (identity,) = ET.fromstring(manifest).findall("./{*}Metadata/{*}Identity")  # noqa: S314 - bounded UTF-8, declarations prohibited
            embedded = _json(_metadata(package, "extension/package.json"))
    publisher, name, version, platform = (
        identity.attrib[k] for k in ("Publisher", "Id", "Version", "TargetPlatform")
    )
    if platform not in VSIX_TARGETS:
        raise ValueError("Unsupported VSIX target platform")
    if not all(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]*", value) for value in (publisher, name, version)
    ):
        raise ValueError("Incomplete VSIX identity")
    identifier = f"{publisher}.{name}".casefold()
    if path.suffix.casefold() != ".vsix" and path.name.casefold() not in {
        f"{identifier}-{version}".casefold(),
        f"{identifier}-{version}-{platform}".casefold(),
    }:
        raise ValueError("Unrecognized installer path")
    selection = Path(spec["selection"])
    if selection.name != "extensions.json":
        raise ValueError("Expected profile extensions.json")
    selection_stamp = _stamp(selection, METADATA)
    records = _json(_read(selection))
    (entry,) = (e for e in records if e["identifier"]["id"].casefold() == identifier)
    root = Path(spec["extensions"])
    folder = root / transport._safe(entry["relativeLocation"])
    if (
        folder.parent != root
        or entry["location"]["path"] != str(folder)
        or entry["location"]["scheme"] != "file"
        or entry["version"] != version
        or entry["metadata"]["targetPlatform"] != platform
    ):
        raise ValueError("Profile selection differs")
    manifest_path = folder / "package.json"
    installed_stamp = _stamp(manifest_path, METADATA)
    installed = _json(_read(manifest_path))
    if _stamp(selection, METADATA) != selection_stamp or _stamp(manifest_path, METADATA) != installed_stamp:
        raise ValueError("Changed profile or installed extension")
    for data in (installed, embedded):
        if (data["publisher"], data["name"], data["version"]) != (publisher, name, version):
            raise ValueError("Extension differs")
    if (
        installed["__metadata"]["targetPlatform"] != platform
        or embedded.get("__metadata", {}).get("targetPlatform", platform) != platform
    ):
        raise ValueError("Platform differs")
    return {
        "publisher": publisher,
        "extension_id": identifier,
        "selected_version": version,
        "platform": platform,
        "selection": str(selection),
        "installed": str(folder),
        "selection_digest": queue_core._digest([entry, installed]),
    }


def _archive(profile, spec, digest, size):
    if nas.restore_only(profile):
        raise ValueError("Historical archive key access is restore only")
    archive_id = spec["archive_id"]
    marker = Path(spec["path"]).parent / ".custodian-archive"
    if _read(marker).removesuffix(b"\n") != archive_id.encode("ascii"):
        raise ValueError("Cache marker differs")
    marker_stamp = _stamp(marker)
    state = Path(profile["_state"])
    receipt = state / "archives" / (archive_id + ".json")
    relative = spec["restore_path"]
    with nas._access(profile) as (fd, key, access):
        queue_core._private(receipt.parent, directory=True)
        transport.local(receipt.parent)
        record = nas._load(receipt, key, access)
        entry = record["files"][relative]
        if (
            record["status"] != "verified"
            or not stat.S_ISREG(entry["mode"])
            or (entry["size"], entry["sha256"]) != (size, digest)
        ):
            raise ValueError("Archive member differs")
        nas._capacity(state, record["files"])
        with tempfile.TemporaryDirectory(dir=state) as scratch:
            destination = Path(scratch) / "comparison"
            nas._verify(fd, key, record, Path(scratch), destination, profile.get("_staging"))
            restored = destination / relative
            if (
                restored.resolve(strict=True) != restored
                or queue_disk._digest(restored, _stamp(restored)) != digest
            ):
                raise ValueError("Restored bytes differ")
        nas._recheck(profile, {"access": access}, receipt, record)
    if _stamp(marker) != marker_stamp or _read(marker).removesuffix(b"\n") != archive_id.encode("ascii"):
        raise ValueError("Cache marker changed")
    return {
        "archive_id": archive_id,
        "receipt": str(receipt),
        "receipt_digest": queue_core._digest(record),
        "archive_digest": record["ciphertext_sha256"],
        "marker": str(marker),
        "marker_stamp": list(marker_stamp),
    }


def inspect_file(path: Path, policy, recovery: dict) -> dict:
    """Inspect a nominated file only. The recovery argument must match the enrolled record."""
    hold = "Missing or untrusted cache enrollment"
    try:
        profile = policy.profile
        spec = recovery
        validate([spec])
        if (
            not sys.platform.startswith("linux")
            or spec != policy.cache_files.get(path)
            or not policy.roots.intersection(path.parents)
        ):
            raise ValueError
        installer = "selection" in spec
        if installer:
            if path.parent.name != "CachedExtensionVSIXs" or (
                path.suffix.casefold() != ".vsix"
                and not re.fullmatch(
                    r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+-[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9_-]+)?", path.name
                )
            ):
                raise ValueError
        elif ".cache" not in path.parts or path.suffix.casefold() not in MODELS:
            raise ValueError
        copy_root = Path(spec["copy_root"])
        relative = transport._safe(spec["restore_path"])
        retained = copy_root / relative
        if "archive" in profile and (
            "archive_id" not in spec or str(copy_root) not in profile["archive"].get("independent_roots", [])
        ):
            raise ValueError
        excluded = (
            policy.excluded
            | policy.tasks
            | policy.projects
            | set(map(Path, profile.get("managed_roots", [])))
        )
        targets = (path, retained, *(Path(spec[k]) for k in ("selection", "extensions") if installer))
        if worker_roots.overlaps(profile, copy_root, *targets):
            raise ValueError
        for item in targets:
            if any(item.is_relative_to(p) for p in excluded):
                raise ValueError
        hold = "Cache file is active, linked, protected or outside verified ownership"
        policy.check(path, idle=True, cache_file=True)
        stamp = _stamp(path, MAX_VSIX if installer else nas.LIMIT)
        digest = queue_disk._digest(path, stamp)
        proof = {}
        if installer:
            hold = "Installer identity, platform or selected installed version is unverified"
            proof.update(_installer(path, stamp, spec))
        hold = "Missing or changed independent cache recovery file"
        if (
            retained.is_relative_to(path.parent)
            or path.is_relative_to(copy_root)
            or in_repository(retained)
            or any(sensitive(p) for p in relative.parts)
        ):
            raise ValueError
        for directory in reversed(retained.relative_to(copy_root).parents):
            if directory.parts:
                multica_inventory.checked(copy_root / directory)
        inventory.guard_multica(policy.state, retained)
        inventory.require_local(policy.state, retained.parent)
        other = _stamp(retained)
        storage._idle(retained)
        if other[3:5] == stamp[3:5] or other[2] != stamp[2] or queue_disk._digest(retained, other) != digest:
            raise ValueError
        copy = {
            "path": str(retained),
            "inventory": digest,
            "kind": "exact copy",
            "links": 1,
            "stamp": list(other),
        }
        if "archive_id" in spec:
            hold = "Cache marker, signed archive or fresh restore is unverified"
            proof.update(_archive(profile, spec, digest, stamp[2]))
        else:
            proof["receipt_digest"] = queue_core._digest([spec, copy])
        hold = "Cache evidence changed during verification"
        policy.check(path, idle=True, cache_file=True)
        if installer and _installer(path, stamp, spec)["selection_digest"] != proof["selection_digest"]:
            raise ValueError
        storage._idle(retained)
        if _stamp(path) != stamp or _stamp(retained) != other:
            raise ValueError
        return dict(
            proof,
            cache_verified=True,
            reasons=[],
            file_stamp=list(stamp),
            links=1,
            sha256=digest,
            inventory=digest,
            independent=copy,
            restore_path=str(relative),
            size=stamp[2],
            recovery=f"Restore {relative} from the retained copy at {retained}. Verify SHA-256 {digest}.",
        )
    except (
        *ERRORS,
        TypeError,
        KeyError,
        AttributeError,
        IndexError,
        OverflowError,
        struct.error,
        zipfile.BadZipFile,
        zlib.error,
        ET.ParseError,
        tarfile.TarError,
        EOFError,
    ):
        return {"cache_verified": False, "reasons": [hold]}
