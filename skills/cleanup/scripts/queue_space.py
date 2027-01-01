"""Read-only space review. Reuse the queue walker without generating cleanup actions."""

import os
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

import completed_retention
import queue_accounting
import queue_core
import queue_pressure
import storage_review
from queue_disk import UNCERTAIN, _Storage
from queue_disk_policy import ERRORS, HOLDS, MODELS, VM, Policy, in_repository, row

HOME_ROOTS = (
    ".cache",
    ".npm/_cacache",
    ".local/share/reelanvil-staging",
    ".codex/visualizations",
    ".vscode-server/data/CachedExtensionVSIXs",
    "Library/Caches",
    "Library/Developer/Xcode/DerivedData",
    "Library/Developer/Xcode/Archives",
    "Library/Developer/CoreSimulator",
    "Library/Application Support/Code/CachedExtensionVSIXs",
)
CACHES = {
    ".npm/_cacache": "npm downloads. Confirm that packages can be fetched again before clearing.",
    "Library/Caches/Homebrew": "Homebrew downloads. Review with brew cleanup --dry-run.",
    "Library/Developer/Xcode/DerivedData": "Xcode build data. Close Xcode and verify that builds can be repeated.",
    "CachedExtensionVSIXs": "Extension installers. Confirm installed versions and access to their downloads.",
    ".cache/uv": "uv package cache. Check offline dependencies and prefer uv cache prune.",
    ".cache/pip": "pip package cache. Check local wheels and offline dependencies.",
    "Library/Caches/pip": "pip package cache. Check local wheels and offline dependencies.",
}
HELD = {
    "Library/Developer/Xcode/Archives": "Preserve signed archives and debug symbols.",
    "Library/Developer/CoreSimulator": "Simulator devices can contain unique app data. Check runtimes in Xcode.",
    ".codex/visualizations": "Preserve user deliverables until separately verified.",
    "var/log/journal": "System journals. Review retention requirements before changing log policy.",
    ".local/share/reelanvil-staging": "Verify release delivery and preserve rollback packages.",
}
VERSION = re.compile(r"(\d{1,6}\.\d{1,6}\.\d{1,6})")
INSTALLER = re.compile(r"code-server_" + VERSION.pattern + r"_([a-z0-9]+)\.deb")


def default_roots(home):
    paths = [home / name for name in HOME_ROOTS]
    if sys.platform.startswith("linux"):
        paths.append(Path("/var/log/journal"))
    return [p for p in paths if os.path.lexists(p)]


def _version(match):
    return tuple(map(int, match[1].split(".")))


