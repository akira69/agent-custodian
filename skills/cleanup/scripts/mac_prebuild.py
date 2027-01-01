"""Advisory census of Mac application packages in one explicit build effort."""
import json
import os
import plistlib
import re
import stat
import sys
import time
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path
from xml.parsers.expat import ExpatError

import build_evidence
import build_retention
import mac_prebuild_fs as fs
from storage_trends import BASIS, MAX_GAP

RECENT_RUNS = 10
MAX_COPIES = 500
MAX_PREVIOUS = 8 << 20
EXCLUDED = {
    "assets", "binaries", "cache", "content", "deriveddatacache", "intermediate",
    "logs", "plugins", "source",
}
STAGE = ("Saved", "StagedBuilds", "Mac")
PROOF_ALLOWED_HOLDS = {"working_proof", "enrolled_working_proof", ".keep"}
IDENTITY_ERRORS = fs.ERRORS + (plistlib.InvalidFileException, ExpatError, OverflowError, RecursionError, TypeError)
COMPARISON_ERRORS = fs.ERRORS + (RuntimeError, TypeError)
INSTRUCTION = ("Review the exact paths and evidence before packaging. Reuse an existing copy only if it "
               "meets the current need. Keep source, editable assets, logs, saves and proof. "
               "The report grants no cleanup approval.")


class _UniqueFields(dict):
    def __setitem__(self, key, value):
        if key in self:
            raise fs.Hold("conflicting_metadata_fields")
        super().__setitem__(key, value)


def _unique_json(raw):
    def unique(pairs):
        data = _UniqueFields()
        for key, value in pairs:
            data[key] = value
        return data

    return json.loads(raw, object_pairs_hook=unique)


def _name(value):
    return (isinstance(value, str) and value not in ("", ".", "..") and value.isprintable()
            and not any(char in value for char in "/\\:") and len(os.fsencode(value)) <= 255)


def _bounded_int(value):
    return type(value) is int and 0 <= value < 2**63


def _identity(tree, app, executable):
    raw, _ = tree.read(app / "Contents/Info.plist")
    data = plistlib.loads(raw, dict_type=_UniqueFields)
    if not isinstance(data, dict) or not _name(data.get("CFBundleExecutable")):
        raise fs.Hold("unavailable_bundle_identity")
    if data["CFBundleExecutable"] != executable:
        return False
    identity = data.get("CFBundleIdentifier")
    if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,254}", identity):
        raise fs.Hold("unavailable_bundle_identity")
    folder = app / "Contents/MacOS"
    with tree.directory(folder) as fd:
        info = tree.info_at(fd, executable, folder / executable)
        if not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o111:
            raise fs.Hold("unsafe_or_unavailable_executable")
        with tree.opened(fd, executable, info) as opened:
            revision = data.get("CFBundleVersion")
            return identity, revision if _name(revision) else None, fs.architectures(opened, info.st_size)


