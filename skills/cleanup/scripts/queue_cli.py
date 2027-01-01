"""Command-line review of independent cleanup actions."""
import json
import sys
from pathlib import Path

import completed_retention
import inventory
import queue_core
import queue_pressure
import reporting
import review


def register(sub):
    from agent_cleanup import parse_size

    parser = sub.add_parser("queue", help="review Git and disk findings from a private profile", allow_abbrev=False)
    operations = parser.add_subparsers(dest="operation", required=True)
    orbit = operations.add_parser("orbit", help="review missing checkout graph caches on Linux", allow_abbrev=False)
    orbit.add_argument("--home", type=Path, default=Path.home(), help="Orbit account home")
    orbit.add_argument("--root", type=Path, action="append", required=True, help="existing checkout parent (repeatable)")
    orbit.add_argument("--exclude", action="append", default=[], help="protect paths containing this text (repeatable)")
    orbit.add_argument("--only", action="append", default=[], help="select one listed graph ID (repeatable)")
    orbit.add_argument("--json", action="store_true", help="print private evidence and eligible paths")
    orbit.add_argument("--apply", metavar="APPROVAL", help="recheck and remove only the exact approved graph batch")
    build = operations.add_parser("build-inventory", help="print the inventory digest of a tested local build",
                                  allow_abbrev=False)
    build.add_argument("--path", type=Path, required=True, help="exact directory of the independently tested build")
    monitor = operations.add_parser("monitor", help="run an enrolled local advisory storage observation",
                                    allow_abbrev=False)
    monitor.add_argument("--profile", type=Path, required=True, help="private local version 1 profile")
    monitor.add_argument("--json", action="store_true", help="emit a read-only dashboard snapshot")
    prebuild = operations.add_parser("prebuild", help="review Mac app copies before packaging",
                                     allow_abbrev=False)
    prebuild.add_argument("--root", type=Path, required=True, help="one explicit local build effort")
    prebuild.add_argument("--executable", required=True, help="exact CFBundleExecutable name")
    prebuild.add_argument("--profile", type=Path, help="private profile with the enrolled build family")
    prebuild.add_argument("--working-marker", help="name of an existing working proof in each run")
    prebuild.add_argument("--keep-working", type=int, choices=range(1, 101), metavar="N",
                          help="review older packages beyond N verified versions per family")
    prebuild.add_argument("--growth-bytes", type=int, default=20 << 30, help="recent package bytes warning threshold")
    prebuild.add_argument("--previous", type=Path, help="earlier prebuild JSON for the same effort")
    prebuild.add_argument("--json", action="store_true", help="emit a private, read-only advisory")
    capacity = operations.add_parser("capacity", help="estimate peak writes without dispatch", allow_abbrev=False)
    capacity.add_argument("--profile", type=Path, required=True, help="private version 1 JSON profile")
    capacity.add_argument("--request", type=Path, required=True, help="private estimates and reservations")
    fmt = capacity.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", help="emit an advisory JSON snapshot (default)")
    fmt.add_argument("--html", action="store_true", help="emit an offline dashboard to standard output")
    connection = operations.add_parser("multica-check", help="check the Multica account and workspace read-only", allow_abbrev=False)
    connection.add_argument("--profile", type=Path, help="recheck a saved account, workspace and runtime")
    wizard = operations.add_parser("multica-setup", help="connect a workspace and save a new private profile", allow_abbrev=False)
    wizard.add_argument("--profile", type=Path, help="new profile destination (prompt if omitted)")
    connection.add_argument("--discussion", help="show candidate reply digests for manual review on a closed issue UUID")
    worker = operations.add_parser("worker-root", help="print one private worker_roots entry", allow_abbrev=False)
    worker.add_argument("--path", required=True, help="canonical worker directory")
    worker.add_argument("--mount", required=True, help="exact local mount point")
    worker.add_argument("--role", required=True, help="worker directory role")
    verify = operations.add_parser("checkout-check", help="verify one checkout archive in scratch", allow_abbrev=False)
    verify.add_argument("--profile", type=Path, required=True)
    verify.add_argument("--archive-id", required=True, help="private uploaded checkout receipt ID")
    verify.add_argument("--verify-in-scratch", action="store_true", required=True,
                        help="restore temporarily in private queue storage and save verification evidence")
    stage = operations.add_parser("package-stage", help="print the pre-packaging inventory", allow_abbrev=False)
    stage.add_argument("--root", type=Path, required=True)
    stage.add_argument("--platform", required=True)
    stage.add_argument("--signer", required=True)
    check = operations.add_parser("package-check", help="check a restore and offline runner proof", allow_abbrev=False)
    check.add_argument("--staged", type=Path, required=True, help="private pre-packaging inventory")
    check.add_argument("--restored", type=Path, required=True)
    check.add_argument("--attestation", type=Path, help="private runner receipt")
    space = operations.add_parser("space", help="measure caches, older packages and duplicate files", allow_abbrev=False)
    queue_pressure.options(space)
    completed_retention.options(space)
    space.add_argument("--root", type=Path, action="append", default=[],
                       help="inspect only these directories instead of standard locations (repeatable)")
    space.add_argument("--include-defaults", action="store_true", help="also inspect standard locations with --root")
    space.add_argument("--min-size", type=parse_size, default=100 << 20, help="minimum duplicate size (default 100M)")
    space.add_argument("--hash-budget", type=parse_size, default=32 << 30, help="limit fresh duplicate reads (default 32G)")
    space.add_argument("--html", type=Path, help="create a new private offline report")
    space.add_argument("--volume", help="filter the ranked storage review by filesystem ID")
    space.add_argument("--details", metavar="ID", help="expand one storage review in terminal output")
    space.add_argument("--json", action="store_true", help="emit a read-only VS Code queue snapshot")
    for name, description in (
        ("scan", "save a read-only inventory and changes since the last complete scan"),
        ("preview", "refresh selected items and issue a 15-minute approval digest"),
        ("apply", "recheck and perform one explicitly approved action"),
        ("receipt", "show a private action receipt or anonymous counters"),
        ("reconcile", "record manual inspection of an interrupted batch"),
        ("complete", "record personal task completion without approving changes"),
        ("defer", "defer unchanged evidence for a limited time"),
    ):
        cmd = operations.add_parser(name, help=description, allow_abbrev=False)
        cmd.add_argument("--profile", type=Path, required=True, help="private version 1 JSON profile")
        cmd.add_argument("--github", action="store_true", help="allow read-only GitHub checks")
        cmd.add_argument("--remote", action="store_true", help="enable remote actions with --github")
        cmd.add_argument("--json", action="store_true", help="emit the complete JSON result")
        if name in {"receipt", "reconcile"}:
            cmd.add_argument("--receipt", required=True, help="exact receipt ID")
            if name == "receipt":
                cmd.add_argument("--redacted", action="store_true", help="export anonymous counters only")
            else:
                cmd.add_argument("--inspected", action="store_true", required=True,
                                 help="I checked every outcome and retained recovery source")
            continue
        cmd.add_argument("--multica-live", action="store_true", help="refresh read-only worker evidence")
        if name == "scan":
            queue_pressure.options(cmd)
            completed_retention.options(cmd)
            cmd.add_argument("--confirmations", type=Path, help="verify pinned worker replies and recovery for a nominated batch")
            cmd.add_argument("--approve-release", help="confirm worker release with a fresh ISSUED.DIGEST from --confirmations")
            cmd.add_argument("--release-request", type=Path, help="write a new unsigned Multica worker handoff for all nominated checkouts")
            cmd.add_argument("--volume", help="filter the ranked storage review by filesystem ID")
            cmd.add_argument("--details", metavar="ID", help="expand one storage review in terminal output")
            cmd.add_argument("--html", type=Path, help="create a new private offline report")
        else:
            cmd.add_argument("--id", dest="ids", action="append", required=True, help="selected ID, repeatable")
        if name in {"preview", "apply"}:
            cmd.add_argument("--action", choices=sorted(set().union(*queue_core.ACTIONS.values())), required=True)
        if name == "preview":
            cmd.add_argument("--destination", type=Path, action="append",
                             help="new private local path per restore-directory ID, in selection order")
            cmd.add_argument("--portable", action="store_true", help="relocate internal absolute links on restore")
        if name == "apply":
            cmd.add_argument("--approve", required=True, help="exact digest from a local preview")
        if name == "defer":
            cmd.add_argument("--days", type=int, required=True)


