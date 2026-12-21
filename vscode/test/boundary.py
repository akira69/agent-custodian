"""Run from a disposable extraction of this repository on Linux.
Run once per mode with python3 -I -B vscode/test/boundary.py MODE.
"""

import contextlib
import ctypes
import errno
import hashlib
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

scripts = Path.cwd() / "skills/cleanup/scripts"
if (
    sys.platform != "linux"
    or not sys.flags.isolated
    or not sys.dont_write_bytecode
    or not __debug__
):
    raise SystemExit("Use Linux python3 -I -B without optimization")


def snapshot():
    return {
        p: hashlib.sha256(p.read_bytes()).digest() if p.is_file() else None
        for p in base.rglob("*")
    }


if sys.argv[1:] not in (["--snapshot-only"], ["--report"], ["--nested"], ["--count"]):
    raise SystemExit("Choose --snapshot-only, --report, --nested or --count")
mode = sys.argv[1]
run_report = mode in ("--report", "--nested")


def accesses(fd, watched):
    """Drain Linux IN_ACCESS events on regular files, including Git child reads."""
    seen = set()
    while True:
        try:
            events = os.read(fd, 65536)
        except BlockingIOError:
            return seen
        offset = 0
        while offset < len(events):
            watch, mask, _, length = struct.unpack_from("iIII", events, offset)
            offset += 16 + length
            assert (
                mask in (1, 0x40000001) and watch in watched
            )  # IN_ACCESS [+ IN_ISDIR]
            seen.add(watched[watch])


def count_entries(fd, limit=4096):
    """Experiment only. Caller supplies a previously verified directory handle."""
    count = 0
    with os.scandir(fd) as entries:
        for count, _ in enumerate(entries, 1):
            if count > limit:
                raise ValueError("Too many entries")
    return count


