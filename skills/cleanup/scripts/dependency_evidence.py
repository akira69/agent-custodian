"""Bounded, local comparison of an explicitly supplied npm installation."""
import json
import os
import stat
from pathlib import Path, PurePosixPath

import queue_core
import queue_disk_policy
import recovery
import run_archive
from queue_disk import HASH_BUDGET, _digest
from queue_disk_policy import ERRORS, HOLDS, marked, mount_points, sensitive

MEMBERS = 200_000
BYTES = 64 << 30
DOCUMENT = 16 << 20


def validate(entries):
    if not isinstance(entries, list) or len(entries) > 256:
        raise ValueError("Expected a bounded list of dependency_reviews")
    seen = set()
    for item in entries:
        if (not isinstance(item, dict) or item.keys() != {"path", "reference"}
                or not all(queue_core._path(item[k]) and Path(item[k]).name == "node_modules"
                           for k in ("path", "reference"))
                or item["path"] == item["reference"] or item["path"] in seen):
            raise ValueError("Expected distinct entries with absolute node_modules paths")
        seen.add(item["path"])


class Limits:
    """Charge comparison reads to the remaining disk scan budget."""
    def __init__(self, policy, *, recoverable=False, byte_limit=BYTES, member_limit=MEMBERS):
        self.cache = policy.profile.get("_review_cache", {})
        self.metrics = self.cache.setdefault("scan_metrics", {"files_visited": 0, "bytes_hashed": 0})
        self.remaining = min(byte_limit, self.cache.get("hash_remaining", policy.profile.get("_hash_budget", HASH_BUDGET)))
        self.recoverable = recoverable
        self.member_limit = member_limit
        self.mounts = mount_points()
        self.entries = 0

    def entry(self):
        self.entries += 1
        self.metrics["files_visited"] += 1
        if self.entries > self.member_limit:
            raise ValueError("Comparison member limit exceeded")

    def reserve(self, info):
        if not stat.S_ISREG(info.st_mode) or info.st_size > self.remaining:
            raise ValueError("Comparison file type or hash budget limit")
        self.remaining -= info.st_size
        self.cache["hash_remaining"] = self.remaining

    def digest(self, path, info):
        self.reserve(info)
        digest = _digest(path, run_archive.stamp(info))
        self.metrics["bytes_hashed"] += info.st_size
        return digest

    def document(self, path):
        info = path.lstat()
        if info.st_size > DOCUMENT or info.st_nlink != 1 or path in self.mounts:
            raise ValueError("Unsupported comparison JSON")
        if self.recoverable:
            _recoverable(path, info)
        self.reserve(info)
        expected = run_archive.stamp(info)
        if path.resolve(strict=True) != path:
            raise ValueError("Linked comparison JSON")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as stream:
            if run_archive.stamp(os.fstat(fd)) != expected:
                raise ValueError("Comparison JSON changed")
            data = stream.read(info.st_size)
            if run_archive.stamp(os.fstat(fd)) != expected or len(data) != info.st_size:
                raise ValueError("Comparison JSON changed")
        if run_archive.stamp(path.lstat()) != expected:
            raise ValueError("Comparison JSON changed")
        return data, json.loads(data, object_pairs_hook=queue_core._unique), expected


def check_root(path, policy, *, comparison_roots=()):
    if (path.resolve(strict=True) != path or any(sensitive(p) for p in path.parts)
            or policy.hold(path, comparison_roots=comparison_roots) or any(marked(p) for p in path.parents)):
        raise ValueError("Comparison location is linked, active, held or has unknown activity")


def _recoverable(path, info):
    if (not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))
            or info.st_mode & 0o022 or not recovery._plain_metadata(path, info)):
        raise ValueError(f"Unsupported recovery metadata at {path}")


