"""Explicit storage operations. Remote paths and hosts come only from the operator."""
import json
import os
import re
import shlex
import shutil
import tempfile
from pathlib import Path, PurePosixPath

import run_archive
import storage_qcow
import storage_transfer
import storage_unreal


def register(sub):
    parser = sub.add_parser("storage", help="Archive large files, inspect disks and review Unreal caches",
                            allow_abbrev=False)
    parser.add_argument("--verify-host", help="Trusted SSH config alias for archive checks")
    parser.add_argument("--remote-root", help="Absolute NAS path corresponding to --destination")
    parser.add_argument("--remote-cli", help="Absolute agent_cleanup.py path on the verification host")
    actions = parser.add_subparsers(dest="storage_action", required=True)
    storage_transfer.register(actions)
    storage_qcow.register(actions)
    storage_unreal.register(actions)
    verify = actions.add_parser("verify", help="Restore to scratch space and verify the file digest")
    verify.add_argument("--stop-at", type=float, metavar="UNIX")
    verify.add_argument("--receipt", required=True, type=Path)
    for action in actions.choices.values():
        action.allow_abbrev = False


class Remote:
    """Use a trusted host with the same store mounted and GNU sha256sum."""
    def __init__(self, destination, opts):
        if not destination or not opts.verify_host or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", opts.verify_host):
            raise ValueError("Supply a destination and trusted SSH host alias")
        self.host = opts.verify_host
        self.local = destination.expanduser().resolve(strict=True)
        self.remote = PurePosixPath(opts.remote_root or "")
        self.cli = PurePosixPath(opts.remote_cli or "")
        if any(not p.is_absolute() or ".." in p.parts or len(p.parts) < 2 for p in (self.remote, self.cli)):
            raise ValueError("Supply absolute --remote-root and --remote-cli paths")

    def _run(self, args, timeout):
        result = run_archive.run_tool(
            ["ssh", "-T", "-a", "-x", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
             "-o", "ClearAllForwardings=yes", self.host, shlex.join(args)], text=True, timeout=timeout)
        if result.returncode == 75:
            raise TimeoutError("Remote verification paused. Repeat with a later deadline.")
        if result.returncode:
            raise ValueError(f"Remote verification failed on {self.host}")
        return result.stdout

    def _map(self, path):
        return str(self.remote.joinpath(*path.resolve(strict=True).relative_to(self.local).parts))

    def __call__(self, path):
        result = self._run(["sha256sum", "--", self._map(path)], 300)
        if not re.fullmatch(r"[0-9a-f]{64}  [^\n]+\n?", result):
            raise ValueError("Unexpected remote hash response")
        return result[:64]

    def restore_test(self, receipt, digest, row, *, stop_at=None):
        args = ["python3", "-B", str(self.cli), "storage", "verify", "--receipt", self._map(receipt)]
        if stop_at is not None:
            args.extend(["--stop-at", str(stop_at)])
        proof = json.loads(self._run(args, 86400))
        # Identical restored bytes include all QEMU metadata and internal snapshots.
        if proof != {"sha256": digest, "bytes": row["identity"][2]}:
            raise ValueError("Remote test restore did not match the original")


def _verify(receipt, stop_at):
    storage_transfer._deadline(stop_at)
    record = storage_transfer._read(receipt)
    directory = receipt.parent.parent
    if shutil.disk_usage(directory).free < record["size"]:
        raise ValueError("Insufficient space for a scratch restore")
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        restored = Path(scratch) / "restored"
        storage_transfer.restore_file(receipt, restored, stop_at=stop_at)
        proof = {"sha256": run_archive.digest(restored), "bytes": restored.stat().st_size}
        if proof != {"sha256": record["sha256"], "bytes": record["size"]}:
            raise ValueError("Scratch restore mismatch")
    print(json.dumps(proof))
    return 0


def command(opts, protected_paths):
    action = opts.storage_action
    verifier = None
    if any(value is not None for value in (opts.verify_host, opts.remote_root, opts.remote_cli)):
        if action not in {"archive", "qcow"} or os.name != "posix":
            raise ValueError("SSH verification requires a POSIX archive or qcow command")
        verifier = Remote(opts.destination, opts)
    if action == "verify":
        return _verify(opts.receipt, opts.stop_at)
    if action in {"qcow", "unreal"}:
        if os.name != "posix":
            raise ValueError("Disk compaction and Unreal maintenance require POSIX")
        explicit = list(opts.pin)
        opts.refresh_pins = lambda: explicit + list(map(str, protected_paths(opts)))
        opts.pin = opts.refresh_pins()
        if action == "unreal":
            return storage_unreal.command(opts)
        return storage_qcow.command(opts, verifier=verifier)
    return storage_transfer.command(opts, verifier=verifier)
