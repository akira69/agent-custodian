"""One-shot advisory storage observation. No cleanup providers or action journals."""
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from contextlib import contextmanager, suppress
from pathlib import Path

import build_retention
import queue_core
import recovery
import storage_trends
import worker_roots
from queue_accounting import monitor_bytes

LOCAL_FILESYSTEMS = {"btrfs", "ext2", "ext3", "ext4", "tmpfs", "xfs", "zfs"}
MAX_ROOTS = 32
MAX_PROJECTS = 128
MAX_ENTRIES = 200_000
MAX_DEPTH = 128
MAX_SECONDS = 120
MAX_STATE = 8 << 20
ERRORS = (OSError, ValueError, TypeError, RuntimeError, KeyError, IndexError, OverflowError)


def validate(config):
    if (not isinstance(config, dict) or config.keys() - {"min_free_bytes", "claim_min_free_bytes", "growth_bytes"}
            or not isinstance(config.get("min_free_bytes"), dict)
            or not isinstance(config.get("claim_min_free_bytes", {}), dict)
            or not isinstance(config.get("growth_bytes", {}), dict)):
        raise ValueError("Invalid local monitor configuration")
    for limits, minimum in ((config["min_free_bytes"], 0), (config.get("claim_min_free_bytes", {}), 0),
                            (config.get("growth_bytes", {}), 1)):
        if (len(limits) > MAX_PROJECTS or not all(
            queue_core._path(k) and str(Path(k)) == k and type(v) is int and minimum <= v < 2**63
            for k, v in limits.items()
        )):
            raise ValueError("Invalid monitor threshold")


def _profile(path):
    queue_core._private(path)
    queue_core._outside_repo(path)
    if path.stat().st_size > 256 << 10:
        raise ValueError("Monitor profile exceeds size limit")
    profile = queue_core._read(path)
    allowed = {"version", "roots", "repositories", "monitor", "build_families"}
    if profile.keys() - allowed or type(profile.get("version")) is not int or profile["version"] != 1:
        raise ValueError("Use a dedicated local monitor profile")
    validate(profile.get("monitor"))
    for key in ("roots", "repositories"):
        paths = profile.setdefault(key, [])
        if (not isinstance(paths, list) or not all(queue_core._path(p) and str(Path(p)) == p for p in paths)):
            raise ValueError("Invalid monitor paths")
    build_retention.validate(profile.get("build_families", []), profile["roots"])
    return profile


def _configuration(profile, path, state):
    config = profile["monitor"]
    roots = sorted(map(Path, profile["roots"]))
    projects = sorted(map(Path, profile["repositories"]))
    if (not 1 <= len(roots) <= MAX_ROOTS or len(projects) > MAX_PROJECTS
            or len(set(projects)) != len(projects)
            or any(build_retention.overlap(root, other) for i, root in enumerate(roots) for other in roots[:i])
            or any(not root.name or build_retention.overlap(root, state) or path.is_relative_to(root) for root in roots)
            or any(not any(project.is_relative_to(root) for root in roots) for project in projects)
            or (set(config["min_free_bytes"]) | set(config.get("claim_min_free_bytes", {}))) - set(map(str, roots))
            or set(config.get("growth_bytes", {})) - set(map(str, set(roots + projects)))):
        raise ValueError("Expected independent local roots, thresholds and private state outside roots")
    for family in profile.get("build_families", []):
        if not any(Path(family["root"]).is_relative_to(root) for root in roots):
            raise ValueError("Build family is outside the enrolled monitor roots")
    return roots, projects, config


def _unescape(value):
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value)


