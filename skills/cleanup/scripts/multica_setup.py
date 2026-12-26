"""Shared, read-only Multica discovery and explicit connection profile creation."""

import json
import os
import re
import stat
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path

import worker_roots

ID = re.compile(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}")
LOGIN = "Cannot read Multica. Run multica login in your terminal and check your workspace access."
MISSING = "Install the Multica CLI on a trusted PATH, then run multica login."
ROLES = ("system", "scratch")


def valid_id(value):
    return (
        isinstance(value, str)
        and ID.fullmatch(value)
        and value.replace("-", "").strip("0")
    )


def validate(pin):
    if (
        not isinstance(pin, dict)
        or set(pin) != {"account_id", "workspace_id", "runtime_id"}
        or not all(valid_id(v) for v in pin.values())
    ):
        raise ValueError("Invalid Multica connection. Run queue multica-setup again.")


def unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate Multica field")
    return data


def read(client, *args):
    try:
        proc = client(
            ["multica", *args, "--output", "json"], cwd=Path.home().anchor, timeout=15
        )
        if proc.returncode or proc.stderr.strip() or len(proc.stdout) > 4 * 1024 * 1024:
            raise ValueError
        return json.loads(proc.stdout, object_pairs_hook=unique)
    except FileNotFoundError:
        raise ValueError(MISSING) from None
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        raise ValueError(LOGIN) from None


def display(item):
    if not isinstance(item, dict) or not valid_id(item.get("id")):
        raise ValueError(LOGIN)
    name = item.get("custom_name") or item.get("name") or item.get("slug")
    if not isinstance(name, str) or not name.isprintable() or not name.strip():
        name = item["id"]
    return {"id": item["id"], "name": name[:100]}


def choices(items):
    if not isinstance(items, list):
        raise ValueError(LOGIN)  # noqa: TRY004 - malformed CLI response
    rows = [display(item) for item in items]
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError("Ambiguous Multica IDs. Check the active account.")
    return rows


def discover(client):
    account = display(read(client, "user", "profile", "get"))
    spaces = choices(read(client, "workspace", "list"))
    if not spaces:
        raise ValueError(
            "No Multica workspace is accessible. Check your membership and login."
        )
    return {
        "account": account,
        "workspaces": spaces,
        "linux": sys.platform.startswith("linux"),
    }


def scoped(client, space):
    if not valid_id(space):
        raise ValueError("Invalid workspace ID")

    def run(args, **kwargs):
        if args[0] != "multica":
            raise ValueError("Expected Multica request")
        return client(["multica", "--workspace-id", space, *args[1:]], **kwargs)

    return run


def runtimes(client, account, space):
    run = scoped(client, space)
    if (
        display(read(run, "user", "profile", "get"))["id"] != account
        or display(read(run, "workspace", "get"))["id"] != space
    ):
        raise ValueError(
            "Multica account or workspace changed. Reconnect before continuing."
        )
    items = read(run, "runtime", "list")
    choices(items)
    found = choices(
        [
            r
            for r in items
            if r.get("owner_id") == account
            and r.get("workspace_id") == space
            and r.get("status") == "online"
        ]
    )
    if not found:
        raise ValueError(
            "No online runtime owned by this account here. Check multica daemon status or choose another workspace."
        )
    return found


def checked(client, pin):
    validate(pin)
    space = pin["workspace_id"]
    available = runtimes(client, pin["account_id"], space)
    if not any(r["id"] == pin["runtime_id"] for r in available):
        raise ValueError(
            "Selected runtime is offline or its ownership changed. Check multica daemon status."
        )
    return scoped(client, space)


def folder(path, role):
    if (
        not sys.platform.startswith("linux")
        or role not in ROLES
        or not isinstance(path, str)
    ):
        raise ValueError("Worker folders require Linux and a system or scratch role.")
    root = Path(path)
    if (
        not root.is_absolute()
        or not root.name
        or ".." in root.parts
        or str(root) != path
    ):
        raise ValueError("Choose an absolute, canonical worker folder.")
    try:
        points = [
            Path(
                re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split(" ")[4])
            )
            for line in worker_roots.LinuxProbe().mountinfo()
        ]
        mount = max(
            (p for p in points if p == root or p in root.parents),
            key=lambda p: len(p.parts),
        )
        return worker_roots.describe(path, str(mount), role)
    except (OSError, ValueError, IndexError, OverflowError):
        raise ValueError(
            "Cannot verify that Linux worker folder. Check permissions, links and mount support."
        ) from None


def destination(pin):
    return (
        Path.home()
        / ".config"
        / "agent-custodian"
        / ("multica-" + pin["workspace_id"][:8] + "-" + pin["runtime_id"][:8] + ".json")
    )


