"""Verify a detached Multica worker-owner handoff. Never sign or authorize cleanup."""

import json
import re
import subprocess
import tempfile
from pathlib import Path

import multica_live
import queue_core
import reporting
import worker_roots

NAMESPACE = "custodian-multica-release-v1"
LIFETIME = 900
# Legacy CLI projections can support asking the owner about the missing fields.
# They remain incomplete for cleanup even with a verified handoff.
GAPS = {
    "incomplete_issue_fields",
    "missing_runtime_host",
    "missing_scratch_dirs",
    "missing_project_id",
}
GAPS.update(
    "missing_" + prefix + name
    for name in multica_live.FLAGS
    for prefix in ("", "issue_")
)


def _paths(profile, path):
    signature = Path(str(path) + ".sig")
    managed = {"worker_roots": [{"path": p} for p in profile.get("managed_roots", [])]}
    if worker_roots.overlaps(profile, path, signature) or worker_roots.overlaps(
        managed, path, signature
    ):
        raise ValueError("Keep releases outside managed roots")
    for item in (path, signature):
        queue_core._outside_repo(item)
    queue_core._private(path.parent, directory=True)
    return path, signature


def validate(profile):
    config = profile["worker_release"]
    if (
        not profile.get("worker_reviews")
        or not isinstance(config, dict)
        or set(config) != {"public_key", "request"}
        or not isinstance(config["public_key"], str)
        or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", config["public_key"])
        or not isinstance(config["request"], str)
    ):
        raise ValueError(
            "Expected a private worker release request and pinned Ed25519 owner key"
        )
    _paths(profile, Path(config["request"]))


def _batch(profile, rows, evidence):
    members = []
    if len(profile["worker_reviews"]) != len(rows):
        raise ValueError("Worker review count differs from release batch")
    for spec, row in zip(profile["worker_reviews"], rows):
        result = row["comparison"]
        if (
            not result["matches"]
            or result["shallow"]
            or set(result["gaps"]) - GAPS
            or result["binding"]
            != multica_live._bind(spec["path"], profile["_worker_roots"])
        ):
            return None
        members.append(
            {
                "issue": result["issue"],
                "project_id": result["project"],
                "run_id": spec["run_id"],
                "issue_id": spec["issue_id"],
                "runtime_id": spec["runtime_id"],
                "receipt_sha256": spec["sha256"],
                "checkout": result["binding"],
                "unverified_fields": result["gaps"],
            }
        )
    if (
        not members
        or not evidence.get("revision")
        or len({(m["project_id"], m["runtime_id"]) for m in members}) != 1
    ):
        return None
    return {
        "namespace": NAMESPACE,
        "action": "retire-checkout",
        "revision": evidence["revision"],
        "root_pins_sha256": queue_core._digest(
            [
                [r["host"], r["root"], r["filesystem_id"], r["identity"], r["lineage"]]
                for r in profile["_worker_roots"]
            ]
        ),
        "statement": "I release these Multica checkouts from worker use. No pending reuse, writers or handoffs. No deletion approval.",
        "members": members,
    }


def _encode(batch, issued):
    return (
        json.dumps(
            dict(batch, issued=issued, expires=issued + LIFETIME),
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


def _verify(profile, batch, clock):
    validate(profile)
    config = profile["worker_release"]
    path, signature = _paths(profile, Path(config["request"]))
    for item, limit in ((path, 8 << 20), (signature, 8192)):
        queue_core._private(item)
        if item.stat().st_size > limit:
            raise ValueError
    content = path.read_bytes()
    issued = json.loads(content, object_pairs_hook=queue_core._unique)["issued"]
    if (
        type(issued) is not int
        or not issued <= clock() < issued + LIFETIME
        or content != _encode(batch, issued).encode()
    ):
        raise ValueError
    # Keep the signer policy outside the worker's control. No SSH agent or
    # private key is required for verification.
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        allowed = Path(folder) / "allowed_signers"
        allowed.write_text("owner " + config["public_key"] + "\n")
        proof = Path(folder) / "release.sig"
        proof.write_bytes(signature.read_bytes())
        subprocess.run(  # noqa: S603 - fixed binary and flags, private generated paths
            [
                "/usr/bin/ssh-keygen",
                "-Y",
                "verify",
                "-f",
                allowed,
                "-I",
                "owner",
                "-n",
                NAMESPACE,
                "-s",
                proof,
            ],
            input=content,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=True,
        )
    if not issued <= clock() < issued + LIFETIME:
        raise ValueError
    return issued


def assess(profile, rows, evidence, clock, client=None, activity=None):
    """Fail the entire handoff if any member or any byte of the request changed."""
    output = profile.get("_release_request")
    if not output and "worker_release" not in profile and "_confirmations" not in profile:
        return {"state": "absent"}
    try:
        batch = _batch(profile, rows, evidence)
        if (
            batch is None
            or not 0
            <= clock() - evidence["started_at"]
            <= multica_live.MAX_CAPTURE_SECONDS
        ):
            return {"state": "blocked"}
        if "_confirmations" in profile:
            import worker_confirmation
            return worker_confirmation.assess(profile, batch, evidence, clock, client, activity)
        if output:
            path, signature = _paths(profile, output)
            if signature.exists() or "worker_release" in profile:
                raise ValueError
            issued = int(clock())
            reporting._publish(path, _encode(batch, issued))
            state = "requested"
        else:
            issued = _verify(profile, batch, clock)
            state = "verified"
        return {
            "state": state,
            "issued": issued,
            "expires": issued + LIFETIME,
            "batch": queue_core._digest(batch),
            "members_sha256": queue_core._digest(batch["members"]),
        }
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RecursionError,
        AttributeError,
        IndexError,
        OverflowError,
        subprocess.SubprocessError,
    ):
        return {"state": "invalid"}