class LocalMounts:
    """Refuse unconfirmed paths before probing; open through checked descriptors."""
    def __init__(self):
        self.probe = worker_roots.LinuxProbe()
        self.host = self.probe.host()
        self.boot = self.probe.boot_id()
        self.table = {}
        for line in self.probe.mountinfo():
            fields = line.split()
            number = int(fields[0])
            kind, source = fields[fields.index("-", 6) + 1:][:2]
            mount = Path(_unescape(fields[4]))
            if number in self.table or not mount.is_absolute():
                raise ValueError("Unknown mount table")
            self.table[number] = mount, kind, fields[2], fields[3], source

    def _confirm(self, path, *, tree=False):
        if path.anchor != "/" or ".." in path.parts:
            raise ValueError("Unknown path locality")
        matches = [(number, data) for number, data in self.table.items() if path.is_relative_to(data[0])]
        if not matches or any(data[1] not in LOCAL_FILESYSTEMS for _, data in matches):
            raise ValueError("Unknown or remote path locality")
        point = max((data[0] for _, data in matches), key=lambda root: len(root.parts))
        if tree and any(mount != point and mount.is_relative_to(path) for mount, *_ in self.table.values()):
            raise ValueError("A monitored root contains a mount boundary")
        return point

    def local(self, *paths):
        for path in paths:
            self._confirm(path, tree=True)
            # Confirm existing parents without following aliases. Missing
            # optional metadata is handled by its private reader.
            try:
                with self.directory(path.parent):
                    if path.is_symlink():
                        raise ValueError("Redirected local path")
            except FileNotFoundError:
                continue

    @contextmanager
    def directory(self, path, *, tree=False):
        point = self._confirm(path, tree=tree)
        flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open("/", flags)
        try:
            number = self.probe.mount_id(fd)
            if self.table.get(number, (None,))[0] != Path("/"):
                raise ValueError("Root mount changed")
            for part in (*reversed(path.parents), path):
                if not part.name:
                    continue
                opened = os.open(part.name, flags, dir_fd=fd)
                os.close(fd)
                fd = opened
                actual = self.probe.mount_id(fd)
                if actual != number and self.table.get(actual, (None,))[0] != part:
                    raise ValueError("Unexpected or replaced mount")
                number = actual
            mount, _, device, _, _ = self.table[number]
            info = os.fstat(fd)
            fsid = getattr(os.fstatvfs(fd), "f_fsid", None)
            if (mount != point or not fsid or not info.st_ino
                    or f"{os.major(info.st_dev)}:{os.minor(info.st_dev)}" != device):
                raise ValueError("Missing mount identity")
            volume = queue_core._digest([self.boot, number, *map(str, self.table[number]), fsid])
            yield fd, volume, number, info
        finally:
            os.close(fd)


class MonitorLimit(ValueError):
    pass