def check_output(path, roots):
    if (
        not path.is_absolute()
        or ".." in path.parts
        or (os.name == "nt" and any(":" in part for part in path.parts[1:]))
        or path.suffix.lower() != ".json"
        or str(path).startswith(("//", chr(92) * 2))
        or not str(path).isprintable()
        or worker_roots.overlaps({"worker_roots": roots}, path)
    ):
        raise ValueError("Choose an absolute local .json path outside managed folders.")
    if os.path.lexists(path):
        raise ValueError("Profile already exists. Choose a new .json filename.")
    for parent in reversed(path.parents):
        if parent.is_symlink() or parent.resolve() != parent:
            raise ValueError("Choose a profile path without links or redirects.")
        if not parent.exists():
            continue
        info = parent.stat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400
            or (
                os.name == "posix"
                and (
                    info.st_uid not in {0, os.getuid()}
                    or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)
                )
            )
        ):
            raise ValueError("Choose a private, user-owned destination.")
        repo = parent / ".git"
        if (
            repo.is_file()
            or repo.is_symlink()
            or (repo / "HEAD").exists()
            or ((parent / "HEAD").is_file() and (parent / "objects").is_dir())
        ):
            raise ValueError("Keep connection profiles outside Git repositories.")


def save(client, pin, roots, path):
    validate(pin)
    worker_roots.validate(roots)
    if any(r["role"] not in ROLES for r in roots):
        raise ValueError("Unexpected worker folder role")
    check_output(path, roots)
    checked(client, pin)
    with ExitStack() as stack:
        opened = [stack.enter_context(worker_roots.pinned(r))[0] for r in roots]
        worker_roots.check_disjoint(opened)
    # Only persist the selected IDs and locally measured folder pins.
    content = (
        json.dumps(
            {"version": 1, "multica_connection": pin, "worker_roots": roots}, indent=2
        )
        + "\n"
    )
    for parent in reversed(path.parents):
        if not parent.exists():
            parent.mkdir(mode=0o700)
    check_output(path, roots)
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "w",
        encoding="utf-8",
    ) as out:
        out.write(content)
    return str(path)


def pick(label, items):
    print(label)
    for i, item in enumerate(items, 1):
        print(f"  {i}. {item['name']}  {item['id']}")
    while True:
        answer = input("Enter a number, or press Enter to cancel > ").strip()
        if not answer:
            raise EOFError
        if (
            answer.isascii()
            and answer.isdigit()
            and len(answer) < 8
            and 1 <= int(answer) <= len(items)
        ):
            return items[int(answer) - 1]
        print("Choose a number from the list.")


def interactive(client, output=None):
    try:
        print("Multica setup · Checking your current CLI login")
        info = discover(client)
        account = info["account"]
        print("Signed in as", account["name"], account["id"])
        space = pick("1 · Select a workspace", info["workspaces"])
        runtime = pick(
            "2 · Select an online runtime you own",
            runtimes(client, account["id"], space["id"]),
        )
        pin = {
            "workspace_id": space["id"],
            "runtime_id": runtime["id"],
            "account_id": account["id"],
        }
        roots = []
        if info["linux"]:
            print(
                "3 · Optional local worker folders. Only add folders on this runtime's host."
            )
            while True:
                path = input("Absolute worker folder, or Enter to finish > ").strip()
                if not path:
                    break
                role = pick(
                    "Choose the folder role",
                    [{"name": r.title(), "id": r} for r in ROLES],
                )
                try:
                    spec = folder(str(Path(path).expanduser()), role["id"])
                    worker_roots.validate([*roots, spec])
                    roots.append(spec)
                except ValueError as exc:
                    print(str(exc))
        if output is None:
            default = destination(pin)
            value = input(f"New private profile [{default}] > ").strip()
            output = Path(value).expanduser() if value else default
        output = output.absolute()
        check_output(output, roots)
        print(
            "Review connection",
            account["name"],
            "·",
            space["name"],
            space["id"],
            "·",
            runtime["name"],
            runtime["id"],
        )
        for r in roots:
            print(r["role"], r["path"], "on", r["mount"])
        if not roots:
            print(
                "Connection only. Live checkout review requires worker folders on Linux."
            )
        print("New private profile", output)
        if input("Save these IDs and folder pins? [y/N] ").strip().lower() not in (
            "yes",
            "y",
        ):
            raise EOFError
        save(client, pin, roots, output)
        print("Saved. Use queue multica-check --profile with this file to retest.")
        if roots:
            print(
                "For a read-only inventory use queue scan --multica-live --profile with this file."
            )
        return 0
    except (EOFError, KeyboardInterrupt):
        print("Setup canceled.")
        return 1