def tree(path, limits, *, vendor_markers=False):
    root = path.lstat()
    if (not stat.S_ISDIR(root.st_mode) or path.resolve(strict=True) != path or path in limits.mounts):
        raise ValueError("Expected a direct tree on one filesystem")
    stack = [path]
    entries, stamps, identities, markers = {}, {}, set(), set()
    while stack:
        item = stack.pop()
        limits.entry()
        relative = item.relative_to(path).as_posix()
        info = item.lstat()
        mode = stat.S_IMODE(info.st_mode)
        if (info.st_dev != root.st_dev or item in limits.mounts or not info.st_ino
                or getattr(info, "st_file_attributes", 0) & 0x400
                or item.parent.resolve(strict=True) != item.parent):
            raise ValueError(f"Aliased path or mount boundary at {relative}")
        if limits.recoverable:
            _recoverable(item, info)
        stamp = run_archive.stamp(info)
        stamps[item] = stamp
        identity = (info.st_dev, info.st_ino)
        if identity in identities:
            raise ValueError(f"Aliased file identity at {relative}")
        identities.add(identity)
        if item.name.casefold() in HOLDS:
            if (not vendor_markers or item.name != ".keep" or len(item.relative_to(path).parts) < 2
                    or info.st_size or not stat.S_ISREG(info.st_mode)):
                raise ValueError(f"Retention marker at {relative}")
            markers.add(relative)
        if (relative not in markers and not (relative == ".package-lock.json" and (vendor_markers or limits.recoverable))
                and (sensitive(item.name) or item.name == ".git")):
            raise ValueError(f"Sensitive or nested repository path at {relative}")
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(item) as listing:
                for child in listing:
                    if limits.entries + len(stack) >= limits.member_limit:
                        raise ValueError("Comparison member limit exceeded")
                    stack.append(item / child.name)
            entries[relative] = ("directory", mode)
        elif stat.S_ISREG(info.st_mode):
            if info.st_nlink != 1:
                raise ValueError(f"Shared file identity at {relative}")
            entries[relative] = ("file", mode, limits.digest(item, info))
        elif stat.S_ISLNK(info.st_mode):
            text = os.readlink(item)
            if os.path.isabs(text) or not item.resolve(strict=True).is_relative_to(path):
                raise ValueError(f"External or ambiguous link at {relative}")
            entries[relative] = ("link", mode, text)
        else:
            raise ValueError(f"Unsupported entry at {relative}")
    if limits.recoverable and any(
        (name + "/objects").removeprefix("./") in entries
        and (name + "/refs").removeprefix("./") in entries
        and (name + "/HEAD").removeprefix("./") in entries
        for name, entry in entries.items() if entry[0] == "directory"
    ):
        raise ValueError("Nested bare repository")
    return entries, stamps, identities, markers


def stable(stamps):
    if any(run_archive.stamp(path.lstat()) != expected for path, expected in stamps.items()):
        raise ValueError("Comparison evidence changed")