def storage_summary(report, details=None):
    block = report.get("storage_review")
    if block is None:
        return False
    if details and not any(r["finding_id"] == details for r in block["rows"]):
        raise ValueError("Review ID unavailable in this scan")
    print("Project storage review · bytes · read only")
    for volume in block["volumes"]:
        free = volume["free_fraction"]
        pressure = f"{free:.1%} free" if free is not None else "Free space unknown"
        print(review.safe(volume["filesystem_id"] or "Unassigned"), pressure,
              volume["allocated_bytes"], "allocated,", volume["shared_bytes"], "shared,",
              volume["estimated_bytes"], "estimated recoverable,",
              volume["unknown_estimates"], "unknown estimates,", volume["archive_bytes"], "archive first,",
              volume["held_bytes"], "held,", volume["provider_savings"], "provider savings")
    for row in block["rows"]:
        estimate = row["estimated_bytes"]
        print(row["finding_id"], row["disposition"], review.safe(row["filesystem_id"] or "Unassigned"),
              review.safe(row["project"] or "Unassigned"), review.safe(row["path"]),
              row["allocated_bytes"], "allocated,", "unknown" if estimate is None else estimate, "estimated,",
              review.safe(row["next_check"]))
        if row["finding_id"] == details:
            print(json.dumps(row, indent=2))
    return True


