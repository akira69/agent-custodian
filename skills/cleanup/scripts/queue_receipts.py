"""Private batch journals. An outstanding write intent always means uncertain."""

import shutil
import time
from collections import defaultdict
from pathlib import Path

import queue_accounting
import queue_batch

RETIRE = {"retire", "retire-cache-file", "retire-checkout"}


def _measure(action, outcomes, volumes):
    measured = {}
    total = 0
    for key, volume in volumes.items():
        before, after = volume.get("before"), volume.get("after")
        change = None if None in (before, after) else after - before
        completed = [
            o
            for o in outcomes
            if o["state"] == "complete" and o.get("volume", key) == key
        ]
        credit = 0
        if action in RETIRE and completed:
            # An unrelated free-space increase is never evidence of a successful removal.
            if (
                volume.get("competing_writers") is not False
                or volume.get("sharing_unknown") is not False
                or change is None
                or len(completed)
                != len([o for o in outcomes if o.get("volume", key) == key])
            ):
                credit = None
            else:
                credit = min(max(0, change), volume["eligible"])
        measured[key] = dict(volume, net_change=change, confirmed_reclaimed=credit)
        total = None if None in (credit, total) else total + credit
    return measured, total


def _member(row, proof, outcome):
    result = outcome.get("result") or {}
    source = Path(row["path"])
    files = result.get("files", row.get("files", {}))
    if row.get("cache_verified"):
        files = {
            row["restore_path"]: {
                k: row[k] for k in ("sha256", "file_stamp", "links", "size")
            }
        }
    retained = proof.get("retained", {})
    member = {
        "id": row["id"],
        "source": str(source),
        "location": proof["location"],
        "restore_path": row.get("restore_path", source.name),
        "restore_steps": row["recovery"],
        "files": outcome.get("files", files),
        "recovery_id": outcome.get("recovery_id"),
        "retained": retained,
        "retained_copy_ids": [retained["identity"]] if retained else [],
        "archive_digest": result.get("archive_digest", row.get("archive_digest")),
        "receipt_digest": row.get("receipt_digest"),
        "archive_receipt": result.get("receipt", outcome.get("archive_receipt", row.get("receipt"))),
        "verification": {
            "evidence": proof.get("evidence"),
            "inventory": row.get("inventory"),
            "status": result.get("status", outcome["state"]),
        },
        "verifier": {"provider": row["provider"], "version": 1},
        "git": {
            k: row[k]
            for k in ("tip", "remote_default", "checkpoints", "proof_id")
            if k in row
        },
        "launch": row.get("launch"),
        "exclusions": row.get("exclusions", []),
    }

    if row.get("rebuild_receipt"):
        member["dependency_rebuild_receipt"] = row["rebuild_receipt"]
    if row.get("format") == "directory-v1":
        member.update(format=row["format"], archive_id=row.get("archive_id", row.get("identity")),
                      archive_status=result.get("archive_status", row["archive_status"]),
                      independent_recovery=result.get("independent_recovery", row["independent_recovery"]),
                      local_retirement_eligible=False)
        if row["action"] == "restore-directory":
            member.update(destination=row["destination"], restore_mode=row["restore_mode"])
    return member


def record(batch: dict, outcomes: list, volumes: dict) -> dict:
    """Produce one ordered receipt from an approved plan, without copying profile secrets."""
    proof = batch["proof"]
    ids = [row["id"] for row in batch["items"]]
    if ids != [o["id"] for o in outcomes] or ids != [p["id"] for p in proof["members"]]:
        raise ValueError("Receipt membership mismatch")
    measurements, confirmed = _measure(batch["action"], outcomes, volumes)
    members = [
        _member(*args) for args in zip(batch["items"], proof["members"], outcomes)
    ]
    return {
        "version": 1,
        "receipt_id": batch["digest"],
        "approval_digest": batch["digest"],
        "scan_id": batch["scan_id"],
        "batch_id": batch["nonce"],
        "action": batch["action"],
        "created": batch["created"],
        "updated": time.time(),
        "host": proof["host"],
        "revision": proof.get("revision"),
        "members": members,
        "outcomes": [{k: v for k, v in o.items() if k != "files"} for o in outcomes],
        "volumes": measurements,
        "confirmed_reclaimed": confirmed,
    }


