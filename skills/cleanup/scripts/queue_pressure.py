"""Advisory context only. No action IDs, approval inputs or recovery credit."""

import os
import re
import stat
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

import agent_cleanup
import queue_accounting
import queue_core
import storage_trends
import ticket_review

TICKET = ticket_review.TICKET


def coverage_gaps(items):
    return [
        {
            "path": item["path"],
            "reason": item["reason"],
            "kind": item["kind"],
            **({"scan_root": item["scan_root"]} if "scan_root" in item else {}),
        }
        for item in items
        if item["kind"]
        in {"unavailable", "unavailable-root", "unverified", "scan-limit", "alias", "boundary", "excluded"}
    ]


def gap_summary(gaps):
    gap = next((g for g in gaps if g["kind"] == "scan-limit"), None)
    if gap is None:
        gap = next((g for g in gaps if g["kind"].startswith("unavailable")), None)
    if not gaps:
        return "Incomplete dependency coverage. Review scan roots."
    gap = gap or gaps[0]
    return f"{gap['path']} · {gap['reason']} ({len(gaps)} coverage notes)"


def threshold(value):
    match = re.fullmatch(r"(\d{1,16}(?:\.\d{1,10})?)\s*([KMGT]?)(I?B)?", value.strip().upper())
    if not match or (match[3] == "IB" and not match[2]):
        raise ValueError("Use bytes, GB or GiB")
    base = 1000 if match[3] == "B" else 1024
    amount = int(Decimal(match[1]) * base ** "_KMGT".index(match[2] or "_"))
    if amount >= 2**53:
        raise ValueError("Threshold is too large")
    return amount


def options(parser):
    parser.add_argument(
        "--system-caches",
        action="store_true",
        help="also review standard user package caches and local Linux Docker builder estimates separately",
    )
    parser.add_argument(
        "--multica-min-free",
        type=threshold,
        help="worker claim threshold on the volume under review, e.g. 5G for 5 GiB",
    )
    parser.add_argument(
        "--target-free", type=threshold, help="desired free space, e.g. 8G for 8 GiB"
    )
    parser.add_argument("--previous", type=Path, help="private prior queue JSON for measured free-space changes")
    parser.add_argument("--claim-volume", help="filesystem ID for the worker threshold (required with multiple volumes)")
    parser.add_argument("--forecast-profile", type=Path, help="read forecasts for the matching private monitor profile")


def _group(fs, label, source):
    return {
        "filesystem_id": fs,
        "ticket": label,
        "source": source,
        "checkouts": 0,
        "allocated_bytes": 0,
        "shared_bytes": 0,
        "shared_objects": None,
        "pins": 0,
        "verified_restores": 0,
        "savings": 0,
        "dependency_edges": 0,
        "paths": [],
    }


def local_groups(cache, policies):
    """Path labels are hints only. Reuse observations, never enter .git for this view."""
    if not policies:
        return []
    groups = {}
    labels = {}

    def find(path, device):
        if path.parent not in labels:
            labels[path.parent] = next(
                (m[1].upper() for part in reversed(path.parent.parts) if (m := TICKET.match(part))), None
            )
        label = labels[path.parent]
        if label:
            key = (device, label)
            if key not in groups:
                groups[key] = _group(device, label, "path hint")
            return groups[key]
        return None

    for name, (_, info) in cache.get("measurements", {}).items():
        group = find(Path(name), str(info["identity"][0]))
        if group:
            group["allocated_bytes"] += info["allocated"]
            if info["links"] > 1:
                group["shared_bytes"] += info["allocated"]
    for marker, device in policies:
        group = find(marker, device)
        if group:
            if marker.name == ".git":
                group["checkouts"] += 1
                if len(group["paths"]) < 10:
                    group["paths"].append(str(marker.parent))
            else:
                group["pins"] += 1
    return [g for g in groups.values() if g["checkouts"] or g["pins"]]