def _summary(report, details=None):
    totals = report["totals"]
    print(f"Last complete scan: {report['last_good']}   Branches: {totals['branches']}   "
          f"Possible savings: {totals['savings']} bytes")
    for receipt in report.get("receipts", []):
        print("Receipt", review.safe(receipt["receipt_id"]), *receipt["states"])
        for volume, v in receipt["volumes"].items():
            staged = v["staging_bytes"]
            if staged is None:
                staged = f"unknown ({v.get('staging_completed_bytes', 0)} completed)"
            print(review.safe(volume), v["allocated"], "allocated,", v["shared"], "known shared,",
                  v["eligible"], "eligible,", staged, "staged, free", v["before"], "to",
                  v["after"], "net", v["net_change"], "reclaimed", v["confirmed_reclaimed"])
        for step in receipt["restore_steps"]:
            print("  ", review.safe(step))
    worker = report["sources"].get("worker", {}).get("summary")
    if worker:
        print("Multica", worker["runs"], "runs,", worker["issues"], "issues,",
              worker["unverified_paths"], "unverified paths")
        if "nominated" in worker:
            print(worker["matching"], "of", worker["nominated"], "local inventories match prior catalogs")
            print("Worker owner release at scan", report["sources"]["worker"].get("release", {}).get("state", "absent"))
    for name, source in report["sources"].items():
        if source["error"]:
            print(name, review.safe(source["error"]), file=sys.stderr)
    for volume, data in totals["volumes"].items():
        print(review.safe(volume), data["bytes"], "inspected bytes,", data["savings"], "potential bytes")
    shown = storage_summary(report, details)
    rows = [] if shown else report.get("review", [])
    if not shown and details and not any(row["id"] == details for row in rows):
        raise ValueError("Review ID unavailable in this scan")
    if rows:
        print("Ranked storage review · bytes · read only")
        for volume, result in totals["review"]["volumes"].items():
            print(review.safe(volume or "Unassigned"), result["logical"], "logical,", result["allocated"],
                  "allocated,", result["shared"], "known shared,",
                  "extent sharing unknown," if result["sharing_unknown"] else "",
                  result["eligible"], "eligible,", result["reclaimed"], "reclaimed")
        for row in rows:
            print(row["decision"], row["id"], review.safe(row.get("label") or row["path"] or row["run_id"] or row["owner"]),
                  row["allocated"], "allocated,", row["eligible"], "eligible",
                  review.safe(", ".join(row["holds"]) or row["next_check"]))
            if row["id"] == details:
                print(json.dumps(row, indent=2))
        print("All findings")
    for row in report["items"]:
        print(row["id"], row["change"], row["status"], review.safe(row["name"]), review.safe(row["reason"]),
              row["action"], "deferred" if row.get("deferred_until") else "")