class SpaceStorage(_Storage):
    def __init__(self, policy):
        super().__init__(policy)
        self.versions = defaultdict(list)
        self.holds = set()

    def _add(self, path, kind, reason, status="investigate"):
        item = row(path, kind, status, reason, uncertainty=UNCERTAIN)
        self.rows.append(item)
        return item

    def _directory(self, path, names, parent):
        if names & (HOLDS | {".archive-ready", ".git"}):
            self.holds.add(path)
        if path.parent.parent.match("copilot/pkg") and (
            match := VERSION.fullmatch(path.name)
        ):
            item = self._add(
                path,
                "storage",
                "Recent Copilot package. Check the active version and pins.",
                "keep",
            )
            self.versions[path.parent, "copilot"].append((_version(match), item))
            return item
        if parent and parent["status"] == "keep":
            return self._add(path, "storage", parent["reason"], "keep") if path in self.policy.roots else parent
        for suffix, reason in HELD.items():
            if path.match(suffix):
                return self._add(path, "storage", reason, "keep")
        for suffix, reason in CACHES.items():
            if path.match(suffix):
                return self._add(path, "cache-review", reason)
        if (
            parent is None
            or path.parent in self.policy.roots
            or path in self.policy.roots
        ):
            if parent and parent["kind"] != "storage" and path not in self.policy.roots:
                return parent
            return self._add(
                path,
                "storage",
                "Measured directory. Verify ownership and recovery before cleanup.",
            )
        return parent

    def _file(self, path, info, owner):
        if path.parent.match(".cache/code-server") and (
            match := INSTALLER.fullmatch(path.name)
        ):
            owner = self._add(
                path,
                "storage",
                "Latest cached installer for this architecture.",
                "keep",
            )
            owner["volume"] = str(info.st_dev)
            self.versions[path.parent, match[2]].append((_version(match), owner))
        super()._file(path, info, owner)

    def review(self):
        items = self.collect()
        for (_, product), entries in self.versions.items():
            count = 2 if product == "copilot" else 1
            recent = sorted({v for v, item in entries if item["bytes"]}, reverse=True)[
                :count
            ]
            for version, item in entries:
                if version not in recent:
                    name = (
                        "Copilot package"
                        if product == "copilot"
                        else "code-server installer"
                    )
                    item.update(
                        kind="older-package",
                        status="investigate",
                        reason=f"Older {name}. Verify the installed version, pins and download availability.",
                    )
        stopped = any(r["kind"] == "scan-limit" for r in items)
        for item in items:
            if item["kind"] == "duplicate":
                copies = [Path(p) for p in item["paths"]]
                if any(p.suffix.casefold() in VM for p in copies):
                    item["status"] = "keep"
                elif any(
                    p.suffix == ".pack" and p.parent.name == "pack" for p in copies
                ):
                    item.update(
                        status="keep",
                        reason="Git object packs. Preserve repository history. Never remove individual packs.",
                    )
            if item["kind"] not in {"cache-review", "older-package"}:
                continue
            path = Path(item["path"])
            if stopped:
                item.update(status="keep", reason="Incomplete scan. Review a smaller folder.")
                continue
            if item.get("hardlinks") or any(
                path.is_relative_to(p) or p.is_relative_to(path) for p in self.holds
            ):
                item.update(
                    status="keep",
                    reason="Shared files, project or retention marker. Preserve for review.",
                )
            elif any(path.is_relative_to(pin) for pin in self.policy.pins):
                item.update(
                    status="keep",
                    reason="Linked or protected location. Verify dependencies.",
                )
            elif self.policy.cwds is None or self.policy.missing:
                item.update(
                    status="keep", reason="Activity or session information unavailable."
                )
            elif any(Path(p).is_relative_to(path) for p in self.policy.cwds):
                item.update(
                    status="keep", reason="Working directory of a running process."
                )
        return [
            i
            for i in items
            if i["bytes"]
            or i["kind"] not in {"storage", "older-package", "cache-review"}
        ]


def profile_findings(policy, measurements, rows):
    """Review exact cache files from the profile walk, never a space export."""
    projects = {marker.parent for marker in policy.git_markers}
    # Explicit roots can themselves be subdirectories of a project.
    for root in policy.roots - policy.excluded:
        if not any(root.is_relative_to(p) for p in policy.excluded):
            try:
                if in_repository(root):
                    projects.add(root)
            except ERRORS:
                projects.add(root)
    # Even an untracked path may belong to a repository. No checkout
    # component is proposed independently in the absence of index proof.
    result = [
        r for r in rows
        if not (r["kind"] == "protected" and Path(r["path"]) in policy.cache_files)
        and (r["kind"] not in {"duplicate", "unverified"}
             or not any(projects.intersection(Path(p).parents) or Path(p) in policy.cache_files
                        for p in r.get("paths", [r["path"]])))
    ]
    for name, (_, file) in measurements.items():
        path = Path(name)
        if projects.intersection(path.parents) or any(p in policy.pins for p in path.parents):
            continue
        if path.parent.match(".cache/code-server") and INSTALLER.fullmatch(path.name):
            reason = "Check the installed version, architecture and download availability."
        elif path.parent.match("CachedExtensionVSIXs") and (path.suffix.casefold() == ".vsix" or path in policy.cache_files):
            reason = CACHES["CachedExtensionVSIXs"]
        elif path.suffix.casefold() in MODELS and ".cache" in path.parts:
            reason = "Check the enrolled cache marker and restore the exact file from backup."
        else:
            continue
        hold = policy.hold(path)
        item = row(path, "cache-review", "keep" if hold else "investigate", hold or reason,
                   logical_bytes=file["bytes"], uncertainty=UNCERTAIN)
        if path in policy.cache_files:
            import cache_evidence
            proof = cache_evidence.inspect_file(path, policy, policy.cache_files[path])
            if proof["cache_verified"] and tuple(proof["file_stamp"][3:5]) != file["identity"]:
                proof = {"cache_verified": False, "reasons": ["Cache identity changed during discovery"]}
            item.update(proof)
            if proof["cache_verified"]:
                item.update(reason="Exact file and independent recovery verified. Review only.")
            else:
                item.update(status="keep", reason=proof["reasons"][0])
        # Its allocation is already included in the containing disk finding.
        item["volume"] = str(file["identity"][0])
        result.append(item)
    observed = {r["path"] for r in result if r["kind"] == "cache-review"}
    for path in policy.cache_files:
        if str(path) not in observed:
            reason = "Cache file missing, aliased, protected or outside the enrolled scan"
            result.append(row(path, "cache-review", "keep", reason, cache_verified=False, reasons=[reason]))
    return result