class Scan:
    def __init__(self, tree, executable, marker, enrollment=None):
        self.tree = tree
        self.executable = executable
        self.marker = marker
        self.enrollment = enrollment
        self.runs = {}
        self.issues = set()
        self.copies = 0

    def _apps(self, fd, folder, role, owner, holds, names):
        for name in names:
            if not name.casefold().endswith(".app"):
                continue
            path = folder / name
            observed = 0
            try:
                info = self.tree.info_at(fd, name, path)
                observed = info.st_mtime_ns
                if not stat.S_ISDIR(info.st_mode):
                    raise fs.Hold("redirected_app")
                metadata = _identity(self.tree, path, self.executable)
                if metadata is False:
                    continue
                identity, revision, architectures = metadata
            except IDENTITY_ERRORS as exc:
                # A malformed package might be for the requested executable.
                self.issues.add("unavailable_bundle_identity")
                identity = revision = None
                architectures = ()
                holds_for_copy = [str(exc) if isinstance(exc, fs.Hold) else "unavailable_bundle_identity"]
            else:
                holds_for_copy = []
            self.copies += 1
            if self.copies > MAX_COPIES:
                raise fs.Hold("copy_limit")
            run = self.runs.setdefault(owner, {"copies": [], "holds": set(), "observed_ns": 0})
            run["observed_ns"] = max(run["observed_ns"], observed)
            if role == "archive":
                run["holds"].update(holds)
            run["copies"].append({"path": str(path), "role": role, "bundle_id": identity,
                                  "revision": revision, "architectures": architectures, "holds": sorted(holds) + holds_for_copy, "allocated_bytes": None})

    def _intermediates(self, fd, path, holds, depth):
        # Separate from the final package even when tmp contains archive/ or logs/.
        names = self.tree.members(fd, depth)
        if ".git" in names:
            return
        holds = holds | (fs.PROTECTED & set(names)) | {"intermediate_review"}
        self._apps(fd, path, "intermediate", path, holds, names)
        for name in names:
            if name.startswith(".") or name.casefold().endswith(".app") or name.casefold() in EXCLUDED:
                continue
            child = path / name
            info = self.tree.info_at(fd, name, child)
            if stat.S_ISLNK(info.st_mode):
                self.issues.add("redirected_intermediate")
            elif stat.S_ISDIR(info.st_mode):
                with self.tree.opened(fd, name, info) as sub:
                    self._intermediates(sub, child, holds, depth + 1)

    def _walk(self, fd, path, owner=None, source=False, inherited=frozenset(), depth=0):
        names = self.tree.members(fd, depth)
        holds = inherited | (fs.PROTECTED & set(names))
        # A known revision's generated source tree may contain its staging
        # copy. Leave the checkout held and enter only the staging layout.
        if ".git" in names and not source:
            if path == self.tree.root:
                self.issues.add("root_is_a_git_checkout")
            return
        if not source and {"archive", "logs"} & set(names):
            owner = path
        if path.parts[-len(STAGE):] == STAGE:
            fallback = path.parents[2]
            if not fallback.is_relative_to(self.tree.root):
                fallback = self.tree.root
            self._apps(fd, path, "staged", owner or fallback, holds, names)
            return
        for name in names:
            if name.startswith(".") or name.casefold().endswith(".app") or name.casefold() in EXCLUDED:
                continue
            if name.casefold() == "saved" and name != "Saved":
                continue
            if path.name == "Saved" and name != "StagedBuilds":
                continue
            if path.parts[-2:] == ("Saved", "StagedBuilds") and name != "Mac":
                continue
            if name.casefold() == "src" and owner is None:
                continue
            if source and name == "archive":
                continue
            child = path / name
            try:
                info = self.tree.info_at(fd, name, child)
                if not stat.S_ISDIR(info.st_mode):
                    if stat.S_ISLNK(info.st_mode):
                        if name.casefold() == "tmp" and not source:
                            self.issues.add("redirected_intermediate")
                        elif name == "archive":
                            self.issues.add("redirected_archive")
                        elif (name == STAGE[0] or child.parts[-2:] == STAGE[:2]
                              or child.parts[-3:] == STAGE or name.casefold() == "src"):
                            self.issues.add("redirected_staging")
                    continue
                with self.tree.opened(fd, name, info) as sub:
                    if name.casefold() == "tmp":
                        if not source:
                            self._intermediates(sub, child, holds, depth + 1)
                    elif name == "archive":
                        members = self.tree.members(sub, depth + 1)
                        archive_holds = holds | (fs.PROTECTED & set(members))
                        self._apps(sub, child, "archive", owner, archive_holds, members)
                    else:
                        self._walk(sub, child, owner, source or name.casefold() == "src", holds, depth + 1)
            except fs.ERRORS as exc:
                if isinstance(exc, fs.Hold) and str(exc) in {"entry_limit", "copy_limit"}:
                    raise
                self.issues.add(str(exc) if isinstance(exc, fs.Hold) else "discovery_unavailable")

    def _package_stamp(self, path, row):
        packaged = None
        for phase in ("editor", "package", "shell"):
            log = path / "logs" / (phase + ".exit")
            try:
                raw, info = self.tree.read(log, 64)
                row["evidence"].append(str(log))
                if raw.strip() != b"0":
                    return None
                if phase == "package":
                    packaged = info.st_mtime_ns
            except FileNotFoundError:
                if phase != "shell":
                    return None
            except fs.ERRORS:
                return None
        return packaged

    def _marker(self, path, row):
        if self.marker is None:
            return None
        proof = path / self.marker
        try:
            raw, info = self.tree.read(proof)
        except FileNotFoundError:
            return None
        except fs.ERRORS:
            row["holds"].add("working_proof_unavailable")
            row["evidence"].append(str(proof))
            return None
        row["evidence"].append(str(proof))
        row["holds"].add("working_proof")
        try:
            data = _unique_json(raw)
            if (info.st_uid == os.getuid() and not info.st_mode & 0o022 and info.st_nlink == 1
                    and isinstance(data, dict) and data.keys() == {"bundle", "packaged"}
                    and _bounded_int(data["packaged"]) and isinstance(data["bundle"], str)
                    and re.fullmatch("[0-9a-f]{64}", data["bundle"])):
                return data
        except (ValueError, RecursionError):
            pass
        row["holds"].add("working_proof_unavailable")
        return None

    def _refresh_holds(self, path, row):
        """Recheck exact package directories for pins and active writers."""
        protected = {path, *(Path(copy["path"]).parent for copy in row["copies"] if copy["role"] == "archive")}
        for directory in protected:
            try:
                with self.tree.directory(directory) as fd:
                    row["holds"].update(fs.protection(fd))
            except fs.ERRORS:
                row["holds"].add("protection_check_unavailable")
                self.issues.add("protection_check_unavailable")

    def _inspect(self, path, row):
        copies = row["copies"]
        archive = [copy for copy in copies if copy["role"] == "archive"]
        if not archive:
            for copy in copies:
                row["holds"].update(copy["holds"])
        identities = {copy["bundle_id"] for copy in copies}
        identity = next(iter(identities)) if len(identities) == 1 else None
        if len(identities) > 1 or len(archive) > 1:
            row["holds"].add("conflicting_bundle_identity")
            self.issues.add("conflicting_bundle_identity")
        architecture_sets = {copy["architectures"] for copy in copies if copy["architectures"]}
        if len(architecture_sets) > 1:
            row["holds"].add("conflicting_executable_architecture")
            self.issues.add("conflicting_executable_architecture")
        if len(archive) == 1:
            revision, architectures = archive[0]["revision"], archive[0]["architectures"]
        else:
            revision = None
            architectures = next(iter(architecture_sets)) if len(architecture_sets) == 1 else ()
        row.update(path=str(path), evidence=[], bundle_id=identity, revision=revision, architectures=architectures)
        row["packaged_ns"] = self._package_stamp(path, row) if len(archive) == 1 and identity else None
        proof = self._marker(path, row) if archive else None
        self._refresh_holds(path, row)
        stamped = row["packaged_ns"]
        mismatch = proof is not None and stamped is not None and stamped != proof["packaged"]
        prove = (proof is not None and stamped is not None and not mismatch
                 and row["holds"] <= PROOF_ALLOWED_HOLDS)
        row["verified"] = False
        files = {}
        coverage = True
        for copy in copies:
            try:
                observed, digest, holds = self.tree.inspect(Path(copy["path"]), prove and copy in archive)
                files.update(observed)
                copy["allocated_bytes"] = sum(observed.values())
                copy["holds"].extend(holds)
                if copy in archive:
                    row["holds"].update(holds)
                if prove and copy in archive and digest is not None:
                    mismatch = (digest != proof["bundle"] or
                                _identity(self.tree, Path(copy["path"]), self.executable) != (identity, revision, architectures))
                    row["verified"] = not mismatch
            except IDENTITY_ERRORS as exc:
                coverage = False
                copy["holds"].append(str(exc) if isinstance(exc, fs.Hold) else "footprint_unavailable")
                self.issues.add("footprint_unavailable")
                row["holds"].add("footprint_unavailable")
        self._refresh_holds(path, row)
        if row["verified"]:
            checked = {"evidence": [], "holds": set()}
            current_stamp = self._package_stamp(path, checked)
            current_proof = self._marker(path, checked)
            row["verified"] = current_stamp == stamped and current_proof == proof
            mismatch = (current_stamp is not None and current_stamp != stamped
                        or current_proof is not None and current_proof != proof)
        blocked_proof = (row["holds"] & fs.PROTECTED) - PROOF_ALLOWED_HOLDS
        if proof is not None and not row["verified"] and not blocked_proof:
            row["holds"].add("working_proof_changed" if mismatch else "working_proof_unavailable")
        row["allocated_bytes"] = sum(files.values()) if coverage else None
        return files

    def _enrolled_working(self):
        if self.enrollment is None:
            return
        record = Path(self.enrollment["success_record"])
        try:
            with _working_record(self.tree.local, self.enrollment) as (path, expected_digest):
                matches = [(row, copy) for directory, row in self.runs.items() if row["bundle_id"]
                           for copy in row["copies"] if copy["role"] == "archive"
                           and path in (directory, Path(copy["path"]))]
                if len(matches) != 1:
                    raise fs.Hold("working_build_unverified")
                row, copy = matches[0]
                self._refresh_holds(Path(row["path"]), row)
                if (not row["holds"] <= PROOF_ALLOWED_HOLDS
                        or not _architecture_matches(self.enrollment["architecture"], row["architectures"])):
                    raise fs.Hold("working_build_unverified")
                _, digest, holds = self.tree.inspect(path, True)
                metadata = _identity(self.tree, Path(copy["path"]), self.executable)
                self._refresh_holds(Path(row["path"]), row)
                if (holds or digest != expected_digest
                        or metadata != (row["bundle_id"], row["revision"], row["architectures"])
                        or not row["holds"] <= PROOF_ALLOWED_HOLDS):
                    raise fs.Hold("working_build_unverified")
            row["verified"] = True
            row["holds"].add("enrolled_working_proof")
            row["evidence"].append(str(record))
        except (*IDENTITY_ERRORS, *build_retention.ERRORS):
            self.issues.add("working_build_unverified")

    def run(self, ancestor_holds):
        try:
            self._walk(self.tree.fd, self.tree.root, inherited=ancestor_holds)
        except fs.ERRORS as exc:
            self.issues.add(str(exc) if isinstance(exc, fs.Hold) else "discovery_unavailable")
        observations = {}
        all_files = {}
        for path, row in self.runs.items():
            files = self._inspect(path, row)
            all_files.update(files)
            observations[path] = files
        self._enrolled_working()
        families = defaultdict(list)
        for row in self.runs.values():
            if row["bundle_id"]:
                families[row["bundle_id"], row["architectures"]].append(row)

        result_families = []
        for (identity, architectures), rows in sorted(families.items()):
            tested = [row for row in rows if row["verified"] and row["holds"] <= PROOF_ALLOWED_HOLDS]
            latest = max((row["packaged_ns"] for row in tested if row["packaged_ns"] is not None), default=None)
            family = {"root": str(self.tree.root), "platform": "macOS",
                      "target": self.executable, "bundle_id": identity, "architectures": list(architectures)}
            if self.enrollment and _architecture_matches(self.enrollment["architecture"], architectures):
                family.update({key: self.enrollment[key] for key in build_retention.IDENTITY})
            candidates = [dict(row, family=family, complete=not self.issues, **(
                {"allocations": observations[Path(row["path"])]} if row["allocated_bytes"] is not None else {}
            )) for row in rows]
            summary = build_evidence.family_summary(candidates, family, {row["path"] for row in tested})
            superseded = set(summary["possible_supersession"])
            for row in rows:
                if row in tested:
                    working = row["packaged_ns"] == latest or "enrolled_working_proof" in row["holds"]
                    row["status"] = "working" if working else "tested"
                elif row["path"] in superseded:
                    row["status"] = "superseded_review"
            result_families.append(dict(summary, bundle_id=identity, executable=self.executable,
                                        run_count=len(rows), copy_count=sum(len(row["copies"]) for row in rows)))
        for row in self.runs.values():
            row.setdefault("status", "protected" if row["holds"] else
                           ("untested" if row["packaged_ns"] is not None else "incomplete"))
            row["holds"] = sorted(row["holds"])

        # Unstamped or failed packages remain observable. Order by observed copy
        # time when the successful package timestamp is unavailable.
        order = sorted(self.runs, key=lambda path: (self.runs[path]["packaged_ns"] or
                                                   self.runs[path]["observed_ns"], str(path)), reverse=True)
        recent_files = {}
        for path in order[:RECENT_RUNS]:
            recent_files.update(observations[path])
        recent = sum(recent_files.values()) if not self.issues else None
        return [self.runs[path] for path in order], result_families, recent, sum(all_files.values())


