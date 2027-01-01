"""Additional, owner-enrolled protection for known working builds."""
import datetime as dt
import math
import os
import re
import stat
import sys
import time
from pathlib import Path

import queue_core

IDENTITY = ("project", "target", "platform", "architecture", "channel", "root")
FIELDS = set(IDENTITY) | {"keep_count", "min_days", "success_record"}
HOLD_MARKERS = (".keep", ".active", ".shared")
ERRORS = (OSError, ValueError, TypeError, RuntimeError, OverflowError, KeyError)
MAX_FAMILIES = 128
MAX_BUILDS = 4096
DAY = 86400


def overlap(path, other):
    return path.is_relative_to(other) or other.is_relative_to(path)


def _canonical(value):
    return (queue_core._path(value) and str(Path(value)) == value
            and not Path(value).anchor.startswith("//"))


def validate(families, source_roots=()):
    if not isinstance(families, list) or len(families) > MAX_FAMILIES:
        raise ValueError("Invalid build families")
    roots, identities = [], set()
    for family in families:
        if (not isinstance(family, dict) or family.keys() != FIELDS
                or not all(queue_core._text(family[k]) and len(family[k]) <= 128 for k in IDENTITY[:-1])
                or not all(_canonical(family[k]) for k in ("root", "success_record"))
                or not all(type(family[k]) is int and 0 <= family[k] <= 36500 for k in ("keep_count", "min_days"))):
            raise ValueError("Invalid build family fields")
        root = Path(family["root"])
        identity = tuple(family[k].casefold() for k in IDENTITY[:-1])
        if not root.name or identity in identities or any(overlap(root, other) for other in roots):
            raise ValueError("Overlapping build families or duplicate family identity")
        roots.append(root)
        identities.add(identity)
    for family in families:
        if any(overlap(Path(family["success_record"]), Path(root)) for root in (*roots, *source_roots)):
            raise ValueError("Keep build success records outside source trees")


def inventory_digest(path, *, stop_at=None, local=None):
    from directory_evidence import inventory
    from scheduled_review import LocalMounts

    path = Path(path)
    if not _canonical(str(path)):
        raise ValueError("Use an absolute, canonical tested build directory")
    if sys.platform == "darwin" and local is None:
        import mac_prebuild

        return mac_prebuild.inventory_digest(path)
    (local or LocalMounts().local)(path)
    snapshot = inventory(path, build_budget=32 << 30,
                         stop_at=time.monotonic() + 120 if stop_at is None else stop_at)
    if snapshot["holds"] or snapshot["external_links"] or not snapshot["manifest_digest"]:
        raise ValueError("Tested build inventory unavailable, changed or exceeds the read budget")
    return snapshot["manifest_digest"]


def _assessment(family, reasons, working=None, policy=None):
    return {
        "decision": "protect" if reasons else "review",
        "reasons": reasons,
        "policy_digest": policy or queue_core._digest(family),
        "family": {key: family[key] for key in IDENTITY} if family else None,
        "working_build": working,
    }


def _check_record(family, now, *, stop_at=None, local=None, nested=False):
    record = Path(family["success_record"])
    root = Path(family["root"])
    if local:
        local(record, root)
    queue_core._private(record)
    queue_core._outside_repo(record)
    if record.stat().st_size > 16 << 10:
        raise ValueError("Unexpected success record size")
    data = queue_core._read(record)
    path = record_path(data, family, now, nested=nested)
    if not _directory(path) or inventory_digest(path, stop_at=stop_at, local=local) != data["inventory_digest"]:
        raise ValueError("Working build differs from the tested inventory")
    return data["path"], queue_core._digest([family, data])


