"""Bind a fresh, ordered queue selection to its surviving recovery evidence."""

import hashlib
import json
import os
import socket
import stat
import sys
from pathlib import Path

import worker_roots


def _digest(value):
    data = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def host():
    """Bind previews without creating a recovery host ID or disclosing a machine ID."""
    if sys.platform.startswith("linux"):
        probe = worker_roots.LinuxProbe()
        return _digest([probe.host(), probe.boot_id()])
    name = socket.gethostname()
    if not name:
        raise ValueError("Missing host identity")
    return _digest([sys.platform, name])


def _path(value):
    if not isinstance(value, str):
        raise TypeError("Missing batch path")
    path = Path(value)
    if not path.is_absolute() or not path.name or str(path) != value or ".." in path.parts:
        raise ValueError("Noncanonical batch path")
    return path


def _location(path, allow_missing=False):
    """Bind filesystem and object identity, or the parent of a new destination."""
    if path.resolve() != path:
        raise ValueError("Redirected batch path")
    while True:
        try:
            info = path.lstat()
            break
        except FileNotFoundError:
            if not allow_missing or not path.name:
                raise
            path = path.parent
    if not info.st_ino or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
        raise ValueError("Unsupported batch path")
    volume = [info.st_dev]
    if hasattr(os, "statvfs"):
        volume.append(getattr(os.statvfs(path), "f_fsid", None))
    if sys.platform.startswith("linux"):
        fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
        try:
            if not os.path.samestat(info, os.fstat(fd)):
                raise ValueError("Batch path changed")
            volume.append(worker_roots.LinuxProbe().mount_id(fd))
        finally:
            os.close(fd)
    return {"path": str(path), "volume": _digest(volume), "identity": [info.st_dev, info.st_ino]}


def _overlap(left, right):
    return left.is_relative_to(right) or right.is_relative_to(left)


def _independent(row, selected, checkouts):
    if not row["inventory"].strip() or not row["receipt_digest"].strip():
        raise ValueError(f"Missing archive verification for {row['id']}")
    copy = row.get("independent")
    if (
        not isinstance(copy, dict)
        or copy.get("kind") not in ("exact copy", "verified rebuild")
        or not isinstance(copy.get("inventory"), str)
        or not copy["inventory"].strip()
        or copy.get("incomplete")
        or copy.get("providers")
        or copy.get("dependencies")
        or copy.get("local", {}).get("independent", True) is not True
        or copy.get("links", 1) != 1
    ):
        raise ValueError(f"Missing independent recovery evidence for {row['id']}")
    path = _path(copy.get("path"))
    retained = _location(path)
    for source, location in selected:
        if _overlap(path, source) or location["identity"] == retained["identity"]:
            raise ValueError(f"Recovery copy overlaps selection for {row['id']}")
    proofs = []
    for checkout in checkouts.values():
        root = _path(checkout["path"])
        if any(_overlap(root, source) for source, _ in selected) and checkout.get("consumers"):
            raise ValueError("Selected object store is still in use")
        if _overlap(root, path):
            if (
                checkout.get("incomplete")
                or checkout.get("providers")
                or checkout.get("dependencies")
                or checkout.get("local", {}).get("independent") is not True
                or not checkout.get("proof_id")
            ):
                raise ValueError(f"Dependent recovery copy for {row['id']}")
            proofs.append(checkout["proof_id"])
    return dict(retained, inventory=copy["inventory"], checkouts=sorted(proofs))


def validate(rows: list, evidence: dict, action: str) -> dict:
    """Use only this refresh's provider findings and unabridged checkout graph.

    The provider verifies the archive and exact copy or rebuild. Reject a
    conflicting nominated copy instead of silently selecting a substitute.
    """
    try:
        scope = evidence["scope"]
        worker = evidence.get("worker", {})
        revision = worker.get("revision")
        if (
            not rows
            or not action
            or not evidence["host"]
            or not scope["profile_digest"]
            or bool(scope.get("multica_live")) != bool(revision)
            or worker.get("errors")
            or len({r["id"] for r in rows}) != len(rows)
        ):
            raise ValueError("Incomplete batch evidence or duplicate selection")
        if action in {"retire", "retire-cache-file", "retire-checkout"} and scope.get("multica_live") and not isinstance(evidence.get("checkouts"), dict):
            raise ValueError("Missing live checkout dependency graph")
        selected = []
        for row in rows:
            if (
                not row["id"]
                or not row["fingerprint"]
                or row["action"] != action
                or row["status"] != "ready"
                or row.get("incomplete")
                or row.get("worker_revision") != revision
                or not row["recovery"].strip()
            ):
                raise ValueError("Incomplete or mismatched batch member")
            if action == "restore-directory":
                path = _path(row["destination"])
                location = _location(path.parent)
                if (location != row["destination_parent"] or os.path.lexists(path)
                        or row["restore_mode"] not in {"exact", "portable"}
                        or any(_overlap(path, other) for other, _ in selected)):
                    raise ValueError("Changed or overlapping directory restore destination")
            else:
                path = _path(row["path"])
                location = _location(
                    path, action in {"update-agents", "restore-worktree", "restore-output", "restore-archive"}
                )
            if row.get("kind") == "dependency-rebuild" and (
                row["rebuild_inputs"]["source"] != location or action == "quarantine" and not row.get("rebuild_receipt")
            ):
                raise ValueError("Changed secondary dependency location or missing rebuild receipt")
            if (action in {"retire", "retire-cache-file", "retire-checkout", "verify-dependencies"}
                    or action == "quarantine" and any(r.get("kind") == "dependency-rebuild" for r in rows)) and any(
                _overlap(path, other) or location["identity"] == item["identity"] for other, item in selected
            ):
                raise ValueError("Overlapping mutation sources")
            selected.append((path, location))
        members = []
        for row, (_, location) in zip(rows, selected):
            member = {"id": row["id"], "location": location, "evidence": _digest(row)}
            if "build_retention" in row:
                member["build_retention"] = row["build_retention"]["policy_digest"]
            if action in {"retire", "retire-cache-file", "retire-checkout"}:
                member["retained"] = _independent(row, selected, evidence.get("checkouts", {}))
            members.append(member)
        proof = {
            "host": evidence["host"],
            "scope": scope,
            "action": action,
            "revision": revision,
            "members": members,
        }
        return dict(proof, fingerprint=_digest(proof))
    except (OSError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        raise ValueError("Incomplete or unavailable batch evidence") from exc