def _comparison(local, path, current):
    unknown = {"status": "unknown", "free_delta_bytes": None, "package_delta_bytes": None,
               "elapsed_seconds": None}
    if not path:
        return dict(unknown, reason="no_prior_report")
    try:
        path = path.expanduser().absolute()
        with local.directory(path.parent) as fd:
            raw, _ = fs.Tree(local, path.parent, fd).read(path, MAX_PREVIOUS)
        old = _unique_json(raw)
        now = current["sampled_ns"]
        if not isinstance(old, dict) or type(old.get("version")) is not int:
            return dict(unknown, reason="invalid_prior_report")
        if current["partial"] or old.get("partial") is not False:
            return dict(unknown, reason="partial_coverage")
        if (old.get("version"), old.get("scope")) != (current["version"], current["scope"]):
            return dict(unknown, reason="scope_changed")
        then, free = old.get("sampled_ns"), old.get("free_bytes")
        packages = old.get("allocated_bytes")
        if not (all(_bounded_int(x) for x in (then, free, packages))
                and 0 < now - then <= MAX_GAP * 10**9):
            return dict(unknown, reason="incomparable_observation")
        return {"status": "comparable", "reason": None, "free_delta_bytes": current["free_bytes"] - free,
                "package_delta_bytes": current["allocated_bytes"] - packages,
                "elapsed_seconds": (now - then) / 10**9}
    except COMPARISON_ERRORS:
        return dict(unknown, reason="invalid_or_unavailable_prior_report")


