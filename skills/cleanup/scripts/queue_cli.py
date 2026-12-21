"""Command-line review of independent cleanup actions."""
import json
import sys
from pathlib import Path

import inventory
import queue_core
import reporting
import review


def register(sub):
    parser = sub.add_parser("queue", help="review Git and disk findings from a private profile", allow_abbrev=False)
    operations = parser.add_subparsers(dest="operation", required=True)
    for name, description in (
        ("scan", "save a read-only inventory and changes since the last complete scan"),
        ("preview", "refresh selected items and issue a 15-minute approval digest"),
        ("apply", "recheck and perform one explicitly approved action"),
        ("complete", "record personal task completion without approving changes"),
        ("defer", "defer unchanged evidence for a limited time"),
    ):
        cmd = operations.add_parser(name, help=description, allow_abbrev=False)
        cmd.add_argument("--profile", type=Path, required=True, help="private version 1 JSON profile")
        cmd.add_argument("--github", action="store_true", help="allow read-only GitHub checks")
        cmd.add_argument("--remote", action="store_true", help="enable remote actions with --github")
        cmd.add_argument("--json", action="store_true", help="emit the complete JSON result")
        if name == "scan":
            cmd.add_argument("--html", type=Path, help="create a new private offline report")
        else:
            cmd.add_argument("--id", dest="ids", action="append", required=True, help="selected ID, repeatable")
        if name in {"preview", "apply"}:
            cmd.add_argument("--action", choices=sorted(set().union(*queue_core.ACTIONS.values())), required=True)
        if name == "apply":
            cmd.add_argument("--approve", required=True, help="exact digest from a local preview")
        if name == "defer":
            cmd.add_argument("--days", type=int, required=True)


def _summary(report):
    totals = report["totals"]
    print(f"Last complete scan: {report['last_good']}   Branches: {totals['branches']}   "
          f"Possible savings: {totals['savings']} bytes")
    for name, source in report["sources"].items():
        if source["error"]:
            print(name, review.safe(source["error"]), file=sys.stderr)
    for volume, data in totals["volumes"].items():
        print(review.safe(volume), data["bytes"], "inspected bytes,", data["savings"], "potential bytes")
    for row in report["items"]:
        print(row["id"], row["change"], row["status"], review.safe(row["name"]), review.safe(row["reason"]),
              row["action"], "deferred" if row.get("deferred_until") else "")


def command(opts, state):
    report = queue_core.run(opts, state)
    if opts.operation == "scan" and opts.html:
        try:
            import queue_html
        except ImportError as exc:
            raise ValueError("Offline report renderer unavailable") from exc
        target = opts.html.absolute()
        inventory.guard_multica(state, target)
        queue_core._outside_repo(target)
        reporting._publish(target, queue_html.render(report))
    if opts.operation == "scan" and not opts.json:
        _summary(report)
    else:
        print(json.dumps(report, indent=2, allow_nan=False))
    return 1 if report.get("failed") else 0