def worker_groups(report, cache):
    """Use the ranked identity union, never sum nested checkout sizes."""
    measurements = {r["id"]: r for r in report["review"]}
    jobs = {r["job"]["run_id"]: r["job"] for r in report["items"] if r.get("job")}
    groups = {}
    objects = {}
    holds = {}
    for item in report["items"]:
        if item["kind"] == "worker-group":
            group = _group("", item["group"], "incomplete worker evidence")
            group["pins"] = None
            group["paths"] = item.get("paths", [])[:10]
            groups["", item["identity"]] = group
            continue
        if item["kind"] not in ("worker-review", "worker-checkout", "worker-run"):
            continue
        job = jobs.get(item.get("run_id"), item.get("job", {}))
        label = job.get("issue") or item["group"]
        if not label:
            continue
        row = measurements.get(item["id"], {})
        volumes = {p["filesystem_id"] for p in job.get("paths", [])} if item["kind"] == "worker-run" else set()
        for fs in sorted(volumes) or [row.get("filesystem_id", item.get("volume", ""))]:
            key = (fs, job.get("issue_id") or item.get("issue_id") or label)
            group = groups.setdefault(key, _group(fs, label, "worker"))
            pins = holds.setdefault(key, set())
            if item.get("reasons") or item.get("release_hold"):
                pins.add(item.get("run_id") or job.get("run_id") or item["id"])
            group["pins"] = len(pins)
            if item["kind"] == "worker-run":
                continue
            if len(group["paths"]) < 10:
                group["paths"].append(item["path"])
            group["allocated_bytes"] += row.get("allocated", 0)
            group["shared_bytes"] += row.get("shared", 0)
            if item["kind"] != "worker-checkout":
                continue
            group["checkouts"] += 1
            group["verified_restores"] += int(item.get("archive", {}).get("verified") is True)
            details = cache.get("checkouts", {}).get(item["identity"])
            if details:
                shared = objects.setdefault(key, set())
                for name, data in details["files"].items():
                    if data["links"] > 1 and ".git/objects/" in name:
                        shared.add(tuple(data["identity"]))
                group["shared_objects"] = len(shared)
                group["dependency_edges"] += len(details.get("dependencies", ()))
    return list(groups.values())


def _docker():
    """Query only the local Linux socket, independent of the selected Docker context."""
    result = {
        "provider": "Docker builder",
        "filesystem_id": "",
        "path": "",
        "bytes": None,
        "reason": "Local Linux Docker socket or CLI unavailable",
    }
    if not sys.platform.startswith("linux"):
        return result
    socket = Path("/var/run/docker.sock")
    try:
        if not stat.S_ISSOCK(socket.lstat().st_mode):
            return result
    except OSError:
        return result

    def query(*args):
        proc = agent_cleanup.run(
            ["docker", "--host", "unix://" + str(socket), *args], cwd=str(Path.home()), timeout=10
        )
        if proc is None or proc.returncode:
            raise ValueError("Local Docker query failed or timed out")
        return proc.stdout.strip()

    try:
        location = query("info", "--format", "{{.DockerRootDir}}")
        lines = query("system", "df", "--format", "{{.Type}}\t{{.Reclaimable}}")
        estimates = [
            agent_cleanup.docker_estimate(line.partition("\t")[2])
            for line in lines.splitlines()
            if line.startswith("Build Cache\t")
        ]
        if len(estimates) != 1 or estimates[0] is None:
            raise ValueError("Docker returned no unambiguous build cache estimate")
        result.update(
            bytes=estimates[0], reason="Docker estimate only. Verify builder activity and storage location."
        )
        path = Path(location)
        if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_dir():
            raise ValueError("Docker data volume unconfirmed")
        result.update(path=str(path), filesystem_id=str(path.stat().st_dev))
    except (OSError, RuntimeError):
        result["reason"] = "Cannot verify the Docker data volume"
    except ValueError as exc:
        result["reason"] = str(exc)
    return result


def system_caches(state, profile):
    from queue_disk_policy import Policy
    from queue_space import SpaceStorage

    # Fixed locations keep this review independent of package manager hooks and custom config.
    names = {
        ".npm/_cacache": "npm",
        ".cache/pip": "pip",
        ".cache/uv": "uv",
        ".cache/go-build": "Go",
        ".cache/yarn": "Yarn",
        ".local/share/pnpm/store": "pnpm",
        ".bun/install/cache": "Bun",
        "Library/Caches/Homebrew": "Homebrew",
        "Library/Caches/pip": "pip",
        "Library/Caches/uv": "uv",
    }
    roots = {Path.home() / path: provider for path, provider in names.items()}
    roots = {p: provider for p, provider in roots.items() if os.path.lexists(p)}
    if roots:
        policy = Policy(
            {
                "_state": str(state),
                "roots": list(map(str, roots)),
                "_space": True,
                "_hash_budget": 0,
                "min_bytes": 1 << 63,
                "worker_roots": profile.get("worker_roots", []),
            }
        )
        policy.excluded.update(Path(p) for p in profile.get("managed_roots", []))
        storage = SpaceStorage(policy)
        items = storage.review()
        for root, provider in roots.items():
            rows = [i for i in items if Path(i["path"]).is_relative_to(root)]
            gap = next(
                (
                    i
                    for i in rows
                    if i["kind"]
                    in {"alias", "excluded", "boundary", "unavailable", "unavailable-root", "scan-limit"}
                ),
                None,
            )
            fs = next((i["volume"] for i in rows if i.get("volume")), "")
            if gap or not fs:
                if gap:
                    yield {
                        "provider": provider,
                        "path": gap["path"],
                        "filesystem_id": fs,
                        "bytes": None,
                        "reason": gap["reason"],
                    }
                continue
            held = any(i["status"] == "keep" for i in rows)
            yield {
                "provider": provider,
                "path": str(root),
                "filesystem_id": fs,
                "bytes": sum(i["bytes"] for i in rows),
                "reason": "Hold for dependency review"
                if held
                else "Check offline needs and package manager policy",
            }
    yield _docker()