def retention(report, keep):
    """Forecast only. Never release a pin, consume a proof or authorize removal."""
    for family in report["families"]:
        rows = [row for row in report["runs"] if row["path"] in family["members"]]
        stamps = sorted({row["packaged_ns"] for row in rows if row["verified"] and row["packaged_ns"] is not None}, reverse=True)
        cutoff = stamps[keep - 1] if not report["partial"] and len(stamps) >= keep else None
        family["retention"] = {"target": keep, "verified_versions": len(stamps),
                               "status": "hold" if cutoff is None else "review"}
        for row in rows:
            older = cutoff is not None and row["packaged_ns"] is not None and row["packaged_ns"] < cutoff
            if older and row["status"] == "tested" and set(row["holds"]) == {"working_proof"}:
                row["retention"] = "review_proof"
            elif older and row["status"] == "superseded_review":
                row["retention"] = "review_archive"
            else:
                row["retention"] = "keep"


def _architecture_matches(architecture, observed):
    aliases = {"aarch64": "arm64", "x64": "x86_64", "amd64": "x86_64"}
    cpu = architecture.casefold()
    if cpu in {"universal", "universal2"}:
        return observed == ("arm64", "x86_64")
    return observed == (aliases.get(cpu, cpu),)


def _enrollment(local, path, root, target):
    import queue_core

    path = path.expanduser().absolute()
    with local.directory(path.parent) as parent:
        raw, info = fs.Tree(local, path.parent, parent).read(path, 256 << 10)
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
        raise fs.Hold("build_profile_not_private")
    queue_core._outside_repo(path)
    data = _unique_json(raw)
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise fs.Hold("invalid_build_profile")
    families = data.get("build_families", [])
    build_retention.validate(families)
    return next((f for f in families if f["root"] == str(root) and f["target"] == target), None)


