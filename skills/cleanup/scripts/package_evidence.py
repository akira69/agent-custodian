"""Capture a staged package and check an offline runner receipt. Never launch it."""

import hashlib
import os
import stat
from pathlib import Path

import queue_archive_io as transport
import queue_core
import run_archive

# Only code-installed authenticators for authorized, isolated runners may
# resolve a receipt to verified claims. No real platform has passed integration.
TRUSTED_RUNNERS = {}
# Windows builds can arrive on Linux without any POSIX execute bits.
WINDOWS_RUNNABLES = (
    ".exe", ".com", ".bat", ".cmd", ".scr", ".ps1", ".vbs", ".wsf", ".hta", ".pif", ".cpl", ".dll",
    ".msi", ".msp", ".msix", ".msixbundle", ".appx", ".appxbundle",
)
RUNNER_HOLD = "Keep the package. Obtain signature and smoke evidence from an authorized platform runner."


def is_package(files):
    """Recognize explicit declarations and common runnable output in old receipts too."""
    return any(
        Path(name).name.casefold() in {"custodian-package.json", "package.json", "launcher.bin"}
        or name.casefold().endswith((".app", *WINDOWS_RUNNABLES))
        or (stat.S_ISREG(entry["mode"]) and entry["mode"] & 0o111)
        for name, entry in files.items()
    )


def _label(value):
    return isinstance(value, str) and value.isprintable() and bool(value.strip())


def _inventory(root):
    """Read only pinned local entries. Links are recorded as text and never followed."""
    files = {}
    total = 0

    def visit(parent, name, relative, mount):
        nonlocal total
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        stamp = run_archive.stamp(info)
        directory = stat.S_ISDIR(info.st_mode)
        if len(files) >= run_archive.MAX_MEMBERS or (not directory and info.st_nlink != 1):
            raise ValueError("Unsupported package size or hard link")
        entry = files[relative] = {"mode": info.st_mode}
        if stat.S_ISLNK(info.st_mode):
            entry["target"] = str(transport._safe(os.readlink(name, dir_fd=parent)))
        else:
            if not directory and not stat.S_ISREG(info.st_mode):
                raise ValueError("Unsupported package entry")
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(name, flags | (os.O_DIRECTORY if directory else 0), dir_fd=parent)
            try:
                if run_archive.stamp(os.fstat(fd)) != stamp or transport._mount(fd) != mount:
                    raise ValueError("Package changed or crossed a mount")
                if directory:
                    with os.scandir(fd) as children:
                        for child in children:
                            path = Path(relative) / transport._safe(child.name)
                            visit(fd, child.name, str(path), mount)
                else:
                    total += info.st_size
                    if total > run_archive.MAX_BYTES:
                        raise ValueError("Package exceeds the archive size limit")
                    remaining = info.st_size
                    digest = hashlib.sha256()
                    while remaining:
                        block = os.read(fd, min(remaining, 1024**2))
                        if not block:
                            raise ValueError("Short package read")
                        remaining -= len(block)
                        digest.update(block)
                    entry.update(size=info.st_size, sha256=digest.hexdigest())
            finally:
                os.close(fd)
        if run_archive.stamp(os.stat(name, dir_fd=parent, follow_symlinks=False)) != stamp:
            raise ValueError("Package changed during capture")

    with transport.directory(root) as fd:
        mount = transport._mount(fd)
        if mount[3] not in transport.LOCAL:
            raise ValueError("Use a local staged or restored package")
        visit(fd, ".", ".", mount)
        if not os.path.samestat(os.fstat(fd), root.lstat()):
            raise ValueError("Package root changed")
    if not any("sha256" in entry for entry in files.values()):
        raise ValueError("Empty package")
    for name, entry in files.items():
        if "target" in entry:
            target = files.get(str(Path(name).parent / entry["target"]))
            if not target or "target" in target:
                raise ValueError("Unresolved package link")
    return files


def capture(root: Path, *, platform: str, signer: str) -> dict:
    """The build owner captures this before packaging and retains it independently."""
    if not _label(platform) or not _label(signer):
        raise ValueError("Specify the expected platform and signer")
    staged = {"version": 1, "platform": platform, "signer": signer, "files": _inventory(root)}
    return dict(staged, manifest=queue_core._digest(staged))


def verify(staged: dict, restored: Path, attestation: dict) -> dict:
    """Verify exact staged content before consulting any offline authenticator."""
    result = {
        "inventory": False, "manifest": None, "runner": None, "signer": None, "signature": False,
        "launched": False, "ready": False, "exit_code": None, "runnable": False,
        "hold": "Recheck the staged inventory and restore every component.",
    }
    try:
        actual = capture(restored, platform=staged["platform"], signer=staged["signer"])
        if queue_core._json(actual) != queue_core._json(staged):
            return result
        result.update(inventory=True, manifest=actual["manifest"], hold=RUNNER_HOLD)
        authenticate = TRUSTED_RUNNERS.get(actual["platform"])
        if not authenticate or not isinstance(attestation, dict) or not attestation:
            return result
        claims = authenticate(attestation)
        if (not isinstance(claims, dict) or claims.get("manifest") != actual["manifest"]
                or claims.get("platform") != actual["platform"] or claims.get("isolated") is not True
                or not _label(claims.get("runner"))):
            return result
        result.update(runner=claims["runner"], hold="Verify the restored signature and expected signer.")
        if claims.get("signature") is not True or claims.get("signer") != actual["signer"]:
            return result
        result.update(signature=True, signer=claims["signer"], launched=claims.get("launched") is True,
                      ready=claims.get("ready") is True, hold="Require launch, readiness and clean exit.")
        if type(claims.get("exit_code")) is int:
            result["exit_code"] = claims["exit_code"]
        if result["launched"] and result["ready"] and result["exit_code"] == 0:
            result.update(runnable=True, hold="")
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        pass
    return result