def prior(path):
    if not path:
        return {}
    path = path.expanduser().absolute()
    queue_core._private(path)
    if path.resolve() != path or path.stat().st_size > 32 << 20:
        raise ValueError("Use a local private queue report up to 32 MiB without links")
    data = queue_core._read(path)
    if data.get("version") != 1 or not isinstance(data.get("volume_pressure"), list):
        raise ValueError("Previous report lacks volume measurements")
    return data


def pressure(usage, volumes, opts, now):
    explicit_claim = getattr(opts, "multica_min_free", None)
    claim_volume = getattr(opts, "claim_volume", None)
    claim_devices = [dev for dev in usage if claim_volume is None or volumes.get(dev, dev) == claim_volume]
    explicit_target = getattr(opts, "target_free", None)
    monitored = getattr(opts, "forecast_view", {})
    previous = getattr(opts, "pressure_prior", {})
    try:
        boot = (
            Path("/proc/sys/kernel/random/boot_id").read_text().strip() if sys.platform.startswith("linux") else ""
        )
    except OSError:
        boot = ""
    for device, info in usage.items():
        fs = volumes.get(device, device)
        free = info["free"]
        monitor = monitored.get((device, info.get("fsid"), info["capacity"]))
        forecast_volume, samples, claim, target = monitor or (None, [], None, None)
        origin = "monitor_profile" if claim is not None else None
        if explicit_claim is not None and len(claim_devices) == 1 and device == claim_devices[0]:
            claim = explicit_claim
            origin = "command_line"
        if explicit_target is not None:
            target = explicit_target
        estimate = storage_trends.current_forecast(samples, forecast_volume, claim, target, now, free)
        identity = (
            queue_core._digest([boot, device, fs, info["capacity"], info["fsid"]])
            if boot and info.get("fsid")
            else None
        )
        delta = None
        then = previous.get("scanned_at")
        if identity and type(then) in (int, float) and 0 < now - then <= 7 * 86400:
            matches = [
                p.get("free_bytes")
                for p in previous["volume_pressure"]
                if isinstance(p, dict) and p.get("identity") == identity and p.get("filesystem_id") == fs
            ]
            if len(matches) == 1 and type(matches[0]) is int and 0 <= matches[0] <= info["capacity"]:
                delta = free - matches[0]
        yield {
            "filesystem_id": fs,
            "identity": identity,
            "free_bytes": free,
            "free_delta_bytes": delta,
            "claim_min_bytes": claim,
            "claim_shortfall_bytes": None if claim is None else max(0, claim - free),
            "below_claim_minimum": None if claim is None else free < claim,
            "claim_min_origin": origin,
            "can_claim_by_disk": None if claim is None else free >= claim,
            "target_bytes": target,
            "shortfall_bytes": None if target is None else max(0, target - free),
            "headroom_bytes": None if target is None else free - target,
            "forecast": estimate,
            "forecast_warning": storage_trends.warning(estimate, free, claim, target),
        }