@contextmanager
def _working_record(local, enrollment):
    import queue_core

    record = Path(enrollment["success_record"])
    with local.directory(record.parent) as parent:
        reader = fs.Tree(local, record.parent, parent)
        raw, info = reader.read(record, 16 << 10)
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise fs.Hold("working_build_unverified")
        queue_core._outside_repo(record)
        data = _unique_json(raw)
        path = build_retention.record_path(data, enrollment, time.time(), nested=True)
        yield path, data["inventory_digest"]
        current, current_info = reader.read(record, 16 << 10)
        if current != raw or fs.signature(current_info) != fs.signature(info):
            raise fs.Hold("working_build_unverified")


def _checked_inventory(tree, path):
    with tree.directory(path) as package, tree.directory(path.parent) as parent:
        initial = fs.signature(os.fstat(package))
        if initial != fs.signature(tree.info_at(parent, path.name, path)):
            raise fs.Hold("changed_bundle")
        allocated, digest, holds = tree.inspect(path, True)
        if initial != fs.signature(tree.info_at(parent, path.name, path)):
            raise fs.Hold("changed_bundle")
    if not digest or holds:
        raise ValueError("Tested build inventory is unavailable or held")
    return allocated, digest, holds


def inventory_digest(path):
    """Produce the Mac success record digest for a checked local package directory."""
    local = fs.Local()
    with local.directory(path.parent) as parent:
        _, digest, _ = _checked_inventory(fs.Tree(local, path.parent, parent), path)
    return digest


