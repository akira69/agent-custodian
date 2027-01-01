"""Advisory build evidence from the existing walk and explicit local references."""
import os
import re
import stat
import struct
import zipfile
from collections import Counter
from pathlib import Path, PurePosixPath

import queue_core
import queue_disk_policy
import run_archive
import storage_unreal
from dependency_evidence import BYTES, Limits, check_root, stable, tree
from queue_disk_policy import ERRORS, marked, row

RUNTIME = re.compile(r"vscode-(?:linux|darwin|win32)-(?:x64|arm64|ia32)(?:-archive)?-\d+\.\d+\.\d+")
PROTECTED_UNREAL = {"Binaries", "Saved", "Source", "Content", "Config", "Plugins", "Build", "Backups"}


def _member(name):
    return (queue_core._text(name) and "\\\\" not in name and ":" not in name and not name.startswith("/")
            and ".." not in PurePosixPath(name).parts and PurePosixPath(name).as_posix() == name)


def validate(entries):
    if not isinstance(entries, list) or len(entries) > 256:
        raise ValueError("Expected a bounded list of build_reviews")
    seen = set()
    for entry in entries:
        if (not isinstance(entry, dict) or not queue_core._path(entry.get("path"))
                or entry["path"] in seen):
            raise ValueError("Expected distinct absolute build review paths")
        seen.add(entry["path"])
        if entry.get("kind") == "test-runtime":
            if (entry.keys() != {"path", "reference", "kind"} or not queue_core._path(entry.get("reference"))
                    or not RUNTIME.fullmatch(Path(entry["path"]).name)):
                raise ValueError("Expected a versioned test runtime and absolute reference")
        elif entry.get("kind") == "installer":
            members = entry.get("members")
            if (entry.keys() != {"path", "sha256", "members", "kind"}
                    or Path(entry["path"]).suffix.lower() != ".zip"
                    or not isinstance(entry.get("sha256"), str)
                    or not re.fullmatch(r"[a-f0-9]{64}", entry["sha256"])
                    or not isinstance(members, list) or not 0 < len(members) <= 65535
                    or not all(_member(m) for m in members) or len(set(members)) != len(members)):
                raise ValueError("Expected an exact ZIP installer digest and bounded member names")
        else:
            raise ValueError("Unknown build review kind")


def category(path, unreal):
    if path.parent.name == ".vscode-test":
        return "test-runtime" if RUNTIME.fullmatch(path.name) else "test-profile"
    if unreal and path.name == "Intermediate":
        return "unreal-intermediate"
    if unreal and path.name in PROTECTED_UNREAL:
        return "unreal-project-data"
    return ""


def _idle_file(path):
    result = run_archive.run_tool(["lsof", "-nP", "-Fn", "--", str(path)])
    return result.returncode == 1 and not result.stdout and not result.stderr


def _installer(path, info, reference, limits):
    if (path.resolve(strict=True) != path or path in limits.mounts or info.st_nlink != 1
            or not stat.S_ISREG(info.st_mode) or not _idle_file(path)):
        raise ValueError("Installer is linked, active or has unknown activity")
    expected = run_archive.stamp(info)
    if limits.digest(path, info) != reference["sha256"]:
        raise ValueError("Installer digest differs from the supplied digest")
    members = set()
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)), "rb") as stream:
        if run_archive.stamp(os.fstat(stream.fileno())) != expected:
            raise ValueError("Installer changed")
        # Reject split and ZIP64 containers and cap the central directory before ZipFile reads it.
        stream.seek(max(0, info.st_size - 65557))
        tail = stream.read(65557)
        end = tail.rfind(b"PK\x05\x06")
        if end < 0 or len(tail) - end < 22:
            raise ValueError("ZIP end record unavailable")
        _, disk, directory_disk, per_disk, count, size, offset, comment = struct.unpack_from("<4s4H2LH", tail, end)
        if (disk or directory_disk or per_disk != count or size > 64 << 20
                or size + offset != info.st_size - len(tail) + end or len(tail) != end + 22 + comment):
            raise ValueError("Unsupported ZIP central directory")
        with zipfile.ZipFile(stream) as archive:
            if len(archive.infolist()) != count:
                raise ValueError("ZIP member count differs")
            total = 0
            seen = set()
            for item in archive.infolist():
                name = item.orig_filename.rstrip("/")
                kind = stat.S_IFMT(item.external_attr >> 16)
                if (not _member(name) or name in seen or item.flag_bits & 1
                        or kind not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG)):
                    raise ValueError("Unsafe or duplicate installer member")
                total += item.file_size
                if total > BYTES:
                    raise ValueError("Installer expanded size limit")
                seen.add(name)
                if not (name == ".complete" and not item.file_size and not item.is_dir()
                        and name not in reference["members"]):
                    members.add(name)
        if run_archive.stamp(os.fstat(stream.fileno())) != expected:
            raise ValueError("Installer changed")
    if run_archive.stamp(path.lstat()) != expected or not _idle_file(path):
        raise ValueError("Installer changed or activity is unknown")
    if members != set(reference["members"]):
        raise ValueError("Installer members differ from the supplied inventory")
    return {"sha256": reference["sha256"], "members": len(members)}