def _metadata(root, limits, stamps):
    documents = {}
    for path in (root.parent / "package.json", root.parent / "package-lock.json", root / ".package-lock.json"):
        raw, document, stamp = limits.document(path)
        stamps[path] = stamp
        documents[path.name if path.parent == root.parent else "installed"] = (raw, document)
    _, manifest = documents["package.json"]
    _, lock = documents["package-lock.json"]
    _, installed = documents["installed"]
    if (not isinstance(manifest, dict) or manifest.get("workspaces")
            or not isinstance(lock, dict) or lock.get("lockfileVersion") not in (2, 3)
            or not isinstance(installed, dict) or installed.get("lockfileVersion") not in (2, 3)
            or not isinstance(lock.get("packages"), dict) or not isinstance(installed.get("packages"), dict)):
        raise ValueError("Unsupported npm manifest, lock or install metadata")
    declared = lock["packages"]
    declared_root = declared.get("")
    if not isinstance(declared_root, dict) or any(
            manifest.get(key, {}) != declared_root.get(key, {})
            for key in ("name", "version", "dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
    ):
        raise ValueError("Manifest and lockfile root differ")
    if any(key and not _package_path(key) for key in declared):
        raise ValueError("Unsupported workspace or package path")
    _dependency_specs(manifest)
    packages = installed["packages"]
    if not packages or any(not _package_path(key) for key in packages):
        raise ValueError("Installed package metadata missing or invalid")
    records = {}
    for key, record in declared.items():
        if not key:
            continue
        if not isinstance(record, dict) or not isinstance(record.get("version"), str):
            raise TypeError(f"Invalid package record at {key}")
        _dependency_specs(record)
        resolved = record.get("resolved", "")
        if (record.get("link") or record.get("inBundle") or not isinstance(resolved, str)
                or resolved and not resolved.startswith("https://")):
            raise ValueError(f"Unsupported workspace, file or Git package at {key}")
        if key not in packages and not record.get("optional"):
            raise ValueError(f"Declared package absent at {key}")
    for key, record in packages.items():
        expected = declared.get(key)
        if not isinstance(record, dict) or not expected or any(
            record.get(field) != expected.get(field) for field in ("version", "resolved", "integrity", "link")
        ):
            raise ValueError(f"Installed lock identity differs at {key}")
        _dependency_specs(record)
        package_path = root.parent / key / "package.json"
        _, package, stamp = limits.document(package_path)
        stamps[package_path] = stamp
        name = key.rsplit("node_modules/", 1)[-1]
        if (not isinstance(package, dict) or package.get("name") != expected.get("name", name)
                or package.get("version") != expected.get("version") or package.get("workspaces")):
            raise ValueError(f"Installed package identity differs at {key}")
        _dependency_specs(package)
        records[key.removeprefix("node_modules/")] = package
    return documents, records


def _dependency_specs(package):
    for field in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        deps = package.get(field, {})
        if not isinstance(deps, dict) or any(
            not isinstance(spec, str) or not spec or spec.startswith((".", "/", "~/"))
            or any(token in spec.casefold() for token in (":", "/", "\\\\"))
            for spec in deps.values()
        ):
            raise ValueError("Unsupported npm dependency source")


def _package_path(key):
    parts = PurePosixPath(key).parts
    if not parts or parts[0] != "node_modules" or PurePosixPath(key).as_posix() != key or ".." in parts or "\\\\" in key:
        return False
    cursor = 0
    while cursor < len(parts):
        if parts[cursor] != "node_modules" or cursor + 1 >= len(parts) or parts[cursor + 1].startswith("."):
            return False
        length = 3 if parts[cursor + 1].startswith("@") else 2
        if cursor + length > len(parts) or parts[cursor + length - 1] == "node_modules":
            return False
        cursor += length
    return True


def _bins(packages, source, reference):
    allowed = set()
    for name, package in packages.items():
        bins = package.get("bin")
        if isinstance(bins, str):
            bins = {package["name"].rsplit("/", 1)[-1]: bins}
        if not isinstance(bins, dict):
            continue
        for bin_name, relative in bins.items():
            if (not bin_name or "/" in bin_name or "\\\\" in bin_name
                    or not isinstance(relative, str) or PurePosixPath(relative).is_absolute()
                    or ".." in PurePosixPath(relative).parts):
                continue
            parent = PurePosixPath(name).parent
            if parent.name.startswith("@"):
                parent = parent.parent
            destination = str(parent / ".bin" / bin_name)
            target = str(PurePosixPath(name) / relative)
            copied = source.get(destination)
            if (copied and copied[0] == "file" and copied[1] & 0o111
                    and copied == reference.get(target) and copied == source.get(target)):
                original = reference.get(destination)
                if original is None or (original[0] == "link" and os.path.normpath(
                    str(PurePosixPath(destination).parent / original[2])) == target):
                    allowed.add(destination)
    return allowed


def compare(path, reference, policy):
    result = {"verdict": "held", "input_digest": None, "tree_digest": None, "differences": [],
              "holds": [], "provenance": "comparison_only", "vendor_markers": []}
    try:
        path, reference = Path(path), Path(reference)
        if (path.name != "node_modules" or reference.name != "node_modules"
                or path.is_relative_to(reference) or reference.is_relative_to(path)):
            raise ValueError("Expected two distinct node_modules leaves")
        roots = (path, reference)
        for root in roots:
            check_root(root, policy, comparison_roots=roots)
        if not queue_disk_policy.review_idle(*roots):
            raise ValueError("Dependency roots are active or process visibility is unavailable")
        limits = Limits(policy)
        source, stamps, identities, markers = tree(path, limits, vendor_markers=True)
        copy, copy_stamps, copy_ids, copy_markers = tree(reference, limits, vendor_markers=True)
        if not identities.isdisjoint(copy_ids):
            raise ValueError("Source and reference share file identities")
        inputs, packages = _metadata(path, limits, stamps)
        copy_inputs, copy_packages = _metadata(reference, limits, copy_stamps)
        result["input_digest"] = queue_core._digest([inputs[k][0].hex() for k in sorted(inputs)])
        result["tree_digest"] = queue_core._digest(source)
        differences = result["differences"]
        for name in sorted(inputs):
            if inputs[name][0] != copy_inputs[name][0]:
                differences.append({"path": name, "reason": "metadata_differs"})
        allowed = _bins(packages, source, copy) if packages == copy_packages else set()
        allowed_dirs = {str(PurePosixPath(name).parent) for name in allowed}
        unrecognized_bin_dirs = {
            str(PurePosixPath(name).parent)
            for name in source.keys() - allowed
            if PurePosixPath(name).parent.name == ".bin"
        }
        allowed_dirs -= unrecognized_bin_dirs
        for name in sorted(source.keys() | copy.keys()):
            if name in allowed or source.get(name) == copy.get(name):
                continue
            if name in allowed_dirs and name not in copy and source[name][0] == "directory":
                continue
            differences.append({"path": name, "reason": "entry_differs"})
        for root in roots:
            check_root(root, policy, comparison_roots=roots)
        observed = {(stamp[3], stamp[4]) for inventory in (stamps, copy_stamps) for stamp in inventory.values()}
        if not queue_disk_policy.review_idle(*roots, identities=observed):
            raise ValueError("Dependency activity changed or process visibility is unavailable")
        stable(stamps)
        stable(copy_stamps)
        result["vendor_markers"] = sorted(marker for marker in markers & copy_markers if source[marker] == copy[marker])
        for marker in result["vendor_markers"]:
            if not any(marker.startswith(package + "/") for package in packages):
                raise ValueError(f"Marker outside an installed package at {marker}")
        if differences:
            result["verdict"] = "different"
            result["holds"].append("Dependency tree differs from the independently supplied reference")
        else:
            result["verdict"] = "equivalent"
    except (*ERRORS, TypeError, UnicodeError, RecursionError) as exc:
        result["holds"].append(str(exc))
    return result


def discover(policy, rows):
    cache = policy.profile.get("_review_cache")
    if cache is None:
        return
    entries = policy.profile.get("dependency_reviews", ())
    by_path = {r["path"]: r for r in rows if r["kind"] in {"cache", "storage"}}
    evidence = cache.setdefault("storage_evidence", {})
    for entry in entries:
        path = Path(entry["path"])
        finding = by_path.get(str(path))
        if not finding:
            from queue_disk_policy import row
            finding = row(path, "dependency-review", "keep", "Dependency path absent or outside this scan")
            rows.append(finding)
            details = {"verdict": "held", "provenance": "comparison_only",
                       "holds": ["Dependency path absent or outside this scan"]}
        else:
            details = compare(path, entry["reference"], policy)
        evidence[str(path)] = {
            "finding_kind": finding["kind"],
            "category": "dependency-tree",
            "holds": details["holds"],
            "gaps": ["User-supplied reference. Independently confirm rebuild inputs and recovery."],
            "next_check": "Review exact differences and confirm independent recovery.",
            "details": details,
        }