def _enrolled_package(scan, enrollment):
    try:
        if sys.platform == "darwin":
            with _working_record(scan.tree.local, enrollment) as (tested, expected_digest):
                observed, digest, holds = _checked_inventory(scan.tree, tested)
                if digest != expected_digest:
                    raise fs.Hold("working_build_unverified")
            path = str(tested)
        else:
            path = build_retention.working_path(enrollment)
            observed, _, holds = scan.tree.inspect(Path(path), False)
    except build_retention.ERRORS:
        scan.issues.add("working_build_unverified")
        return [], [], None, None
    allocations = sum(observed.values())
    row = {"path": path, "status": "working", "verified": True, "family": {
        k: enrollment[k] for k in build_retention.IDENTITY},
        "allocated_bytes": allocations, "holds": sorted(set(holds) | {"working_proof"}),
        "evidence": [enrollment["success_record"]], "copies": [], "packaged_ns": None, "bundle_id": None}
    summary = build_evidence.family_summary([dict(row, allocations=observed)], row["family"], {path})
    summary.update(bundle_id=None, executable=scan.executable, run_count=1, copy_count=0)
    return [row], [summary], allocations, allocations


def command(opts):
    root = opts.root.expanduser().absolute()
    report = {"version": 1, "scope": {"root": str(root), "executable": opts.executable,
                                     "working_marker": opts.working_marker, "basis": BASIS},
              "partial": True, "sampled_ns": time.time_ns(), "free_bytes": None,
              "runs": [], "families": [], "recent_allocated_bytes": None, "allocated_bytes": None,
              "recent_run_limit": RECENT_RUNS, "growth_threshold_bytes": opts.growth_bytes,
              "ancestor_holds": [], "issues": [], "warnings": [], "instruction": INSTRUCTION}
    report["scope"].update(include_intermediates=True, keep_working=opts.keep_working)
    report["comparison"] = {"status": "unknown", "reason": "partial_coverage",
                            "free_delta_bytes": None, "package_delta_bytes": None, "elapsed_seconds": None}
    try:
        if (root == Path("/") or not _name(opts.executable)
                or opts.working_marker is not None
                and (not _name(opts.working_marker) or opts.working_marker in fs.PROOF_RESERVED)
                or not 0 < opts.growth_bytes < 2**63):
            raise fs.Hold("invalid_effort_or_options")
        local = fs.Local()
        profile = getattr(opts, "profile", None)
        enrollment = _enrollment(local, profile, root, opts.executable) if profile else None
        if profile and not enrollment:
            raise fs.Hold("build_family_not_enrolled")
        report["scope"]["family"] = ({k: enrollment[k] for k in build_retention.IDENTITY}
                                     if enrollment else None)
        inherited = set()
        with local.directory(root, ancestor_holds=inherited) as fd:
            tree = fs.Tree(local, root, fd)
            report["scope"].update(host=local.host, mount=list(tree.mount), root_inode=tree.info.st_ino)
            scan = Scan(tree, opts.executable, opts.working_marker, enrollment)
            if enrollment and enrollment["platform"].casefold() not in {"mac", "macos", "darwin", "osx"}:
                result = _enrolled_package(scan, enrollment)
            else:
                result = scan.run({marker.name for marker in inherited})
            (report["runs"], report["families"], report["recent_allocated_bytes"],
             report["allocated_bytes"]) = result
            fresh_holds = set()
            try:
                with local.directory(root, ancestor_holds=fresh_holds) as fresh:
                    if fs.signature(os.fstat(fresh)) != fs.signature(tree.info) or local.mount(fresh) != tree.mount:
                        scan.issues.add("effort_changed")
            except fs.ERRORS:
                scan.issues.add("effort_changed")
            report["ancestor_holds"] = sorted(map(str, inherited | fresh_holds))
            if inherited != fresh_holds:
                scan.issues.add("ancestor_protection_changed")
            usage = os.fstatvfs(fd)
            report["free_bytes"] = usage.f_bavail * usage.f_frsize
            report["sampled_ns"] = time.time_ns()
            report["issues"] = sorted(scan.issues)
            report["partial"] = bool(scan.issues)
        report["comparison"] = _comparison(local, opts.previous, report)
        if len(report["families"]) == 1:
            report["families"][0]["growth_bytes"] = report["comparison"]["package_delta_bytes"]
    except fs.ERRORS as exc:
        report["issues"].append(str(exc) if isinstance(exc, fs.Hold) else "effort_unavailable")
    runs = report["runs"]
    report["run_count"] = len(runs)
    report["copy_count"] = sum(len(row["copies"]) for row in runs)
    if runs:
        report["warnings"].append("existing_package")
    if not report["partial"] and any("possible_reuse" in f["reasons"] for f in report["families"]):
        report["warnings"].append("possible_reuse")
    recent = report["recent_allocated_bytes"]
    if not report["partial"] and len(runs) > 1 and recent is not None and recent >= opts.growth_bytes:
        report["warnings"].append("recent_package_growth")
    observed = report["comparison"]["package_delta_bytes"]
    if not report["partial"] and observed is not None and observed >= opts.growth_bytes:
        report["warnings"].append("observed_package_growth")
    if report["partial"]:
        report["recent_allocated_bytes"] = report["allocated_bytes"] = None
        changed = {"effort_changed", "ancestor_protection_changed"} & set(report["issues"])
        for row in runs:
            if changed:
                row["status"] = "protected"
                row["verified"] = False
                row["holds"] = sorted(set(row["holds"]) | changed)
            elif row["status"] == "superseded_review":
                row["status"] = "untested"
            elif row["status"] == "working":
                row["status"] = "tested"
    if opts.keep_working:
        retention(report, opts.keep_working)
    report["status"] = "incomplete" if report["partial"] else ("warning" if report["warnings"] else "healthy")
    if opts.json:
        print(json.dumps(report, sort_keys=True))
    else:
        _print(report)
    return {"incomplete": 1, "warning": 2, "healthy": 0}[report["status"]]


