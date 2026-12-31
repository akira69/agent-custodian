"""Check a mounted Mac SMB library or a managed SSH relay. Copy only on explicit request."""
import json
import re
import secrets
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import inventory
import run_archive
import storage_transfer as transfer


def register(sub):
    parser = sub.add_parser("nas", allow_abbrev=False, help="check a library or copy a finished archive")
    parser.add_argument("--root", required=True, help="absolute project library on the selected route")
    parser.add_argument("--marker", required=True, help="JSON filename containing library_id")
    parser.add_argument("--library-id", required=True)
    parser.add_argument("--directory", required=True, help="existing relative directory within the library")
    route = parser.add_mutually_exclusive_group(required=True)
    route.add_argument("--share", help="expected server/share for mounted Mac SMB")
    route.add_argument("--via", help="trusted SSH relay alias or user@host")
    parser.add_argument("--host", help="NAS alias on relay")
    parser.add_argument("--ssh-config", help="absolute SSH config on relay")
    parser.add_argument("--user", help="NAS account on relay")
    parser.add_argument("--copy", type=Path, help="upload this completed archive under its original name")


def require(value):
    if not value:
        raise ValueError("Verification failed")


def component(text):
    return isinstance(text, str) and re.fullmatch(r"[.]?[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,180}", text)


def absolute(text):
    return text.startswith("/") and all(component(t) for t in text[1:].split("/"))


def mounted(opts):
    if sys.platform != "darwin":
        raise ValueError("Expected Mac SMB")
    root = Path(opts.root)
    dest = root / opts.directory
    transfer._check(root, directory=True)
    transfer._check(dest, directory=True)
    mount, device, inode = run_archive.volume(dest)
    require(root.stat().st_dev == device and mount in root.parents)
    mounts = subprocess.run(
        ["/sbin/mount", "-t", "smbfs"], check=True, stdout=subprocess.PIPE, text=True, timeout=10)
    sources = [line.split(" on ", 1)[0].rsplit("@", 1)[-1].removeprefix("//")
               for line in mounts.stdout.splitlines() if f" on {mount} (smbfs," in line]
    require(sources == [opts.share])
    marker = root / opts.marker
    require(transfer._check(marker).st_dev == device)
    data = inventory.read(marker)
    require(isinstance(data, dict) and data.get("library_id") == opts.library_id)
    return device, inode


# Executed by the NAS's isolated Python. All operands are validated and shell-quoted.
RECEIVER = """
import hashlib, json, os, stat, sys
from pathlib import Path
def check(ok):
    if not ok:
        raise ValueError()
def unique(pairs):
    check(len(dict(pairs)) == len(pairs))
    return dict(pairs)
root, marker, library, folder, stage, name, digest, phase, expected = sys.argv[1:]
base = Path(root)
dest = base / folder
proof = base / marker
for p in (base, dest, proof):
    check(p.resolve(strict=True) == p and p.stat().st_dev == base.stat().st_dev)
check(dest.is_dir() and proof.is_file() and proof.stat().st_size <= 65536)
check(json.loads(proof.read_bytes(), object_pairs_hook=unique)['library_id'] == library)
identity = str(dest.stat().st_dev) + '-' + str(dest.stat().st_ino)
check(not expected or expected == identity)
if phase != 'probe':
    pending = dest / stage
    target = dest / name
    check(not os.path.lexists(target))
    if phase == 'prepare':
        pending.mkdir(mode=0o700)
    else:
        check(phase == 'publish' and pending.resolve(strict=True) == pending)
        file = pending / 'payload'
        info = file.lstat()
        check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_dev == dest.stat().st_dev)
        h = hashlib.sha256()
        with file.open('rb') as stream:
            for block in iter(lambda: stream.read(4194304), b''):
                h.update(block)
        check(h.hexdigest() == digest and info.st_ino == file.lstat().st_ino)
        os.link(file, target)
        file.unlink()
        pending.rmdir()
print(identity)
"""


def relay(opts, source, digest, stamp):
    flags = ["-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=5", "-T"]
    ssh = run_archive.tool_path("ssh", run_archive.search_path())
    require(ssh and absolute(ssh))
    route = [ssh, *flags, opts.via, "ssh", *flags]
    if opts.ssh_config:
        require(absolute(opts.ssh_config))
        route.extend(["-F", opts.ssh_config])
    if opts.user:
        require(component(opts.user))
        route.extend(["-l", opts.user])
    require(component(opts.host) and re.fullmatch(r"(?:[\w.-]+@)?[\w.-]+", opts.via, re.ASCII)
            and not opts.via.startswith("-"))
    stage = ".upload-" + secrets.token_hex(16)

    def verify(phase, expected=""):
        command = shlex.join(["python3", "-I", "-B", "-c", RECEIVER, opts.root, opts.marker,
                              opts.library_id, opts.directory, stage, source.name if source else "",
                              digest or "", phase, expected])
        response = run_archive.run_tool([*route, opts.host, shlex.quote(command)],
                                        check=True, timeout=3600 if phase == "publish" else 25, text=True)
        value = response.stdout.strip()
        require(re.fullmatch("[0-9]+-[0-9]+", value) and (not expected or value == expected))
        return value

    identity = verify("probe")
    if source:
        verify("prepare", identity)
        dest = f"{opts.host}:{opts.root}/{opts.directory}/{stage}/payload"
        run_archive.run_tool(["rsync", "--fsync", "--ignore-existing", "--no-whole-file",
                              "-e", shlex.join(route), "--", str(source), dest], check=True, timeout=7200)
        require(run_archive.stamp(transfer._check(source)) == stamp)
        verify("publish", identity)


def execute(opts):
    require(absolute(opts.root) and component(opts.marker) and component(opts.library_id)
            and all(component(part) for part in opts.directory.split("/")))
    source = opts.copy
    digest = stamp = None
    if source:
        require(source.is_absolute() and component(source.name)
                and source.name.lower().endswith((".zip", ".tar.gz", ".tar.zst")))
        info = transfer._check(source)
        stamp = run_archive.stamp(info)
        digest = run_archive.digest(source)
        require(run_archive.stamp(transfer._check(source)) == stamp)
    if opts.via:
        relay(opts, source, digest, stamp)
    else:
        require(not (opts.ssh_config or opts.host or opts.user))
        identity = mounted(opts)
        if source:
            require(identity[0] != info.st_dev)
            target = Path(opts.root) / opts.directory / source.name
            with transfer._publish(target, expected=digest) as output, source.open("rb") as stream:
                shutil.copyfileobj(stream, output, length=4 << 20)
                require(run_archive.stamp(transfer._check(source)) == stamp and mounted(opts) == identity)
            require(mounted(opts) == identity)
    return {"route": "ssh" if opts.via else "smb", "verified": True, "copied": bool(source),
            "sha256": digest, "authorizes_removal": False}


def command(opts):
    try:
        print(json.dumps(execute(opts)))
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        print("NAS verification or transfer failed. Keep the source and check for incomplete uploads.",
              file=sys.stderr)
        return 1