def observe(mounts, roots, projects, deadline):
    """Measure allocated regular-file bytes once, by nearest enrolled project."""
    seen, root_ids = set(), set()
    measured, volumes, paths = {}, {}, {}
    entries = 0
    labels = set(roots + projects)

    def visit(parent, path, project, filesystem, mount_id, depth):
        nonlocal entries
        if depth > MAX_DEPTH:
            raise MonitorLimit("Folder too deep for scan budget")
        if time.monotonic() >= deadline:
            raise MonitorLimit("Monitor timed out during scan budget")
        directory = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            before = os.fstat(directory)
            if path in labels:
                project = path
                measured[str(project)] = {
                    "filesystem_id": filesystem,
                    "directory_id": queue_core._digest([before.st_dev, before.st_ino]),
                    "allocated_bytes": 0,
                }
            with os.scandir(directory) as children:
                names = []
                for child in children:
                    entries += 1
                    if entries > MAX_ENTRIES:
                        raise MonitorLimit("Folder too large for scan budget")
                    if time.monotonic() >= deadline:
                        raise MonitorLimit("Monitor timed out during scan budget")
                    names.append(child.name)
            for name in sorted(names):
                if time.monotonic() >= deadline:
                    raise MonitorLimit("Monitor timed out during scan budget")
                child = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=directory)
                try:
                    info = os.fstat(child)
                    if mounts.probe.mount_id(child) != mount_id or info.st_dev != before.st_dev:
                        raise ValueError("Unexpected mount in monitor root")
                    if stat.S_ISDIR(info.st_mode):
                        visit(child, path / name, project, filesystem, mount_id, depth + 1)
                    elif stat.S_ISREG(info.st_mode):
                        measured[str(project)]["allocated_bytes"] += monitor_bytes(info, seen)
                finally:
                    os.close(child)
            after = os.fstat(directory)
            if (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError("Directory contents changed during monitor scan")
        finally:
            os.close(directory)

    for root in roots:
        with mounts.directory(root, tree=True) as (fd, filesystem, number, info):
            identity = (info.st_dev, info.st_ino)
            if identity in root_ids:
                raise ValueError("Aliased monitored root")
            root_ids.add(identity)
            if filesystem not in volumes:
                usage = os.fstatvfs(fd)
                if usage.f_frsize <= 0 or not 0 <= usage.f_bavail <= usage.f_blocks:
                    raise ValueError("Missing measured free space")
                volumes[filesystem] = {"free_bytes": usage.f_bavail * usage.f_frsize,
                                       "capacity_bytes": usage.f_blocks * usage.f_frsize}
            paths[str(root)] = (filesystem, identity)
            visit(fd, root, root, filesystem, number, 0)
    after = LocalMounts()
    if mounts.host != after.host or not labels.issubset(map(Path, measured)):
        raise ValueError("Missing enrolled project or changed host")
    for root in roots:
        with after.directory(root, tree=True) as (_, filesystem, _, info):
            if paths[str(root)] != (filesystem, (info.st_dev, info.st_ino)):
                raise ValueError("Monitor root changed")
    return {"projects": measured, "volumes": volumes, "entries": entries,
            "roots": {root: identity[0] for root, identity in paths.items()}, "host": mounts.host}


@contextmanager
def writer(directory):
    import fcntl

    queue_core._private(directory, directory=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not os.path.samestat(os.fstat(fd), directory.lstat()):
            raise ValueError("Monitor state directory changed")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _previous(file):
    if os.path.lexists(file):
        queue_core._private(file)
        if file.stat().st_size > MAX_STATE:
            raise ValueError("Monitor state exceeds size limit")
    data = queue_core._read(file, {"version": 1, "history": [], "active": {}, "report": None})
    if (data.keys() != {"version", "history", "active", "report"} or type(data["version"]) is not int
            or data["version"] != 1 or not isinstance(data["history"], list)
            or len(data["history"]) > storage_trends.MAX_SAMPLES
            or not all(storage_trends.valid(row) for row in data["history"])
            or not isinstance(data["active"], dict) or len(data["active"]) > MAX_ROOTS + MAX_PROJECTS
            or not all(isinstance(key, str) and re.fullmatch(r"(?:free|growth):[a-f0-9]{64}", key)
                       and type(active) is bool for key, active in data["active"].items())):
        raise ValueError("Invalid monitor state")
    return data


def _backup_previous(path, backup):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as source:
        queue_core._private(path)
        info = os.fstat(source.fileno())
        if not os.path.samestat(info, path.lstat()) or info.st_size > MAX_STATE:
            raise ValueError("Monitor state changed or exceeds size limit")
        data = source.read(MAX_STATE + 1)
        current = os.fstat(source.fileno())
        if (len(data) != info.st_size or info.st_mtime_ns != current.st_mtime_ns
                or info.st_ctime_ns != current.st_ctime_ns):
            raise ValueError("Monitor state changed while backing it up")
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def publish(path, record):
    data = queue_core._json(record)
    if len(data) > MAX_STATE:
        raise ValueError("Monitor state exceeds size limit")
    staging = Path(tempfile.mkdtemp(dir=path.parent))
    previous, candidate = staging / "previous", staging / "candidate"
    preserve_backup = False
    try:
        with candidate.open("x", encoding="ascii") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        had_previous = os.path.lexists(path)
        if had_previous:
            _backup_previous(path, previous)
        os.replace(candidate, path)
        try:
            recovery._sync(path.parent)
        except OSError:
            # A failed directory sync occurs after publication. Restore the
            # old visible state so retries can still deliver its transition.
            preserve_backup = had_previous
            if had_previous:
                os.replace(previous, path)
            else:
                path.unlink()
            preserve_backup = False
            with suppress(OSError):
                recovery._sync(path.parent)
            raise
    finally:
        if not preserve_backup:
            shutil.rmtree(staging, ignore_errors=True)


def transitions(limits, free, growth, prior):
    alerts, active = [], {}
    for kind, thresholds, measured in (("free", limits["min_free_bytes"], free),
                                       ("growth", limits.get("growth_bytes", {}), growth)):
        for name, limit in sorted(thresholds.items()):
            subject = queue_core._digest(name)
            key = kind + ":" + subject
            value = measured.get(name)
            was_active = prior.get(key, False)
            pressure = was_active if value is None else value < limit if kind == "free" else value >= limit
            active[key] = pressure
            if pressure or was_active:
                event = "raised" if pressure and not was_active else "recovered" if was_active and not pressure else ""
                alerts.append({"kind": kind, "subject": subject[:12], "active": pressure, "event": event})
    return alerts, active


def _envelope(now, status, coverage, alerts=(), *, last=None, projects=(), volumes=(), retention=()):
    monitor = {"version": 1, "status": status, "sampled_at": now, "coverage": coverage, "alerts": list(alerts),
                   "last_observation": last, "projects": list(projects), "volumes": list(volumes), "retention": list(retention)}
    return {"version": 1, "advisory": True, "scanned_at": now, "last_good": last, "partial": status == "incomplete",
                "items": [], "sources": {}, "protected_paths": [], "protected_branches": [], "github": False, "remote": False,
                "profile": "Local monitor", "monitor": monitor, "status": status, "alerts": list(alerts), "coverage": coverage,
                "sampled_at": now}


def _retention_details(row):
    family = row["family"] or {}
    return {
        "family": " / ".join(family.get(key, "") for key in build_retention.IDENTITY[:-1]) if family else "",
        "working_build": Path(row["working_build"]).name if row["working_build"] else None,
        "reasons": row["reasons"],
    }


def _forecast_scope(profile, scope):
    return queue_core._digest([scope, profile["monitor"]])


def _forecasts(file, scope):
    try:
        queue_core._private(file)
        if file.stat().st_size > 128 << 10:
            return []
        data = queue_core._read(file)
        samples = data["samples"]
        if (data.keys() == {"version", "scope", "samples"} and type(data["version"]) is int
                and data["version"] == 1 and data["scope"] == scope
                and isinstance(samples, list) and len(samples) <= storage_trends.FORECAST_SAMPLES
                and all(storage_trends.valid_forecast_sample(row) and row["scope"] == scope for row in samples)
                and all(a["at"] < b["at"] for a, b in zip(samples, samples[1:]))):
            return samples
    except ERRORS:
        pass
    return []


def _limits(config, volume_by_root):
    limits = {}
    for field in ("claim_min_free_bytes", "min_free_bytes"):
        values = {}
        for root, amount in config.get(field, {}).items():
            volume = volume_by_root.get(root)
            if volume is not None:
                values[volume] = max(amount, values.get(volume, 0))
        limits[field] = values
    return limits


def forecast_view(path, state):
    """Read only explicitly enrolled, currently pinned monitor roots and their history."""
    try:
        path = path.expanduser().absolute()
        mounts = LocalMounts()
        mounts.local(path, state)
        profile = _profile(path)
        roots, projects, config = _configuration(profile, path, state)
        scope = queue_core._digest([list(map(str, roots)), list(map(str, projects))])
        file = state / "monitor" / scope[:24] / "forecast.json"
        try:
            mounts.local(file)
            for directory in (state, file.parent.parent, file.parent):
                queue_core._private(directory, directory=True)
            samples = _forecasts(file, _forecast_scope(profile, scope))
        except ERRORS:
            samples = []
        ids = {}
        identities = {}
        for root in roots:
            with mounts.directory(root, tree=True) as (fd, volume, _, info):
                usage = os.fstatvfs(fd)
                key = (str(info.st_dev), usage.f_fsid, usage.f_blocks * usage.f_frsize)
                ids[str(root)] = volume
                identities.setdefault(key, set()).add(volume)
        limits = _limits(config, ids)
        return {key: (volume, samples, limits["claim_min_free_bytes"].get(volume),
                      limits["min_free_bytes"].get(volume))
                for key, volumes in identities.items() if len(volumes) == 1 for volume in volumes}
    except (*ERRORS, AttributeError):
        return {}


def _prior_forecast_volumes(previous):
    monitor = previous.get("monitor") if isinstance(previous, dict) else None
    volumes = monitor.get("volumes") if isinstance(monitor, dict) else None
    if not isinstance(volumes, list) or len(volumes) > MAX_ROOTS:
        return {}
    return {row["id"]: row for row in volumes
            if isinstance(row, dict) and isinstance(row.get("id"), str)
            and re.fullmatch(r"[a-f0-9]{12}", row["id"])}


def _forecast_rows(observed, config, samples, changes, previous, now):
    limits = _limits(config, observed["roots"])
    former = _prior_forecast_volumes(previous)
    alerts = []
    rows = []
    for volume, info in observed["volumes"].items():
        subject = volume[:12]
        minimum = limits["claim_min_free_bytes"].get(volume)
        target = limits["min_free_bytes"].get(volume)
        estimate = storage_trends.forecast(samples, volume, minimum, target, now)
        free = info["free_bytes"]
        preceding = former.get(subject, {})
        was_active = preceding.get("forecast_warning") is True
        # The legacy target alert reports measured deficits. Keep a forecast
        # alert active once the forecasted crossing actually occurs.
        if target is not None and free < target and not was_active:
            warning = storage_trends.warning(dict(estimate, seconds_to_target=None), free, minimum, None)
        else:
            warning = storage_trends.warning(estimate, free, minimum, target)
        same_policy = (minimum, target) == (preceding.get("claim_min_bytes"), preceding.get("target_bytes"))
        if was_active and same_policy and estimate["confidence_reason"] == "insufficient_history":
            warning = True
        if warning or was_active:
            event = "raised" if warning and not was_active else "recovered" if was_active and not warning else ""
            alerts.append({"kind": "forecast", "subject": subject, "active": warning, "event": event})
        rows.append(dict(changes[volume], **info, id=subject, forecast=estimate, forecast_warning=warning,
                         target_bytes=target, claim_min_bytes=minimum,
                         claim_min_origin="monitor_profile" if minimum is not None else None,
                         can_claim_by_disk=free >= minimum if minimum is not None else None))
    present = {row["id"] for row in rows}
    alerts.extend(
        {"kind": "forecast", "subject": subject, "active": False, "event": "retired",
         "reason": "filesystem_changed"}
        for subject in sorted(former.keys() - present) if former[subject].get("forecast_warning") is True
    )
    return rows, alerts


def _complete(state, path, profile, mounts, roots, projects, config, families, scope, directory, before, now):
    deadline = time.monotonic() + MAX_SECONDS
    observed = observe(mounts, roots, projects, deadline)
    identifiers = {name: queue_core._digest(name) for name in observed["projects"]}
    current = storage_trends.sample(dict(observed, projects={
        identifiers[name]: info for name, info in observed["projects"].items()
    }), scope, now)
    if not current:
        raise ValueError("Incomplete monitor observation")
    history = before["history"]
    previous = history[-1] if history else None
    changes = storage_trends.compare(previous, current)
    free = {root: observed["volumes"][volume]["free_bytes"] for root, volume in observed["roots"].items()}
    alerts, active = transitions(config, free, {
        name: changes["projects"][key]["growth_bytes"] for name, key in identifiers.items()
    }, before["active"])
    forecast_scope = _forecast_scope(profile, scope)
    forecast_file = directory / "forecast.json"
    forecast_sample = {"scope": forecast_scope, "at": now, "volumes": observed["volumes"]}
    forecast_samples = _forecasts(forecast_file, forecast_scope)
    if storage_trends.valid_forecast_sample(forecast_sample):
        forecast_samples = [*forecast_samples, forecast_sample][-storage_trends.FORECAST_SAMPLES:]
    volume_rows, forecast_alerts = _forecast_rows(observed, config, forecast_samples, changes["volumes"],
                                                  before["report"], now)
    alerts.extend(forecast_alerts)
    retention = build_retention.Snapshot(state, families, now=now, stop_at=deadline, local=mounts.local)
    details = [_retention_details(row) for row in retention.working(roots)]
    status = "warning" if any(row["active"] for row in alerts) else "healthy"
    report = _envelope(
        now, status, {"complete": True, "reason": "", "roots": len(roots), "entries": observed["entries"]},
        alerts, last=now, retention=details,
        projects=[dict(changes["projects"][key], project=Path(name).name, id=key[:12],
                       allocated_bytes=observed["projects"][name]["allocated_bytes"])
                  for name, key in identifiers.items()],
        volumes=volume_rows,
    )
    # Writers never traverse queue state. Recheck private destination and
    # profile immediately before replacing one complete record.
    live = LocalMounts()
    live.local(path, directory)
    if _profile(path) != profile:
        raise ValueError("Monitor profile changed during observation")
    publish(directory / "latest.json", {"version": 1, "history": storage_trends.record(history, current),
                                             "active": active, "report": report})
    if forecast_samples and forecast_samples[-1]["at"] == now:
        # The companion series never advances when the authoritative observation fails.
        with suppress(*ERRORS):
            live.local(forecast_file)
            publish(forecast_file, {"version": 1, "scope": forecast_scope, "samples": forecast_samples})
    return 2 if status == "warning" else 0, report


def run(path, state):
    now = time.time()
    reason = "monitor_unavailable"
    last = None
    active = {}
    before = None
    readable_latest = None
    try:
        mounts = LocalMounts()
        mounts.local(path, state)
        profile = _profile(path)
        roots, projects, config = _configuration(profile, path, state)
        scope = queue_core._digest([list(map(str, roots)), list(map(str, projects))])
        directory = state / "monitor" / scope[:24]
        latest = directory / "latest.json"
        queue_core._outside_repo(latest)
        if os.path.lexists(directory):
            for folder in (state, directory.parent, directory):
                queue_core._private(folder, directory=True)
            mounts.local(latest)
            readable_latest = latest
        for root in roots:
            mounts._confirm(root, tree=True)
        recovery._directory(directory, create=True)
        for folder in (state, directory.parent, directory):
            queue_core._private(folder, directory=True)
        reason = "monitor_busy_or_state_unavailable"
        with writer(directory):
            before = _previous(latest)
            last = before["history"][-1]["at"] if before["history"] else None
            active = before["active"]
            if last is not None and now <= last:
                reason = "clock_reversed"
                raise ValueError("Monitor clock did not move forward")
            reason = "observation_or_state_write_failed"
            return _complete(state, path, profile, mounts, roots, projects, config, profile.get("build_families", []),
                             scope, directory, before, now)
    except ERRORS as exc:
        if isinstance(exc, MonitorLimit):
            reason = "scan_timeout" if "timed out" in str(exc) else "folder_too_large"
            print(f"{exc} ({MAX_ENTRIES} entries, {MAX_DEPTH} levels, {MAX_SECONDS} seconds). "
                  "Monitor smaller subfolders.", file=sys.stderr)
        else:
            print("Local monitor incomplete. Check enrollment, storage or a concurrent run.", file=sys.stderr)
        # A busy writer or unavailable enrolled root can fail before the
        # locked read. Atomic publication still leaves a complete local snapshot.
        if before is None and readable_latest is not None:
            with suppress(*ERRORS):
                before = _previous(readable_latest)
                last = before["history"][-1]["at"] if before["history"] else None
                active = before["active"]
        continuing = [
            {"kind": kind, "subject": subject[:12], "active": True, "event": ""}
            for key, pressure in sorted(active.items()) if pressure
            for kind, subject in [key.split(":", 1)]
        ]
        prior = _prior_forecast_volumes(before["report"] if before else None)
        continuing.extend(
            {"kind": "forecast", "subject": subject, "active": True, "event": ""}
            for subject, row in sorted(prior.items()) if row.get("forecast_warning") is True
        )
        return 1, _envelope(now, "incomplete", {"complete": False, "reason": reason}, continuing, last=last)


def command(opts, state):
    code, report = run(opts.profile.absolute(), state)
    if opts.json:
        print(json.dumps(report, allow_nan=False))
    else:
        from queue_pressure import forecast_line

        print("Local monitor " + report["status"])
        for volume in report["monitor"]["volumes"]:
            print(f"Filesystem {volume['id']} · {volume['free_bytes']} free bytes")
            print(forecast_line(volume["forecast"]))
        for alert in report["alerts"]:
            if alert["event"]:
                print(f"{alert['kind']} {alert['event']} ({alert['subject']})")
    return code