def _print(report):
    scope = report["scope"]
    print(f"Pre-package review for {scope['root']} ({scope['executable']})")
    runs, copies = report["run_count"], report["copy_count"]
    print(f"{report['status']}: {runs} {'run' if runs == 1 else 'runs'}, "
          f"{copies} {'app copy' if copies == 1 else 'app copies'}")
    print(report["instruction"])
    for item in report["issues"] + report["warnings"]:
        print(f"  {item}")
    for marker in report["ancestor_holds"]:
        print(f"  Ancestor protection: {marker}")
    comparison = report["comparison"]
    change = comparison["free_delta_bytes"]
    allocated_change = comparison["package_delta_bytes"]
    recent = report["recent_allocated_bytes"]
    threshold = report["growth_threshold_bytes"]
    print(f"Estimated allocated package bytes across the latest {RECENT_RUNS} runs: "
          f"{recent if recent is not None else 'unknown'} (warning threshold {threshold})")
    print(f"Observed allocated package change in bytes: "
          f"{allocated_change if allocated_change is not None else comparison['reason']}")
    print(f"Measured filesystem free-space change in bytes: "
          f"{change if change is not None else comparison['reason']}")
    for row in report["runs"]:
        size = row["allocated_bytes"]
        print(f"  {row['status']}  {row['path']}  "
              f"({size if size is not None else 'unknown'} allocated bytes)")
        if "retention" in row:
            print(f"    retention: {row['retention']}")
        for copy in row["copies"]:
            print(f"    {copy['role']}  {copy['path']}  [{copy['bundle_id'] or 'identity unavailable'}]")
            if copy["holds"]:
                print("      " + ", ".join(copy["holds"]))
        for value in row["evidence"] + row["holds"]:
            print(f"    {value}")