def record_path(data, family, now, *, nested=False):
    """Validate the common owner-enrolled success record before inspecting its target."""
    if (not isinstance(data, dict) or data.keys() != {"version", "family", "path", "tested_at", "inventory_digest"}
            or type(data["version"]) is not int or data["version"] != 1
            or data["family"] != {key: family[key] for key in IDENTITY}
            or not _canonical(data["path"])
            or not isinstance(data["inventory_digest"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", data["inventory_digest"])):
        raise ValueError("Contradictory build identity")
    path = Path(data["path"])
    root = Path(family["root"])
    tested_at = dt.datetime.fromisoformat(data["tested_at"])
    inside = path != root and path.is_relative_to(root) if nested else path.parent == root
    if (not inside or tested_at.utcoffset() != dt.timedelta(0)
            or not 0 < tested_at.timestamp() <= now):
        raise ValueError("Invalid working build path or test time")
    return path


def working_path(family, *, now=None):
    """Verify an exact enrolled working path for advisory pre-package review."""
    from scheduled_review import LocalMounts

    return _check_record(family, time.time() if now is None else now,
                         local=LocalMounts().local, nested=True)[0]


def _directory(path):
    info = path.lstat()
    return (os.name == "posix" and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid() and path.resolve() == path)


def evaluate(family, builds, now, *, stop_at=None, local=None):
    """Classify an observed set. A failed check protects every observation."""
    try:
        working, digest = _check_record(family, now, stop_at=stop_at, local=local)
        if not any(build["path"] == working and build["owned"] for build in builds):
            raise ValueError("Tested build missing from the observed family")
        if any(not b["owned"] or not math.isfinite(b["mtime"]) or not 0 < b["mtime"] <= now for b in builds):
            raise ValueError("Incomplete family ownership or build age")
    except ERRORS:
        return {b["id"]: _assessment(family, ["working_build_unverified"]) for b in builds}
    dates = sorted((build["mtime"] for build in builds), reverse=True)
    cutoff = dates[min(max(2, family["keep_count"]), len(dates)) - 1]
    recent = now - max(7, family["min_days"]) * DAY
    result = {}
    for build in builds:
        reasons = []
        if build["path"] == working:
            reasons.append("last_working_build")
        if build["mtime"] >= cutoff:
            reasons.append("newest_builds")
        if build["mtime"] >= recent:
            reasons.append("minimum_age")
        if build.get("held"):
            reasons.append("active_or_pinned")
        result[build["id"]] = _assessment(family, reasons, working, digest)
    return result


class Snapshot:
    """Load one independent policy snapshot per review. Mutations reopen it."""
    def __init__(self, state, families=(), *, now=None, stop_at=None, local=None):
        self.now = time.time() if now is None else now
        self.stop_at = stop_at
        self.local = local
        self.cache = {}
        self.error = False
        self.entries = []
        directory = Path(state) / "build-retention"
        try:
            if local:
                local(directory)
            directory.lstat()
        except FileNotFoundError:
            pass
        except ERRORS:
            self.error = True
        else:
            try:
                queue_core._private(directory, directory=True)
                file = directory / "families.json"
                if local:
                    local(file)
                queue_core._private(file)
                queue_core._outside_repo(file)
                if file.stat().st_size > 256 << 10:
                    raise ValueError("Build retention index exceeds its size limit")
                index = queue_core._read(file)
                if (index.keys() != {"version", "build_families"}
                        or type(index["version"]) is not int or index["version"] != 1):
                    raise ValueError("Invalid build retention index")
                validate(index["build_families"], [state])
                if any(overlap(Path(f["root"]), Path(state)) for f in index["build_families"]):
                    raise ValueError("Build family overlaps private state")
                self.entries.extend((f, True) for f in index["build_families"])
            except ERRORS:
                self.error = True
        enrolled = [f for f, _ in self.entries]
        self.entries.extend((family, False) for family in families if family not in enrolled)

    def _builds(self, root):
        if self.local is None:
            from scheduled_review import LocalMounts

            self.local = LocalMounts().local
        self.local(root)
        if not _directory(root) or any(os.path.lexists(parent / marker)
                                       for parent in (root, *root.parents) for marker in HOLD_MARKERS):
            raise ValueError("Unknown or explicitly held build family")
        paths = {}
        with os.scandir(root) as children:
            for index, child in enumerate(children):
                if index >= MAX_BUILDS or self.stop_at is not None and time.monotonic() >= self.stop_at:
                    raise ValueError("Build family exceeds scan budget")
                path = Path(child.path)
                info = child.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    paths[path] = {"id": str(path), "path": str(path), "mtime": info.st_mtime,
                                       "owned": info.st_uid == os.getuid(),
                                       "held": any(os.path.lexists(path / name) for name in HOLD_MARKERS)}
                elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("Unknown entry or alias in build family")
        return paths

    def inspect(self, path, *, origin_time=None, resolve=True):
        if self.error:
            return _assessment(None, ["build_retention_index_unavailable"])
        path = Path(path)
        try:
            real = path.resolve() if resolve and self.entries else path
            configured = [(f, ok, Path(f["root"])) for f, ok in self.entries]
            roots = [(f, ok, root, root.resolve() if resolve else root) for f, ok, root in configured]
            matches = [(f, ok, root, physical) for f, ok, root, physical in roots
                       if any(overlap(candidate, parent)
                              for candidate in (path, real) for parent in (root, physical))]
        except ERRORS:
            return _assessment(None, ["build_enrollment_unverified"])
        if not matches:
            return None
        family, enrolled, root, physical = matches[0]
        if len(matches) != 1 or path != real or physical != root or not enrolled:
            return _assessment(family, ["build_enrollment_unverified"])
        if path.parent != root:
            return _assessment(family, ["overlapping_build_family"])
        try:
            if root not in self.cache:
                self.cache[root] = self._builds(root), {}
            builds, assessments = self.cache[root]
            if origin_time is not None:
                # The quarantine date is an upper bound for age. A newer
                # occupant of this path has its own age and rank.
                receipt_id = "receipt:" + str(path)
                historical = {"id": receipt_id, "path": str(path), "mtime": origin_time, "owned": True,
                              "held": builds.get(path, {}).get("held", False)}
                return evaluate(family, [*builds.values(), historical], self.now,
                                stop_at=self.stop_at, local=self.local)[receipt_id]
            if path not in builds:
                raise ValueError("Build is missing")
            if not assessments:
                assessments.update(evaluate(family, list(builds.values()), self.now,
                                            stop_at=self.stop_at, local=self.local))
            return assessments[str(path)]
        except ERRORS:
            return _assessment(family, ["build_inventory_unavailable"])

    def working(self, roots):
        if self.error:
            return [_assessment(None, ["build_retention_index_unavailable"])]
        result = []
        for family, enrolled in self.entries:
            root = Path(family["root"])
            if not any(root.is_relative_to(p) for p in roots):
                continue
            if not enrolled:
                result.append(_assessment(family, ["build_enrollment_unverified"]))
                continue
            try:
                builds = self._builds(root)
                assessed = evaluate(family, list(builds.values()), self.now,
                                    stop_at=self.stop_at, local=self.local)
                working = next((row for row in assessed.values() if "last_working_build" in row["reasons"]), None)
                result.append(working or _assessment(family, ["working_build_unverified"]))
            except ERRORS:
                result.append(_assessment(family, ["build_inventory_unavailable"]))
        return result


def inspect(state, path, *, families=(), now=None, origin_time=None):
    return Snapshot(state, families, now=now).inspect(path, origin_time=origin_time)


_UNSPECIFIED = object()


def require(state, path, expected=_UNSPECIFIED, *, families=(), origin_time=None):
    current = inspect(state, path, families=families, origin_time=origin_time)
    if (current and current["decision"] == "protect"
            or expected is not _UNSPECIFIED and current != expected):
        raise ValueError("Working build or retention policy changed or held. Review again.")
    return current
