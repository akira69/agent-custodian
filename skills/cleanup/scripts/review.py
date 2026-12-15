"""Line-oriented review of a saved scan. Only original plan IDs leave the picker."""
from collections.abc import Callable
from pathlib import Path

QUARANTINE_KINDS = ("archive", "backup", "artifacts", "build-output", "worktree")


def safe(value):
    """Keep printable Unicode but never emit terminal controls from paths or notes."""
    return value if value.isprintable() else repr(value)[1:-1]


def group(row):
    path = Path(row["path"])
    project = row.get("repo") or (path if "paths" in row else path.parent)
    return str(project), row.get("agent") or row.get("owner") or "unknown", row["kind"]


def blocked(row, quarantine):
    if row["class"] in ("SKIP", "KEEP-ACTIVE"):
        return row["class"]
    if row["kind"] == "remote-branch":
        return "remote deletion disabled"
    if quarantine and row["kind"] not in QUARANTINE_KINDS:
        return "quarantine unavailable"
    return ""


def detail(row):
    where = row["path"] or row.get("repo") or row.get("name", "")
    fields = (repr(where) if where else "", row.get("branch"), row.get("head"), row["note"])
    return safe(" | ".join(str(value) for value in fields if value))


def pick(plan: dict, read: Callable, write: Callable, *, diagnose=None) -> list:
    quarantine = plan["options"].get("quarantine", False)
    if quarantine:
        write("QUARANTINE keeps verified local copies. Worktrees also need the original repository.")
        write("Estimated net savings on the same disk: 0 bytes or less.")
    else:
        write("PERMANENT deletion. No quarantine copy. Rescan with --quarantine for recovery.")
    query = ""
    by_size = False
    while True:
        visible = {}
        rows = sorted(plan["items"], key=lambda r: (bool(blocked(r, quarantine)),
                      () if by_size else group(r), -r["size"]))
        previous = None
        section = None
        for row in rows:
            category = group(row)
            description = detail(row)
            if query and query not in " ".join((*category, row["path"], description)).casefold():
                continue
            reason = blocked(row, quarantine)
            if section != bool(reason):
                section = bool(reason)
                write("Report only" if reason else "Selectable IDs")
                previous = None
            if previous != category:
                write(safe(" / ".join(category)))
                previous = category
            if not reason:
                visible[str(row["id"])] = row["id"]
            label = reason or f"#{row['id']} {row['class']}"
            write(f"  {label}  {row['size']:,} bytes  {description}")
        if not visible:
            write("No selectable matches.")
        write("Enter IDs for a dry run, filter [text], sort size, sort group, diagnose, or cancel.")
        try:
            line = read("Review > ").strip()
        except (EOFError, KeyboardInterrupt):
            return []
        if line in ("", "cancel", "q"):
            return []
        command, _, arg = line.partition(" ")
        if command == "filter":
            query = arg.strip().casefold()
        elif line in ("sort group", "sort size"):
            by_size = arg == "size"
        elif line == "diagnose" and diagnose:
            diagnose()
        else:
            tokens = dict.fromkeys(line.replace(",", " ").split())
            if tokens and tokens.keys() <= visible.keys():
                return [visible[token] for token in tokens]
            write("Choose only visible selectable IDs. Nothing selected.")