def _runtime(path, reference, policy, limits):
    copy = Path(reference["reference"])
    if path.is_relative_to(copy) or copy.is_relative_to(path):
        raise ValueError("Runtime reference must be independent")
    check_root(path, policy)
    check_root(copy, policy)
    if not queue_disk_policy.review_idle(path, copy):
        raise ValueError("Runtime roots are active or process visibility is unavailable")
    original, stamps, identities, _ = tree(path, limits)
    other, copy_stamps, other_ids, _ = tree(copy, limits)
    if original != other or not identities.isdisjoint(other_ids):
        raise ValueError("Runtime reference differs or shares identities")
    check_root(path, policy)
    check_root(copy, policy)
    if not queue_disk_policy.review_idle(path, copy, identities=identities | other_ids):
        raise ValueError("Runtime activity changed or process visibility is unavailable")
    stable(stamps)
    stable(copy_stamps)
    return {"tree_digest": queue_core._digest(original), "provenance": "comparison_only"}


def classify(path, observation, policy):
    kind = observation["category"]
    result = {"category": kind, "gaps": [], "holds": [], "rebuildable": False,
              "next_check": "Review the original files and recovery with the project owner."}
    if kind in {"unreal-project-data", "test-profile"}:
        result["holds"].append("Installed tools, test profiles and project data may contain unique work")
        return result
    if hold := policy.hold(path):
        result["holds"].append(hold)
        return result
    if observation.get("problems"):
        result["holds"].extend(sorted(observation["problems"]))
        return result
    try:
        if (path.resolve(strict=True) != path or any(marked(parent) for parent in path.parents)):
            raise ValueError("Linked checkout or ancestor retention marker")
        info = observation["info"]
        if run_archive.stamp(path.lstat()) != run_archive.stamp(info):
            raise ValueError("Build path changed during discovery")
        reference = observation.get("reference")
        if kind != "unreal-intermediate":
            storage_unreal.check_git_cache(path)
        if kind == "unreal-intermediate":
            project = path.parent
            descriptor = observation.get("descriptor")
            if descriptor is None or marked(project):
                raise ValueError("Unreal project descriptor unavailable or project held")
            storage_unreal.check_descriptor(descriptor)
            ignored = storage_unreal.check_git_cache(path, check_ignore=True)
            if not queue_disk_policy.review_idle(project, identities=observation.get("identities", ())):
                raise ValueError("Unreal project is active or process visibility is unavailable")
            result["details"] = {"project_owner_uid": project.stat().st_uid, "ignored": ignored}
            result["gaps"].append("Verify the engine, plugins, source and rebuild instructions")
            result["next_check"] = "Review with a separate storage unreal --project preview."
        elif reference is None:
            result["gaps"].append("Independent runtime reference and download availability unverified")
            result["next_check"] = "Compare the exact version with an independently supplied test runtime."
        else:
            limits = Limits(policy)
            result["details"] = (_installer(path, info, reference, limits) if kind == "installer"
                                 else _runtime(path, reference, policy, limits))
            storage_unreal.check_git_cache(path)
            result["rebuildable"] = True
            result["next_check"] = "Confirm the exact download and retain required versions."
    except (*ERRORS, KeyError, TypeError, UnicodeError, zipfile.BadZipFile, struct.error) as exc:
        result["holds"].append(str(exc) or "Build evidence unavailable")
    return result


def finish(policy, candidates, references, rows):
    local = policy.profile["_review_cache"]
    evidence = local.setdefault("storage_evidence", {})
    for path, reference in references.items():
        if path not in candidates:
            candidates[path] = {"category": reference["kind"], "problems": {"Build path absent or outside this scan"}}
    for path, observation in candidates.items():
        proof = classify(path, dict(observation, reference=references.get(path)), policy)
        item = row(path, "build-review", "investigate", proof["next_check"])
        if "info" in observation:
            item["volume"] = str(observation["info"].st_dev)
        rows.append(item)
        evidence[str(path)] = dict(proof, finding_kind="build-review")


def family_summary(candidates, family, proofs):
    """Summarize comparable observations in one explicit package family."""
    members = sorted((row for row in candidates if row["family"] == family),
                     key=lambda row: (row.get("packaged_ns") or row.get("observed_ns") or 0, row["path"]),
                     reverse=True)
    revisions = {row["path"]: row.get("revision") for row in members}
    protected = [row["path"] for row in members if row["path"] in proofs or row.get("holds")]
    recent = members[:10]
    allocations = {}
    for member in recent:
        allocations.update(member.get("allocations", {}))
    recent_bytes = (sum(allocations.values()) if all("allocations" in row for row in recent) else None)
    known = Counter(revision for revision in revisions.values() if revision is not None)
    comparisons = {path: ("unknown" if revision is None else
                          "same_revision" if known[revision] > 1 else
                          "different_revision" if len(known) > 1 else "uncompared")
                   for path, revision in revisions.items()}
    complete = all(row.get("complete", True) for row in members)
    reusable = complete and any(row.get("packaged_ns") or row["path"] in proofs for row in members)
    comparable_architecture = bool(family.get("architectures", family.get("architecture")))
    supersession = [
        row["path"] for row in members
        if complete and comparable_architecture and row["path"] not in protected and row.get("revision") is not None
        and row.get("packaged_ns") and any(
            tested["path"] in proofs and tested.get("revision") is not None
            and (tested.get("packaged_ns") or 0) > row["packaged_ns"]
            for tested in members)
    ]
    return {"identity": family, "members": list(revisions), "revisions": revisions,
            "revision_comparisons": comparisons, "protected": protected, "recent_bytes": recent_bytes,
            "growth_bytes": None, "possible_supersession": supersession,
            "reasons": ["possible_reuse"] if reusable else []}