def summary(receipt):
    return {
        "receipt_id": receipt["receipt_id"],
        "action": receipt["action"],
        "states": [o["state"] for o in receipt["outcomes"]],
        "restore_steps": [m["restore_steps"] for m in receipt["members"]],
        "volumes": receipt.get("volumes", {}),
        "confirmed_reclaimed": receipt["confirmed_reclaimed"],
    }


def redacted(receipt):
    """Allowlist only anonymous counters. Do not export names, IDs, proofs or provider text."""
    fields = (
        "allocated",
        "shared",
        "eligible",
        "staging_bytes",
        "staging_completed_bytes",
        "before",
        "after",
        "net_change",
        "confirmed_reclaimed",
        "competing_writers",
        "sharing_unknown",
    )
    return {
        "version": 1,
        "action": receipt["action"],
        "states": [o["state"] for o in receipt["outcomes"]],
        "volumes": [{k: v.get(k) for k in fields} for v in receipt.get("volumes", {}).values()],
        "confirmed_reclaimed": receipt["confirmed_reclaimed"],
    }


class Measurements:
    """Observe source, staging and archive filesystems only after successful preflight."""

    def __init__(self, plan, profile, observations):
        self.paths = {}
        self.pending_stages = 0
        by_owner = defaultdict(list)
        for owner, observation in observations.values():
            by_owner[owner].append(observation)
        seen = set()
        self.volumes = {}
        for row, member in zip(plan["items"], plan["proof"]["members"]):
            location = member["location"]
            path = Path(location["path"])
            # Prefer a surviving parent. Refuse to silently sample its enclosing volume.
            probe = (
                path.parent
                if queue_batch._location(path.parent)["volume"] == location["volume"]
                else path
            )
            volume = self._add(probe)
            if volume != location["volume"]:
                raise ValueError("Source volume changed")
            stats = self.volumes[volume]
            # Reuse the preflight walk. Allocation may settle after preview and
            # cannot be inferred from a provider's logical bytes or savings.
            inventory = by_owner[row["path"]]
            if row.get("cache_verified"):
                inventory = [observations[row["path"]][1]]
            sample = {
                "filesystem_id": volume,
                "inventory": inventory,
                "verified": plan["action"] in RETIRE,
                "holds": [],
                "partial": False,
            }
            fresh = set()
            totals = queue_accounting._measure(sample, seen, fresh)
            seen.update(fresh)
            for field in ("allocated", "shared", "eligible"):
                stats[field] += totals[field]
            stats["sharing_unknown"] |= totals["sharing_unknown"] or not inventory
        self.staging = self._add(Path(profile["_state"]))
        if plan["items"][0]["provider"] == "archive" and "archive" in profile:
            self._add(Path(profile["archive"]["destination"]))

    def _add(self, path):
        volume = queue_batch._location(path)["volume"]
        if volume not in self.volumes:
            self.paths[volume] = path
            self.volumes[volume] = {
                "before": shutil.disk_usage(path).free,
                "after": None,
                "staging_bytes": 0,
                "staging_completed_bytes": 0,
                "allocated": 0,
                "shared": 0,
                "eligible": 0,
                "competing_writers": None,
                "sharing_unknown": False,
            }
        return volume

    def staged(self, size):
        stats = self.volumes[self.staging]
        if size is None:
            self.pending_stages += 1
        else:
            self.pending_stages -= 1
            stats["staging_completed_bytes"] += size
        stats["staging_bytes"] = (
            None if self.pending_stages else stats["staging_completed_bytes"]
        )

    def update(self):
        for key, path in self.paths.items():
            try:
                if key != queue_batch._location(path)["volume"]:
                    raise ValueError("Volume changed")
                self.volumes[key]["after"] = shutil.disk_usage(path).free
            except (OSError, ValueError):
                self.volumes[key]["after"] = None