def _select_volume(report, volume):
    import queue_accounting
    import storage_review

    rows = [r for r in report["review"] if volume in r["filesystems"]]
    block = storage_review.select(report["storage_review"], volume) if "storage_review" in report else None
    if not rows and not (block and block["volumes"]) and not any(
            row["filesystem_id"] == volume for section in ("system_caches", "volume_pressure")
            for row in report.get(section, [])):
        raise ValueError("No review for that filesystem ID")
    totals = queue_accounting.summarize(rows)
    totals["volumes"] = {fs: value for fs, value in totals["volumes"].items() if fs == volume}
    for section in ("system_caches", "volume_pressure", "ticket_groups"):
        if section in report:
            report[section] = [r for r in report[section] if r["filesystem_id"] == volume]
    if "ticket_review" in report:
        from collections import Counter

        tickets = report["ticket_review"]
        tickets["rows"] = [row for row in tickets["rows"] if row["volume"] == volume]
        tickets["groups"] = [row for row in tickets["groups"] if row["filesystem_id"] == volume]
        tickets["reasons"] = dict(Counter(reason for row in tickets["rows"] for reason in row["holds"]))
    if "completed_retention" in report:
        preview = [r for r in report["completed_retention"] if r["filesystem_id"] == volume]
        report["completed_retention"] = preview
        report["completed_retention_held_bytes"] = completed_retention.held_bytes(preview)
    report["selected_volume"] = volume
    report["review"] = rows
    if block is not None:
        report["storage_review"] = block
    report["totals"]["review"] = totals