def _ticket_groups(block, report, cache, profile):
    rows = {row["path"]: row for row in block["rows"]}
    inventories = queue_accounting.ticket_inventories(rows, cache)
    checkouts = {item["path"]: item for item in cache.get("checkouts", {}).values()}
    findings = {item["path"]: item for item in report["items"] if item["path"]}
    coverage = {}
    priority = {"none": 0, "stale": 1, "held": 2, "catalog_match": 3, "verified_restore": 4}
    for item in report["items"]:
        proof = item.get("restore_coverage")
        if proof is None:
            continue
        path = item["path"]
        rank = priority.get(proof["state"], 0)
        if rank > priority.get(coverage.get(path, {}).get("state"), -1):
            coverage[path] = proof
    roots = sorted(map(Path, profile.get("roots", ())), key=lambda p: -len(p.parts))
    edges = []
    entries = []
    for path, checkout in checkouts.items():
        edges.extend({"source": path, "target": edge["path"], "kind": edge["kind"]}
                     for edge in checkout.get("dependencies", ()))
    edge_paths = {edge[k] for edge in edges for k in ("source", "target")}
    for path, row in rows.items():
        item = findings.get(path, {})
        checkout = checkouts.get(path, {})
        if not row["workspace"]:
            row["workspace"] = next(
                (str(root) for root in roots
                 if Path(path).is_relative_to(root)), None,
            )
        unknowns = set() if row["workspace"] else {"outside_enrolled_scope"}
        if path not in inventories or checkout.get("incomplete") or item.get("incomplete"):
            unknowns.add("incomplete_inventory")
        if report.get("partial") or report.get("coverage_gaps"):
            unknowns.add("scan_gaps")
        if item.get("status") == "keep" or checkout.get("reasons") or path in edge_paths:
            row["holds"] = sorted(set(row["holds"]) | {"dependency_or_local_hold"})
        if "incomplete_inventory" not in unknowns:
            row["allocated_bytes"] = sum({tuple(f["identity"]): f["allocated"] for f in inventories[path]}.values())
        if checkout.get("archive", {}).get("verified") is True:
            proof = checkout["archive"]
            coverage.setdefault(path, {
                "state": "verified_restore", "independent": True, "verified_at": proof["verified_at"],
                "reason": "Independent checkout recovery verified for current inventory",
            })
        row["restore_coverage"] = coverage.get(path, ticket_review.coverage({"path": path}, {}, {}))
        row["unknowns"] = sorted(unknowns)
        entries.append(dict(row, inventory=inventories[path]))
    seen = set()
    for row in sorted(entries, key=lambda row: (not row["holds"], not row["completion"], row["path"])):
        files = {(row["volume"], *file["identity"]): file["allocated"] for file in row["inventory"]}
        if "allocated_bytes" in row:
            rows[row["path"]]["unique_allocated_bytes"] = sum(size for identity, size in files.items() if identity not in seen)
            seen.update(files)
    block["groups"] = ticket_review.summarize(entries, edges, coverage)
    block["reasons"] = dict(Counter(reason for row in rows.values() for reason in row["holds"]))


def augment(report, cache, profile, opts):
    volumes = cache.get("volumes", {})
    usage = dict(cache.get("usage", {}))
    usage.update(cache.get("worker_usage", {}))
    report["volume_pressure"] = list(pressure(usage, volumes, opts, report["scanned_at"]))
    if getattr(opts, "multica_min_free", None) is not None:
        rows = report["volume_pressure"]
        if not any(row["claim_min_origin"] == "command_line" for row in rows):
            ids = ", ".join(str(row["filesystem_id"]) for row in rows) or "none measured"
            report["claim_warning"] = (
                "Warning: --multica-min-free was not applied. Select one measured filesystem "
                f"with --claim-volume. Filesystem IDs: {ids}."
            )
    if report.get("space"):
        report["ticket_groups"] = local_groups(cache, cache.get("ticket_markers", ()))
    folders = {}
    for marker, device in cache.get("ticket_markers", ()):
        path = marker.parent
        match = next((m for part in reversed(path.parts) if (m := TICKET.match(part))), None)
        folder = folders.setdefault(str(path), {
            "path": str(path), "volume": volumes.get(str(device), str(device)), "issue_hint": match[1].upper() if match else None,
            "holds": set(),
        })
        if marker.name != ".git":
            folder["holds"].add("local_pin")
    for item in report["items"]:
        if item["kind"] not in {"storage", "generated", "task", "workspace", "legacy",
                               "archive-directory", "restore-directory"}:
            continue
        if item["kind"] == "storage" and not item["bytes"]:
            continue
        path = item["path"]
        if not path:
            continue
        match = next((m for part in reversed(Path(path).parts) if (m := TICKET.match(part))), None)
        folders.setdefault(path, {
            "path": path, "volume": volumes.get(item.get("volume"), item.get("volume")),
            "issue_hint": match[1].upper() if match else None,
            "holds": {"dependency_or_local_hold"} if item.get("status") == "keep" else set(),
        })
    for path, folder in cache.get("ticket_folders", {}).items():
        folders[path] = dict(folder, holds=set(folder["holds"]) | folders.get(path, {}).get("holds", set()))
    if folders:
        snapshot = cache.get("ticket_snapshot", {})
        report["ticket_review"] = ticket_review.report(
            list(folders.values()), snapshot.get("runs", ()),
            dict(snapshot.get("observations", {}), now=report["scanned_at"]), snapshot.get("receipts", ()),
        )
        _ticket_groups(report["ticket_review"], report, cache, profile)
    if not report.get("space"):
        report["ticket_groups"] = worker_groups(report, cache)
    if getattr(opts, "system_caches", False):
        report["system_caches"] = list(system_caches(profile["_state"], profile))
        for item in report["system_caches"]:
            item["filesystem_id"] = volumes.get(item["filesystem_id"], item["filesystem_id"])