with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
    base = Path(directory)
    repo = base / "outside"
    root = base / "selected"
    checkout = root
    if mode in ("--nested", "--count"):
        root.mkdir()
        checkout = root / "nested"
    state = base / "state/agent-cleanup"
    user = base / "profile/User"
    protection = base / "protected"
    os.environ.clear()
    os.environ.update(
        HOME=directory,
        PATH="/usr/bin:/bin",
        TMPDIR=directory,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        XDG_STATE_HOME=str(state.parent),
        AGENT_CLEANUP_VSCODE_USER=str(user),
        AGENT_CLEANUP_PROTECT=str(protection),
    )
    sys.path.insert(0, str(scripts))
    import agent_cleanup as cli

    assert cli.VERSION == json.loads((Path.cwd() / "vscode/package.json").read_bytes())["version"]
    # The producer resolves a fixed system location even with an empty environment.
    cli.AGENT_WORKTREE_ROOTS["vibe-kanban"] = str(base / "vibe")
    for args in [
        ["init", "-q", str(repo)],
        [
            "-C",
            str(repo),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "fixture",
        ],
        ["-C", str(repo), "worktree", "add", "-q", "--detach", str(checkout)],
    ]:
        subprocess.run(["/usr/bin/git", *args], cwd=base, check=True, timeout=10)  # noqa: S603 - fixed synthetic fixture arguments
    workspace = user / "workspaceStorage/demo"
    (workspace / "chatSessions").mkdir(parents=True)
    (workspace / "chatSessions/item").write_bytes(b"{}")
    metadata = workspace / "workspace.json"
    metadata.write_text(json.dumps({"folder": root.as_uri()}))
    history = state / "history.jsonl"
    manifest = state / "recovery" / ("a" * 32) / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(b"{}")
    history.write_bytes(b"{}\n")
    protection.mkdir()
    preferences = user / "settings.json"
    preferences.write_bytes(b"{}")
    (root / "link").symlink_to(user, target_is_directory=True)
    (root / "linked-file").symlink_to(preferences)
    before = snapshot()
    output = io.StringIO()
    original = Path.resolve
    resolved = set()
    opened = set()

    def resolve(path, *args, **kwargs):
        resolved.add(path)
        return original(path, *args, **kwargs)

    targets = {metadata, history, manifest}

    aliases = {preferences, root / "linked-file", root / "link/settings.json"}
    scans = []
    processes = []

    def audit(event, args):
        if event == "os.scandir":
            scans.append(args[0])
        if event == "subprocess.Popen":
            processes.append(args[0])
        if event == "open" and isinstance(args[0], str) and args[1] in ("r", "rb"):
            path = Path(args[0])
            if path in targets or path in aliases:
                opened.add(path)

    git_files = {repo / ".git/config", repo / ".git/HEAD"}
    canaries = targets | git_files | {preferences, workspace / "chatSessions/item"}
    libc = ctypes.CDLL(None)
    monitor = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    assert monitor >= 0
    watched = {libc.inotify_add_watch(monitor, os.fsencode(p), 1): p for p in canaries}
    assert -1 not in watched and len(watched) == len(canaries)
    sys.addaudithook(audit)
    with (
        patch.object(Path, "resolve", resolve),
        patch.object(cli, "git", wraps=cli.git) as git,
        contextlib.redirect_stdout(output),
    ):
        opened.clear()
        if mode == "--count":
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            try:
                unexpected = os.open(root / "link", flags)
            except OSError as error:
                assert error.errno in (errno.ELOOP, errno.ENOTDIR)
            else:
                os.close(unexpected)
                raise AssertionError("Selected link accepted")
            fd = os.open(root, flags)
            try:
                scans.clear()
                assert count_entries(fd) == 3
                assert scans == [fd] and not processes and not resolved
                try:
                    count_entries(fd, limit=2)
                except ValueError:
                    pass
                else:
                    raise AssertionError("Expected refusal")
            finally:
                os.close(fd)
            assert scans == [fd, fd] and not processes and not resolved
        if run_report:
            assert cli.main(["report", "--root", str(root), "--json"]) == 0
        session_scan = str(workspace / "chatSessions") in scans
        handler_reads = frozenset(opened)
        accessed = accesses(monitor, watched)

    # Reproduce the old observation window independently of the frozen evidence.
    opened.clear()
    assert before == snapshot()
    snapshot_reads = frozenset(opened)
    assert accesses(monitor, watched) == canaries
    if run_report:
        # Independent window after the positive snapshot control. Include
        # directory enumeration and local Git indirection in the watch set.
        (root / "payload").write_bytes(b"abcd")
        expected = 4 if checkout != root else 4 + (root / ".git").stat().st_size
        baseline = snapshot()
        assert accesses(monitor, watched) == canaries
        for extra in (checkout / ".git", workspace / "chatSessions", protection):
            wd = libc.inotify_add_watch(monitor, os.fsencode(extra), 1)
            assert wd >= 0
            watched[wd] = extra
        helper = subprocess.run(  # noqa: S603 - fixed isolated helper and synthetic input
            [
                "/usr/bin/python3",
                "-I",
                "-S",
                "-B",
                str(Path.cwd() / "vscode/folder.py"),
                "--root",
                str(root),
            ],
            input=b"yes\n",
            capture_output=True,
            timeout=5,
            cwd="/",
            env={},
            check=True,
        )
        assert accesses(monitor, watched) == set()
        ready, result = helper.stdout.splitlines()
        assert ready == b"ready" and not helper.stderr
        report = json.loads(result)
        assert report["logical_bytes"] == expected
        assert report["scope"] == "direct-files-v1" and report["incomplete"] is True
        assert baseline == snapshot()
        list(protection.iterdir())
        list((workspace / "chatSessions").iterdir())
        assert accesses(monitor, watched) == set(watched.values())
        print("Folder helper logical bytes", expected, "reads 0, positive control 10")
    os.close(monitor)
    print(
        "Kernel reads in handler window",
        sorted(str(p.relative_to(base)) for p in accessed),
    )
    assert accessed == (targets | git_files if run_report else set())
    assert targets | {preferences, root / "linked-file"} == snapshot_reads
    assert handler_reads == (targets if run_report else set())
    print(sys.argv[1], "fixture contents unchanged")
    for path in sorted(targets):
        print(
            path.name,
            "handler",
            path in handler_reads,
            "snapshot",
            path in snapshot_reads,
        )
    print("Original membership check", targets <= handler_reads | snapshot_reads)
    print("Corrected membership check", targets <= handler_reads)
    print(
        "Session directory scanned",
        session_scan,
        "settings.json opened",
        preferences in handler_reads,
    )
    assert session_scan == run_report
    if run_report:
        assert json.loads(output.getvalue())["incomplete"] is True
        assert protection in resolved
        assert any(
            call.args[:3] == (repo, "worktree", "list") for call in git.call_args_list
        )
        print("Protection path resolved and main repository queried")
    else:
        assert not git.called and not output.getvalue()
        assert protection not in resolved
        if mode == "--count":
            print(
                "3 direct entries, limit 2 refused, selected link refused, no subprocess"
            )
    print("PASS")