def command(opts, state):
    if opts.operation == "build-inventory":
        import build_retention

        print(build_retention.inventory_digest(opts.path))
        return 0
    if opts.operation == "prebuild":
        import mac_prebuild

        return mac_prebuild.command(opts)
    if opts.operation == "monitor":
        import scheduled_review

        return scheduled_review.command(opts, state)
    if opts.operation == "orbit":
        import queue_orbit
        return queue_orbit.command(opts, state)
    if opts.operation == "multica-setup":
        import multica_setup
        import run_archive
        return multica_setup.interactive(run_archive.run_tool, opts.profile)
    if opts.operation == "multica-check":
        import subprocess

        import run_archive
        import worker_confirmation
        client = run_archive.run_tool
        if getattr(opts, "profile", None):
            import multica_setup
            profile = queue_core.load_profile(opts.profile.absolute())
            if "multica_connection" not in profile:
                raise ValueError("Missing connection. Run queue multica-setup.")
            pin = profile["multica_connection"]
            client = multica_setup.scoped(client, pin["workspace_id"])
        try:
            result = worker_confirmation.connection(client)
            if getattr(opts, "profile", None):
                if (result["owner_id"] != pin["account_id"] or result["workspace_id"] != pin["workspace_id"]
                        or pin["runtime_id"] not in result["owned_online_runtimes"]):
                    print("Account, workspace or online runtime no longer matches. Run queue multica-setup.", file=sys.stderr)
                    return 1
                result["runtime_id"] = pin["runtime_id"]
                result["worker_folder_count"] = len(profile.get("worker_roots", []))
            if opts.discussion:
                result.update(worker_confirmation.candidates(client, opts.discussion, result))
        except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError, RecursionError):
            print("Check Multica CLI access, multica login, your default workspace and any discussion ID.", file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2))
        return 0
    if opts.operation == "checkout-check":
        import queue_archive

        path = opts.profile.absolute()
        profile = queue_core.load_profile(path)
        root = state / "queue" / queue_core._digest(str(path))[:24]
        inventory.guard_multica(state, root)
        result = queue_archive.check_checkout(dict(profile, _state=str(root)), opts.archive_id)
        print(json.dumps(result, indent=2))
        return 0 if result["verified"] else 1
    if opts.operation == "capacity":
        import queue_capacity
        profile = queue_core.load_profile(opts.profile.absolute())
        request = opts.request.absolute()
        queue_core._outside_repo(request)
        report = queue_capacity.snapshot(profile, queue_core._read(request))
        if opts.html:
            import queue_html
            print(queue_html.render(report))
        else:
            print(json.dumps(report, indent=2, allow_nan=False))
        return 0
    if opts.operation in {"package-stage", "package-check"}:
        import package_evidence
        if opts.operation == "package-stage":
            report = package_evidence.capture(opts.root.absolute(), platform=opts.platform, signer=opts.signer)
        else:
            staged = queue_core._read(opts.staged)
            receipt = queue_core._read(opts.attestation) if opts.attestation else {}
            report = package_evidence.verify(staged, opts.restored.absolute(), receipt)
        print(json.dumps(report, indent=2))
        return 0 if opts.operation == "package-stage" or report["runnable"] else 1
    if opts.operation == "worker-root":
        import worker_roots

        print(json.dumps(worker_roots.describe(opts.path, opts.mount, opts.role), indent=2))
        return 0
    if opts.operation in {"scan", "space"}:
        completed_retention.policy(opts)
        opts.pressure_prior = queue_pressure.prior(getattr(opts, "previous", None))
        if getattr(opts, "claim_volume", None) and getattr(opts, "multica_min_free", None) is None:
            raise ValueError("--claim-volume requires --multica-min-free")
        if getattr(opts, "forecast_profile", None):
            import scheduled_review
            opts.forecast_view = scheduled_review.forecast_view(opts.forecast_profile, state)
    if opts.operation == "space":
        import queue_space
        report = queue_space.scan(opts, state)
    else:
        report = queue_core.run(opts, state)
        if opts.operation == "scan":
            completed_retention.augment(report, opts)
    if opts.operation in {"scan", "space"} and opts.volume:
        _select_volume(report, opts.volume)
    if opts.operation in {"scan", "space"} and opts.html:
        try:
            import queue_html
        except ImportError as exc:
            raise ValueError("Offline report renderer unavailable") from exc
        target = opts.html.absolute()
        inventory.guard_multica(state, target)
        queue_core._outside_repo(target)
        reporting._publish(target, queue_html.render(report))
    if opts.operation in {"scan", "space"} and not opts.json:
        for line in queue_pressure.lines(report):
            print(review.safe(line))
        for gap in report.get("coverage_gaps", []):
            print("Coverage", review.safe(gap["path"]), review.safe(gap["reason"]), file=sys.stderr)
    if opts.operation == "space" and not opts.json:
        storage_summary(report, opts.details)
        queue_space.summary(report)
    elif opts.operation == "scan" and not opts.json:
        _summary(report, opts.details)
    else:
        print(json.dumps(report, indent=2, allow_nan=False))
    if getattr(opts, "confirmations", None):
        release = report["sources"].get("worker", {}).get("release", {})
        if release.get("state") != ("confirmed" if opts.approve_release is not None else "reviewed"):
            print("Hold all checkouts. Recheck confirmations, workspace, recovery and batch freshness.", file=sys.stderr)
            return 1
        if not opts.json and opts.approve_release is None:
            print("Worker release review", str(release["issued"]) + "." + release["batch"])
    if getattr(opts, "release_request", None):
        release = report["sources"].get("worker", {}).get("release", {})
        if release.get("state") != "requested":
            print("No worker release request written. Check the full batch and output path.", file=sys.stderr)
            return 1
    return 1 if report.get("failed") else 0