def forecast_line(estimate):
    rate = estimate["bytes_per_day"]
    if rate is None:
        return "Forecast unavailable · " + estimate["confidence_reason"].replace("_", " ")
    minimum = estimate["seconds_to_minimum"]
    target = estimate["seconds_to_target"]
    return (f"Forecast · {rate:.0f} bytes/day drawdown · {estimate['sample_count']} observations · "
            f"claim minimum in {'unknown' if minimum is None else f'{minimum} s'} · "
            f"target in {'unknown' if target is None else f'{target} s'}")


def lines(report):
    def gib(value):
        return f"{value / (1 << 30):.2f} GiB"

    if report.get("claim_warning"):
        yield report["claim_warning"]
    for volume in report.get("volume_pressure", []):
        free, target = volume["free_bytes"], volume["target_bytes"]
        delta = volume["free_delta_bytes"]
        line = f"Volume {volume['filesystem_id']} · {gib(free)} free ({free} bytes)"
        if target is not None:
            line += f" · target {gib(target)} · headroom {gib(volume['headroom_bytes'])} · shortfall {gib(volume['shortfall_bytes'])}"
        yield line + " · measured change " + (f"{delta:+d} bytes" if delta is not None else "unknown")
        if volume["claim_min_bytes"] is not None:
            status = (
                f"Below threshold by {volume['claim_shortfall_bytes']} bytes. An online worker can reject work."
                if volume["below_claim_minimum"]
                else "Disk minimum met. Other checks still apply."
            )
            yield f"Multica claim minimum {gib(volume['claim_min_bytes'])} · {volume['claim_min_origin']} · {status}"
        estimate = volume.get("forecast")
        if estimate:
            yield forecast_line(estimate)
    if not report.get("claim_warning") and report.get("multica_live") and not any(v["claim_min_bytes"] is not None for v in report["volume_pressure"]):
        yield "Multica claim minimum unknown. Online workers can still reject work. Supply the worker threshold for its filesystem."
    if "system_caches" not in report:
        yield "System caches not checked. Add --system-caches for package and local Docker estimates."
    else:
        yield "System cache estimates can overlap folder totals. No cleanup credit."
        for row in report["system_caches"]:
            value = row["bytes"]
            size = "unknown" if value is None else f"{value / 1e9:.2f} GB / {gib(value)} ({value} bytes)"
            yield f"{row['filesystem_id'] or 'Volume unknown'} · {row['provider']} · {size} · {row['path']} · {row['reason']}"
    ticket = report.get("ticket_review", {})
    for row in ticket.get("groups", []):
        recovery = ", ".join(f"{state} {count}" for state, count in sorted(row["restore_coverage"].items()))
        yield (
            f"{row['issue'] or ('Shared volume allocation' if row['kind'] == 'shared_volume' else 'Unknown owner')}"
            f" · {row['filesystem_id']} · {row['allocated_bytes']} allocated bytes · "
            f"{row['shared_bytes']} shared bytes · {row['dependency_edges']} dependencies · "
            f"holds {', '.join(row['holds']) or 'none observed'} · "
            f"unknowns {', '.join(row['unknowns']) or 'none observed'} · restore coverage {recovery or 'none'} · review only"
        )
    if "completed_retention" in report:
        yield "Completed work retention preview"
        for row in report["completed_retention"]:
            yield f"  {row['state']} · {row['path']} · {', '.join(row['reasons'])}"
        for reason, size in report.get("completed_retention_held_bytes", {}).items():
            yield f"  {reason} · {size} held bytes"
    for row in report.get("ticket_groups", []) if not ticket else []:
        shared = row["shared_objects"]
        yield (
            f"{row['ticket']} · {row['source']} · {row['filesystem_id']} · {gib(row['allocated_bytes'])} observed · "
            f"{gib(row['shared_bytes'])} shared · shared object files {shared if shared is not None else 'unknown'} · "
            f"{row['dependency_edges']} dependency edges · {row['pins'] if row['pins'] is not None else 'unknown'} pins · "
            f"{row['verified_restores']}/{row['checkouts']} checkout restores verified · no cleanup credit"
        )