def scan(opts, state):
    roots = [p.expanduser().absolute() for p in opts.root]
    if not roots or opts.include_defaults:
        roots.extend(default_roots(Path.home()))
    roots = list(dict.fromkeys(roots))
    cache = {}
    profile = {
        "_review_cache": cache,
        "_space": True,
        "_storage_review": True,
        "roots": list(map(str, roots)),
        "_state": str(state / "queue" / "space"),
        "min_bytes": opts.min_size,
        "_hash_budget": opts.hash_budget,
    }
    storage = SpaceStorage(Policy(profile))
    items = [
        dict(queue_core._finding("disk", r, profile), change="new")
        for r in storage.review()
    ]
    items.sort(key=lambda r: -max(r["bytes"], r.get("duplicate_bytes", 0)))
    totals = queue_core._totals(items)
    totals["cache_review"] = sum(
        r["bytes"]
        for r in items
        if r["kind"] in {"cache-review", "older-package"}
        and r["status"] == "investigate"
    )
    totals["duplicate_bytes"] = sum(r.get("duplicate_bytes", 0) for r in items)
    for fs, usage in cache.get("usage", {}).items():
        if fs in totals["volumes"]:
            totals["volumes"][fs].update(free=usage["free"], capacity=usage["capacity"])
    now = time.time()
    partial = storage.policy.dependency_gap or any(
        i["kind"] == "unverified" for i in items
    )
    gaps = queue_pressure.coverage_gaps(items)
    error = queue_pressure.gap_summary(gaps) if partial else ""
    report = {
        "version": 1,
        "advisory": True,
        "space": True,
        "coverage_gaps": gaps,
        "profile": "Space review",
        "roots": profile["roots"],
        "github": False,
        "remote": False,
        "scanned_at": now,
        "last_good": None if partial else now,
        "protected_paths": [],
        "protected_branches": [],
        "partial": partial,
        "items": items,
        "totals": totals,
        "sources": {"disk": {"at": now, "error": error}},
    }

    report["review"] = queue_accounting.review(items, report["sources"], cache, partial)
    totals["review"] = queue_accounting.summarize(report["review"])
    report["storage_review"] = storage_review.build(report, profile, cache)
    queue_pressure.augment(report, cache, profile, opts)
    completed_retention.augment(report, opts)
    return report


def summary(report):
    import review

    def size(n):
        return (
            f"{n / (1 << 30):.2f} GiB" if n >= 1 << 30 else f"{n / (1 << 20):.1f} MiB"
        )

    totals = report["totals"]
    for name, volume in totals["volumes"].items():
        if "free" in volume:
            print(
                f"Volume {name}   {size(volume['free'])} free of {size(volume['capacity'])}"
            )
    print(
        f"Cache review   {size(totals['cache_review'])}    Duplicate estimate   {size(totals['duplicate_bytes'])}"
    )
    print(
        "Read only. Estimates may overlap. Verify dependencies and recovery before cleanup."
    )
    if report["partial"]:
        print(review.safe(report["sources"]["disk"]["error"]), file=sys.stderr)
    if not report["items"]:
        print(
            "No measured files in these locations. Use --root DIR to inspect another folder."
        )
    for r in report["items"]:
        if r["kind"] == "protected":
            continue
        print(
            size(r.get("duplicate_bytes", r["bytes"])),
            r["status"],
            r["kind"],
            review.safe(r["path"]),
        )
        print("   ", review.safe(r["reason"]))
        for path in r.get("paths", [])[1:]:
            print("   ", review.safe(path))
